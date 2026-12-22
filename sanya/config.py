import os
from pathlib import Path
from typing import Set

from dotenv import load_dotenv

load_dotenv()

SLOIPER_DIR = Path(
    os.getenv(
        "SLOIPER_DIR", str(Path(__file__).resolve().parents[1] / "data" / "sloiper")
    )
)
SLOIPER_CHANCE = max(0.0, min(1.0, float(os.getenv("SLOIPER_CHANCE", "0.2"))))
CHAT_STICKER_CHANCE = max(0.0, min(1.0, float(os.getenv("CHAT_STICKER_CHANCE", "0.2"))))
# Структурированный вывод чата (JSON: text/sticker/reaction/end) через Ollama format.
TYPED_OUTPUT = os.getenv("TYPED_OUTPUT", "0").lower() in ("1", "true", "yes")
TYPED_OUTPUT_PATH = Path(
    os.getenv(
        "TYPED_OUTPUT_PATH",
        str(Path.home() / ".local" / "state" / "sanya-bot" / "typed_output"),
    )
)


def typed_output_enabled() -> bool:
    """Runtime switch: file override, otherwise the TYPED_OUTPUT default."""
    try:
        value = TYPED_OUTPUT_PATH.read_text(encoding="utf-8").strip().lower()
    except OSError:
        return TYPED_OUTPUT
    if value in ("1", "true", "on", "вкл", "да"):
        return True
    if value in ("0", "false", "off", "выкл", "нет"):
        return False
    return TYPED_OUTPUT


def set_typed_output(enabled: bool) -> bool:
    try:
        TYPED_OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
        TYPED_OUTPUT_PATH.write_text("1" if enabled else "0", encoding="utf-8")
        return True
    except OSError:
        return False
MEME_DONOR_CHANNEL_IDS = {
    int(item)
    for raw in os.getenv("MEME_DONOR_CHANNEL_IDS", "").split(",")
    if (item := raw.strip()).removeprefix("-").isdecimal()
}
TESSERACT_CMD = os.getenv("TESSERACT_CMD", "tesseract")
OCR_ENABLED = os.getenv("OCR_ENABLED", "true").lower() in ("1", "true", "yes")
PIPER_MODEL_PATH = os.getenv("PIPER_MODEL_PATH", "").strip()

BOT_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN", "")

# MTProto member worker (Telethon). The HTTP Bot API cannot list group members,
# so a separate worker builds a cached roster for /all.
TELEGRAM_API_ID = int(os.getenv("TELEGRAM_API_ID") or os.getenv("API_ID") or "0")
TELEGRAM_API_HASH = (
    os.getenv("TELEGRAM_API_HASH") or os.getenv("API_HASH") or ""
).strip()
MEMBER_SYNC_INTERVAL = max(60, int(os.getenv("MEMBER_SYNC_INTERVAL", "900")))
MEMBER_SYNC_RETRY = max(30, int(os.getenv("MEMBER_SYNC_RETRY", "300")))
MEMBER_WORKER_POLL = max(5, int(os.getenv("MEMBER_WORKER_POLL", "30")))
MEMBER_SYNC_BATCH = max(1, int(os.getenv("MEMBER_SYNC_BATCH", "3")))
MEMBER_SESSION_PATH = Path(
    os.getenv(
        "MEMBER_SESSION_PATH",
        str(Path.home() / ".local" / "state" / "sanya-bot" / "member_worker"),
    )
)
OPENAI_BASE_URL = os.getenv("OPENAI_BASE_URL", "http://localhost:11434")
MODEL_NAME = os.getenv("MODEL_NAME", "sanya:latest")
VISION_MODEL_NAME = os.getenv("VISION_MODEL_NAME", "moondream:latest")
VISION_FALLBACK_MODEL = os.getenv("VISION_FALLBACK_MODEL", "moondream:latest")


def _keep_alive(raw: str) -> int | str:
    """Ollama accepts seconds as a number or a duration like ``30m``."""
    raw = raw.strip()
    try:
        return int(raw)
    except ValueError:
        return raw


