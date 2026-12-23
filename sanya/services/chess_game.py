"""Deterministic chess games against the bot via python-chess and Stockfish."""

from __future__ import annotations

import asyncio
import logging
import re
import shutil
from pathlib import Path

from ..config import STOCKFISH_MOVETIME, STOCKFISH_PATH, STOCKFISH_SKILL
from ..database import Database
from ..repository import Repository

try:
    import chess
    import chess.engine
except ImportError:  # pragma: no cover - dependency is in requirements.txt
    chess = None

log = logging.getLogger(__name__)

_CHESS_WORD = re.compile(
    r"(?i)(?:шахмат\w*|\bchess\b|нотаци\w*\s+парти\w*|парти\w*\s+в\s+шах\w*)"
)
_START_CUE = re.compile(
    r"(?i)(?:сыгра\w*\s+в\s+шах|давай\w*\s+в\s+шах|ходи\s+за\s+(?:бел\w*|ч[её]рн\w*)|"
    r"играй\s+за\s+(?:бел\w*|ч[её]рн\w*)|сыграй\s+за\s+(?:бел\w*|ч[её]рн\w*)|"
    r"новая\s+парти\w*\s+в\s+шах|начн[её]м\s+(?:заново|новую))"
)
_WHITE_CUE = re.compile(r"(?i)\bза\s+бел")
_BLACK_CUE = re.compile(r"(?i)\bза\s+ч[её]рн|\bза\s+черн")
_RESET = re.compile(
    r"(?i)\b(?:новая\s+парти\w*|начн[её]м\s+(?:заново|новую)|начинай\s+заново|"
    r"сброс\s+парти\w*)\b"
)
_RESIGN = re.compile(r"(?i)\b(?:сдаюсь|сдался|сдаю\s+парти\w*|признаю\s+поражение)\b")
_MOVE_NUMBER = re.compile(r"\d+\s*\.")
_UCI_TOKEN = r"[a-h][1-8][a-h][1-8][qrbn]?"
_PIECE = r"(?:Кр|[KQRBNКкФфЛлСс])"
_SAN_TOKEN = (
    rf"(?:O-O-O|O-O|{_PIECE}[a-h]?[1-8]?x?[a-h][1-8](?:=[QRBN])?[+#]?|"
    r"[a-h](?:x[a-h])?[1-8](?:=[QRBN])?[+#]?)"
)
_MOVE_TOKEN = re.compile(
    rf"(?<![A-Za-z0-9])(?:{_UCI_TOKEN}|{_SAN_TOKEN})(?![A-Za-z0-9])"
)


def _normalize_text(text: str) -> str:
    return (
        text.replace("0-0-0", "O-O-O")
        .replace("0-0", "O-O")
        .replace("–", "-")
        .replace("—", "-")
    )


def extract_move_tokens(text: str) -> list[str]:
    normalized = _normalize_text(text)
    numbered = _MOVE_NUMBER.search(normalized)
    if numbered:
        # Full notation wins over a prose restatement earlier in the message.
        normalized = normalized[numbered.start() :]
    return _MOVE_TOKEN.findall(normalized)


def _token_variants(token: str) -> list[str]:
    base = token.rstrip("+#")
    variants = [token]
    if base != token:
        variants.append(base)
    if base[:2].lower() == "кр":
        variants.append("K" + base[2:])
    elif base[:1] in ("К", "к"):
        variants.append("N" + base[1:])
    elif base[:1] in ("Ф", "ф"):
        variants.append("Q" + base[1:])
    elif base[:1] in ("Л", "л"):
        variants.append("R" + base[1:])
    elif base[:1] in ("С", "с"):
        variants.append("B" + base[1:])
    # Russian chess players often write K for the knight (конь) in Latin.
    if base[:1] in ("K", "k"):
        variants.append("N" + base[1:])
    return list(dict.fromkeys(variants))


def _apply_token(board: "chess.Board", token: str) -> "chess.Move | None":
    for candidate in _token_variants(token):
        try:
            move = board.parse_san(candidate)
            if move in board.legal_moves:
                return move
        except Exception:
            pass
        try:
            move = board.parse_uci(candidate.lower())
            if move in board.legal_moves:
                return move
        except Exception:
            pass
    return None


def _replay_tokens(
    tokens: list[str],
) -> tuple["chess.Board", list[str]] | None:
    board = chess.Board()
    sans: list[str] = []
    for token in tokens:
        move = _apply_token(board, token)
        if move is None:
            return None
        sans.append(board.san(move))
        board.push(move)
    return board, sans


