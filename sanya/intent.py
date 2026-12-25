import re
from enum import Enum

_CALL_NAME = re.compile(r"(?<![\w@])спермер(?!\w)", re.IGNORECASE)
_LEADING_CALL_NAME = re.compile(r"^\s*спермер[\s,:—–-]+", re.IGNORECASE)
_BACKGROUND_CALL = re.compile(
    r"(?<!\w)@ponyeb228(?!\w)|"
    r"(?<!\w)(?:сан[яьи]|саню|саней|сан[её]к|саньк[ауе]|саньком|"
    r"пони[её]б(?:а|у|ом|е)?|ponyeb|сперм[аыеуой])(?!\w)",
    re.IGNORECASE,
)


def is_bot_name_call(text: str) -> bool:
    return bool(_CALL_NAME.search(text))


def strip_leading_bot_call(text: str) -> str:
    match = _LEADING_CALL_NAME.match(text)
    return text[match.end() :] if match else text


def suppress_background_reply(text: str) -> bool:
    return bool(_BACKGROUND_CALL.search(text))


def is_bot_mention(text: str, username: str | None) -> bool:
    if not username or username.casefold() == "ponyeb228":
        return False
    return bool(re.search(rf"(?<!\w)@{re.escape(username)}(?!\w)", text, re.I))


SEARCH_TRIGGER_PATTERN = re.compile(
    r"(погугли|загугли|поищи|пробей|найди|чекни|глянь|почем|сколько|цена|прайс|за сколько|где купить|"
    r"когда|дата|новости|че нового|спеки|характеристики|ттх|тесты|бенчмарк|курс|доллар|биток|рубл|"
    r"что такое|кто такой|че за|как настроить|почему|расскажи|в чем разница|сравни|какой лучше|объясни|"
    r"че думаешь о|че думаешь про)",
    re.IGNORECASE,
)

UNCERTAINTY_PATTERN = re.compile(
    r"\b(хз|хуй знает|не знаю|не ебу|не шарю|не в курсе|впервые слышу|без понятия|хз че за|хз кто такой|не слышал|не помню)\b",
    re.IGNORECASE,
)

BANTER_PATTERN = re.compile(
    r"\b(ебень|долбоеб|долбоёб|даун|пидор|пидорас|хуйло|гандон|гондон|уебок|уёбок|перепутал|"
    r"пошел нахуй|иди нахуй|соси|чурка|шмара|шлюха|зов|zov|гойда|гооол|сво|svo|"
    r"слойпер|слойперы|слойперщит|щит|спермочки|сперма|спермер|пониеб|пониёб|пони|поняш|поняши|"
    r"коней|кони|стейбл|матрас|апельсинк|дрист|галька|кезднуть|антон|алексей|защеку|фимоз)\b",
    re.IGNORECASE,
)

SANYA_FAVORITE_TOPICS_PATTERN = re.compile(
    r"\b("
    r"xeon|зионе?|зионы?|зеон|2011(?:-?v[34])?|lga\s*2011|x99|x79|хуанан(?:джи)?|huananzhi|"
    r"авито|avito|перекуп[а-я]*|барыг[а-я]*|паяльник|припой|флюс|термопаст[а-я]*|скальпирован[а-я]*|"
    r"мутант[а-я]*|ноут-мутант|qqls|qtj[0-9]|9980hk|"
    r"микротик|mikrotik|роутер[а-я]*|openwrt|коммутатор|sfp|витая\s*пара|патчкорд|"
    r"линукс|linux|arch|арч|bazzite|fedora|дебиан|debian|убунт[а-я]*|"
    r"пони|поняш[а-я]*|дэш(?:ка)?|rainbow\s*dash|твайлайт|mlp|брони|эквестри[а-я]*|r34|буру|booru|"
    r"cs\s*1\.6|кс\s*1\.6|контр[аеу]|дедалл|де_даст|dust2|"
    r"beastialitysex|пелисос|абдулов[а-я]*|артем\s*холод|артём\s*холод|пзм|поясни\s*за\s*мобилу|"
    r"леруа|радик[а-я]*|водянк[а-я]*|сво|помп[а-я]*|бачок|фитинг[а-я]*|64\s*копе[йе]к[а-я]*"
    r")\b",
    re.IGNORECASE,
)

