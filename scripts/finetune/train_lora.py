"""QLoRA/LoRA SFT for LFM3-1.7B on chat data.

Everything up to :func:`train` is stdlib-only.  ``torch``, ``transformers``,
``trl``, ``peft`` and ``datasets`` are imported lazily, so dataset validation,
config building, ``--dry-run`` and the unit tests work without the GPU stack.

Dataset format (JSONL, one object per line, blank lines are ignored):

1. ``messages`` -- a non-empty list of ``{"role": ..., "content": ...}``
   objects.  The last message must be from the assistant; it is the training
   target, everything before it is the prompt.
2. ``prompt`` + ``completion`` -- the format written by
   ``scripts/finetune/export_telegram_sft.py``.  Strings are wrapped as a
   ``user`` message and an ``assistant`` target.  A list of messages is also
   accepted for ``prompt`` and for a one-message ``completion``.

Allowed roles are ``system``, ``user`` and ``assistant``.  Extra keys are
ignored (metadata, ids, source links).  Example::

    {"prompt": "Ты — Саня...\\n\\n[Петя]: как дела?", "completion": "нормально"}

The trainer builds conversational prompt-completion examples, applies the
model chat template and sets ``completion_only_loss=True``: loss is computed on
the assistant reply only, not on the system prompt or the dialogue history.

Typical usage::

    python -m scripts.finetune.train_lora --data artifacts/finetune --validate-only
    python -m scripts.finetune.train_lora --data artifacts/finetune --dry-run
    python -m scripts.finetune.train_lora --data artifacts/finetune --output out/
"""

from __future__ import annotations

import argparse
import json
import math
import statistics
import sys
from collections import Counter
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Sequence

DEFAULT_MODEL = "LiquidAI/LFM3-1.7B"
DEFAULT_OUTPUT = Path("artifacts/finetune/lfm3-sanya-lora")
DEFAULT_EPOCHS = 2.0
DEFAULT_MAX_LENGTH = 2048
DEFAULT_BATCH_SIZE = 1
DEFAULT_GRAD_ACCUM = 16
DEFAULT_LR = 2e-4
DEFAULT_LORA_R = 16
DEFAULT_LORA_ALPHA = 32
DEFAULT_SEED = 42

# Module names from the official LFM3 fine-tuning recipe.  They cover
# attention (q/k/v/o), the hybrid/conv projection (in/out) and the MLP
# (w1/w2/w3).
DEFAULT_TARGET_MODULES = (
    "q_proj",
    "k_proj",
    "v_proj",
    "o_proj",
    "in_proj",
    "out_proj",
    "w1",
    "w2",
    "w3",
)

# Standard attention + MLP projections for Qwen-family text models.
QWEN_TARGET_MODULES = (
    "q_proj",
    "k_proj",
    "v_proj",
    "o_proj",
    "gate_proj",
    "up_proj",
    "down_proj",
)


# Standard attention + MLP projections for Gemma-family text models.
GEMMA_TARGET_MODULES = (
    "q_proj",
    "k_proj",
    "v_proj",
    "o_proj",
    "gate_proj",
    "up_proj",
    "down_proj",
)


def resolve_target_modules(
    model_id: str, raw: str | None
) -> list[str] | str:
    """Pick LoRA target modules for the model family or an explicit list."""
    if raw and raw.strip().lower() != "auto":
        return [part.strip() for part in raw.split(",") if part.strip()]
    lowered = (model_id or "").lower()
    if "lfm3" in lowered:
        return list(DEFAULT_TARGET_MODULES)
    if "qwen" in lowered:
        return list(QWEN_TARGET_MODULES)
    if "gemma" in lowered:
        return list(GEMMA_TARGET_MODULES)
    return "all-linear"
VALID_ROLES = frozenset({"system", "user", "assistant"})

# Tokenizer-free estimate used only for the report.  Russian is usually
# ~2-3 characters per token; 3.0 is deliberately optimistic, the exact length
# is checked with the real tokenizer before training.
CHARS_PER_TOKEN = 3.0
MESSAGE_TOKEN_OVERHEAD = 4
LENGTH_SAFETY_MARGIN = 8

MIN_EXAMPLES = 32
MIN_COMPLETION_CHARS = 8
MAX_COMPLETION_CHARS = 2000
MAX_REPORT_ISSUES = 20


