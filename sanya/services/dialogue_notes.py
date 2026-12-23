import re

from aiogram.types import Message

from ..database import Database
from ..lore import (
    CONFIRMED_HARDWARE,
    INITIAL_KENTS_PROFILES,
    KENT_ALIASES,
    VITYA_GPU_BOARD,
    VITYA_GPU_MODEL,
    VITYA_GPU_WATT,
    VITYA_UID,
)
from ..repository import AmbiguousUsername

KENTS_QUESTION = re.compile(
    r"\b(?:саммари|поясни|расскажи|че там|кто такие)\b.*?\b(?:кент|пацан|банд|кореш)\w*",
    re.I,
)
PERSON_QUESTION = re.compile(
    r"\b(?:кто|поясни|объясни|ч[еёо] за|что за|расскажи|знаешь|помнишь|"
    r"ч[её] думаешь|как тебе|что скажешь|мнение|база|факты|лор)\b",
    re.I,
)
CHAT_QUESTION = re.compile(
    r"\b(?:лор|истори[яию]|факт(?:ы|ов|ах))\s+(?:(?:про|этой|этого|о)\s+)?"
    r"(?:конф[ауеыой]+|чат(?:е|а)?)\b|"
    r"\b(?:расскажи|поясни|что знаешь|ч[её] знаешь)\s+(?:про|о|за)\s+"
    r"(?:(?:этой|эту|этот|этом|нашей|нашу|наш)\s+)?(?:конф[ауеыой]+|чат(?:е|а)?)\b|"
    r"^(?:спермер[\s,:]+)?(?:расскажи\s+)?(?:лор|история|факты)\s*[?!.]*$",
    re.I,
)
SHORT_TOPIC = re.compile(r"(?:а\s+)?(?:про|за)\s+[^?\n]+\?+\s*$", re.I)
PERSON_HARDWARE = re.compile(
    r"\b(?:модел\w*|характеристик\w*|конфиг\w*|желез\w*|монитор\w*|"
    r"видюх\w*|видеокарт\w*|проц\w*|материнк\w*|памят\w*|озу|"
    r"накопител\w*|ссд|ssd|hdd|блок\s+питания)\b",
    re.I,
)
QUESTION_CUE = re.compile(
    r"\b(?:как(?:ая|ой|ое|ие|ую|их)|что\s+за|сколько)\b",
    re.I,
)
ADVICE_REQUEST = re.compile(
    r"\b(?:посоветуй|подбери|подобрать|порекомендуй)\w*|"
    r"\b(?:что|как(?:ой|ую|ие))\b[^?\n]{0,60}?\b(?:взять|купить|брать|выбрать)\b",
    re.I,
)
EXPLICIT_MEME = re.compile(
    r"\b(?:что за мем|в ч[её]м (?:мем|рофл|прикол)|лор (?:про|о))\b", re.I
)
_TAG = re.compile(r"(?<!\w)@([a-zA-Z0-9_]+)")
_LEADING_CALL = re.compile(r"^спермер(?:[\s,:—–-]+|$)", re.I)
_SELF_IDENTITY = re.compile(r"кто\s+(?:я(?:\s+так(?:ой|ая))?|так(?:ой|ая)\s+я)", re.I)
_NAMED_IDENTITY = re.compile(r"кто\s+(?:такой|такая)\s+(.+)", re.I)
ALIASES = {alias: uid for uid, names in KENT_ALIASES.items() for alias in names}
ALIAS_PATTERN = re.compile(
    r"(?<!\w)(?:"
    + "|".join(map(re.escape, sorted(ALIASES, key=len, reverse=True)))
    + r")(?!\w)",
    re.I,
)

