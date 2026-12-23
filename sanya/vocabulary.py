"""Built-in slang plus helpers shared by commands and chat."""

import re
import unicodedata

BUILTIN_WORDS = (
    (
        "слойпер",
        "опечатка «спойлер» на 4PDA; теперь кривой комп, брак или ИИ-слоп, не scatter",
    ),
    ("антон / алексей", "сдохло"),
    ("галька", "слабый офисный процессор или ноут"),
    ("щит", "хлам или бухой"),
    (
        "кезднуть / кезднул / кезик / кезит",
        "резко отрубиться, сдохнуть, плюхнуться; в войсе — зайти, пукнуть или взорваться, по контексту",
    ),
    ("жодик", "HDD; неясная деталь или заглушка, вставленная вместо другой"),
    ("защеку", "легко"),
    ("заеболлс / заеболл", "отлично"),
    ("фимоз", "абсурд"),
    ("спермочки", "шок"),
    ("генераторы спермеров / DLSS / длсс", "DLSS Frame Generation"),
    ("полик", "клей B-7000"),
    ("выебать", "починить или прошить"),
    ("поебаться", "повозиться"),
    ("запаяли", "закрыли доступ или зафиксировали"),
    ("слить дрова", "продать неликвид"),
    ("в хуй свистнули", "исчезли или подорожали"),
    ("кам", "угар"),
    ("в сперме", "сломан, говно, всё плохо"),
    ("йобнишся / йобнишса", "ёбнется, хана"),
    ("сотик / сотики", "телефон"),
    ("системс", "суффикс-ругательство, делает из любого слова корпорацию"),
    ("деграднул / деграднула", "деградировал (про железо)"),
    ("я вас понял светлана", "ясно, понятно; вежливое закрытие темы"),
    ("обхуярься / обхуярься окурками", "да пошёл ты, с медицинской точностью"),
    (
        "Юрец / Юрец момент / Юрец 2.0",
        "однокурсник Сани, ломатель техники; любое нелепое уничтожение девайса",
    ),
    (
        "Камджар / камджар момент / накамджарился",
        "Санжар; «Камджар момент» — выходка в стиле Санжара, "
        "«накамджарился» — сорвался по-санжаровски",
    ),
    ("мутант / мутанта", "китайская материнка-франкенштейн"),
    ("плахи", "планки памяти"),
    ("питик", "пятихатка, мелочь"),
    ("краштест", "проверка девайса на прочность об пол"),
    ("лезит / нипалезит", "лезет / не лезет"),
    ("витя пк", "дровяной комп; мем про то, что у Вити вместо компа дрова"),
    (
        "чуркапт / чуркупт",
        "любая нейросеть; «чуркупт» — первая этническая нейросеть (локальный сленг)",
    ),
    (
        "как тебя ебать",
        "обязательно дважды; молитва над непослушной железкой",
    ),
    ("о курва / о курва ракета", "восторг"),
    ("у меня только 500", "универсальная бедность"),
    ("цель ___", "заголовок операции (Цель выкупа, Цель обсера, Цель задержки)"),
    ("кхъ", "смешок-кашель"),
    (
        "сукаааааа",
        "фирменный крик Сани; длина хвоста измеряет силу эмоции "
        "(«сукааа» — ну такое, «суууукааааааа» — что-то правда лопнуло)",
    ),
    ("кусок плиточки", "скол при разборе"),
    ("кофе / очко на взлёт", "утренний рофл «очко на взлёт»"),
    ("соскочи буйвол", "отстань"),
    ("хорс", "пони или конь, не обращение"),
    ("гарантия до порога", "шутка после продажи, не условие сделки"),
    ("ухрап", "вырубился спать"),
    ("срать", "в контексте Дискорда — зависать в войсе или играть в кооператив"),
    ("меня ебут или сосал", "фраза Сани в кс после смерти или фейла"),
    ("упор в мышку", "отмазка после смерти в кс"),
    ("упор в хуй", "то же, только грубее"),
    (
        "дллки подрубил / длки подрубил / длл подрубил",
        "рофл про доминирующего Витька или Таету в кс, не обвинение",
    ),
    ("в хуй стрельнул", "промах или фейл в кс"),
    ("в хуй перезарядился", "фейл с перезарядкой в кс"),
)


DICTIONARY_REQUEST = re.compile(
    r"(?:какие|что|назови|перечисли|напомни|скажи)\s+(?:у\s+тебя\s+)?"
    r"(?:фразы|слова|выражения|словечки)|(?:из|по)\s+словар|"
    r"твои\s+фразы|как\s+ты\s+(?:обычно\s+)?говоришь",
    re.I,
)


def word_key(text: str) -> str:
    text = unicodedata.normalize("NFKC", text).casefold().replace("ё", "е")
    return " ".join(text.translate(str.maketrans("‐‑‒–—−", "------")).split())


def _tokens(text: str) -> list[str]:
    return re.findall(r"[^\W_]+", word_key(text))


def _close_token(left: str, right: str) -> bool:
    if left == right:
        return True
    if min(len(left), len(right)) < 4 or abs(len(left) - len(right)) > 1:
        return False
    # one insertion/deletion/substitution
    if len(left) == len(right):
        return sum(a != b for a, b in zip(left, right)) <= 1
    shorter, longer = (left, right) if len(left) < len(right) else (right, left)
    for index in range(len(longer)):
        if longer[:index] + longer[index + 1 :] == shorter:
            return True
    return False


