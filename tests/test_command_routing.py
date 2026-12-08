import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.enums import ChatType
from aiogram.types import InlineKeyboardMarkup

from sanya.database import Database
from sanya.handlers.hardware import cmd_gpu_review
from sanya.handlers.help_pages import cmd_help
from sanya.handlers.media import (
    cmd_booru,
    cmd_code,
    cmd_pic,
    cmd_prompt,
    cmd_prompt_idea,
    cmd_search,
    cmd_slop,
)
from sanya.intent import Mode
from sanya.services.queue import EnqueueResult


class FakeRequestQueue:
    """Records enqueue calls instead of scheduling real work."""

    def __init__(self):
        self.calls = []

    async def enqueue(self, message, **kwargs):
        self.calls.append(SimpleNamespace(message=message, kwargs=kwargs))
        return EnqueueResult.ACCEPTED


def make_message(text: str, *, user_id: int = 7) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        caption=None,
        chat=SimpleNamespace(id=-1001, type=ChatType.SUPERGROUP, title="chat"),
        from_user=SimpleNamespace(id=user_id, is_bot=False),
        sender_chat=None,
        message_id=100,
        reply=AsyncMock(),
        answer=AsyncMock(),
        react=AsyncMock(),
    )


class CommandRoutingTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.db = await self.enterAsyncContext(Database(Path(temp) / "routing.sqlite"))
        self.requests = FakeRequestQueue()
        self.message = make_message("")
        patcher = patch(
            "sanya.handlers.media.try_react_whale", new_callable=AsyncMock
        )
        self.react_whale = patcher.start()
        self.addCleanup(patcher.stop)

    def assert_enqueue_once(self, **expected):
        self.assertEqual(len(self.requests.calls), 1)
        call = self.requests.calls[0]
        self.assertIs(call.message, self.message)
        self.assertEqual(call.kwargs, expected)

    def assert_no_enqueue(self):
        self.assertEqual(self.requests.calls, [])

    def reply_text(self) -> str:
        self.message.reply.assert_awaited()
        return self.message.reply.await_args.args[0]

    async def test_search_command_forces_search_query(self):
        self.message.text = "/s 4070 авито"
        await cmd_search(self.message, self.requests, self.db)
        self.assert_enqueue_once(force_search_query="4070 авито")
        self.react_whale.assert_awaited_once_with(self.message)

    async def test_search_without_args_asks_for_query(self):
        self.message.text = "/поиск"
        await cmd_search(self.message, self.requests, self.db)
        self.assert_no_enqueue()
        self.assertIn("Напиши че искать", self.reply_text())

    async def test_pic_command_forces_image_query(self):
        self.message.text = "/pic микротик"
        await cmd_pic(self.message, self.requests, self.db)
        self.assert_enqueue_once(force_image_query="микротик")
        self.react_whale.assert_awaited_once_with(self.message)

    async def test_pic_with_booru_keyword_forces_booru_query(self):
        self.message.text = "/pic booru mlp solo"
        await cmd_pic(self.message, self.requests, self.db)
        self.assert_enqueue_once(force_booru_query="booru mlp solo")

    async def test_booru_command_keeps_tags_verbatim(self):
        self.message.text = "/booru mlp, solo, safe"
        await cmd_booru(self.message, self.requests, self.db)
        self.assert_enqueue_once(force_booru_query="mlp, solo, safe")
        self.react_whale.assert_awaited_once_with(self.message)

    async def test_booru_without_args_asks_for_tags(self):
        self.message.text = "/booru"
        await cmd_booru(self.message, self.requests, self.db)
        self.assert_no_enqueue()
        self.assertIn("Напиши че искать на буру/р34", self.reply_text())

    async def test_code_command_forces_code_generation(self):
        self.message.text = "/код Python сортировка"
        await cmd_code(self.message, self.requests)
        self.assert_enqueue_once(force_generation=(Mode.CODE, "Python сортировка"))

    async def test_prompt_command_forces_prompt_generation(self):
        self.message.text = "/промпт пони трамвай"
        await cmd_prompt(self.message, self.requests)
        self.assert_enqueue_once(force_generation=(Mode.PROMPT, "пони трамвай"))

    async def test_gpu_review_forces_gpu_query(self):
        self.message.text = "/оцени RTX 3070"
        await cmd_gpu_review(self.message, self.requests)
        self.assert_enqueue_once(force_gpu_query="RTX 3070")

    async def test_slop_command_marks_query_as_slop(self):
        self.message.text = "/slop landscape, general"
        await cmd_slop(self.message, self.requests)
        self.assert_enqueue_once(
            force_booru_query="landscape, general", slop=True
        )

    async def test_help_command_replies_with_start_page(self):
        self.message.text = "/help"
        await cmd_help(self.message)
        self.assert_no_enqueue()
        text = self.reply_text()
        self.assertIn("Справка · 1/6", text)
        self.assertNotIn("Напиши че", text)
        self.assertIsInstance(
            self.message.reply.await_args.kwargs["reply_markup"],
            InlineKeyboardMarkup,
        )

    async def test_prompt_idea_asks_for_confirmation(self):
        self.message.text = "/идея"
        await cmd_prompt_idea(self.message, self.db)
        self.assert_no_enqueue()
        text = self.reply_text()
        self.assertIn("Идея может быть откровенной", text)
        self.assertIsInstance(
            self.message.reply.await_args.kwargs["reply_markup"],
            InlineKeyboardMarkup,
        )
