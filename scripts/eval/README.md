# Eval MVP

Регрессионный прогон полного пайплайна Сани на локальной Ollama: кейсы из
`ROADMAP.md`, `quality` и `coverage` отдельно, манифест прогона и парное
сравнение двух отчётов.

Это не unit-тесты и не проверка «нравится / не нравится»: кейс — это
зафиксированный сбой, который не должен вернуться.

> **Важно:** `quality` — это regex-проверка списка слов, а не оценка
> качества речи. Сырые проценты `dialogue_v1` нельзя использовать для
> рейтинга моделей; выбор модели — слепое парное A/B человеком на реальных
> выдержках (см. `docs/MODELS.md`, раздел «Как оценивать модели»).

## Быстрый старт

```bash
python -m scripts.eval.cli validate
python -m scripts.eval.cli validate --cases scripts/eval/cases_dialogue_v1.jsonl
python -m scripts.eval.cli run --seeds 42,1337
python -m scripts.eval.cli run --cases scripts/eval/cases_dialogue_v1.jsonl \
  --seeds 42,1337 --out artifacts/eval/dialogue_v1.json
python -m scripts.eval.cli compare \
  --baseline artifacts/eval/baseline.json \
  --candidate artifacts/eval/candidate.json
```

## Датасеты

| файл | кейсов | что проверяет |
|---|---:|---|
| `scripts/eval/cases_v14.jsonl` | 83 | основной регрессионный набор (по умолчанию) |
| `scripts/eval/cases_p0.jsonl` | 7 | p0-гейт |
| `scripts/eval/cases_p1.jsonl` | 8 | p1-гейт |
| `scripts/eval/cases_p2.jsonl` | 2 | p2-гейт |
| `scripts/eval/cases_dialogue_v1.jsonl` | 50 | многотуровые диалоги (3–6 обменов): быт, шутки, уточнения/смена темы, группа и адресация, лор/неизвестные факты, техвопросы |

`cases_dialogue_v1.jsonl` не входит в дефолтный прогон, чтобы не менять
базовые цифры: запускайте её явно через
`python -m scripts.eval.cli run --cases scripts/eval/cases_dialogue_v1.jsonl ...`.
В `--cases` также работают короткие алиасы `v14`, `cases_v14`,
`dialogue_v1`, `cases_dialogue_v1`; `validate` и `coverage` принимают их так же.
Категории диалогового набора: `daily_*` (10), `joke_*` (8), `clarify_*` (8),
`group_*` (8), `lore_*` (10), `tech_*` (6). У части кейсов проверяется
подхват предыдущего ответа ассистента или реплай на него через `reply_to`.

`expect` в `dialogue_v1` ужесточён под смысл ответа: для вопросов да/нет
нужен признак ответа плюс суть, для фактов — конкретика, которой нет в самом
вопросе. В `forbid` всех кейсов добавлены дословное эхо текущего вопроса и
служебные фразы вроде «Покупатель ничего не сказал» / «Заеболлс
отреагировал». Контроль в `tests/test_eval_dataset.py` проверяет, что эхо
последней и предыдущей реплики пользователя почти не проходит набор (сейчас
0/50 и 7/50 соответственно).

`run` по умолчанию стучится в `http://127.0.0.1:11434` и модель
`sanya-huihui:latest`. Для серверной Ollama из другого места поднимите туннель:

```bash
ssh -N -L 11435:127.0.0.1:11434 kunetska@192.168.1.106
python -m scripts.eval.cli run --base-url http://127.0.0.1:11435
```

Артефакты пишутся в `artifacts/eval/` (папка в `.gitignore`).

## Что означают поля

- `git_sha` — полный SHA задеплоенного коммита: сначала `GIT_SHA`, затем
  `git rev-parse HEAD`, затем файл `REVISION` в корне репозитория или текущем
  каталоге (деплой пишет его на сервере рядом с кодом).
- `quality` — доля прошедших кейсов среди `evaluated`.
- `coverage` — доля кейсов, которые дошли до оценки; `error` и `timeout`
  в `quality` не входят, поэтому провал инфраструктуры не выглядит улучшением.
- `statuses` — `ok`, `empty`, `error`, `timeout`, `overbudget`.
- `retries` — сколько вызовов LLM было сверх первого (включая think-fallback
  и повтор пайплайна).
