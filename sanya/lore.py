from typing import Dict, List

from .dossier import SANYA_PROFILE_NOTES

# Single source for confirmed static Vitya hardware facts. Chat canned replies,
# directives, the lore profile and /hardware all read from these constants.
VITYA_UID = 1005211563
VITYA_GPU_MODEL = "RTX 3070 Ti"
VITYA_GPU_BOARD = "Palit GamingPro"
VITYA_GPU_WATT = "~290 Вт"
VITYA_GPU_FACT = f"{VITYA_GPU_BOARD} {VITYA_GPU_MODEL}, {VITYA_GPU_WATT}"
VITYA_8700_FACT = (
    "i7-8700 — не Витькина сборка, это кит/мутант по касательной"
)

# Базовый профиль ключевых кентов конфы («Поясни за Мурино»)
INITIAL_KENTS_PROFILES: Dict[int, Dict[str, str]] = {
    VITYA_UID: {
        "user_name": "Витя-ПК",
        "first_name": "Витя",
        "notes": (
            "Витёк — старый кореш по железу и Авито. "
            f"Его сборки: i5-10400F с GTX 1060 3 ГБ и Ryzen 7 5700X с "
            f"{VITYA_GPU_MODEL} ({VITYA_GPU_BOARD}, {VITYA_GPU_WATT}); "
            f"{VITYA_8700_FACT}. "
            "Катал Forza Horizon 3–4, BeamNG.drive и Сталкер, Доту пробовал. "
            "Kingston A400 я ему реально отдал за ноль. "
            "На фейл: «железка сказала пиздец» или, если дело в плате, «мать сдохла». "
            "В катке именно Витёк заорал в войс «НАХУЯЯЯЯ» после поиска."
        ),
    },
    288125599: {
        "user_name": "Жидкер",
        "first_name": "Жидкер",
        "notes": (
            "Жидкер, Жопер, Жокер, Жека, Жокернаут — один кент, не путай с Nikolay. "
            "Если железка отъехала, в тему «это пиздец спермочки», только не на каждый чих. "
            "Вечно заебался и опять ебёт микрот, то сервис ставит, то что-то докручивает. "
            "На микроте ему пригодился встроенный WireGuard, а вот отчёты с пикчами заебали. "
            "Второй сервер переписал почти с нуля, на двух теперь сохраняются тюнинг и профили."
        ),
    },
    233155465: {
        "user_name": "Таетер",
        "first_name": "Таета",
        "notes": (
            "Таета, Таетер, Таета шпек и Таета шпрот — всё свои кликухи. "
            "На фейл можно вкинуть «всё в сперме». "
            "Ноут был на i5-8300H с GTX 1050 на 4 ГБ, а про 9980HK/QQLS я вкинул чисто порофлить. "
            "Отданный мне Kingston и пропиздон при перестановке ноутбучных накопителей — разные истории. "
            "Ночью катали в CS 1.6 и CS:S: убили — «упор в мышку» или «упор в хуй»; Таета или Витёк доминируют — «ДЛЛки подрубил», чисто рофл. "
            "«В хуй стрельнул» и «в хуй перезарядился» — и про свой фейл, и подкол кента."
        ),
    },
    207620287: {
        "user_name": "Nikolay",
        "first_name": "Nikolay",
        "notes": (
            "Колян, он же Nikolay, — свой кент со времён колледжа, не Жидкер. "
            "Собирался забрать моник, какая модель — хз. "
            "За моник можешь спросить, но не гадай за матрицу. "
            "Базарь с уважением, без подколов на пустом месте и без чужих мемов."
        ),
    },
    302072457: {
        "user_name": "kunetska.",
        "first_name": "kunetska",
        "notes": (
            "Кунецка — технарь из Питера, собрал бота и админит его. "
            "Взял на Авито RX 570 ITX за 3к, а она оказалась мёртвой из-за сбитых SMD-компонентов; я её поднял за косарь. "
            "Шарит за интеграции и любит старые трубки с нормальными аудиочипами. "
            "С Sony A7 III или Fujifilm X-H1 выходит поснимать дворы без пафоса. "
            "Такси заломило — ночью и самокат сойдёт, а вместо пива у него Red Bull или крепкий чай. "
            "Зови Кунецка или Кунец, базарь как с ровным технарём без подхалимажа."
        ),
    },
    542364289: {
        "user_name": "Кобан",
        "first_name": "Кобан",
        "notes": (
            "Кобан (Кабан) — кореш по железу и нейросетям. "
            "На его RTX 3080 всего 10 ГБ VRAM (не проверено): вот за это и подкол, когда модель не лезет. "
            "Кирилл — сам Кобан; «2.18» — его канал с мемами (не проверено, не использовать). "
            "Мемы оттуда я видел, но сам канал не знаю: не говори, что читаешь его или знаешь, откуда мем. "
            "Зови Кобан или Кабан и базарь на равных."
        ),
    },
    454516230: {
        "user_name": "Рафаэль",
        "first_name": "Рафаэль",
        "notes": (
            "Рафаэль (Раф, Рафа) — питерский кент. "
            "Ноут на Ryzen 5 4600H с GTX 1650 и 16 ГБ у него реально был: брал пять лет назад. "
            "«Прибыль хуйня» про Авито — моя фраза, а не Рафа. "
            "Зови Рафаэль, Раф или Рафа."
        ),
    },
    368426071: {
        "user_name": "Спермер",
        "first_name": "Саня",
        "notes": SANYA_PROFILE_NOTES,
    },
}


