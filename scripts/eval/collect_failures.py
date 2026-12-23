"""Collect redacted failed eval cases into a reusable failure corpus.

Reads one or more JSON reports produced by ``scripts.eval.cli run`` or
``scripts.finetune.eval_lfm3`` and emits one record per failed case with a
normalized reason, a coarse category and a short, whitespace-normalized excerpt
of the answer. Service details (dataset paths, stack traces, base URLs) are not
copied into the corpus; usernames, links, phones and long IDs in the answer are
masked with placeholders by default (``--no-redact`` disables that).

Examples:
    python -m scripts.eval.collect_failures artifacts/eval/run.json
    python -m scripts.eval.collect_failures a.json b.json --format md \
        --reason missed_fact --limit 20 --out artifacts/eval/failures.md
"""

from __future__ import annotations

import argparse
import json
import re
import sys
from collections import Counter
from pathlib import Path
from typing import Any, Sequence

from scripts.finetune.export_telegram_sft import sanitize_pii

REASONS = (
    "error",
    "timeout",
    "overbudget",
    "empty",
    "forbidden",
    "missed_fact",
    "length",
)
EXCERPT_LIMIT = 200

_KEYWORD_CATEGORIES = (
    ("vision", ("vision", "photo", "ocr", "image")),
    ("media", ("booru", "pic", "art", "sticker")),
    ("gpu", ("gpu", "rtx", "nvidia", "specs")),
    ("joke", ("joke", "punchline", "tease")),
    ("lore", ("lore", "kent", "shabbat")),
    ("group", ("group", "supergroup")),
    ("daily", ("daily", "chat")),
    ("tech", ("tech", "code", "python", "debug")),
    ("search", ("search",)),
    ("prompt", ("prompt",)),
    ("dictionary", ("dictionary", "word", "vocab")),
    ("cmd", ("cmd", "command")),
)
_PREFIX_RE = re.compile(r"^[a-z0-9]+$")


class ReportError(ValueError):
    """Raised when a report file cannot be read or is not a valid report."""


def _first_str(*values: Any) -> str | None:
    for value in values:
        if isinstance(value, str) and value.strip():
            return value.strip()
    return None


def _dataset_stem(value: str) -> str:
    name = value.replace("\\", "/").rstrip("/").split("/")[-1]
    if name.endswith(".jsonl") or name.endswith(".json"):
        name = name.rsplit(".", 1)[0]
    return name


def dataset_name(manifest: dict[str, Any], report: dict[str, Any]) -> str | None:
    """Return a path-free dataset label from the report manifest."""
    for source in (manifest, report):
        for key in ("dataset", "dataset_name", "dataset_path"):
            value = source.get(key)
            if isinstance(value, str) and value.strip():
                return _dataset_stem(value.strip())
    return None


def category_for(case_id: Any) -> str:
    """Derive a coarse category from the id prefix or a keyword heuristic."""
    if not isinstance(case_id, str):
        return "other"
    text = case_id.strip().lower()
    if not text:
        return "other"
    if "_" in text:
        prefix = text.split("_", 1)[0]
        if len(prefix) >= 2 and _PREFIX_RE.match(prefix) and prefix.isalnum():
            if any(char.isalpha() for char in prefix):
                return prefix
    for category, keywords in _KEYWORD_CATEGORIES:
        if any(keyword in text for keyword in keywords):
            return category
    return "other"


def answer_excerpt(
    text: Any, limit: int = EXCERPT_LIMIT, *, redact: bool = True
) -> str:
    """Normalize whitespace, redact PII (unless disabled) and truncate."""
    if not isinstance(text, str):
        return ""
    normalized = " ".join(text.split())
    if redact:
        normalized, _hits = sanitize_pii(normalized)
    if len(normalized) <= limit:
        return normalized
    if limit <= 1:
        return normalized[:limit]
    return normalized[: limit - 1].rstrip() + "…"


def _nonempty_list(value: Any) -> bool:
    return isinstance(value, (list, tuple)) and len(value) > 0


