"""Политика хранения истории сообщений в SQLite.

Модуль работает с ``Repository.connection`` и вызывается через ``db.run(...)``,
чтобы все запросы к соединению выполнялись в одном потоке БД.
"""

from __future__ import annotations

import logging

from ..config import HISTORY_KEEP_LAST, HISTORY_RETENTION_DAYS


def list_chat_ids(repo) -> list[int]:
    """Вернуть все chat_id, у которых есть сообщения в истории."""
    rows = repo.connection.execute(
        "SELECT DISTINCT chat_id FROM messages ORDER BY chat_id"
    ).fetchall()
    return [row[0] for row in rows]


def prune_chat_history(
    repo,
    chat_id: int,
    keep_last: int = HISTORY_KEEP_LAST,
    retention_days: int = HISTORY_RETENTION_DAYS,
) -> int:
    """Удалить старые сообщения чата сверх лимита и вернуть число удалённых.

    Всегда сохраняются последние ``keep_last`` сообщений чата (по ``id DESC``),
    а также сообщения, на которые они ссылаются через ``reply_to_id`` (включая
    транзитивные цепочки реплаев). Если ``retention_days > 0``, вместо
    жёсткой обрезки по лимиту удаляются только сообщения старше указанного
    числа дней, а последние ``keep_last`` и все недавние по возрасту остаются
    гарантированным минимумом вместе со своими предками.

    Части многочастного burst-ответа (assistant с ``reply_to_id = question_id``)
    защищаются группой: если сохранена хотя бы одна часть, сохраняются все,
    чтобы не потерять текст, который хранится только у первой части.

    Записи с ``message_id = 0`` (медиа) различаются по ``id`` строки, а не по
    ``message_id``, иначе одна свежая медиа-запись защищала бы все старые.
    """
    keep_last = max(1, int(keep_last))
    retention_days = max(0, int(retention_days or 0))

    with repo.connection as conn:
        rows = conn.execute(
            "SELECT id, message_id, reply_to_id, role, "
            "CASE WHEN ? > 0 AND created_at > datetime('now', ?) "
            "THEN 1 ELSE 0 END AS recent "
            "FROM messages WHERE chat_id = ? ORDER BY id",
            (retention_days, f"-{retention_days} days", chat_id),
        ).fetchall()
        if not rows:
            return 0

        row_ids = [row["id"] for row in rows]
        by_id = {row["id"]: row for row in rows}
        initial = set(row_ids[-keep_last:])
        if retention_days:
            initial.update(row["id"] for row in rows if row["recent"])

        by_message_id: dict[int, list[int]] = {}
        assistant_by_reply: dict[int, list[int]] = {}
        for row in rows:
            message_id = int(row["message_id"] or 0)
            if message_id > 0:
                by_message_id.setdefault(message_id, []).append(row["id"])
            if row["role"] == "assistant" and message_id > 0:
                reply_to = int(row["reply_to_id"] or 0)
                if reply_to > 0:
                    assistant_by_reply.setdefault(reply_to, []).append(row["id"])

        kept: set[int] = set()
        stack = list(initial)
        while stack:
            row_id = stack.pop()
            if row_id in kept:
                continue
            kept.add(row_id)
            row = by_id[row_id]
            reply_to = int(row["reply_to_id"] or 0)
            if reply_to > 0:
                for parent_id in by_message_id.get(reply_to, ()):
                    if parent_id not in kept:
                        stack.append(parent_id)
                if row["role"] == "assistant" and int(row["message_id"] or 0) > 0:
                    for sibling_id in assistant_by_reply.get(reply_to, ()):
                        if sibling_id not in kept:
                            stack.append(sibling_id)

        delete_ids = [
            row["id"]
            for row in rows
            if row["id"] not in kept and not (retention_days and row["recent"])
        ]
        if not delete_ids:
            return 0
        removed = 0
        for offset in range(0, len(delete_ids), 500):
            chunk = delete_ids[offset : offset + 500]
            placeholders = ", ".join("?" for _ in chunk)
            cursor = conn.execute(
                f"DELETE FROM messages WHERE chat_id = ? AND id IN ({placeholders})",
                (chat_id, *chunk),
            )
            removed += cursor.rowcount or 0
        return removed


def prune_all_chats(
    repo,
    keep_last: int = HISTORY_KEEP_LAST,
    retention_days: int = HISTORY_RETENTION_DAYS,
) -> int:
    """Применить retention ко всем чатам и вернуть суммарное число удалённых."""
    total = 0
    for chat_id in list_chat_ids(repo):
        try:
            total += prune_chat_history(
                repo,
                chat_id,
                keep_last=keep_last,
                retention_days=retention_days,
            )
        except Exception:
            logging.exception("Не удалось почистить историю чата %s", chat_id)
    return total