_GENERIC_WORDS = {
    "авито",
    "продать",
    "продажа",
    "спермер",
    "саня",
    "железо",
    "кент",
    "братан",
    "когда",
    "какой",
    "какая",
    "какие",
    "почему",
    "теперь",
    "сегодня",
    "вообще",
    "расскажи",
    "поясни",
    "объясни",
    "знаешь",
    "помнишь",
    "конфа",
    "конфу",
    "конфы",
    "конфе",
    "факты",
    "мемом",
    "прикол",
    "него",
    "нему",
    "его",
    "она",
    "они",
    "оно",
    "этот",
    "этом",
    "этого",
    "этой",
    "эту",
    "эти",
    "свой",
    "своя",
    "свои",
    "своего",
    "своей",
    "своих",
    "такой",
    "такая",
    "такое",
    "такие",
    "такого",
    "такую",
    "таких",
    "чтобы",
    "если",
    "может",
    "можешь",
    "быть",
    "были",
    "было",
    "была",
    "есть",
    "просто",
    "тоже",
    "себе",
    "себя",
    "самый",
    "самая",
    "самое",
    "самые",
    "модель",
    "модели",
    "моделью",
    "моделей",
    "моделька",
    "модельки",
}

_MIN_FACT_LEN = 8

# Topic synonyms let "какая видеокарта?" match rows that only name a model
# ("RTX 3070 Ti") or "какой процессор?" match "i5-10400F".
_TOPIC_GROUPS = (
    (
        "gpu",
        re.compile(
            r"\b(?:видеокарт\w*|видюх\w*|видях\w*|графическ\w*|gpu|geforce|"
            r"radeon|(?:rtx|gtx|rx|arc)(?:\s*\d{3,4}\w*)?)\b",
            re.I,
        ),
    ),
    (
        "cpu",
        re.compile(
            r"\b(?:процессор\w*|проц\w*|cpu|ryzen|core|"
            r"i[3579](?:[-\s]?\d{3,5}\w*)?)\b",
            re.I,
        ),
    ),
    (
        "monitor",
        re.compile(
            r"\b(?:монитор\w*|моник\w*|экран\w*|диспле\w*|диагонал\w*|"
            r"матриц\w*|дюйм\w*)\b",
            re.I,
        ),
    ),
    (
        "phone",
        re.compile(
            r"\b(?:телефон\w*|трубк\w*|смартфон\w*|мобил\w*|s23u?|"
            r"iphone\w*|galaxy|samsung|xiaomi|redmi|poco)\b",
            re.I,
        ),
    ),
    (
        "platform",
        re.compile(
            r"\b(?:материнк\w*|материнск\w*|матплат\w*|чипсет\w*|сокет\w*|"
            r"lga\s*\d{3,4}\w*|x99|x79|b[34567][56]0|a[35]20|z[67][789]0|"
            r"h[4567][167]0|am[45])\b",
            re.I,
        ),
    ),
    (
        "storage",
        re.compile(
            r"\b(?:накопител\w*|ссд\w*|ssd\w*|hdd\w*|ж[её]стк\w*|диск\w*)\b",
            re.I,
        ),
    ),
    (
        "ram",
        re.compile(r"\b(?:озу|оперативк\w*|памят\w*|ram|ddr\d?)\b", re.I),
    ),
    (
        "psu",
        re.compile(r"\b(?:блок\s+питания|бп|psu)\b", re.I),
    ),
    (
        "laptop",
        re.compile(r"\b(?:ноутбук\w*|ноут\w*|лэптоп\w*|laptop\w*)\b", re.I),
    ),
)

# Confirmed static facts from lore.py, used directly for built-in profiles.
_CONFIRMED_STATIC_FACTS = {
    uid: (f"Подтверждённое железо: {text}",)
    for uid, text in CONFIRMED_HARDWARE.items()
}
_CONFIRMED_STATIC_FACTS[VITYA_UID] = (
    f"Видеокарта: {VITYA_GPU_BOARD} {VITYA_GPU_MODEL}, {VITYA_GPU_WATT}.",
    f"Процессор: i5-10400F + GTX 1060 3 ГБ или Ryzen 7 5700X + {VITYA_GPU_MODEL}.",
)


