# Экспорт Telegram-диалогов в SFT JSONL

`scripts/finetune/export_telegram_sft.py` превращает один или несколько
экспортов Telegram (`result.json`, формат «JSON» из Telegram Desktop) в датасет
для дообучения LFM3. Скрипт использует только стандартную библиотеку Python
3.10+ и не требует `sanya/`, БД или сетевых зависимостей.

```bash
# только посчитать статистику, ничего не писать
python -m scripts.finetune.export_telegram_sft --stats-only

# обычный запуск
python -m scripts.finetune.export_telegram_sft --input result.json \
    --out-dir artifacts/finetune
```

Результат: `artifacts/finetune/{train,val,test}.jsonl` и `stats.json`.
`artifacts/` уже в `.gitignore`; данные и `result.json` коммитить нельзя.

## Формат строки

Одна строка JSONL — один пример, только два поля:

```json
{"prompt": "<system prompt>\n\n[Аня]: ...\n[Петя]: ...", "completion": "<сообщение Сани>"}
```

Выбран вариант **prompt/completion**, а не `messages`, потому что он
однозначно задаёт маскирование лосса: `completion` — единственная часть,
на которой считается loss (в TRL это `completion_only_loss=True`, в
ручных пайплайнах — токенизация prompt+completion с маской на prompt).
Никаких метаданных в строке нет, чтобы формат не ломал сторонние
загрузчики; статистика лежит отдельно в `stats.json`.

В `prompt` первым идёт system prompt (по умолчанию — константа
`DEFAULT_SYSTEM_PROMPT` в скрипте), затем пустая строка и история в том
же виде, в котором бот в проде показывает групповой чат:
`[Имя]: текст`, по одному сообщению на строку. `completion` — текст
целевого сообщения без `[Имя]:`.

System prompt можно заменить файлом:

```bash
python -m scripts.finetune.export_telegram_sft --system-prompt my_prompt.txt
```

## Фильтры

Сообщения обрабатываются по порядку; счётчики попадают в `stats.json`.
Медиа-сообщения отбрасываются целиком, даже если у них есть подпись
(консервативно: это не чистый текстовый стиль).

| Что | Условие | Куда |
| --- | --- | --- |
| service | `type != "message"` | `dropped.service` |
| forwarded | есть `forwarded_from` / `forwarded_from_id` | `dropped.forwarded` |
| media | есть `photo`, `file` или `media_type` | `dropped.media` |
| empty | текст пустой после схлопывания пробелов | `dropped.empty` |
| short | текст Сани короче `--min-chars` (по умолчанию 8) | `targets.short` |
| duplicate | текст Сани (casefold + пробелы) уже был | `targets.duplicate` |
| no context | перед сообщением нет ни одного текстового сообщения | `targets.no_context` |

Контекстные сообщения (не Сани) проходят те же фильтры service/forwarded/
media/empty, но не отбрасываются за длину: короткие «ок», «ага» — часть
живого диалога. Сообщения Сани, отброшенные как short/duplicate, всё равно
попадают в историю, чтобы не рвать контекст.

Дубликаты сравниваются по нормализованному тексту после PII-замены и
casefold, глобально по всему датасету: повторная фраза не попадёт в
другой split.

## PII

Замены применяются к тексту контекста и к completion, в таком порядке:

| Что | Плейсхолдер |
| --- | --- |
| `http://`, `https://`, `tg://`, `www.`, `t.me/` ссылки | `[LINK]` |
| `@username` (Telegram-упоминания) | `[USERNAME]` |
| телефоны (`+7...`, `8 999 ...`) | `[PHONE]` |
| числа длиной 9+ цифр | `[ID]` |

Счётчик замен по типам пишется в `stats.json` → `pii_replacements`.
Имена участников не анонимизируются (они нужны как `[Имя]:`), но проходят
через те же PII-правила и обрезаются до 48 символов.

## Контекст

`--context N` (по умолчанию 6, минимум 1) — сколько последних текстовых
сообщений чата (любых авторов) положить в prompt. Берётся хвост истории
непосредственно перед целевым сообщением; сообщения не переупорядочиваются
и не перемешиваются. Если контекста нет (целевое сообщение — первое
текстовое в экспорте), пример отбрасывается: `--context 0` запрещён.

Примеры с `context_size` 1–6 попадают в `stats.json.context`.

## Split

Split строго хронологический, по дате целевого сообщения:

* `train` — раньше `--val-from`;
* `val` — `[--val-from, --test-from)`;
* `test` — `--test-from` и позже.

По умолчанию границы — 80% и 90% временного промежутка экспорта
(константы `DEFAULT_VAL_FRACTION` / `DEFAULT_TEST_FRACTION`). Явные
границы задаются датами `YYYY-MM-DD`:

```bash
python -m scripts.finetune.export_telegram_sft \
    --val-from 2026-08-01 --test-from 2026-10-01
```

`--val-from` должен быть раньше `--test-from`, иначе скрипт вернёт ошибку.
Перемешивания нет, поэтому val/test не пересекаются с train по времени.

`--max-examples N` ограничивает число примеров **в каждом** split
(берутся самые ранние); в `stats.json` видно `available` и
`dropped_by_max_examples`.

## CLI

```text
--input PATH [PATH …]  один или несколько экспортов (по умолчанию result.json)
--out-dir PATH      каталог вывода (по умолчанию artifacts/finetune)
--self-id ID        from_id Сани (по умолчанию user368426071)
--min-chars N       минимальная длина целевого текста (8)
--context N         сообщений контекста, 1..N (6)
--val-from DATE     начало val, YYYY-MM-DD
--test-from DATE    начало test, YYYY-MM-DD
--max-examples N    максимум примеров на split
--system-prompt F   файл с system prompt
--stats-only        только напечатать stats.json в stdout
```

`--stats-only` ничего не создаёт на диске и не печатает сообщения — только
счётчики, даты и PII-статистику.

`stats.json` содержит: `messages_total`, `dropped`, `targets`,
`splits` (examples/available/from/to), `context` (min/max/avg), `dates`
(включая вычисленные границы) и `pii_replacements`.

## Ожидаемый объём

Снимок на текущем `result.json` (private_supergroup, 62 067 сообщений,
2025-07-12..2026-11-16, `--stats-only`):

* 62 067 сообщений всего; отброшено: service 41, forwarded 4 945,
  media 12 286, empty 2;
* 7 348 сообщений Сани после базовых фильтров; short 1 452,
  duplicate 282, no context 0;
* **5 614 примеров**: train 5 181, val 299, test 134;
* контекст: минимум 1, максимум 6, среднее 6.0;
* PII-замены: 1 055 usernames, 228 links, 2 phones, 4 IDs.

Числа зависят от `--min-chars`, `--context`, границ split и обновлений
экспорта, поэтому перед обучением стоит перезапустить `--stats-only`.

## Проверка

```bash
python -m pytest tests/test_export_telegram_sft.py -q
python -m ruff check scripts/finetune/export_telegram_sft.py \
    tests/test_export_telegram_sft.py --select F,I
```

Тесты используют только синтетический мини-экспорт; реальные сообщения
в тесты и документацию не попадают.

## Несколько экспортов

`--input` принимает несколько файлов. Каждый источник обрабатывается со своей
историей (контекст из лички не смешивается с контекстом группы), но дедупликация
и хронологические границы общие:

```bash
python -m scripts.finetune.export_telegram_sft \
    --input \
      "$HOME/Downloads/Telegram Desktop/result.json" \
      "$HOME/Downloads/Telegram Desktop/ChatExport_2026-12-11/result.json" \
      "$HOME/Downloads/Telegram Desktop/ChatExport_2026-12-11 (1)/result.json" \
    --out-dir artifacts/finetune-combined
```

Текущий комбинированный срез (две личные переписки + обновлённый групповой
экспорт):

* 145 885 сообщений в трёх источниках;
* 27 343 сообщения Сани после базовых фильтров;
* 20 147 примеров: train 12 424, val 4 190, test 3 533;
* median completion 153 токена, p95 196, max 470 (лимит 2048);
* PII: 1 239 usernames, 498 links, 11 phones, 21 IDs;
* train 2021-07…2025-11, val 2025-11…2026-05, test 2026-05…2026-12.

Важно: в корне репозитория лежит **старый** групповой экспорт `result.json`
(62 067 сообщений). Новый `ChatExport_2026-12-11 (1)/result.json` — тот же чат,
но полнее (70 590 сообщений). Не передавай их вместе, иначе получишь дубли;
используй только новый групповой экспорт.

Примеры из разных источников не пересекаются по контексту, но повторяющиеся
реплики Сани удаляются глобально. Это важно для лички и группы: одинаково
звучащая шутка не попадёт одновременно в train и test.

