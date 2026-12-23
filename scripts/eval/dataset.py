"""Eval dataset: cases, loading, validation and per-case quality checks.

The contract lives in ``scripts/eval/CONTRACT.md``. This module is stdlib-only
and has no dependency on ``sanya/`` or Ollama.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import Any

CASES_DIR = Path(__file__).resolve().parent
DEFAULT_CASES_PATH = CASES_DIR / "cases_v14.jsonl"
DIALOGUE_CASES_PATH = CASES_DIR / "cases_dialogue_v1.jsonl"
DATASET_ALIASES = {
    "v14": DEFAULT_CASES_PATH,
    "cases_v14": DEFAULT_CASES_PATH,
    "cases_v14.jsonl": DEFAULT_CASES_PATH,
    "dialogue_v1": DIALOGUE_CASES_PATH,
    "cases_dialogue_v1": DIALOGUE_CASES_PATH,
    "cases_dialogue_v1.jsonl": DIALOGUE_CASES_PATH,
}

VALID_MODES = frozenset({"chat", "detail", "code", "prompt"})
VALID_CHAT_TYPES = frozenset({"private", "supergroup"})
VALID_REPLY_MODES = frozenset({"normal", "rofl", "safe"})
VALID_MESSAGE_ROLES = frozenset({"user", "assistant"})
VALID_COMMANDS = frozenset(
    {"search", "pic", "booru", "slop", "code", "prompt", "idea", "gpu", "help"}
)
SETUP_KEYS = frozenset(
    {
        "author_notes",
        "author_username",
        "author_first_name",
        "chat_lore",
        "chat_words",
        "safe_mode",
        "force_gpu_query",
        "force_search_query",
        "force_booru_query",
        "force_image_query",
        "web_search",
        "search_snippets",
        "search_urls",
        "booru_art",
        "image_art",
        "reply_mode",
        "tone",
        "lore_level",
        "photo",
        "vision_text",
        "ocr_text",
    }
)
CASE_KEYS = frozenset(
    {
        "id",
        "mode",
        "chat_type",
        "messages",
        "reply_to",
        "expect",
        "forbid",
        "min_chars",
        "max_chars",
        "source",
        "flaky",
        "allow_empty",
        "setup",
        "command",
        "command_e2e",
    }
)

# Case patterns are written for humans, so they are always case-insensitive and
# multiline: ``^`` / ``$`` then anchor a line of the answer, not the whole answer.
REGEX_FLAGS = re.IGNORECASE | re.MULTILINE


@dataclass(frozen=True)
class Case:
    id: str
    mode: str  # chat | detail | code | prompt
    chat_type: str  # private | supergroup
    # Turns before the current one: plain strings are user turns, or
    # {"role": "user" | "assistant", "content": "..."} for explicit roles.
    # The last message is always the current user message.
    messages: tuple[str | dict[str, str], ...]
    # Optional 1-based index into ``messages`` (same as its fixture
    # message_id): the current message is a Telegram reply to that turn.
    reply_to: int | None = None
    expect: tuple[str, ...] = ()  # regexes that must match
    forbid: tuple[str, ...] = ()  # regexes that must not match
    min_chars: int | None = None
    max_chars: int | None = None
    source: str = ""  # ROADMAP/test reference
    flaky: bool = False  # stochastic case: tracked, but not a release gate
    allow_empty: bool = False  # an empty reply is a valid outcome
    setup: dict[str, Any] = field(default_factory=dict)
    # Slash-command handler to invoke instead of the chat pipeline:
    # search | pic | booru | code | prompt | idea | gpu | help.
    command: str | None = None
    # Run the command through the real ``RequestQueue.work`` and then the
    # normal ``process_chat_message`` pipeline instead of only inspecting what
    # the handler enqueues.
    command_e2e: bool = False


@lru_cache(maxsize=1024)
def _compile(pattern: str) -> re.Pattern[str]:
    return re.compile(pattern, REGEX_FLAGS)


def _where(path: Path, line_no: int) -> str:
    return f"{path.name}:{line_no}"


def message_role(message: Any) -> str:
    """Return the role of a fixture turn; plain strings are user turns."""
    if isinstance(message, dict):
        role = message.get("role")
        if isinstance(role, str) and role:
            return role
    return "user"


def message_text(message: Any) -> str:
    """Return the text of a fixture turn (string or role object)."""
    if isinstance(message, dict):
        content = message.get("content")
        return content if isinstance(content, str) else ""
    return message if isinstance(message, str) else ""


def _as_text_tuple(value: Any, *, key: str, where: str) -> tuple[str, ...]:
    if isinstance(value, str) or not isinstance(value, (list, tuple)):
        raise ValueError(f"{where}: '{key}' must be a JSON array of strings")
    for index, item in enumerate(value):
        if not isinstance(item, str):
            raise ValueError(f"{where}: '{key}[{index}]' must be a string")
    return tuple(value)


def _as_messages_tuple(value: Any, *, where: str) -> tuple[str | dict[str, str], ...]:
    if isinstance(value, str) or not isinstance(value, (list, tuple)):
        raise ValueError(
            f"{where}: 'messages' must be a JSON array of strings or "
            "{role, content} objects"
        )
    messages: list[str | dict[str, str]] = []
    for index, item in enumerate(value):
        if isinstance(item, str):
            messages.append(item)
            continue
        if not isinstance(item, dict):
            raise ValueError(
                f"{where}: 'messages[{index}]' must be a string or "
                "{role, content} object"
            )
        unknown = sorted(set(item) - {"role", "content"})
        if unknown:
            raise ValueError(
                f"{where}: 'messages[{index}]' has unknown field(s): "
                + ", ".join(unknown)
            )
        role = item.get("role")
        content = item.get("content")
        if not isinstance(role, str) or role not in VALID_MESSAGE_ROLES:
            raise ValueError(
                f"{where}: 'messages[{index}].role' must be one of "
                + ", ".join(sorted(VALID_MESSAGE_ROLES))
            )
        if not isinstance(content, str):
            raise ValueError(
                f"{where}: 'messages[{index}].content' must be a string"
            )
        messages.append({"role": role, "content": content})
    return tuple(messages)


def resolve_cases_path(value: Path | str) -> Path:
    """Resolve a dataset path or a short alias such as ``dialogue_v1``."""
    path = Path(value)
    if path.exists():
        return path
    alias = DATASET_ALIASES.get(str(value))
    return alias if alias is not None else path


def load_cases(path: Path) -> list[Case]:
    """Read a JSONL dataset. Malformed lines raise ``ValueError`` with location."""
    path = Path(path)
    cases: list[Case] = []
    with path.open("r", encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            where = _where(path, line_no)
            try:
                raw = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{where}: invalid JSON: {exc.msg}") from exc
            if not isinstance(raw, dict):
                raise ValueError(f"{where}: case must be a JSON object")
            unknown = sorted(set(raw) - CASE_KEYS)
            if unknown:
                raise ValueError(f"{where}: unknown field(s): {', '.join(unknown)}")
            for key in ("id", "mode", "chat_type"):
                if not isinstance(raw.get(key), str):
                    raise ValueError(f"{where}: '{key}' must be a string")
            if "messages" not in raw:
                raise ValueError(f"{where}: 'messages' is required")
            setup_raw = raw.get("setup", {})
            if setup_raw is None:
                setup_raw = {}
            if not isinstance(setup_raw, dict):
                raise ValueError(f"{where}: 'setup' must be a JSON object")
            setup = setup_raw
            command = raw.get("command")
            if command is not None and not isinstance(command, str):
                raise ValueError(f"{where}: 'command' must be a string")
            reply_to = raw.get("reply_to")
            if reply_to is not None and (
                isinstance(reply_to, bool) or not isinstance(reply_to, int)
            ):
                raise ValueError(
                    f"{where}: 'reply_to' must be an integer or null"
                )
            expect_raw = raw.get("expect", [])
            if expect_raw is None:
                expect_raw = []
            forbid_raw = raw.get("forbid", [])
            if forbid_raw is None:
                forbid_raw = []
            source = raw.get("source", "")
            if not isinstance(source, str):
                raise ValueError(f"{where}: 'source' must be a string")
            for key, default in (
                ("flaky", False),
                ("allow_empty", False),
                ("command_e2e", False),
            ):
                value = raw.get(key, default)
                if not isinstance(value, bool):
                    raise ValueError(f"{where}: '{key}' must be a bool")
            cases.append(
                Case(
                    id=raw["id"],
                    mode=raw["mode"],
                    chat_type=raw["chat_type"],
                    messages=_as_messages_tuple(raw["messages"], where=where),
                    reply_to=reply_to,
                    expect=_as_text_tuple(
                        expect_raw, key="expect", where=where
                    ),
                    forbid=_as_text_tuple(
                        forbid_raw, key="forbid", where=where
                    ),
                    min_chars=raw.get("min_chars"),
                    max_chars=raw.get("max_chars"),
                    source=source,
                    flaky=raw.get("flaky", False),
                    allow_empty=raw.get("allow_empty", False),
                    setup=setup,
                    command=command,
                    command_e2e=raw.get("command_e2e", False),
                )
            )
    return cases


def _check_optional_length(case: Case, key: str, errors: list[str]) -> None:
    value = getattr(case, key)
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int):
        errors.append(f"case {case.id}: '{key}' must be an integer or null")
    elif value < 0:
        errors.append(f"case {case.id}: '{key}' must be non-negative")


def _check_patterns(case: Case, key: str, errors: list[str]) -> None:
    patterns = getattr(case, key)
    if not isinstance(patterns, (list, tuple)):
        errors.append(f"case {case.id}: '{key}' must be a list of regexes")
        return
    for pattern in patterns:
        if not isinstance(pattern, str) or not pattern.strip():
            errors.append(f"case {case.id}: '{key}' contains an empty pattern")
            continue
        try:
            _compile(pattern)
        except re.error as exc:
            errors.append(f"case {case.id}: '{key}' regex {pattern!r} does not compile: {exc}")


def validate_cases(cases: list[Case]) -> list[str]:
    """Return a list of human-readable problems; an empty list means valid."""
    errors: list[str] = []
    seen: set[str] = set()
    for case in cases:
        case_id = case.id.strip() if isinstance(case.id, str) else ""
        if not case_id:
            errors.append(f"case {case.id!r}: id must be non-empty")
        elif case_id in seen:
            errors.append(f"case {case_id}: duplicate id")
        else:
            seen.add(case_id)

        if case.mode not in VALID_MODES:
            errors.append(
                f"case {case_id}: mode {case.mode!r} is not one of "
                f"{', '.join(sorted(VALID_MODES))}"
            )
        if case.chat_type not in VALID_CHAT_TYPES:
            errors.append(
                f"case {case_id}: chat_type {case.chat_type!r} is not one of "
                f"{', '.join(sorted(VALID_CHAT_TYPES))}"
            )

        messages_valid = isinstance(case.messages, (list, tuple)) and bool(
            case.messages
        )
        if not messages_valid:
            errors.append(f"case {case_id}: messages must not be empty")
        else:
            seen_user = False
            for index, message in enumerate(case.messages):
                if isinstance(message, str):
                    if not message.strip():
                        errors.append(
                            f"case {case_id}: messages[{index}] must be a non-empty string"
                        )
                    else:
                        seen_user = True
                    continue
                if isinstance(message, dict):
                    unknown = sorted(set(message) - {"role", "content"})
                    if unknown:
                        errors.append(
                            f"case {case_id}: messages[{index}] has unknown "
                            f"field(s): {', '.join(unknown)}"
                        )
                    role = message.get("role")
                    content = message.get("content")
                    if not isinstance(role, str) or role not in VALID_MESSAGE_ROLES:
                        errors.append(
                            f"case {case_id}: messages[{index}].role must be one of "
                            f"{', '.join(sorted(VALID_MESSAGE_ROLES))}"
                        )
                    elif role == "assistant" and not seen_user:
                        errors.append(
                            f"case {case_id}: messages[{index}] assistant message "
                            "must follow a user message"
                        )
                    elif role == "user" and isinstance(content, str) and content.strip():
                        seen_user = True
                    if not isinstance(content, str) or not content.strip():
                        errors.append(
                            f"case {case_id}: messages[{index}].content must be "
                            "a non-empty string"
                        )
                    continue
                errors.append(
                    f"case {case_id}: messages[{index}] must be a non-empty string "
                    "or {role, content} object"
                )
            last = case.messages[-1]
            last_role = message_role(last)
            if isinstance(last, str) or (
                isinstance(last, dict) and isinstance(last.get("role"), str)
            ):
                if last_role != "user":
                    errors.append(
                        f"case {case_id}: last message must be a user message"
                    )

        reply_to = getattr(case, "reply_to", None)
        if reply_to is not None:
            if isinstance(reply_to, bool) or not isinstance(reply_to, int):
                errors.append(
                    f"case {case_id}: reply_to must be an integer or null"
                )
            elif not messages_valid or len(case.messages) < 2:
                errors.append(
                    f"case {case_id}: reply_to requires an earlier message"
                )
            elif not 1 <= reply_to < len(case.messages):
                errors.append(
                    f"case {case_id}: reply_to must be an earlier message "
                    f"index (1..{len(case.messages) - 1})"
                )

        if not isinstance(case.source, str):
            errors.append(f"case {case_id}: source must be a string")

        if not isinstance(case.allow_empty, bool):
            errors.append(f"case {case_id}: allow_empty must be a bool")
        if not isinstance(case.flaky, bool):
            errors.append(f"case {case_id}: flaky must be a bool")

        if case.command is not None and (
            not isinstance(case.command, str) or not case.command.strip()
        ):
            errors.append(
                f"case {case_id}: command must be a non-empty string when present"
            )
        elif isinstance(case.command, str) and case.command not in VALID_COMMANDS:
            errors.append(
                f"case {case_id}: command {case.command!r} is not one of "
                f"{', '.join(sorted(VALID_COMMANDS))}"
            )

        if not isinstance(case.command_e2e, bool):
            errors.append(f"case {case_id}: command_e2e must be a bool")
        elif case.command_e2e and not (
            isinstance(case.command, str) and case.command.strip()
        ):
            errors.append(
                f"case {case_id}: command_e2e requires command to be set"
            )

        if not isinstance(case.setup, dict):
            errors.append(f"case {case_id}: setup must be a dict")
        else:
            unknown = sorted(set(case.setup) - SETUP_KEYS)
            if unknown:
                errors.append(
                    f"case {case_id}: unknown setup key(s): {', '.join(unknown)}"
                )
            for key in (
                "author_notes",
                "author_username",
                "author_first_name",
                "chat_lore",
                "force_gpu_query",
                "force_search_query",
                "force_booru_query",
                "force_image_query",
                "search_snippets",
                "search_urls",
                "vision_text",
                "ocr_text",
            ):
                if key in case.setup and not isinstance(case.setup[key], str):
                    errors.append(f"case {case_id}: setup.{key} must be a string")
            for key in ("safe_mode", "web_search", "booru_art", "image_art", "photo"):
                if key in case.setup and not isinstance(case.setup[key], bool):
                    errors.append(f"case {case_id}: setup.{key} must be a bool")
            if "reply_mode" in case.setup:
                reply_mode = case.setup["reply_mode"]
                if not isinstance(reply_mode, str):
                    errors.append(f"case {case_id}: setup.reply_mode must be a string")
                elif reply_mode not in VALID_REPLY_MODES:
                    errors.append(
                        f"case {case_id}: setup.reply_mode {reply_mode!r} is not one of "
                        f"{', '.join(sorted(VALID_REPLY_MODES))}"
                    )
            for key in ("tone", "lore_level"):
                if key not in case.setup:
                    continue
                value = case.setup[key]
                if isinstance(value, bool) or not isinstance(value, int):
                    errors.append(
                        f"case {case_id}: setup.{key} must be an integer from 0 to 3"
                    )
                elif not 0 <= value <= 3:
                    errors.append(
                        f"case {case_id}: setup.{key} must be between 0 and 3"
                    )
            safe_mode = case.setup.get("safe_mode")
            reply_mode = case.setup.get("reply_mode")
            if (
                isinstance(safe_mode, bool)
                and isinstance(reply_mode, str)
                and reply_mode in VALID_REPLY_MODES
            ):
                legacy_mode = "safe" if safe_mode else "normal"
                if reply_mode != legacy_mode:
                    errors.append(
                        f"case {case_id}: setup.safe_mode contradicts "
                        f"setup.reply_mode {reply_mode!r}"
                    )

        _check_patterns(case, "expect", errors)
        _check_patterns(case, "forbid", errors)
        _check_optional_length(case, "min_chars", errors)
        _check_optional_length(case, "max_chars", errors)
        if (
            isinstance(case.min_chars, int)
            and not isinstance(case.min_chars, bool)
            and isinstance(case.max_chars, int)
            and not isinstance(case.max_chars, bool)
            and case.min_chars > case.max_chars
        ):
            errors.append(f"case {case_id}: min_chars is greater than max_chars")
    return errors


def evaluate_case(case: Case, text: str) -> dict:
    """Score one delivered answer against the case expectations."""
    allow_empty = getattr(case, "allow_empty", False)
    if allow_empty is True and not text.strip():
        # Safe mode may intentionally stay silent: an empty reply is a
        # valid outcome, so expectations and length bounds do not apply.
        return {
            "passed": True,
            "expect_failed": [],
            "forbid_hit": [],
            "length_ok": True,
            "empty_allowed": True,
        }
    expect_failed = [
        pattern for pattern in case.expect if not _compile(pattern).search(text)
    ]
    forbid_hit = [pattern for pattern in case.forbid if _compile(pattern).search(text)]
    length = len(text)
    length_ok = (case.min_chars is None or length >= case.min_chars) and (
        case.max_chars is None or length <= case.max_chars
    )
    return {
        "passed": not expect_failed and not forbid_hit and length_ok,
        "expect_failed": expect_failed,
        "forbid_hit": forbid_hit,
        "length_ok": length_ok,
    }
