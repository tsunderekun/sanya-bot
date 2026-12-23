"""Regression tests for old-schema migrations and SQL-level username lookup."""

from __future__ import annotations

import sqlite3
import unittest
from contextlib import closing
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sanya.lore import INITIAL_CHATS_LORE
from sanya.repository import AmbiguousUsername, Repository
from sanya.schema import initialize
from sanya.services.queue import EnqueueResult


def _new_repo() -> tuple[sqlite3.Connection, Repository]:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    initialize(conn)
    return conn, Repository(conn)


def _old_db() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    return conn


def _add_profile(
    conn: sqlite3.Connection,
    user_id: int,
    user_name: str,
    *,
    last_seen: str = "2026-01-01 00:00:00",
) -> None:
    conn.execute(
        "INSERT INTO user_profiles "
        "(user_id, user_name, first_name, last_seen, persona_notes, message_count) "
        "VALUES (?, ?, '', ?, '', 1)",
        (user_id, user_name, last_seen),
    )


def _add_message(
    conn: sqlite3.Connection,
    *,
    row_id: int,
    user_id: int,
    user_name: str,
    chat_id: int = -100,
    message_id: int | None = None,
) -> None:
    conn.execute(
        "INSERT INTO messages "
        "(id, chat_id, message_id, user_id, user_name, role, content) "
        "VALUES (?, ?, ?, ?, ?, 'user', 'текст')",
        (row_id, chat_id, message_id or row_id, user_id, user_name),
    )


class FindUserByUsernameSqlTests(unittest.TestCase):
    def test_profile_lookup_uses_expression_index_and_normalizes(self):
        conn, repo = _new_repo()
        with closing(conn):
            _add_profile(conn, 7, "@@KeNt_NaMe")

            plan = [
                row["detail"]
                for row in conn.execute(
                    "EXPLAIN QUERY PLAN SELECT user_id FROM user_profiles "
                    "WHERE lower(replace(user_name, '@', '')) = ?",
                    ("kent_name",),
                )
            ]
            self.assertTrue(
                any("idx_user_name_key" in detail for detail in plan), plan
            )
            self.assertEqual(repo.find_user_by_username("@kent_name")["user_id"], 7)
            self.assertEqual(repo.find_user_by_username("KENT_NAME")["user_id"], 7)
            self.assertEqual(repo.find_user_by_username("  @Kent_Name ")["user_id"], 7)
            self.assertIsNone(repo.find_user_by_username("   "))
            self.assertIsNone(repo.find_user_by_username("@@"))

    def test_fallback_to_messages_returns_profile_row(self):
        conn, repo = _new_repo()
        with closing(conn):
            _add_profile(conn, 55, "Другое имя")
            _add_message(conn, row_id=1, user_id=55, user_name="@Fallen_One")

            found = repo.find_user_by_username("fallen_one")

            self.assertIsNotNone(found)
            self.assertEqual(found["user_id"], 55)
            self.assertIn("persona_notes", found.keys())

    def test_ambiguous_profiles_raise_only_for_current_only(self):
        conn, repo = _new_repo()
        with closing(conn):
            _add_profile(conn, 1, "@SameName", last_seen="2026-01-02 00:00:00")
            _add_profile(conn, 2, "samename", last_seen="2026-01-01 00:00:00")

            latest = repo.find_user_by_username("SAMENAME")
            self.assertEqual(latest["user_id"], 1)
            with self.assertRaises(AmbiguousUsername):
                repo.find_user_by_username("@samename", current_only=True)

    def test_messages_fallback_collision_returns_latest_but_current_only_none(self):
        conn, repo = _new_repo()
        with closing(conn):
            _add_profile(conn, 11, "Профиль один")
            _add_profile(conn, 12, "Профиль два")
            _add_message(conn, row_id=1, user_id=11, user_name="@Shared")
            _add_message(conn, row_id=2, user_id=12, user_name="shared")

            latest = repo.find_user_by_username("shared")
            self.assertEqual(latest["user_id"], 12)
            self.assertIsNone(
                repo.find_user_by_username("shared", current_only=True)
            )

    def test_same_user_multiple_messages_is_not_ambiguous(self):
        conn, repo = _new_repo()
        with closing(conn):
            _add_profile(conn, 21, "Другое имя")
            _add_message(conn, row_id=1, user_id=21, user_name="@Repeated")
            _add_message(conn, row_id=2, user_id=21, user_name="@repeated")

            found = repo.find_user_by_username("repeated")
            self.assertEqual(found["user_id"], 21)
            # current_only смотрит только профили, к messages не падает.
            self.assertIsNone(
                repo.find_user_by_username("repeated", current_only=True)
            )

    def test_current_only_does_not_fall_back_to_messages(self):
        conn, repo = _new_repo()
        with closing(conn):
            _add_profile(conn, 31, "Профиль без ника")
            _add_message(conn, row_id=1, user_id=31, user_name="@OnlyMessages")

            self.assertIsNone(
                repo.find_user_by_username("onlymessages", current_only=True)
            )
            self.assertEqual(
                repo.find_user_by_username("onlymessages")["user_id"], 31
            )


