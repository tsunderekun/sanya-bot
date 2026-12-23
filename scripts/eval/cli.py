"""Command line entry point for the eval MVP.

Examples:
    python -m scripts.eval.cli validate
    python -m scripts.eval.cli run --seeds 42,1337
    python -m scripts.eval.cli compare --baseline old.json --candidate new.json
"""

from __future__ import annotations

import argparse
import asyncio
import json
import sys
from pathlib import Path
from typing import Sequence

from scripts.eval.coverage import build_coverage, coverage_gaps
from scripts.eval.dataset import (
    DEFAULT_CASES_PATH,
    Case,
    load_cases,
    resolve_cases_path,
    validate_cases,
)
from scripts.eval.index import main as index_main
from scripts.eval.report import compare_markdown, render_markdown
from scripts.eval.runner import RunConfig, run_cases
from scripts.eval.stats import compare_reports

DEFAULT_OUT = Path("artifacts/eval/run.json")


def _parse_seeds(value: str) -> tuple[int, ...]:
    seeds = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            seeds.append(int(part))
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"bad seed: {part!r}") from exc
    if not seeds:
        raise argparse.ArgumentTypeError("at least one seed is required")
    return tuple(dict.fromkeys(seeds))


def _positive_int(value: str) -> int:
    number = int(value)
    if number < 1:
        raise argparse.ArgumentTypeError("must be >= 1")
    return number


def _positive_float(value: str) -> float:
    number = float(value)
    if number <= 0:
        raise argparse.ArgumentTypeError("must be > 0")
    return number


def _non_negative_float(value: str) -> float:
    number = float(value)
    if number < 0:
        raise argparse.ArgumentTypeError("must be >= 0")
    return number


def _unit_float(value: str) -> float:
    number = float(value)
    if not 0.0 <= number <= 1.0:
        raise argparse.ArgumentTypeError("must be between 0 and 1")
    return number


def _load(path: Path) -> list[Case]:
    cases = load_cases(path)
    errors = validate_cases(cases)
    if errors:
        for error in errors:
            print(f"error: {error}", file=sys.stderr)
        raise SystemExit(1)
    return cases


def _select(cases: list[Case], case_ids: Sequence[str], limit: int | None) -> list[Case]:
    if case_ids:
        wanted = set(case_ids)
        known = {case.id for case in cases}
        unknown = sorted(wanted - known)
        if unknown:
            print(f"error: unknown case id(s): {', '.join(unknown)}", file=sys.stderr)
            raise SystemExit(1)
        cases = [case for case in cases if case.id in wanted]
    if limit is not None:
        cases = cases[:limit]
    if not cases:
        print("error: no cases selected", file=sys.stderr)
        raise SystemExit(1)
    return cases


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _cases_path(value: Path) -> Path:
    return resolve_cases_path(value)


def cmd_coverage(args: argparse.Namespace) -> int:
    path = _cases_path(args.cases)
    try:
        cases = _load(path)
    except (OSError, ValueError) as exc:
        print(f"error: cannot load {path}: {exc}", file=sys.stderr)
        return 1
    markdown = build_coverage(cases)
    if args.out:
        try:
            _write_text(Path(args.out), markdown)
        except OSError as exc:
            print(f"error: cannot write {args.out}: {exc}", file=sys.stderr)
            return 1
    if args.print:
        print(markdown)
    if args.fail_on_gaps:
        gaps = coverage_gaps(cases)
        if gaps:
            for gap in gaps:
                print(gap, file=sys.stderr)
            print(
                f"error: {len(gaps)} coverage gap(s)",
                file=sys.stderr,
            )
            return 3
    return 0


def cmd_validate(args: argparse.Namespace) -> int:
    path = _cases_path(args.cases)
    try:
        cases = _load(path)
    except (OSError, ValueError) as exc:
        print(f"error: cannot load {path}: {exc}", file=sys.stderr)
        return 1
    print(f"OK: {len(cases)} cases in {path}")
    return 0


