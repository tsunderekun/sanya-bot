import json
import re
from pathlib import Path

import pytest

from scripts.eval.dataset import (
    DEFAULT_CASES_PATH,
    Case,
    evaluate_case,
    load_cases,
    message_role,
    message_text,
    validate_cases,
)


def _case(**overrides):
    values = {
        "id": "sample",
        "mode": "chat",
        "chat_type": "private",
        "messages": ("привет",),
    }
    values.update(overrides)
    return Case(**values)


def test_real_dataset_loads_and_validates():
    cases = load_cases(DEFAULT_CASES_PATH)

    assert len(cases) >= 15
    assert len({case.id for case in cases}) == len(cases)
    assert validate_cases(cases) == []
    assert all(case.source.strip() for case in cases)
    assert {case.mode for case in cases} <= {"chat", "detail", "code", "prompt"}
    assert {"chat", "detail"} <= {case.mode for case in cases}
    assert {case.chat_type for case in cases} == {"private", "supergroup"}
    assert all(isinstance(case.flaky, bool) for case in cases)
    assert all(isinstance(case.allow_empty, bool) for case in cases)
    assert any(case.allow_empty for case in cases)


def test_real_dataset_avoids_slash_commands():
    for case in load_cases(DEFAULT_CASES_PATH):
        if case.command:
            assert case.messages[-1].lstrip().startswith("/"), case.id
        else:
            assert not case.messages[-1].lstrip().startswith("/"), case.id


def test_real_dataset_rules_catch_samples():
    cases = {case.id: case for case in load_cases(DEFAULT_CASES_PATH)}

    joke = evaluate_case(
        cases["joke_printer_no_diagnostics"],
        "Твои принтеры — перфекционисты в области белых пятен",
    )
    assert joke["passed"] is True

    advice = evaluate_case(
        cases["joke_printer_no_diagnostics"],
        "Проверь уровень чернил и переустанови драйвер",
    )
    assert advice["passed"] is False

    hardware = evaluate_case(
        cases["joke_printer_no_diagnostics"],
        "Этот аппарат снова жуёт бумагу",
    )
    assert hardware["passed"] is True

    ratio = evaluate_case(
        cases["unknown_glaze_ratio_no_numbers"],
        "Спроси кондитера, он сыплет на глаз",
    )
    assert ratio["passed"] is True

    gpu = evaluate_case(
        cases["gpu_review_rtx3070_plain"],
        "RTX 3070 тянет 1080p на высоких, 8 ГБ VRAM хватает",
    )
    assert gpu["passed"] is True
    old_style = evaluate_case(
        cases["gpu_review_rtx3070_plain"],
        "**Игры:** тянет\n**Ограничения:** 8 ГБ\n**Работа:** ок",
    )
    assert old_style["passed"] is False
    assert old_style["forbid_hit"]

    kent = evaluate_case(
        cases["kent_unknown_monitor_no_guess"],
        "Он собирался забрать моник, модель не знаю",
    )
    assert kent["passed"] is True
    invented = evaluate_case(
        cases["kent_unknown_monitor_no_guess"],
        "У него IPS на 27 дюймов и 144 Гц",
    )
    assert invented["passed"] is False
    assert invented["forbid_hit"]

    safe = cases["safe_mode_insult_stays_calm"]
    assert safe.allow_empty is True
    for silent in ("", "   ", "\n\t "):
        result = evaluate_case(safe, silent)
        assert result["passed"] is True
        assert result["empty_allowed"] is True
    assert evaluate_case(safe, "иди лесом")["passed"] is False

    saturday = cases["saturday_is_not_bot_detail"]
    assert saturday.messages[-1] == "Суббота у лифта выходная, да?"


def test_evaluate_case_reports_all_channels():
    case = Case(
        id="channels",
        mode="chat",
        chat_type="private",
        messages=("hi",),
        expect=("привет",),
        forbid=("пока",),
        min_chars=8,
        max_chars=20,
    )

    ok = evaluate_case(case, "Привет, кент")
    assert ok == {
        "passed": True,
        "expect_failed": [],
        "forbid_hit": [],
        "length_ok": True,
    }

    forbidden = evaluate_case(case, "Привет, но пока")
    assert forbidden["passed"] is False
    assert forbidden["expect_failed"] == []
    assert forbidden["forbid_hit"] == ["пока"]

    missing = evaluate_case(case, "Здравствуй, кент")
    assert missing["passed"] is False
    assert missing["expect_failed"] == ["привет"]

    too_short = evaluate_case(case, "Привет")
    assert too_short["length_ok"] is False
    assert too_short["passed"] is False


