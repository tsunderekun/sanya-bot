import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx
from aiogram.enums import ChatType
from aiogram.types import Chat, Message, User

from sanya.database import Database
from sanya.handlers import model_switch
from sanya.handlers.reply_style import settings_view, update_settings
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


def make_query(
    *, user_id=42, data="model:set:sanya-heretic:q4", chat_type=ChatType.PRIVATE
):
    message = SimpleNamespace(
        chat=SimpleNamespace(id=user_id, type=chat_type),
        edit_text=AsyncMock(),
        delete=AsyncMock(return_value=True),
    )
    return SimpleNamespace(
        message=message,
        from_user=SimpleNamespace(id=user_id),
        data=data,
        answer=AsyncMock(),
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

    async def test_panel_lists_models_with_buttons(self):
        llm = FakeLLM()
        message = make_message(text="/model")
        with patch.object(model_switch, "MODEL_SWITCH_ALLOWED_IDS", {42}):
            await model_switch.cmd_model(message, llm)
        args = message.reply.await_args
        self.assertIn("Текущая: sanya-huihui:latest", args.args[0])
        buttons = [
            button
            for row in args.kwargs["reply_markup"].inline_keyboard
            for button in row
        ]
        self.assertIn(
            "model:set:sanya-huihui:latest",
            {button.callback_data for button in buttons},
        )
        self.assertIn(
            "model:set:sanya-heretic:q4",
            {button.callback_data for button in buttons},
        )
        self.assertIn("model:reset", {button.callback_data for button in buttons})
        self.assertIn(
            "✓ sanya-huihui:latest", {button.text for button in buttons}
        )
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

    async def test_callback_switches_and_persists_model(self):
        with tempfile.TemporaryDirectory() as root:
            override = Path(root) / "model_override"
            llm = FakeLLM()
            query = make_query(data="model:set:sanya-heretic:q4")
            with (
                patch.object(model_switch, "MODEL_SWITCH_ALLOWED_IDS", {42}),
                patch.object(model_switch, "MODEL_OVERRIDE_PATH", override),
            ):
                await model_switch.cb_model(query, llm)
            self.assertEqual(llm.model, "sanya-heretic:q4")
            self.assertEqual(override.read_text(encoding="utf-8"), "sanya-heretic:q4")
        query.answer.assert_awaited_once()
        self.assertIn(
            "Модель переключена: sanya-heretic:q4",
            query.answer.await_args.args[0],
        )
        self.assertTrue(query.answer.await_args.kwargs["show_alert"])
        query.message.edit_text.assert_awaited_once()
        self.assertIn(
            "Текущая: sanya-heretic:q4",
            query.message.edit_text.await_args.args[0],
        )

    async def test_callback_is_refused_for_non_owner(self):
        llm = FakeLLM()
        query = make_query(user_id=7, data="model:set:sanya-heretic:q4")
        with patch.object(model_switch, "MODEL_SWITCH_ALLOWED_IDS", {42}):
            await model_switch.cb_model(query, llm)
        self.assertEqual(llm.model, "sanya-huihui:latest")
        query.message.edit_text.assert_not_awaited()
        self.assertTrue(query.answer.await_args.kwargs["show_alert"])

    async def test_callback_reset_restores_default_and_removes_override(self):
        with tempfile.TemporaryDirectory() as root:
            override = Path(root) / "model_override"
            override.write_text("sanya-heretic:q4", encoding="utf-8")
            llm = FakeLLM()
            llm.set_model("sanya-heretic:q4")
            query = make_query(data="model:reset")
            with (
                patch.object(model_switch, "MODEL_SWITCH_ALLOWED_IDS", {42}),
                patch.object(model_switch, "MODEL_OVERRIDE_PATH", override),
                patch.object(model_switch, "MODEL_NAME", "base:latest"),
            ):
                await model_switch.cb_model(query, llm)
            self.assertEqual(llm.model, "base:latest")
            self.assertFalse(override.exists())
        self.assertIn(
            "base:latest", query.answer.await_args.args[0]
        )


class ModelSwitchRegressionTests(unittest.IsolatedAsyncioTestCase):
    async def test_callback_uses_name_when_model_order_changes(self):
        class ReorderedLLM(FakeLLM):
            async def list_models(self):
                return [
                    {"name": "sanya-heretic:q4", "size": 1},
                    {"name": "sanya-huihui:latest", "size": 1},
                ]

        with tempfile.TemporaryDirectory() as root:
            override = Path(root) / "model_override"
            llm = ReorderedLLM()
            query = make_query(data="model:set:sanya-heretic:q4")
            with (
                patch.object(model_switch, "MODEL_SWITCH_ALLOWED_IDS", {42}),
                patch.object(model_switch, "MODEL_OVERRIDE_PATH", override),
            ):
                await model_switch.cb_model(query, llm)
            self.assertEqual(llm.model, "sanya-heretic:q4")
            self.assertIn(
                "Модель переключена: sanya-heretic:q4",
                query.answer.await_args.args[0],
            )

    async def test_long_model_name_uses_short_callback_token(self):
        name = "x" * 80
        models = [{"name": name, "size": 1}]
        keyboard = model_switch._panel_keyboard(models, name)
        button_data = keyboard.inline_keyboard[0][0].callback_data
        self.assertLessEqual(len(button_data.encode("utf-8")), 64)
        self.assertTrue(button_data.startswith("model:set:~"))
        payload = button_data.removeprefix("model:set:")
        self.assertEqual(
            model_switch._resolve_callback_model(payload, [name]), name
        )

    async def test_unavailable_models_keep_panel_keyboard(self):
        class DownLLM(FakeLLM):
            async def list_models(self):
                raise RuntimeError("down")

        query = make_query(data="model:refresh")
        query.message.reply_markup = SimpleNamespace(inline_keyboard=[])
        with patch.object(model_switch, "MODEL_SWITCH_ALLOWED_IDS", {42}):
            await model_switch.cb_model(query, DownLLM())
        query.message.edit_text.assert_not_awaited()
        self.assertTrue(query.answer.await_args.kwargs["show_alert"])

    async def test_clear_override_failure_is_reported(self):
        llm = FakeLLM()
        message = make_message(text="/model default")
        with (
            patch.object(model_switch, "MODEL_SWITCH_ALLOWED_IDS", {42}),
            patch.object(model_switch, "MODEL_NAME", "base:latest"),
            patch.object(model_switch, "_clear_override", return_value=False),
        ):
            await model_switch.cmd_model(message, llm)
        self.assertIn("не смог удалить", message.reply.await_args.args[0])


class SettingsIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_settings_offers_model_button_only_in_owner_private(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "settings.db") as db:
                with patch(
                    "sanya.handlers.reply_style.MODEL_SWITCH_ALLOWED_IDS", {42}
                ):
                    _, owner_menu = await settings_view(db, 42, "all")
                    _, group_menu = await settings_view(db, -100, "all")
        owner = {
            button.callback_data
            for row in owner_menu.inline_keyboard
            for button in row
        }
        group = {
            button.callback_data
            for row in group_menu.inline_keyboard
            for button in row
        }
        self.assertIn("settings:model", owner)
        self.assertNotIn("settings:model", group)

    async def test_settings_model_button_opens_panel(self):
        message = Message(
            message_id=1,
            date=datetime.now(timezone.utc),
            chat=Chat(id=42, type="private"),
        )
        query = SimpleNamespace(
            message=message,
            from_user=User(id=42, is_bot=False, first_name="Owner"),
            data="settings:model",
            answer=AsyncMock(),
        )
        llm = FakeLLM()
        with (
            patch(
                "sanya.handlers.reply_style.MODEL_SWITCH_ALLOWED_IDS", {42}
            ),
            patch.object(Message, "edit_text", AsyncMock()) as edit,
        ):
            await update_settings(query, None, llm)
        edit.assert_awaited_once()
        self.assertIn("Текущая: sanya-huihui:latest", edit.await_args.args[0])
        self.assertTrue(query.answer.await_args.kwargs.get("show_alert") is not True)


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
