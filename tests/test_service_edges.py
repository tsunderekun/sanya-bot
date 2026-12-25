import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage

from sanya.services.telegram import keep_typing, send_burst_messages


class TelegramEdgeTests(unittest.IsolatedAsyncioTestCase):
    async def test_burst_partial_failure_returns_already_sent_ids(self):
        text = ("а" * 2500) + "\n\n" + ("б" * 2500)
        send = AsyncMock(
            side_effect=[
                SimpleNamespace(message_id=10),
                TelegramBadRequest(SendMessage(chat_id=1, text="x"), "boom"),
            ]
        )
        bot = SimpleNamespace(send_message=send)
        with self.assertLogs("sanya.services.telegram", level="WARNING") as logs:
            ids = await send_burst_messages(bot, 1, 2, text, is_detailed=True)
        self.assertEqual(ids, [10])
        self.assertEqual(send.await_count, 2)
        self.assertIn("прервана", logs.output[0])
        first, second = send.await_args_list
        self.assertEqual(first.kwargs["reply_parameters"].message_id, 2)
        self.assertIsNone(second.kwargs["reply_parameters"])

    async def test_keep_typing_normal_interval_unchanged(self):
        stop = asyncio.Event()
        timeouts = []

        async def fake_wait_for(awaitable, timeout):
            awaitable.close()
            timeouts.append(timeout)
            stop.set()

        action = AsyncMock()
        bot = SimpleNamespace(send_chat_action=action)
        with patch("sanya.services.telegram.asyncio.wait_for", fake_wait_for):
            await keep_typing(bot, 1, stop)
        action.assert_awaited_once_with(1, "typing")
        self.assertEqual(timeouts, [3.0])

    async def test_keep_typing_backoff_and_reduced_log_noise(self):
        stop = asyncio.Event()
        timeouts = []

        async def fake_wait_for(awaitable, timeout):
            awaitable.close()
            timeouts.append(timeout)
            if len(timeouts) == 3:
                stop.set()

        action = AsyncMock(side_effect=RuntimeError("down"))
        bot = SimpleNamespace(send_chat_action=action)
        with (
            patch("sanya.services.telegram.asyncio.wait_for", fake_wait_for),
            self.assertLogs("sanya.services.telegram", level="DEBUG") as logs,
        ):
            await keep_typing(bot, 1, stop)
        self.assertEqual(timeouts, [3.0, 6.0, 12.0])
        self.assertEqual(action.await_count, 3)
        failures_logged = [line for line in logs.output if "Typing action failed" in line]
        self.assertEqual(len(failures_logged), 1)
