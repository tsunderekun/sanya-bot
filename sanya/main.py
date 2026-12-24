import asyncio
import logging
import os
from functools import partial
from pathlib import Path

import httpx
from aiogram import Bot, Dispatcher
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.types import (
    BotCommand,
    BotCommandScopeAllChatAdministrators,
    BotCommandScopeAllGroupChats,
    BotCommandScopeAllPrivateChats,
    BotCommandScopeDefault,
)

from .config import (
    BOT_TOKEN,
    DB_PATH,
    ENABLE_WEB_SEARCH,
    HISTORY_KEEP_LAST,
    HISTORY_RETENTION_DAYS,
    MAX_CONTEXT_CHARS,
    MAX_HISTORY,
    MODEL_NAME,
    MODEL_OVERRIDE_PATH,
    OPENAI_BASE_URL,
    PIPER_MODEL_PATH,
    PROCESSED_MESSAGES_TTL_DAYS,
    SEARCH_ENGINE,
    SEARXNG_URL,
    TELEGRAM_PROXY,
)
from .database import Database
from .handlers import (
    basic,
    chat,
    hardware,
    help_pages,
    idempotency,
    kent_block,
    media,
    memes,
    memory,
    mention_all,
    model_switch,
    sayby,
    stickers,
)
from .llm import Ollama
from .repository import Repository
from .services.chat import process_chat_message
from .services.image_generation import FluxClient, ImageGeneration
from .services.queue import (
    QUEUED_REQUEST_MAX_AGE_HOURS,
    QUEUED_REQUESTS_KEEP_DAYS,
    RequestQueue,
)
from .services.retention import prune_all_chats
from .services.search import lookup_search_evidence
from .services.stickers import sync_sticker_packs
from .services.voice import PiperVoiceReplies

SHUTDOWN_DRAIN_TIMEOUT_SECONDS = 30.0


def build_dispatcher() -> Dispatcher:
    dp = Dispatcher()
    dp.message.outer_middleware(idempotency.IdempotencyMiddleware())
    dp.message.outer_middleware(kent_block.KentBlockMiddleware())
    dp.callback_query.outer_middleware(kent_block.KentBlockMiddleware())
    dp.include_routers(
        kent_block.make_router(),
        basic.make_router(),
        help_pages.make_router(),
        memory.make_router(),
        media.make_router(),
        memes.make_router(),
        hardware.make_router(),
        stickers.make_router(),
        mention_all.make_router(),
        model_switch.make_router(),
        sayby.make_router(),
        chat.make_router(),
    )
    return dp


async def _db_maintenance(db: Database) -> None:
    """Drop stale processed marks even if the bot never restarts."""
    while True:
        try:
            removed = await db.run(
                Repository.prune_processed_messages, PROCESSED_MESSAGES_TTL_DAYS
            )
            if removed:
                logging.info("Обслуживание SQLite: снято %s старых отметок", removed)
            # Зависшие активные задания старше суток дальше не переигрываем.
            await db.run(
                Repository.cancel_expired_queued_requests,
                QUEUED_REQUEST_MAX_AGE_HOURS,
            )
            pruned = await db.run(
                Repository.prune_queued_requests, QUEUED_REQUESTS_KEEP_DAYS
            )
            if pruned:
                logging.info(
                    "Обслуживание SQLite: удалено %s старых заданий очереди", pruned
                )
        except Exception:
            logging.exception("Обслуживание SQLite не удалось")
        try:
            removed_messages = await db.run(
                prune_all_chats,
                keep_last=HISTORY_KEEP_LAST,
                retention_days=HISTORY_RETENTION_DAYS,
            )
            if removed_messages:
                logging.info(
                    "Обслуживание SQLite: удалено %s старых сообщений истории",
                    removed_messages,
                )
        except Exception:
            logging.exception("Не удалось почистить старую историю сообщений")
        await asyncio.sleep(6 * 3600)


