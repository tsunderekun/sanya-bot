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
_LOOKUP_CONCURRENCY = 4
_GROUPS = (ChatType.GROUP, ChatType.SUPERGROUP)
_CONSENT_ON = frozenset({"on", "вкл", "включить", "да", "+", "1"})
_CONSENT_OFF = frozenset({"off", "выкл", "выключить", "нет", "-", "0"})


def _is_present(member) -> bool:
    return member.status in {
        ChatMemberStatus.CREATOR,
        ChatMemberStatus.ADMINISTRATOR,
        ChatMemberStatus.MEMBER,
    } or (member.status == ChatMemberStatus.RESTRICTED and member.is_member)


def _mention(user: types.User) -> str:
    label = " ".join(user.first_name.split())[:64] or "Участник"
    return f'<a href="tg://user?id={user.id}">{escape(label)}</a>'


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

    def restore_cooldown():
        if previous is None:
            cooldowns.pop(chat_id, None)
        else:
            cooldowns[chat_id] = previous

    allowed = await db.run(Repository.list_all_allowed, chat_id)
    allowed = set(allowed or ())
    people = {
        uid: user for uid, user in admin_users.items() if uid in allowed
    }

    ids = await db.run(Repository.list_chat_speakers, chat_id)

    async def lookup(user_id: int):
        try:
            member = await bot.get_chat_member(chat_id, user_id)
        except TelegramBadRequest as exc:
            reason = exc.message.casefold()
            if any(
                msg in reason for msg in ("participant_id_invalid", "user not found")
            ):
                return None
            raise
        return member.user if _is_present(member) and not member.user.is_bot else None

    caller_id = author.id if author else None
    pending = [
        uid
        for uid in ids
        if uid not in admin_users and uid != caller_id and uid in allowed
    ]
    incomplete = False
    for start in range(0, len(pending), _LOOKUP_CONCURRENCY):
        members = await asyncio.gather(
            *(lookup(uid) for uid in pending[start : start + _LOOKUP_CONCURRENCY]),
            return_exceptions=True,
        )
        for member in members:
            if isinstance(member, TelegramAPIError):
                if not incomplete:
                    log.warning(
                        "@all member lookup interrupted: %s", type(member).__name__
                    )
                incomplete = True
            elif isinstance(member, BaseException):
                raise member
            elif member:
                people[member.id] = member
        if incomplete:
            break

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
                "Среди известных участников никто не разрешил тег. "
                "Пусть напишут /allme on."
            )
        else:
            text = "Пока никто не разрешил тег через /allme on."
        await message.reply(text)
        return

    mentions = [_mention(user) for user in people.values()]
    total = await _member_count(bot, chat_id)
    for start in range(0, len(mentions), _BATCH_SIZE):
        header = f"Зову участников: {len(mentions)}\n" if not start else ""
        if not start:
            if total:
                header += (
                    f"В группе {total}; тегаю только тех, кто разрешил /allme on.\n"
                )
            else:
                header += "Тегаю только тех, кто разрешил /allme on.\n"
            if incomplete:
                header += "Telegram дал проверить не всех. Зову только подтверждённых.\n"
        await message.reply(
            header + ", ".join(mentions[start : start + _BATCH_SIZE]),
            parse_mode="HTML",
        )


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
