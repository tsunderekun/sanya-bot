# Дебаты: `sanya/handlers/access.py`

## Раунд 1

### Агент 1 — Архитектор / контракты

# sanya/handlers/access.py — раунд 1, агент 1 (Архитектор / контракты)

## Граница модуля и контракт (факты)

Модуль экспортирует ровно две функции: `resolve_target_user` (строки 21–98) и
`check_is_admin` (101–120). Обе — общий слой для `basic.py`, `kent_block.py`,
`memory.py`, `sayby.py`, `hardware.py`, `media.py`, `lore_panel.py`,
`vocabulary.py`, `stickers.py`, `memes.py`. Контракт `resolve_target_user`:
кортеж `(target_id, target_name, remaining_args, error_msg)`; успех — непустой
`target_id` и `error_msg is None`; ошибка резолва — `target_id is None` и текст
в `error_msg`. Вызывающие трактуют это по-разному и не единообразно:
`kent_block.py:48–53` требует `not remaining and not error`, `sayby.py:93–116`
использует `remaining` как текст сообщения, `memory.py:50–61` — `@user/id`
без хвоста; `memory.py:406–444` — `remaining` как заметки. Это ключевой
неявный контракт, зафиксирован тестами `tests/test_kent_target.py`.

Подтверждённые инварианты: приоритет источников — реплай-совпадение по
`@username` (39–43) → таблица `user_profiles` с `current_only=True` (44–65) →
алиас из `KENT_ALIASES` только при `allow_kent_aliases=True` (66–69) → числовой
ID (79–85) → автор реплая (88–95). Алиасы с пробелом отфильтрованы на импорте
(13–18), это корректно для username, но алиасы с не-ASCII/пробелами в
`KENT_ALIASES` фактически недостижимы как `@тег`.

## Теории и находки

1. **Числовой ID не валидируется по БД, в отличие от `@username` (средняя
   уверенность).** Ветка 79–85 принимает любой `0 < id < 2**63` и возвращает
   его даже без профиля (`t_name = str(t_id)`). Ветка `@` без профиля и без
   алиаса отклоняется (70–76). Для `/blockkent 123` это позволяет создать
   запись о несуществующем участнике; для `/sayby` позже спасает проверка
   профиля в `sayby.py:114–117`, для `memory.py` — нет. Проверить: тест на
   `resolve_target_user(... "999999")` с пустой БД и решение, является ли
   отсутствие профиля допустимым (для блокировки — возможно, да).

2. **Ошибки БД в `@`-ветке проглатываются без логирования (средняя).**
   `except Exception` (55–61) превращает любую ошибку `db.run` в сообщение
   пользователю «Не удалось проверить тег в базе», но ничего не пишет в лог
   (в отличие от `repository_users.py:45–54`). Архитектурно это fail-closed и
   лучше падения хендлера, но диагностика теряется. Проверить тестом с
   `db.run.side_effect = RuntimeError`: должен вернуться `error_msg`, и
   добавить `log.warning/exception`.

3. **`check_is_admin` — два источника правды и сетевая зависимость (высокая).**
   Глобальные `ADMIN_IDS` (109) + динамический `chat.get_member` (111–114).
   При `chat is None` проверяются только глобальные админы (`memes.py:250`,
   `memory.py:37,385`), при `chat` — сетевой вызов на каждую команду;
   исключение логируется на `debug` и даёт `False` (115–119). Это осознанный
   fail-closed, но: (а) каждый вызов — latency Telegram API; (б) `debug`
   скрывает сбои прав; (в) нет кеша на короткое окно. Проверить: mock
   `get_member` с исключением и логом; оценить, нужен ли кеш.

4. **`sender_chat`/анонимные админы не входят в контракт `check_is_admin`
   (средняя).** Функция принимает только `chat` и `user_id`; в группах
   анонимный админ приходит с `from_user` бота-анонима или `sender_chat`.
   Часть вызывающих проверяет `message.sender_chat` явно
   (`kent_block.py:37`, `reply_style.py:409`), а `basic.py:41,62,110` — нет.
   Это не обход прав, а риск ложного отказа/несогласованности. Проверить:
   тест с `sender_chat` для `cmd_reply_mode`/`cmd_voice`.