class SchemaMigrationDebtTests(unittest.TestCase):
    def test_old_messages_table_adds_scoped_answer_column(self):
        conn = _old_db()
        with closing(conn):
            conn.execute(
                """
                CREATE TABLE messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    reply_to_id INTEGER,
                    user_id INTEGER NOT NULL,
                    user_name TEXT,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                "INSERT INTO messages "
                "(chat_id, message_id, user_id, user_name, role, content) "
                "VALUES (-100, 1, 42, 'kent', 'user', 'старое сообщение')"
            )

            initialize(conn)

            columns = {
                row[1] for row in conn.execute("PRAGMA table_info(messages)")
            }
            self.assertIn("scoped_answer", columns)
            row = conn.execute(
                "SELECT content, scoped_answer FROM messages WHERE message_id = 1"
            ).fetchone()
            self.assertEqual(row["content"], "старое сообщение")
            self.assertEqual(row["scoped_answer"], 0)

    def test_old_processed_messages_table_adds_status_done(self):
        conn = _old_db()
        with closing(conn):
            conn.execute(
                """
                CREATE TABLE processed_messages (
                    chat_id INTEGER NOT NULL,
                    message_id INTEGER NOT NULL,
                    processed_at TEXT NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (chat_id, message_id)
                )
                """
            )
            conn.execute(
                "INSERT INTO processed_messages (chat_id, message_id) VALUES (-100, 5)"
            )

            initialize(conn)

            columns = {
                row[1]
                for row in conn.execute("PRAGMA table_info(processed_messages)")
            }
            self.assertIn("status", columns)
            status = conn.execute(
                "SELECT status FROM processed_messages "
                "WHERE chat_id = -100 AND message_id = 5"
            ).fetchone()[0]
            self.assertEqual(status, "done")
            conn.execute(
                "INSERT INTO processed_messages (chat_id, message_id) VALUES (-100, 6)"
            )
            self.assertEqual(
                conn.execute(
                    "SELECT status FROM processed_messages "
                    "WHERE chat_id = -100 AND message_id = 6"
                ).fetchone()[0],
                "done",
            )

    def test_old_chat_profiles_chat_lore_migrates_to_entries(self):
        conn = _old_db()
        chat_id = -100777
        with closing(conn):
            conn.execute(
                """
                CREATE TABLE chat_profiles (
                    chat_id INTEGER PRIMARY KEY,
                    title TEXT DEFAULT '',
                    chat_lore TEXT DEFAULT '',
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                "INSERT INTO chat_profiles (chat_id, title, chat_lore) "
                "VALUES (?, 'Старый чат', 'Старый лор чата')",
                (chat_id,),
            )

            initialize(conn)

            entries = conn.execute(
                "SELECT content FROM chat_lore_entries WHERE chat_id = ?",
                (chat_id,),
            ).fetchall()
            self.assertEqual([row[0] for row in entries], ["Старый лор чата"])
            profile = conn.execute(
                "SELECT chat_lore FROM chat_profiles WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()
            self.assertEqual(profile["chat_lore"], "Старый лор чата")

    def test_old_chat_profiles_without_chat_lore_column_is_migrated(self):
        conn = _old_db()
        chat_id = -100888
        with closing(conn):
            conn.execute(
                """
                CREATE TABLE chat_profiles (
                    chat_id INTEGER PRIMARY KEY,
                    title TEXT DEFAULT '',
                    updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP
                )
                """
            )
            conn.execute(
                "INSERT INTO chat_profiles (chat_id, title) VALUES (?, 'Чат')",
                (chat_id,),
            )

            initialize(conn)

            columns = {
                row[1] for row in conn.execute("PRAGMA table_info(chat_profiles)")
            }
            self.assertIn("chat_lore", columns)
            self.assertEqual(
                conn.execute(
                    "SELECT chat_lore FROM chat_profiles WHERE chat_id = ?",
                    (chat_id,),
                ).fetchone()[0],
                "",
            )

    def test_initial_chat_lore_seeded_once_and_not_replayed(self):
        conn, _ = _new_repo()
        with closing(conn):
            chat_id = next(iter(INITIAL_CHATS_LORE))
            expected = INITIAL_CHATS_LORE[chat_id]["lore"]
            first = conn.execute(
                "SELECT content FROM chat_lore_entries WHERE chat_id = ?",
                (chat_id,),
            ).fetchall()
            self.assertEqual([row[0] for row in first], [expected])

            conn.execute(
                "DELETE FROM chat_lore_entries WHERE chat_id = ?", (chat_id,)
            )
            initialize(conn)

            second = conn.execute(
                "SELECT content FROM chat_lore_entries WHERE chat_id = ?",
                (chat_id,),
            ).fetchall()
            self.assertEqual(second, [])

    def test_legacy_guard_rejects_renamed_tables(self):
        for legacy_name in ("kent_fact_entries", "auto_facts"):
            with self.subTest(legacy=legacy_name):
                conn = _old_db()
                with closing(conn):
                    conn.execute(
                        f"CREATE TABLE {legacy_name} (id INTEGER PRIMARY KEY)"
                    )
                    with self.assertRaisesRegex(
                        RuntimeError, "Unexpected legacy table"
                    ):
                        initialize(conn)

    def test_initialize_is_idempotent_on_current_schema(self):
        conn, repo = _new_repo()
        with closing(conn):
            _add_profile(conn, 101, "@KENT")
            initialize(conn)
            self.assertEqual(repo.find_user_by_username("@kent")["user_id"], 101)


class EvalRunnerCommandErrorTests(unittest.IsolatedAsyncioTestCase):
    def _case(self, **overrides: object) -> SimpleNamespace:
        fields = {
            "id": "cmd-error",
            "mode": "chat",
            "chat_type": "private",
            "messages": ("/s RTX 3070",),
            "expect": (),
            "forbid": (),
            "min_chars": None,
            "max_chars": None,
            "source": "test",
            "setup": {},
            "command": "search",
            "command_e2e": True,
        }
        fields.update(overrides)
        return SimpleNamespace(**fields)

    async def test_pipeline_exception_in_command_e2e_becomes_error(self):
        from scripts.eval import runner

        async def boom(*_args, **_kwargs):
            raise RuntimeError("pipeline exploded")

        with patch.object(runner, "process_chat_message", AsyncMock(side_effect=boom)):
            result = await runner.run_case(
                self._case(), runner.RunConfig(timeout=1.0), 42
            )

        self.assertEqual(result["status"], "error")
        self.assertIn("RuntimeError: pipeline exploded", result["error"] or "")

    async def test_rejected_enqueue_in_command_e2e_is_reported(self):
        from sanya.services.queue import RequestQueue
        from scripts.eval import runner

        with patch.object(
            RequestQueue, "enqueue", AsyncMock(return_value=EnqueueResult.FULL)
        ):
            result = await runner.run_case(
                self._case(), runner.RunConfig(timeout=1.0), 42
            )

        self.assertEqual(result["status"], "error")
        self.assertIn("enqueue rejected: full", result["error"] or "")

    async def test_timeout_in_command_e2e_is_reported(self):
        from scripts.eval import runner

        case = self._case(
            messages=("/booru",),
            command="booru",
        )
        result = await runner.run_case(
            case, runner.RunConfig(timeout=0.1), 42
        )

        self.assertEqual(result["status"], "timeout")
        self.assertIn("command did not enqueue", result["error"] or "")
