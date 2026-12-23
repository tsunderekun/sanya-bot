import logging
import random
import sqlite3
from typing import Dict, List, Optional

from .config import TOP_STICKERS_CHANCE
from .lore import DEFAULT_STICKER_PACKS

logger = logging.getLogger(__name__)


class StickersMixin:
    def add_sticker_pack(
        self,
        pack_name: str,
        title: str,
        is_default: bool = False,
        added_by: int = 0,
        *,
        chat_id: int = 0,
        stickers: List[Dict] | None = None,
    ):
        """Добавляет или обновляет стикерпак в БД."""
        try:
            with self.connection as conn:
                conn.execute(
                    """
                    INSERT INTO sticker_packs (chat_id, pack_name, title, is_default, added_by, created_at)
                    VALUES (?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                    ON CONFLICT(chat_id, pack_name) DO UPDATE SET
                        title = CASE WHEN sticker_packs.title != '' THEN sticker_packs.title ELSE excluded.title END,
                        is_default = CASE WHEN sticker_packs.is_default = 1 THEN 1 ELSE excluded.is_default END;
                """,
                    (chat_id, pack_name, title, 1 if is_default else 0, added_by),
                )
                if stickers is not None:
                    self._save_cached_stickers(conn, stickers)
            return True
        except Exception as e:
            logger.error(f"Ошибка сохранения стикерпака {pack_name}: {e}")
            return False

    def remove_sticker_pack(self, pack_name: str, *, chat_id: int = 0) -> bool:
        """Удаляет добавленный пользователями стикерпак и его кэш (базовые защищены)."""
        try:
            with self.connection as conn:
                cur = conn.execute(
                    "DELETE FROM sticker_packs "
                    "WHERE chat_id = ? AND pack_name = ? COLLATE NOCASE AND is_default = 0",
                    (chat_id, pack_name),
                )
                if cur.rowcount > 0:
                    remaining = conn.execute(
                        "SELECT 1 FROM sticker_packs WHERE pack_name = ? COLLATE NOCASE LIMIT 1",
                        (pack_name,),
                    ).fetchone()
                    if remaining is None:
                        conn.execute(
                            "DELETE FROM cached_stickers WHERE pack_name = ? COLLATE NOCASE",
                            (pack_name,),
                        )
                    return True
                return False
        except Exception as e:
            logger.error(f"Ошибка удаления стикерпака {pack_name}: {e}")
            return False

    def is_default_sticker_pack(self, pack_name: str) -> bool:
        """Проверяет, является ли стикерпак базовым (неудаляемым)."""
        try:
            with self.connection as conn:
                cur = conn.execute(
                    "SELECT MAX(is_default) AS is_default FROM sticker_packs WHERE pack_name = ? COLLATE NOCASE",
                    (pack_name,),
                )
                row = cur.fetchone()
                if row and row["is_default"]:
                    return True
        except sqlite3.Error:
            logger.exception("Ошибка проверки базового стикерпака %s", pack_name)
            raise
        except Exception as exc:
            logger.warning("Default sticker pack check failed: %s", type(exc).__name__)
        return any(
            pack_name.casefold() == name.casefold() for name in DEFAULT_STICKER_PACKS
        )

    def get_sticker_packs(self, chat_id: int | None = None) -> List[sqlite3.Row]:
        """Возвращает список стикерпаков (глобальные и опционально чата)."""
        try:
            with self.connection as conn:
                if chat_id is None:
                    cur = conn.execute(
                        """SELECT p.*, COALESCE(c.cnt, 0) AS sticker_count
                           FROM sticker_packs p LEFT JOIN (
                               SELECT pack_name, COUNT(*) AS cnt FROM cached_stickers GROUP BY pack_name
                           ) c USING (pack_name)
                           ORDER BY p.is_default DESC, p.pack_name ASC"""
                    )
                else:
                    cur = conn.execute(
                        """SELECT p.*, COALESCE(c.cnt, 0) AS sticker_count
                           FROM sticker_packs p LEFT JOIN (
                               SELECT pack_name, COUNT(*) AS cnt FROM cached_stickers GROUP BY pack_name
                           ) c USING (pack_name)
                           WHERE p.chat_id IN (0, ?)
                           ORDER BY p.is_default DESC, p.pack_name ASC""",
                        (chat_id,),
                    )
                return cur.fetchall()
        except sqlite3.Error:
            logger.exception("Ошибка чтения стикерпаков")
            raise
        except Exception as e:
            logger.error(f"Ошибка чтения стикерпаков: {e}")
            return []

    @staticmethod
    def _save_cached_stickers(conn, stickers: List[Dict]):
        conn.executemany(
            """
                        INSERT INTO cached_stickers (file_id, file_unique_id, pack_name, emoji, file_size, width, height, sanya_weight, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?, ?, CURRENT_TIMESTAMP)
                        ON CONFLICT(file_id) DO UPDATE SET
                            emoji = excluded.emoji,
                            file_size = excluded.file_size,
                            width = excluded.width,
                            height = excluded.height,
                            sanya_weight = CASE WHEN excluded.sanya_weight >= 5.0 THEN excluded.sanya_weight ELSE cached_stickers.sanya_weight END;
                    """,
            (
                (
                    st["file_id"],
                    st.get("file_unique_id", ""),
                    st["pack_name"],
                    st.get("emoji", ""),
                    st.get("file_size", 0),
                    st.get("width", 0),
                    st.get("height", 0),
                    st.get("sanya_weight", 0.005),
                )
                for st in stickers
            ),
        )

    def get_cached_stickers_count(self, pack_name: Optional[str] = None) -> int:
        """Возвращает число кэшированных стикеров."""
        try:
            with self.connection as conn:
                if pack_name:
                    cur = conn.execute(
                        "SELECT COUNT(*) as cnt FROM cached_stickers WHERE pack_name = ?",
                        (pack_name,),
                    )
                else:
                    cur = conn.execute("SELECT COUNT(*) as cnt FROM cached_stickers")
                row = cur.fetchone()
                return row["cnt"] if row else 0
        except sqlite3.Error:
            logger.exception("Ошибка подсчёта кэшированных стикеров")
            raise
        except Exception:
            return 0

    def get_random_sticker(
        self,
        emoji: Optional[str] = None,
        pack_name: Optional[str] = None,
        chat_id: int = 0,
    ) -> Optional[sqlite3.Row]:
        """
        Возвращает подходящий стикер для Сани Пониёба:
        - В 98.5% случаев (TOP_STICKERS_CHANCE) выбирает строго из коронных топовых стикеров Сани (sanya_weight >= 9.0).
        - В 1.5% случаев (ультраминимальный шанс) допускается любой другой стикер из кэша базы.
        """
        scope = (
            "EXISTS (SELECT 1 FROM sticker_packs sp "
            "WHERE sp.pack_name = cached_stickers.pack_name "
            "AND sp.chat_id IN (0, ?))"
        )
        try:
            with self.connection as conn:
                # Если явно запрошен конкретный пак
                if pack_name:
                    query = (
                        "SELECT file_id, file_unique_id, pack_name, emoji, sanya_weight "
                        "FROM cached_stickers WHERE pack_name = ? AND " + scope
                    )
                    params = [pack_name, chat_id]
                    if emoji:
                        clean_emoji = emoji.strip()
                        query += " AND (emoji LIKE ? OR emoji = ?)"
                        params.extend([f"%{clean_emoji}%", clean_emoji])
                    cur = conn.execute(query, tuple(params))
                    rows = cur.fetchall()
                    if not rows and emoji:
                        cur = conn.execute(
                            "SELECT file_id, file_unique_id, pack_name, emoji, sanya_weight "
                            "FROM cached_stickers WHERE pack_name = ? AND " + scope,
                            (pack_name, chat_id),
                        )
                        rows = cur.fetchall()
                    if not rows:
                        return None
                    weights = [
                        max(0.005, float(r["sanya_weight"] or 0.005)) for r in rows
                    ]
                    return random.choices(rows, weights=weights, k=1)[0]

                # 98.5% времени Саня использует СТРОГО свои коронные топовые стикеры
                prefer_top = random.random() < TOP_STICKERS_CHANCE

                if prefer_top:
                    # Топ-стикеры Сани (file_id из ORIGINAL_SANYA_TOP_STICKERS или sanya_weight >= 9.0)
                    top_query = (
                        "SELECT file_id, file_unique_id, pack_name, emoji, sanya_weight "
                        "FROM cached_stickers WHERE sanya_weight >= 9.0 AND " + scope
                    )
                    if emoji:
                        clean_emoji = emoji.strip()
                        cur = conn.execute(
                            top_query + " AND (emoji LIKE ? OR emoji = ?)",
                            (chat_id, f"%{clean_emoji}%", clean_emoji),
                        )
                        matching_top = cur.fetchall()
                        if matching_top:
                            weights = [float(r["sanya_weight"]) for r in matching_top]
                            return random.choices(matching_top, weights=weights, k=1)[0]

                    # Если точного совпадения по эмодзи среди топа нет или эмодзи не задан:
                    # Саня в 98.5% случаев выбирает любой из своих коронных топовых стикеров с учетом их весов!
                    cur = conn.execute(top_query, (chat_id,))
                    top_rows = cur.fetchall()
                    if top_rows:
                        weights = [float(r["sanya_weight"]) for r in top_rows]
                        return random.choices(top_rows, weights=weights, k=1)[0]

                # Ультраминимальный шанс (~1.5%): поиск по эмодзи среди всей базы
                if emoji:
                    clean_emoji = emoji.strip()
                    cur = conn.execute(
                        "SELECT file_id, file_unique_id, pack_name, emoji, sanya_weight "
                        "FROM cached_stickers WHERE (emoji LIKE ? OR emoji = ?) AND " + scope,
                        (f"%{clean_emoji}%", clean_emoji, chat_id),
                    )
                    rows = cur.fetchall()
                    if rows:
                        weights = [
                            max(0.005, float(r["sanya_weight"] or 0.005)) for r in rows
                        ]
                        return random.choices(rows, weights=weights, k=1)[0]

                # Фоллбэк на любой стикер из базы с ультраминимальными весами для не-топа
                cur = conn.execute(
                    "SELECT file_id, file_unique_id, pack_name, emoji, sanya_weight "
                    "FROM cached_stickers WHERE " + scope,
                    (chat_id,),
                )
                all_rows = cur.fetchall()
                if not all_rows:
                    return None
                weights = [
                    max(0.005, float(r["sanya_weight"] or 0.005)) for r in all_rows
                ]
                return random.choices(all_rows, weights=weights, k=1)[0]
        except sqlite3.Error:
            logger.exception("Ошибка выбора стикера")
            raise
        except Exception as e:
            logger.error(f"Ошибка выбора стикера: {e}")
            return None
