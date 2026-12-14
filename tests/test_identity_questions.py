import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from sanya.database import Database
from sanya.lore import VITYA_UID
from sanya.observations import extract_self_facts
from sanya.repository import Repository
from sanya.services.chat import process_chat_message
from sanya.services.dialogue_notes import _collect


class IdentityQuestionTests(unittest.IsolatedAsyncioTestCase):
    async def test_identity_questions_use_the_right_subject_even_in_rofl(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "identity.db"
        async with Database(path) as db:
            await db.run(Repository.set_chat_reply_mode, -100, "rofl")
            await db.run(Repository.set_chat_reply_level, -100, "lore", 0)
            await db.run(Repository.add_kent_fact_entry, 42, "Играет в шашки", "author")
            await db.run(
                Repository.record_self_facts, -100, 42, extract_self_facts("Люблю кофе")
            )
            await db.run(
                Repository.add_kent_fact_entry, 43, "Собирает пазлы", "guest", "Миша"
            )
            await db.run(
                Repository.save_message, -100, 1, None, 43, "guest", "user", "Привет"
            )
            bot = NS(get_me=AsyncMock(return_value=NS(id=9, username="ponyeb228_bot")))
            message = NS(
                chat=NS(id=-100, type="supergroup"),
                from_user=NS(id=42, username="author"),
                caption=None,
                photo=None,
                sticker=None,
                reply_to_message=None,
            )
            llm = NS(generate=AsyncMock(return_value="Вот что записано."))
            with (
                patch("sanya.services.chat.keep_typing", AsyncMock()),
                patch(
                    "sanya.services.chat.send_burst_messages",
                    AsyncMock(return_value=[]),
                ) as send,
                patch("sanya.services.chat.lookup_snippets", AsyncMock()) as search,
            ):
                for i, text, expected, excluded in (
                    (2, "спермер кто я", "Играет в шашки", "Собирает пазлы"),
                    (3, "Спермер, кто такой МИША?", "Собирает пазлы", "Играет в шашки"),
                    (4, "Спермер кто такой @guest", "Собирает пазлы", "Любит: кофе"),
                    (
                        5,
                        "Спермер кто такой Колян",
                        "Лор о кенте Nikolay",
                        "Играет в шашки",
                    ),
                    (
                        6,
                        "Спермер кто такой Спермер",
                        "Лор о кенте Спермер",
                        "Играет в шашки",
                    ),
                ):
                    with self.subTest(text=text):
                        message.text, message.message_id = text, i
                        await process_chat_message(message, bot, db=db, llm=llm)
                        call = llm.generate.await_args
                        turns = call.args[0]
                        self.assertEqual(len(turns), 1)
                        self.assertIn(expected, turns[0]["content"])
                        self.assertNotIn(excluded, turns[0]["content"])
                        self.assertNotIn("РОФЛ:", call.kwargs["system_prompt"])
                        if i == 2:
                            self.assertIn("Любит: кофе", turns[0]["content"])

                llm.generate.reset_mock()
                message.text, message.message_id = "Спермер кто такой Незнакомец", 7
                await process_chat_message(message, bot, db=db, llm=llm)
                llm.generate.assert_not_awaited()
                search.assert_not_awaited()
                self.assertIn("ничего не записано", send.await_args.args[3])

    async def test_empty_lore_notes_use_reply_or_fresh_dialogue_before_refusing(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "identity.db"
        async with Database(path) as db:
            bot = NS(get_me=AsyncMock(return_value=NS(id=9, username="ponyeb228_bot")))
            llm = NS(generate=AsyncMock(return_value="Noboby собирает серверы."))
            reply = NS(
                message_id=999,
                from_user=NS(id=43, username="other", first_name="Other"),
                text="nobody вчера говорил, что собирает серверы.",
                photo=None,
                sticker=None,
            )
            message = NS(
                chat=NS(id=-100, type="supergroup"),
                from_user=NS(id=42, username="author", first_name="Author"),
                message_id=1,
                text="Спермер, кто такой @nobody?",
                caption=None,
                photo=None,
                sticker=None,
                reply_to_message=reply,
            )
            with (
                patch("sanya.services.chat.keep_typing", AsyncMock()),
                patch(
                    "sanya.services.chat.send_burst_messages",
                    AsyncMock(return_value=[2]),
                ) as send,
            ):
                await process_chat_message(message, bot, db=db, llm=llm)
            llm.generate.assert_awaited()
            prompt = "\n".join(
                turn["content"] for turn in llm.generate.await_args.args[0]
            )
            self.assertIn("nobody вчера говорил", prompt)
            self.assertNotIn("ничего не записано", str(send.await_args))

            await db.run(
                Repository.save_message,
                -100,
                10,
                None,
                42,
                "author",
                "user",
                "nobody собирает серверы.",
            )
            llm.generate.reset_mock()
            message.message_id = 11
            message.reply_to_message = None
            with (
                patch("sanya.services.chat.keep_typing", AsyncMock()),
                patch(
                    "sanya.services.chat.send_burst_messages",
                    AsyncMock(return_value=[12]),
                ) as send,
            ):
                await process_chat_message(message, bot, db=db, llm=llm)
            llm.generate.assert_awaited()
            prompt = "\n".join(
                turn["content"] for turn in llm.generate.await_args.args[0]
            )
            self.assertIn("nobody собирает серверы", prompt)
            self.assertNotIn("ничего не записано", str(send.await_args))

    async def test_group_author_relationship_note_is_compact_and_private(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "rel.db"
        async with Database(path) as db:
            await db.run(
                Repository.set_persona_notes,
                42,
                "Витя-ПК — близкий кент, можно подколоть\n"
                "Секретный факт: боится пауков",
                "vitya",
                "Витя",
            )
            notes, _ = await db.run(
                _collect, 42, -100, "@ponyeb228 Саня, ты долбаеб", True
            )
            joined = " ".join(notes)
            self.assertIn("Автор: Витя", joined)
            self.assertIn("Отношения: близкий кент", joined)
            self.assertIn("дружеский стёб", joined)
            self.assertNotIn("пауков", joined)
            self.assertNotIn("Секретный", joined)
            self.assertNotIn("можно подколоть", joined)

            await db.run(
                Repository.set_persona_notes, 43, "Любит джаз", "other", "Другой"
            )
            notes, _ = await db.run(_collect, 43, -100, "Привет", True)
            self.assertNotIn("джаз", " ".join(notes))

    async def test_name_scope_ambiguity_and_self_without_profile(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "identity.db"
        async with Database(path) as db:
            await db.run(
                Repository.record_self_facts, -100, 42, extract_self_facts("Люблю кофе")
            )
            for uid in (43, 44):
                await db.run(
                    Repository.add_kent_fact_entry,
                    uid,
                    "Любит пазлы",
                    first_name="Миша",
                )
                await db.run(
                    Repository.save_message,
                    -100,
                    uid,
                    None,
                    uid,
                    "test",
                    "user",
                    "Привет",
                )
            for text, chat in (
                ("Кто такой Миша", -100),
                ("Кто такой Миша", -200),
                ("Кто я?", -200),
            ):
                self.assertEqual(
                    await db.run(_collect, 42, chat, text, True), ([], True)
                )
            notes, grounded = await db.run(_collect, 42, -100, "Кто я такой?", True)
            self.assertTrue(grounded)
            self.assertIn("Любит: кофе", " ".join(notes))
            self.assertFalse((await db.run(_collect, 42, -100, "Кто ты?", True))[1])

    async def test_named_kent_hardware_questions_are_grounded(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "identity.db"
        async with Database(path) as db:
            notes, grounded = await db.run(
                _collect, 42, 42, "Спермер, какая модель монитора у Коляна?", True
            )
            self.assertTrue(grounded)
            joined = " ".join(notes)
            self.assertIn("Лор о кенте Nikolay", joined)
            self.assertIn("модель — хз", joined)

            for text in ("какой монитор у Коляна?", "какая у Коляна видеокарта?"):
                with self.subTest(text=text):
                    notes, grounded = await db.run(_collect, 42, 42, text, True)
                    self.assertTrue(grounded)
                    self.assertIn("Лор о кенте Nikolay", " ".join(notes))

            for text in (
                "какой монитор купить для игр?",
                "Колян спрашивает, какой монитор купить?",
                "Колян вчера приходил",
                "Колян как-то спрашивал про монитор",
            ):
                with self.subTest(text=text):
                    self.assertEqual(
                        await db.run(_collect, 42, 42, text, True), ([], False)
                    )

    async def test_point_hardware_questions_use_topic_synonyms_and_constants(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "point.db"
        async with Database(path) as db:
            for text, expected in (
                (
                    "Какая видеокарта у Вити?",
                    ("Palit GamingPro", "RTX 3070 Ti", "~290 Вт"),
                ),
                ("Какой процессор у Вити?", ("i5-10400F", "Ryzen 7 5700X")),
                ("Что за видеокарта у Таеты?", ("GTX 1050",)),
            ):
                with self.subTest(text=text):
                    notes, grounded = await db.run(_collect, 42, -100, text, True)
                    joined = " ".join(notes)
                    self.assertTrue(grounded)
                    self.assertIn("Лор о кенте", joined)
                    self.assertNotIn("ничего не записано", joined)
                    for value in expected:
                        self.assertIn(value, joined)

            notes, grounded = await db.run(
                _collect, 42, 42, "Какой монитор у Коляна?", True
            )
            joined = " ".join(notes)
            self.assertTrue(grounded)
            self.assertIn("Лор о кенте Nikolay", joined)
            self.assertIn("модель — хз", joined)

    async def test_legacy_built_in_profile_entry_is_recognized(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "legacy.db"
        async with Database(path) as db:
            old_text = (
                "Витёк — старый кореш с авито. Сборка на RTX 3070 Ti, "
                "проц i5-10400F, катал сталкер."
            )

            def replace(repo):
                with repo.connection as conn:
                    conn.execute(
                        "UPDATE kent_facts_entries SET content=? WHERE user_id=?",
                        (old_text, VITYA_UID),
                    )

            await db.run(replace)
            await db.run(
                Repository.add_kent_fact_entry,
                VITYA_UID,
                "Ручная заметка: любит рыбалку",
                added_by=1,
            )
            notes, grounded = await db.run(
                _collect, 42, -100, "Какая видеокарта у Вити?", True
            )
            joined = " ".join(notes)
            self.assertTrue(grounded)
            self.assertIn("Palit GamingPro", joined)
            self.assertIn("RTX 3070 Ti", joined)
            self.assertNotIn("ничего не записано", joined)

    async def test_relationship_note_excludes_kolyan_buyer_and_negated_close(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "rel.db"
        async with Database(path) as db:
            notes, _ = await db.run(_collect, 207620287, -100, "Привет", True)
            joined = " ".join(notes)
            self.assertNotIn("подколы допустимы", joined)
            self.assertNotIn("близкий кент", joined)

            await db.run(
                Repository.set_persona_notes,
                45,
                "Покупатель, близкий друг",
                "buyer",
                "Buyer",
            )
            notes, _ = await db.run(_collect, 45, -100, "Привет", True)
            self.assertNotIn("подколы допустимы", " ".join(notes))

            await db.run(
                Repository.set_persona_notes,
                46,
                "Не близкий друг, просто сосед",
                "neighbor",
                "Neighbor",
            )
            notes, _ = await db.run(_collect, 46, -100, "Привет", True)
            self.assertNotIn("подколы допустимы", " ".join(notes))

    async def test_granular_profile_returns_only_matching_facts_for_point_question(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "facts.db"
        async with Database(path) as db:
            await db.run(
                Repository.add_kent_fact_entry,
                43,
                "Любит кофе и джаз. У него монитор Dell 27 дюймов. "
                "Видеокарта RTX 3070. Играет в шахматы.",
                "kent43",
                "Кент43",
            )
            await db.run(
                Repository.save_message,
                -100,
                1,
                None,
                43,
                "kent43",
                "user",
                "Привет",
            )
            notes, grounded = await db.run(
                _collect,
                42,
                -100,
                "Спермер, какая модель монитора у @kent43?",
                True,
            )
            joined = " ".join(notes)
            self.assertTrue(grounded)
            self.assertIn("Лор о кенте kent43", joined)
            self.assertIn("Dell", joined)
            self.assertNotIn("RTX 3070", joined)
            self.assertNotIn("кофе", joined)
            self.assertNotIn("шахматы", joined)

    async def test_unknown_point_fact_uses_short_card_without_other_traits(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "unknown.db"
        async with Database(path) as db:
            await db.run(
                Repository.add_kent_fact_entry,
                44,
                "У него видеокарта RTX 3070. Любит кофе.",
                "kent44",
                "Кент44",
            )
            await db.run(
                Repository.save_message,
                -100,
                1,
                None,
                44,
                "kent44",
                "user",
                "Привет",
            )
            notes, grounded = await db.run(
                _collect, 42, -100, "Какой монитор у @kent44?", True
            )
            joined = " ".join(notes)
            self.assertTrue(grounded)
            self.assertIn("Лор о кенте kent44", joined)
            self.assertIn("ничего не записано", joined)
            self.assertNotIn("RTX 3070", joined)
            self.assertNotIn("кофе", joined)

    async def test_ask_about_kents_still_returns_overview_cards(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "overview.db"
        async with Database(path) as db:
            notes, grounded = await db.run(
                _collect, 42, -100, "Спермер, расскажи про кента", True
            )
            joined = " ".join(notes)
            self.assertTrue(grounded)
            self.assertGreaterEqual(len(notes), 2)
            self.assertIn("Лор о кенте Витя-ПК", joined)
            self.assertIn("Витёк", joined)
            self.assertIn("Лор о кенте Nikolay", joined)
            self.assertIn("Колян", joined)

    async def test_group_relationship_note_stays_compact_with_granular_profile(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "group-rel.db"
        async with Database(path) as db:
            await db.run(
                Repository.set_persona_notes,
                42,
                "Витя-ПК — близкий кент, можно подколоть. "
                "Секретный факт: боится пауков. Любит джаз.",
                "vitya",
                "Витя",
            )
            notes, _ = await db.run(
                _collect, 42, -100, "@ponyeb228 Саня, ты долбаеб", True
            )
            joined = " ".join(notes)
            self.assertIn("Автор: Витя", joined)
            self.assertIn("Отношения: близкий кент", joined)
            self.assertIn("дружеский стёб", joined)
            self.assertNotIn("пауков", joined)
            self.assertNotIn("джаз", joined)