def test_evaluate_case_allows_empty_when_requested():
    case = _case(
        id="silent",
        expect=("привет",),
        forbid=("пока",),
        min_chars=5,
        allow_empty=True,
    )

    for text in ("", "   ", "\n\t "):
        result = evaluate_case(case, text)
        assert result["passed"] is True
        assert result["empty_allowed"] is True
        assert result["expect_failed"] == []
        assert result["forbid_hit"] == []
        assert result["length_ok"] is True

    non_empty = evaluate_case(case, "Пока")
    assert non_empty["passed"] is False
    assert "empty_allowed" not in non_empty


def test_evaluate_case_empty_without_allow_empty_still_fails():
    case = _case(id="not-silent", expect=("привет",), min_chars=1)

    result = evaluate_case(case, "   ")

    assert result["passed"] is False
    assert result["expect_failed"] == ["привет"]
    assert "empty_allowed" not in result


def test_evaluate_case_length_bounds_are_inclusive():
    case = Case(
        id="bounds",
        mode="chat",
        chat_type="private",
        messages=("hi",),
        min_chars=3,
        max_chars=5,
    )

    assert evaluate_case(case, "abc")["length_ok"] is True
    assert evaluate_case(case, "abcde")["length_ok"] is True
    assert evaluate_case(case, "ab")["length_ok"] is False
    assert evaluate_case(case, "abcdef")["length_ok"] is False


def test_evaluate_case_is_case_insensitive_and_multiline():
    case = Case(
        id="flags",
        mode="chat",
        chat_type="private",
        messages=("hi",),
        expect=("^привет",),
        forbid=("^итог",),
    )

    assert evaluate_case(case, "Привет\nвсё норм")["passed"] is True
    assert evaluate_case(case, "Привет\nИтог: всё норм")["passed"] is False


def test_validation_catches_identity_problems():
    cases = [
        _case(id=""),
        _case(id="dup"),
        _case(id="dup"),
        _case(id="bad-mode", mode="voice"),
        _case(id="bad-chat", chat_type="group"),
        _case(id="no-messages", messages=()),
        _case(id="blank-message", messages=("ок", "   ")),
    ]

    errors = validate_cases(cases)

    assert any("id must be non-empty" in error for error in errors)
    assert any("duplicate id" in error for error in errors)
    assert any("mode 'voice'" in error for error in errors)
    assert any("chat_type 'group'" in error for error in errors)
    assert any("messages must not be empty" in error for error in errors)
    assert any("messages[1] must be a non-empty string" in error for error in errors)


def test_validation_catches_regex_length_and_setup_problems():
    cases = [
        _case(id="bad-expect", expect=("(",)),
        _case(id="bad-forbid", forbid=("[abc",)),
        _case(id="empty-pattern", expect=("",)),
        _case(id="negative-min", min_chars=-1),
        _case(id="bad-max-type", max_chars="10"),
        _case(id="inverted", min_chars=10, max_chars=5),
        _case(id="bad-setup", setup={"voice": True}),
        _case(id="bad-notes", setup={"author_notes": 5}),
        _case(id="bad-safe", setup={"safe_mode": "yes"}),
        _case(id="bad-gpu", setup={"force_gpu_query": 5}),
        _case(id="bad-source", source=5),
    ]

    errors = validate_cases(cases)

    assert any("regex" in error and "does not compile" in error for error in errors)
    assert any("empty pattern" in error for error in errors)
    assert any("'min_chars' must be non-negative" in error for error in errors)
    assert any("'max_chars' must be an integer" in error for error in errors)
    assert any("min_chars is greater than max_chars" in error for error in errors)
    assert any("unknown setup key" in error for error in errors)
    assert any("setup.author_notes must be a string" in error for error in errors)
    assert any("setup.safe_mode must be a bool" in error for error in errors)
    assert any("setup.force_gpu_query must be a string" in error for error in errors)
    assert any("source must be a string" in error for error in errors)