def _color_cue(text: str) -> str | None:
    if _WHITE_CUE.search(text):
        return "white"
    if _BLACK_CUE.search(text):
        return "black"
    return None


def _is_prefix(stored: list[str], replayed: list[str]) -> bool:
    return len(replayed) >= len(stored) and replayed[: len(stored)] == stored


def _find_engine_path() -> str | None:
    candidates = [
        STOCKFISH_PATH,
        str(Path(__file__).resolve().parents[2] / "bin" / "stockfish"),
        shutil.which("stockfish") or "",
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def _engine_move_sync(board: "chess.Board") -> "chess.Move | None":
    path = _find_engine_path()
    if not path:
        log.warning("Stockfish не найден; играю запасным ходом")
        return None
    engine = None
    try:
        engine = chess.engine.SimpleEngine.popen_uci(path)
        try:
            engine.configure({"Skill Level": STOCKFISH_SKILL})
        except Exception:
            pass
        result = engine.play(
            board.copy(), chess.engine.Limit(time=STOCKFISH_MOVETIME)
        )
        return result.move
    except Exception:
        log.exception("Stockfish не смог подобрать ход")
        return None
    finally:
        if engine is not None:
            try:
                engine.quit()
            except Exception:
                pass


def _fallback_move(board: "chess.Board") -> "chess.Move | None":
    legal = list(board.legal_moves)
    if not legal:
        return None
    for move in legal:
        board.push(move)
        mate = board.is_checkmate()
        board.pop()
        if mate:
            return move

    def score(move: "chess.Move") -> int:
        piece = board.piece_at(move.to_square)
        return piece.piece_type if piece else 0

    return max(legal, key=score)


async def _bot_move(board: "chess.Board") -> "chess.Move | None":
    try:
        move = await asyncio.wait_for(
            asyncio.to_thread(_engine_move_sync, board.copy()),
            timeout=max(5.0, STOCKFISH_MOVETIME + 3.0),
        )
    except (asyncio.TimeoutError, TimeoutError):
        log.warning("Stockfish не уложился в таймаут; играю запасным ходом")
        move = None
    except Exception:
        log.exception("Stockfish упал; играю запасным ходом")
        move = None
    if move is None or move not in board.legal_moves:
        move = _fallback_move(board)
    return move


def _push(board: "chess.Board", move: "chess.Move") -> str:
    san = board.san(move)
    board.push(move)
    return san


def _game_over_reply(board: "chess.Board", san: str, *, bot_won: bool) -> str | None:
    if board.is_checkmate():
        return "Мат, {}. Партия моя".format(san) if bot_won else "Мат. Ты выиграл, поздравляю"
    if board.is_stalemate():
        return "Пат, {}. Ничья".format(san)
    if board.is_insufficient_material():
        return "Ничья, {} — ни у кого нет материала".format(san)
    if board.is_seventyfive_moves() or board.is_fivefold_repetition():
        return "Ничья, {}".format(san)
    if board.can_claim_fifty_moves() or board.can_claim_threefold_repetition():
        return "Ничья, {} — правило 50 ходов или повторение".format(san)
    if board.is_game_over():
        return "Игра окончена"
    return None


def _bot_move_reply(board: "chess.Board", move: "chess.Move") -> tuple[str, str]:
    """Push the bot move and return (reply, updated-san)."""
    san = _push(board, move)
    over = _game_over_reply(board, san, bot_won=True)
    if over:
        return over, san
    line = "Хожу {}".format(san)
    if board.is_check():
        line += " — шах"
    return line + "\nТвой ход", san


def _opponent_moves(
    board: "chess.Board", tokens: list[str]
) -> list["chess.Move"]:
    moves: list["chess.Move"] = []
    for token in tokens:
        move = _apply_token(board, token)
        if move is not None and move not in moves:
            moves.append(move)
    return moves


async def handle_chess_message(
    db: Database, chat_id: int, user_id: int, text: str
) -> str | None:
    """Handle a chess move/start message; return reply text or None to pass through."""
    if chess is None or not text.strip():
        return None
    game = await db.run(Repository.get_chess_game, chat_id)
    if game is not None:
        if _RESET.search(text):
            if game["opponent_id"] != user_id:
                return "Это партия не с тобой, не лезь"
            await db.run(Repository.delete_chess_game, chat_id)
            started = await _start_game(db, chat_id, user_id, text)
            return started or "Партия сброшена. Скажи, за кого играем"
        return await _handle_active(db, chat_id, user_id, text, game)
    return await _start_game(db, chat_id, user_id, text)


async def _start_game(
    db: Database, chat_id: int, user_id: int, text: str
) -> str | None:
    tokens = extract_move_tokens(text)
    if not tokens and not _START_CUE.search(text):
        return None
    board = chess.Board()
    sans: list[str] = []
    if tokens:
        replay = _replay_tokens(tokens)
        if replay is None or not replay[1]:
            return None
        board, sans = replay
    cue = _color_cue(text)
    if cue is not None:
        bot_color = cue
    elif sans:
        bot_color = "white" if board.turn == chess.WHITE else "black"
    else:
        bot_color = "black"
    bot_turn = bot_color == ("white" if board.turn == chess.WHITE else "black")
    if bot_turn:
        move = await _bot_move(board)
        if move is not None:
            reply, san = _bot_move_reply(board, move)
            sans.append(san)
            if board.is_game_over():
                return reply
            await _save_game(db, chat_id, user_id, bot_color, board, sans)
            return reply
    moves_text = " ".join(sans)
    if not moves_text:
        side = "белыми" if bot_color == "white" else "чёрными"
        reply = "Давай, я {}\nТвой ход".format(side)
    else:
        reply = "Твой ход"
    await _save_game(db, chat_id, user_id, bot_color, board, sans)
    return reply


async def _handle_active(
    db: Database,
    chat_id: int,
    user_id: int,
    text: str,
    game,
) -> str | None:
    tokens = extract_move_tokens(text)
    chessish = bool(tokens or _CHESS_WORD.search(text) or _START_CUE.search(text))
    if game["opponent_id"] != user_id:
        if chessish:
            return "Это партия не с тобой, не лезь"
        return None
    if _RESIGN.search(text) and not tokens:
        await db.run(Repository.delete_chess_game, chat_id)
        return "Ок, сдался так сдался\nСкажи, если заново хочешь"
    if not chessish:
        return None
    try:
        board = chess.Board(game["fen"])
    except Exception:
        await db.run(Repository.delete_chess_game, chat_id)
        log.warning("Битый FEN в chess_games chat_id=%s; партия сброшена", chat_id)
        return "Партия в базе побилась, сбросил. Начни заново"
    sans = game["moves"].split()
    bot_color = game["bot_color"]
    opponent_turn = board.turn == (
        chess.BLACK if bot_color == "white" else chess.WHITE
    )
    moved = False
    bot_turn_color = chess.WHITE if bot_color == "white" else chess.BLACK
    if tokens:
        replay = _replay_tokens(tokens)
        if (
            replay is not None
            and _is_prefix(sans, replay[1])
            and len(replay[1]) > len(sans)
        ):
            if replay[0].turn != bot_turn_color:
                return "Не ходи за меня, сейчас не твой ход"
            board, sans = replay
            moved = True
        elif opponent_turn:
            moves = _opponent_moves(board, tokens)
            if len(moves) == 1:
                sans.append(_push(board, moves[0]))
                moved = True
            elif len(moves) > 1:
                return "Один ход давай, не понял"
            else:
                return "Так не ходит, проверь ход"
    if opponent_turn and not moved and tokens:
        return "Так не ходит, проверь ход"
    # If opponent's move ended the game, report it before the bot tries to move.
    over = _game_over_reply(board, sans[-1] if sans else "", bot_won=False)
    if over:
        await db.run(Repository.delete_chess_game, chat_id)
        return over
    if board.turn == bot_turn_color:
        move = await _bot_move(board)
        if move is None:
            return "Что-то движок затупил, попробуй ещё раз"
        reply, san = _bot_move_reply(board, move)
        sans.append(san)
        if board.is_game_over():
            await db.run(Repository.delete_chess_game, chat_id)
            return reply
        await _save_game(db, chat_id, user_id, bot_color, board, sans)
        return reply
    if not moved:
        return "Твой ход, я жду"
    await _save_game(db, chat_id, user_id, bot_color, board, sans)
    return "Твой ход"


async def _save_game(
    db: Database,
    chat_id: int,
    user_id: int,
    bot_color: str,
    board: "chess.Board",
    sans: list[str],
) -> None:
    await db.run(
        Repository.save_chess_game,
        chat_id,
        user_id,
        bot_color,
        board.fen(),
        " ".join(sans),
    )
