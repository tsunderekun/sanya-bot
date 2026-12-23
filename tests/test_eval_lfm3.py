import io
import json
import os
import tempfile
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from scripts.eval.dataset import Case
from scripts.finetune import eval_lfm3
from scripts.finetune.eval_lfm3 import (
    EVAL_DIR,
    ChatRequest,
    OllamaError,
    OllamaTimeout,
    build_comparison_markdown,
    chat,
    load_style_cases,
    main,
    model_slugs,
    parse_models,
    parse_seeds,
    render_style_markdown,
    resolve_case_path,
    run_dataset,
    select_case_files,
)


def make_case(**overrides) -> Case:
    values = {
        "id": "a",
        "mode": "chat",
        "chat_type": "private",
        "messages": ("привет",),
        "expect": ("привет",),
    }
    values.update(overrides)
    return Case(**values)


def write_case_file(path: Path, case_id: str = "a", expect: str = "привет") -> None:
    payload = {
        "id": case_id,
        "mode": "chat",
        "chat_type": "private",
        "messages": ["привет"],
        "expect": [expect],
    }
    path.write_text(
        json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8"
    )


class FakeResponse:
    def __init__(self, body: bytes):
        self._body = body

    def read(self) -> bytes:
        return self._body

    def __enter__(self) -> "FakeResponse":
        return self

    def __exit__(self, *exc) -> bool:
        return False


class ParseTests(unittest.TestCase):
    def test_parse_seeds(self):
        self.assertEqual(parse_seeds("42, 1337"), (42, 1337))
        self.assertEqual(parse_seeds("7"), (7,))
        with self.assertRaises(Exception):
            parse_seeds("")
        with self.assertRaises(Exception):
            parse_seeds("42,oops")

    def test_parse_models_splits_commas_and_deduplicates(self):
        self.assertEqual(
            parse_models(["sanya:q4,lfm3:1.7b", "lfm3:1.7b", " other "]),
            ["sanya:q4", "lfm3:1.7b", "other"],
        )
        with self.assertRaises(Exception):
            parse_models([",", " "])

    def test_model_slugs_are_filesystem_safe_and_unique(self):
        self.assertEqual(
            model_slugs(["sanya-llmfan46-heretic:q4", "lfm3:1.7b"]),
            ["sanya-llmfan46-heretic_q4", "lfm3_1.7b"],
        )
        self.assertEqual(model_slugs(["a:b", "a_b"]), ["a_b", "a_b_2"])
        self.assertEqual(
            model_slugs(["a:b", "a_b_2", "a_b"]),
            ["a_b", "a_b_2", "a_b_3"],
        )


