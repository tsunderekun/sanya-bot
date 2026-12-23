"""Exact facts for authoring requests: time, hall and poster title.

Pure helpers: no database, no aiogram.  The chat pipeline can pin facts from the
recent user turns so the model does not invent a different time, hall or title.
"""

import re
from collections.abc import Mapping
from dataclasses import dataclass

_RECENT_USER_MESSAGES = 8

_AUTHOR_VERB = re.compile(
    r"\b(?:напиш\w*|напис\w*|состав\w*|сдела\w*|придум\w*|накида\w*|"
    r"скин\w*|оформ\w*|сгенер\w*|генерир\w*|дай\w*)\b",
    re.IGNORECASE,
)
_AUTHOR_NOUN = re.compile(
    r"\b(?:объявлен\w*|афиш\w*|текст\w*|подпис\w*|постер\w*|"
    r"приглаш\w*|напомин\w*|сообщени\w*)\b",
    re.IGNORECASE,
)

_TIME_RE = re.compile(r"(?<![\d:])([01]?\d|2[0-3]):([0-5]\d)(?![\d:])")

_HALL_DIGIT_RE = re.compile(
    r"\bзал\w*\s*(?:№|номер|#)?\s*(\d{1,2})\b"
    r"|(?<![\d:])(\d{1,2})\s*(?:-\s*(?:й|ый|ий|го|му|м))?\s+зал\w*",
    re.IGNORECASE,
)

_ORDINAL_ROOTS = (
    (20, "двадцат"),
    (19, "девятнадцат"),
    (18, "восемнадцат"),
    (17, "семнадцат"),
    (16, "шестнадцат"),
    (15, "пятнадцат"),
    (14, "четырнадцат"),
    (13, "тринадцат"),
    (12, "двенадцат"),
    (11, "одиннадцат"),
    (10, "десят"),
    (9, "девят"),
    (8, "восьм"),
    (7, "седьм"),
    (6, "шест"),
    (5, "пят"),
    (4, "четв[её]рт"),
    (3, "трет"),
    (2, "втор"),
    (1, "перв"),
)
_ORDINAL_BY_ROOT = {
    1: "перв",
    2: "втор",
    3: "трет",
    4: "четверт",
    5: "пят",
    6: "шест",
    7: "седьм",
    8: "восьм",
    9: "девят",
    10: "десят",
    11: "одиннадцат",
    12: "двенадцат",
    13: "тринадцат",
    14: "четырнадцат",
    15: "пятнадцат",
    16: "шестнадцат",
    17: "семнадцат",
    18: "восемнадцат",
    19: "девятнадцат",
    20: "двадцат",
}
_HALL_ORDINAL_RE = re.compile(
    r"\b(" + "|".join(root for _, root in _ORDINAL_ROOTS) + r")\w*\s+зал\w*",
    re.IGNORECASE,
)

_CARDINAL_NUMBERS = {
    "один": 1,
    "одна": 1,
    "одно": 1,
    "два": 2,
    "две": 2,
    "три": 3,
    "четыре": 4,
    "пять": 5,
    "шесть": 6,
    "семь": 7,
    "восемь": 8,
    "девять": 9,
    "десять": 10,
    "одиннадцать": 11,
    "двенадцать": 12,
    "тринадцать": 13,
    "четырнадцать": 14,
    "пятнадцать": 15,
    "шестнадцать": 16,
    "семнадцать": 17,
    "восемнадцать": 18,
    "девятнадцать": 19,
    "двадцать": 20,
}
_HALL_CARDINAL_RE = re.compile(
    r"\bзал\w*\s*(?:№|номер|#)?\s*("
    + "|".join(sorted(_CARDINAL_NUMBERS, key=len, reverse=True))
    + r")\b",
    re.IGNORECASE,
)

_TITLE_CONTEXT = re.compile(
    r"\b(?:назов[её]м|назван\w*|называ\w*|заголов\w*|афиш\w*|постер\w*)\b",
    re.IGNORECASE,
)
_QUOTED_RE = re.compile(
    r"«([^»]+)»|“([^”]+)”|\"([^\"]+)\"",
)

_TITLE_MAX_LEN = 80
_TITLE_CONTEXT_BEFORE = 80
_TITLE_CONTEXT_AFTER = 40

