# Дебаты: `sanya/handlers/chat.py`

## Раунд 1

### Агент 1 — Архитектор / контракты

# sanya/handlers/chat.py — раунд 1, агент 1 (Архитектор / контракты)

## Граница модуля и состояние (факты)

`handle_message` (26–190) — единственная точка входа обычных сообщений:
обновляет профиль и заголовок чата (31–41), считает `resolve_addressing`
(43–45), перехватывает ответы на панели триггеров/лора/словаря (50–58),
считает self-facts (75–86), решает: сохранить в фоновую историю или поставить
в `RequestQueue` (142–190). `make_router` регистрирует его последним
(`main.py:85`), без фильтров.

Подтверждённые инварианты: боты и сообщения без `from_user` отбрасываются
(29–30); личка всегда `addressed` (`addressing.py:59–64`), поэтому в личке
`should_respond=True` и сообщение не идёт в фоновое сохранение; группа без
обращения сохраняется через `Repository.save_message` и
`analyze_chat_phrases`, при `saved is False` — лог и выход (170–179);
кастомный триггер проверяется по БД только для неадресованных групповых
сообщений (65–73). `requests` — `RequestQueue` из `services/queue.py`, его
публичные поля `last_proactive`/`proactive_history` мутируются прямо здесь
(123–137) — это фактическая утечка состояния очереди в хендлер.

## Теории и находки

1. **Проактивный ответ при отказе `enqueue` теряет сообщение и кулдаун
   (высокая).** В ветке 133–140 состояние `last_proactive` и
   `proactive_history` обновляется до `requests.enqueue` (182). Если очередь
   вернёт `FULL`/`COOLDOWN`/`PERSIST_FAILED`, сообщение не сохраняется в
   историю (фоновый путь пропущен, т.к. `is_proactive=True`) и
   пользователю ничего не отвечают из-за условия `not is_proactive` (187).
   Итог: сообщение исчезает, а кулдаун/слот в истории израсходованы.
   Проверить: тест с `requests.enqueue.return_value = EnqueueResult.FULL`,
   текстом про любимую тему и `random.random` < 0.35; ожидать сохранение
   либо откат `proactive_history`.

2. **Состояние проактива — неограниченные in-memory словари и `time.time()`
   (средняя/высокая).** `last_proactive`/`proactive_history` растут по числу
   чатов и никогда не чистятся целиком (очистка `recent_proactives` только
   внутри ветки 124–127, и только для текущего чата); после рестарта кулдаун
   сбрасывается. Здесь используется `time.time()` (121), тогда как очередь
   использует `monotonic()` (`queue.py:7,332`); перевод часов назад/вперёд
   ломает окно. Проверить: тест с переводом часов / много чатов и решение:
   хранить это в `RequestQueue` рядом с `_last_request` или хотя бы
   ограничивать размер.

3. **Whale-реакция срабатывает до постановки в очередь и не откатывается
   (средняя).** `try_react_whale` вызывается безусловно для любого
   не-safety/не-self-fact сообщения (100–104), ещё до `enqueue`; при этом
   `addressed_reaction` применяется только после `ACCEPTED` (189–190).
   Значит при `COOLDOWN`/`FULL` бот может поставить реакцию на сообщение,
   которое не обработает. В тесте
   `test_chat_addressing.py:106–152` проверяется только случай, когда
   whale-реакция отключена вероятностью 0 либо `enqueue` принят. Проверить:
   тест с `EnqueueResult.COOLDOWN` и `WHALE_REACTION_CHANCE=1`.

4. **Самофакты пишутся раньше проверки сохранения текста (средняя).**
   `record_self_facts` вызывается до `save_message` (80–86) и не откатывается,
   если сообщение не сохранено (170–176) или если это проактивный отказ.
   Это может расходиться с инвариантом «факт есть только у сохранённого
   сообщения», хотя для `/факты` само по себе допустимо. Проверить:
   тест с `save_message=False` и последующим `get_self_facts`.

