"""Export a Telegram chat export into SFT JSONL for LFM3 fine-tuning.

The script is stdlib-only and deliberately conservative: it keeps only clean
text messages from the target member, builds a short dialogue context in the
same ``[Name]: text`` form the production bot uses, and writes one JSON object
per example with ``prompt`` and ``completion`` fields (completion-only loss).

See ``DATA.md`` for the on-disk format and the filtering rules.
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from dataclasses import dataclass, replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable, Mapping, Sequence

DEFAULT_SELF_ID = "user368426071"
DEFAULT_INPUT = Path("result.json")
DEFAULT_OUT_DIR = Path("artifacts/finetune")
DEFAULT_MIN_CHARS = 8
DEFAULT_CONTEXT = 6
DEFAULT_MERGE_GAP = 180
DEFAULT_MAX_MERGED_CHARS = 400
MAX_SENDER_NAME = 48
DEFAULT_VAL_FRACTION = 0.8
DEFAULT_TEST_FRACTION = 0.9
SPLITS = ("train", "val", "test")

DEFAULT_SYSTEM_PROMPT = (
    "Ты — Саня, участник дружеского Telegram-чата. Отвечай в чат коротко, живо "
    "и в своей манере. Сообщения собеседников приходят в виде «[Имя]: текст». "
    "Отвечай только своим сообщением, без имени, кавычек и пояснений."
)

# Order matters: links are replaced before mentions, phones before long IDs.
PII_RULES: tuple[tuple[str, re.Pattern[str], str], ...] = (
    (
        "link",
        re.compile(r"(?i)\b(?:https?://|tg://)\S+"),
        "[LINK]",
    ),
    (
        "link",
        re.compile(r"(?i)\b(?:www\.|t\.me/)\S+"),
        "[LINK]",
    ),
    (
        "username",
        re.compile(r"(?<![\w@])@[A-Za-z][A-Za-z0-9_]{3,31}\b"),
        "[USERNAME]",
    ),
    (
        "phone",
        re.compile(
            r"(?<![\w+])(?:\+\d[\d\s()\-]{6,13}\d"
            r"|8[\s\-()]?\d{3}[\s\-()]?\d{3}[\s\-()]?\d{2,4})(?![\w])"
        ),
        "[PHONE]",
    ),
    (
        "id",
        re.compile(r"(?<![\w-])\d{9,}(?![\w-])"),
        "[ID]",
    ),
)


class ExportError(ValueError):
    """Raised when the input export is malformed or the options conflict."""


@dataclass(frozen=True)
class Message:
    """A single Telegram export message after normalization."""

    id: int | None
    date: datetime
    sender_id: str
    sender_name: str
    text: str
    forwarded: bool = False
    media: bool = False
    service: bool = False
    reply_to: int | None = None


@dataclass(frozen=True)
class Example:
    """One SFT row: prompt with context, completion is the target message."""

    date: datetime
    split: str
    prompt: str
    completion: str
    context_size: int


@dataclass
class ExportResult:
    """Examples plus the counters needed for ``stats.json``."""

    examples: list[Example]
    stats: dict[str, Any]


def load_messages(path: Path) -> list[Mapping[str, Any]]:
    """Load the ``messages`` array from a Telegram export or a bare array."""
    with path.open("r", encoding="utf-8") as handle:
        data = json.load(handle)
    if isinstance(data, Mapping):
        messages = data.get("messages")
    elif isinstance(data, list):
        messages = data
    else:
        messages = None
    if not isinstance(messages, list):
        raise ExportError("export has no 'messages' array")
    if not messages:
        raise ExportError("export contains no messages")
    if not all(isinstance(item, Mapping) for item in messages):
        raise ExportError("'messages' must contain objects")
    return messages


def flatten_text(value: Any) -> str:
    """Flatten Telegram's ``str | list[str | dict]`` text representation."""
    if isinstance(value, str):
        return value
    if not isinstance(value, list):
        return ""
    parts: list[str] = []
    for part in value:
        if isinstance(part, str):
            parts.append(part)
        elif isinstance(part, Mapping):
            text = part.get("text")
            if isinstance(text, str):
                parts.append(text)
    return "".join(parts)


def normalize_text(text: str) -> str:
    """Collapse whitespace so every message stays on one prompt line."""
    return re.sub(r"\s+", " ", text).strip()


