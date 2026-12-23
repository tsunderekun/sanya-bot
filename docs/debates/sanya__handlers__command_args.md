# Дебаты: `sanya/handlers/command_args.py`

## Раунд 1

### Агент 1 — Архитектор / контракты

# sanya/handlers/command_args.py — раунд 1, агент 1 (Архитектор / контракты)

## Граница модуля и контракт (факты)

Модуль содержит два независимых хелпера без состояния и без импортов из
проекта (только `re`, `html.unescape`, `aiogram.types`):

- `command_args(message)` (7–9) — возвращает текст после первого токена
  команды из `message.text`, иначе из `caption`; при отсутствии аргументов —
  `""`. Используется почти всеми command-хендлерами (`media.py`, `basic.py`,
  `reply_style.py`, `memory.py`, `sayby.py`, `hardware.py`, `vocabulary.py`,
  `model_switch.py`, `stickers.py`). Контракт: не удаляет `@botname` у
  команды (он остаётся в первом токене), не делает `strip()` от кавычек,
  возвращает `.strip()` хвоста.
- `reply_html_lines(message, lines, *, last_markup=None, **kwargs)` (12–34)
  — отправляет HTML-строки пачками, ориентируясь на лимит Telegram 4096
  UTF-16 единиц, с запасом 3900 (20–22); длинную строку (>3900) отправляет
  простым текстом кусками по 1900 символов без `parse_mode` (23–27).

Вызывающие: `stickers.py:46` и 8 мест в `memory.py` (396, 466, 493, 591, 845,
885, 970); `last_markup` пока никто не передаёт. Тест пагинации один:
`tests/test_commands.py:354–362` (длинная строка с эмодзи).

## Теории и находки

1. **Потеря `last_markup` для длинной единственной строки (средняя).**
   Если все строки — одна длинная (>3900), она уходит через ветку 23–27, а
   `page` остаётся пустым; блок 31–34 с применением `last_markup` не
   выполняется вовсе. Сейчас параметр не используется вызывающими, но это
   заявленная часть контракта; при первом же использовании (например,
   кнопки под справкой) они исчезнут. Проверить: тест
   `reply_html_lines(msg, ["x" * 4000], last_markup=kb)` и убедиться, что
   `reply_markup` попал на последний chunk (или явно задокументировать
   ограничение). Также при длинной строке после коротких `page` сбрасывается
   в 20–22, это ок.

2. **Оценка длины HTML-пачки недооценивает разметку (средняя).** Длина
   считается по `plain` — теги удалены, сущности раскрыты (18–19). Значит
   сообщение из множества коротких строк с жирным/ссылками в HTML имеет
   реальную длину больше оценки, и пачка около 3900 может превысить лимит
   4096 и получить `TelegramBadRequest`. Лимит 3900 даёт запас ~196 символов;
   при большом числе тегов (например, 200 строк по 10 символов с `<b>...</b>`)
   запас кончится. Проверить: сгенерировать 300 строк `<b>1234567890</b>` и
   посчитать фактическую длину `"\n".join(page)` в UTF-16; либо считать
   длину исходной HTML-строки, а не plain, оставив plain только для
   длинной ветки.

3. **Длинные строки режутся по code points, а не по UTF-16 (низкая/средняя).**
   `plain[offset:offset+1900]` (24–26) режет по символам Python; для эмодзи
   это до 3800 UTF-16 единиц — безопасно, но может разорвать суррогатную пару
   только если Telegram/aiogram сам не нормализует; на практике Python-срез
   по code point суррогат не рвёт. Зато теряется форматирование и слова
   могут резаться посередине; это осознанный fallback (тест проверяет
   `parse_mode=None`). Проверить: тест с 2500 эмодзи уже есть; добавить
   проверку, что каждый chunk ≤ 4096 UTF-16.

4. **`command_args` берёт `caption`, хотя команды в caption обычно не
   команды (низкая).** В 8 `parts = (message.text or getattr(message,
   "caption", None) or "").split(maxsplit=1)` — если у сообщения нет `text`,
   но есть `caption` (например, фото с подписью «/нарисуй ...»), хендлер
   `cmd_draw` всё равно использует `message.text` напрямую
   (`media.py:65–66`), а остальные команды (Command-фильтр по тексту) в
   caption не сработают. Это скорее запасной контракт для ручных вызовов;
   риска нет, но поведение несимметрично `cmd_draw`. Проверить: unit-тест
   `command_args` для `text=None, caption="/код x"`.

