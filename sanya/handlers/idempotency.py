"""Защита от повторной обработки одного и того же Telegram-сообщения."""

import logging

from aiogram import BaseMiddleware, types

from ..repository import Repository

log = logging.getLogger(__name__)


class IdempotencyMiddleware(BaseMiddleware):
    """Пропускает сообщение к обработчику только один раз за TTL.

    Ключ — ``(chat_id, message_id)``. Если обработчик упал, отметка снимается,
    чтобы Telegram мог доставить сообщение повторно и его можно было обработать.
    """

    async def __call__(self, handler, event, data):
        if not isinstance(event, types.Message):
            return await handler(event, data)

        db = data.get("db")
        message_id = event.message_id
        if (
            db is None
            or event.from_user is None
            or not message_id
            or event.chat is None
        ):
            return await handler(event, data)

        chat_id = event.chat.id
        if await db.run(Repository.is_message_processed, chat_id, message_id):
            log.debug(
                "Пропускаю повторное сообщение chat_id=%s message_id=%s",
                chat_id,
                message_id,
            )
            return None

        await db.run(Repository.mark_message_processed, chat_id, message_id)
        try:
            result = await handler(event, data)
        except BaseException:
            try:
                await db.run(
                    Repository.unmark_message_processed, chat_id, message_id
                )
            except Exception:
                log.exception(
                    "Не удалось снять отметку сообщения chat_id=%s message_id=%s",
                    chat_id,
                    message_id,
                )
            raise
        try:
            requests = data.get("requests")
            queued = False
            if requests is not None:
                is_queued = getattr(requests, "is_queued", None)
                if callable(is_queued):
                    queued = bool(is_queued(chat_id, message_id))
            if not queued:
                await db.run(
                    Repository.mark_message_completed, chat_id, message_id
                )
        except Exception:
            log.exception(
                "Не удалось завершить отметку сообщения chat_id=%s message_id=%s",
                chat_id,
                message_id,
            )
        return result