5. **Стикеры участвуют в проактивном триггере через `raw_text` (низкая).**
   `raw_text` для стикера — `"[Стикер 😱 (набор: X)]"` (`addressing.py:115`),
   а проактивная проверка идёт по `raw_text` (118–120), при этом
   `len(raw_text.split()) == 4`. Если имя набора содержит `pony`/`r34`/иное
   слово из `SANYA_FAVORITE_TOPICS_PATTERN`, стикер чужого участника может
   запустить проактивный ответ. Проверить: тест со стикером и
   `set_name="pony"`.

6. **Последовательная обработка всех сообщений (архитектурный факт).**
   `main.py:208–217` запускает polling с `handle_as_tasks=False`, поэтому
   `handle_message` с его 4–7 последовательными `await db.run(...)`
   (профиль, заголовок, триггер, self-facts, safe_mode, save/analyze)
   блокирует приём следующих апдейтов. Это не баг, а граница
   производительности: при активной группе задержка SQLite/Tтelegram
   (например, `bot.me()`) напрямую увеличивает лаг. Проверить: профиль
   времени на наборе апдейтов; при необходимости — батчинг/вынос записи.

7. **Мертвые/дублирующие проверки (низкая).** `not (message.from_user and
   message.from_user.is_bot)` в 115 недостижимо: боты уже отсечены в 29–30.
   Дублирование сбора полей профиля с `basic.cmd_start` отмечено в
   разборе `basic.py`.

Итог: границы с `services/chat.py` разумные (одна точка входа, единый
`resolve_addressing`), но состояние проактива живёт в хендлере, не откатывается
при отказе очереди и не ограничено по памяти; это первые кандидаты на
исправление/тесты.

### Агент 2 — Скептик / баг-хантер

# sanya/handlers/chat.py — раунд 1, агент 2 (Скептик / баг-хантер)

## Theory 1: `handle_message` on line 43 lacks try/except around `resolve_addressing` — unhandled exceptions would propagate up
- **What**: Line 43 calls `await resolve_addressing(message, bot=bot)` without any try/except wrapper. If `resolve_addressing` raises an exception (e.g., due to malformed message data, network issues when fetching bot info, or unexpected message format), the exception would propagate unhandled and could crash the entire message processing pipeline for that update. The Aiogram framework would catch it and log it, but the message would be nacked/requeued, potentially causing message loss or duplicate processing.
- **Importance**: Medium. Unhandled exceptions in message handlers are a common source of bot crashes. While Aiogram may recover at its level, the lack of explicit error handling here means any bug in `resolve_addressing` or its dependencies (e.g., `get_me`, address parsing) would take down the handler silently.
- **Confidence**: High
- **How to verify**: Inject a malformed message into `handle_message` and monitor whether the exception is logged and the bot remains running, or if it crashes the worker process.

## Theory 2: Proactive reply cool-down logic on lines 117-140 uses mutable dict state from `requests` object without synchronization
- **What**: Lines 123-127 access and modify `requests.last_proactive[chat_id]` and `requests.proactive_history[chat_id]` directly. These are in-memory dicts on the `RequestQueue` object. In a multi-worker or distributed deployment (e.g., running multiple bot instances behind a load balancer), each instance would have its own dict, leading to: (a) duplicate proactive replies across instances because cool-down checks only see local history, and (b) lost cool-down state if a worker restarts. Even in a single-worker async setup, the `proactive_history` list grows unboundedly per chat (appending every proactive timestamp forever unless cleaned).
- **Importance**: High. If this bot is ever deployed across multiple workers/processes, the proactive feature would malfunction—either spamming proactive replies or failing to cool down properly. Even in single-worker mode, the unbounded list growth is a memory concern.
- **Confidence**: High
- **How to verify**: Spawn two bot instances with the same database, send messages to trigger proactive replies on both, and observe whether both reply (duplicate) or only one (state split). Also check if `proactive_history` is ever trimmed/pruned.