def _split_facts(rows):
    """Split long profile strings into sentence-sized facts for ranking."""
    facts = []
    for row in rows:
        for line in (row or "").splitlines():
            line = line.strip()
            if not line:
                continue
            parts = [
                part.strip()
                for part in re.split(r"(?<=[.!?;])\s+", line)
                if part.strip()
            ]
            merged = []
            pending = ""
            for part in parts:
                if pending:
                    part = f"{pending} {part}"
                    pending = ""
                if len(part) < _MIN_FACT_LEN:
                    pending = part
                else:
                    merged.append(part)
            if pending:
                if merged:
                    merged[-1] = f"{merged[-1]} {pending}"
                else:
                    merged.append(pending)
            facts.extend(merged)
    return facts


def _anchors(text):
    return (
        set(re.findall(r"\b\w{4,}\b", text.casefold().replace("ё", "е")))
        - _GENERIC_WORDS
    )


def _topic_words(text):
    # Loose inflection matching only for topical lore, not for ordinary chatter.
    words = {word[:4] if word.isalpha() else word for word in _anchors(text)}
    for tag, pattern in _TOPIC_GROUPS:
        if pattern.search(text):
            words.add(f"tag:{tag}")
    return words


def _pick_rows(rows, text, *, overview=False, limit=4):
    topic = _topic_words(text)
    scored = [(len(topic & _topic_words(row)), i, row) for i, row in enumerate(rows)]
    if overview:
        ranked = sorted(scored, key=lambda item: (-item[0], item[1]))
    else:
        ranked = sorted(scored, key=lambda item: (-item[0], -item[1]))
    return [
        row.strip() for score, _, row in ranked if row.strip() and (score or overview)
    ][:limit]


_OVERVIEW_REQUEST = re.compile(
    r"\b(?:расскажи|поясни|объясни|саммари)\b", re.I
)


def _is_point_question(text):
    return bool(PERSON_HARDWARE.search(text)) and not _OVERVIEW_REQUEST.search(text)


def _in_scope(repo, profile, chat_id, uid):
    target = profile["user_id"]
    return (
        target == uid
        or target in INITIAL_KENTS_PROFILES
        or (chat_id < 0 and repo.count_user_chat_messages(chat_id, target) > 0)
    )


def _person(repo, uid, chat_id, text, reply_user):
    tags = set(_TAG.findall(text.casefold()))
    if tags:
        if len(tags) != 1:
            return None
        tag = next(iter(tags))
        try:
            target = repo.find_user_by_username(tag, current_only=True)
        except AmbiguousUsername:
            return None
        if not target and tag in ALIASES:
            target = repo.get_user_profile(ALIASES[tag])
    else:
        aliases = {ALIASES[m[0].casefold()] for m in ALIAS_PATTERN.finditer(text)}
        if len(aliases) > 1:
            return None
        target_id = next(iter(aliases), None)
        if target_id is None and re.search(
            r"\b(?:про меня|обо мне|кто я)\b", text, re.I
        ):
            target_id = uid
        if target_id is None and re.search(
            r"\b(?:это кто|кто это|про него|про неё|про нее|за него)\b", text, re.I
        ):
            target_id = reply_user
        target = repo.get_user_profile(target_id) if target_id is not None else None
    return target if target and _in_scope(repo, target, chat_id, uid) else None


_BASE_PROFILE_MARKERS = {
    VITYA_UID: (
        VITYA_GPU_MODEL,
        VITYA_GPU_BOARD,
        VITYA_GPU_WATT,
        "i5-10400F",
        "Ryzen 7 5700X",
    ),
    233155465: ("i5-8300H", "GTX 1050"),
}


def _entry_field(entry, key, default=None):
    try:
        return entry[key]
    except (KeyError, IndexError, TypeError):
        return default


