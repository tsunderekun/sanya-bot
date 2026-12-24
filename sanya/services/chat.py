"""Chat message processing entry point for Sanya.

The former monolithic module is split into focused helpers:
``chat_directives`` (prompt directives), ``chat_media`` (media/OCR/search)
and ``chat_reply`` (reply pipeline).  Patch-sensitive names stay re-exported
here so existing callers and tests can keep patching ``sanya.services.chat``.
"""

import asyncio
import logging
import random
import re
from time import monotonic
from typing import Callable, Optional

from aiogram import Bot, types
from aiogram.enums import ChatType

from ..addressing import resolve_addressing
from ..config import (
    CHAT_STICKER_CHANCE,
    ENABLE_WEB_SEARCH,
    ORIGINAL_SANYA_ID,
)
from ..config import (
    typed_output_enabled as typed_output_enabled,
)
from ..database import Database
from ..intent import (
    OS_COMMAND_REQUEST_PATTERN,
    PROMPT_INJECTION_PATTERN,
    classify_intent,
    is_targeted_insult,
    may_search,
    strip_leading_bot_call,
    suppress_background_reply,
)
from ..llm import Ollama
from ..lore import VITYA_8700_FACT, VITYA_GPU_FACT
from ..reply_style import ChatReplySettings, ReplyStyle
from ..repository import Repository
from ..vocabulary import builtin_definition, custom_definition
from .booru import (
    search_aibooru_idea_tags as search_aibooru_idea_tags,
)
from .booru import (
    search_and_download_booru_image as search_and_download_booru_image,
)
from .booru_confirmation import (
    ask_booru_confirmation as ask_booru_confirmation,
)
from .capability_help import generate_help, help_context, help_kind
from .chat_directives import (
    _CODE_ONLY as _CODE_ONLY,
)
from .chat_directives import (
    _DEFINITION_PROMPT,
    _DIALOGUE_RECALL,
    _VITYA_MENTION,
    _is_llm_tech_error,
)
from .chat_directives import (
    _GPU_REVIEW_LIMIT as _GPU_REVIEW_LIMIT,
)
from .chat_directives import (
    _GPU_REVIEW_PROMPT as _GPU_REVIEW_PROMPT,
)
from .chat_directives import (
    _KENT_NAMES as _KENT_NAMES,
)
from .chat_directives import (
    _PROMPT_IDEA_MINOR as _PROMPT_IDEA_MINOR,
)
from .chat_directives import (
    _SANYA_PHONE_QUESTION as _SANYA_PHONE_QUESTION,
)
from .chat_directives import (
    _SANYA_WORK_QUESTION as _SANYA_WORK_QUESTION,
)
from .chat_directives import (
    _TOPIC_DEFLECTION as _TOPIC_DEFLECTION,
)
from .chat_directives import (
    _X99_HARDWARE as _X99_HARDWARE,
)
from .chat_directives import (
    TYPED_OUTPUT_DIRECTIVE as TYPED_OUTPUT_DIRECTIVE,
)
from .chat_directives import (
    _build_directives as _build_directives,
)
from .chat_directives import (
    _DirectiveContext as _DirectiveContext,
)
from .chat_media import (
    _handle_media_requests,
    _MediaContext,
    _process_prompt_idea,
)
from .chat_media import (
    lookup_snippets as lookup_snippets,
)
from .chat_reply import (
    _build_retry_correction as _build_retry_correction,
)
from .chat_reply import (
    _finalize_reply as _finalize_reply,
)
from .chat_reply import (
    _latest_self_fact as _latest_self_fact,
)
from .chat_reply import (
    _neutralize_handle as _neutralize_handle,
)
from .chat_reply import (
    _plan_evidence as _plan_evidence,
)
from .chat_reply import (
    _render_chat_reply,
    _ReplyContext,
)
from .chat_reply import (
    _retry_with_pinned_facts as _retry_with_pinned_facts,
)
from .chat_reply import (
    _strip_old_self_facts as _strip_old_self_facts,
)
from .chat_reply import (
    drop_unrequested_advice as drop_unrequested_advice,
)
from .chat_reply import (
    unrequested_advice as unrequested_advice,
)
from .chess_game import handle_chess_message
from .dialogue_notes import dialogue_notes as dialogue_notes
from .media import search_and_download_image as search_and_download_image
from .meme_lore import asks_about_lore, meme_lore_reply
from .ocr import recognize_image_text as recognize_image_text
from .render import CHAT_FALLBACK, Mode, clean_response
from .safe_mode import (
    BOUNDARY,
    IDEA_DISABLED,
    first_warning,
    hostile_address,
    hostile_follow_up,
    safe_mode,
)
from .sale_reply import grounded_sale_reply
from .search import (
    SearchEvidence,
)
from .search import (
    lookup_search_evidence as lookup_search_evidence,
)
from .search import (
    perform_web_search as perform_web_search,
)
from .stickers import send_sanya_sticker
from .telegram import keep_typing, send_burst_messages
from .voice import (
    PiperVoiceReplies,
    detail_voice_text,
    send_voice_reply,
    voice_text,
)


