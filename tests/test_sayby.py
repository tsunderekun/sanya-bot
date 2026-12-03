import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sanya.database import Database
from sanya.handlers import sayby
from sanya.repository import Repository


def make_message(*, user_id=42, text="/sayby @kent что думаешь про RTX 3070?", reply_text=None):
    reply_to = (
        SimpleNamespace(text=reply_text, caption=None, from_user=None)
        if reply_text is not None
        else None
    )
    return SimpleNamespace(
        from_user=SimpleNamespace(id=user_id),
        chat=SimpleNamespace(id=-100, type="supergroup"),
        text=text,
        caption=None,
        message_id=1,
        reply_to_message=reply_to,
        reply=AsyncMock(),
    )


class SayByTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_gets_reply_attributed_to_tagged_kent(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "sayby.db") as db:
                await db.run(
                    Repository.set_persona_notes,
                    123,
                    "Любит пиво и старые телефоны",
                    "kent",
                    "Кент",
                )
                await db.run(
                    Repository.save_message,
                    -100,
                    2,
                    None,
                    123,
                    "kent",
                    "user",
                    "Пиво норм, телефоны тоже",
                )
                message = make_message()
                llm = SimpleNamespace(generate=AsyncMock(return_value="Да норм карта\nБери"))
                with patch.object(sayby, "SAYBY_ALLOWED_IDS", {42}):
                    await sayby.cmd_sayby(message, db, llm)

        system = llm.generate.await_args.kwargs["system_prompt"]
        self.assertIn("Ты не Саня", system)
        self.assertIn("Кент", system)
        self.assertIn("Любит пиво", system)
        self.assertIn("Пиво норм", system)
        self.assertEqual(
            llm.generate.await_args.args[0][0]["content"],
            "что думаешь про RTX 3070?",
        )
        reply = message.reply.await_args
        self.assertIn("tg://user?id=123", reply.args[0])
        self.assertIn("Да норм карта", reply.args[0])
        self.assertEqual(reply.kwargs["parse_mode"], "HTML")

    async def test_non_owner_is_refused(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "sayby.db") as db:
                message = make_message(user_id=7)
                llm = SimpleNamespace(generate=AsyncMock())
                with patch.object(sayby, "SAYBY_ALLOWED_IDS", {42}):
                    await sayby.cmd_sayby(message, db, llm)
        llm.generate.assert_not_called()
        self.assertIn("только для тестов", message.reply.await_args.args[0])

    async def test_reply_to_message_becomes_the_prompt(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "sayby.db") as db:
                await db.run(
                    Repository.set_persona_notes, 123, "Кент из чата", "kent", "Кент"
                )
                message = make_message(text="/sayby @kent", reply_text="Как дела?")
                llm = SimpleNamespace(generate=AsyncMock(return_value="Норм"))
                with patch.object(sayby, "SAYBY_ALLOWED_IDS", {42}):
                    await sayby.cmd_sayby(message, db, llm)
        self.assertEqual(
            llm.generate.await_args.args[0][0]["content"], "Как дела?"
        )

    async def test_missing_text_asks_for_usage(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "sayby.db") as db:
                await db.run(
                    Repository.set_persona_notes, 123, "Кент из чата", "kent", "Кент"
                )
                message = make_message(text="/sayby @kent")
                llm = SimpleNamespace(generate=AsyncMock())
                with patch.object(sayby, "SAYBY_ALLOWED_IDS", {42}):
                    await sayby.cmd_sayby(message, db, llm)
        llm.generate.assert_not_called()
        self.assertIn("Что сказать", message.reply.await_args.args[0])

    async def test_askby_answers_as_sanya_to_the_tagged_kent(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "sayby.db") as db:
                await db.run(
                    Repository.set_persona_notes,
                    123,
                    "Любит пиво и старые телефоны",
                    "kent",
                    "Кент",
                )
                message = make_message(text="/askby @kent че как?")
                llm = SimpleNamespace(generate=AsyncMock(return_value="Да норм"))
                with (
                    patch.object(sayby, "SAYBY_ALLOWED_IDS", {42}),
                    patch.object(
                        sayby, "send_burst_messages", AsyncMock()
                    ) as send,
                ):
                    await sayby.cmd_askby(message, SimpleNamespace(), db, llm)

        system = llm.generate.await_args.kwargs["system_prompt"]
        self.assertIn("Сейчас с тобой говорит Кент", system)
        self.assertIn("Любит пиво", system)
        self.assertIn("Пиши по-русски от лица Сани", system)
        self.assertNotIn("Ты не Саня", system)
        self.assertEqual(llm.generate.await_args.args[0][0]["content"], "че как?")
        self.assertEqual(send.await_args.args[3], "Да норм")

    async def test_askby_refuses_non_owner(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "sayby.db") as db:
                message = make_message(user_id=7, text="/askby @kent че как?")
                llm = SimpleNamespace(generate=AsyncMock())
                with patch.object(sayby, "SAYBY_ALLOWED_IDS", {42}):
                    await sayby.cmd_askby(
                        message, SimpleNamespace(), db, llm
                    )
        llm.generate.assert_not_called()
        self.assertIn("только для тестов", message.reply.await_args.args[0])
