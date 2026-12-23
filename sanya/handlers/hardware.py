from aiogram import Router, types
from aiogram.filters import Command

from ..database import Database
from ..lore import CONFIRMED_HARDWARE, INITIAL_KENTS_PROFILES, KENT_ALIASES
from ..repository import Repository
from ..services.queue import RequestQueue
from .access import resolve_target_user
from .command_args import command_args
from .media import enqueue_command


async def _reply_self_hardware(message: types.Message, db: Database, user_id: int):
    rows = await db.run(
        Repository.get_self_facts, message.chat.id, user_id, 100
    )
    facts = [
        row["fact_text"]
        for row in rows
        if row["fact_key"].rsplit(":", 1)[-1]
        in {"hardware_cpu", "hardware_gpu", "hardware_platform", "device"}
    ]
    own = message.from_user is not None and message.from_user.id == user_id
    prefix = "С твоих слов в этом чате:" if own else "С его слов в этом чате:"
    await message.reply(
        prefix + "\n" + "\n".join(facts)
        if facts
        else (
            "Ты мне ещё не хвастался своим хламом. Напиши в группе, например: «У меня RTX 3070»."
            if own
            else "Он ещё не рассказывал про своё железо в этом чате."
        )
    )


async def cmd_hardware(message: types.Message, db: Database):
    args = command_args(message)
    if not args:
        reply = getattr(message, "reply_to_message", None)
        reply_user = getattr(reply, "from_user", None) if reply else None
        author_id = message.from_user.id if message.from_user else None
        if reply_user is not None and reply_user.id != author_id:
            uid = reply_user.id
            if uid in CONFIRMED_HARDWARE or uid in INITIAL_KENTS_PROFILES:
                await message.reply(
                    CONFIRMED_HARDWARE.get(
                        uid, "Подтверждённого конфига у этого кента нет."
                    )
                )
                return
            await _reply_self_hardware(message, db, uid)
            return
        if not message.from_user:
            return
        await _reply_self_hardware(message, db, message.from_user.id)
        return
    key = " ".join(args.casefold().split())
    matches = {
        uid
        for uid, aliases in KENT_ALIASES.items()
        if key
        in {" ".join(alias.casefold().split()) for alias in aliases}
    }
    first_token = args.split(maxsplit=1)[0]
    if first_token.startswith("@") or (
        first_token.isascii() and first_token.isdecimal()
    ):
        uid, _, remaining, error = await resolve_target_user(
            db, message, args, allow_kent_aliases=True
        )
        if error or remaining:
            await message.reply(error or "Укажи одного кента.")
            return
    else:
        if len(matches) > 1:
            await message.reply("Уточни, какой кент имеется в виду.")
            return
        uid = next(iter(matches)) if matches else None
    if uid not in INITIAL_KENTS_PROFILES:
        await message.reply("Не нашёл кента с таким именем в базовом лоре.")
        return
    await message.reply(
        CONFIRMED_HARDWARE.get(uid, "Подтверждённого конфига у этого кента нет.")
    )


async def cmd_gpu_review(message: types.Message, requests: RequestQueue):
    model = " ".join(command_args(message).split())
    if not model:
        await message.reply("Укажи модель видеокарты, например: /оцени RTX 3070")
        return
    if len(model) > 100:
        await message.reply("Слишком длинный запрос — укажи модель до 100 символов.")
        return
    await enqueue_command(message, requests, force_gpu_query=model)


def make_router() -> Router:
    router = Router(name=__name__)
    router.message.register(cmd_hardware, Command("hardware", "железо", "сетап"))
    router.message.register(cmd_gpu_review, Command("оцени", "price", "барыга"))
    return router
