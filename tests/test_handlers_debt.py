import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramAPIError
from aiogram.types import Chat, ForceReply, Message, User

from sanya.database import Database
from sanya.handlers import sayby
from sanya.handlers.help_pages import PAGES, help_page, keyboard
from sanya.handlers.lore_panel import (
    CHAT_INPUT,
    PREFIX,
    is_lore_panel_reply,
    lore_panel_button,
    save_lore_panel_reply,
)
from sanya.handlers.vocabulary import (
    ADD_PROMPT,
    UNKNOWN_STATUS,
    WORD_STATUS,
    _word_id,
    dictionary_button,
    dictionary_reply,
    dictionary_view,
    is_dictionary_reply,
)
from sanya.intent import Mode
from sanya.lore import INITIAL_CHATS_LORE, INITIAL_KENTS_PROFILES
from sanya.repository import Repository


class VocabularyDebtTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = await self.enterAsyncContext(Database(Path(directory) / "words.db"))

    def message(
        self,
        *,
        text=None,
        caption=None,
        chat_type="private",
        chat_id=42,
        user_id=42,
        is_bot=False,
        date=None,
        parent=None,
    ):
        return SimpleNamespace(
            text=text,
            caption=caption,
            chat=SimpleNamespace(id=chat_id, type=chat_type),
            from_user=SimpleNamespace(id=user_id, is_bot=is_bot),
            date=date,
            reply_to_message=parent,
            reply=AsyncMock(),
        )

    async def test_dictionary_reply_requires_equals_and_admin_in_groups(self):
        message = self.message(text="слово без равно")
        await dictionary_reply(message, self.db)
        self.assertIn("Нужен формат", message.reply.await_args.args[0])
        self.assertEqual(await self.db.run(Repository.list_chat_words, 42), [])

        group_message = self.message(
            text="слово = значение", chat_type="supergroup", chat_id=-100
        )
        with patch(
            "sanya.handlers.vocabulary.check_is_admin",
            AsyncMock(return_value=False),
        ) as admin:
            await dictionary_reply(group_message, self.db)
        admin.assert_awaited_once()
        self.assertIn("только админы", group_message.reply.await_args.args[0])
        self.assertEqual(await self.db.run(Repository.list_chat_words, -100), [])

    async def test_dictionary_reply_statuses_and_unknown_fallback(self):
        cases = [
            ("Пылеплюй = шумный вентилятор", WORD_STATUS["added"]),
            ("Пылеплюй = другое", WORD_STATUS["exists"]),
            ("Слойпер = другое", WORD_STATUS["builtin"]),
            ("x" * 41 + " = значение", WORD_STATUS["invalid"]),
        ]
        for text, expected in cases:
            message = self.message(text=text)
            await dictionary_reply(message, self.db)
            self.assertEqual(message.reply.await_args.args[0], expected)
        with patch.object(
            Repository, "add_chat_word", lambda self, *args: "unexpected"
        ):
            message = self.message(text="новое = значение")
            await dictionary_reply(message, self.db)
        self.assertEqual(message.reply.await_args.args[0], UNKNOWN_STATUS)

    async def test_dictionary_reply_accepts_caption_and_rejects_stale_prompt(self):
        now = datetime.now(timezone.utc)
        bot = SimpleNamespace(id=99)
        parent = SimpleNamespace(
            text=ADD_PROMPT,
            from_user=bot,
            chat=SimpleNamespace(id=42),
            date=now,
            reply_markup=ForceReply(force_reply=True),
        )
        message = self.message(caption="капс = подпись", date=now, parent=parent)
        self.assertTrue(is_dictionary_reply(message, bot))
        await dictionary_reply(message, self.db)
        rows = await self.db.run(Repository.list_chat_words, 42)
        self.assertEqual(
            [(row["word"], row["meaning"]) for row in rows],
            [("капс", "подпись")],
        )

        bad = self.message(caption="без равно", date=now, parent=parent)
        await dictionary_reply(bad, self.db)
        self.assertIn("Нужен формат", bad.reply.await_args.args[0])

        old_parent = SimpleNamespace(
            text=ADD_PROMPT,
            from_user=bot,
            chat=SimpleNamespace(id=42),
            date=now - timedelta(hours=2),
            reply_markup=ForceReply(force_reply=True),
        )
        stale = self.message(text="старое = значение", date=now, parent=old_parent)
        self.assertFalse(is_dictionary_reply(stale, bot))

        wrong_markup = SimpleNamespace(
            text=ADD_PROMPT,
            from_user=bot,
            chat=SimpleNamespace(id=42),
            date=now,
            reply_markup=SimpleNamespace(force_reply=False),
        )
        self.assertFalse(
            is_dictionary_reply(
                self.message(text="x = y", date=now, parent=wrong_markup), bot
            )
        )

        other_chat = SimpleNamespace(
            text=ADD_PROMPT,
            from_user=bot,
            chat=SimpleNamespace(id=43),
            date=now,
            reply_markup=ForceReply(force_reply=True),
        )
        self.assertFalse(
            is_dictionary_reply(
                self.message(text="x = y", date=now, parent=other_chat), bot
            )
        )

    async def test_dictionary_view_paginates_and_clamps_negative_page(self):
        for suffix in "абвгдеж":
            await self.db.run(
                Repository.add_chat_word, 42, f"слово{suffix}", "значение"
            )
        first_text, first_kb = await dictionary_view(self.db, 42, 0)
        self.assertTrue(first_text.startswith("Словарь · 1/"))
        first_buttons = {
            button.text: button.callback_data
            for row in first_kb.inline_keyboard
            for button in row
        }
        self.assertNotIn("Назад", first_buttons)
        self.assertEqual(first_buttons["Дальше"], "settings:dict:1")

        last_text, last_kb = await dictionary_view(self.db, 42, 999)
        last_buttons = {
            button.text for row in last_kb.inline_keyboard for button in row
        }
        self.assertNotIn("Дальше", last_buttons)
        self.assertIn("Назад", last_buttons)
        self.assertIn("словоа", last_text)

        negative_text, negative_kb = await dictionary_view(self.db, 42, -1)
        self.assertEqual(negative_text, first_text)
        self.assertEqual(
            [
                [button.callback_data for button in row]
                for row in negative_kb.inline_keyboard
            ],
            [
                [button.callback_data for button in row]
                for row in first_kb.inline_keyboard
            ],
        )

    async def test_dictionary_button_paginates_and_rejects_bad_pages(self):
        for suffix in "абвгдеж":
            await self.db.run(
                Repository.add_chat_word, 42, f"слово{suffix}", "значение"
            )
        bot = User(id=99, is_bot=True, first_name="Bot")
        msg = Message(
            message_id=1,
            date=datetime.now(timezone.utc),
            chat=Chat(id=42, type="private"),
            from_user=bot,
            text="Словарь",
        )
        query = SimpleNamespace(
            message=msg,
            from_user=User(id=42, is_bot=False, first_name="Test"),
            data="settings:word:page:1",
            answer=AsyncMock(),
        )
        with patch.object(Message, "edit_text", AsyncMock()) as edit:
            await dictionary_button(query, self.db)
            self.assertEqual(edit.await_args.args[0], "Что удалить? Страница 2")
            labels = [
                button.text
                for row in edit.await_args.kwargs["reply_markup"].inline_keyboard
                for button in row
            ]
            self.assertIn("Назад", labels)
            self.assertNotIn("Дальше", labels)
            self.assertIn("словоа", labels)

            query.data = "settings:word:page:999"
            await dictionary_button(query, self.db)
            self.assertEqual(edit.await_args.args[0], "Что удалить? Страница 2")

            query.answer.reset_mock()
            query.data = "settings:word:page:-1"
            await dictionary_button(query, self.db)
            self.assertTrue(query.answer.await_args.kwargs["show_alert"])
            self.assertIn("Запись уже изменилась", query.answer.await_args.args[0])

            query.answer.reset_mock()
            query.data = "settings:word:pick:" + "0" * 24
            await dictionary_button(query, self.db)
            self.assertTrue(query.answer.await_args.kwargs["show_alert"])
            self.assertIn("Запись уже изменилась", query.answer.await_args.args[0])
            self.assertEqual(
                len(await self.db.run(Repository.list_chat_words, 42)), 7
            )

    async def test_dictionary_button_rejects_word_id_after_meaning_changed(self):
        await self.db.run(Repository.add_chat_word, 42, "пылеплюй", "старое")
        row = (await self.db.run(Repository.list_chat_words, 42))[0]
        old_id = _word_id(row)
        await self.db.run(Repository.delete_chat_word, 42, "пылеплюй")
        await self.db.run(Repository.add_chat_word, 42, "пылеплюй", "новое")
        bot = User(id=99, is_bot=True, first_name="Bot")
        msg = Message(
            message_id=1,
            date=datetime.now(timezone.utc),
            chat=Chat(id=42, type="private"),
            from_user=bot,
            text="Словарь",
        )
        query = SimpleNamespace(
            message=msg,
            from_user=User(id=42, is_bot=False, first_name="Test"),
            data=f"settings:word:confirm:{old_id}",
            answer=AsyncMock(),
        )
        with patch.object(Message, "edit_text", AsyncMock()) as edit:
            await dictionary_button(query, self.db)
        self.assertTrue(query.answer.await_args.kwargs["show_alert"])
        self.assertIn("Запись уже изменилась", query.answer.await_args.args[0])
        edit.assert_not_awaited()
        self.assertEqual(
            len(await self.db.run(Repository.list_chat_words, 42)), 1
        )


