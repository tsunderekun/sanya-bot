from __future__ import annotations

import sqlite3


class ChessMixin:
    def get_chess_game(self, chat_id: int) -> sqlite3.Row | None:
        return self.connection.execute(
            "SELECT * FROM chess_games WHERE chat_id = ?", (chat_id,)
        ).fetchone()

    def save_chess_game(
        self,
        chat_id: int,
        opponent_id: int,
        bot_color: str,
        fen: str,
        moves: str,
    ) -> None:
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

    def delete_chess_game(self, chat_id: int) -> None:
        with self.connection as conn:
            conn.execute("DELETE FROM chess_games WHERE chat_id = ?", (chat_id,))
