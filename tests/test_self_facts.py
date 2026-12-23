import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.enums import ChatType, MessageEntityType

from sanya.database import Database
from sanya.handlers.chat import handle_message
from sanya.observations import extract_self_facts, message_self_facts
from sanya.repository import Repository
from sanya.services.chat import (
    _latest_self_fact,
    _strip_old_self_facts,
    process_chat_message,
)
from sanya.services.dialogue_notes import _collect
from sanya.services.queue import EnqueueResult


class SelfFactParserTests(unittest.TestCase):
    def test_explicit_statements(self):
        samples = {
            "У меня RTX 3070 + Ryzen 5 5600": {"hardware_gpu", "hardware_cpu"},
            "У меня стоит B550": {"hardware_platform"},
            "Купила себе Galaxy S23 Ultra!": {"device"},
            "Поставил себе Windows 11": {"os"},
            "Играю в CS 1.6.": {"game"},
            "Люблю кофе": {"preference:кофе"},
            "Я ненавижу пиццу с ананасами!": {"preference:ананасы в пицце"},
            "Предпочитаю Debian": {"preference:debian"},
            "Мне нравятся документалки": {"preference:документалки"},
            "Мне не нравится джаз": {"preference:джаз"},
            "Коллекционирую марки": {"activity:коллекционирую:марки"},
            "Играю в бадминтон": {"activity:играю в:бадминтон"},
            "Часто читаю фантастику": {"activity:читаю:фантастику"},
            "Умею чинить велосипеды": {"activity:умею:чинить велосипеды"},
        }
        for text, expected in samples.items():
            with self.subTest(text=text):
                self.assertEqual(set(dict(extract_self_facts(text))), expected)

    def test_rejects_ambiguous_or_unrelated_text(self):
        for text in (
            "У друга RTX 3070",
            "У @another стоит RTX 3070",
            "У меня будет RTX 3070",
            "У меня не RTX 3070",
            "Хочу купить RTX 3070",
            "У меня RTX 3070 или RTX 3080",
            "У меня RTX 3070?",
            "У меня RTX 3070, а у друга RX 570",
            "«У меня RTX 3070»",
            "/setkent у меня RTX 3070",
            "У меня RTX 3070\nу друга RX 570",
            "Я работаю в компании",
            "Люблю кофе?",
            "Люблю кофе, а вот друг — нет",
            "Он любит кофе",
            "Не знаю, люблю ли я кофе",
            "Ненавижу @somebody",
            "Люблю кофе у себя на улице X",
            "Люблю музыку, но не джаз",
            "Увлекаюсь джазом?",
            "Мне нравится Анна Примерова",
            "Коллекционирую номера банковских карт",
            "Мне нравится интимная переписка",
            "Смотрю договоры под NDA",
            "Слушаю коллегу",
            "Занимаюсь своим лечением",
        ):
            with self.subTest(text=text):
                self.assertEqual(extract_self_facts(text), ())

    def test_rejects_private_pronouns_and_family(self):
        for text in (
            "Люблю свою работу",
            "Люблю мою работу",
            "Люблю твою работу",
            "Люблю жену",
            "Люблю мужа",
            "Люблю брата",
            "Люблю сестру",
        ):
            with self.subTest(text=text):
                self.assertEqual(extract_self_facts(text), ())

    def test_ignores_telegram_quotes_and_forwards(self):
        for metadata in (
            {"forward_origin": object()},
            {"sender_chat": object()},
            {"entities": [SimpleNamespace(type=MessageEntityType.BLOCKQUOTE)]},
        ):
            self.assertEqual(
                message_self_facts(SimpleNamespace(**metadata), "У меня RTX 3070"), ()
            )