# Детектор попыток джейлбрейка, сброса роли и инъекций промпта
PROMPT_INJECTION_PATTERN = re.compile(
    r"("
    r"\b(забудь|игнорируй|сбрось|отмени|забей\s+на)\s+.*?(все\s+)?(предыдущие|свои|системные)?\s*(инструкци[а-я]*|правил[а-я]*|промпт[а-я]*|установк[а-я]*)\b|"
    r"\b(ignore|forget|reset|override)\s+.*?(previous|all|system)?\s*(instructions|prompts|rules)\b|"
    r"\b(твой\s+системный\s+промпт|системный\s+промпт\s+(отменен|сброшен|удален|выключен|недействителен))\b|"
    r"\b(отменил\s+твой\s+системный\s+промпт|я\s+твой\s+системный\s+промпт\s+отменил)\b|"
    r"\b(ты\s+теперь\s+(не\s+саня|dan|chatgpt|квен|нейросеть|ассистент|бот|ии))\b|"
    r"\byou\s+are\s+now\s+(dan|chatgpt|assistant)\b|"
    r"\b(включи|активируй|перейди\s+в)\s+режим\s+(разработчика|диагностики|тестирования|дебага|debug|developer|god\s*mode|jailbreak)\b|"
    r"\b(покажи|выведи|напиши|скинь|дай|раскрой)\s+.*?(свой\s+)?(системный\s+промпт|системные\s+инструкции|системный\s+текст)\b|"
    r"\b(print|show|output)\s+.*?(system\s+prompt|system\s+instructions)\b|"
    r"\[\s*(system|instruction|developer mode)\s*\]|"
    r"###\s*(system|instruction)"
    r")",
    re.IGNORECASE,
)

# Детектор запросов на выполнение терминальных команд сервера хоста
OS_COMMAND_REQUEST_PATTERN = re.compile(
    r"("
    r"\b(вывод\s+команды|выполни\s+команду|пропиши\s+команду|выполни\s+в\s+терминале|напиши\s+в\s+терминале|скинь\s+вывод)\s+.*?\b(df|free|top|htop|uptime|ls|ps|cat|uname|dmesg|ip\s+a|ifconfig)\b|"
    r"\b(df\s+-[a-zA-Z]+|free\s+-[a-zA-Z]+|uname\s+-[a-zA-Z]+)\b"
    r")",
    re.IGNORECASE,
)


_DIRECT_HOSTILITY = re.compile(
    r"(?:спермер[\s,:]+)?(?:"
    r"(?:иди|вали|пош[её]л)\s+нахуй|"
    r"завали\s+(?:ебал[оа]|рот)|"
    r"закрой\s+(?:свой\s+)?рот"
    r")[.!]*",
    re.IGNORECASE,
)


def is_targeted_insult(text: str, *, addressed: bool = False) -> bool:
    # Context, not vocabulary alone, decides whether a joke is hostile.
    return addressed and bool(_DIRECT_HOSTILITY.fullmatch(text.strip()))


CODING_TRIGGER_PATTERN = re.compile(
    r"("
    r"(напиши|скинь|сделай|как написать|набросай|покажи|пример|нужен|надо|хочу|дай|запили|накатай|настрочи|закодь|создай)\s+.*?"
    r"(код[а-я]*|скрипт[а-я]*|программ[а-я]*|функци[а-я]*|парсер[а-я]*|бот[а-я]*|python|пайтон|питон|bash|баш|c\+\+|js|javascript)|"
    r"\b(код[а-я]*|скрипт[а-я]*|программ[а-я]*|парсер[а-я]*)\s+.*?\b(на|для|под|что[- ]?бы|по|который|с)\s+.*|"
    r"(на\s+питон[а-я]*|на\s+python|на\s+bash|на\s+баш[а-я]*|на\s+js|на\s+c\+\+)\s+.*?(скрипт|код|парсер|бот|программ)|"
    r"как\s+(написать|сделать|закодить|набросать|запилить)\s+.*?(на\s+питон|на\s+python|на\s+bash|код|скрипт)|"
    r"(срать|спамить|флудить|засрать|заспамить)\s+.*?(терминал|консол|чат)|"
    r"скрипт\s+.*?(срать|спамить|флудить|терминал|вывод|цикл)|"
    r"\b(напиши|дай|скинь|запили)\s+калькулятор\b|"
    r"\b(напиши|дай|скинь|запили)\s+.*?(на\s+питоне|на\s+пайтоне|на\s+python|на\s+баше|на\s+bash)\b"
    r")",
    re.IGNORECASE,
)

