"""Статистика для сравнения двух прогонов eval.

Только stdlib: точный тест Мак-Немара на дискордантных парах и paired
bootstrap доверительный интервал для разницы средних. Обе функции работают
с уже сопоставленными парами: элемент i в ``baseline`` соответствует
элементу i в ``candidate``.
"""

from __future__ import annotations

from math import comb
from random import Random
from typing import Any, Sequence

ALPHA = 0.05
"""Уровень значимости, используемый по умолчанию (95% CI)."""


def _validate_lengths(baseline: Sequence[Any], candidate: Sequence[Any]) -> int:
    if len(baseline) != len(candidate):
        raise ValueError(
            "baseline и candidate должны быть одной длины: "
            f"{len(baseline)} != {len(candidate)}"
        )
    return len(baseline)


def mcnemar_exact(baseline: Sequence[bool], candidate: Sequence[bool]) -> dict:
    """Точный двусторонний тест Мак-Немара на парных бинарных исходах.

    ``n01`` — пары, где baseline провалился, а candidate прошёл (улучшение),
    ``n10`` — обратное (ухудшение). Совпавшие пары в тест не входят.

    При H0 дискордантные пары распределены как ``Binomial(n, 0.5)``.
    Двусторонний p-value: ``min(1, 2 * P(X <= min(n01, n10)))``.

    Возвращает ``{"n01": int, "n10": int, "p_value": float}``.
    """
    _validate_lengths(baseline, candidate)

    n01 = 0
    n10 = 0
    for before, after in zip(baseline, candidate):
        if bool(before) == bool(after):
            continue
        if after:
            n01 += 1
        else:
            n10 += 1

    n = n01 + n10
    if n == 0:
        p_value = 1.0
    else:
        tail = sum(comb(n, k) for k in range(min(n01, n10) + 1)) / (2**n)
        p_value = min(1.0, 2.0 * tail)

    return {"n01": n01, "n10": n10, "p_value": p_value}


def _percentile(sorted_values: Sequence[float], q: float) -> float:
    """Линейная интерполяция процентиля для уже отсортированного списка."""
    if len(sorted_values) == 1:
        return float(sorted_values[0])
    position = (len(sorted_values) - 1) * q
    lower = int(position)
    upper = min(lower + 1, len(sorted_values) - 1)
    fraction = position - lower
    return float(
        sorted_values[lower]
        + (sorted_values[upper] - sorted_values[lower]) * fraction
    )


def paired_bootstrap_ci(
    baseline: Sequence[float],
    candidate: Sequence[float],
    *,
    n_boot: int = 10000,
    seed: int = 42,
    alpha: float = ALPHA,
) -> dict:
    """Paired bootstrap 95% CI для ``mean(candidate - baseline)``.

    Пересэмплируются разницы по парам с возвращением; на каждой итерации
    берётся среднее. Интервал — процентильный. При ``n == 0`` разница
    не определена (``None``); при ``n == 1`` интервал вырожден в единственную
    разницу, что честно отражает отсутствие информации о разбросе.

    Возвращает ``{"mean_delta": float | None, "ci_low": float | None,
    "ci_high": float | None}``.
    """
    n = _validate_lengths(baseline, candidate)
    if n_boot < 1:
        raise ValueError("n_boot должен быть >= 1")
    if not 0.0 < alpha < 1.0:
        raise ValueError("alpha должен быть в интервале (0, 1)")

    if n == 0:
        return {"mean_delta": None, "ci_low": None, "ci_high": None}

    diffs = [float(after) - float(before) for before, after in zip(baseline, candidate)]
    mean_delta = sum(diffs) / n

    rng = Random(seed)
    boot_means = []
    for _ in range(n_boot):
        total = 0.0
        for _ in range(n):
            total += diffs[rng.randrange(n)]
        boot_means.append(total / n)
    boot_means.sort()

    return {
        "mean_delta": mean_delta,
        "ci_low": _percentile(boot_means, alpha / 2.0),
        "ci_high": _percentile(boot_means, 1.0 - alpha / 2.0),
    }


def _index_cases(report: dict) -> dict[tuple[Any, Any], dict]:
    cases = report.get("cases") or []
    if not isinstance(cases, list):
        raise ValueError("report['cases'] должен быть списком")
    index: dict[tuple[Any, Any], dict] = {}
    for case in cases:
        if not isinstance(case, dict):
            raise ValueError("каждый кейс отчёта должен быть словарём")
        key = (case.get("id"), case.get("seed"))
        if key in index:
            raise ValueError(
                f"в отчёте повторяется пара (id, seed): {key!r}"
            )
        index[key] = case
    return index


