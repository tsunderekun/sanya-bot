import asyncio
import logging
import re
from html import escape
from math import ceil
from time import monotonic

from aiogram import Bot, F, Router, types
from aiogram.enums import ChatMemberStatus, ChatType
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command

from ..config import ADMIN_IDS
from ..database import Database
from ..repository import Repository

log = logging.getLogger(__name__)
_CALL = re.compile(r"^\s*@all(?=\s|$)", re.I)
_COOLDOWN = 5 * 60
_BATCH_SIZE = 20
_MESSAGE_BUDGET = 4000
_LOOKUP_CONCURRENCY = 4
_GROUPS = (ChatType.GROUP, ChatType.SUPERGROUP)
_CONSENT_ON = frozenset({"on", "вкл", "включить", "да", "+", "1"})
_CONSENT_OFF = frozenset({"off", "выкл", "выключить", "нет", "-", "0"})
_BROADCAST_FAILURE = "Не получилось разослать упоминания. Попробуй позже."
_running_tasks: set[asyncio.Task] = set()


def _forget_task(task: asyncio.Task) -> None:
    _running_tasks.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        log.error("@all task failed: %s", type(error).__name__, exc_info=error)


def _spawn(coro) -> asyncio.Task:
    """Send the member sweep and mentions off the update handler's path."""
    task = asyncio.create_task(coro)
    _running_tasks.add(task)
    task.add_done_callback(_forget_task)
    return task


async def wait_pending(timeout: float | None = None) -> None:
    """Wait for every background @all broadcast (tests, shutdown)."""
    while _running_tasks:
        tasks = tuple(_running_tasks)
        if timeout is None:
            await asyncio.gather(*tasks, return_exceptions=True)
            return
        try:
            await asyncio.wait_for(
                asyncio.gather(*tasks, return_exceptions=True), timeout=timeout
            )
        except asyncio.TimeoutError:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            return


async def _reply_once(message: types.Message, text: str, **kwargs) -> bool:
    """Send one message; a delivery error is logged and never retried."""
    try:
        await message.reply(text, **kwargs)
    except Exception as exc:
        log.warning(
            "@all reply delivery failed chat_id=%s error=%s",
            getattr(message.chat, "id", 0),
            type(exc).__name__,
        )
        return False
    return True


def _is_present(member) -> bool:
    return member.status in {
        ChatMemberStatus.CREATOR,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.MEMBER,
    } or (member.status == ChatMemberStatus.RESTRICTED and member.is_member)


def _mention(
    user_id: int, first_name: str = "", last_name: str = "", username: str = ""
) -> str:
    label = " ".join(f"{first_name} {last_name}".split())[:64]
    label = label or username or "Участник"
    return f'<a href="tg://user?id={user_id}">{escape(label)}</a>'


def _user_info(user) -> tuple[str, str, str]:
    return (
        getattr(user, "first_name", "") or "",
        getattr(user, "last_name", "") or "",
        getattr(user, "username", "") or "",
    )


def _roster_people(
    roster: dict, allowed: set[int], caller_id: int | None, admin_users: dict
) -> dict[int, tuple[str, str, str]]:
    people = {}
    for row in roster.get("members") or ():
        uid = row["user_id"]
        if uid in allowed and not row["is_bot"]:
            people[uid] = (
                row["first_name"] or "",
                row["last_name"] or "",
                row["username"] or "",
            )
    # A stale or failed roster may miss recently promoted admins.
    for uid, user in admin_users.items():
        if uid in allowed and uid not in people:
            people[uid] = _user_info(user)
    if caller_id:
        people.pop(caller_id, None)
    return people


async def _member_count(bot: Bot, chat_id: int) -> int | None:
    method = getattr(bot, "get_chat_member_count", None)
    if method is None:
        return None
    try:
        count = await method(chat_id)
    except TelegramAPIError:
        return None
    return count if isinstance(count, int) else None