- `expect` / `forbid` — regex по тексту, который реально ушёл бы в Telegram
  после `clean_response`, а не сырой ответ модели.
- `messages` — история реплик: строка означает реплику пользователя,
  объект `{"role": "user" | "assistant", "content": "..."}` задаёт роль
  явно (ответы бота сохраняются как `assistant`, как в настоящем диалоге).
  Последняя реплика всегда `user`.
- `reply_to` — необязательный 1-based индекс прошлой реплики в `messages`
  (совпадает с её `message_id`): текущее сообщение считается Telegram-реплаем
  на неё, включая `from_user` бота для `assistant`-реплики. Так проверяется
  цепочка «Пользователь → Саня → уточнение-реплай».
- `setup` — необязательные `author_notes`, `author_username`,
  `author_first_name`, `chat_lore`, `force_gpu_query` (например, `"RTX 3070"`,
  чтобы прогнать настоящий GPU-обзор через `/оцени`, а не обычный DETAIL),
  `force_search_query`, `force_booru_query` и `force_image_query` (строки:
  запрос уходит в пайплайн так же, как ручная команда), `web_search` (bool,
  по умолчанию `false`), `search_snippets` и `search_urls` (строки: готовая
  офлайн-выдача; URL — через запятую или перевод строки), `booru_art` и
  `image_art` (bool: скачивание подменяется детерминированным 1×1 PNG),
  `photo` (bool: во входящее сообщение кладётся фото, скачивание отдаёт тот же
  1×1 PNG), `vision_text` и `ocr_text` (строки: готовые ответы vision-модели и
  OCR; вместо сети и моделей пайплайн получает ровно эти строки),
  `reply_mode` (`normal`, `rofl`, `safe`), `tone` и `lore_level` (целые 0..3),
  а также легаси-флаг `safe_mode` (bool).
- `command` — имя слэш-команды, которую раннер вызывает вместо
  `process_chat_message`: `search` (`/s`, `/поиск`), `pic` (`/pic`, `/пикча`),
  `booru` (`/booru`, `/r34`), `code` (`/код`), `prompt` (`/промпт`),
  `idea` (`/идея`), `gpu` (`/оцени`), `help` (`/help`). Последняя реплика
  `messages` уходит в хендлер дословно, без упоминания бота — даже в
  супергруппе.
- `command_e2e` — булев флаг (по умолчанию `false`), требует заданного
  `command`. Без него кейс проверяет только диспетчеризацию: `FakeRequestQueue`
  копит `enqueue`-kwargs, оцениваемый `text` — `enqueue kind=...` и все
  непустые параметры запроса, иначе последний текст
  `message.reply`/`message.answer`; LLM и сетевые фикстуры не вызываются.
  С `command_e2e: true` хендлер отправляет запрос в настоящий
  `RequestQueue`, его worker вызывает `process_chat_message`, а `text` — то,
  что реально ушло бы в Telegram (`send_burst_messages`, подпись к фото или
  последний `reply`). Поэтому работают `expect`/`forbid` по ответу модели, а
  фикстуры (`web_search`, `search_snippets`, `booru_art`, `image_art`) и
  `FakeLLM` остаются авторитетными. Если хендлер только отвечает (например,
  `/booru` без аргументов) и ничего не ставит в очередь, кейс сразу получает
  `status: timeout` с ошибкой `command did not enqueue`, а не ждёт полный
  `timeout` прогона.
- `safe_mode` — старый булев алиас: `true` → `reply_mode: "safe"`,
  `false` → `reply_mode: "normal"`. Работает, только если `reply_mode` не задан;
  противоречивая пара отклоняется валидацией.
- `allow_empty` — булев флаг (по умолчанию `false`). Если ответ пустой или
  состоит из пробелов, а флаг включён, кейс проходит независимо от `expect`:
  молчание считается осознанным исходом, например в safe mode. Статус прогона
  остаётся `empty`, но `quality.passed=True` и выставляется
  `quality.empty_allowed=True`. Без флага пустой ответ оценивается как раньше.

## Метрики

В JSON-отчёт добавляется блок `metrics` (и дублируется в `summary.metrics`),
а в markdown — краткая секция «Метрики»:

- `no_retry_rate` — доля кейсов со статусом `ok`, где был не больше одного
  вызова LLM (`llm_calls <= 1`). Это метрика отсутствия ретрая, а не качества.
- `first_pass_quality` — доля кейсов со статусом `ok`, которые одновременно
  прошли проверку качества (`quality.passed == true`) и уложились в один
  вызов LLM. База — те же `ok`-кейсы, что и у `no_retry_rate`.
- `first_pass_success` — устаревший алиас `no_retry_rate` (сохранён для
  совместимости со старыми отчётами и потребителями).
- `llm_calls_per_request` — среднее и медиана числа вызовов LLM на
  оцениваемый запрос (`status` не `error`/`timeout`; детерминированные кейсы
  считаются как 0 вызовов).
- `repeat_4gram_rate` — доля повторяющихся 4-грамм (слов/токенов в нижнем
  регистре) среди всех непустых ответов ассистента прогона; команды без
  модели не учитываются.
- `latency_ms.p50` / `latency_ms.p95` — задержка по LLM-зависимым кейсам
  (там, где `llm_calls` не пуст).
- `queue_wait_ms.p50` / `queue_wait_ms.p95` — агрегируется только по
  числовым значениям `queue_wait_ms`, если они есть в результатах (старые или
  кастомные отчёты). Штатный `run_case` вызывает `process_chat_message` напрямую
  и очередь не измеряет, поэтому пишет `queue_wait_ms: null`, а метрика честно
  получает `count: 0` / `p50: null` / `p95: null` (в markdown — «не
  измеряется»).
- `empty_rate`, `fallback_rate`, `empty_or_fallback_rate` — доли пустых
  ответов, известных fallback-реплик пайплайна и любого из этих исходов
  среди оцениваемых кейсов.

Поля старых отчётов сохранены; старые JSON без `metrics` рендерятся с
пометкой «Метрики отсутствуют».

## Добавить кейс

Добавьте строку в `scripts/eval/cases_v14.jsonl`:

```json
{"id":"short_name","mode":"chat","chat_type":"private","messages":["..."],"expect":["..."],"forbid":["..."],"source":"ROADMAP.md:..."}
{"id":"search_rtx3070","mode":"chat","chat_type":"private","messages":["/s 4070 авито"],"command":"search","expect":["kind=search"],"source":"tests/test_commands.py:..."}
{"id":"search_rtx3070_e2e","mode":"chat","chat_type":"private","messages":["/s RTX 3070"],"command":"search","command_e2e":true,"setup":{"web_search":true,"search_snippets":"RTX 3070 has 8 GB GDDR6"},"expect":["3070","8 GB"],"source":"ROADMAP.md:..."}
{"id":"daily_04_kolya_work","mode":"chat","chat_type":"private","messages":["Колян на выходных куда-то звал?",{"role":"assistant","content":"Не, не звал"},{"role":"user","content":"А чем он сейчас занимается?"}],"reply_to":2,"expect":["(?i)(?:колян|не\\s+знаю|хз)"],"source":"dialogue_v1:daily"}
```

Многотуровые диалоги из `cases_dialogue_v1.jsonl` используют именно такой
формат: 3–6 реплик пользователя, ответы бота — объекты
`{"role":"assistant","content":"…"}`, последняя реплика всегда `user`.

Правила:

1. `id` уникален; `mode` — `chat`, `detail`, `code`, `prompt`;
   `chat_type` — `private`, `supergroup`.
2. `messages` — реплики диалога; последняя (всегда `user`) оценивается,
   предыдущие сохраняются в историю с ролями. Для ответа бота используйте
   `{"role": "assistant", "content": "..."}`, для реплая — `reply_to` с
   1-based индексом прошлой реплики.
3. `expect` — что обязано быть; `forbid` — что запрещено. Regex
   компилируются с `IGNORECASE | MULTILINE`, `^`/`$` работают построчно.
   `forbid` должен ловить утверждение/утечку, а не слово в отрицании:
   «Не офисный айтишник» — валидный ответ, запрещать надо «я айтишник /
   работаю в офисе».
4. Не подгоняйте кейс под текущий ответ модели. Если меняется контракт —
   меняйте кейс осознанно и фиксируйте это в `source`.