def _passed(case: dict) -> bool | None:
    quality = case.get("quality")
    if isinstance(quality, dict) and isinstance(quality.get("passed"), bool):
        return quality["passed"]
    return None


def compare_reports(
    baseline: dict, candidate: dict, *, allow_model_change: bool = False
) -> dict:
    """Сравнить два отчёта ``run_cases`` по парам ``(id, seed)``.

    В статистику попадают только пары, где у обоих прогонов ``status == "ok"``
    и есть булев ``quality.passed``. Разница считается по доле прошедших
    кейсов (0/1 на пару), поэтому ``mean_delta`` и границы CI — доли
    в диапазоне [-1, 1].

    ``comparable`` = False, если нет общих пар, нет пар с ``status == "ok"``
    у обоих или сопоставимая пара всего одна: по одной паре нельзя оценить
    ни разброс, ни значимость. В этом случае ``reason`` объясняет причину,
    а метрики заполнены только если пары существуют.
    """
    base_manifest = baseline.get("manifest")
    cand_manifest = candidate.get("manifest")
    if isinstance(base_manifest, dict) and isinstance(cand_manifest, dict):
        for field in (
            "dataset_sha256",
            "prompts_sha256",
            "system_prompt_sha256",
            "model",
            "think",
            "seeds",
            "temperature",
            "top_p",
            "top_k",
            "num_predict",
        ):
            if field == "model" and allow_model_change:
                continue
            before = base_manifest.get(field)
            after = cand_manifest.get(field)
            if before is not None and after is not None and before != after:
                return {
                    "comparable": False,
                    "reason": (
                        f"изменился {field}: {before!r} -> {after!r}; "
                        "это разные измерительные приборы"
                    ),
                    "pairs": 0,
                    "wins": 0,
                    "losses": 0,
                    "ties": 0,
                    "mcnemar_p": None,
                    "mean_delta": None,
                    "ci_low": None,
                    "ci_high": None,
                }

    base_index = _index_cases(baseline)
    cand_index = _index_cases(candidate)
    common = sorted(
        set(base_index) & set(cand_index),
        key=lambda pair: (str(pair[0]), str(pair[1])),
    )

    pair_rows: list[tuple[bool, bool]] = []
    excluded = 0
    for key in common:
        base_case = base_index[key]
        cand_case = cand_index[key]
        if base_case.get("status") != "ok" or cand_case.get("status") != "ok":
            excluded += 1
            continue
        base_passed = _passed(base_case)
        cand_passed = _passed(cand_case)
        if base_passed is None or cand_passed is None:
            excluded += 1
            continue
        pair_rows.append((base_passed, cand_passed))

    pairs = len(pair_rows)
    wins = sum(1 for before, after in pair_rows if after and not before)
    losses = sum(1 for before, after in pair_rows if before and not after)
    ties = pairs - wins - losses

    reason: str | None = None
    if not common:
        reason = "в отчётах нет общих пар (id, seed)"
    elif pairs == 0:
        reason = (
            "нет общих пар со status=ok и quality.passed у обоих отчётов "
            f"(пересечение: {len(common)}, отброшено: {excluded})"
        )
    elif pairs < 2:
        reason = "сопоставима всего одна пара: для оценки разницы нужно минимум две"

    comparable = reason is None

    if pairs == 0:
        return {
            "comparable": False,
            "reason": reason,
            "pairs": 0,
            "wins": 0,
            "losses": 0,
            "ties": 0,
            "mcnemar_p": None,
            "mean_delta": None,
            "ci_low": None,
            "ci_high": None,
        }

    base_values = [1.0 if before else 0.0 for before, _ in pair_rows]
    cand_values = [1.0 if after else 0.0 for _, after in pair_rows]
    mcnemar = mcnemar_exact(base_values, cand_values)
    bootstrap = paired_bootstrap_ci(base_values, cand_values)

    return {
        "comparable": comparable,
        "reason": reason,
        "pairs": pairs,
        "wins": wins,
        "losses": losses,
        "ties": ties,
        "mcnemar_p": mcnemar["p_value"],
        "mean_delta": bootstrap["mean_delta"],
        "ci_low": bootstrap["ci_low"],
        "ci_high": bootstrap["ci_high"],
    }