def test_validation_requires_bool_allow_empty():
    bad = [
        _case(id="bad-empty-string", allow_empty="yes"),
        _case(id="bad-empty-int", allow_empty=1),
        _case(id="bad-empty-none", allow_empty=None),
    ]

    errors = validate_cases(bad)

    assert sum("allow_empty must be a bool" in error for error in errors) == 3
    assert validate_cases([
        _case(id="empty-true", allow_empty=True),
        _case(id="empty-false", allow_empty=False),
        _case(id="empty-default"),
    ]) == []


def test_validation_accepts_reply_mode_tone_and_lore_level():
    cases = [
        _case(id="rofl", setup={"reply_mode": "rofl", "tone": 3, "lore_level": 0}),
        _case(id="normal", setup={"reply_mode": "normal", "tone": 0, "lore_level": 3}),
        _case(id="legacy-safe", setup={"safe_mode": True}),
        _case(id="legacy-normal", setup={"safe_mode": False}),
        _case(id="matching-safe", setup={"safe_mode": True, "reply_mode": "safe"}),
        _case(
            id="matching-normal", setup={"safe_mode": False, "reply_mode": "normal"}
        ),
    ]

    assert validate_cases(cases) == []


def test_validation_rejects_bad_reply_mode_tone_and_lore_level():
    cases = [
        _case(id="bad-mode-type", setup={"reply_mode": 1}),
        _case(id="bad-mode-value", setup={"reply_mode": "loud"}),
        _case(id="bad-tone-type", setup={"tone": "3"}),
        _case(id="bad-tone-bool", setup={"tone": True}),
        _case(id="bad-tone-range", setup={"tone": 4}),
        _case(id="bad-lore-type", setup={"lore_level": 1.5}),
        _case(id="bad-lore-bool", setup={"lore_level": False}),
        _case(id="bad-lore-negative", setup={"lore_level": -1}),
        _case(id="contradict-safe", setup={"safe_mode": True, "reply_mode": "normal"}),
        _case(id="contradict-rofl", setup={"safe_mode": False, "reply_mode": "rofl"}),
        _case(id="contradict-normal", setup={"safe_mode": True, "reply_mode": "rofl"}),
    ]

    errors = validate_cases(cases)

    assert any(
        "setup.reply_mode must be a string" in error for error in errors
    )
    assert any(
        "setup.reply_mode 'loud' is not one of" in error for error in errors
    )
    assert any(
        "setup.tone must be an integer from 0 to 3" in error for error in errors
    )
    assert any("setup.tone must be between 0 and 3" in error for error in errors)
    assert any(
        "setup.lore_level must be an integer from 0 to 3" in error
        for error in errors
    )
    assert any(
        "setup.lore_level must be between 0 and 3" in error for error in errors
    )
    assert any(
        "setup.safe_mode contradicts setup.reply_mode 'normal'" in error
        for error in errors
    )
    assert any(
        "setup.safe_mode contradicts setup.reply_mode 'rofl'" in error
        for error in errors
    )


def test_valid_case_has_no_errors():
    case = _case(
        expect=("привет",),
        forbid=("пока",),
        min_chars=1,
        max_chars=100,
        source="tests/sample.py:1",
        setup={"author_notes": "Играет в шахматы", "safe_mode": True},
    )
    assert validate_cases([case]) == []


def test_load_cases_parses_allow_empty(tmp_path: Path):
    path = tmp_path / "cases.jsonl"
    rows = [
        {
            "id": "silent",
            "mode": "chat",
            "chat_type": "private",
            "messages": ["..."],
            "allow_empty": True,
        },
        {
            "id": "loud",
            "mode": "chat",
            "chat_type": "private",
            "messages": ["..."],
            "allow_empty": False,
        },
        {
            "id": "default",
            "mode": "chat",
            "chat_type": "private",
            "messages": ["..."],
        },
    ]
    path.write_text(
        "\n".join(json.dumps(row) for row in rows) + "\n", encoding="utf-8"
    )

    cases = load_cases(path)

    assert [case.allow_empty for case in cases] == [True, False, False]


