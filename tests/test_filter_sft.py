"""Tests for the SFT dataset filter."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from scripts.finetune.filter_sft import (
    FilterOptions,
    build_parser,
    filter_records,
    main,
    record_to_messages,
)

SYSTEM = "Ты — Саня, участник чата."
LONG_USER = "[Витя]: у меня принтер опять три пустых листа выдал, что делать"


def sanya(answer: str, question: str = LONG_USER) -> dict[str, object]:
    return {
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": question},
            {"role": "assistant", "content": answer},
        ]
    }


def instruction(answer: str = "Полезный и достаточно длинный ответ.") -> dict[str, object]:
    return {
        "messages": [
            {"role": "user", "content": "Как дела?"},
            {"role": "assistant", "content": answer},
        ]
    }


def test_parser_defaults() -> None:
    args = build_parser().parse_args(["--input", "a.jsonl", "--output", "b.jsonl"])

    assert args.min_chars == 25
    assert args.min_words == 3
    assert args.min_user_chars == 10
    assert args.instruction_ratio == 0.2
    assert args.dry_run is False


def test_keeps_normal_rows() -> None:
    records = [sanya("Проверь драйвер, у меня так же было, потом картридж сдох")]

    kept, stats = filter_records(records, FilterOptions())

    assert stats.kept_sanya == 1
    assert len(kept) == 1


def test_drops_short_completion() -> None:
    records = [sanya("Бля")]

    kept, stats = filter_records(records, FilterOptions())

    assert stats.dropped_short_completion == 1
    assert kept == []


def test_drops_few_words() -> None:
    records = [sanya("Сукаааааааааааааааааааааааааа")]

    kept, stats = filter_records(records, FilterOptions())

    assert stats.dropped_few_words == 1
    assert kept == []


def test_drops_short_user_turn() -> None:
    records = [
        sanya(
            "Ну да, бывает по-разному, всякое случается",
            question="да",
        )
    ]

    kept, stats = filter_records(records, FilterOptions())

    assert stats.dropped_short_user == 1
    assert kept == []


def test_drops_self_continuation() -> None:
    question = (
        "[Витя]: я винду на двд рв накатил когда делать нехуй было\n"
        "[Спермер]: не\n"
        "[Спермер]: колян кстати в доту играл я помню"
    )
    records = [sanya("приходил у меня на компе играл", question=question)]

    kept, stats = filter_records(records, FilterOptions())

    assert stats.dropped_self_continuation == 1
    assert kept == []


def test_keeps_rows_with_self_lines_but_foreign_reply_target() -> None:
    question = (
        "[Спермер]: не\n"
        "[Витя]: а что там по видюхе, брать или нет"
    )
    records = [sanya("Бери, если не ссал прошить её сразу", question=question)]

    kept, stats = filter_records(records, FilterOptions())

    assert stats.kept_sanya == 1
    assert stats.dropped_self_continuation == 0
    assert len(kept) == 1


def test_deduplicates_rows() -> None:
    records = [
        sanya("Проверь драйвер, у меня так же было, потом картридж сдох"),
        sanya("Проверь драйвер, у меня так же было,  потом картридж сдох"),
    ]

    kept, stats = filter_records(records, FilterOptions())

    assert stats.kept_sanya == 1
    assert stats.dropped_duplicate == 1
    assert len(kept) == 1


def test_drops_blacklisted_answers() -> None:
    records = [
        sanya("Ты че ебанько, я такое не читаю вообще"),
        sanya("Нормальный ответ без запрещённых фраз, всё ок"),
    ]

    kept, stats = filter_records(
        records, FilterOptions(drop_substrings=("ты че ебанько",))
    )

    assert stats.dropped_blacklisted == 1
    assert [row["messages"][-1]["content"] for row in kept] == [
        "Нормальный ответ без запрещённых фраз, всё ок"
    ]


def test_instructions_are_kept_and_subsampled() -> None:
    records = [sanya("Проверь драйвер, у меня так же было, потом картридж сдох")]
    records += [instruction(f"Ответ номер {number}, длинный и содержательный.") for number in range(10)]

    kept, stats = filter_records(records, FilterOptions(instruction_ratio=0.2))

    assert stats.kept_sanya == 1
    assert stats.kept_instructions == 1
    assert len(kept) == 2


def test_instruction_ratio_one_does_not_divide_by_zero() -> None:
    records = [sanya("Проверь драйвер, у меня так же было, потом картридж сдох")]
    records += [instruction() for _ in range(2)]
    _, stats = filter_records(records, FilterOptions(instruction_ratio=1.0))
    assert stats.kept_instructions == 2


def test_rejects_empty_and_invalid_messages() -> None:
    with pytest.raises(ValueError, match="non-empty list"):
        filter_records([{"messages": []}], FilterOptions())
    with pytest.raises(ValueError, match="role/content"):
        filter_records([{"messages": [1, 2]}], FilterOptions())
    with pytest.raises(SystemExit):
        build_parser().parse_args(
            ["--input", "a", "--output", "b", "--instruction-ratio", "1.5"]
        )


def test_dedup_keeps_same_answer_with_different_context() -> None:
    records = [
        sanya("Один и тот же длинный ответ, всё по делу", question="[Витя]: вопрос раз"),
        sanya("Один и тот же длинный ответ, всё по делу", question="[Витя]: вопрос два"),
    ]
    kept, stats = filter_records(records, FilterOptions())
    assert stats.kept_sanya == 2
    assert len(kept) == 2


def test_instruction_ratio_zero_keeps_all() -> None:
    records = [sanya("Проверь драйвер, у меня так же было, потом картридж сдох")]
    records += [instruction() for _ in range(3)]

    _, stats = filter_records(records, FilterOptions(instruction_ratio=0.0))

    assert stats.kept_instructions == 3


def test_cli_writes_filtered_file(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "in.jsonl"
    output = tmp_path / "out.jsonl"
    rows = [sanya("Бля"), sanya("Проверь драйвер, у меня так же было, потом картридж сдох")]
    source.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )

    code = main(["--input", str(source), "--output", str(output)])

    captured = capsys.readouterr()
    assert code == 0, captured.err
    written = output.read_text(encoding="utf-8").splitlines()
    assert len(written) == 1
    assert "rows: 2 in -> 1 out" in captured.out


def test_cli_reports_bad_json(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "in.jsonl"
    source.write_text("not json\n", encoding="utf-8")

    code = main(["--input", str(source), "--output", str(tmp_path / "out.jsonl")])

    assert code == 1
    assert "invalid JSON" in capsys.readouterr().err


def prompt_completion(
    completion: str,
    prompt: str = f"{SYSTEM}\n\n{LONG_USER}",
) -> dict[str, object]:
    return {"prompt": prompt, "completion": completion}


def test_converts_prompt_completion_rows() -> None:
    records = [
        prompt_completion("Бля"),
        prompt_completion("Проверь драйвер, у меня так же было, потом картридж сдох"),
    ]

    kept, stats = filter_records(records, FilterOptions())

    assert stats.sanya_rows == 2
    assert stats.dropped_short_completion == 1
    assert stats.kept_sanya == 1
    assert len(kept) == 1
    assert "prompt" not in kept[0]
    assert "completion" not in kept[0]
    messages = kept[0]["messages"]
    assert messages[0] == {"role": "system", "content": SYSTEM}
    assert messages[1] == {"role": "user", "content": LONG_USER}
    assert messages[2]["content"] == (
        "Проверь драйвер, у меня так же было, потом картридж сдох"
    )


def test_prompt_without_separator_becomes_user_only() -> None:
    converted = record_to_messages(prompt_completion("ответ", prompt="просто промпт"))

    assert converted["messages"] == [
        {"role": "user", "content": "просто промпт"},
        {"role": "assistant", "content": "ответ"},
    ]


def test_unsupported_record_format_raises() -> None:
    with pytest.raises(ValueError, match="unsupported record format"):
        filter_records([{"foo": "bar"}], FilterOptions())


def test_cli_reports_unsupported_record(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    source = tmp_path / "in.jsonl"
    output = tmp_path / "out.jsonl"
    rows = [
        sanya("Проверь драйвер, у меня так же было, потом картридж сдох"),
        {"foo": "bar"},
    ]
    source.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )

    code = main(["--input", str(source), "--output", str(output)])

    err = capsys.readouterr().err
    assert code == 1
    assert "in.jsonl:2" in err
    assert "unsupported record format" in err
    assert not output.exists()


def test_cli_fails_on_empty_filtered_output(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "in.jsonl"
    output = tmp_path / "out.jsonl"
    rows = [sanya("Бля"), prompt_completion("Бля")]
    source.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )

    code = main(["--input", str(source), "--output", str(output)])

    captured = capsys.readouterr()
    assert code == 1
    assert "no records left after filtering" in captured.err
    assert not output.exists()


def test_cli_accepts_prompt_completion_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    source = tmp_path / "in.jsonl"
    output = tmp_path / "out.jsonl"
    rows = [
        prompt_completion("Бля"),
        prompt_completion("Проверь драйвер, у меня так же было, потом картридж сдох"),
    ]
    source.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )

    code = main(["--input", str(source), "--output", str(output)])

    captured = capsys.readouterr()
    assert code == 0, captured.err
    written = [json.loads(line) for line in output.read_text(encoding="utf-8").splitlines()]
    assert len(written) == 1
    assert written[0]["messages"][-1]["content"] == (
        "Проверь драйвер, у меня так же было, потом картридж сдох"
    )
