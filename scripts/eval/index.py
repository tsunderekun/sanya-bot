"""Индекс артефактов eval: один markdown-файл на всю папку прогонов.

Сканирует ``*.json`` в директории, отбрасывает сравнения и всё, что не
похоже на отчёт прогона, и собирает таблицу, отсортированную по времени
создания (свежие сверху). Без внешних зависимостей и без побочных эффектов
кроме чтения файлов.

Пример:
    python -m scripts.eval.index --dir artifacts/eval --print
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any, Sequence

DEFAULT_DIR = Path("artifacts/eval")
MISSING = "—"


def _escape(value: Any) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ")
    text = " ".join(text.split())
    return text.replace("|", "\\|")


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _cell(value: Any) -> str:
    if value is None:
        return MISSING
    if isinstance(value, str):
        text = value.strip()
        return _escape(text) if text else MISSING
    return _escape(value)


def _percent(value: Any) -> str:
    if not _is_number(value):
        return MISSING
    return f"{value * 100:.1f}%"


def _prefix(value: Any, length: int) -> str:
    if not isinstance(value, str) or not value.strip():
        return MISSING
    return _escape(value.strip()[:length])


def _seeds(manifest: dict) -> str:
    seeds = manifest.get("seeds")
    if isinstance(seeds, (list, tuple)) and seeds:
        return _escape(", ".join(str(seed) for seed in seeds))
    if isinstance(seeds, (int, str)) and not isinstance(seeds, bool):
        text = str(seeds).strip()
        return _escape(text) if text else MISSING
    return MISSING


def _flaky(summary: dict) -> str:
    failed = summary.get("flaky_failed")
    total = summary.get("flaky_total")
    if _is_number(failed) and _is_number(total):
        return f"{int(failed)}/{int(total)}"
    return MISSING


def _is_run_report(report: Any) -> bool:
    if not isinstance(report, dict):
        return False
    return isinstance(report.get("manifest"), dict) or isinstance(
        report.get("summary"), dict
    )


def _load(path: Path) -> dict | None:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        print(f"warning: skipping {path.name}: {type(exc).__name__}", file=sys.stderr)
        return None
    if not _is_run_report(payload):
        return None
    return payload


def _row(path: Path, report: dict) -> dict:
    manifest = report.get("manifest")
    summary = report.get("summary")
    manifest = manifest if isinstance(manifest, dict) else {}
    summary = summary if isinstance(summary, dict) else {}
    return {
        "file": _escape(path.name),
        "created_at": _cell(manifest.get("created_at")),
        "model": _cell(manifest.get("model")),
        "git_sha": _prefix(manifest.get("git_sha"), 7),
        "dataset_sha256": _prefix(manifest.get("dataset_sha256"), 8),
        "seeds": _seeds(manifest),
        "quality": _percent(summary.get("quality")),
        "stable_quality": _percent(summary.get("stable_quality")),
        "flaky": _flaky(summary),
        "total": _cell(summary.get("total")),
        "_sort_key": str(manifest.get("created_at") or ""),
    }


def _collect(directory: Path) -> list[dict]:
    rows = []
    for path in sorted(directory.glob("*.json")):
        if not path.is_file() or "compare" in path.name.lower():
            continue
        report = _load(path)
        if report is not None:
            rows.append(_row(path, report))
    rows.sort(key=lambda row: (row["_sort_key"], row["file"]), reverse=True)
    return rows


HEADER = (
    "| file | created_at | model | git_sha | dataset_sha256 | seeds "
    "| quality | stable_quality | flaky | total |"
)
SEPARATOR = "| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |"


def build_index(directory: Path) -> str:
    """Собрать markdown-индекс по JSON-отчётам в ``directory``."""
    rows = _collect(Path(directory))
    lines = ["# Индекс прогонов", ""]
    if not rows:
        lines += ["_Прогонов не найдено._", ""]
        return "\n".join(lines)

    lines += [HEADER, SEPARATOR]
    for row in rows:
        lines.append(
            "| {file} | {created_at} | {model} | {git_sha} | {dataset_sha256} "
            "| {seeds} | {quality} | {stable_quality} | {flaky} | {total} |".format(
                **row
            )
        )
    lines.append("")
    return "\n".join(lines)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.eval.index",
        description="собрать markdown-индекс JSON-отчётов eval",
    )
    parser.add_argument("--dir", type=Path, default=DEFAULT_DIR)
    parser.add_argument(
        "--out",
        type=Path,
        default=None,
        help="куда писать индекс (по умолчанию <dir>/INDEX.md)",
    )
    parser.add_argument("--print", action="store_true", help="напечатать индекс")
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    directory = Path(args.dir)
    if not directory.is_dir():
        print(f"error: directory not found: {directory}", file=sys.stderr)
        return 1

    markdown = build_index(directory)
    out = Path(args.out) if args.out else directory / "INDEX.md"
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(markdown, encoding="utf-8")
    except OSError as exc:
        print(f"error: cannot write {out}: {exc}", file=sys.stderr)
        return 1
    if args.print:
        print(markdown, end="")
    print(f"index: {out}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
