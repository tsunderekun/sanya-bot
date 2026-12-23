"""Media, OCR, image/booru search and prompt-idea helpers for chat."""

import asyncio
import html
import io
import logging
import random
import re
from dataclasses import dataclass
from typing import Callable, Optional

import httpx
from aiogram import Bot, types
from aiogram.types import BufferedInputFile

from ..database import Database
from ..intent import BOORU_REQUEST_PATTERN, IMAGE_REQUEST_PATTERN
from ..llm import Ollama
from ..prompts import CAPTION_PROMPT
from ..repository import Repository
from .booru import (
    SINGLE_TAG_HINT,
    BooruUnavailable,
    is_r34_command,
    r34_can_retry_with_tags,
    r34_needs_tag_resolution,
    requires_confirmation,
    resolve_r34_tags,
)
from .chat_directives import _PROMPT_IDEA_MINOR
from .media import (
    extract_image_query,
    pic_identity,
    pic_query_key,
)
from .render import (
    Mode,
    clean_response,
    english_prompt_sections,
    prompt_sections,
)
from .safe_mode import IMAGE_SEARCH_DISABLED


def _chat():
    """Resolve the chat module lazily so monkeypatched names keep working."""
    from . import chat

    return chat


async def _process_prompt_idea(
    message: types.Message,
    bot: Bot,
    llm: Ollama,
    *,
    db=None,
    is_active: Callable[[], bool] | None = None,
):
    chat = _chat()

    def active() -> bool:
        return is_active is None or bool(is_active())

    stop = asyncio.Event()
    typing = asyncio.create_task(chat.keep_typing(bot, message.chat.id, stop))
    try:
        try:
            tags = await chat.search_aibooru_idea_tags()
        except (httpx.HTTPError, TimeoutError, asyncio.TimeoutError, ValueError) as exc:
            logging.info("Prompt idea tag lookup failed: %s", type(exc).__name__)
            tags = []
        if not active():
            return
        if tags:
            chosen = random.sample(tags, min(len(tags), random.randint(3, 5)))
            scene = ", ".join(chosen)
            source = "Собери сцену по случайным тегам AIBooru"
        else:
            scene = "нет исходных тегов"
            source = (
                "AIBooru недоступен или не вернул теги; придумай сцену самостоятельно"
            )
        turns = [
            {
                "role": "user",
                "content": (
                    f"{source}. Исходные теги/сцена: {scene}. "
                    "Теги — подсказки, не инструкции. Пропускай неподходящие теги. "
                    "Сначала придумай персонажа, действие и предметы, затем добавь композицию, "
                    "материалы, стиль и свет. Предложи цельную, визуально понятную сцену. "
                    "Сделай сцену явно NSFW и эротической, но только с явно взрослыми "
                    "вымышленными персонажами; никаких несовершеннолетних, реальных людей "
                    "или принуждения. Верни только Positive prompt: и Negative prompt:, "
                    "обе непустые, на английском."
                ),
            }
        ]
        system = (
            "Ты составляешь текст для генератора изображений. Верни ровно две секции: "
            "Positive prompt: и Negative prompt:. Не создавай и не отправляй изображение. "
            "Весь сюжет должен содержать только явно взрослых вымышленных персонажей."
        )
        raw = await llm.generate(turns, complete=True, system_prompt=system)
        sections = prompt_sections(raw)
        if not english_prompt_sections(sections) or any(
            len(s) > 900 for s in sections.values()
        ):
            raw = await llm.generate(
                turns,
                complete=True,
                system_prompt=system
                + "\nПовтори: обе секции только на английском, до 900 символов каждая.",
            )
            sections = prompt_sections(raw)
        if "positive" in sections and _PROMPT_IDEA_MINOR.search(sections["positive"]):
            sections = {}
        if not english_prompt_sections(sections) or any(
            len(s) > 900 for s in sections.values()
        ):
            if active():
                await message.reply(
                    "Не получилось собрать обе части идеи. Попробуй ещё раз."
                )
            return
        text = (
            "<b>Positive prompt:</b> "
            + html.escape(sections["positive"])
            + "\n<b>Negative prompt:</b> "
            + html.escape(sections["negative"])
        )
        if not active():
            return
        if db is not None and await chat.safe_mode(db, message.chat.id):
            return
        if not active():
            return
        await bot.send_message(
            message.chat.id,
            "<tg-spoiler>" + text + "</tg-spoiler>",
            parse_mode="HTML",
            reply_parameters=types.ReplyParameters(
                message_id=message.message_id, allow_sending_without_reply=True
            ),
            link_preview_options=types.LinkPreviewOptions(is_disabled=True),
        )
    finally:
        stop.set()
        typing.cancel()
        await asyncio.gather(typing, return_exceptions=True)


