import asyncio
import json
import sqlite3
import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sanya.conversation_cues import starts_new_topic
from sanya.database import Database
from sanya.intent import Mode, classify_intent, is_targeted_insult
from sanya.prompts import (
    CHAT_SOCIAL,
    CHAT_TOPIC_GUIDANCE,
    TOPIC_GUIDANCE,
    build_system_prompt,
)
from sanya.reply_style import ChatReplySettings, ReplyStyle
from sanya.repository import Repository
from sanya.schema import initialize
from sanya.services.chat import (
    _build_directives,
    _DirectiveContext,
    process_chat_message,
)
from sanya.services.dialogue_notes import _collect
from sanya.services.render import CHAT_FAILURE_REPLIES, CHAT_FALLBACK
from sanya.services.sale_reply import grounded_sale_reply
from sanya.services.telegram import send_burst_messages as real_send_burst_messages


def _directive_context(**overrides):
    values = dict(
        chat_id=42,
        sender_name="Кент",
        query_text="Привет, как дела?",
        notes=[],
        safe=False,
        mode=Mode.CHAT,
        style=ReplyStyle(),
        settings=ChatReplySettings(),
        voice=None,
        lore_allowed=True,
        lore_question=False,
        lore_requested=False,
        search_query="",
        recall=False,
        insult=False,
        is_proactive=False,
        is_called_by_name=False,
        is_mentioned=False,
        ocr_text="",
        force_gpu_query=None,
        force_search_query=None,
        rofl=False,
        evidence_directive="",
        lexicon_directive="",
    )
    values.update(overrides)
    return _DirectiveContext(**values)


class GeneralChatTests(unittest.TestCase):
    def test_topic_boundary_cues_do_not_include_short_followups(self):
        for text, expected in (
            ("Другой вопрос: как сварить рис?", True),
            ("Что сказал один лифт другому? — Поднимайся", True),
            ("После вечеринки мы задержались ещё на час, если понимаешь, о чём я", True),
            ("А если крышки нет?", False),
            ("А потом задержались ещё на час, если понимаешь, о чём я", False),
            ("После этого мы задержались ещё на час, если понимаешь, о чём я", False),
            ("Ну ты понял, о чём я", False),
        ):
            with self.subTest(text=text):
                self.assertEqual(starts_new_topic(text), expected)

    def test_failure_replies_are_short_self_ironic_bursts(self):
        self.assertGreaterEqual(len(CHAT_FAILURE_REPLIES), 6)
        self.assertEqual(len(set(CHAT_FAILURE_REPLIES)), len(CHAT_FAILURE_REPLIES))
        for reply in CHAT_FAILURE_REPLIES:
            lines = reply.splitlines()
            with self.subTest(reply=reply):
                self.assertTrue(1 <= len(lines) <= 3)
                self.assertTrue(all(line.strip() for line in lines))
                self.assertTrue(all(len(line) <= 40 for line in lines))
                self.assertNotIn("ты ", reply.casefold())
                self.assertNotIn("твой", reply.casefold())

    def test_games_and_banter_do_not_turn_into_hostility(self):
        for text in (
            "Спермер, как катка?",
            "Ты сам вчера слился, лошара",
            "Витя сказал «иди нахуй», и мы ржали",
            "Что ты думаешь про тачки?",
        ):
            with self.subTest(text=text):
                self.assertIs(classify_intent(text), Mode.CHAT)
                self.assertFalse(is_targeted_insult(text, addressed=True))
        self.assertFalse(is_targeted_insult("иди нахуй"))
        self.assertTrue(is_targeted_insult("Спермер, завали рот!", addressed=True))

    def test_general_chat_prompt_encourages_on_topic_banter(self):
        prompt = build_system_prompt(Mode.CHAT, "Спермер, как катка?")
        self.assertIn("Не своди разговор к железу", prompt)
        self.assertIn("Дружеский стёб подхвати", prompt)
        self.assertIn("панч по ситуации, не по человеку", prompt)
        self.assertIn("не склеивай мат и мемы", prompt)
        self.assertNotIn("Репетирует взлёт", prompt)

    def test_topic_and_uncertainty_guidance_is_limited_to_conversation(self):
        for mode in Mode:
            with self.subTest(mode=mode):
                prompt = build_system_prompt(mode, "А если вечером похолодает?")
                expected = (
                    (CHAT_TOPIC_GUIDANCE,)
                    if mode is Mode.CHAT
                    else (TOPIC_GUIDANCE,)
                    if mode is Mode.DETAIL
                    else ()
                )
                for guidance in (CHAT_TOPIC_GUIDANCE, TOPIC_GUIDANCE):
                    self.assertEqual(guidance in prompt, guidance in expected)
        self.assertNotIn(CHAT_TOPIC_GUIDANCE, build_system_prompt(Mode.CHAT, safe_voice="Без мата."))

    def test_detail_keeps_installed_social_and_topic_contract(self):
        detail = build_system_prompt(Mode.DETAIL, "А если вечером похолодает?")
        self.assertIn(TOPIC_GUIDANCE, detail)
        self.assertIn("По фото отделяй видимое от предположений", detail)
        self.assertNotIn(CHAT_SOCIAL, detail)
        self.assertNotIn(CHAT_TOPIC_GUIDANCE, detail)

    def test_dossier_count_excludes_other_chats_users_and_bot_replies(self):
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.row_factory = sqlite3.Row
            initialize(conn)
            repo = Repository(conn)
            for msg, chat, user, role in (
                (1, -100, 42, "user"),
                (2, -101, 42, "user"),
                (3, -100, 43, "user"),
                (4, -100, 42, "assistant"),
            ):
                repo.save_message(chat, msg, None, user, "test", role, "test")
            self.assertEqual(repo.count_user_chat_messages(-100, 42), 1)

    def test_shabbat_regex_requires_word_boundaries_and_keeps_rofl(self):
        for query in (
            "какая температура процессора нормальная?",
            "яркость монитора как убрать?",
            "сколько оборотов у вентилятора?",
            "кто автор этой статьи?",
        ):
            with self.subTest(query=query):
                prompt, _, rofl = _build_directives(
                    _directive_context(query_text=query, rofl=True)
                )
                self.assertNotIn("Это вопрос про Шаббат", prompt)
                self.assertTrue(rofl)
        prompt, _, rofl = _build_directives(
            _directive_context(query_text="расскажи про Шаббат", rofl=True)
        )
        self.assertIn("Это вопрос про Шаббат", prompt)
        self.assertFalse(rofl)

    def test_vitya_mentions_ignore_unrelated_words(self):
        for query in ("витрина и 3070 ti", "витамин и 8700"):
            with self.subTest(query=query):
                prompt, _, _ = _build_directives(_directive_context(query_text=query))
                self.assertNotIn("Palit GamingPro", prompt)
                self.assertNotIn("не Витькина сборка", prompt)
        prompt, _, _ = _build_directives(
            _directive_context(query_text="Витя и 3070 ti")
        )
        self.assertIn("Palit GamingPro", prompt)
        prompt, _, _ = _build_directives(_directive_context(query_text="Витёк и 8700"))
        self.assertIn("не Витькина сборка", prompt)

    def test_phone_fact_only_for_questions_about_sanya_phone(self):
        for query in (
            "мой телефон Xiaomi перестал заряжаться",
            "у меня телефон Xiaomi перестал заряжаться",
            "Какой телефон купить маме?",
            "какой телефон выбрать для работы?",
        ):
            with self.subTest(query=query):
                prompt, _, _ = _build_directives(_directive_context(query_text=query))
                self.assertNotIn("Это S23 Ultra", prompt)
        for query in (
            "что у тебя с телефоном?",
            "что с твоим телефоном?",
            "твой телефон ещё живой?",
            "какой у тебя телефон?",
            "какой телефон у тебя?",
            "твоя трубка ещё работает?",
        ):
            with self.subTest(query=query):
                prompt, _, _ = _build_directives(_directive_context(query_text=query))
                self.assertIn("Это S23 Ultra", prompt)

    def test_personal_directives_are_not_added_in_code_or_prompt_modes(self):
        for mode in (Mode.CODE, Mode.PROMPT):
            with self.subTest(mode=mode):
                prompt, _, _ = _build_directives(
                    _directive_context(
                        mode=mode,
                        query_text=(
                            "сколько тебе лет, где работаешь, в офисе, "
                            "Витя 3070 ti, мой телефон"
                        ),
                    )
                )
                self.assertNotIn("Тебе 26", prompt)
                self.assertNotIn("нигде не работаешь", prompt)
                self.assertNotIn("Не офисный айтишник", prompt)
                self.assertNotIn("Palit GamingPro", prompt)
                self.assertNotIn("Это S23 Ultra", prompt)

    def test_job_directive_only_for_question_about_sanya(self):
        prompt, _, _ = _build_directives(
            _directive_context(query_text="Я в офисе, скучно")
        )
        self.assertNotIn("нигде не работаешь", prompt.casefold())
        prompt, _, _ = _build_directives(
            _directive_context(query_text="Где работаешь?")
        )
        self.assertIn("нигде не работаешь", prompt.casefold())

    def test_avito_alone_does_not_pull_unrelated_hardware_lore(self):
        repo = SimpleNamespace(
            get_chat_profile=lambda _: {
                "chat_lore": "На Авито восстановили RX 570. Seagate этой серии шумит.",
            },
            get_self_facts=lambda *_: [{"fact_text": "Видеокарта: RTX 3070"}],
            get_auto_facts=lambda *_: [{"fact_text": "Авито и прошивки"}],
        )
        notes, kent_question = _collect(
            repo, 42, -100, "Когда дохлые Seagate на Авито выставлять?", True
        )
        self.assertEqual(notes, ["Лор конфы: Seagate этой серии шумит."])
        self.assertFalse(kent_question)