OLLAMA_KEEP_ALIVE = _keep_alive(os.getenv("OLLAMA_KEEP_ALIVE", "30m"))
CHAT_THINK_BUDGET = int(os.getenv("CHAT_THINK_BUDGET", "700"))
MAX_HISTORY = max(1, min(250, int(os.getenv("MAX_HISTORY_LENGTH", "100"))))
# Пауза в часах, после которой начинается новый диалог. 0 отключает границу.
SESSION_IDLE_HOURS = float(os.getenv("SESSION_IDLE_HOURS", "6"))
MAX_CONTEXT_CHARS = max(1, min(14000, int(os.getenv("MAX_CONTEXT_CHARS", "14000"))))
# Сколько дней хранить отметки об обработанных Telegram-сообщениях.
PROCESSED_MESSAGES_TTL_DAYS = int(os.getenv("PROCESSED_MESSAGES_TTL_DAYS", "7"))
# Retention истории: сколько последних сообщений на чат хранить в messages.
HISTORY_KEEP_LAST = max(1, int(os.getenv("HISTORY_KEEP_LAST", "5000")))
# Опционально: удалять сообщения старше N дней сверх лимита (0 — выключено).
HISTORY_RETENTION_DAYS = max(0, int(os.getenv("HISTORY_RETENTION_DAYS", "0")))
MAX_QUEUE_SIZE = int(os.getenv("MAX_QUEUE_SIZE", "20"))
USER_COOLDOWN_SECONDS = float(os.getenv("USER_COOLDOWN_SECONDS", "5.0"))
MAX_PROACTIVE_PER_HOUR = int(os.getenv("MAX_PROACTIVE_PER_HOUR", "0"))
NUM_PREDICT_CHAT = int(os.getenv("NUM_PREDICT_CHAT", "400"))
ENABLE_THINKING = os.getenv("ENABLE_THINKING", "true").lower() in ("1", "true", "yes")
# Эксперимент: блок стилевого профиля конфы в CHAT-промпте (по умолчанию выкл).
STYLE_PROFILE_ENABLED = os.getenv("STYLE_PROFILE", "0").lower() in ("1", "true", "yes")
# Шахматы: путь к UCI-движку (Stockfish) и его сила/время на ход.
STOCKFISH_PATH = os.getenv("STOCKFISH_PATH", "").strip()
STOCKFISH_SKILL = max(0, min(20, int(os.getenv("STOCKFISH_SKILL", "8"))))
STOCKFISH_MOVETIME = max(0.05, min(10.0, float(os.getenv("STOCKFISH_MOVETIME", "0.7"))))
# Политика thinking: always (текущее поведение) | auto (только DETAIL/CODE) | never.
THINKING_POLICY = os.getenv("THINKING_POLICY", "always").lower()
NUM_PREDICT_THINK = int(os.getenv("NUM_PREDICT_THINK", "1500"))
TELEGRAM_PROXY = os.getenv("TELEGRAM_PROXY", "")
SEARCH_PROXY = os.getenv("SEARCH_PROXY", TELEGRAM_PROXY)
RULE34_USER_ID = os.getenv("RULE34_USER_ID", "").strip()
RULE34_API_KEY = os.getenv("RULE34_API_KEY", "").strip()
ENABLE_WEB_SEARCH = os.getenv("ENABLE_WEB_SEARCH", "true").lower() in (
    "1",
    "true",
    "yes",
)

# Конфигурация поискового движка: 'searxng' или 'duckduckgo'
SEARCH_ENGINE = os.getenv("SEARCH_ENGINE", "searxng").lower()
SEARXNG_URL = os.getenv("SEARXNG_URL", "http://localhost:8080")
DB_PATH = os.getenv(
    "DB_PATH", os.path.join(str(Path(__file__).resolve().parents[1]), "sanya_memory.db")
)
ORIGINAL_SANYA_ID = int(os.getenv("ORIGINAL_SANYA_ID", "368426071"))
ADMIN_IDS: Set[int] = {
    int(x.strip())
    for x in os.getenv("ADMIN_IDS", f"302072457,{ORIGINAL_SANYA_ID}").split(",")
    if x.strip().isdigit()
}
SAYBY_ALLOWED_IDS: Set[int] = {
    int(x.strip())
    for x in os.getenv("SAYBY_ALLOWED_IDS", "302072457").split(",")
    if x.strip().isdigit()
}
MODEL_SWITCH_ALLOWED_IDS: Set[int] = {
    int(x.strip())
    for x in os.getenv("MODEL_SWITCH_ALLOWED_IDS", "302072457").split(",")
    if x.strip().isdigit()
}
MODEL_OVERRIDE_PATH = Path(
    os.getenv(
        "MODEL_OVERRIDE_PATH",
        str(Path.home() / ".local" / "state" / "sanya-bot" / "model_override"),
    )
)

# Настройки реакции кита 🐳
WHALE_REACTION_CHANCE = float(os.getenv("WHALE_REACTION_CHANCE", "0.08"))
# Шанс использования строго самых популярных стикеров Сани (по умолчанию 98.5%, на остальные — 1.5% ультраминимальный шанс)
TOP_STICKERS_CHANCE = float(os.getenv("TOP_STICKERS_CHANCE", "0.985"))
