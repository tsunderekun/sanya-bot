"""Тесты статистики и рендера eval. Без Ollama и сети."""

from __future__ import annotations

import pytest

from scripts.eval.report import compare_markdown, render_markdown
from scripts.eval.stats import compare_reports, mcnemar_exact, paired_bootstrap_ci


def make_case(
    case_id: str,
    seed: int,
    *,
    status: str = "ok",
    passed: bool | None = None,
    latency_ms: int = 100,
    retries: int = 0,
    text: str = "ответ",
    error: str | None = None,
) -> dict:
    case = {
        "id": case_id,
        "seed": seed,
        "status": status,
        "text": text,
        "latency_ms": latency_ms,
        "retries": retries,
        "error": error,
    }
    if passed is not None:
        case["quality"] = {
            "passed": passed,
            "expect_failed": [],
            "forbid_hit": [],
            "length_ok": True,
        }
    return case


def make_report(cases: list[dict], **manifest) -> dict:
    statuses: dict[str, int] = {}
    for case in cases:
        statuses[case["status"]] = statuses.get(case["status"], 0) + 1
    evaluated = sum(1 for case in cases if case["status"] == "ok")
    passed = sum(
        1
        for case in cases
        if case["status"] == "ok"
        and isinstance(case.get("quality"), dict)
        and case["quality"].get("passed") is True
    )
    total = len(cases)
    return {
        "manifest": manifest or {"model": "test-model"},
        "cases": cases,
        "summary": {
            "total": total,
            "evaluated": evaluated,
            "coverage": evaluated / total if total else 0.0,
            "passed": passed,
            "quality": passed / evaluated if evaluated else 0.0,
            "statuses": statuses,
        },
    }


# --- McNemar ---------------------------------------------------------------


def test_mcnemar_no_discordant_pairs_is_not_significant():
    result = mcnemar_exact([True, False, True], [True, False, True])
    assert result == {"n01": 0, "n10": 0, "p_value": 1.0}


def test_mcnemar_known_ten_to_zero():
    baseline = [False] * 10 + [True] * 3
    candidate = [True] * 10 + [True] * 3

    result = mcnemar_exact(baseline, candidate)

    assert result["n01"] == 10
    assert result["n10"] == 0
    assert result["p_value"] == pytest.approx(2 / 1024)


def test_mcnemar_known_eight_to_two():
    baseline = [False] * 8 + [True] * 2
    candidate = [True] * 8 + [False] * 2

    result = mcnemar_exact(baseline, candidate)

    assert result["n01"] == 8
    assert result["n10"] == 2
    # 2 * (C(10,0) + C(10,1) + C(10,2)) / 2**10 = 112 / 1024
    assert result["p_value"] == pytest.approx(112 / 1024)


def test_mcnemar_symmetric_counts_cap_p_at_one():
    baseline = [False] * 5 + [True] * 5 + [True]
    candidate = [True] * 5 + [False] * 5 + [True]

    result = mcnemar_exact(baseline, candidate)

    assert result["n01"] == 5
    assert result["n10"] == 5
    assert result["p_value"] == 1.0


def test_mcnemar_rejects_unpaired_inputs():
    with pytest.raises(ValueError):
        mcnemar_exact([True], [True, False])


# --- paired bootstrap ------------------------------------------------------


def test_bootstrap_empty_sample_has_no_delta():
    result = paired_bootstrap_ci([], [])
    assert result == {"mean_delta": None, "ci_low": None, "ci_high": None}


def test_bootstrap_single_pair_is_degenerate_but_exact():
    result = paired_bootstrap_ci([0.0], [0.7])
    assert result["mean_delta"] == pytest.approx(0.7)
    assert result["ci_low"] == pytest.approx(0.7)
    assert result["ci_high"] == pytest.approx(0.7)


def test_bootstrap_constant_difference_has_zero_width_ci():
    result = paired_bootstrap_ci([0.0, 0.0, 0.0], [0.5, 0.5, 0.5])
    assert result["mean_delta"] == pytest.approx(0.5)
    assert result["ci_low"] == pytest.approx(0.5)
    assert result["ci_high"] == pytest.approx(0.5)


def test_bootstrap_is_deterministic_for_seed_and_brackets_mean():
    baseline = [0.0, 1.0, 0.0, 1.0, 1.0, 0.0, 1.0, 0.0]
    candidate = [1.0, 1.0, 0.0, 0.0, 1.0, 1.0, 1.0, 0.0]

    first = paired_bootstrap_ci(baseline, candidate, n_boot=500, seed=7)
    second = paired_bootstrap_ci(baseline, candidate, n_boot=500, seed=7)

    assert first == second
    assert first["ci_low"] < first["ci_high"]
    assert first["ci_low"] <= first["mean_delta"] <= first["ci_high"]


def test_bootstrap_rejects_bad_configuration():
    with pytest.raises(ValueError):
        paired_bootstrap_ci([], [], n_boot=0)
    with pytest.raises(ValueError):
        paired_bootstrap_ci([1.0], [1.0, 2.0])