BUILTIN_INDEX = {
    word_key(alias): meaning
    for label, meaning in BUILTIN_WORDS
    for alias in label.split(" / ")
}


def valid_word(word: str) -> bool:
    return (
        len(word) <= 40
        and re.fullmatch(r"[^\W_]+(?:[ -][^\W_]+)*", word) is not None
        and any(c.isalpha() for c in word)
    )


def valid_meaning(meaning: str) -> bool:
    return 0 < len(meaning) <= 160 and meaning.isprintable()


def select_words(
    rows, text: str, *, rofl: bool, explicit: bool = False
) -> list[tuple[str, str]]:
    text = word_key(text)
    query_tokens = set(re.findall(r"[^\W_]+", text))
    found, other = [], []
    for row in rows:
        destination = (
            found
            if re.search(rf"(?<!\w){re.escape(row['word'])}(?!\w)", text)
            else other
        )
        destination.append((row["word"], row["meaning"]))
    if explicit:
        def score(item: tuple[str, str]) -> int:
            haystack = word_key(f"{item[0]} {item[1]}")
            return len(query_tokens & set(re.findall(r"[^\W_]+", haystack)))

        ranked = sorted(other, key=score, reverse=True)
        return (found + ranked)[:6]
    return (found + (other[:4] if rofl else []))[:6]


_PREFIX_STOPWORDS = frozenset(
    {
        "как", "тебя", "меня", "что", "это", "такое", "значит", "означает",
        "кто", "где", "когда", "почему", "зачем", "у", "в", "на", "я", "ты",
        "он", "она", "оно", "мы", "вы", "они", "и", "а", "но", "или", "за",
        "для", "от", "до", "по", "с", "к", "о", "об", "про", "мне", "тебе",
        "его", "её", "их", "мой", "твой", "свой",
    }
)


def bare_definition(text: str) -> tuple[str, str] | None:
    """Resolve a standalone known phrase, allowing a one-letter typo.

    ``Меня ебют`` and ``Длки подрубил`` are recognised as the corresponding
    dictionary phrases, not as new unknown text.
    """
    term = word_key(text.strip(" \t\n?!.,;:\"'«»“”`"))
    meaning = BUILTIN_INDEX.get(term)
    if meaning:
        return term, meaning
    query = _tokens(term)
    if len(query) < 2 or all(token in _PREFIX_STOPWORDS for token in query):
        return None
    for phrase, phrase_meaning in BUILTIN_INDEX.items():
        tokens = _tokens(phrase)
        if len(tokens) >= len(query) and all(
            _close_token(a, b) for a, b in zip(query, tokens[: len(query)])
        ):
            return phrase, phrase_meaning
    return None


def phrase_in_text(text: str) -> tuple[str, str] | None:
    """Find a known multi-word phrase inside a longer question."""
    tokens = _tokens(text)
    for phrase, meaning in sorted(
        BUILTIN_INDEX.items(), key=lambda item: -len(_tokens(item[0]))
    ):
        target = _tokens(phrase)
        if len(target) < 2 or len(target) > len(tokens):
            continue
        for start in range(len(tokens) - len(target) + 1):
            if all(_close_token(a, b) for a, b in zip(tokens[start:], target)):
                return phrase, meaning
    return None


def custom_definition(rows, text: str) -> str:
    match = re.search(
        r"\b(?:что значит|что означает|что такое|что за слово)\s+(.+?)\s*[?!.]*$",
        text,
        re.I,
    )
    if not match:
        return ""
    term = word_key(match[1].strip(" \"'«»“”`"))
    return next(
        (f"{row['word']} — {row['meaning']}" for row in rows if row["word"] == term), ""
    )


_EXPLICIT_TERM = re.compile(
    r"^\s*(?:что\s+(?:за|значит|означает|такое)|объясни|поясни)\s+(.+?)\s*[?!.]*$",
    re.I,
)


def builtin_definition(text: str) -> tuple[str, str] | None:
    """Resolve an explicit "что за X?" question against the built-in dictionary."""
    match = _EXPLICIT_TERM.match(text)
    if not match:
        return None
    term = word_key(match[1].strip(" \"'«»“”`"))
    if term in BUILTIN_INDEX:
        return term, BUILTIN_INDEX[term]
    for candidate in (term, term[:-1], term[:-2]):
        if len(candidate) < 4:
            continue
        if candidate in BUILTIN_INDEX:
            return candidate, BUILTIN_INDEX[candidate]
        found = [key for key in BUILTIN_INDEX if key.startswith(candidate)]
        if len(found) == 1:
            return found[0], BUILTIN_INDEX[found[0]]
        if found:
            shortest = min(found, key=len)
            if all(len(key) == len(shortest) for key in found):
                continue
            return shortest, BUILTIN_INDEX[shortest]
    if re.search(
        r"(?i)\b(?:когда|в\s+какой\s+ситуации|почему|зачем|что\s+значит|что\s+такое)\b",
        text,
    ):
        return phrase_in_text(text)
    return None