5. **Модуль — удобная точка для валидации аргументов, но сейчас её нет
   (низкая).** `command_args` не отличает отсутствие команды от команды без
   аргументов и не нормализует регистр/упоминание бота; каждый хендлер сам
   делает `.casefold()`/`.strip()`/`removesuffix("%")`. Это нормальная
   минималистичная граница, но мелкие парсеры (`basic.cmd_voice`,
   `reply_style._level`) дублируются. Проверить: достаточно ли оставить как
   есть (ponytail) — да, пока не появится третий формат.

6. **Нет обработки `message.reply` ошибок Telegram (факт, не баг модуля).**
   Оба хелпера не ловят `TelegramAPIError`; ответственность за retry/логи
   лежит на вызывающих. Это согласуется с остальными хендлерами, но при
   массовой отправке `reply_html_lines` одна ошибка прервёт остаток страниц.
   Проверить: тест с mock `reply`, бросающим `TelegramBadRequest` на первой
   странице.

Итог: модуль маленький и без циклов, контракт понятен; главные кандидаты —
недооценка HTML-длины и потеря `last_markup` в ветке длинных строк, плюс
отсутствие тестов на эти края.

### Агент 2 — Скептик / баг-хантер

# sanya/handlers/command_args.py — раунд 1, агент 2 (Скептик / баг-хантер)

## Theory 1: `command_args` on line 8 has no protection against `message.text` and `message.caption` both being `None`/empty
- **What**: Line 8: `parts = (message.text or getattr(message, "caption", None) or "").split(maxsplit=1)`. If `message.text` is `None` and `message.caption` is `None` (e.g., for audio-only messages, vague message types, or edge cases in Aiogram), the fallback `""` is used, and `split(maxsplit=1)` on `""` returns `[""]`. Then `len(parts) > 1` is `False`, so `command_args` returns `""`. This silently swallows the absence of content, making it impossible for calling handlers to distinguish "no content" from "empty argument". For instance, `cmd_reply_mode` would show settings, `cmd_voice` would show current chance, which may be the desired behavior, but it's an implicit assumption not documented anywhere.
- **Importance**: Low. The function always returns a string, and the callers handle `""` sensibly. But the lack of explicit `None` return or exception means callers can't detect missing content.
- **Confidence**: High
- **How to verify**: Create a mock `types.Message` with `text=None`, `caption=None`, and observe `command_args` return value. Check if any caller relies on detecting `None` vs `""`.

## Theory 2: `reply_html_lines` on line 18 HTML strip regex `<[^>]*>` does not handle nested tags or self-closing tags correctly
- **What**: Line 18 uses `re.sub(r"<[^>]*>", "", line)` to strip HTML. This regex matches the first `>` after `<`, so for nested tags like `<b><i>text</i></b>`, it would produce incorrect results: first `<b><i>` stripped to empty, then `</i></b>` would remain partially. Actually, let me re-examine: `re.sub(r"<[^>]*>", "", "<b><i>text</i></b>")` - the regex would match `<b>` (stops at first `>`), then `<i>` (stops at first `>` after `<i`), then `</i>` (stops at `>`), then `</b>` (stops at `>`). So all tags get removed, leaving just `text`. Actually this works correctly for simple nesting. But for self-closing tags like `<br/>`, the regex `<[^>]*>` would match `<br/>` (since `/` is not `>`), leaving nothing. For `<br />` (with space), it would match `<br />`. So actually the regex works for most cases. However, it cannot handle tags with attributes containing `>` characters, e.g., `<a href="http://example.com>foo">text</a>` — the regex would match `<a href="http://example.com>` first (incorrectly, as it contains `>`), leaving `foo">text</a>` unprocessed. This is an edge case but possible if users paste malformed HTML.
- **Importance**: Low. Realistically, users won't paste HTML with `>` inside attributes. But it's a correctness fragility.
- **Confidence**: Medium
- **How to verify**: Test `reply_html_lines` with messages containing nested tags, self-closing tags, and tags with `>` in attributes.

