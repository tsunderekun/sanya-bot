import asyncio
import hashlib
import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from time import monotonic
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import httpx

from sanya.config import CHAT_THINK_BUDGET, NUM_PREDICT_CHAT
from sanya.database import Database
from sanya.intent import may_search as real_may_search
from sanya.memory import TOKEN_TARGET
from sanya.repository import Repository
from scripts.eval import runner
from scripts.eval.runner import EvalLLM, RunConfig, run_case, run_cases

PASSED = {"passed": True, "expect_failed": [], "forbid_hit": [], "length_ok": True}


def make_case(**overrides):
    fields = {
        "id": "case-1",
        "mode": "chat",
        "chat_type": "private",
        "messages": ("привет братан",),
        "expect": (),
        "forbid": (),
        "min_chars": None,
        "max_chars": None,
        "source": "test",
        "setup": {},
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


class FakeLLM:
    def __init__(self, responses=(), *, prompt_eval_count=100, overbudget=False):
        self.responses = list(responses)
        self.prompt_eval_count = prompt_eval_count
        self.overbudget = overbudget
        self.calls = []
        self.requests = []
        self.aclose_calls = 0

    async def generate(
        self,
        messages,
        is_detailed_request=False,
        is_coding_request=False,
        *,
        complete=False,
        system_prompt="",
        short_answer=False,
    ):
        self.requests.append(
            {
                "messages": [dict(turn) for turn in messages],
                "system_prompt": system_prompt,
                "is_detailed_request": is_detailed_request,
                "is_coding_request": is_coding_request,
                "complete": complete,
                "short_answer": short_answer,
            }
        )
        self.calls.append(
            {
                "prompt_eval_count": self.prompt_eval_count,
                "eval_count": 7,
                "done_reason": "stop",
                "latency_ms": 1,
                "seed": 42,
                "options": {"num_predict": NUM_PREDICT_CHAT},
            }
        )
        answer = self.responses.pop(0) if self.responses else ""
        if isinstance(answer, BaseException):
            raise answer
        return answer

    async def aclose(self):
        self.aclose_calls += 1


class FakeEvalLLMFactory:
    def __init__(self, scripted):
        self.scripted = list(scripted)
        self.created = []

    def __call__(self, **kwargs):
        fake = FakeLLM(self.scripted.pop(0))
        fake.kwargs = kwargs
        self.created.append(fake)
        return fake


class EvalLLMTests(unittest.IsolatedAsyncioTestCase):
    async def test_generate_parses_visible_text_and_records_options(self):
        requests = []

        def handler(request):
            requests.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={
                    "message": {"content": "привет <think>секрет</think>"},
                    "done_reason": "stop",
                    "prompt_eval_count": 321,
                    "eval_count": 12,
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            llm = EvalLLM(
                model="test-model",
                base_url="http://ollama.test",
                seed=7,
                think=False,
                client=client,
            )
            answer = await llm.generate(
                [{"role": "user", "content": "как дела"}],
                is_detailed_request=True,
                system_prompt="система",
            )

        self.assertEqual(answer, "привет")
        payload = requests[0]
        self.assertEqual(payload["model"], "test-model")
        self.assertFalse(payload["think"])
        self.assertEqual(payload["messages"][0], {"role": "system", "content": "система"})
        self.assertEqual(payload["messages"][1]["content"], "как дела")
        options = payload["options"]
        self.assertEqual(options["num_predict"], 2400)
        self.assertEqual(options["temperature"], 0.70)
        self.assertEqual(options["num_ctx"], 16384)
        self.assertEqual(options["top_p"], 0.90)
        self.assertEqual(options["repeat_penalty"], 1.20)
        self.assertEqual(options["repeat_last_n"], 160)
        self.assertEqual(options["seed"], 7)

        self.assertEqual(len(llm.calls), 1)
        call = llm.calls[0]
        self.assertEqual(call["prompt_eval_count"], 321)
        self.assertEqual(call["eval_count"], 12)
        self.assertEqual(call["done_reason"], "stop")
        self.assertEqual(call["seed"], 7)
        self.assertEqual(call["options"]["num_predict"], 2400)
        self.assertIsInstance(call["latency_ms"], int)

    async def test_generate_uses_coding_and_short_answer_budgets(self):
        requests = []

        def handler(request):
            requests.append(json.loads(request.content))
            return httpx.Response(
                200,
                json={"message": {"content": "ок"}, "done_reason": "stop"},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            llm = EvalLLM(think=True, client=client)
            await llm.generate(
                [{"role": "user", "content": "код"}], is_coding_request=True
            )
            await llm.generate(
                [{"role": "user", "content": "коротко"}],
                short_answer=True,
            )

        coding, short = requests
        self.assertTrue(coding["think"])
        self.assertEqual(coding["options"]["num_predict"], 4500)
        self.assertEqual(coding["options"]["temperature"], 0.60)
        self.assertFalse(short["think"])
        self.assertEqual(short["options"]["num_predict"], 420)
        self.assertEqual(short["options"]["temperature"], 0.75)

    async def test_generate_retries_without_thinking_on_empty_visible_text(self):
        requests = []

        def handler(request):
            payload = json.loads(request.content)
            requests.append(payload)
            first = len(requests) == 1
            return httpx.Response(
                200,
                json={
                    "message": {"content": "" if first else "видно"},
                    "done_reason": "stop",
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            llm = EvalLLM(think=True, seed=5, client=client)
            answer = await llm.generate(
                [{"role": "user", "content": "вопрос"}]
            )

        self.assertEqual(answer, "видно")
        self.assertEqual([p["think"] for p in requests], [True, False])
        self.assertEqual(requests[0]["options"]["num_predict"], CHAT_THINK_BUDGET)
        self.assertEqual(requests[1]["options"]["num_predict"], NUM_PREDICT_CHAT)
        self.assertEqual([p["options"]["seed"] for p in requests], [5, 5])
        self.assertEqual(len(llm.calls), 2)

    async def test_generate_drops_length_cut_when_complete(self):
        def handler(request):
            return httpx.Response(
                200,
                json={
                    "message": {"content": "обрезано"},
                    "done_reason": "length",
                },
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            llm = EvalLLM(client=client)
            answer = await llm.generate(
                [{"role": "user", "content": "код"}], complete=True
            )

        self.assertEqual(answer, "")
        self.assertEqual(llm.calls[0]["done_reason"], "length")

    async def test_eval_llm_retries_without_thinking_when_thinking_is_truncated(self):
        requests = []

        def handler(request):
            payload = json.loads(request.content)
            requests.append(payload)
            if len(requests) == 1:
                return httpx.Response(
                    200,
                    json={
                        "message": {"content": "обрезано"},
                        "done_reason": "length",
                    },
                )
            return httpx.Response(
                200,
                json={"message": {"content": "полный"}, "done_reason": "stop"},
            )

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            llm = EvalLLM(think=True, client=client)
            answer = await llm.generate(
                [{"role": "user", "content": "вопрос"}], complete=True
            )

        self.assertEqual(answer, "полный")
        self.assertEqual([p["think"] for p in requests], [True, False])

    async def test_generate_raises_and_records_http_error(self):
        def handler(request):
            return httpx.Response(500, json={"error": "boom"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            llm = EvalLLM(client=client)
            with self.assertRaises(httpx.HTTPStatusError):
                await llm.generate([{"role": "user", "content": "вопрос"}])

        self.assertEqual(len(llm.calls), 1)
        self.assertIn("HTTPStatusError", llm.calls[0]["error"])

    async def test_generate_raises_and_records_timeout(self):
        def handler(request):
            raise httpx.ReadTimeout("too slow", request=request)

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            llm = EvalLLM(client=client)
            with self.assertRaises(httpx.ReadTimeout):
                await llm.generate([{"role": "user", "content": "вопрос"}])

        self.assertEqual(len(llm.calls), 1)
        self.assertIn("ReadTimeout", llm.calls[0]["error"])


class SeedTests(unittest.IsolatedAsyncioTestCase):
    async def test_seed_applies_setup_and_base_kents(self):
        case = make_case(
            setup={
                "author_notes": "Играет в шахматы",
                "chat_lore": "В этой конфе любят чай",
                "safe_mode": True,
            }
        )
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        async with Database(root / "seed.db") as db:
            await runner._seed(db, case, runner.PRIVATE_CHAT_ID)
            profile = await db.run(Repository.get_user_profile, runner.AUTHOR_ID)
            chat = await db.run(Repository.get_chat_profile, runner.PRIVATE_CHAT_ID)
            mode = await db.run(
                Repository.get_chat_reply_mode, runner.PRIVATE_CHAT_ID
            )
            kents = await db.run(Repository.get_all_kents)

        self.assertEqual(profile["user_name"], runner.AUTHOR_USERNAME)
        self.assertIn("Играет в шахматы", profile["persona_notes"])
        self.assertEqual(chat["chat_lore"], "В этой конфе любят чай")
        self.assertEqual(mode, "safe")
        self.assertTrue(kents)

    async def test_seed_applies_reply_mode_tone_and_lore_level(self):
        case = make_case(
            setup={"reply_mode": "rofl", "tone": 3, "lore_level": 0}
        )
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        async with Database(root / "reply.db") as db:
            await runner._seed(db, case, runner.PRIVATE_CHAT_ID)
            settings = await db.run(
                Repository.get_chat_reply_settings, runner.PRIVATE_CHAT_ID
            )

        self.assertEqual(settings.mode, "rofl")
        self.assertEqual(settings.style.tone, 3)
        self.assertEqual(settings.style.lore, 0)


class FixtureHelperTests(unittest.TestCase):
    def test_search_evidence_splits_urls_and_keeps_snippets(self):
        evidence = runner._search_evidence(
            {
                "search_snippets": "Источник 1: RTX 3070 стоит дорого",
                "search_urls": (
                    "https://a.example/one\n"
                    "https://b.example/two, https://c.example/three\n\n"
                ),
            }
        )

        self.assertEqual(evidence.snippets, "Источник 1: RTX 3070 стоит дорого")
        self.assertEqual(
            evidence.urls,
            (
                "https://a.example/one",
                "https://b.example/two",
                "https://c.example/three",
            ),
        )

    def test_search_evidence_defaults_are_empty(self):
        empty = runner._search_evidence({})

        self.assertEqual(empty.snippets, "")
        self.assertEqual(empty.urls, ())
        self.assertEqual(runner._search_evidence(None).urls, ())

    def test_reply_to_message_resolves_user_and_bot_turns(self):
        case = make_case(
            messages=(
                "Спермер, какая карта у Коляна?",
                {"role": "assistant", "content": "У Коляна RTX 3060"},
                "А точно?",
            ),
            reply_to=2,
        )

        target = runner._reply_to_message(case, runner.PRIVATE_CHAT_ID)

        self.assertEqual(target.message_id, 2)
        self.assertEqual(target.text, "У Коляна RTX 3060")
        self.assertEqual(target.from_user.id, runner.BOT_ID)

        user_target = runner._reply_to_message(
            make_case(messages=("вопрос", "уточнение"), reply_to=1),
            runner.PRIVATE_CHAT_ID,
        )
        self.assertEqual(user_target.message_id, 1)
        self.assertEqual(user_target.text, "вопрос")
        self.assertEqual(user_target.from_user.id, runner.AUTHOR_ID)

        self.assertIsNone(runner._reply_to_message(make_case(), runner.PRIVATE_CHAT_ID))


class BuildBotTests(unittest.IsolatedAsyncioTestCase):
    async def test_bot_has_awaitable_photo_and_download_mocks(self):
        bot = runner._build_bot()

        self.assertIsInstance(bot.send_photo, AsyncMock)
        self.assertIsInstance(bot.download, AsyncMock)

        await bot.send_photo(1, photo=b"png", caption="подпись")

        bot.send_photo.assert_awaited_once()
        self.assertEqual(bot.send_photo.await_args.kwargs["caption"], "подпись")


class RunCaseTests(unittest.IsolatedAsyncioTestCase):
    async def test_success_runs_real_pipeline_with_history(self):
        case = make_case(messages=("первый вопрос", "привет братан"))
        llm = FakeLLM(["Здорово"])
        with patch.object(runner, "_evaluate_case", return_value=dict(PASSED)):
            result = await run_case(case, RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["text"], "Здорово")
        self.assertEqual(result["retries"], 0)
        self.assertEqual(result["seed"], 42)
        self.assertEqual(result["error"], None)
        self.assertEqual(result["quality"], PASSED)
        self.assertEqual(len(result["llm_calls"]), 1)
        self.assertIsNone(result["queue_wait_ms"])
        self.assertIn("первый вопрос", str(llm.requests[0]["messages"]))

    async def test_assistant_turns_keep_assistant_role_in_history(self):
        case = make_case(
            messages=(
                "Спермер, у меня монитор LG 27GP850.",
                {"role": "assistant", "content": "Норм монитор, у меня трубка битая"},
                {"role": "user", "content": "Спермер, напомни, какой у меня монитор?"},
            )
        )
        llm = FakeLLM(["LG 27GP850"])

        with patch.object(runner, "_evaluate_case", return_value=dict(PASSED)):
            result = await run_case(case, RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        history = llm.requests[0]["messages"]
        self.assertIn(
            {"role": "assistant", "content": "Норм монитор, у меня трубка битая"},
            history,
        )
        self.assertNotIn(
            {"role": "user", "content": "Норм монитор, у меня трубка битая"},
            history,
        )
        self.assertTrue(
            any(
                turn["role"] == "user" and "LG 27GP850" in turn["content"]
                for turn in history
            )
        )

    async def test_reply_to_assistant_builds_reply_thread_context(self):
        case = make_case(
            messages=(
                "Спермер, какая карта у Коляна?",
                {"role": "assistant", "content": "У Коляна RTX 3060"},
                "А точно?",
            ),
            reply_to=2,
        )
        llm = FakeLLM(["Да, точно, 3060"])

        with patch.object(runner, "_evaluate_case", return_value=dict(PASSED)):
            result = await run_case(case, RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        joined = "\n".join(
            turn["content"] for turn in llm.requests[0]["messages"]
        )
        self.assertIn("Контекст реплая", joined)
        self.assertIn("какая карта у Коляна", joined)
        self.assertIn("У Коляна RTX 3060", joined)

    async def test_author_notes_reach_the_model(self):
        case = make_case(
            messages=("кто я?",),
            setup={"author_notes": "Играет в шахматы"},
        )
        llm = FakeLLM(["Кофе и шахматы"])
        with patch.object(runner, "_evaluate_case", return_value=dict(PASSED)):
            result = await run_case(case, RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        self.assertIn("Играет в шахматы", str(llm.requests[0]["messages"]))

    async def test_pipeline_retry_is_counted(self):
        llm = FakeLLM(["", "Норм братан"])
        with patch.object(runner, "_evaluate_case", return_value=dict(PASSED)):
            result = await run_case(make_case(), RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["text"], "Норм братан")
        self.assertEqual(len(llm.requests), 2)
        self.assertEqual(result["retries"], 1)

    async def test_silent_pipeline_is_empty(self):
        llm = FakeLLM([])
        with patch.object(
            runner,
            "_evaluate_case",
            return_value={"passed": False, "expect_failed": [], "forbid_hit": [], "length_ok": False},
        ):
            result = await run_case(make_case(messages=("   ",)), RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "empty")
        self.assertEqual(result["text"], "")
        self.assertEqual(result["retries"], 0)

    async def test_llm_exception_becomes_error_status(self):
        llm = FakeLLM([RuntimeError("boom")])
        with patch.object(runner, "_evaluate_case", return_value=dict(PASSED)):
            result = await run_case(make_case(), RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "error")
        self.assertIn("RuntimeError: boom", result["error"])
        self.assertEqual(len(result["llm_calls"]), 1)

    async def test_llm_timeout_becomes_timeout_status(self):
        llm = FakeLLM([httpx.ReadTimeout("too slow")])
        with patch.object(runner, "_evaluate_case", return_value=dict(PASSED)):
            result = await run_case(make_case(), RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "timeout")
        self.assertIn("ReadTimeout", result["error"])

    async def test_prompt_over_budget_is_flagged(self):
        llm = FakeLLM(["Норм братан"], prompt_eval_count=TOKEN_TARGET + 1)
        with patch.object(runner, "_evaluate_case", return_value=dict(PASSED)):
            result = await run_case(make_case(), RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "overbudget")

    async def test_llm_overbudget_flag_is_honoured(self):
        llm = FakeLLM(["Норм братан"], overbudget=True)
        with patch.object(runner, "_evaluate_case", return_value=dict(PASSED)):
            result = await run_case(make_case(), RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "overbudget")

    async def test_quality_failure_is_reported_without_error_status(self):
        quality = {
            "passed": False,
            "expect_failed": ["кофе"],
            "forbid_hit": [],
            "length_ok": True,
        }
        llm = FakeLLM(["Норм братан"])
        with patch.object(runner, "_evaluate_case", return_value=quality):
            result = await run_case(make_case(), RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["quality"], quality)

    async def test_missing_dataset_surfaces_clear_error(self):
        llm = FakeLLM(["Норм братан"])
        with patch.dict(sys.modules, {"scripts.eval.dataset": None}):
            result = await run_case(make_case(), RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "error")
        self.assertIn("scripts.eval.dataset", result["error"])
        self.assertFalse(result["quality"]["passed"])

    async def test_supergroup_case_mentions_the_bot(self):
        llm = FakeLLM(["Здорово"])
        case = make_case(messages=("как сам?",), chat_type="supergroup")
        with patch.object(runner, "_evaluate_case", return_value=dict(PASSED)):
            result = await run_case(case, RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        self.assertIn("как сам?", str(llm.requests[0]["messages"]))

    async def test_quality_uses_the_real_dataset_evaluator(self):
        case = make_case(expect=(r"Здорово",), forbid=(r"пока",))
        llm = FakeLLM(["Здорово"])
        result = await run_case(case, RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["quality"]["passed"])
        self.assertEqual(result["quality"]["expect_failed"], [])
        self.assertEqual(result["quality"]["forbid_hit"], [])

    async def test_runner_calls_plain_pipeline_without_force_flags(self):
        fake_process = AsyncMock()
        llm = FakeLLM([])
        with (
            patch.object(runner, "process_chat_message", fake_process),
            patch.object(runner, "_evaluate_case", return_value=dict(PASSED)),
        ):
            result = await run_case(
                make_case(messages=("вчера", "сегодня")), RunConfig(), 42, llm=llm
            )

        self.assertEqual(result["status"], "empty")
        message = fake_process.await_args.args[0]
        kwargs = fake_process.await_args.kwargs
        self.assertEqual(message.text, "сегодня")
        self.assertEqual(message.message_id, 2)
        self.assertTrue(hasattr(message, "answer"))
        self.assertTrue(hasattr(message, "reply"))
        self.assertTrue(hasattr(message, "react"))
        self.assertEqual(set(kwargs), {"db", "llm"})
        self.assertIs(kwargs["llm"], llm)

    async def test_force_gpu_query_is_forwarded_from_setup(self):
        fake_process = AsyncMock()
        llm = FakeLLM([])
        with (
            patch.object(runner, "process_chat_message", fake_process),
            patch.object(runner, "_evaluate_case", return_value=dict(PASSED)),
        ):
            await run_case(
                make_case(setup={"force_gpu_query": "RTX 3070"}),
                RunConfig(),
                42,
                llm=llm,
            )
        self.assertEqual(
            fake_process.await_args.kwargs["force_gpu_query"], "RTX 3070"
        )

    async def test_force_search_and_media_queries_are_forwarded(self):
        fake_process = AsyncMock()
        llm = FakeLLM([])
        with (
            patch.object(runner, "process_chat_message", fake_process),
            patch.object(runner, "_evaluate_case", return_value=dict(PASSED)),
        ):
            await run_case(
                make_case(
                    setup={
                        "force_search_query": "цена rtx 3070",
                        "force_booru_query": "mlp, solo, safe",
                        "force_image_query": "tf2 scout",
                    }
                ),
                RunConfig(),
                42,
                llm=llm,
            )

        kwargs = fake_process.await_args.kwargs
        self.assertEqual(kwargs["force_search_query"], "цена rtx 3070")
        self.assertEqual(kwargs["force_booru_query"], "mlp, solo, safe")
        self.assertEqual(kwargs["force_image_query"], "tf2 scout")
        self.assertNotIn("force_gpu_query", kwargs)

    async def test_search_fixture_reaches_the_model_and_source_urls(self):
        case = make_case(
            messages=("сколько стоит rtx 3070",),
            setup={
                "force_search_query": "цена rtx 3070",
                "web_search": True,
                "search_snippets": "RTX 3070 стоит 50000 рублей",
                "search_urls": (
                    "https://shop.example/rtx\nhttps://news.example/rtx"
                ),
            },
        )
        llm = FakeLLM(["Примерно 50000 рублей"])
        result = await run_case(case, RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        self.assertIn("50000 рублей", str(llm.requests[0]["messages"]))
        self.assertIn("https://shop.example/rtx", result["text"])
        self.assertTrue(result["quality"]["passed"])

    async def test_booru_fixture_caption_becomes_evaluable_text(self):
        case = make_case(
            messages=("скинь буру",),
            expect=(r"Держи",),
            setup={"force_booru_query": "mlp, solo, safe", "booru_art": True},
        )
        llm = FakeLLM(["Держи буру-слоп"])
        with patch("sanya.services.chat.ask_booru_confirmation", AsyncMock()) as ask:
            result = await run_case(case, RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["text"], "Держи буру-слоп")
        self.assertTrue(result["quality"]["passed"])
        ask.assert_not_awaited()

    async def test_image_fixture_caption_becomes_evaluable_text(self):
        case = make_case(
            messages=("скинь пикчу", "tf2 scout"),
            expect=(r"Держи",),
            setup={"force_image_query": "tf2 scout", "image_art": True},
        )
        llm = FakeLLM(["Держи пикчу"])
        result = await run_case(case, RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["text"], "Держи пикчу")
        self.assertTrue(result["quality"]["passed"])

    async def test_photo_vision_fixture_reaches_the_model(self):
        case = make_case(
            messages=("Спермер, что на фото?",),
            setup={"photo": True, "vision_text": "На фото RTX 3070"},
        )
        llm = FakeLLM(["На фото RTX 3070, всё честно"])
        with patch.object(runner, "_evaluate_case", return_value=dict(PASSED)):
            result = await run_case(case, RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["text"])
        llm.describe_image.assert_awaited_once()
        self.assertIn("На фото RTX 3070", str(llm.requests[0]["messages"]))

    async def test_photo_ocr_fixture_reaches_the_model(self):
        case = make_case(
            messages=("Спермер, что написано на скриншоте?",),
            setup={"photo": True, "ocr_text": "Цена: 25 000 руб."},
        )
        llm = FakeLLM(["Цена: 25 000 руб., норм"])
        ocr_mock = AsyncMock(return_value="Цена: 25 000 руб.")
        with (
            patch.object(runner, "_vision_ocr_mock", return_value=ocr_mock),
            patch.object(runner, "_evaluate_case", return_value=dict(PASSED)),
        ):
            result = await run_case(case, RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["text"])
        ocr_mock.assert_awaited_once()
        self.assertIn("Цена: 25 000 руб.", str(llm.requests[0]["messages"]))

    async def test_web_search_is_disabled_for_the_pipeline(self):
        seen = []

        def spy(mode, *, enabled, insult):
            seen.append(enabled)
            return real_may_search(mode, enabled=enabled, insult=insult)

        llm = FakeLLM(["Норм братан"])
        with (
            patch.object(runner, "_evaluate_case", return_value=dict(PASSED)),
            patch("sanya.services.chat.may_search", side_effect=spy),
        ):
            result = await run_case(make_case(), RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(seen, [False])

    async def test_web_search_fixture_enables_search(self):
        seen = []

        def spy(mode, *, enabled, insult):
            seen.append(enabled)
            return False

        llm = FakeLLM(["Норм братан"])
        with (
            patch.object(runner, "_evaluate_case", return_value=dict(PASSED)),
            patch("sanya.services.chat.may_search", side_effect=spy),
        ):
            result = await run_case(
                make_case(setup={"web_search": True}), RunConfig(), 42, llm=llm
            )

        self.assertEqual(result["status"], "ok")
        self.assertEqual(seen, [True])

    async def test_random_is_seeded_per_run(self):
        import random as random_module

        random_module.seed(999)
        with patch.object(runner, "_evaluate_case", return_value=dict(PASSED)):
            await run_case(make_case(), RunConfig(), 7, llm=FakeLLM(["Норм братан"]))
        after_first = random_module.random()

        random_module.seed(999)
        with patch.object(runner, "_evaluate_case", return_value=dict(PASSED)):
            await run_case(make_case(), RunConfig(), 7, llm=FakeLLM(["Норм братан"]))
        after_second = random_module.random()

        self.assertEqual(after_first, after_second)

    async def test_wait_for_timeout_is_reported(self):
        class SlowLLM(FakeLLM):
            async def generate(self, *args, **kwargs):
                await asyncio.sleep(5)
                return "поздно"

        with patch.object(runner, "_evaluate_case", return_value=dict(PASSED)):
            result = await run_case(
                make_case(),
                RunConfig(timeout=0.05),
                42,
                llm=SlowLLM(),
            )

        self.assertEqual(result["status"], "timeout")


class RunCasesTests(unittest.IsolatedAsyncioTestCase):
    async def test_manifest_and_summary(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        dataset = root / "cases.jsonl"
        dataset.write_text('{"id": "case-1"}\n', encoding="utf-8")
        cases = [
            make_case(id="ok-case"),
            make_case(id="empty-case", messages=("   ",)),
        ]
        factory = FakeEvalLLMFactory([["Здорово"], []])

        def fake_evaluate(case, text):
            passed = bool(text.strip())
            return {
                "passed": passed,
                "expect_failed": [] if passed else ["x"],
                "forbid_hit": [],
                "length_ok": passed,
            }

        config = RunConfig(model="m", base_url="http://ollama.test", seeds=(42,))
        with (
            patch.object(runner, "EvalLLM", factory),
            patch.object(runner, "_evaluate_case", side_effect=fake_evaluate),
        ):
            report = await run_cases(cases, config, dataset_path=dataset)

        manifest = report["manifest"]
        self.assertEqual(manifest["model"], "m")
        self.assertEqual(manifest["base_url"], "http://ollama.test")
        self.assertEqual(manifest["seeds"], [42])
        self.assertFalse(manifest["think"])
        self.assertEqual(manifest["dataset_path"], str(dataset))
        self.assertEqual(
            manifest["dataset_sha256"],
            hashlib.sha256(dataset.read_bytes()).hexdigest(),
        )
        self.assertEqual(len(manifest["prompts_sha256"]), 64)
        self.assertTrue(manifest["created_at"])
        self.assertTrue(manifest["python"])
        self.assertTrue(manifest["platform"])

        summary = report["summary"]
        self.assertEqual(summary["total"], 2)
        self.assertEqual(summary["evaluated"], 2)
        self.assertEqual(summary["coverage"], 1.0)
        self.assertEqual(summary["passed"], 1)
        self.assertEqual(summary["quality"], 0.5)
        self.assertEqual(summary["statuses"]["ok"], 1)
        self.assertEqual(summary["statuses"]["empty"], 1)
        self.assertEqual(len(report["cases"]), 2)
        self.assertEqual(len(factory.created), 2)
        self.assertEqual(factory.created[0].kwargs["seed"], 42)
        self.assertEqual(factory.created[0].aclose_calls, 1)

    async def test_multiple_seeds_expand_the_report(self):
        factory = FakeEvalLLMFactory([["раз"], ["два"]])
        config = RunConfig(seeds=(1, 2))
        with (
            patch.object(runner, "EvalLLM", factory),
            patch.object(runner, "_evaluate_case", return_value=dict(PASSED)),
        ):
            report = await run_cases([make_case()], config)

        self.assertEqual([case["seed"] for case in report["cases"]], [1, 2])
        self.assertEqual(report["summary"]["total"], 2)
        self.assertEqual(report["summary"]["statuses"]["ok"], 2)
        self.assertEqual(report["manifest"]["seeds"], [1, 2])

    def test_summary_separates_flaky_cases(self):
        results = [
            {"status": "ok", "flaky": False, "quality": {"passed": True}},
            {"status": "ok", "flaky": False, "quality": {"passed": False}},
            {"status": "ok", "flaky": True, "quality": {"passed": False}},
        ]
        summary = runner._summary(results)
        self.assertEqual(summary["quality"], 1 / 3)
        self.assertEqual(summary["stable_total"], 2)
        self.assertEqual(summary["stable_passed"], 1)
        self.assertEqual(summary["stable_quality"], 0.5)
        self.assertEqual(summary["flaky_total"], 1)
        self.assertEqual(summary["flaky_failed"], 1)

    async def test_missing_dataset_evaluator_raises_clear_error(self):
        with patch.dict(sys.modules, {"scripts.eval.dataset": None}):
            with self.assertRaises(RuntimeError) as ctx:
                runner._evaluate_case(make_case(), "текст")

        self.assertIn("scripts.eval.dataset", str(ctx.exception))


class GitShaTests(unittest.TestCase):
    def test_env_override_wins(self):
        with (
            patch.dict(os.environ, {"GIT_SHA": " abc1234 "}),
            patch.object(
                runner.subprocess,
                "run",
                side_effect=AssertionError("git must not run when GIT_SHA is set"),
            ),
        ):
            self.assertEqual(runner._git_sha(), "abc1234")

    def test_invalid_env_falls_through_to_revision(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "REVISION").write_text("deadbeefcafe\n", encoding="utf-8")
        with (
            patch.dict(os.environ, {"GIT_SHA": "not-a-sha"}),
            patch.object(runner, "REPO_ROOT", root),
            patch.object(runner.subprocess, "run", side_effect=FileNotFoundError),
        ):
            self.assertEqual(runner._git_sha(), "deadbeefcafe")

    def test_revision_fallback_when_git_is_missing(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "REVISION").write_text("0123456789abcdef\n", encoding="utf-8")
        with (
            patch.dict(os.environ, {"GIT_SHA": ""}),
            patch.object(runner, "REPO_ROOT", root),
            patch.object(runner.subprocess, "run", side_effect=FileNotFoundError),
        ):
            self.assertEqual(runner._git_sha(), "0123456789abcdef")

    def test_revision_fallback_when_git_fails(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "REVISION").write_text("fedcba9876543210\n", encoding="utf-8")
        result = SimpleNamespace(returncode=128, stdout="")
        with (
            patch.dict(os.environ, {"GIT_SHA": ""}),
            patch.object(runner, "REPO_ROOT", root),
            patch.object(runner.subprocess, "run", return_value=result),
        ):
            self.assertEqual(runner._git_sha(), "fedcba9876543210")

    def test_revision_in_working_directory_is_used(self):
        repo_root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cwd = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (cwd / "REVISION").write_text("abcdef1234567890\n", encoding="utf-8")
        result = SimpleNamespace(returncode=1, stdout="")
        with (
            patch.dict(os.environ, {"GIT_SHA": ""}),
            patch.object(runner, "REPO_ROOT", repo_root),
            patch.object(runner.Path, "cwd", return_value=cwd),
            patch.object(runner.subprocess, "run", return_value=result),
        ):
            self.assertEqual(runner._git_sha(), "abcdef1234567890")

    def test_empty_when_no_source_is_available(self):
        repo_root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        cwd = Path(self.enterContext(tempfile.TemporaryDirectory()))
        result = SimpleNamespace(returncode=1, stdout="")
        with (
            patch.dict(os.environ, {"GIT_SHA": ""}),
            patch.object(runner, "REPO_ROOT", repo_root),
            patch.object(runner.Path, "cwd", return_value=cwd),
            patch.object(runner.subprocess, "run", return_value=result),
        ):
            self.assertEqual(runner._git_sha(), "")

    def test_invalid_revision_file_is_ignored(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        (root / "REVISION").write_text("not-a-commit-sha\n", encoding="utf-8")
        with (
            patch.dict(os.environ, {"GIT_SHA": ""}),
            patch.object(runner, "REPO_ROOT", root),
            patch.object(runner.subprocess, "run", side_effect=FileNotFoundError),
        ):
            self.assertEqual(runner._git_sha(), "")


class CommandDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def _run(self, command, text, **overrides):
        case = make_case(messages=(text,), command=command, **overrides)
        return await run_case(case, RunConfig(), 42, llm=FakeLLM([]))

    async def test_search_command_enqueues_search_query(self):
        result = await self._run("search", "/s 4070 авито")

        self.assertEqual(result["status"], "ok")
        self.assertEqual(
            result["text"],
            "enqueue kind=search force_search_query='4070 авито'",
        )
        self.assertEqual(result["llm_calls"], [])

    async def test_pic_command_enqueues_image_query(self):
        result = await self._run("pic", "/pic микротик")

        self.assertEqual(result["status"], "ok")
        self.assertIn("kind=image", result["text"])
        self.assertIn("force_image_query='микротик'", result["text"])

    async def test_pic_with_booru_word_enqueues_booru(self):
        result = await self._run("pic", "/pic booru mlp solo")

        self.assertEqual(result["status"], "ok")
        self.assertIn("kind=booru", result["text"])
        self.assertIn("force_booru_query='booru mlp solo'", result["text"])

    async def test_slop_command_enqueues_slop_query(self):
        result = await self._run("slop", "/slop landscape, general")

        self.assertEqual(result["status"], "ok")
        self.assertIn("kind=slop", result["text"])
        self.assertIn("force_booru_query='landscape, general'", result["text"])
        self.assertIn("slop=True", result["text"])

    async def test_booru_without_args_replies_with_hint(self):
        result = await self._run("booru", "/booru")

        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["text"].startswith("Напиши че искать на буру/р34"))

    async def test_code_command_enqueues_code_generation(self):
        result = await self._run("code", "/код Python сортировка")

        self.assertEqual(result["status"], "ok")
        self.assertIn("kind=code", result["text"])
        self.assertIn("Python сортировка", result["text"])

    async def test_prompt_command_enqueues_prompt_generation(self):
        result = await self._run("prompt", "/промпт пони трамвай")

        self.assertEqual(result["status"], "ok")
        self.assertIn("kind=prompt", result["text"])
        self.assertIn("пони трамвай", result["text"])

    async def test_gpu_command_enqueues_gpu_review(self):
        result = await self._run("gpu", "/оцени RTX 3070")

        self.assertEqual(result["status"], "ok")
        self.assertIn("kind=gpu_review", result["text"])
        self.assertIn("force_gpu_query='RTX 3070'", result["text"])

    async def test_help_command_returns_reply(self):
        result = await self._run("help", "/help")

        self.assertEqual(result["status"], "ok")
        self.assertTrue(result["text"].strip())
        self.assertIn("Справка", result["text"])

    async def test_idea_command_asks_for_confirmation(self):
        result = await self._run("idea", "/идея")

        self.assertEqual(result["status"], "ok")
        self.assertIn("Идея может быть откровенной", result["text"])

    async def test_unknown_command_becomes_error(self):
        result = await self._run("nope", "/nope")

        self.assertEqual(result["status"], "error")
        self.assertIn("unknown eval command", result["error"])

    async def test_command_in_supergroup_is_used_verbatim(self):
        case = make_case(
            chat_type="supergroup", messages=("/s 4070 авито",), command="search"
        )

        self.assertEqual(runner._incoming_text(case), "/s 4070 авито")


class CommandResultTextTests(unittest.TestCase):
    def test_queue_item_wins_and_drops_none_and_prefetched(self):
        queue = runner.FakeRequestQueue()
        queue.items.append(
            {
                "force_search_query": "4070 авито",
                "prefetched_search": object(),
                "is_proactive": None,
            }
        )
        message = SimpleNamespace()

        text = runner._command_result_text(queue, message)

        self.assertEqual(text, "enqueue kind=search force_search_query='4070 авито'")

    def test_falls_back_to_last_reply(self):
        message = SimpleNamespace(
            reply=AsyncMock(), answer=AsyncMock()
        )
        message.reply.return_value = SimpleNamespace()
        queue = runner.FakeRequestQueue()

        # await_count stays zero on a plain AsyncMock until it is awaited.
        self.assertEqual(runner._command_result_text(queue, message), "")

        async def exercise():
            await message.reply("старое")
            await message.reply("новое")
            return runner._command_result_text(queue, message)

        self.assertEqual(asyncio.run(exercise()), "новое")


class CommandEndToEndTests(unittest.IsolatedAsyncioTestCase):
    """``command_e2e`` runs the handler, the real queue worker and the pipeline."""

    async def test_search_command_reaches_pipeline_and_llm_answer(self):
        case = make_case(
            messages=("/s RTX 3070",),
            command="search",
            command_e2e=True,
            expect=(r"3070", r"8 GB"),
            setup={
                "web_search": True,
                "search_snippets": "RTX 3070 has 8 GB GDDR6",
            },
        )
        llm = FakeLLM(["У 3070 8 GB GDDR6, норм карта"])

        result = await run_case(case, RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        self.assertIn("3070", result["text"])
        self.assertIn("8 GB", result["text"])
        self.assertTrue(result["quality"]["passed"])
        # The fixture snippet proves the handler reached process_chat_message.
        self.assertIn("RTX 3070 has 8 GB GDDR6", str(llm.requests[0]["messages"]))

    async def test_booru_command_caption_is_the_answer(self):
        case = make_case(
            messages=("/booru mlp, solo, safe",),
            command="booru",
            command_e2e=True,
            setup={"booru_art": True},
        )
        llm = FakeLLM(["Держи буру-слоп"])

        result = await run_case(case, RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["text"], "Держи буру-слоп")

    async def test_pic_command_caption_is_the_answer(self):
        case = make_case(
            messages=("/pic трамвай ночью",),
            command="pic",
            command_e2e=True,
            setup={"image_art": True},
        )
        llm = FakeLLM(["Держи пикчу с трамваем"])

        result = await run_case(case, RunConfig(), 42, llm=llm)

        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["text"], "Держи пикчу с трамваем")

    async def test_reply_only_command_times_out_without_hanging(self):
        case = make_case(
            messages=("/booru",),
            command="booru",
            command_e2e=True,
        )
        started = monotonic()

        result = await run_case(
            case, RunConfig(timeout=0.1), 42, llm=FakeLLM([])
        )

        self.assertEqual(result["status"], "timeout")
        self.assertIn("command did not enqueue", result["error"])
        self.assertLess(monotonic() - started, 5)

    async def test_non_e2e_command_still_uses_fake_queue(self):
        case = make_case(
            messages=("/s 4070 авито",),
            command="search",
            command_e2e=False,
        )

        result = await run_case(case, RunConfig(), 42, llm=FakeLLM([]))

        self.assertEqual(result["status"], "ok")
        self.assertEqual(
            result["text"],
            "enqueue kind=search force_search_query='4070 авито'",
        )


class MetricsTests(unittest.IsolatedAsyncioTestCase):
    def _result(
        self,
        *,
        status="ok",
        calls=1,
        latency=100,
        text="привет как дела у тебя сегодня",
        fallback=False,
        command=None,
        queue_wait=None,
        passed=None,
    ):
        if passed is None:
            passed = status == "ok"
        return {
            "id": "case",
            "seed": 42,
            "status": status,
            "text": text,
            "latency_ms": latency,
            "retries": max(0, calls - 1),
            "flaky": False,
            "quality": {"passed": passed},
            "llm_calls": [{} for _ in range(calls)],
            "error": None,
            "fallback": fallback,
            "command": command,
            **({"queue_wait_ms": queue_wait} if queue_wait is not None else {}),
        }

    def test_summary_metrics_aggregate(self):
        results = [
            self._result(calls=2, latency=100, queue_wait=5),
            self._result(
                calls=1,
                latency=300,
                text="привет как дела у тебя брат",
            ),
            self._result(
                calls=1,
                latency=500,
                text="Чёт ответ не собрался",
                fallback=True,
                queue_wait=15,
            ),
            self._result(status="empty", calls=0, latency=10, text=""),
        ]

        metrics = runner._summary(results)["metrics"]

        self.assertAlmostEqual(metrics["first_pass_success"], 2 / 3)
        self.assertAlmostEqual(metrics["no_retry_rate"], 2 / 3)
        self.assertAlmostEqual(metrics["first_pass_quality"], 2 / 3)
        self.assertEqual(
            metrics["llm_calls_per_request"],
            {"mean": 1.0, "median": 1.0, "total": 4},
        )
        self.assertAlmostEqual(metrics["repeat_4gram_rate"], 2 / 7)
        self.assertEqual(metrics["latency_ms"]["count"], 3)
        self.assertEqual(metrics["latency_ms"]["p50"], 300.0)
        self.assertAlmostEqual(metrics["latency_ms"]["p95"], 480.0)
        self.assertEqual(metrics["queue_wait_ms"]["count"], 2)
        self.assertEqual(metrics["queue_wait_ms"]["p50"], 10.0)
        self.assertAlmostEqual(metrics["queue_wait_ms"]["p95"], 14.5)
        self.assertAlmostEqual(metrics["empty_rate"], 0.25)
        self.assertAlmostEqual(metrics["fallback_rate"], 0.25)
        self.assertAlmostEqual(metrics["empty_or_fallback_rate"], 0.5)

    def test_first_pass_quality_separates_quality_from_no_retry(self):
        results = [
            self._result(calls=1, passed=True),
            self._result(calls=1, passed=False),
            self._result(calls=2, passed=True),
        ]

        metrics = runner._summary(results)["metrics"]

        self.assertAlmostEqual(metrics["no_retry_rate"], 2 / 3)
        self.assertAlmostEqual(metrics["first_pass_success"], 2 / 3)
        self.assertAlmostEqual(metrics["first_pass_quality"], 1 / 3)

    def test_summary_metrics_handle_empty_and_old_results(self):
        metrics = runner._summary([])["metrics"]

        self.assertEqual(metrics["first_pass_success"], 0.0)
        self.assertEqual(metrics["no_retry_rate"], 0.0)
        self.assertEqual(metrics["first_pass_quality"], 0.0)
        self.assertIsNone(metrics["llm_calls_per_request"]["mean"])
        self.assertIsNone(metrics["repeat_4gram_rate"])
        self.assertEqual(metrics["latency_ms"], {"p50": None, "p95": None, "count": 0})
        self.assertEqual(metrics["queue_wait_ms"], {"p50": None, "p95": None, "count": 0})

        old = {
            "status": "ok",
            "text": "Ща\nСру\nЗапор",
            "latency_ms": 5,
            "quality": {"passed": False},
            "llm_calls": [{}],
        }
        old_metrics = runner._summary([old])["metrics"]
        self.assertEqual(old_metrics["fallback_rate"], 1.0)

    def test_command_dispatch_text_is_not_counted_as_assistant_answer(self):
        results = [
            self._result(
                calls=0,
                command="search",
                text="enqueue kind=search force_search_query='x'",
            ),
            self._result(
                calls=0,
                command="search",
                text="enqueue kind=search force_search_query='x'",
            ),
        ]

        metrics = runner._summary(results)["metrics"]
        self.assertIsNone(metrics["repeat_4gram_rate"])

    async def test_run_case_marks_fallback_and_run_cases_exposes_metrics(self):
        from sanya.services.render import CHAT_FALLBACK

        llm = FakeLLM([CHAT_FALLBACK])
        with patch.object(runner, "_evaluate_case", return_value=dict(PASSED)):
            result = await run_case(make_case(), RunConfig(), 42, llm=llm)

        self.assertTrue(result["fallback"])
        self.assertIsNone(result["command"])

        factory = FakeEvalLLMFactory([["Здорово"]])
        with (
            patch.object(runner, "EvalLLM", factory),
            patch.object(runner, "_evaluate_case", return_value=dict(PASSED)),
        ):
            report = await run_cases([make_case()], RunConfig())

        self.assertEqual(report["metrics"], report["summary"]["metrics"])
        self.assertEqual(report["metrics"]["first_pass_success"], 1.0)
        self.assertEqual(report["metrics"]["no_retry_rate"], 1.0)
        self.assertEqual(report["metrics"]["first_pass_quality"], 1.0)
        self.assertEqual(report["metrics"]["llm_calls_per_request"]["mean"], 1.0)
        self.assertEqual(report["metrics"]["fallback_rate"], 0.0)
        self.assertEqual(report["metrics"]["queue_wait_ms"]["count"], 0)
        self.assertIsNone(report["metrics"]["queue_wait_ms"]["p50"])
        self.assertTrue(report["cases"][0]["fallback"] is False)

    def test_markdown_report_shows_split_metrics_and_queue_note(self):
        from scripts.eval.report import render_markdown

        result = self._result(calls=1, passed=False)
        summary = runner._summary([result])
        markdown = render_markdown(
            {"cases": [result], "summary": summary, "metrics": summary["metrics"]}
        )

        self.assertIn("| no_retry_rate | 100.0% |", markdown)
        self.assertIn("| first_pass_quality | 0.0% |", markdown)
        self.assertIn("(не измеряется)", markdown)


if __name__ == "__main__":
    unittest.main()