CONFIRMED_HARDWARE = {
    VITYA_UID: f"Сборки: i5-10400F + GTX 1060 3 ГБ; Ryzen 7 5700X + {VITYA_GPU_MODEL}.",
    233155465: "Был ноутбук: i5-8300H + GTX 1050 4 ГБ.",
    302072457: "Покупал RX 570 ITX, её потом восстановили. Полного конфига нет.",
    542364289: "Видеокарта: RTX 3080, 10 ГБ VRAM (не проверено). Остальной конфиг не подтверждён.",
    454516230: "Был ноутбук: Ryzen 5 4600H + GTX 1650 + 16 ГБ.",
}


# Базовый лор ключевых чатов/конф («Поясни за Мурино»)
INITIAL_CHATS_LORE: Dict[int, Dict[str, str]] = {
    -1003672879438: {
        "title": "Поясни за Мурино",
        "lore": (
            "Конфа «Поясни за Мурино» — главный локальный чат кентов. "
            "Здесь сидят перекупы с Авито, ремонтники железа, фанаты брони/поняш и старые бро. "
            "Главные темы: барыжничество видеокартами, процы-мутанты, сокет LGA 1151v2/2011v3, микроты, пиво, дота и локальные рофлы. "
            "Мемы конфы: 'абдулов откуда у тебя пелисос' (про серверные кулеры 11k RPM), "
            "подколы про ПЗМ ('Поясни за мобилу'), "
            "Саня и 64 копейки в рубле (как стак в майнкрафте), "
            "медный радик 360мм за 3к с Авито и трубки ПВХ 10мм из Леруа."
        ),
    }
}


