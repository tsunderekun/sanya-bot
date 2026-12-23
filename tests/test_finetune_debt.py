"""Regression tests for the finetune export, filter and DPO scripts."""

from __future__ import annotations

import json
from datetime import datetime, timezone
from pathlib import Path

import pytest

from scripts.finetune.export_telegram_sft import (
    MAX_SENDER_NAME,
    ExportError,
    build_examples,
    build_examples_multi,
    parse_date,
)
from scripts.finetune.filter_sft import record_to_messages
from scripts.finetune.train_dpo import load_pairs, main

SELF_ID = "userSELF"
OTHER_ID = "userFRIEND"


def _msg(
    message_id: int,
    date: str,
    text: str,
    *,
    sender: str = OTHER_ID,
    name: str = "Аня",
    **extra: object,
) -> dict[str, object]:
    raw: dict[str, object] = {
        "id": message_id,
        "type": "message",
        "date": date,
        "from_id": sender,
        "from": name,
        "text": text,
    }
    raw.update(extra)
    return raw


def _self_msg(message_id: int, date: str, text: str, **extra: object) -> dict[str, object]:
    return _msg(
        message_id, date, text, sender=SELF_ID, name="Саня", **extra
    )


class ExportDateTests:
    def test_date_unixtime_is_used_when_date_is_missing_or_invalid(self):
        self.assertEqual(
            parse_date({"date_unixtime": "1704067200"}),
            datetime(2024, 1, 1, 0, 0),
        )
        self.assertEqual(
            parse_date({"date": "not-a-date", "date_unixtime": "1704067200"}),
            datetime(2024, 1, 1, 0, 0),
        )

    def test_bad_or_missing_dates_raise_export_error(self):
        with pytest.raises(ExportError, match="bad date_unixtime"):
            parse_date({"date": "bad", "date_unixtime": "nope"})
        with pytest.raises(ExportError, match="neither"):
            parse_date({})

    def test_mixed_aware_iso_and_unixtime_are_comparable(self):
        unixtime = int(
            datetime(2025, 1, 1, 10, 1, tzinfo=timezone.utc).timestamp()
        )
        raw = [
            _msg(1, "2025-01-01T10:00:00+03:00", "контекст перед ответом"),
            {
                "id": 2,
                "type": "message",
                "date_unixtime": str(unixtime),
                "from_id": SELF_ID,
                "from": "Саня",
                "text": "ответ из unixtime достаточно длинный",
            },
        ]

        result = build_examples(
            raw, self_id=SELF_ID, context=1, merge_gap=0
        )

        assert len(result.examples) == 1
        assert result.examples[0].completion == "ответ из unixtime достаточно длинный"


class ExportQuoteTests:
    def test_quoted_name_is_truncated_like_context_lines(self):
        long_name = "ОченьДлинноеИмяСобеседника" * 4
        assert len(long_name) > MAX_SENDER_NAME
        raw = [
            _msg(1, "2025-01-01T10:00:00", "исходный вопрос про видюху", name=long_name),
            _msg(
                2,
                "2025-01-01T10:01:00",
                "ответ на вопрос про видюху",
                reply_to_message_id=1,
            ),
            _self_msg(
                3,
                "2025-01-01T10:02:00",
                "нормальный длинный ответ Сани",
            ),
        ]

        result = build_examples(
            raw, self_id=SELF_ID, context=2, merge_gap=0
        )

        prompt = result.examples[0].prompt
        self.assertIn(f"(в ответ на {long_name[:MAX_SENDER_NAME]}:", prompt)
        self.assertNotIn(long_name, prompt)


