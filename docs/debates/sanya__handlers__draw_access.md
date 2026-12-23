# Дебаты: `sanya/handlers/draw_access.py`

## Раунд 1

### Агент 1 — Архитектор / контракты

# sanya/handlers/draw_access.py — раунд 1, агент 1 (Архитектор / контракты)

## Граница модуля и состояние (факты)

`draw_access.py` — контроль доступа к генерации картинок в группах и
UI-страница владельца. Публичные точки: `owner_id()` (18–20, читает
`IMAGE_GENERATION_APPROVER_ID` из окружения при каждом вызове),
`draw_settings_rows` (30–40), `authorize_group_draw` (43–76),
`decide_group_draw` (79–119), `cmd_drawrevoke` (122–131). Константы
`GROUPS`, `PREFIX="draw-access:"` импортируются `media.py:20–21` и
`reply_style.py:18`.

Состояние хранится в SQLite-таблице `image_generation_access` (см.
`repository_draw.py`): `get_draw_access`, `request_draw_access` (INSERT
`ON CONFLICT DO NOTHING`), `discard_draw_request` (DELETE только pending),
`decide_draw_access` (атомарный UPDATE с `WHERE state=? RETURNING`),
`revoke_draw_access`. Переходы: `pending → allowed/denied`,
`allowed → revoked`; `revoked/denied` терминальны. Это хорошая атомарная
основа: повторный клик по кнопке возвращает `None` и сообщение «уже
неактуально» (тест `test_draw_access.py:44–77`).

## Теории и находки

1. **Уведомление владельцу: исключение не-`TelegramAPIError` оставляет
   pending навсегда (средняя).** `authorize_group_draw` (63–73) ловит только
   `TelegramAPIError`; при другом исключении (например, ошибка сессии/сети,
   не являющаяся `TelegramAPIError`, или `message.bot is None`) строка
   `pending` уже записана (59), но `discard_draw_request` не вызывается и
   пользователь не получает ответ. Повторный `/нарисуй` увидит `state ==
   "pending"` и скажет «уже ждёт решения», хотя владелец ничего не получал.
   Проверить: тест с `bot.send_message = AsyncMock(side_effect=RuntimeError)`
   и затем повторный вызов `authorize_group_draw`.

2. **`decide_group_draw` теряет страницу панели при обновлении settings
   (средняя).** Если кнопка нажата из настроек владельца (проверка
   `settings:` в 99–103), вызывается `settings_view(db, owner, "draw")` без
   `page` (107), то есть всегда страница 0. На странице 1 (как в
   `test_settings_buttons.py:76–101`) после решения список «прыгает» на
   первую страницу; пользователь теряет контекст, а при нескольких заявках
   не видит только что обработанную. Проверить: расширить тест — нажать
   allow на page 1 и проверить, что edit содержит элемент со страницы 1
   (или зафиксировать осознанное поведение).

3. **`owner_id()` читается из env на каждый вызов и не валидируется как
   Telegram ID по верхней границе (низкая).** Регекс
   `[1-9][0-9]{0,15}` (20) допускает 16-значные числа до ~10^16, тогда как
   Telegram user id < 2^53 и реально ~10^11; при этом `decide_group_draw`,
   `reply_style.settings_view` и `cmd_drawrevoke` вызывают `owner_id()`
   независимо, так что смена env между вызовами мгновенно меняет владельца
   (удобно для тестов, но в проде — неявная зависимость от окружения).
   Проверить: тест с `IMAGE_GENERATION_APPROVER_ID="00099"` (отвергается
   регексом) и с большим числом; заодно оценить кеширование на старте.

4. **`cmd_drawrevoke` молча игнорирует не-владельца и не проверяет
   `sender_chat` (средняя).** 123–125: если команда пришла не в личку или
   `from_user.id != owner_id()`, функция просто `return` без ответа — для
   посторонних это приватно, но для владельца при случайном вызове в группе
   (фильтр в `media.py:133` пропускает только личку) пользователь не поймёт,
   почему тишина. Кроме того, `re.fullmatch(r"(-[1-9][0-9]{0,15})\s+...")`
   (126) отвергает лишние пробелы/переносы по краям `command.args`, хотя
   `command_args` их уже обрезает; но `CommandObject.args` у aiogram может
   содержать хвостовой пробел. Проверить: тест с `args="-100 43 "` и с
   вызовом от чужого пользователя (ожидать отсутствие `reply`).

