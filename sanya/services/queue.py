import asyncio
import logging
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from enum import Enum
from time import monotonic

from aiogram.types import Message

from ..config import ADMIN_IDS, MAX_QUEUE_SIZE, USER_COOLDOWN_SECONDS
from ..intent import OS_COMMAND_REQUEST_PATTERN, PROMPT_INJECTION_PATTERN, Mode
from ..repository import Repository
from .search import SearchEvidence

logger = logging.getLogger(__name__)


class EnqueueResult(Enum):
    ACCEPTED = "accepted"
    FULL = "full"
    COOLDOWN = "cooldown"
    NO_AUTHOR = "no_author"

    def rejection_message(self) -> str | None:
        return {
            EnqueueResult.FULL: "Бот сейчас занят: очередь заполнена. Попробуй чуть позже.",
            EnqueueResult.COOLDOWN: "Слишком частые запросы. Подожди немного и повтори.",
            EnqueueResult.NO_AUTHOR: "Сейчас не могу принять запрос.",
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
        self._queue.put_nowait(request)
        self._remember_queued(message, now)
        if limited:
            self._last_request[uid] = now
        return EnqueueResult.ACCEPTED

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
        while True:
            try:
                item = self._queue.get_nowait()
            except asyncio.QueueEmpty:
                break
            self._queue.task_done()
            if predicate(item):
                dropped += 1
                self._cancel_prefetch(item)
            else:
                kept.append(item)
        for item in kept:
            self._queue.put_nowait(item)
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
                self._queue.task_done()
                if self._db is not None:
                    try:
                        if outcome == "ok":
                            await self._db.run(
                                Repository.mark_message_completed,
                                item.message.chat.id,
                                item.message.message_id,
                            )
                        elif outcome in ("error", "stale"):
                            await self._db.run(
                                Repository.unmark_message_processed,
                                item.message.chat.id,
                                item.message.message_id,
                            )
                    except Exception:
                        logger.exception("Не удалось обновить отметку обработанного сообщения")
                logger.info(
                    "request_queue kind=%s outcome=%s wait_ms=%.1f processing_ms=%.1f",
                    item.kind,
                    outcome,
                    (started_at - item.enqueued_at) * 1000,
                    (monotonic() - started_at) * 1000,
                )