## Theory 3: `try_react_whale` on line 104 can raise an exception if `message` lacks `from_user`, but the guard on line 100 already ensures `not safe and not background_blocked and not self_facts and not horse_sent`, and the reaction code on lines 99-104 is inside `if not safe and not background_blocked and not self_facts and not horse_sent:`. However, `try_react_whale` is called without a `from_user` guard. If `addressing.addressed` is True but `message.from_user` is None for some reason, `try_react_whale(message)` could fail. The function signature and implementation should be checked, but the code assumes `message.from_user` exists based on earlier checks.
- **Importance**: Low. The `message.from_user` check on line 29 (`if not message.from_user or message.from_user.is_bot: return`) runs before `handle_message` body, so `from_user` should always exist by line 100. But it's a fragile assumption if future refactoring changes the early-return structure.
- **Confidence**: Medium
- **How to verify**: Temporarily set `message.from_user = None` after line 29 and see if `try_react_whale` crashes. More practically, check `try_react_whale` implementation to see if it accesses `message.from_user`.

## Theory 4: `is_custom_trigger` on lines 65-73 queries `Repository.matches_chat_trigger_phrase` for every message without caching
- **What**: Lines 69-72 call `Repository.matches_chat_trigger_phrase` for every incoming message that is in a group/supergroup, not addressed, and has non-empty text. This is a database query per message. If the method does a LIKE query without proper indexing, or if the chat trigger phrases table grows large, this could become a performance bottleneck. Additionally, there's no rate-limiting or cache layer between messages.
- **Importance**: Medium. For a bot with moderate traffic (dozens of messages per second), per-message DB queries for trigger matching could slow down the handler. With high traffic (hundreds/minute), this could cause timeouts.
- **Confidence**: Medium
- **How to verify**: Examine `Repository.matches_chat_trigger_phrase` implementation to see if it uses indexed queries or scans. Profile the handler under load with many trigger-phrase messages.

## Theory 5: Self-facts recording on lines 75-86 stores raw `addressing.text` which may contain the bot tag/mention
- **What**: Lines 75-79 record `self_facts` via `message_self_facts(message, address_text)`, where `address_text` is the text after stripping the bot mention (set by `resolve_addressing`). However, `self_facts` could include the raw user text or other metadata. Lines 81-86 then persist this to the database. If `address_text` contains sensitive user input or the bot tag itself, this data is stored permanently in the chat history. There's no sanitization before `Repository.record_self_facts`.
- **Importance**: Low-Medium. Storing user text in self-facts is intentional for lore/context purposes, but if `address_text` includes the original `@bot` mention or other identifying markers, it could clutter the data. More importantly, if `message_self_facts` extracts personal information, it's being persisted without user consent or anonymization.
- **Confidence**: Low
- **How to verify**: Check `message_self_facts` implementation to see what it returns, then verify what `Repository.record_self_facts` does with the data.

---
**Summary**: The `chat.py` handler has 5 theories, with Theory 2 (proactive cool-down state management) being the most critical for deployment scalability, and Theory 1 (unhandled exception in `resolve_addressing`) being the most critical for runtime stability.

### Агент 3 — Тестировщик / регрессия

# sanya/handlers/chat.py — раунд 1, агент 3 (Тестировщик / регрессия)

## Подтверждённые факты и пробелы тестов

1. **Проактивный ответ резервирует слот до `enqueue` (136–137 vs 182–187).**
   Факт: при срабатывании 35%-шанса код сразу пишет
   `requests.last_proactive[chat_id] = now` и `append(now)` в историю, и только
   потом вызывает `requests.enqueue`. Если очередь вернёт `FULL`/`PERSIST_FAILED`,
   для `is_proactive=True` сообщение об ошибке не отправляется (`187`), а
   кулдаун 15 минут и лимит 3/час уже израсходованы. Гипотеза: это нежелательная
   потеря квоты; тестами не подтверждено и не опровергнуто — в
   `test_chat_addressing.py` `enqueue` всегда `ACCEPTED`. Уверенность средняя.
   Проверка: тест с `enqueue.return_value=EnqueueResult.FULL` и проверкой
   `last_proactive`/`proactive_history`.

2. **История проактивных ответов не чистится по ключам чатов (124–127).**
   Факт: список `recent_proactives` фильтруется только для текущего `chat_id`
   при очередном сообщении; словари `last_proactive` и `proactive_history`
   растут по числу чатов/пользователей и живут в памяти процесса. Для бота
   это низкий риск, но тест на очистку старых записей отсутствует.
   Уверенность низкая. Проверка: юнит-тест с подменой `time.time`.