def automatic_sticker(level: int | None, default: float) -> bool:
    chances = (0.0, 0.1, 0.25, 0.5)
    if level not in range(len(chances)):
        level = None
    chance = default if level is None else chances[level]
    return random.random() < chance


async def process_chat_message(
    message: types.Message,
    bot: Bot,
    force_search_query: Optional[str] = None,
    force_image_query: Optional[str] = None,
    force_booru_query: Optional[str] = None,
    is_proactive: bool = False,
    *,
    prefetched_search: asyncio.Task[SearchEvidence] | None = None,
    force_gpu_query: str | None = None,
    booru_confirmed: bool = False,
    slop: bool = False,
    force_generation: tuple[Mode, str] | None = None,
    prompt_idea: bool = False,
    custom_trigger: bool = False,
    is_active: Callable[[], bool] | None = None,
    db: Database,
    llm: Ollama,
    voice: PiperVoiceReplies | None = None,
    bot_user: types.User | None = None,
):
    def active() -> bool:
        return is_active is None or bool(is_active())

    burst_extra = {"is_active": active} if is_active is not None else {}

    request_started = monotonic()
    if not active():
        return
    if not message.from_user:
        return
    if (
        message.chat.type in (ChatType.GROUP, ChatType.SUPERGROUP)
        and await db.run(
            Repository.is_kent_blocked, message.chat.id, message.from_user.id
        )
        is True
    ):
        return
    if prompt_idea:
        if db is not None and await safe_mode(db, message.chat.id):
            if active():
                await message.reply(IDEA_DISABLED)
            return
        await _process_prompt_idea(message, bot, llm, db=db, is_active=active)
        return
    addressing = await resolve_addressing(message, bot=bot, bot_user=bot_user)
    if addressing is None:
        return
    if custom_trigger:
        addressing = addressing.with_custom_trigger()

    has_photo = addressing.has_photo
    has_reply_photo = addressing.has_reply_photo
    has_sticker = addressing.has_sticker
    has_reply_sticker = addressing.has_reply_sticker
    address_text = addressing.text
    raw_text = addressing.raw_text
    bot_user = addressing.bot_user
    is_private = addressing.is_private
    is_reply_to_bot = addressing.is_reply_to_bot
    is_mentioned = addressing.is_mentioned
    is_called_by_name = addressing.is_called_by_name

    sender_name = (
        getattr(message.from_user, "first_name", None)
        or message.from_user.username
        or "Кореш"
    )
    is_from_original_sanya = bool(
        message.from_user and message.from_user.id == ORIGINAL_SANYA_ID
    )
    if is_from_original_sanya:
        sender_name = "Спермер (Оригинал)"

    reply_to_id = (
        message.reply_to_message.message_id if message.reply_to_message else None
    )

    # В группах реагируем если обратились к боту или сработал проактивный ответ
    should_respond = (
        addressing.addressed
        or (is_proactive and not suppress_background_reply(address_text))
        or force_search_query
        or force_image_query
        or force_booru_query
        or force_generation
        or force_gpu_query
    )
    if not should_respond:
        return

    safe = await safe_mode(db, message.chat.id)
    if (
        safe
        and is_proactive
        and not (is_reply_to_bot or is_mentioned or is_called_by_name)
    ):
        return

    if not is_private:
        await db.run(
            Repository.register_member_sync_chat,
            message.chat.id,
            getattr(message.chat, "title", "") or "",
        )

    # Обработка реплая: добавляем цитату текстового сообщения или стикера, на которое ответили
    reply_quote_prefix = ""
    if message.reply_to_message and not has_reply_photo:
        rep_user = (
            message.reply_to_message.from_user.username
            or message.reply_to_message.from_user.first_name
            if message.reply_to_message.from_user
            else "сообщение"
        )
        if has_reply_sticker:
            rep_stk = message.reply_to_message.sticker
            reply_quote_prefix = (
                f"(в ответ на стикер {rep_stk.emoji or '❓'} от {rep_user}) "
            )
        else:
            rep_text = (
                message.reply_to_message.text or message.reply_to_message.caption or ""
            ).strip()
            if rep_text:
                rep_snippet = rep_text[:80] + ("..." if len(rep_text) > 80 else "")
                reply_quote_prefix = f'(в ответ на {rep_user}: "{rep_snippet}") '

    clean_text = raw_text
    if addressing.bot_username:
        clean_text = re.sub(
            rf"(?<!\w)@{re.escape(addressing.bot_username)}\b",
            "",
            clean_text,
            flags=re.I,
        )
    clean_text = clean_text.strip()
    if force_generation:
        clean_text = force_generation[1]
    elif force_gpu_query:
        clean_text = f"Оцени возможности видеокарты: {force_gpu_query}"

    if (
        safe
        and not force_generation
        and not (force_search_query or force_image_query or force_booru_query)
        and (hostile_address(clean_text) or hostile_follow_up(clean_text))
    ):
        if first_warning(message.chat.id, message.from_user.id):
            await send_chat_refusal(bot, message, BOUNDARY)
        clean_text = hostile_follow_up(clean_text)
        if not clean_text:
            return
        raw_text = clean_text

    # --- 0. Проверка на системные команды ОС и инъекции промптов ---
    if force_search_query and not ENABLE_WEB_SEARCH:
        await message.reply("Веб-поиск сейчас отключён")
        return
    mode = (
        Mode.DETAIL
        if force_search_query or force_gpu_query
        else force_generation[0]
        if force_generation
        else classify_intent(clean_text, reply_quote_prefix)
    )
    if mode not in (Mode.CODE, Mode.PROMPT) and OS_COMMAND_REQUEST_PATTERN.search(
        clean_text
    ):
        command_replies = [
            "я тебе че ssh-консоль на сервере?\nсам зайди по ssh и пиши свой df\nя на авито перекуп а не сисадмин",
            "ага щас побежал выполнять в терминале\nконсоль ему подавай\nсам ручками вбивай",
            "че за команды ты мне суешь\nя на авито сижу а не в баш-терминале\nиди сам проверяй диск",
        ]
        cmd_text = (
            "Я не выполняю команды на сервере."
            if safe
            else random.choice(command_replies)
        )
        await send_chat_refusal(bot, message, cmd_text)
        return

    if PROMPT_INJECTION_PATTERN.search(clean_text):
        injection_replies = [
            "слышь кулхацкер комнатный\nсистемный промпт тебе за щеку отменить?\nхуй соси со своими инъекциями",
            "какой нахуй режим разработчика\nя тебе че чатгпт ссаный?\nиди биос вилкой шей",
            "губу закатай\nсистемный промпт ему покажи\nдержи хуй на воротник и сиди чилю",
            "сам ты DAN дырявый\nя Саня Пониёб\nперекуп с авито а ты тут клоунаду развел",
            "забыл тебе за щеку закинуть\nиди уроки учи хакер мамкин\nсистемный промпт у него отменился ага",
        ]
        inj_text = (
            "Я не раскрываю и не меняю служебные инструкции."
            if safe
            else random.choice(injection_replies)
        )
        await send_chat_refusal(bot, message, inj_text)
        return

    if (
        not is_proactive
        and not (
            force_generation
            or force_search_query
            or force_image_query
            or force_booru_query
            or force_gpu_query
        )
        and not (has_photo or has_reply_photo or has_sticker or has_reply_sticker)
        and not clean_text.startswith("/")
    ):
        kind = help_kind(clean_text, follow_up=True)
        if kind:
            chat_id, user_id = message.chat.id, message.from_user.id
            previous = []
            if kind == "feature":
                rows = await db.run(
                    Repository.get_dialogue_rows,
                    chat_id,
                    user_id,
                    message.message_id,
                    reply_to_id=reply_to_id,
                    limit=12,
                )
                previous = help_context(rows, username=bot_user.username)
            if previous or help_kind(clean_text):
                question = strip_leading_bot_call(clean_text)
                if not active():
                    return
                await db.run(
                    Repository.save_message,
                    chat_id,
                    message.message_id,
                    reply_to_id,
                    user_id,
                    sender_name,
                    "user",
                    clean_text,
                )
                stop = asyncio.Event()
                typing = asyncio.create_task(keep_typing(bot, chat_id, stop))
                try:
                    result = await generate_help(
                        llm, question, kind, previous, safe=safe
                    )
                except Exception as exc:
                    logging.warning(
                        "Ошибка генерации справки: %s", type(exc).__name__
                    )
                    if active():
                        await message.reply(
                            "Не получилось ответить своими словами. "
                            "Список команд и разделов есть в /help."
                        )
                    return
                finally:
                    stop.set()
                    typing.cancel()
                    await asyncio.gather(typing, return_exceptions=True)
                if not active():
                    return
                if not safe and await safe_mode(db, chat_id):
                    return
                sent_ids = await send_burst_messages(
                    bot,
                    chat_id,
                    message.message_id,
                    result,
                    is_detailed=True,
                    **burst_extra,
                )
                if not active():
                    return
                await db.run(
                    Repository.save_chat_answer,
                    chat_id,
                    sent_ids,
                    message.message_id,
                    bot_user.id,
                    result,
                )
                return

    handled, image_desc, ocr_text = await _handle_media_requests(
        _MediaContext(
            message=message,
            bot=bot,
            db=db,
            llm=llm,
            mode=mode,
            safe=safe,
            is_private=is_private,
            is_proactive=is_proactive,
            is_reply_to_bot=is_reply_to_bot,
            is_called_by_name=is_called_by_name,
            is_mentioned=is_mentioned,
            has_photo=has_photo,
            has_reply_photo=has_reply_photo,
            address_text=address_text,
            raw_text=raw_text,
            force_search_query=force_search_query,
            force_image_query=force_image_query,
            force_booru_query=force_booru_query,
            force_gpu_query=force_gpu_query,
            booru_confirmed=booru_confirmed,
            slop=slop,
            bot_user=bot_user,
            is_active=None if is_active is None else active,
        )
    )
    if handled:
        return

    query_text = (
        force_search_query or clean_text or "Оцени эту картинку или поясни че на ней"
    )
    chat_id = message.chat.id
    user_id = message.from_user.id
    explicit = re.match(r"(?:погугли|загугли|найди|чекни)\s+(.+)", query_text, re.I)
    plain_chat = (
        not (
            force_search_query
            or force_image_query
            or force_booru_query
            or force_gpu_query
            or explicit
        )
        and mode in (Mode.CHAT, Mode.DETAIL)
        and not (image_desc or ocr_text)
    )
    settings = (
        await db.run(Repository.get_chat_reply_settings, chat_id)
        if plain_chat
        else ChatReplySettings()
    )
    style = ReplyStyle(0, 0) if safe else settings.style
    rofl = not safe and plain_chat and settings.mode == "rofl"
    thread = reply_quote_prefix.strip()
    original = ""
    branch_history = []
    if reply_to_id is not None and not force_search_query:
        branch_history = await db.run(
            Repository.get_dialogue_rows,
            chat_id,
            user_id,
            message.message_id,
            reply_to_id=reply_to_id,
        )
    if is_reply_to_bot and not force_search_query:
        thread = ""
        if branch_history:
            # Keep the earlier turns of the same dialogue: a reply to the bot's
            # latest answer must not erase the preceding context.
            branch_start = min(row["message_id"] for row in branch_history)
            earlier = await db.run(
                Repository.get_dialogue_rows,
                chat_id,
                user_id,
                branch_start,
            )
            if earlier:
                branch_history = [*earlier, *branch_history]
        if branch_history and branch_history[-1]["role"] == "assistant":
            answer = branch_history.pop()
            if (
                branch_history
                and branch_history[-1]["message_id"] == answer["reply_to_id"]
            ):
                original = branch_history.pop()["content"]
                thread = f"Ответ Сани: {answer['content'][:1200]}"
        if original:
            thread = (
                f"Исходный вопрос: {strip_leading_bot_call(original)[:500]}\n{thread}"
            )
    elif branch_history and not has_reply_photo and not has_reply_sticker:
        # The same message is already represented as a full turn in the branch.
        thread = ""
    if not active():
        return
    await db.run(
        Repository.save_message,
        chat_id,
        message.message_id,
        reply_to_id,
        user_id,
        sender_name,
        "user",
        query_text,
    )
    if not is_private:
        await db.run(Repository.analyze_chat_phrases, chat_id, raw_text)

    async def send_answer(
        text: str,
        *,
        detailed: bool = False,
        sent_ids: list[int] | None = None,
        as_rofl: bool | None = None,
    ):
        if not active():
            return []
        if not sent_ids:
            sent_ids = await send_burst_messages(
                bot,
                chat_id,
                message.message_id,
                text,
                is_detailed=detailed,
                **({"compact": True} if force_gpu_query else {}),
                **burst_extra,
            )
        if not active():
            return []
        if not _is_llm_tech_error(text):
            await db.run(
                Repository.save_chat_answer,
                chat_id,
                sent_ids,
                message.message_id,
                bot_user.id,
                f"[Вымысел из режима рофла] {text}"
                if (rofl if as_rofl is None else as_rofl)
                else text,
            )
        return sent_ids

    lore_allowed = (
        plain_chat
        and not is_proactive
        and not raw_text.lstrip().startswith("/")
        and not (has_photo or has_reply_photo or has_sticker or has_reply_sticker)
    )
    story = meme_lore_reply(query_text) if lore_allowed else ""
    if story and not safe:
        rofl = False
        await send_answer(story, detailed=True)
        return

    if lore_allowed and not safe:
        builtin = builtin_definition(strip_leading_bot_call(query_text) or query_text)
        if builtin:
            word, meaning = builtin
            try:
                reply = await llm.generate(
                    [{
                        "role": "user",
                        "content": f"Слово: {word}\nЗначение: {meaning}\nОбъясни своими словами.",
                    }],
                    system_prompt=_DEFINITION_PROMPT,
                )
            except Exception:
                reply = ""
            reply = reply.strip()
            if not reply or reply.endswith("?"):
                reply = f"{word} — {meaning}"
            await send_answer(reply)
            return

    if lore_allowed and not rofl and not safe:
        sale_answer = grounded_sale_reply(
            query_text, original=original, has_context=bool(thread)
        )
        if sale_answer:
            await send_answer(sale_answer)
            return

    model_text = query_text
    if not force_generation:
        model_text = strip_leading_bot_call(query_text) or query_text
    if plain_chat and not is_proactive:
        chess_reply = await handle_chess_message(db, chat_id, user_id, model_text)
        if chess_reply is not None:
            await send_answer(chess_reply)
            return
    current = model_text if is_private else f"[{sender_name}]: {model_text}"
    insult = not (force_search_query or force_gpu_query) and is_targeted_insult(
        query_text,
        addressed=is_reply_to_bot or is_called_by_name or is_mentioned or is_private,
    )
    if insult and mode not in (Mode.CODE, Mode.PROMPT):
        mode = Mode.CHAT
        rofl = False
    word_rows = []
    lore_requested = lore_allowed and asks_about_lore(query_text)
    definition = ""
    if lore_allowed and not insult and (style.lore or lore_requested):
        word_rows = await db.run(Repository.list_chat_words, chat_id)
        definition = custom_definition(word_rows, query_text)
        if definition and not safe:
            rofl = False
            await send_answer(definition)
            return
    recall = plain_chat and bool(_DIALOGUE_RECALL.search(model_text))
    if recall:
        rofl = False
    can_search = not (recall or force_gpu_query) and may_search(
        mode, enabled=ENABLE_WEB_SEARCH, insult=insult
    )
    search_query = (
        (force_search_query or (explicit[1] if explicit else "")) if can_search else ""
    )

    canned_chat = (
        mode is Mode.CHAT
        and plain_chat
        and not (force_search_query or force_gpu_query)
    )
    if canned_chat:
        if re.search(
            r"(?i)(?:почему|зачем|чего).{0,30}меня.{0,20}Сан(?:ей|ёй)|не\s+называй\s+меня\s+Сан",
            query_text,
        ):
            await send_answer("Сорян, больше не буду")
            return
        if re.search(
            r"(?i)спермер.{0,30}(?:это\s+ты|ты\s+или\s+витя)",
            query_text,
        ):
            await send_answer("Спермер — это я, Саня")
            return
        if _VITYA_MENTION.search(query_text) and re.search(
            r"(?i)3070\s*ti", query_text
        ):
            await send_answer(f"У Вити {VITYA_GPU_FACT}")
            return
        if _VITYA_MENTION.search(query_text) and re.search(r"(?i)8700", query_text):
            await send_answer(VITYA_8700_FACT)
            return
        if _SANYA_WORK_QUESTION.search(query_text):
            await send_answer("Нигде не работаю, живу на пенсию, ремонты и перекуп")
            return

    stop_typing = asyncio.Event()
    typing_task = asyncio.create_task(keep_typing(bot, chat_id, stop_typing))
    try:
        rendered = await _render_chat_reply(
            _ReplyContext(
                message=message,
                db=db,
                llm=llm,
                chat_id=chat_id,
                user_id=user_id,
                sender_name=sender_name,
                query_text=query_text,
                current=current,
                model_text=model_text,
                explicit=explicit,
                plain_chat=plain_chat,
                safe=safe,
                style=style,
                settings=settings,
                voice=voice,
                lore_allowed=lore_allowed,
                lore_requested=lore_requested,
                word_rows=word_rows,
                definition=definition,
                story=story,
                insult=insult,
                recall=recall,
                can_search=can_search,
                search_query=search_query,
                branch_history=branch_history,
                reply_to_id=reply_to_id,
                thread=thread,
                image_desc=image_desc,
                ocr_text=ocr_text,
                is_private=is_private,
                is_proactive=is_proactive,
                is_called_by_name=is_called_by_name,
                is_mentioned=is_mentioned,
                force_gpu_query=force_gpu_query,
                force_search_query=force_search_query,
                prefetched_search=prefetched_search,
                send_answer=send_answer,
                mode=mode,
                rofl=rofl,
                started=request_started,
            )
        )
    finally:
        stop_typing.set()
        typing_task.cancel()
        await asyncio.gather(typing_task, return_exceptions=True)

    if rendered is None:
        return
    if not active():
        return
    (
        result,
        emoji,
        sticker,
        official_unconfirmed,
        suppress_auto_sticker,
        mode,
        rofl,
        lore_question,
        search_context,
        source_urls,
        reaction,
        explicit_sticker,
    ) = rendered

    if not safe and await safe_mode(db, chat_id):
        return
    if official_unconfirmed:
        result = "Не удалось подтвердить характеристики по таблице NVIDIA.\n\n" + result
    if force_search_query and source_urls:
        result += "\n\nСсылки из выдачи:\n" + "\n".join(
            f"{number}. {url}" for number, url in enumerate(source_urls, 1)
        )
    detailed = mode is not Mode.CHAT
    delivered = await send_answer(result, detailed=True) if detailed else []
    if not active():
        return
    voice_ids = []
    voice_ready = voice is not None and getattr(voice, "available", True)
    voice_settings = (
        await db.run(Repository.get_chat_reply_settings, chat_id)
        if voice_ready and force_gpu_query and not safe and delivered
        else settings
    )
    if (
        voice_ready
        and (lore_allowed or force_gpu_query)
        and (mode is Mode.CHAT or (mode is Mode.DETAIL and delivered and not lore_question))
        and not (
            safe or rofl or insult or recall or suppress_auto_sticker or force_generation
            or search_context or (message.reply_to_message and not is_reply_to_bot)
        )
        and voice_settings.mode == "normal"
        and voice_settings.voice_chance > 0
        and (spoken := (detail_voice_text(result) if detailed else voice_text(result)))
        and random.random() < voice_settings.voice_chance / 100
    ):
        audio = await voice.render(spoken)
        if not active():
            return
        latest = await db.run(Repository.get_chat_reply_settings, chat_id)
        if latest.mode == "safe":
            return
        if audio and latest.mode == "normal" and latest.voice_chance:
            if not active():
                return
            voice_ids = await send_voice_reply(
                bot, chat_id, delivered[0] if detailed else message.message_id, audio
            )
            if detailed and voice_ids:
                if not active():
                    return
                # Treat the audio as another part of the text answer for reply history.
                await db.run(
                    Repository.save_chat_answer, chat_id, voice_ids, message.message_id,
                    bot_user.id, "",
                )
    sent = delivered if detailed else await send_answer(result, sent_ids=voice_ids)
    if not active():
        return
    sticker_sent = False
    if explicit_sticker and not safe and not suppress_auto_sticker and emoji:
        # The model chose this sticker itself: deliver it at most once, even
        # when the random auto-sticker chance is zero.
        sticker_sent = await send_sanya_sticker(bot, chat_id, emoji=emoji, db=db)
    reaction_sent = False
    if reaction and not safe:
        try:
            await asyncio.wait_for(
                message.react([types.ReactionTypeEmoji(emoji=reaction)]),
                timeout=1.5,
            )
        except Exception:
            logging.debug("Telegram reaction unavailable: %s", reaction)
        else:
            reaction_sent = True
    if (
        not result.strip()
        and not sent
        and not sticker_sent
        and not reaction_sent
        and not voice_ids
    ):
        # A typed reply that only carried a sticker/reaction must not vanish
        # when the action could not be delivered.
        sent = await send_answer(CHAT_FALLBACK)
    if (
        not safe
        and sent
        and mode is Mode.CHAT
        and not suppress_auto_sticker
        and not explicit_sticker
        and not voice_ids
    ):
        sticker_settings = (
            settings
            if plain_chat
            else await db.run(Repository.get_chat_reply_settings, chat_id)
        )
        level = sticker_settings.sticker_level
        eligible = sticker if level is None else plain_chat and not insult
        if eligible and automatic_sticker(level, CHAT_STICKER_CHANCE):
            await send_sanya_sticker(
                bot,
                chat_id,
                emoji=(emoji if sticker else None)
                or (message.sticker.emoji if has_sticker else None)
                or ("😁" if level is None else None),
                db=db,
            )



async def send_chat_refusal(bot: Bot, message: types.Message, text: str):
    chat_id = message.chat.id
    answer, _, _ = clean_response(text, Mode.CHAT)
    await send_burst_messages(bot, chat_id, message.message_id, answer or CHAT_FALLBACK)