class PathTests(unittest.TestCase):
    def test_resolve_case_path_falls_back_to_eval_dir(self):
        self.assertEqual(
            resolve_case_path("cases_p0.jsonl"), EVAL_DIR / "cases_p0.jsonl"
        )

    def test_resolve_case_path_keeps_existing_relative_path(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "cases_custom.jsonl"
            path.write_text("", encoding="utf-8")
            self.assertEqual(
                resolve_case_path(str(path)), path
            )

    def test_select_case_files_reports_and_skips_missing(self):
        with tempfile.TemporaryDirectory() as root:
            existing = Path(root) / "cases_a.jsonl"
            existing.write_text("", encoding="utf-8")
            missing = Path(root) / "cases_b.jsonl"

            kept, gone = select_case_files(
                [str(existing), str(missing)], skip_missing=False
            )
            self.assertEqual(kept, [existing])
            self.assertEqual(gone, [missing])

            stderr = io.StringIO()
            with patch("sys.stderr", stderr):
                kept, gone = select_case_files(
                    [str(existing), str(missing)], skip_missing=True
                )
            self.assertEqual(kept, [existing])
            self.assertEqual(gone, [])
            self.assertIn("пропускаю", stderr.getvalue())


class StyleTests(unittest.TestCase):
    def test_load_style_cases(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "style.jsonl"
            path.write_text(
                '{"prompt":"скажи привет","reference":"привет"}\n'
                "\n"
                '{"prompt":"коротко"}\n',
                encoding="utf-8",
            )
            rows = load_style_cases(path)
            self.assertEqual(len(rows), 2)
            self.assertEqual(rows[0]["reference"], "привет")
            self.assertEqual(rows[1]["reference"], "")

    def test_load_style_cases_rejects_bad_rows(self):
        bad_rows = [
            '{"reference":"x"}\n',
            '{"prompt":""}\n',
            '{"prompt":"x","extra":1}\n',
            '{"prompt":"x"}\nnot json\n',
            '["not an object"]\n',
        ]
        for body in bad_rows:
            with self.subTest(body=body):
                with tempfile.TemporaryDirectory() as root:
                    path = Path(root) / "style.jsonl"
                    path.write_text(body, encoding="utf-8")
                    with self.assertRaises(ValueError):
                        load_style_cases(path)

    def test_render_style_markdown_is_side_by_side_template(self):
        rows = [
            {"prompt": "скажи | привет", "reference": "привет\nмир"},
            {"prompt": "коротко", "reference": ""},
        ]
        markdown = render_style_markdown(rows, ["m1", "m2"], source="style.jsonl")
        self.assertIn("| # | prompt | reference | m1 | m2 |", markdown)
        self.assertIn("скажи \\| привет", markdown)
        self.assertIn("привет<br>мир", markdown)
        self.assertIn("заполняются вручную", markdown)


class HttpTests(unittest.TestCase):
    def _request(self) -> ChatRequest:
        return ChatRequest(
            base_url="http://127.0.0.1:11434/",
            model="m",
            messages=({"role": "user", "content": "привет"},),
            seed=42,
            timeout=5.0,
            options={"temperature": 0.2, "num_predict": 64},
        )

    def test_chat_posts_payload_and_parses_content(self):
        body = json.dumps({"message": {"content": " ответ "}}).encode("utf-8")
        with patch.object(
            eval_lfm3.urllib.request, "urlopen", return_value=FakeResponse(body)
        ) as mocked:
            self.assertEqual(chat(self._request()), " ответ ")

        request = mocked.call_args.args[0]
        self.assertEqual(request.full_url, "http://127.0.0.1:11434/api/chat")
        self.assertEqual(request.get_method(), "POST")
        self.assertEqual(request.get_header("Content-type"), "application/json")
        payload = json.loads(request.data.decode("utf-8"))
        self.assertEqual(payload["model"], "m")
        self.assertEqual(payload["messages"][0]["content"], "привет")
        self.assertFalse(payload["stream"])
        self.assertEqual(payload["options"]["seed"], 42)
        self.assertEqual(payload["options"]["temperature"], 0.2)
        self.assertEqual(payload["options"]["num_predict"], 64)

    def test_chat_maps_http_error(self):
        error = urllib.error.HTTPError(
            "http://x/api/chat",
            404,
            "Not Found",
            {},
            io.BytesIO(b'{"error":"model not found"}'),
        )
        with patch.object(eval_lfm3.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(OllamaError) as raised:
                chat(self._request())
        self.assertIn("404", str(raised.exception))
        self.assertIn("model not found", str(raised.exception))

    def test_chat_maps_timeout(self):
        with patch.object(
            eval_lfm3.urllib.request, "urlopen", side_effect=TimeoutError("slow")
        ):
            with self.assertRaises(OllamaTimeout):
                chat(self._request())

    def test_chat_maps_connection_error(self):
        error = urllib.error.URLError("connection refused")
        with patch.object(eval_lfm3.urllib.request, "urlopen", side_effect=error):
            with self.assertRaises(OllamaError) as raised:
                chat(self._request())
        self.assertIn("нет соединения", str(raised.exception))

    def test_chat_rejects_malformed_bodies(self):
        bodies = [
            b"not json",
            b'{"message":{}}',
            b'["list"]',
            b'{"error":"boom"}',
        ]
        for body in bodies:
            with self.subTest(body=body):
                with patch.object(
                    eval_lfm3.urllib.request,
                    "urlopen",
                    return_value=FakeResponse(body),
                ):
                    with self.assertRaises(OllamaError):
                        chat(self._request())


class RunDatasetTests(unittest.TestCase):
    def test_build_messages_preserves_assistant_roles(self):
        case = make_case(
            messages=(
                "привет",
                {"role": "assistant", "content": "здорово"},
                "как дела?",
            )
        )

        messages = eval_lfm3.build_messages(case, "система")

        self.assertEqual(
            messages,
            (
                {"role": "system", "content": "система"},
                {"role": "user", "content": "привет"},
                {"role": "assistant", "content": "здорово"},
                {"role": "user", "content": "как дела?"},
            ),
        )

    def test_success_summary_and_manifest(self):
        seen: list[ChatRequest] = []

        def fake_chat(request: ChatRequest) -> str:
            seen.append(request)
            return "привет"

        report = run_dataset(
            Path("cases_test.jsonl"),
            [make_case()],
            model="lfm3:1.7b",
            seeds=(42, 1337),
            base_url="http://example",
            system_prompt="sys",
            system_prompt_source="test",
            options={"temperature": 0.1},
            chat_fn=fake_chat,
        )
        self.assertEqual(report["summary"]["total"], 2)
        self.assertEqual(report["summary"]["evaluated"], 2)
        self.assertEqual(report["summary"]["passed"], 2)
        self.assertEqual(report["summary"]["coverage"], 1.0)
        self.assertEqual(report["summary"]["quality"], 1.0)
        self.assertEqual(report["summary"]["statuses"]["ok"], 2)
        self.assertEqual(report["manifest"]["model"], "lfm3:1.7b")
        self.assertEqual(report["manifest"]["seeds"], [42, 1337])
        self.assertEqual(report["manifest"]["base_url"], "http://example")
        self.assertEqual(report["manifest"]["system_prompt_source"], "test")
        self.assertEqual(report["manifest"]["temperature"], 0.1)
        self.assertEqual(seen[0].messages[0]["role"], "system")
        self.assertEqual(seen[0].messages[-1], {"role": "user", "content": "привет"})
        self.assertEqual(seen[0].options, {"temperature": 0.1})

    def test_assistant_turns_are_sent_with_assistant_role(self):
        seen: list[ChatRequest] = []

        def fake_chat(request: ChatRequest) -> str:
            seen.append(request)
            return "ок"

        run_dataset(
            Path("cases_test.jsonl"),
            [
                make_case(
                    messages=(
                        "вопрос",
                        {"role": "assistant", "content": "ответ бота"},
                        "уточнение",
                    )
                )
            ],
            model="m",
            seeds=(42,),
            base_url="http://example",
            system_prompt="sys",
            system_prompt_source="test",
            chat_fn=fake_chat,
        )

        self.assertEqual(
            seen[0].messages,
            (
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "вопрос"},
                {"role": "assistant", "content": "ответ бота"},
                {"role": "user", "content": "уточнение"},
            ),
        )

    def test_failed_expectation_is_recorded(self):
        report = run_dataset(
            Path("cases_test.jsonl"),
            [make_case()],
            model="m",
            seeds=(42,),
            base_url="http://example",
            system_prompt="",
            system_prompt_source="none",
            chat_fn=lambda request: "пока",
        )
        result = report["cases"][0]
        self.assertFalse(result["quality"]["passed"])
        self.assertEqual(result["quality"]["expect_failed"], ["привет"])
        self.assertEqual(report["summary"]["quality"], 0.0)

    def test_error_and_timeout_are_not_evaluated(self):
        def fake_chat(request: ChatRequest) -> str:
            if request.seed == 42:
                raise OllamaError("boom")
            raise OllamaTimeout("slow")

        report = run_dataset(
            Path("cases_test.jsonl"),
            [make_case()],
            model="m",
            seeds=(42, 1337),
            base_url="http://example",
            system_prompt="",
            system_prompt_source="none",
            chat_fn=fake_chat,
        )
        summary = report["summary"]
        self.assertEqual(summary["statuses"]["error"], 1)
        self.assertEqual(summary["statuses"]["timeout"], 1)
        self.assertEqual(summary["evaluated"], 0)
        self.assertEqual(summary["coverage"], 0.0)
        self.assertEqual(summary["quality"], 0.0)
        self.assertIn("boom", report["cases"][0]["error"])

    def test_empty_answer_status_and_allow_empty(self):
        report = run_dataset(
            Path("cases_test.jsonl"),
            [make_case(allow_empty=True, expect=("x",))],
            model="m",
            seeds=(42,),
            base_url="http://example",
            system_prompt="",
            system_prompt_source="none",
            chat_fn=lambda request: "   ",
        )
        result = report["cases"][0]
        self.assertEqual(result["status"], "empty")
        self.assertTrue(result["quality"]["passed"])
        self.assertTrue(result["quality"]["empty_allowed"])

    def test_non_string_answer_is_an_error(self):
        report = run_dataset(
            Path("cases_test.jsonl"),
            [make_case()],
            model="m",
            seeds=(42,),
            base_url="http://example",
            system_prompt="",
            system_prompt_source="none",
            chat_fn=lambda request: None,
        )
        self.assertEqual(report["cases"][0]["status"], "error")
        self.assertIn("не строку", report["cases"][0]["error"])

    def test_on_result_callback(self):
        seen: list[str] = []
        run_dataset(
            Path("cases_test.jsonl"),
            [make_case()],
            model="m",
            seeds=(42,),
            base_url="http://example",
            system_prompt="",
            system_prompt_source="none",
            chat_fn=lambda request: "привет",
            on_result=lambda model, path, result: seen.append(result["id"]),
        )
        self.assertEqual(seen, ["a"])


class ComparisonMarkdownTests(unittest.TestCase):
    def _report(self, model: str, passed: bool) -> dict:
        cases = [
            {
                "id": case_id,
                "seed": 42,
                "status": "ok",
                "text": "привет" if passed else "пока",
                "quality": {
                    "passed": passed,
                    "expect_failed": [] if passed else ["привет"],
                    "forbid_hit": [],
                    "length_ok": True,
                },
            }
            for case_id in ("a", "b")
        ]
        return {
            "manifest": {"model": model, "dataset_sha256": "sha"},
            "cases": cases,
            "summary": eval_lfm3.summarize(cases),
        }

    def test_markdown_has_summary_failures_and_comparison(self):
        from scripts.eval.stats import compare_reports

        baseline = {
            "model": "m1",
            "dataset_label": "cases_p0.jsonl",
            "summary": self._report("m1", True)["summary"],
            "report": self._report("m1", True),
        }
        candidate = {
            "model": "m2",
            "dataset_label": "cases_p0.jsonl",
            "summary": self._report("m2", False)["summary"],
            "report": self._report("m2", False),
        }
        metrics = compare_reports(
            baseline["report"], candidate["report"], allow_model_change=True
        )
        comparisons = [
            {
                "dataset": "cases_p0.jsonl",
                "baseline": "m1",
                "candidate": "m2",
                "metrics": metrics,
            }
        ]
        markdown = build_comparison_markdown(
            [baseline, candidate],
            comparisons,
            meta={
                "created_at": "now",
                "models": ["m1", "m2"],
                "seeds": [42],
                "base_url": "http://x",
                "system_prompt_source": "test",
            },
        )
        self.assertIn("Сводка по датасетам", markdown)
        self.assertIn("m1", markdown)
        self.assertIn("m2", markdown)
        self.assertIn("Провалы", markdown)
        self.assertIn("не найдено: `привет`", markdown)
        self.assertIn("Парное сравнение", markdown)
        self.assertEqual(metrics["pairs"], 2)
        self.assertEqual(metrics["losses"], 2)

    def test_markdown_without_candidates_says_so(self):
        markdown = build_comparison_markdown(
            [],
            [],
            meta={"models": ["m1"], "seeds": [42]},
        )
        self.assertIn("Нужны минимум две модели", markdown)

    def test_error_is_listed_even_when_quality_stub_passed(self):
        cases = [
            {
                "id": "a",
                "seed": 42,
                "status": "error",
                "text": "",
                "error": "HTTP 404",
                "quality": {"passed": True},
            }
        ]
        record = {
            "model": "m1",
            "dataset_label": "cases_p0.jsonl",
            "summary": eval_lfm3.summarize(cases),
            "report": {"cases": cases},
        }
        markdown = build_comparison_markdown(
            [record], [], meta={"models": ["m1"], "seeds": [42]}
        )
        self.assertIn("status=error", markdown)
        self.assertIn("HTTP 404", markdown)


class CliTests(unittest.TestCase):
    def _run(self, argv, stderr: io.StringIO | None = None) -> int:
        stream = stderr if stderr is not None else io.StringIO()
        with patch("sys.stderr", stream):
            return main(argv)

    def test_runs_two_models_and_writes_artifacts(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            cases = root_path / "cases_a.jsonl"
            write_case_file(cases, "a")
            with cases.open("a", encoding="utf-8") as stream:
                stream.write(
                    json.dumps(
                        {
                            "id": "b",
                            "mode": "chat",
                            "chat_type": "supergroup",
                            "messages": ["привет"],
                            "expect": ["привет"],
                        },
                        ensure_ascii=False,
                    )
                    + "\n"
                )
            prompt = root_path / "system.txt"
            prompt.write_text("система", encoding="utf-8")
            out = root_path / "out"

            def fake_chat(request: ChatRequest) -> str:
                return "привет" if request.model == "m1" else "пока"

            with patch.object(eval_lfm3, "chat", fake_chat), patch.object(
                eval_lfm3, "_git_sha", return_value="deadbeef"
            ):
                code = self._run(
                    [
                        "--models",
                        "m1,m2",
                        "--seeds",
                        "42",
                        "--cases",
                        str(cases),
                        "--out-dir",
                        str(out),
                        "--base-url",
                        "http://example",
                        "--system-prompt",
                        str(prompt),
                        "--num-predict",
                        "64",
                    ]
                )
            self.assertEqual(code, 0)
            for slug in ("m1", "m2"):
                self.assertTrue((out / slug / "cases_a.json").is_file())
                self.assertTrue((out / slug / "cases_a.md").is_file())
            self.assertTrue((out / "comparison.md").is_file())
            comparison = json.loads(
                (out / "comparison.json").read_text(encoding="utf-8")
            )
            self.assertEqual(comparison["models"], ["m1", "m2"])
            self.assertEqual(len(comparison["runs"]), 2)
            self.assertEqual(len(comparison["comparisons"]), 1)
            metrics = comparison["comparisons"][0]["metrics"]
            self.assertEqual(metrics["pairs"], 2)
            self.assertEqual(metrics["losses"], 2)

            first = json.loads(
                (out / "m1" / "cases_a.json").read_text(encoding="utf-8")
            )
            self.assertEqual(first["summary"]["quality"], 1.0)
            self.assertEqual(first["manifest"]["git_sha"], "deadbeef")
            self.assertEqual(first["manifest"]["num_predict"], 64)
            self.assertEqual(first["manifest"]["system_prompt_source"], str(prompt))

            markdown = (out / "comparison.md").read_text(encoding="utf-8")
            self.assertIn("Сводка по датасетам", markdown)
            self.assertIn("Провалы", markdown)
            self.assertIn("не найдено: `привет`", markdown)
            self.assertIn("Парное сравнение", markdown)

    def test_missing_dataset_errors_without_flag_and_skips_with_flag(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            cases = root_path / "cases_a.jsonl"
            write_case_file(cases)
            missing = root_path / "cases_missing.jsonl"
            out = root_path / "out"
            base = [
                "--models",
                "m1",
                "--cases",
                str(cases),
                str(missing),
                "--out-dir",
                str(out),
                "--system-prompt",
                str(cases),
            ]
            stderr = io.StringIO()
            with patch.object(eval_lfm3, "chat", lambda request: "привет"):
                code = self._run(base, stderr)
            self.assertEqual(code, 1)
            self.assertIn("нет датасета", stderr.getvalue())
            self.assertFalse(out.exists())

            stderr = io.StringIO()
            with patch.object(eval_lfm3, "chat", lambda request: "привет"):
                code = self._run(base + ["--skip-missing"], stderr)
            self.assertEqual(code, 0)
            self.assertIn("пропускаю", stderr.getvalue())
            self.assertTrue((out / "comparison.md").is_file())

    def test_all_datasets_missing_returns_1_even_with_skip(self):
        with tempfile.TemporaryDirectory() as root:
            missing = Path(root) / "nope.jsonl"
            code = self._run(
                ["--cases", str(missing), "--skip-missing", "--out-dir", root]
            )
            self.assertEqual(code, 1)

    def test_invalid_dataset_returns_1(self):
        with tempfile.TemporaryDirectory() as root:
            cases = Path(root) / "cases_a.jsonl"
            cases.write_text('{"id":"a","mode":"nope"}\n', encoding="utf-8")
            code = self._run(
                ["--cases", str(cases), "--out-dir", str(Path(root) / "out")]
            )
            self.assertEqual(code, 1)

    def test_style_file_writes_side_by_side_template(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            cases = root_path / "cases_a.jsonl"
            write_case_file(cases)
            style = root_path / "style.jsonl"
            style.write_text(
                '{"prompt":"скажи привет","reference":"привет"}\n',
                encoding="utf-8",
            )
            out = root_path / "out"
            with patch.object(eval_lfm3, "chat", lambda request: "привет"):
                code = self._run(
                    [
                        "--models",
                        "m1,m2",
                        "--cases",
                        str(cases),
                        "--out-dir",
                        str(out),
                        "--style-file",
                        str(style),
                    ]
                )
            self.assertEqual(code, 0)
            markdown = (out / "style-eval.md").read_text(encoding="utf-8")
            self.assertIn("| # | prompt | reference | m1 | m2 |", markdown)
            self.assertIn("скажи привет", markdown)
            self.assertIn("привет", markdown)

    def test_invalid_style_file_returns_1(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            cases = root_path / "cases_a.jsonl"
            write_case_file(cases)
            style = root_path / "style.jsonl"
            style.write_text('{"reference":"x"}\n', encoding="utf-8")
            code = self._run(
                [
                    "--cases",
                    str(cases),
                    "--out-dir",
                    str(root_path / "out"),
                    "--style-file",
                    str(style),
                ]
            )
            self.assertEqual(code, 1)


class GitShaTests(unittest.TestCase):
    def test_env_sha_wins(self):
        with patch.dict(os.environ, {"GIT_SHA": "abc1234"}):
            self.assertEqual(eval_lfm3._git_sha(), "abc1234")

    def test_subprocess_sha_is_parsed(self):
        completed = SimpleNamespace(returncode=0, stdout="deadbee\n")
        with patch.dict(os.environ, {"GIT_SHA": ""}), patch.object(
            eval_lfm3.subprocess, "run", return_value=completed
        ) as mocked:
            self.assertEqual(eval_lfm3._git_sha(), "deadbee")
        self.assertEqual(mocked.call_args.args[0][:2], ["git", "rev-parse"])

    def test_subprocess_failure_is_empty(self):
        completed = SimpleNamespace(returncode=1, stdout="")
        with patch.dict(os.environ, {"GIT_SHA": ""}), patch.object(
            eval_lfm3.subprocess, "run", return_value=completed
        ):
            self.assertEqual(eval_lfm3._git_sha(), "")


if __name__ == "__main__":
    unittest.main()