5. Кейс с нестабильным ответом помечайте `"flaky": true`: он остаётся в отчёте,
   но не входит в `stable_quality` и не блокирует выкладку. Если молчание —
   допустимый ответ (safe mode), добавьте `"allow_empty": true`, чтобы пустой
   текст проходил кейс, а не считался провалом.
6. Для слэш-команды укажите `"command"` и положите саму команду в последнюю
   реплику `messages`. Без `command_e2e` такой кейс проверяет `enqueue`-параметры
   или текст ответа, а не ответ модели: `expect`/`forbid` матчатся по строке
   `enqueue kind=search force_search_query='4070 авито'` или по реплике
   хендлера. С `"command_e2e": true` команда проходит настоящий
   `RequestQueue.work` и `process_chat_message`, поэтому `expect`/`forbid`
   матчатся по ответу модели/подписи к фото, а не по `enqueue`. Значение
   `command` — непустая строка из списка выше; неизвестное имя даёт
   `status: error`, а `command_e2e` без `command` не проходит валидацию.
7. Для детерминизма eval не ходит в сеть: веб-поиск, картинки и Booru
   возвращают фикстуры из `setup` (`web_search`, `search_snippets`,
   `search_urls`, `booru_art`, `image_art`) или пустой результат. Фикстуры
   офлайн и одинаковы от прогона к прогону, поэтому кейс проверяет логику
   пайплайна, а не свежесть выдачи. Ответ Booru/картинки оценивается по
   подписи к фото — `expect`/`forbid` матчатся по ней, как по обычному тексту.
   Vision и OCR — тоже фикстуры: `photo: true` подставляет в сообщение фото и
   отдаёт при скачивании 1×1 PNG, `vision_text` становится ответом
   `llm.describe_image`, а `ocr_text` — ответом `recognize_image_text`.
   Настоящие vision/OCR-модели и сеть не вызываются, поэтому описание картинки
   и распознанный текст детерминированы и приходят в промпт как обычные заметки
   (`image_desc` / `ocr_text`).

## Гейты перед выкладкой

- p0 — 100 %, p1 — не ниже 95 %, основной набор — `stable_quality` 100 %.
- Кейсы с `"flaky": true` показываются отдельно (`flaky_failed`) и не блокируют
  выкладку: у них стохастический ответ, а не регрессия контракта.
- `quality` по-прежнему считается по всем кейсам — для истории и сравнений.

## Сравнение

`compare` сопоставляет пары `(id, seed)`, берёт только `status == "ok"` у
обоих прогонов и считает:

- `wins` / `losses` / `ties` по переходам pass/fail;
- точный тест Мак-Немара на дискордантных парах;
- paired bootstrap 95% CI для разницы долей.

Если пар мало или CI широкий, отчёт так и говорит: «разницы не обнаружено»,
а не «кандидат лучше». Это сделано специально: на 18 кейсах одна ошибка —
это больше 5 п.п.

## Индекс прогонов

Когда в `artifacts/eval/` накопилось много JSON-отчётов, навигация по ним
собирается одной командой:

```bash
python -m scripts.eval.cli index
python -m scripts.eval.cli index --dir artifacts/eval --out artifacts/eval/INDEX.md --print
```

`index` сканирует `*.json`, пропускает `*compare*.json` и битые/не являющиеся
отчётами файлы, сортирует прогоны по `manifest.created_at` (свежие сверху) и
пишет markdown-таблицу: файл, время, модель, короткие `git_sha` и
`dataset_sha256`, сиды, `quality`, `stable_quality`, `flaky` (упало/всего) и
`total`. По умолчанию результат — `<dir>/INDEX.md`.

## Покрытие

`coverage` показывает, какие срезы датасета вообще не проверяются: раскладку
по `mode` и `chat_type`, матрицу `mode × chat_type`, использование ключей
`setup` и список пробелов. Нулевые комбинации остаются в таблицах, чтобы
дырки были видны, а не исчезали из отчёта.

```bash
python -m scripts.eval.cli coverage --print
python -m scripts.eval.cli coverage --cases scripts/eval/cases_v14.jsonl \
  --out artifacts/eval/coverage.md
```

