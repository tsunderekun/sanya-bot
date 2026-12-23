import json
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from sanya.database import Database
from sanya.intent import Mode, classify_intent
from sanya.llm import Ollama
from sanya.memory import compact_dialogue, fit_prompt
from sanya.repository import Repository
from sanya.services.chat import process_chat_message


def _set_created_at(repo, chat_id, message_id, created_at):
    with repo.connection as conn:
        conn.execute(
            "UPDATE messages SET created_at = ? WHERE chat_id = ? AND message_id = ?",
            (created_at, chat_id, message_id),
        )


def _ago(hours: float) -> str:
    moment = datetime.now(timezone.utc) - timedelta(hours=hours)
    return moment.strftime("%Y-%m-%d %H:%M:%S")


class DialogueContextTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.db = await self.enterAsyncContext(Database(Path(temp) / "context.sqlite"))

    async def user_turn(self, chat, mid, author, content, reply=None):
        await self.db.run(
            Repository.save_message,
            chat,
            mid,
            reply,
            author,
            f"user{author}",
            "user",
            content,
        )

    async def answer(self, chat, ids, question, content):
        await self.db.run(Repository.save_chat_answer, chat, ids, question, 99, content)

    def test_code_word_is_not_a_request_for_source_code(self):
        self.assertIs(classify_intent("Давай", "Какое кодовое слово?"), Mode.CHAT)
        self.assertIs(classify_intent("Write the code phrase on paper"), Mode.CHAT)
        self.assertIs(
            classify_intent("Напиши код на Python для игры с кодовым словом"), Mode.CODE
        )

    async def test_code_word_reply_uses_only_the_targeted_branch_in_chat_mode(self):
        await self.user_turn(-100, 1, 42, "Кодовое слово — медный кактус")
        await self.user_turn(-100, 2, 43, "Кодовое слово — синий чайник")
        await self.answer(-100, [3], 1, "Понял")
        bot_user = SimpleNamespace(id=99, username="ponyeb228_bot")
        message = SimpleNamespace(
            chat=SimpleNamespace(id=-100, type="supergroup"),
            message_id=4,
            from_user=SimpleNamespace(id=43, username="tester"),
            text="Какое кодовое слово было в сообщении, на которое ты ответил?",
            caption=None,
            photo=None,
            sticker=None,
            reply_to_message=SimpleNamespace(
                message_id=3,
                from_user=bot_user,
                text="Понял",
                photo=None,
                sticker=None,
            ),
        )
        bot = SimpleNamespace(get_me=AsyncMock(return_value=bot_user))
        llm = SimpleNamespace(generate=AsyncMock(return_value="Медный кактус"))
        with (
            patch("sanya.services.chat.keep_typing", AsyncMock()),
            patch("sanya.services.chat.ENABLE_WEB_SEARCH", True),
            patch("sanya.services.chat.perform_web_search", AsyncMock()) as search,
            patch(
                "sanya.services.chat.send_burst_messages", AsyncMock(return_value=[5])
            ) as send,
        ):
            await process_chat_message(message, bot, db=self.db, llm=llm)
        prompt = "\n".join(turn["content"] for turn in llm.generate.await_args.args[0])
        self.assertIn("Исходный вопрос: Кодовое слово — медный кактус", prompt)
        self.assertNotIn("синий чайник", prompt)
        self.assertFalse(llm.generate.await_args.kwargs["is_coding_request"])
        self.assertIn(
            "Это вопрос о сказанном в этом диалоге",
            llm.generate.await_args.kwargs["system_prompt"],
        )
        search.assert_not_awaited()
        self.assertEqual(send.await_args.args[3], "Медный кактус")

    async def test_interleaved_users_and_chats_are_isolated_in_model_prompt(self):
        await self.user_turn(-100, 1, 42, "Мой разговор про акварель")
        await self.user_turn(-100, 2, 43, "Чужая тема про турнир")
        await self.answer(-100, [3], 1, "Совет про акварель")
        await self.answer(-100, [4], 2, "Совет про турнир")
        await self.user_turn(-101, 1, 42, "Другая конфа про трамваи")
        await self.user_turn(42, 1, 42, "Личка про велосипед")
        message = SimpleNamespace(
            chat=SimpleNamespace(id=-100, type="supergroup"),
            message_id=5,
            from_user=SimpleNamespace(id=42, username="test"),
            text="Спермер, как продолжить?",
            caption=None,
            photo=None,
            sticker=None,
            reply_to_message=None,
        )
        bot = SimpleNamespace(
            get_me=AsyncMock(
                return_value=SimpleNamespace(id=99, username="ponyeb228_bot")
            )
        )
        llm = SimpleNamespace(
            generate=AsyncMock(return_value="Давай продолжим с наброска")
        )
        with (
            patch("sanya.services.chat.keep_typing", AsyncMock()),
            patch(
                "sanya.services.chat.send_burst_messages", AsyncMock(return_value=[6])
            ),
        ):
            await process_chat_message(message, bot, db=self.db, llm=llm)
        contents = "\n".join(
            turn["content"] for turn in llm.generate.await_args.args[0]
        )
        self.assertIn("Мой разговор про акварель", contents)
        self.assertIn("Совет про акварель", contents)
        self.assertTrue(contents.endswith("[test]: как продолжить?"))
        for unrelated in ("турнир", "трамваи", "велосипед"):
            self.assertNotIn(unrelated, contents)

    async def test_group_author_name_prefers_first_name(self):
        bot_user = SimpleNamespace(id=99, username="ponyeb228_bot")
        message = SimpleNamespace(
            chat=SimpleNamespace(id=-100, type="supergroup"),
            message_id=1,
            from_user=SimpleNamespace(
                id=136, username="Protocol_0136", first_name="Олег"
            ),
            text="Спермер, привет",
            caption=None,
            photo=None,
            sticker=None,
            reply_to_message=None,
        )
        bot = SimpleNamespace(get_me=AsyncMock(return_value=bot_user))
        llm = SimpleNamespace(generate=AsyncMock(return_value="Здарова"))
        with (
            patch("sanya.services.chat.keep_typing", AsyncMock()),
            patch(
                "sanya.services.chat.send_burst_messages", AsyncMock(return_value=[2])
            ),
        ):
            await process_chat_message(message, bot, db=self.db, llm=llm)
        prompt = "\n".join(turn["content"] for turn in llm.generate.await_args.args[0])
        self.assertIn("[Олег]:", prompt)
        self.assertNotIn("Protocol_0136", prompt)
        system_prompt = llm.generate.await_args.kwargs["system_prompt"]
        self.assertNotIn("служебная метка", system_prompt)

    async def test_handle_like_nick_gets_label_guidance(self):
        bot_user = SimpleNamespace(id=99, username="ponyeb228_bot")
        message = SimpleNamespace(
            chat=SimpleNamespace(id=-100, type="supergroup"),
            message_id=1,
            from_user=SimpleNamespace(
                id=136, username="Protocol_0136", first_name="Protocol_0136"
            ),
            text="Спермер, привет",
            caption=None,
            photo=None,
            sticker=None,
            reply_to_message=None,
        )
        bot = SimpleNamespace(get_me=AsyncMock(return_value=bot_user))
        llm = SimpleNamespace(generate=AsyncMock(return_value="Здарова"))
        with (
            patch("sanya.services.chat.keep_typing", AsyncMock()),
            patch(
                "sanya.services.chat.send_burst_messages", AsyncMock(return_value=[2])
            ),
        ):
            await process_chat_message(message, bot, db=self.db, llm=llm)
        prompt = "\n".join(turn["content"] for turn in llm.generate.await_args.args[0])
        self.assertIn("[Protocol_0136]:", prompt)
        system_prompt = llm.generate.await_args.kwargs["system_prompt"]
        self.assertIn("служебная метка", system_prompt)
        self.assertIn("не читай его по буквам", system_prompt.lower())

    async def test_legacy_answer_does_not_enter_personal_timeline(self):
        await self.user_turn(-100, 1, 42, "Старый вопрос")
        await self.db.run(
            Repository.save_message,
            -100,
            2,
            1,
            99,
            "Бот",
            "assistant",
            "Старый смешанный ответ",
        )
        await self.user_turn(-100, 3, 42, "Новый вопрос")
        await self.answer(-100, [4], 3, "Новый ответ")
        rows = await self.db.run(Repository.get_dialogue_rows, -100, 42, 5)
        self.assertEqual(
            [row["content"] for row in rows], ["Новый вопрос", "Новый ответ"]
        )

    async def test_group_timeline_excludes_old_side_chatter_before_bot_turn(self):
        await self.user_turn(-100, 1, 42, "Поищи новые снежные карты")
        await self.user_turn(-100, 2, 42, "Данные на Самсунг перенести")
        await self.user_turn(-100, 3, 42, "А трамплин брать база")
        await self.user_turn(-100, 4, 42, "Саня, че за Витю?")
        await self.answer(-100, [5], 4, "Витя-ПК — старый кореш по железу")
        rows = await self.db.run(Repository.get_dialogue_rows, -100, 42, 6)
        self.assertEqual(
            [row["content"] for row in rows],
            ["Саня, че за Витю?", "Витя-ПК — старый кореш по железу"],
        )

    async def test_group_timeline_keeps_only_three_trailing_unanswered_remarks(self):
        await self.user_turn(-100, 1, 42, "Саня, привет")
        await self.answer(-100, [2], 1, "Здарова")
        for mid, text in enumerate(("Старая болтовня", "Ещё болтовня", "Карты", "Самсунг", "Трамплин"), start=3):
            await self.user_turn(-100, mid, 42, text)
        rows = await self.db.run(Repository.get_dialogue_rows, -100, 42, 8)
        self.assertEqual(
            [row["content"] for row in rows],
            ["Саня, привет", "Здарова", "Карты", "Самсунг", "Трамплин"],
        )

    async def test_private_timeline_keeps_unanswered_statements(self):
        await self.user_turn(42, 1, 42, "Мой любимый фильм — Стиляги")
        rows = await self.db.run(Repository.get_dialogue_rows, 42, 42, 2)
        self.assertEqual([row["content"] for row in rows], ["Мой любимый фильм — Стиляги"])

    async def test_joining_only_loads_ancestors_and_never_merges_timelines(self):
        await self.user_turn(-100, 1, 42, "Отдельный разговор первого")
        await self.user_turn(-100, 2, 43, "Отдельный разговор второго")
        await self.user_turn(-100, 3, 42, "Исходный вопрос")
        await self.answer(-100, [4, 5], 3, "Разбитый ответ")
        await self.user_turn(-100, 6, 43, "Поправка второго", reply=5)
        await self.answer(-100, [7], 6, "Уточнение Сани")
        await self.user_turn(-100, 8, 42, "Соседняя ветка", reply=4)
        await self.answer(-100, [9], 8, "Ответ в соседней ветке")

        async def texts(author, **kwargs):
            rows = await self.db.run(
                Repository.get_dialogue_rows, -100, author, 10, **kwargs
            )
            return [row["content"] for row in rows]

        self.assertEqual(
            await texts(44, reply_to_id=7),
            ["Исходный вопрос", "Разбитый ответ", "Поправка второго", "Уточнение Сани"],
        )
        self.assertEqual(await texts(43), ["Отдельный разговор второго"])
        await self.db.run(Repository.clear_user_data, 42)
        self.assertEqual(await texts(44, reply_to_id=7), [])
        await self.db.run(Repository.clear_history, -100)
        self.assertEqual(await texts(43), [])

    async def test_idle_gap_drops_old_session_from_root_timeline(self):
        await self.user_turn(-100, 1, 42, "Старый вопрос")
        await self.answer(-100, [2], 1, "Старый ответ")
        await self.user_turn(-100, 3, 42, "Новый вопрос")
        await self.answer(-100, [4], 3, "Новый ответ")
        for mid in (1, 2):
            await self.db.run(_set_created_at, -100, mid, _ago(48))
        for mid in (3, 4):
            await self.db.run(_set_created_at, -100, mid, _ago(1))
        with patch("sanya.repository.SESSION_IDLE_HOURS", 6):
            rows = await self.db.run(Repository.get_dialogue_rows, -100, 42, 5)
        self.assertEqual(
            [row["content"] for row in rows], ["Новый вопрос", "Новый ответ"]
        )

    async def test_stale_single_message_does_not_leak_into_new_session(self):
        await self.user_turn(-100, 1, 42, "Вопрос двухдневной давности")
        await self.db.run(_set_created_at, -100, 1, _ago(48))
        with patch("sanya.repository.SESSION_IDLE_HOURS", 6):
            rows = await self.db.run(Repository.get_dialogue_rows, -100, 42, 2)
        self.assertEqual(rows, [])

    async def test_short_gap_keeps_the_whole_dialogue(self):
        await self.user_turn(-100, 1, 42, "Первый вопрос")
        await self.answer(-100, [2], 1, "Первый ответ")
        await self.user_turn(-100, 3, 42, "Второй вопрос")
        await self.answer(-100, [4], 3, "Второй ответ")
        for mid in (1, 2):
            await self.db.run(_set_created_at, -100, mid, _ago(2))
        for mid in (3, 4):
            await self.db.run(_set_created_at, -100, mid, _ago(0.5))
        with patch("sanya.repository.SESSION_IDLE_HOURS", 6):
            rows = await self.db.run(Repository.get_dialogue_rows, -100, 42, 5)
        self.assertEqual(
            [row["content"] for row in rows],
            ["Первый вопрос", "Первый ответ", "Второй вопрос", "Второй ответ"],
        )

    async def test_zero_idle_hours_disables_the_boundary(self):
        await self.user_turn(-100, 1, 42, "Старый вопрос")
        await self.answer(-100, [2], 1, "Старый ответ")
        await self.user_turn(-100, 3, 42, "Новый вопрос")
        await self.answer(-100, [4], 3, "Новый ответ")
        await self.db.run(_set_created_at, -100, 1, "2026-01-01 10:00:00")
        await self.db.run(_set_created_at, -100, 2, "2026-01-01 10:00:00")
        await self.db.run(_set_created_at, -100, 3, "2026-01-01 17:00:00")
        await self.db.run(_set_created_at, -100, 4, "2026-01-01 17:00:00")
        rows = await self.db.run(
            Repository.get_dialogue_rows, -100, 42, 5, idle_hours=0
        )
        self.assertEqual(
            [row["content"] for row in rows],
            ["Старый вопрос", "Старый ответ", "Новый вопрос", "Новый ответ"],
        )

    async def test_idle_boundary_does_not_cut_explicit_reply_chain(self):
        await self.user_turn(-100, 1, 42, "Давний вопрос")
        await self.answer(-100, [2], 1, "Давний ответ")
        await self.db.run(_set_created_at, -100, 1, "2026-01-01 10:00:00")
        await self.db.run(_set_created_at, -100, 2, "2026-01-01 17:00:00")
        with patch("sanya.repository.SESSION_IDLE_HOURS", 6):
            rows = await self.db.run(
                Repository.get_dialogue_rows, -100, 42, 3, reply_to_id=2
            )
        self.assertEqual(
            [row["content"] for row in rows], ["Давний вопрос", "Давний ответ"]
        )

    async def test_compaction_keeps_recent_text_and_uses_only_bounded_history(self):
        def turn(text):
            return {"role": "user", "content": text}

        history = [turn(f"Реплика {i} " + "т" * 580) for i in range(24)]
        history[10] = turn("Важная поправка: дождевик жёлтый, а не синий. " + "т" * 525)
        system = {"role": "system", "content": "с" * 900}
        current = turn("Куда дальше идём?")
        summarize = AsyncMock(return_value="По поправке дождевик жёлтый, а не синий.")
        with patch("sanya.memory.MAX_CONTEXT_CHARS", 14000):
            self.assertEqual(
                await compact_dialogue(history[-3:], system, current, summarize),
                history[-3:],
            )
            summarize.assert_not_awaited()
            result = await compact_dialogue(
                history, system, current, summarize, summary_role="user"
            )
            self.assertEqual(result[0]["role"], "user")
            summarize.assert_awaited_once()
            self.assertTrue(
                any(
                    "Важная поправка" in x["content"]
                    for x in summarize.await_args.args[0]
                )
            )
            self.assertIn("дождевик жёлтый", result[0]["content"])
            self.assertEqual(result[-3:], history[-3:])
            self.assertEqual(
                fit_prompt(system, [*result, current]), [system, *result, current]
            )
            summarize.return_value = "Ещё одна сводка"
            system_summary = await compact_dialogue(
                history, system, current, summarize, summary_role="system"
            )
            self.assertEqual(system_summary[0]["role"], "system")
            summarize.return_value = ""
            fallback = await compact_dialogue(history, system, current, summarize)
            self.assertEqual(fallback, fit_prompt(system, [*history, current])[1:-1])

    async def test_summary_backend_rejects_malformed_and_truncated_output(self):
        async def respond(request):
            payload = json.loads(request.content)
            self.assertFalse(payload["think"])
            self.assertEqual(payload["format"], "json")
            content, reason = next(outputs)
            return httpx.Response(
                200, json={"message": {"content": content}, "done_reason": reason}
            )

        outputs = iter(
            [
                ('{"summary":"Уточнили цвет дождевика"}', "stop"),
                ('{"summary":"Оборванный ответ"}', "length"),
                ("не JSON", "stop"),
            ]
        )
        async with httpx.AsyncClient(transport=httpx.MockTransport(respond)) as client:
            llm = Ollama(client)
            turns = [{"role": "user", "content": "Цвет жёлтый"}]
            self.assertEqual(
                await llm.summarize_dialogue(turns), "Уточнили цвет дождевика"
            )
            self.assertEqual(await llm.summarize_dialogue(turns), "")
            self.assertEqual(await llm.summarize_dialogue(turns), "")

    async def test_reply_to_bot_keeps_earlier_turns_of_same_dialogue(self):
        await self.user_turn(-100, 1, 42, "Кунецка, ты бота перезапускал?")
        await self.answer(-100, [2], 1, "Не я, Саня сам по себе")
        await self.user_turn(-100, 3, 42, "Саня, а ты чё молчишь?")
        await self.answer(-100, [4], 3, "Я тут, просто думал, что вопрос не ко мне")
        await self.user_turn(-100, 5, 42, "Так ты перезапускал или нет?")
        await self.answer(-100, [6], 5, "Не перезапускал, я в тот момент молчал")
        await self.user_turn(-100, 7, 43, "Посторонний разговор про RX 570")
        await self.user_turn(-101, 1, 42, "Другая конфа про трамваи")
        bot_user = SimpleNamespace(id=99, username="ponyeb228_bot")
        message = SimpleNamespace(
            chat=SimpleNamespace(id=-100, type="supergroup"),
            message_id=8,
            from_user=SimpleNamespace(id=42, username="tester"),
            text="А кто тогда?",
            caption=None,
            photo=None,
            sticker=None,
            reply_to_message=SimpleNamespace(
                message_id=6,
                from_user=bot_user,
                text="Не перезапускал, я в тот момент молчал",
                photo=None,
                sticker=None,
            ),
        )
        bot = SimpleNamespace(get_me=AsyncMock(return_value=bot_user))
        llm = SimpleNamespace(generate=AsyncMock(return_value="Не знаю, хз"))
        with (
            patch("sanya.services.chat.keep_typing", AsyncMock()),
            patch(
                "sanya.services.chat.send_burst_messages", AsyncMock(return_value=[9])
            ) as send,
        ):
            await process_chat_message(message, bot, db=self.db, llm=llm)
        turns = llm.generate.await_args.args[0]
        contents = "\n".join(turn["content"] for turn in turns)
        self.assertEqual(
            [turn["role"] for turn in turns],
            ["user", "assistant", "user", "assistant", "user"],
        )
        self.assertIn("бота перезапускал", contents)
        self.assertIn("Не я, Саня сам по себе", contents)
        self.assertIn("вопрос не ко мне", contents)
        self.assertIn("Исходный вопрос: Так ты перезапускал или нет?", contents)
        self.assertIn("Ответ Сани: Не перезапускал", contents)
        self.assertTrue(contents.endswith("[tester]: А кто тогда?"))
        self.assertNotIn("RX 570", contents)
        self.assertNotIn("трамваи", contents)
        self.assertEqual(send.await_args.args[3], "Не знаю, хз")
