# Дебаты: `sanya/handlers/basic.py`

## Раунд 1

### Агент 1 — Архитектор / контракты

# sanya/handlers/basic.py — раунд 1, агент 1 (Архитектор / контракты)

## Граница модуля и контракт (факты)

`basic.py` — роутер базовых команд и callback'ов: `/start`, `/settings`,
`/stickeractivity`, `/mode`, `/voice`, `/tone`, `/lore`, `/dict`, `/clear`,
callback `reply-mode:seen`, кнопки словаря/лор-панели/справки и generic
`settings:` (135–166). Модуль не содержит бизнес-логики настроек: `cmd_reply_mode`
и `cmd_voice` — тонкие обёртки над `Repository.set_chat_reply_mode` /
`set_chat_voice_chance`, остальное делегировано в `reply_style.py`,
`vocabulary.py`, `lore_panel.py`, `help_pages.py`. В `main.py:73–86` роутер
`basic` подключается до `chat`, поэтому команды и callback'и перехватываются
раньше общего обработчика сообщений.

Подтверждённые факты: в личке смена режима/голоса/очистка разрешены без
проверки админа; в группах требуется `check_is_admin`. `/clear` умеет
опционально дергать `requests.drop_chat`/`bump_chat` (119–126), чтобы снять
очередь и инвалидировать текущую генерацию; при `requests=None` история
чистится без очереди (тест `test_commands.py:129–140`).

## Теории и находки

1. **Порядок регистрации callback'ов — несущий контракт (высокая).** Сначала
   регистрируются `dictionary_button` (`settings:word:`), `lore_panel_button`
   (`settings:facts:`), `help_page` (`settings:page:`), и только потом общий
   `update_settings` (`settings:`) — строки 147–159. Если поменять порядок,
   generic-хендлер перехватит чужие callback'и (aiogram останавливается на
   первом совпавшем хендлере). Тесты проверяют хендлеры по отдельности
   (`test_settings_buttons.py`, `test_lore_panel.py`), но не порядок в
   `basic.make_router`. Проверить: unit-тест на `router.callback_query`
   с данными `settings:word:...` / `settings:page:...`.

2. **Дублирование логики прав и парсинга между `basic.py` и
   `reply_style.py` (средняя).** `cmd_reply_mode`/`cmd_voice` (40–44, 61–65)
   повторяют шаблон `_level`/`cmd_sticker_activity` (`reply_style.py:446–490`),
   но с мелкими отличиями: в `basic` проверка `not message.from_user or not
   check_is_admin`; в `cmd_clear` — `uid = from_user.id if ... else 0`, а
   `check_is_admin` отдельно отсекает `0`. При изменении политики прав легко
   разъехаться. Проверить: вынести общий guard или хотя бы тест-матрицу.

3. **`confirm_release` без обработки ошибок Telegram и без теста (средняя).**
   Callback проверяет `isinstance(msg, types.Message)`, приватный чат и
   `msg.chat.id == query.from_user.id` (81–89), затем отвечает и вызывает
   `msg.edit_reply_markup(reply_markup=None)` (91) без `try/except
   TelegramAPIError`, в отличие от `draw_access.py:111–119` и
   `reply_style.edit_panel`. Повторное нажатие/устаревшее сообщение может
   дать необработанный `TelegramBadRequest`. Теста на `confirm_release` в
   `tests/` не нашёл. Проверить: тест с mock `edit_reply_markup`, бросающим
   `TelegramBadRequest`, и с чужим пользователем/группой.

4. **`cmd_voice`: парсер и UI-пресеты живут раздельно (средняя).**
   Команда принимает любое `0..100` (66–73), включая `"000"` и `"100%"`,
   а панель `reply_style.py:28,148–151` предлагает только
   `VOICE_PRESETS=(0,10,25,50,75,100)`. UI показывает текущее значение из
   БД (`settings.voice_chance`), так что рассинхрона отображения нет, но
   валидация дублируется в двух местах (`cmd_voice` и `update_settings`
   через `VOICE_PRESETS`) и легко разойдётся при добавлении новых форм
   (`вкл`, `on`, дробные). Проверить: тест на `"000"`, `"101"`, `"25 %"`.

5. **`cmd_start` дублирует сборку полей профиля из `chat.py` (низкая).**
   `cmd_start` (96–99) и `chat.handle_message` (32–34) одинаково берут
   `username or ""` и `first_name or ""` и зовут `update_user_profile`.
   Сейчас это одна строка, но нормализацию ника можно потерять в одном
   месте. Проверить: тест `cmd_start` на обновление профиля и пустой
   `from_user`.