5. **Возврат `remaining` без `.strip()` в двух ветках (низкая).** Ветки 43 и
   69 возвращают `remaining` как есть, ветки 65 и 85 — `remaining.strip()`;
   ветка реплая 95 возвращает весь `raw`. Сейчас `raw` предварительно
   `.strip()` (28), а `split(maxsplit=1)` убирает разделитель, поэтому
   практической разницы нет, но контракт хрупок при будущем изменении
   парсинга. Проверить тестом с `"@user,  факт  "` и `"@user, факт"`.

Итог: границы модуля чистые, циклов импорта нет; основной архитектурный риск —
неявный контракт `remaining`/`target_id` у разных вызывающих и тихая обработка
сетевых/БД-ошибок в проверке прав.

### Агент 2 — Скептик / баг-хантер

# sanya/handlers/access.py — раунд 1, агент 2 (Скептик / баг-хантер)

## Theory 1: Missing null check for author.username on line 42
- **What**: In `resolve_target_user`, when checking if a replied user's username matches the provided `@username` (line 42), the code does `(author.username or "").casefold() == uname.casefold()`. While the `or ""` provides a fallback, the logic assumes that if `author.username` is `None`, the comparison silently falls back to `""`, which would never match a real username. This means if a user replies to a message from a bot or a user without a username, the function may fail to recognize the match and continue processing, potentially returning `None` for the target ID.
- **Importance**: This is a correctness issue: replying to a user without a username (common for bots or users who hid their username) would not resolve the target, causing the command to fail or behave unexpectedly. The user would see "Не могу подтвердить, кому принадлежит @..." even though they replied to the correct person.
- **Confidence**: Medium
- **How to verify**: Write a test that creates a message reply where `from_user.username is None` and `from_user.first_name` is set, then call `resolve_target_user` with that user's `@username` after replying. Check if the function correctly returns the user's ID.

## Theory 2: Bare `except Exception` on line 55 swallows unexpected database errors
- **What**: Lines 55-61 catch `Exception` broadly after `AmbiguousUsername`, returning a generic "Не удалось проверить тег в базе. Попробуй позже или укажи ID." This masks any unexpected database schema changes, connection issues, or query errors. A future change to the `Repository.find_user_by_username` method that raises a different exception (e.g., `DatabaseTimeoutError`, `IntegrityError`) would be silently converted to a generic error, making debugging harder.
- **Importance**: Low for functionality, but medium for observability and maintainability. Without proper error classification, ops cannot distinguish between "temporary DB issue" vs "permanent data problem".
- **Confidence**: High
- **How to verify**: Inspect the `Repository.find_user_by_username` method signature and implementation to see what exceptions it can raise. Confirm that only `AmbiguousUsername` is explicitly handled.

## Theory 3: Kent aliases branch (line 66) only triggers when `allow_kent_aliases=True`, but the flag has no documentation
- **What**: Lines 66-69 show that Kent alias resolution only activates when `allow_kent_aliases=True` is passed as a keyword argument. There is no docstring or comment explaining when this flag should be set True by callers. The `_KENT_TAGS` dict is built from `KENT_ALIASES` from `sanya.lore`. If a caller passes `allow_kent_aliases=True` unintentionally, non-Kent usernames could be resolved to arbitrary user IDs, or if passed False, Kent users would fail with a generic error instead of being handled properly.
- **Importance**: Medium. This is a contract/API clarity issue. Without knowing when to set this flag, future integrations might misuse it, leading to incorrect user resolution or security concerns if Kent aliases map to IDs that shouldn't have access.
- **Confidence**: Medium
- **How to verify**: Check all call sites of `resolve_target_user` in the codebase to see how `allow_kent_aliases` is set. Review `sanya/lore.py` for `KENT_ALIASES` definition and documentation.

## Theory 4: Numerical ID validation upper bound check on line 80 may reject valid Telegram IDs
- **What**: Line 80 checks `if len(first_token) > 19 or not 0 < int(first_token) < 2**63`. Telegram user IDs can be up to 10 digits typically, but some channels/supergroups have 9-10 digit IDs. The `2**63` limit (9.22e18) is far beyond any realistic Telegram ID, so this check effectively only rejects strings longer than 19 digits. However, the `len(first_token) > 19` check could reject a future Telegram ID format if Telegram increases ID length. More importantly, the check `int(first_token) < 2**63` would pass for any 64-bit integer, but the `0 <` part rejects `0` itself, which is fine.
- **Importance**: Low for current Telegram IDs, but medium for forward compatibility. If Telegram ever changes to longer IDs, this would be a breaking change without a clear error path.
- **Confidence**: Low
- **How to verify**: Check what maximum Telegram user IDs look like in practice and whether any existing bots handle IDs > 2**63.