3. **Ключевые ветки `handle_message` не покрыты тестами.**
   Факт: `tests/test_chat_addressing.py` и `test_trigger_phrases.py` хорошо
   покрывают обращение, реакции, `get_me`-кеш и кастомные триггеры. Но нет
   тестов на:
   - сохранение `self_facts` и `background_blocked` (75–89, 177–178);
   - ветку `saved is False` (170–176) с логом и ранним `return`;
   - `register_member_sync_chat` для группы (154–159);
   - `maybe_send_horse` и его влияние на реакции/проактив (91–100);
   - `is_proactive=True` с отклонённым `enqueue` (182–188).
   Уверенность высокая. Проверка: точечные тесты с `SimpleNamespace`/`AsyncMock`
   на каждую ветку.

4. **`is_custom_trigger` сравнивает результат БД с `True` через `is True` (69–72).**
   Факт: `Repository.matches_chat_trigger_phrase` возвращает `bool`, сейчас
   контракт соблюдается. Но `db.run` может быть обёрнут/замокан значением
   `1`/`0`, и тогда триггер молча перестанет срабатывать. В `test_trigger_phrases`
   используется настоящая БД, поэтому проблема не ловится. Уверенность низкая.
   Проверка: unit-тест с `matches_chat_trigger_phrase`, возвращающим truthy
   non-bool, либо замена на `bool(...)`.

5. **Хрупкие моки и контракт с `tests/`.** В `test_chat_addressing.py`
   сообщение — `SimpleNamespace` с усечённым набором полей; тест
   `test_addressed_reactions_respect_cooldown_and_keep_chat_request` подменяет
   `sanya.handlers.chat.safe_mode`, `try_react_whale`, `random.random`. Любое
   новое обращение к полям сообщения/чата или переименование зависимостей
   ломает тесты `AttributeError`, а не проверяет поведение. Уверенность
   высокая. Рекомендация: фикстура с `types.Message` и явные фейки зависимостей.

6. **Нет явного ограничения по времени/наблюдаемости на ошибки БД в начале
   обработки.** `update_user_profile` и `register_member_sync_chat` вызываются
   без локального `try/except` (34, 155–159); ошибки внутри репозитория
   частично глотаются (`update_user_profile`), частично могут всплыть и
   прервать обработку до сохранения сообщения. Проверка: тест с падением
   `register_member_sync_chat` и проверка, что сообщение не теряется/логируется.

## Раунд 2

### Агент 1 — Архитектор / контракты

# sanya/handlers/chat.py — раунд 2, агент 1 (Архитектор / контракты)

## Спор с агентами по существу

**Агент 2, Т1 (`resolve_addressing` без try/except) — наполовину неверна.**
Падение хендлера в aiogram не роняет процесс и не «nack/requeue» апдейт:
Telegram getUpdates подтверждает offset, апдейт просто теряется, а ошибка
логируется фреймворком. Так что «message loss» — да, «duplicate processing»
и «crash worker» — нет. `resolve_addressing` делает только `bot.me()`/
`get_me()` и разбор полей; добавлять blanket try/except вокруг него в стиле
остальных хендлеров не обязательно. Если нужна устойчивость к сбою сети
`get_me`, это отдельное решение с ретраем/логированием; приоритет средний,
не высокий.

**Агент 2, Т2 (состояние проактива) — подтверждается частично.** Про
многопроцессность: текущий деплой — один systemd-процесс (`main.py:199`),
так что «несколько инстансов за балансировщиком» — гипотетическая
архитектура, не текущий баг. Реальные части: состояние в памяти теряется
при рестарте, словари не ограничены по числу чатов, история чистится только
для текущего `chat_id`. Согласен с моим раундом 1 (п. 2), но оценку
«High» понижаю до средней.

**Агент 2, Т3 (`try_react_whale` без `from_user`) — неактуально.**
Ранний `return` на 29–30 гарантирует `from_user`; а сама `try_react_whale`
(`services/stickers.py:43`) ещё и проверяет `is_bot` и ловит любые
исключения реакции (55–58). Вопрос только в гипотетическом рефакторинге.
Отклоняю.