def sanitize_pii(text: str) -> tuple[str, Counter[str]]:
    """Replace usernames, links, phones and long IDs with placeholders."""
    hits: Counter[str] = Counter()
    for kind, pattern, placeholder in PII_RULES:
        text, count = pattern.subn(placeholder, text)
        if count:
            hits[kind] += count
    return text, hits


def parse_date(raw: Mapping[str, Any]) -> datetime:
    """Parse ``date`` or fall back to ``date_unixtime`` (naive UTC)."""
    value = raw.get("date")
    if isinstance(value, str) and value:
        try:
            parsed = datetime.fromisoformat(value)
        except ValueError:
            pass
        else:
            if parsed.tzinfo is not None:
                parsed = parsed.astimezone(timezone.utc).replace(tzinfo=None)
            return parsed
    unixtime = raw.get("date_unixtime")
    if unixtime not in (None, ""):
        try:
            return datetime.fromtimestamp(float(unixtime), tz=timezone.utc).replace(
                tzinfo=None
            )
        except (TypeError, ValueError, OSError) as exc:
            raise ExportError(f"bad date_unixtime: {unixtime!r}") from exc
    raise ExportError("message has neither 'date' nor 'date_unixtime'")


def parse_message(raw: Mapping[str, Any]) -> Message:
    """Normalize a raw export object without applying content filters."""
    raw_type = raw.get("type")
    message_id = raw.get("id")
    reply_to = raw.get("reply_to_message_id")
    return Message(
        id=message_id if isinstance(message_id, int) else None,
        date=parse_date(raw),
        sender_id=str(raw.get("from_id") or raw.get("actor_id") or ""),
        sender_name=str(raw.get("from") or raw.get("actor") or ""),
        text=flatten_text(raw.get("text")),
        forwarded=bool(raw.get("forwarded_from") or raw.get("forwarded_from_id")),
        media=any(key in raw for key in ("photo", "file", "media_type")),
        service=raw_type != "message",
        reply_to=reply_to if isinstance(reply_to, int) else None,
    )


def parse_day(value: str) -> datetime:
    """Parse a ``YYYY-MM-DD`` split boundary."""
    try:
        return datetime.strptime(value, "%Y-%m-%d")
    except ValueError as exc:
        raise ExportError(f"expected YYYY-MM-DD, got {value!r}") from exc


def default_boundaries(
    start: datetime, end: datetime
) -> tuple[datetime, datetime]:
    """Return the 80% / 90% points of the export time span."""
    span = end - start
    val_at = start + timedelta(seconds=span.total_seconds() * DEFAULT_VAL_FRACTION)
    test_at = start + timedelta(seconds=span.total_seconds() * DEFAULT_TEST_FRACTION)
    if test_at <= val_at:
        test_at = val_at + timedelta(seconds=1)
    return val_at, test_at


def resolve_boundaries(
    dates: Sequence[datetime],
    val_from: datetime | None,
    test_from: datetime | None,
) -> tuple[datetime, datetime]:
    """Apply explicit boundaries over the span-based defaults."""
    default_val, default_test = default_boundaries(min(dates), max(dates))
    val_at = val_from or default_val
    test_at = test_from or default_test
    if val_at >= test_at:
        raise ExportError("--val-from must be earlier than --test-from")
    return val_at, test_at


def split_for(date: datetime, val_at: datetime, test_at: datetime) -> str:
    """Chronological split assignment; boundaries belong to the later split."""
    if date >= test_at:
        return "test"
    if date >= val_at:
        return "val"
    return "train"


def format_line(message: Message) -> str:
    """Render a context line exactly like the production bot renders history."""
    name = message.sender_name[:MAX_SENDER_NAME]
    return f"[{name}]: {message.text}"


def render_prompt(system_prompt: str, context: Sequence[Message]) -> str:
    """Join the system prompt and the rendered dialogue context."""
    history = "\n".join(format_line(item) for item in context)
    return f"{system_prompt.strip()}\n\n{history}".strip()


