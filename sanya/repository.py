import sqlite3

from .config import (
    MAX_CONTEXT_CHARS,
    MAX_HISTORY,
    SESSION_IDLE_HOURS,
    TOP_STICKERS_CHANCE,
)
from .lore import DEFAULT_STICKER_PACKS, INITIAL_KENTS_PROFILES
from .observations import SELF_FACT_PREFIX, self_fact_prefix
from .reply_style import DEFAULT_LEVEL, ChatReplySettings, ReplyStyle
from .repository_chess import ChessMixin
from .repository_common import AmbiguousUsername, ImageQuota
from .repository_draw import DrawMixin
from .repository_facts import FactsMixin
from .repository_history import HistoryMixin
from .repository_lore import LoreMixin
from .repository_media import MediaMixin
from .repository_members import MembersMixin
from .repository_queue import QueueMixin
from .repository_social import SocialMixin
from .repository_stickers import StickersMixin
from .repository_users import UsersMixin
from .trigger_phrases import (
    matches_trigger_phrase,
    normalize_phrase,
    valid_trigger_phrase,
)
from .vocabulary import BUILTIN_INDEX, valid_meaning, valid_word, word_key

__all__ = [
    "AmbiguousUsername",
    "BUILTIN_INDEX",
    "ChatReplySettings",
    "DEFAULT_LEVEL",
    "DEFAULT_STICKER_PACKS",
    "ImageQuota",
    "INITIAL_KENTS_PROFILES",
    "MAX_CONTEXT_CHARS",
    "MAX_HISTORY",
    "Repository",
    "ReplyStyle",
    "SELF_FACT_PREFIX",
    "SESSION_IDLE_HOURS",
    "TOP_STICKERS_CHANCE",
    "matches_trigger_phrase",
    "normalize_phrase",
    "self_fact_prefix",
    "valid_meaning",
    "valid_trigger_phrase",
    "valid_word",
    "word_key",
]


class Repository(
    HistoryMixin,
    QueueMixin,
    ChessMixin,
    LoreMixin,
    UsersMixin,
    MembersMixin,
    StickersMixin,
    MediaMixin,
    DrawMixin,
    SocialMixin,
    FactsMixin,
):
    """Управление постоянной памятью диалогов в SQLite с WAL-режимом и автосбросом при перегрузе."""

    def __init__(self, connection: sqlite3.Connection):
        connection.row_factory = sqlite3.Row
        self.connection = connection
