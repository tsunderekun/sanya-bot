"""Daily Markdown digest of bot messages and optional journal errors.

Reads the SQLite database in read-only mode so the digest can run on a live
bot DB. Example::

    python scripts/daily_digest.py --db sanya_memory.db --print
    python scripts/daily_digest.py --db sanya_memory.db \
        --journal /tmp/sanya7.log --print
"""

from __future__ import annotations

import argparse
import re
import sqlite3
import sys
from contextlib import closing
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Sequence

_TOP_CHATS_LIMIT = 5

_JOURNAL_LABELS = (
    "ERROR",
    "WARNING",
    "Traceback (most recent call last)",
    "Reply render fallback",
    "request_queue kind=… outcome=error",
)

_REQUEST_QUEUE_ERROR = re.compile(r"request_queue\b.*\boutcome=error")


@dataclass(frozen=True)
class Totals:
    user_messages: int
    primary_answers: int
    continuation_parts: int
    assistant_rows: int
    commands: int


@dataclass(frozen=True)
class ChatStats:
    chat_id: int
    title: str
    user_messages: int
    answers: int
    continuation_parts: int
    last_activity: str

    @property
    def parts_per_answer(self) -> float | None:
        if not self.answers:
            return None
        return self.continuation_parts / self.answers


def _sqlite_timestamp(value: datetime) -> str:
    return value.strftime("%Y-%m-%d %H:%M:%S")


def _connect_readonly(db_path: Path) -> sqlite3.Connection:
    uri = f"{db_path.resolve().as_uri()}?mode=ro"
    conn = sqlite3.connect(uri, uri=True)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA query_only = ON")
    return conn


def _table_exists(conn: sqlite3.Connection, name: str) -> bool:
    row = conn.execute(
        "SELECT 1 FROM sqlite_master WHERE type = 'table' AND name = ?", (name,)
    ).fetchone()
    return row is not None


def _load_totals(conn: sqlite3.Connection, cutoff: str) -> Totals:
    row = conn.execute(
        """
        SELECT
            COALESCE(SUM(CASE WHEN role = 'user' THEN 1 ELSE 0 END), 0)
                AS user_messages,
            COALESCE(SUM(
                CASE WHEN role = 'assistant' AND TRIM(content) != ''
                     THEN 1 ELSE 0 END
            ), 0) AS primary_answers,
            COALESCE(SUM(
                CASE WHEN role = 'assistant' AND TRIM(content) = ''
                     THEN 1 ELSE 0 END
            ), 0) AS continuation_parts,
            COALESCE(SUM(CASE WHEN role = 'assistant' THEN 1 ELSE 0 END), 0)
                AS assistant_rows,
            COALESCE(SUM(
                CASE WHEN role = 'user' AND content LIKE '/%' THEN 1 ELSE 0 END
            ), 0) AS commands
        FROM messages
        WHERE created_at >= ?
        """,
        (cutoff,),
    ).fetchone()
    return Totals(
        user_messages=row["user_messages"],
        primary_answers=row["primary_answers"],
        continuation_parts=row["continuation_parts"],
        assistant_rows=row["assistant_rows"],
        commands=row["commands"],
    )


def _load_chats(conn: sqlite3.Connection, cutoff: str) -> list[ChatStats]:
    rows = conn.execute(
        """
        WITH top AS (
            SELECT chat_id, COUNT(*) AS user_messages
            FROM messages
            WHERE role = 'user' AND created_at >= ?
            GROUP BY chat_id
            ORDER BY user_messages DESC, chat_id ASC
            LIMIT ?
        )
        SELECT
            top.chat_id,
            top.user_messages,
            COALESCE(SUM(
                CASE WHEN m.role = 'assistant' AND TRIM(m.content) != ''
                     THEN 1 ELSE 0 END
            ), 0) AS answers,
            COALESCE(SUM(
                CASE WHEN m.role = 'assistant' AND TRIM(m.content) = ''
                     THEN 1 ELSE 0 END
            ), 0) AS continuation_parts,
            MAX(m.created_at) AS last_activity
        FROM top
        JOIN messages AS m
          ON m.chat_id = top.chat_id AND m.created_at >= ?
        GROUP BY top.chat_id, top.user_messages
        ORDER BY top.user_messages DESC, top.chat_id ASC
        """,
        (cutoff, _TOP_CHATS_LIMIT, cutoff),
    ).fetchall()

    titles: dict[int, str] = {}
    chat_ids = [row["chat_id"] for row in rows]
    if chat_ids and _table_exists(conn, "chat_profiles"):
        placeholders = ", ".join("?" for _ in chat_ids)
        title_rows = conn.execute(
            f"SELECT chat_id, title FROM chat_profiles "
            f"WHERE chat_id IN ({placeholders})",
            chat_ids,
        )
        for title_row in title_rows:
            title = (title_row["title"] or "").strip()
            if title:
                titles[title_row["chat_id"]] = title

    return [
        ChatStats(
            chat_id=row["chat_id"],
            title=titles.get(row["chat_id"], str(row["chat_id"])),
            user_messages=row["user_messages"],
            answers=row["answers"],
            continuation_parts=row["continuation_parts"],
            last_activity=row["last_activity"] or "—",
        )
        for row in rows
    ]


