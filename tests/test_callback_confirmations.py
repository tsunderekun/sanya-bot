import unittest
from datetime import datetime, timezone
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from aiogram.types import Chat, Message, User

from sanya.services import booru_confirmation
from sanya.services.queue import EnqueueResult


class _FakeRequests:
    def __init__(self):
        self.calls = []

    async def enqueue(self, message, **kwargs):
        self.calls.append((message, kwargs))
        return EnqueueResult.ACCEPTED


class CallbackConfirmationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self._pending = booru_confirmation._pending.copy()
        self._idea_pending = booru_confirmation._idea_pending.copy()
        booru_confirmation._pending.clear()
        booru_confirmation._idea_pending.clear()
        self._delete_patch = patch.object(
            Message, "delete", new_callable=AsyncMock
        )
        self._edit_patch = patch.object(
            Message, "edit_reply_markup", new_callable=AsyncMock
        )
        self.delete = self._delete_patch.start()
        self.edit = self._edit_patch.start()

    def tearDown(self):
        self._delete_patch.stop()
        self._edit_patch.stop()
        booru_confirmation._pending.clear()
        booru_confirmation._pending.update(self._pending)
        booru_confirmation._idea_pending.clear()
        booru_confirmation._idea_pending.update(self._idea_pending)

    def _make_request(self, author_id=100, message_id=8, chat_id=-10):
        chat = Chat(id=chat_id, type="group")
        prompt = Message(
            message_id=message_id,
            date=datetime.now(timezone.utc),
            chat=chat,
        )
        message = SimpleNamespace(
            chat=chat,
            from_user=User(id=author_id, is_bot=False, first_name="Author"),
            sender_chat=None,
        )
        return message, prompt

    def _make_callback(self, token, prompt, user_id, *, prefix):
        return SimpleNamespace(
            data=prefix + token,
            from_user=SimpleNamespace(id=user_id),
            message=prompt,
            answer=AsyncMock(),
        )

    async def test_confirm_booru_enqueues_for_author(self):
        message, prompt = self._make_request()
        token = "booru-token"
        booru_confirmation._pending[token] = booru_confirmation._Pending(
            message,
            prompt.message_id,
            "cat, solo",
            monotonic() + 60,
            False,
        )
        requests = _FakeRequests()
        callback = self._make_callback(
            token, prompt, 100, prefix=booru_confirmation.PREFIX
        )

        await booru_confirmation.confirm_booru(callback, requests)

        self.assertEqual(
            requests.calls,
            [
                (
                    message,
                    {"force_booru_query": "cat, solo", "booru_confirmed": True},
                )
            ],
        )
        callback.answer.assert_awaited_once_with("Ищу.")
        self.assertNotIn(token, booru_confirmation._pending)
        self.delete.assert_awaited_once()

    async def test_confirm_booru_rejects_expired_token(self):
        message, prompt = self._make_request()
        token = "expired-booru-token"
        booru_confirmation._pending[token] = booru_confirmation._Pending(
            message,
            prompt.message_id,
            "cat, solo",
            monotonic() - 1,
            False,
        )
        requests = _FakeRequests()
        callback = self._make_callback(
            token, prompt, 100, prefix=booru_confirmation.PREFIX
        )

        await booru_confirmation.confirm_booru(callback, requests)

        callback.answer.assert_awaited_once_with("Запрос устарел.")
        self.assertEqual(requests.calls, [])
        self.assertIn(token, booru_confirmation._pending)
        self.delete.assert_not_awaited()

    async def test_confirm_booru_rejects_different_user(self):
        message, prompt = self._make_request(author_id=100)
        token = "foreign-booru-token"
        booru_confirmation._pending[token] = booru_confirmation._Pending(
            message,
            prompt.message_id,
            "cat, solo",
            monotonic() + 60,
            False,
        )
        requests = _FakeRequests()
        callback = self._make_callback(
            token, prompt, 101, prefix=booru_confirmation.PREFIX
        )

        await booru_confirmation.confirm_booru(callback, requests)

        callback.answer.assert_awaited_once_with(
            "Подтвердить может только автор запроса."
        )
        self.assertEqual(requests.calls, [])
        self.assertIn(token, booru_confirmation._pending)
        self.delete.assert_not_awaited()

    async def test_confirm_prompt_idea_enqueues_for_author(self):
        message, prompt = self._make_request()
        token = "idea-token"
        booru_confirmation._idea_pending[token] = (
            message,
            prompt.message_id,
            monotonic() + 60,
        )
        requests = _FakeRequests()
        callback = self._make_callback(
            token, prompt, 100, prefix=booru_confirmation.IDEA_PREFIX
        )

        await booru_confirmation.confirm_prompt_idea(callback, requests)

        self.assertEqual(requests.calls, [(message, {"prompt_idea": True})])
        callback.answer.assert_awaited_once_with("Собираю идею.")
        self.assertNotIn(token, booru_confirmation._idea_pending)
        self.delete.assert_awaited_once()

    async def test_confirm_prompt_idea_rejects_expired_token(self):
        message, prompt = self._make_request()
        token = "expired-idea-token"
        booru_confirmation._idea_pending[token] = (
            message,
            prompt.message_id,
            monotonic() - 1,
        )
        requests = _FakeRequests()
        callback = self._make_callback(
            token, prompt, 100, prefix=booru_confirmation.IDEA_PREFIX
        )

        await booru_confirmation.confirm_prompt_idea(callback, requests)

        callback.answer.assert_awaited_once_with("Запрос устарел.")
        self.assertEqual(requests.calls, [])
        self.delete.assert_not_awaited()

    async def test_confirm_prompt_idea_rejects_missing_token(self):
        message, prompt = self._make_request()
        requests = _FakeRequests()
        callback = self._make_callback(
            "missing-idea-token",
            prompt,
            message.from_user.id,
            prefix=booru_confirmation.IDEA_PREFIX,
        )

        await booru_confirmation.confirm_prompt_idea(callback, requests)

        callback.answer.assert_awaited_once_with("Запрос устарел.")
        self.assertEqual(requests.calls, [])
        self.delete.assert_not_awaited()

    async def test_confirm_prompt_idea_rejects_different_user(self):
        message, prompt = self._make_request(author_id=100)
        token = "foreign-idea-token"
        booru_confirmation._idea_pending[token] = (
            message,
            prompt.message_id,
            monotonic() + 60,
        )
        requests = _FakeRequests()
        callback = self._make_callback(
            token, prompt, 101, prefix=booru_confirmation.IDEA_PREFIX
        )

        await booru_confirmation.confirm_prompt_idea(callback, requests)

        callback.answer.assert_awaited_once_with(
            "Подтвердить может только автор запроса."
        )
        self.assertEqual(requests.calls, [])
        self.assertIn(token, booru_confirmation._idea_pending)
        self.delete.assert_not_awaited()