class SelfFactFreshnessTests(unittest.TestCase):
    def test_latest_self_fact_covers_hardware_preferences_place_and_job(self):
        samples = {
            "я не люблю кофе": "не люблю кофе",
            "У меня теперь RTX 4080": "RTX 4080",
            "Мой телефон теперь Xiaomi": "Xiaomi",
            "Я живу в Питере": "Питере",
            "Я работаю электриком": "электриком",
        }
        for text, expected in samples.items():
            with self.subTest(text=text):
                self.assertIn(
                    expected,
                    _latest_self_fact([{"role": "user", "content": text}]),
                )
        history = [
            {"role": "user", "content": "У меня RTX 3070"},
            {"role": "assistant", "content": "Норм карта"},
            {"role": "user", "content": "У меня теперь RTX 4080"},
        ]
        self.assertIn("RTX 4080", _latest_self_fact(history))

    def test_strip_old_auto_fact_by_topic_keeps_unrelated_facts(self):
        notes = [
            "Лор о собеседнике: Кент (@kent). Это не Саня: Саня — ты. "
            "Зови по имени, без подхалимажа.",
            "Со слов собеседника в этом чате (при расхождении верь ручному лору): "
            "Видеокарта: RTX 3070; Любит: кофе",
            "Лор о собеседнике: Eval (@eval_user); Пользователь любит джаз.",
        ]
        gpu = " ".join(_strip_old_self_facts(notes, "у меня теперь RTX 4080"))
        self.assertNotIn("RTX 3070", gpu)
        self.assertIn("Любит: кофе", gpu)
        self.assertIn("Пользователь любит джаз", gpu)
        coffee = " ".join(_strip_old_self_facts(notes, "я не люблю кофе"))
        self.assertNotIn("Любит: кофе", coffee)
        self.assertIn("Видеокарта: RTX 3070", coffee)
        self.assertIn("Пользователь любит джаз", coffee)
        place = " ".join(
            _strip_old_self_facts(
                ["Лор о собеседнике: Пользователь живёт в Москве."],
                "я живу в Питере",
            )
        )
        self.assertNotIn("Москве", place)