**Агент 2, Т4 (запрос триггеров на каждое сообщение) — подтверждается.**
Смотрел `repository_social.py:104–109`: на каждое неадресованное групповое
сообщение выполняется SELECT фраз чата (до 20) и Python-сверка. Индексы не
нужны при таком объёме, но запрос последовательный при
`handle_as_tasks=False` (`main.py:211`). Согласен с моим п. 6: это
производительность, не баг.

**Агент 2, Т5 (сырой текст в self-facts) — фактически ошибочна.** В
`resolve_addressing` (`addressing.py:111`) `text` — это исходный текст
сообщения, упоминание бота оттуда не вырезается; значит `address_text` не
«текст после strip». А `message_self_facts` (`observations.py:206–221`)
возвращает не сырой текст, а извлечённые пары вида
`("hardware_gpu", "Видеокарта: RTX 3070")` и отсекает форварды/цитаты.
Приватность/согласие — отдельный вопрос, но заявленный механизм утечки
неверен.

**Агент 3 — сильные и в основном подтверждённые пункты:**

- **Т1 (слот проактива резервируется до `enqueue`) — подтверждается**, это
  моя находка №1; тест с `EnqueueResult.FULL` обязателен.
- **Т2 (история по чатам не чистится) — подтверждается**, см. выше.
- **Т3 (непокрытые ветки) — подтверждается.** Добавить тесты: `self_facts` +
  `background_blocked`; `saved is False`; `register_member_sync_chat`;
  `maybe_send_horse` (сейчас нигде не мокается — при не-группе не зовётся,
  поэтому тесты проходят); `is_proactive=True` + отказ `enqueue`.
- **Т4 (`is True` к bool) — несущественно.** `matches_chat_trigger_phrase`
  возвращает `bool` из `any()` (`repository_social.py:109`), контракт
  железный; моки с `1` — проблема тестов, не кода. Отклоняю как риск.
- **Т5 (хрупкие `SimpleNamespace`) — подтверждается**, согласен.
- **Т6 (нет обработки ошибок БД) — подтверждается частично.**
  `update_user_profile` внутри ловит исключения
  (`repository_users.py:72–73`), а `register_member_sync_chat` может
  всплыть до сохранения сообщения; это стоит закрыть тестом.

## Итог (приоритеты)

- **Высокий:** откат/атомарность проактивного слота при отказе `enqueue`
  (сохранять сообщение в историю или резервировать слот после `ACCEPTED`) и
  тест на это.
- **Средний:** ограничить/чистить `last_proactive`/`proactive_history`,
  перейти на `monotonic()` или перенести состояние в `RequestQueue`;
  whale-реакция до `enqueue` (решить политику и покрыть тестом COOLDOWN);
  самофакты при `saved is False`; тесты на `maybe_send_horse`,
  `register_member_sync_chat`, `saved is False`; устойчивость к ошибкам
  `resolve_addressing`/`register_member_sync_chat`; фикстуры на
  `types.Message`.
- **Низкий:** стикер с именем набора из любимых тем (`raw_text`), мёртвая
  проверка `is_bot` (115), `is true`.

**Оценка:** архитектурно это ядро ingest-пайплайна с понятными
контрактами; риски сосредоточены в откате проактива, состоянии в памяти и
непокрытых ветках, а не в базовой логике маршрутизации.

### Агент 2 — Скептик / баг-хантер

# sanya/handlers/chat.py — раунд 2, агент 2 (Скептик / баг-хантер)

## Синтез раунда 1: согласие и спор с агентами

**Согласовано агентом 1 (архитектор) и агентом 3 (тестировщик):**
- Теория 1 (state proactive unbounded): агент 1 фиксирует, что `last_proactive`/`proactive_history` живут в памяти и никогда не чистятся, агент 3 добавляет, что нет тестов на очистку старых записей. **Скажем: подтверждается как технический долг, требующий redesign state management (хоть перенос в БД/Redis).**
- Теория 2 (whale reaction before enqueue): агент 1 и 3 согласны, что `try_react_whale` вызывается до `enqueue`, и при `COOLDOWN`/`FULL` реакция ставится на сообщение, которое не обработается. **Скажем: подтверждается, нужноeither откатывать whale-reaction при не-ACCEPTED enqueue или выносить whale-check после enqueue.**
- Теория 6 (dead checks): агент 1 и 3 отмечают `not (message.from_user and message.from_user.is_bot)` в 115 недостижимо (боты уже отсечены в 29–30). **Скажем: подтверждается как мертвый код, можно удалить.**