def merge_self_runs(
    messages: Sequence[Message],
    self_id: str,
    max_gap: int,
    max_chars: int,
) -> tuple[list[Message], int]:
    """Merge consecutive self messages into a single target.

    Sanya often split one thought into several Telegram messages. Without
    merging, every fragment becomes its own training row and the model learns
    to answer with context-free pieces. Messages are merged when they follow
    each other, are at most ``max_gap`` seconds apart and the joined text stays
    within ``max_chars``. ``max_gap <= 0`` disables merging.
    """
    if max_gap <= 0:
        return list(messages), 0

    result: list[Message] = []
    merged_runs = 0
    index = 0
    while index < len(messages):
        message = messages[index]
        if message.sender_id != self_id:
            result.append(message)
            index += 1
            continue

        run = [message]
        cursor = index + 1
        while cursor < len(messages):
            following = messages[cursor]
            if following.sender_id != self_id:
                break
            # Answers to different messages must stay separate examples.
            if following.reply_to != run[0].reply_to:
                break
            previous = run[-1]
            gap = (following.date - previous.date).total_seconds()
            if gap > max_gap:
                break
            joined = "\n".join(item.text for item in (*run, following))
            if len(joined) > max_chars:
                break
            run.append(following)
            cursor += 1

        if len(run) == 1:
            result.append(message)
        else:
            merged_runs += 1
            result.append(
                replace(
                    message,
                    text="\n".join(item.text for item in run),
                    date=run[-1].date,
                )
            )
        index = cursor

    return result, merged_runs


def _process_source(
    messages: Sequence[Message],
    *,
    self_id: str,
    min_chars: int,
    context: int,
    system_prompt: str,
    val_at: datetime,
    test_at: datetime,
    seen: set[str],
    merge_gap: int = DEFAULT_MERGE_GAP,
    max_merged_chars: int = DEFAULT_MAX_MERGED_CHARS,
) -> dict[str, Any]:
    """Build examples for one source, sharing the dedupe set across sources."""
    dropped: Counter[str] = Counter()
    pii: Counter[str] = Counter()
    history: list[Message] = []
    examples: list[Example] = []
    targets_total = 0
    targets_short = 0
    targets_duplicate = 0
    targets_no_context = 0
    targets_self_reply = 0
    targets_reply = 0

    cleaned_messages: list[Message] = []
    for message in messages:
        if message.service:
            dropped["service"] += 1
            continue
        if message.forwarded:
            dropped["forwarded"] += 1
            continue
        if message.media:
            dropped["media"] += 1
            continue

        text = normalize_text(message.text)
        if not text:
            dropped["empty"] += 1
            continue

        cleaned, hits = sanitize_pii(text)
        pii.update(hits)
        name, _ = sanitize_pii(normalize_text(message.sender_name))
        cleaned_messages.append(replace(message, text=cleaned, sender_name=name))

    merged_messages, merged_runs = merge_self_runs(
        cleaned_messages, self_id, merge_gap, max_merged_chars
    )
    by_id = {item.id: item for item in cleaned_messages if item.id is not None}

    def with_quote(item: Message) -> Message:
        """Render a context line with the message it replies to."""
        quoted = by_id.get(item.reply_to) if item.reply_to else None
        if quoted is None or not quoted.text:
            return item
        snippet = quoted.text.replace("\n", " ")[:120]
        quoted_name = quoted.sender_name[:MAX_SENDER_NAME]
        return replace(
            item,
            text=f'(в ответ на {quoted_name}: "{snippet}") {item.text}',
        )

    for message in merged_messages:
        if message.sender_id != self_id:
            history.append(with_quote(message))
            continue

        targets_total += 1
        replied = by_id.get(message.reply_to) if message.reply_to else None
        if replied is not None and replied.sender_id == self_id:
            targets_self_reply += 1
            history.append(message)
            continue
        if len(message.text) < min_chars:
            targets_short += 1
            history.append(message)
            continue
        key = message.text.casefold()
        if key in seen:
            targets_duplicate += 1
            history.append(message)
            continue

        context_messages = history[-context:]
        if replied is not None:
            targets_reply += 1
            remaining = [
                item for item in context_messages if item.id != replied.id
            ]
            context_messages = (
                remaining[-(context - 1) :] if context > 1 else []
            )
            context_messages.append(with_quote(replied))
        if not context_messages:
            targets_no_context += 1
            history.append(message)
            continue

        seen.add(key)
        examples.append(
            Example(
                date=message.date,
                split=split_for(message.date, val_at, test_at),
                prompt=render_prompt(system_prompt, context_messages),
                completion=message.text,
                context_size=len(context_messages),
            )
        )
        history.append(message)

    return {
        "examples": examples,
        "dropped": dropped,
        "pii": pii,
        "targets_total": targets_total,
        "targets_short": targets_short,
        "targets_duplicate": targets_duplicate,
        "targets_no_context": targets_no_context,
        "targets_merged": merged_runs,
        "targets_self_reply": targets_self_reply,
        "targets_reply": targets_reply,
    }


