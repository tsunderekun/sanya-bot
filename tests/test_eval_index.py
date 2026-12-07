import json
import tempfile
import unittest
from pathlib import Path

from scripts.eval.cli import main
from scripts.eval.index import build_index


def _report(
    *,
    created_at: str,
    model: str,
    quality: float,
    stable_quality: float,
    flaky_failed: int = 0,
    flaky_total: int = 0,
    total: int = 4,
) -> dict:
    return {
        "manifest": {
            "created_at": created_at,
            "model": model,
            "git_sha": "abcdef0123456789",
            "dataset_sha256": "0123456789abcdef",
            "seeds": [42, 1337],
        },
        "summary": {
            "total": total,
            "quality": quality,
            "stable_quality": stable_quality,
            "flaky_failed": flaky_failed,
            "flaky_total": flaky_total,
        },
        "cases": [],
    }


class EvalIndexTests(unittest.TestCase):
    def test_build_index_filters_sorts_and_formats(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            (directory / "older.json").write_text(
                json.dumps(
                    _report(
                        created_at="2026-01-01T10:00:00+00:00",
                        model="model-old",
                        quality=0.5,
                        stable_quality=0.75,
                        flaky_failed=1,
                        flaky_total=2,
                    )
                ),
                encoding="utf-8",
            )
            (directory / "newer.json").write_text(
                json.dumps(
                    _report(
                        created_at="2026-02-01T10:00:00+00:00",
                        model="model-new",
                        quality=1.0,
                        stable_quality=1.0,
                    )
                ),
                encoding="utf-8",
            )
            (directory / "older.compare.json").write_text(
                json.dumps({"pairs": 4, "wins": 0}),
                encoding="utf-8",
            )
            (directory / "broken.json").write_text("{not json", encoding="utf-8")

            markdown = build_index(directory)

            self.assertIn("older.json", markdown)
            self.assertIn("newer.json", markdown)
            self.assertNotIn("older.compare.json", markdown)
            self.assertNotIn("broken.json", markdown)
            self.assertLess(markdown.index("newer.json"), markdown.index("older.json"))
            self.assertIn("50.0%", markdown)
            self.assertIn("75.0%", markdown)
            self.assertIn("100.0%", markdown)
            self.assertIn("1/2", markdown)
            self.assertIn("abcdef0", markdown)
            self.assertIn("01234567", markdown)
            self.assertIn("42, 1337", markdown)

    def test_cli_index_writes_file(self):
        with tempfile.TemporaryDirectory() as root:
            directory = Path(root)
            (directory / "run.json").write_text(
                json.dumps(
                    _report(
                        created_at="2026-03-01T10:00:00+00:00",
                        model="model",
                        quality=0.25,
                        stable_quality=0.25,
                    )
                ),
                encoding="utf-8",
            )
            out = directory / "INDEX.md"
            code = main(["index", "--dir", str(directory), "--out", str(out)])

            self.assertEqual(code, 0)
            self.assertTrue(out.exists())
            self.assertIn("run.json", out.read_text(encoding="utf-8"))

    def test_cli_index_missing_directory_fails(self):
        with tempfile.TemporaryDirectory() as root:
            code = main(["index", "--dir", str(Path(root) / "missing")])
            self.assertNotEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
