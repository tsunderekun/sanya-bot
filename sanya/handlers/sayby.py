"""Owner-only test command: answer on behalf of a tagged chat member."""

import asyncio
import html
import logging

from aiogram import Router, types
from aiogram.filters import Command

from ..config import SAYBY_ALLOWED_IDS
from ..database import Database
from ..intent import Mode, classify_intent
from ..llm import Ollama
from ..prompts import build_system_prompt
from ..repository import Repository
from ..services.render import clean_response
from ..services.telegram import send_burst_messages
from .access import resolve_target_user
from .command_args import command_args

log = logging.getLogger(__name__)
_SAY_FAILURE = "Не получилось ответить от его имени."
_ASK_FAILURE = "Не получилось ответить от лица Сани."
_background_tasks: set[asyncio.Task] = set()


def _forget_task(task: asyncio.Task) -> None:
    _background_tasks.discard(task)
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        log.error(
            "sayby background task failed: %s", type(error).__name__, exc_info=error
        )


def _spawn(coro) -> asyncio.Task:
    """Run the slow generation away from the update handler's critical path."""
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_forget_task)
    return task


async def wait_pending(timeout: float | None = None) -> None:
    """Wait for every background /sayby and /askby reply (tests, shutdown)."""
    while _background_tasks:
        tasks = tuple(_background_tasks)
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
            "sayby reply delivery failed chat_id=%s error=%s",
            getattr(message.chat, "id", 0),
            type(exc).__name__,
        )
        return False
    return True


def _system_prompt(profile, examples=()) -> str:
    name = profile["first_name"] or profile["user_name"] or "Кент"
    username = profile["user_name"]
    handle = f" (@{username})" if username else ""
    notes = (profile["persona_notes"] or "").strip()
    lore = notes[:1200] if notes else "Заметок нет."
    prompt = (
        f"Ты не Саня и не бот. Ты {name}{handle}, участник этой конфы. "
        "Ответь от его имени, как он сам, на сообщение ниже. "
        "Сохрани его манеру по лору, не говори от лица Сани. "
        "Не упоминай, что ты ИИ, бот или играешь роль. "
        "Не выдумывай факты, которых нет в лоре. "
        f"Лор: {lore}"
    )
    if examples:
        prompt += " Примеры его реплик (только стиль, не факты): " + " | ".join(
            example[:160] for example in examples
        )
    return prompt


async def cmd_sayby(message: types.Message, db: Database, llm: Ollama):
    user_id = message.from_user.id if message.from_user else 0
    if user_id not in SAYBY_ALLOWED_IDS:
        await message.reply("Этот режим только для тестов владельца.")
        return

    target_id, target_name, remaining, error = await resolve_target_user(
        db, message, command_args(message), allow_kent_aliases=True
    )
    if error:
        await message.reply(error)
        return
    if not target_id:
        await message.reply("Кого озвучить? /sayby @кент текст")
        return

    text = remaining.strip()
    if not text and message.reply_to_message:
        reply_author = getattr(message.reply_to_message, "from_user", None)
        if reply_author is None or reply_author.id == target_id:
            text = (
                getattr(message.reply_to_message, "text", None)
                or getattr(message.reply_to_message, "caption", None)
                or ""
            ).strip()
    if not text:
        await message.reply("Что сказать от его имени? /sayby @кент текст")
        return

    profile = await db.run(Repository.get_user_profile, target_id)
    if not profile:
        await message.reply("Не знаю такого кента — нет профиля в базе.")
        return

    examples = await db.run(
        Repository.get_user_recent_messages, message.chat.id, target_id, 5
    )
    _spawn(
        _say_as_kent(message, llm, profile, examples, text, target_id, target_name)
    )


