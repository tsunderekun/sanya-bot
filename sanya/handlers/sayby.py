"""Owner-only test command: answer on behalf of a tagged chat member."""

import html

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
        text = (
            message.reply_to_message.text
            or message.reply_to_message.caption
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
    raw = await llm.generate(
        [{"role": "user", "content": text}],
        system_prompt=_system_prompt(profile, examples),
        short_answer=True,
    )
    answer, _, _ = clean_response(raw, Mode.CHAT)
    if not answer:
        await message.reply("Не получилось ответить от его имени.")
        return

    display = html.escape(
        profile["first_name"] or profile["user_name"] or target_name or "Кент"
    )
    mention = f'<a href="tg://user?id={target_id}">{display}</a>'
    await message.reply(
        f"{mention}: {html.escape(answer)}",
        parse_mode="HTML",
    )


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
        text = (
            message.reply_to_message.text
            or message.reply_to_message.caption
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
    raw = await llm.generate(
        [{"role": "user", "content": text}],
        system_prompt=system,
        is_detailed_request=mode is Mode.DETAIL,
    )
    answer, _, _ = clean_response(raw, mode)
    if not answer:
        await message.reply("Не получилось ответить от лица Сани.")
        return
    await send_burst_messages(
        bot,
        message.chat.id,
        message.message_id,
        answer,
        is_detailed=mode is Mode.DETAIL,
    )


def make_router() -> Router:
    router = Router(name="sayby")
    router.message.register(cmd_sayby, Command("sayby", "сказатьот"))
    router.message.register(cmd_askby, Command("askby", "спроситьот"))
    return router