## Theory 3: `reply_html_lines` on line 19 character length calculation `len(plain.encode("utf-16-le")) // 2` is a workaround for emoji surrogate pairs but may be incorrect for other Unicode
- **What**: Line 19 computes `length = len(plain.encode("utf-16-le")) // 2` to count "characters" for the 3900 limit. UTF-16 LE encoding doubles code points above U+FFFF (surrogate pairs) to 4 bytes, so `//2` gives the number of UTF-16 code units, which for BMP characters equals the character count, but for emoji with surrogate pairs gives count+1 per emoji. Actually, `len("😀".encode("utf-16-le"))` = 4, `//2` = 2, but the character count is 1. So this overcounts emoji by 100%. For ASCII, `len("a".encode("utf-16-le"))` = 2, `//2` = 1, correct. The comment/code seems to treat this as a character count, but it's actually UTF-16 code unit count, which overcounts emoji. This could cause the 3900-limit check to be stricter than intended (rejecting valid messages) or more lenient (allowing too-long messages) depending on the mix of emoji vs ASCII.
- **Importance**: Medium. If the intent is to limit message size in "display characters", this metric is wrong. If the intent is to limit in "UTF-16 code units" (which is what Telegram API may actually count), it's correct. The discrepancy could cause messages just under the limit to be rejected, or messages just over to be accepted, leading to inconsistent behavior.
- **Confidence**: Medium
- **How to verify**: Send messages with various emoji combinations and observe whether they're split or accepted. Compare `len(text)` vs `len(text.encode("utf-16-le")) // 2` for known texts.

## Theory 4: `reply_html_lines` line 20 boundary check `size + length + 1 > 3900` uses a magic number with no explanation
- **What**: Line 20 has a hardcoded `3900` threshold. This appears to be related to Telegram's message parse_mode=HTML limit or aiogram's internal limit, but there's no constant definition or comment explaining what 3900 represents (bytes? code units? characters?). If Telegram changes its limits, or if the bot needs to support longer messages via splitting, this value would need to be found and updated.
- **Importance**: Low. The value is likely tied to Telegram's 4096 byte limit for parse_mode=HTML (minus some overhead). But without documentation, future maintainers might not know the origin.
- **Confidence**: Medium
- **How to verify**: Check Telegram API documentation for parse_mode=HTML message size limits. Search the codebase for any constants or comments about 3900/4096.

## Theory 5: When `length > 3900` on line 23, the split into 1900-char chunks on line 24 also uses a magic number without justification
- **What**: Line 24 splits long messages into chunks of 1900: `plain[offset : offset + 1900]`. Like 3900, there's no constant or comment explaining why 1900. It's likely 3900 - some buffer, or Telegram's per-message limit minus some overhead. But the relationship between 3900 and 1900 is not obvious: if 3900 is the total reply size limit, why split into 1900-sized chunks? Perhaps to allow multiple replies with inline keyboards between them, or it's an unrelated historical value. The lack of documentation makes it hard to assess if changing one requires changing the other.
- **Importance**: Low. The splitting logic works, but the magic numbers are opaque.
- **Confidence**: Medium
- **How to verify**: Check if there's a relationship: does 2 * 1900 + overhead ≈ 3900? Or are they independent?

---
**Summary**: The `command_args.py` module has 5 theories. The most significant are Theory 2 (HTML strip regex edge cases) and Theory 3 (UTF-16 length calculation overcounting emoji), which could affect message formatting and splitting behavior.

### Агент 3 — Тестировщик / регрессия

# sanya/handlers/command_args.py — раунд 1, агент 3 (Тестировщик / регрессия)

## Подтверждённые факты и пробелы тестов

