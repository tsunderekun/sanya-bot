import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from aiogram.enums import ChatType

from sanya.handlers import model_switch
from sanya.llm import Ollama


class FakeLLM:
    def __init__(self):
        self.model = "sanya-huihui:latest"

    async def list_models(self):
        return [
            {"name": "sanya-huihui:latest", "size": 3 * 1024**3},
            {"name": "sanya-heretic:q4", "size": 3 * 1024**3},
        ]

    def set_model(self, name):
        self.model = name


def make_message(*, user_id=42, text="/model sanya-heretic:q4", chat_type=ChatType.PRIVATE):
    return SimpleNamespace(
        from_user=SimpleNamespace(id=user_id),
        chat=SimpleNamespace(id=42, type=chat_type),
        text=text,
        reply=AsyncMock(),
        reply_to_message=None,
    )


class ModelSwitchHandlerTests(unittest.IsolatedAsyncioTestCase):
    async def test_owner_switches_and_persists_model(self):
        with tempfile.TemporaryDirectory() as root:
            override = Path(root) / "model_override"
            message = make_message()
            llm = FakeLLM()
            with (
                patch.object(model_switch, "MODEL_SWITCH_ALLOWED_IDS", {42}),
                patch.object(model_switch, "MODEL_OVERRIDE_PATH", override),
                patch.object(model_switch, "MODEL_NAME", "base:latest"),
            ):
                await model_switch.cmd_model(message, llm)
            self.assertEqual(llm.model, "sanya-heretic:q4")
            self.assertEqual(override.read_text(encoding="utf-8"), "sanya-heretic:q4")
        self.assertIn("Модель переключена: sanya-heretic:q4", message.reply.await_args.args[0])
        self.assertIn("Всё ок", message.reply.await_args.args[0])

    async def test_group_chat_is_refused(self):
        llm = FakeLLM()
        message = make_message(chat_type=ChatType.SUPERGROUP)
        with patch.object(model_switch, "MODEL_SWITCH_ALLOWED_IDS", {42}):
            await model_switch.cmd_model(message, llm)
        self.assertEqual(llm.model, "sanya-huihui:latest")
        self.assertIn("только в личке", message.reply.await_args.args[0])

    async def test_non_owner_is_refused(self):
        llm = FakeLLM()
        message = make_message(user_id=7)
        with patch.object(model_switch, "MODEL_SWITCH_ALLOWED_IDS", {42}):
            await model_switch.cmd_model(message, llm)
        self.assertEqual(llm.model, "sanya-huihui:latest")
        self.assertIn("только для владельца", message.reply.await_args.args[0])

    async def test_list_marks_current_model(self):
        llm = FakeLLM()
        message = make_message(text="/model")
        with patch.object(model_switch, "MODEL_SWITCH_ALLOWED_IDS", {42}):
            await model_switch.cmd_model(message, llm)
        text = message.reply.await_args.args[0]
        self.assertIn("sanya-huihui:latest", text)
        self.assertIn("← текущая", text)
        self.assertIn("sanya-heretic:q4", text)
        self.assertEqual(llm.model, "sanya-huihui:latest")

    async def test_default_restores_model_and_removes_override(self):
        with tempfile.TemporaryDirectory() as root:
            override = Path(root) / "model_override"
            override.write_text("sanya-heretic:q4", encoding="utf-8")
            llm = FakeLLM()
            llm.set_model("sanya-heretic:q4")
            message = make_message(text="/model default")
            with (
                patch.object(model_switch, "MODEL_SWITCH_ALLOWED_IDS", {42}),
                patch.object(model_switch, "MODEL_OVERRIDE_PATH", override),
                patch.object(model_switch, "MODEL_NAME", "base:latest"),
            ):
                await model_switch.cmd_model(message, llm)
            self.assertEqual(llm.model, "base:latest")
            self.assertFalse(override.exists())
        self.assertIn("base:latest", message.reply.await_args.args[0])

    async def test_unknown_model_is_rejected(self):
        llm = FakeLLM()
        message = make_message(text="/model nope")
        with patch.object(model_switch, "MODEL_SWITCH_ALLOWED_IDS", {42}):
            await model_switch.cmd_model(message, llm)
        self.assertEqual(llm.model, "sanya-huihui:latest")
        self.assertIn("Нет такой модели", message.reply.await_args.args[0])


class OllamaModelTests(unittest.IsolatedAsyncioTestCase):
    async def test_list_and_generate_use_selected_model(self):
        requests = []

        def server(request):
            if request.url.path.endswith("/api/tags"):
                return httpx.Response(
                    200, json={"models": [{"name": "m1:latest", "size": 1}]}
                )
            requests.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={"message": {"content": "ok"}, "done_reason": "stop"},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(server)) as client:
            llm = Ollama(client)
            self.assertEqual(
                await llm.list_models(), [{"name": "m1:latest", "size": 1}]
            )
            llm.set_model("m1:latest")
            answer = await llm.generate(
                [{"role": "user", "content": "привет"}]
            )

        self.assertEqual(answer, "ok")
        self.assertEqual(requests[0]["model"], "m1:latest")