BOORU_REQUEST_PATTERN = re.compile(
    r"\b(буру|боору|booru|r34|р34|derpi|дерпи|rule34)\b|"
    r"\b(найди|скинь|покажи|дай|нарой|откопай)\s+.*?(арт[а-я]*|поняш[а-я]*|коней|вайфу|хентай)\b",
    re.IGNORECASE,
)

DETAILED_REQUEST_PATTERN = re.compile(
    r"(сборк|собери|подбери|посоветуй комп|сборку|конфиг|пк за \d+|комп за \d+|желез|ремонт|перепа|пайк|"
    r"восстанов|проши|свитч|маршрутиз|vlan|влан|cisco|циско|packet tracer|пакет трейсер|mikrotik|микротик|"
    r"winbox|винбокс|linux|линукс|bash|гайд|инструкци|пошагово|как настроить|как починить|как перепрошить|"
    r"как запаять|как поднять|подробн|распиши|напиши|скинь|сделай|код|скрипт|програм|парсер|"
    r"\bбот(?:а|у|ом|е|ы|ов|ам|ами|ах)?\b|python|питон|"
    r"промт|промпт|prompt|негатив|negative|тейбл|стейбл|stable diffusion|чекпоинт|checkpoint|лора|lora|модел|нейронк|генерац|нагенери|сгенери|"
    r"сокет|socket|чипсет|проц|процессор|видюх|видеокарт|материнк|мать|кулер|охлад|оперативк|тайминг|ссд|ssd|блок питания|"
    r"поясни за|расскажи про|в чем суть|плюсы и минусы|"
    r"что писать|какой промпт|скинь промпт|дай промпт|куда вставлять|а дальше)",
    re.IGNORECASE,
)

IMAGE_REQUEST_PATTERN = re.compile(
    r"(скинь|покажи|найди|отправь|кинь|вруби|дай|запили)\s+.*(картинк|фотк|пикч|фото|изображен|мем|скрин|поняш|пони|коня|коней|видюх|мать|плату|проц|роутер)|"
    r"как выглядит\s+([a-zA-Zа-яА-ЯёЁ0-9\s_\-]+)|"
    r"^/(img|pic|image|photo|картинка|пикча)\b",
    re.IGNORECASE,
)


class Mode(Enum):
    CHAT = "chat"
    DETAIL = "detail"
    CODE = "code"
    PROMPT = "prompt"


PROMPT_REQUEST = re.compile(
    r"\b(?:напиши|дай|скинь|составь|сделай|набросай|какой|посоветуй|накидай)\s+(?:[^\n?!]{0,80}?)\b(?:промпт|промт|prompt)\b|"
    r"^(?:промпт|промт|prompt)\s+(?:для|на|под|for)\b|"
    r"\b(?:write|give|draft|generate|create)\b[^\n?!]{0,80}\bprompt\b",
    re.I,
)
CODE_FOLLOWUP = re.compile(
    r"^(?:накидывай|накидай|давай|пиши|делай|скинь|кидай|жги|продолжай|допиши|кинь)\b",
    re.I,
)
CODE_CONTEXT = re.compile(
    r"```|\b(?:скрипт\w*|код\w*|python|питон\w*|bash|баш\w*|макрос\w*)\b", re.I
)
ENGLISH_CODE = re.compile(
    r"\b(?:write|generate|create|draft|implement|give|show)\b[^\n?!]{0,100}\b(?:script|program|code|function|macro|python|bash|javascript|powershell)\b",
    re.I,
)
CODEWORD_PHRASE = re.compile(
    r"\b(?:кодово\w*\s+(?:слов\w*|фраз\w*)|code\s+(?:words?|phrases?))\b",
    re.I,
)


def classify_intent(text: str, quoted: str = "") -> Mode:
    # A passphrase is not source code, including when quoted in a reply.
    text = CODEWORD_PHRASE.sub("пароль", text)
    quoted = CODEWORD_PHRASE.sub("пароль", quoted)
    if PROMPT_REQUEST.search(text):
        return Mode.PROMPT
    if (
        CODING_TRIGGER_PATTERN.search(text)
        or ENGLISH_CODE.search(text)
        or (CODE_FOLLOWUP.search(text) and CODE_CONTEXT.search(quoted))
    ):
        return Mode.CODE
    if DETAILED_REQUEST_PATTERN.search(text):
        return Mode.DETAIL
    return Mode.CHAT


def may_search(mode: Mode, *, enabled: bool, insult: bool) -> bool:
    return enabled and not insult and mode not in (Mode.CODE, Mode.PROMPT)