@dataclass(frozen=True)
class ChatMessage:
    role: str
    content: str

    def as_dict(self) -> dict[str, str]:
        return {"role": self.role, "content": self.content}


@dataclass(frozen=True)
class SFTExample:
    """One normalized training row."""

    line: int
    prompt: tuple[ChatMessage, ...]
    completion: str
    source_format: str
    prompt_tokens: int
    completion_tokens: int

    @property
    def total_tokens(self) -> int:
        return self.prompt_tokens + self.completion_tokens

    def to_record(self) -> dict[str, Any]:
        """Return a TRL conversational prompt-completion record."""
        return {
            "prompt": [message.as_dict() for message in self.prompt],
            "completion": [{"role": "assistant", "content": self.completion}],
        }


@dataclass
class ValidationReport:
    path: Path
    total_records: int = 0
    examples: list[SFTExample] = field(default_factory=list)
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    stats: dict[str, Any] = field(default_factory=dict)

    @property
    def ok(self) -> bool:
        return not self.errors


def estimate_tokens(text: str) -> int:
    """Rough token count without loading a tokenizer."""
    return max(1, math.ceil(len(text) / CHARS_PER_TOKEN))


def _parse_messages(value: Any, *, key: str) -> list[ChatMessage]:
    if not isinstance(value, list) or not value:
        raise ValueError(f"'{key}' must be a non-empty array of messages")
    messages: list[ChatMessage] = []
    for index, item in enumerate(value):
        where = f"{key}[{index}]"
        if not isinstance(item, dict):
            raise ValueError(f"{where} must be an object")
        role = item.get("role")
        if not isinstance(role, str) or role not in VALID_ROLES:
            allowed = ", ".join(sorted(VALID_ROLES))
            raise ValueError(f"{where}.role must be one of {allowed}")
        content = item.get("content")
        if not isinstance(content, str):
            raise ValueError(f"{where}.content must be a string")
        if not content.strip():
            raise ValueError(f"{where}.content is empty")
        messages.append(ChatMessage(role=role, content=content))
    return messages


def parse_record(raw: Any, line: int) -> SFTExample:
    """Normalize one JSONL object into an :class:`SFTExample`.

    Raises ``ValueError`` with a human-readable reason for the first problem.
    """
    if not isinstance(raw, dict):
        raise ValueError("record must be a JSON object")

    has_messages = "messages" in raw
    has_prompt_completion = "prompt" in raw or "completion" in raw
    if has_messages and has_prompt_completion:
        raise ValueError("use either 'messages' or 'prompt'+'completion', not both")

    if has_messages:
        messages = _parse_messages(raw["messages"], key="messages")
        if len(messages) < 2:
            raise ValueError("'messages' needs a prompt and an assistant target")
        if messages[-1].role != "assistant":
            raise ValueError("the last message must be from the assistant")
        if not any(message.role == "user" for message in messages):
            raise ValueError("'messages' must contain at least one user message")
        prompt = tuple(messages[:-1])
        completion = messages[-1].content
        source_format = "messages"
    else:
        if "prompt" not in raw or "completion" not in raw:
            raise ValueError(
                "record needs either 'messages' or 'prompt' and 'completion'"
            )
        prompt_raw = raw["prompt"]
        if isinstance(prompt_raw, str):
            if not prompt_raw.strip():
                raise ValueError("'prompt' is empty")
            prompt = (ChatMessage(role="user", content=prompt_raw),)
        else:
            prompt = tuple(_parse_messages(prompt_raw, key="prompt"))
        if not any(message.role == "user" for message in prompt):
            raise ValueError("'prompt' must contain at least one user message")

        completion_raw = raw["completion"]
        if isinstance(completion_raw, str):
            completion = completion_raw
        elif isinstance(completion_raw, list):
            completion_messages = _parse_messages(
                completion_raw, key="completion"
            )
            if (
                len(completion_messages) != 1
                or completion_messages[0].role != "assistant"
            ):
                raise ValueError(
                    "'completion' list must have exactly one assistant message"
                )
            completion = completion_messages[0].content
        else:
            raise ValueError(
                "'completion' must be a string or one assistant message"
            )
        if not completion.strip():
            raise ValueError("'completion' is empty")
        source_format = "prompt/completion"

    prompt_tokens = sum(
        estimate_tokens(message.content) + MESSAGE_TOKEN_OVERHEAD
        for message in prompt
    )
    completion_tokens = estimate_tokens(completion) + MESSAGE_TOKEN_OVERHEAD
    return SFTExample(
        line=line,
        prompt=prompt,
        completion=completion,
        source_format=source_format,
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
    )