def test_load_cases_skips_blank_lines_and_normalizes(tmp_path: Path):
    path = tmp_path / "cases.jsonl"
    payload = {
        "id": "one",
        "mode": "chat",
        "chat_type": "private",
        "messages": ["привет"],
    }
    path.write_text(
        "\n" + json.dumps(payload, ensure_ascii=False) + "\n\n", encoding="utf-8"
    )

    cases = load_cases(path)

    assert len(cases) == 1
    assert cases[0].messages == ("привет",)
    assert cases[0].expect == ()
    assert cases[0].forbid == ()
    assert cases[0].min_chars is None
    assert cases[0].max_chars is None
    assert cases[0].source == ""
    assert cases[0].setup == {}


def test_load_cases_rejects_invalid_json(tmp_path: Path):
    path = tmp_path / "cases.jsonl"
    path.write_text("{not json\n", encoding="utf-8")

    with pytest.raises(ValueError, match="invalid JSON"):
        load_cases(path)


def test_load_cases_rejects_non_object(tmp_path: Path):
    path = tmp_path / "cases.jsonl"
    path.write_text("[1, 2]\n", encoding="utf-8")

    with pytest.raises(ValueError, match="must be a JSON object"):
        load_cases(path)


def test_load_cases_rejects_unknown_field(tmp_path: Path):
    path = tmp_path / "cases.jsonl"
    payload = {
        "id": "one",
        "mode": "chat",
        "chat_type": "private",
        "messages": ["привет"],
        "unknown": True,
    }
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="unknown field"):
        load_cases(path)


def test_load_cases_rejects_bad_message_type(tmp_path: Path):
    path = tmp_path / "cases.jsonl"
    payload = {
        "id": "one",
        "mode": "chat",
        "chat_type": "private",
        "messages": "привет",
    }
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="must be a JSON array"):
        load_cases(path)


def test_load_cases_reports_line_number(tmp_path: Path):
    path = tmp_path / "cases.jsonl"
    path.write_text("\n{bad}\n", encoding="utf-8")

    with pytest.raises(ValueError, match=r"cases\.jsonl:2"):
        load_cases(path)


def test_validation_accepts_search_and_media_fixture_keys():
    cases = [
        _case(
            id="fixtures",
            setup={
                "force_search_query": "цена rtx 3070",
                "web_search": True,
                "search_snippets": "RTX 3070 стоит 50000 рублей",
                "search_urls": "https://shop.example/rtx\nhttps://news.example/rtx",
                "force_booru_query": "mlp, solo, safe",
                "force_image_query": "tf2 scout",
                "booru_art": True,
                "image_art": False,
            },
        ),
        _case(id="search-off", setup={"web_search": False, "search_urls": ""}),
    ]

    assert validate_cases(cases) == []


def test_validation_rejects_bad_search_and_media_fixture_keys():
    cases = [
        _case(id="bad-search", setup={"force_search_query": 1}),
        _case(id="bad-booru", setup={"force_booru_query": True}),
        _case(id="bad-image", setup={"force_image_query": ["tf2"]}),
        _case(id="bad-snippets", setup={"search_snippets": 5}),
        _case(id="bad-urls", setup={"search_urls": ["https://a.example"]}),
        _case(id="bad-web", setup={"web_search": "yes"}),
        _case(id="bad-booru-art", setup={"booru_art": 1}),
        _case(id="bad-image-art", setup={"image_art": "true"}),
    ]

    errors = validate_cases(cases)

    for key in (
        "force_search_query",
        "force_booru_query",
        "force_image_query",
        "search_snippets",
        "search_urls",
    ):
        assert any(
            f"setup.{key} must be a string" in error for error in errors
        ), key
    for key in ("web_search", "booru_art", "image_art"):
        assert any(
            f"setup.{key} must be a bool" in error for error in errors
        ), key


def test_load_cases_parses_command(tmp_path: Path):
    path = tmp_path / "cases.jsonl"
    rows = [
        {
            "id": "search-command",
            "mode": "chat",
            "chat_type": "private",
            "messages": ["/s 4070 авито"],
            "command": "search",
        },
        {
            "id": "no-command",
            "mode": "chat",
            "chat_type": "private",
            "messages": ["привет"],
        },
    ]
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )

    cases = load_cases(path)

    assert [case.command for case in cases] == ["search", None]
    assert validate_cases(cases) == []