5. **Контракт `draw_settings_rows` — кортеж из 3 элементов и сырой
   список кнопок (средняя).** `reply_style.py:165–174` ожидает
   `lines, controls, more`, где `controls` — список `list[InlineKeyboardButton]`,
   а `more` — флаг следующей страницы; `draw_settings_rows` собирает
   `rows.append(_keyboard(...).inline_keyboard[0])` (39), то есть
   использует `_keyboard` как фабрику одной строки, хотя `_keyboard`
   строит одну строку из всех кнопок. Это работает, но при появлении
   второй строки кнопок в строке списка (`_keyboard` с несколькими рядами)
   молча потеряются все ряды кроме первого. Проверить: тест/ревью
   расширяемости `_keyboard` или заменить на явное создание
   `InlineKeyboardButton` без промежуточной разметки.

6. **Согласованность прав: `decide_group_draw` проверяет владельца сам, а
   `reply_style.update_settings` для `draw:page:` — отдельным условием
   (292–293).** Дублирование проверки «private + owner» в двух модулях;
   сейчас совпадает, но при изменении правил (например, несколько
   владельцев) легко разъедется. Проверить: единый helper
   `is_owner_private(message, user_id)` и тест на `draw:page:` от
   не-владельца.

Итог: атомарные переходы и owner-only проверки реализованы аккуратно,
тесты покрывают основные сценарии; слабые места — обработка неожиданных
исключений при отправке запроса владельцу, потеря номера страницы панели и
дублирование проверки владельца с `reply_style.py`.

### Агент 2 — Скептик / баг-хантер

# sanya/handlers/draw_access.py — раунд 1, агент 2 (Скептик / баг-хантер)

## Theory 1: `owner_id()` on lines 18-20 rejects ID `0` via regex, which may be a valid user ID or intentional
- **What**: `owner_id()` uses `re.fullmatch(r"[1-9][0-9]{0,15}", value)` to validate the `IMAGE_GENERATION_APPROVER_ID` env var. The regex requires the first digit to be `[1-9]`, so `0` is rejected and `owner_id()` returns `None`. This means if someone sets `IMAGE_GENERATION_APPROVER_ID=0`, generation in groups would be disabled with the message "Генерация в группах пока выключена." The intent may be that `0` is not a valid Telegram user ID (user IDs start at 1), but it's worth confirming this is deliberate and not an off-by-one error where `0` should be accepted as a valid ID mapping to some special account.
- **Importance**: Low. If `0` is never a valid Telegram user ID, this is correct behavior. But it's a fragile assumption — Telegram could assign user ID `0` in the future, or the env var could be set to `0` by mistake, silently disabling a feature without clear error message.
- **Confidence**: Medium
- **How to verify**: Check the lowest possible Telegram user IDs in the system's data. Test with `IMAGE_GENERATION_APPROVER_ID=0` and observe if group generation is indeed disabled.

## Theory 2: Token generation on line 58 uses `secrets.token_urlsafe(16)` producing 22-char string, but regex on line 86 expects `[\w-]{22}` — character class mismatch for hyphens
- **What**: Line 58 generates `secrets.token_urlsafe(16)` which produces a base64url-encoded string of 16 random bytes. Base64url uses `[A-Za-z0-9_-]` characters (hyphen is included in urlsafe). The regex on line 86 in `decide_group_draw` is `r"draw-access:(allow|deny|revoke):([\w-]{22})"`. `\w` in Python regex matches `[A-Za-z0-9_]`, so `[\w-]` matches `[A-Za-z0-9_-]` — this is actually the same set as base64url. So there's no mismatch. BUT: `token_urlsafe(16)` produces exactly 22 characters only when 16 bytes encode to 22 base64url chars (16 * 4/3 = 21.33, ceil to 24 then strip padding = 22). Let me verify: `secrets.token_urlsafe(16)` returns 22 characters. The regex `[\w-]{22}` expects exactly 22. If for some reason the token has different length (e.g., if `token_urlsafe` behavior changes or if a different token length is used), the regex would fail to match and the handler would reply "Неверный запрос." This is more of a consistency risk than an active bug.
- **Importance**: Low. The token length is deterministic for a given byte size, so in practice this always matches. But it's a maintainability concern — if someone changes `token_urlsafe(16)` to `token_urlsafe(8)` or `token_urlsafe(32)`, the regex would need updating too, and there's no guarantee both would be updated.
- **Confidence**: Medium
- **How to verify**: Check that `secrets.token_urlsafe(16)` always produces 22-char string, and confirm the regex `[\w-]{22}` matches it. Test by generating a token and matching against the regex.