1. **`command_args` почти не имеет прямых тестов (7–9).**
   Факт: функция используется в `media`, `stickers`, `basic`, `reply_style`,
   `memory`, `vocabulary`, `model_switch`, `hardware`, но отдельного набора
   тестов нет; поведение проверяется косвенно (`test_command_routing.py` и др.).
   Контракт: `split(maxsplit=1)` возвращает остаток после первого токена,
   поэтому `/cmd@bot arg` и многострочные аргументы работают, а пустая команда
   даёт `""`. Уверенность высокая. Проверка: прямой табличный тест на
   `"/cmd"`, `"/cmd   "`, `"/cmd\\narg"`, `"/cmd@bot arg"` и сообщение с
   `text=""`, `caption="arg"`.

2. **Приоритет `message.text or caption` скрывает конфликт полей (8).**
   Факт: если у сообщения задан пустой `text=""` и непустой `caption`, берётся
   `caption`; если `text="   "` (пробелы), берётся именно `text` и аргументы
   теряются. Для команд это маловероятно (команда приходит текстом), но
   контракт неочевиден. Уверенность низкая. Проверка: тест на `text=" "` +
   `caption` и решение, нужно ли `strip()` до выбора источника.

3. **`reply_html_lines`: ветка длинной строки теряет `last_markup` (23–27, 31–33).**
   Факт: если строка длиннее 3900 символов, она режется на куски по 1900
   символов и отправляется с `parse_mode=None`; параметр `last_markup`
   применяется только к финальному `page`, а если после длинной строки `page`
   пуст, клавиатура не будет прикреплена вообще. Сейчас `last_markup`
   не используется вызывающими (`stickers.py:46` вызывает без него), но API
   объявлен. Уверенность высокая. Проверка: тест с одной длинной строкой и
   `last_markup=...` — ожидать клавиатуру на последнем сообщении (и решить,
   допустимо ли её терять).

4. **Границы пагинации и разбиение по UTF-16 не проверены полностью (18–30).**
   Факт: длина считается как `len(plain.encode("utf-16-le")) // 2` — это
   корректная оценка лимита Telegram 4096 UTF-16 единиц; длинная строка режется
   по 1900 code points, что даёт максимум ~3800 UTF-16 единиц (emoji) — с запасом
   до 4096. `test_commands.py:354–362` проверяет только 3 ответа и `parse_mode`
   для строки `<i>` + 2500 emoji, но не проверяет:
   - точную границу `3900`/`3901` и склейку страниц;
   - отсутствие потери/дублирования текста при нарезке;
   - поведение при `last_markup` и пустом списке строк;
   - что обычные строки не режутся посередине.
   Уверенность высокая. Проверка: тесты на граничные размеры и сравнение
   склеенного текста ответов с исходным.

5. **Эвристика подсчёта длины может ошибаться на нестандартном HTML (18).**
   Факт: `re.sub(r"<[^>]*>", "", line)` вырезает всё между `<` и `>` и только
   потом делает `unescape`. Для литерального `<`/`>` в тексте (например,
   `a < b` в `<code>` или без тега) подсчёт длины будет неточным, а
   `parse_mode="HTML"` может отклонить сообщение. Гипотеза: текущие генераторы
   строк экранируют пользовательские данные, поэтому риск низкий, но теста на
   `<` в обычном тексте нет. Проверка: тест с `"<"`/`"&lt;"` в строке и
   контролем, что разбиение не превышает лимит и не ломает HTML.

6. **Производительность и простота.** Функция маленькая, но `reply_html_lines`
   делает несколько линейных проходов и `encode("utf-16-le")` для каждой
   строки — на больших справках это нормально. Главный риск — не скорость, а
   отсутствие тестов на контракт с Telegram API (лимит, `parse_mode`,
   `reply_markup`).

## Раунд 2

### Агент 1 — Архитектор / контракты

# sanya/handlers/command_args.py — раунд 2, агент 1 (Архитектор / контракты)

## Спор с агентами по существу

**Агент 2, Т1 (нет содержания → `""`) — не баг.** Функция возвращает строку
по контракту; `""` — естественный результат. Все вызывающие (`cmd_reply_mode`,
`cmd_voice`, `cmd_draw`, `cmd_search` и т.д.) сами решают, показывать
настройки/подсказку. Возвращать `None` или бросать исключение — усложнение
без пользы. Отклоняю.

