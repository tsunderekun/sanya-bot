import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, MagicMock, patch

import httpx

from sanya.database import Database
from sanya.intent import Mode
from sanya.llm import Ollama
from sanya.services.chat import process_chat_message
from sanya.services.render import (
    TYPED_OUTPUT_SCHEMA,
    TypedOutput,
    clean_response,
    parse_typed_output,
)
from sanya.services.telegram import send_burst_messages as real_send_burst_messages


def _turn(text, role="user"):
    return {"role": role, "content": text}


def _typed(text="", sticker="", reaction="", end=True):
    return json.dumps(
        {"text": text, "sticker": sticker, "reaction": reaction, "end": end},
        ensure_ascii=False,
    )


class OllamaSchemaTests(unittest.IsolatedAsyncioTestCase):
    async def test_format_is_sent_only_with_response_schema(self):
        requests = []

        def server(request):
            requests.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "message": {"content": _typed("ок")},
                    "done_reason": "stop",
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(server)) as client:
            llm = Ollama(client)
            with patch("sanya.llm.ENABLE_THINKING", False):
                await llm.generate([_turn("привет")])
                await llm.generate(
                    [_turn("привет")], response_schema=TYPED_OUTPUT_SCHEMA
                )

        self.assertEqual(len(requests), 2)
        self.assertNotIn("format", requests[0])
        self.assertEqual(requests[1]["format"], TYPED_OUTPUT_SCHEMA)
        self.assertEqual(
            requests[1]["format"]["required"],
            ["text", "sticker", "reaction", "end"],
        )


class TypedParsingTests(unittest.TestCase):
    def test_valid_text_sticker_and_reaction(self):
        parsed = parse_typed_output(_typed("Привет", "😁", "🔥"))

        self.assertEqual(parsed, TypedOutput("Привет", "😁", "🔥"))

    def test_empty_text_with_sticker_is_valid(self):
        parsed = parse_typed_output(_typed("", "😁"))

        self.assertEqual(parsed, TypedOutput("", "😁", None))

    def test_invalid_json_falls_back(self):
        self.assertIsNone(parse_typed_output("не json"))
        self.assertIsNone(parse_typed_output("```json\n{}\n```"))

    def test_missing_key_falls_back(self):
        self.assertIsNone(
            parse_typed_output(
                json.dumps({"text": "ок", "sticker": "", "reaction": ""})
            )
        )

    def test_wrong_types_fall_back(self):
        for payload in (
            {"text": 1, "sticker": "", "reaction": "", "end": True},
            {"text": "ок", "sticker": None, "reaction": "", "end": True},
            {"text": "ок", "sticker": "", "reaction": "", "end": "true"},
        ):
            with self.subTest(payload=payload):
                self.assertIsNone(parse_typed_output(json.dumps(payload)))

    def test_invalid_json_keeps_tag_parser_result(self):
        raw = "[стикер: 😁]\nПривет"
        parsed = parse_typed_output(raw)

        self.assertIsNone(parsed)
        self.assertEqual(clean_response(raw, Mode.CHAT), ("Привет", "😁", True))


