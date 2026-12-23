import asyncio
import json
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from time import monotonic
from typing import TYPE_CHECKING

from aiogram.types import Message

from ..config import ADMIN_IDS, MAX_QUEUE_SIZE, USER_COOLDOWN_SECONDS
from ..intent import OS_COMMAND_REQUEST_PATTERN, PROMPT_INJECTION_PATTERN, Mode
from ..repository import Repository
from .search import SearchEvidence

if TYPE_CHECKING:
    from aiogram import Bot

logger = logging.getLogger(__name__)

# Задания старше этого возраста не переигрываются после рестарта.
QUEUED_REQUEST_MAX_AGE_HOURS = 24
# Сколько хранить завершённые задания (done/failed/cancelled).
QUEUED_REQUESTS_KEEP_DAYS = 7
# Сколько ждать места в очереди при восстановлении заданий после рестарта.
RESTORE_QUEUE_WAIT_SECONDS = 30.0
# Виды вложений, которые нельзя восстановить без живого апдейта Telegram.
MEDIA_ATTACHMENTS = ("photo", "sticker", "voice")


@dataclass(slots=True)
class RestoredUser:
    """Минимальная замена ``aiogram.types.User`` для восстановленного задания."""

    id: int
    username: str | None = None
    first_name: str | None = None
    is_bot: bool = False


@dataclass(slots=True)
class RestoredChat:
    """Минимальная замена ``aiogram.types.Chat``."""

    id: int
    type: str = "private"
    title: str = ""


@dataclass(slots=True)
class RestoredMessage:
    """Замена ``aiogram.types.Message`` для задания, поднятого из БД.

    Хранит только текст и метаданные: медиа после рестарта не переигрываются.
    """

    bot: "Bot"
    chat: RestoredChat
    message_id: int
    from_user: RestoredUser | None = None
    text: str | None = None
    caption: str | None = None
    photo: object | None = None
    sticker: object | None = None
    voice: object | None = None
    sender_chat: object | None = None
    reply_to_message: "RestoredMessage | None" = None

    async def reply(self, text, **kwargs):
        if "reply_to_message_id" not in kwargs:
            kwargs["reply_to_message_id"] = self.message_id
        return await self.bot.send_message(self.chat.id, text, **kwargs)

    async def answer(self, text, **kwargs):
        return await self.bot.send_message(self.chat.id, text, **kwargs)

    async def react(self, reaction, **kwargs):
        return await self.bot.set_message_reaction(
            chat_id=self.chat.id,
            message_id=self.message_id,
            reaction=reaction,
            **kwargs,
        )


def _user_payload(user) -> dict | None:
    if user is None:
        return None
    return {
        "id": int(getattr(user, "id", 0) or 0),
        "username": getattr(user, "username", None),
        "first_name": getattr(user, "first_name", None),
    }


def _media_attachment(message) -> str | None:
    for name in MEDIA_ATTACHMENTS:
        if getattr(message, name, None):
            return name
    return None


def _message_payload(message) -> dict:
    """Метаданные сообщения, достаточные для восстановления обработки."""
    reply = getattr(message, "reply_to_message", None)
    reply_payload = None
    if reply is not None:
        reply_payload = {
            "message_id": int(getattr(reply, "message_id", 0) or 0),
            "text": getattr(reply, "text", None),
            "caption": getattr(reply, "caption", None),
            "media": _media_attachment(reply),
            "from": _user_payload(getattr(reply, "from_user", None)),
        }
    chat = getattr(message, "chat", None)
    return {
        "message_id": int(getattr(message, "message_id", 0) or 0),
        "chat": {
            "id": int(getattr(chat, "id", 0) or 0),
            "type": str(getattr(chat, "type", "") or "private"),
            "title": getattr(chat, "title", "") or "",
        },
        "author": _user_payload(getattr(message, "from_user", None)),
        "text": getattr(message, "text", None),
        "caption": getattr(message, "caption", None),
        "media": _media_attachment(message),
        "reply_to": reply_payload,
        "kwargs": {},
    }