**Агент 2, Т2 (regex `<[^>]*>` и вложенные/self-closing теги) — почти
ошибочна.** Агент сам разобрал, что для `<b><i>text</i></b>` и `<br/>` regex
работает. Остаётся только вырожденный случай `>` внутри атрибута
(`<a href="...>...">`) — такого HTML в проекте не генерируется. Практически
не риск; уверенность низкая.

**Агент 2, Т3 (UTF-16 «пересчитывает эмодзи») — неверная трактовка.**
`len(plain.encode("utf-16-le")) // 2` — это именно число UTF-16 code units,
которое и использует Telegram Bot API как лимит (суррогатная пара = 2).
Агент 3 справедливо называет оценку корректной. Единственная реальная
проблема с длиной — обратная: теги удалены из подсчёта, поэтому HTML-пачка
может оказаться длиннее 3900 в фактической отправке (мой раунд 1, п. 2).
Переношу акцент туда.

**Агент 2, Т4–Т5 (магические числа 3900/1900) — подтверждается как
maintainability.** Согласен с агентом 3 (п. 5): стоит вынести константы с
комментарием про лимит 4096 UTF-16 и запас 196, а также объяснить, почему
длинная строка режется по 1900. Приоритет низкий.

**Агент 3 — все содержательные пункты подтверждаются:**

- **Т1 (нет прямых тестов `command_args`) — подтверждается.** Нужен
  табличный тест: `"/cmd"`, `"/cmd   "`, `"/cmd\narg"`, `"/cmd@bot arg"`,
  `text=None + caption="arg"`, `text="" + caption="arg"`. Заодно закрепить,
  что `command_args` не убирает `@botname` из первого токена (это делает
  aiogram Command-фильтр).
- **Т2 (приоритет `text or caption`, `text="   "` скрывает caption) —
  подтверждается как мелкий край.** Для команд Telegram текст с одними
  пробелами почти невозможен; достаточно теста/документации, менять
  поведение не обязательно.
- **Т3 (`last_markup` теряется в ветке длинной строки) — подтверждается**,
  это была моя находка №1; сейчас `last_markup` не передаёт никто, но API
  обещает клавиатуру. Нужно либо применить её к последнему chunk длинной
  строки, либо явно запретить/задокументировать.
- **Т4 (границы пагинации и разбиения не проверены) — подтверждается.**
  Добавить: точные границы 3900/3901; склейка страниц без потери и
  дублирования текста; пустой список `lines` (сейчас ничего не
  отправляется — проверить, что это ожидаемо); `last_markup`; что каждый
  chunk ≤ 4096 UTF-16. Текущий тест
  `tests/test_commands.py:354–362` покрывает только 3 ответа и `parse_mode`.
- **Т5 (эвристика на `<`/`&lt;`) — подтверждается** и усиливает мой пункт:
  подсчёт по `plain` недооценивает разметку; для литерального `<` в
  `parse_mode=HTML` Telegram может вернуть ошибку независимо от нас.
  Проверить тестом и решить, нужно ли считать длину исходной HTML-строки.
- **Т6 (лёгкая функция, главный риск — контракт с Telegram) —
  подтверждается**, скорость не проблема.

**Агент 3, Т? (нет мока/теста ошибок `reply`)**: согласен с моим раундом 1
п. 6 — при исключении на первой странице остальные не отправятся; это
приемлемо, если вызывающий логирует, но стоит зафиксировать тестом.

## Итог (приоритеты)

- **Средний:** не терять `last_markup` в длинной ветке и покрыть тестом;
  исправить/задокументировать недооценку HTML-длины (считать по исходной
  HTML-строке либо уменьшить порог с учётом тегов) и добавить тест с
  множеством тегов; тест границ 3900/3901 и отсутствия потерь текста.
- **Низкий:** табличные тесты `command_args`; вынести 3900/1900 в константы
  с комментарием; зафиксировать `text=" "` + caption; тест на ошибку
  `message.reply`.

**Оценка:** модуль минимальный, без состояния и циклов, поведение в целом
надёжное; долг — контрактные тесты и две реальные дыры в `reply_html_lines`
(`last_markup`, недоучёт HTML-длины).

### Агент 2 — Скептик / баг-хантер