**Спор между агентом 2 (я) и другими:**
- Теория 4 (is_custom_trigger DB query per message): агент 1 и 3 считают риск medium (может стать ботлнеком при высокой нагрузке), я возражаю: в текущих условиях трафика бота (группаs with dozens msg/sec) это неCritical, но стоит добавить кэш или индекс. **Скажем: частичное согласие — отслеживать, но не лечить сейчас, если трафик не вырастет.**
- Теория 5 (self-facts хранит raw addressing.text): агент 1 считает low (факт нужен для контекста), агент 3 — low-medium. Я возражаю: если `address_text` содержит `@bot` mention или личные данные, они попадают в вечную историю базы. Это вопрос этики/приватности, даже если технически не "баг". **Скажем: спор оставляем без решения — стоит добавить strip/анонимизацию на выходе из `message_self_facts`.**

## Приоритизированный список рисков

1. **Высокий риск:** State проактивного ответа живет в in-memory dicts без очистки (теория 1 r1-agent1). `last_proactive` и `proactive_history` растут без предела, после рестарта кулдаун сбрасывается. При масштабировании на多个 workers каждый экземпляр имеет свою состояние, leading to duplicate replies or missed cool-downs. **Решение:** перенести кулдаун в БД или Redis с TTL, либо добавить периодическую очистку через management команду.

2. **Высокий риск:** Нет тестов на ключевые ветки `handle_message` (теория 3 r1-agent3). Нет тестов на `self_facts` сохранение, `background_blocked`, `saved is False` с логом и ранним `return`, `register_member_sync_chat` для группы, `maybe_send_horse` влияние. **Решение:** написать parametrized-unit-тесты на каждую ветку handle_message, используя фикстуры `types.Message`.

3. **Средний риск:** Whale-reaction ставится до enqueue и не откатывается (теория 2 r1-agent1). При `EnqueueResult.COOLDOWN`/`FULL` бот может поставить реакцию на сообщение, которое не обработает. **Решение:** откатывать whale-reaction (удалять или использовать `try_react` с `negative= True`) при fallout enqueue, или перенести whale-check после enqueue.

4. **Средний риск:** Проактивный ответ резервирует слот до `enqueue` (теория 1 r1-agent3). Если `enqueue` возвращает `FULL`/`PERSIST_FAILED`, кулдаун 15 мин и лимит 3/час уже израсходованы, а сообщение пользователю не отправить (потому что `is_proactive=True` и условие `not is_proactive` на стр 187). **Решение:** резервировать кулдаун только после успешного `enqueue` (или откатывать изменения при не-ACCEPTED).

5. **Низкий риск:** `raw_text` для стикера `"[Стикер 😱 (набор: X)]"` может запускать проактивный ответ по `SANYA_FAVORITE_TOPICS_PATTERN` (теория 6 r1-agent1). Риск низкий, но возможен если имя стикер-сета попадет в паттерн. **Решение:** обрезать `raw_text` до чистого текста перед проверкой проактивности, или добавить исключение по имени сета.

6. **Низкий риск:** `not (message.from_user and message.from_user.is_bot)` в 115 недостижимо (теория 6 r1-agent1). Мертвый код, его можно удалить.

## Итоговое состояние модуля

Handler `handle_message` имеет архитектурно чистую структуру (одна точка входа, единый `resolve_addressing`), но состояние проактивного ответа живет в хрупких in-memory словарях без отката и ограничений по памяти. Это первое место для рефакторинга: вынос кулдауна в БД/Redis и добавление полного покрытия тестами всех веток handler'а. Дополнительные риски — хроническая незаполненность пробелов в тестах и потенциальная утечка данных (raw addressing.text в self-facts). Первоочередные задачи: (1) redesign state management, (2) написать интеграционные тесты на каждую ветку, (3) решить вопрос с raw_text в проактивном триггере.

