import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import AsyncMock, patch

from aiogram.exceptions import TelegramBadRequest, TelegramRetryAfter
from aiogram.methods import GetChatMember

from sanya.database import Database
from sanya.handlers.mention_all import (
    _CALL,
    all_consent,
    mention_all,
    wait_pending,
)
from sanya.repository import Repository


def member(uid, status="member", *, name="Кент", is_bot=False, is_member=False):
    return NS(
        status=status,
        is_member=is_member,
        user=NS(id=uid, first_name=name, last_name="", username="", is_bot=is_bot),
    )


def roster_row(uid, *, name="Кент", is_bot=0):
    return {
        "user_id": uid,
        "first_name": name,
        "last_name": "",
        "username": "",
        "is_bot": is_bot,
    }


def fake_db(*, roster=None, allowed=()):
    allowed = set(allowed)
    roster = roster or {
        "members": [],
        "last_synced_at": None,
        "last_attempt_at": None,
        "last_error": None,
    }

    async def run(method, *args):
        if method is Repository.list_all_allowed:
            return set(allowed)
        if method is Repository.get_member_roster:
            return roster
        if method in (
            Repository.request_member_sync,
            Repository.register_member_sync_chat,
        ):
            return None
        raise AssertionError(f"unexpected repository call: {method}")

    return NS(run=AsyncMock(side_effect=run))


def group_message(uid, *, text=None, chat_id=-100):
    return NS(
        chat=NS(id=chat_id, type="supergroup", title="Test chat"),
        from_user=member(uid).user,
        sender_chat=None,
        forward_origin=None,
        text=text,
        reply=AsyncMock(),
    )