def build_examples(
    raw_messages: Iterable[Mapping[str, Any]],
    *,
    self_id: str = DEFAULT_SELF_ID,
    min_chars: int = DEFAULT_MIN_CHARS,
    context: int = DEFAULT_CONTEXT,
    system_prompt: str = DEFAULT_SYSTEM_PROMPT,
    val_from: datetime | None = None,
    test_from: datetime | None = None,
    max_examples: int | None = None,
    merge_gap: int = DEFAULT_MERGE_GAP,
    max_merged_chars: int = DEFAULT_MAX_MERGED_CHARS,
) -> ExportResult:
    """Filter the export and turn target messages into SFT examples."""
    if min_chars < 0:
        raise ExportError("--min-chars must be non-negative")
    if context < 1:
        raise ExportError("--context must be at least 1")
    messages = [parse_message(raw) for raw in raw_messages]
    if not messages:
        raise ExportError("export contains no messages")

    val_at, test_at = resolve_boundaries(
        [message.date for message in messages], val_from, test_from
    )

    processed = _process_source(
        messages,
        self_id=self_id,
        min_chars=min_chars,
        context=context,
        system_prompt=system_prompt,
        val_at=val_at,
        test_at=test_at,
        seen=set(),
        merge_gap=merge_gap,
        max_merged_chars=max_merged_chars,
    )
    examples = processed["examples"]
    dropped = processed["dropped"]
    pii = processed["pii"]
    targets_total = processed["targets_total"]
    targets_short = processed["targets_short"]
    targets_duplicate = processed["targets_duplicate"]
    targets_no_context = processed["targets_no_context"]
    targets_merged = processed["targets_merged"]
    targets_self_reply = processed["targets_self_reply"]
    targets_reply = processed["targets_reply"]

    examples.sort(key=lambda example: (example.date, example.split))
    available = Counter(example.split for example in examples)
    kept = examples
    if max_examples is not None:
        if max_examples < 1:
            raise ExportError("--max-examples must be positive")
        used: Counter[str] = Counter()
        capped: list[Example] = []
        for example in examples:
            if used[example.split] >= max_examples:
                continue
            used[example.split] += 1
            capped.append(example)
        kept = capped

    splits: dict[str, dict[str, Any]] = {}
    for split in SPLITS:
        rows = [example for example in kept if example.split == split]
        splits[split] = {
            "examples": len(rows),
            "available": available.get(split, 0),
            "dropped_by_max_examples": available.get(split, 0) - len(rows),
            "from": rows[0].date.isoformat() if rows else None,
            "to": rows[-1].date.isoformat() if rows else None,
        }

    sizes = [example.context_size for example in kept]
    stats: dict[str, Any] = {
        "messages_total": len(messages),
        "sources": 1,
        "dropped": {
            "service": dropped["service"],
            "forwarded": dropped["forwarded"],
            "media": dropped["media"],
            "empty": dropped["empty"],
        },
        "targets": {
            "total": targets_total,
            "short": targets_short,
            "duplicate": targets_duplicate,
            "no_context": targets_no_context,
            "merged": targets_merged,
            "self_reply": targets_self_reply,
            "reply": targets_reply,
            "kept": len(kept),
        },
        "splits": splits,
        "context": {
            "min": min(sizes) if sizes else 0,
            "max": max(sizes) if sizes else 0,
            "avg": round(sum(sizes) / len(sizes), 2) if sizes else 0.0,
        },
        "dates": {
            "from": min(message.date for message in messages).isoformat(),
            "to": max(message.date for message in messages).isoformat(),
            "val_from": val_at.isoformat(),
            "test_from": test_at.isoformat(),
        },
        "pii_replacements": dict(sorted(pii.items())),
    }
    return ExportResult(examples=kept, stats=stats)