async def _say_as_kent(message, llm, profile, examples, text, target_id, target_name):
    """Background half of /sayby: generate, then deliver exactly one reply."""
    answer = ""
    try:
        raw = await llm.generate(
            [{"role": "user", "content": text}],
            system_prompt=_system_prompt(profile, examples),
            short_answer=True,
        )
    except Exception as exc:
        log.error(
            "sayby generation failed chat_id=%s error=%s",
            getattr(message.chat, "id", 0),
            type(exc).__name__,
            exc_info=exc,
        )
    else:
        answer, _, _ = clean_response(raw, Mode.CHAT)
    if not answer:
        await _reply_once(message, _SAY_FAILURE)
        return

    display = html.escape(
        profile["first_name"] or profile["user_name"] or target_name or "Кент"
    )
    mention = f'<a href="tg://user?id={target_id}">{display}</a>'
    if not await _reply_once(
        message,
        f"{mention}: {html.escape(answer)}",
        parse_mode="HTML",
    ):
        await _reply_once(message, _SAY_FAILURE)


async def cmd_askby(message: types.Message, bot, db: Database, llm: Ollama):
    """Owner-only test: address Sanya as if the tagged member wrote the message."""
    user_id = message.from_user.id if message.from_user else 0
    if user_id not in SAYBY_ALLOWED_IDS:
        await message.reply("Этот режим только для тестов владельца.")
        return

    target_id, target_name, remaining, error = await resolve_target_user(
        db, message, command_args(message), allow_kent_aliases=True
    )
    if error:
        await message.reply(error)
        return
    if not target_id:
        await message.reply("От чьего имени писать? /askby @кент текст")
        return

    text = remaining.strip()
    if not text and message.reply_to_message:
        reply_author = getattr(message.reply_to_message, "from_user", None)
        if reply_author is None or reply_author.id == target_id:
            text = (
                getattr(message.reply_to_message, "text", None)
                or getattr(message.reply_to_message, "caption", None)
                or ""
            ).strip()
    if not text:
        await message.reply("Что спросить от его имени? /askby @кент текст")
        return

    profile = await db.run(Repository.get_user_profile, target_id)
    if not profile:
        await message.reply("Не знаю такого кента — нет профиля в базе.")
        return

    name = profile["first_name"] or profile["user_name"] or target_name or "Кент"
    username = profile["user_name"]
    handle = f" (@{username})" if username else ""
    notes = (profile["persona_notes"] or "").strip()
    lore = notes[:1200] if notes else "Заметок нет."
    directive = (
        f"Сейчас с тобой говорит {name}{handle}, участник конфы, а не владелец. "
        "Ответь ему как Саня, от своего лица; не говори от его имени. "
        f"Его лор: {lore}"
    )
    mode = classify_intent(text)
    if mode in (Mode.CODE, Mode.PROMPT):
        mode = Mode.CHAT
    system = build_system_prompt(mode, text, directive)
    _spawn(_ask_as_sanya(message, bot, llm, system, text, mode))


async def _ask_as_sanya(message, bot, llm, system, text, mode):
    """Background half of /askby: generate and deliver Sanya's answer."""
    answer = ""
    try:
        raw = await llm.generate(
            [{"role": "user", "content": text}],
            system_prompt=system,
            is_detailed_request=mode is Mode.DETAIL,
        )
    except Exception as exc:
        log.error(
            "askby generation failed chat_id=%s error=%s",
            getattr(message.chat, "id", 0),
            type(exc).__name__,
            exc_info=exc,
        )
    else:
        answer, _, _ = clean_response(raw, mode)
    if not answer:
        await _reply_once(message, _ASK_FAILURE)
        return
    try:
        await send_burst_messages(
            bot,
            message.chat.id,
            message.message_id,
            answer,
            is_detailed=mode is Mode.DETAIL,
        )
    except Exception as exc:
        log.warning(
            "askby delivery failed chat_id=%s error=%s",
            getattr(message.chat, "id", 0),
            type(exc).__name__,
        )
        await _reply_once(message, _ASK_FAILURE)


def make_router() -> Router:
    router = Router(name="sayby")
    router.message.register(cmd_sayby, Command("sayby", "сказатьот"))
    router.message.register(cmd_askby, Command("askby", "спроситьот"))
    return router
