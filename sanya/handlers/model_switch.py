"""Owner-only private-chat model switch with an inline menu."""

import logging

from aiogram import F, Router, types
from aiogram.enums import ChatType
from aiogram.exceptions import TelegramAPIError, TelegramBadRequest
from aiogram.filters import Command

from ..config import (
    MODEL_NAME,
    MODEL_OVERRIDE_PATH,
    MODEL_SWITCH_ALLOWED_IDS,
)
from ..llm import Ollama
from .command_args import command_args

PREFIX = "model:"
PANEL_LIMIT = 20


def _size_gb(size: int) -> str:
    return f"{size / 1024**3:.1f} ГБ" if size else "—"


def _resolve_model(argument: str, names: list[str]) -> str | None:
    if argument in names:
        return argument
    matches = [name for name in names if name.split(":", 1)[0] == argument]
    return matches[0] if len(matches) == 1 else None


def _persist(name: str) -> bool:
    try:
        MODEL_OVERRIDE_PATH.parent.mkdir(parents=True, exist_ok=True)
        MODEL_OVERRIDE_PATH.write_text(name, encoding="utf-8")
        return True
    except OSError:
        return False


def _clear_override() -> None:
    try:
        MODEL_OVERRIDE_PATH.unlink(missing_ok=True)
    except OSError:
        pass


def _report(name: str, saved: bool = True) -> str:
    suffix = " Сохранил на перезапуск." if saved else " Не смог сохранить на перезапуск."
    return f"Модель переключена: {name}. Всё ок.{suffix}"


def _panel_text(models: list[dict], current: str) -> str:
    size = next((model["size"] for model in models if model["name"] == current), 0)
    lines = ["Модель Сани", "", f"Текущая: {current}"]
    if size:
        lines.append(f"Размер: {_size_gb(size)}")
    lines.append("")
    lines.append("Выбери модель кнопкой ниже. Выбор запомнится после перезапуска.")
    return "\n".join(lines)


def _panel_keyboard(models: list[dict], current: str) -> types.InlineKeyboardMarkup:
    rows: list[list[types.InlineKeyboardButton]] = []
    row: list[types.InlineKeyboardButton] = []
    for index, model in enumerate(models[:PANEL_LIMIT]):
        name = model["name"]
        label = ("✓ " if name == current else "") + name
        row.append(
            types.InlineKeyboardButton(
                text=label[:60], callback_data=f"{PREFIX}set:{index}"
            )
        )
        if len(row) == 2:
            rows.append(row)
            row = []
    if row:
        rows.append(row)
    rows.append(
        [
            types.InlineKeyboardButton(
                text="← Настройки", callback_data=f"{PREFIX}back"
            ),
            types.InlineKeyboardButton(
                text="Обновить", callback_data=f"{PREFIX}refresh"
            ),
        ]
    )
    rows.append(
        [
            types.InlineKeyboardButton(
                text="Сбросить на .env", callback_data=f"{PREFIX}reset"
            )
        ]
    )
    rows.append(
        [
            types.InlineKeyboardButton(
                text="Закрыть", callback_data=f"{PREFIX}close", style="danger"
            )
        ]
    )
    return types.InlineKeyboardMarkup(inline_keyboard=rows)


async def _fetch_models(llm: Ollama) -> list[dict] | None:
    try:
        return await llm.list_models()
    except Exception as exc:
        logging.warning("Model list request failed: %s", type(exc).__name__)
        return None


async def model_view(llm: Ollama) -> tuple[str, types.InlineKeyboardMarkup | None]:
    models = await _fetch_models(llm)
    if models is None:
        return "Не смог получить список моделей от Ollama.", None
    return _panel_text(models, llm.model), _panel_keyboard(models, llm.model)


async def _edit_panel(message, text: str, keyboard) -> None:
    try:
        await message.edit_text(text, reply_markup=keyboard, parse_mode=None)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


async def cmd_model(message: types.Message, llm: Ollama):
    user_id = message.from_user.id if message.from_user else 0
    if user_id not in MODEL_SWITCH_ALLOWED_IDS:
        await message.reply("Переключение модели только для владельца.")
        return
    if message.chat.type != ChatType.PRIVATE:
        await message.reply("Переключение модели работает только в личке.")
        return

    argument = command_args(message).strip()
    if not argument or argument.casefold() in ("list", "список"):
        text, keyboard = await model_view(llm)
        await message.reply(text, reply_markup=keyboard)
        return

    if argument.casefold() in ("default", "reset", "сброс", "умолчание"):
        llm.set_model(MODEL_NAME)
        _clear_override()
        await message.reply(f"Вернул модель по умолчанию: {MODEL_NAME}. Всё ок.")
        return

    models = await _fetch_models(llm)
    if models is None:
        await message.reply("Не смог получить список моделей от Ollama.")
        return
    resolved = _resolve_model(argument, [model["name"] for model in models])
    if not resolved:
        await message.reply("Нет такой модели. /model — список доступных.")
        return

    llm.set_model(resolved)
    saved = _persist(resolved)
    await message.reply(_report(resolved, saved))


async def cb_model(query: types.CallbackQuery, llm: Ollama, db=None):
    message = query.message
    user_id = query.from_user.id if query.from_user else 0
    if (
        user_id not in MODEL_SWITCH_ALLOWED_IDS
        or message is None
        or getattr(getattr(message, "chat", None), "type", None) != ChatType.PRIVATE
    ):
        await query.answer("Переключение модели только для владельца.", show_alert=True)
        return

    data = (query.data or "").removeprefix(PREFIX)

    if data == "close":
        try:
            if await message.delete():
                await query.answer()
                return
        except TelegramAPIError:
            pass
        await query.answer()

    elif data == "back":
        if db is None:
            await query.answer("Открой /settings заново", show_alert=True)
            return
        from .reply_style import edit_panel, settings_view

        await query.answer()
        await edit_panel(message, *await settings_view(db, message.chat.id, "all"))

    elif data == "refresh":
        text, keyboard = await model_view(llm)
        await query.answer()
        await _edit_panel(message, text, keyboard)

    elif data == "reset":
        llm.set_model(MODEL_NAME)
        _clear_override()
        await query.answer(
            f"Вернул модель по умолчанию: {MODEL_NAME}. Всё ок.", show_alert=True
        )
        text, keyboard = await model_view(llm)
        await _edit_panel(message, text, keyboard)

    elif data.startswith("set:"):
        raw_index = data.removeprefix("set:")
        if not (raw_index.isascii() and raw_index.isdecimal() and len(raw_index) <= 3):
            await query.answer("Кнопка устарела")
            return
        models = await _fetch_models(llm)
        if models is None:
            await query.answer(
                "Не смог получить список моделей от Ollama.", show_alert=True
            )
            return
        index = int(raw_index)
        if index >= len(models):
            await query.answer("Список моделей обновился, открой /model", show_alert=True)
            return
        name = models[index]["name"]
        llm.set_model(name)
        saved = _persist(name)
        await query.answer(_report(name, saved), show_alert=True)
        text, keyboard = await model_view(llm)
        await _edit_panel(message, text, keyboard)

    else:
        await query.answer("Кнопка устарела")


def make_router() -> Router:
    router = Router(name="model")
    router.message.register(cmd_model, Command("model", "модель"))
    router.callback_query.register(cb_model, F.data.startswith(PREFIX))
    return router