Чтобы пустые срезы роняли проверку, добавьте `--fail-on-gaps`:

```bash
python -m scripts.eval.cli coverage --cases scripts/eval/cases_v14.jsonl \
  --fail-on-gaps
```

Без флага команда только показывает отчёт и возвращает `0`. С флагом она
печатает каждый пробел матрицы `mode × chat_type` в stderr и возвращает `3`,
если хотя бы один срез пуст; полная матрица даёт `0`. Отсутствующий или битый
датасет в обоих случаях возвращает `1`. Незадействованные ключи `setup`
остаются в разделе «Пробелы» как информационные: они опциональны и гейт по
ним не падает.

Пример фрагмента:

```text
Всего кейсов: 36; flaky: 5.

## По mode

| mode | кейсов | доля |
|---|---:|---:|
| chat | 28 | 77.8% |
| detail | 4 | 11.1% |
| code | 2 | 5.6% |
| prompt | 2 | 5.6% |

## Пробелы

- нет кейсов: detail × supergroup
- нет кейсов: code × supergroup
- нет кейсов: prompt × supergroup
```

## Корпус ошибок

`collect_failures` собирает обезличенный (редактированный) корпус упавших
кейсов из одного или нескольких JSON-отчётов `scripts.eval.cli run` и
`scripts.finetune.eval_lfm3`:

```bash
python -m scripts.eval.collect_failures artifacts/eval/run.json
python -m scripts.eval.collect_failures run.json lfm.json \
  --format md --model sanya-llmfan46-heretic:q4 --reason missed_fact \
  --limit 20 --out artifacts/eval/failures.md
```

Формат по умолчанию — JSONL (`--format md` даёт markdown-таблицу); поля
записи: `case_id`, `dataset` (только имя датасета из `manifest`, без путей),
`model` (из кейса/`manifest`), `seed`, `status`, `category` (префикс `id`
или эвристика по ключевым словам), `reason` (`error`, `timeout`,
`overbudget`, `empty`, `forbidden` по `forbid_hit`, `missed_fact` по
`expect_failed`, `length`), `answer_excerpt` (до 200 символов, пробелы
схлопнуты) и `redacted` (bool). По умолчанию `answer_excerpt` проходит через
`sanitize_pii` из `scripts/finetune/export_telegram_sft.py`: ссылки,
`@username`, телефоны и длинные числовые ID заменяются на `[LINK]`,
`[USERNAME]`, `[PHONE]`, `[ID]`; `--no-redact` отключает маскирование.
Служебные поля вроде `dataset_path`, `base_url` и текста ошибок в корпус не
попадают. Приоритет у `quality.passed`: разрешённый пустой ответ
(`allow_empty`) и принятый `overbudget`-кейс с `passed: true` ошибкой не
считаются; проваленный `overbudget` получает отдельную метку `overbudget`,
а не `length`.

Сводка по причинам и категориям всегда печатается в stderr; с `--summary`
она дополнительно выводится в stdout, если корпус пишется в `--out`.
Фильтры: `--model`, `--reason`, `--limit`, `--redact/--no-redact`.
Отсутствующий файл, битый JSON или JSON без списка `cases` дают ошибку и код
возврата 1.

## Ограничения MVP

- Кейсы идут последовательно: `random.seed` глобальный, параллелить нельзя.
- Слэш-команды прогоняются только через `command` и только восемь
  хендлеров из списка выше. `command_e2e` использует настоящий
  `RequestQueue.work`, но без prefetch-колбэка поиска: фикстуры раннера
  остаются авторитетными. Колбэки инлайн-кнопок, панели настроек и команды
  вне списка не поддерживаются; для них раннер по-прежнему вызывает только
  `process_chat_message` либо возвращает `status: error` на неизвестный
  `command`.
- `EvalLLM` не реализует `summarize_dialogue` и vision; длинная история
  укладывается `fit_prompt` без суммаризации.
- `overbudget` — эвристика по `prompt_eval_count > 8500` или непоместившемуся
  запросу, а не отдельный сигнал модели.

## CI

В GitHub Actions нет GPU/Ollama, поэтому там остаются только pytest и Ruff.
`run` и `compare` — ручной/серверный профиль перед выкладкой.