class ExportSingleMultiParityTests:
    def test_unsorted_single_matches_multi_and_caps_earliest(self):
        raw = [
            _msg(1, "2025-01-01T10:00:00", "контекст первый в истории"),
            _self_msg(4, "2025-01-02T10:01:00", "ответ поздний номер два"),
            _msg(3, "2025-01-02T10:00:00", "контекст второй в истории"),
            _self_msg(2, "2025-01-01T10:01:00", "ответ ранний номер один"),
        ]
        kwargs = {
            "self_id": SELF_ID,
            "context": 1,
            "max_examples": 1,
            "val_from": datetime(2025, 6, 1),
            "test_from": datetime(2025, 7, 1),
            "merge_gap": 0,
        }

        single = build_examples(raw, **kwargs)
        multi = build_examples_multi([raw], **kwargs)

        self.assertEqual(
            [example.completion for example in single.examples],
            ["ответ ранний номер один"],
        )
        self.assertEqual(single.examples, multi.examples)
        self.assertEqual(single.stats, multi.stats)
        self.assertEqual(single.stats["sources"], 1)
        self.assertEqual(multi.stats["sources"], 1)


class FilterPromptSplitTests:
    def test_blank_lines_inside_system_do_not_shift_split(self):
        system = "Ты — Саня.\n\nПервая часть system.\n\nВторая часть system."
        prompt = f"{system}\n\n[Витя]: длинный вопрос про принтер"

        converted = record_to_messages(
            {"prompt": prompt, "completion": "ответ"}
        )

        messages = converted["messages"]
        self.assertEqual(messages[0], {"role": "system", "content": system})
        self.assertEqual(
            messages[1],
            {"role": "user", "content": "[Витя]: длинный вопрос про принтер"},
        )
        self.assertEqual(messages[2], {"role": "assistant", "content": "ответ"})

    def test_prompt_without_separator_still_becomes_user_message(self):
        converted = record_to_messages(
            {"prompt": "просто длинный вопрос", "completion": "ответ"}
        )

        self.assertEqual(converted["messages"][0]["role"], "user")
        self.assertEqual(
            converted["messages"][0]["content"], "просто длинный вопрос"
        )


class TrainDpoValidationTests:
    def test_load_pairs_skips_equal_chosen_and_rejected(self, tmp_path: Path):
        path = tmp_path / "pairs.jsonl"
        rows = [
            {"prompt": "p1", "chosen": "одинаково", "rejected": "одинаково"},
            {"prompt": "p2", "chosen": "  одинаково ", "rejected": "одинаково"},
            {"prompt": "p3", "chosen": "хорошо", "rejected": "плохо"},
        ]
        path.write_text(
            "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
            encoding="utf-8",
        )

        pairs = load_pairs(path)

        self.assertEqual(
            pairs, [{"prompt": "p3", "chosen": "хорошо", "rejected": "плохо"}]
        )

    def test_load_pairs_rejects_non_string_fields(self, tmp_path: Path):
        path = tmp_path / "pairs.jsonl"
        path.write_text(
            json.dumps({"prompt": "p", "chosen": ["a"], "rejected": "b"}) + "\n",
            encoding="utf-8",
        )

        with pytest.raises(ValueError, match="'chosen' must be a string"):
            load_pairs(path)

    def test_cli_errors_and_dry_run(self, tmp_path: Path, capsys: pytest.CaptureFixture[str]):
        missing = tmp_path / "missing.jsonl"
        self.assertEqual(
            main(["--data", str(missing), "--output", str(tmp_path / "out")]),
            1,
        )
        self.assertIn("error:", capsys.readouterr().err)

        pairs = tmp_path / "pairs.jsonl"
        pairs.write_text(
            json.dumps({"prompt": "p", "chosen": "same", "rejected": "same"}) + "\n",
            encoding="utf-8",
        )
        self.assertEqual(
            main(["--data", str(pairs), "--output", str(tmp_path / "out")]),
            1,
        )
        self.assertIn("нет валидных пар", capsys.readouterr().err)

        pairs.write_text(
            json.dumps({"prompt": "p", "chosen": "good", "rejected": "bad"}) + "\n",
            encoding="utf-8",
        )
        out = tmp_path / "out"
        self.assertEqual(
            main(["--data", str(pairs), "--output", str(out), "--dry-run"]),
            0,
        )
        self.assertIn("pairs: 1", capsys.readouterr().out)
        self.assertFalse(out.exists())
