import json
import tempfile
from pathlib import Path

from scripts.eval.cli import main
from scripts.eval.coverage import build_coverage, coverage_gaps
from scripts.eval.dataset import Case


def _case(case_id, mode, chat_type, *, flaky=False, setup=None):
    return Case(
        id=case_id,
        mode=mode,
        chat_type=chat_type,
        messages=("привет",),
        flaky=flaky,
        setup=setup or {},
    )


def _coverage_cases():
    return [
        _case(
            "chat_private_safe",
            "chat",
            "private",
            flaky=True,
            setup={"safe_mode": False, "reply_mode": "normal"},
        ),
        _case("chat_private_tone", "chat", "private", setup={"tone": 2}),
        _case(
            "chat_supergroup_notes",
            "chat",
            "supergroup",
            setup={"author_notes": "не материться"},
        ),
        _case(
            "detail_private_gpu",
            "detail",
            "private",
            setup={"force_gpu_query": "RTX 3070"},
        ),
        _case(
            "detail_supergroup_lore",
            "detail",
            "supergroup",
            setup={"chat_lore": "чат про железо"},
        ),
        _case(
            "code_private_author",
            "code",
            "private",
            setup={"author_username": "kent"},
        ),
        _case(
            "prompt_supergroup_name",
            "prompt",
            "supergroup",
            setup={"author_first_name": "Кент"},
        ),
    ]


def _section(markdown, heading):
    start = markdown.index(heading)
    rest = markdown[start + len(heading):]
    end = rest.find("\n## ")
    return rest if end == -1 else rest[:end]


def _row(markdown, label, section):
    prefix = f"| {label} |"
    for line in _section(markdown, section).splitlines():
        if line.startswith(prefix):
            return [cell.strip() for cell in line.strip("|").split("|")]
    raise AssertionError(f"row {label!r} not found in {section!r}:\n{markdown}")


def test_build_coverage_tables():
    cases = _coverage_cases()
    markdown = build_coverage(cases)

    assert "Всего кейсов: 7; flaky: 1." in markdown

    modes = "## По mode"
    assert _row(markdown, "chat", modes)[1:] == ["3", "42.9%"]
    assert _row(markdown, "detail", modes)[1:] == ["2", "28.6%"]
    assert _row(markdown, "code", modes)[1:] == ["1", "14.3%"]
    assert _row(markdown, "prompt", modes)[1:] == ["1", "14.3%"]

    chat_types = "## По chat_type"
    assert _row(markdown, "private", chat_types)[1:] == ["4", "57.1%"]
    assert _row(markdown, "supergroup", chat_types)[1:] == ["3", "42.9%"]

    matrix = "## mode × chat_type"
    assert "| mode | private | supergroup | итого |" in _section(markdown, matrix)
    assert _row(markdown, "chat", matrix) == ["chat", "2", "1", "3"]
    assert _row(markdown, "detail", matrix) == ["detail", "1", "1", "2"]
    assert _row(markdown, "code", matrix) == ["code", "1", "0", "1"]
    assert _row(markdown, "prompt", matrix) == ["prompt", "0", "1", "1"]


def test_build_coverage_setup_counts_and_gaps():
    markdown = build_coverage(_coverage_cases())

    expected = {
        "safe_mode": 1,
        "force_gpu_query": 1,
        "reply_mode": 1,
        "tone": 1,
        "lore_level": 0,
        "author_notes": 1,
        "chat_lore": 1,
        "author_username": 1,
        "author_first_name": 1,
    }
    for key, count in expected.items():
        assert _row(markdown, key, "## setup")[1] == str(count), key

    assert "- нет кейсов: code × supergroup" in markdown
    assert "- нет кейсов: prompt × private" in markdown
    assert "- setup.lore_level: 0 кейсов" in markdown


def test_build_coverage_is_order_independent():
    cases = _coverage_cases()
    assert build_coverage(cases) == build_coverage(list(reversed(cases)))


def test_cli_writes_coverage_markdown():
    with tempfile.TemporaryDirectory() as root:
        root_path = Path(root)
        cases_path = root_path / "cases.jsonl"
        out_path = root_path / "coverage.md"
        payloads = [
            {"id": "a", "mode": "chat", "chat_type": "private", "messages": ["1"]},
            {"id": "b", "mode": "detail", "chat_type": "supergroup", "messages": ["2"]},
        ]
        cases_path.write_text(
            "\n".join(json.dumps(item) for item in payloads) + "\n",
            encoding="utf-8",
        )

        code = main(["coverage", "--cases", str(cases_path), "--out", str(out_path)])

        assert code == 0
        markdown = out_path.read_text(encoding="utf-8")
        assert "# Покрытие eval-датасета" in markdown
        assert "Всего кейсов: 2; flaky: 0." in markdown
        assert "- нет кейсов: code × private" in markdown


def test_cli_missing_dataset_returns_nonzero():
    with tempfile.TemporaryDirectory() as root:
        missing = Path(root) / "nope.jsonl"
        assert main(["coverage", "--cases", str(missing), "--print"]) != 0


MODE_ORDER = ("chat", "detail", "code", "prompt")
CHAT_TYPE_ORDER = ("private", "supergroup")


def _complete_matrix_cases():
    return [
        _case(f"{mode}_{chat_type}", mode, chat_type)
        for mode in MODE_ORDER
        for chat_type in CHAT_TYPE_ORDER
    ]


def _incomplete_matrix_cases():
    missing = {("detail", "supergroup"), ("prompt", "supergroup")}
    return [
        case
        for case in _complete_matrix_cases()
        if (case.mode, case.chat_type) not in missing
    ]


def _write_cases(path, cases):
    path.write_text(
        "\n".join(
            json.dumps(
                {
                    "id": case.id,
                    "mode": case.mode,
                    "chat_type": case.chat_type,
                    "messages": list(case.messages),
                }
            )
            for case in cases
        )
        + "\n",
        encoding="utf-8",
    )


def test_coverage_gaps_complete_matrix_is_empty():
    cases = _complete_matrix_cases()

    assert coverage_gaps(cases) == []
    # Unused setup keys are optional: informational for the report, not a gate.
    assert coverage_gaps(cases, include_setup=True)


def test_coverage_gaps_reports_missing_combinations_in_fixed_order():
    assert coverage_gaps(_incomplete_matrix_cases()) == [
        "- нет кейсов: detail × supergroup",
        "- нет кейсов: prompt × supergroup",
    ]


def test_cli_fail_on_gaps_gates_incomplete_matrix(capsys):
    with tempfile.TemporaryDirectory() as root:
        root_path = Path(root)
        incomplete = root_path / "incomplete.jsonl"
        complete = root_path / "complete.jsonl"
        _write_cases(incomplete, _incomplete_matrix_cases())
        _write_cases(complete, _complete_matrix_cases())

        code = main(["coverage", "--cases", str(incomplete), "--fail-on-gaps"])
        captured = capsys.readouterr()

        assert code == 3
        assert "- нет кейсов: detail × supergroup" in captured.err
        assert "- нет кейсов: prompt × supergroup" in captured.err

        assert main(["coverage", "--cases", str(complete), "--fail-on-gaps"]) == 0
        assert main(["coverage", "--cases", str(incomplete)]) == 0
