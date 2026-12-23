from datetime import datetime, timedelta, timezone

from .repository_common import _now_ms


class MembersMixin:
    def register_member_sync_chat(self, chat_id: int, title: str = "") -> None:
        with self.connection as conn:
            conn.execute(
                "INSERT INTO chat_member_sync (chat_id, title) VALUES (?, ?) "
                "ON CONFLICT(chat_id) DO UPDATE SET title = excluded.title",
                (chat_id, title or ""),
            )

    def request_member_sync(self, chat_id: int, title: str = "") -> None:
        with self.connection as conn:
            conn.execute(
                "INSERT INTO chat_member_sync (chat_id, title, requested_at) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(chat_id) DO UPDATE SET "
                "title = excluded.title, requested_at = excluded.requested_at",
                (chat_id, title or "", _now_ms()),
            )

    def list_member_sync_chats(
        self, sync_interval: int, retry_interval: int, limit: int
    ) -> list[tuple[int, str]]:
        now = datetime.now(timezone.utc)
        stale = (now - timedelta(seconds=sync_interval)).strftime(
            "%Y-%m-%d %H:%M:%S.%f"
        )[:-3]
        retry = (now - timedelta(seconds=retry_interval)).strftime(
            "%Y-%m-%d %H:%M:%S.%f"
        )[:-3]
        rows = self.connection.execute(
            "SELECT chat_id, title FROM chat_member_sync "
            "WHERE (last_synced_at IS NULL OR last_synced_at < ? "
            "       OR requested_at > last_synced_at) "
            "  AND (last_attempt_at IS NULL OR last_attempt_at < ?) "
            "ORDER BY (requested_at > last_synced_at) DESC, last_synced_at ASC "
            "LIMIT ?",
            (stale, retry, limit),
        )
        return [(row[0], row[1] or "") for row in rows]

    def mark_member_sync_started(self, chat_id: int) -> None:
        with self.connection as conn:
            conn.execute(
                "UPDATE chat_member_sync SET last_attempt_at = ? "
                "WHERE chat_id = ?",
                (_now_ms(), chat_id),
            )

    def mark_member_sync_finished(self, chat_id: int) -> None:
        with self.connection as conn:
            conn.execute(
                "UPDATE chat_member_sync SET last_synced_at = ?, "
                "last_error = NULL WHERE chat_id = ?",
                (_now_ms(), chat_id),
            )

    def mark_member_sync_failed(self, chat_id: int, error: str) -> None:
        with self.connection as conn:
            conn.execute(
                "UPDATE chat_member_sync SET last_error = ? WHERE chat_id = ?",
                (str(error)[:500], chat_id),
            )

    def replace_chat_members(self, chat_id: int, members: list[tuple]) -> None:
        deduped = {}
        for user_id, first_name, last_name, username, is_bot in members:
            deduped[user_id] = (first_name, last_name, username, is_bot)
        rows = [
            (chat_id, user_id, first_name or "", last_name or "", username or "",
             1 if is_bot else 0)
            for user_id, (first_name, last_name, username, is_bot) in deduped.items()
        ]
        with self.connection as conn:
            conn.execute("DELETE FROM chat_members WHERE chat_id = ?", (chat_id,))
            conn.executemany(
                "INSERT INTO chat_members "
                "(chat_id, user_id, first_name, last_name, username, is_bot) "
                "VALUES (?, ?, ?, ?, ?, ?)",
                rows,
            )

    def get_member_roster(self, chat_id: int) -> dict:
        meta = self.connection.execute(
            "SELECT last_synced_at, last_attempt_at, last_error "
            "FROM chat_member_sync WHERE chat_id = ?",
            (chat_id,),
        ).fetchone()
        members = self.connection.execute(
            "SELECT user_id, first_name, last_name, username, is_bot "
            "FROM chat_members WHERE chat_id = ? ORDER BY user_id",
            (chat_id,),
        ).fetchall()
        return {
            "members": members,
            "last_synced_at": meta["last_synced_at"] if meta else None,
            "last_attempt_at": meta["last_attempt_at"] if meta else None,
            "last_error": meta["last_error"] if meta else None,
        }
