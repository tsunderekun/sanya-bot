import json
import logging
import sqlite3
from typing import List, Optional, Tuple

from .lore import INITIAL_KENTS_PROFILES
from .observations import SELF_FACT_PREFIX
from .repository_common import AmbiguousUsername

logger = logging.getLogger(__name__)


class UsersMixin:
    def find_user_by_username(
        self, username: str, *, current_only: bool = False
    ) -> Optional[sqlite3.Row]:
        """Ищет пользователя по username (с @ или без) в user_profiles и messages."""
        clean_name = username.strip().replace("@", "").lower()
        if not clean_name:
            return None
        try:
            with self.connection as conn:
                # 1. Поиск в таблице user_profiles (выражение совпадает с
                # idx_user_name_key, чтобы SQLite использовал индекс).
                cur = conn.execute(
                    "SELECT user_id, user_name, first_name, persona_notes, message_count FROM user_profiles WHERE lower(replace(user_name, '@', '')) = ? ORDER BY last_seen DESC, user_id LIMIT 2",
                    (clean_name,),
                )
                rows = cur.fetchall()
                if rows:
                    if current_only and len(rows) > 1:
                        raise AmbiguousUsername(clean_name)
                    return rows[0]
                if current_only:
                    return None

                # 2. Если не найден в профилях, ищем в истории сообщений messages
                cur = conn.execute(
                    "SELECT user_id, user_name FROM messages WHERE lower(replace(user_name, '@', '')) = ? ORDER BY id DESC LIMIT 1",
                    (clean_name,),
                )
                msg_row = cur.fetchone()
                if msg_row:
                    return self.get_user_profile(msg_row["user_id"])
                return None
        except AmbiguousUsername:
            raise
        except sqlite3.Error:
            logger.exception("Ошибка поиска пользователя по нику '%s'", username)
            raise
        except Exception as e:
            logger.error(f"Ошибка поиска пользователя по нику '{username}': {e}")
            if current_only:
                raise
            return None

    def update_user_profile(self, user_id: int, user_name: str, first_name: str = ""):
        """Обновляет профиль пользователя в БД (счетчик сообщений, ник, время последней активности)."""
        try:
            with self.connection as conn:
                conn.execute(
                    """
                    INSERT INTO user_profiles (user_id, user_name, first_name, first_seen, last_seen, message_count)
                    VALUES (?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1)
                    ON CONFLICT(user_id) DO UPDATE SET
                        user_name = excluded.user_name,
                        first_name = excluded.first_name,
                        last_seen = CURRENT_TIMESTAMP,
                        message_count = message_count + 1;
                """,
                    (user_id, user_name, first_name),
                )
        except Exception as e:
            logger.error(f"Ошибка обновления профиля пользователя {user_id}: {e}")

    def get_user_profile(self, user_id: int) -> Optional[sqlite3.Row]:
        """Возвращает сохраненный профиль пользователя из БД."""
        try:
            with self.connection as conn:
                cur = conn.execute(
                    "SELECT user_id, user_name, first_name, first_seen, last_seen, message_count, facts, persona_notes FROM user_profiles WHERE user_id = ?",
                    (user_id,),
                )
                return cur.fetchone()
        except sqlite3.Error:
            logger.exception("Ошибка получения профиля пользователя %s", user_id)
            raise
        except Exception as e:
            logger.error(f"Ошибка получения профиля пользователя {user_id}: {e}")
            return None

    def find_scoped_people_by_name(self, chat_id: int, author_id: int, name: str):
        """Exact display-name lookup for identity questions, not a global search."""
        known_ids = tuple(INITIAL_KENTS_PROFILES)
        placeholders = ", ".join("?" for _ in known_ids)
        rows = self.connection.execute(
            "SELECT p.user_id, p.user_name, p.first_name, p.persona_notes "
            "FROM user_profiles AS p "
            f"WHERE p.user_id = ? OR p.user_id IN ({placeholders}) OR "
            "(? < 0 AND EXISTS (SELECT 1 FROM messages AS m "
            "WHERE m.chat_id = ? AND m.user_id = p.user_id AND m.role = 'user'))",
            (author_id, *known_ids, chat_id, chat_id),
        )
        key = name.casefold()
        matches = []
        for row in rows:
            if any(
                (row[field] or "").strip().lstrip("@").casefold() == key
                for field in ("user_name", "first_name")
            ):
                matches.append(row)
                if len(matches) == 2:
                    break
        return matches

    def get_all_kents(self) -> List[sqlite3.Row]:
        """Возвращает список всех кентов, у которых заполнены persona_notes."""
        try:
            with self.connection as conn:
                cur = conn.execute(
                    "SELECT user_id, user_name, first_name, persona_notes, message_count FROM user_profiles WHERE persona_notes IS NOT NULL AND persona_notes != '' ORDER BY message_count DESC"
                )
                return cur.fetchall()
        except sqlite3.Error:
            logger.exception("Ошибка получения списка кентов")
            raise
        except Exception as e:
            logger.error(f"Ошибка получения списка кентов: {e}")
            return []

    def _sync_user_persona_notes_column(self, conn, user_id: int):
        """Пересобирает user_profiles.persona_notes из всех записей kent_facts_entries."""
        cur = conn.execute(
            "SELECT content FROM kent_facts_entries WHERE user_id = ? ORDER BY id ASC",
            (user_id,),
        )
        entries = [
            r["content"].strip()
            for r in cur.fetchall()
            if r["content"] and r["content"].strip()
        ]
        combined = "\n".join(entries)
        conn.execute(
            "UPDATE user_profiles SET persona_notes = ? WHERE user_id = ?",
            (combined, user_id),
        )

    def add_kent_fact_entry(
        self,
        user_id: int,
        content: str,
        user_name: str = "",
        first_name: str = "",
        added_by: int = 0,
    ) -> int:
        """Добавляет новый факт о кенте (аппенд) и возвращает присвоенный ID."""
        clean_content = content.strip()
        if not clean_content:
            return 0
        try:
            with self.connection as conn:
                conn.execute(
                    """
                    INSERT INTO user_profiles (user_id, user_name, first_name, persona_notes, first_seen, last_seen, message_count)
                    VALUES (?, ?, ?, '', CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1)
                    ON CONFLICT(user_id) DO UPDATE SET
                        user_name = CASE WHEN excluded.user_name != '' THEN excluded.user_name ELSE user_profiles.user_name END,
                        first_name = CASE WHEN excluded.first_name != '' THEN excluded.first_name ELSE user_profiles.first_name END;
                """,
                    (user_id, user_name, first_name),
                )

                cur = conn.execute(
                    "INSERT INTO kent_facts_entries (user_id, content, added_by) VALUES (?, ?, ?)",
                    (user_id, clean_content, added_by),
                )
                entry_id = cur.lastrowid
                self._sync_user_persona_notes_column(conn, user_id)
                return entry_id
        except Exception as e:
            logger.error(f"Ошибка добавления факта о кенте {user_id}: {e}")
            return 0

    def get_kent_fact_entries(self, user_id: int) -> List[sqlite3.Row]:
        """Возвращает список всех отдельных фактов о кенте с их ID."""
        try:
            with self.connection as conn:
                cur = conn.execute(
                    "SELECT id, user_id, content, added_by, created_at FROM kent_facts_entries WHERE user_id = ? ORDER BY id ASC",
                    (user_id,),
                )
                return cur.fetchall()
        except sqlite3.Error:
            logger.exception("Ошибка получения фактов о кенте %s", user_id)
            raise
        except Exception as e:
            logger.error(f"Ошибка получения фактов о кенте {user_id}: {e}")
            return []

    def clear_kent_facts(self, user_id: int, through_id: int) -> int:
        with self.connection as conn:
            deleted = conn.execute(
                "DELETE FROM kent_facts_entries WHERE user_id = ? AND id <= ?",
                (user_id, through_id),
            ).rowcount
            self._sync_user_persona_notes_column(conn, user_id)
        return deleted

    def is_kent_blocked(self, chat_id: int, user_id: int) -> bool:
        return (
            self.connection.execute(
                "SELECT 1 FROM chat_blocked_kents WHERE chat_id = ? AND user_id = ?",
                (chat_id, user_id),
            ).fetchone()
            is not None
        )

    def get_all_consent(self, chat_id: int, user_id: int) -> str | None:
        row = self.connection.execute(
            "SELECT state FROM chat_all_consents WHERE chat_id = ? AND user_id = ?",
            (chat_id, user_id),
        ).fetchone()
        return row[0] if row else None

    def set_all_consent(self, chat_id: int, user_id: int, state: str) -> None:
        if state not in ("allowed", "denied"):
            raise ValueError(f"Unsupported /all consent state: {state}")
        with self.connection as conn:
            conn.execute(
                "INSERT INTO chat_all_consents (chat_id, user_id, state) VALUES (?, ?, ?) "
                "ON CONFLICT(chat_id, user_id) DO UPDATE SET "
                "state = excluded.state, updated_at = CURRENT_TIMESTAMP",
                (chat_id, user_id, state),
            )

    def list_all_allowed(self, chat_id: int) -> set[int]:
        rows = self.connection.execute(
            "SELECT user_id FROM chat_all_consents "
            "WHERE chat_id = ? AND state = 'allowed'",
            (chat_id,),
        )
        return {row[0] for row in rows}

    def set_kent_blocked(self, chat_id: int, user_id: int, blocked: bool) -> bool:
        with self.connection as conn:
            sql = (
                "INSERT OR IGNORE INTO chat_blocked_kents (chat_id, user_id) VALUES (?, ?)"
                if blocked
                else "DELETE FROM chat_blocked_kents WHERE chat_id = ? AND user_id = ?"
            )
            return conn.execute(sql, (chat_id, user_id)).rowcount > 0

    def delete_kent_fact_entry(
        self, entry_id: int, user_id: Optional[int] = None
    ) -> Optional[Tuple[int, str]]:
        """Удаляет отдельный факт о кенте по ID. Возвращает (user_id, content) при успехе."""
        res = self.delete_kent_fact_entries([entry_id], user_id)
        if res:
            return res[0][1], res[0][2]
        return None

    def delete_kent_fact_entries(
        self, entry_ids: List[int], user_id: Optional[int] = None
    ) -> List[Tuple[int, int, str]]:
        """
        Удаляет пачку фактов о кентах по списку ID.
        Возвращает список кортежей (entry_id, user_id, content) для всех успешно удаленных записей.
        """
        if not entry_ids:
            return []
        deleted = []
        affected_users = set()
        try:
            with self.connection as conn:
                for eid in entry_ids:
                    if user_id is not None:
                        cur = conn.execute(
                            "SELECT user_id, content FROM kent_facts_entries WHERE id = ? AND user_id = ?",
                            (eid, user_id),
                        )
                    else:
                        cur = conn.execute(
                            "SELECT user_id, content FROM kent_facts_entries WHERE id = ?",
                            (eid,),
                        )
                    row = cur.fetchone()
                    if row:
                        u_id = row["user_id"]
                        content = row["content"]
                        conn.execute(
                            "DELETE FROM kent_facts_entries WHERE id = ?", (eid,)
                        )
                        deleted.append((eid, u_id, content))
                        affected_users.add(u_id)
                for u_id in affected_users:
                    self._sync_user_persona_notes_column(conn, u_id)
        except sqlite3.Error:
            logger.exception(
                "Ошибка массового удаления фактов о кентах %s", entry_ids
            )
            raise
        except Exception as e:
            logger.error(f"Ошибка массового удаления фактов о кентах {entry_ids}: {e}")
            return []
        return deleted

    def set_persona_notes(
        self,
        user_id: int,
        persona_notes: str,
        user_name: str = "",
        first_name: str = "",
    ):
        """Задает или обновляет персональные заметки о кенте целиком (перезапись)."""
        try:
            with self.connection as conn:
                conn.execute(
                    """
                    INSERT INTO user_profiles (user_id, user_name, first_name, persona_notes, first_seen, last_seen, message_count)
                    VALUES (?, ?, ?, ?, CURRENT_TIMESTAMP, CURRENT_TIMESTAMP, 1)
                    ON CONFLICT(user_id) DO UPDATE SET
                        persona_notes = excluded.persona_notes,
                        user_name = CASE WHEN excluded.user_name != '' THEN excluded.user_name ELSE user_profiles.user_name END,
                        first_name = CASE WHEN excluded.first_name != '' THEN excluded.first_name ELSE user_profiles.first_name END;
                """,
                    (user_id, user_name, first_name, persona_notes),
                )
                conn.execute(
                    "DELETE FROM kent_facts_entries WHERE user_id = ?", (user_id,)
                )
                if persona_notes.strip():
                    conn.execute(
                        "INSERT INTO kent_facts_entries (user_id, content, added_by) VALUES (?, ?, 0)",
                        (user_id, persona_notes.strip()),
                    )
        except Exception as e:
            logger.error(f"Ошибка сохранения persona_notes для {user_id}: {e}")

    def restore_initial_kents(self) -> int:
        """Добавляет отсутствующие базовые заметки, не удаляя существующие."""
        try:
            with self.connection as conn:
                for uid, pdata in INITIAL_KENTS_PROFILES.items():
                    self._restore_kent(conn, uid, pdata)
                return len(INITIAL_KENTS_PROFILES)
        except Exception as e:
            logger.error(f"Ошибка восстановления базовых кентов: {e}")
            return 0

    def restore_single_kent(self, user_id: int) -> bool:
        """Восстанавливает одного базового кента из INITIAL_KENTS_PROFILES."""
        if user_id not in INITIAL_KENTS_PROFILES:
            return False
        pdata = INITIAL_KENTS_PROFILES[user_id]
        try:
            with self.connection as conn:
                self._restore_kent(conn, user_id, pdata)
            return True
        except Exception as e:
            logger.error(f"Ошибка восстановления кента {user_id}: {e}")
            return False

    def _restore_kent(self, conn, user_id, pdata):
        conn.execute(
            "INSERT INTO user_profiles (user_id, user_name, first_name) VALUES (?, ?, ?) "
            "ON CONFLICT(user_id) DO NOTHING",
            (user_id, pdata["user_name"], pdata["first_name"]),
        )
        mirror = (
            conn.execute(
                "SELECT persona_notes FROM user_profiles WHERE user_id=?", (user_id,)
            ).fetchone()[0]
            or ""
        ).strip()
        facts = [
            row[0]
            for row in conn.execute(
                "SELECT content FROM kent_facts_entries WHERE user_id=? ORDER BY id",
                (user_id,),
            )
        ]
        # Preserve legacy notes that were never copied into the fact entries.
        if mirror and mirror not in (
            pdata["notes"],
            "\n".join(f.strip() for f in facts if f and f.strip()),
        ):
            conn.execute(
                "INSERT INTO kent_facts_entries (user_id, content) VALUES (?, ?)",
                (user_id, mirror),
            )
        conn.execute(
            "INSERT INTO kent_facts_entries (user_id, content, added_by) "
            "SELECT ?, ?, 0 WHERE NOT EXISTS (SELECT 1 FROM kent_facts_entries WHERE user_id=? AND content=?)",
            (user_id, pdata["notes"], user_id, pdata["notes"]),
        )
        self._sync_user_persona_notes_column(conn, user_id)

    def clear_user_data(
        self, user_id: int, delete_profile: bool = False
    ) -> Tuple[int, bool] | None:
        """
        Удаляет сообщения пользователя из базы данных.
        Если delete_profile=False:
            Удаляются сообщения и тихие самоописания, профиль и persona_notes сохраняются
            (сбрасывается только счетчик сообщений message_count = 0).
        Если delete_profile=True (только по подтвержденному решению админа):
            Удаляются и сообщения, и профиль из user_profiles.
        """
        try:
            with self.connection as conn:
                # Ответы бота на вопросы пользователя тоже содержат его текст.
                conn.execute(
                    "DELETE FROM messages "
                    "WHERE role = 'assistant' AND EXISTS ("
                    "  SELECT 1 FROM messages q "
                    "  WHERE q.chat_id = messages.chat_id "
                    "    AND q.user_id = ? "
                    "    AND q.message_id > 0 "
                    "    AND q.message_id = messages.reply_to_id"
                    ")",
                    (user_id,),
                )
                cur_msg = conn.execute(
                    "DELETE FROM messages WHERE user_id = ?", (user_id,)
                )
                deleted_messages = cur_msg.rowcount
                # Удаляем задания очереди пользователя в той же транзакции,
                # чтобы /clear и /forgetme не оставляли текст и restore() не
                # восстановил запрос после рестарта.
                conn.execute(
                    "DELETE FROM queued_requests WHERE user_id = ?", (user_id,)
                )
                conn.execute(
                    "DELETE FROM chess_games WHERE opponent_id = ?", (user_id,)
                )
                legacy_rows = conn.execute(
                    "SELECT chat_id, message_id, payload FROM queued_requests "
                    "WHERE user_id IS NULL"
                ).fetchall()
                for row in legacy_rows:
                    try:
                        payload = json.loads(row[2] or "{}")
                        author = (
                            payload.get("author") if isinstance(payload, dict) else None
                        )
                        owner_id = int((author or {}).get("id") or 0)
                    except (TypeError, ValueError, AttributeError):
                        owner_id = 0
                    if owner_id == user_id:
                        conn.execute(
                            "DELETE FROM queued_requests "
                            "WHERE chat_id = ? AND message_id = ?",
                            (row[0], row[1]),
                        )
                conn.execute(
                    "DELETE FROM chat_all_consents WHERE user_id = ?", (user_id,)
                )

                if not delete_profile:
                    conn.execute(
                        "DELETE FROM auto_observed_facts WHERE entity_type='user' "
                        "AND entity_id=? AND substr(fact_key, 1, ?) = ?",
                        (user_id, len(SELF_FACT_PREFIX), SELF_FACT_PREFIX),
                    )
                if delete_profile:
                    conn.execute(
                        "DELETE FROM auto_observed_facts WHERE entity_type='user' AND entity_id=?",
                        (user_id,),
                    )
                    conn.execute(
                        "DELETE FROM kent_facts_entries WHERE user_id = ?", (user_id,)
                    )
                    conn.execute(
                        "DELETE FROM chat_blocked_kents WHERE user_id = ?", (user_id,)
                    )
                    conn.execute(
                        "DELETE FROM chat_members WHERE user_id = ?", (user_id,)
                    )
                    conn.execute(
                        "DELETE FROM image_generation_access WHERE user_id = ?",
                        (user_id,),
                    )
                    conn.execute(
                        "DELETE FROM image_generation_user_quota WHERE user_id = ?",
                        (user_id,),
                    )
                    cur_prof = conn.execute(
                        "DELETE FROM user_profiles WHERE user_id = ?", (user_id,)
                    )
                    deleted_profile = cur_prof.rowcount > 0
                else:
                    conn.execute(
                        "UPDATE user_profiles SET message_count = 0 WHERE user_id = ?",
                        (user_id,),
                    )
                    deleted_profile = False

                return deleted_messages, deleted_profile
        except Exception as e:
            logger.error(f"Ошибка очистки данных пользователя {user_id}: {e}")
            return None