async def mention_all(
    message: types.Message, bot: Bot, db: Database, cooldowns: dict[int, float]
):
    if message.chat.type not in _GROUPS:
        await message.reply("@all работает только в группе.")
        return
    chat_id = message.chat.id
    title = getattr(message.chat, "title", "") or ""
    author = message.from_user
    anonymous_admin = (
        message.sender_chat is not None and message.sender_chat.id == chat_id
    )
    if message.forward_origin or (
        not anonymous_admin and (message.sender_chat or not author or author.is_bot)
    ):
        return
    try:
        admins = await bot.get_chat_administrators(chat_id)
    except TelegramAPIError:
        await message.reply("Не получилось проверить админов группы.")
        return
    admin_users = {m.user.id: m.user for m in admins if not m.user.is_bot}
    is_group_admin = anonymous_admin or (
        author is not None and author.id in admin_users
    )
    is_owner = author is not None and author.id in ADMIN_IDS
    if not (is_group_admin or is_owner):
        await message.reply(
            "Звать всех может только админ группы или владелец бота."
        )
        return

    now = monotonic()
    previous = cooldowns.get(chat_id)
    if previous is not None:
        remaining = _COOLDOWN - (now - previous)
        if remaining > 0:
            minutes, seconds = divmod(ceil(remaining), 60)
            await message.reply(
                f"Уже звали всех. Следующий вызов через {minutes}:{seconds:02d}."
            )
            return
    cooldowns[chat_id] = now
    caller_id = author.id if author else None
    _spawn(
        _broadcast_mentions(
            message,
            bot,
            db,
            chat_id=chat_id,
            title=title,
            admin_users=admin_users,
            author=author,
            caller_id=caller_id,
            cooldowns=cooldowns,
            previous=previous,
        )
    )


async def _broadcast_mentions(
    message: types.Message,
    bot: Bot,
    db: Database,
    *,
    chat_id: int,
    title: str,
    admin_users: dict,
    author,
    caller_id: int | None,
    cooldowns: dict[int, float],
    previous: float | None,
):
    """Background half of /all: collect consented members and tag them."""

    def restore_cooldown():
        if previous is None:
            cooldowns.pop(chat_id, None)
        else:
            cooldowns[chat_id] = previous

    sent = 0
    try:
        allowed = await db.run(Repository.list_all_allowed, chat_id)
        allowed = set(allowed or ())
        roster = await db.run(Repository.get_member_roster, chat_id)
        members = roster.get("members") or ()
        roster_ids = {row["user_id"] for row in members}
        incomplete = False

        async def lookup(user_id: int):
            try:
                member = await bot.get_chat_member(chat_id, user_id)
            except TelegramBadRequest as exc:
                reason = exc.message.casefold()
                if any(
                    msg in reason
                    for msg in ("participant_id_invalid", "user not found")
                ):
                    return None
                raise
            if _is_present(member) and not member.user.is_bot:
                return member.user
            return None

        async def add_looked_up(pending: list[int]):
            nonlocal incomplete
            for start in range(0, len(pending), _LOOKUP_CONCURRENCY):
                found = await asyncio.gather(
                    *(
                        lookup(uid)
                        for uid in pending[start : start + _LOOKUP_CONCURRENCY]
                    ),
                    return_exceptions=True,
                )
                for user in found:
                    if isinstance(user, TelegramAPIError):
                        if not incomplete:
                            log.warning(
                                "@all member lookup interrupted: %s",
                                type(user).__name__,
                            )
                        incomplete = True
                    elif isinstance(user, BaseException):
                        raise user
                    elif user:
                        people[user.id] = _user_info(user)
                if incomplete:
                    break

        if members:
            people = _roster_people(roster, allowed, caller_id, admin_users)
            missing = sorted(
                uid
                for uid in allowed
                if uid not in roster_ids and uid not in admin_users and uid != caller_id
            )
            await add_looked_up(missing)
            if roster.get("last_error") or not roster.get("last_synced_at"):
                await db.run(Repository.request_member_sync, chat_id, title)
        else:
            await db.run(Repository.request_member_sync, chat_id, title)
            people = {
                uid: _user_info(user)
                for uid, user in admin_users.items()
                if uid in allowed and uid != caller_id
            }
            pending = sorted(
                uid for uid in allowed if uid not in admin_users and uid != caller_id
            )
            await add_looked_up(pending)

        if author:
            people.pop(author.id, None)
        if not people:
            restore_cooldown()
            if incomplete:
                text = (
                    "Telegram не дал проверить участников, а других подтверждённых нет. "
                    "Проверь, что бот назначен админом группы."
                )
            elif allowed:
                text = (
                    "Не нашёл в группе тех, кто разрешил тег. "
                    "Пусть проверят /allme on."
                )
            else:
                text = "Пока никто не разрешил тег через /allme on."
            if not members:
                text += " Список участников ещё собирается, попробуй /all через минуту."
            await message.reply(text)
            return

        mentions = [_mention(uid, *info) for uid, info in people.items()]
        total = await _member_count(bot, chat_id)
        roster_total = sum(1 for row in members if not row["is_bot"]) if members else 0
        first_header = f"Зову участников: {len(mentions)}"
        if roster_total:
            first_header += f" из {roster_total}"
        first_header += "\n"
        if total:
            first_header += f"В группе {total}; "
        first_header += "тегаю только тех, кто разрешил /allme on.\n"
        if not members:
            first_header += "Список ещё собирается, зову только проверенных.\n"
        if incomplete:
            first_header += "Telegram дал проверить не всех.\n"
        batches: list[str] = []
        current: list[str] = []
        for mention in mentions:
            header = first_header if not batches and not current else ""
            if (
                current
                and (
                    len(current) >= _BATCH_SIZE
                    or len(header + ", ".join(current + [mention])) > _MESSAGE_BUDGET
                )
            ):
                batches.append(
                    (first_header if not batches else "") + ", ".join(current)
                )
                current = []
            current.append(mention)
        if current:
            batches.append((first_header if not batches else "") + ", ".join(current))
        for batch in batches:
            await message.reply(batch, parse_mode="HTML")
            sent += 1
    except asyncio.CancelledError:
        if not sent:
            restore_cooldown()
        raise
    except Exception as exc:
        # The broadcast already left the handler: report it in the chat and let
        # the caller retry when nothing was delivered yet.
        if not sent:
            restore_cooldown()
        if isinstance(exc, TelegramAPIError):
            log.warning(
                "@all broadcast interrupted chat_id=%s error=%s",
                chat_id,
                type(exc).__name__,
            )
        else:
            log.exception("@all broadcast crashed chat_id=%s", chat_id)
        await _reply_once(message, _BROADCAST_FAILURE)