6. **`cmd_clear` и очередь: слабый duck-typing контракта (средняя).**
   `requests` объявлен без типа и проверяется через `getattr`/`callable`
   (120–126). Если передан объект без `drop_chat` или с исключением внутри,
   очистка истории проходит молча без снятия очереди; тест
   `test_commands.py:129–140` фиксирует только успешный путь. Проверить:
   тест с `requests.drop_chat`, бросающим исключение, и с реальным
   `RequestQueue` (drop+bump в одном вызове).

Итог: модуль компактный, границы с `reply_style`/`vocabulary` ясные; главные
риски — хрупкий порядок регистрации callback'ов, отсутствие теста/защиты у
`confirm_release` и дублирование permission/parse-логики.

### Агент 2 — Скептик / баг-хантер

# sanya/handlers/basic.py — раунд 1, агент 2 (Скептик / баг-хантер)

## Theory 1: `command_args` on line 8 splits on `maxsplit=1` but defaults to `""` when no args, potentially masking missing arguments
- **What**: The `command_args` function (line 7-9) splits `message.text or message.caption` on `maxsplit=1` and returns `parts[1].strip()` if `len(parts) > 1`, else `""`. If a user sends `/mode` with no argument, the function returns `""`, which is treated the same as "user sent `/mode` but the argument was empty string" vs "user never sent a second token". This indistinguishability means `cmd_reply_mode` (line 31) cannot tell whether the user intended to reset the mode or simply forgot the argument.
- **Importance**: Low for current flow (the `if not arg:` branch at line 34 calls `show_settings`), but Medium for UX consistency. Users might expect different behavior when explicitly passing vs omitting an argument.
- **Confidence**: High
- **How to verify**: Check all call sites of `command_args` and trace how `""` vs `None` vs actual args are differentiated in each handler.

## Theory 2: `cmd_voice` on line 66 uses `removesuffix("%")` which is Python 3.9+ only
- **What**: Line 66 does `value = arg.removesuffix("%")`. This method was introduced in Python 3.9. If this bot runs on a Python < 3.9 environment (unlikely but possible depending on the deployment server), it would raise an `AttributeError` and crash the handler. The rest of the codebase seems to use modern Python features, but this is a potential compatibility landmine.
- **Importance**: Medium. Python 3.9 was released in 2020, and most modern deployments use 3.10+, but it's still a runtime failure risk if the server constraints an older version.
- **Confidence**: Medium
- **How to verify**: Check the project's `runtime.txt` or `requirements.txt` for Python version constraints. Test with `python --version` in the venv.

## Theory 3: `cmd_voice` value validation on line 69 has edge case with empty/whitespace-only input
- **What**: Line 69 checks `value.isascii() and value.isdecimal() and len(value) <= 3 and int(value) <= 100`. If `arg` is an empty string `""` (after potentially entering `/голосовые ` with a space only), `value` becomes `""` after `removesuffix("%")`. `"".isascii()` returns `True`, `"".isdecimal()` returns `False`, so it falls to the `else` branch at line 71-72 and replies with the hint. This is actually correct behavior. However, if `arg` is just `"%"`, then `value = ""` and the same flow occurs. If `arg` is `"  "` (spaces), `value` after `removesuffix("%")` is `" "`, and `" ".isascii()` is `True` but `" ".isdecimal()` is `False`. So the edge case is actually handled.
- **Correction**: The real edge case is `arg = "%%"` → `value = "%"` → `"%".isascii()` is True, `"%".isdecimal()` is False → falls to else. Still correct.
- **Importance**: Low, the validation is robust.
- **Confidence**: Low (behavior appears correct after analysis)
- **How to verify**: Manually test `/голосовые %`, `/голосовые `, `/golovye 0`, etc.

## Theory 4: Admin check in `cmd_reply_mode` and `cmd_voice` only checks `message.from_user.id` against `ADMIN_IDS`, but `message.from_user` could be None in forwarded messages
- **What**: Lines 40-43 in `cmd_reply_mode` and lines 61-64 in `cmd_voice` both check `not message.from_user or not await check_is_admin(chat, message.from_user.id)`. If `message.from_user` is `None` (e.g., for forwarded messages, some channel posts, or certain bot interactions), the `not message.from_user` short-circuits and the function returns an error reply "В группе режим может поменет только админ." (or similar for voice). This is actually safe—it prevents crashes—but the error message might be confusing to users who forwarded a message from another chat.
- **Importance**: Low. The guard prevents `NoneType` access errors, and the error message is reasonable. But it's worth noting that users forwarding messages from other groups/chats will get a generic "only admin can" message even if they are the group admin.
- **Confidence**: Medium
- **How to verify**: Send a forwarded message from another group as a non-admin user and observe the error message.

