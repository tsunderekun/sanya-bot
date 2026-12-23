"""Единый расчёт признаков обращения к боту.

Раньше признаки (фото/стикер/упоминание/реплай/имя/тип чата/нужен ли ответ)
считались независимо дважды — в ``handlers/chat.py`` и ``services/chat.py``,
причём каждое место само вызывало ``bot.get_me()``. Теперь оба места зовут
:func:`resolve_addressing`, а личность бота берётся из кеша ``bot.me()``
(aiogram запрашивает getMe один раз на инстанс бота).

Модуль намеренно не импортирует handlers/services — только ``intent``.
"""

from __future__ import annotations

import inspect
import logging
from dataclasses import dataclass, replace

from aiogram import types
from aiogram.enums import ChatType

from .intent import is_bot_mention, is_bot_name_call

GROUP_CHAT_TYPES = (ChatType.GROUP, ChatType.SUPERGROUP)


@dataclass(frozen=True, slots=True)
class MessageAddressing:
    """Признаки одного сообщения: кто/как обратился и что в нём есть."""

    text: str
    raw_text: str
    has_photo: bool
    has_reply_photo: bool
    has_sticker: bool
    has_reply_sticker: bool
    is_private: bool
    is_group: bool
    is_reply_to_bot: bool
    is_mentioned: bool
    is_called_by_name: bool
    is_custom_trigger: bool = False
    bot_user: types.User | None = None
    has_other_media: bool = False
    has_reply_other_media: bool = False

    @property
    def bot_username(self) -> str | None:
        return getattr(self.bot_user, "username", None)

    @property
    def has_media(self) -> bool:
        return (
            self.has_photo
            or self.has_reply_photo
            or self.has_sticker
            or self.has_reply_sticker
            or self.has_other_media
            or self.has_reply_other_media
        )

    @property
    def addressed(self) -> bool:
        """Обратились ли лично к боту (без кастомных триггер-фраз)."""
        return (
            self.is_private
            or self.is_reply_to_bot
            or self.is_mentioned
            or self.is_called_by_name
        )

    @property
    def should_respond(self) -> bool:
        return self.addressed or self.is_custom_trigger

    def with_custom_trigger(self) -> MessageAddressing:
        """Пометить сработавшую триггер-фразу: она работает как обращение."""
        return replace(self, is_custom_trigger=True, is_called_by_name=True)


def sticker_text(message: types.Message) -> str:
    """Текстовая заглушка для стикера (эмодзи и набор)."""
    sticker = message.sticker
    emoji = sticker.emoji or "❓"
    pack = sticker.set_name or "custom"
    return f"[Стикер {emoji} (набор: {pack})]"


async def fetch_bot_user(bot, bot_user: types.User | None = None) -> types.User | None:
    """Вернуть личность бота, не запрашивая getMe дважды.

    ``bot_user`` приходит из вызывающего кода, если он уже знает ответ.
    Иначе используется кеширующий ``bot.me()``; у тестовых двойников
    (SimpleNamespace с одним ``get_me``) остаётся обычный ``get_me()``.
    """
    if bot_user is not None:
        return bot_user
    if bot is None:
        return None
    cached = getattr(bot, "me", None)
    for getter in (cached, getattr(bot, "get_me", None)):
        if not callable(getter):
            continue
        try:
            result = getter()
            if inspect.isawaitable(result):
                result = await result
        except Exception as exc:
            logging.warning("Не удалось получить личность бота: %s", type(exc).__name__)
            return None
        if result is not None:
            return result
    return None


async def resolve_addressing(
    message: types.Message,
    *,
    bot=None,
    bot_user: types.User | None = None,
) -> MessageAddressing | None:
    """Собрать признаки обращения. ``None`` — сообщение пустое, отвечать не на что."""
    reply = message.reply_to_message
    text = message.text or message.caption or ""
    has_photo = bool(getattr(message, "photo", None))
    has_reply_photo = bool(reply and getattr(reply, "photo", None))
    has_sticker = bool(getattr(message, "sticker", None))
    has_reply_sticker = bool(reply and getattr(reply, "sticker", None))
    media_attrs = ("voice", "video", "animation", "document", "audio", "video_note")
    has_other_media = any(bool(getattr(message, attr, None)) for attr in media_attrs)
    has_reply_other_media = bool(
        reply and any(bool(getattr(reply, attr, None)) for attr in media_attrs)
    )
    raw_text = sticker_text(message) if has_sticker else text
    # Стикер, картинки и другие медиа — содержимое даже без текста.
    if not raw_text.strip() and not (
        has_photo
        or has_reply_photo
        or has_sticker
        or has_reply_sticker
        or has_other_media
        or has_reply_other_media
    ):
        return None
    bot_user = await fetch_bot_user(bot, bot_user)
    reply_author = getattr(reply, "from_user", None) if reply else None
    return MessageAddressing(
        text=text,
        raw_text=raw_text,
        has_photo=has_photo,
        has_reply_photo=has_reply_photo,
        has_sticker=has_sticker,
        has_reply_sticker=has_reply_sticker,
        is_private=message.chat.type == ChatType.PRIVATE,
        is_group=message.chat.type in GROUP_CHAT_TYPES,
        is_reply_to_bot=bool(
            reply_author is not None
            and bot_user is not None
            and reply_author.id == bot_user.id
        ),
        is_mentioned=is_bot_mention(text, getattr(bot_user, "username", None)),
        is_called_by_name=is_bot_name_call(text),
        bot_user=bot_user,
        has_other_media=has_other_media,
        has_reply_other_media=has_reply_other_media,
    )
