import logging
import random
import time

from aiogram import Bot, Router, types
from aiogram.enums import ChatType

from ..addressing import resolve_addressing
from ..config import MAX_PROACTIVE_PER_HOUR, ORIGINAL_SANYA_ID
from ..database import Database
from ..intent import (
    SANYA_FAVORITE_TOPICS_PATTERN,
    suppress_background_reply,
)
from ..observations import message_self_facts
from ..repository import Repository
from ..services.queue import EnqueueResult, RequestQueue
from ..services.safe_mode import safe_mode
from ..services.stickers import addressed_reaction, try_react, try_react_whale
from .lore_panel import is_lore_panel_reply, save_lore_panel_reply
from .memes import maybe_send_horse
from .reply_style import is_trigger_panel_reply, save_trigger_panel_reply
from .vocabulary import dictionary_reply, is_dictionary_reply


async def handle_message(
    message: types.Message, bot: Bot, db: Database, requests: RequestQueue
):
    if not message.from_user or message.from_user.is_bot:
        return
    # Обновляем профиль пользователя для каждого пишущего
    uname = message.from_user.username or ""
    fname = message.from_user.first_name or ""
    await db.run(Repository.update_user_profile, message.from_user.id, uname, fname)

    # Обновляем название чата, если это группа
    if (
        message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
        and message.chat.title
    ):
        await db.run(Repository.update_chat_title, message.chat.id, message.chat.title)

    addressing = await resolve_addressing(message, bot=bot)
    if addressing is None:
        return
    bot_user = addressing.bot_user
    address_text = addressing.text
    raw_text = addressing.raw_text

    if is_trigger_panel_reply(message, bot_user):
        await save_trigger_panel_reply(message, db)
        return
    if is_lore_panel_reply(message, bot_user):
        await save_lore_panel_reply(message, db)
        return
    if is_dictionary_reply(message, bot_user):
        await dictionary_reply(message, db)
        return
    is_private = addressing.is_private

    is_from_original_sanya = bool(
        message.from_user and message.from_user.id == ORIGINAL_SANYA_ID
    )

    is_custom_trigger = (
        addressing.is_group
        and not addressing.addressed
        and bool(address_text.strip())
        and await db.run(
            Repository.matches_chat_trigger_phrase, message.chat.id, address_text
        )
        is True
    )
    should_respond = addressing.addressed or is_custom_trigger
    self_facts = (
        message_self_facts(message, address_text)
        if message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
        else ()
    )
    if self_facts:
        await db.run(
            Repository.record_self_facts,
            message.chat.id,
            message.from_user.id,
            self_facts,
        )
    background_blocked = not should_respond and (
        bool(self_facts) or suppress_background_reply(address_text)
    )
    safe = await safe_mode(db, message.chat.id)
    horse_sent = False
    if (
        not safe
        and not should_respond
        and not background_blocked
        and message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
    ):
        horse_sent = await maybe_send_horse(message, address_text)
    reaction = None
    if not safe and not background_blocked and not self_facts and not horse_sent:
        if addressing.addressed:
            reaction = addressed_reaction(address_text)
        if reaction is None:
            await try_react_whale(message)

    # Проверка на проактивный ответ Сани на любимые темы (max 3 в час на чат)
    is_proactive = False
    if (
        not safe
        and not should_respond
        and not background_blocked
        and not horse_sent
        and not is_private
        and not is_from_original_sanya
        and not (message.from_user and message.from_user.is_bot)
    ):
        if (
            SANYA_FAVORITE_TOPICS_PATTERN.search(raw_text)
            and len(raw_text.split()) >= 3
        ):
            now = time.time()
            chat_id = message.chat.id
            last_proactive = requests.last_proactive.get(chat_id, 0.0)
            recent_proactives = [
                t for t in requests.proactive_history.get(chat_id, []) if now - t < 3600
            ]
            requests.proactive_history[chat_id] = recent_proactives

            # Кулдаун 15 минут между проактивными репликами и не более MAX_PROACTIVE_PER_HOUR (3) в час
            if (now - last_proactive >= 900) and (
                len(recent_proactives) < MAX_PROACTIVE_PER_HOUR
            ):
                # 35% шанс ворваться в разговор
                if random.random() < 0.35:
                    is_proactive = True
                    proactive_at = now
                    proactive_count = len(recent_proactives) + 1

    if not should_respond and not is_proactive:
        # Фоновая реплика доступна в истории автора или по ссылке из ветки.
        sender_name = (
            getattr(message.from_user, "first_name", None)
            or message.from_user.username
            or "Кореш"
        )
        if is_from_original_sanya:
            sender_name = "Спермер (Оригинал)"
        reply_to_id = (
            message.reply_to_message.message_id if message.reply_to_message else None
        )
        if message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP):
            await db.run(
                Repository.register_member_sync_chat,
                message.chat.id,
                getattr(message.chat, "title", "") or "",
            )
        saved = await db.run(
            Repository.save_message,
            message.chat.id,
            message.message_id,
            reply_to_id,
            message.from_user.id,
            sender_name,
            "user",
            raw_text,
        )
        if saved is False:
            logging.error(
                "[%s] Сообщение %s не сохранено в историю",
                message.chat.id,
                message.message_id,
            )
            return
        if not self_facts:
            await db.run(Repository.analyze_chat_phrases, message.chat.id, raw_text)
        return

    # Если обратились к боту или сработал проактивный ответ — ставим в очередь
    result = await requests.enqueue(
        message,
        is_proactive=is_proactive,
        **({"custom_trigger": True} if is_custom_trigger else {}),
    )
    if is_proactive and result is EnqueueResult.ACCEPTED:
        chat_id = message.chat.id
        requests.last_proactive[chat_id] = proactive_at
        requests.proactive_history.setdefault(chat_id, []).append(proactive_at)
        logging.info(
            "[%s] Сработало проактивное вклинивание Сани в разговор (%s/%s за час)",
            chat_id,
            proactive_count,
            MAX_PROACTIVE_PER_HOUR,
        )
    if not is_proactive and (error := result.rejection_message()):
        await message.reply(error)
    if reaction and result is EnqueueResult.ACCEPTED:
        await try_react(message, reaction)


def make_router() -> Router:
    router = Router(name=__name__)
    router.message.register(handle_message)
    return router