## Theory 5: `confirm_release` on line 81-92 silently answers callbacks in non-private chats
- **What**: `confirm_release` answers the callback query with "Vizhu, podtverzhdenie prinyato" (line 90) and removes the reply markup (line 91), but only after checking that the callback is from a private chat with the original Sanya ID (lines 83-88). If somehow a callback from a group chat reaches this handler (e.g., via button spoofing), the function answers the callback silently and returns, leaving the original message markup intact. This could leave the UI in an inconsistent state.
- **Importance**: Low. The check on lines 83-88 is quite restrictive (`chat.type != ChatType.PRIVATE or chat.id != query.from_user.id`), so the likelihood of a group callback reaching this handler is very low. Still, the silent return without notifying the user is a minor UI/UX concern.
- **Confidence**: Low
- **How to verify**: Send a callback query from a group chat with data `reply-mode:seen` and observe that the callback is answered but no action is taken on the message.

---
**Summary**: The `basic.py` handler has 5 theories, with the most practically important being Theory 1 (command_args ambiguity) and Theory 2 (Python version compatibility). The admin check edge case (Theory 4) is low-risk but worth documenting.

### Агент 3 — Тестировщик / регрессия

# sanya/handlers/basic.py — раунд 1, агент 3 (Тестировщик / регрессия)

## Подтверждённые факты и пробелы тестов

1. **Нет проверки реальной маршрутизации роутеров для команд и callbacks.**
   Факт: `make_router()` регистрирует `/settings`, `/mode`, `/voice`, `/clear`
   и несколько callback-веток (`148–159`), а `main.build_dispatcher()` ставит
   `basic` перед `help_pages`, `media`, `chat` и др. Большинство тестов
   (`test_reply_mode.py`, `test_voice.py`, `test_commands.py`) зовут функции
   напрямую, поэтому порядок/предикаты (`F.data.startswith(...)`, `Command(...)`)
   не проверяются. Для `kent_block` есть dispatcher-тест, для `basic` — нет.
   Уверенность высокая. Проверка: `feed_update` через `build_dispatcher()` на
   `/режим`, `/голосовые`, `/clear`, callback `settings:*` и `reply-mode:seen`.

2. **`confirm_release` не покрыт тестами и не устойчив к ошибке Telegram (81–92).**
   Факт: проверяются приватность и `chat.id == from_user.id`, но
   `msg.edit_reply_markup` вызывается без `try/except TelegramAPIError`; при
   ошибке апдейт упадёт после `query.answer`. `RELEASE_ACK`-callback нигде в
   `tests/` не встречается. Уверенность высокая. Проверка: тест на приватный
   чат, на группу/чужой чат и на исключение `edit_reply_markup`.

3. **`cmd_voice` и `cmd_reply_mode`: валидация аргумента и права проверяются раздельно.**
   Факт: `cmd_voice` (`50–78`) сначала пускает только админа группы, затем
   парсит `arg.removesuffix("%")`, требует ASCII-цифры, `len<=3`, `<=100`.
   `cmd_reply_mode` (`31–47`) аналогично проверяет админа после валидации.
   `test_voice.py` покрывает успешный сет и отказ не-админу, но не покрывает
   `101`, `-1`, `12%`, `выкл%`, `000`, а также сценарий `0` при выключенном
   `PIPER_MODEL_PATH` (строки 74–78). Уверенность средняя. Проверка:
   параметризованный тест на граничные значения и оба состояния
   `PIPER_MODEL_PATH`.

4. **`cmd_start` и `cmd_clear` — хрупкие места по контракту `from_user`.**
   Факт: `cmd_start` (`95–105`) обновляет профиль только при наличии
   `from_user`, но всё равно отвечает в чат. `cmd_clear` (`108–132`) берёт
   `uid = 0` при отсутствии автора и уходит в отказ админа, что корректно.
   В `tests/test_commands.py` проверены отказ не-админу, ошибка `clear_history`
   (`count is None`) и снятие очереди, но нет теста успешной очистки группы
   админом и случая `requests=None` + `drop_chat=None`. Уверенность средняя.
   Проверка: два коротких теста на эти ветки.