def _request_payload(request: "Request") -> dict | None:
    """JSON-совместимый payload задания; None если восстановить нечего."""
    payload = _message_payload(request.message)
    if not payload["chat"]["id"] or not payload["message_id"]:
        return None
    if payload["author"] is None:
        return None
    generation = request.force_generation
    options = {
        "force_search_query": request.force_search_query,
        "force_image_query": request.force_image_query,
        "force_booru_query": request.force_booru_query,
        "is_proactive": request.is_proactive,
        "force_gpu_query": request.force_gpu_query,
        "booru_confirmed": request.booru_confirmed,
        "slop": request.slop,
        "force_generation": (
            [generation[0].value, generation[1]] if generation else None
        ),
        "prompt_idea": request.prompt_idea,
        "custom_trigger": request.custom_trigger,
    }
    payload["kwargs"] = {key: value for key, value in options.items() if value}
    return payload


def _restored_user(data) -> RestoredUser | None:
    if not isinstance(data, dict):
        return None
    return RestoredUser(
        id=int(data.get("id") or 0),
        username=data.get("username"),
        first_name=data.get("first_name"),
    )


def _restored_mode_pair(value) -> tuple[Mode, str] | None:
    if not isinstance(value, (list, tuple)) or len(value) != 2:
        return None
    try:
        mode = Mode(value[0])
    except (TypeError, ValueError):
        return None
    return mode, str(value[1])


def _restored_message(payload: dict, bot: "Bot") -> RestoredMessage | None:
    chat = payload.get("chat")
    author = _restored_user(payload.get("author"))
    if not isinstance(chat, dict) or author is None:
        return None
    chat_id = int(chat.get("id") or 0)
    message_id = int(payload.get("message_id") or 0)
    if not chat_id or not message_id:
        return None
    message = RestoredMessage(
        bot=bot,
        chat=RestoredChat(
            id=chat_id,
            type=str(chat.get("type") or "private"),
            title=chat.get("title") or "",
        ),
        message_id=message_id,
        from_user=author,
        text=payload.get("text"),
        caption=payload.get("caption"),
    )
    reply = payload.get("reply_to")
    if isinstance(reply, dict):
        message.reply_to_message = RestoredMessage(
            bot=bot,
            chat=message.chat,
            message_id=int(reply.get("message_id") or 0),
            from_user=_restored_user(reply.get("from")),
            text=reply.get("text"),
            caption=reply.get("caption"),
        )
    return message


def _payload_has_media(payload: dict) -> bool:
    reply = payload.get("reply_to")
    return bool(payload.get("media")) or bool(
        isinstance(reply, dict) and reply.get("media")
    )


def _identifiers(message) -> tuple[int, int] | None:
    """``(chat_id, message_id)`` сообщения, если их можно сохранить в БД."""
    chat_id = getattr(getattr(message, "chat", None), "id", None)
    message_id = getattr(message, "message_id", None)
    if chat_id is None or not message_id:
        return None
    return int(chat_id), int(message_id)


class EnqueueResult(Enum):
    ACCEPTED = "accepted"
    FULL = "full"
    COOLDOWN = "cooldown"
    NO_AUTHOR = "no_author"
    PERSIST_FAILED = "persist_failed"

    def rejection_message(self) -> str | None:
        return {
            EnqueueResult.FULL: "Бот сейчас занят: очередь заполнена. Попробуй чуть позже.",
            EnqueueResult.COOLDOWN: "Слишком частые запросы. Подожди немного и повтори.",
            EnqueueResult.NO_AUTHOR: "Сейчас не могу принять запрос.",
            EnqueueResult.PERSIST_FAILED: "Не смог сохранить запрос. Попробуй ещё раз чуть позже.",
        }.get(self)


@dataclass(frozen=True, slots=True)
class Request:
    message: Message
    enqueued_at: float
    force_search_query: str | None = None
    force_image_query: str | None = None
    force_booru_query: str | None = None
    is_proactive: bool = False
    force_gpu_query: str | None = None
    booru_confirmed: bool = False
    slop: bool = False
    force_generation: tuple[Mode, str] | None = None
    prompt_idea: bool = False
    custom_trigger: bool = False
    prefetched_search: asyncio.Task[SearchEvidence] | None = None
    chat_generation: int = 0
    user_generation: int = 0

    @property
    def kind(self) -> str:
        if self.prompt_idea:
            return "prompt_idea"
        if self.force_gpu_query:
            return "gpu_review"
        if self.force_booru_query:
            return "slop" if self.slop else "booru"
        if self.force_image_query:
            return "image"
        if self.force_search_query:
            return "search"
        if self.force_generation:
            return "code" if self.force_generation[0] is Mode.CODE else "prompt"
        return "proactive" if self.is_proactive else "chat"