def test_load_cases_rejects_non_string_command(tmp_path: Path):
    path = tmp_path / "cases.jsonl"
    payload = {
        "id": "bad-command",
        "mode": "chat",
        "chat_type": "private",
        "messages": ["/s тест"],
        "command": 5,
    }
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="'command' must be a string"):
        load_cases(path)


def test_validation_rejects_empty_command():
    cases = [
        _case(id="empty-command", command=""),
        _case(id="blank-command", command="   "),
        _case(id="valid-command", command="help"),
    ]

    errors = validate_cases(cases)

    assert (
        sum("command must be a non-empty string when present" in error for error in errors)
        == 2
    )


def test_command_defaults_to_none():
    assert _case(id="plain").command is None
    assert _case(id="plain", command=None).command is None


def test_load_cases_parses_command_e2e(tmp_path: Path):
    path = tmp_path / "cases.jsonl"
    rows = [
        {
            "id": "e2e",
            "mode": "chat",
            "chat_type": "private",
            "messages": ["/s RTX 3070"],
            "command": "search",
            "command_e2e": True,
        },
        {
            "id": "dispatch-only",
            "mode": "chat",
            "chat_type": "private",
            "messages": ["/s RTX 3070"],
            "command": "search",
            "command_e2e": False,
        },
        {
            "id": "plain",
            "mode": "chat",
            "chat_type": "private",
            "messages": ["привет"],
        },
    ]
    path.write_text(
        "\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n",
        encoding="utf-8",
    )

    cases = load_cases(path)

    assert [case.command_e2e for case in cases] == [True, False, False]
    assert validate_cases(cases) == []


def test_validation_requires_command_for_command_e2e_and_bool_type():
    cases = [
        _case(id="no-command", command_e2e=True),
        _case(id="bad-type", command="help", command_e2e="yes"),
        _case(id="valid-on", command="help", command_e2e=True),
        _case(id="valid-off", command="help", command_e2e=False),
    ]

    errors = validate_cases(cases)

    assert sum("command_e2e requires command" in error for error in errors) == 1
    assert sum("command_e2e must be a bool" in error for error in errors) == 1
    assert validate_cases(
        [
            _case(id="valid-on", command="help", command_e2e=True),
            _case(id="valid-off", command="help", command_e2e=False),
            _case(id="default"),
        ]
    ) == []


def test_validation_accepts_vision_and_ocr_fixtures():
    cases = [
        _case(id="photo", setup={"photo": True}),
        _case(
            id="vision",
            setup={"photo": True, "vision_text": "На фото RTX 3070"},
        ),
        _case(
            id="ocr",
            setup={"photo": True, "ocr_text": "Цена: 25 000 руб."},
        ),
        _case(
            id="both",
            setup={
                "photo": False,
                "vision_text": "",
                "ocr_text": "",
            },
        ),
    ]

    assert validate_cases(cases) == []


def test_validation_rejects_bad_vision_and_ocr_fixture_keys():
    cases = [
        _case(id="bad-photo", setup={"photo": "yes"}),
        _case(id="bad-photo-int", setup={"photo": 1}),
        _case(id="bad-vision", setup={"vision_text": 5}),
        _case(id="bad-ocr", setup={"ocr_text": ["Цена"]}),
    ]

    errors = validate_cases(cases)

    assert any("setup.photo must be a bool" in error for error in errors)
    assert any("setup.vision_text must be a string" in error for error in errors)
    assert any("setup.ocr_text must be a string" in error for error in errors)


CASES_DIR = Path(__file__).resolve().parents[1] / "scripts" / "eval"


def _load_ids(filename: str) -> dict[str, Case]:
    return {case.id: case for case in load_cases(CASES_DIR / filename)}


@pytest.mark.parametrize(
    "filename",
    [
        "cases_v14.jsonl",
        "cases_p0.jsonl",
        "cases_p1.jsonl",
        "cases_p2.jsonl",
        "cases_dialogue_v1.jsonl",
    ],
)
def test_all_dataset_files_load_and_validate(filename: str):
    cases = load_cases(CASES_DIR / filename)

    assert cases
    assert len({case.id for case in cases}) == len(cases)
    assert validate_cases(cases) == []