def build_examples_multi(
    sources: Sequence[Sequence[Mapping[str, Any]]],
    *,
    self_id: str = DEFAULT_SELF_ID,
    min_chars: int = DEFAULT_MIN_CHARS,
    context: int = DEFAULT_CONTEXT,
    system_prompt: str = DEFAULT_SYSTEM_PROMPT,
    val_from: datetime | None = None,
    test_from: datetime | None = None,
    max_examples: int | None = None,
    merge_gap: int = DEFAULT_MERGE_GAP,
    max_merged_chars: int = DEFAULT_MAX_MERGED_CHARS,
) -> ExportResult:
    """Build one dataset from several Telegram exports.

    Each source keeps its own dialogue history, while dedupe and chronological
    splits are shared. This lets a group chat and a personal chat be combined
    without mixing their context windows.
    """
    if min_chars < 0:
        raise ExportError("--min-chars must be non-negative")
    if context < 1:
        raise ExportError("--context must be at least 1")

    parsed_sources: list[list[Message]] = []
    all_messages: list[Message] = []
    for raw_messages in sources:
        parsed = [parse_message(raw) for raw in raw_messages]
        if parsed:
            parsed_sources.append(parsed)
            all_messages.extend(parsed)
    if not all_messages:
        raise ExportError("exports contain no messages")

    val_at, test_at = resolve_boundaries(
        [message.date for message in all_messages], val_from, test_from
    )
    seen: set[str] = set()
    examples: list[Example] = []
    dropped: Counter[str] = Counter()
    pii: Counter[str] = Counter()
    targets_total = 0
    targets_short = 0
    targets_duplicate = 0
    targets_no_context = 0
    targets_merged = 0
    targets_self_reply = 0
    targets_reply = 0
    for parsed in parsed_sources:
        processed = _process_source(
            parsed,
            self_id=self_id,
            min_chars=min_chars,
            context=context,
            system_prompt=system_prompt,
            val_at=val_at,
            test_at=test_at,
            seen=seen,
            merge_gap=merge_gap,
            max_merged_chars=max_merged_chars,
        )
        examples.extend(processed["examples"])
        dropped.update(processed["dropped"])
        pii.update(processed["pii"])
        targets_total += processed["targets_total"]
        targets_short += processed["targets_short"]
        targets_duplicate += processed["targets_duplicate"]
        targets_no_context += processed["targets_no_context"]
        targets_merged += processed["targets_merged"]
        targets_self_reply += processed["targets_self_reply"]
        targets_reply += processed["targets_reply"]

    examples.sort(key=lambda example: (example.date, example.split))
    available = Counter(example.split for example in examples)
    kept = examples
    if max_examples is not None:
        if max_examples < 1:
            raise ExportError("--max-examples must be positive")
        used: Counter[str] = Counter()
        capped: list[Example] = []
        for example in examples:
            if used[example.split] >= max_examples:
                continue
            used[example.split] += 1
            capped.append(example)
        kept = capped

    splits: dict[str, dict[str, Any]] = {}
    for split in SPLITS:
        rows = [example for example in kept if example.split == split]
        splits[split] = {
            "examples": len(rows),
            "available": available.get(split, 0),
            "dropped_by_max_examples": available.get(split, 0) - len(rows),
            "from": rows[0].date.isoformat() if rows else None,
            "to": rows[-1].date.isoformat() if rows else None,
        }

    sizes = [example.context_size for example in kept]
    stats: dict[str, Any] = {
        "messages_total": len(all_messages),
        "sources": len(parsed_sources),
        "dropped": {
            "service": dropped["service"],
            "forwarded": dropped["forwarded"],
            "media": dropped["media"],
            "empty": dropped["empty"],
        },
        "targets": {
            "total": targets_total,
            "short": targets_short,
            "duplicate": targets_duplicate,
            "no_context": targets_no_context,
            "merged": targets_merged,
            "self_reply": targets_self_reply,
            "reply": targets_reply,
            "kept": len(kept),
        },
        "splits": splits,
        "context": {
            "min": min(sizes) if sizes else 0,
            "max": max(sizes) if sizes else 0,
            "avg": round(sum(sizes) / len(sizes), 2) if sizes else 0.0,
        },
        "dates": {
            "from": min(message.date for message in all_messages).isoformat(),
            "to": max(message.date for message in all_messages).isoformat(),
            "val_from": val_at.isoformat(),
            "test_from": test_at.isoformat(),
        },
        "pii_replacements": dict(sorted(pii.items())),
    }
    return ExportResult(examples=kept, stats=stats)


