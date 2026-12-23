import logging

from .repository_common import ImageQuota

logger = logging.getLogger(__name__)


class DrawMixin:
    def get_draw_access(self, chat_id: int, user_id: int) -> str | None:
        row = self.connection.execute(
            "SELECT state FROM image_generation_access WHERE chat_id=? AND user_id=?",
            (chat_id, user_id),
        ).fetchone()
        return row[0] if row else None

    def list_active_draw_access(self, offset: int, limit: int):
        return self.connection.execute(
            "SELECT chat_id, user_id, token, state FROM image_generation_access "
            "WHERE state IN ('pending', 'allowed') "
            "ORDER BY CASE state WHEN 'pending' THEN 0 ELSE 1 END, "
            "chat_id, user_id LIMIT ? OFFSET ?",
            (limit, offset),
        ).fetchall()

    def request_draw_access(self, chat_id: int, user_id: int, token: str) -> bool:
        with self.connection as conn:
            return conn.execute(
                "INSERT INTO image_generation_access VALUES (?, ?, ?, 'pending') "
                "ON CONFLICT(chat_id, user_id) DO NOTHING",
                (chat_id, user_id, token),
            ).rowcount == 1

    def discard_draw_request(self, token: str) -> None:
        with self.connection as conn:
            conn.execute(
                "DELETE FROM image_generation_access WHERE token=? AND state='pending'", (token,)
            )

    def decide_draw_access(self, token: str, action: str):
        try:
            before, after = {
                "allow": ("pending", "allowed"),
                "deny": ("pending", "denied"),
                "revoke": ("allowed", "revoked"),
            }[action]
        except KeyError:
            raise ValueError("Invalid draw access action") from None
        with self.connection as conn:
            return conn.execute(
                "UPDATE image_generation_access SET state=? WHERE token=? AND state=? "
                "RETURNING chat_id, user_id",
                (after, token, before),
            ).fetchone()

    def revoke_draw_access(self, chat_id: int, user_id: int) -> bool:
        with self.connection as conn:
            return conn.execute(
                "UPDATE image_generation_access SET state='revoked' "
                "WHERE chat_id=? AND user_id=? AND state IN ('pending', 'allowed')",
                (chat_id, user_id),
            ).rowcount == 1

    def release_image_generation(self, day_utc: str, user_id: int) -> None:
        """Возвращает зарезервированную попытку при сбое провайдера."""
        with self.connection as conn:
            conn.execute(
                "UPDATE image_generation_quota SET attempts = attempts - 1 "
                "WHERE day_utc = ? AND attempts > 1",
                (day_utc,),
            )
            conn.execute(
                "DELETE FROM image_generation_quota WHERE day_utc = ? AND attempts <= 1",
                (day_utc,),
            )
            conn.execute(
                "UPDATE image_generation_user_quota SET attempts = attempts - 1 "
                "WHERE day_utc = ? AND user_id = ? AND attempts > 1",
                (day_utc, user_id),
            )
            conn.execute(
                "DELETE FROM image_generation_user_quota "
                "WHERE day_utc = ? AND user_id = ? AND attempts <= 1",
                (day_utc, user_id),
            )

    def reserve_image_generation(
        self, day_utc: str, limit: int, user_id: int, user_limit: int | None
    ) -> ImageQuota:
        with self.connection as conn:
            # The first write serializes quota checks across SQLite connections.
            conn.execute("DELETE FROM image_generation_quota WHERE day_utc < ?", (day_utc,))
            conn.execute("DELETE FROM image_generation_user_quota WHERE day_utc < ?", (day_utc,))
            if user_limit is not None:
                usage = conn.execute(
                    "SELECT attempts FROM image_generation_user_quota WHERE day_utc = ? AND user_id = ?",
                    (day_utc, user_id),
                ).fetchone()
                if user_limit < 1 or (usage is not None and usage[0] >= user_limit):
                    return ImageQuota.USER_LIMIT
            if limit < 1:
                return ImageQuota.GLOBAL_LIMIT
            if not conn.execute(
                "INSERT INTO image_generation_quota (day_utc, attempts) VALUES (?, 1) "
                "ON CONFLICT(day_utc) DO UPDATE SET attempts = attempts + 1 "
                "WHERE attempts < ?",
                (day_utc, limit),
            ).rowcount:
                return ImageQuota.GLOBAL_LIMIT
            if user_limit is not None:
                conn.execute(
                    "INSERT INTO image_generation_user_quota (day_utc, user_id, attempts) VALUES (?, ?, 1) "
                    "ON CONFLICT(day_utc, user_id) DO UPDATE SET attempts = attempts + 1",
                    (day_utc, user_id),
                )
        return ImageQuota.RESERVED