def _base_profile_rows(uid, entries):
    """Detect the built-in dossier even when an old DB stored older wording."""
    base = INITIAL_KENTS_PROFILES[uid]["notes"]

    def norm(value):
        return " ".join((value or "").split()).casefold().replace("ё", "е")

    base_norm = norm(base)
    base_tokens = set(re.findall(r"[a-zа-я0-9]{4,}", base_norm))
    markers = tuple(marker.casefold() for marker in _BASE_PROFILE_MARKERS.get(uid, ()))
    for entry in entries or ():
        content = _entry_field(entry, "content")
        if not isinstance(content, str):
            continue
        entry_norm = norm(content)
        if not entry_norm:
            continue
        if entry_norm == base_norm:
            return [base]
        if any(marker in entry_norm for marker in markers):
            return [base]
        if len(entry_norm) >= 60:
            tokens = set(re.findall(r"[a-zа-я0-9]{4,}", entry_norm))
            if len(tokens & base_tokens) >= max(3, len(base_tokens) // 5):
                return [base]
            if _entry_field(entry, "added_by") == 0:
                return [base]
    if not entries or len(entries) == 1:
        # Old schemas stored the single built-in dossier with legacy wording.
        return [base]
    return []


def _person_note(
    repo, profile, chat_id, uid, text, *, brief=False, about_author=False, overview=True
):
    name = profile["user_name"] or "Кент"
    if profile["user_id"] in INITIAL_KENTS_PROFILES:
        name = INITIAL_KENTS_PROFILES[profile["user_id"]]["user_name"]
    if (
        profile["user_id"] in INITIAL_KENTS_PROFILES
        and profile["user_id"] != uid
        and (
            chat_id >= 0
            or not repo.count_user_chat_messages(chat_id, profile["user_id"])
        )
    ):
        entries = repo.get_kent_fact_entries(profile["user_id"])
        rows = _base_profile_rows(profile["user_id"], entries)
        rows.extend(_CONFIRMED_STATIC_FACTS.get(profile["user_id"], ()))
    else:
        rows = (profile["persona_notes"] or "").splitlines()
    facts = _split_facts(rows)
    limit = 2 if brief else 5
    if not overview:
        limit = min(limit, 2)
    selected = _pick_rows(facts, text, overview=overview, limit=limit)
    if not selected and not overview:
        selected = ["по этому вопросу ничего не записано"]
    budget = 155 if brief else 1180
    parts = []
    for row in selected:
        if budget <= 0:
            break
        text_part = row[:budget].rsplit(" ", 1)[0] + "…" if len(row) > budget else row
        parts.append(text_part)
        budget -= len(text_part) + 2
    label = "Лор о собеседнике" if about_author else f"Лор о кенте {name}"
    if brief and about_author and parts:
        handle = profile["user_name"]
        display = profile["first_name"] or handle or "Кент"
        suffix = (
            f" (@{handle})"
            if handle and handle.casefold() != display.casefold()
            else ""
        )
        parts.insert(0, f"{display}{suffix}")
    if about_author and chat_id >= 0 and parts:
        parts.insert(0, "Это не Саня: Саня — ты")
    return f"{label}: " + "; ".join(parts) if parts else ""


def _identity_note(profile) -> str:
    """Neutral identity for private chats; do not leak their dossier anecdotes."""
    name = profile["first_name"] or profile["user_name"] or "Кент"
    if profile["user_id"] in INITIAL_KENTS_PROFILES:
        name = INITIAL_KENTS_PROFILES[profile["user_id"]]["user_name"]
    username = profile["user_name"]
    suffix = (
        f" (@{username})"
        if username and username.casefold() != name.casefold()
        else ""
    )
    return (
        f"Лор о собеседнике: {name}{suffix}. Это не Саня: Саня — ты. "
        "Зови по имени, без подхалимажа."
    )


_CLOSE_RELATION = re.compile(
    r"близк\w*|кореш\w*|мой\s+друг|дружбан\w*|можно\s+подкол\w*|"
    r"дружеск\w*\s+(?:стёб|стеб|подкол)\w*",
    re.I,
)
_NOT_CLOSE_RELATION = re.compile(
    r"\bне\s+(?:\w+\s+){0,2}(?:близк\w*|кореш\w*|друг\w*|дружбан\w*)",
    re.I,
)
_NO_BANTER = re.compile(
    r"\bбез\s+подкол\w*|\bне\s+подкалыв\w*|\bбез\s+чужих\s+мемов|"
    r"\bпокупател\w*",
    re.I,
)
_NO_BANTER_UIDS = frozenset({207620287})  # Колян/Nikolay: без подколов


def _relationship_note(profile) -> str:
    """Compact author relationship/tone for group chats; no dossier facts."""
    uid = profile["user_id"]
    notes_text = (profile["persona_notes"] or "").strip()
    if (
        uid in _NO_BANTER_UIDS
        or _NO_BANTER.search(notes_text)
        or _NOT_CLOSE_RELATION.search(notes_text)
    ):
        return ""
    known = uid in INITIAL_KENTS_PROFILES
    if not (known or _CLOSE_RELATION.search(notes_text)):
        return ""
    if known:
        name = INITIAL_KENTS_PROFILES[uid]["user_name"]
        if name == "Спермер":
            return ""
    else:
        name = profile["first_name"] or profile["user_name"] or "Кент"
    handle = profile["user_name"]
    suffix = (
        f" (@{handle})"
        if handle and handle.casefold() != name.casefold()
        else ""
    )
    return (
        f"Автор: {name}{suffix}. Отношения: близкий кент, "
        "дружеский стёб и ответный подкол допустимы. "
        "Это не Саня: Саня — ты. Досье автора не пересказывай."
    )


def _self_note(facts):
    return (
        "Со слов собеседника в этом чате (при расхождении верь ручному лору): "
        + "; ".join(f["fact_text"][:100] for f in facts[:4])
    )


def _identity_notes(repo, uid, chat_id, text):
    question = text.rstrip(" ?!.")
    if _SELF_IDENTITY.fullmatch(question):
        notes = []
        profile = repo.get_user_profile(uid)
        if profile:
            if note := _person_note(
                repo, profile, chat_id, uid, text, about_author=True
            ):
                notes.append(note)
        if facts := repo.get_self_facts(chat_id, uid, 4):
            notes.append(_self_note(facts))
        return notes

    match = _NAMED_IDENTITY.fullmatch(question)
    if not match:
        return None
    name = " ".join(match[1].strip(' «»"“”[]').split())
    if name.casefold() in {"ты", "вы"}:
        return None  # The user really asked about Sanya.
    if _TAG.fullmatch(name):
        profile = _person(repo, uid, chat_id, name, None)
    elif target_id := ALIASES.get(name.casefold()):
        profile = repo.get_user_profile(target_id)
    else:
        matches = repo.find_scoped_people_by_name(chat_id, uid, name)
        profile = matches[0] if len(matches) == 1 else None
    if profile:
        if note := _person_note(repo, profile, chat_id, uid, text):
            return [note]
    return []


def _collect(
    repo,
    uid,
    chat_id,
    text,
    include_kents,
    reply_user=None,
    include_notes=True,
    *,
    lore_level=1,
):
    if not include_notes:
        return [], False
    try:
        lore_level = int(lore_level)
    except (TypeError, ValueError):
        lore_level = 1
    lore_level = min(3, max(0, lore_level))
    # A leading call addresses the bot; the same word after "кто такой" is a subject.
    text = _LEADING_CALL.sub("", text.lstrip(" ,:—–-\t"), count=1)
    if include_kents:
        identity = _identity_notes(repo, uid, chat_id, text)
        if identity is not None:
            return identity, True
    notes = []
    lore_question = False
    named = bool(ALIAS_PATTERN.search(text) or _TAG.search(text))
    direct = bool(
        PERSON_QUESTION.search(text)
        or SHORT_TOPIC.search(text)
        or (
            named
            and PERSON_HARDWARE.search(text)
            and ("?" in text or QUESTION_CUE.search(text))
            and not ADVICE_REQUEST.search(text)
        )
    )
    meme_question = bool(include_kents and EXPLICIT_MEME.search(text))
    if include_kents and KENTS_QUESTION.search(text):
        people = [p for p in repo.get_all_kents() if _in_scope(repo, p, chat_id, uid)][
            :8
        ]
        notes.extend(
            note
            for p in people
            if (note := _person_note(repo, p, chat_id, uid, text, brief=True))
        )
        lore_question = True
    elif include_kents and direct:
        target = _person(repo, uid, chat_id, text, reply_user)
        if target:
            if note := _person_note(
                repo,
                target,
                chat_id,
                uid,
                text,
                overview=not _is_point_question(text),
            ):
                notes.append(note)
            lore_question = True
        elif named:
            lore_question = True
    if include_kents and not any(note.startswith("Лор о ") for note in notes):
        get_profile = getattr(repo, "get_user_profile", None)
        profile = get_profile(uid) if get_profile else None
        if profile:
            if chat_id >= 0:
                note = _person_note(
                    repo, profile, chat_id, uid, text, brief=True, about_author=True
                )
                if not note:
                    note = _identity_note(profile)
            else:
                note = _relationship_note(profile)
            if note:
                notes.insert(0, note)
    anchors = _anchors(text)

    def relevant(note):
        return bool(anchors & _anchors(note))

    overview = bool(include_kents and CHAT_QUESTION.search(text))
    lore_question |= overview or meme_question
    chat = (
        repo.get_chat_profile(chat_id)
        if lore_level or (include_kents and (direct or overview or meme_question))
        else None
    )
    if chat and chat["chat_lore"]:
        if include_kents and (direct or overview or meme_question):
            relevant_lines = _pick_rows(
                chat["chat_lore"].splitlines(), text, overview=overview
            )
            lore_question |= bool(relevant_lines)
        elif lore_level:
            relevant_lines = [
                part
                for part in re.split(r"\n+|(?<=[.!?])\s+", chat["chat_lore"])
                if relevant(part)
            ]
        else:
            relevant_lines = []
        if relevant_lines:
            budget = 850 if lore_question else (0, 400, 550, 700)[lore_level]
            notes.append(f"Лор конфы: {' '.join(relevant_lines)[:budget]}")
    self_facts = repo.get_self_facts(chat_id, uid, 40)
    own_question = re.search(
        r"\b(?:про меня|обо мне|что я (?:люблю|не люблю|ненавижу|предпочитаю)|"
        r"како[йея] у меня|что у меня|чем я пользуюсь|во что я играю)\b",
        text,
        re.I,
    )
    topic = _topic_words(text)
    if not text or own_question:
        if own_question and re.search(
            r"\b(?:люблю|ненавижу|предпочитаю)\b", text, re.I
        ):
            self_facts = [f for f in self_facts if ":preference:" in f["fact_key"]]
        self_facts = sorted(
            self_facts, key=lambda f: not bool(topic & _topic_words(f["fact_text"]))
        )
        lore_question |= bool(include_kents and own_question)
    else:
        self_facts = [f for f in self_facts if relevant(f["fact_text"])]
    if self_facts:
        notes.append(_self_note(self_facts))
    return notes, lore_question


async def dialogue_notes(
    db: Database,
    message: Message,
    text: str,
    *,
    include_kents: bool,
    include_notes: bool = True,
    lore_level: int = 1,
):
    author = getattr(message.reply_to_message, "from_user", None)
    reply_user = author.id if author and not getattr(author, "is_bot", False) else None
    return await db.run(
        _collect,
        message.from_user.id,
        message.chat.id,
        text,
        include_kents,
        reply_user,
        include_notes,
        lore_level=lore_level,
    )