def _count_journal(journal_path: Path) -> dict[str, int]:
    counts = {label: 0 for label in _JOURNAL_LABELS}
    with journal_path.open("r", encoding="utf-8", errors="replace") as stream:
        for line in stream:
            if "ERROR" in line:
                counts["ERROR"] += 1
            if "WARNING" in line:
                counts["WARNING"] += 1
            if "Traceback (most recent call last)" in line:
                counts["Traceback (most recent call last)"] += 1
            if "Reply render fallback" in line:
                counts["Reply render fallback"] += 1
            if _REQUEST_QUEUE_ERROR.search(line):
                counts["request_queue kind=… outcome=error"] += 1
    return counts


def _cell(value: object, limit: int = 60) -> str:
    text = " ".join(str(value).split())
    if len(text) > limit:
        text = text[: limit - 1] + "…"
    return text.replace("|", "\\|")


def _render(
    *,
    start: str,
    end: str,
    hours: int,
    totals: Totals,
    chats: list[ChatStats],
    journal_path: Path | None,
    journal: dict[str, int] | None,
) -> str:
    lines = [
        "# Дайджест Сани",
        "",
        f"Период: {start} — {end} UTC ({hours} ч).",
        "",
        "## Сводка",
        "",
        "| Метрика | Значение |",
        "| --- | ---: |",
        f"| Сообщений пользователей | {totals.user_messages} |",
        f"| Ответов (primary) | {totals.primary_answers} |",
        f"| Частей-продолжений | {totals.continuation_parts} |",
        f"| Всего строк ассистента | {totals.assistant_rows} |",
        f"| Команд | {totals.commands} |",
        "",
        "## Топ чатов",
        "",
    ]

    if chats:
        lines.extend(
            [
                "| Чат | Сообщений | Ответов | Продолжений | Продолжений на ответ "
                "| Последняя активность |",
                "| --- | ---: | ---: | ---: | ---: | --- |",
            ]
        )
        for chat in chats:
            avg = (
                f"{chat.parts_per_answer:.2f}"
                if chat.parts_per_answer is not None
                else "—"
            )
            lines.append(
                f"| {_cell(chat.title)} | {chat.user_messages} | {chat.answers} "
                f"| {chat.continuation_parts} | {avg} "
                f"| {_cell(chat.last_activity)} |"
            )
    else:
        lines.append("_Нет пользовательских сообщений за период._")

    if journal_path is not None and journal is not None:
        lines.extend(
            [
                "",
                "## Журнал",
                "",
                f"`{_cell(journal_path)}`",
                "",
                "| Событие | Строк |",
                "| --- | ---: |",
            ]
        )
        lines.extend(f"| `{label}` | {journal[label]} |" for label in _JOURNAL_LABELS)

    lines.append("")
    return "\n".join(lines)


def build_digest(
    db_path: Path,
    *,
    hours: int = 24,
    journal_path: Path | None = None,
) -> str:
    """Render a Markdown digest for the last ``hours`` of bot activity."""
    if hours <= 0:
        raise ValueError("hours must be positive")

    db_path = Path(db_path)
    if not db_path.is_file():
        raise FileNotFoundError(f"database not found: {db_path}")

    end_at = datetime.now(timezone.utc).replace(microsecond=0)
    start_at = end_at - timedelta(hours=hours)
    cutoff = _sqlite_timestamp(start_at)

    with closing(_connect_readonly(db_path)) as conn:
        totals = _load_totals(conn, cutoff)
        chats = _load_chats(conn, cutoff)

    journal = None
    if journal_path is not None:
        journal_path = Path(journal_path)
        if not journal_path.is_file():
            raise FileNotFoundError(f"journal not found: {journal_path}")
        journal = _count_journal(journal_path)

    return _render(
        start=_sqlite_timestamp(start_at),
        end=_sqlite_timestamp(end_at),
        hours=hours,
        totals=totals,
        chats=chats,
        journal_path=journal_path,
        journal=journal,
    )


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not an integer: {value!r}") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python scripts/daily_digest.py",
        description="Build a Markdown digest of bot messages and journal errors.",
    )
    parser.add_argument("--db", default="sanya_memory.db", help="SQLite database path")
    parser.add_argument(
        "--hours", type=_positive_int, default=24, help="period length in hours"
    )
    parser.add_argument("--journal", help="optional log file to scan")
    parser.add_argument("--out", help="optional Markdown output path")
    parser.add_argument(
        "--print",
        action="store_true",
        dest="print_report",
        help="print the digest to stdout",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    db_path = Path(args.db)
    if not db_path.is_file():
        print(f"error: database not found: {db_path}", file=sys.stderr)
        return 1

    try:
        report = build_digest(
            db_path,
            hours=args.hours,
            journal_path=Path(args.journal) if args.journal else None,
        )
    except (OSError, sqlite3.Error, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.out:
        out_path = Path(args.out)
        try:
            out_path.parent.mkdir(parents=True, exist_ok=True)
            out_path.write_text(report, encoding="utf-8")
        except OSError as exc:
            print(f"error: cannot write {out_path}: {exc}", file=sys.stderr)
            return 1
    if args.print_report or not args.out:
        sys.stdout.write(report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
