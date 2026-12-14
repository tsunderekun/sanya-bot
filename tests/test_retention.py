import asyncio
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sanya.database import Database
from sanya.main import _db_maintenance
from sanya.repository import Repository
from sanya.services.retention import prune_all_chats, prune_chat_history
from sanya.services.stickers import send_sanya_sticker


async def _save(db, chat_id, message_id, reply_to_id=None, content="msg"):
    ok = await db.run(
        Repository.save_message,
        chat_id,
        message_id,
        reply_to_id,
        42,
        "kent",
        "user",
        content,
    )
    assert ok


class RetentionTests(unittest.IsolatedAsyncioTestCase):
    async def test_prunes_only_messages_beyond_limit(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "memory.db") as db:
                for mid in range(1, 6):
                    await _save(db, -100, mid, content=f"m{mid}")
                await _save(db, -200, 1, content="other")

                removed = await db.run(prune_chat_history, -100, keep_last=3)

                self.assertEqual(removed, 2)
                rows = await db.run(
                    lambda repo: repo.connection.execute(
                        "SELECT message_id FROM messages WHERE chat_id = ? "
                        "ORDER BY message_id",
                        (-100,),
                    ).fetchall()
                )
                self.assertEqual([r[0] for r in rows], [3, 4, 5])
                self.assertIsNotNone(
                    await db.run(Repository.get_message, -200, 1)
                )

    async def test_keeps_messages_within_limit_and_idempotent(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "memory.db") as db:
                for mid in range(1, 5):
                    await _save(db, -100, mid, content=f"m{mid}")

                self.assertEqual(
                    await db.run(prune_chat_history, -100, keep_last=4), 0
                )
                self.assertEqual(
                    await db.run(prune_chat_history, -100, keep_last=10), 0
                )
                self.assertEqual(
                    await db.run(prune_chat_history, -100, keep_last=2), 2
                )
                self.assertEqual(
                    await db.run(prune_chat_history, -100, keep_last=2), 0
                )

    async def test_preserves_reply_targets_of_kept_messages(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "memory.db") as db:
                await _save(db, -100, 10, content="old root")
                await _save(db, -100, 11, content="old referenced")
                await _save(db, -100, 12, content="old orphan")
                await _save(db, -100, 13, reply_to_id=10, content="kept reply")
                await _save(db, -100, 14, reply_to_id=11, content="kept reply 2")
                await _save(db, -100, 15, content="kept plain")

                # Last 3: 13, 14, 15. 13 references 10, 14 references 11,
                # so only 12 is safe to delete.
                removed = await db.run(prune_chat_history, -100, keep_last=3)

                self.assertEqual(removed, 1)
                rows = await db.run(
                    lambda repo: repo.connection.execute(
                        "SELECT message_id FROM messages WHERE chat_id = ? "
                        "ORDER BY message_id",
                        (-100,),
                    ).fetchall()
                )
                self.assertEqual([r[0] for r in rows], [10, 11, 13, 14, 15])

    async def test_preserves_transitive_reply_chain(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "memory.db") as db:
                await _save(db, -100, 1, content="root")
                await _save(db, -100, 2, reply_to_id=1, content="middle")
                await _save(db, -100, 3, reply_to_id=2, content="kept reply")
                await _save(db, -100, 4, content="kept")

                removed = await db.run(prune_chat_history, -100, keep_last=2)

                self.assertEqual(removed, 0)
                rows = await db.run(
                    lambda repo: repo.connection.execute(
                        "SELECT message_id FROM messages WHERE chat_id = ? "
                        "ORDER BY message_id",
                        (-100,),
                    ).fetchall()
                )
                self.assertEqual([r[0] for r in rows], [1, 2, 3, 4])

    async def test_empty_db_is_safe(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "memory.db") as db:
                self.assertEqual(await db.run(prune_chat_history, -100), 0)
                self.assertEqual(await db.run(prune_all_chats), 0)

    async def test_retention_days_prunes_old_but_keeps_last_n(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "memory.db") as db:
                for mid in range(1, 5):
                    await _save(db, -100, mid, content=f"m{mid}")
                await db.run(
                    lambda repo: repo.connection.execute(
                        "UPDATE messages SET created_at = datetime('now', '-30 days') "
                        "WHERE chat_id = ? AND message_id IN (1, 2)",
                        (-100,),
                    )
                )
                await db.run(lambda repo: repo.connection.commit())

                # With retention_days, only old messages beyond the floor go.
                removed = await db.run(
                    prune_chat_history, -100, keep_last=1, retention_days=7
                )
                self.assertEqual(removed, 2)

                removed = await db.run(
                    prune_chat_history, -100, keep_last=4, retention_days=7
                )
                self.assertEqual(removed, 0)

    async def test_burst_parts_are_kept_as_group_when_body_part_is_old(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "memory.db") as db:
                await _save(db, -100, 1, content="вопрос")
                # Все части burst имеют reply_to_id=1; текст только у первой.
                await db.run(Repository.save_chat_answer, -100, [2, 3, 4], 1, 99, "тело")
                for mid in (2, 3):
                    await db.run(
                        lambda repo, mid=mid: repo.connection.execute(
                            "UPDATE messages SET created_at = datetime('now', '-30 days') "
                            "WHERE chat_id = -100 AND message_id = ?",
                            (mid,),
                        )
                    )

                removed = await db.run(
                    prune_chat_history, -100, keep_last=1, retention_days=7
                )

                self.assertEqual(removed, 0)
                rows = await db.run(
                    lambda repo: repo.connection.execute(
                        "SELECT message_id, content FROM messages "
                        "WHERE chat_id = -100 ORDER BY message_id"
                    ).fetchall()
                )
                self.assertEqual([r[0] for r in rows], [1, 2, 3, 4])
                self.assertEqual(rows[1][1], "тело")

    async def test_retention_days_protects_ancestors_of_recent_messages_below_boundary(
        self,
    ):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "memory.db") as db:
                await _save(db, -100, 1, content="старый предок")
                await _save(db, -100, 2, reply_to_id=1, content="недавний ответ")
                await _save(db, -100, 3, content="новейший старый")
                await db.run(
                    lambda repo: repo.connection.execute(
                        "UPDATE messages SET created_at = datetime('now', '-30 days') "
                        "WHERE chat_id = -100 AND message_id IN (1, 3)"
                    )
                )
                await db.run(
                    lambda repo: repo.connection.execute(
                        "UPDATE messages SET created_at = datetime('now', '-1 day') "
                        "WHERE chat_id = -100 AND message_id = 2"
                    )
                )

                # keep_last=1 удерживает только mid3; mid2 недавний по возрасту,
                # поэтому его предок mid1 тоже не должен удаляться.
                removed = await db.run(
                    prune_chat_history, -100, keep_last=1, retention_days=7
                )

                self.assertEqual(removed, 0)
                rows = await db.run(
                    lambda repo: repo.connection.execute(
                        "SELECT message_id FROM messages WHERE chat_id = -100 "
                        "ORDER BY message_id"
                    ).fetchall()
                )
                self.assertEqual([r[0] for r in rows], [1, 2, 3])

    async def test_media_rows_with_zero_message_id_do_not_protect_each_other(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "memory.db") as db:
                await db.run(
                    Repository.save_message,
                    -100,
                    0,
                    1,
                    99,
                    "Саня Пониёб",
                    "assistant",
                    "старое медиа",
                )
                await db.run(
                    Repository.save_message,
                    -100,
                    0,
                    1,
                    99,
                    "Саня Пониёб",
                    "assistant",
                    "новое медиа",
                )
                await db.run(
                    lambda repo: repo.connection.execute(
                        "UPDATE messages SET created_at = datetime('now', '-30 days') "
                        "WHERE chat_id = -100 AND content = 'старое медиа'"
                    )
                )

                removed = await db.run(
                    prune_chat_history, -100, keep_last=1, retention_days=7
                )

                self.assertEqual(removed, 1)
                rows = await db.run(
                    lambda repo: repo.connection.execute(
                        "SELECT content FROM messages WHERE chat_id = -100"
                    ).fetchall()
                )
                self.assertEqual([r[0] for r in rows], ["новое медиа"])

    async def test_prune_all_chats_prunes_each_chat(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "memory.db") as db:
                for mid in range(1, 5):
                    await _save(db, -100, mid)
                for mid in range(1, 5):
                    await _save(db, -200, mid)

                removed = await db.run(prune_all_chats, keep_last=2)

                self.assertEqual(removed, 4)
                self.assertEqual(await db.run(prune_all_chats, keep_last=2), 0)


