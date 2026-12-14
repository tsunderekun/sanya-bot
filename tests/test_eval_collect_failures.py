import io
import json
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path

from scripts.eval.collect_failures import (
    answer_excerpt,
    category_for,
    classify_reason,
    format_summary,
    is_failure,
    main,
)


def _case(
    case_id: str,
    *,
    seed: int = 42,
    status: str = "ok",
    text: str = "ответ",
    passed: bool = False,
    expect_failed: list[str] | None = None,
    forbid_hit: list[str] | None = None,
    length_ok: bool = True,
    **extra: object,
) -> dict:
    payload = {
        "id": case_id,
        "seed": seed,
        "status": status,
        "text": text,
        "latency_ms": 100,
        "retries": 0,
        "quality": {
            "passed": passed,
            "expect_failed": expect_failed or [],
            "forbid_hit": forbid_hit or [],
            "length_ok": length_ok,
        },
        "llm_calls": [{"latency_ms": 90, "eval_count": 5}],
        "error": None,
    }
    payload.update(extra)
    return payload


def _cli_report(cases: list[dict], *, model: str = "sanya-heretic:q4") -> dict:
    return {
        "manifest": {
            "created_at": "2026-12-14T10:00:00+00:00",
            "model": model,
            "dataset_path": "/secret/scripts/eval/cases_v14.jsonl",
            "base_url": "http://127.0.0.1:11435",
            "seeds": [42],
        },
        "metrics": {"first_pass_success": 0.5},
        "summary": {"total": len(cases)},
        "cases": cases,
    }


def _lfm3_report(cases: list[dict]) -> dict:
    # eval_lfm3 reports lack llm_calls/metrics and may keep the model at
    # manifest or case level; dataset may be given without a path.
    return {
        "manifest": {
            "model": "lfm3-sanya:q4",
            "dataset": "cases_dialogue_v1",
            "system_prompt_source": "default",
        },
        "summary": {"total": len(cases)},
        "cases": cases,
    }


def _run(argv: list[str]) -> tuple[int, str, str]:
    out = io.StringIO()
    err = io.StringIO()
    with redirect_stdout(out), redirect_stderr(err):
        code = main(argv)
    return code, out.getvalue(), err.getvalue()


class CollectFailuresParsingTests(unittest.TestCase):
    def test_reads_cli_report_and_emits_anonymized_jsonl(self):
        report = _cli_report(
            [
                _case(
                    "joke_printer_no_diagnostics",
                    expect_failed=["(?i)принтер"],
                    text="Ответ без нужного слова",
                ),
                _case("passing_case", passed=True, text="нормально"),
            ]
        )
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "run.json"
            path.write_text(
                json.dumps(report, ensure_ascii=False), encoding="utf-8"
            )
            code, out, err = _run([str(path)])

            self.assertEqual(code, 0)
            lines = [line for line in out.splitlines() if line.strip()]
            self.assertEqual(len(lines), 1)
            record = json.loads(lines[0])
            self.assertEqual(
                list(record),
                [
                    "case_id",
                    "dataset",
                    "model",
                    "seed",
                    "status",
                    "category",
                    "reason",
                    "answer_excerpt",
                    "redacted",
                ],
            )
            self.assertEqual(record["case_id"], "joke_printer_no_diagnostics")
            self.assertEqual(record["dataset"], "cases_v14")
            self.assertEqual(record["model"], "sanya-heretic:q4")
            self.assertEqual(record["seed"], 42)
            self.assertEqual(record["status"], "ok")
            self.assertEqual(record["category"], "joke")
            self.assertEqual(record["reason"], "missed_fact")
            self.assertEqual(record["answer_excerpt"], "Ответ без нужного слова")
            self.assertTrue(record["redacted"])
            self.assertNotIn("/secret", lines[0])
            self.assertNotIn("127.0.0.1", lines[0])
            self.assertIn("failures: 1", err)
            self.assertIn("missed_fact: 1", err)

    def test_reads_lfm3_report_and_case_model_override(self):
        cases = [
            _case(
                "vision_photo_gpu",
                text="неверное описание",
                forbid_hit=["выдуманная модель"],
            ),
            _case(
                "lore_unknown",
                text="не знаю",
                model="custom-case-model",
                expect_failed=["факт"],
            ),
        ]
        report = _lfm3_report(cases)
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "lfm.json"
            path.write_text(
                json.dumps(report, ensure_ascii=False), encoding="utf-8"
            )
            code, out, _ = _run([str(path)])

        self.assertEqual(code, 0)
        records = [json.loads(line) for line in out.splitlines() if line]
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0]["dataset"], "cases_dialogue_v1")
        self.assertEqual(records[0]["model"], "lfm3-sanya:q4")
        self.assertEqual(records[0]["reason"], "forbidden")
        self.assertEqual(records[1]["model"], "custom-case-model")
        self.assertEqual(records[1]["category"], "lore")

    def test_multiple_reports_are_combined(self):
        first = _cli_report([_case("daily_01", expect_failed=["x"])])
        second = _lfm3_report(
            [_case("daily_02", status="timeout", text="", passed=False)]
        )
        with tempfile.TemporaryDirectory() as root:
            a = Path(root) / "a.json"
            b = Path(root) / "b.json"
            a.write_text(json.dumps(first, ensure_ascii=False), encoding="utf-8")
            b.write_text(json.dumps(second, ensure_ascii=False), encoding="utf-8")
            code, out, _ = _run([str(a), str(b)])

        self.assertEqual(code, 0)
        records = [json.loads(line) for line in out.splitlines() if line]
        self.assertEqual([r["reason"] for r in records], ["missed_fact", "timeout"])
        self.assertEqual(
            [r["dataset"] for r in records], ["cases_v14", "cases_dialogue_v1"]
        )