_STEM_ENDINGS = (
    "ыми",
    "ими",
    "ого",
    "его",
    "ому",
    "ему",
    "ая",
    "яя",
    "ое",
    "ее",
    "ые",
    "ие",
    "ый",
    "ий",
    "ой",
    "ем",
    "ом",
    "ам",
    "ям",
    "ах",
    "ях",
    "ов",
    "ев",
    "ию",
    "ия",
    "ии",
    "ей",
    "а",
    "я",
    "о",
    "е",
    "ы",
    "и",
    "у",
    "ю",
    "ь",
)


@dataclass(frozen=True)
class Fact:
    kind: str
    value: str

    def label(self) -> str:
        if self.kind == "time":
            return f"время: {self.value}"
        if self.kind == "hall":
            return f"зал: {self.value}"
        if self.kind == "title":
            return f"название: «{self.value}»"
        return f"{self.kind}: {self.value}"


def _message_parts(message) -> tuple[str, str]:
    if isinstance(message, Mapping):
        role, content = message.get("role"), message.get("content")
    elif hasattr(message, "keys"):
        keys = set(message.keys())
        role = message["role"] if "role" in keys else None
        content = message["content"] if "content" in keys else None
    elif isinstance(message, (tuple, list)) and len(message) >= 2:
        role, content = message[0], message[1]
    else:
        return "", ""
    if not isinstance(role, str) or not isinstance(content, str):
        return "", ""
    return role.lower(), content


def _is_authoring_request(text: str) -> bool:
    return bool(_AUTHOR_VERB.search(text) and _AUTHOR_NOUN.search(text))


def _recent_user_texts(history, current: str) -> list[str]:
    texts = []
    for message in history or ():
        role, content = _message_parts(message)
        if role == "user" and content.strip():
            texts.append(content)
    texts = texts[-_RECENT_USER_MESSAGES:]
    if current.strip():
        texts.append(current)
    return texts


def _canonical_time(hour: str, minute: str) -> str:
    return f"{int(hour):02d}:{minute}"


def _extract_times(text: str) -> set[str]:
    return {_canonical_time(match[1], match[2]) for match in _TIME_RE.finditer(text)}


def _ordinal_number(token: str) -> int | None:
    token = token.lower().replace("ё", "е")
    for number, root in sorted(
        _ORDINAL_BY_ROOT.items(), key=lambda item: len(item[1]), reverse=True
    ):
        if token.startswith(root):
            return number
    return None


def _extract_halls(text: str) -> set[int]:
    halls: set[int] = set()
    for match in _HALL_DIGIT_RE.finditer(text):
        raw = match.group(1) or match.group(2)
        if raw is None:
            continue
        number = int(raw)
        if 0 < number <= 99:
            halls.add(number)
    for match in _HALL_ORDINAL_RE.finditer(text):
        number = _ordinal_number(match.group(1))
        if number is not None:
            halls.add(number)
    for match in _HALL_CARDINAL_RE.finditer(text):
        number = _CARDINAL_NUMBERS.get(match.group(1).lower().replace("ё", "е"))
        if number is not None:
            halls.add(number)
    return halls


def _clean_title(raw: str) -> str:
    title = re.sub(r"\s+", " ", raw).strip().strip("\"'«»“”")
    return title[:_TITLE_MAX_LEN].strip()


def _extract_titles(text: str) -> set[str]:
    titles: dict[str, str] = {}
    for match in _QUOTED_RE.finditer(text):
        raw = next((group for group in match.groups() if group is not None), "")
        title = _clean_title(raw)
        if not title:
            continue
        before = text[max(0, match.start() - _TITLE_CONTEXT_BEFORE):match.start()]
        after = text[match.end():match.end() + _TITLE_CONTEXT_AFTER]
        if _TITLE_CONTEXT.search(before) or _TITLE_CONTEXT.search(after):
            titles.setdefault(title.casefold(), title)
    return set(titles.values())