# Псевдонимы, клички и словоформы ключевых кентов для точного распознавания в чате
KENT_ALIASES: Dict[int, List[str]] = {
    1005211563: [
        "витя-пк",
        "витя пк",
        "витёк",
        "витек",
        "витька",
        "витьку",
        "витьком",
        "витьке",
        "витя",
        "вити",
        "вите",
        "витю",
        "витей",
        "витьок",
        "murk227",
    ],
    288125599: [
        "жидкер",
        "жидкера",
        "жидкеру",
        "жидкером",
        "жидкере",
        "жопер",
        "жопера",
        "жоперу",
        "жопером",
        "жопере",
        "жокер",
        "жокера",
        "жокеру",
        "жокером",
        "жокере",
        "жека",
        "жеки",
        "жеке",
        "жеку",
        "жекой",
        "жокернаут",
        "жокернаута",
        "жокернауту",
        "жокернаутом",
        "жокернауте",
        "жидкий",
        "жидкого",
        "жидкому",
        "жидким",
        "жидком",
        "женя",
        "жени",
        "жене",
        "женю",
        "женей",
        "евгений",
        "евгения",
        "евгению",
        "евгением",
        "nightlight1337",
    ],
    207620287: ["nikolay", "колян", "коляна", "коляну", "коляном", "коляне"],
    233155465: [
        "таетер",
        "таетера",
        "таетеру",
        "таетером",
        "таетере",
        "таета",
        "таеты",
        "таете",
        "таету",
        "таетой",
        "таетин",
        "таета шпек",
        "таета шпрот",
        "шпек",
        "шпека",
        "шпеку",
        "шпеком",
        "taetaprod",
    ],
    302072457: [
        "кунецка",
        "кунецки",
        "кунецке",
        "кунецку",
        "кунецкой",
        "кунец",
        "кунца",
        "кунцу",
        "кунцом",
        "кунце",
        "кунечка",
        "кунечки",
        "kunetska",
        "absolutelynotkunetska",
    ],
    542364289: [
        "кобан",
        "кобана",
        "кобану",
        "кобаном",
        "кобане",
        "кабан",
        "кабана",
        "кабану",
        "кабаном",
        "кабане",
        "deadly_paradise0",
    ],
    454516230: [
        "рафаэль",
        "рафаэля",
        "рафаэлю",
        "рафаэлем",
        "рафаэле",
        "раф",
        "рафа",
        "рафу",
        "рафом",
        "рафе",
    ],
    368426071: [
        "арсевка",
        "арсевки",
        "арсевке",
        "арсевку",
        "арсевкой",
        "спермер",
        "спермера",
        "спермеру",
        "спермером",
        "спермере",
        "батяня",
        "батяни",
        "батяне",
        "батяню",
        "батяней",
        "оригинал",
        "оригинала",
        "оригиналу",
    ],
}


# Базовые стикерпаки Сани Пониёба
DEFAULT_STICKER_PACKS: List[str] = [
    "tele2_vk",
    "vk_snappy",
    "Hihehovskoe",
    "anon_pony",
    "ayobanibobani",
    "xelivet_by_fStikBot",
    "mlpareolae18anthro",
    "Mocart66",
    "Sotryasenieochka",
    "looooowwkitttty_by_fStikBot",
]

