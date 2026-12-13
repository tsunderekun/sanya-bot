"""Tests for the teacher-distillation dataset builder."""

from __future__ import annotations

import json
from pathlib import Path

from scripts.finetune.distill_teacher import (
    build_parser,
    generate,
    load_prompts,
    pick_prompts,
)


def write_jsonl(path: Path, rows: list[object]) -> Path:
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )
    return path


def test_parser_defaults() -> None:
    args = build_parser().parse_args(["--input", "in.jsonl", "--output", "out.jsonl"])

    assert args.model == "sanya-llmfan46-heretic:q4"
    assert args.limit == 2000
    assert args.min_chars == 25
    assert args.resume is False


def test_load_prompts_takes_last_user_turn_and_dedupes(tmp_path: Path) -> None:
    path = write_jsonl(
        tmp_path / "in.jsonl",
        [
            {
                "messages": [
                    {"role": "system", "content": "s"},
                    {"role": "user", "content": "первый вопрос"},
                    {"role": "assistant", "content": "a"},
                    {"role": "user", "content": "  второй   вопрос "},
                ]
            },
            {"messages": [{"role": "user", "content": "второй вопрос"}]},
            {"prompt": "из старого формата", "completion": "x"},
        ],
    )

    prompts = load_prompts(path)

    assert prompts == ["второй вопрос", "из старого формата"]


def test_pick_prompts_respects_limit_and_is_deterministic() -> None:
    prompts = [f"вопрос {i}" for i in range(10)]

    first = pick_prompts(prompts, 4, 42)
    second = pick_prompts(prompts, 4, 42)

    assert len(first) == 4
    assert first == second
    assert sorted(pick_prompts(prompts, 0, 42)) == sorted(prompts)


def test_generate_writes_rows_and_filters_short_answers() -> None:
    seen = []

    def fake_chat(request):
        seen.append(request.messages[-1]["content"])
        if "коротко" in request.messages[-1]["content"]:
            return "ок"
        if "длинно" in request.messages[-1]["content"]:
            return "слово " * 100
        return "Нормальный ответ в характере Сани, достаточно длинный."

    rows = generate(
        ["коротко", "длинно", "обычный вопрос"],
        system_prompt="sys",
        model="m",
        base_url="http://x",
        timeout=1,
        min_chars=10,
        max_chars=40,
        seed=42,
        options={},
        chat_fn=fake_chat,
    )

    assert [row["messages"][1]["content"] for row in rows] == [
        "длинно",
        "обычный вопрос",
    ]
    assert seen == ["коротко", "длинно", "обычный вопрос"]
    assert len(rows[0]["messages"][2]["content"]) <= 40
    assert rows[0]["messages"][0]["role"] == "system"


def test_generate_skips_existing_prompts() -> None:
    calls = []

    def fake_chat(request):
        calls.append(request.messages[-1]["content"])
        return "Ответ достаточной длины для датасета."

    rows = generate(
        ["старый", "новый"],
        system_prompt="sys",
        model="m",
        base_url="http://x",
        timeout=1,
        min_chars=5,
        max_chars=100,
        seed=42,
        options={},
        chat_fn=fake_chat,
        skip={"старый"},
    )

    assert calls == ["новый"]
    assert len(rows) == 1
