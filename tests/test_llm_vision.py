import unittest
from unittest.mock import AsyncMock, Mock, patch

import httpx

from sanya.llm import Ollama

IMAGE = b"\x89PNG\r\n\x1a\n"
PRIMARY = "qwen3.5:4b"
FALLBACK = "moondream:latest"


def status_error(status: int) -> httpx.HTTPStatusError:
    request = httpx.Request("POST", "http://localhost:11434/api/chat")
    response = httpx.Response(status, request=request)
    return httpx.HTTPStatusError(
        f"HTTP {status}", request=request, response=response
    )


class VisionFallbackTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.enterContext(patch("sanya.llm.VISION_MODEL_NAME", PRIMARY))
        self.enterContext(patch("sanya.llm.VISION_FALLBACK_MODEL", FALLBACK))

    async def test_400_retries_once_with_fallback_model(self):
        llm = Ollama(Mock())
        calls = []

        async def post(payload, timeout, **kwargs):
            calls.append(payload)
            if payload["model"] == PRIMARY:
                raise status_error(400)
            return "На фото машина", "stop"

        llm._post = AsyncMock(side_effect=post)
        with self.assertLogs("sanya.llm", level="INFO") as logs:
            answer = await llm.describe_image(IMAGE)

        self.assertEqual(answer, "На фото машина")
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0]["model"], PRIMARY)
        self.assertEqual(calls[1]["model"], FALLBACK)
        self.assertEqual({**calls[1], "model": PRIMARY}, calls[0])
        self.assertEqual(calls[1]["messages"], calls[0]["messages"])
        output = "\n".join(logs.output)
        self.assertIn(PRIMARY, output)
        self.assertIn(FALLBACK, output)

    async def test_404_retries_with_fallback_model(self):
        llm = Ollama(Mock())

        async def post(payload, timeout, **kwargs):
            if payload["model"] == PRIMARY:
                raise status_error(404)
            return "текст", "stop"

        llm._post = AsyncMock(side_effect=post)
        self.assertEqual(await llm.describe_image(IMAGE), "текст")
        self.assertEqual(llm._post.await_count, 2)
        self.assertEqual(
            llm._post.await_args_list[1].args[0]["model"], FALLBACK
        )

    async def test_primary_success_does_not_log_fallback(self):
        llm = Ollama(Mock())
        llm._post = AsyncMock(return_value=("На фото кот", "stop"))
        with self.assertNoLogs("sanya.llm", level="INFO"):
            answer = await llm.describe_image(IMAGE)
        self.assertEqual(answer, "На фото кот")

    async def test_server_error_is_not_retried(self):
        llm = Ollama(Mock())
        llm._post = AsyncMock(side_effect=status_error(500))
        with self.assertLogs("sanya.llm", level="ERROR"):
            answer = await llm.describe_image(IMAGE)
        self.assertEqual(answer, "")
        llm._post.assert_awaited_once()

    async def test_timeout_is_not_retried(self):
        llm = Ollama(Mock())
        llm._post = AsyncMock(side_effect=httpx.ReadTimeout("test timeout"))
        with self.assertLogs("sanya.llm", level="ERROR"):
            answer = await llm.describe_image(IMAGE)
        self.assertEqual(answer, "")
        llm._post.assert_awaited_once()

    async def test_fallback_failure_returns_empty(self):
        llm = Ollama(Mock())
        llm._post = AsyncMock(side_effect=status_error(400))
        with self.assertLogs("sanya.llm", level="ERROR"):
            answer = await llm.describe_image(IMAGE)
        self.assertEqual(answer, "")
        self.assertEqual(llm._post.await_count, 2)