# --- compare_reports -------------------------------------------------------


def test_compare_pairs_by_id_and_seed_and_skips_non_ok():
    baseline = make_report(
        [
            make_case("a", 1, passed=True),
            make_case("a", 2, passed=True),
            make_case("b", 1, passed=False),
            make_case("b", 2, passed=True),
            make_case("c", 1, status="error"),
            make_case("d", 1, passed=False),
            make_case("e", 1, passed=True),
        ]
    )
    candidate = make_report(
        [
            make_case("a", 1, passed=True),  # tie
            make_case("a", 2, passed=False),  # loss
            make_case("b", 1, passed=True),  # win
            make_case("b", 2, status="timeout"),  # excluded by status
            make_case("c", 1, passed=True),  # excluded by baseline status
            make_case("e", 2, passed=True),  # same id, other seed -> no pair
        ]
    )

    result = compare_reports(baseline, candidate)

    assert result["comparable"] is True
    assert result["reason"] is None
    assert result["pairs"] == 3
    assert result["wins"] == 1
    assert result["losses"] == 1
    assert result["ties"] == 1
    assert result["mcnemar_p"] == pytest.approx(1.0)
    assert result["mean_delta"] == pytest.approx(0.0)
    assert result["ci_low"] <= 0.0 <= result["ci_high"]


def test_compare_rejects_different_measurement_instruments():
    cases = [make_case("a", 42, passed=True)]
    baseline = make_report(cases, dataset_sha256="aaa")
    candidate = make_report(cases, dataset_sha256="bbb")

    result = compare_reports(baseline, candidate)

    assert result["comparable"] is False
    assert "dataset_sha256" in result["reason"]
    assert result["pairs"] == 0

    candidate = make_report(cases, model="other-model")
    result = compare_reports(make_report(cases), candidate)
    assert result["comparable"] is False
    assert "model" in result["reason"]


def test_compare_without_common_pairs_is_not_comparable():
    baseline = make_report([make_case("a", 1, passed=True)])
    candidate = make_report([make_case("b", 1, passed=False)])

    result = compare_reports(baseline, candidate)

    assert result["comparable"] is False
    assert result["reason"]
    assert result["pairs"] == 0
    assert result["wins"] == result["losses"] == result["ties"] == 0
    assert result["mcnemar_p"] is None
    assert result["mean_delta"] is None
    assert result["ci_low"] is None
    assert result["ci_high"] is None


def test_compare_common_ids_without_ok_status_are_not_comparable():
    baseline = make_report([make_case("a", 1, status="error")])
    candidate = make_report([make_case("a", 1, passed=True)])

    result = compare_reports(baseline, candidate)

    assert result["comparable"] is False
    assert "status=ok" in result["reason"]
    assert result["pairs"] == 0


def test_compare_ok_case_without_quality_is_skipped():
    baseline = make_report([make_case("a", 1, passed=None)])
    candidate = make_report([make_case("a", 1, passed=True)])

    result = compare_reports(baseline, candidate)

    assert result["comparable"] is False
    assert result["pairs"] == 0


def test_compare_single_pair_is_not_comparable():
    baseline = make_report([make_case("a", 1, passed=True)])
    candidate = make_report([make_case("a", 1, passed=False)])

    result = compare_reports(baseline, candidate)

    assert result["pairs"] == 1
    assert result["comparable"] is False
    assert "одна" in result["reason"]
    assert result["mean_delta"] == pytest.approx(-1.0)
    assert result["ci_low"] == pytest.approx(-1.0)
    assert result["ci_high"] == pytest.approx(-1.0)


def test_compare_full_improvement():
    baseline = make_report(
        [make_case("a", 1, passed=False), make_case("a", 2, passed=False)]
    )
    candidate = make_report(
        [make_case("a", 1, passed=True), make_case("a", 2, passed=True)]
    )

    result = compare_reports(baseline, candidate)

    assert result["comparable"] is True
    assert result["wins"] == 2
    assert result["losses"] == 0
    assert result["ties"] == 0
    assert result["mean_delta"] == pytest.approx(1.0)
    assert result["mcnemar_p"] == pytest.approx(0.5)
    assert result["ci_low"] == pytest.approx(1.0)
    assert result["ci_high"] == pytest.approx(1.0)


def test_compare_empty_or_malformed_reports():
    result = compare_reports({}, {})
    assert result["comparable"] is False
    assert result["pairs"] == 0


# --- render_markdown -------------------------------------------------------


