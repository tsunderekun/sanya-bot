"""Owner-only private-chat model switch."""

from aiogram import Router, types
from aiogram.enums import ChatType
from aiogram.filters import Command

from ..config import (
    MODEL_NAME,
    MODEL_OVERRIDE_PATH,
    MODEL_SWITCH_ALLOWED_IDS,
)
from ..llm import Ollama
from .command_args import command_args


def _size_gb(size: int) -> str:
    return f"{size / 1024**3:.1f} ГБ" if size else "—"


def _resolve_model(argument: str, names: list[str]) -> str | None:
    if argument in names:
        return argument
    matches = [name for name in names if name.split(":", 1)[0] == argument]
    return matches[0] if len(matches) == 1 else None


async def cmd_model(message: types.Message, llm: Ollama):
    user_id = message.from_user.id if message.from_user else 0
    if user_id not in MODEL_SWITCH_ALLOWED_IDS:
        await message.reply("Переключение модели только для владельца.")
        return
    if message.chat.type != ChatType.PRIVATE:
        await message.reply("Переключение модели работает только в личке.")
        return

    try:
        models = await llm.list_models()
    except Exception:
        await message.reply("Не смог получить список моделей от Ollama.")
        return
    names = [model["name"] for model in models]

    argument = command_args(message).strip()
    if not argument or argument.casefold() in ("list", "список"):
        lines = ["Модели:"]
        for model in models[:25]:
            mark = " ← текущая" if model["name"] == llm.model else ""
            lines.append(f"• {model['name']} — {_size_gb(model['size'])}{mark}")
        lines.append("")
        lines.append("/model <имя> — переключить")
        lines.append("/model default — вернуть модель из .env")
        await message.reply("\n".join(lines))
        return

    if argument.casefold() in ("default", "reset", "сброс", "умолчание"):
        llm.set_model(MODEL_NAME)
        try:
            MODEL_OVERRIDE_PATH.unlink(missing_ok=True)
        except OSError:
            pass
        await message.reply(f"Вернул модель по умолчанию: {MODEL_NAME}. Всё ок.")
        return

    resolved = _resolve_model(argument, names)
    if not resolved:
        await message.reply("Нет такой модели. /model — список доступных.")
        return

    llm.set_model(resolved)
    saved = True
    try:
        MODEL_OVERRIDE_PATH.parent.mkdir(parents=True, exist_ok=True)
        MODEL_OVERRIDE_PATH.write_text(resolved, encoding="utf-8")
    except OSError:
        saved = False
    suffix = " Сохранил на перезапуск." if saved else " Не смог сохранить на перезапуск."
    await message.reply(f"Модель переключена: {resolved}. Всё ок.{suffix}")


def make_router() -> Router:
    router = Router(name="model")
    router.message.register(cmd_model, Command("model", "модель"))
    return router