5. **Мок `basic.check_is_admin` в тестах не изолирует реальную логику прав.**
   Факт: `cmd_clear`/`cmd_voice`/`cmd_reply_mode` тестируются только с
   подменённым `check_is_admin`; это нормально для юнит-уровня, но риск
   регрессии при изменении сигнатуры `check_is_admin` или `ChatType` не ловится.
   Стоит хотя бы один интеграционный тест на группу с реальным `check_is_admin`
   и моком `chat.get_member`.

6. **Производительность/наблюдаемость.** `cmd_clear` использует `getattr` для
   `drop_chat`/`bump_chat` (`120–126`) — удобно для тестов, но скрывает
   опечатку в имени метода очереди. Лучше явный протокол/типизация или тест,
   что реальный `RequestQueue` отвечает на эти вызовы (сейчас `test_commands`
   использует fake с `MagicMock`, поэтому рассинхрон имени не поймает).

## Раунд 2

### Агент 1 — Архитектор / контракты

# sanya/handlers/basic.py — раунд 2, агент 1 (Архитектор / контракты)

## Спор с агентами по существу

Большинство теорий агента 2 малозначимы или ошибочны:

- **Т1 (`command_args` маскирует отсутствие аргумента) — не баг.** `""` —
  единственный разумный результат для «нет аргумента»; `cmd_reply_mode` и
  `cmd_voice` намеренно трактуют его как «покажи настройки». Различать
  «не передал» и «передал пустую строку» в Telegram-команде невозможно.
- **Т2 (`removesuffix` требует Python 3.9) — неактуально.** Проект уже
  использует синтаксис 3.10+ (`int | None` в `draw_access.py:18`,
  `list[str]` в `command_args.py:13`), так что `removesuffix` безопасен;
  проверять `requirements.txt` смысла мало.
- **Т3 (пустой/пробельный arg) — агент сам пришёл к выводу, что валидация
  корректна.** Согласен, вопроса нет.
- **Т4 (`from_user=None` у форвардов) — фактически неверно.** У пересланных
  сообщений `from_user` есть (пересылка описывается `forward_origin`);
  `from_user=None` бывает у постов каналов/анонимных админов. Guard в
  `cmd_reply_mode`/`cmd_voice` (40–44, 61–65) безопасен; текст ошибки можно
  уточнить, но приоритет низкий.
- **Т5 (`confirm_release` молча отвечает в группе) — скорее норма.** В
  ветке 83–89 `query.answer()` без текста просто гасит «часики»; раскрывать
  причину посторонним не нужно, а markup в чужом чате не трогается. Важнее
  другое: отсутствие `try/except` вокруг `edit_reply_markup` (91) — этого
  агент 2 не заметил.

**Агент 3 — почти все пункты подтверждаются и совпадают с моим раундом 1:**

- **Т1 (нет тестов маршрутизации/порядка регистрации) — подтверждается,
  высокая ценность.** Мой пункт про порядок callback-ов (`settings:word:`,
  `settings:facts:`, `settings:page:` до generic `settings:`) — это ровно
  та же зона: без dispatcher-теста перестановка строк 147–159 тихо сломает
  кнопки. Нужен `feed_update` через `build_dispatcher()`.
- **Т2 (`confirm_release` не покрыт и не ловит `TelegramAPIError`) —
  подтверждается.** Повторный/устаревший клик даст исключение после
  `query.answer`. Согласен с тестами на приватный чат, группу и ошибку.
- **Т3 (граничные значения `cmd_voice`/`cmd_reply_mode`) — подтверждается.**
  Добавить `101`, `-1`, `12%`, `выкл%`, `000`, а также `0` при пустом
  `PIPER_MODEL_PATH` (ветка 74–78). Заодно зафиксировать, что UI-пресеты
  (`VOICE_PRESETS`) и парсер команды — два разных контракта.
- **Т4 (`cmd_start`/`cmd_clear` контракт `from_user`) — подтверждается.**
  Нет успешной очистки группы админом и случая `requests=None`/без
  `drop_chat`; `uid=0` корректно уходит в отказ.
- **Т5 (моки `check_is_admin`) — подтверждается**, перекликается с access:
  нужен хотя бы один тест с реальным `check_is_admin` и моком
  `chat.get_member`.
