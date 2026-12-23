import json

QUEUED_TERMINAL_STATUSES = ("done", "failed", "cancelled")
QUEUED_STATUSES = ("queued", "processing", *QUEUED_TERMINAL_STATUSES)


class QueueMixin:
    # --- Очередь принятых запросов (переживает рестарт) ---------------------

    def save_queued_request(
        self,
        chat_id: int,
        message_id: int,
        payload: str,
        user_id: int | None = None,
    ) -> None:
        """Запоминает принятое задание; повторный enqueue перезаписывает его."""
        if user_id is None:
            try:
                data = json.loads(payload or "{}")
                author = data.get("author") if isinstance(data, dict) else None
                user_id = int((author or {}).get("id") or 0) or None
            except (TypeError, ValueError, AttributeError):
                user_id = None
        with self.connection as conn:
            conn.execute(
                "INSERT INTO queued_requests "
                "(chat_id, message_id, user_id, status, payload) "
                "VALUES (?, ?, ?, 'queued', ?) "
                "ON CONFLICT(chat_id, message_id) DO UPDATE SET "
                "user_id = excluded.user_id, status = 'queued', "
                "payload = excluded.payload, attempts = 0, "
                "created_at = CURRENT_TIMESTAMP, "
                "updated_at = CURRENT_TIMESTAMP",
                (chat_id, message_id, user_id, payload),
            )
            # Повторный enqueue после подтверждения (например, booru) должен
            # пережить рестарт: сбрасываем done-отметку исходного сообщения
            # обратно в pending, иначе pending_queued_requests его отфильтрует.
            conn.execute(
                "INSERT INTO processed_messages (chat_id, message_id, status) "
                "VALUES (?, ?, 'pending') "
                "ON CONFLICT(chat_id, message_id) DO UPDATE SET "
                "status = 'pending', processed_at = CURRENT_TIMESTAMP",
                (chat_id, message_id),
            )

    def get_queued_request(self, chat_id: int, message_id: int):
        return self.connection.execute(
            "SELECT chat_id, message_id, user_id, status, payload, attempts, "
            "created_at FROM queued_requests "
            "WHERE chat_id = ? AND message_id = ?",
            (chat_id, message_id),
        ).fetchone()

    def set_queued_request_status(
        self, chat_id: int, message_id: int, status: str
    ) -> int:
        if status not in QUEUED_STATUSES:
            raise ValueError("Invalid queued request status")
        with self.connection as conn:
            if status in QUEUED_TERMINAL_STATUSES:
                return conn.execute(
                    "UPDATE queued_requests SET status = ?, payload = '{}', "
                    "updated_at = CURRENT_TIMESTAMP "
                    "WHERE chat_id = ? AND message_id = ?",
                    (status, chat_id, message_id),
                ).rowcount
            return conn.execute(
                "UPDATE queued_requests SET status = ?, updated_at = CURRENT_TIMESTAMP "
                "WHERE chat_id = ? AND message_id = ?",
                (status, chat_id, message_id),
            ).rowcount

    def begin_queued_request(self, chat_id: int, message_id: int) -> int:
        """Помечает задание взятым воркером и считает попытки."""
        with self.connection as conn:
            return conn.execute(
                "UPDATE queued_requests "
                "SET status = 'processing', attempts = attempts + 1, "
                "updated_at = CURRENT_TIMESTAMP "
                "WHERE chat_id = ? AND message_id = ? "
                "AND status IN ('queued', 'processing')",
                (chat_id, message_id),
            ).rowcount

    def finish_queued_request(
        self, chat_id: int, message_id: int, status: str
    ) -> int:
        return self.set_queued_request_status(chat_id, message_id, status)

    def pending_queued_requests(self, max_age_hours: int = 24) -> list:
        """Незавершённые задания с признаком просрочки (старше max_age_hours).

        Строки, чьё сообщение уже отмечено done, не возвращаются: краш между
        записью ответа и сменой статуса не должен повторять готовый ответ.
        Повторный enqueue сбрасывает done-отметку в pending в save_queued_request.
        Отменённые задания окончательно исключены.
        """
        cutoff = f"-{max(0, int(max_age_hours))} hours"
        return list(
            self.connection.execute(
                "SELECT q.chat_id, q.message_id, q.user_id, q.status, q.payload, "
                "q.attempts, q.created_at, "
                "CASE WHEN q.created_at <= datetime('now', ?) THEN 1 ELSE 0 END "
                "AS expired "
                "FROM queued_requests AS q "
                "LEFT JOIN processed_messages AS p "
                "ON p.chat_id = q.chat_id AND p.message_id = q.message_id "
                "WHERE q.status IN ('queued', 'processing') "
                "AND (p.status IS NULL OR p.status != 'done') "
                "ORDER BY q.created_at, q.chat_id, q.message_id",
                (cutoff,),
            )
        )

    def cancel_expired_queued_requests(self, max_age_hours: int = 24) -> int:
        cutoff = f"-{max(0, int(max_age_hours))} hours"
        with self.connection as conn:
            return conn.execute(
                "UPDATE queued_requests SET status = 'cancelled', payload = '{}', "
                "updated_at = CURRENT_TIMESTAMP "
                "WHERE status IN ('queued', 'processing') "
                "AND created_at <= datetime('now', ?)",
                (cutoff,),
            ).rowcount

    def prune_queued_requests(self, older_than_days: int = 7) -> int:
        """Удаляет давно завершённые задания, оставляя активные."""
        cutoff = f"-{max(0, int(older_than_days))} days"
        with self.connection as conn:
            conn.execute(
                "UPDATE queued_requests SET payload = '{}' "
                "WHERE status IN ('done', 'failed', 'cancelled') AND payload != '{}'"
            )
            return conn.execute(
                "DELETE FROM queued_requests "
                "WHERE status IN ('done', 'failed', 'cancelled') "
                "AND updated_at <= datetime('now', ?)",
                (cutoff,),
            ).rowcount