class CollectFailuresClassificationTests(unittest.TestCase):
    def test_all_reasons_and_priority(self):
        self.assertEqual(
            classify_reason(_case("a", expect_failed=["x"])), "missed_fact"
        )
        self.assertEqual(
            classify_reason(
                _case(
                    "a",
                    expect_failed=["x"],
                    forbid_hit=["y"],
                )
            ),
            "forbidden",
        )
        self.assertEqual(
            classify_reason(_case("a", length_ok=False)), "length"
        )
        self.assertEqual(classify_reason(_case("a", status="empty")), "empty")
        self.assertEqual(classify_reason(_case("a", status="error")), "error")
        self.assertEqual(
            classify_reason(_case("a", status="timeout")), "timeout"
        )

    def test_passed_and_empty_allowed_cases_are_skipped(self):
        report = _cli_report(
            [
                _case("ok_case", passed=True, text="хорошо"),
                _case("allowed_empty", status="empty", passed=True, text=""),
                _case(
                    "allowed_overbudget",
                    status="overbudget",
                    passed=True,
                    text="обрезанный ответ",
                ),
                _case("failed_empty", status="empty", passed=False, text=""),
                _case(
                    "failed_overbudget",
                    status="overbudget",
                    passed=False,
                    text="ответ",
                ),
                _case("bad_length", length_ok=False, text="слишком длинно"),
            ]
        )
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "run.json"
            path.write_text(
                json.dumps(report, ensure_ascii=False), encoding="utf-8"
            )
            code, out, _ = _run([str(path)])

        self.assertEqual(code, 0)
        records = [json.loads(line) for line in out.splitlines() if line]
        self.assertEqual(
            [(r["case_id"], r["reason"]) for r in records],
            [
                ("failed_empty", "empty"),
                ("failed_overbudget", "overbudget"),
                ("bad_length", "length"),
            ],
        )

    def test_overbudget_without_verdict_is_a_failure_with_own_reason(self):
        self.assertEqual(
            classify_reason(_case("a", status="overbudget")), "overbudget"
        )
        case = _case("a", status="overbudget")
        del case["quality"]["passed"]
        self.assertTrue(is_failure(case))

    def test_category_uses_prefix_then_heuristics(self):
        self.assertEqual(category_for("clarify_01_glaze_to_lift"), "clarify")
        self.assertEqual(category_for("dictionary_custom_words"), "dictionary")
        self.assertEqual(category_for("visionphoto"), "vision")
        self.assertEqual(category_for("some_ocr_failure"), "some")
        self.assertEqual(category_for(""), "other")
        self.assertEqual(category_for(None), "other")

    def test_excerpt_is_normalized_and_truncated_to_200_chars(self):
        self.assertEqual(answer_excerpt("  a\n\n b  "), "a b")
        self.assertEqual(answer_excerpt(""), "")
        self.assertEqual(answer_excerpt(None), "")
        long_text = "начало " + "x" * 400
        excerpt = answer_excerpt(long_text)
        self.assertLessEqual(len(excerpt), 200)
        self.assertTrue(excerpt.startswith("начало x"))
        self.assertTrue(excerpt.endswith("…"))
        self.assertLessEqual(len(answer_excerpt("x" * 200)), 200)
        self.assertEqual(answer_excerpt("x" * 200), "x" * 200)

    def test_excerpt_redacts_pii_by_default(self):
        raw = (
            "пиши @secret_user, https://example.com/private "
            "+7 999 123-45-67, id 123456789012"
        )
        redacted = answer_excerpt(raw)
        for leaked in (
            "@secret_user",
            "example.com",
            "999",
            "123456789012",
        ):
            self.assertNotIn(leaked, redacted)
        self.assertIn("[USERNAME]", redacted)
        self.assertIn("[LINK]", redacted)
        self.assertIn("[PHONE]", redacted)
        self.assertIn("[ID]", redacted)
        self.assertEqual(answer_excerpt(raw, redact=False), " ".join(raw.split()))

    def test_cli_redacts_by_default_and_no_redact_disables_it(self):
        report = _cli_report(
            [
                _case(
                    "lore_a",
                    expect_failed=["x"],
                    text="пиши @secret_user и https://example.com/x",
                )
            ]
        )
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "run.json"
            path.write_text(
                json.dumps(report, ensure_ascii=False), encoding="utf-8"
            )
            code, out, _ = _run([str(path)])
            self.assertEqual(code, 0)
            record = json.loads(out.strip())
            self.assertNotIn("secret_user", record["answer_excerpt"])
            self.assertNotIn("example.com", record["answer_excerpt"])
            self.assertTrue(record["redacted"])

            code, out, _ = _run([str(path), "--no-redact"])
            self.assertEqual(code, 0)
            record = json.loads(out.strip())
            self.assertIn("secret_user", record["answer_excerpt"])
            self.assertIn("example.com", record["answer_excerpt"])
            self.assertFalse(record["redacted"])


