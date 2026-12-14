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
from sanya.services.queue import EnqueueResult, RequestQueue, RestoredMessage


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
        # Текст завершённого задания больше не хранится в payload.
        self.assertEqual(row["payload"], "{}")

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
        self.assertEqual((await self.queued_row())["payload"], "{}")

    async def test_enqueue_returns_persist_failed_without_memory_item_on_db_error(self):
        class FailingDB:
            async def run(self, fn, *args):
                raise sqlite3.OperationalError("disk I/O error")

        queue = RequestQueue(db=FailingDB())
        with self.assertLogs("sanya.services.queue", level="ERROR"):
            result = await queue.enqueue(self.message(text="не потеряется"))
        self.assertIs(result, EnqueueResult.PERSIST_FAILED)
        self.assertEqual(queue._queue.qsize(), 0)
        self.assertFalse(queue.is_queued(-1001, 7))
        self.assertIn("Не смог сохранить", result.rejection_message())
        await queue.close()

    async def test_clear_history_during_processing_survives_restart_without_restore(self):
        with patch("sanya.services.queue.USER_COOLDOWN_SECONDS", 0):
            queue = RequestQueue(db=self.db)
            await queue.enqueue(
                self.message(chat_id=-1001, user_id=1, message_id=7, text="секрет чата")
            )
            await queue.enqueue(
                self.message(chat_id=-2001, user_id=2, message_id=8, text="другой чат")
            )
        await self.db.run(Repository.begin_queued_request, -1001, 7)
        self.assertEqual((await self.queued_row())["status"], "processing")

        await self.db.run(Repository.clear_history, -1001)
        queue.drop_chat(-1001)
        queue.bump_chat(-1001)
        await queue.flush_persist()
        await queue.close()

        restarted = RequestQueue(db=self.db)
        restored = await restarted.restore(self.bot)
        self.assertEqual(restored, 1)
        restored_item = restarted._queue.get_nowait()
        restarted._queue.task_done()
        self.assertEqual(restored_item.message.chat.id, -2001)
        self.assertIsNone(await self.queued_row(-1001, 7))
        payloads = await self.db.run(
            lambda repo: [
                r[0]
                for r in repo.connection.execute(
                    "SELECT payload FROM queued_requests"
                ).fetchall()
            ]
        )
        self.assertFalse(any("секрет чата" in payload for payload in payloads))
        await restarted.close()

    async def test_forgetme_during_processing_removes_user_queue_and_payload(self):
        with patch("sanya.services.queue.USER_COOLDOWN_SECONDS", 0):
            queue = RequestQueue(db=self.db)
            await queue.enqueue(
                self.message(chat_id=-1001, user_id=1, message_id=7, text="тайна юзера")
            )
            await queue.enqueue(
                self.message(chat_id=-1001, user_id=2, message_id=8, text="не трогать")
            )
        await self.db.run(Repository.begin_queued_request, -1001, 7)
        await self.db.run(Repository.clear_user_data, 1, delete_profile=False)
        queue.drop_user_everywhere(1)
        queue.bump_user(1)
        await queue.flush_persist()
        await queue.close()

        restarted = RequestQueue(db=self.db)
        self.assertEqual(await restarted.restore(self.bot), 1)
        row = restarted._queue.get_nowait()
        restarted._queue.task_done()
        self.assertEqual(row.message.message_id, 8)
        self.assertIsNone(await self.queued_row(-1001, 7))
        payloads = await self.db.run(
            lambda repo: [
                r[0]
                for r in repo.connection.execute(
                    "SELECT payload FROM queued_requests"
                ).fetchall()
            ]
        )
        self.assertFalse(any("тайна юзера" in payload for payload in payloads))
        self.assertTrue(any("не трогать" in payload for payload in payloads))
        await restarted.close()

    async def test_reenqueue_after_booru_confirmation_survives_done_mark_and_restart(self):
        message = self.message(text="/booru cat, solo")
        queue = RequestQueue(db=self.db)
        await queue.enqueue(message)
        await self.run_worker(queue, AsyncMock(return_value=None))
        self.assertEqual((await self.queued_row())["status"], "done")
        self.assertTrue(
            await self.db.run(Repository.is_message_processed, -1001, 7)
        )

        result = await queue.enqueue(
            message, force_booru_query="cat, solo", booru_confirmed=True
        )
        self.assertIs(result, EnqueueResult.ACCEPTED)
        row = await self.queued_row()
        self.assertEqual(row["status"], "queued")
        payload = json.loads(row["payload"])
        self.assertEqual(payload["kwargs"]["force_booru_query"], "cat, solo")
        self.assertTrue(payload["kwargs"]["booru_confirmed"])
        # Повторный enqueue сбрасывает done-отметку, чтобы restore() увидел строку.
        processed_status = await self.db.run(
            lambda repo: repo.connection.execute(
                "SELECT status FROM processed_messages "
                "WHERE chat_id = -1001 AND message_id = 7"
            ).fetchone()["status"]
        )
        self.assertEqual(processed_status, "pending")
        # Краш до завершения подтверждённого задания.
        await queue.close()

        restarted = RequestQueue(db=self.db)
        self.assertEqual(await restarted.restore(self.bot), 1)
        restored = restarted._queue.get_nowait()
        restarted._queue.task_done()
        self.assertEqual(restored.force_booru_query, "cat, solo")
        self.assertTrue(restored.booru_confirmed)
        await restarted.close()

    async def test_crash_replay_saves_question_once(self):
        message = self.message(text="Секретный вопрос")
        queue = RequestQueue(db=self.db)
        await queue.enqueue(message)
        await self.db.run(Repository.begin_queued_request, -1001, 7)
        await queue.close()

        restarted = RequestQueue(db=self.db)
        self.assertEqual(await restarted.restore(self.bot), 1)
        restarted._queue.get_nowait()
        restarted._queue.task_done()
        # Первый прогон успел сохранить вопрос до краша; replay пишет его снова.
        for _ in range(2):
            await self.db.run(
                Repository.save_message,
                -1001,
                7,
                None,
                1,
                "Test",
                "user",
                "Секретный вопрос",
            )
        count = await self.db.run(
            lambda repo: repo.connection.execute(
                "SELECT COUNT(*) FROM messages WHERE chat_id = -1001 "
                "AND message_id = 7 AND role = 'user'"
            ).fetchone()[0]
        )
        self.assertEqual(count, 1)
        await restarted.close()

    async def test_cancelled_row_with_payload_is_not_restored_and_payload_cleared(self):
        queue = RequestQueue(db=self.db)
        await queue.enqueue(self.message(text="отменённый текст"))
        queue.bump_chat(-1001)
        self.assertEqual(queue.drop_chat(-1001), 1)
        await queue.flush_persist()
        await queue.close()
        row = await self.queued_row()
        self.assertEqual(row["status"], "cancelled")
        self.assertEqual(row["payload"], "{}")
        restarted = RequestQueue(db=self.db)
        self.assertEqual(await restarted.restore(self.bot), 0)
        await restarted.close()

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

    async def test_legacy_queued_requests_migration_adds_user_id_and_clears_terminal_payload(
        self,
    ):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        path = Path(directory) / "legacy-queue.db"
        conn = sqlite3.connect(path)
        try:
            conn.row_factory = sqlite3.Row
            initialize(conn)
            conn.execute("DROP TABLE queued_requests")
            conn.execute(
                """
                CREATE TABLE queued_requests (
                    chat_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    status TEXT NOT NULL DEFAULT 'queued',
                    payload TEXT NOT NULL DEFAULT '{}',
                    attempts INTEGER NOT NULL DEFAULT 0,
                    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (chat_id, message_id)
                )
                """
            )
            payload = json.dumps(
                {
                    "chat": {"id": -1001},
                    "message_id": 5,
                    "author": {"id": 77},
                    "text": "старый текст",
                }
            )
            conn.execute(
                "INSERT INTO queued_requests (chat_id, message_id, status, payload) "
                "VALUES (-1001, 5, 'queued', ?)",
                (payload,),
            )
            conn.execute(
                "INSERT INTO queued_requests (chat_id, message_id, status, payload) "
                "VALUES (-1001, 6, 'done', ?)",
                (payload,),
            )
            conn.commit()
        finally:
            conn.close()

        db = await self.enterAsyncContext(Database(path))
        queued = await db.run(Repository.get_queued_request, -1001, 5)
        self.assertEqual(queued["user_id"], 77)
        done = await db.run(Repository.get_queued_request, -1001, 6)
        self.assertEqual(done["user_id"], 77)
        self.assertEqual(done["payload"], "{}")
        # /forgetme удаляет старую строку по восстановленному user_id.
        await db.run(Repository.clear_user_data, 77)
        self.assertIsNone(await db.run(Repository.get_queued_request, -1001, 5))