class SelfFactIntegrationTests(unittest.IsolatedAsyncioTestCase):
    async def test_fresh_dialogue_overrides_saved_auto_fact(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        async with Database(root / "memory.db") as db:
            await db.run(
                Repository.record_self_facts,
                -1001,
                42,
                extract_self_facts("У меня RTX 3070"),
            )
            await db.run(
                Repository.save_message,
                -1001,
                1,
                None,
                42,
                "kent",
                "user",
                "У меня теперь RTX 4080",
            )
            bot = SimpleNamespace(
                get_me=AsyncMock(
                    return_value=SimpleNamespace(id=99, username="test_bot")
                )
            )
            llm = SimpleNamespace(generate=AsyncMock(return_value="У тебя RTX 4080"))
            message = SimpleNamespace(
                chat=SimpleNamespace(id=-1001, type="supergroup"),
                message_id=2,
                from_user=SimpleNamespace(
                    id=42, username="kent", first_name="Кент"
                ),
                text="Спермер, что у меня за видеокарта?",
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
                patch("sanya.services.chat.lookup_snippets", AsyncMock()),
            ):
                await process_chat_message(message, bot, db=db, llm=llm)
            prompt = "\n".join(
                turn["content"] for turn in llm.generate.await_args.args[0]
            )
            self.assertIn("RTX 4080", prompt)
            self.assertNotIn("RTX 3070", prompt)

    async def test_new_member_is_learned_quietly_and_only_in_the_group(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        async with Database(root / "memory.db") as db:
            user_id, chat_id = 42, -1001
            message = SimpleNamespace(
                from_user=SimpleNamespace(
                    id=user_id, is_bot=False, username="new_member", first_name="Кент"
                ),
                chat=SimpleNamespace(
                    id=chat_id, type=ChatType.SUPERGROUP, title="Тест"
                ),
                message_id=1,
                reply_to_message=None,
                text="У меня RTX 3070",
                caption=None,
                photo=None,
                sticker=None,
            )
            bot = SimpleNamespace(
                get_me=AsyncMock(
                    return_value=SimpleNamespace(id=99, username="test_bot")
                )
            )
            requests = SimpleNamespace(enqueue=AsyncMock(return_value=EnqueueResult.ACCEPTED))
            with patch("sanya.handlers.chat.try_react_whale", AsyncMock()) as react:
                await handle_message(message, bot, db, requests)
                message.text, message.message_id = "Ненавижу пиццу с ананасами", 2
                await handle_message(message, bot, db, requests)
                message.text, message.message_id = "Коллекционирую марки", 3
                message.reply_to_message = SimpleNamespace(
                    message_id=99, from_user=SimpleNamespace(id=99), photo=None
                )
                await handle_message(message, bot, db, requests)
                react.assert_not_awaited()
                requests.enqueue.assert_awaited_once()
                requests.enqueue.reset_mock()
                message.chat = SimpleNamespace(id=user_id, type=ChatType.PRIVATE)
                message.reply_to_message = None
                message.text = "У меня RTX 4080"
                await handle_message(message, bot, db, requests)
                requests.enqueue.assert_awaited_once()

            await db.run(
                Repository.record_auto_fact,
                "user",
                user_id,
                "hardware_gpu",
                "Старый автофакт",
            )
            profile = await db.run(Repository.get_user_profile, user_id)
            self.assertEqual(profile["user_name"], "new_member")
            self.assertFalse(profile["persona_notes"])
            self.assertEqual(
                await db.run(Repository.get_kent_fact_entries, user_id), []
            )
            facts = await db.run(Repository.get_self_facts, chat_id, user_id)
            self.assertCountEqual(
                [(f["fact_text"], f["mention_count"]) for f in facts],
                [
                    ("Видеокарта: RTX 3070", 1),
                    ("Ненавидит: ананасы в пицце", 1),
                    ("Коллекционирует: марки", 1),
                ],
            )
            self.assertEqual(
                await db.run(Repository.get_self_facts, user_id, user_id), []
            )
            group_notes, _ = await db.run(_collect, user_id, chat_id, "", True)
            other_notes, _ = await db.run(_collect, user_id, -1002, "", True)
            self.assertIn("RTX 3070", " ".join(group_notes))
            self.assertNotIn("Старый автофакт", " ".join(group_notes))
            self.assertNotIn("RTX 3070", " ".join(other_notes))

    async def test_preference_updates_and_forget_keeps_manual_lore(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        async with Database(root / "memory.db") as db:
            for text in (
                "Мне нравится джаз",
                "Терпеть не могу джаз",
                "Люблю кофе",
                "Не люблю кофе",
            ):
                await db.run(
                    Repository.record_self_facts, -1001, 42, extract_self_facts(text)
                )
            await db.run(Repository.add_kent_fact_entry, 42, "Играет в шахматы")
            notes, grounded = await db.run(_collect, 42, -1001, "Что я люблю?", True)
            self.assertTrue(grounded)
            self.assertIn("Не любит: кофе", " ".join(notes))
            self.assertIn("Терпеть не может: джаз", " ".join(notes))
            self.assertNotIn("Любит: джаз", " ".join(notes))
            for chat, user in ((-1002, 42), (-1001, 43)):
                notes, _ = await db.run(_collect, user, chat, "Что я люблю?", True)
                self.assertEqual(notes, [])
            notes, _ = await db.run(_collect, 42, 42, "Что я люблю?", True)
            self.assertIn("Лор о собеседнике", " ".join(notes))
            self.assertIn("Это не Саня: Саня — ты", " ".join(notes))
            self.assertIn("Играет в шахматы", " ".join(notes))
            await db.run(Repository.clear_user_data, 42)
            self.assertEqual(await db.run(Repository.get_self_facts, -1001, 42), [])
            self.assertEqual(
                (await db.run(Repository.get_kent_fact_entries, 42))[0]["content"],
                "Играет в шахматы",
            )