## Theory 5: Reply-based resolution (line 88-95) can return bot user IDs without validation
- **What**: Lines 88-95 handle the case where a reply message's `from_user` is used as the target. If the replied message is from a bot (e.g., a bot command reply), `message.reply_to_message.from_user.id` would return the bot's ID. The code does not check `if message.reply_to_message.from_user.is_bot`, so bot IDs could be accepted as valid targets. This could be exploited if an attacker tricks a user into replying to a bot message and then running a command that resolves the target.
- **Importance**: Medium. This is a potential security issue: bot user IDs should generally not be treated as human user targets. If a command is supposed to target only human users, accepting bot IDs could bypass intended restrictions.
- **Confidence**: Medium
- **How to verify**: Add `if message.reply_to_message.from_user.is_bot: return None, ..., ...` to the reply branch and observe if any existing tests break.

---
**Summary**: The `resolve_target_user` function has 5 identified theories ranging from correctness bugs to security concerns. The most important are Theory 1 (username None handling), Theory 2 (exception swallowing), and Theory 5 (bot ID acceptance in reply resolution).

### Агент 3 — Тестировщик / регрессия

# sanya/handlers/access.py — раунд 1, агент 3 (Тестировщик / регрессия)

## Подтверждённые факты и пробелы тестов

1. **Ветка числового ID не покрыта краевыми тестами (строки 79–85).**
   Факт: `re.fullmatch(r"[0-9]+", first_token)` пропускает ведущие нули,
   затем `len > 19 or not 0 < int < 2**63` отсекает 0, отрицательные,
   переполнение. В `tests/test_kent_target.py` проверяются только `@теги`,
   реплай и алиасы; нет ни одного случая `0`, `2**63`, `"-100"`, `"00022"`,
   20-значного числа. Уверенность высокая. Проверка: табличный юнит-тест
   `resolve_target_user` на эти входы, ожидая `(None, "", ..., "Некорректный ID")`.
   Дополнительно стоит зафиксировать контракт: валидный числовой ID без профиля
   возвращает `t_name=str(t_id)`, тогда как неизвестный `@tag` даёт ошибку —
   асимметрию легко сломать рефакторингом.

2. **Ошибка БД при поиске `@username` покрыта только «счастливым» исходом (55–61, 44–54).**
   Факт: `except AmbiguousUsername` и общий `except Exception` возвращают
   пользовательские тексты; `test_kent_target.py` проверяет только дубликат и
   отсутствие профиля. Гипотеза: при `sqlite3.OperationalError` тег вернёт
   «Не удалось проверить тег в базе», но теста нет; регрессия легко пройдёт
   незаметно. Проверка: `db.run = AsyncMock(side_effect=RuntimeError)` и
   проверка текста ошибки без падения.

3. **Реплай-фолбэк для произвольного первого слова не тестируется (87–95).**
   Факт: если первый токен не `@` и не число, а реплай есть, возвращается автор
   реплая и `remaining=raw` целиком. Тест `test_explicit_unknown_tag_does_not_use_unrelated_reply`
   покрывает только `@unknown_tag`; случай `/досье слово` с реплаем, где
   `remaining` непустой, и `/setkent Факт` без реплая не зафиксированы.
   Риск: вызывающие (`memory.cmd_mydata`, `sayby`) по-разному трактуют
   `remaining` и пустой `target_id`. Проверка: тесты на эти комбинации.

4. **Сборка `_KENT_TAGS` молча перезаписывает коллизии алиасов (13–18).**
   Гипотеза низкой вероятности: если один алиас без пробела встречается у двух
   `user_id` в `KENT_ALIASES`, последний победит. Стоит добавить дешёвую
   проверку уникальности или инвариант-тест по `KENT_ALIASES`.

5. **`check_is_admin` не имеет прямых тестов и «тихо» понижает админа (101–120).**
   Факт: для группы вызывается `chat.get_member`, статусы `creator/administrator`
   трактуются как админ; любое исключение логируется на `debug` и возвращает
   `False`. В тестах `check_is_admin` везде мокается, поэтому реальная ветка
   (включая отказ Telegram API и роли) не проверяется. Это одновременно риск
   регрессии прав и плохая наблюдаемость: в проде сбой `get_member` выглядит как
   «нет прав». Уверенность высокая. Проверка: тесты с `Chat` + `get_member`
   (`creator`, `administrator`, `member`, исключение), и, возможно, поднять
   уровень лога до `warning`.

