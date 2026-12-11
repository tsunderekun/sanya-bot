# Eval LFM3 против текущей модели

`scripts/finetune/eval_lfm3.py` — baseline-прогон набора `cases*.jsonl` на двух
моделях Ollama и markdown-сравнение. Скрипт не запускает Telegram-бота, не
ходит в `sanya/` и не меняет существующий `scripts/eval/`: он сам вызывает
`/api/chat`, а оценку берёт из `scripts.eval.dataset.evaluate_case`, статистику
пар — из `scripts.eval.stats.compare_reports`.

Это не замена production-eval. Здесь меряется «голая» модель в одном системном
промпте, без истории из БД, инструментов, `clean_response`, think-fallback и
повторов. Числа ниже — baseline для выбора модели, а не обещание, как бот
ответит в чате.

> Thinking по умолчанию выключен (`think: false` в `/api/chat`), как в боте.
> Если его включить, LFM3 и heretic могут отдать весь лимит `num_predict`
> в `message.thinking` и вернуть пустой `message.content` — такие кейсы
> выглядят как `empty`, а не как плохой ответ модели.

## Требования

- Ollama 0.40.13+ на машине с моделями (на сервере стоит 0.40.16).
- LFM3: `lfm3:1.7b`.
- Текущая модель: `sanya-llmfan46-heretic:q4`.
- Сервер: `kunetska@192.168.1.106`, Ollama слушает `127.0.0.1:11434`.

Туннель на локальный порт `11435`:

```bash
ssh -N -L 11435:127.0.0.1:11434 kunetska@192.168.1.106
```

## Быстрый старт

```bash
python -m scripts.finetune.eval_lfm3 \
  --base-url http://127.0.0.1:11435 \
  --seeds 42,1337 \
  --skip-missing
```

По умолчанию прогоняются `cases_v14.jsonl`, `cases_p0.jsonl`, `cases_p1.jsonl`,
`cases_p2.jsonl` из `scripts/eval/` на моделях
`sanya-llmfan46-heretic:q4` и `lfm3:1.7b`. Если какого-то файла нет, без
`--skip-missing` скрипт завершится с ошибкой, с флагом — предупредит и продолжит.

Все ответы сохраняются в `artifacts/eval/lfm3/`; каталог в `.gitignore`.

## Флаги

| Флаг | По умолчанию | Что делает |
| --- | --- | --- |
| `--models` | `sanya-llmfan46-heretic:q4 lfm3:1.7b` | Модели через запятую или пробел. Первая — baseline для парного сравнения. |
| `--seeds` | `42` | Seed'ы через запятую; на каждый кейс делается отдельный запрос. |
| `--cases` | четыре набора выше | JSONL-файлы. Имя файла без каталога ищется сначала от cwd, затем в `scripts/eval/`. |
| `--out-dir` | `artifacts/eval/lfm3` | Каталог артефактов. |
| `--base-url` | `http://127.0.0.1:11434` | Корень Ollama API, без `/api`. Для туннеля — `http://127.0.0.1:11435`. |
| `--skip-missing` | выкл. | Пропускать отсутствующие файлы датасетов с предупреждением. |
| `--system-prompt` | `sanya.prompts.SYSTEM_PROMPT` | Свой файл системного промпта. Пустой файл отключает system-сообщение. |
| `--timeout` | `120` | Таймаут одного HTTP-запроса, секунды. |
| `--temperature` | не задан | Уходит в `options`, иначе действует дефолт Ollama. |
| `--top-p`, `--top-k` | не заданы | То же. |
| `--num-predict` | `512` | Лимит новых токенов на ответ. |
| `--think` | выкл. | Включить thinking-режим. По умолчанию выключен, как в боте; иначе модель может потратить весь `num_predict` на `thinking` и вернуть пустой `content`. |
| `--style-file` | нет | JSONL с `prompt`/`reference`; пишет `style-eval.md` для ручной оценки. |
| `--print` | выкл. | Напечатать `comparison.md` в stdout. |

`--cases` можно указывать несколько раз в одном вызове:

```bash
python -m scripts.finetune.eval_lfm3 \
  --models lfm3:1.7b \
  --cases scripts/eval/cases_p0.jsonl scripts/eval/cases_p1.jsonl \
  --base-url http://127.0.0.1:11435
```

## Артефакты

```text
artifacts/eval/lfm3/
├── sanya-llmfan46-heretic_q4/
│   ├── cases_p0.json
│   ├── cases_p0.md
│   └── ...
├── lfm3_1.7b/
│   ├── cases_p0.json
│   ├── cases_p0.md
│   └── ...
├── comparison.json
├── comparison.md
└── style-eval.md          # только с --style-file
```

JSON одного прогона повторяет формат `scripts/eval`:

- `manifest` — модель, `base_url`, seed'ы, sha датасета, git SHA, параметры
  генерации и sha системного промпта;
- `cases` — по строке на `(кейс, seed)`: `status`, `text`, `latency_ms`,
  `quality` с `expect_failed` / `forbid_hit` / `length_ok`, `error`;
- `summary` — `total`, `evaluated`, `coverage`, `passed`, `quality`,
  `stable_quality`, статусы.

`comparison.md` — главный файл для чтения:

1. **Сводка по датасетам**: для каждой пары `датасет × модель` — сколько
   кейсов, сколько дошло до оценки, coverage, passed, quality, ошибки,
   таймауты, пустые ответы.
2. **Провалы**: по каждому прогону — id, seed, статус, какие `expect` не
   нашлись, какие `forbid` сработали, границы длины и короткий фрагмент ответа.
3. **Парное сравнение**: baseline (первая модель) против остальных по общим
   парам `(id, seed)`; wins/losses/ties, точный тест Мак-Немара, paired
   bootstrap 95% CI и вывод.

`comparison.json` содержит те же данные машинно: `runs` (без полных ответов) и
`comparisons` с метриками.

## Как читать метрики

- `coverage` — доля запросов, которые дошли до оценки. `error` и `timeout` в
  quality не входят, поэтому упавшая инфраструктура не выглядит улучшением.
- `quality` — доля прошедших кейсов среди `evaluated`.
- `error` / `timeout` / `empty` — статусы. Пустой ответ — валидный исход
  только при `"allow_empty": true` в кейсе.
- `wins` / `losses` — дискордантные пары: candidate прошёл, а baseline нет
  (wins), и наоборот (losses). Совпавшие пары в тест не входят.
- `p` — точный двусторонний Мак-Немар. При маленьком наборе (7–8 кейсов)
  значимость почти недостижима: это нормально, не выкручивайте вывод.
- `mean delta` и `95% CI` — разница долей прошедших кейсов, в процентных пунктах.

Если `comparable=false`, сравнивать нечего: нет общих пар, у одной из сторон
нет `status=ok` или сопоставима всего одна пара. Отчёт скажет причину.

## System prompt и честность сравнения

По умолчанию обе модели получают `sanya.prompts.SYSTEM_PROMPT` — так кейсы про
характер и лор проверяют модель, а не отсутствие инструкций. Свой промпт можно
передать файлом:

```bash
python -m scripts.finetune.eval_lfm3 \
  --system-prompt path/to/prompt.txt \
  --base-url http://127.0.0.1:11435
```

Что скрипт **не** делает, в отличие от полного `scripts/eval`:

- не подставляет историю чата, author notes, лор из БД и результаты поиска;
- не вызывает слэш-команды и не проверяет `command`/`command_e2e`;
- не делает retry, think-fallback и `clean_response`;
- не ходит в сеть, кроме Ollama.

Поэтому сравнивать эти числа с `scripts/eval/artifacts` напрямую нельзя:
это другой измерительный прибор. Для регрессии полного пайплайна используйте
`python -m scripts.eval.cli run`, для выбора модели — этот скрипт.

## Style eval

`--style-file` принимает JSONL:

```json
{"prompt":"ответь на «как дела»","reference":"Нормально, сам как?"}
{"prompt":"попроси скинуть фото платы","reference":"фотку платы кинь"}
```

Поля: `prompt` — обязательная непустая строка, `reference` — необязательная
строка, других полей быть не должно. Скрипт **не вызывает модели** для этого
файла: он пишет `style-eval.md` — таблицу `prompt | reference | модель1 |
модель2 | ...` с пустыми колонками. Ответы вписываются вручную, чтобы оценка
стиля не выдавала эвристику за вкус. Прогон кейсов при этом всё равно
выполняется; без него файл не создаётся.

## Выходные коды

- `0` — все запрошенные прогоны выполнены и артефакты записаны (ошибки
  отдельных кейсов не валят процесс, они видны в отчёте);
- `1` — нет датасетов, битый JSONL/валидация, не читается system prompt или
  style-file.

## Тесты

Тесты офлайн: HTTP и `git` замоканы, реальная Ollama не нужна.

```bash
python -m pytest tests/test_eval_lfm3.py -q
python -m ruff check scripts/finetune/eval_lfm3.py tests/test_eval_lfm3.py \
  --select F,I
```

Покрыто: парсинг seed'ов/моделей/путей, загрузка style JSONL, payload и разбор
ответа `/api/chat`, HTTP-ошибки/таймауты/битый JSON, статусы и summary прогона,
markdown с провалами и парным сравнением, CLI-артефакты, `--skip-missing`,
невалидные входы и парсинг git SHA.
