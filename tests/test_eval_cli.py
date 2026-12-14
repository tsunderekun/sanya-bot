import json
import tempfile
import unittest
from pathlib import Path

from scripts.eval.cli import main


class EvalCliTests(unittest.TestCase):
    def test_validate_known_dialogue_dataset_and_alias(self):
        self.assertEqual(
            main(["validate", "--cases", "scripts/eval/cases_dialogue_v1.jsonl"]),
            0,
        )
        self.assertEqual(main(["validate", "--cases", "dialogue_v1"]), 0)

    def test_validate_and_invalid_dataset(self):
        with tempfile.TemporaryDirectory() as root:
            path = Path(root) / "cases.jsonl"
            path.write_text(
                '{"id":"a","mode":"chat","chat_type":"private","messages":["привет"]}\n',
                encoding="utf-8",
            )
            self.assertEqual(main(["validate", "--cases", str(path)]), 0)

            path.write_text(
                '{"id":"a","mode":"nope","chat_type":"private","messages":["x"]}\n',
                encoding="utf-8",
            )
            with self.assertRaises(SystemExit) as raised:
                main(["validate", "--cases", str(path)])
            self.assertEqual(raised.exception.code, 1)

    def test_compare_writes_json_and_markdown(self):
        def report(passed: bool) -> dict:
            return {
                "cases": [
                    {
                        "id": "a",
                        "seed": 42,
                        "status": "ok",
                        "quality": {"passed": passed},
                    },
                    {
                        "id": "b",
                        "seed": 42,
                        "status": "ok",
                        "quality": {"passed": True},
                    },
                ]
            }

        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            baseline = root_path / "baseline.json"
            candidate = root_path / "candidate.json"
            baseline.write_text(json.dumps(report(False)), encoding="utf-8")
            candidate.write_text(json.dumps(report(True)), encoding="utf-8")
            out = root_path / "comparison.json"
            markdown = root_path / "comparison.md"
            code = main(
                [
                    "compare",
                    "--baseline",
                    str(baseline),
                    "--candidate",
                    str(candidate),
                    "--out",
                    str(out),
                    "--markdown-out",
                    str(markdown),
                ]
            )
            self.assertEqual(code, 0)
            comparison = json.loads(out.read_text(encoding="utf-8"))
            self.assertEqual(comparison["pairs"], 2)
            self.assertEqual(comparison["wins"], 1)
            self.assertTrue(markdown.exists())

    def test_compare_strict_rejects_incomparable_reports(self):
        with tempfile.TemporaryDirectory() as root:
            root_path = Path(root)
            baseline = root_path / "baseline.json"
            candidate = root_path / "candidate.json"
            payload = {"cases": [{"id": "a", "seed": 42, "status": "ok"}]}
            baseline.write_text(json.dumps(payload), encoding="utf-8")
            candidate.write_text(json.dumps(payload), encoding="utf-8")
            code = main(
                [
                    "compare",
                    "--baseline",
                    str(baseline),
                    "--candidate",
                    str(candidate),
                    "--out",
                    str(root_path / "out.json"),
                    "--markdown-out",
                    str(root_path / "out.md"),
                    "--strict",
                ]
            )
            self.assertEqual(code, 3)
