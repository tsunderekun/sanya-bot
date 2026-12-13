import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import AsyncMock

from aiogram.types import Chat, Message, User

from sanya.database import Database
from sanya.handlers.idempotency import IdempotencyMiddleware
from sanya.repository import Repository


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