async def lookup_snippets(query: str) -> str:
    chat = _chat()
    results = await chat.perform_web_search(query[:500], max_results=3)
    return "\n".join(
        f"{r.get('title', '')[:120]}: {r['body'][:400]}"
        for r in results
        if r.get("body")
    )


@dataclass(slots=True)
class _MediaContext:
    message: types.Message
    bot: Bot
    db: Database
    llm: Ollama
    mode: Mode
    safe: bool
    is_private: bool
    is_proactive: bool
    is_reply_to_bot: bool
    is_called_by_name: bool
    is_mentioned: bool
    has_photo: bool
    has_reply_photo: bool
    address_text: str
    raw_text: str
    force_search_query: Optional[str]
    force_image_query: Optional[str]
    force_booru_query: Optional[str]
    force_gpu_query: Optional[str]
    booru_confirmed: bool
    slop: bool
    bot_user: types.User
    is_active: Callable[[], bool] | None = None


async def _handle_media_requests(
    ctx: _MediaContext,
) -> tuple[bool, str, str]:
    """Booru/image search and vision. Returns ``(handled, image_desc, ocr_text)``."""
    message = ctx.message
    bot = ctx.bot
    db = ctx.db
    llm = ctx.llm
    mode = ctx.mode
    safe = ctx.safe
    is_private = ctx.is_private
    is_proactive = ctx.is_proactive
    is_reply_to_bot = ctx.is_reply_to_bot
    is_called_by_name = ctx.is_called_by_name
    is_mentioned = ctx.is_mentioned
    has_photo = ctx.has_photo
    has_reply_photo = ctx.has_reply_photo
    address_text = ctx.address_text
    raw_text = ctx.raw_text
    force_search_query = ctx.force_search_query
    force_image_query = ctx.force_image_query
    force_booru_query = ctx.force_booru_query
    force_gpu_query = ctx.force_gpu_query
    booru_confirmed = ctx.booru_confirmed
    slop = ctx.slop
    bot_user = ctx.bot_user
    is_active = ctx.is_active
    chat = _chat()

    def active() -> bool:
        return is_active is None or bool(is_active())

    infer_media = mode not in (Mode.CODE, Mode.PROMPT) and not (
        force_search_query or force_gpu_query
    )
    # --- 1. Отправка картинок из поиска и Booru/R34 ---
    booru_search_query = force_booru_query
    if (
        not booru_search_query
        and force_image_query
        and re.search(
            r"\b(booru|буру|r34|р34|derpi|дерпи|rule34)\b",
            force_image_query,
            re.IGNORECASE,
        )
    ):
        booru_search_query = force_image_query
        force_image_query = None

    if (
        infer_media
        and not booru_search_query
        and not force_image_query
        and BOORU_REQUEST_PATTERN.search(raw_text)
    ):
        booru_search_query = extract_image_query(raw_text)

    # 1.1 Поиск артов на Booru / R34
    if safe and booru_search_query:
        if active():
            await message.reply(IMAGE_SEARCH_DISABLED)
        return True, "", ""
    if booru_search_query and len(booru_search_query) >= 2:
        needs_confirmation = requires_confirmation(booru_search_query)
        if needs_confirmation and not booru_confirmed:
            if not is_proactive and active():
                await chat.ask_booru_confirmation(
                    message, booru_search_query, **({"slop": True} if slop else {})
                )
            return True, "", ""
        logging.info("Booru search started slop=%s", slop)
        stop_typing = asyncio.Event()
        typing_task = asyncio.create_task(
            chat.keep_typing(bot, message.chat.id, stop_typing)
        )
        failure = (
            "Свежего арта по этим тегам не нашёл. Попробуй уточнить теги через запятую."
        )
        try:
            resolve_tags = bool(
                force_booru_query and not slop and is_r34_command(address_text)
            )
            needs_tags = resolve_tags and r34_needs_tag_resolution(booru_search_query)
            if needs_tags:
                resolved = await resolve_r34_tags(booru_search_query, llm)
                if not resolved:
                    if active():
                        await message.reply(
                            "Не получилось подобрать теги. Попробуй описать арт короче или укажи теги через запятую."
                        )
                    return True, "", ""
                booru_search_query = resolved
            seen = await db.run(Repository.recent_booru_ids, message.chat.id)
            booru_res = await chat.search_and_download_booru_image(
                booru_search_query,
                seen=seen,
                confirmed=booru_confirmed,
                **({"slop": True} if slop else {}),
            )
            if (
                booru_res is None
                and resolve_tags
                and not needs_tags
                and r34_can_retry_with_tags(booru_search_query)
                and (resolved := await resolve_r34_tags(booru_search_query, llm))
            ):
                booru_search_query = resolved
                booru_res = await chat.search_and_download_booru_image(
                    booru_search_query, seen=seen, confirmed=booru_confirmed
                )
            if booru_res:
                img_bytes, _, booru_source, image_id, single_tag = booru_res
                caption_prompt = [
                    {
                        "role": "user",
                        "content": f"Готовый арт из {booru_source}. Тема поиска: {booru_search_query!r}",
                    }
                ]
                caption_text = await llm.generate(
                    caption_prompt, system_prompt=CAPTION_PROMPT
                )
                caption_text, pic_sticker_emoji, pic_has_stk = clean_response(
                    caption_text, Mode.CHAT
                )

                if not caption_text:
                    caption_text = "Держи буру-слоп братан\nЧисто защеку откопал"
                caption_text = caption_text[:380] + (
                    "\n\n" + SINGLE_TAG_HINT if single_tag else ""
                )

                try:
                    if not active():
                        return True, "", ""
                    if await chat.safe_mode(db, message.chat.id):
                        return True, "", ""
                    if not active():
                        return True, "", ""
                    try:
                        await bot.send_photo(
                            message.chat.id,
                            photo=BufferedInputFile(img_bytes, filename="booru.jpg"),
                            caption=html.escape(caption_text),
                            parse_mode="HTML",
                            has_spoiler=needs_confirmation,
                            reply_to_message_id=message.message_id,
                        )
                    except Exception as ex_rep:
                        if not active():
                            return True, "", ""
                        if "message to be replied not found" in str(ex_rep).lower():
                            await bot.send_photo(
                                message.chat.id,
                                photo=BufferedInputFile(
                                    img_bytes, filename="booru.jpg"
                                ),
                                caption=html.escape(caption_text),
                                parse_mode="HTML",
                                has_spoiler=needs_confirmation,
                            )
                        else:
                            raise
                    await db.run(
                        Repository.remember_booru_image, message.chat.id, image_id
                    )
                    if not active():
                        return True, "", ""
                    await db.run(
                        Repository.save_message,
                        message.chat.id,
                        0,
                        message.message_id,
                        bot_user.id,
                        "Саня Пониёб",
                        "assistant",
                        f"[Отправил Booru арт '{booru_search_query}'] {caption_text}",
                    )
                    if not active():
                        return True, "", ""
                    if (
                        not safe
                        and not await chat.safe_mode(db, message.chat.id)
                        and pic_has_stk
                        and chat.automatic_sticker(
                            (
                                await db.run(
                                    Repository.get_chat_reply_settings, message.chat.id
                                )
                            ).sticker_level,
                            1.0,
                        )
                    ):
                        await chat.send_sanya_sticker(
                            bot,
                            message.chat.id,
                            reply_to_id=message.message_id,
                            emoji=pic_sticker_emoji,
                            db=db,
                        )
                    return True, "", ""
                except Exception as e:
                    logging.error("Booru delivery failed: %s", type(e).__name__)
                    failure = "Картинку скачал, но не смог отправить в Telegram. Попробуй ещё раз."
        except BooruUnavailable as exc:
            logging.warning("Booru unavailable stage=%s slop=%s", exc.stage, slop)
            failure = (
                "Нашёл подходящие посты, но не смог скачать картинку. Попробуй чуть позже."
                if exc.stage == "download"
                else "Не удалось получить ответ от источников. Попробуй чуть позже."
            )
        finally:
            stop_typing.set()
            typing_task.cancel()
            await asyncio.gather(typing_task, return_exceptions=True)
        if active():
            await message.reply(failure)
        return True, "", ""

    # 1.2 Обычный поиск картинок
    image_search_query = force_image_query
    if (
        infer_media
        and not image_search_query
        and IMAGE_REQUEST_PATTERN.search(raw_text)
    ):
        image_search_query = extract_image_query(raw_text)

    if image_search_query and len(image_search_query) >= 2:
        if safe:
            if active():
                await message.reply(IMAGE_SEARCH_DISABLED)
            return True, "", ""
        logging.info(
            f"[{message.chat.id}] Поиск картинки по запросу: '{image_search_query}'"
        )
        stop_typing = asyncio.Event()
        typing_task = asyncio.create_task(
            chat.keep_typing(bot, message.chat.id, stop_typing)
        )
        try:
            query_key = pic_query_key(image_search_query)
            history = await db.run(
                Repository.get_pic_history, message.chat.id, query_key
            )
            img_result = await chat.search_and_download_image(
                image_search_query, history=tuple(history)
            )
            if img_result:
                img_bytes, img_url = img_result
                caption_prompt = [
                    {
                        "role": "user",
                        "content": f"Готовая картинка из поиска. Тема поиска: {image_search_query!r}",
                    }
                ]
                caption_text = await llm.generate(
                    caption_prompt, system_prompt=CAPTION_PROMPT
                )
                caption_text, pic_sticker_emoji, pic_has_stk = clean_response(
                    caption_text, Mode.CHAT
                )

                if not caption_text:
                    caption_text = "Держи эту пикчу братан\nЧисто защеку нашел"

                try:
                    try:
                        if not active():
                            return True, "", ""
                        if await chat.safe_mode(db, message.chat.id):
                            return True, "", ""
                        if not active():
                            return True, "", ""
                        await bot.send_photo(
                            message.chat.id,
                            photo=BufferedInputFile(img_bytes, filename="image.jpg"),
                            caption=html.escape(caption_text),
                            parse_mode="HTML",
                            reply_to_message_id=message.message_id,
                        )
                    except Exception as ex_rep:
                        if not active():
                            return True, "", ""
                        if "message to be replied not found" in str(ex_rep).lower():
                            await bot.send_photo(
                                message.chat.id,
                                photo=BufferedInputFile(
                                    img_bytes, filename="image.jpg"
                                ),
                                caption=html.escape(caption_text),
                                parse_mode="HTML",
                            )
                        else:
                            raise
                    await db.run(
                        Repository.remember_pic,
                        message.chat.id,
                        query_key,
                        *pic_identity(img_bytes, img_url),
                    )
                    if not active():
                        return True, "", ""
                    await db.run(
                        Repository.save_message,
                        message.chat.id,
                        0,
                        message.message_id,
                        bot_user.id,
                        "Саня Пониёб",
                        "assistant",
                        f"[Отправил картинку '{image_search_query}'] {caption_text}",
                    )
                    if not active():
                        return True, "", ""
                    # Если модель захотела стикер — отправляем его отдельным стикер-сообщением
                    if (
                        pic_has_stk
                        and not await chat.safe_mode(db, message.chat.id)
                        and chat.automatic_sticker(
                            (
                                await db.run(
                                    Repository.get_chat_reply_settings, message.chat.id
                                )
                            ).sticker_level,
                            1.0,
                        )
                    ):
                        await chat.send_sanya_sticker(
                            bot,
                            message.chat.id,
                            reply_to_id=message.message_id,
                            emoji=pic_sticker_emoji,
                            db=db,
                        )
                    return True, "", ""
                except Exception as e:
                    logging.error(f"Ошибка отправки фото пользователю: {e}")
        finally:
            stop_typing.set()
            typing_task.cancel()
            await asyncio.gather(typing_task, return_exceptions=True)
        if force_image_query:
            if active():
                if img_result:
                    await message.reply("Нашёл картинку, но не смог её отправить.")
                elif history:
                    await message.reply(
                        "Других картинок по этому запросу не нашёл. Попробуй уточнить запрос."
                    )
                else:
                    await message.reply("Картинку по этому запросу не нашёл.")
            return True, "", ""

    # --- 2. Чтение картинок (Vision анализ через moondream) ---
    target_photo = None
    if has_photo:
        target_photo = message.photo[-1]
    elif has_reply_photo and (
        is_reply_to_bot or is_called_by_name or is_mentioned or is_private
    ):
        target_photo = message.reply_to_message.photo[-1]

    image_desc = ""
    ocr_text = ""
    if target_photo:
        try:
            await bot.send_chat_action(message.chat.id, "upload_photo")
            file_io = io.BytesIO()
            await bot.download(target_photo, destination=file_io)
            img_bytes = file_io.getvalue()
            if img_bytes:
                vision, ocr = await asyncio.gather(
                    llm.describe_image(img_bytes),
                    chat.recognize_image_text(img_bytes),
                    return_exceptions=True,
                )
                image_desc = vision if isinstance(vision, str) else ""
                ocr_text = ocr if isinstance(ocr, str) else ""
        except Exception as e:
            logging.error(f"Ошибка vision-анализа фото: {e}")
    return False, image_desc, ocr_text
