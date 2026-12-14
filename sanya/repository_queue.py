class QueueMixin:
    # --- Очередь принятых запросов (переживает рестарт) ---------------------

    def save_queued_request(
        self, chat_id: int, message_id: int, payload: str
    ) -> None:
        """Запоминает принятое задание; повторный enqueue перезаписывает его."""
        with self.connection as conn:
            conn.execute(
                "INSERT INTO queued_requests (chat_id, message_id, status, payload) "
                "VALUES (?, ?, 'queued', ?) "
                "ON CONFLICT(chat_id, message_id) DO UPDATE SET "
                "status = 'queued', payload = excluded.payload, attempts = 0, "
                "updated_at = CURRENT_TIMESTAMP",
                (chat_id, message_id, payload),
            )

    def get_queued_request(self, chat_id: int, message_id: int):
        return self.connection.execute(
            "SELECT chat_id, message_id, status, payload, attempts, created_at "
            "FROM queued_requests WHERE chat_id = ? AND message_id = ?",
            (chat_id, message_id),
        ).fetchone()

    def set_queued_request_status(
        self, chat_id: int, message_id: int, status: str
    ) -> int:
        with self.connection as conn:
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
                "WHERE chat_id = ? AND message_id = ?",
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
        """
        cutoff = f"-{max(0, int(max_age_hours))} hours"
        return list(
            self.connection.execute(
                "SELECT q.chat_id, q.message_id, q.status, q.payload, q.attempts, "
                "q.created_at, "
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
                "UPDATE queued_requests SET status = 'cancelled', "
                "updated_at = CURRENT_TIMESTAMP "
                "WHERE status IN ('queued', 'processing') "
                "AND created_at <= datetime('now', ?)",
                (cutoff,),
            ).rowcount

    def prune_queued_requests(self, older_than_days: int = 7) -> int:
        """Удаляет давно завершённые задания, оставляя активные."""
        cutoff = f"-{max(0, int(older_than_days))} days"
        with self.connection as conn:
            return conn.execute(
                "DELETE FROM queued_requests "
                "WHERE status IN ('done', 'failed', 'cancelled') "
                "AND updated_at <= datetime('now', ?)",
                (cutoff,),
            ).rowcount