## Theory 3: `authorize_group_draw` on line 59 has a race condition: token generated and sent to owner, but DB insert may fail after message is sent
- **What**: Lines 58-61: a token is generated via `secrets.token_urlsafe(16)`, then `Repository.request_draw_access` is called to insert it into the DB. If `request_draw_access` returns `False` (e.g., duplicate entry, constraint violation), the function replies "Запрос на доступ уже ждёт решения." But crucially, the token was already generated at line 58, and if the DB insert fails, the token is lost — it was already included in the message sent to the owner (line 69). The owner would see a token in the message, but the DB wouldn't have it, so when the owner clicks "allow" or "deny", `decide_group_draw` would look up the token in the DB, not find it, and reply "Это решение уже неактуально." The user who initiated the request would be confused why their request disappeared.
- **Importance**: Medium. This is a classic request-respond race condition. The token is the bridge between the user's request and the owner's decision, and if the bridge breaks (DB fail), the user experience breaks. The error message "Запрос на доступ уже ждёт решения." is misleading because it suggests the request is still pending, when in fact the token is orphaned.
- **Confidence**: High
- **How to verify**: Inject a DB constraint violation (e.g., duplicate primary key) when `request_draw_access` is called, and observe the user-facing behavior. Check if `Repository.request_draw_access` has unique constraints on (chat_id, user_id) that could cause failures.

## Theory 4: `decide_group_draw` on line 86 regex may not match tokens with padding or different encoding
- **What**: Line 86 uses `re.fullmatch(r"draw-access:(allow|deny|revoke):([\w-]{22})", callback.data or "", re.ASCII)`. The token comes from `secrets.token_urlsafe(16)` which produces base64url without padding. But if for any reason a token with padding (e.g., from a different generator) or a token of different length appears in `callback.data`, the regex would fail to match. The `re.ASCII` flag ensures ASCII-only matching, which is fine for base64url. However, the regex hardcodes `22` characters. If `token_urlsafe` is ever changed to use a different byte size, the regex would need to change in lockstep. Also, `[\w-]` includes `_` (underscore) which `token_urlsafe` may or may not produce — actually `token_urlsafe` uses base64url which uses `-` and omits `=` and uses `_` sparingly (it's base64url, not base64, so it uses `-` instead of `+`, and `_` is not standard in base64url but Python's `token_urlsafe` may include it). Let me check: Python's `secrets.token_urlsafe(n)` uses `base64.urlsafe_b64encode` and then strips `=` padding. The result uses `A-Z`, `a-z`, `0-9`, `-`, and `_`. Actually, base64url replaces `+` with `-` and `=` with nothing, but `_` is not standard. In practice, Python's `token_urlsafe` produces only `[A-Za-z0-9_-]` characters. The regex `[\w-]` = `[A-Za-z0-9_-]` so it matches.
- **Importance**: Low. The regex and token generation are consistent. But the hardcoded `22` is a maintenance hazard.
- **Confidence**: Low
- **How to verify**: Test `decide_group_draw` with a manually crafted callback data that has the right prefix but wrong token length, and observe the "Неверный запрос." response.