class RequestQueue:
    def __init__(
        self,
        search: Callable[[str], Awaitable[SearchEvidence]] | None = None,
        db=None,
    ):
        self._queue: asyncio.Queue[Request] = asyncio.Queue(maxsize=max(1, MAX_QUEUE_SIZE))
        self._search = search
        self._db = db
        self._search_slots = asyncio.Semaphore(2)
        self._search_tasks: set[asyncio.Task[SearchEvidence]] = set()
        self._queued_messages: dict[tuple[int, int], float] = {}
        self._last_request: dict[int, float] = {}
        self._chat_generation: dict[int, int] = {}
        self._user_generation: dict[int, int] = {}
        self._persist_tasks: set[asyncio.Task] = set()
        self.last_proactive: dict[int, float] = {}
        self.proactive_history: dict[int, list[float]] = {}

    def bump_chat(self, chat_id: int) -> int:
        generation = self._chat_generation.get(chat_id, 0) + 1
        self._chat_generation[chat_id] = generation
        return generation

    def bump_user(self, user_id: int) -> int:
        generation = self._user_generation.get(user_id, 0) + 1
        self._user_generation[user_id] = generation
        return generation

    def chat_generation(self, chat_id: int) -> int:
        return self._chat_generation.get(chat_id, 0)

    def user_generation(self, user_id: int) -> int:
        return self._user_generation.get(user_id, 0)

    def is_stale(self, request: Request) -> bool:
        chat = getattr(request.message, "chat", None)
        chat_id = getattr(chat, "id", None)
        if chat_id is not None and request.chat_generation != self.chat_generation(chat_id):
            return True
        author = getattr(request.message, "from_user", None)
        user_id = getattr(author, "id", None)
        if user_id is not None and request.user_generation != self.user_generation(user_id):
            return True
        return False

    async def enqueue(self, message: Message, **kwargs) -> EnqueueResult:
        if not message.from_user:
            return EnqueueResult.NO_AUTHOR
        if self._queue.full():
            return EnqueueResult.FULL
        uid = message.from_user.id
        now = monotonic()
        self._prune_last_requests(now)
        # A confirmation resumes an already rate-limited request.
        limited = uid not in ADMIN_IDS and not (
            kwargs.get("is_proactive") or kwargs.get("booru_confirmed")
        )
        if (
            limited
            and now - self._last_request.get(uid, float("-inf")) < USER_COOLDOWN_SECONDS
        ):
            return EnqueueResult.COOLDOWN
        query = kwargs.get("force_search_query")
        text = getattr(message, "text", None) or getattr(message, "caption", None) or ""
        # Leave commands with mentions in their arguments to normal chat validation.
        if (
            self._search is not None
            and query
            and "@" not in query
            and not OS_COMMAND_REQUEST_PATTERN.search(text)
            and not PROMPT_INJECTION_PATTERN.search(text)
        ):
            task = asyncio.create_task(self._prefetch(self._search, query))
            self._search_tasks.add(task)
            task.add_done_callback(self._search_tasks.discard)
            kwargs["prefetched_search"] = task
        chat = getattr(message, "chat", None)
        chat_id = getattr(chat, "id", None)
        request = Request(
            message,
            enqueued_at=now,
            chat_generation=(
                self.chat_generation(chat_id) if chat_id is not None else 0
            ),
            user_generation=self.user_generation(uid),
            **kwargs,
        )
        # Сначала фиксируем задание в БД: принятый запрос не должен потеряться,
        # даже если процесс умрёт сразу после ответа enqueue. Если запись не
        # удалась — честно отказываем и не кладём задание в память.
        if not await self._persist_accepted(request):
            self._cancel_prefetch(request)
            return EnqueueResult.PERSIST_FAILED
        try:
            self._queue.put_nowait(request)
        except asyncio.QueueFull:
            self._cancel_prefetch(request)
            ids = _identifiers(message)
            if ids is not None:
                await self._cancel_persisted([ids])
            return EnqueueResult.FULL
        self._remember_queued(message, now)
        if limited:
            self._last_request[uid] = now
        return EnqueueResult.ACCEPTED

    # --- Персистентность очереди ------------------------------------------

    def _spawn(self, coro) -> None:
        """Фоновая запись статуса: вызывающий код (drop) остаётся синхронным."""
        try:
            asyncio.get_running_loop()
        except RuntimeError:  # нет цикла — писать некуда
            coro.close()
            return
        task = asyncio.create_task(coro)
        self._persist_tasks.add(task)
        task.add_done_callback(self._persist_tasks.discard)

    async def flush_persist(self) -> None:
        """Дождаться фоновых записей статусов (нужно тестам и shutdown)."""
        while self._persist_tasks:
            await asyncio.gather(*tuple(self._persist_tasks), return_exceptions=True)

    async def _db_update(self, method, *args) -> None:
        if self._db is None:
            return
        try:
            await self._db.run(method, *args)
        except Exception:
            logger.exception("Не удалось обновить очередь в SQLite")

    async def _persist_accepted(self, request: Request) -> bool:
        """Сохраняет принятое задание, чтобы оно пережило рестарт.

        Возвращает False, если запись в SQLite не удалась: вызывающий enqueue
        обязан вернуть отказ, а не ACCEPTED.
        """
        if self._db is None:
            return True
        try:
            payload = _request_payload(request)
            ids = _identifiers(request.message)
            if payload is None or ids is None:
                logger.warning("Задание нельзя сохранить: нет chat_id/message_id")
                return False
            author = getattr(request.message, "from_user", None)
            user_id = int(getattr(author, "id", 0) or 0) or None
            await self._db.run(
                Repository.save_queued_request,
                ids[0],
                ids[1],
                json.dumps(payload, ensure_ascii=False),
                user_id,
            )
            return True
        except Exception:
            logger.exception("Не удалось сохранить задание в SQLite")
            return False

    async def _finish_persisted(self, item: Request, outcome: str) -> None:
        """done/failed/cancelled по итогам обработки задания."""
        status = {"ok": "done", "error": "failed", "stale": "cancelled"}.get(outcome)
        # Отмена (shutdown/краш) оставляет 'processing': задание переиграется
        # при следующем старте.
        if status is None or self._db is None:
            return
        ids = _identifiers(item.message)
        if ids is None:
            return
        await self._db_update(Repository.finish_queued_request, *ids, status)

    async def _mark_processing(self, item: Request) -> None:
        if self._db is None:
            return
        ids = _identifiers(item.message)
        if ids is None:
            return
        await self._db_update(Repository.begin_queued_request, *ids)

    async def _cancel_persisted(self, keys: list[tuple[int, int]]) -> None:
        for chat_id, message_id in keys:
            await self._db_update(
                Repository.finish_queued_request, chat_id, message_id, "cancelled"
            )

    async def restore(self, bot: "Bot") -> int:
        """Возвращает в очередь задания, принятые до рестарта/краша.

        Гарантия at-least-once: краш между отправкой ответа в Telegram и
        записью done-отметки может привести к повторной отправке ответа.
        Идемпотентность истории обеспечивается save_message (без дублей
        вопроса). Окончательно отменённые и удалённые (/clear, /forgetme)
        задания в выборку pending_queued_requests не попадают.
        """
        if self._db is None:
            return 0
        try:
            rows = await self._db.run(
                Repository.pending_queued_requests, QUEUED_REQUEST_MAX_AGE_HOURS
            )
        except Exception:
            logger.exception("Не удалось прочитать очередь из SQLite")
            return 0
        restored = 0
        for row in rows:
            try:
                if await self._restore_row(row, bot):
                    restored += 1
            except Exception:
                logger.exception(
                    "Не удалось восстановить задание chat_id=%s message_id=%s",
                    row["chat_id"],
                    row["message_id"],
                )
        if restored:
            logger.info("request_queue restored=%s", restored)
        return restored

    async def _restore_row(self, row, bot: "Bot") -> bool:
        chat_id = int(row["chat_id"])
        message_id = int(row["message_id"])
        if row["status"] == "cancelled":
            return False
        if row["expired"]:
            logger.warning(
                "request_queue restore=expired chat_id=%s message_id=%s",
                chat_id,
                message_id,
            )
            await self._db_update(
                Repository.finish_queued_request, chat_id, message_id, "cancelled"
            )
            return False
        try:
            payload = json.loads(row["payload"] or "{}")
        except (TypeError, ValueError):
            payload = None
        if not isinstance(payload, dict):
            logger.warning(
                "request_queue restore=corrupt chat_id=%s message_id=%s",
                chat_id,
                message_id,
            )
            await self._db_update(
                Repository.finish_queued_request, chat_id, message_id, "cancelled"
            )
            return False
        if _payload_has_media(payload):
            # Медиа требует живого апдейта Telegram; такой запрос не переигрываем.
            logger.info(
                "request_queue restore=media_skipped chat_id=%s message_id=%s",
                chat_id,
                message_id,
            )
            await self._db_update(
                Repository.finish_queued_request, chat_id, message_id, "cancelled"
            )
            return False
        message = _restored_message(payload, bot)
        if message is None:
            logger.warning(
                "request_queue restore=broken chat_id=%s message_id=%s",
                chat_id,
                message_id,
            )
            await self._db_update(
                Repository.finish_queued_request, chat_id, message_id, "cancelled"
            )
            return False
        options = payload.get("kwargs")
        options = options if isinstance(options, dict) else {}
        request = Request(
            message=message,
            enqueued_at=monotonic(),
            force_search_query=options.get("force_search_query"),
            force_image_query=options.get("force_image_query"),
            force_booru_query=options.get("force_booru_query"),
            is_proactive=bool(options.get("is_proactive")),
            force_gpu_query=options.get("force_gpu_query"),
            booru_confirmed=bool(options.get("booru_confirmed")),
            slop=bool(options.get("slop")),
            force_generation=_restored_mode_pair(options.get("force_generation")),
            prompt_idea=bool(options.get("prompt_idea")),
            custom_trigger=bool(options.get("custom_trigger")),
            chat_generation=self.chat_generation(chat_id),
            user_generation=self.user_generation(message.from_user.id),
        )
        if not await self._enqueue_restored(request):
            logger.warning(
                "request_queue restore=full chat_id=%s message_id=%s",
                chat_id,
                message_id,
            )
            # Строка остаётся активной и будет восстановлена при следующем старте.
            return False
        self._remember_queued(message, request.enqueued_at)
        await self._db_update(
            Repository.set_queued_request_status, chat_id, message_id, "queued"
        )
        # Пока восстановленное задание ждёт воркера, повторная доставка
        # апдейта Telegram не должна поставить его в очередь второй раз.
        await self._db_update(
            Repository.mark_message_processed, chat_id, message_id
        )
        return True

    async def _enqueue_restored(self, request: Request) -> bool:
        """Ждёт место у работающего воркера: после краха заданий может быть больше."""
        if not self._queue.full():
            self._queue.put_nowait(request)
            return True
        try:
            await asyncio.wait_for(
                self._queue.put(request), timeout=RESTORE_QUEUE_WAIT_SECONDS
            )
        except (asyncio.TimeoutError, asyncio.QueueFull):
            return False
        return True

    def _prune_last_requests(self, now: float) -> None:
        """Forget cooldown timestamps well past the cooldown window."""
        if not self._last_request:
            return
        cutoff = now - USER_COOLDOWN_SECONDS * 2
        for uid, last in list(self._last_request.items()):
            if last <= cutoff:
                del self._last_request[uid]

    def _remember_queued(self, message: Message, now: float) -> None:
        """Keep recent accepted message ids so the middleware can leave them pending."""
        chat = getattr(message, "chat", None)
        chat_id = getattr(chat, "id", None)
        message_id = getattr(message, "message_id", None)
        if chat_id is None or not message_id:
            return
        self._queued_messages[(chat_id, message_id)] = now
        if len(self._queued_messages) <= 1024:
            return
        cutoff = now - 3600
        for key, queued_at in list(self._queued_messages.items()):
            if queued_at < cutoff:
                del self._queued_messages[key]
        while len(self._queued_messages) > 1024:
            oldest = min(self._queued_messages, key=self._queued_messages.get)
            del self._queued_messages[oldest]

    def is_queued(self, chat_id: int, message_id: int) -> bool:
        return (chat_id, message_id) in self._queued_messages

    async def _prefetch(
        self, search: Callable[[str], Awaitable[SearchEvidence]], query: str
    ) -> SearchEvidence:
        async with self._search_slots:
            started = monotonic()
            outcome = "ok"
            try:
                result = await search(query)
                if not (result.snippets or result.official_answer):
                    outcome = "empty"
                return result
            except asyncio.CancelledError:
                outcome = "cancelled"
                raise
            except Exception:
                outcome = "error"
                return SearchEvidence("")
            finally:
                logger.info(
                    "request_search outcome=%s lookup_ms=%.1f",
                    outcome, (monotonic() - started) * 1000,
                )

    async def close(self):
        tasks = tuple(self._search_tasks)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    def drop(self, predicate) -> int:
        """Remove queued items matching ``predicate``; returns how many."""
        kept: list[Request] = []
        dropped = 0
        cancelled: list[tuple[int, int]] = []
        while True:
            try:
                item = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            self._queue.task_done()
            if predicate(item):
                dropped += 1
                self._cancel_prefetch(item)
                ids = _identifiers(item.message)
                if ids is not None and self._db is not None:
                    cancelled.append(ids)
            else:
                kept.append(item)
        for item in kept:
            self._queue.put_nowait(item)
        if cancelled:
            self._spawn(self._cancel_persisted(cancelled))
        return dropped

    @staticmethod
    def _cancel_prefetch(item: Request) -> None:
        task = item.prefetched_search
        if task is not None and not task.done():
            task.cancel()

    def drop_chat(self, chat_id: int) -> int:
        return self.drop(lambda item: item.message.chat.id == chat_id)

    def drop_user(self, chat_id: int, user_id: int) -> int:
        def match(item: Request) -> bool:
            author = getattr(item.message, "from_user", None)
            return (
                item.message.chat.id == chat_id
                and author is not None
                and author.id == user_id
            )

        return self.drop(match)

    def drop_user_everywhere(self, user_id: int) -> int:
        def match(item: Request) -> bool:
            author = getattr(item.message, "from_user", None)
            return author is not None and author.id == user_id

        return self.drop(match)

    async def drain(self, timeout: float | None = None) -> bool:
        """Wait for already accepted requests; False if the timeout expired."""
        if timeout is None:
            await self._queue.join()
            return True
        try:
            await asyncio.wait_for(self._queue.join(), timeout=timeout)
            return True
        except asyncio.TimeoutError:
            return False

    async def work(self, process):
        while True:
            item = await self._queue.get()
            started_at = monotonic()
            outcome = "ok"
            try:
                if self.is_stale(item):
                    outcome = "stale"
                else:
                    await self._mark_processing(item)
                    await process(
                        message=item.message,
                        force_search_query=item.force_search_query,
                        force_image_query=item.force_image_query,
                        force_booru_query=item.force_booru_query,
                        is_proactive=item.is_proactive,
                        **({"booru_confirmed": True} if item.booru_confirmed else {}),
                        **({"slop": True} if item.slop else {}),
                        **(
                            {"force_generation": item.force_generation}
                            if item.force_generation
                            else {}
                        ),
                        **(
                            {"force_gpu_query": item.force_gpu_query}
                            if item.force_gpu_query
                            else {}
                        ),
                        **({"prompt_idea": True} if item.prompt_idea else {}),
                        **({"custom_trigger": True} if item.custom_trigger else {}),
                        **(
                            {"prefetched_search": item.prefetched_search}
                            if item.prefetched_search is not None
                            else {}
                        ),
                        is_active=lambda: not self.is_stale(item),
                    )
            except asyncio.CancelledError:
                outcome = "cancelled"
                raise
            except Exception as exc:
                outcome = "error"
                # Exception messages may contain request text or URLs.
                logger.error("Ошибка обработки запроса: %s", type(exc).__name__)
            finally:
                if item.prefetched_search is not None and not item.prefetched_search.done():
                    item.prefetched_search.cancel()
                if self._db is not None:
                    try:
                        if outcome == "ok":
                            await self._db.run(
                                Repository.mark_message_completed,
                                item.message.chat.id,
                                item.message.message_id,
                            )
                        elif outcome in ("error", "stale", "cancelled"):
                            await self._db.run(
                                Repository.unmark_message_processed,
                                item.message.chat.id,
                                item.message.message_id,
                            )
                    except Exception:
                        logger.exception("Не удалось обновить отметку обработанного сообщения")
                    await self._finish_persisted(item, outcome)
                # task_done последним: drain() ждёт и записи статуса в SQLite.
                self._queue.task_done()
                logger.info(
                    "request_queue kind=%s outcome=%s wait_ms=%.1f processing_ms=%.1f",
                    item.kind,
                    outcome,
                    (started_at - item.enqueued_at) * 1000,
                    (monotonic() - started_at) * 1000,
                )