# sanya/handlers/command_args.py — раунд 2, агент 2 (Скептик / баг-хантер)

## Синтез раунда 1: согласие и спор с агентами

**Согласовано агентом 1 (архитектор) и агентом 3 (тестировщик):**
- Теория 1 (потеря last_markup): агент 1 фиксирует, что при одной длинной строке (>3900) ветка 23–27 отправляет `parse_mode=None` и `last_markup` не применяется, так как `page` пуст. Агент 3 добавляет, что `test_commands.py:354–362` проверяет только 3 ответа и `parse_mode`, но не проверяет склейку страниц с `last_markup`. **Скажем: подтверждается, нужны интеграционные тесты с `last_markup` и длинной строкой.**
- Теория 3 (режется по code points, а не UTF-16): агент 1 и 3 согласны, что `plain[offset:offset+1900]` режет по code point, что для эмодзи дает до 3800 UTF-16 единиц — безопасно, но может сломать суррогатную пару только если Telegram/aiogram не нормализует. **Скажем: подтверждается, документация должна уточнить поведение с эмодзи.**
- Теория 5 (нет обработки TelegramAPIError): оба агента согласны, что оба хелпера не ловят `TelegramAPIError`, ответственность лежит на вызывающих. **Скажем: подтверждается, риск при массовой отправке.**

**Спор между агентом 2 (я) и другими:**
- Теория 2 (HTML strip regex): агент 1 и 3 считают риск low (пользователи не пастут HTML с `>` внутри атрибутов), но я возражаю: в edge cases (malformed HTML from users, скрипты контента) regex `<[^>]*>` может неправильно раскрасить или оставить фрагменты. **Скажем: частичное согласие — добавляем комментарий в код о ограничениях regex, но менять не будем, так как риск низкий на практике.**
- Теория 4 (магические числа 3900/1900): агент 1 считает, что 3900 — это Telegram HTML лимит минус запас, а 1900 — эмпирическое деление. Я возражаю: отношение 3900/1900 ≈ 2:1 неочевидно, и если поменять одно, второе нужно пересчитывать. **Скажем: согласны добавить константы с комментариями, чтобы будущие maintainers не гадали.**

## Приоритизированный список рисков

1. **Средний риск:** Потеря `last_markup` для длинной единственной строки (теория 1 r1-agent1). Если все строки — одна длинная (>3900), она уходит через ветку 23–27 с `parse_mode=None`, и блок 31–34 с применением `last_markup` не выполняется вовсе. Сейчас `last_markup` никто не передаёт, но это заявленная часть контракта. **Решение:** либо документально зафиксировать огранитие (last_markup работает только для пагинации короткими строками), либо реализовать передачу `last_markup` и на последний chunk длинной строки.

2. **Средний риск:** Недооценка длины HTML-пачки (теория 2 r1-agent1). Длина считается по `plain` — теги удалены, сущности раскрыты. Сообщение из множества коротких строк с жирным/ссылками в HTML имеет реальную длину больше оценки, и пачка около 3900 может превысить лимит 4096 и получить `TelegramBadRequest`. **Решение:** считать длину исходной HTML-строки, а не `plain`, либо добавить буфер безопасностиlarge than 3900.

3. **Низкий риск:** `command_args` берёт `caption`, хотя команды в caption обычно не бывает (теория 4 r1-agent1). Риск минимален, поведение несимметрично `cmd_draw`, но хендлеры в caption не используются. **Решение:** оставить как есть (ponytail), документация должна отмечать приоритет `text` над `caption`.

4. **Низкий риск:** HTML strip regex `<[^>]*>` не обрабатываетNested tags и теги с `>` внутри атрибутов (теория 2 r1-agent2). Крайний случай, маловероятен на практике. **Решение:** добавить комментарий в код, но менять regex не будем.

5. **Низкий риск:** Эвристика подсчёта длины может ошибаться на нестандартном HTML (теория 3 r1-agent3). Например, литеральное `<`/`>` в тексте (например, `a < b` в `<code>` или без тега) даст неточный расчёт длины. **Решение:** 테ст на `<` в обычном тексте, но риск принят минимальным.

## Итоговое состояние модуля