def resolve_data_path(path: Path) -> Path:
    """Accept a JSONL file or the exporter's output directory."""
    path = Path(path)
    if path.is_dir():
        path = path / "train.jsonl"
    if not path.is_file():
        raise FileNotFoundError(f"dataset not found: {path}")
    return path


def _where(path: Path, line: int) -> str:
    return f"{path.name}:{line}"


def _collect_record_warnings(
    example: SFTExample, path: Path, warnings: list[str]
) -> None:
    where = _where(path, example.line)
    if example.prompt[-1].role == "assistant":
        warnings.append(
            f"{where}: prompt ends with an assistant message; target continues it"
        )
    for index, message in enumerate(example.prompt):
        if message.role == "system" and index > 0:
            warnings.append(f"{where}: system message is not the first message")
            break


def _median(values: Sequence[int]) -> float:
    return float(statistics.median(values)) if values else 0.0


def _percentile(values: Sequence[int], fraction: float) -> int:
    if not values:
        return 0
    ordered = sorted(values)
    index = round((len(ordered) - 1) * fraction)
    return ordered[index]


def _build_stats(
    examples: Sequence[SFTExample], total_records: int, max_length: int
) -> dict[str, Any]:
    role_counts: Counter[str] = Counter()
    completion_chars: list[int] = []
    prompt_chars: list[int] = []
    total_tokens: list[int] = []

    for example in examples:
        for message in example.prompt:
            role_counts[message.role] += 1
        role_counts["assistant"] += 1
        completion_chars.append(len(example.completion))
        prompt_chars.append(
            sum(len(message.content) for message in example.prompt)
        )
        total_tokens.append(example.total_tokens)

    completions = Counter(
        example.completion.strip().casefold() for example in examples
    )
    top_repeats = completions.most_common(1)[0][1] if completions else 0
    total_messages = sum(role_counts.values())
    completion_median = _median(completion_chars)
    prompt_median = _median(prompt_chars)
    length_limit = max(1, max_length - LENGTH_SAFETY_MARGIN)

    return {
        "records": total_records,
        "valid": len(examples),
        "invalid": total_records - len(examples),
        "roles": dict(sorted(role_counts.items())),
        "assistant_share": (
            round(role_counts["assistant"] / total_messages, 3)
            if total_messages
            else 0.0
        ),
        "completion_chars": {
            "min": min(completion_chars, default=0),
            "median": round(completion_median, 1),
            "p95": _percentile(completion_chars, 0.95),
            "max": max(completion_chars, default=0),
        },
        "prompt_chars": {
            "median": round(prompt_median, 1),
            "p95": _percentile(prompt_chars, 0.95),
            "max": max(prompt_chars, default=0),
        },
        "completion_to_prompt_ratio": (
            round(completion_median / prompt_median, 3) if prompt_median else 0.0
        ),
        "estimated_tokens": {
            "median": _percentile(total_tokens, 0.5),
            "p95": _percentile(total_tokens, 0.95),
            "max": max(total_tokens, default=0),
        },
        "max_length": max_length,
        "over_max_length": sum(
            1 for value in total_tokens if value > length_limit
        ),
        "over_max_length_lines": [
            example.line
            for example in examples
            if example.total_tokens > length_limit
        ][:MAX_REPORT_ISSUES],
        "unique_completions": len(completions),
        "top_completion_repeats": top_repeats,
    }


