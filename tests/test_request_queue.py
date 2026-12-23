import asyncio
import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from sanya.services.queue import EnqueueResult, RequestQueue
from sanya.services.search import SearchEvidence


class RequestQueueTests(unittest.IsolatedAsyncioTestCase):
    async def test_drop_removes_only_matching_pending_items(self):
        queue = RequestQueue()

        def make(chat_id, user_id, message_id):
            return SimpleNamespace(
                from_user=SimpleNamespace(id=user_id),
                chat=SimpleNamespace(id=chat_id),
                message_id=message_id,
                text="",
            )

        with patch("sanya.services.queue.USER_COOLDOWN_SECONDS", 0):
            await queue.enqueue(make(-100, 1, 1))
            await queue.enqueue(make(-100, 2, 2))
            await queue.enqueue(make(-200, 1, 3))

        self.assertEqual(queue.drop_user(-100, 1), 1)
        self.assertEqual(queue.drop_chat(-100), 1)
        self.assertEqual(queue._queue.qsize(), 1)
        self.assertIs(queue._queue.get_nowait().message.chat.id, -200)

    async def test_drop_user_everywhere_removes_only_that_users_items_in_all_chats(self):
        queue = RequestQueue()

        def make(chat_id, user_id, message_id):
            return SimpleNamespace(
                from_user=SimpleNamespace(id=user_id),
                chat=SimpleNamespace(id=chat_id),
                message_id=message_id,
                text="",
            )

        with patch("sanya.services.queue.USER_COOLDOWN_SECONDS", 0):
            await queue.enqueue(make(-100, 1, 1))
            await queue.enqueue(make(-200, 1, 2))
            await queue.enqueue(make(-300, 2, 3))

        self.assertEqual(queue.drop_user_everywhere(1), 2)
        self.assertEqual(queue._queue.qsize(), 1)
        remaining = queue._queue.get_nowait()
        queue._queue.task_done()
        self.assertEqual(remaining.message.from_user.id, 2)
        self.assertEqual(remaining.message.chat.id, -300)

    async def test_drop_cancels_prefetched_search_for_dropped_items(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def lookup(query):
            started.set()
            await release.wait()
            return SearchEvidence("sources", ("https://example.com/item",))

        def make(chat_id, user_id, message_id, text=""):
            return SimpleNamespace(
                from_user=SimpleNamespace(id=user_id),
                chat=SimpleNamespace(id=chat_id),
                message_id=message_id,
                text=text,
            )

        with (
            patch("sanya.services.queue.USER_COOLDOWN_SECONDS", 0),
            patch("sanya.services.queue.ADMIN_IDS", set()),
        ):
            queue = RequestQueue(search=lookup)
            kept = make(-100, 1, 1, "keep")
            dropped = make(-200, 2, 2, "drop")
            await queue.enqueue(kept)
            await queue.enqueue(dropped, force_search_query="test")
            try:
                await asyncio.wait_for(started.wait(), 2)
                task = next(iter(queue._search_tasks))
                self.assertEqual(queue.drop_user_everywhere(2), 1)
                await asyncio.gather(task, return_exceptions=True)
                self.assertTrue(task.cancelled())
                self.assertEqual(queue._queue.qsize(), 1)
                remaining = queue._queue.get_nowait()
                queue._queue.task_done()
                self.assertIs(remaining.message, kept)
            finally:
                release.set()
                await queue.close()

    async def test_bump_chat_makes_queued_request_stale_without_processing(self):
        calls = []

        class FakeDB:
            async def run(self, fn, *args):
                calls.append((fn.__name__, args))
                return None

        message = SimpleNamespace(
            from_user=SimpleNamespace(id=1),
            chat=SimpleNamespace(id=-100),
            message_id=11,
            text="hi",
        )
        queue = RequestQueue(db=FakeDB())
        await queue.enqueue(message)
        queue.bump_chat(-100)
        self.assertEqual(queue.chat_generation(-100), 1)

        process = AsyncMock()
        worker = asyncio.create_task(queue.work(process))
        try:
            await asyncio.wait_for(queue._queue.join(), 2)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await queue.close()

        process.assert_not_awaited()
        self.assertIn(("unmark_message_processed", (-100, 11)), calls)

    async def test_bump_user_invalidates_only_that_users_queued_requests(self):
        first = SimpleNamespace(
            from_user=SimpleNamespace(id=1),
            chat=SimpleNamespace(id=-100),
            message_id=1,
            text="first",
        )
        second = SimpleNamespace(
            from_user=SimpleNamespace(id=2),
            chat=SimpleNamespace(id=-100),
            message_id=2,
            text="second",
        )
        queue = RequestQueue()
        with patch("sanya.services.queue.USER_COOLDOWN_SECONDS", 0):
            await queue.enqueue(first)
            await queue.enqueue(second)
        queue.bump_user(1)
        self.assertEqual(queue.user_generation(1), 1)
        self.assertEqual(queue.user_generation(2), 0)

        process = AsyncMock()
        worker = asyncio.create_task(queue.work(process))
        try:
            await asyncio.wait_for(queue._queue.join(), 2)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await queue.close()

        process.assert_awaited_once()
        self.assertIs(process.await_args.kwargs["message"], second)

    async def test_drain_waits_for_accepted_requests_with_timeout(self):
        started = asyncio.Event()
        release = asyncio.Event()
        message = SimpleNamespace(
            from_user=SimpleNamespace(id=1),
            chat=SimpleNamespace(id=-100),
            message_id=1,
            text="",
        )

        async def process(*, message, **kwargs):
            started.set()
            await release.wait()

        queue = RequestQueue()
        await queue.enqueue(message)
        worker = asyncio.create_task(queue.work(process))
        try:
            await asyncio.wait_for(started.wait(), 2)
            self.assertFalse(await queue.drain(timeout=0.01))
            release.set()
            self.assertTrue(await queue.drain(timeout=2))
        finally:
            release.set()
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await queue.close()

    async def test_queue_marks_done_and_unmarks_failed_requests(self):
        calls = []

        class FakeDB:
            async def run(self, fn, *args):
                calls.append((fn.__name__, args))
                return None

        first = SimpleNamespace(
            from_user=SimpleNamespace(id=1),
            chat=SimpleNamespace(id=-100),
            message_id=5,
            text="ok",
        )
        second = SimpleNamespace(
            from_user=SimpleNamespace(id=2),
            chat=SimpleNamespace(id=-100),
            message_id=6,
            text="boom",
        )

        async def process(*, message, **kwargs):
            if message is second:
                raise RuntimeError("boom")

        queue = RequestQueue(db=FakeDB())
        await queue.enqueue(first)
        await queue.enqueue(second)
        worker = asyncio.create_task(queue.work(process))
        try:
            await asyncio.wait_for(queue._queue.join(), 2)
        finally:
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
            await queue.close()

        self.assertIn(("mark_message_completed", (-100, 5)), calls)
        self.assertIn(("unmark_message_processed", (-100, 6)), calls)

    async def test_cancelled_request_unmarks_processed_message(self):
        calls = []
        started = asyncio.Event()

        class FakeDB:
            async def run(self, fn, *args):
                calls.append((fn.__name__, args))
                return None

        message = SimpleNamespace(
            from_user=SimpleNamespace(id=1),
            chat=SimpleNamespace(id=-100),
            message_id=7,
            text="cancel me",
        )

        async def process(*, message, **kwargs):
            started.set()
            await asyncio.sleep(10)

        queue = RequestQueue(db=FakeDB())
        await queue.enqueue(message)
        worker = asyncio.create_task(queue.work(process))
        try:
            await asyncio.wait_for(started.wait(), 2)
            worker.cancel()
            await asyncio.gather(worker, return_exceptions=True)
        finally:
            await queue.close()
        self.assertIn(("unmark_message_processed", (-100, 7)), calls)

    async def test_search_prefetch_overlaps_chat_but_keeps_reply_order_and_cooldown(self):
        started = asyncio.Event()
        release = asyncio.Event()
        fetched = asyncio.Event()
        replies = []
        first = SimpleNamespace(from_user=SimpleNamespace(id=1))
        second = SimpleNamespace(from_user=SimpleNamespace(id=2), text="/s test")
        third = SimpleNamespace(from_user=SimpleNamespace(id=3), text="/s rejected")

        async def lookup(query):
            fetched.set()
            return SearchEvidence("sources", ("https://example.com/item",))

        async def process(*, message, prefetched_search=None, **kwargs):
            if message is first:
                started.set()
                await release.wait()
            else:
                self.assertTrue(prefetched_search.done())
                self.assertEqual(
                    await prefetched_search,
                    SearchEvidence("sources", ("https://example.com/item",)),
                )
            replies.append(message)

        search = AsyncMock(side_effect=lookup)
        with (
            patch("sanya.services.queue.MAX_QUEUE_SIZE", 1),
            patch("sanya.services.queue.USER_COOLDOWN_SECONDS", 60),
            patch("sanya.services.queue.ADMIN_IDS", set()),
        ):
            queue = RequestQueue(search=search)
            self.assertIs(await queue.enqueue(first), EnqueueResult.ACCEPTED)
            worker = asyncio.create_task(queue.work(process))
            try:
                await asyncio.wait_for(started.wait(), 2)
                self.assertIs(await queue.enqueue(first, force_search_query="cooldown"), EnqueueResult.COOLDOWN)
                self.assertIs(await queue.enqueue(second, force_search_query="test"), EnqueueResult.ACCEPTED)
                self.assertIs(await queue.enqueue(third, force_search_query="full"), EnqueueResult.FULL)
                await asyncio.wait_for(fetched.wait(), 2)
                self.assertEqual(replies, [])
                release.set()
                await asyncio.wait_for(queue._queue.join(), 2)
                self.assertEqual(replies, [first, second])
                search.assert_awaited_once_with("test")
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)
                await queue.close()

    async def test_old_cooldown_timestamps_are_pruned_while_fresh_remain(self):
        now = 1000.0

        def make(user_id):
            return SimpleNamespace(
                from_user=SimpleNamespace(id=user_id),
                chat=SimpleNamespace(id=-100),
                message_id=user_id,
                text="",
            )

        with (
            patch("sanya.services.queue.USER_COOLDOWN_SECONDS", 5.0),
            patch("sanya.services.queue.ADMIN_IDS", set()),
            patch("sanya.services.queue.monotonic", side_effect=lambda: now),
        ):
            queue = RequestQueue()
            queue._last_request = {1: 100.0, 2: 996.0}
            self.assertIs(await queue.enqueue(make(4)), EnqueueResult.ACCEPTED)
            self.assertNotIn(1, queue._last_request)
            self.assertIn(2, queue._last_request)
            self.assertIn(4, queue._last_request)
            self.assertIs(
                await queue.enqueue(make(2)), EnqueueResult.COOLDOWN
            )

    async def test_slow_request_preserves_order_and_reports_wait_and_rejections(self):
        started = asyncio.Event()
        release = asyncio.Event()
        now = 10.0
        first = SimpleNamespace(from_user=SimpleNamespace(id=1), text="private text")
        second = SimpleNamespace(from_user=SimpleNamespace(id=2))
        third = SimpleNamespace(from_user=SimpleNamespace(id=3))

        async def process(**kwargs):
            nonlocal now
            if kwargs["message"] is first:
                started.set()
                await release.wait()
            else:
                now += 0.25

        processor = AsyncMock(side_effect=process)
        with (
            patch("sanya.services.queue.MAX_QUEUE_SIZE", 1),
            patch("sanya.services.queue.USER_COOLDOWN_SECONDS", 5),
            patch("sanya.services.queue.ADMIN_IDS", set()),
            patch("sanya.services.queue.monotonic", side_effect=lambda: now),
            self.assertLogs("sanya.services.queue", level="INFO") as logs,
        ):
            queue = RequestQueue()
            self.assertIs(await queue.enqueue(first), EnqueueResult.ACCEPTED)
            worker = asyncio.create_task(queue.work(processor))
            try:
                await asyncio.wait_for(started.wait(), timeout=2)
                now = 11.0
                self.assertIs(
                    await queue.enqueue(first, force_gpu_query="RTX 3070"),
                    EnqueueResult.COOLDOWN,
                )
                self.assertIs(
                    await queue.enqueue(second, force_gpu_query="RTX 3070"),
                    EnqueueResult.ACCEPTED,
                )
                self.assertIs(await queue.enqueue(third), EnqueueResult.FULL)
                processor.assert_awaited_once()
                now = 13.0
                release.set()
                await asyncio.wait_for(queue._queue.join(), timeout=2)
                self.assertEqual(
                    [call.kwargs["message"] for call in processor.await_args_list],
                    [first, second],
                )
                self.assertEqual(processor.await_args.kwargs["force_gpu_query"], "RTX 3070")
            finally:
                worker.cancel()
                await asyncio.gather(worker, return_exceptions=True)

        self.assertEqual(
            [record.getMessage() for record in logs.records],
            [
                "request_queue kind=chat outcome=ok wait_ms=0.0 processing_ms=3000.0",
                "request_queue kind=gpu_review outcome=ok wait_ms=2000.0 processing_ms=250.0",
            ],
        )
