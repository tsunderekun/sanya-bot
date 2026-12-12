"""Tests for the LFM3 QLoRA/LoRA trainer.

The GPU stack is not installed here: everything except ``train()`` must work
with the standard library, so ``--dry-run`` and validation are fully testable.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest

from scripts.finetune.train_lora import (
    DEFAULT_MODEL,
    DEFAULT_TARGET_MODULES,
    GEMMA_TARGET_MODULES,
    QWEN_TARGET_MODULES,
    build_lora_config,
    build_parser,
    build_quantization_config,
    build_training_config,
    load_dataset,
    main,
)

ROOT = Path(__file__).resolve().parents[1]

MESSAGES_RECORD = {
    "messages": [
        {"role": "system", "content": "Ты — Саня."},
        {"role": "user", "content": "как дела?"},
        {"role": "assistant", "content": "нормально"},
    ]
}

PROMPT_RECORD = {
    "prompt": "Ты — Саня.\n\n[Петя]: как дела?",
    "completion": "нормально",
}


def write_jsonl(
    tmp_path: Path,
    records: list[object],
    name: str = "data.jsonl",
) -> Path:
    path = tmp_path / name
    lines = [json.dumps(record, ensure_ascii=False) for record in records]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")
    return path


def make_args(tmp_path: Path, *extra: str):
    return build_parser().parse_args(
        ["--data", str(tmp_path / "data.jsonl"), *extra]
    )


def test_parser_defaults(tmp_path: Path) -> None:
    args = make_args(tmp_path)

    assert args.data == tmp_path / "data.jsonl"
    assert args.model == DEFAULT_MODEL
    assert args.qlora is True
    assert args.epochs == 2.0
    assert args.max_length == 2048
    assert args.batch_size == 1
    assert args.grad_accum == 16
    assert args.lr == 2e-4
    assert args.lora_r == 16
    assert args.lora_alpha == 32
    assert args.dry_run is False
    assert args.validate_only is False


def test_parser_accepts_no_qlora_and_overrides(tmp_path: Path) -> None:
    args = make_args(
        tmp_path,
        "--no-qlora",
        "--epochs",
        "1.5",
        "--max-length",
        "1024",
        "--batch-size",
        "2",
        "--grad-accum",
        "4",
        "--lr",
        "1e-4",
        "--lora-r",
        "8",
        "--lora-alpha",
        "16",
    )

    assert args.qlora is False
    assert args.epochs == 1.5
    assert args.max_length == 1024
    assert args.batch_size == 2
    assert args.grad_accum == 4
    assert args.lr == 1e-4
    assert args.lora_r == 8
    assert args.lora_alpha == 16


@pytest.mark.parametrize(
    "flag",
    [
        ("--epochs", "0"),
        ("--max-length", "-1"),
        ("--batch-size", "0"),
        ("--lr", "0"),
        ("--lr", "nan"),
    ],
)
def test_parser_rejects_non_positive_values(
    tmp_path: Path, flag: tuple[str, str]
) -> None:
    with pytest.raises(SystemExit):
        make_args(tmp_path, *flag)


def test_load_messages_format(tmp_path: Path) -> None:
    path = write_jsonl(tmp_path, [MESSAGES_RECORD])

    report = load_dataset(path, max_length=2048)

    assert report.ok is True
    assert report.path == path
    assert report.total_records == 1
    assert report.stats["valid"] == 1
    example = report.examples[0]
    assert example.source_format == "messages"
    assert [message.role for message in example.prompt] == [
        "system",
        "user",
    ]
    assert example.completion == "нормально"
    record = example.to_record()
    assert record["prompt"][0] == {
        "role": "system",
        "content": "Ты — Саня.",
    }
    assert record["completion"] == [
        {"role": "assistant", "content": "нормально"}
    ]


def test_load_prompt_completion_strings(tmp_path: Path) -> None:
    path = write_jsonl(tmp_path, [PROMPT_RECORD])

    report = load_dataset(path)

    assert report.ok is True
    example = report.examples[0]
    assert example.source_format == "prompt/completion"
    assert example.prompt[0].role == "user"
    assert example.prompt[0].content == PROMPT_RECORD["prompt"]
    assert example.completion == "нормально"


def test_load_prompt_completion_message_lists(tmp_path: Path) -> None:
    record = {
        "prompt": [{"role": "user", "content": "как дела?"}],
        "completion": [{"role": "assistant", "content": "нормально"}],
    }
    path = write_jsonl(tmp_path, [record])

    report = load_dataset(path)

    assert report.ok is True
    example = report.examples[0]
    assert example.prompt[0].role == "user"
    assert example.completion == "нормально"


def test_load_directory_picks_train_jsonl(tmp_path: Path) -> None:
    write_jsonl(tmp_path, [MESSAGES_RECORD], name="train.jsonl")

    report = load_dataset(tmp_path)

    assert report.ok is True
    assert report.path.name == "train.jsonl"


def test_dataset_with_utf8_bom_loads(tmp_path: Path) -> None:
    path = tmp_path / "bom.jsonl"
    path.write_text(
        json.dumps(MESSAGES_RECORD, ensure_ascii=False) + "\n",
        encoding="utf-8-sig",
    )

    report = load_dataset(path)

    assert report.ok is True
    assert report.total_records == 1


@pytest.mark.parametrize(
    ("record", "needle"),
    [
        ({}, "needs either"),
        ({"messages": []}, "non-empty"),
        (
            {"messages": [{"role": "bot", "content": "x"}]},
            "role must be one of",
        ),
        (
            {
                "messages": [
                    {"role": "user", "content": "hi"},
                    {"role": "assistant", "content": "   "},
                ]
            },
            "content is empty",
        ),
        (
            {
                "messages": [
                    {"role": "system", "content": "s"},
                    {"role": "user", "content": "hi"},
                ]
            },
            "last message",
        ),
        (
            {
                "messages": [{"role": "assistant", "content": "hi"}],
            },
            "needs a prompt",
        ),
        (
            {
                "messages": [
                    {"role": "system", "content": "s"},
                    {"role": "assistant", "content": "hi"},
                ]
            },
            "at least one user",
        ),
        (
            {
                "prompt": "x",
                "completion": "y",
                "messages": [{"role": "user", "content": "hi"}],
            },
            "not both",
        ),
        ({"prompt": "x"}, "needs either"),
        ({"prompt": "x", "completion": 123}, "completion"),
        (
            {
                "prompt": "x",
                "completion": [{"role": "user", "content": "y"}],
            },
            "exactly one assistant",
        ),
    ],
)
def test_invalid_records_are_reported(
    tmp_path: Path, record: object, needle: str
) -> None:
    path = write_jsonl(tmp_path, [record])

    report = load_dataset(path)

    assert report.ok is False
    assert any(needle in error for error in report.errors), report.errors


def test_invalid_json_and_non_object_are_reported(tmp_path: Path) -> None:
    path = tmp_path / "data.jsonl"
    path.write_text(
        json.dumps(MESSAGES_RECORD, ensure_ascii=False) + "\n"
        "not json\n"
        "[]\n",
        encoding="utf-8",
    )

    report = load_dataset(path)

    assert report.ok is False
    assert report.total_records == 3
    assert len(report.examples) == 1
    assert report.stats["valid"] == 1
    assert report.stats["invalid"] == 2
    assert any("data.jsonl:2" in error for error in report.errors)
    assert any("invalid JSON" in error for error in report.errors)
    assert any("must be a JSON object" in error for error in report.errors)


def test_empty_dataset_is_an_error(tmp_path: Path) -> None:
    path = tmp_path / "empty.jsonl"
    path.write_text("\n\n", encoding="utf-8")

    report = load_dataset(path)

    assert report.ok is False
    assert report.total_records == 0
    assert any("no records" in error for error in report.errors)


def test_length_overflow_is_a_warning(tmp_path: Path) -> None:
    record = {"prompt": "привет", "completion": "а" * 9000}
    path = write_jsonl(tmp_path, [record])

    report = load_dataset(path, max_length=64)

    assert report.ok is True
    assert report.stats["over_max_length"] == 1
    assert report.stats["estimated_tokens"]["max"] > 64
    assert any("max_length=64" in warning for warning in report.warnings)


def test_repeated_completion_warns(tmp_path: Path) -> None:
    records = [
        {"prompt": "привет", "completion": "одинаково"} for _ in range(6)
    ]
    path = write_jsonl(tmp_path, records)

    report = load_dataset(path)

    assert report.ok is True
    assert report.stats["top_completion_repeats"] == 6
    assert any("repeated" in warning for warning in report.warnings)


def test_qlora_config(tmp_path: Path) -> None:
    args = make_args(tmp_path)

    quantization = build_quantization_config(args)
    assert quantization == {
        "load_in_4bit": True,
        "bnb_4bit_quant_type": "nf4",
        "bnb_4bit_compute_dtype": "bfloat16",
        "bnb_4bit_use_double_quant": True,
    }

    lora = build_lora_config(args)
    assert lora["r"] == 16
    assert lora["lora_alpha"] == 32
    assert lora["task_type"] == "CAUSAL_LM"
    assert lora["target_modules"] == list(DEFAULT_TARGET_MODULES)

    training = build_training_config(args)
    assert training["completion_only_loss"] is True
    assert training["packing"] is False
    assert training["optim"] == "paged_adamw_8bit"
    assert training["max_length"] == 2048
    assert training["gradient_checkpointing"] is True


def test_qwen_target_modules(tmp_path: Path) -> None:
    args = make_args(
        tmp_path, "--model", "Qwen/Qwen3-4B-Instruct-2507"
    )
    lora = build_lora_config(args)
    assert lora["target_modules"] == list(QWEN_TARGET_MODULES)

    explicit = make_args(tmp_path, "--target-modules", "q_proj, v_proj")
    assert build_lora_config(explicit)["target_modules"] == [
        "q_proj",
        "v_proj",
    ]


def test_gemma_target_modules(tmp_path: Path) -> None:
    args = make_args(
        tmp_path,
        "--model",
        "llmfan46/gemma-4-E4B-it-ultra-uncensored-heretic",
        "--model-class",
        "multimodal",
    )
    lora = build_lora_config(args)
    assert lora["target_modules"] == list(GEMMA_TARGET_MODULES)
    assert "vision_tower" in lora["exclude_modules"]
    assert args.model_class == "multimodal"


def test_no_qlora_config(tmp_path: Path) -> None:
    args = make_args(tmp_path, "--no-qlora")

    assert build_quantization_config(args) is None
    training = build_training_config(args)
    assert training["optim"] == "adamw_torch"
    assert training["completion_only_loss"] is True


def test_custom_config_values(tmp_path: Path) -> None:
    args = make_args(
        tmp_path,
        "--lora-r",
        "8",
        "--lora-alpha",
        "16",
        "--epochs",
        "1.5",
        "--max-length",
        "1024",
        "--batch-size",
        "2",
        "--grad-accum",
        "8",
        "--lr",
        "1e-4",
    )

    lora = build_lora_config(args)
    assert lora["r"] == 8
    assert lora["lora_alpha"] == 16

    training = build_training_config(args)
    assert training["num_train_epochs"] == 1.5
    assert training["max_length"] == 1024
    assert training["per_device_train_batch_size"] == 2
    assert training["gradient_accumulation_steps"] == 8
    assert training["learning_rate"] == 1e-4


def test_dry_run_prints_config_as_json(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_jsonl(tmp_path, [MESSAGES_RECORD])
    output = tmp_path / "adapter"

    code = main(
        [
            "--data",
            str(path),
            "--output",
            str(output),
            "--dry-run",
        ]
    )

    captured = capsys.readouterr()
    assert code == 0, captured.err
    config = json.loads(captured.out)
    assert config["model"] == DEFAULT_MODEL
    assert config["output"] == str(output)
    assert config["data"]["valid"] == 1
    assert config["quantization"]["load_in_4bit"] is True
    assert config["lora"]["target_modules"] == list(DEFAULT_TARGET_MODULES)
    assert config["training"]["completion_only_loss"] is True
    assert config["training"]["max_length"] == 2048


def test_dry_run_reports_bad_data(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_jsonl(tmp_path, [{}])

    code = main(["--data", str(path), "--dry-run"])

    captured = capsys.readouterr()
    assert code == 1
    assert json.loads(captured.out)["data"]["valid"] == 0
    assert "error:" in captured.err


def test_dry_run_does_not_import_torch(tmp_path: Path) -> None:
    path = write_jsonl(tmp_path, [MESSAGES_RECORD])
    script = (
        "import sys\n"
        "from scripts.finetune import train_lora\n"
        f"code = train_lora.main(['--data', {str(path)!r}, '--dry-run'])\n"
        "assert 'torch' not in sys.modules, 'torch was imported'\n"
        "assert 'transformers' not in sys.modules, "
        "'transformers was imported'\n"
        "assert 'trl' not in sys.modules, 'trl was imported'\n"
        "assert 'peft' not in sys.modules, 'peft was imported'\n"
        "assert 'datasets' not in sys.modules, 'datasets was imported'\n"
        "assert code == 0, code\n"
    )

    result = subprocess.run(
        [sys.executable, "-c", script],
        cwd=ROOT,
        text=True,
        capture_output=True,
        timeout=60,
    )

    assert result.returncode == 0, result.stderr


def test_validate_only_ok(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_jsonl(tmp_path, [MESSAGES_RECORD])

    code = main(["--data", str(path), "--validate-only"])

    captured = capsys.readouterr()
    assert code == 0
    assert "OK: dataset is valid" in captured.out
    assert "records: 1 total, 1 valid, 0 invalid" in captured.out


def test_validate_only_reports_errors(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    path = write_jsonl(tmp_path, [{}])

    code = main(["--data", str(path), "--validate-only"])

    captured = capsys.readouterr()
    assert code == 1
    assert "data.jsonl:1" in captured.out
    assert "errors:" in captured.out
    assert "OK: dataset is valid" not in captured.out


def test_missing_dataset_is_an_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = main(
        ["--data", str(tmp_path / "missing.jsonl"), "--validate-only"]
    )

    assert code == 1
    assert "dataset not found" in capsys.readouterr().err