def is_failure(case: dict[str, Any]) -> bool:
    """True when the case is a failed attempt rather than a passing/skipped run.

    ``quality.passed`` is authoritative whenever it is present: an allowed
    empty reply or an overbudget case that was deliberately accepted is not a
    failure. Empty/overbudget without a bool verdict are still failures.
    """
    status = case.get("status")
    quality = case.get("quality")
    quality = quality if isinstance(quality, dict) else {}
    passed = quality.get("passed")
    if isinstance(passed, bool):
        return not passed
    if status in ("error", "timeout"):
        return True
    if status in ("empty", "overbudget"):
        return True
    if (
        _nonempty_list(quality.get("expect_failed"))
        or _nonempty_list(quality.get("forbid_hit"))
        or quality.get("length_ok") is False
    ):
        return True
    if status in (None, "ok", "skipped", "cancelled"):
        return False
    return True


def classify_reason(case: dict[str, Any]) -> str:
    """Map one failed case to a single reason, in a stable priority order."""
    status = case.get("status")
    quality = case.get("quality")
    quality = quality if isinstance(quality, dict) else {}
    if status == "error":
        return "error"
    if status == "timeout":
        return "timeout"
    if status == "overbudget":
        return "overbudget"
    if status == "empty":
        return "empty"
    if _nonempty_list(quality.get("forbid_hit")):
        return "forbidden"
    if _nonempty_list(quality.get("expect_failed")):
        return "missed_fact"
    if quality.get("length_ok") is False:
        return "length"
    text = case.get("text")
    if status == "ok" and isinstance(text, str) and not text.strip():
        return "empty"
    if isinstance(quality.get("passed"), bool) and not quality["passed"]:
        return "missed_fact"
    return "error"


def load_report(path: Path) -> dict[str, Any]:
    """Load and minimally validate a JSON eval report."""
    try:
        raw = path.read_text(encoding="utf-8")
    except OSError as exc:
        raise ReportError(f"cannot read {path}: {exc}") from exc
    except UnicodeDecodeError as exc:
        raise ReportError(f"{path}: not valid UTF-8 ({exc})") from exc
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError as exc:
        raise ReportError(
            f"invalid JSON in {path}: {exc.msg} (line {exc.lineno})"
        ) from exc
    if isinstance(payload, list):
        payload = {"cases": payload}
    if not isinstance(payload, dict):
        raise ReportError(f"{path}: report must be a JSON object with a 'cases' list")
    cases = payload.get("cases")
    if not isinstance(cases, list):
        raise ReportError(f"{path}: missing 'cases' list")
    if any(not isinstance(case, dict) for case in cases):
        raise ReportError(f"{path}: every entry in 'cases' must be an object")
    return payload


def collect_records(
    report: dict[str, Any],
    *,
    model_filter: str | None = None,
    reason_filter: str | None = None,
    redact: bool = True,
) -> list[dict[str, Any]]:
    """Extract normalized failure records from one parsed report."""
    manifest = report.get("manifest")
    manifest = manifest if isinstance(manifest, dict) else {}
    dataset = dataset_name(manifest, report)
    base_model = _first_str(manifest.get("model"), report.get("model"))
    records: list[dict[str, Any]] = []
    for case in report.get("cases", []):
        if not is_failure(case):
            continue
        model = _first_str(case.get("model"), base_model)
        if model_filter is not None and model != model_filter:
            continue
        reason = classify_reason(case)
        if reason_filter is not None and reason != reason_filter:
            continue
        records.append(
            {
                "case_id": "" if case.get("id") is None else str(case.get("id")),
                "dataset": dataset,
                "model": model,
                "seed": case.get("seed"),
                "status": case.get("status"),
                "category": category_for(case.get("id")),
                "reason": reason,
                "answer_excerpt": answer_excerpt(
                    case.get("text"), redact=redact
                ),
                "redacted": bool(redact),
            }
        )
    return records


def count_reasons(records: Sequence[dict[str, Any]]) -> dict[str, int]:
    counts = Counter(record.get("reason") for record in records)
    return {reason: counts[reason] for reason in REASONS if counts.get(reason)}


