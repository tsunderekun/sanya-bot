import asyncio
import logging
import random
from collections.abc import Callable

from aiogram import Bot, types
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest, TelegramNotFound
from aiogram.types import BufferedInputFile, ReplyParameters

from .render import (
    needs_document,
    render_compact_reply,
    render_messages,
    render_table_reply,
)

logger = logging.getLogger(__name__)


async def keep_typing(bot: Bot, chat_id: int, stop_event: asyncio.Event):
    """Фоновая индикация набора сообщения."""
    failures = 0
    while not stop_event.is_set():
        try:
            await bot.send_chat_action(chat_id, "typing")
        except Exception as exc:
            failures += 1
            if failures == 1 or failures % 5 == 0:
                logger.debug(
                    "Typing action failed (%d): %s", failures, type(exc).__name__
                )
            delay = min(3.0 * (2 ** min(failures - 1, 4)), 30.0)
        else:
            failures = 0
            delay = 3.0
        try:
            await asyncio.wait_for(stop_event.wait(), timeout=delay)
        except asyncio.TimeoutError:
            pass


async def send_burst_messages(
    bot: Bot,
    chat_id: int,
    reply_to_id: int,
    text: str,
    is_detailed: bool = False,
    *,
    compact: bool = False,
    is_active: Callable[[], bool] | None = None,
) -> list[int]:
    """Отправляет ответ без обрезки кода и возвращает ID отправленных частей."""
    def active() -> bool:
        return is_active is None or bool(is_active())

    reply = (
        ReplyParameters(message_id=reply_to_id, allow_sending_without_reply=True)
        if reply_to_id
        else None
    )
    if not active():
        return []
    if not isinstance(text, str) or not text.strip():
        return []
    if compact:
        sent = await bot.send_message(
            chat_id,
            render_compact_reply(text),
            parse_mode="HTML",
            reply_parameters=reply,
        )
        return [sent.message_id]
    if table := render_table_reply(text):
        rich_html, fallback = table
        rich_type = getattr(types, "InputRichMessage", None)
        send_rich = getattr(bot, "send_rich_message", None)
        if rich_type is not None and send_rich is not None:
            if not active():
                return []
            try:
                sent = await send_rich(
                    chat_id,
                    rich_type(html=rich_html, skip_entity_detection=True),
                    reply_parameters=reply,
                )
            except (TelegramBadRequest, TelegramNotFound):
                logger.info("Telegram отклонил таблицу; отправляю список")
            else:
                return [sent.message_id]
            if not active():
                return []
        text, is_detailed = fallback, True
    if is_detailed and needs_document(text):
        if not active():
            return []
        try:
            sent = await bot.send_document(
                chat_id,
                BufferedInputFile(text.encode("utf-8"), filename="sanya-answer.md"),
                reply_parameters=reply,
            )
            return [sent.message_id]
        except TelegramAPIError as exc:
            logger.warning(
                "Не удалось отправить документ, режу на сообщения: %s",
                type(exc).__name__,
            )
    chunks = render_messages(text, detailed=is_detailed)
    sent_ids = []
    for index, chunk in enumerate(chunks):
        if not active():
            break
        if index and not is_detailed:
            await asyncio.sleep(random.uniform(0.35, 0.75))
            if not active():
                break
        try:
            sent = await bot.send_message(
                chat_id,
                chunk,
                parse_mode="HTML",
                reply_parameters=reply if index == 0 else None,
            )
        except TelegramAPIError as exc:
            logger.warning(
                "Отправка части %d/%d прервана (%s); доставлено %d",
                index + 1,
                len(chunks),
                type(exc).__name__,
                len(sent_ids),
            )
            break
        sent_ids.append(sent.message_id)
    return sent_ids
