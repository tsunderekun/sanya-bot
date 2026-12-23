import sqlite3
from datetime import datetime, timezone
from enum import Enum


class AmbiguousUsername(ValueError):
    pass


def _parse_created_at(row: sqlite3.Row) -> datetime | None:
    try:
        parsed = datetime.fromisoformat(row["created_at"])
    except (TypeError, ValueError):
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
    return parsed


def _now_ms() -> str:
    """UTC timestamp with milliseconds, comparable inside SQLite."""
    return datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


class ImageQuota(Enum):
    RESERVED = "reserved"
    USER_LIMIT = "user_limit"
    GLOBAL_LIMIT = "global_limit"