def cmd_run(args: argparse.Namespace) -> int:
    cases_path = _cases_path(args.cases)
    try:
        cases = _select(_load(cases_path), args.case_ids, args.limit)
    except (OSError, ValueError) as exc:
        print(f"error: cannot load {cases_path}: {exc}", file=sys.stderr)
        return 1
    out = Path(args.out)
    markdown_out = Path(args.markdown_out) if args.markdown_out else out.with_suffix(".md")
    if args.thinking_policy is not None:
        thinking_policy = args.thinking_policy
        effective_think = thinking_policy in ("always", "auto")
    else:
        thinking_policy = "always" if args.think else "never"
        effective_think = args.think
    config = RunConfig(
        model=args.model,
        base_url=args.base_url,
        seeds=args.seeds,
        think=effective_think,
        thinking_policy=thinking_policy,
        timeout=args.timeout,
        temperature=args.temperature,
        top_p=args.top_p,
        top_k=args.top_k,
    )
    total = len(cases) * len(config.seeds)
    done = 0

    def progress(result: dict) -> None:
        nonlocal done
        done += 1
        passed = bool(result.get("quality", {}).get("passed"))
        print(
            f"[{done}/{total}] {result['id']} seed={result['seed']} "
            f"{result['status']} passed={'yes' if passed else 'no'} "
            f"{result['latency_ms']} ms",
            file=sys.stderr,
            flush=True,
        )

    try:
        report = asyncio.run(
            run_cases(
                cases,
                config,
                dataset_path=cases_path,
                on_result=progress,
            )
        )
    except Exception as exc:
        print(f"error: eval run failed: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    markdown = render_markdown(report)
    try:
        _write_json(out, report)
        _write_text(markdown_out, markdown)
    except OSError as exc:
        print(f"error: cannot write report: {exc}", file=sys.stderr)
        return 1
    if args.print:
        print(markdown)

    summary = report["summary"]
    print(
        f"cases={summary['total']} evaluated={summary['evaluated']} "
        f"coverage={summary['coverage'] * 100:.1f}% "
        f"passed={summary['passed']} quality={summary['quality'] * 100:.1f}%"
    )
    metrics = summary.get("metrics") or report.get("metrics") or {}
    if metrics:
        no_retry = metrics.get("no_retry_rate", metrics.get("first_pass_success"))
        first_pass_quality = metrics.get("first_pass_quality")

        def _pct(value: object) -> str:
            if isinstance(value, (int, float)) and not isinstance(value, bool):
                return f"{value * 100:.1f}%"
            return "—"

        calls = metrics.get("llm_calls_per_request") or {}
        latency = metrics.get("latency_ms") or {}
        print(
            f"metrics: no_retry={_pct(no_retry)} "
            f"first_pass_quality={_pct(first_pass_quality)} "
            f"llm_calls_mean={calls.get('mean')} "
            f"repeat_4gram={metrics.get('repeat_4gram_rate')} "
            f"latency_p50={latency.get('p50')} latency_p95={latency.get('p95')}"
        )
    print(f"report: {out}")
    print(f"markdown: {markdown_out}")

    if summary["coverage"] < args.min_coverage:
        print(
            f"error: coverage {summary['coverage']:.3f} < {args.min_coverage:.3f}",
            file=sys.stderr,
        )
        return 3
    if summary["quality"] < args.min_quality:
        print(
            f"error: quality {summary['quality']:.3f} < {args.min_quality:.3f}",
            file=sys.stderr,
        )
        return 2
    return 0


def cmd_compare(args: argparse.Namespace) -> int:
    try:
        baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
        candidate = json.loads(Path(args.candidate).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"error: cannot load report: {exc}", file=sys.stderr)
        return 1
    try:
        comparison = compare_reports(
            baseline, candidate, allow_model_change=args.allow_model_change
        )
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    out = Path(args.out) if args.out else Path(args.candidate).with_suffix(".compare.json")
    markdown_out = (
        Path(args.markdown_out)
        if args.markdown_out
        else out.with_suffix(".md")
    )
    markdown = compare_markdown(comparison)
    try:
        _write_json(out, comparison)
        _write_text(markdown_out, markdown)
    except OSError as exc:
        print(f"error: cannot write comparison: {exc}", file=sys.stderr)
        return 1
    print(markdown)
    print(f"comparison: {out}")
    print(f"markdown: {markdown_out}")
    if args.strict and not comparison.get("comparable"):
        return 3
    return 0


def cmd_index(args: argparse.Namespace) -> int:
    argv = ["--dir", str(args.dir)]
    if args.out:
        argv += ["--out", str(args.out)]
    if args.print:
        argv.append("--print")
    return index_main(argv)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.eval.cli",
        epilog=(
            "Datasets: scripts/eval/cases_v14.jsonl (aliases: v14, cases_v14), "
            "scripts/eval/cases_dialogue_v1.jsonl "
            "(aliases: dialogue_v1, cases_dialogue_v1)."
        ),
    )
    sub = parser.add_subparsers(dest="command", required=True)

    coverage = sub.add_parser("coverage", help="report eval dataset coverage")
    coverage.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH)
    coverage.add_argument("--out", default=None, help="write markdown to this path")
    coverage.add_argument("--print", action="store_true", help="print the markdown")
    coverage.add_argument(
        "--fail-on-gaps",
        action="store_true",
        help="exit 3 when any mode x chat_type slice has no cases",
    )
    coverage.set_defaults(func=cmd_coverage)

    validate = sub.add_parser("validate", help="load and validate a JSONL dataset")
    validate.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH)
    validate.set_defaults(func=cmd_validate)

    run = sub.add_parser("run", help="run the eval dataset against Ollama")
    run.add_argument("--cases", type=Path, default=DEFAULT_CASES_PATH)
    run.add_argument("--out", default=str(DEFAULT_OUT))
    run.add_argument("--markdown-out", default=None)
    run.add_argument("--seeds", type=_parse_seeds, default=(42,))
    run.add_argument("--model", default="sanya-huihui:latest")
    run.add_argument("--base-url", default="http://127.0.0.1:11434")
    run.add_argument("--think", action="store_true")
    run.add_argument(
        "--thinking-policy",
        choices=("always", "auto", "never"),
        default=None,
        help="always: think even in chat; auto: think only for DETAIL/CODE; "
        "never: no thinking. Overrides --think when set.",
    )
    run.add_argument("--timeout", type=_positive_float, default=180.0)
    run.add_argument("--temperature", type=_non_negative_float, default=None)
    run.add_argument("--top-p", dest="top_p", type=_unit_float, default=None)
    run.add_argument("--top-k", dest="top_k", type=_positive_int, default=None)
    run.add_argument("--case-id", dest="case_ids", action="append", default=None)
    run.add_argument("--limit", type=_positive_int, default=None)
    run.add_argument("--min-quality", type=_unit_float, default=0.0)
    run.add_argument("--min-coverage", type=_unit_float, default=0.0)
    run.add_argument("--print", action="store_true", help="print the markdown report")
    run.set_defaults(func=cmd_run)

    compare = sub.add_parser("compare", help="compare two run reports")
    compare.add_argument("--baseline", required=True)
    compare.add_argument("--candidate", required=True)
    compare.add_argument("--out", default=None)
    compare.add_argument("--markdown-out", default=None)
    compare.add_argument(
        "--strict",
        action="store_true",
        help="exit 3 when the reports are not comparable",
    )
    compare.add_argument(
        "--allow-model-change",
        action="store_true",
        help="compare deliberate model bake-offs; dataset must still match",
    )
    compare.set_defaults(func=cmd_compare)

    index = sub.add_parser("index", help="build a markdown index of run reports")
    index.add_argument("--dir", type=Path, default=Path("artifacts/eval"))
    index.add_argument(
        "--out",
        default=None,
        help="output path (default: <dir>/INDEX.md)",
    )
    index.add_argument("--print", action="store_true", help="print the markdown index")
    index.set_defaults(func=cmd_index)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
