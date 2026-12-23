import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import chess

from sanya.database import Database
from sanya.repository import Repository
from sanya.services.chat import process_chat_message
from sanya.services.chess_game import (
    _bot_move_reply,
    _replay_tokens,
    extract_move_tokens,
    handle_chess_message,
)


class ChessGameTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.db = await self.enterAsyncContext(Database(Path(temp) / "chess.db"))

    def test_extract_moves_and_replay_accepts_russian_knight_k(self):
        tokens = extract_move_tokens(
            "Саня, тогда я похожу Kf6\n1. e4 e5\n2. Be2 Kf6\nТвой ход?"
        )
        self.assertEqual(tokens, ["e4", "e5", "Be2", "Kf6"])
        board, sans = _replay_tokens(tokens)
        self.assertEqual(sans, ["e4", "e5", "Be2", "Nf6"])
        self.assertEqual(board.turn, chess.WHITE)
        self.assertTrue(board.is_valid())

    async def test_start_game_defaults_to_black(self):
        reply = await handle_chess_message(
            self.db, -100, 42, "Саня, сыграем в шахматы?"
        )
        self.assertEqual(reply, "Давай, я чёрными\nТвой ход")
        game = await self.db.run(Repository.get_chess_game, -100)
        self.assertEqual(game["bot_color"], "black")
        self.assertEqual(game["moves"], "")
        self.assertEqual(game["fen"], chess.STARTING_FEN)

    async def test_bot_white_moves_and_opponent_reply(self):
        with patch(
            "sanya.services.chess_game._engine_move_sync",
            side_effect=[chess.Move.from_uci("e2e4"), chess.Move.from_uci("g1f3")],
        ):
            first = await handle_chess_message(self.db, -100, 42, "ходи за белых")
            game = await self.db.run(Repository.get_chess_game, -100)
            self.assertEqual(game["bot_color"], "white")
            self.assertEqual(game["moves"], "e4")
            second = await handle_chess_message(
                self.db, -100, 42, "Саня, тогда я похожу e5"
            )
            game = await self.db.run(Repository.get_chess_game, -100)
            self.assertEqual(game["moves"], "e4 e5 Nf3")
        self.assertIn("e4", first)
        self.assertIn("Nf3", second)

    async def test_full_notation_restores_position_and_bot_moves(self):
        with patch(
            "sanya.services.chess_game._engine_move_sync",
            return_value=chess.Move.from_uci("d2d4"),
        ):
            reply = await handle_chess_message(
                self.db,
                -100,
                42,
                "Саня, тогда я похожу Kf6\n1. e4 e5\n2. Be2 Kf6\nТвой ход?",
            )
        self.assertIn("d4", reply)
        game = await self.db.run(Repository.get_chess_game, -100)
        self.assertEqual(game["bot_color"], "white")
        self.assertEqual(game["moves"], "e4 e5 Be2 Nf6 d4")
        self.assertEqual(chess.Board(game["fen"]).turn, chess.BLACK)

    async def test_illegal_chess_move_replies_without_llm(self):
        with patch(
            "sanya.services.chess_game._engine_move_sync",
            return_value=chess.Move.from_uci("e2e4"),
        ):
            reply = await handle_chess_message(
                self.db, -100, 42, "ходи за белых"
            )
            self.assertIn("e4", reply)
            game = await self.db.run(Repository.get_chess_game, -100)
            self.assertEqual(game["moves"], "e4")
            illegal = await handle_chess_message(
                self.db, -100, 42, "Саня, тогда я похожу e4"
            )
        self.assertIsNotNone(illegal)
        self.assertIn("не ходит", illegal)

    async def test_opponent_checkmate_ends_game(self):
        board = chess.Board()
        for token in ("f3", "e5", "g4"):
            move = board.parse_san(token)
            board.push(move)
        self.assertEqual(board.turn, chess.BLACK)
        await self.db.run(
            Repository.save_chess_game,
            -100,
            42,
            "white",
            board.fen(),
            "f3 e5 g4",
        )
        reply = await handle_chess_message(
            self.db, -100, 42, "Саня, тогда я похожу Qh4#"
        )
        self.assertIn("Ты выиграл", reply)
        self.assertIsNone(await self.db.run(Repository.get_chess_game, -100))

    async def test_bot_checkmate_reply_and_game_cleanup(self):
        board = chess.Board("7k/5Q2/6K1/8/8/8/8/8 w - - 0 1")
        move = board.parse_san("Qf8#")
        reply, san = _bot_move_reply(board, move)
        self.assertEqual(san, "Qf8#")
        self.assertIn("Мат", reply)

    async def test_resign_and_clear_delete_game(self):
        await handle_chess_message(self.db, -100, 42, "Саня, сыграем в шахматы?")
        reply = await handle_chess_message(self.db, -100, 42, "сдаюсь")
        self.assertIn("сдался", reply)
        self.assertIsNone(await self.db.run(Repository.get_chess_game, -100))

        await handle_chess_message(self.db, -100, 42, "Саня, сыграем в шахматы?")
        await self.db.run(Repository.clear_history, -100)
        self.assertIsNone(await self.db.run(Repository.get_chess_game, -100))

        await handle_chess_message(self.db, -100, 42, "Саня, сыграем в шахматы?")
        await self.db.run(Repository.clear_user_data, 42)
        self.assertIsNone(await self.db.run(Repository.get_chess_game, -100))

    async def test_foreign_user_cannot_reset_game(self):
        await self.db.run(
            Repository.save_chess_game,
            -100,
            42,
            "white",
            chess.STARTING_FEN,
            "",
        )
        reply = await handle_chess_message(
            self.db, -100, 99, "новая партия"
        )
        self.assertIn("не с тобой", reply)
        game = await self.db.run(Repository.get_chess_game, -100)
        self.assertIsNotNone(game)

    async def test_broken_fen_is_reported_and_cleared(self):
        await self.db.run(
            Repository.save_chess_game,
            -100,
            42,
            "white",
            "not-a-fen",
            "",
        )
        reply = await handle_chess_message(
            self.db, -100, 42, "тогда я похожу e5"
        )
        self.assertIn("побилась", reply)
        self.assertIsNone(await self.db.run(Repository.get_chess_game, -100))

    async def test_ambiguous_opponent_moves_are_not_guessed(self):
        await self.db.run(
            Repository.save_chess_game,
            -100,
            42,
            "black",
            chess.STARTING_FEN,
            "",
        )
        reply = await handle_chess_message(
            self.db, -100, 42, "может Nf3 или Nc3"
        )
        self.assertIn("Один ход", reply)
        game = await self.db.run(Repository.get_chess_game, -100)
        self.assertEqual(game["moves"], "")

    async def test_engine_timeout_falls_back_to_legal_move(self):
        with patch(
            "sanya.services.chess_game._engine_move_sync",
            side_effect=TimeoutError,
        ):
            reply = await handle_chess_message(
                self.db, -100, 42, "ходи за белых"
            )
        self.assertIsNotNone(reply)
        game = await self.db.run(Repository.get_chess_game, -100)
        self.assertNotEqual(game["moves"], "")

    async def test_process_chat_message_intercepts_chess_before_llm(self):
        message = SimpleNamespace(
            chat=SimpleNamespace(id=100, type="private"),
            message_id=1,
            from_user=SimpleNamespace(id=42, username="kent"),
            text="ходи за белых",
            caption=None,
            photo=None,
            sticker=None,
            reply_to_message=None,
        )
        bot = SimpleNamespace(
            get_me=AsyncMock(return_value=SimpleNamespace(id=9, username="ponyeb228_bot"))
        )
        llm = SimpleNamespace(generate=AsyncMock())
        with (
            patch("sanya.services.chat.keep_typing", AsyncMock()),
            patch(
                "sanya.services.chat.send_burst_messages",
                AsyncMock(return_value=[2]),
            ) as send,
            patch(
                "sanya.services.chess_game._engine_move_sync",
                return_value=chess.Move.from_uci("e2e4"),
            ),
        ):
            await process_chat_message(message, bot, db=self.db, llm=llm)
        llm.generate.assert_not_awaited()
        self.assertIn("Хожу e4", send.await_args.args[3])
