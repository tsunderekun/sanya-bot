import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace as NS
from unittest.mock import patch

from sanya.database import Database
from sanya.member_worker import _proxy, sync_chat
from sanya.repository import Repository


class FakeClient:
    def __init__(self, users=(), error=None):
        self.users = list(users)
        self.error = error

    async def iter_participants(self, chat_id, aggressive=True):
        if self.error is not None:
            raise self.error
        for user in self.users:
            yield user


class MemberWorkerTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.db = await self.enterAsyncContext(Database(Path(temp) / "worker.db"))

    def test_proxy_parsing(self):
        with patch(
            "sanya.member_worker.TELEGRAM_PROXY",
            "socks5://user:pass@127.0.0.1:1080",
        ):
            proxy = _proxy()
        self.assertEqual(proxy["proxy_type"], "socks5")
        self.assertEqual(proxy["addr"], "127.0.0.1")
        self.assertEqual(proxy["port"], 1080)
        self.assertEqual(proxy["username"], "user")
        self.assertEqual(proxy["password"], "pass")
        self.assertFalse(proxy["rdns"])

        with patch(
            "sanya.member_worker.TELEGRAM_PROXY", "socks5h://127.0.0.1:1080"
        ):
            self.assertTrue(_proxy()["rdns"])

        with patch("sanya.member_worker.TELEGRAM_PROXY", ""):
            self.assertIsNone(_proxy())

        with patch("sanya.member_worker.TELEGRAM_PROXY", "ftp://127.0.0.1:21"):
            self.assertIsNone(_proxy())

        with patch(
            "sanya.member_worker.TELEGRAM_PROXY", "http://127.0.0.1:notaport"
        ), self.assertLogs("sanya.member_worker", level="WARNING"):
            self.assertIsNone(_proxy())

    async def test_empty_sync_keeps_cached_members(self):
        await self.db.run(Repository.register_member_sync_chat, -100, "Test chat")
        await self.db.run(
            Repository.replace_chat_members, -100, [(2, "Аня", "", "", False)]
        )
        count = await sync_chat(FakeClient([]), self.db, -100)
        self.assertIsNone(count)
        roster = await self.db.run(Repository.get_member_roster, -100)
        self.assertEqual([row["user_id"] for row in roster["members"]], [2])
        self.assertIn("участники не получены", roster["last_error"])

    async def test_worker_exits_without_api_credentials(self):
        with (
            patch("sanya.member_worker.BOT_TOKEN", "123:test"),
            patch("sanya.member_worker.TELEGRAM_API_ID", 0),
            patch("sanya.member_worker.TELEGRAM_API_HASH", ""),
        ):
            from sanya.member_worker import run_worker

            self.assertEqual(await run_worker(), 0)

    async def test_sync_chat_stores_non_bot_members(self):
        await self.db.run(Repository.register_member_sync_chat, -100, "Test chat")
        client = FakeClient(
            [
                NS(
                    id=2,
                    first_name="Аня",
                    last_name="Петрова",
                    username="anya",
                    bot=False,
                    deleted=False,
                ),
                NS(
                    id=3,
                    first_name="Bot",
                    last_name="",
                    username="bot",
                    bot=True,
                    deleted=False,
                ),
            ]
        )
        count = await sync_chat(client, self.db, -100)
        self.assertEqual(count, 1)
        roster = await self.db.run(Repository.get_member_roster, -100)
        self.assertEqual([row["user_id"] for row in roster["members"]], [2])
        self.assertIsNotNone(roster["last_synced_at"])
        self.assertIsNone(roster["last_error"])

    async def test_sync_chat_marks_permission_error(self):
        class ChatAdminRequiredError(Exception):
            pass

        await self.db.run(Repository.register_member_sync_chat, -100, "Test chat")
        count = await sync_chat(
            FakeClient(error=ChatAdminRequiredError("admin required")),
            self.db,
            -100,
        )
        self.assertIsNone(count)
        roster = await self.db.run(Repository.get_member_roster, -100)
        self.assertIn("бот не админ", roster["last_error"])

    async def test_sync_queue_prioritizes_requests_and_backs_off(self):
        await self.db.run(Repository.register_member_sync_chat, -100, "A")
        due = await self.db.run(Repository.list_member_sync_chats, 900, 300, 10)
        self.assertEqual(due, [(-100, "A")])

        await self.db.run(Repository.mark_member_sync_started, -100)
        self.assertEqual(
            await self.db.run(Repository.list_member_sync_chats, 900, 300, 10), []
        )
        await self.db.run(Repository.mark_member_sync_failed, -100, "temporary")
        self.assertEqual(
            await self.db.run(Repository.list_member_sync_chats, 900, 300, 10), []
        )
        self.assertEqual(
            await self.db.run(Repository.list_member_sync_chats, 900, -1, 10),
            [(-100, "A")],
        )

        await self.db.run(Repository.mark_member_sync_finished, -100)
        self.assertEqual(
            await self.db.run(Repository.list_member_sync_chats, 900, -1, 10), []
        )

        await self.db.run(Repository.request_member_sync, -100, "A")
        self.assertEqual(
            await self.db.run(Repository.list_member_sync_chats, 900, -1, 10),
            [(-100, "A")],
        )

    async def test_replace_chat_members_drops_old_rows(self):
        await self.db.run(
            Repository.replace_chat_members, -100, [(2, "A", "", "", False)]
        )
        await self.db.run(
            Repository.replace_chat_members, -100, [(3, "B", "", "", False)]
        )
        roster = await self.db.run(Repository.get_member_roster, -100)
        self.assertEqual([row["user_id"] for row in roster["members"]], [3])