class HelpPagesDebtTests(unittest.IsolatedAsyncioTestCase):
    def test_keyboard_numbers_and_edge_navigation(self):
        keys = list(PAGES)
        self.assertEqual(len(keys), 6)
        for index, key in enumerate(keys):
            self.assertIn(f"{index + 1}/{len(keys)}", PAGES[key][0])

        start_nav = keyboard("start").inline_keyboard[2]
        self.assertEqual(
            [button.callback_data for button in start_nav],
            ["settings:page:start", "settings:page:start", "settings:page:chat"],
        )
        self.assertEqual(start_nav[1].text, "1/6")

        last_nav = keyboard("stickers").inline_keyboard[2]
        self.assertEqual(
            [button.callback_data for button in last_nav],
            [
                "settings:page:memory",
                "settings:page:stickers",
                "settings:page:stickers",
            ],
        )
        self.assertEqual(last_nav[1].text, "6/6")

        middle_nav = keyboard("tools").inline_keyboard[2]
        self.assertEqual(
            [button.callback_data for button in middle_nav],
            ["settings:page:search", "settings:page:tools", "settings:page:memory"],
        )
        self.assertEqual(middle_nav[1].text, "4/6")

    async def test_help_page_rejects_missing_edit_text_and_invalid_page(self):
        missing = SimpleNamespace(
            data="settings:page:start",
            message=SimpleNamespace(),
            answer=AsyncMock(),
        )
        await help_page(missing)
        missing.answer.assert_awaited_once_with("Страница справки устарела")

        no_message = SimpleNamespace(
            data="settings:page:start", message=None, answer=AsyncMock()
        )
        await help_page(no_message)
        no_message.answer.assert_awaited_once_with("Страница справки устарела")

        edit = AsyncMock()
        invalid = SimpleNamespace(
            data="settings:page:missing",
            message=SimpleNamespace(edit_text=edit),
            answer=AsyncMock(),
        )
        await help_page(invalid)
        invalid.answer.assert_awaited_once_with("Страница справки устарела")
        edit.assert_not_awaited()

    async def test_help_page_generic_telegram_error_is_logged(self):
        message = SimpleNamespace(edit_text=AsyncMock())
        message.edit_text.side_effect = TelegramAPIError(
            method=SimpleNamespace(method="editMessageText"),
            message="Bad Gateway",
        )
        query = SimpleNamespace(
            data="settings:page:chat", message=message, answer=AsyncMock()
        )
        with self.assertLogs("sanya.handlers.help_pages", level="WARNING"):
            await help_page(query)
        query.answer.assert_awaited_once()
        message.edit_text.assert_awaited_once()


class LorePanelDebtTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = await self.enterAsyncContext(Database(Path(directory) / "lore.db"))
        self.chat = Chat(id=-10042, type="supergroup", title="Test")
        self.user = User(id=22, is_bot=False, first_name="Test")
        self.bot = User(id=23, is_bot=True, first_name="Bot")
        self.admin = self.enterContext(
            patch(
                "sanya.handlers.lore_panel.check_is_admin",
                AsyncMock(return_value=True),
            )
        )
        self.reply = self.enterContext(patch.object(Message, "reply", AsyncMock()))
        self.edit = self.enterContext(patch.object(Message, "edit_text", AsyncMock()))

    def message(self, text, *, author=None, parent=None, chat=None, caption=None):
        return Message(
            message_id=10 if parent is None else 11,
            date=datetime.now(timezone.utc),
            chat=chat or self.chat,
            from_user=author or self.user,
            text=text,
            caption=caption,
            reply_to_message=parent,
        )

    async def click(self, data, *, chat=None, actor=None):
        query = SimpleNamespace(
            message=self.message("Меню", author=self.bot, chat=chat),
            from_user=actor or self.user,
            data=PREFIX + data,
            answer=AsyncMock(),
        )
        await lore_panel_button(query, self.db)
        return query

    async def test_stale_restore_keeps_existing_chat_and_kent_facts(self):
        chat_id = next(iter(INITIAL_CHATS_LORE))
        chat = Chat(id=chat_id, type="supergroup", title="Initial")
        await self.db.run(
            Repository.add_chat_lore_entry, chat_id, "Initial", "Ручной факт", 0
        )
        before = await self.db.run(Repository.get_chat_lore_entries, chat_id)
        with patch.object(
            Repository, "restore_single_chat_lore", return_value=True
        ) as restore:
            query = await self.click("restore:0:0", chat=chat)
        restore.assert_not_called()
        self.assertEqual(query.answer.await_args.args[0], "Факты уже есть.")
        facts = await self.db.run(Repository.get_chat_lore_entries, chat_id)
        self.assertEqual(
            [row["content"] for row in facts],
            [row["content"] for row in before],
        )
        self.assertIn("Ручной факт", [row["content"] for row in facts])

        kent_id = next(iter(INITIAL_KENTS_PROFILES))
        await self.db.run(
            Repository.add_kent_fact_entry, kent_id, "Ручной факт о кенте"
        )
        with patch.object(
            Repository, "restore_single_kent", return_value=True
        ) as restore:
            query = await self.click(f"restore:{kent_id}:0")
        restore.assert_not_called()
        self.assertEqual(query.answer.await_args.args[0], "Факты уже есть.")

    async def test_caption_reply_saves_lore_fact(self):
        await self.click("add:0:0")
        prompt = self.reply.await_args.args[0]
        self.assertEqual(prompt, CHAT_INPUT)
        parent = self.message(prompt, author=self.bot)
        msg = self.message(None, parent=parent, caption="Факт из подписи")
        self.assertTrue(is_lore_panel_reply(msg, self.bot))
        with patch.object(Message, "delete", AsyncMock(return_value=True)):
            await save_lore_panel_reply(msg, self.db)
        facts = await self.db.run(Repository.get_chat_lore_entries, self.chat.id)
        self.assertEqual([row["content"] for row in facts], ["Факт из подписи"])

    async def test_admin_check_runs_at_most_once_per_click(self):
        for target in (0, self.user.id):
            actions = (
                "list:0:0",
                f"view:{target}:0",
                f"add:{target}:0",
                f"delete:{target}:0",
                f"pick:{target}:1",
                f"confirm:{target}:1",
                f"read:{target}:1",
                f"restore:{target}:0",
                f"wipe:{target}:0",
                f"wipeconfirm:{target}:0",
            )
            for action in actions:
                self.admin.reset_mock()
                query = await self.click(action)
                self.assertEqual(self.admin.await_count, 1, action)
                query.answer.assert_awaited()

    async def test_edit_api_error_is_swallowed(self):
        self.edit.side_effect = TelegramAPIError(
            method=SimpleNamespace(method="editMessageText"),
            message="Bad Request: message to edit not found",
        )
        with self.assertLogs(level="WARNING"):
            query = await self.click("view:0:0")
        query.answer.assert_awaited()


class SayByDebtTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        directory = self.enterContext(tempfile.TemporaryDirectory())
        self.db = await self.enterAsyncContext(Database(Path(directory) / "sayby.db"))
        await self.db.run(
            Repository.set_persona_notes, 123, "Любит пиво", "kent", "Кент"
        )

    def message(self, *, text="/sayby @kent привет", user_id=42, reply=None):
        return SimpleNamespace(
            from_user=SimpleNamespace(id=user_id, is_bot=False),
            chat=SimpleNamespace(id=-100, type="supergroup"),
            text=text,
            caption=None,
            message_id=1,
            reply_to_message=reply,
            reply=AsyncMock(),
        )

    async def test_askby_generation_error_replies_failure_once(self):
        message = self.message(text="/askby @kent че как?")
        llm = SimpleNamespace(
            generate=AsyncMock(side_effect=RuntimeError("ollama down"))
        )
        send = AsyncMock()
        with (
            patch.object(sayby, "SAYBY_ALLOWED_IDS", {42}),
            patch.object(sayby, "send_burst_messages", send),
            self.assertLogs("sanya.handlers.sayby", "ERROR"),
        ):
            await sayby.cmd_askby(message, SimpleNamespace(), self.db, llm)
            await sayby.wait_pending()
        send.assert_not_awaited()
        message.reply.assert_awaited_once()
        self.assertIn(sayby._ASK_FAILURE, message.reply.await_args.args[0])

    async def test_askby_delivery_error_replies_failure_once(self):
        message = self.message(text="/askby @kent че как?")
        llm = SimpleNamespace(generate=AsyncMock(return_value="Ответ"))
        send = AsyncMock(side_effect=RuntimeError("telegram down"))
        with (
            patch.object(sayby, "SAYBY_ALLOWED_IDS", {42}),
            patch.object(sayby, "send_burst_messages", send),
            self.assertLogs("sanya.handlers.sayby", "WARNING"),
        ):
            await sayby.cmd_askby(message, SimpleNamespace(), self.db, llm)
            await sayby.wait_pending()
        send.assert_awaited_once()
        message.reply.assert_awaited_once()
        self.assertIn(sayby._ASK_FAILURE, message.reply.await_args.args[0])

    async def test_askby_empty_answer_replies_failure_without_sending(self):
        message = self.message(text="/askby @kent че как?")
        llm = SimpleNamespace(generate=AsyncMock(return_value="   "))
        send = AsyncMock()
        with (
            patch.object(sayby, "SAYBY_ALLOWED_IDS", {42}),
            patch.object(sayby, "send_burst_messages", send),
        ):
            await sayby.cmd_askby(message, SimpleNamespace(), self.db, llm)
            await sayby.wait_pending()
        send.assert_not_awaited()
        message.reply.assert_awaited_once()
        self.assertIn(sayby._ASK_FAILURE, message.reply.await_args.args[0])

    async def test_askby_downgrades_code_and_prompt_to_chat(self):
        for mode in (Mode.CODE, Mode.PROMPT):
            message = self.message(text="/askby @kent напиши код")
            llm = SimpleNamespace(generate=AsyncMock(return_value="Ответ"))
            send = AsyncMock()
            with (
                patch.object(sayby, "SAYBY_ALLOWED_IDS", {42}),
                patch.object(sayby, "classify_intent", return_value=mode),
                patch.object(
                    sayby,
                    "build_system_prompt",
                    wraps=sayby.build_system_prompt,
                ) as build,
                patch.object(sayby, "send_burst_messages", send),
            ):
                await sayby.cmd_askby(message, SimpleNamespace(), self.db, llm)
                await sayby.wait_pending()
            self.assertIs(build.call_args.args[0], Mode.CHAT)
            self.assertIs(llm.generate.await_args.kwargs["is_detailed_request"], False)
            self.assertIs(send.await_args.kwargs["is_detailed"], False)

    async def test_askby_reply_branch_uses_text_caption_and_author(self):
        reply = SimpleNamespace(text="Как дела?", caption=None, from_user=None)
        message = self.message(text="/askby @kent", reply=reply)
        llm = SimpleNamespace(generate=AsyncMock(return_value="Ответ"))
        with (
            patch.object(sayby, "SAYBY_ALLOWED_IDS", {42}),
            patch.object(sayby, "send_burst_messages", AsyncMock()),
        ):
            await sayby.cmd_askby(message, SimpleNamespace(), self.db, llm)
            await sayby.wait_pending()
        self.assertEqual(llm.generate.await_args.args[0][0]["content"], "Как дела?")

        reply = SimpleNamespace(text=None, caption="Из подписи", from_user=None)
        message = self.message(text="/askby @kent", reply=reply)
        llm.generate.reset_mock()
        with (
            patch.object(sayby, "SAYBY_ALLOWED_IDS", {42}),
            patch.object(sayby, "send_burst_messages", AsyncMock()),
        ):
            await sayby.cmd_askby(message, SimpleNamespace(), self.db, llm)
            await sayby.wait_pending()
        self.assertEqual(llm.generate.await_args.args[0][0]["content"], "Из подписи")

        reply = SimpleNamespace(
            text="Чужое",
            caption=None,
            from_user=SimpleNamespace(id=999, username=None, first_name=None),
        )
        message = self.message(text="/askby @kent", reply=reply)
        llm.generate.reset_mock()
        with (
            patch.object(sayby, "SAYBY_ALLOWED_IDS", {42}),
            patch.object(sayby, "send_burst_messages", AsyncMock()),
        ):
            await sayby.cmd_askby(message, SimpleNamespace(), self.db, llm)
            await sayby.wait_pending()
        llm.generate.assert_not_awaited()
        self.assertIn("Что спросить", message.reply.await_args.args[0])

    async def test_sayby_escapes_name_and_answer_html(self):
        await self.db.run(
            Repository.set_persona_notes,
            123,
            "Лор",
            "kent",
            '<Кент & "Ко">',
        )
        message = self.message(text="/sayby @kent привет")
        llm = SimpleNamespace(generate=AsyncMock(return_value="1 < 2 & 3 > 2"))
        with patch.object(sayby, "SAYBY_ALLOWED_IDS", {42}):
            await sayby.cmd_sayby(message, self.db, llm)
            await sayby.wait_pending()
        reply = message.reply.await_args
        self.assertEqual(reply.kwargs["parse_mode"], "HTML")
        self.assertIn("&lt;Кент &amp; &quot;Ко&quot;&gt;", reply.args[0])
        self.assertIn("1 &lt; 2 &amp; 3 &gt; 2", reply.args[0])
        self.assertIn("tg://user?id=123", reply.args[0])
        self.assertNotIn("<Кент", reply.args[0])


if __name__ == "__main__":
    unittest.main()
