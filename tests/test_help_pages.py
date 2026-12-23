import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from aiogram.exceptions import TelegramBadRequest

from sanya.handlers.help_pages import help_page


class HelpPageTests(unittest.IsolatedAsyncioTestCase):
    async def test_not_modified_callback_is_ignored(self):
        request = SimpleNamespace(method="editMessageText")
        message = SimpleNamespace(edit_text=AsyncMock())
        error = TelegramBadRequest(
            method=request, message="Bad Request: message is not modified"
        )
        message.edit_text.side_effect = error
        query = SimpleNamespace(
            data="settings:page:start",
            message=message,
            answer=AsyncMock(),
        )
        await help_page(query)
        query.answer.assert_awaited_once()
        message.edit_text.assert_awaited_once()

    async def test_other_bad_request_is_logged_and_ignored(self):
        message = SimpleNamespace(edit_text=AsyncMock())
        error = TelegramBadRequest(
            method=SimpleNamespace(method="editMessageText"),
            message="Bad Request: chat not found",
        )
        message.edit_text.side_effect = error
        query = SimpleNamespace(
            data="settings:page:start",
            message=message,
            answer=AsyncMock(),
        )
        with self.assertLogs("sanya.handlers.help_pages", level="WARNING"):
            await help_page(query)
        query.answer.assert_awaited_once()


if __name__ == "__main__":
    unittest.main()
