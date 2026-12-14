"""Рендер markdown-отчётов eval: прогон и paired-сравнение.

Без внешних зависимостей: на вход подаются словари, которые возвращают
``runner.run_cases`` и ``stats.compare_reports``. Рендер устойчив к
отсутствующим полям и не падает на пустом отчёте.
"""

from __future__ import annotations

from typing import Any

WIDE_CI = 0.5
"""CI шире 50 п.п. на долевой шкале считаем широким и оговариваем это."""

MANIFEST_FIELDS = (
    "created_at",
    "git_sha",
    "prompts_sha256",
    "model",
    "base_url",
    "seeds",
    "think",
    "dataset_path",
    "dataset_sha256",
    "python",
    "platform",
)


def _escape(value: Any) -> str:
    text = str(value).replace("\r", " ").replace("\n", " ")
    text = " ".join(text.split())
    return text.replace("|", "\\|")


def _short(value: Any, limit: int = 80) -> str:
    text = _escape(value)
    if len(text) <= limit:
        return text
    return text[: limit - 1].rstrip() + "…"


def _ratio(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value * 100:.1f}%"
    return "—"


def _delta(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value * 100:+.1f} п.п."
    return "—"


def _interval(low: Any, high: Any) -> str:
    if isinstance(low, (int, float)) and isinstance(high, (int, float)):
        return f"[{low * 100:+.1f}; {high * 100:+.1f}] п.п."
    return "—"


def _p_value(value: Any) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "—"
    if value < 0.0001:
        return "< 0.0001"
    return f"{value:.4f}"


def _passed_label(case: dict) -> str:
    quality = case.get("quality")
    if isinstance(quality, dict) and isinstance(quality.get("passed"), bool):
        return "да" if quality["passed"] else "нет"
    return "—"


def _manifest_section(manifest: dict) -> list[str]:
    lines = ["## Манифест", ""]
    if not manifest:
        lines += ["_Манифест отсутствует._", ""]
        return lines

    fields = [key for key in MANIFEST_FIELDS if key in manifest]
    fields += sorted(key for key in manifest if key not in MANIFEST_FIELDS)

    lines += ["| Поле | Значение |", "| --- | --- |"]
    for key in fields:
        value = manifest[key]
        if isinstance(value, (list, tuple)):
            value = ", ".join(str(item) for item in value)
        lines.append(f"| {_escape(key)} | {_escape(value)} |")
    lines.append("")
    return lines


def _summary_section(summary: dict) -> list[str]:
    lines = ["## Summary", ""]
    if not summary:
        lines += ["_Summary отсутствует._", ""]
        return lines

    lines += ["| Метрика | Значение |", "| --- | --- |"]
    for key in ("total", "evaluated"):
        lines.append(f"| {key} | {_escape(summary.get(key, '—'))} |")
    lines.append(f"| coverage | {_ratio(summary.get('coverage'))} |")
    lines.append(f"| passed | {_escape(summary.get('passed', '—'))} |")
    lines.append(f"| quality | {_ratio(summary.get('quality'))} |")
    if "stable_quality" in summary:
        lines.append(f"| stable_quality | {_ratio(summary.get('stable_quality'))} |")
        lines.append(
            f"| flaky | {_escape(summary.get('flaky_failed', 0))} / "
            f"{_escape(summary.get('flaky_total', 0))} упало |"
        )
    lines.append("")
    return lines


def _is_number(value: Any) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool)


def _number(value: Any, digits: int = 2) -> str:
    if not _is_number(value):
        return "—"
    return f"{float(value):.{digits}f}"


def _metric_dist(dist: Any, key: str, *, digits: int = 0) -> str:
    if not isinstance(dist, dict):
        return "—"
    value = dist.get(key)
    if not _is_number(value):
        return "—"
    return f"{float(value):.{digits}f}"


