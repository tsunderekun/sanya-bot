from .reply_style import DEFAULT_LEVEL, ChatReplySettings, ReplyStyle
from .trigger_phrases import (
    matches_trigger_phrase,
    normalize_phrase,
    valid_trigger_phrase,
)
from .vocabulary import BUILTIN_INDEX, valid_meaning, valid_word, word_key


class SocialMixin:
    def list_chat_words(self, chat_id: int):
        return self.connection.execute(
            "SELECT word, meaning FROM chat_vocabulary WHERE chat_id = ? ORDER BY rowid DESC",
            (chat_id,),
        ).fetchall()

    def add_chat_word(self, chat_id: int, word: str, meaning: str) -> str:
        if not isinstance(word, str) or not isinstance(meaning, str):
            return "invalid"
        word, meaning = word_key(word), meaning.strip()
        if word in BUILTIN_INDEX:
            return "builtin"
        if not valid_word(word) or not valid_meaning(meaning):
            return "invalid"
        with self.connection as conn:
            inserted = conn.execute(
                "INSERT INTO chat_vocabulary (chat_id, word, meaning) VALUES (?, ?, ?) "
                "ON CONFLICT(chat_id, word) DO NOTHING",
                (chat_id, word, meaning),
            ).rowcount
        return "added" if inserted else "exists"

    def delete_chat_word(
        self, chat_id: int, word: str, *, expected_meaning: str | None = None
    ) -> str:
        word = word_key(word)
        if word in BUILTIN_INDEX:
            return "builtin"
        with self.connection as conn:
            deleted = conn.execute(
                "DELETE FROM chat_vocabulary WHERE chat_id = ? AND word = ? "
                "AND (? IS NULL OR meaning = ?)",
                (chat_id, word, expected_meaning, expected_meaning),
            ).rowcount
        return "deleted" if deleted else "missing"

    def get_chat_reply_settings(self, chat_id: int) -> ChatReplySettings:
        row = self.connection.execute(
            "SELECT coalesce(m.mode, 'normal'), coalesce(s.tone, ?), coalesce(s.lore, ?), "
            "k.level, coalesce(v.chance, 0) "
            "FROM (SELECT ? AS chat_id) AS c "
            "LEFT JOIN chat_reply_modes AS m USING (chat_id) "
            "LEFT JOIN chat_reply_styles AS s USING (chat_id) "
            "LEFT JOIN chat_sticker_levels AS k USING (chat_id) "
            "LEFT JOIN chat_voice_settings AS v USING (chat_id)",
            (DEFAULT_LEVEL, DEFAULT_LEVEL, chat_id),
        ).fetchone()
        return ChatReplySettings(row[0], ReplyStyle(row[1], row[2]), row[3], row[4])

    def set_chat_voice_chance(self, chat_id: int, chance: int) -> None:
        if type(chance) is not int or not 0 <= chance <= 100:
            raise ValueError("Invalid voice chance")
        with self.connection as conn:
            conn.execute(
                "INSERT INTO chat_voice_settings (chat_id, chance) VALUES (?, ?) "
                "ON CONFLICT(chat_id) DO UPDATE SET chance = excluded.chance",
                (chat_id, chance),
            )

    def get_chat_trigger_phrases(self, chat_id: int):
        return self.connection.execute(
            "SELECT rowid AS id, phrase_key, phrase, enabled FROM chat_trigger_phrases "
            "WHERE chat_id = ? ORDER BY created_at, phrase_key",
            (chat_id,),
        ).fetchall()

    def add_chat_trigger_phrase(self, chat_id: int, phrase: str, added_by: int) -> str:
        phrase = " ".join(phrase.split())
        if not valid_trigger_phrase(phrase):
            return "invalid"
        key = normalize_phrase(phrase)
        with self.connection as conn:
            count = conn.execute(
                "SELECT COUNT(*) FROM chat_trigger_phrases WHERE chat_id = ?",
                (chat_id,),
            ).fetchone()[0]
            if count >= 20:
                return "limit"
            inserted = conn.execute(
                "INSERT INTO chat_trigger_phrases "
                "(chat_id, phrase_key, phrase, enabled, added_by) VALUES (?, ?, ?, 1, ?) "
                "ON CONFLICT(chat_id, phrase_key) DO NOTHING",
                (chat_id, key, phrase, added_by),
            ).rowcount
        return "added" if inserted else "exists"

    def toggle_chat_trigger_phrase(self, chat_id: int, phrase_id: int) -> bool:
        with self.connection as conn:
            changed = conn.execute(
                "UPDATE chat_trigger_phrases SET enabled = 1 - enabled "
                "WHERE chat_id = ? AND rowid = ?",
                (chat_id, phrase_id),
            ).rowcount
        return bool(changed)

    def matches_chat_trigger_phrase(self, chat_id: int, text: str) -> bool:
        phrases = self.connection.execute(
            "SELECT phrase FROM chat_trigger_phrases WHERE chat_id = ? AND enabled = 1",
            (chat_id,),
        ).fetchall()
        return any(matches_trigger_phrase(text, row[0]) for row in phrases)

    def set_chat_sticker_level(self, chat_id: int, level: int | None) -> None:
        with self.connection as conn:
            if level is None:
                conn.execute(
                    "DELETE FROM chat_sticker_levels WHERE chat_id = ?", (chat_id,)
                )
            elif type(level) is int and level in range(4):
                conn.execute(
                    "INSERT INTO chat_sticker_levels VALUES (?, ?) "
                    "ON CONFLICT(chat_id) DO UPDATE SET level = excluded.level",
                    (chat_id, level),
                )
            else:
                raise ValueError("Invalid sticker level")

    def set_chat_reply_level(self, chat_id: int, axis: str, level: int) -> None:
        if (
            axis not in ("tone", "lore")
            or type(level) is not int
            or level not in range(4)
        ):
            raise ValueError("Invalid reply style setting")
        with self.connection as conn:
            conn.execute(
                f"INSERT INTO chat_reply_styles (chat_id, {axis}) VALUES (?, ?) "
                f"ON CONFLICT(chat_id) DO UPDATE SET {axis} = excluded.{axis}",
                (chat_id, level),
            )

    def get_chat_reply_mode(self, chat_id: int) -> str:
        row = self.connection.execute(
            "SELECT mode FROM chat_reply_modes WHERE chat_id = ?", (chat_id,)
        ).fetchone()
        return row[0] if row else "normal"

    def set_chat_reply_mode(self, chat_id: int, mode: str) -> None:
        if mode not in ("normal", "rofl", "safe"):
            raise ValueError("Invalid reply mode")
        with self.connection as conn:
            conn.execute(
                "INSERT INTO chat_reply_modes (chat_id, mode) VALUES (?, ?) "
                "ON CONFLICT(chat_id) DO UPDATE SET mode = excluded.mode",
                (chat_id, mode),
            )