class ChatContextTests(unittest.IsolatedAsyncioTestCase):
    async def test_clear_during_generation_drops_in_flight_answer_and_history(self):
        from sanya.services.queue import EnqueueResult, RequestQueue

        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "inflight.db") as db:
                queue = RequestQueue()
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=1, type="private"),
                    message_id=2,
                    from_user=SimpleNamespace(id=42, username="kent"),
                    text="Как дела?",
                    caption=None,
                    photo=None,
                    sticker=None,
                    reply_to_message=None,
                )
                bot = SimpleNamespace(
                    get_me=AsyncMock(
                        return_value=SimpleNamespace(id=9, username="ponyeb228_bot")
                    ),
                    send_chat_action=AsyncMock(),
                )

                async def generate(*args, **kwargs):
                    await db.run(Repository.clear_history, 1)
                    queue.bump_chat(1)
                    return "нормально"

                llm = SimpleNamespace(generate=AsyncMock(side_effect=generate))
                with (
                    patch(
                        "sanya.services.chat.send_burst_messages",
                        AsyncMock(return_value=[10]),
                    ) as send,
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch(
                        "sanya.services.chat.lookup_snippets",
                        AsyncMock(return_value=""),
                    ),
                ):
                    self.assertIs(
                        await queue.enqueue(message), EnqueueResult.ACCEPTED
                    )

                    async def process(**kwargs):
                        await process_chat_message(bot=bot, db=db, llm=llm, **kwargs)

                    worker = asyncio.create_task(queue.work(process))
                    try:
                        await asyncio.wait_for(queue._queue.join(), 2)
                    finally:
                        worker.cancel()
                        await asyncio.gather(worker, return_exceptions=True)
                        await queue.close()

                llm.generate.assert_awaited_once()
                send.assert_not_awaited()
                stored, _ = await db.run(
                    Repository.get_recent_messages, 1, False
                )
                self.assertEqual(stored, [])

    async def test_topic_boundary_excludes_old_turns_but_keeps_new_followup(self):
        joke = "Что сказал один лифт другому? — Поднимайся"
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "topic.db") as db:
                await db.run(
                    Repository.save_message, 1, 1, None, 42, "kent", "user",
                    "Как приготовить глазурь?",
                )
                bot = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(
                    id=9, username="ponyeb228_bot",
                )))
                llm = SimpleNamespace(generate=AsyncMock(side_effect=[
                    "Вот это шутка с подъёмом", "Скажет: ну вот и приехали",
                ]))
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=1, type="private"), message_id=2,
                    from_user=SimpleNamespace(id=42, username="kent"),
                    text=joke, caption=None, photo=None, sticker=None, reply_to_message=None,
                )
                with (
                    patch("sanya.services.chat.send_burst_messages", AsyncMock(side_effect=[[3], [5]])),
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                ):
                    await process_chat_message(message, bot, db=db, llm=llm)
                    message.message_id = 4
                    message.text = "А если он застрянет?"
                    await process_chat_message(message, bot, db=db, llm=llm)
                stored = await db.run(Repository.get_dialogue_rows, 1, 42, 6)
                self.assertEqual(stored[0]["content"], "Как приготовить глазурь?")
                first_call, second_call = llm.generate.await_args_list
                first, second = first_call.args[0], second_call.args[0]
                self.assertEqual(len(first), 1)
                self.assertIn(joke, first[0]["content"])
                self.assertIn("подхвати панчлайн", first_call.kwargs["system_prompt"])
                self.assertNotIn("подхвати панчлайн", second_call.kwargs["system_prompt"])
                self.assertEqual(second[0]["content"], joke)
                self.assertEqual(second[1]["content"], "Вот это шутка с подъёмом")
                self.assertIn("А если он застрянет?", second[-1]["content"])
                self.assertNotIn("глазурь", str(second))

    def test_live_printer_reply_is_flagged_and_trimmed(self):
        from sanya.services.chat import drop_unrequested_advice, unrequested_advice

        text = (
            "Твои принтеры — это перфекционисты в области белых пятен\n"
            "Проверь уровень чернил и запусти цикл очистки печатающей головки если у тебя струйник "
            "иначе сбрось настройки драйвера полностью попробуй переустановить его вот так чаще всего "
            "помогает от этих причудливых фиаско"
        )
        self.assertTrue(
            unrequested_advice(text, "Принтер опять три пустых листа выдал")
        )
        self.assertEqual(
            drop_unrequested_advice(text),
            "Твои принтеры — это перфекционисты в области белых пятен",
        )
        self.assertFalse(
            unrequested_advice(text, "Принтер печатает пустые листы, что делать?")
        )

    async def test_joke_does_not_get_unrequested_diagnostics(self):
        joke = "Твои принтеры — это перфекционисты в области белых пятен"
        advice = (
            "Проверь уровень чернил и запусти цикл очистки печатающей головки. "
            "Если не поможет, переустанови драйвер полностью и сбрось настройки печати."
        )
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "joke.db") as db:
                bot = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(
                    id=9, username="ponyeb228_bot",
                )))
                llm = SimpleNamespace(generate=AsyncMock(side_effect=[
                    joke + "\n" + advice,
                    joke,
                ]))
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=1, type="private"), message_id=2,
                    from_user=SimpleNamespace(id=42, username="kent"),
                    text="Принтер опять три пустых листа выдал",
                    caption=None, photo=None, sticker=None, reply_to_message=None,
                )
                with (
                    patch("sanya.services.chat.send_burst_messages", AsyncMock(return_value=[3])) as send,
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch("sanya.services.chat.lookup_snippets", AsyncMock(return_value="")),
                ):
                    await process_chat_message(message, bot, db=db, llm=llm)
                self.assertEqual(llm.generate.await_count, 2)
                self.assertEqual(send.await_args.args[3], joke)

    async def test_office_word_in_code_request_does_not_hit_canned_answer(self):
        code = "def inventory(items):\n    return len(items)"
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "code.db") as db:
                bot = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(
                    id=9, username="ponyeb228_bot",
                )))
                llm = SimpleNamespace(generate=AsyncMock(return_value=code))
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=1, type="private"), message_id=2,
                    from_user=SimpleNamespace(id=42, username="kent"),
                    text="Python: учёт компьютеров в офисе",
                    caption=None, photo=None, sticker=None, reply_to_message=None,
                )
                with (
                    patch("sanya.services.chat.send_burst_messages", AsyncMock(return_value=[3])) as send,
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch("sanya.services.chat.lookup_snippets", AsyncMock(return_value="")),
                ):
                    await process_chat_message(
                        message,
                        bot,
                        force_generation=(Mode.CODE, message.text),
                        db=db,
                        llm=llm,
                    )
                self.assertGreaterEqual(llm.generate.await_count, 1)
                self.assertNotIn("Нигде не работаю", send.await_args.args[3])

    async def test_joke_advice_is_trimmed_when_retry_repeats_it(self):
        joke = "Твои принтеры — это перфекционисты в области белых пятен"
        advice = (
            "Проверь уровень чернил и запусти цикл очистки печатающей головки. "
            "Если не поможет, переустанови драйвер полностью и сбрось настройки печати."
        )
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "joke.db") as db:
                bot = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(
                    id=9, username="ponyeb228_bot",
                )))
                llm = SimpleNamespace(generate=AsyncMock(side_effect=[
                    joke + "\n" + advice,
                    joke + "\n" + advice,
                ]))
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=1, type="private"), message_id=2,
                    from_user=SimpleNamespace(id=42, username="kent"),
                    text="Принтер опять три пустых листа выдал",
                    caption=None, photo=None, sticker=None, reply_to_message=None,
                )
                with (
                    patch("sanya.services.chat.send_burst_messages", AsyncMock(return_value=[3])) as send,
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch("sanya.services.chat.lookup_snippets", AsyncMock(return_value="")),
                ):
                    await process_chat_message(message, bot, db=db, llm=llm)
                self.assertEqual(llm.generate.await_count, 2)
                self.assertEqual(send.await_args.args[3], joke)

    async def test_explicit_repair_request_keeps_diagnostics(self):
        advice = (
            "Проверь уровень чернил и запусти цикл очистки печатающей головки. "
            "Если не поможет, переустанови драйвер и сбрось настройки печати."
        )
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "joke.db") as db:
                bot = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(
                    id=9, username="ponyeb228_bot",
                )))
                llm = SimpleNamespace(generate=AsyncMock(return_value=advice))
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=1, type="private"), message_id=2,
                    from_user=SimpleNamespace(id=42, username="kent"),
                    text="Принтер печатает пустые листы, что делать?",
                    caption=None, photo=None, sticker=None, reply_to_message=None,
                )
                with (
                    patch("sanya.services.chat.send_burst_messages", AsyncMock(return_value=[3])) as send,
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch("sanya.services.chat.lookup_snippets", AsyncMock(return_value="")),
                ):
                    await process_chat_message(message, bot, db=db, llm=llm)
                self.assertEqual(llm.generate.await_count, 1)
                self.assertIn("Проверь уровень чернил", send.await_args.args[3])

    async def test_topic_deflection_retries_once_without_old_history(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "topic.db") as db:
                await db.run(
                    Repository.save_message, 1, 1, None, 42, "kent", "user",
                    "Стоит ли менять RTX 3070?",
                )
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=1, type="private"), message_id=2,
                    from_user=SimpleNamespace(id=42, username="kent"),
                    text="Как сварить рис рассыпчатым?", caption=None,
                    photo=None, sticker=None, reply_to_message=None,
                )
                bot = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(
                    id=9, username="ponyeb228_bot",
                )))
                off_topic = "У меня башка только на железо настроена"
                on_topic = "Промой рис и вари на слабом огне под крышкой"
                for first_reply, retry, expected in (
                    (off_topic, on_topic, on_topic),
                    (
                        "Слушай ну ты меня достал уже своими кулинарными изысканиями "
                        "а я тут про железо и графику\nТочных пропорций не знаю",
                        on_topic,
                        on_topic,
                    ),
                    ("Я про железо спросил", off_topic, None),
                ):
                    with self.subTest(retry=retry):
                        llm = SimpleNamespace(generate=AsyncMock(side_effect=[first_reply, retry]))
                        with (
                            patch("sanya.services.chat.send_burst_messages", AsyncMock(return_value=[])) as send,
                            patch("sanya.services.chat.keep_typing", AsyncMock()),
                            patch("sanya.services.chat.lookup_snippets", AsyncMock()) as search,
                        ):
                            await process_chat_message(message, bot, db=db, llm=llm)
                        first, second = llm.generate.await_args_list
                        self.assertIn("RTX 3070", first.args[0][0]["content"])
                        self.assertEqual(second.args[0], first.args[0][-1:])
                        if expected is None:
                            self.assertIn(send.await_args.args[3], CHAT_FAILURE_REPLIES)
                        else:
                            self.assertEqual(send.await_args.args[3], expected)
                        search.assert_not_awaited()
                        message.message_id += 1

    async def test_rofl_personal_diagnosis_retries_without_attacking_user(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "rofl-diag.db") as db:
                await db.run(Repository.set_chat_reply_mode, 1, "rofl")
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=1, type="private"),
                    message_id=2,
                    from_user=SimpleNamespace(id=42, username="kent"),
                    text="Э пелисос это ты в штаны кезнул от взрыва",
                    caption=None,
                    photo=None,
                    sticker=None,
                    reply_to_message=None,
                )
                bot = SimpleNamespace(
                    get_me=AsyncMock(
                        return_value=SimpleNamespace(id=9, username="ponyeb228_bot")
                    )
                )
                bad = (
                    "Э пелисос ни при чём вообще\n"
                    "Это скорее твой хронический страх быть закинутым обратно в жодик"
                )
                good = "Сам в штаны кезнул, я тут при чём"
                llm = SimpleNamespace(
                    generate=AsyncMock(side_effect=[bad, good])
                )
                with (
                    patch(
                        "sanya.services.chat.send_burst_messages",
                        AsyncMock(return_value=[]),
                    ) as send,
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch("sanya.services.chat.lookup_snippets", AsyncMock()),
                ):
                    await process_chat_message(message, bot, db=db, llm=llm)
                self.assertEqual(llm.generate.await_count, 2)
                second_prompt = llm.generate.await_args_list[1].kwargs["system_prompt"]
                self.assertIn(
                    "Не приписывай собеседнику страхи, диагнозы", second_prompt
                )
                self.assertEqual(send.await_args.args[3], good)

    async def test_empty_length_reply_retries_without_old_history(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "empty.db") as db:
                await db.run(
                    Repository.save_message, 1, 1, None, 42, "kent", "user",
                    "Саня, тогда мой ход – e5\n1. e4 e5\nТвой ход за белых?",
                )
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=1, type="private"), message_id=2,
                    from_user=SimpleNamespace(id=42, username="kent"),
                    text="Ну ты играешь белых, сделай ход", caption=None,
                    photo=None, sticker=None, reply_to_message=None,
                )
                bot = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(
                    id=9, username="ponyeb228_bot",
                )))
                llm = SimpleNamespace(generate=AsyncMock(side_effect=["", "Хожу пешкой e4"]))
                with (
                    patch("sanya.services.chat.send_burst_messages", AsyncMock(return_value=[])) as send,
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch("sanya.services.chat.lookup_snippets", AsyncMock()),
                ):
                    await process_chat_message(message, bot, db=db, llm=llm)
                first, second = llm.generate.await_args_list
                self.assertGreater(len(first.args[0]), 1)
                self.assertEqual(len(second.args[0]), 1)
                self.assertEqual(second.args[0][0]["role"], "user")
                self.assertEqual(send.await_args.args[3], "Хожу пешкой e4")

    async def test_auto_stickers_roll_once_per_chat_answer_without_model_hint(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "stickers.db") as db:
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=-100, type="supergroup"),
                    message_id=1,
                    from_user=SimpleNamespace(id=42, username="kent"),
                    text="Спермер, как катка?",
                    caption=None,
                    photo=None,
                    sticker=None,
                    reply_to_message=None,
                )
                bot = SimpleNamespace(
                    get_me=AsyncMock(
                        return_value=SimpleNamespace(id=9, username="ponyeb228_bot")
                    )
                )
                text = "Первый раунд бодро пошёл\nА дальше сами себе враги"
                llm = SimpleNamespace(generate=AsyncMock())
                with (
                    patch(
                        "sanya.services.chat.send_burst_messages", AsyncMock()
                    ) as send,
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch(
                        "sanya.services.chat.send_sanya_sticker", AsyncMock()
                    ) as sticker,
                    patch(
                        "sanya.services.chat.automatic_sticker", return_value=True
                    ) as roll,
                ):
                    for level, hint, delivered, expected_roll, expected_emoji in (
                        (3, "", True, True, None),
                        (3, "\n[стикер: 😁]", True, True, "😁"),
                        (None, "", True, False, None),
                        (None, "\n[стикер: 😁]", True, True, "😁"),
                        (3, "", False, False, None),
                    ):
                        with self.subTest(level=level, hint=hint, delivered=delivered):
                            await db.run(Repository.set_chat_sticker_level, -100, level)
                            llm.generate.return_value = text + hint
                            send.return_value = (
                                [message.message_id + 1, message.message_id + 2]
                                if delivered
                                else []
                            )
                            roll.reset_mock()
                            sticker.reset_mock()
                            await process_chat_message(message, bot, db=db, llm=llm)
                            self.assertEqual(roll.call_count, int(expected_roll))
                            self.assertEqual(sticker.await_count, int(expected_roll))
                            if expected_roll:
                                self.assertEqual(
                                    sticker.await_args.kwargs["emoji"], expected_emoji
                                )
                            message.message_id += 3

    async def test_reply_to_later_burst_line_gets_original_question_not_group_noise(
        self,
    ):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "context.db") as db:
                await db.run(
                    Repository.save_message,
                    -100,
                    1,
                    None,
                    42,
                    "kent",
                    "user",
                    "Когда Seagate на Авито выставлять?",
                )
                await db.run(
                    Repository.save_chat_answer,
                    -100,
                    [2, 3],
                    1,
                    9,
                    "Не понял вопрос\nПошли про тачки",
                )
                await db.run(
                    Repository.save_message,
                    -100,
                    4,
                    None,
                    43,
                    "someone",
                    "user",
                    "Посторонний разговор про RX 570",
                )
                await db.run(
                    Repository.save_message,
                    -101,
                    1,
                    None,
                    42,
                    "kent",
                    "user",
                    "Текст из другого чата",
                )
                self.assertIsNone(await db.run(Repository.get_answer_question, -101, 3))
                prior, _ = await db.run(
                    Repository.get_recent_messages, -100, before_message_id=4
                )
                self.assertEqual(sum(turn["role"] == "assistant" for turn in prior), 1)
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=-100, type="supergroup"),
                    message_id=5,
                    from_user=SimpleNamespace(id=42, username="kent"),
                    text="Ты не попал в тему",
                    caption=None,
                    photo=None,
                    sticker=None,
                    reply_to_message=SimpleNamespace(
                        from_user=SimpleNamespace(id=9, username="ponyeb228_bot"),
                        message_id=3,
                        text="Пошли про тачки",
                        photo=None,
                        sticker=None,
                    ),
                )
                bot = SimpleNamespace(
                    get_me=AsyncMock(return_value=message.reply_to_message.from_user)
                )
                llm = SimpleNamespace(
                    generate=AsyncMock(
                        return_value="Диски выставляй только на запчасти\nДефект укажи сразу в описании"
                    )
                )
                with (
                    patch(
                        "sanya.services.chat.send_burst_messages",
                        AsyncMock(return_value=[6]),
                    ),
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                ):
                    await process_chat_message(message, bot, db=db, llm=llm)
                turns = llm.generate.await_args.args[0]
                self.assertEqual(len(turns), 1)
                self.assertIn("Исходный вопрос: Когда Seagate", turns[0]["content"])
                self.assertTrue(
                    turns[0]["content"].endswith("[kent]: Ты не попал в тему")
                )
                self.assertNotIn("RX 570", turns[0]["content"])
                self.assertNotIn("Текст из другого чата", turns[0]["content"])
                self.assertEqual(
                    (await db.run(Repository.get_answer_question, -100, 6))["content"],
                    message.text,
                )

                message.message_id = 7
                message.reply_to_message = None
                message.text = "Спермер, когда это за 4к на Авито выставлять?"
                llm.generate.reset_mock()
                with (
                    patch(
                        "sanya.services.chat.send_burst_messages",
                        AsyncMock(return_value=[8]),
                    ) as send,
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                ):
                    await process_chat_message(message, bot, db=db, llm=llm)
                llm.generate.assert_not_awaited()
                self.assertEqual(send.await_args.args[3], "А что именно продаёшь?")
                self.assertEqual(
                    (await db.run(Repository.get_answer_question, -100, 8))["content"],
                    message.text,
                )

                message.message_id = 9
                message.text = "Спермер, когда сигейты дохлые на Авито сольешь?"
                with patch(
                    "sanya.services.chat.send_burst_messages",
                    AsyncMock(return_value=[10, 11, 12]),
                ) as send:
                    await process_chat_message(message, bot, db=db, llm=llm)
                disk_answer = send.await_args.args[3]
                self.assertIn("Причину не знаешь", disk_answer)
                bot_user = await bot.get_me()
                message.message_id = 13
                message.text = "Ты не попал в тему"
                message.reply_to_message = SimpleNamespace(
                    from_user=bot_user,
                    message_id=12,
                    text="Старая реплика не по теме",
                    photo=None,
                    sticker=None,
                )
                with patch(
                    "sanya.services.chat.send_burst_messages",
                    AsyncMock(return_value=[14]),
                ) as send:
                    await process_chat_message(message, bot, db=db, llm=llm)
                llm.generate.assert_not_awaited()
                self.assertEqual(send.await_args.args[3], disk_answer)

    async def test_prompt_command_does_not_return_bare_dictionary_definition(self):
        raw = "Positive prompt: a cat on a sofa\nNegative prompt: blurry, text"
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "prompt.db") as db:
                bot = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(
                    id=9, username="ponyeb228_bot",
                )))
                llm = SimpleNamespace(generate=AsyncMock(return_value=raw))
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=1, type="private"), message_id=2,
                    from_user=SimpleNamespace(id=42, username="kent"),
                    text="/prompt жодик",
                    caption=None, photo=None, sticker=None, reply_to_message=None,
                )
                with (
                    patch("sanya.services.chat.send_burst_messages", AsyncMock(return_value=[3])) as send,
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                ):
                    await process_chat_message(
                        message, bot, force_generation=(Mode.PROMPT, "жодик"),
                        db=db, llm=llm,
                    )
                llm.generate.assert_awaited()
                sent = send.await_args.args[3]
                self.assertNotEqual(sent, "жодик — HDD")
                self.assertIn("a cat on a sofa", sent)

    async def test_code_system_prompt_has_no_personal_directives(self):
        code = "```python\ndef inventory(items):\n    return len(items)\n```"
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "code.db") as db:
                bot = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(
                    id=9, username="ponyeb228_bot",
                )))
                llm = SimpleNamespace(generate=AsyncMock(return_value=code))
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=1, type="private"), message_id=2,
                    from_user=SimpleNamespace(id=42, username="kent"),
                    text="Python: учёт компьютеров в офисе, сколько тебе лет",
                    caption=None, photo=None, sticker=None, reply_to_message=None,
                )
                with (
                    patch("sanya.services.chat.send_burst_messages", AsyncMock(return_value=[3])) as send,
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                ):
                    await process_chat_message(
                        message, bot,
                        force_generation=(Mode.CODE, message.text),
                        db=db, llm=llm,
                    )
                system_prompt = llm.generate.await_args.kwargs["system_prompt"].casefold()
                self.assertNotIn("нигде не работа", system_prompt)
                self.assertNotIn("не офисный айтишник", system_prompt)
                self.assertNotIn("тебе 26", system_prompt)
                self.assertIn("def inventory", send.await_args.args[3])

    async def test_dictionary_question_prioritizes_custom_chat_words(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "dict.db") as db:
                await db.run(Repository.update_user_profile, 42, "kent", "Кент")
                await db.run(
                    Repository.add_chat_word, 42, "багет", "тестовое слово"
                )
                bot = SimpleNamespace(
                    get_me=AsyncMock(
                        return_value=SimpleNamespace(id=9, username="ponyeb228_bot")
                    )
                )
                llm = SimpleNamespace(
                    generate=AsyncMock(return_value="Слойпер, галька, жодик")
                )
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=42, type="private"),
                    message_id=1,
                    from_user=SimpleNamespace(
                        id=42, username="kent", first_name="Кент"
                    ),
                    text="Какие у тебя фразы?",
                    caption=None,
                    photo=None,
                    sticker=None,
                    reply_to_message=None,
                )
                with (
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch(
                        "sanya.services.chat.send_burst_messages",
                        AsyncMock(return_value=[2]),
                    ) as send,
                ):
                    await process_chat_message(message, bot, db=db, llm=llm)
                llm.generate.assert_not_awaited()
                sent = send.await_args.args[3]
                self.assertIn("багет", sent)
                self.assertIn("тестовое слово", sent)
                self.assertNotIn("Лор о собеседнике", sent)
                self.assertNotIn("Зови по имени", sent)

    async def test_dictionary_question_without_custom_words_uses_clean_lexicon(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "dict.db") as db:
                await db.run(Repository.update_user_profile, 42, "kent", "Кент")
                bot = SimpleNamespace(
                    get_me=AsyncMock(
                        return_value=SimpleNamespace(id=9, username="ponyeb228_bot")
                    )
                )
                llm = SimpleNamespace(
                    generate=AsyncMock(return_value="Слойпер, галька, жодик")
                )
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=42, type="private"),
                    message_id=1,
                    from_user=SimpleNamespace(
                        id=42, username="kent", first_name="Кент"
                    ),
                    text="Какие у тебя фразы?",
                    caption=None,
                    photo=None,
                    sticker=None,
                    reply_to_message=None,
                )
                with (
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch(
                        "sanya.services.chat.send_burst_messages",
                        AsyncMock(return_value=[2]),
                    ) as send,
                ):
                    await process_chat_message(message, bot, db=db, llm=llm)
                call = llm.generate.await_args_list[0]
                prompt_text = call.kwargs["system_prompt"] + "\n" + "\n".join(
                    turn["content"] for turn in call.args[0]
                )
                self.assertNotIn("Лор о собеседнике", prompt_text)
                self.assertNotIn("Зови по имени", prompt_text)
                self.assertNotIn("из заметок", call.kwargs["system_prompt"])
                self.assertIn("слойпер", prompt_text)
                sent = send.await_args.args[3]
                self.assertNotIn("Лор о собеседнике", sent)
                self.assertNotIn("Зови по имени", sent)

    async def test_safe_mode_never_sends_unsafe_pinned_reply_and_keeps_facts(self):
        from sanya.services.announcement_facts import Fact, missing_facts
        from sanya.services.safe_mode import safe_reply

        pinned = [Fact("time", "18:30"), Fact("hall", "2")]
        llm = SimpleNamespace(
            generate=AsyncMock(return_value="Встреча в 18:30 в зале 2, ты идиот")
        )
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "safe-pinned.db") as db:
                await db.run(Repository.set_chat_reply_mode, 1, "safe")
                bot = SimpleNamespace(
                    get_me=AsyncMock(
                        return_value=SimpleNamespace(id=9, username="ponyeb228_bot")
                    )
                )
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=1, type="private"),
                    message_id=1,
                    from_user=SimpleNamespace(
                        id=42, username="kent", first_name="Кент"
                    ),
                    text="Напиши объявление: сбор в 18:30, зал 2.",
                    caption=None,
                    photo=None,
                    sticker=None,
                    reply_to_message=None,
                )
                with (
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch(
                        "sanya.services.chat.send_burst_messages",
                        AsyncMock(return_value=[2]),
                    ) as send,
                ):
                    await process_chat_message(
                        message,
                        bot,
                        force_generation=(Mode.DETAIL, message.text),
                        db=db,
                        llm=llm,
                    )
                sent = send.await_args.args[3]
                self.assertNotIn("идиот", sent.casefold())
                self.assertTrue(safe_reply(sent))
                self.assertEqual(missing_facts(sent, pinned), [])
                self.assertIn("18:30", sent)
                self.assertIn("зал: 2", sent)

    async def test_prompt_idea_skips_send_when_cancelled_during_generation(self):
        state = {"active": True}
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=100),
            chat=SimpleNamespace(id=10, type="private"),
            message_id=7,
            text="/идея",
            reply=AsyncMock(),
        )
        bot = SimpleNamespace(send_message=AsyncMock(), send_photo=AsyncMock())

        async def generate(*args, **kwargs):
            state["active"] = False
            return (
                "Positive prompt: adult fictional mechanic, rainy night market\n"
                "Negative prompt: low quality, blur"
            )

        llm = SimpleNamespace(generate=AsyncMock(side_effect=generate))
        with (
            patch("sanya.services.chat.keep_typing", AsyncMock()),
            patch(
                "sanya.services.chat.search_aibooru_idea_tags",
                AsyncMock(return_value=[]),
            ),
        ):
            await process_chat_message(
                message,
                bot,
                db=None,
                llm=llm,
                prompt_idea=True,
                is_active=lambda: state["active"],
            )
        bot.send_message.assert_not_awaited()
        message.reply.assert_not_awaited()

    async def test_media_generation_and_error_replies_skip_when_cancelled(self):
        async def run_case(search_result):
            state = {"active": True}
            with tempfile.TemporaryDirectory() as root:
                async with Database(Path(root) / "media-cancel.db") as db:
                    bot = SimpleNamespace(
                        get_me=AsyncMock(
                            return_value=SimpleNamespace(id=9, username="ponyeb228_bot")
                        ),
                        send_photo=AsyncMock(),
                        send_chat_action=AsyncMock(),
                    )
                    llm = SimpleNamespace(
                        generate=AsyncMock(return_value="Держи картинку братан")
                    )
                    message = SimpleNamespace(
                        chat=SimpleNamespace(id=1, type="private"),
                        message_id=2,
                        from_user=SimpleNamespace(id=42, username="kent"),
                        text="покажи кота",
                        caption=None,
                        photo=None,
                        sticker=None,
                        reply_to_message=None,
                        reply=AsyncMock(),
                    )

                    async def find(*args, **kwargs):
                        state["active"] = False
                        return search_result

                    with (
                        patch("sanya.services.chat.keep_typing", AsyncMock()),
                        patch(
                            "sanya.services.chat.search_and_download_image",
                            AsyncMock(side_effect=find),
                        ),
                    ):
                        await process_chat_message(
                            message,
                            bot,
                            force_image_query="кот",
                            db=db,
                            llm=llm,
                            is_active=lambda: state["active"],
                        )
                    bot.send_photo.assert_not_awaited()
                    message.reply.assert_not_awaited()

        await run_case((b"jpeg", "https://example/pic.jpg"))
        await run_case(None)

    async def test_burst_rechecks_activity_between_parts(self):
        state = {"active": True}
        calls = []

        async def send_message(chat_id, text, **kwargs):
            calls.append(text)
            state["active"] = False
            return SimpleNamespace(message_id=len(calls))

        bot = SimpleNamespace(send_message=send_message)
        text = ("а" * 2500) + "\n\n" + ("б" * 2500)
        ids = await real_send_burst_messages(
            bot,
            1,
            2,
            text,
            is_detailed=True,
            is_active=lambda: state["active"],
        )
        self.assertEqual(ids, [1])
        self.assertEqual(len(calls), 1)

        state["active"] = False
        calls.clear()
        ids = await real_send_burst_messages(
            bot,
            1,
            2,
            text,
            is_detailed=True,
            is_active=lambda: state["active"],
        )
        self.assertEqual(ids, [])
        self.assertEqual(calls, [])

    async def test_office_statement_still_goes_to_llm_while_job_question_is_canned(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "office.db") as db:
                bot = SimpleNamespace(
                    get_me=AsyncMock(
                        return_value=SimpleNamespace(id=9, username="ponyeb228_bot")
                    )
                )
                llm = SimpleNamespace(generate=AsyncMock(return_value="Скучно — иди прогуляйся"))
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=1, type="private"),
                    message_id=2,
                    from_user=SimpleNamespace(id=42, username="kent"),
                    text="Я в офисе, скучно",
                    caption=None,
                    photo=None,
                    sticker=None,
                    reply_to_message=None,
                )
                with (
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch(
                        "sanya.services.chat.send_burst_messages",
                        AsyncMock(return_value=[3]),
                    ) as send,
                    patch(
                        "sanya.services.chat.lookup_snippets", AsyncMock(return_value="")
                    ),
                ):
                    await process_chat_message(message, bot, db=db, llm=llm)
                llm.generate.assert_awaited()
                sent = send.await_args.args[3]
                self.assertNotIn("Нигде не работаю", sent)
                prompt = llm.generate.await_args.kwargs["system_prompt"]
                self.assertNotIn("нигде не работаешь", prompt.casefold())

                llm.generate.reset_mock()
                message.message_id = 4
                message.text = "Где работаешь?"
                with (
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch(
                        "sanya.services.chat.send_burst_messages",
                        AsyncMock(return_value=[5]),
                    ) as send,
                ):
                    await process_chat_message(message, bot, db=db, llm=llm)
                llm.generate.assert_not_awaited()
                self.assertEqual(
                    send.await_args.args[3],
                    "Нигде не работаю, живу на пенсию, ремонты и перекуп",
                )

    async def test_dictionary_request_does_not_add_lexicon_to_code_or_prompt(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "dict-mode.db") as db:
                bot = SimpleNamespace(
                    get_me=AsyncMock(
                        return_value=SimpleNamespace(id=9, username="ponyeb228_bot")
                    )
                )
                for mode, query, response in (
                    (
                        Mode.CODE,
                        "выбери значения из словаря и напиши код",
                        "```python\nvalues = ['a']\n```",
                    ),
                    (
                        Mode.PROMPT,
                        "сделай промпт из словаря, пони",
                        "Positive prompt: pony reading a dictionary\nNegative prompt: blur, text",
                    ),
                ):
                    with self.subTest(mode=mode):
                        llm = SimpleNamespace(generate=AsyncMock(return_value=response))
                        message = SimpleNamespace(
                            chat=SimpleNamespace(id=1, type="private"),
                            message_id=2,
                            from_user=SimpleNamespace(id=42, username="kent"),
                            text=query,
                            caption=None,
                            photo=None,
                            sticker=None,
                            reply_to_message=None,
                        )
                        with (
                            patch("sanya.services.chat.keep_typing", AsyncMock()),
                            patch(
                                "sanya.services.chat.send_burst_messages",
                                AsyncMock(return_value=[3]),
                            ),
                        ):
                            await process_chat_message(
                                message,
                                bot,
                                force_generation=(mode, query),
                                db=db,
                                llm=llm,
                            )
                        call = llm.generate.await_args
                        prompt_text = call.kwargs["system_prompt"] + "\n" + "\n".join(
                            turn["content"] for turn in call.args[0]
                        )
                        self.assertNotIn("Чистый список слов и фраз Сани", prompt_text)
                        self.assertNotIn("выбери 3–6", prompt_text)
                        self.assertNotIn("слойпер —", prompt_text)

    async def test_pinned_facts_survive_final_search_regeneration(self):
        from sanya.services.announcement_facts import Fact, missing_facts

        initial = "Не знаю точно. Сбор в 18:30, зал 2, название «Летний движ»."
        llm = SimpleNamespace(
            generate=AsyncMock(
                side_effect=[
                    initial,
                    "Объявление готово, приходите в указанное время.",
                    "Ждём вас, всё как договаривались.",
                ]
            )
        )
        pinned = [
            Fact("time", "18:30"),
            Fact("hall", "2"),
            Fact("title", "Летний движ"),
        ]
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "pinned.db") as db:
                bot = SimpleNamespace(
                    get_me=AsyncMock(
                        return_value=SimpleNamespace(id=9, username="ponyeb228_bot")
                    )
                )
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=1, type="private"),
                    message_id=1,
                    from_user=SimpleNamespace(
                        id=42, username="kent", first_name="Кент"
                    ),
                    text=(
                        "Напиши объявление: сбор в 18:30, зал 2, "
                        "название «Летний движ». Норм?"
                    ),
                    caption=None,
                    photo=None,
                    sticker=None,
                    reply_to_message=None,
                )
                with (
                    patch("sanya.services.chat.ENABLE_WEB_SEARCH", True),
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch(
                        "sanya.services.chat.send_burst_messages",
                        AsyncMock(return_value=[2]),
                    ) as send,
                    patch(
                        "sanya.services.chat.lookup_snippets",
                        AsyncMock(return_value="Сниппет про сборы"),
                    ),
                ):
                    await process_chat_message(
                        message,
                        bot,
                        force_generation=(Mode.DETAIL, message.text),
                        db=db,
                        llm=llm,
                    )
                self.assertEqual(llm.generate.await_count, 3)
                self.assertEqual(missing_facts(send.await_args.args[3], pinned), [])

    async def test_pinned_facts_have_deterministic_fallback_when_all_retries_drop_them(self):
        from sanya.services.announcement_facts import Fact, missing_facts

        pinned = [
            Fact("time", "18:30"),
            Fact("hall", "2"),
            Fact("title", "Летний движ"),
        ]
        llm = SimpleNamespace(
            generate=AsyncMock(
                side_effect=[
                    "Объявление готово, приходите.",
                    "Ждём вас.",
                    "До встречи.",
                ]
            )
        )
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "pinned-fallback.db") as db:
                bot = SimpleNamespace(
                    get_me=AsyncMock(
                        return_value=SimpleNamespace(id=9, username="ponyeb228_bot")
                    )
                )
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=1, type="private"),
                    message_id=1,
                    from_user=SimpleNamespace(
                        id=42, username="kent", first_name="Кент"
                    ),
                    text=(
                        "Напиши объявление: сбор в 18:30, зал 2, "
                        "название «Летний движ»."
                    ),
                    caption=None,
                    photo=None,
                    sticker=None,
                    reply_to_message=None,
                )
                with (
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch(
                        "sanya.services.chat.send_burst_messages",
                        AsyncMock(return_value=[2]),
                    ) as send,
                ):
                    await process_chat_message(
                        message,
                        bot,
                        force_generation=(Mode.DETAIL, message.text),
                        db=db,
                        llm=llm,
                    )
                sent = send.await_args.args[3]
                self.assertEqual(missing_facts(sent, pinned), [])
                self.assertIn("18:30", sent)
                self.assertIn("зал", sent)
                self.assertIn("Летний движ", sent)

    async def test_vitya_canned_answer_uses_lore_constant(self):
        from sanya.lore import VITYA_GPU_FACT

        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "vitya.db") as db:
                bot = SimpleNamespace(
                    get_me=AsyncMock(
                        return_value=SimpleNamespace(id=9, username="ponyeb228_bot")
                    )
                )
                llm = SimpleNamespace(generate=AsyncMock())
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=1, type="private"),
                    message_id=1,
                    from_user=SimpleNamespace(
                        id=42, username="kent", first_name="Кент"
                    ),
                    text="Витя и 3070 ti",
                    caption=None,
                    photo=None,
                    sticker=None,
                    reply_to_message=None,
                )
                with (
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch(
                        "sanya.services.chat.send_burst_messages",
                        AsyncMock(return_value=[2]),
                    ) as send,
                ):
                    await process_chat_message(message, bot, db=db, llm=llm)
                llm.generate.assert_not_awaited()
                self.assertEqual(send.await_args.args[3], f"У Вити {VITYA_GPU_FACT}")

    async def test_lore_question_in_reply_keeps_thread_context(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "lore.db") as db:
                bot = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(
                    id=9, username="ponyeb228_bot",
                )))
                llm = SimpleNamespace(
                    generate=AsyncMock(return_value="Колян — свой кент со времён колледжа")
                )
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=-100, type="supergroup"), message_id=2,
                    from_user=SimpleNamespace(id=42, username="kent"),
                    text="Спермер, кто такой Колян?",
                    caption=None, photo=None, sticker=None,
                    reply_to_message=SimpleNamespace(
                        message_id=999,
                        from_user=SimpleNamespace(id=43, username="other", first_name="Other"),
                        text="Колян вроде с RTX 3060",
                        photo=None, sticker=None,
                    ),
                )
                with (
                    patch("sanya.services.chat.send_burst_messages", AsyncMock(return_value=[3])),
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                ):
                    await process_chat_message(message, bot, db=db, llm=llm)
                turns = llm.generate.await_args.args[0]
                content = "\n".join(turn["content"] for turn in turns)
                self.assertIn("Контекст реплая", content)
                self.assertIn("Колян вроде с RTX 3060", content)
                self.assertIn("Лор о кенте Nikolay", content)
                system_prompt = llm.generate.await_args.kwargs["system_prompt"]
                self.assertIn("Главный источник — сохранённые заметки", system_prompt)

    async def test_typed_empty_reply_falls_back_to_text_when_sticker_not_sent(self):
        raw = json.dumps(
            {"text": "", "sticker": "😁", "reaction": "", "end": True},
            ensure_ascii=False,
        )
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "typed.db") as db:
                bot = SimpleNamespace(
                    get_me=AsyncMock(return_value=SimpleNamespace(
                        id=9, username="ponyeb228_bot",
                    )),
                    send_message=AsyncMock(),
                )
                llm = SimpleNamespace(generate=AsyncMock(return_value=raw))
                message = SimpleNamespace(
                    chat=SimpleNamespace(id=42, type="private"), message_id=2,
                    from_user=SimpleNamespace(id=42, username="kent"),
                    text="ну и денёк", caption=None, photo=None, sticker=None,
                    reply_to_message=None, react=AsyncMock(),
                )
                send_burst = AsyncMock(side_effect=[[], [77]])
                with (
                    patch("sanya.services.chat.typed_output_enabled", return_value=True),
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    patch("sanya.services.chat.send_burst_messages", send_burst),
                    patch(
                        "sanya.services.chat.send_sanya_sticker",
                        AsyncMock(return_value=False),
                    ),
                    patch("sanya.services.chat.automatic_sticker", return_value=True),
                    patch(
                        "sanya.services.chat.safe_mode",
                        AsyncMock(return_value=False),
                    ),
                ):
                    await process_chat_message(message, bot, db=db, llm=llm)
                self.assertEqual(len(send_burst.await_args_list), 2)
                self.assertEqual(send_burst.await_args.args[3], CHAT_FALLBACK)
                rows = await db.run(Repository.get_dialogue_rows, 42, 42, 1000)
                self.assertEqual(rows[-1]["role"], "assistant")
                self.assertEqual(rows[-1]["content"], CHAT_FALLBACK)

    async def test_llm_technical_error_is_sent_but_not_saved_to_history(self):
        for error in (
            "Там сетка антон походу\nПусть сначала сетка очухается",
            "Запрос целиком не влезает\nКинь его частями тогда",
        ):
            with self.subTest(error=error):
                with tempfile.TemporaryDirectory() as root:
                    async with Database(Path(root) / "error.db") as db:
                        bot = SimpleNamespace(get_me=AsyncMock(return_value=SimpleNamespace(
                            id=9, username="ponyeb228_bot",
                        )))
                        llm = SimpleNamespace(generate=AsyncMock(return_value=error))
                        message = SimpleNamespace(
                            chat=SimpleNamespace(id=42, type="private"), message_id=2,
                            from_user=SimpleNamespace(id=42, username="kent"),
                            text="ну и денёк", caption=None, photo=None,
                            sticker=None, reply_to_message=None,
                        )
                        with (
                            patch(
                                "sanya.services.chat.send_burst_messages",
                                AsyncMock(return_value=[3]),
                            ) as send,
                            patch("sanya.services.chat.keep_typing", AsyncMock()),
                        ):
                            await process_chat_message(message, bot, db=db, llm=llm)
                        self.assertIn("сетка антон" if "сетка" in error else "не влезает", send.await_args.args[3])
                        rows = await db.run(Repository.get_dialogue_rows, 42, 42, 1000)
                        self.assertTrue(all(row["role"] != "assistant" for row in rows))
                        self.assertFalse(
                            any(error in row["content"] for row in rows)
                        )

    def test_sale_replies_match_only_supported_questions(self):
        unknown = "спермер когда хуйню за 4к кебекам сливать на авито?"
        disk = "когда сигейты дохлые на авито сольешь"
        self.assertEqual(grounded_sale_reply(unknown), "А что именно продаёшь?")
        self.assertEqual(grounded_sale_reply(unknown, has_context=True), "")
        self.assertIn("как нерабочие", grounded_sale_reply(disk))
        self.assertIn("1 ТБ тут просто пример", grounded_sale_reply(disk))
        known = grounded_sale_reply("Когда дохлый Seagate на 4 ТБ выставишь на Авито?")
        self.assertIn("как нерабочие", known)
        self.assertNotIn("1 ТБ", known)
        self.assertEqual(
            grounded_sale_reply("ты не попал в тему", original=disk, has_context=True),
            grounded_sale_reply(disk),
        )
        for other in (
            "Когда рабочий Seagate на Авито выставлять?",
            "Как проверить дохлый Seagate перед продажей на Авито?",
            "Когда на Авито продашь рабочую RX 570, а дохлый HDD оставишь?",
            "Ты не попал в тему",
        ):
            with self.subTest(other=other):
                self.assertEqual(grounded_sale_reply(other), "")