def _metrics_section(report: dict, summary: dict) -> list[str]:
    metrics = report.get("metrics")
    if not isinstance(metrics, dict):
        metrics = summary.get("metrics")
    metrics = metrics if isinstance(metrics, dict) else {}

    lines = ["## Метрики", ""]
    if not metrics:
        lines += ["_Метрики отсутствуют._", ""]
        return lines

    calls = metrics.get("llm_calls_per_request")
    if isinstance(calls, dict):
        calls_text = (
            f"среднее {_number(calls.get('mean'))}, "
            f"медиана {_number(calls.get('median'))} "
            f"(запросов: {_escape(calls.get('total', '—'))})"
        )
    else:
        calls_text = "—"
    latency = metrics.get("latency_ms")
    queue_wait = metrics.get("queue_wait_ms")

    no_retry = metrics.get("no_retry_rate", metrics.get("first_pass_success"))
    queue_wait_count = (
        queue_wait.get("count")
        if isinstance(queue_wait, dict)
        and _is_number(queue_wait.get("count"))
        else 0
    )
    queue_wait_text = (
        f"{_metric_dist(queue_wait, 'p50')} / {_metric_dist(queue_wait, 'p95')}"
    )
    if queue_wait_count == 0:
        queue_wait_text += " (не измеряется)"

    lines += ["| Метрика | Значение |", "| --- | --- |"]
    lines.append(f"| no_retry_rate | {_ratio(no_retry)} |")
    lines.append(
        f"| first_pass_quality | {_ratio(metrics.get('first_pass_quality'))} |"
    )
    lines.append(f"| llm_calls_per_request | {calls_text} |")
    lines.append(
        f"| repeat_4gram_rate | {_ratio(metrics.get('repeat_4gram_rate'))} |"
    )
    lines.append(
        "| latency p50 / p95, мс | "
        f"{_metric_dist(latency, 'p50')} / {_metric_dist(latency, 'p95')} |"
    )
    lines.append(f"| queue_wait p50 / p95, мс | {queue_wait_text} |")
    lines.append(f"| empty_rate | {_ratio(metrics.get('empty_rate'))} |")
    lines.append(f"| fallback_rate | {_ratio(metrics.get('fallback_rate'))} |")
    lines.append(
        "| empty_or_fallback_rate | "
        f"{_ratio(metrics.get('empty_or_fallback_rate'))} |"
    )
    lines.append("")
    return lines


def _statuses_section(summary: dict, cases: list[dict]) -> list[str]:
    statuses = summary.get("statuses")
    if not isinstance(statuses, dict) or not statuses:
        statuses = {}
        for case in cases:
            status = str(case.get("status") or "unknown")
            statuses[status] = statuses.get(status, 0) + 1

    lines = ["## Статусы", ""]
    if not statuses:
        lines += ["_Статусов нет._", ""]
        return lines

    ordered = sorted(statuses.items(), key=lambda item: (-item[1], str(item[0])))
    lines += ["| status | Кол-во |", "| --- | --- |"]
    for status, count in ordered:
        lines.append(f"| {_escape(status)} | {_escape(count)} |")
    lines.append("")
    return lines


def _cases_section(cases: list[dict]) -> list[str]:
    lines = ["## Кейсы", ""]
    if not cases:
        lines += ["_Кейсов нет._", ""]
        return lines

    lines += [
        "| id | seed | status | passed | latency_ms | retries | Текст / ошибка |",
        "| --- | --- | --- | --- | --- | --- | --- |",
    ]
    for case in cases:
        error = case.get("error")
        text = case.get("text") or ""
        detail = f"ошибка: {error}" if error else text
        lines.append(
            "| {id} | {seed} | {status} | {passed} | {latency} | {retries} | {detail} |".format(
                id=_escape(case.get("id", "—")),
                seed=_escape(case.get("seed", "—")),
                status=_escape(case.get("status", "—")),
                passed=_passed_label(case),
                latency=_escape(case.get("latency_ms", "—")),
                retries=_escape(case.get("retries", "—")),
                detail=_short(detail),
            )
        )
    lines.append("")
    return lines


def render_markdown(report: dict) -> str:
    """Собрать markdown-отчёт по результату ``run_cases``."""
    manifest = report.get("manifest")
    summary = report.get("summary")
    cases = report.get("cases")

    manifest = manifest if isinstance(manifest, dict) else {}
    summary = summary if isinstance(summary, dict) else {}
    cases = cases if isinstance(cases, list) else []

    lines = ["# Eval report", ""]
    lines += _manifest_section(manifest)
    lines += _summary_section(summary)
    lines += _metrics_section(report, summary)
    lines += _statuses_section(summary, cases)
    lines += _cases_section(cases)
    return "\n".join(lines).rstrip() + "\n"


