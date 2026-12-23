"""Separate MTProto worker that builds a cached group roster for /all.

The HTTP Bot API cannot list group members. Telethon uses MTProto, where
``channels.getParticipants`` is available to bots that are group admins.
This process keeps ``chat_members`` fresh so the bot can mention members
without extra per-user API calls.
"""

import asyncio
import logging
from urllib.parse import unquote, urlparse

from .config import (
    BOT_TOKEN,
    DB_PATH,
    MEMBER_SESSION_PATH,
    MEMBER_SYNC_BATCH,
    MEMBER_SYNC_INTERVAL,
    MEMBER_SYNC_RETRY,
    MEMBER_WORKER_POLL,
    TELEGRAM_API_HASH,
    TELEGRAM_API_ID,
    TELEGRAM_PROXY,
)
from .database import Database
from .repository import Repository

log = logging.getLogger("sanya.member_worker")


def _proxy() -> dict | None:
    raw = (TELEGRAM_PROXY or "").strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = "socks5://" + raw
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    if scheme in ("socks5", "socks5h"):
        proxy_type = "socks5"
    elif scheme in ("http", "https"):
        proxy_type = "http"
    else:
        log.warning("TELEGRAM_PROXY: unsupported scheme %r", scheme)
        return None
    if not parsed.hostname:
        log.warning("TELEGRAM_PROXY: host is missing")
        return None
    try:
        port = parsed.port
    except ValueError:
        log.warning("TELEGRAM_PROXY: invalid port")
        return None
    return {
        "proxy_type": proxy_type,
        "addr": parsed.hostname,
        "port": port or (1080 if proxy_type == "socks5" else 8080),
        "username": unquote(parsed.username) if parsed.username else None,
        "password": unquote(parsed.password) if parsed.password else None,
        "rdns": scheme == "socks5h",
    }


def _member_rows(users) -> list[tuple]:
    rows = []
    for user in users:
        if getattr(user, "bot", False) or getattr(user, "deleted", False):
            continue
        rows.append(
            (
                user.id,
                getattr(user, "first_name", "") or "",
                getattr(user, "last_name", "") or "",
                getattr(user, "username", "") or "",
                False,
            )
        )
    return rows


def _error_text(exc: BaseException) -> str:
    name = type(exc).__name__
    seconds = getattr(exc, "seconds", None)
    if name == "FloodWaitError":
        return f"flood wait {seconds}s" if seconds else "flood wait"
    if name == "ChatAdminRequiredError":
        return "бот не админ группы"
    if name in ("ChannelPrivateError", "ChatForbiddenError"):
        return "нет доступа к группе"
    return f"{name}: {exc}"


async def sync_chat(client, db: Database, chat_id: int) -> int | None:
    """Refresh one chat roster. Returns member count or None on failure."""
    await db.run(Repository.mark_member_sync_started, chat_id)
    users = []
    try:
        async for user in client.iter_participants(chat_id, aggressive=True):
            users.append(user)
        rows = _member_rows(users)
        if not rows:
            await db.run(
                Repository.mark_member_sync_failed, chat_id, "участники не получены"
            )
            log.warning("member sync for chat %s returned no members; cache kept", chat_id)
            return None
        await db.run(Repository.replace_chat_members, chat_id, rows)
        await db.run(Repository.mark_member_sync_finished, chat_id)
        log.info("synced chat %s: %s members", chat_id, len(rows))
        return len(rows)
    except Exception as exc:
        if type(exc).__name__ not in (
            "FloodWaitError",
            "ChatAdminRequiredError",
            "ChannelPrivateError",
            "ChatForbiddenError",
        ):
            log.exception("member sync failed for chat %s", chat_id)
        error = _error_text(exc)
        await db.run(Repository.mark_member_sync_failed, chat_id, error)
        log.warning("member sync failed for chat %s: %s", chat_id, error)
        return None


async def run_worker() -> int:
    if not BOT_TOKEN:
        log.error("member worker disabled: TELEGRAM_BOT_TOKEN is empty")
        return 0
    if not TELEGRAM_API_ID or not TELEGRAM_API_HASH:
        log.error(
            "member worker disabled: set TELEGRAM_API_ID and TELEGRAM_API_HASH"
        )
        return 0
    try:
        from telethon import TelegramClient
    except ImportError:
        log.error("member worker disabled: telethon is not installed")
        return 0

    MEMBER_SESSION_PATH.parent.mkdir(parents=True, exist_ok=True)
    client = TelegramClient(
        str(MEMBER_SESSION_PATH),
        TELEGRAM_API_ID,
        TELEGRAM_API_HASH,
        receive_updates=False,
        catch_up=False,
        flood_sleep_threshold=60,
        proxy=_proxy(),
    )
    await client.start(bot_token=BOT_TOKEN)
    me = await client.get_me()
    log.info(
        "member worker started as @%s; poll=%ss interval=%ss",
        getattr(me, "username", None) or getattr(me, "id", "?"),
        MEMBER_WORKER_POLL,
        MEMBER_SYNC_INTERVAL,
    )
    try:
        async with Database(DB_PATH) as db:
            while True:
                try:
                    chats = await db.run(
                        Repository.list_member_sync_chats,
                        MEMBER_SYNC_INTERVAL,
                        MEMBER_SYNC_RETRY,
                        MEMBER_SYNC_BATCH,
                    )
                    if not chats:
                        await asyncio.sleep(MEMBER_WORKER_POLL)
                        continue
                    for chat_id, title in chats:
                        log.info(
                            "syncing chat %s (%s)", chat_id, title or "без названия"
                        )
                        try:
                            await sync_chat(client, db, chat_id)
                        except Exception:
                            log.exception("member sync failed for chat %s", chat_id)
                    await asyncio.sleep(1)
                except asyncio.CancelledError:
                    raise
                except Exception:
                    log.exception("member worker loop failed")
                    await asyncio.sleep(MEMBER_WORKER_POLL)
    finally:
        await client.disconnect()


def main() -> None:
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )
    try:
        raise SystemExit(asyncio.run(run_worker()))
    except KeyboardInterrupt:
        raise SystemExit(0)


if __name__ == "__main__":
    main()