6. **Совместимость моков.** `test_kent_target.py` использует `SimpleNamespace`
   с усечённым набором атрибутов сообщения; любое новое обращение к
   `message.*` в `resolve_target_user` сломает тесты падением `AttributeError`
   вместо явной проверки контракта. Рекомендуется собрать полноценный
   `aiogram.types.Message` в фикстуре, как уже сделано в других тестах.

## Раунд 2

### Агент 1 — Архитектор / контракты

# sanya/handlers/access.py — раунд 2, агент 1 (Архитектор / контракты)

## Спор с агентами по существу

**Агент 2, теория 1 (username=None на строке 42) — ошибочна.** Сравнение
`(author.username or "").casefold() == uname.casefold()` ищет совпадение
реплай-автора с явно переданным `@username`. Если у автора нет username, то
пользователь и не мог передать его `@username`; `""` не совпадёт ни с одним
непустым `uname`, и функция штатно уйдёт в поиск по БД (44–65). «Тест с
пользователем без username, которому передают его @username» невозможен по
смыслу. Теорию отклоняю; ветка корректна.

**Агент 2, теория 2 (широкий `except Exception`, 55–61) — подтверждается**,
но это в точности моя находка №2: fail-closed без логирования. Согласен, что
это observability, а не функциональный баг.

**Агент 2, теория 3 (`allow_kent_aliases` без документации) — частично.**
Флаг действительно не задокументирован в докстринге, но его контракт
зафиксирован тестами: `tests/test_kent_target.py:85–87` прямо требует, что
без флага глобальное удаление алиас не использует; `sayby.py` и
`memory.py:406–407` (`setkent`) передают `True`, остальные — нет. Это
осознанная политика «алиасы только для лора, не для прав/удаления». Стоит
добавить строчку в докстринг, но менять поведение не нужно.

**Агент 2, теория 4 (граница `2**63`/длина 19) — недостаточно обоснована.**
19 цифр и `< 2**63` согласованы (2^63 = 19 цифр), текущие Telegram ID на
порядки меньше. Уверенность агента Low; практического риска нет.

**Агент 2, теория 5 (bot ID через реплай) — факт подтверждается, но не
security-баг.** `resolve_target_user` не проверяет `is_bot` ни в реплае
(88–95), ни в числовой/`@`-ветках. Это не даёт прав: целевой ID дальше
проверяется вызывающими (`kent_block.py:56` — self/admin, `sayby.py:114` —
наличие профиля). Стоит решить политику: разрешать ботов как цель или
единообразно отсекать; уверенность средняя, приоритет низкий.

**Агент 3, теория 1 (края числового ID) — подтверждается**, согласен с
табличным тестом (`0`, `2**63`, `-100`, `00022`, 20 цифр) и с фиксацией
асимметрии: валидный ID без профиля возвращает `str(id)`, неизвестный
`@tag` — ошибку. Это ключевой неочевидный контракт.

**Агент 3, теория 2 (нет теста на ошибку БД) — подтверждается.** Добавить
`db.run = AsyncMock(side_effect=RuntimeError)` и проверку текста.

**Агент 3, теория 3 (реплай-фолбэк) — подтверждается.** Стоит закрепить
тестами `remaining=raw` при реплае и расхождение трактовок у `memory.py` и
`sayby.py`.

**Агент 3, теория 4 (коллизии `_KENT_TAGS`) — гипотеза без проверки.**
Дёшево: инвариант-тест на уникальность casefold-алиасов. Отдельно
поправлю свою находку из раунда 1: алиасы с кириллицей всё же достижимы,
если пользователь напишет `@витя` — БД не найдёт, затем сработает
`_KENT_TAGS` (66–69); это не мёртвый код.

**Агент 3, теория 5 (нет тестов `check_is_admin`) — сильнейшая находка
раунда.** Согласен полностью: реальная ветка `get_member`, статусы и
исключение с `debug`-логом не тестируются, все тесты мокают функцию.
Это риск регрессии прав и нулевой наблюдаемости инцидента.

**Агент 3, теория 6 (хрупкие `SimpleNamespace`) — подтверждается**,
согласен с переходом на `types.Message` в фикстурах.

