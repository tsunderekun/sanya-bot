"""Markdown coverage report for an eval dataset.

The report answers one question: which slices of the behaviour we care about
have no cases at all? Counts are rendered in a fixed order and missing
combinations stay in the tables as zeros, so the output does not depend on
the order of cases in the dataset.
"""

from __future__ import annotations

from collections import Counter

from scripts.eval.dataset import Case

MODE_ORDER = ("chat", "detail", "code", "prompt")
CHAT_TYPE_ORDER = ("private", "supergroup")
SETUP_KEY_ORDER = (
    "safe_mode",
    "force_gpu_query",
    "reply_mode",
    "tone",
    "lore_level",
    "author_notes",
    "chat_lore",
    "author_username",
    "author_first_name",
)


def _ordered(canonical: tuple[str, ...], values: object) -> list[str]:
    """Keep the canonical order first, then append unknown values sorted."""
    seen = set(values)  # type: ignore[arg-type]
    extras = sorted(seen - set(canonical))
    return list(canonical) + extras


def _percent(count: int, total: int) -> str:
    share = (100.0 * count / total) if total else 0.0
    return f"{share:.1f}%"


def _matrix_gaps(cases: list[Case]) -> list[str]:
    """Gaps for every canonical ``mode × chat_type`` slice with no cases."""
    matrix = Counter((case.mode, case.chat_type) for case in cases)
    gaps: list[str] = []
    for mode in MODE_ORDER:
        for chat_type in CHAT_TYPE_ORDER:
            if matrix.get((mode, chat_type), 0) == 0:
                gaps.append(f"- нет кейсов: {mode} × {chat_type}")
    unknown_modes = sorted({case.mode for case in cases} - set(MODE_ORDER))
    unknown_chat_types = sorted(
        {case.chat_type for case in cases} - set(CHAT_TYPE_ORDER)
    )
    for mode in unknown_modes:
        gaps.append(f"- неизвестный mode: {mode}")
    for chat_type in unknown_chat_types:
        gaps.append(f"- неизвестный chat_type: {chat_type}")
    return gaps


def _setup_gaps(cases: list[Case]) -> list[str]:
    """Unused known setup keys, in the same order as the setup table."""
    counts: Counter[str] = Counter()
    for case in cases:
        counts.update(case.setup.keys())
    return [
        f"- setup.{key}: 0 кейсов"
        for key in SETUP_KEY_ORDER
        if counts.get(key, 0) == 0
    ]


def coverage_gaps(
    cases: list[Case], *, include_setup: bool = False
) -> list[str]:
    """Return human-readable coverage gaps for ``cases``.

    The mode × chat_type matrix is the release gate: every slice must have at
    least one case. Setup keys are optional by design, so unused ones are only
    added on request (``include_setup=True``) for the informational report and
    must not fail the CLI by default.
    """
    gaps = _matrix_gaps(cases)
    if include_setup:
        gaps.extend(_setup_gaps(cases))
    return gaps


def build_coverage(cases: list[Case]) -> str:
    """Render a deterministic Markdown coverage report for ``cases``."""
    total = len(cases)
    flaky = sum(1 for case in cases if case.flaky)

    modes = _ordered(MODE_ORDER, (case.mode for case in cases))
    chat_types = _ordered(CHAT_TYPE_ORDER, (case.chat_type for case in cases))
    mode_counts = Counter(case.mode for case in cases)
    chat_counts = Counter(case.chat_type for case in cases)
    matrix = Counter((case.mode, case.chat_type) for case in cases)

    setup_counts: Counter[str] = Counter()
    for case in cases:
        setup_counts.update(case.setup.keys())
    setup_keys = _ordered(SETUP_KEY_ORDER, setup_counts.keys())

    lines = [
        "# Покрытие eval-датасета",
        "",
        f"Всего кейсов: {total}; flaky: {flaky}.",
        "",
        "## По mode",
        "",
        "| mode | кейсов | доля |",
        "|---|---:|---:|",
    ]
    for mode in modes:
        count = mode_counts.get(mode, 0)
        lines.append(f"| {mode} | {count} | {_percent(count, total)} |")
    lines.append(f"| **итого** | **{total}** | **{_percent(total, total)}** |")

    lines += [
        "",
        "## По chat_type",
        "",
        "| chat_type | кейсов | доля |",
        "|---|---:|---:|",
    ]
    for chat_type in chat_types:
        count = chat_counts.get(chat_type, 0)
        lines.append(f"| {chat_type} | {count} | {_percent(count, total)} |")
    lines.append(f"| **итого** | **{total}** | **{_percent(total, total)}** |")

    header = "| mode | " + " | ".join(chat_types) + " | итого |"
    divider = "|---|" + "---:|" * len(chat_types) + "---:|"
    lines += ["", "## mode × chat_type", "", header, divider]
    for mode in modes:
        cells = [str(matrix.get((mode, chat_type), 0)) for chat_type in chat_types]
        lines.append(
            f"| {mode} | " + " | ".join(cells) + f" | {mode_counts.get(mode, 0)} |"
        )
    totals = [str(chat_counts.get(chat_type, 0)) for chat_type in chat_types]
    lines.append(
        "| **итого** | "
        + " | ".join(f"**{value}**" for value in totals)
        + f" | **{total}** |"
    )

    lines += [
        "",
        "## setup",
        "",
        "| ключ | кейсов | доля |",
        "|---|---:|---:|",
    ]
    for key in setup_keys:
        count = setup_counts.get(key, 0)
        lines.append(f"| {key} | {count} | {_percent(count, total)} |")

    gaps = coverage_gaps(cases, include_setup=True)

    lines += ["", "## Пробелы", ""]
    lines += gaps or ["- Пробелов нет."]

    return "\n".join(lines) + "\n"
