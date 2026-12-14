import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.enums import ChatType

from sanya.database import Database
from sanya.handlers.chat import handle_message
from sanya.repository import Repository
from sanya.services.queue import EnqueueResult


class SelfFactAddressedReplyTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.bot = SimpleNamespace(
            get_me=AsyncMock(
                return_value=SimpleNamespace(id=99, username="test_bot")
            )
        )
        self.requests = SimpleNamespace(
            enqueue=AsyncMock(return_value=EnqueueResult.ACCEPTED),
            last_proactive={},
            proactive_history={},
        )

    def message(self, *, chat_id, user_id, message_id, text, reply_to=None):
        return SimpleNamespace(
            from_user=SimpleNamespace(
                id=user_id, is_bot=False, username="kent", first_name="Кент"
            ),
            chat=SimpleNamespace(id=chat_id, type=ChatType.SUPERGROUP, title="Тест"),
            message_id=message_id,
            reply_to_message=reply_to,
            text=text,
            caption=None,
            photo=None,
            sticker=None,
        )

    async def test_reply_to_bot_with_self_fact_saves_fact_and_still_replies(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        async with Database(root / "memory.db") as db:
            message = self.message(
                chat_id=-1001,
                user_id=42,
                message_id=1,
                text="У меня RTX 3070",
                reply_to=SimpleNamespace(
                    message_id=10,
                    from_user=SimpleNamespace(id=99),
                    photo=None,
                ),
            )
            with patch("sanya.handlers.chat.try_react_whale", AsyncMock()):
                await handle_message(message, self.bot, db, self.requests)

            self.requests.enqueue.assert_awaited_once_with(
                message, is_proactive=False
            )
            facts = await db.run(Repository.get_self_facts, -1001, 42)
            self.assertEqual(
                [(f["fact_text"], f["mention_count"]) for f in facts],
                [("Видеокарта: RTX 3070", 1)],
            )

    async def test_mention_and_name_call_with_self_fact_still_reply(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        async with Database(root / "memory.db") as db:
            for message_id, text in (
                (1, "@test_bot у меня RTX 3070"),
                (2, "Спермер, у меня RTX 3070"),
            ):
                with self.subTest(text=text):
                    self.requests.enqueue.reset_mock()
                    message = self.message(
                        chat_id=-1002,
                        user_id=43,
                        message_id=message_id,
                        text=text,
                    )
                    fact = (("hardware_gpu", "Видеокарта: RTX 3070"),)
                    with (
                        patch(
                            "sanya.handlers.chat.message_self_facts",
                            return_value=fact,
                        ),
                        patch("sanya.handlers.chat.try_react_whale", AsyncMock()),
                    ):
                        await handle_message(message, self.bot, db, self.requests)
                    self.requests.enqueue.assert_awaited_once_with(
                        message, is_proactive=False
                    )
            facts = await db.run(Repository.get_self_facts, -1002, 43)
            self.assertEqual(facts[0]["fact_text"], "Видеокарта: RTX 3070")
            self.assertGreaterEqual(facts[0]["mention_count"], 1)

    async def test_unaddressed_self_fact_is_still_saved_quietly(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        async with Database(root / "memory.db") as db:
            message = self.message(
                chat_id=-1003,
                user_id=44,
                message_id=1,
                text="У меня RTX 3070",
            )
            with (
                patch("sanya.handlers.chat.try_react_whale", AsyncMock()),
                patch("sanya.handlers.chat.suppress_background_reply", return_value=False),
            ):
                await handle_message(message, self.bot, db, self.requests)
            self.requests.enqueue.assert_not_awaited()
            facts = await db.run(Repository.get_self_facts, -1003, 44)
            self.assertEqual(facts[0]["fact_text"], "Видеокарта: RTX 3070")
