import asyncio
import base64
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from aiogram.exceptions import TelegramBadRequest
from aiogram.methods import SendMessage

from sanya.database import Database
from sanya.services.image_generation import (
    FluxClient,
    ImageGeneration,
    ImageProviderError,
)
from sanya.services.telegram import keep_typing, send_burst_messages
from sanya.services.voice import PiperVoiceReplies, detail_voice_text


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


class VoiceEdgeTests(unittest.IsolatedAsyncioTestCase):
    def test_detail_voice_strips_headings_and_single_asterisks(self):
        self.assertEqual(detail_voice_text("## Итог\nВсё ок"), "Всё ок")
        self.assertEqual(
            detail_voice_text("## Как выбрать\n\nСмотри на цену"),
            "Как выбрать Смотри на цену",
        )
        self.assertEqual(
            detail_voice_text("Итог: *Бери*, если цена устраивает"),
            "Бери, если цена устраивает",
        )
        self.assertEqual(
            detail_voice_text("**Итог:** *Бери* только если цена устраивает"),
            "Бери только если цена устраивает",
        )
        self.assertEqual(detail_voice_text("Итог: 2 * 3 = 6"), "")

    def test_voice_available_requires_model_files_modules_and_ffmpeg(self):
        with tempfile.TemporaryDirectory() as root:
            model = Path(root) / "voice.onnx"
            renderer = PiperVoiceReplies(model)
            self.assertFalse(renderer.available)
            model.write_bytes(b"x")
            Path(f"{model}.json").write_text("{}", encoding="utf-8")
            with (
                patch(
                    "sanya.services.voice.importlib.util.find_spec",
                    return_value=object(),
                ),
                patch(
                    "sanya.services.voice.shutil.which", return_value="ffmpeg"
                ),
            ):
                self.assertTrue(renderer.available)
            with (
                patch(
                    "sanya.services.voice.importlib.util.find_spec",
                    return_value=None,
                ),
                patch(
                    "sanya.services.voice.shutil.which", return_value="ffmpeg"
                ),
            ):
                self.assertFalse(renderer.available)
            with (
                patch(
                    "sanya.services.voice.importlib.util.find_spec",
                    return_value=object(),
                ),
                patch("sanya.services.voice.shutil.which", return_value=None),
            ):
                self.assertFalse(renderer.available)

    async def test_completed_job_clears_reference_and_allows_next_render(self):
        renderer = PiperVoiceReplies(Path("denis.onnx"))

        async def job(*args):
            return b"audio"

        with patch("sanya.services.voice.asyncio.to_thread", side_effect=job) as launch:
            self.assertEqual(await renderer.render("Раз"), b"audio")
            await asyncio.sleep(0)
            self.assertIsNone(renderer._job)
            self.assertEqual(await renderer.render("Два"), b"audio")
            await asyncio.sleep(0)
            self.assertIsNone(renderer._job)
        self.assertEqual(launch.await_count, 2)

    async def test_timed_out_job_is_logged_and_cleared_after_finish(self):
        renderer = PiperVoiceReplies(Path("denis.onnx"))
        started, finish = asyncio.Event(), asyncio.Event()

        async def job(*args):
            started.set()
            await finish.wait()
            return b"audio"

        async def fake_wait_for(awaitable, timeout):
            raise TimeoutError

        with (
            patch("sanya.services.voice.asyncio.to_thread", side_effect=job) as launch,
            patch("sanya.services.voice.asyncio.wait_for", fake_wait_for),
            self.assertLogs("sanya.services.voice", level="WARNING") as logs,
        ):
            self.assertIsNone(await renderer.render("Проверка"))
            await started.wait()
            self.assertIsNotNone(renderer._job)
            self.assertIsNone(await renderer.render("Ещё проверка"))
            launch.assert_awaited_once()
            self.assertIn("timed out", logs.output[0])
            task = renderer._job
            finish.set()
            await task
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            self.assertIsNone(renderer._job)


