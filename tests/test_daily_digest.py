import io
import sqlite3
import tempfile
import unittest
from contextlib import redirect_stderr
from datetime import datetime, timedelta, timezone
from pathlib import Path

from scripts.daily_digest import build_digest, main


def _stamp(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S")


class DailyDigestTests(unittest.TestCase):
    def _make_db(self, root: Path) -> Path:
        db_path = root / "bot.db"
        now = datetime.now(timezone.utc).replace(microsecond=0)
        rows = [
            (100, "user", "/help", now - timedelta(minutes=50)),
            (100, "user", "привет", now - timedelta(minutes=40)),
            (100, "user", "как дела", now - timedelta(minutes=30)),
            (100, "assistant", "Ответ раз", now - timedelta(minutes=49)),
            (100, "assistant", "", now - timedelta(minutes=48)),
            (100, "assistant", "Ответ два", now - timedelta(minutes=39)),
            (200, "user", "привет", now - timedelta(minutes=20)),
            (200, "assistant", "Ответ", now - timedelta(minutes=19)),
            (100, "user", "старое", now - timedelta(days=2)),
            (100, "assistant", "старый ответ", now - timedelta(days=2)),
        ]
        with sqlite3.connect(db_path) as conn:
            conn.execute(
                """
                CREATE TABLE messages (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    chat_id INTEGER NOT NULL,
                    role TEXT NOT NULL,
                    content TEXT NOT NULL,
                    created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                    reply_to_id INTEGER
                )
                """
            )
            conn.execute(
                "CREATE TABLE chat_profiles ("
                "chat_id INTEGER PRIMARY KEY, title TEXT DEFAULT '')"
            )
            conn.executemany(
                "INSERT INTO messages (chat_id, role, content, created_at) "
                "VALUES (?, ?, ?, ?)",
                [
                    (chat_id, role, content, _stamp(created_at))
                    for chat_id, role, content, created_at in rows
                ],
            )
            conn.execute(
                "INSERT INTO chat_profiles (chat_id, title) VALUES (?, ?)",
                (100, "Тестовая конфа"),
            )
        return db_path

    def test_counts_chats_commands_and_journal(self):
        with tempfile.TemporaryDirectory() as root_name:
            root = Path(root_name)
            db_path = self._make_db(root)
            journal_path = root / "sanya.log"
            journal_path.write_text(
                "\n".join(
                    [
                        "2026-12-09 10:00:00 ERROR first",
                        "ERROR second",
                        "2026-12-09 10:01:00 WARNING slow",
                        "Traceback (most recent call last):",
                        "Reply render fallback mode=normal",
                        "request_queue kind=chat outcome=error "
                        "wait_ms=1.0 processing_ms=2.0",
                        "request_queue kind=chat outcome=ok "
                        "wait_ms=0.5 processing_ms=1.0",
                    ]
                )
                + "\n",
                encoding="utf-8",
            )

            report = build_digest(db_path, journal_path=journal_path)

            self.assertIn("| Сообщений пользователей | 4 |", report)
            self.assertIn("| Ответов (primary) | 3 |", report)
            self.assertIn("| Частей-продолжений | 1 |", report)
            self.assertIn("| Всего строк ассистента | 4 |", report)
            self.assertIn("| Команд | 1 |", report)

            self.assertIn("| Тестовая конфа | 3 | 2 | 1 | 0.50 |", report)
            self.assertIn("| 200 | 1 | 1 | 0 | 0.00 |", report)
            self.assertLess(
                report.index("| Тестовая конфа |"), report.index("| 200 |")
            )

            self.assertIn("| `ERROR` | 2 |", report)
            self.assertIn("| `WARNING` | 1 |", report)
            self.assertIn("| `Traceback (most recent call last)` | 1 |", report)
            self.assertIn("| `Reply render fallback` | 1 |", report)
            self.assertIn(
                "| `request_queue kind=… outcome=error` | 1 |", report
            )

    def test_digest_without_journal_has_no_journal_section(self):
        with tempfile.TemporaryDirectory() as root_name:
            db_path = self._make_db(Path(root_name))
            report = build_digest(db_path, hours=12)
            self.assertIn("# Дайджест Сани", report)
            self.assertNotIn("## Журнал", report)

    def test_cli_writes_out_file(self):
        with tempfile.TemporaryDirectory() as root_name:
            root = Path(root_name)
            db_path = self._make_db(root)
            out_path = root / "digest.md"
            self.assertEqual(main(["--db", str(db_path), "--out", str(out_path)]), 0)
            self.assertIn("# Дайджест Сани", out_path.read_text(encoding="utf-8"))

    def test_missing_db_exits_non_zero(self):
        with tempfile.TemporaryDirectory() as root_name:
            missing = Path(root_name) / "missing.db"
            stderr = io.StringIO()
            with redirect_stderr(stderr):
                code = main(["--db", str(missing), "--print"])
            self.assertNotEqual(code, 0)
            self.assertIn("database not found", stderr.getvalue())
            self.assertFalse(missing.exists())


if __name__ == "__main__":
    unittest.main()