async def main():
    if not BOT_TOKEN or BOT_TOKEN.startswith("1234567890"):
        print("\n[!] ОШИБКА: Задай TELEGRAM_BOT_TOKEN в файле .env!\n")
        return

    logging.basicConfig(
        level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s"
    )
    # Rule34 authenticates in the query string; HTTPX's request log includes it.
    logging.getLogger("httpx").setLevel(logging.WARNING)
    logging.getLogger("httpcore").setLevel(logging.WARNING)
    if os.getenv("LOG_OLLAMA_THINKING", "").lower() in ("1", "true", "yes"):
        logging.getLogger("sanya.thinking").setLevel(logging.DEBUG)
    session = AiohttpSession(proxy=TELEGRAM_PROXY or None)
    if TELEGRAM_PROXY:
        print(
            f"[*] Используется прокси для Telegram: {TELEGRAM_PROXY.split('@')[-1] if '@' in TELEGRAM_PROXY else TELEGRAM_PROXY}"
        )

    bot = Bot(token=BOT_TOKEN, session=session)
    print(
        f"[*] Бот запущен! Подключение к LLM: {OPENAI_BASE_URL} (модель: {MODEL_NAME})"
    )
    print(
        f"[*] Веб-поиск активен: {ENABLE_WEB_SEARCH} (движок: {SEARCH_ENGINE}, searxng: {SEARXNG_URL})"
    )
    print(
        f"[*] Постоянная память SQLite: {DB_PATH} (лимит контекста: {MAX_HISTORY} сообщений / {MAX_CONTEXT_CHARS} симв.)"
    )

    async with (
        session,
        Database(DB_PATH) as db,
        httpx.AsyncClient(trust_env=False) as client,
    ):
        await register_commands(bot)
        try:
            await db.run(
                Repository.prune_processed_messages, PROCESSED_MESSAGES_TTL_DAYS
            )
            # Pending marks belong to queue items lost with the previous process.
            await db.run(Repository.clear_pending_processed_messages)
            await db.run(Repository.prune_queued_requests, QUEUED_REQUESTS_KEEP_DAYS)
        except Exception:
            logging.exception("Не удалось почистить старые задания очереди")
        llm = Ollama(client)
        try:
            override = MODEL_OVERRIDE_PATH.read_text(encoding="utf-8").strip()
        except (OSError, UnicodeError):
            override = ""
        if override:
            try:
                names = {item["name"] for item in await llm.list_models()}
                if names and override not in names:
                    logging.warning(
                        "model_override %r отсутствует в Ollama; игнорирую", override
                    )
                    override = ""
            except Exception as exc:
                logging.warning(
                    "Не удалось проверить model_override: %s", type(exc).__name__
                )
        if override:
            llm.set_model(override)
        image_generation = None
        if os.getenv("IMAGE_GENERATION_ENABLED", "") == "1":
            try:
                flux = FluxClient(
                    client,
                    os.getenv("CLOUDFLARE_ACCOUNT_ID", "").strip(),
                    os.getenv("CLOUDFLARE_API_TOKEN", "").strip(),
                )
                image_generation = ImageGeneration(flux, db, llm)
            except ValueError:
                logging.warning("Image generation disabled: invalid Workers AI configuration")
        requests = RequestQueue(
            search=lookup_search_evidence if ENABLE_WEB_SEARCH else None,
            db=db,
        )
        meme_precache = memes.MemePrecache()
        voice = PiperVoiceReplies(Path(PIPER_MODEL_PATH)) if PIPER_MODEL_PATH else None
        if voice is not None and not voice.available:
            logging.warning(
                "Голосовые отключены: нет piper/onnxruntime/ffmpeg или файла модели"
            )
            voice = None
        process = partial(process_chat_message, bot=bot, db=db, llm=llm, voice=voice)
        worker = asyncio.create_task(requests.work(process))
        # Восстановленные задания должны встать в очередь до приёма новых.
        try:
            await requests.restore(bot)
        except Exception:
            logging.exception("Не удалось восстановить очередь запросов")
        sync = asyncio.create_task(sync_sticker_packs(bot, db))
        maintenance = asyncio.create_task(_db_maintenance(db))
        try:
            await build_dispatcher().start_polling(
                bot,
                close_bot_session=False,
                handle_as_tasks=False,
                db=db,
                llm=llm,
                requests=requests,
                meme_precache=meme_precache,
                image_generation=image_generation,
            )
        finally:
            if not await requests.drain(timeout=SHUTDOWN_DRAIN_TIMEOUT_SECONDS):
                logging.warning(
                    "Очередь не успела опустеть за %s с", SHUTDOWN_DRAIN_TIMEOUT_SECONDS
                )
            await asyncio.gather(
                mention_all.wait_pending(SHUTDOWN_DRAIN_TIMEOUT_SECONDS),
                sayby.wait_pending(SHUTDOWN_DRAIN_TIMEOUT_SECONDS),
                return_exceptions=True,
            )
            await requests.flush_persist()
            worker.cancel()
            sync.cancel()
            maintenance.cancel()
            if image_generation is not None:
                await image_generation.close()
            await asyncio.gather(
                worker,
                sync,
                maintenance,
                requests.close(),
                meme_precache.close(),
                return_exceptions=True,
            )