def _comparison_table(comparison: dict) -> list[str]:
    return [
        "| Метрика | Значение |",
        "| --- | --- |",
        f"| pairs | {_escape(comparison.get('pairs', '—'))} |",
        f"| wins | {_escape(comparison.get('wins', '—'))} |",
        f"| losses | {_escape(comparison.get('losses', '—'))} |",
        f"| ties | {_escape(comparison.get('ties', '—'))} |",
        f"| mcnemar_p | {_p_value(comparison.get('mcnemar_p'))} |",
        f"| mean_delta | {_delta(comparison.get('mean_delta'))} |",
        f"| 95% CI | {_interval(comparison.get('ci_low'), comparison.get('ci_high'))} |",
        "",
    ]


def compare_markdown(comparison: dict) -> str:
    """Собрать markdown-отчёт по результату ``stats.compare_reports``.

    При ``comparable=False`` отчёт прямо говорит, что сравнивать нельзя, и
    не выдаёт отсутствие данных за отсутствие разницы. При широком CI вывод
    помечается как слабый.
    """
    lines = ["# Paired comparison", ""]
    pairs = comparison.get("pairs")
    pairs = pairs if isinstance(pairs, int) else 0
    wins = comparison.get("wins")
    wins = wins if isinstance(wins, int) else 0
    losses = comparison.get("losses")
    losses = losses if isinstance(losses, int) else 0
    ties = comparison.get("ties")
    ties = ties if isinstance(ties, int) else 0

    lines += _comparison_table(comparison)

    if not comparison.get("comparable"):
        reason = comparison.get("reason") or "недостаточно сопоставимых пар"
        lines += ["## Вывод", ""]
        lines.append(f"Сравнение несостоятельно: {_escape(reason)}.")
        lines.append("")
        lines.append(
            "По этим данным нельзя утверждать ни то, что разница есть, "
            "ни то, что её нет."
        )
        lines.append("")
        return "\n".join(lines)

    p_value = comparison.get("mcnemar_p")
    mean_delta = comparison.get("mean_delta")
    ci_low = comparison.get("ci_low")
    ci_high = comparison.get("ci_high")

    lines += ["## Вывод", ""]
    if not isinstance(p_value, (int, float)) or not isinstance(
        mean_delta, (int, float)
    ):
        lines += ["_Недостаточно данных для вывода._", ""]
        return "\n".join(lines)

    significant = p_value < 0.05
    ci_excludes_zero = (
        isinstance(ci_low, (int, float))
        and isinstance(ci_high, (int, float))
        and (ci_low > 0 or ci_high < 0)
    )
    width = (
        float(ci_high) - float(ci_low)
        if isinstance(ci_low, (int, float)) and isinstance(ci_high, (int, float))
        else None
    )
    wide = width is not None and width > WIDE_CI
    interval = _interval(ci_low, ci_high)
    p_text = _p_value(p_value)
    delta_text = _delta(mean_delta)

    if wins == 0 and losses == 0 and pairs > 0:
        lines.append(
            "Все пары совпали: дискордантных пар нет, тест Мак-Немара "
            "не различает прогоны."
        )
        lines.append("")

    if significant and ci_excludes_zero:
        direction = "candidate лучше baseline" if mean_delta > 0 else "candidate хуже baseline"
        verdict = (
            f"Разница статистически значима: {direction} "
            f"(p = {p_text}, средняя разница {delta_text}, 95% CI {interval})."
        )
        if wide:
            verdict += (
                f" Интервал широкий ({width * 100:.1f} п.п.): "
                "направление есть, но величину оценивать рано."
            )
    elif not significant and not ci_excludes_zero:
        verdict = (
            "Статистически значимой разницы не обнаружено: "
            f"p = {p_text} ≥ 0.05, 95% CI {interval} включает 0. "
            "Это не доказывает, что разницы нет: на такой выборке "
            "эффект мог просто не проявиться."
        )
        if wide:
            verdict += (
                f" Интервал широкий ({width * 100:.1f} п.п.), "
                "поэтому вывод слабый."
            )
    else:
        verdict = (
            "Результат неоднозначен: тест Мак-Немара "
            f"(p = {p_text}) и bootstrap-CI ({interval}) расходятся. "
            "Нужен прогон побольше, прежде чем делать вывод."
        )
        if wide:
            verdict += f" CI широкий ({width * 100:.1f} п.п.)."

    lines += [verdict, ""]
    return "\n".join(lines)
