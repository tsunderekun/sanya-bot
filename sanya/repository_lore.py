import logging
import sqlite3
from typing import List, Optional, Tuple

from .lore import INITIAL_CHATS_LORE

logger = logging.getLogger(__name__)


class LoreMixin:
    def get_chat_profile(self, chat_id: int) -> Optional[sqlite3.Row]:
        """Возвращает профиль и лор чата/конфы из БД."""
        try:
            with self.connection as conn:
                cur = conn.execute(
                    "SELECT chat_id, title, chat_lore, updated_at FROM chat_profiles WHERE chat_id = ?",
                    (chat_id,),
                )
                return cur.fetchone()
        except sqlite3.Error:
            logger.exception("Ошибка получения профиля чата %s", chat_id)
            raise
        except Exception as e:
            logger.error(f"Ошибка получения профиля чата {chat_id}: {e}")
            return None

    def _sync_chat_lore_column(self, conn, chat_id: int):
        """Пересобирает chat_profiles.chat_lore из всех записей chat_lore_entries."""
        cur = conn.execute(
            "SELECT content FROM chat_lore_entries WHERE chat_id = ? ORDER BY id ASC",
            (chat_id,),
        )
        entries = [
            r["content"].strip()
            for r in cur.fetchall()
            if r["content"] and r["content"].strip()
        ]
        combined = "\n".join(entries)
        conn.execute(
            "UPDATE chat_profiles SET chat_lore = ?, updated_at = CURRENT_TIMESTAMP WHERE chat_id = ?",
            (combined, chat_id),
        )

    def add_chat_lore_entry(
        self, chat_id: int, title: str, content: str, added_by: int = 0
    ) -> int:
        """Добавляет новый факт в лор конфы (аппенд) и возвращает присвоенный ID."""
        clean_content = content.strip()
        if not clean_content:
            return 0
        try:
            with self.connection as conn:
                conn.execute(
                    """
                    INSERT INTO chat_profiles (chat_id, title, chat_lore, updated_at)
                    VALUES (?, ?, '', CURRENT_TIMESTAMP)
                    ON CONFLICT(chat_id) DO UPDATE SET
                        title = CASE WHEN excluded.title != '' THEN excluded.title ELSE chat_profiles.title END;
                """,
                    (chat_id, title),
                )

                cur = conn.execute(
                    "INSERT INTO chat_lore_entries (chat_id, content, added_by) VALUES (?, ?, ?)",
                    (chat_id, clean_content, added_by),
                )
                entry_id = cur.lastrowid
                self._sync_chat_lore_column(conn, chat_id)
                return entry_id
        except Exception as e:
            logger.error(f"Ошибка добавления факта в лор чата {chat_id}: {e}")
            return 0

    def get_chat_lore_entries(self, chat_id: int) -> List[sqlite3.Row]:
        """Возвращает список всех отдельных фактов лора конфы с их ID."""
        try:
            with self.connection as conn:
                cur = conn.execute(
                    "SELECT id, chat_id, content, added_by, created_at FROM chat_lore_entries WHERE chat_id = ? ORDER BY id ASC",
                    (chat_id,),
                )
                return cur.fetchall()
        except sqlite3.Error:
            logger.exception("Ошибка получения записей лора чата %s", chat_id)
            raise
        except Exception as e:
            logger.error(f"Ошибка получения записей лора чата {chat_id}: {e}")
            return []

    def clear_chat_lore(self, chat_id: int, through_id: int) -> int:
        with self.connection as conn:
            deleted = conn.execute(
                "DELETE FROM chat_lore_entries WHERE chat_id = ? AND id <= ?",
                (chat_id, through_id),
            ).rowcount
            self._sync_chat_lore_column(conn, chat_id)
        return deleted

    def delete_chat_lore_entry(
        self, entry_id: int, chat_id: Optional[int] = None
    ) -> Optional[Tuple[int, str]]:
        """Удаляет отдельный факт лора конфы по ID. Возвращает (chat_id, content) при успехе."""
        res = self.delete_chat_lore_entries([entry_id], chat_id)
        if res:
            return res[0][1], res[0][2]
        return None

    def delete_chat_lore_entries(
        self, entry_ids: List[int], chat_id: Optional[int] = None
    ) -> List[Tuple[int, int, str]]:
        """
        Удаляет пачку записей лора конфы по списку ID.
        Возвращает список кортежей (entry_id, chat_id, content) для всех успешно удаленных записей.
        """
        if not entry_ids:
            return []
        deleted = []
        affected_chats = set()
        try:
            with self.connection as conn:
                for eid in entry_ids:
                    if chat_id is not None:
                        cur = conn.execute(
                            "SELECT chat_id, content FROM chat_lore_entries WHERE id = ? AND chat_id = ?",
                            (eid, chat_id),
                        )
                    else:
                        cur = conn.execute(
                            "SELECT chat_id, content FROM chat_lore_entries WHERE id = ?",
                            (eid,),
                        )
                    row = cur.fetchone()
                    if row:
                        c_id = row["chat_id"]
                        content = row["content"]
                        conn.execute(
                            "DELETE FROM chat_lore_entries WHERE id = ?", (eid,)
                        )
                        deleted.append((eid, c_id, content))
                        affected_chats.add(c_id)
                for c_id in affected_chats:
                    self._sync_chat_lore_column(conn, c_id)
        except sqlite3.Error:
            logger.exception("Ошибка массового удаления записей лора %s", entry_ids)
            raise
        except Exception as e:
            logger.error(f"Ошибка массового удаления записей лора {entry_ids}: {e}")
            return []
        return deleted

    def restore_initial_chats_lore(self) -> int:
        """Добавляет отсутствующие базовые записи лора конф, не удаляя ручные."""
        try:
            with self.connection as conn:
                for chat_id, data in INITIAL_CHATS_LORE.items():
                    self._restore_chat_lore(conn, chat_id, data)
                return len(INITIAL_CHATS_LORE)
        except Exception as e:
            logger.error(f"Ошибка восстановления лора конф: {e}")
            return 0

    def restore_single_chat_lore(self, chat_id: int) -> bool:
        if chat_id not in INITIAL_CHATS_LORE:
            return False
        try:
            with self.connection as conn:
                self._restore_chat_lore(conn, chat_id, INITIAL_CHATS_LORE[chat_id])
            return True
        except Exception as e:
            logger.error(f"Ошибка восстановления лора чата {chat_id}: {e}")
            return False

    def _restore_chat_lore(self, conn, chat_id: int, data) -> None:
        title = data.get("title") or ""
        lore = (data.get("lore") or "").strip()
        conn.execute(
            """
            INSERT INTO chat_profiles (chat_id, title, chat_lore, updated_at)
            VALUES (?, ?, ?, CURRENT_TIMESTAMP)
            ON CONFLICT(chat_id) DO UPDATE SET
                chat_lore = CASE WHEN chat_profiles.chat_lore IS NULL OR chat_profiles.chat_lore = '' THEN excluded.chat_lore ELSE chat_profiles.chat_lore END,
                title = CASE WHEN chat_profiles.title IS NULL OR chat_profiles.title = '' THEN excluded.title ELSE chat_profiles.title END,
                updated_at = CURRENT_TIMESTAMP;
            """,
            (chat_id, title, lore),
        )
        if lore:
            conn.execute(
                "INSERT INTO chat_lore_entries (chat_id, content, added_by) "
                "SELECT ?, ?, 0 WHERE NOT EXISTS ("
                "SELECT 1 FROM chat_lore_entries WHERE chat_id = ? AND content = ?"
                ")",
                (chat_id, lore, chat_id, lore),
            )
        self._sync_chat_lore_column(conn, chat_id)

    def set_chat_lore(self, chat_id: int, title: str, chat_lore: str):
        """Задает или обновляет лор/факты конфы целиком (перезапись)."""
        try:
            with self.connection as conn:
                conn.execute(
                    """
                    INSERT INTO chat_profiles (chat_id, title, chat_lore, updated_at)
                    VALUES (?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(chat_id) DO UPDATE SET
                        chat_lore = excluded.chat_lore,
                        title = CASE WHEN excluded.title != '' THEN excluded.title ELSE chat_profiles.title END,
                        updated_at = CURRENT_TIMESTAMP;
                """,
                    (chat_id, title, chat_lore),
                )
                conn.execute(
                    "DELETE FROM chat_lore_entries WHERE chat_id = ?", (chat_id,)
                )
                if chat_lore.strip():
                    conn.execute(
                        "INSERT INTO chat_lore_entries (chat_id, content, added_by) VALUES (?, ?, 0)",
                        (chat_id, chat_lore.strip()),
                    )
        except Exception as e:
            logger.error(f"Ошибка сохранения лора чата {chat_id}: {e}")

    def update_chat_title(self, chat_id: int, title: str):
        """Обновляет название чата при получении сообщений."""
        if not title:
            return
        try:
            with self.connection as conn:
                conn.execute(
                    """
                    INSERT INTO chat_profiles (chat_id, title, chat_lore, updated_at)
                    VALUES (?, ?, '', CURRENT_TIMESTAMP)
                    ON CONFLICT(chat_id) DO UPDATE SET
                        title = excluded.title;
                """,
                    (chat_id, title),
                )
        except Exception as e:
            logger.error(f"Ошибка обновления названия чата {chat_id}: {e}")
