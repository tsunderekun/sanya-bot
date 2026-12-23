import logging
import re
import sqlite3
from typing import List, Tuple

from .observations import self_fact_prefix

logger = logging.getLogger(__name__)


class FactsMixin:
    def record_auto_fact(
        self,
        entity_type: str,
        entity_id: int,
        fact_key: str,
        fact_text: str,
        confidence: float = 1.0,
    ):
        """Сохраняет или обновляет авто-подмеченный факт о пользователе или чате."""
        try:
            with self.connection as conn:
                conn.execute(
                    """
                    INSERT INTO auto_observed_facts (entity_type, entity_id, fact_key, fact_text, mention_count, last_seen, confidence)
                    VALUES (?, ?, ?, ?, 1, CURRENT_TIMESTAMP, ?)
                    ON CONFLICT(entity_type, entity_id, fact_key) DO UPDATE SET
                        mention_count = auto_observed_facts.mention_count + 1,
                        fact_text = excluded.fact_text,
                        last_seen = CURRENT_TIMESTAMP,
                        confidence = MAX(auto_observed_facts.confidence, excluded.confidence);
                """,
                    (entity_type, entity_id, fact_key, fact_text, confidence),
                )
        except Exception as e:
            logger.error(
                f"Ошибка сохранения auto_fact ({entity_type}:{entity_id}): {e}"
            )

    def get_auto_facts(
        self, entity_type: str, entity_id: int, limit: int = 6, *, key_prefix: str = ""
    ) -> List[sqlite3.Row]:
        """Возвращает список авто-подмеченных фактов для пользователя или чата."""
        try:
            with self.connection as conn:
                cur = conn.execute(
                    """
                    SELECT id, fact_key, fact_text, mention_count, last_seen
                    FROM auto_observed_facts
                    WHERE entity_type = ? AND entity_id = ?
                        AND substr(fact_key, 1, length(?)) = ?
                    ORDER BY mention_count DESC, last_seen DESC, id DESC
                    LIMIT ?;
                """,
                    (entity_type, entity_id, key_prefix, key_prefix, limit),
                )
                return cur.fetchall()
        except sqlite3.Error:
            logger.exception("Ошибка получения auto_facts")
            raise
        except Exception as e:
            logger.error(f"Ошибка получения auto_facts: {e}")
            return []

    def record_self_facts(
        self, chat_id: int, user_id: int, facts: tuple[tuple[str, str], ...]
    ):
        prefix = self_fact_prefix(chat_id)
        for key, value in facts:
            self.record_auto_fact("user", user_id, prefix + key, value)

    def get_self_facts(self, chat_id: int, user_id: int, limit: int = 6):
        return self.get_auto_facts(
            "user", user_id, limit, key_prefix=self_fact_prefix(chat_id)
        )

    def delete_auto_facts(
        self, fact_ids: List[int], *, chat_id: int | None = None
    ) -> List[Tuple[int, str]]:
        """
        Удаляет авто-факты по списку ID из auto_observed_facts.
        Возвращает список кортежей (fact_id, fact_text).
        """
        if not fact_ids:
            return []
        try:
            with self.connection as conn:
                placeholders = ",".join("?" for _ in fact_ids)
                if chat_id is not None:
                    prefix = self_fact_prefix(chat_id)
                    scope = (
                        " AND ((entity_type = 'chat' AND entity_id = ?)"
                        " OR (entity_type = 'user'"
                        " AND substr(fact_key, 1, length(?)) = ?))"
                    )
                    params = (*fact_ids, chat_id, prefix, prefix)
                else:
                    scope = ""
                    params = tuple(fact_ids)
                rows = conn.execute(
                    f"DELETE FROM auto_observed_facts WHERE id IN ({placeholders}){scope} RETURNING id, fact_text",
                    params,
                ).fetchall()
                return sorted((row[0], row[1]) for row in rows)
        except sqlite3.Error:
            logger.exception("Ошибка удаления авто-фактов %s", fact_ids)
            raise
        except Exception as e:
            logger.error(f"Ошибка удаления авто-фактов {fact_ids}: {e}")
        return []

    def record_chat_phrase(self, chat_id: int, phrase: str) -> int:
        """Инкрементирует частоту употребления фразы в чате."""
        try:
            norm_phrase = phrase.lower().strip()
            with self.connection as conn:
                cur = conn.execute(
                    """
                    INSERT INTO chat_phrase_frequency (chat_id, phrase, frequency, last_seen)
                    VALUES (?, ?, 1, CURRENT_TIMESTAMP)
                    ON CONFLICT(chat_id, phrase) DO UPDATE SET
                        frequency = chat_phrase_frequency.frequency + 1,
                        last_seen = CURRENT_TIMESTAMP
                    RETURNING frequency;
                """,
                    (chat_id, norm_phrase),
                )
                row = cur.fetchone()
                return row[0] if row else 1
        except Exception as e:
            logger.error(f"Ошибка record_chat_phrase: {e}")
            return 1

    def get_top_chat_phrases(self, chat_id: int, limit: int = 4) -> List[sqlite3.Row]:
        """Возвращает самые частые фразы/темы конфы (с частотой >= 3)."""
        try:
            with self.connection as conn:
                cur = conn.execute(
                    """
                    SELECT phrase, frequency, last_seen
                    FROM chat_phrase_frequency
                    WHERE chat_id = ? AND frequency >= 3
                    ORDER BY frequency DESC, last_seen DESC, phrase ASC
                    LIMIT ?;
                """,
                    (chat_id, limit),
                )
                return cur.fetchall()
        except sqlite3.Error:
            logger.exception("Ошибка get_top_chat_phrases")
            raise
        except Exception as e:
            logger.error(f"Ошибка get_top_chat_phrases: {e}")
            return []

    def analyze_chat_phrases(self, chat_id: int, text: str):
        """Отслеживает повторяющиеся темы конфы отдельно от фактов об участниках."""
        if not text or len(text.strip()) < 3:
            return

        text_clean = text.strip()
        t_lower = text_clean.lower()

        # Игнорируем команды бота и служебные теги
        if text_clean.startswith("/") or "[" in text_clean or "]" in text_clean:
            return

        words = [w for w in re.findall(r"[a-zа-яё0-9\-]+", t_lower) if len(w) >= 2]
        stop_words = {
            "это",
            "что",
            "как",
            "так",
            "все",
            "всё",
            "там",
            "тут",
            "для",
            "или",
            "если",
            "просто",
            "потом",
            "меня",
            "тебя",
            "тоже",
            "было",
            "будет",
            "когда",
            "надо",
            "только",
            "может",
            "даже",
            "свой",
            "свои",
            "себе",
            "саня",
            "санек",
            "сань",
            "пониеб",
            "пониёб",
            "спермер",
            "бот",
            "bot",
            "ponyeb",
            "ponyeb228",
            "давай",
            "расскажи",
            "почему",
            "зачем",
            "сколько",
            "че",
            "чё",
            "кто",
            "где",
            "куда",
            "откуда",
            "есть",
            "нет",
            "стал",
            "были",
            "im",
            "start",
            "end",
            "assistant",
            "system",
            "user",
            "orexus",
            "fstikbot",
            "стикер",
            "набор",
            "pack",
            "sticker",
            "на",
            "по",
            "из",
            "за",
            "под",
            "над",
            "шах",
            "мат",
            "ход",
            "e4",
            "e5",
            "d4",
            "d5",
            "nf3",
            "nc6",
            "nxe4",
            "qxf6",
            "cde8",
        }
        filtered_words = [w for w in words if w not in stop_words and not w.isdigit()]

        for n in (2, 3):
            for i in range(len(filtered_words) - n + 1):
                phrase = " ".join(filtered_words[i : i + n])
                if 8 <= len(phrase) <= 35:
                    freq = self.record_chat_phrase(chat_id, phrase)
                    if freq >= 5:
                        fact_key = f"freq_topic:{phrase}"
                        fact_desc = (
                            f"В чате часто обсуждают «{phrase}» (упомянуто {freq} раз)"
                        )
                        self.record_auto_fact("chat", chat_id, fact_key, fact_desc)
