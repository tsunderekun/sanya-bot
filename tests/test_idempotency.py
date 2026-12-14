import asyncio
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

from aiogram.types import Chat, Message, User

from sanya.database import Database
from sanya.handlers.idempotency import IdempotencyMiddleware
from sanya.repository import Repository
from sanya.services.queue import EnqueueResult, RequestQueue


class ProcessedMessagesRepositoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = await self.enterAsyncContext(
            Database(Path(directory) / "idempotency.db")
        )

    async def test_mark_is_and_unmark(self):
        self.assertFalse(
            await self.db.run(Repository.is_message_processed, -1001, 42)
        )
        await self.db.run(Repository.mark_message_processed, -1001, 42)
        self.assertTrue(
            await self.db.run(Repository.is_message_processed, -1001, 42)
        )
        # Повторная отметка не должна падать на PRIMARY KEY.
        await self.db.run(Repository.mark_message_processed, -1001, 42)
        await self.db.run(Repository.unmark_message_processed, -1001, 42)
        self.assertFalse(
            await self.db.run(Repository.is_message_processed, -1001, 42)
        )

    async def test_pending_marks_are_cleared_but_completed_survive(self):
        await self.db.run(Repository.mark_message_processed, -1001, 1)
        await self.db.run(Repository.mark_message_processed, -1001, 2)
        await self.db.run(Repository.mark_message_completed, -1001, 2)

        # A pending mark still blocks a duplicate delivery during the run.
        self.assertTrue(
            await self.db.run(Repository.is_message_processed, -1001, 1)
        )
        self.assertTrue(
            await self.db.run(Repository.is_message_processed, -1001, 2)
        )

        self.assertEqual(
            await self.db.run(Repository.clear_pending_processed_messages), 1
        )
        self.assertFalse(
            await self.db.run(Repository.is_message_processed, -1001, 1)
        )
        self.assertTrue(
            await self.db.run(Repository.is_message_processed, -1001, 2)
        )

    async def test_prune_removes_only_entries_older_than_ttl(self):
        await self.db.run(Repository.mark_message_processed, -1001, 1)
        await self.db.run(Repository.mark_message_processed, -1001, 2)

        def backdate(repository):
            with repository.connection as conn:
                return conn.execute(
                    "UPDATE processed_messages SET processed_at = "
                    "datetime('now', '-10 days') WHERE message_id = 1"
                ).rowcount

        self.assertEqual(await self.db.run(backdate), 1)
        self.assertEqual(
            await self.db.run(Repository.prune_processed_messages, 7), 1
        )
        self.assertFalse(await self.db.run(Repository.is_message_processed, -1001, 1))
        self.assertTrue(await self.db.run(Repository.is_message_processed, -1001, 2))


class IdempotencyMiddlewareTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = await self.enterAsyncContext(
            Database(Path(directory) / "middleware.db")
        )
        self.middleware = IdempotencyMiddleware()

    def message(self, *, chat_id=42, message_id=7, user_id=1, text="привет"):
        return Message(
            message_id=message_id,
            date=datetime.now(timezone.utc),
            chat=Chat(id=chat_id, type="private"),
            from_user=User(id=user_id, is_bot=False, first_name="Test"),
            text=text,
        )

    async def test_duplicate_message_does_not_reach_handler_twice(self):
        handler = AsyncMock(return_value="ответ")
        message, data = self.message(), {"db": self.db}

        self.assertEqual(await self.middleware(handler, message, data), "ответ")
        self.assertIsNone(await self.middleware(handler, message, data))
        handler.assert_awaited_once_with(message, data)
        self.assertTrue(
            await self.db.run(Repository.is_message_processed, 42, 7)
        )

    async def test_same_message_id_in_another_chat_is_processed(self):
        handler = AsyncMock(return_value="ответ")
        await self.middleware(handler, self.message(chat_id=42), {"db": self.db})
        await self.middleware(handler, self.message(chat_id=43), {"db": self.db})
        self.assertEqual(handler.await_count, 2)

    async def test_handler_exception_unmarks_message_for_retry(self):
        handler = AsyncMock(side_effect=[RuntimeError("boom"), "ответ"])
        message, data = self.message(), {"db": self.db}

        with self.assertRaises(RuntimeError):
            await self.middleware(handler, message, data)
        self.assertFalse(
            await self.db.run(Repository.is_message_processed, 42, 7)
        )

        self.assertEqual(await self.middleware(handler, message, data), "ответ")
        self.assertEqual(handler.await_count, 2)
        self.assertTrue(
            await self.db.run(Repository.is_message_processed, 42, 7)
        )

    async def processed_status(self, chat_id, message_id):
        def lookup(repository):
            row = repository.connection.execute(
                "SELECT status FROM processed_messages "
                "WHERE chat_id = ? AND message_id = ?",
                (chat_id, message_id),
            ).fetchone()
            return row["status"] if row else None

        return await self.db.run(lookup)

    async def test_sync_handler_marks_message_completed(self):
        queue = RequestQueue()
        handler = AsyncMock(return_value="ответ")
        message, data = self.message(), {"db": self.db, "requests": queue}

        self.assertEqual(await self.middleware(handler, message, data), "ответ")
        self.assertTrue(
            await self.db.run(Repository.is_message_processed, 42, 7)
        )
        self.assertEqual(await self.processed_status(42, 7), "done")

    async def test_queued_message_stays_pending_until_worker_completes(self):
        queue = RequestQueue(db=self.db)

        async def handler(message, data):
            self.assertIs(await queue.enqueue(message), EnqueueResult.ACCEPTED)
            return "поставил"

        message, data = self.message(), {"db": self.db, "requests": queue}
        self.assertEqual(await self.middleware(handler, message, data), "поставил")
        self.assertTrue(
            await self.db.run(Repository.is_message_processed, 42, 7)
        )
        self.assertEqual(await self.processed_status(42, 7), "pending")

        worker = asyncio.create_task(queue.work(AsyncMock(return_value=None)))
        try:
            await asyncio.wait_for(queue._queue.join(), 2)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await queue.close()
        self.assertTrue(
            await self.db.run(Repository.is_message_processed, 42, 7)
        )
        self.assertEqual(await self.processed_status(42, 7), "done")

    async def test_queued_message_error_unmarks_after_worker_failure(self):
        queue = RequestQueue(db=self.db)

        async def handler(message, data):
            self.assertIs(await queue.enqueue(message), EnqueueResult.ACCEPTED)
            return "поставил"

        message, data = self.message(), {"db": self.db, "requests": queue}
        await self.middleware(handler, message, data)
        self.assertEqual(await self.processed_status(42, 7), "pending")

        failing = AsyncMock(side_effect=RuntimeError("boom"))
        worker = asyncio.create_task(queue.work(failing))
        try:
            with self.assertLogs("sanya.services.queue", level="ERROR"):
                await asyncio.wait_for(queue._queue.join(), 2)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await queue.close()
        self.assertFalse(
            await self.db.run(Repository.is_message_processed, 42, 7)
        )
        self.assertIsNone(await self.processed_status(42, 7))

    async def test_stale_queued_message_is_unmarked_after_chat_generation_bump(self):
        queue = RequestQueue(db=self.db)

        async def handler(message, data):
            self.assertIs(await queue.enqueue(message), EnqueueResult.ACCEPTED)
            return "поставил"

        message, data = self.message(), {"db": self.db, "requests": queue}
        await self.middleware(handler, message, data)
        self.assertEqual(await self.processed_status(42, 7), "pending")

        queue.bump_chat(42)
        worker = asyncio.create_task(queue.work(AsyncMock(return_value=None)))
        try:
            await asyncio.wait_for(queue._queue.join(), 2)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await queue.close()
        self.assertFalse(
            await self.db.run(Repository.is_message_processed, 42, 7)
        )
        self.assertIsNone(await self.processed_status(42, 7))

    async def test_message_without_db_falls_through(self):
        handler = AsyncMock(return_value="ответ")
        message = self.message()

        self.assertEqual(await self.middleware(handler, message, {}), "ответ")
        self.assertEqual(handler.await_count, 1)

    async def test_message_without_sender_falls_through(self):
        handler = AsyncMock(return_value="ответ")
        message = Message(
            message_id=8,
            date=datetime.now(timezone.utc),
            chat=Chat(id=42, type="channel"),
            text="пост канала",
        )

        self.assertEqual(
            await self.middleware(handler, message, {"db": self.db}), "ответ"
        )
        self.assertEqual(handler.await_count, 1)
        self.assertFalse(
            await self.db.run(Repository.is_message_processed, 42, 8)
        )

    async def test_message_without_id_falls_through(self):
        handler = AsyncMock(return_value="ответ")
        message = self.message(message_id=0)

        self.assertEqual(
            await self.middleware(handler, message, {"db": self.db}), "ответ"
        )
        self.assertEqual(handler.await_count, 1)
        self.assertFalse(
            await self.db.run(Repository.is_message_processed, 42, 0)
        )