class TypedChatDeliveryTests(unittest.IsolatedAsyncioTestCase):
    def _message(self, text):
        return NS(
            text=text,
            message_id=10,
            chat=NS(id=42, type="private"),
            from_user=NS(id=42, username="reader", first_name="Reader"),
            photo=None,
            caption=None,
            sticker=None,
            reply_to_message=None,
            react=AsyncMock(),
        )

    def _bot(self):
        return NS(
            get_me=AsyncMock(return_value=NS(id=9, username="ponyeb228_bot")),
            send_message=AsyncMock(),
        )

    async def _run(
        self, raw, *, typed=True, text="ну и денёк", patch_burst=True, safe=False
    ):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "typed.db"
        message = self._message(text)
        bot = self._bot()
        if isinstance(raw, list):
            llm = NS(generate=AsyncMock(side_effect=raw))
        else:
            llm = NS(generate=AsyncMock(return_value=raw))
        send_sticker = AsyncMock(return_value=True)
        automatic = MagicMock(return_value=True)
        send_burst = (
            AsyncMock(return_value=[101])
            if patch_burst
            else AsyncMock(wraps=real_send_burst_messages)
        )
        async with Database(path) as db:
            with (
                patch("sanya.services.chat.typed_output_enabled", return_value=typed),
                patch("sanya.services.chat.keep_typing", AsyncMock()),
                patch("sanya.services.chat.send_burst_messages", send_burst),
                patch("sanya.services.chat.send_sanya_sticker", send_sticker),
                patch("sanya.services.chat.automatic_sticker", automatic),
                patch(
                    "sanya.services.chat.safe_mode",
                    AsyncMock(return_value=safe),
                ),
            ):
                await process_chat_message(message, bot, db=db, llm=llm)
        return message, bot, llm, send_sticker, automatic, send_burst

    async def test_safe_mode_empty_typed_reply_retries_as_text(self):
        message, _, llm, send_sticker, _, send_burst = await self._run(
            [_typed("", "😁", ""), "Давай по делу, что случилось?"],
            safe=True,
        )

        self.assertEqual(llm.generate.await_count, 2)
        send_sticker.assert_not_called()
        self.assertEqual(
            send_burst.await_args.args[3], "Давай по делу, что случилось?"
        )

    async def test_typed_sticker_is_explicit_and_bypasses_automatic_sticker(self):
        message, _, llm, send_sticker, automatic, _ = await self._run(
            _typed("Норм всё, чё надо", "😁", "🔥")
        )

        kwargs = llm.generate.await_args.kwargs
        self.assertEqual(kwargs["response_schema"], TYPED_OUTPUT_SCHEMA)
        self.assertIn("JSON-объект", kwargs["system_prompt"])
        send_sticker.assert_awaited_once()
        self.assertEqual(send_sticker.await_args.kwargs["emoji"], "😁")
        automatic.assert_not_called()
        reaction = message.react.await_args.args[0][0]
        self.assertEqual(reaction.emoji, "🔥")

    async def test_typed_text_tag_sticker_is_lifted(self):
        _, _, _, send_sticker, automatic, send_burst = await self._run(
            _typed("Норм всё [стикер: 🤔]", "", "")
        )

        self.assertEqual(send_burst.await_args.args[3], "Норм всё")
        send_sticker.assert_awaited_once()
        self.assertEqual(send_sticker.await_args.kwargs["emoji"], "🤔")
        automatic.assert_not_called()

    async def test_typed_empty_text_sends_only_actions(self):
        message, bot, _, send_sticker, automatic, send_burst = await self._run(
            _typed("", "😁", ""), patch_burst=False
        )

        self.assertEqual(send_burst.await_args.args[3], "")
        bot.send_message.assert_not_awaited()
        send_sticker.assert_awaited_once()
        self.assertEqual(send_sticker.await_args.kwargs["emoji"], "😁")
        automatic.assert_not_called()
        message.react.assert_not_awaited()

    async def test_invalid_json_falls_back_to_text_and_tag_parser(self):
        message, _, llm, send_sticker, automatic, send_burst = await self._run(
            "[стикер: 😁]\nПривет"
        )

        self.assertIn("response_schema", llm.generate.await_args.kwargs)
        self.assertEqual(send_burst.await_args.args[3], "Привет")
        automatic.assert_called_once()
        self.assertEqual(send_sticker.await_args.kwargs["emoji"], "😁")
        message.react.assert_not_awaited()

    async def test_default_disabled_keeps_legacy_behavior(self):
        _, _, llm, send_sticker, automatic, send_burst = await self._run(
            "[стикер: 😁]\nПривет", typed=False
        )

        self.assertNotIn("response_schema", llm.generate.await_args.kwargs)
        self.assertNotIn("JSON-объект", llm.generate.await_args.kwargs["system_prompt"])
        self.assertEqual(send_burst.await_args.args[3], "Привет")
        automatic.assert_called_once()
        self.assertEqual(send_sticker.await_args.kwargs["emoji"], "😁")


if __name__ == "__main__":
    unittest.main()