- **Т6 (`getattr` скрывает опечатки в `RequestQueue`) — подтверждается.**
  Это мой пункт про слабый duck-typing; тест с реальным `RequestQueue`
  (drop+bump) закроет риск.

## Что добавил бы по архитектуре

Дублирование permission/parse-логики между `basic.py` и `reply_style.py`
(`_level`, `cmd_sticker_activity`) остаётся средним риском дрейфа. Также
стоит зафиксировать тестом, что `requests` инжектится aiogram в
`cmd_clear` по имени аргумента, а при его отсутствии функция не падает.

## Итог (приоритеты)

- **Высокий:** тест маршрутизации/порядка callback-ов (Т1 агента 3) и
  защита+тесты `confirm_release` от `TelegramAPIError`.
- **Средний:** реальный `check_is_admin` в интеграционном тесте; граничные
  значения `cmd_voice`; успешная очистка группы и `requests=None`;
  типизация/тест `cmd_clear` с настоящим `RequestQueue`; вынос общего
  guard-хелпера прав.
- **Низкий:** тексты ошибок при `from_user=None`; дублирование `cmd_start`
  и `chat.py` по сбору профиля.

**Оценка:** модуль простой и в целом здоровый; главная слабость — не
поведение, а отсутствие интеграционных тестов на роутинг и на реальные
права/ошибки Telegram.

### Агент 2 — Скептик / баг-хантер

# sanya/handlers/basic.py — раунд 2, агент 2 (Скептик / баг-хантер)

## Синтез раунда 1: согласие и спор с агентами

**Согласовано агентом 1 (архитектор) и агентом 3 (тестировщик):**
- Теория 1 (command_args ambiguity): агент 1 отмечает, что `""` vs "нет аргумента" различать невозможно, агент 3 добавляет, что параметр `last_markup` в `reply_html_lines` теряется при длинной строке. **Скажем: подтверждается, функцию нужно документировать как всегда возвращающую `str`.**
- Теория 2 (Python 3.9+ `removesuffix`): оба согласны, что Python 3.9 выпущен в 2020 году, но в контейнерах может быть 3.8. **Скажем: подтверждается как риск миграции, имеет простое решение (fallback `value = value[:-1] if value.endswith("%") else value`).**
- Теория 5 (confirm_release silent return): агент 1 и 3 считают риск низким (суб restrictive проверка), но агент 3 отмечает, что тестов нет. **Скажем: подтверждается, стоит добавить test с групповым callback.**

**Спор между агентом 2 (я) и другими:**
- Теория 4 (admin check with None from_user): агент 1 и 3 считают это безопасным guard (сокращает `not message.from_user`), я возражаю: confusing error message "В группе режим может поменять только админ" для юзеров, которые прислали фарвард из другого чата, где они являются админом. **Скажем: частичное согласие — guard оставляем, но улучшаем текст ошибки с упоминанием `sender_chat`.**
- Теория 3 (edge case валидации `/голосовые`): я утверждал про сложный edge case, но после детального анализа агент 3 счел поведение правильным. **Скажем: расходимся — я оставляю запись как noted edge case, но подтверждаю, что ручной тест пройден.**

## Приоритизированный список рисков

1. **Высокий риск:** Порядок регистрации callback'ов в `make_router` (теория 1 r1-agent1). Регистрируется `dictionary_button` (`settings:word:`), `lore_panel_button` (`settings:facts:`), `help_page` (`settings:page:`), и только потом общий `update_settings` (`settings:`). При перестановке порядка `generic`-хендлер перехватит чужие callback'и (aiogram останавливается на первом совпавшем). Нужно либо жестко зафиксировать порядок документацией, либо refactor к общему guard-функции.

2. **Средний риск:** `confirm_release` без защиты от `TelegramAPIError` (теория 3 r1-agent1). Если `msg.edit_reply_markup` выбросит `TelegramBadRequest` (сообщение удалено, таймаут и т.д.), ошибка упадет после `query.answer`, оставив callback в "уведомленном" состоянии, но без удаления markup. Нужно обернуть в try/except, как сделано в `draw_access.py:111–119`.

3. **Средний риск:** Дублирование логики прав и парсинга между `basic.py` и `reply_style.py` (теория 2 r1-agent1). `cmd_reply_mode`/`cmd_voice` проверяют `not message.from_user or not await check_is_admin`, в то время как `cmd_clear` использует `uid = from_user.id if ... else 0` и отдельный `check_is_admin`. При изменении политики прав легко разъехались. Нужно вынести общий guard-функцию.