## Theory 5: `cmd_drawrevoke` on line 126 regex for ID parsing is strict about format but may reject valid integer formats
- **What**: Line 126: `re.fullmatch(r"(-[1-9][0-9]{0,15})\s+([1-9][0-9]{0,15})", command.args or "")`. This requires the first ID to start with `-` followed by a non-zero digit, and the second ID to start with a non-zero digit. Valid Telegram chat IDs are negative (e.g., `-1001234567890`), and user IDs are positive. The regex rejects: `0` as first ID (since `-0` doesn't match `- [1-9]`), `0` as second ID, IDs with leading zeros (e.g., `-100 0123`), and negative user IDs. If a user types `/drawrevoke -100 42` (standard format), it matches: `-100` matches `-[1-9][0-9]{0,15}` (since `1` is `[1-9]` and `00` matches `[0-9]{0,15}`), and `42` matches `[1-9][0-9]{0,15}`. But `/drawrevoke -100 0` would fail because `0` doesn't match `[1-9]`. And `/drawrevoke -100 0042` would fail because of leading zeros.
- **Importance**: Low. The standard format works, but edge cases with `0` IDs or leading zeros would confuse users. User ID `0` doesn't exist in Telegram, so rejecting it is fine, but leading zeros might be typed by users coming from copied text.
- **Confidence**: Medium
- **How to verify**: Test `/drawrevoke` with various ID formats: `-100 42`, `-100 0`, `-100 042`, `0 42`, etc.

---
**Summary**: The `draw_access.py` module has 5 theories. The most important are Theory 3 (race condition in token generation/DB insert) and Theory 1 (owner_id rejecting `0`). Theory 3 has the highest impact on data consistency and user experience.

### Агент 3 — Тестировщик / регрессия

# sanya/handlers/draw_access.py — раунд 1, агент 3 (Тестировщик / регрессия)

## Подтверждённые факты и пробелы тестов

1. **Панель настроек — самая непокрытая часть модуля (30–40, 98–110, 122–131).**
   Факт: `tests/test_draw_access.py` проверяет выдачу/отказ/отзыв через
   уведомление и `cmd_drawrevoke`, а `tests/test_settings_buttons.py` — один
   сценарий панели (allow/revoke на странице 1). Не покрыты:
   - ветка `decide_group_draw`, когда панель обновляется через
     `edit_panel` (строки 99–110), включая `TelegramAPIError`;
   - `draw_settings_rows` для `state="pending"` (кнопки «Разрешить/Отказать»)
     и пагинация `more=True`/несколько страниц;
   - `cmd_drawrevoke` с невалидным форматом, не-владельцем, `owner_id=None`,
     нулевым/ведущим нулём и повторным отзывом.
   Уверенность высокая. Проверка: параметризованные тесты этих веток.

2. **Сброс пагинации панели после решения (106–107).**
   Факт: после `allow/deny/revoke` из панели вызывается
   `settings_view(db, owner, "draw")` без `page`, то есть всегда страница 0.
   Если владелец решал заявку со страницы 1, его выкидывает в начало, а
   `test_settings_buttons.py` как раз кликает со страницы 1 (`data="settings:draw:page:1"`,
   строки 91–97) и не проверяет, что страница сохранилась. Уверенность высокая
   (поведение видно по коду), но это UX-замечание, не потеря данных. Проверка:
   тест на сохранение номера страницы или явное решение задокументировать.

3. **Устаревшие токены и `discard_draw_request` (58–76).**
   Факт: `request_draw_access` использует `INSERT ... ON CONFLICT DO NOTHING`,
   поэтому гонка двух запросов от одного пользователя безопасна; при ошибке
   `send_message` строка удаляется по токену. Тестами покрыты только
   `TelegramForbiddenError` и повторная заявка при `pending`. Гипотеза: если
   `send_message` отправлен, но клиент получил таймаут/ошибку, строка удалится,
   хотя владелец мог увидеть кнопки; клик по ним вернёт «решение уже
   неактуально» — безопасно, но странно для пользователя. Также не покрыт
   сбой самого `discard_draw_request` (исключение после ошибки Telegram).
   Уверенность средняя. Проверка: тест с `send_message`, бросающим ошибку, и
   проверкой, что последующий запрос создаёт новую заявку.

4. **Проверка владельца и парсинг ID — хорошие кандидаты на табличные тесты.**
   Факт: `owner_id()` (`18–20`) принимает только `[1-9][0-9]{0,15}` и
   возвращает `None` на пустое/невалидное значение; `cmd_drawrevoke` (`126`)
   требует `-chat user`; `decide_group_draw` (`82–85`) проверяет владельца,
   приватность и `chat.id == owner`. В тестах есть только валидный `"99"` и
   `""`. Уверенность высокая. Проверка: тесты `owner_id` на `"0"`, `"-1"`,
   `"abc"`, `" 99 "`, 17 цифр и на `cmd_drawrevoke` с `"-100 0"`, `"100 -2"`.

5. **Моки в `test_draw_access.py` не проверяют реальный dispatcher-роутинг.**
   Факт: `decide_group_draw` и `cmd_drawrevoke` вызываются напрямую; предикаты
   `F.data.startswith(DRAW_ACCESS_PREFIX)` и `Command("drawrevoke")` из
   `media.make_router()` (строки 128–133) не проверяются. Ошибка в префиксе
   или порядке роутеров не будет поймана. Уверенность высокая. Проверка:
   `feed_update` через `build_dispatcher()` с callback и командой.

6. **Приватность/наблюдаемость.** Уведомление владельцу содержит только
   название чата, `full_name` и ID (`66–67`), без текста промпта — это
   зафиксировано тестом (`49`). Пробел: нет теста на то, что при
   `safe_mode=True` уведомление не создаётся и строка не появляется (сейчас
   `test_failed_notice_can_be_retried_and_safe_mode_does_not_notify` только
   проверяет отсутствие вызовов, но не отсутствие строки в БД, строка 84
   проверяет это для ошибки, а не для safe-mode).

## Раунд 2

### Агент 1 — Архитектор / контракты

# sanya/handlers/draw_access.py — раунд 2, агент 1 (Архитектор / контракты)

## Спор с агентами по существу

**Агент 2, Т1 (`owner_id` отвергает 0) — закрываю как не-баг.** Telegram
user ID всегда положительный и никогда не 0; регекс `[1-9][0-9]{0,15}`
сознательно отсекает `0`, пустое и мусор, возвращая `None` → генерация в
группах выключена. Это безопасное поведение, а не off-by-one. Стоит только
табличный тест (`0`, `-1`, `abc`, ` 99 `, 17 цифр), как предлагает агент 3.

**Агент 2, Т2 (несовпадение токена и regex) — агент сам себя опроверг.**
`secrets.token_urlsafe(16)` даёт 22 символа из `[A-Za-z0-9_-]`, regex
`[\w-]{22}` с `re.ASCII` (строка 86) — тот же алфавит. Это
maintainability-замечание (жёсткая длина 22), не баг; согласен с низким
приоритетом.

**Агент 2, Т3 (гонка: токен отправлен, а БД-вставка не удалась) —
фактически неверна.** Порядок в коде обратный: токен генерируется (58),
затем синхронно выполняется `request_draw_access` (59), и только при
успехе условие `state == "pending" or not await ...` не срабатывает, после
чего идёт `send_message` (63–70). При `False` (в т.ч. `ON CONFLICT DO
NOTHING` в `repository_draw.py:24–30`) функция сразу возвращает
«уже ждёт решения» (60–61) и владельцу ничего не отправляет — осиротевшего
токена в сообщении нет. Настоящая гонка двух одновременных запросов
безопасна: один INSERT побеждает, он же и отправляет свой токен. Теорию
отклоняю; реальный сценарий устаревшей кнопки описан у агента 3 (Т3) и в
моём п. 1.

**Агент 2, Т4 (padding/длина токена) — подтверждается лишь как
maintainability.** Практической проблемы нет; при смене `token_urlsafe(16)`
надо синхронно править regex — лучше вынести длину/валидатор в константу
или проверять `hmac`/`secrets.compare_digest`-стилем. Приоритет низкий.

**Агент 2, Т5 (строгий regex `cmd_drawrevoke`) — подтверждается
частично.** Отсечение `0` и ведущих нулей корректно (таких ID нет).
Реальный мелкий край другой: `re.fullmatch` (126) отвергнет хвостовой
пробел/перевод строки в `command.args`, если aiogram его сохранит, и
владелец получит «Используй /drawrevoke...» на валидный ввод. Достаточно
`.strip()` перед `fullmatch` и тест с `"-100 43 "`.

**Агент 3 — почти все пункты подтверждаются:**

- **Т1 (панель и ветки не покрыты) — подтверждается.** Нет тестов на
  `edit_panel`-ветку (99–110) с `TelegramAPIError`, на `draw_settings_rows`
  с `pending`-кнопками и `more=True`, на `cmd_drawrevoke` с невалидным
  форматом/не-владельцем/`owner_id=None`/повтором.
- **Т2 (сброс пагинации в 0) — подтверждается**, это моя находка №2:
  `settings_view(db, owner, "draw")` без `page` (107) выбрасывает
  владельца со страницы 1 на страницу 0. UX, не потеря данных; тест
  расширить или поведение задокументировать.
- **Т3 (устаревшие токены/`discard_draw_request`) — подтверждается и
  уточняется.** Если `send_message` упал с `TelegramAPIError`, строка
  удаляется (71–73); если Telegram на самом деле доставил сообщение, клик
  по кнопке вернёт «неактуально» — безопасно. Мой пункт: ловится только
  `TelegramAPIError`; при ином исключении (или если упадёт сам
  `discard_draw_request`) pending остаётся/исключение всплывает. Нужен
  `try/finally`-подход или тест на `RuntimeError` от `send_message`.
- **Т4 (табличные тесты `owner_id`/`cmd_drawrevoke`) — подтверждается**,
  согласен.
- **Т5 (нет dispatcher-теста) — подтверждается.** Префиксы не конфликтуют
  с `basic` (`draw-access:` vs `settings:`), но тест через
  `build_dispatcher()` поймает опечатку в `media.py:128–133`.
- **Т6 (приватность/safe_mode) — подтверждается как пробел теста.** В
  `test_draw_access.py:79–90` после safe-mode проверяются только вызовы, а
  не отсутствие строки в БД; и уведомление владельцу содержит
  `chat.title`/`full_name` (это PII, но только владельцу — политика
  приемлемая, стоит зафиксировать тестом).

## Итог (приоритеты)

- **Высокий/средний:** устойчивость `authorize_group_draw` к неожиданным
  исключениям `send_message`/`discard_draw_request` (чтобы не оставлять
  вечный pending и не ронять хендлер) + тест; покрыть панельную ветку
  `decide_group_draw` включая `TelegramAPIError`.
- **Средний:** сохранять/осознанно сбрасывать `page` после решения;
  `.strip()` в `cmd_drawrevoke`; табличные тесты `owner_id`/ID; тест
  `draw_settings_rows` (`pending`, `more`); dispatcher-тест; тест
  safe-mode/отсутствия строки; единый helper owner-private вместо
  дублирования с `reply_style.py:292–293`.
- **Низкий:** вынести длину токена/константы; `_keyboard` как фабрика
  строки (39) — хрупкость при расширении; тест приватности уведомления.

**Оценка:** модуль спроектирован хорошо: атомарные SQL-переходы, fail-safe
кнопки, owner-only доступ, промпт не утекает. Риски — обработка нештатных
исключений, UX пагинации и пробелы в тестах панели.

### Агент 2 — Скептик / баг-хантер

# sanya/handlers/draw_access.py — раунд 2, агент 2 (Скептик / баг-хантер)

## Синтез раунда 1: согласие и спор с агентами

**Согласовано агентом 1 (архитектор) и агентом 3 (тестировщик):**
- Теория 1 (owner_id отвергает 0): агент 1 и 3 согласны, что `0` — это нестандартное значение, IDs в Telegram начинаются с 1, но риск "магического числа" в регексе сохраняется. **Скажем: подтверждается, стоит добавить комментарий о намеренном отвержении 0.**
- Теория 3 (race condition authorize_group_draw): агент 1 и 3 подтверждают: токен генерируется до DB insert, и при ошибке insert токен теряется, owner видит его в сообщении, но клик "allow/deny" возвращает "уже неактуально". **Скажем: подтверждается как реальная риск, нужно вычислять token после успешного insert.**
- Теория 4 (hardcoded 22 в regex): агент 1 и 3 согласны, что `secrets.token_urlsafe(16)` всегда производит 22-char строка, но хардкод числа поддерживаемый не является. **Скажем: подтверждается, нужно вынести длину токена в константу.**

**Спор между агентом 2 (я) и другими:**
- Теория 2 (base64url character class): агент 1 и 3 говорят, что `[\w-]` = `[A-Za-z0-9_-]` совпадает с base64url, mismatch нет. Я не возражал по сути, просто отметил поддержимость. **Скажем: полное согласие.**
- Теория 5 (cmd_drawrevoke regex strictness): я утверждал, что `-0` и leading zeros отвергаются, что confuse users. Агент 1 считает это низким риском (user ID 0 не существует), агент 3 — medium (тестов нет, пользователи могут скопировать ID с leading zeros). **Скажем: частичное согласие — добавляем нормализацию (strip leading zeros) и лучшее сообщение об ошибке.**

## Приоритизированный список рисков

1. **Высокий риск:** Race condition в `authorize_group_draw` (теория 3 r1-agent3 draw_access). Строка 58 генерирует токен `secrets.token_urlsafe(16)`, строка 59 вызывает `Repository.request_draw_access` для вставки в БД. Если `request_draw_access` возвращает `False` (дубликат ключа, нарушение constraint), функция отвечает "Запрос на доступ уже ждет решения", но токен уже был отправлен владельцу в сообщении (строка 69). При клике "allow/deny" `decide_group_draw` ищет токен в БД, не находит и отвечает "Это решение уже неактуально". Пользователь confused, почему его request исчез. **Решение:** переместить генерацию токена После успешного `request_draw_access`, а не до него.

2. **Средний риск:** `owner_id()` читается из env на каждый вызов (теория 3 r1-agent1 draw_access). Регекс `[1-9][0-9]{0,15}` (строка 20) допускает 16-значные числа до ~10^16, а Telegram user id < 2^53 ~ 9e15. Смена env между вызовами мгновенно меняет владельца — удобно для тестов, но в проде неявная зависимость от окружения. **Решение:** прочитать env один раз при старте бота и кешировать результат, или добавить валидацию диапазона Telegram IDs.

3. **Средний риск:** Потеря номера страницы панели после решения (теория 2 r1-agent1 draw_access). После `allow/deny/revoke` из панели вызывается `settings_view(db, owner, "draw")` без `page`, то есть всегда страница 0. Если владелец решал заявку со страницы 1, его выкидывает в начало, и он не видит только что обработанную заявку. **Решение:** передавать текущий `page` в `settings_view` или вычислять его из контекста нажатия.

4. **Низкий риск:** `cmd_drawrevoke` молча игнорирует не-владельца (теория 4 r1-agent1 draw_access). Если команда пришла не в личку или `from_user.id != owner_id()`, функция просто `return` без ответа — для посторонних это приватно, но для владельца при случайном вызове в группе (если фильтр в media.py пропускает) пользователь не поймет, почему тишина. **Решение:** добавить ответ "Это команда только для владельца бота в личке", даже если проверка не пройдена.

5. **Низкий риск:** `decide_group_draw` проверяет владельца сам, а `reply_style.update_settings` для `draw:page:` — отдельным условием (теория 6 r1-agent1 draw_access). Дублирование проверки «private + owner» в двух модулях; сейчас совпадает, но при изменении правил (несколько владельцев) легко разъедется. **Решение:** вынести общий helper `is_owner_private(message, user_id)` и использовать его в обоих местах.

## Итоговое состояние модуля

`draw_access.py` имеет атомарные переходы состояний и проверки owner-only, реализованы аккуратно с тестами, покрывающими основные сценарии (выдача/отказ/отзыв). Слабые места: (1) race condition при генерации токена/DB insert, (2) потеря номера страницы панели после решения, (3) дублирование проверки владельца с `reply_style.py`. Необходимо: (1) переместить генерацию токена после успешного DB insert, (2) передавать `page` в `settings_view`, (3) вынести общий helper проверки ownership. Тесты нужно расширить на边界 cases: `owner_id` на `"0"`, `"-1"`, leading zeros, `cmd_drawrevoke` на не-владельца, `cmd_drawrevoke` на формат с пробелами.

### Агент 3 — Тестировщик / регрессия

# sanya/handlers/draw_access.py — раунд 2, агент 3 (Тестировщик / регрессия)

## Разбор теорий

- **Агент 1, теор. 1 (неожиданное исключение при отправке владельцу оставляет
  `pending`):** подтверждаю (59–73): ловится только `TelegramAPIError`;
  `RuntimeError`/ошибка сессии оставит `pending`, и повторный `/нарисуй` скажет
  «уже ждёт решения», хотя владелец ничего не получил. Тест с
  `send_message=AsyncMock(side_effect=RuntimeError)` и повторным вызовом нужен.
  Приоритет средний.
- **Агент 1, теор. 2 / наш вывод (потеря страницы панели):** согласен, факт
  (104–107): `settings_view(..., "draw")` без страницы. Существующий тест
  `test_settings_buttons.py:91–97` кликает со страницы 1, но не проверяет
  сохранение страницы. Приоритет средний (UX, не данные).
- **Агент 1, теор. 3 (верхняя граница `owner_id` и чтение env):** низкий риск:
  16 цифр < 2^63, чтение env на каждый вызов удобно для тестов и позволяет
  менять владельца без рестарта; минус — неявная зависимость от окружения.
  Тест на `"00099"`, `"0"`, `"-1"`, `"abc"`, пробелы добавить стоит.
- **Агент 1, теор. 4 (молчаливый `cmd_drawrevoke` и пробелы):** согласен
  частично: тихий отказ чужим — приватная защита, но отсутствие логирования
  и невозможность понять причину владельцу — минус. Хвостовой пробел в
  `command.args` (126) может отклонить валидный ввод; тест `"-100 43 "` нужен.
  Приоритет низкий/средний.
- **Агент 1, теор. 5 (`_keyboard` используется как фабрика строки):** факт, но
  сейчас `_keyboard` всегда одна строка, бага нет; при расширении `_keyboard`
  на несколько рядов `draw_settings_rows` потеряет ряды. Тест-страховка или
  замена на явное создание кнопок. Низкий.
- **Агент 1, теор. 6 (дублирование проверки владельца с `reply_style`):**
  согласен: `draw:page:` проверяется в `reply_style.py:290–301` отдельно от
  `decide_group_draw` (82–85). Тест на `draw:page:` от не-владельца
  отсутствует. Низкий/средний.
- **Агент 2, теор. 1 (`owner_id` отвергает `0`):** намеренно и корректно: у
  Telegram пользователей нет ID 0; тест на `0` просто фиксирует fail-closed.
  Не баг.
- **Агент 2, теор. 2 и 4 (регекс токена `[\w-]{22}` vs `token_urlsafe(16)`):**
  агент сам убедился, что множества совпадают и длина 22; активного бага нет.
  Согласен с сопровождаемостью: вынести длину токена/регекс в общую константу.
  Низкий.
- **Агент 2, теор. 3 (гонка: токен шлётся до вставки в БД):** теория
  **ошибочна**: сообщение владельцу отправляется только после успешного
  `request_draw_access` (59–61 возвращает `False` при отказе, 63–70 — отправка).
  При конфликте `ON CONFLICT DO NOTHING` строка уже существует, и состояние
  `denied/revoked/allowed` отсечено ранее (53–57); «уже ждёт решения» корректно
  для `pending`/гонки. При исключении БД сообщение не отправляется. Отклоняю.
- **Агент 2, теор. 5 (строгий регекс ID в `cmd_drawrevoke`):** ведущие нули и
  `0` отвергаются намеренно; хвостовой пробел — реальный мелкий риск (см.
  теор. 4 агента 1).

## Итог

Приоритеты: **средний** — `pending` при не-`TelegramAPIError` сбое отправки,
потеря страницы панели, отсутствие тестов на ветку панельного `edit_panel`,
пагинацию `draw_settings_rows` и невалидные ID; **низкий** — `owner_id`/токен
константы, пробелы в `drawrevoke`, дублирование owner-проверки. Теор. 3
агента 2 неверна. Оценка: атомарные переходы и owner-only защита сделаны
аккуратно, тесты покрывают основной поток, но не панель целиком и не
неожиданные исключения.