def _collect_dataset_warnings(
    report: ValidationReport, max_length: int
) -> None:
    stats = report.stats
    examples = report.examples

    if stats["over_max_length"]:
        lines = ", ".join(str(line) for line in stats["over_max_length_lines"])
        report.warnings.append(
            f"{stats['over_max_length']} example(s) are close to or exceed "
            f"max_length={max_length} by the token estimate (lines {lines}); "
            "train() will drop them"
        )
    if 0 < len(examples) < MIN_EXAMPLES:
        report.warnings.append(
            f"only {len(examples)} valid example(s); SFT needs more data"
        )

    median_completion = stats["completion_chars"]["median"]
    if 0 < median_completion < MIN_COMPLETION_CHARS:
        report.warnings.append(
            f"median completion is only {median_completion:g} characters"
        )
    if median_completion > MAX_COMPLETION_CHARS:
        report.warnings.append(
            f"median completion is {median_completion:g} characters; "
            "the model may learn overly long replies"
        )

    top_repeats = stats["top_completion_repeats"]
    if top_repeats >= 3 and top_repeats >= len(examples) * 0.2:
        share = top_repeats / len(examples)
        report.warnings.append(
            f"one completion is repeated {top_repeats} times "
            f"({share:.0%} of the dataset); check duplicates"
        )

    share = stats["assistant_share"]
    if len(examples) >= 10 and not 0.1 <= share <= 0.8:
        report.warnings.append(
            f"assistant message share is {share:.0%}; check the role balance"
        )


def load_dataset(path: Path, max_length: int = DEFAULT_MAX_LENGTH) -> ValidationReport:
    """Read and validate a JSONL dataset, collecting every problem."""
    resolved = resolve_data_path(path)
    report = ValidationReport(path=resolved)

    with resolved.open("r", encoding="utf-8-sig") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            report.total_records += 1
            where = _where(resolved, line_no)
            try:
                raw = json.loads(line)
            except json.JSONDecodeError as exc:
                report.errors.append(f"{where}: invalid JSON: {exc.msg}")
                continue
            try:
                example = parse_record(raw, line_no)
            except ValueError as exc:
                report.errors.append(f"{where}: {exc}")
                continue
            report.examples.append(example)
            _collect_record_warnings(example, resolved, report.warnings)

    report.stats = _build_stats(
        report.examples, report.total_records, max_length
    )
    _collect_dataset_warnings(report, max_length)

    if report.total_records == 0:
        report.errors.append(f"{resolved.name}: no records found")
    elif not report.examples:
        report.errors.append(f"{resolved.name}: no valid examples")
    return report


def render_report(report: ValidationReport) -> str:
    """Human-readable validation report."""
    stats = report.stats
    lines = [
        f"data: {report.path}",
        (
            f"records: {report.total_records} total, "
            f"{stats.get('valid', len(report.examples))} valid, "
            f"{stats.get('invalid', 0)} invalid"
        ),
    ]

    roles = stats.get("roles") or {}
    if roles:
        rendered = ", ".join(
            f"{role}={count}" for role, count in roles.items()
        )
        lines.append(f"roles: {rendered}")
    if report.examples:
        completion = stats["completion_chars"]
        tokens = stats["estimated_tokens"]
        lines.append(
            "completion chars: "
            f"min={completion['min']} median={completion['median']:g} "
            f"p95={completion['p95']} max={completion['max']}"
        )
        lines.append(
            "estimated tokens: "
            f"median={tokens['median']} p95={tokens['p95']} "
            f"max={tokens['max']} (limit {stats['max_length']})"
        )
        if stats["over_max_length"]:
            lines.append(
                f"over max_length: {stats['over_max_length']}"
            )
        lines.append(
            f"unique completions: {stats['unique_completions']} "
            f"(top repeats: {stats['top_completion_repeats']})"
        )

    if report.warnings:
        lines.append(f"warnings: {len(report.warnings)}")
        for warning in report.warnings[:MAX_REPORT_ISSUES]:
            lines.append(f"  - {warning}")
        remaining = len(report.warnings) - MAX_REPORT_ISSUES
        if remaining > 0:
            lines.append(f"  ... {remaining} more")
    if report.errors:
        lines.append(f"errors: {len(report.errors)}")
        for error in report.errors[:MAX_REPORT_ISSUES]:
            lines.append(f"  - {error}")
        remaining = len(report.errors) - MAX_REPORT_ISSUES
        if remaining > 0:
            lines.append(f"  ... {remaining} more")
    else:
        lines.append("OK: dataset is valid")
    return "\n".join(lines)


def build_lora_config(args: argparse.Namespace) -> dict[str, Any]:
    """Return kwargs for ``peft.LoraConfig`` as a plain dict."""
    config = {
        "r": args.lora_r,
        "lora_alpha": args.lora_alpha,
        "lora_dropout": 0.05,
        "bias": "none",
        "task_type": "CAUSAL_LM",
        "target_modules": resolve_target_modules(
            args.model, getattr(args, "target_modules", None)
        ),
    }
    if "gemma" in (args.model or "").lower():
        # Gemma 4 shares q_proj/k_proj names with the vision/audio towers.
        config["exclude_modules"] = (
            r"model\.(?:vision_tower|audio_tower|multi_modal_projector)\..*"
        )
    return config


