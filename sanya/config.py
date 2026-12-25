import logging
import os
import re
from pathlib import Path
from typing import Set

from dotenv import load_dotenv

load_dotenv()

log = logging.getLogger(__name__)


def _safe_convert(raw, default, cast):
    if raw is None or not str(raw).strip():
        return cast(default)
    try:
        return cast(str(raw).strip())
    except (TypeError, ValueError):
        log.warning("Invalid env value %r; using %s", raw, default)
        return cast(default)


def _int_env(name: str, default: int) -> int:
    return _safe_convert(os.getenv(name), default, int)


def _float_env(name: str, default: float) -> float:
    return _safe_convert(os.getenv(name), default, float)


def _bool_env(name: str, default: str = "0") -> bool:
    return os.getenv(name, default).strip().lower() in ("1", "true", "yes")


def _path_env(name: str, default: str) -> Path:
    return Path((os.getenv(name) or "").strip() or default)


def _id_set(name: str, default: str) -> Set[int]:
    result: Set[int] = set()
    raw_env = os.getenv(name)
    if raw_env is None:
        raw_env = default
    for raw in raw_env.split(","):
        item = raw.strip()
        if item.isascii() and item.isdecimal() and 0 < int(item) < 2**63:
            result.add(int(item))
    return result


SLOIPER_DIR = _path_env(
    "SLOIPER_DIR", str(Path(__file__).resolve().parents[1] / "data" / "sloiper")
)
SLOIPER_CHANCE = max(0.0, min(1.0, _float_env("SLOIPER_CHANCE", 0.2)))
CHAT_STICKER_CHANCE = max(0.0, min(1.0, _float_env("CHAT_STICKER_CHANCE", 0.2)))
# Структурированный вывод чата (JSON: text/sticker/reaction/end) через Ollama format.
TYPED_OUTPUT = _bool_env("TYPED_OUTPUT", "0")
TYPED_OUTPUT_PATH = _path_env(
    "TYPED_OUTPUT_PATH",
    str(Path.home() / ".local" / "state" / "sanya-bot" / "typed_output"),
)


def typed_output_enabled() -> bool:
    """Runtime switch: file override, otherwise the TYPED_OUTPUT default."""
    try:
        value = TYPED_OUTPUT_PATH.read_text(encoding="utf-8").strip().lower()
    except (OSError, UnicodeError):
        return TYPED_OUTPUT
    if value in ("1", "true", "on", "вкл", "да"):
        return True
    if value in ("0", "false", "off", "выкл", "нет"):
        return False
    return TYPED_OUTPUT


def set_typed_output(enabled: bool) -> bool:
    tmp = TYPED_OUTPUT_PATH.with_name(TYPED_OUTPUT_PATH.name + ".tmp")
    try:
        TYPED_OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp.write_text("1" if enabled else "0", encoding="utf-8")
        os.replace(tmp, TYPED_OUTPUT_PATH)
        return True
    except OSError:
        try:
            tmp.unlink(missing_ok=True)
        except OSError:
            pass
        return False
MEME_DONOR_CHANNEL_IDS = {
    int(raw.strip())
    for raw in os.getenv("MEME_DONOR_CHANNEL_IDS", "").split(",")
    if re.fullmatch(r"-?[0-9]{1,19}", raw.strip())
}
TESSERACT_CMD = os.getenv("TESSERACT_CMD", "tesseract").strip() or "tesseract"
OCR_ENABLED = _bool_env("OCR_ENABLED", "true")
PIPER_MODEL_PATH = (os.getenv("PIPER_MODEL_PATH") or "").strip()

BOT_TOKEN = (os.getenv("TELEGRAM_BOT_TOKEN") or "").strip()

# MTProto member worker (Telethon). The HTTP Bot API cannot list group members,
# so a separate worker builds a cached roster for /all.
TELEGRAM_API_ID = _safe_convert(os.getenv("TELEGRAM_API_ID") or os.getenv("API_ID") or "0", 0, int)
TELEGRAM_API_HASH = (
    os.getenv("TELEGRAM_API_HASH") or os.getenv("API_HASH") or ""
).strip()
MEMBER_SYNC_INTERVAL = max(60, _int_env("MEMBER_SYNC_INTERVAL", 900))
MEMBER_SYNC_RETRY = max(30, _int_env("MEMBER_SYNC_RETRY", 300))
MEMBER_WORKER_POLL = max(5, _int_env("MEMBER_WORKER_POLL", 30))
MEMBER_SYNC_BATCH = max(1, _int_env("MEMBER_SYNC_BATCH", 3))
MEMBER_SESSION_PATH = _path_env(
    "MEMBER_SESSION_PATH",
    str(Path.home() / ".local" / "state" / "sanya-bot" / "member_worker"),
)
OPENAI_BASE_URL = (os.getenv("OPENAI_BASE_URL") or "").strip() or "http://localhost:11434"
MODEL_NAME = (os.getenv("MODEL_NAME") or "").strip() or "sanya:latest"
VISION_MODEL_NAME = (os.getenv("VISION_MODEL_NAME") or "").strip() or "moondream:latest"
VISION_FALLBACK_MODEL = (
    (os.getenv("VISION_FALLBACK_MODEL") or "").strip() or "moondream:latest"
)