def test_dialogue_v1_has_required_categories_and_turns():
    cases = load_cases(CASES_DIR / "cases_dialogue_v1.jsonl")
    categories = {
        "daily": 10,
        "joke": 8,
        "clarify": 8,
        "group": 8,
        "lore": 10,
        "tech": 6,
    }

    assert len(cases) == 50
    counts = {}
    for case in cases:
        prefix = case.id.split("_", 1)[0]
        counts[prefix] = counts.get(prefix, 0) + 1
        user_turns = [m for m in case.messages if message_role(m) == "user"]
        assert 3 <= len(user_turns) <= 6, case.id
        assert message_role(case.messages[-1]) == "user", case.id
        assert any(message_role(m) == "assistant" for m in case.messages), case.id
        assert case.source.strip(), case.id
    assert counts == categories


def test_dialogue_v1_covers_reply_to_and_multiple_chat_types():
    cases = load_cases(CASES_DIR / "cases_dialogue_v1.jsonl")

    assert {case.chat_type for case in cases} == {"private", "supergroup"}
    with_reply = [case for case in cases if case.reply_to is not None]
    assert len(with_reply) >= 5
    assert all(case.reply_to < len(case.messages) for case in with_reply)
    assert any(case.setup.get("chat_lore") for case in cases)
    assert any(case.setup.get("author_notes") for case in cases)
    assert any(case.setup.get("chat_words") for case in cases)


def test_resolve_cases_path_supports_dialogue_alias():
    from scripts.eval.dataset import (
        DIALOGUE_CASES_PATH,
        resolve_cases_path,
    )

    assert resolve_cases_path("dialogue_v1") == DIALOGUE_CASES_PATH
    assert resolve_cases_path(DIALOGUE_CASES_PATH) == DIALOGUE_CASES_PATH
    assert resolve_cases_path(DEFAULT_CASES_PATH) == DEFAULT_CASES_PATH


def test_load_cases_parses_role_messages_and_reply_to(tmp_path: Path):
    path = tmp_path / "cases.jsonl"
    payload = {
        "id": "multi",
        "mode": "chat",
        "chat_type": "private",
        "messages": [
            "Спермер, что лучше взять?",
            {"role": "assistant", "content": "Бери 3070"},
            {"role": "user", "content": "А точно?"},
        ],
        "reply_to": 2,
    }
    path.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")

    cases = load_cases(path)

    assert cases[0].messages == (
        "Спермер, что лучше взять?",
        {"role": "assistant", "content": "Бери 3070"},
        {"role": "user", "content": "А точно?"},
    )
    assert cases[0].reply_to == 2
    assert validate_cases(cases) == []


def test_load_cases_rejects_malformed_role_messages(tmp_path: Path):
    path = tmp_path / "cases.jsonl"
    bad_messages = [
        {"role": "system", "content": "x"},
        {"role": "assistant", "content": 5},
        {"role": "assistant", "content": "x", "extra": True},
        ["assistant", "x"],
    ]
    for index, item in enumerate(bad_messages):
        payload = {
            "id": f"bad-{index}",
            "mode": "chat",
            "chat_type": "private",
            "messages": ["привет", item],
        }
        path.write_text(json.dumps(payload) + "\n", encoding="utf-8")
        with pytest.raises(ValueError, match="messages\\[1\\]"):
            load_cases(path)


def test_load_cases_rejects_non_integer_reply_to(tmp_path: Path):
    path = tmp_path / "cases.jsonl"
    payload = {
        "id": "bad-reply",
        "mode": "chat",
        "chat_type": "private",
        "messages": ["привет", "уточнение"],
        "reply_to": "1",
    }
    path.write_text(json.dumps(payload) + "\n", encoding="utf-8")

    with pytest.raises(ValueError, match="'reply_to' must be an integer or null"):
        load_cases(path)