def build_quantization_config(
    args: argparse.Namespace,
) -> dict[str, Any] | None:
    """Return kwargs for ``transformers.BitsAndBytesConfig`` (or ``None``)."""
    if not args.qlora:
        return None
    return {
        "load_in_4bit": True,
        "bnb_4bit_quant_type": "nf4",
        "bnb_4bit_compute_dtype": "bfloat16",
        "bnb_4bit_use_double_quant": True,
    }


def build_training_config(args: argparse.Namespace) -> dict[str, Any]:
    """Return kwargs for ``trl.SFTConfig`` as a plain dict."""
    return {
        "output_dir": str(args.output),
        "num_train_epochs": args.epochs,
        "max_length": args.max_length,
        "per_device_train_batch_size": args.batch_size,
        "gradient_accumulation_steps": args.grad_accum,
        "learning_rate": args.lr,
        "lr_scheduler_type": "cosine",
        "warmup_steps": 0.03,
        "logging_steps": 10,
        "save_strategy": "epoch",
        "save_total_limit": 2,
        "bf16": True,
        "fp16": False,
        "optim": "paged_adamw_8bit" if args.qlora else "adamw_torch",
        "gradient_checkpointing": True,
        "gradient_checkpointing_kwargs": {"use_reentrant": False},
        "completion_only_loss": True,
        "packing": False,
        "report_to": "none",
        "seed": args.seed,
        "data_seed": args.seed,
        "dataloader_num_workers": 0,
    }


def build_run_config(
    args: argparse.Namespace, report: ValidationReport
) -> dict[str, Any]:
    """Full, JSON-serializable run configuration for ``--dry-run``."""
    stats = report.stats
    return {
        "model": args.model,
        "model_class": args.model_class,
        "data": {
            "path": str(report.path),
            "records": report.total_records,
            "valid": stats.get("valid", len(report.examples)),
            "estimated_tokens_p95": stats.get("estimated_tokens", {}).get(
                "p95", 0
            ),
            "over_max_length": stats.get("over_max_length", 0),
        },
        "output": str(args.output),
        "quantization": build_quantization_config(args),
        "lora": build_lora_config(args),
        "training": build_training_config(args),
    }


def _filter_overlong(
    tokenizer: Any, records: Sequence[dict[str, Any]], max_length: int
) -> tuple[list[dict[str, Any]], list[int]]:
    """Drop rows whose exact rendered length exceeds ``max_length``.

    TRL truncates the end of a sequence, which would cut the completion.  A
    tokenizer-accurate pre-filter keeps the training target intact.
    """
    limit = max(1, max_length - LENGTH_SAFETY_MARGIN)
    kept: list[dict[str, Any]] = []
    dropped_lengths: list[int] = []
    for record in records:
        messages = list(record["prompt"]) + list(record["completion"])
        token_ids = tokenizer.apply_chat_template(
            messages,
            tokenize=True,
            add_generation_prompt=False,
        )
        length = len(token_ids)
        if length <= limit:
            kept.append(record)
        else:
            dropped_lengths.append(length)
    return kept, dropped_lengths