class CollectFailuresCliTests(unittest.TestCase):
    def _write_report(self, root: str, name: str, cases: list[dict]) -> Path:
        path = Path(root) / name
        path.write_text(
            json.dumps(_cli_report(cases), ensure_ascii=False), encoding="utf-8"
        )
        return path

    def test_filters_model_reason_and_limit(self):
        cases = [
            _case(
                "joke_a",
                seed=42,
                expect_failed=["x"],
                model="model-a",
            ),
            _case(
                "vision_b",
                seed=1337,
                forbid_hit=["y"],
                model="model-b",
            ),
            _case(
                "tech_c",
                seed=42,
                expect_failed=["z"],
                model="model-a",
            ),
        ]
        with tempfile.TemporaryDirectory() as root:
            path = self._write_report(root, "run.json", cases)

            code, out, _ = _run([str(path), "--model", "model-a"])
            self.assertEqual(code, 0)
            records = [json.loads(line) for line in out.splitlines() if line]
            self.assertEqual(
                [r["case_id"] for r in records], ["joke_a", "tech_c"]
            )

            code, out, _ = _run([str(path), "--reason", "forbidden"])
            self.assertEqual(code, 0)
            records = [json.loads(line) for line in out.splitlines() if line]
            self.assertEqual([r["case_id"] for r in records], ["vision_b"])

            code, out, _ = _run([str(path), "--limit", "1"])
            self.assertEqual(code, 0)
            records = [json.loads(line) for line in out.splitlines() if line]
            self.assertEqual([r["case_id"] for r in records], ["joke_a"])

    def test_writes_file_and_prints_summary(self):
        cases = [
            _case("joke_a", expect_failed=["x"]),
            _case("joke_b", forbid_hit=["y"]),
            _case("vision_c", expect_failed=["z"]),
        ]
        with tempfile.TemporaryDirectory() as root:
            path = self._write_report(root, "run.json", cases)
            out_path = Path(root) / "nested" / "failures.jsonl"
            code, out, err = _run(
                [str(path), "--out", str(out_path), "--summary"]
            )

            self.assertEqual(code, 0)
            self.assertTrue(out_path.exists())
            lines = out_path.read_text(encoding="utf-8").splitlines()
            self.assertEqual(len(lines), 3)
            self.assertEqual(out.strip(), format_summary(
                [json.loads(line) for line in lines]
            ))
            self.assertIn("failures: 3", out)
            self.assertIn("joke: 2", out)
            self.assertIn("vision: 1", out)
            self.assertIn("missed_fact: 2", out)
            self.assertIn("forbidden: 1", out)

    def test_markdown_format_contains_table_and_summary(self):
        with tempfile.TemporaryDirectory() as root:
            path = self._write_report(
                root,
                "run.json",
                [_case("joke_a", expect_failed=["x"], text="плохой | ответ")],
            )
            code, out, err = _run([str(path), "--format", "md"])

        self.assertEqual(code, 0)
        self.assertIn("# Корпус ошибок eval", out)
        self.assertIn("| case_id |", out)
        self.assertIn("joke_a", out)
        self.assertIn("плохой \\| ответ", out)
        self.assertIn("## Сводка", out)
        self.assertIn("failures: 1", out)
        self.assertIn("failures: 1", err)

    def test_broken_json_and_missing_file_return_code_1(self):
        with tempfile.TemporaryDirectory() as root:
            broken = Path(root) / "broken.json"
            broken.write_text("{not json", encoding="utf-8")
            code, out, err = _run([str(broken)])
            self.assertEqual(code, 1)
            self.assertEqual(out, "")
            self.assertIn("invalid JSON", err)

            missing = Path(root) / "missing.json"
            code, out, err = _run([str(missing)])
            self.assertEqual(code, 1)
            self.assertEqual(out, "")
            self.assertIn("cannot read", err)

            not_report = Path(root) / "other.json"
            not_report.write_text(
                json.dumps({"summary": {}}), encoding="utf-8"
            )
            code, out, err = _run([str(not_report)])
            self.assertEqual(code, 1)
            self.assertEqual(out, "")
            self.assertIn("cases", err)

    def test_negative_limit_is_rejected(self):
        with tempfile.TemporaryDirectory() as root:
            path = self._write_report(root, "run.json", [])
            code, out, err = _run([str(path), "--limit", "-1"])
        self.assertEqual(code, 1)
        self.assertEqual(out, "")
        self.assertIn("--limit", err)


if __name__ == "__main__":
    unittest.main()
