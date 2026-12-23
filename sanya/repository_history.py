import logging
import sqlite3
from datetime import datetime, timezone
from typing import Dict, List, Optional, Tuple

from .config import MAX_CONTEXT_CHARS, MAX_HISTORY
from .repository_common import _parse_created_at

logger = logging.getLogger(__name__)


class HistoryMixin:
    def count_user_chat_messages(self, chat_id: int, user_id: int) -> int:
        return self.connection.execute(
            "SELECT COUNT(*) FROM messages WHERE chat_id = ? AND user_id = ? AND role = 'user'",
            (chat_id, user_id),
        ).fetchone()[0]

    def list_chat_speakers(self, chat_id: int) -> list[int]:
        rows = self.connection.execute(
            "SELECT DISTINCT user_id FROM messages "
            "WHERE chat_id = ? AND role = 'user' AND user_id > 0 ORDER BY user_id",
            (chat_id,),
        )
        return [row[0] for row in rows]

    def save_message(
        self,
        chat_id: int,
        message_id: int,
        reply_to_id: Optional[int],
        user_id: int,
        user_name: str,
        role: str,
        content: str,
    ) -> bool:
        try:
            with self.connection as conn:
                if message_id and int(message_id) > 0:
                    # Настоящий Telegram message_id уникален в чате: повторная
                    # запись после краша не должна дублировать вопрос/ответ.
                    conn.execute(
                        """
                        INSERT INTO messages (chat_id, message_id, reply_to_id, user_id, user_name, role, content)
                        SELECT ?, ?, ?, ?, ?, ?, ?
                        WHERE NOT EXISTS (
                            SELECT 1 FROM messages
                            WHERE chat_id = ? AND message_id = ? AND role = ?
                        )
                        """,
                        (
                            chat_id,
                            message_id,
                            reply_to_id,
                            user_id,
                            user_name,
                            role,
                            content,
                            chat_id,
                            message_id,
                            role,
                        ),
                    )
                else:
                    # message_id=0 (медиа) не уникален: такие строки пишутся как раньше.
                    conn.execute(
                        """
                        INSERT INTO messages (chat_id, message_id, reply_to_id, user_id, user_name, role, content)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            chat_id,
                            message_id,
                            reply_to_id,
                            user_id,
                            user_name,
                            role,
                            content,
                        ),
                    )
            return True
        except Exception as e:
            logger.error(f"Ошибка сохранения сообщения в SQLite: {e}")
            return False

    def get_message(self, chat_id: int, message_id: int) -> Optional[sqlite3.Row]:
        try:
            with self.connection as conn:
                cur = conn.execute(
                    "SELECT user_name, content, role FROM messages WHERE chat_id = ? AND message_id = ?",
                    (chat_id, message_id),
                )
                return cur.fetchone()
        except sqlite3.Error:
            logger.exception("Ошибка чтения сообщения из SQLite")
            raise
        except Exception as e:
            logger.error(f"Ошибка чтения сообщения из SQLite: {e}")
            return None

    def save_chat_answer(
        self,
        chat_id: int,
        message_ids: list[int],
        question_id: int,
        bot_id: int,
        text: str,
    ) -> bool:
        if not message_ids:
            return False
        # Follow-up replies can target any part of a burst. Store its text once.
        try:
            with self.connection as conn:
                for i, mid in enumerate(message_ids):
                    content = text if i == 0 else ""
                    if mid and int(mid) > 0:
                        conn.execute(
                            "INSERT INTO messages (chat_id, message_id, reply_to_id, user_id, user_name, role, content, scoped_answer) "
                            "SELECT ?, ?, ?, ?, 'Саня Пониёб', 'assistant', ?, 1 "
                            "WHERE NOT EXISTS ("
                            "SELECT 1 FROM messages WHERE chat_id = ? AND message_id = ? AND role = 'assistant'"
                            ")",
                            (chat_id, mid, question_id, bot_id, content, chat_id, mid),
                        )
                    else:
                        conn.execute(
                            "INSERT INTO messages (chat_id, message_id, reply_to_id, user_id, user_name, role, content, scoped_answer) "
                            "VALUES (?, ?, ?, ?, 'Саня Пониёб', 'assistant', ?, 1)",
                            (chat_id, mid, question_id, bot_id, content),
                        )
            return True
        except Exception as e:
            logger.error(f"Ошибка сохранения ответа в SQLite: {e}")
            return False

    def get_answer_question(self, chat_id: int, answer_id: int) -> sqlite3.Row | None:
        return self.connection.execute(
            "SELECT q.content FROM messages a JOIN messages q "
            "ON q.chat_id = a.chat_id AND q.message_id = a.reply_to_id AND q.role = 'user' "
            "WHERE a.chat_id = ? AND a.message_id = ? AND a.role = 'assistant' "
            "ORDER BY q.id DESC LIMIT 1",
            (chat_id, answer_id),
        ).fetchone()

    def get_dialogue_rows(
        self,
        chat_id: int,
        user_id: int,
        before: int,
        *,
        reply_to_id: int | None = None,
        limit: int = MAX_HISTORY,
        idle_hours: float | None = None,
    ) -> list[sqlite3.Row]:
        """Read one personal timeline or walk explicit Telegram reply links, never both.

        Root timeline reads stop at the newest pause longer than ``idle_hours`` so an
        old dialogue does not leak into a new session. Explicit reply chains are an
        intentional reference and are never cut by the idle boundary.
        """
        if reply_to_id is not None:
            branch = []
            cursor = before
            for _ in range(limit):
                if not 0 < reply_to_id < cursor:
                    break
                row = self.connection.execute(
                    "SELECT * FROM messages WHERE chat_id = ? AND message_id = ? "
                    "ORDER BY id DESC LIMIT 1",
                    (chat_id, reply_to_id),
                ).fetchone()
                if row is None:
                    # A missing ancestor may have been forgotten or cleared. Do not
                    # reuse surviving replies that could repeat its contents.
                    return []
                # Burst continuations share their parent; fetch the response body once.
                if row["role"] == "assistant" and not row["content"]:
                    body = self.connection.execute(
                        "SELECT * FROM messages WHERE chat_id = ? AND reply_to_id = ? "
                        "AND role = 'assistant' AND content != '' AND message_id > 0 "
                        "AND message_id <= ? ORDER BY message_id DESC LIMIT 1",
                        (chat_id, row["reply_to_id"], row["message_id"]),
                    ).fetchone()
                    if body:
                        branch.append(body)
                elif row["role"] in ("assistant", "user") and row["content"]:
                    branch.append(row)
                cursor, reply_to_id = row["message_id"], row["reply_to_id"] or 0
            return branch[::-1]
        # Root turns only. An answer to a reply can contain another participant's
        # words, and must not reappear in the personal timeline outside that branch.
        # In a group most author messages are side chatter with other people. Keep
        # solved bot turns plus only a few latest unanswered remarks as current
        # context; otherwise a 7B model answers every old side remark at once.
        questions = self.connection.execute(
            "SELECT * FROM messages WHERE chat_id = ? AND user_id = ? AND role = 'user' "
            "AND message_id > 0 AND message_id < ? AND COALESCE(reply_to_id, 0) = 0 "
            "AND content != '' ORDER BY message_id DESC, id DESC LIMIT ?",
            (chat_id, user_id, before, limit),
        ).fetchall()
        entries = []
        for question in reversed(questions):
            answer = self.connection.execute(
                "SELECT * FROM messages WHERE chat_id = ? AND reply_to_id = ? "
                "AND role = 'assistant' AND scoped_answer = 1 AND content != '' "
                "AND message_id > ? AND message_id < ? "
                "ORDER BY message_id DESC LIMIT 1",
                (chat_id, question["message_id"], question["message_id"], before),
            ).fetchone()
            entries.append((question, answer))
        if chat_id < 0 and entries:
            answered = [(question, answer) for question, answer in entries if answer]
            last_answered = max(
                (index for index, (_, answer) in enumerate(entries) if answer),
                default=-1,
            )
            trailing = [
                entry for entry in entries[last_answered + 1 :] if not entry[1]
            ][-3:]
            entries = answered + trailing if answered else entries[-3:]
        rows = []
        for question, answer in entries:
            rows.append(question)
            if answer:
                rows.append(answer)
        rows = sorted(rows, key=lambda row: (row["message_id"], row["id"]))[-limit:]
        if idle_hours is None:
            from . import repository as repository_module

            idle_hours = repository_module.SESSION_IDLE_HOURS
        if idle_hours <= 0 or not rows:
            return rows
        # The current request is brand new: compare it with the newest stored
        # row, otherwise a dialogue from days ago leaks into the new session.
        newest_at = _parse_created_at(rows[-1])
        if newest_at is not None:
            now = datetime.now(timezone.utc)
            if newest_at.tzinfo is None:
                newest_at = newest_at.replace(tzinfo=timezone.utc)
            try:
                idle = (now - newest_at).total_seconds()
            except TypeError:
                idle = 0.0
            if idle > idle_hours * 3600:
                return []
        if len(rows) < 2:
            return rows
        # Walk from the newest row back and drop the whole older session at the
        # first pause longer than the boundary. An unparseable timestamp is kept
        # as-is and does not reset the comparison anchor.
        kept = [rows[-1]]
        newer_at = _parse_created_at(rows[-1])
        for row in reversed(rows[:-1]):
            created_at = _parse_created_at(row)
            if newer_at is not None and created_at is not None:
                try:
                    gap = (newer_at - created_at).total_seconds()
                except TypeError:
                    gap = 0.0
                if gap > idle_hours * 3600:
                    break
            kept.append(row)
            if created_at is not None:
                newer_at = created_at
        return kept[::-1]

    def get_user_recent_messages(
        self, chat_id: int, user_id: int, limit: int = 5
    ) -> List[str]:
        """Last user messages from one member, for style examples only."""
        try:
            with self.connection as conn:
                rows = conn.execute(
                    """
                    SELECT content FROM messages
                    WHERE chat_id = ? AND user_id = ? AND role = 'user'
                        AND content != ''
                    ORDER BY id DESC
                    LIMIT ?
                    """,
                    (chat_id, user_id, limit),
                ).fetchall()
            return [str(row[0]).strip() for row in rows if str(row[0]).strip()]
        except sqlite3.Error:
            logger.exception("Ошибка чтения последних сообщений пользователя")
            raise
        except Exception:
            return []

    def get_recent_messages(
        self,
        chat_id: int,
        is_group: bool = True,
        limit: int = MAX_HISTORY,
        max_chars: int = MAX_CONTEXT_CHARS,
        before_message_id: int | None = None,
    ) -> Tuple[List[Dict[str, str]], bool]:
        """
        Возвращает историю сообщений.
        Если накопленный объем текста превышает max_chars (слишком много инфы),
        производится автоматический сброс/усечение старой части истории (sliding window),
        чтобы не перегружать контекст и вычислительные ресурсы ноутбука.
        """
        try:
            with self.connection as conn:
                cur = conn.execute(
                    """
                    SELECT role, user_name, content
                    FROM messages
                    WHERE chat_id = ? AND content != ''
                        AND (? IS NULL OR COALESCE(NULLIF(message_id, 0), reply_to_id, 0) < ?)
                    ORDER BY id DESC
                    LIMIT ?
                """,
                    (chat_id, before_message_id, before_message_id, limit),
                )
                rows = cur.fetchall()

            rows = list(reversed(rows))
            formatted: List[Dict[str, str]] = []
            for r in rows:
                role = r["role"]
                content = r["content"]
                user_name = r["user_name"] or "Кореш"
                if role == "assistant":
                    formatted.append({"role": "assistant", "content": content})
                else:
                    if is_group:
                        formatted.append(
                            {"role": "user", "content": f"[{user_name}]: {content}"}
                        )
                    else:
                        formatted.append({"role": "user", "content": content})

            total_chars = sum(len(m["content"]) for m in formatted)
            was_trimmed = False

            # Автоматический сброс старых сообщений при переполнении контекста
            if total_chars > max_chars:
                logger.warning(
                    f"[{chat_id}] Слишком много инфы в контексте ({total_chars} > {max_chars} симв.). "
                    f"Автоматический сброс старой части истории..."
                )
                was_trimmed = True
                while formatted and total_chars > max_chars:
                    dropped = formatted.pop(0)
                    total_chars -= len(dropped["content"])

            return formatted, was_trimmed
        except sqlite3.Error:
            logger.exception("Ошибка чтения истории из SQLite")
            raise
        except Exception as e:
            logger.error(f"Ошибка чтения истории из SQLite: {e}")
            return [], False

    def clear_history(self, chat_id: int) -> int | None:
        try:
            with self.connection as conn:
                deleted = conn.execute(
                    "DELETE FROM messages WHERE chat_id = ?", (chat_id,)
                ).rowcount
                # Очередь этого чата стирается в той же транзакции: после
                # рестарта restore() не должен воскресить удалённые запросы.
                conn.execute(
                    "DELETE FROM queued_requests WHERE chat_id = ?", (chat_id,)
                )
                conn.execute("DELETE FROM chess_games WHERE chat_id = ?", (chat_id,))
                return deleted
        except sqlite3.Error:
            logger.exception("Ошибка очистки истории в SQLite")
            return None

    def is_message_processed(self, chat_id: int, message_id: int) -> bool:
        return (
            self.connection.execute(
                "SELECT 1 FROM processed_messages WHERE chat_id = ? AND message_id = ?",
                (chat_id, message_id),
            ).fetchone()
            is not None
        )

    def mark_message_processed(
        self, chat_id: int, message_id: int, status: str = "pending"
    ) -> None:
        with self.connection as conn:
            conn.execute(
                "INSERT INTO processed_messages (chat_id, message_id, status) "
                "VALUES (?, ?, ?) "
                "ON CONFLICT(chat_id, message_id) DO UPDATE SET "
                "status = excluded.status, processed_at = CURRENT_TIMESTAMP",
                (chat_id, message_id, status),
            )

    def mark_message_completed(self, chat_id: int, message_id: int) -> None:
        with self.connection as conn:
            conn.execute(
                "UPDATE processed_messages "
                "SET status = 'done', processed_at = CURRENT_TIMESTAMP "
                "WHERE chat_id = ? AND message_id = ?",
                (chat_id, message_id),
            )

    def clear_pending_processed_messages(self) -> int:
        """Drop pending marks left by a killed worker so Telegram can redeliver."""
        with self.connection as conn:
            return conn.execute(
                "DELETE FROM processed_messages WHERE status = 'pending'"
            ).rowcount

    def unmark_message_processed(self, chat_id: int, message_id: int) -> None:
        with self.connection as conn:
            conn.execute(
                "DELETE FROM processed_messages WHERE chat_id = ? AND message_id = ?",
                (chat_id, message_id),
            )

    def prune_processed_messages(self, older_than_days: int = 7) -> int:
        cutoff = f"-{max(0, int(older_than_days))} days"
        with self.connection as conn:
            return conn.execute(
                "DELETE FROM processed_messages "
                "WHERE processed_at < datetime('now', ?)",
                (cutoff,),
            ).rowcount

    def prune_old_messages(self, chat_id: int, keep_last: int = 250):
        try:
            with self.connection as conn:
                conn.execute(
                    """
                    DELETE FROM messages
                    WHERE chat_id = ? AND id <= (
                        SELECT id FROM messages WHERE chat_id = ? ORDER BY id DESC LIMIT 1 OFFSET ?
                    )
                """,
                    (chat_id, chat_id, keep_last),
                )
        except Exception as e:
            logger.error(f"Ошибка обрезки старых сообщений: {e}")