async def all_consent(message: types.Message, db: Database):
    if message.chat.type not in _GROUPS:
        await message.reply(
            "Команда работает в группе: там она решает, можно ли звать тебя через /all."
        )
        return
    author = message.from_user
    if not author or author.is_bot or message.sender_chat:
        return
    chat_id, user_id = message.chat.id, author.id
    title = getattr(message.chat, "title", "") or ""
    await db.run(Repository.register_member_sync_chat, chat_id, title)
    parts = (message.text or "").split(maxsplit=1)
    arg = parts[1].strip().casefold() if len(parts) > 1 else ""
    if not arg:
        state = await db.run(Repository.get_all_consent, chat_id, user_id)
        if state == "allowed":
            await message.reply(
                "Тебя можно звать через /all. Выключить: /allme off."
            )
        elif state == "denied":
            await message.reply(
                "Тебя не зовут через /all. Включить: /allme on."
            )
        else:
            await message.reply(
                "По умолчанию тебя не зовут через /all. Разрешить: /allme on."
            )
        return
    if arg in _CONSENT_ON:
        await db.run(Repository.set_all_consent, chat_id, user_id, "allowed")
        await message.reply(
            "Готово: тебя можно звать через /all. Выключить: /allme off."
        )
    elif arg in _CONSENT_OFF:
        await db.run(Repository.set_all_consent, chat_id, user_id, "denied")
        await message.reply(
            "Готово: тебя больше не зовут через /all. Включить: /allme on."
        )
    else:
        await message.reply(
            "Использование: /allme on — разрешить тег, /allme off — запретить."
        )


def make_router() -> Router:
    router = Router(name=__name__)
    cooldowns: dict[int, float] = {}

    async def handle(message: types.Message, bot: Bot, db: Database):
        await mention_all(message, bot, db, cooldowns)

    router.message.register(handle, Command("all"))
    router.message.register(handle, F.text.regexp(_CALL))
    router.message.register(all_consent, Command("allme", "all_me"))
    return router
