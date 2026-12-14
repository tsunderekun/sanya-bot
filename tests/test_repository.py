import sqlite3
import unittest
from contextlib import closing

from sanya.repository import Repository
from sanya.schema import initialize


def _repo():
    conn = sqlite3.connect(":memory:")
    conn.row_factory = sqlite3.Row
    initialize(conn)
    return conn, Repository(conn)


class RepositoryReadErrorTests(unittest.TestCase):
    def test_absent_data_returns_empty_or_none(self):
        with closing(sqlite3.connect(":memory:")) as conn:
            conn.row_factory = sqlite3.Row
            initialize(conn)
            repo = Repository(conn)

            self.assertIsNone(repo.get_chat_profile(-999999))
            self.assertEqual(repo.get_chat_lore_entries(-999999), [])
            self.assertIsNone(repo.get_user_profile(-999999))
            self.assertEqual(repo.get_kent_fact_entries(-999999), [])
            self.assertIsNone(repo.find_user_by_username("no_such_user_xyz"))
            self.assertEqual(repo.get_message(-999999, 1), None)
            self.assertEqual(repo.get_recent_messages(-999999), ([], False))
            self.assertEqual(repo.get_user_recent_messages(-999999, -999999), [])
            self.assertEqual(repo.get_auto_facts("chat", -999999), [])
            self.assertEqual(repo.get_top_chat_phrases(-999999), [])
            self.assertEqual(repo.get_sticker_packs(), [])
            self.assertEqual(repo.get_cached_stickers_count(), 0)
            self.assertIsNone(repo.get_random_sticker())
            self.assertFalse(repo.is_default_sticker_pack("no_such_pack"))
            self.assertEqual(repo.delete_chat_lore_entries([999999]), [])
            self.assertEqual(repo.delete_kent_fact_entries([999999]), [])
            self.assertEqual(repo.delete_auto_facts([999999]), [])
            self.assertIsInstance(repo.get_all_kents(), list)

    def test_read_methods_raise_and_log_on_database_error(self):
        conn, repo = _repo()
        conn.close()
        calls = {
            "get_chat_profile": lambda: repo.get_chat_profile(-100),
            "get_chat_lore_entries": lambda: repo.get_chat_lore_entries(-100),
            "get_user_profile": lambda: repo.get_user_profile(1),
            "get_all_kents": lambda: repo.get_all_kents(),
            "get_kent_fact_entries": lambda: repo.get_kent_fact_entries(1),
            "find_user_by_username": lambda: repo.find_user_by_username("kent"),
            "get_message": lambda: repo.get_message(-100, 1),
            "get_recent_messages": lambda: repo.get_recent_messages(-100),
            "get_user_recent_messages": lambda: repo.get_user_recent_messages(-100, 1),
            "get_auto_facts": lambda: repo.get_auto_facts("chat", -100),
            "get_top_chat_phrases": lambda: repo.get_top_chat_phrases(-100),
            "get_sticker_packs": lambda: repo.get_sticker_packs(),
            "get_cached_stickers_count": lambda: repo.get_cached_stickers_count(),
            "get_random_sticker": lambda: repo.get_random_sticker(),
            "is_default_sticker_pack": lambda: repo.is_default_sticker_pack("pack"),
            "delete_chat_lore_entries": lambda: repo.delete_chat_lore_entries([1]),
            "delete_kent_fact_entries": lambda: repo.delete_kent_fact_entries([1]),
            "delete_auto_facts": lambda: repo.delete_auto_facts([1]),
        }
        for name, call in calls.items():
            with self.subTest(method=name):
                with self.assertLogs(level="ERROR") as logs:
                    with self.assertRaises(sqlite3.Error):
                        call()
                self.assertIn("Traceback", "\n".join(logs.output))

    def test_bool_write_method_keeps_returning_false_on_error(self):
        conn, repo = _repo()
        conn.close()
        with self.assertLogs(level="ERROR"):
            self.assertFalse(
                repo.save_message(-100, 1, None, 42, "kent", "user", "привет")
            )

    def test_save_message_is_idempotent_for_real_message_ids_but_not_zero_media(self):
        conn, repo = _repo()
        with closing(conn):
            self.assertTrue(
                repo.save_message(-100, 7, None, 42, "kent", "user", "вопрос")
            )
            self.assertTrue(
                repo.save_message(-100, 7, None, 42, "kent", "user", "вопрос")
            )
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM messages WHERE chat_id = -100 AND message_id = 7"
                ).fetchone()[0],
                1,
            )
            # Другой чат с тем же Telegram message_id — отдельная запись.
            self.assertTrue(
                repo.save_message(-200, 7, None, 42, "kent", "user", "вопрос 2")
            )
            # message_id=0 (медиа) не дедуплицируется: строки хранятся по id.
            self.assertTrue(
                repo.save_message(-100, 0, 7, 99, "bot", "assistant", "фото 1")
            )
            self.assertTrue(
                repo.save_message(-100, 0, 7, 99, "bot", "assistant", "фото 2")
            )
            self.assertEqual(
                conn.execute(
                    "SELECT COUNT(*) FROM messages "
                    "WHERE chat_id = -100 AND message_id = 0"
                ).fetchone()[0],
                2,
            )