def write_dataset(result: ExportResult, out_dir: Path) -> None:
    """Write ``{train,val,test}.jsonl`` and ``stats.json`` under ``out_dir``."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for split in SPLITS:
        rows = [example for example in result.examples if example.split == split]
        payload = "".join(
            json.dumps(
                {"prompt": example.prompt, "completion": example.completion},
                ensure_ascii=False,
            )
            + "\n"
            for example in rows
        )
        (out_dir / f"{split}.jsonl").write_text(payload, encoding="utf-8")
    (out_dir / "stats.json").write_text(
        json.dumps(result.stats, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )


def _non_negative_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not an integer: {value!r}") from exc
    if number < 0:
        raise argparse.ArgumentTypeError("must be non-negative")
    return number


def _positive_int(value: str) -> int:
    try:
        number = int(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError(f"not an integer: {value!r}") from exc
    if number <= 0:
        raise argparse.ArgumentTypeError("must be positive")
    return number


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.finetune.export_telegram_sft",
        description="Export a Telegram chat export into prompt/completion SFT JSONL.",
    )
    parser.add_argument(
        "--input",
        nargs="+",
        default=[str(DEFAULT_INPUT)],
        help="Telegram export JSON file(s) (default: result.json)",
    )
    parser.add_argument(
        "--out-dir",
        default=str(DEFAULT_OUT_DIR),
        help="output directory (default: artifacts/finetune)",
    )
    parser.add_argument(
        "--self-id",
        default=DEFAULT_SELF_ID,
        help=f"target member id (default: {DEFAULT_SELF_ID})",
    )
    parser.add_argument(
        "--min-chars",
        type=int,
        default=DEFAULT_MIN_CHARS,
        help="minimum target length after normalization (default: 8)",
    )
    parser.add_argument(
        "--context",
        type=_positive_int,
        default=DEFAULT_CONTEXT,
        help="previous messages placed into each prompt (default: 6)",
    )
    parser.add_argument(
        "--val-from",
        help="val start date, YYYY-MM-DD (default: 80%% of the export span)",
    )
    parser.add_argument(
        "--test-from",
        help="test start date, YYYY-MM-DD (default: 90%% of the export span)",
    )
    parser.add_argument(
        "--merge-gap",
        type=_non_negative_int,
        default=DEFAULT_MERGE_GAP,
        help=(
            "merge consecutive self messages sent within N seconds into one "
            "target (0 disables merging, default: %(default)s)"
        ),
    )
    parser.add_argument(
        "--merge-max-chars",
        type=_positive_int,
        default=DEFAULT_MAX_MERGED_CHARS,
        help="cap the merged target length (default: %(default)s)",
    )
    parser.add_argument(
        "--max-examples",
        type=_positive_int,
        help="cap examples per split, keeping the earliest (default: no cap)",
    )
    parser.add_argument(
        "--system-prompt",
        help="optional file with the system prompt",
    )
    parser.add_argument(
        "--stats-only",
        action="store_true",
        help="print stats as JSON and write no files",
    )
    return parser


def _read_system_prompt(path: str | None) -> str:
    if not path:
        return DEFAULT_SYSTEM_PROMPT
    text = Path(path).read_text(encoding="utf-8").strip()
    if not text:
        raise ExportError(f"system prompt file is empty: {path}")
    return text


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        system_prompt = _read_system_prompt(args.system_prompt)
        inputs = args.input if isinstance(args.input, list) else [args.input]
        sources = [load_messages(Path(path)) for path in inputs]
        result = build_examples_multi(
            sources,
            self_id=args.self_id,
            min_chars=args.min_chars,
            context=args.context,
            system_prompt=system_prompt,
            val_from=parse_day(args.val_from) if args.val_from else None,
            test_from=parse_day(args.test_from) if args.test_from else None,
            max_examples=args.max_examples,
            merge_gap=args.merge_gap,
            max_merged_chars=args.merge_max_chars,
        )
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.stats_only:
        json.dump(result.stats, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write("\n")
        return 0

    out_dir = Path(args.out_dir)
    try:
        write_dataset(result, out_dir)
    except OSError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    splits = result.stats["splits"]
    summary = ", ".join(
        f"{split}={splits[split]['examples']}" for split in SPLITS
    )
    print(f"wrote {len(result.examples)} examples ({summary}) to {out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