def _keep_alive(raw: str) -> int | str:
    """Ollama accepts seconds as a number or a duration like ``30m``."""
    raw = raw.strip()
    try:
        return int(raw)
    except ValueError:
        return raw


OLLAMA_KEEP_ALIVE = _keep_alive(os.getenv("OLLAMA_KEEP_ALIVE") or "30m")
CHAT_THINK_BUDGET = max(0, _int_env("CHAT_THINK_BUDGET", 700))
MAX_HISTORY = max(1, min(250, _int_env("MAX_HISTORY_LENGTH", 100)))
# Пауза в часах, после которой начинается новый диалог. 0 отключает границу.
SESSION_IDLE_HOURS = max(0.0, _float_env("SESSION_IDLE_HOURS", 6.0))
MAX_CONTEXT_CHARS = max(1, min(14000, _int_env("MAX_CONTEXT_CHARS", 14000)))
SUMMARY_ROLE = (os.getenv("SUMMARY_ROLE") or "user").strip().lower()
if SUMMARY_ROLE not in ("user", "system"):
    SUMMARY_ROLE = "user"
# Сколько дней хранить отметки об обработанных Telegram-сообщениях.
PROCESSED_MESSAGES_TTL_DAYS = max(1, _int_env("PROCESSED_MESSAGES_TTL_DAYS", 7))
# Retention истории: сколько последних сообщений на чат хранить в messages.
HISTORY_KEEP_LAST = max(1, _int_env("HISTORY_KEEP_LAST", 5000))
# Опционально: удалять сообщения старше N дней сверх лимита (0 — выключено).
HISTORY_RETENTION_DAYS = max(0, _int_env("HISTORY_RETENTION_DAYS", 0))
MAX_QUEUE_SIZE = max(1, _int_env("MAX_QUEUE_SIZE", 20))
USER_COOLDOWN_SECONDS = max(0.0, _float_env("USER_COOLDOWN_SECONDS", 5.0))
MAX_PROACTIVE_PER_HOUR = max(0, _int_env("MAX_PROACTIVE_PER_HOUR", 0))
NUM_PREDICT_CHAT = max(0, _int_env("NUM_PREDICT_CHAT", 1024))
ENABLE_THINKING = _bool_env("ENABLE_THINKING", "true")
# Эксперимент: блок стилевого профиля конфы в CHAT-промпте (по умолчанию выкл).
STYLE_PROFILE_ENABLED = _bool_env("STYLE_PROFILE", "0")
# Шахматы: путь к UCI-движку (Stockfish) и его сила/время на ход.
STOCKFISH_PATH = (os.getenv("STOCKFISH_PATH") or "").strip()
STOCKFISH_SKILL = max(0, min(20, _int_env("STOCKFISH_SKILL", 8)))
STOCKFISH_MOVETIME = max(0.05, min(10.0, _float_env("STOCKFISH_MOVETIME", 0.7)))
# Политика thinking: always (текущее поведение) | auto (только DETAIL/CODE) | never.
THINKING_POLICY = (os.getenv("THINKING_POLICY") or "always").strip().lower()
NUM_PREDICT_THINK = max(0, _int_env("NUM_PREDICT_THINK", 1500))
TELEGRAM_PROXY = (os.getenv("TELEGRAM_PROXY") or "").strip()
SEARCH_PROXY = (os.getenv("SEARCH_PROXY") or TELEGRAM_PROXY).strip()
RULE34_USER_ID = (os.getenv("RULE34_USER_ID") or "").strip()
RULE34_API_KEY = (os.getenv("RULE34_API_KEY") or "").strip()
ENABLE_WEB_SEARCH = _bool_env("ENABLE_WEB_SEARCH", "true")

# Конфигурация поискового движка: 'searxng' или 'duckduckgo'
SEARCH_ENGINE = (os.getenv("SEARCH_ENGINE") or "searxng").strip().lower()
SEARXNG_URL = (os.getenv("SEARXNG_URL") or "").strip() or "http://localhost:8080"
DB_PATH = str(
    _path_env(
        "DB_PATH",
        os.path.join(str(Path(__file__).resolve().parents[1]), "sanya_memory.db"),
    )
)
ORIGINAL_SANYA_ID = _int_env("ORIGINAL_SANYA_ID", 368426071)
ADMIN_IDS: Set[int] = _id_set("ADMIN_IDS", f"302072457,{ORIGINAL_SANYA_ID}")
SAYBY_ALLOWED_IDS: Set[int] = _id_set("SAYBY_ALLOWED_IDS", "302072457")
MODEL_SWITCH_ALLOWED_IDS: Set[int] = _id_set(
    "MODEL_SWITCH_ALLOWED_IDS", "302072457"
)
MODEL_OVERRIDE_PATH = _path_env(
    "MODEL_OVERRIDE_PATH",
    str(Path.home() / ".local" / "state" / "sanya-bot" / "model_override"),
)

# Настройки реакции кита 🐳
WHALE_REACTION_CHANCE = max(0.0, min(1.0, _float_env("WHALE_REACTION_CHANCE", 0.08)))
# Шанс использования строго самых популярных стикеров Сани (по умолчанию 98.5%, на остальные — 1.5% ультраминимальный шанс)
TOP_STICKERS_CHANCE = max(0.0, min(1.0, _float_env("TOP_STICKERS_CHANCE", 0.985)))