class ChatMetricsTests(unittest.IsolatedAsyncioTestCase):
    def _message(self, text):
        return SimpleNamespace(
            chat=SimpleNamespace(id=42, type="private"),
            message_id=2,
            from_user=SimpleNamespace(id=42, username="kent"),
            text=text,
            caption=None,
            photo=None,
            sticker=None,
            reply_to_message=None,
        )

    def _bot(self):
        return SimpleNamespace(
            get_me=AsyncMock(
                return_value=SimpleNamespace(id=9, username="ponyeb228_bot")
            ),
            send_chat_action=AsyncMock(),
        )

    async def test_one_generation_is_logged_without_the_request_text(self):
        secret = "Секретный трамвайный маршрут 17"
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "metrics.db") as db:
                llm = SimpleNamespace(generate=AsyncMock(return_value="Да норм всё"))
                with (
                    patch(
                        "sanya.services.chat.send_burst_messages",
                        AsyncMock(return_value=[3]),
                    ),
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    self.assertLogs(level="INFO") as logs,
                ):
                    await process_chat_message(
                        self._message(secret), self._bot(), db=db, llm=llm
                    )
        lines = [line for line in logs.output if "llm_request" in line]
        self.assertEqual(len(lines), 1)
        line = lines[0]
        self.assertIn("chat_id=42", line)
        self.assertIn("user_id=42", line)
        self.assertIn("mode=CHAT", line)
        self.assertIn("generations=1", line)
        self.assertIn("retries=0", line)
        self.assertIn("fallback=False", line)
        self.assertIn("elapsed_ms=", line)
        self.assertNotIn(secret, line)
        self.assertNotIn("Да норм всё", line)

    async def test_retries_and_fallback_are_marked_in_the_log(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "metrics.db") as db:
                llm = SimpleNamespace(generate=AsyncMock(return_value=""))
                with (
                    patch(
                        "sanya.services.chat.send_burst_messages",
                        AsyncMock(return_value=[3]),
                    ),
                    patch("sanya.services.chat.keep_typing", AsyncMock()),
                    self.assertLogs(level="INFO") as logs,
                ):
                    await process_chat_message(
                        self._message("ну и денёк"), self._bot(), db=db, llm=llm
                    )
        line = next(line for line in logs.output if "llm_request" in line)
        self.assertIn("generations=2", line)
        self.assertIn("retries=1", line)
        self.assertIn("fallback=True", line)