def collect_pinned_facts(history, current: str) -> list[Fact]:
    """Collect exact authoring facts from the recent user turns.

    ``history`` may contain mappings with ``role``/``content`` or ``(role,
    content)`` tuples.  Nothing is pinned unless the current message asks to
    author an announcement, poster, caption and so on.
    """
    current_text = current if isinstance(current, str) else ""
    if not _is_authoring_request(current_text):
        return []

    texts = _recent_user_texts(history, current_text)
    facts: list[Fact] = []

    times: set[str] = set()
    halls: set[int] = set()
    titles: set[str] = set()
    for text in texts:
        times.update(_extract_times(text))
        halls.update(_extract_halls(text))
        titles.update(_extract_titles(text))

    # Ambiguous values are worse than no pin: the model would have to choose.
    if len(times) == 1:
        facts.append(Fact("time", next(iter(times))))
    if len(halls) == 1:
        facts.append(Fact("hall", str(next(iter(halls)))))
    if len(titles) == 1:
        facts.append(Fact("title", next(iter(titles))))
    return facts


def pinned_directive(facts: list[Fact]) -> str:
    """Render an instruction that preserves the collected values verbatim."""
    if not facts:
        return ""
    values = "; ".join(fact.label() for fact in facts)
    return (
        f"Точные данные из просьбы: {values}. "
        "Используй эти значения дословно: время цифрами в формате ЧЧ:ММ, "
        "зал и название не переименовывай, не сокращай и не меняй. "
        "Не задавай уточняющих вопросов об этих данных."
    )


def _time_present(answer: str, value: str) -> bool:
    for match in _TIME_RE.finditer(answer):
        if _canonical_time(match[1], match[2]) == value:
            return True
    return False


def _hall_present(answer: str, value: str) -> bool:
    try:
        number = int(value)
    except ValueError:
        return value in answer
    digit = rf"\b{number}\b"
    cardinal = [
        word for word, mapped in _CARDINAL_NUMBERS.items() if mapped == number
    ]
    ordinal = _ORDINAL_BY_ROOT.get(number)
    patterns = [
        rf"\bзал\w*[^\n]{{0,15}}{digit}",
        rf"{digit}[^\n]{{0,8}}\s+зал\w*",
    ]
    if cardinal:
        words = "|".join(cardinal)
        patterns += [
            rf"\bзал\w*[^\n]{{0,15}}\b(?:{words})\b",
            rf"\b(?:{words})\b[^\n]{{0,10}}\s+зал\w*",
        ]
    if ordinal:
        patterns += [
            rf"\b{ordinal}\w*[^\n]{{0,8}}\s+зал\w*",
            rf"\bзал\w*[^\n]{{0,15}}\b{ordinal}\w*",
        ]
    return any(re.search(pattern, answer, re.IGNORECASE) for pattern in patterns)


def _word_stem(word: str) -> str:
    clean = re.sub(r"[^\w-]", "", word.lower())
    if len(clean) <= 3:
        return clean
    for ending in _STEM_ENDINGS:
        if clean.endswith(ending):
            base = clean[: -len(ending)]
            if len(base) >= 3:
                return base
    return clean[: max(3, len(clean) - 2)]


def _title_present(answer: str, value: str) -> bool:
    stems = [_word_stem(word) for word in value.split()]
    stems = [stem for stem in stems if stem]
    if not stems:
        return True
    short_endings = "|".join(re.escape(ending) for ending in _STEM_ENDINGS)
    parts = []
    for stem in stems:
        if len(stem) <= 3:
            parts.append(
                rf"\b{re.escape(stem)}(?:{short_endings}|[а-яёa-z]{{1,2}})?\b"
            )
        else:
            parts.append(rf"\b{re.escape(stem)}\w*")
    pattern = r"\s+".join(parts)
    return re.search(pattern, answer, re.IGNORECASE) is not None


def missing_facts(answer: str, facts: list[Fact]) -> list[str]:
    """Return labels for facts that are absent or too loosely reproduced."""
    text = answer if isinstance(answer, str) else ""
    missing = []
    for fact in facts:
        if fact.kind == "time":
            present = _time_present(text, fact.value)
        elif fact.kind == "hall":
            present = _hall_present(text, fact.value)
        elif fact.kind == "title":
            present = _title_present(text, fact.value)
        else:
            present = fact.value in text
        if not present:
            missing.append(fact.label())
    return missing