class MentionAllTests(unittest.IsolatedAsyncioTestCase):
    def test_call_is_a_separate_first_word(self):
        self.assertTrue(_CALL.match(" @ALL сбор"))
        self.assertFalse(_CALL.match("@all123"))
        self.assertFalse(_CALL.match("пример @all"))

    async def test_regular_member_cannot_call_all(self):
        message = group_message(2)
        bot = NS(get_chat_administrators=AsyncMock(return_value=[member(1)]))
        db = fake_db(allowed=[1, 2])
        cooldowns = {}
        await mention_all(message, bot, db, cooldowns)
        self.assertIn("только админ", message.reply.await_args.args[0])
        self.assertEqual(cooldowns, {})
        db.run.assert_not_awaited()

    async def test_roster_tags_allowed_members_without_member_lookups(self):
        message = group_message(1)
        bot = NS(
            get_chat_administrators=AsyncMock(return_value=[member(1)]),
            get_chat_member=AsyncMock(),
        )
        db = fake_db(
            roster={
                "members": [
                    roster_row(2, name="Аня"),
                    roster_row(3, name="Боря"),
                    roster_row(4, is_bot=1),
                ],
                "last_synced_at": "2026-12-11 12:00:00",
                "last_attempt_at": None,
                "last_error": None,
            },
            allowed={2, 4},
        )
        await mention_all(message, bot, db, {})
        await wait_pending()
        text = message.reply.await_args.args[0]
        self.assertIn('tg://user?id=2"', text)
        self.assertNotIn('tg://user?id=3"', text)
        self.assertNotIn('tg://user?id=4"', text)
        self.assertIn("из 2", text)
        bot.get_chat_member.assert_not_awaited()

    async def test_roster_looks_up_only_newly_consented_members(self):
        message = group_message(1)
        bot = NS(
            get_chat_administrators=AsyncMock(return_value=[member(1)]),
            get_chat_member=AsyncMock(return_value=member(3)),
        )
        db = fake_db(
            roster={
                "members": [roster_row(2)],
                "last_synced_at": "2026-12-11 12:00:00",
                "last_attempt_at": None,
                "last_error": None,
            },
            allowed={2, 3},
        )
        await mention_all(message, bot, db, {})
        await wait_pending()
        text = message.reply.await_args.args[0]
        self.assertIn('tg://user?id=2"', text)
        self.assertIn('tg://user?id=3"', text)
        bot.get_chat_member.assert_awaited_once_with(-100, 3)

    async def test_roster_adds_allowed_admin_missing_from_cache(self):
        message = group_message(1)
        bot = NS(
            get_chat_administrators=AsyncMock(
                return_value=[member(1), member(2)]
            ),
            get_chat_member=AsyncMock(),
        )
        db = fake_db(
            roster={
                "members": [roster_row(3)],
                "last_synced_at": "2026-12-11 12:00:00",
                "last_attempt_at": None,
                "last_error": None,
            },
            allowed={2, 3},
        )
        await mention_all(message, bot, db, {})
        await wait_pending()
        text = message.reply.await_args.args[0]
        self.assertIn('tg://user?id=2"', text)
        self.assertIn('tg://user?id=3"', text)
        bot.get_chat_member.assert_not_awaited()

    async def test_partial_lookup_tags_only_confirmed_and_allowed_people(self):
        message = group_message(1)
        stale = TelegramBadRequest(
            GetChatMember(chat_id=message.chat.id, user_id=3),
            "PARTICIPANT_ID_INVALID",
        )
        limited = TelegramRetryAfter(
            GetChatMember(chat_id=message.chat.id, user_id=4),
            "Flood control",
            30,
        )
        bot = NS(
            get_chat_administrators=AsyncMock(return_value=[member(1)]),
            get_chat_member=AsyncMock(
                side_effect=[member(2), stale, limited, member(5, "left")]
            ),
        )
        db = fake_db(allowed=[1, 2, 3, 4, 5, 6])
        cooldowns = {}
        with (
            patch("sanya.handlers.mention_all.monotonic", return_value=100),
            self.assertLogs("sanya.handlers.mention_all", "WARNING"),
        ):
            await mention_all(message, bot, db, cooldowns)
            await wait_pending()
            self.assertEqual(bot.get_chat_member.await_count, 4)
            text = message.reply.await_args.args[0]
            self.assertIn('tg://user?id=2"', text)
            self.assertEqual(text.count("tg://user?id="), 1)
            self.assertIn("не всех", text)
            await mention_all(message, bot, db, cooldowns)
            self.assertIn("5:00", message.reply.await_args.args[0])

    async def test_scope_and_membership_confirmation(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "test.db"
        message = group_message(1)
        members = {
            3: member(3, name="<Гость&>"),
            4: member(4, "left"),
            5: member(5, is_bot=True),
            6: member(6, "restricted", is_member=True),
            7: member(7, "restricted"),
        }
        bot = NS(
            get_chat_administrators=AsyncMock(return_value=[member(1), member(2)]),
            get_chat_member=AsyncMock(side_effect=lambda _, uid: members[uid]),
        )
        async with Database(path) as db:
            for uid in (2, 3, 4, 5, 6, 7):
                await db.run(Repository.set_all_consent, -100, uid, "allowed")
            cooldowns = {}
            with patch("sanya.handlers.mention_all.monotonic", return_value=100):
                await mention_all(message, bot, db, cooldowns)
                await wait_pending()
            text = message.reply.await_args.args[0]
            for uid in (2, 3, 6):
                self.assertIn(f'tg://user?id={uid}"', text)
            self.assertIn("&lt;Гость&amp;&gt;", text)
            self.assertEqual(text.count("tg://user?id="), 3)
            self.assertEqual(bot.get_chat_member.await_count, 5)
            with patch("sanya.handlers.mention_all.monotonic", return_value=100):
                await mention_all(message, bot, db, cooldowns)
            self.assertIn("5:00", message.reply.await_args.args[0])
            self.assertEqual(bot.get_chat_member.await_count, 5)

    async def test_consent_filters_speakers_before_lookup(self):
        message = group_message(1)
        bot = NS(
            get_chat_administrators=AsyncMock(return_value=[member(1)]),
            get_chat_member=AsyncMock(return_value=member(2)),
        )
        db = fake_db(allowed=[2])
        await mention_all(message, bot, db, {})
        await wait_pending()
        self.assertIn('tg://user?id=2"', message.reply.await_args.args[0])
        self.assertNotIn('tg://user?id=3"', message.reply.await_args.args[0])
        bot.get_chat_member.assert_awaited_once_with(-100, 2)

    async def test_consent_works_without_prior_messages(self):
        message = group_message(1)
        bot = NS(
            get_chat_administrators=AsyncMock(return_value=[member(1)]),
            get_chat_member=AsyncMock(side_effect=lambda _, uid: member(uid)),
        )
        db = fake_db(allowed=[2])
        await mention_all(message, bot, db, {})
        await wait_pending()
        self.assertIn('tg://user?id=2"', message.reply.await_args.args[0])
        bot.get_chat_member.assert_awaited_once_with(-100, 2)

    async def test_group_cooldown_is_shared_for_authorized_callers(self):
        message = group_message(4)
        bot = NS(get_chat_administrators=AsyncMock(return_value=[member(1), member(4)]))
        db = fake_db(allowed=[1, 4])
        cooldowns = {}
        for now, chat_id, uid, expected in (
            (0, -100, 4, 'tg://user?id=1"'),
            (299, -100, 1, "0:01"),
            (300, -100, 1, 'tg://user?id=4"'),
            (301, -100, 1, "4:59"),
            (301, -200, 1, 'tg://user?id=4"'),
        ):
            with self.subTest(now=now, chat=chat_id, uid=uid):
                message.chat.id = chat_id
                message.from_user = member(uid).user
                with patch("sanya.handlers.mention_all.monotonic", return_value=now):
                    await mention_all(message, bot, db, cooldowns)
                    await wait_pending()
                self.assertIn(expected, message.reply.await_args.args[0])

    async def test_anonymous_admin_and_multiple_batches(self):
        chat = NS(id=-100, type="supergroup")
        message = NS(
            chat=chat,
            from_user=member(1, is_bot=True).user,
            sender_chat=chat,
            forward_origin=None,
            reply=AsyncMock(),
        )
        admins = [member(i) for i in range(2, 23)]
        bot = NS(get_chat_administrators=AsyncMock(return_value=admins))
        db = fake_db(allowed=range(2, 23))
        await mention_all(message, bot, db, {})
        await wait_pending()
        self.assertEqual(
            [
                call.args[0].count("tg://user?id=")
                for call in message.reply.await_args_list
            ],
            [20, 1],
        )

    async def test_bot_owner_can_call_without_group_admin_rights(self):
        message = group_message(42)
        bot = NS(
            get_chat_administrators=AsyncMock(return_value=[member(1)]),
            get_chat_member=AsyncMock(return_value=member(1)),
        )
        db = fake_db(allowed=[1, 42])
        with patch("sanya.handlers.mention_all.ADMIN_IDS", {42}):
            await mention_all(message, bot, db, {})
        await wait_pending()
        self.assertIn('tg://user?id=1"', message.reply.await_args.args[0])

    async def test_consent_status_on_off_and_private_hint(self):
        path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "test.db"
        async with Database(path) as db:
            message = group_message(5, text="/allme")
            await all_consent(message, db)
            self.assertIn("По умолчанию", message.reply.await_args.args[0])

            message.text = "/allme on"
            await all_consent(message, db)
            self.assertIn("можно звать", message.reply.await_args.args[0])
            self.assertEqual(
                await db.run(Repository.get_all_consent, -100, 5), "allowed"
            )

            message.text = "/allme off"
            await all_consent(message, db)
            self.assertIn("больше не зовут", message.reply.await_args.args[0])
            self.assertEqual(
                await db.run(Repository.get_all_consent, -100, 5), "denied"
            )

            message.text = "/allme maybe"
            await all_consent(message, db)
            self.assertIn("Использование", message.reply.await_args.args[0])

            private = NS(
                chat=NS(id=5, type="private"),
                from_user=member(5).user,
                sender_chat=None,
                text="/allme on",
                reply=AsyncMock(),
            )
            await all_consent(private, db)
            self.assertIn("работает в группе", private.reply.await_args.args[0])

    async def test_handler_returns_before_the_member_sweep_finishes(self):
        gate = asyncio.Event()

        async def get_member(chat_id, uid):
            await gate.wait()
            return member(uid)

        message = group_message(1)
        bot = NS(
            get_chat_administrators=AsyncMock(return_value=[member(1)]),
            get_chat_member=AsyncMock(side_effect=get_member),
        )
        db = fake_db(allowed=[2])
        cooldowns = {}
        await mention_all(message, bot, db, cooldowns)
        # The handler is already done while the sweep still waits on Telegram.
        self.assertIn(-100, cooldowns)
        message.reply.assert_not_awaited()
        gate.set()
        await wait_pending()
        self.assertIn('tg://user?id=2"', message.reply.await_args.args[0])

    async def test_broadcast_failure_is_logged_and_cooldown_is_released(self):
        message = group_message(1)
        bot = NS(get_chat_administrators=AsyncMock(return_value=[member(1)]))
        db = NS(run=AsyncMock(side_effect=RuntimeError("db down")))
        cooldowns = {}
        await mention_all(message, bot, db, cooldowns)
        self.assertIn(-100, cooldowns)
        with self.assertLogs("sanya.handlers.mention_all", "ERROR"):
            await wait_pending()
        self.assertEqual(cooldowns, {})
        message.reply.assert_awaited_once()
        self.assertIn("Не получилось разослать", message.reply.await_args.args[0])