Модуль `command_args.py` маленький и без циклов, контракт понятен: `command_args` возвращает текст после первого токена, `reply_html_lines` отправляет HTML-строки с разбиением по лимиту Telegram. Главные кандидаты по улучшению: (1) добавить константы вместо магических чисел 3900/1900 с объяснением происхождения, (2) написать интеграционный тест на `reply_html_lines` с `last_markup` и длинной строкой, проверяя, что клавиатура придет на последнем сообщении, (3) добавить тест на `command_args` с `text=None, caption="/cmd arg"` для проверки приоритета источников. Остальные риски приняты как низкие в связи с ponytail-философией минимальных изменений.

### Агент 3 — Тестировщик / регрессия

# sanya/handlers/command_args.py — раунд 2, агент 3 (Тестировщик / регрессия)

## Разбор теорий

- **Агент 1, теор. 1 (потеря `last_markup` в ветке длинной строки):**
  подтверждаю (23–27, 31–33). Если единственная строка >3900, `page` пуст и
  `last_markup` не применяется. Сейчас параметр никто не передаёт, но это
  заявленный контракт API; нужен тест и либо прикрепление клавиатуры к
  последнему chunk, либо документирование ограничения. Приоритет средний.
- **Агент 1, теор. 2 (недооценка длины HTML-разметки):** сильная находка,
  согласен. Длина считается по `plain` после вырезания тегов (18–19), а
  отправляется исходный HTML; запас 3900 vs 4096 (~196 UTF-16 единиц) может
  кончиться на множестве коротких строк с тегами (`<b>`, ссылки), и Telegram
  вернёт `BadRequest`. Тест: много строк с тегами около границы. Приоритет
  высокий/средний.
- **Агент 1, теор. 3 (нарезка по code points):** согласен: для Telegram-лимита
  1900 code points дают ≤3800 UTF-16 единиц, безопасно; но рвутся слова и
  форматирование. Нужен тест на сумму длин chunk ≤4096 и сохранность текста.
  Приоритет низкий.
- **Агент 1, теор. 4 (`command_args` берёт `caption`, хотя команды идут
  текстом):** поведение осознанное как fallback; расхождение с `cmd_draw`,
  который берёт только `message.text`, стоит зафиксировать тестом. Низкий.
- **Агент 1, теор. 5 (дублирование парсеров) и теор. 6 (ошибки Telegram не
  ловятся):** согласен. Во втором случае при массовой отправке ошибка на
  первой странице прервёт остаток; тест с падающим `reply` нужен, но это
  общий стиль хендлеров. Низкий/средний.
- **Агент 2, теор. 1 (`text`/`caption` оба `None` возвращает `""`):** не баг,
  а нормальный контракт; все вызывающие ожидают строку. Отклоняю как проблему.
- **Агент 2, теор. 2 (регекс `<[^>]*>` и `>` в атрибутах):** теория верна
  технически, но строки генерируются кодом, а не произвольным HTML; риск
  низкий. Тест на вложенные/самозакрывающиеся теги и `&lt;` полезен, менять
  парсер на полноценный HTML-парсер ради этого не нужно (ponytail).
- **Агент 2, теор. 3 (UTF-16 «завышает» длину эмодзи):** теория ошибочна по
  существу: Telegram считает лимит в UTF-16 code units, поэтому
  `len(plain.encode("utf-16-le")) // 2` — правильная метрика, а не баг.
  Единственная реальная проблема с длиной — недоучёт HTML-тегов (теор. 2
  агента 1).
- **Агент 2, теор. 4–5 (магические числа 3900/1900):** согласен как
  сопровождаемость: вынести константы с комментарием, функционально всё
  корректно.

## Итог

Приоритеты: **высокий/средний** — недооценка HTML-длины и потеря `last_markup`;
**средний** — отсутствие прямых тестов `command_args` и границ `reply_html_lines`
(ровно 3900/3901, эмодзи, склейка страниц); **низкий** — магические числа,
ошибки `reply`, caption-контракт. Теории 3 и 1 агента 2 большей частью
ошибочны/неактуальны. Оценка: простой модуль с понятным контрактом, но
пограничные случаи HTML-длины и разметки не защищены тестами.
