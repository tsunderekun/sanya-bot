"""Filter an SFT JSONL dataset before LoRA training.

Short, context-free replies ("Бля", "Алкаш что ли") teach the model to answer
with random 2-3 word fragments, which is exactly what the first Gemma run did.
This script drops such examples from the Sanya rows, deduplicates them and
subsamples general Russian instructions to keep their share fixed.

Rows without the Sanya system prompt are treated as instructions and kept
(optionally subsampled so they stay at ``--instruction-ratio``).
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_SANYA_MARKER = "Ты — Саня"
DEFAULT_SELF_ALIASES = ("Спермер", "Саня", "Арсевка")
WORD_RE = re.compile(r"\w+")
LINE_NAME_RE = re.compile(r"^\[([^\]]+)\]:", re.MULTILINE)


@dataclass(frozen=True)
class FilterOptions:
    min_chars: int = 25
    min_words: int = 3
    min_user_chars: int = 10
    sanya_marker: str = DEFAULT_SANYA_MARKER
    self_aliases: tuple[str, ...] = DEFAULT_SELF_ALIASES
    drop_substrings: tuple[str, ...] = ()
    instruction_ratio: float = 0.2
    seed: int = 42


@dataclass
class FilterStats:
    input_rows: int = 0
    sanya_rows: int = 0
    instruction_rows: int = 0
    dropped_short_completion: int = 0
    dropped_few_words: int = 0
    dropped_short_user: int = 0
    dropped_self_continuation: int = 0
    dropped_blacklisted: int = 0
    dropped_duplicate: int = 0
    kept_sanya: int = 0
    kept_instructions: int = 0
    output_rows: int = 0
    completion_chars: list[int] = field(default_factory=list)

    def as_dict(self) -> dict[str, object]:
        return {
            "input_rows": self.input_rows,
            "sanya_rows": self.sanya_rows,
            "instruction_rows": self.instruction_rows,
            "dropped_short_completion": self.dropped_short_completion,
            "dropped_few_words": self.dropped_few_words,
            "dropped_short_user": self.dropped_short_user,
            "dropped_self_continuation": self.dropped_self_continuation,
            "dropped_blacklisted": self.dropped_blacklisted,
            "dropped_duplicate": self.dropped_duplicate,
            "kept_sanya": self.kept_sanya,
            "kept_instructions": self.kept_instructions,
            "output_rows": self.output_rows,
            "completion_chars": percentiles(self.completion_chars),
        }


def percentiles(values: list[int]) -> dict[str, int]:
    if not values:
        return {}
    ordered = sorted(values)

    def pick(share: float) -> int:
        index = min(len(ordered) - 1, int(round(share * (len(ordered) - 1))))
        return ordered[index]

    return {
        "min": ordered[0],
        "p10": pick(0.1),
        "median": pick(0.5),
        "p90": pick(0.9),
        "max": ordered[-1],
    }


def normalize(text: str) -> str:
    return " ".join(text.split()).lower()


def last_content(messages: list[dict[str, object]], role: str) -> str:
    for message in reversed(messages):
        if message.get("role") == role:
            content = message.get("content") or ""
            return content if isinstance(content, str) else ""
    return ""


def record_to_messages(record: dict[str, object]) -> dict[str, object]:
    """Normalize a dataset row to the ``messages`` format.

    Accepts rows that already have a ``messages`` list, as well as the
    ``prompt``/``completion`` rows written by ``export_telegram_sft.py``.
    In the latter case the first paragraph before ``\\n\\n`` becomes the
    system message and the rest becomes the user message; without the
    separator the whole prompt is the user message.
    """
    messages = record.get("messages")
    if isinstance(messages, list):
        if not messages or not all(
            isinstance(message, dict)
            and isinstance(message.get("role"), str)
            and isinstance(message.get("content"), str)
            for message in messages
        ):
            raise ValueError(
                "messages must be a non-empty list of role/content objects"
            )
        return record
    prompt = record.get("prompt")
    completion = record.get("completion")
    if isinstance(prompt, str) and isinstance(completion, str):
        normalized: list[dict[str, object]] = []
        # Экспортёр разделяет system и историю ровно одним "\n\n" в конце
        # system; сам system_prompt может содержать пустые строки, поэтому
        # режем по последнему разделителю.
        if "\n\n" in prompt:
            system, _, user = prompt.rpartition("\n\n")
            normalized.append({"role": "system", "content": system})
            normalized.append({"role": "user", "content": user})
        else:
            normalized.append({"role": "user", "content": prompt})
        normalized.append({"role": "assistant", "content": completion})
        converted = {
            key: value
            for key, value in record.items()
            if key not in ("prompt", "completion")
        }
        converted["messages"] = normalized
        return converted
    raise ValueError(
        "unsupported record format: expected a 'messages' list "
        "or string 'prompt' and 'completion'"
    )


def is_sanya(record: dict[str, object], marker: str) -> bool:
    messages = record.get("messages")
    if not isinstance(messages, list):
        return False
    return any(
        message.get("role") == "system"
        and marker in str(message.get("content") or "")
        for message in messages
    )


def check_sanya_row(
    record: dict[str, object], options: FilterOptions
) -> str | None:
    """Return a drop reason for a Sanya row, or None when it is usable."""
    messages = record["messages"]
    assert isinstance(messages, list)
    answer = last_content(messages, "assistant").strip()
    question = last_content(messages, "user").strip()
    if len(answer) < options.min_chars:
        return "short_completion"
    if len(WORD_RE.findall(answer)) < options.min_words:
        return "few_words"
    if len(question) < options.min_user_chars:
        return "short_user"
    if ends_with_self(question, options.self_aliases):
        return "self_continuation"
    folded = answer.casefold()
    if any(
        needle.casefold() in folded for needle in options.drop_substrings
    ):
        return "blacklisted"
    return None


def ends_with_self(question: str, aliases: tuple[str, ...]) -> bool:
    """True when the last rendered line is written by the bot itself.

    Sanya often split one thought into several Telegram messages. The next
    fragment then becomes a separate training row whose "answer" just
    continues the previous line, which teaches the model to ignore the
    interlocutor.
    """
    names = LINE_NAME_RE.findall(question)
    if not names:
        return False
    last = names[-1].strip().casefold()
    return any(last == alias.casefold() for alias in aliases)


def filter_records(
    records: list[dict[str, object]], options: FilterOptions
) -> tuple[list[dict[str, object]], FilterStats]:
    stats = FilterStats(input_rows=len(records))
    seen: set[tuple[str, ...]] = set()
    sanya_kept: list[dict[str, object]] = []
    instructions: list[dict[str, object]] = []

    for record in records:
        record = record_to_messages(record)
        messages = record.get("messages")
        assert isinstance(messages, list)
        if not is_sanya(record, options.sanya_marker):
            stats.instruction_rows += 1
            instructions.append(record)
            continue
        stats.sanya_rows += 1
        reason = check_sanya_row(record, options)
        if reason == "short_completion":
            stats.dropped_short_completion += 1
            continue
        if reason == "few_words":
            stats.dropped_few_words += 1
            continue
        if reason == "short_user":
            stats.dropped_short_user += 1
            continue
        if reason == "self_continuation":
            stats.dropped_self_continuation += 1
            continue
        if reason == "blacklisted":
            stats.dropped_blacklisted += 1
            continue
        key = tuple(
            normalize(str(message.get("content") or ""))
            for message in messages
        )
        if key in seen:
            stats.dropped_duplicate += 1
            continue
        seen.add(key)
        answer = last_content(messages, "assistant")
        stats.completion_chars.append(len(answer))
        sanya_kept.append(record)

    stats.kept_sanya = len(sanya_kept)

    ratio = options.instruction_ratio
    if 0 < ratio < 1 and sanya_kept and instructions:
        limit = max(1, round(len(sanya_kept) * ratio / (1 - ratio)))
        if len(instructions) > limit:
            rng = random.Random(options.seed)
            instructions = rng.sample(instructions, limit)

    stats.kept_instructions = len(instructions)
    result = sanya_kept + instructions
    rng = random.Random(options.seed)
    rng.shuffle(result)
    stats.output_rows = len(result)
    return result, stats


def _instruction_ratio(value: str) -> float:
    try:
        ratio = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"bad ratio: {value!r}") from exc
    if not 0 <= ratio <= 1:
        raise argparse.ArgumentTypeError("ratio must be between 0 and 1")
    return ratio


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.finetune.filter_sft",
        description="Отфильтровать короткие и дублирующиеся примеры из SFT JSONL.",
    )
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--min-chars", type=int, default=25)
    parser.add_argument("--min-words", type=int, default=3)
    parser.add_argument("--min-user-chars", type=int, default=10)
    parser.add_argument(
        "--sanya-marker", default=DEFAULT_SANYA_MARKER
    )
    parser.add_argument(
        "--self-aliases",
        default=",".join(DEFAULT_SELF_ALIASES),
        help="имена, которыми Саня подписан в истории (через запятую)",
    )
    parser.add_argument(
        "--drop-substring",
        default="",
        help="выбросить ответы, содержащие любую из подстрок (через запятую)",
    )
    parser.add_argument(
        "--instruction-ratio",
        type=_instruction_ratio,
        default=0.2,
        help="доля инструкций в результате (0..1); 0 или 1 — не менять их количество",
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--stats-json", type=Path, default=None)
    parser.add_argument("--dry-run", action="store_true")
    return parser


def load_records(path: Path) -> list[dict[str, object]]:
    records: list[dict[str, object]] = []
    for number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name}:{number}: invalid JSON: {exc}") from exc
        if not isinstance(record, dict):
            raise ValueError(f"{path.name}:{number}: must be a JSON object")
        try:
            records.append(record_to_messages(record))
        except ValueError as exc:
            raise ValueError(f"{path.name}:{number}: {exc}") from exc
    return records


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    options = FilterOptions(
        min_chars=args.min_chars,
        min_words=args.min_words,
        min_user_chars=args.min_user_chars,
        sanya_marker=args.sanya_marker,
        self_aliases=tuple(
            alias.strip()
            for alias in args.self_aliases.split(",")
            if alias.strip()
        ),
        drop_substrings=tuple(
            item.strip() for item in args.drop_substring.split(",") if item.strip()
        ),
        instruction_ratio=args.instruction_ratio,
        seed=args.seed,
    )
    try:
        records = load_records(args.input)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    filtered, stats = filter_records(records, options)
    print(
        f"rows: {stats.input_rows} in -> {stats.output_rows} out "
        f"(sanya {stats.kept_sanya}, instructions {stats.kept_instructions})"
    )
    print(
        "dropped: "
        f"short={stats.dropped_short_completion} "
        f"few_words={stats.dropped_few_words} "
        f"short_user={stats.dropped_short_user} "
        f"self_continuation={stats.dropped_self_continuation} "
        f"blacklisted={stats.dropped_blacklisted} "
        f"duplicate={stats.dropped_duplicate}"
    )
    print(f"completion chars: {stats.as_dict()['completion_chars']}")

    if not filtered:
        print(
            "error: no records left after filtering; refusing to write empty output",
            file=sys.stderr,
        )
        return 1

    if args.dry_run:
        return 0

    try:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        with args.output.open("w", encoding="utf-8") as handle:
            for record in filtered:
                handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        print(f"written: {args.output}")
        if args.stats_json:
            args.stats_json.parent.mkdir(parents=True, exist_ok=True)
            args.stats_json.write_text(
                json.dumps(stats.as_dict(), ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
    except OSError as exc:
        print(f"error: cannot write output: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