class MaintenanceRetentionTests(unittest.IsolatedAsyncioTestCase):
    async def test_db_maintenance_runs_history_retention(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "memory.db") as db:
                for mid in range(1, 5):
                    await _save(db, -100, mid)

                sleeps = 0

                async def stop(_seconds):
                    nonlocal sleeps
                    sleeps += 1
                    if sleeps > 1:
                        raise asyncio.CancelledError

                with (
                    patch("sanya.main.asyncio.sleep", stop),
                    patch("sanya.main.HISTORY_KEEP_LAST", 2),
                    patch("sanya.main.HISTORY_RETENTION_DAYS", 0),
                    self.assertLogs(level="INFO") as logs,
                ):
                    with self.assertRaises(asyncio.CancelledError):
                        await _db_maintenance(db)
                self.assertTrue(
                    any("удалено 2 старых сообщений" in line for line in logs.output),
                    logs.output,
                )
                rows = await db.run(
                    lambda repo: repo.connection.execute(
                        "SELECT message_id FROM messages WHERE chat_id = ? "
                        "ORDER BY message_id",
                        (-100,),
                    ).fetchall()
                )
                self.assertEqual([r[0] for r in rows], [3, 4])


class StickerBotUserTests(unittest.IsolatedAsyncioTestCase):
    async def test_send_sanya_sticker_uses_cached_bot_me(self):
        bot_user = SimpleNamespace(id=99)
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "memory.db") as db:
                await db.run(
                    Repository.add_sticker_pack,
                    "TestPack",
                    "Test",
                    is_default=True,
                    stickers=[
                        {
                            "file_id": "file-1",
                            "file_unique_id": "uniq-1",
                            "pack_name": "TestPack",
                            "emoji": "😁",
                            "sanya_weight": 10.0,
                        }
                    ],
                )
                bot = SimpleNamespace(
                    me=AsyncMock(return_value=bot_user),
                    get_me=AsyncMock(),
                    send_chat_action=AsyncMock(),
                    send_sticker=AsyncMock(
                        return_value=SimpleNamespace(message_id=77)
                    ),
                )
                with patch("sanya.services.stickers.asyncio.sleep", AsyncMock()):
                    ok = await send_sanya_sticker(
                        bot, -100, reply_to_id=5, emoji="😁", db=db
                    )

                self.assertTrue(ok)
                bot.me.assert_awaited_once()
                bot.get_me.assert_not_awaited()
                saved = await db.run(Repository.get_message, -100, 77)
                self.assertIsNotNone(saved)
                row = await db.run(
                    lambda repo: repo.connection.execute(
                        "SELECT user_id FROM messages WHERE chat_id = ? AND message_id = ?",
                        (-100, 77),
                    ).fetchone()
                )
                self.assertEqual(row[0], 99)

    async def test_send_sanya_sticker_falls_back_to_get_me_mock(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "memory.db") as db:
                await db.run(
                    Repository.add_sticker_pack,
                    "TestPack",
                    "Test",
                    is_default=True,
                    stickers=[
                        {
                            "file_id": "file-1",
                            "file_unique_id": "uniq-1",
                            "pack_name": "TestPack",
                            "emoji": "😁",
                        }
                    ],
                )
                bot = SimpleNamespace(
                    get_me=AsyncMock(return_value=SimpleNamespace(id=7)),
                    send_chat_action=AsyncMock(),
                    send_sticker=AsyncMock(
                        return_value=SimpleNamespace(message_id=78)
                    ),
                )
                with patch("sanya.services.stickers.asyncio.sleep", AsyncMock()):
                    ok = await send_sanya_sticker(bot, -100, db=db)

                self.assertTrue(ok)
                bot.get_me.assert_awaited_once()
                row = await db.run(
                    lambda repo: repo.connection.execute(
                        "SELECT user_id FROM messages WHERE chat_id = ? AND message_id = ?",
                        (-100, 78),
                    ).fetchone()
                )
                self.assertEqual(row[0], 7)

    async def test_send_sanya_sticker_without_bot_user_returns_false(self):
        with tempfile.TemporaryDirectory() as root:
            async with Database(Path(root) / "memory.db") as db:
                await db.run(
                    Repository.add_sticker_pack,
                    "TestPack",
                    "Test",
                    is_default=True,
                    stickers=[
                        {
                            "file_id": "file-1",
                            "file_unique_id": "uniq-1",
                            "pack_name": "TestPack",
                            "emoji": "😁",
                        }
                    ],
                )
                bot = SimpleNamespace(
                    send_chat_action=AsyncMock(),
                    send_sticker=AsyncMock(
                        return_value=SimpleNamespace(message_id=79)
                    ),
                )
                with (
                    patch("sanya.services.stickers.asyncio.sleep", AsyncMock()),
                    self.assertLogs(level="ERROR"),
                ):
                    ok = await send_sanya_sticker(bot, -100, db=db)

                self.assertFalse(ok)
                self.assertIsNone(await db.run(Repository.get_message, -100, 79))