# Топовые стикеры реального Сани (Спермера) из истории конфы с точными весами частоты использования
ORIGINAL_SANYA_TOP_STICKERS: List[Dict] = [
    {
        "pack": "tele2_vk",
        "emoji": "😱",
        "file_id": "CAACAgIAAyEFAATa67FOAAKV6Gr7taYMPsbbwlCDnRabS4h5RSs6AAI0JAACns4LAAEdKrrgw5MeNj0E",
        "weight": 384,
        "mood": "шок / пиздец / реакция на дичь",
    },
    {
        "pack": "ayobanibobani",
        "emoji": "😵‍💫",
        "file_id": "CAACAgIAAxUAAWr8RfNIn6PWQI4DDCw2aQFJc8dPAAK_MQAC2HH4SeuG-N2SOEKGPQQ",
        "weight": 301,
        "mood": "угар / кринж / тупняк / плавится мозг",
    },
    {
        "pack": "xelivet_by_fStikBot",
        "emoji": "🙂",
        "file_id": "CAACAgIAAyEFAATa67FOAAKXhWr8DXyutGwTvOAxQ7R3Ymwl6OH3AAKWMQACjpxgSpJECLIuZyVgPQQ",
        "weight": 243,
        "mood": "постироничная ухмылка / чилл / похуй",
    },
    {
        "pack": "vk_snappy",
        "emoji": "😁",
        "file_id": "CAACAgIAAyEFAATa67FOAAKWBWr7t8AHOGpegEZMWTcEdiXzU2c6AAIHQQACns4LAAG_SYV5c5PDyD0E",
        "weight": 189,
        "mood": "ржач / рофл / кекес",
    },
    {
        "pack": "xelivet_by_fStikBot",
        "emoji": "🥹",
        "file_id": "CAACAgIAAxUAAWr8RfQ3MBYXUKpZ1-wYfDiwsW63AAKjNQACA1JYSkulIljvhvCkPQQ",
        "weight": 52,
        "mood": "слезы / трогательно / милота",
    },
    {
        "pack": "Hihehovskoe",
        "emoji": "👄",
        "file_id": "CAACAgIAAyEFAATa67FOAAKXiGr8DZ7y8nYoOZE63O9SK6U4Pnf5AALUZgAChESASKggaMeMsvnvPQQ",
        "weight": 36,
        "mood": "губы / поцелуй / постирония",
    },
    {
        "pack": "mlpareolae18anthro",
        "emoji": "🦋",
        "file_id": "CAACAgIAAyEFAATa67FOAAKYq2r8RfcCOHIexN6AqpPlh-eP6RnBAAIzLQACKTVYSXjO0md201yqPQQ",
        "weight": 15,
        "mood": "флаттершай / антро / пони дрочка / млп",
    },
    {
        "pack": "anon_pony",
        "emoji": "🛌",
        "file_id": "CAACAgIAAxUAAWr8RfPdu8sdrHImS9DBVAnnaYbeAAJ8HQACi_gxS6lURLs8dFaWPQQ",
        "weight": 9,
        "mood": "пони / сон / ухрап / ленивый чилл",
    },
    {
        "pack": "xelivet_by_fStikBot",
        "emoji": "🍆",
        "file_id": "CAACAgIAAxUAAWr8RfSFMObFnGFr966Tw0Dcp2gVAALiLAACy1xYSovDPw8XKtZ0PQQ",
        "weight": 9,
        "mood": "баклажан / хуй / постирония",
    },
    {
        "pack": "ayobanibobani",
        "emoji": "🙏",
        "file_id": "CAACAgIAAxUAAWr8RfMoxjEQzGW6g-Ey3mJJ-Nz3AALlJwAChQjxScm213B2bJd-PQQ",
        "weight": 3,
        "mood": "молитва / база / гойда",
    },
    {
        "pack": "mlpareolae18anthro",
        "emoji": "😺",
        "file_id": "CAACAgIAAxUAAWr8Tnw72gcFQCz0xntZa3kDYzCJAAKELQACVGpYST1Ok2Yf0nnVPQQ",
        "weight": 2,
        "mood": "пони кошка / антро",
    },
    {
        "pack": "mlpareolae18anthro",
        "emoji": "😙",
        "file_id": "CAACAgIAAxUAAWr8TnxOsjYoQXzMmkqLeiz746EwAAI9FwACVxnhSdSpmP_WNHi2PQQ",
        "weight": 2,
        "mood": "поцелуй / милота",
    },
    {
        "pack": "xelivet_by_fStikBot",
        "emoji": "👎",
        "file_id": "CAACAgIAAxUAAWr8RfRDN9czkMY_tFvVjNwclDDSAAL5VQACGvV5SXjJLfeG8e7VPQQ",
        "weight": 2,
        "mood": "дизлайк / кал / осуждение",
    },
    {
        "pack": "Hihehovskoe",
        "emoji": "🔫",
        "file_id": "CAACAgIAAxUAAWr8RfKd_0klf41NRvRKQ8jCAy98AAKyZAACOuZ5SAb0v2P9r7OiPQQ",
        "weight": 1,
        "mood": "пистолет / наезд",
    },
]
