import unittest
from unittest.mock import AsyncMock, patch

import httpx

from sanya.llm import Ollama, _thinking_modes


def _turn(text, role="user"):
    return {"role": role, "content": text}


class ThinkingModesTests(unittest.TestCase):
    def test_modes_matrix(self):
        cases = [
            # (enabled, policy, detailed, coding, short, expected)
            (True, "always", False, False, False, (True, False)),
            (True, "always", True, False, False, (True, False)),
            (True, "always", False, False, True, (False,)),
            (True, "auto", False, False, False, (False,)),
            (True, "auto", True, False, False, (True, False)),
            (True, "auto", False, True, False, (True, False)),
            (True, "auto", True, False, True, (False,)),
            (True, "never", False, False, False, (False,)),
            (True, "never", True, True, False, (False,)),
            (False, "always", False, False, False, (False,)),
            (False, "auto", True, True, False, (False,)),
            (False, "never", True, True, False, (False,)),
        ]
        for enabled, policy, detailed, coding, short, expected in cases:
            with self.subTest(
                enabled=enabled,
                policy=policy,
                detailed=detailed,
                coding=coding,
                short=short,
            ):
                self.assertEqual(
                    _thinking_modes(
                        is_detailed_request=detailed,
                        is_coding_request=coding,
                        short_answer=short,
                        enabled=enabled,
                        policy=policy,
                    ),
                    expected,
                )


class ThinkingPolicyGenerateTests(unittest.IsolatedAsyncioTestCase):
    def _llm(self, replies):
        llm = Ollama(httpx.AsyncClient())
        llm._post = AsyncMock(side_effect=replies)
        return llm

    def _payloads(self, llm):
        return [call.args[0] for call in llm._post.await_args_list]

    async def test_always_chat_thinks_and_retries_on_empty_visible_content(self):
        llm = self._llm([("", "stop"), ("ответ", "stop")])
        with (
            patch("sanya.llm.ENABLE_THINKING", True),
            patch("sanya.llm.THINKING_POLICY", "always"),
        ):
            answer = await llm.generate([_turn("привет")])

        self.assertEqual(answer, "ответ")
        self.assertEqual(
            [p["think"] for p in self._payloads(llm)],
            [True, False],
        )
        await llm._client.aclose()

    async def test_think_400_retries_without_thinking(self):
        request = httpx.Request("POST", "http://localhost:11434/api/chat")
        response = httpx.Response(400, request=request)

        async def post(payload, timeout, **kwargs):
            if payload["think"]:
                raise httpx.HTTPStatusError("HTTP 400", request=request, response=response)
            return "ответ", "stop"

        llm = self._llm([])
        llm._post = AsyncMock(side_effect=post)
        with (
            patch("sanya.llm.ENABLE_THINKING", True),
            patch("sanya.llm.THINKING_POLICY", "always"),
        ):
            answer = await llm.generate([_turn("привет")])
        self.assertEqual(answer, "ответ")
        self.assertEqual([p["think"] for p in self._payloads(llm)], [True, False])
        await llm._client.aclose()

    async def test_auto_chat_skips_thinking(self):
        llm = self._llm([("ответ", "stop")])
        with (
            patch("sanya.llm.ENABLE_THINKING", True),
            patch("sanya.llm.THINKING_POLICY", "auto"),
        ):
            answer = await llm.generate([_turn("привет")])

        self.assertEqual(answer, "ответ")
        payloads = self._payloads(llm)
        self.assertEqual(len(payloads), 1)
        self.assertFalse(payloads[0]["think"])
        await llm._client.aclose()

    async def test_auto_detailed_thinks_and_retries_on_empty(self):
        llm = self._llm([("", "stop"), ("подробно", "stop")])
        with (
            patch("sanya.llm.ENABLE_THINKING", True),
            patch("sanya.llm.THINKING_POLICY", "auto"),
        ):
            answer = await llm.generate(
                [_turn("объясни подробно")], is_detailed_request=True
            )

        self.assertEqual(answer, "подробно")
        self.assertEqual(
            [p["think"] for p in self._payloads(llm)],
            [True, False],
        )
        await llm._client.aclose()

    async def test_auto_coding_thinks(self):
        llm = self._llm([("код", "stop"), ("код", "stop")])
        with (
            patch("sanya.llm.ENABLE_THINKING", True),
            patch("sanya.llm.THINKING_POLICY", "auto"),
        ):
            answer = await llm.generate(
                [_turn("напиши код")], is_coding_request=True
            )

        self.assertEqual(answer, "код")
        payloads = self._payloads(llm)
        self.assertEqual(len(payloads), 1)
        self.assertTrue(payloads[0]["think"])
        await llm._client.aclose()

    async def test_never_disables_thinking_even_for_detailed_and_coding(self):
        for kwargs in (
            {"is_detailed_request": True},
            {"is_coding_request": True},
        ):
            with self.subTest(kwargs=kwargs):
                llm = self._llm([("ответ", "stop")])
                with (
                    patch("sanya.llm.ENABLE_THINKING", True),
                    patch("sanya.llm.THINKING_POLICY", "never"),
                ):
                    answer = await llm.generate([_turn("сложный")], **kwargs)

                self.assertEqual(answer, "ответ")
                payloads = self._payloads(llm)
                self.assertEqual(len(payloads), 1)
                self.assertFalse(payloads[0]["think"])
                await llm._client.aclose()

    async def test_enable_thinking_false_disables_every_policy(self):
        for policy in ("always", "auto", "never"):
            with self.subTest(policy=policy):
                llm = self._llm([("ответ", "stop")])
                with (
                    patch("sanya.llm.ENABLE_THINKING", False),
                    patch("sanya.llm.THINKING_POLICY", policy),
                ):
                    answer = await llm.generate(
                        [_turn("сложный")],
                        is_detailed_request=True,
                        is_coding_request=True,
                    )

                self.assertEqual(answer, "ответ")
                payloads = self._payloads(llm)
                self.assertEqual(len(payloads), 1)
                self.assertFalse(payloads[0]["think"])
                await llm._client.aclose()

    async def test_short_answer_disables_thinking_under_always(self):
        llm = self._llm([("коротко", "stop")])
        with (
            patch("sanya.llm.ENABLE_THINKING", True),
            patch("sanya.llm.THINKING_POLICY", "always"),
        ):
            answer = await llm.generate([_turn("RTX 3070")], short_answer=True)

        self.assertEqual(answer, "коротко")
        payloads = self._payloads(llm)
        self.assertEqual(len(payloads), 1)
        self.assertFalse(payloads[0]["think"])
        self.assertEqual(payloads[0]["options"]["num_predict"], 420)
        await llm._client.aclose()


if __name__ == "__main__":
    unittest.main()