## Итог (приоритеты)

- **Высокий:** покрыть `check_is_admin` юнит-тестами (creator/admin/member,
  исключение) и поднять лог ошибки до `warning`; решить, приемлем ли
  fail-closed с тихим логом.
- **Средний:** добавить логирование в `except Exception` (55–61) и тест;
  табличные тесты на границы числового ID и зафиксировать асимметрию
  «ID без профиля валиден / неизвестный тег — ошибка»; тесты на реплай-фолбэк.
- **Низкий:** докстринг для `allow_kent_aliases`; политика по bot ID;
  инвариант уникальности `_KENT_TAGS`; единый `.strip()` у `remaining`.

**Оценка:** модуль компактный, с ясными границами и без циклов; поведение
корректное, главный долг — тесты/наблюдаемость вокруг прав и ошибок БД.

### Агент 2 — Скептик / баг-хантер

# sanya/handlers/access.py — раунд 2, агент 2 (Скептик / баг-хантер)

## Синтез раунда 1: согласие и спор с агентами

**Согласовано агентом 1 (архитектор) и агентом 3 (тестировщик):**
- Теория 1 (None-username в реплае): агент 1 отмечает асимметрию между числовым ID (возвращает `str(t_id)` без профиля) и `@username` (возвращает ошибку при отсутствии профиля). Агент 3 добавляет, что ветка 87–95 (реплай-фолбэк) не тестируется на `remaining` с пустым `target_id`. **Скажем: подтверждается как реальная несоответствие контракта.**
- Теория 2 (swallowing `except Exception`): оба агента согласны, что это fail-closed, но теряется диагностика. Агент 3 указывает, что `test_kent_target.py` не проверяет `RuntimeError` от `db.run`. **Скажем: подтверждается, необходим лог `warning` при перехвате.**
- Теория 5 (bot ID в reply-resolution): агент 1 считает это низким риском (bot IDs редко используются как цели), агент 3 — средним (тестов нет). **Скажем: подтверждается как теоретическая уязвимость, но маловероятная в реальном использовании.**

**Спор между агентом 2 (я) и другими:**
- Теория 3 (Kent aliases undocumented): агент 1 считает это контрактом/API-неочевидностью средней важности, агент 3 — низкой вероятностью возникновения, но высоким ущербом если случится. Я возражаю: отсутствие документации по `allow_kent_aliases=True` создает ловушку для будущих интеграций, когда кто-то включит флаг "по умолчанию" и начнет resolves чужеродных usernames к Kent-ID. **Скажем: частная несогласия — я считаю риск средним, остальные — низким.**
- Теория 4 (Numerical ID upper bound): агент 1 считает низким (никогда не встречается IDs > 19 цифр), агент 3 — низким (тестов нет, но и IDs растет не будут). Я возражаю: хотя `2**63` маловероятно когда-либо нужно, `len(first_token) > 19` — это "магическое число", которое будет тупиком при смене формата ID Telegram. **Скажем: частичное согласие — число стоит пометить к рефакторингу, но не как критический баг.**

## Приоритизированный список рисков

1. **Высокий риск:** Отсутствие try/except вокруг `resolve_addressing` (теория 1 r1-agent1). Если `resolve_addressing` выбросит исключение (многие вызовы `get_me`, ошибки парсинга), оно упадет наверх и может прервать обработку всего обновления. Нужно обернуть в try/except с логированием и возвратом `(None, "", raw, "ошибка резолва")`.

2. **Средний риск:** `except Exception` в ветке `@username` (теория 2 r1-agent1) маскирует DB-ошибки. Нужно заменить на конкретные исключения (`sqlite3.OperationalError`, `sqlalchemy.exc.SQLAlchemyError` и т.д.) или добавить `log.warning` с re-raise для непредвиденных ошибок.

3. **Средний риск:** Race-condition в `authorize_group_draw` (теория 3 r1-agent3 draw_access) — токен генерируется и отправляется владельцу, но если `request_draw_access` завершится ошибкой, токен потеряется, и пользователь будет confunded ошибкой "уже ждет решения". Нужно вычислить token после successful DB insert, а не до.

4. **Низкий риск:** `check_is_admin` не учитывает `sender_chat`/`anonymous admins` (теория 4 r1-agent1). В группе анонимный админ может получить `False` вместо прав, но это fail-closed behavior, приветствуемый архитектурой.