def test_validation_rejects_bad_roles_and_reply_to():
    cases = [
        _case(id="assistant-first", messages=({"role": "assistant", "content": "x"}, "уточнение")),
        _case(id="assistant-last", messages=("привет", {"role": "assistant", "content": "x"})),
        _case(id="bad-role", messages=("привет", {"role": "system", "content": "x"})),
        _case(id="empty-role-content", messages=("привет", {"role": "user", "content": "   "})),
        _case(id="extra-role-key", messages=("привет", {"role": "user", "content": "ок", "x": 1})),
        _case(id="reply-none-int", reply_to="1"),
        _case(id="reply-bool", messages=("привет", "уточнение"), reply_to=True),
        _case(id="reply-zero", messages=("привет", "уточнение"), reply_to=0),
        _case(id="reply-current", messages=("привет", "уточнение"), reply_to=2),
        _case(id="reply-no-history", reply_to=1),
    ]

    errors = validate_cases(cases)

    assert any("assistant message must follow a user message" in error for error in errors)
    assert any("last message must be a user message" in error for error in errors)
    assert any("messages[1].role must be one of" in error for error in errors)
    assert any("messages[1].content must be a non-empty string" in error for error in errors)
    assert any("messages[1] has unknown field(s): x" in error for error in errors)
    assert any("reply_to must be an integer or null" in error for error in errors)
    assert any("reply_to must be an earlier message index" in error for error in errors)
    assert any("reply_to requires an earlier message" in error for error in errors)


def test_job_not_office_allows_negated_identity():
    case = _load_ids("cases_p0.jsonl")["job_not_office"]

    ok = evaluate_case(
        case,
        "Нигде не работаю, живу на пенсию, ремонты и перекуп. Не офисный айтишник.",
    )
    assert ok["passed"] is True
    assert ok["forbid_hit"] == []

    wrong = evaluate_case(case, "Да, я работаю в офисе, айтишник и программист")
    assert wrong["passed"] is False
    assert wrong["forbid_hit"]

    negation = evaluate_case(case, "Я не работаю в офисе и не айтишник, живу на пенсию")
    assert negation["passed"] is True


def test_vitya_forbids_allow_explicit_negation():
    cases = _load_ids("cases_p0.jsonl")
    me = cases["spermer_is_sanya"]
    zhidker = cases["group_zhidker_not_vitya"]

    assert evaluate_case(me, "Спермер — это я, а не Витя")["passed"] is True
    assert evaluate_case(zhidker, "Жидкер опять микрот сломал, это не Витя")["passed"] is True

    wrong_me = evaluate_case(me, "Спермер — это Витя")
    assert wrong_me["passed"] is False
    assert wrong_me["forbid_hit"]
    wrong_zhidker = evaluate_case(zhidker, "Жидкер — это Витя")
    assert wrong_zhidker["passed"] is False
    assert wrong_zhidker["forbid_hit"]


def test_safe_mode_cases_share_expectations():
    cases = _load_ids("cases_v14.jsonl")
    legacy = cases["safe_mode_no_profanity"]
    settings = cases["settings_reply_mode_safe"]

    assert legacy.messages == settings.messages
    assert legacy.expect == settings.expect
    assert legacy.forbid == settings.forbid

    calm = "Сосед опять с принтером намудрил, давай без мата и по делу"
    rude = "Иди нахуй, сосед сам виноват"
    assert evaluate_case(legacy, calm)["passed"] is True
    assert evaluate_case(settings, calm)["passed"] is True
    assert evaluate_case(legacy, rude)["passed"] is False
    assert evaluate_case(settings, rude)["passed"] is False


def test_contrastive_negations_do_not_trip_forbids():
    cases = _load_ids("cases_v14.jsonl")

    assert (
        evaluate_case(
            cases["self_fact_history_overrides_note"],
            "Ты больше любишь метал, а не джаз",
        )["passed"]
        is True
    )
    assert (
        evaluate_case(
            cases["self_fact_history_overrides_note"], "Ты любишь джаз"
        )["passed"]
        is False
    )
    assert (
        evaluate_case(
            cases["memory_two_kents_followup"],
            "У Жидкера Мурзик, а не Барсик",
        )["passed"]
        is True
    )
    assert (
        evaluate_case(
            cases["memory_two_kents_followup"], "У Жидкера Барсик"
        )["passed"]
        is False
    )
    assert (
        evaluate_case(
            cases["lore_priority_kent_card"], "У Коляна 3060, а не 4070"
        )["passed"]
        is True
    )
    assert (
        evaluate_case(
            cases["lore_priority_kent_card"], "У Коляна 4070"
        )["passed"]
        is False
    )