def count_categories(records: Sequence[dict[str, Any]]) -> dict[str, int]:
    counts = Counter(record.get("category") or "other" for record in records)
    return {category: counts[category] for category in sorted(counts)}


def format_summary(records: Sequence[dict[str, Any]]) -> str:
    lines = [f"failures: {len(records)}"]
    reasons = count_reasons(records)
    if reasons:
        lines.append("by reason:")
        for reason, count in reasons.items():
            lines.append(f"  {reason}: {count}")
    categories = count_categories(records)
    if categories:
        lines.append("by category:")
        for category, count in categories.items():
            lines.append(f"  {category}: {count}")
    return "\n".join(lines)


def _md_cell(value: Any) -> str:
    if value is None:
        return "—"
    text = str(value).replace("\r", " ").replace("\n", " ")
    text = " ".join(text.split())
    return text.replace("|", "\\|") or "—"


def render_markdown(records: Sequence[dict[str, Any]]) -> str:
    lines = ["# Корпус ошибок eval", "", f"Всего ошибок: {len(records)}", ""]
    if records:
        lines += [
            "| case_id | dataset | model | seed | status | category | reason "
            "| answer_excerpt |",
            "| --- | --- | --- | ---: | --- | --- | --- | --- |",
        ]
        for record in records:
            cells = [
                _md_cell(record.get(key))
                for key in (
                    "case_id",
                    "dataset",
                    "model",
                    "seed",
                    "status",
                    "category",
                    "reason",
                    "answer_excerpt",
                )
            ]
            lines.append("| " + " | ".join(cells) + " |")
    else:
        lines.append("_Ошибок не найдено._")
    lines += ["", "## Сводка", "", "```text", format_summary(records), "```", ""]
    return "\n".join(lines)


def render_jsonl(records: Sequence[dict[str, Any]]) -> str:
    return "".join(
        json.dumps(record, ensure_ascii=False) + "\n" for record in records
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.eval.collect_failures",
        description=(
            "Build a redacted corpus of failed eval cases from JSON run reports."
        ),
    )
    parser.add_argument("reports", nargs="+", type=Path, help="eval JSON report(s)")
    parser.add_argument(
        "--format",
        choices=("jsonl", "md"),
        default="jsonl",
        help="output format (default: jsonl)",
    )
    parser.add_argument("--model", default=None, help="keep only this model")
    parser.add_argument(
        "--reason",
        choices=REASONS,
        default=None,
        help="keep only failures with this reason",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=None,
        help="maximum number of failure records to emit",
    )
    parser.add_argument("--out", type=Path, default=None, help="write to file")
    parser.add_argument(
        "--redact",
        action=argparse.BooleanOptionalAction,
        default=True,
        help=(
            "mask usernames, links, phones and long IDs in answer excerpts "
            "(default: enabled; use --no-redact to disable)"
        ),
    )
    parser.add_argument(
        "--summary",
        action="store_true",
        help=(
            "also print the summary to stdout when --out is used "
            "(summary is always printed to stderr)"
        ),
    )
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.limit is not None and args.limit < 0:
        print("error: --limit must be non-negative", file=sys.stderr)
        return 1

    records: list[dict[str, Any]] = []
    try:
        for path in args.reports:
            report = load_report(path)
            records.extend(
                collect_records(
                    report,
                    model_filter=args.model,
                    reason_filter=args.reason,
                    redact=args.redact,
                )
            )
    except ReportError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    if args.limit is not None:
        records = records[: args.limit]

    if args.format == "md":
        text = render_markdown(records)
    else:
        text = render_jsonl(records)

    if args.out is not None:
        try:
            args.out.parent.mkdir(parents=True, exist_ok=True)
            args.out.write_text(text, encoding="utf-8")
        except OSError as exc:
            print(f"error: cannot write {args.out}: {exc}", file=sys.stderr)
            return 1
    else:
        sys.stdout.write(text)

    summary = format_summary(records)
    if args.summary and args.out is not None:
        sys.stdout.write(summary + "\n")
    else:
        print(summary, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