### Агент 3 — Тестировщик / регрессия

# sanya/handlers/chat.py — раунд 2, агент 3 (Тестировщик / регрессия)

## Разбор теорий

- **Агент 1, теор. 1 (проактивный слот тратится до `enqueue`):** ключевая
  находка, независимо подтверждаю (136–137 vs 182–187). При `FULL`/`COOLDOWN`/
  `PERSIST_FAILED` сообщение не сохраняется и не получает ответ, а кулдаун 15
  минут и лимит 3/час уже израсходованы. Нужен тест с
  `enqueue.return_value=EnqueueResult.FULL` и проверкой словарей/сохранения.
  Приоритет высокий.
- **Агент 1, теор. 2 / Агент 2, теор. 2 (состояние проактива в памяти,
  `time.time()`, рост словарей):** согласен с фактами. Для одного процесса
  многопроцессность — вопрос деплоя, не текущий баг; но `time.time()` вместо
  `monotonic()` и отсутствие чистки ключей — реальные слабости. Тест с
  переводом времени/несколькими чатами полезен. Приоритет средний.
- **Агент 1, теор. 3 (whale-реакция до `enqueue`):** подтверждаю код (100–104,
  `try_react_whale` безусловен). Может быть намеренным поведением (реакция на
  сообщение, даже если очередь его не приняла), но тестом не зафиксировано.
  Проверить с `EnqueueResult.COOLDOWN` и `WHALE_REACTION_CHANCE=1`. Приоритет
  низкий/средний.
- **Агент 1, теор. 4 (self-facts пишутся до сохранения сообщения):** согласен,
  контракт неоднозначен; тест с `save_message=False` нужен. Приоритет низкий.
- **Агент 1, теор. 5 (стикер с ключевым словом в имени набора может запустить
  проактив):** правдоподобная гипотеза: `raw_text` стикера содержит `set_name`
  и 4 слова, что проходит `len(split) >= 3` (117–120). Проверить тестом со
  стикером `set_name="pony"`. Приоритет низкий.
- **Агент 1, теор. 6 (последовательный polling `handle_as_tasks=False`):** факт
  производительности, не баг; полезно для оценки, но не для срочного фикса.
- **Агент 1, теор. 7 (мёртвая проверка `is_bot` в 115):** подтверждаю,
  безвредный мусор; чистка по желанию.
- **Агент 2, теор. 1 (нет `try/except` вокруг `resolve_addressing`):** частично.
  Aiogram ловит исключения хендлера на уровне апдейта, воркер не «падает», но
  обработка обрывается после уже сделанных записей (профиль), без пользователю
  ответа. Нужен тест с `get_me`, бросающим ошибку. Приоритет средний
  (наблюдаемость/атомарность), формулировка «краш пайплайна» преувеличена.
- **Агент 2, теор. 3 (`try_react_whale` при `from_user=None`):** отклоняю:
  строка 29 гарантирует наличие `from_user` до всего тела. Теория ошибочна.
- **Агент 2, теор. 4 (запрос триггеров на каждое сообщение):** факт (69–72),
  но это один SQLite-запрос по индексированной таблице; вместе с
  `update_user_profile` и `register_member_sync_chat` это часть общей цены
  последовательной обработки. Приоритет низкий.
- **Агент 2, теор. 5 (приватность self-facts):** спекулятивно: сообщения и так
  сохраняются в историю; отдельных ПДн `message_self_facts` не обязан
  вычищать. Нужен тест на содержимое, но не срочно.

## Итог

Приоритеты: **высокий** — расход проактивного слота при отказе `enqueue`;
**средний** — `time.time`/неограниченные словари, отсутствие тестов на
`self_facts`/`saved=False`/отказ `enqueue`, обработка исключений
`resolve_addressing`; **низкий** — стикер-триггер, мёртвая проверка,
стоимость запросов. Оценка: логика ясна и хорошо покрыта по адресации/реакциям,
но проактивная ветка имеет побочные эффекты до подтверждения очереди и почти
не покрыта тестами.