def train(
    config: dict[str, Any], examples: Sequence[SFTExample]
) -> dict[str, Any]:
    """Run QLoRA/LoRA SFT.  Heavy imports live here on purpose."""
    import torch
    from datasets import Dataset
    from peft import LoraConfig, prepare_model_for_kbit_training
    from transformers import (
        AutoConfig,
        AutoModelForCausalLM,
        AutoTokenizer,
        BitsAndBytesConfig,
    )
    from trl import SFTConfig, SFTTrainer

    if not torch.cuda.is_available():
        raise RuntimeError("CUDA GPU not found; training requires a GPU")
    if not examples:
        raise RuntimeError("no valid examples to train on")

    total_vram = torch.cuda.get_device_properties(0).total_memory
    if not config["quantization"] and total_vram < 8 * 1024**3:
        print(
            "warning: 16-bit LoRA needs roughly 6.3 GB for weights and "
            "activations; on a 6 GB GPU expect CUDA OOM, use --qlora",
            file=sys.stderr,
        )

    model_id = config["model"]
    tokenizer = AutoTokenizer.from_pretrained(
        model_id, trust_remote_code=True
    )
    if not tokenizer.chat_template:
        raise RuntimeError(
            f"{model_id} has no chat template; cannot format SFT data"
        )
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token

    model_class = config.get("model_class", "auto")
    if model_class == "auto":
        model_config = AutoConfig.from_pretrained(
            model_id, trust_remote_code=True
        )
        architecture = (getattr(model_config, "architectures", None) or [""])[0]
        model_class = (
            "multimodal"
            if any(
                marker in architecture
                for marker in ("ConditionalGeneration", "Multimodal")
            )
            else "causal"
        )
    if model_class == "multimodal":
        from transformers import AutoModelForMultimodalLM

        loader = AutoModelForMultimodalLM
    else:
        loader = AutoModelForCausalLM

    quantization = config["quantization"]
    use_bf16 = torch.cuda.is_bf16_supported()
    model_dtype = torch.bfloat16 if use_bf16 else torch.float16
    model_kwargs: dict[str, Any] = {
        "trust_remote_code": True,
        "device_map": {"": 0},
        "attn_implementation": "eager" if model_class == "multimodal" else "sdpa",
        "dtype": model_dtype,
    }
    if quantization:
        model_kwargs["quantization_config"] = BitsAndBytesConfig(
            load_in_4bit=True,
            bnb_4bit_quant_type=quantization["bnb_4bit_quant_type"],
            bnb_4bit_compute_dtype=model_dtype,
            bnb_4bit_use_double_quant=quantization[
                "bnb_4bit_use_double_quant"
            ],
        )

    model = loader.from_pretrained(model_id, **model_kwargs)
    if quantization:
        model = prepare_model_for_kbit_training(
            model, use_gradient_checkpointing=True
        )
    if hasattr(model, "enable_input_require_grads"):
        model.enable_input_require_grads()
    model.config.use_cache = False

    records = [example.to_record() for example in examples]
    max_length = config["training"]["max_length"]
    kept, dropped = _filter_overlong(tokenizer, records, max_length)
    if not kept:
        raise RuntimeError(
            "every example is longer than --max-length after tokenization; "
            "increase --max-length or shorten the prompts"
        )
    if dropped:
        print(
            f"warning: dropped {len(dropped)} example(s) that do not fit "
            f"max_length={max_length}",
            file=sys.stderr,
        )

    training_kwargs = dict(config["training"])
    if not use_bf16:
        training_kwargs["bf16"] = False
        training_kwargs["fp16"] = True
        print(
            "warning: bfloat16 is not supported on this GPU; using float16",
            file=sys.stderr,
        )

    training_args = SFTConfig(**training_kwargs)
    lora_config = LoraConfig(**config["lora"])
    dataset = Dataset.from_list(kept)

    trainer = SFTTrainer(
        model=model,
        args=training_args,
        train_dataset=dataset,
        peft_config=lora_config,
        processing_class=tokenizer,
    )

    try:
        result = trainer.train()
    except torch.cuda.OutOfMemoryError as exc:
        raise RuntimeError(
            "CUDA out of memory: lower --max-length or --batch-size, "
            "keep --qlora enabled on a small GPU"
        ) from exc

    output = Path(config["output"])
    trainer.save_model(str(output))
    tokenizer.save_pretrained(str(output))

    summary = {
        "model": model_id,
        "output": str(output),
        "precision": "bf16" if training_kwargs["bf16"] else "fp16",
        "examples_used": len(kept),
        "examples_dropped_overlong": len(dropped),
        "train_metrics": result.metrics,
        "config": config,
    }
    output.mkdir(parents=True, exist_ok=True)
    (output / "training_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )

    print(f"adapter saved: {output}")
    print(f"examples: {len(kept)} used, {len(dropped)} dropped")
    print(
        "next: merge the adapter and convert to GGUF, "
        "see scripts/finetune/TRAINING.md"
    )
    return summary


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"not an integer: {value!r}"
        ) from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def _positive_float(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(
            f"not a number: {value!r}"
        ) from exc
    if not math.isfinite(number) or number <= 0:
        raise argparse.ArgumentTypeError("must be a positive finite number")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.finetune.train_lora",
        description=(
            "QLoRA/LoRA SFT for LFM3-1.7B on JSONL chat data "
            "(loss on the assistant completion only)."
        ),
    )
    parser.add_argument(
        "--data",
        type=Path,
        required=True,
        help=(
            "JSONL file, or a directory with train.jsonl "
            "(the exporter's output layout)"
        ),
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=DEFAULT_OUTPUT,
        help=f"adapter output directory (default: {DEFAULT_OUTPUT})",
    )
    parser.add_argument(
        "--model",
        default=DEFAULT_MODEL,
        help=f"base model id (default: {DEFAULT_MODEL})",
    )
    parser.add_argument(
        "--model-class",
        choices=("auto", "causal", "multimodal"),
        default="auto",
        help="auto-detect AutoModelForCausalLM / AutoModelForMultimodalLM",
    )
    parser.add_argument(
        "--qlora",
        action=argparse.BooleanOptionalAction,
        default=True,
        help="4-bit QLoRA (default) or 16-bit LoRA (--no-qlora)",
    )
    parser.add_argument(
        "--epochs",
        type=_positive_float,
        default=DEFAULT_EPOCHS,
        help=f"training epochs (default: {DEFAULT_EPOCHS:g})",
    )
    parser.add_argument(
        "--max-length",
        type=_positive_int,
        default=DEFAULT_MAX_LENGTH,
        help=f"max sequence length (default: {DEFAULT_MAX_LENGTH})",
    )
    parser.add_argument(
        "--batch-size",
        type=_positive_int,
        default=DEFAULT_BATCH_SIZE,
        help=f"per-device batch size (default: {DEFAULT_BATCH_SIZE})",
    )
    parser.add_argument(
        "--grad-accum",
        type=_positive_int,
        default=DEFAULT_GRAD_ACCUM,
        help=f"gradient accumulation steps (default: {DEFAULT_GRAD_ACCUM})",
    )
    parser.add_argument(
        "--lr",
        type=_positive_float,
        default=DEFAULT_LR,
        help=f"learning rate (default: {DEFAULT_LR:g})",
    )
    parser.add_argument(
        "--lora-r",
        type=_positive_int,
        default=DEFAULT_LORA_R,
        help=f"LoRA rank (default: {DEFAULT_LORA_R})",
    )
    parser.add_argument(
        "--lora-alpha",
        type=_positive_int,
        default=DEFAULT_LORA_ALPHA,
        help=f"LoRA alpha (default: {DEFAULT_LORA_ALPHA})",
    )
    parser.add_argument(
        "--target-modules",
        default="auto",
        help="comma-separated LoRA target modules, or 'auto' by model family",
    )
    parser.add_argument(
        "--seed",
        type=int,
        default=DEFAULT_SEED,
        help=f"random seed (default: {DEFAULT_SEED})",
    )
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument(
        "--dry-run",
        action="store_true",
        help="print the final config as JSON and exit without importing torch",
    )
    mode.add_argument(
        "--validate-only",
        action="store_true",
        help="validate the dataset and exit",
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)

    try:
        report = load_dataset(args.data, max_length=args.max_length)
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.validate_only:
        print(render_report(report))
        return 0 if report.ok else 1

    config = build_run_config(args, report)
    if args.dry_run:
        for warning in report.warnings[:MAX_REPORT_ISSUES]:
            print(f"warning: {warning}", file=sys.stderr)
        remaining = len(report.warnings) - MAX_REPORT_ISSUES
        if remaining > 0:
            print(f"warning: ... {remaining} more", file=sys.stderr)
        for error in report.errors[:MAX_REPORT_ISSUES]:
            print(f"error: {error}", file=sys.stderr)
        remaining = len(report.errors) - MAX_REPORT_ISSUES
        if remaining > 0:
            print(f"error: ... {remaining} more", file=sys.stderr)
        json.dump(config, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 0 if report.ok else 1

    print(render_report(report))
    if not report.ok:
        print(
            "error: fix the dataset errors above, "
            "or run with --validate-only for details",
            file=sys.stderr,
        )
        return 1

    try:
        train(config, report.examples)
    except ModuleNotFoundError as exc:
        print(
            f"error: missing dependency '{exc.name}'. "
            "Install: pip install -r "
            "scripts/finetune/requirements-finetune.txt",
            file=sys.stderr,
        )
        return 1
    except (ImportError, RuntimeError, OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