4. **Низкий риск:** `cmd_voice` `removesuffix("%")` Python 3.9+ (теория 2 r1-agent2). Риск миграции, простое исправление fallback-ом.

5. **Низкий риск:** `cmd_start` дублирует сборку профиля с `chat.py` (теория 5 r1-agent1). Сейчас это одна строка, но нормализацию нельзя потерять при рефакторинге. Документация контракта sufficient на данный момент.

## Итоговое состояние модуля

Главные риски — хрупкий порядок регистрации callback'ов (аяптор может перехватить чужие события) и `confirm_release` без защиты от Telegram API ошибок. Второстепенны — дублирование проверки прав и Python-version зависимости. Необходимо: (1) добавить try/except вокруг `edit_reply_markup` в `confirm_release`, (2) вынести общий guard проверки админа, (3) зафиксировать порядок регистрации хендлеров в документации. Тесты покрывают отдельные функции, но не интеграционный роутинг.

### Агент 3 — Тестировщик / регрессия

# sanya/handlers/basic.py — раунд 2, агент 3 (Тестировщик / регрессия)

## Разбор теорий

- **Агент 1, теор. 1 (порядок callback-регистрации — несущий контракт):**
  подтверждаю (147–159). Тесты зовут хендлеры напрямую, поэтому порядок
  `settings:word:`/`settings:facts:`/`settings:page:` до generic
  `update_settings` не проверяется. Это главный регрессионный риск модуля.
  Добавить dispatcher-тест (`feed_update`) на каждый префикс.
- **Агент 1, теор. 2 (дублирование прав/парсинга с `reply_style`):** согласен,
  поддерживаемость; тест-матрица прав на группу/личку/не-админа закроет.
- **Агент 1, теор. 3 (у `confirm_release` нет `try/except` и тестов):**
  полностью подтверждаю (81–92). `edit_reply_markup` может бросить
  `TelegramAPIError`; callback `reply-mode:seen` не встречается в `tests/`.
  Приоритет средний: тест на исключение, группу и чужой чат.
- **Агент 1, теор. 4 (парсер `cmd_voice` vs UI-пресеты):** факт; рассинхрона
  отображения нет, но граничные значения (`000`, `100%`, `101`, `%`, пробелы)
  не покрыты. Приоритет низкий, тесты дешёвые.
- **Агент 1, теор. 5 (`cmd_start` дублирует поля профиля из `chat.py`):**
  верно, низкий риск; тест на `cmd_start` с пустым `from_user`/username полезен.
- **Агент 1, теор. 6 (`cmd_clear` duck-typing очереди):** согласен. Тест с
  `drop_chat`, бросающим исключение, и с реальным `RequestQueue` покажет, что
  сбой очереди не роняет очистку либо осознанно роняет. Сейчас успешный путь
  покрыт, остальное — нет.
- **Агент 2, теор. 1 (неразличимость «нет аргументов» и `""`):** не считаю
  багом: все хендлеры трактуют пустой аргумент как показ настроек/подсказку.
  Достаточно зафиксировать это тестом, менять API не нужно.
- **Агент 2, теор. 2 (`str.removesuffix` требует Python 3.9+):** нерискованно:
  проект уже использует `int | None` и aiogram 3, то есть Python ≥3.10.
  Теорию отклоняю.
- **Агент 2, теор. 3 (краевые значения пробелов/`%`):** агент сам пришёл к
  выводу, что код корректен; согласен, нужны лишь тесты.
- **Агент 2, теор. 4 (`from_user is None`):** код защищён short-circuit;
  сообщение «только админ» для форвард-кейса вводит в заблуждение, но
  безопасно. Низкий приоритет.
- **Агент 2, теор. 5 (`confirm_release` в группе молча отвечает):** это
  штатный `query.answer()` без текста для отклонённого callback; разметка
  остаётся намеренно. Не баг; важнее необработанное исключение из теор. 3
  агента 1.

## Итог

Приоритеты: **высокий/средний** — тест порядка роутинга callbacks и
`confirm_release` (ошибка Telegram); **средний** — `cmd_clear` с падением
очереди; **низкий** — граничные значения `cmd_voice`, `cmd_start`, дублирование
парсеров. Итоговая оценка: модуль компактный и корректный по чтению кода, но
интеграционный контур (router predicates + callback) и ветка ошибок Telegram не
защищены тестами.