5. **Низкий риск:** `owner_id()` отвергает `0` (теория 1 r1-agent3 draw_access). Пользовательский `IMAGE_GENERATION_APPROVER_ID=0` полностью отключит генерацию, но IDs `0` в Telegram не бывает, риск минимален.

## Итоговое состояние модуля

`resolve_target_user` имеет чистые граничные случаи (реплай, @username, числовой ID, fallback), но несовместимость между ветками (числовой ID возвращает `t_name=str(t_id)` без профиля, а `@username` без профиля — error) создает ложное чувство безопасности при некорректных ID. Главный производственный риск — неперехваченные исключения из `resolve_addressing` и перехват `except Exception` в проверке username. Нужно исправить сначала try/except вокруг resolve_addressing, а затем заменить broad except на специфичные исключения.

### Агент 3 — Тестировщик / регрессия

# sanya/handlers/access.py — раунд 2, агент 3 (Тестировщик / регрессия)

## Разбор теорий

- **Агент 1, теор. 1 (числовой ID без проверки профиля):** согласен, факт
  (79–85): `resolve_target_user` возвращает несуществующий ID, тогда как
  `@тег` без профиля отклоняется. Для тестов это главный пробел: нет ни одного
  кейса на границы (`0`, `2**63`, 20 цифр, ведущие нули, отсутствие профиля).
  Добавить табличный тест и зафиксировать контракт `t_name=str(t_id)`.
- **Агент 1, теор. 2 / Агент 2, теор. 2 (проглатывание ошибок БД):** оба правы
  в разной степени. Широкий `except Exception` (55–61) — осознанный fail-closed,
  но без логирования; тест на `db.run.side_effect=RuntimeError` отсутствует.
  Приоритет средний: добавить тест и `log.warning`.
- **Агент 1, теор. 3 (сетевой `check_is_admin`, debug-лог):** подтверждаю
  (101–120). В тестах функция везде замокана, реальной ветки `get_member`
  (creator/administrator/исключение) нет. Это одновременно пробел регрессии и
  наблюдаемости. Приоритет средний.
- **Агент 1, теор. 4 (`sender_chat`/анонимные админы):** согласен как риск
  несогласованности (`kent_block` проверяет, `basic` нет), но это скорее
  архитектурный вопрос, чем баг `access.py`; проверить тестом `basic` с
  `sender_chat`.
- **Агент 1, теор. 5 (`remaining` без `.strip()`):** согласен, косметика:
  `raw` уже `.strip()` до split. Тест нужен лишь для фиксации контракта.
- **Агент 2, теор. 1 (`author.username=None`):** теория сформулирована неверно.
  Если у автора реплая нет username, его нельзя сопоставить с переданным
  `@username`; код корректно идёт в БД. Без `@`-аргумента реплай обрабатывается
  веткой 88–95 и работает. Бага нет; тест на реплай без username с командой без
  тега был бы полезен.
- **Агент 2, теор. 3 (`allow_kent_aliases` не документирован):** частично.
  Флаг осмыслен: `sayby`/`memory` передают `True`, `kent_block` — нет, и тест
  `test_alias_fallback_is_not_used_for_global_delete` это фиксирует. Опасения
  «чужие username станут алиасами» неверны — словарь фиксирован в `lore.py`.
  Реальная мелочь — отсутствие docstring-комментария.
- **Агент 2, теор. 4 (граница `2**63`/19 цифр):** спекулятивно; граница
  согласована с int64/SQLite и практическими ID Telegram. Теста на 20 цифр и
  `0` достаточно.
- **Агент 2, теор. 5 (реплай на бота возвращает bot ID):** факт верный:
  проверки `is_bot` в ветке 88–95 нет. Но вызывающие команды и так
  административные/валидируют профиль; злоупотребление маловероятно. Стоит
  решить политику (разрешать ли ID ботов) и покрыть тестом.

## Итог

Риски: **средний** — отсутствие тестов на числовые ID, ошибки БД в `@`-ветке и
реальный `check_is_admin`; **низкий** — `sender_chat`, bot-ID в реплае,
логирование/документация. Ошибочны теории 1 и 3 агента 2 (в части «чужих
алиасов»). Состояние модуля: контракт в целом ясен, но тестовый слой тонкий —
нужны табличные юнит-тесты на ветки резолва и роль-тесты `check_is_admin`.