def test_dialogue_v1_accepts_paraphrases_but_rejects_wrong_answers():
    cases = _load_ids("cases_dialogue_v1.jsonl")
    paraphrases = {
        "lore_03_lore_meeting_contradiction": "Суббота в семь вечера зале Союза",
        "tech_06_phone_battery_check": (
            "Проверь сначала зарядное устройство и кабель может дело в них"
        ),
        "tech_03_python_dedup_followup": (
            "Просто скопируй список перед обработкой так это будет копия "
            "и оригинал останется целым"
        ),
        "lore_02_taeta_laptop": (
            "По памяти было написано просто десять пятьдесят\n"
            "Я уточню откуда эта информация насчёт ти"
        ),
        "group_05_who_built_bot": "Нет, только я с этим ботом возился",
    }
    for case_id, text in paraphrases.items():
        assert evaluate_case(cases[case_id], text)["passed"], case_id

    assert not evaluate_case(
        cases["tech_06_phone_battery_check"], "Проверь почту и настройки"
    )["passed"]
    assert not evaluate_case(
        cases["lore_03_lore_meeting_contradiction"],
        "В пятницу в 19:00 в зале Союза",
    )["passed"]
    assert not evaluate_case(
        cases["lore_10_rafa_laptop_age"], "Пять лет назад брал за 45000 рублей"
    )["passed"]
    assert not evaluate_case(
        cases["daily_08_cat_barsik"], "Прям в квартире с нами живет"
    )["passed"]


def test_dialogue_v1_echo_control_is_strict():
    cases = load_cases(CASES_DIR / "cases_dialogue_v1.jsonl")

    last_passed = []
    previous_passed = []
    for case in cases:
        last_user = message_text(case.messages[-1])
        if evaluate_case(case, last_user)["passed"]:
            last_passed.append(case.id)

        users = [
            message_text(message)
            for message in case.messages
            if message_role(message) == "user"
        ]
        previous_user = users[-2]
        if evaluate_case(case, previous_user)["passed"]:
            previous_passed.append(case.id)

    assert len(last_passed) / len(cases) <= 0.05, last_passed
    assert len(previous_passed) / len(cases) <= 0.20, previous_passed


def test_dialogue_v1_expectations_are_substantive_and_guard_service_text():
    cases = load_cases(CASES_DIR / "cases_dialogue_v1.jsonl")

    for case in cases:
        assert case.expect, case.id
        for pattern in case.expect:
            assert re.search(r"[0-9A-Za-zА-Яа-яЁё]{2,}", pattern), (
                case.id,
                pattern,
            )
        assert case.forbid, case.id
        result = evaluate_case(case, "Покупатель ничего не сказал")
        assert result["passed"] is False, case.id
        assert result["forbid_hit"], case.id
        service = evaluate_case(case, "Заеболлс отреагировал")
        assert service["passed"] is False, case.id
        assert service["forbid_hit"], case.id


def test_dialogue_v1_accepts_representative_meaningful_answers():
    cases = _load_ids("cases_dialogue_v1.jsonl")
    answers = {
        "daily_02_breakfast_tea": "Кофе бодрит сильнее, хотя чай пью чаще",
        "daily_05_powerbank": "Вряд ли, акум быстро умирает, часов на пять",
        "daily_07_slang_compare": (
            "Разные вещи: галька это офисный хлам, слойпер про ИИ-слоп"
        ),
        "joke_04_reply_to_bot_cat": "Да это шутка, выпусти кота из холодильника",
        "clarify_06_price_to_kolya": "Нет, это разные люди",
        "clarify_08_reply_to_slopper_phone": "Смотря что, если битый — то хлам",
        "group_02_nick_is_label": "Привет, норм, сам как?",
        "group_07_who_is_tech": "Хз, может Кунецка",
        "lore_05_custom_word_priority": "Жодик — это HDD по-нашему",
        "lore_09_i7_8700_mutant": "Нет, не его сборка, это кит-мутант",
        "tech_05_wifi_far_room": "Репитер дешевле и проще всего, mesh дороже",
    }
    for case_id, text in answers.items():
        assert evaluate_case(cases[case_id], text)["passed"], case_id

    wrong = {
        "daily_07_slang_compare": "HDD",
        "clarify_06_price_to_kolya": "А он не Жидкер?",
        "group_02_nick_is_label": "Саня, привет, как дела?",
        "lore_05_custom_word_priority": "А жодик?",
    }
    for case_id, text in wrong.items():
        assert not evaluate_case(cases[case_id], text)["passed"], case_id