def test_render_markdown_contains_manifest_summary_and_cases():
    report = make_report(
        [
            make_case(
                "chat|pipe",
                42,
                passed=True,
                latency_ms=123,
                retries=1,
                text="первая строка\nвторая | строка " + "x" * 100,
            ),
            make_case(
                "broken",
                43,
                status="error",
                passed=False,
                latency_ms=0,
                retries=2,
                text="",
                error="timeout\nboom",
            ),
        ],
        **{
            "created_at": "2026-12-01T00:00:00",
            "git_sha": "abc123",
            "model": "sanya-huihui:latest",
            "base_url": "http://127.0.0.1:11434",
            "seeds": [42, 43],
            "think": False,
        },
    )

    text = render_markdown(report)

    for fragment in (
        "# Eval report",
        "## Манифест",
        "sanya-huihui:latest",
        "http://127.0.0.1:11434",
        "42, 43",
        "## Summary",
        "| total | 2 |",
        "| evaluated | 1 |",
        "| coverage | 50.0% |",
        "| passed | 1 |",
        "| quality | 100.0% |",
        "## Статусы",
        "| ok | 1 |",
        "| error | 1 |",
        "## Кейсы",
        "chat\\|pipe",
        "| 123 | 1 |",
        "ошибка: timeout boom",
        "…",
    ):
        assert fragment in text

    assert "timeout\nboom" not in text
    assert "первая строка\nвторая" not in text


def test_render_markdown_shows_stable_quality_and_flaky_failures():
    report = make_report([make_case("a", 42, passed=False)])
    report["summary"].update(
        {"stable_quality": 1.0, "flaky_failed": 1, "flaky_total": 1}
    )

    text = render_markdown(report)

    assert "| stable_quality | 100.0% |" in text
    assert "| flaky | 1 / 1 упало |" in text


def test_render_markdown_handles_empty_report():
    text = render_markdown({})

    assert "# Eval report" in text
    assert "## Манифест" in text
    assert "## Summary" in text
    assert "## Кейсы" in text
    assert "_Кейсов нет._" in text


# --- compare_markdown ------------------------------------------------------


def test_compare_markdown_non_comparable_is_honest():
    text = compare_markdown(
        {
            "comparable": False,
            "reason": "в отчётах нет общих пар (id, seed)",
            "pairs": 0,
            "wins": 0,
            "losses": 0,
            "ties": 0,
            "mcnemar_p": None,
            "mean_delta": None,
            "ci_low": None,
            "ci_high": None,
        }
    )

    assert "# Paired comparison" in text
    assert "Сравнение несостоятельно" in text
    assert "нет общих пар" in text
    assert "нельзя утверждать" in text
    assert "Статистически значимой разницы не обнаружено" not in text


def test_compare_markdown_no_difference_with_wide_ci():
    text = compare_markdown(
        {
            "comparable": True,
            "reason": None,
            "pairs": 10,
            "wins": 2,
            "losses": 2,
            "ties": 6,
            "mcnemar_p": 0.5,
            "mean_delta": 0.0,
            "ci_low": -0.3,
            "ci_high": 0.4,
        }
    )

    assert "Статистически значимой разницы не обнаружено" in text
    assert "включает 0" in text
    assert "не доказывает" in text
    assert "Интервал широкий" in text
    assert "70.0 п.п." in text


def test_compare_markdown_significant_improvement():
    text = compare_markdown(
        {
            "comparable": True,
            "reason": None,
            "pairs": 10,
            "wins": 7,
            "losses": 1,
            "ties": 2,
            "mcnemar_p": 0.03125,
            "mean_delta": 0.4,
            "ci_low": 0.15,
            "ci_high": 0.65,
        }
    )

    assert "статистически значима" in text
    assert "candidate лучше baseline" in text
    assert "+40.0 п.п." in text
    assert "Интервал широкий" not in text


def test_compare_markdown_significant_regression():
    text = compare_markdown(
        {
            "comparable": True,
            "reason": None,
            "pairs": 10,
            "wins": 1,
            "losses": 7,
            "ties": 2,
            "mcnemar_p": 0.03125,
            "mean_delta": -0.4,
            "ci_low": -0.65,
            "ci_high": -0.15,
        }
    )

    assert "candidate хуже baseline" in text
    assert "-40.0 п.п." in text


def test_compare_markdown_conflicting_signals_are_ambiguous():
    text = compare_markdown(
        {
            "comparable": True,
            "reason": None,
            "pairs": 12,
            "wins": 6,
            "losses": 2,
            "ties": 4,
            "mcnemar_p": 0.02,
            "mean_delta": 0.2,
            "ci_low": -0.1,
            "ci_high": 0.5,
        }
    )

    assert "Результат неоднозначен" in text
    assert "Нужен прогон побольше" in text


def test_compare_markdown_all_ties_explains_mcnemar():
    text = compare_markdown(
        {
            "comparable": True,
            "reason": None,
            "pairs": 5,
            "wins": 0,
            "losses": 0,
            "ties": 5,
            "mcnemar_p": 1.0,
            "mean_delta": 0.0,
            "ci_low": 0.0,
            "ci_high": 0.0,
        }
    )

    assert "Все пары совпали" in text
    assert "не различает прогоны" in text
