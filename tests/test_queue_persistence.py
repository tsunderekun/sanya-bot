"""Очередь запросов переживает рестарт: задание лежит в SQLite, пока не готово."""

import asyncio
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.types import Chat, Message, PhotoSize, User

from sanya.database import Database
from sanya.intent import Mode
from sanya.repository import Repository
from sanya.schema import initialize
from sanya.services.queue import RequestQueue, RestoredMessage


class FakeBot:
    """Хватает send_message/set_message_reaction для восстановленных заданий."""

    def __init__(self):
        self.sent = []
        self.reactions = []

    async def send_message(self, chat_id, text, **kwargs):
        self.sent.append(
            (chat_id, text, kwargs, SimpleNamespace(message_id=500 + len(self.sent)))
        )
        return self.sent[-1][3]

    async def set_message_reaction(self, chat_id, message_id, reaction=None, **kwargs):
        self.reactions.append((chat_id, message_id, reaction))
        return True


class QueuePersistenceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.path = Path(directory) / "queue.db"
        self.db = await self.enterAsyncContext(Database(self.path))
        self.bot = FakeBot()

    def message(self, *, chat_id=-1001, message_id=7, user_id=1, text="Саня, привет"):
        return Message(
            message_id=message_id,
            date=datetime.now(timezone.utc),
            chat=Chat(id=chat_id, type="supergroup"),
            from_user=User(
                id=user_id, is_bot=False, first_name="Test", username="tester"
            ),
            text=text,
        )

    def photo_message(self, *, chat_id=-1001, message_id=9, user_id=1):
        return Message(
            message_id=message_id,
            date=datetime.now(timezone.utc),
            chat=Chat(id=chat_id, type="supergroup"),
            from_user=User(id=user_id, is_bot=False, first_name="Test"),
            photo=[
                PhotoSize(file_id="file", file_unique_id="uniq", width=90, height=90)
            ],
        )

    async def queued_row(self, chat_id=-1001, message_id=7):
        return await self.db.run(Repository.get_queued_request, chat_id, message_id)

    async def run_worker(self, queue, process):
        worker = asyncio.create_task(queue.work(process))
        try:
            await asyncio.wait_for(queue._queue.join(), 2)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await queue.close()

    async def test_enqueue_writes_queued_row_and_worker_marks_done(self):
        queue = RequestQueue(db=self.db)
        self.assertIsNotNone(await queue.enqueue(self.message()))

        row = await self.queued_row()
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["attempts"], 0)
        payload = json.loads(row["payload"])
        self.assertEqual(payload["chat"]["id"], -1001)
        self.assertEqual(payload["author"]["id"], 1)
        self.assertEqual(payload["text"], "Саня, привет")

        await self.run_worker(queue, AsyncMock(return_value=None))

        row = await self.queued_row()
        self.assertEqual(row["status"], "done")
        self.assertEqual(row["attempts"], 1)

    async def test_restart_restores_pending_request_and_processes_it(self):
        queue = RequestQueue(db=self.db)
        await queue.enqueue(
            self.message(text="Саня, распиши промпт"),
            force_generation=(Mode.PROMPT, "жодик"),
        )
        self.assertEqual((await self.queued_row())["status"], "queued")
        # Краш: воркера не было, задача осталась в БД.
        await queue.close()

        restarted = RequestQueue(db=self.db)
        restored = await restarted.restore(self.bot)
        self.assertEqual(restored, 1)
        self.assertEqual(restarted._queue.qsize(), 1)
        self.assertTrue(restarted.is_queued(-1001, 7))

        processed = []

        async def process(*, message, **kwargs):
            processed.append((message, kwargs))
            await message.reply("готово")

        await self.run_worker(restarted, process)

        self.assertEqual(len(processed), 1)
        message, kwargs = processed[0]
        self.assertIsInstance(message, RestoredMessage)
        self.assertEqual(message.message_id, 7)
        self.assertEqual(message.chat.id, -1001)
        self.assertEqual(message.text, "Саня, распиши промпт")
        self.assertEqual(kwargs["force_generation"], (Mode.PROMPT, "жодик"))
        self.assertEqual(self.bot.sent[0][0:2], (-1001, "готово"))
        self.assertEqual(self.bot.sent[0][2]["reply_to_message_id"], 7)
        self.assertEqual((await self.queued_row())["status"], "done")
        self.assertEqual(
            await self.db.run(Repository.is_message_processed, -1001, 7), True
        )

    async def test_completed_message_is_not_replayed_after_crash(self):
        queue = RequestQueue(db=self.db)
        await queue.enqueue(self.message())
        # Воркер успел записать ответ, но не успел сменить статус задания.
        await self.db.run(Repository.mark_message_processed, -1001, 7)
        await self.db.run(Repository.mark_message_completed, -1001, 7)
        await queue.close()

        restarted = RequestQueue(db=self.db)
        self.assertEqual(await restarted.restore(self.bot), 0)
        self.assertEqual(restarted._queue.qsize(), 0)

    async def test_processing_row_left_by_crash_is_requeued(self):
        queue = RequestQueue(db=self.db)
        await queue.enqueue(self.message())
        # Процесс умер, когда воркер уже взял задание.
        await self.db.run(Repository.begin_queued_request, -1001, 7)
        self.assertEqual((await self.queued_row())["status"], "processing")
        await queue.close()

        restarted = RequestQueue(db=self.db)
        self.assertEqual(await restarted.restore(self.bot), 1)
        row = await self.queued_row()
        self.assertEqual(row["status"], "queued")
        self.assertEqual(row["attempts"], 1)
        self.assertEqual(restarted._queue.qsize(), 1)

    async def test_handler_error_marks_request_failed(self):
        queue = RequestQueue(db=self.db)
        await queue.enqueue(self.message())

        with self.assertLogs("sanya.services.queue", level="ERROR"):
            await self.run_worker(queue, AsyncMock(side_effect=RuntimeError("boom")))

        self.assertEqual((await self.queued_row())["status"], "failed")
        self.assertEqual((await self.queued_row())["attempts"], 1)

    async def test_media_request_is_cancelled_on_restore_and_not_processed(self):
        queue = RequestQueue(db=self.db)
        await queue.enqueue(self.photo_message())
        self.assertEqual(
            json.loads((await self.queued_row(-1001, 9))["payload"])["media"], "photo"
        )
        await queue.close()

        restarted = RequestQueue(db=self.db)
        with self.assertLogs("sanya.services.queue", level="INFO") as logs:
            restored = await restarted.restore(self.bot)
        self.assertEqual(restored, 0)
        self.assertEqual(restarted._queue.qsize(), 0)
        self.assertEqual((await self.queued_row(-1001, 9))["status"], "cancelled")
        self.assertIn("restore=media_skipped", "\n".join(logs.output))

        process = AsyncMock()
        await self.run_worker(restarted, process)
        process.assert_not_awaited()
        self.assertEqual(self.bot.sent, [])

    async def test_request_older_than_a_day_is_cancelled_on_restore(self):
        queue = RequestQueue(db=self.db)
        await queue.enqueue(self.message())
        await queue.close()

        def backdate(repository):
            with repository.connection as conn:
                return conn.execute(
                    "UPDATE queued_requests SET created_at = datetime('now', '-30 hours')"
                ).rowcount

        self.assertEqual(await self.db.run(backdate), 1)

        restarted = RequestQueue(db=self.db)
        with self.assertLogs("sanya.services.queue", level="WARNING") as logs:
            restored = await restarted.restore(self.bot)
        self.assertEqual(restored, 0)
        self.assertEqual(restarted._queue.qsize(), 0)
        self.assertEqual((await self.queued_row())["status"], "cancelled")
        self.assertIn("restore=expired", "\n".join(logs.output))

    async def test_drop_chat_and_drop_user_cancel_persisted_rows(self):
        def named(chat_id, user_id, message_id):
            message = self.message(
                chat_id=chat_id, message_id=message_id, user_id=user_id
            )
            return message

        first = named(-1001, 1, 1)
        second = named(-1001, 2, 2)
        third = named(-2001, 1, 3)
        with patch("sanya.services.queue.USER_COOLDOWN_SECONDS", 0):
            queue = RequestQueue(db=self.db)
            await queue.enqueue(first)
            await queue.enqueue(second)
            await queue.enqueue(third)

            self.assertEqual(queue.drop_user(-1001, 1), 1)
            await queue.flush_persist()
            self.assertEqual((await self.queued_row(-1001, 1))["status"], "cancelled")
            self.assertEqual((await self.queued_row(-1001, 2))["status"], "queued")

            self.assertEqual(queue.drop_chat(-1001), 1)
            await queue.flush_persist()

        self.assertEqual((await self.queued_row(-1001, 2))["status"], "cancelled")
        self.assertEqual((await self.queued_row(-2001, 3))["status"], "queued")
        await queue.close()

    async def test_finished_rows_are_pruned_but_active_ones_stay(self):
        queue = RequestQueue(db=self.db)
        await queue.enqueue(self.message())
        await queue.enqueue(self.message(message_id=8, user_id=2, text="ещё"))
        await self.run_worker(queue, AsyncMock(return_value=None))

        def backdate(repository):
            with repository.connection as conn:
                return conn.execute(
                    "UPDATE queued_requests SET updated_at = datetime('now', '-10 days') "
                    "WHERE message_id = 7"
                ).rowcount

        self.assertEqual(await self.db.run(backdate), 1)
        await self.db.run(Repository.save_queued_request, -1001, 9, "{}")

        self.assertEqual(await self.db.run(Repository.prune_queued_requests, 7), 1)
        self.assertIsNone(await self.queued_row(-1001, 7))
        self.assertIsNotNone(await self.queued_row(-1001, 8))
        self.assertIsNotNone(await self.queued_row(-1001, 9))

    async def test_restored_adapter_answers_and_reacts_without_reply(self):
        message = Message(
            message_id=11,
            date=datetime.now(timezone.utc),
            chat=Chat(id=-1001, type="supergroup"),
            from_user=User(id=1, is_bot=False, first_name="Test"),
            text="привет",
        )
        queue = RequestQueue(db=self.db)
        await queue.enqueue(message)
        await queue.close()

        restarted = RequestQueue(db=self.db)
        await restarted.restore(self.bot)
        restored = restarted._queue.get_nowait()
        restarted._queue.task_done()

        await restored.message.answer("без реплая")
        await restored.message.react(["🔥"])
        self.assertNotIn("reply_to_message_id", self.bot.sent[0][2])
        self.assertEqual(self.bot.reactions, [(-1001, 11, ["🔥"])])


class QueueSchemaMigrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_existing_database_without_table_gets_it_on_start(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(directory) / "legacy.db"
        conn = sqlite3.connect(path)
        try:
            conn.row_factory = sqlite3.Row
            initialize(conn)
            # Старая БД: таблицы очереди ещё нет, но данные уже есть.
            conn.execute("DROP TABLE queued_requests")
            conn.execute(
                "INSERT INTO processed_messages (chat_id, message_id) VALUES (1, 2)"
            )
            conn.commit()
        finally:
            conn.close()

        db = await self.enterAsyncContext(Database(path))
        await db.run(Repository.save_queued_request, 1, 3, "{}")
        row = await db.run(Repository.get_queued_request, 1, 3)
        self.assertEqual(row["status"], "queued")
        self.assertTrue(await db.run(Repository.is_message_processed, 1, 2))
        pending = await db.run(Repository.pending_queued_requests, 24)
        self.assertEqual(pending[0]["message_id"], 3)