async def register_commands(bot: Bot):
    commands = {
        command.command: command
        for command in [
            BotCommand(command="help", description="Все команды и гайд по лору"),
            BotCommand(
                command="all", description="Позвать участников группы (админ)"
            ),
            BotCommand(
                command="allme",
                description="Разрешить/запретить тег в /all",
            ),
            BotCommand(command="settings", description="Настройки чата с кнопками"),
            BotCommand(
                command="dict",
                description="Словарь конфы: посмотреть, добавить, удалить",
            ),
            BotCommand(command="pic", description="Найти картинку"),
            BotCommand(command="meme", description="Случайный канальный мем"),
            BotCommand(command="booru", description="Поиск артов Booru / R34"),
            BotCommand(command="slop", description="Поиск артов на AIBooru"),
            BotCommand(command="code", description="Написать код по задаче"),
            BotCommand(command="prompt", description="Написать промпт для картинки"),
            BotCommand(command="promptidea", description="Предложить идею для промпта"),
            BotCommand(
                command="facts", description="Посмотреть свои сохранённые факты"
            ),
            BotCommand(
                command="clear",
                description="Очистить историю чата (в группе — админ)",
            ),
            BotCommand(command="forgetme", description="Очистить данные из базы"),
            BotCommand(
                command="setkent",
                description="Добавить/глянуть факты о кенте (админ)",
            ),
            BotCommand(
                command="setchat", description="Добавить/глянуть лор конфы (админ)"
            ),
            BotCommand(command="blockkent", description="Отключить ответы участнику"),
            BotCommand(command="unblockkent", description="Вернуть ответы участнику"),
        ]
    }
    common = (
        "help",
        "pic",
        "meme",
        "code",
        "prompt",
        "promptidea",
        "booru",
        "slop",
    )
    group = (
        "help",
        "all",
        "allme",
        "meme",
        "pic",
        "code",
        "prompt",
        "promptidea",
        "settings",
        "dict",
    )
    menus = (
        (BotCommandScopeDefault(), common),
        (BotCommandScopeAllPrivateChats(), (*common, "settings", "facts", "forgetme")),
        (BotCommandScopeAllGroupChats(), group),
        (
            BotCommandScopeAllChatAdministrators(),
            (*group, "setchat", "setkent", "clear", "blockkent", "unblockkent"),
        ),
    )
    for scope, names in menus:
        try:
            await bot.set_my_commands([commands[name] for name in names], scope=scope)
        except Exception as exc:
            logging.warning(
                "Не удалось зарегистрировать меню %s: %s",
                scope.type,
                type(exc).__name__,
            )
