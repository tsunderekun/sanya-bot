"""Политика хранения истории сообщений в SQLite.

Модуль работает с ``Repository.connection`` и вызывается через ``db.run(...)``,
чтобы все запросы к соединению выполнялись в одном потоке БД.
"""

from __future__ import annotations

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
    числа дней, а последние ``keep_last`` остаются гарантированным минимумом.
    """
    keep_last = max(1, int(keep_last))
    retention_days = max(0, int(retention_days or 0))

    with repo.connection as conn:
        boundary = conn.execute(
            "SELECT id FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT 1 OFFSET ?",
            (chat_id, keep_last - 1),
        ).fetchone()
        if boundary is None:
            return 0
        cutoff_id = boundary[0]

        age_clause = ""
        params: list = [chat_id, cutoff_id, chat_id, cutoff_id, chat_id]
        if retention_days:
            age_clause = " AND created_at <= datetime('now', ?)"
            params.append(f"-{retention_days} days")

        cursor = conn.execute(
            f"""
            DELETE FROM messages
            WHERE chat_id = ?
              AND id < ?
              AND message_id NOT IN (
                  WITH RECURSIVE kept(message_id) AS (
                      SELECT message_id
                      FROM messages
                      WHERE chat_id = ? AND id >= ?
                      UNION
                      SELECT m.reply_to_id
                      FROM messages m
                      JOIN kept k ON m.message_id = k.message_id
                      WHERE m.chat_id = ? AND m.reply_to_id IS NOT NULL
                  )
                  SELECT message_id FROM kept
              )
              {age_clause}
            """,
            params,
        )
        return cursor.rowcount or 0


def prune_all_chats(
    repo,
    keep_last: int = HISTORY_KEEP_LAST,
    retention_days: int = HISTORY_RETENTION_DAYS,
) -> int:
    """Применить retention ко всем чатам и вернуть суммарное число удалённых."""
    total = 0
    for chat_id in list_chat_ids(repo):
        total += prune_chat_history(
            repo,
            chat_id,
            keep_last=keep_last,
            retention_days=retention_days,
        )
    return total
