from __future__ import annotations

import logging
import sqlite3

logger = logging.getLogger(__name__)


class ChessMixin:
    def get_chess_game(self, chat_id: int) -> sqlite3.Row | None:
        try:
            return self.connection.execute(
                "SELECT * FROM chess_games WHERE chat_id = ?", (chat_id,)
            ).fetchone()
        except sqlite3.Error:
            logger.exception("Ошибка чтения партии чата %s", chat_id)
            raise
        except Exception as e:
            logger.error("Ошибка чтения партии чата %s: %s", chat_id, e)
            return None

    def save_chess_game(
        self,
        chat_id: int,
        opponent_id: int,
        bot_color: str,
        fen: str,
        moves: str,
    ) -> None:
        try:
            with self.connection as conn:
                conn.execute(
                    "INSERT INTO chess_games (chat_id, opponent_id, bot_color, fen, moves) "
                    "VALUES (?, ?, ?, ?, ?) "
                    "ON CONFLICT(chat_id) DO UPDATE SET "
                    "opponent_id = excluded.opponent_id, "
                    "bot_color = excluded.bot_color, "
                    "fen = excluded.fen, "
                    "moves = excluded.moves, "
                    "updated_at = CURRENT_TIMESTAMP",
                    (chat_id, opponent_id, bot_color, fen, moves),
                )
        except sqlite3.Error:
            logger.exception("Ошибка сохранения партии чата %s", chat_id)
            raise
        except Exception as e:
            logger.error("Ошибка сохранения партии чата %s: %s", chat_id, e)

    def delete_chess_game(self, chat_id: int) -> None:
        try:
            with self.connection as conn:
                conn.execute("DELETE FROM chess_games WHERE chat_id = ?", (chat_id,))
        except sqlite3.Error:
            logger.exception("Ошибка удаления партии чата %s", chat_id)
            raise
        except Exception as e:
            logger.error("Ошибка удаления партии чата %s: %s", chat_id, e)
