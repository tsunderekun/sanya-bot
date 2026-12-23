"""Tests for the DPO fine-tune script."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.finetune.train_dpo import build_parser, load_pairs


def test_parser_defaults() -> None:
    args = build_parser().parse_args(["--data", "pairs.jsonl", "--output", "out"])

    assert args.model == "Qwen/Qwen3-4B-Instruct-2507"
    assert args.epochs == 1.0
    assert args.lr == 5e-5
    assert args.beta == 0.1
    assert args.max_length == 1024
    assert args.dry_run is False


def test_load_pairs_skips_incomplete_rows(tmp_path: Path) -> None:
    path = tmp_path / "pairs.jsonl"
    path.write_text(
        "\n".join(
            json.dumps(row, ensure_ascii=False)
            for row in (
                {"prompt": "  вопрос  ", "chosen": "хороший ответ", "rejected": "плохой"},
                {"prompt": "вопрос", "chosen": "", "rejected": "плохой"},
                {"prompt": "", "chosen": "ответ", "rejected": "плохой"},
                {"prompt": "второй", "chosen": "да", "rejected": "нет"},
            )
        )
        + "\n",
        encoding="utf-8",
    )

    pairs = load_pairs(path)

    assert [pair["prompt"] for pair in pairs] == ["вопрос", "второй"]
    assert pairs[0]["chosen"] == "хороший ответ"


def test_load_pairs_preserves_prompt_lines_and_rejects_non_objects(tmp_path: Path) -> None:
    path = tmp_path / "pairs.jsonl"
    prompt = "[Витя]: привет\n[Спермер]: как сам"
    path.write_text(
        json.dumps({"prompt": prompt, "chosen": "норм", "rejected": "плохо"}, ensure_ascii=False)
        + "\n[1, 2]\n",
        encoding="utf-8",
    )
    try:
        load_pairs(path)
    except ValueError as exc:
        assert "expected a JSON object" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("ValueError expected")

    path.write_text(
        json.dumps({"prompt": prompt, "chosen": "норм", "rejected": "плохо"}, ensure_ascii=False)
        + "\n",
        encoding="utf-8",
    )
    pairs = load_pairs(path)
    assert pairs[0]["prompt"] == prompt


def test_parser_rejects_non_positive_values() -> None:
    for args in (["--epochs", "0"], ["--lr", "-1"], ["--batch-size", "0"]):
        try:
            build_parser().parse_args(["--data", "p.jsonl", "--output", "out", *args])
        except SystemExit:
            continue
        raise AssertionError(args)


def test_load_pairs_reports_bad_json(tmp_path: Path) -> None:
    path = tmp_path / "pairs.jsonl"
    path.write_text("not json\n", encoding="utf-8")

    try:
        load_pairs(path)
    except ValueError as exc:
        assert "invalid JSON" in str(exc)
    else:  # pragma: no cover
        raise AssertionError("ValueError expected")