class FluxClientFailureTests(unittest.IsolatedAsyncioTestCase):
    async def test_http_error_statuses(self):
        for status in (429, 500):

            def handler(request, status=status):
                return httpx.Response(status, json={"success": False})

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as client:
                with self.assertRaises(ImageProviderError) as error:
                    await FluxClient(client, "0" * 32, "dummy").generate("tram")
            self.assertEqual(error.exception.status, status)

    async def test_invalid_json_base64_and_non_jpeg(self):
        jpeg_prefix = b"\xff\xd8\xff"
        jpeg_suffix = b"\xff\xd9"
        bodies = {
            "invalid json": b"not-json",
            "not object": b"[]",
            "success false": json.dumps({"success": False}).encode(),
            "missing result": json.dumps({"success": True}).encode(),
            "bad base64": json.dumps(
                {"success": True, "result": {"image": "!!!"}}
            ).encode(),
            "non jpeg": json.dumps(
                {
                    "success": True,
                    "result": {"image": base64.b64encode(b"PNGDATA").decode()},
                }
            ).encode(),
            "truncated jpeg": json.dumps(
                {
                    "success": True,
                    "result": {
                        "image": base64.b64encode(jpeg_prefix + b"abc").decode()
                    },
                }
            ).encode(),
        }
        valid_jpeg = json.dumps(
            {
                "success": True,
                "result": {
                    "image": base64.b64encode(jpeg_prefix + b"data" + jpeg_suffix).decode()
                },
            }
        ).encode()
        self.assertGreater(len(valid_jpeg), 20)
        for name, body in bodies.items():
            with self.subTest(case=name):

                def handler(request, body=body):
                    return httpx.Response(200, content=body)

                async with httpx.AsyncClient(
                    transport=httpx.MockTransport(handler)
                ) as client:
                    with self.assertRaises(ImageProviderError) as error:
                        await FluxClient(client, "0" * 32, "dummy").generate("tram")
                self.assertIsNone(error.exception.status)

        async def oversized(request):
            return httpx.Response(200, content=valid_jpeg)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(oversized)
        ) as client:
            with patch("sanya.services.image_generation.MAX_RESPONSE", 20):
                with self.assertRaises(ImageProviderError):
                    await FluxClient(client, "0" * 32, "dummy").generate("tram")

    async def test_timeout_maps_to_timeout_error(self):
        for error_type in (httpx.ReadTimeout, httpx.ConnectTimeout):

            def handler(request, error_type=error_type):
                raise error_type("slow", request=request)

            async with httpx.AsyncClient(
                transport=httpx.MockTransport(handler)
            ) as client:
                with self.assertRaises(TimeoutError):
                    await FluxClient(client, "0" * 32, "dummy").generate("tram")

    async def test_network_error_maps_to_provider_error(self):
        def handler(request):
            raise httpx.ConnectError("no route", request=request)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler)
        ) as client:
            with self.assertRaises(ImageProviderError) as error:
                await FluxClient(client, "0" * 32, "dummy").generate("tram")
        self.assertIsNone(error.exception.status)


class ImageLifecycleTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.db = await self.enterAsyncContext(Database(Path(folder) / "test.db"))
        self.message = SimpleNamespace(
            chat=SimpleNamespace(id=42, type="private"),
            from_user=SimpleNamespace(id=42),
            reply=AsyncMock(),
            reply_photo=AsyncMock(),
        )

    async def test_close_cancels_running_job_and_blocks_restart(self):
        started, gate = asyncio.Event(), asyncio.Event()
        calls = []

        async def generate(prompt):
            calls.append(prompt)
            started.set()
            await gate.wait()
            return b"\xff\xd8\xffx\xff\xd9"

        provider = SimpleNamespace(generate=AsyncMock(side_effect=generate))
        llm = SimpleNamespace(rewrite_image_prompt=AsyncMock(return_value="draw"))
        service = ImageGeneration(provider, self.db, llm)
        self.assertTrue(service.start(self.message, "трамвай"))
        await asyncio.wait_for(started.wait(), 1)
        self.assertFalse(service.start(self.message, "ещё"))
        await service.close()
        self.assertIsNone(service._task)
        self.assertEqual(len(calls), 1)
        self.assertFalse(service.start(self.message, "после close"))
        await asyncio.sleep(0)
        self.assertEqual(len(calls), 1)
        self.message.reply_photo.assert_not_awaited()

    async def test_close_before_start_blocks_new_job(self):
        provider = SimpleNamespace(generate=AsyncMock())
        llm = SimpleNamespace(rewrite_image_prompt=AsyncMock())
        service = ImageGeneration(provider, self.db, llm)
        await service.close()
        self.assertFalse(service.start(self.message, "трамвай"))
        await asyncio.sleep(0)
        provider.generate.assert_not_awaited()
