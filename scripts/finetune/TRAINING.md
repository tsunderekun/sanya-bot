# QLoRA/LoRA SFT для LFM3-1.7B

Пайплайн дообучения `LiquidAI/LFM3-1.7B` на выгрузке Telegram-чата. Лосс
считается только по ответу ассистента, промпт и история диалога маскируются.
По умолчанию — 4-bit QLoRA, которая влезает в 6 ГБ VRAM; 16-битный LoRA
поддерживается флагом `--no-qlora`, но на 6 ГБ не помещается.

Файлы:

| Файл | Назначение |
|---|---|
| `scripts/finetune/train_lora.py` | валидация JSONL, конфиги, запуск обучения |
| `scripts/finetune/requirements-finetune.txt` | отдельное GPU-окружение |
| `tests/test_train_lora.py` | тесты без GPU и без тяжёлых зависимостей |
| `scripts/finetune/export_telegram_sft.py` | готовит JSONL (владелец — агент данных) |

## 1. Формат данных

Один JSON-объект на строку, пустые строки игнорируются, лишние поля
(`id`, `source`, метаданные) не мешают. Поддерживаются два формата.

### `messages`

```json
{"messages": [
  {"role": "system", "content": "Ты — Саня, участник дружеского чата."},
  {"role": "user", "content": "как дела?"},
  {"role": "assistant", "content": "нормально"}
]}
```

Последнее сообщение обязано быть от `assistant` — это цель обучения.
Всё, что до него, становится промптом. Роли: `system`, `user`, `assistant`.
Системное сообщение должно идти первым; если оно встречается дальше, будет
предупреждение в отчёте.

### `prompt` + `completion`

Это формат `export_telegram_sft.py`:

```json
{"prompt": "Ты — Саня...\n\n[Петя]: как дела?", "completion": "нормально"}
```

Строка `prompt` оборачивается в сообщение `user`, `completion` — в
`assistant`. Дополнительно принимаются списки сообщений:

```json
{"prompt": [{"role": "user", "content": "как дела?"}],
 "completion": [{"role": "assistant", "content": "нормально"}]}
```

В `completion`-списке должен быть ровно один `assistant`.

Строковый `prompt` оборачивается в **одно** сообщение `user`: шаблон чата
добавит только `<|im_start|>user ... <|im_end|>`, а системная инструкция и
история `[Имя]: текст` останутся внутри этого сообщения — так их и пишет
`export_telegram_sft.py`. На инференсе придерживайтесь того же формата
промпта, иначе распределение текста разойдётся с обучением.

### Что проверяет валидация

- обязательные поля и типы: `messages` **или** `prompt`+`completion`;
- непустые сообщения (пробелы тоже считаются пустотой);
- допустимые роли и непустой `completion`;
- последнее сообщение — `assistant`, в промпте есть хотя бы один `user`;
- оценка длины: примеры, близкие к `--max-length` или длиннее, попадают в
  предупреждение, а при обучении отбрасываются (TRL иначе обрезал бы конец,
  то есть ответ);
- баланс: доля сообщений ассистента, медианная длина ответа, повторы
  одинаковых completion;
- отчёт по каждому файлу: `records / valid / invalid`, роли, длины,
  перцентили токенов, строки проблемных записей.

Оценка токенов в отчёте — приблизительная (~3 символа на токен). Точная
длина проверяется настоящим токенизатором перед стартом обучения; примеры,
которые не влезают в `--max-length`, отбрасываются с предупреждением.

### Выгрузка из Telegram

```bash
python -m scripts.finetune.export_telegram_sft --input result.json
```

Скрипт пишет `artifacts/finetune/{train,val,test}.jsonl` и `stats.json`,
делит данные хронологически (80% / 90%). Детали фильтров, PII-замен и
split'ов — в `scripts/finetune/DATA.md`. `train_lora.py` принимает либо
конкретный файл, либо каталог — тогда берётся `train.jsonl`:

```bash
python -m scripts.finetune.train_lora --data artifacts/finetune --validate-only
```

Саня часто дробит мысль на несколько сообщений. По умолчанию экспортёр
склеивает подряд идущие его сообщения (интервал ≤ 180 с, итог ≤ 400
символов) в один ответ — иначе каждый обрывок становится отдельным
примером и модель учится отвечать фразами без контекста:

```bash
--merge-gap 180 --merge-max-chars 400   # 0 отключает склейку
```

После сборки датасет полезно проредить: `filter_sft.py` выбрасывает
ответы короче 25 символов, односложные, дубли и строки, где последняя
реплика в контексте — от самого Сани (он продолжает себя, а не отвечает
собеседнику).

```bash
python -m scripts.finetune.filter_sft \
  --input train-mixed.jsonl --output train-mixed-filtered.jsonl
```

`filter_sft.py` понимает оба формата данных — и `messages`, и
`prompt`/`completion` от `export_telegram_sft.py`: строковый `prompt`
разбивается по первому `\n\n` на system и user, а если разделителя нет,
целиком становится user; `completion` — assistant. На выходе всегда
`messages`. Записи без поддерживаемого формата — ошибка с номером строки
и кодом 1; пустой результат фильтрации тоже даёт код 1 и не пишет файл.

`val.jsonl` и `test.jsonl` в этом пайплайне не используются для early
stopping: цикла оценки здесь нет. Это отложенные срезы для ручной проверки
генераций после обучения.

## 2. Установка

Нужен отдельный venv: бот и обучение требуют разных версий пакетов.
PyTorch ставится с CUDA-индексом под драйвер, остальное — из
`requirements-finetune.txt`.

```bash
py -3.12 -m venv .venv-finetune
# Windows
.venv-finetune\Scripts\activate
# Linux
# . .venv-finetune/bin/activate

python -m pip install --upgrade pip
pip install --index-url https://download.pytorch.org/whl/cu128 "torch>=2.6,<3"
pip install -r scripts/finetune/requirements-finetune.txt
```

Проверка GPU:

```bash
python -c "import torch; print(torch.__version__, torch.cuda.is_available(), torch.cuda.get_device_name(0), torch.cuda.is_bf16_supported())"
```

Версии, под которые написан тренер: Transformers 5.24, TRL 1.16, PEFT 0.21.
Если у GPU нет bf16, `train()` сам переключится на fp16 и напечатает
предупреждение. На Windows bitsandbytes требует свежую версию (>=0.45);
если 4-bit не заводится, проще запустить обучение в WSL2 или на cloud GPU.

## 3. Быстрый старт

Проверка данных (без GPU, без torch):

```bash
python -m scripts.finetune.train_lora \
  --data artifacts/finetune/train.jsonl \
  --validate-only
```

Печать итогового конфига (JSON, тоже без импорта torch):

```bash
python -m scripts.finetune.train_lora \
  --data artifacts/finetune \
  --output artifacts/finetune/lfm3-sanya-lora \
  --dry-run
```

Обучение QLoRA:

```bash
python -m scripts.finetune.train_lora \
  --data artifacts/finetune \
  --output artifacts/finetune/lfm3-sanya-lora \
  --qlora \
  --epochs 2 \
  --max-length 2048 \
  --batch-size 1 \
  --grad-accum 16 \
  --lr 2e-4 \
  --lora-r 16 \
  --lora-alpha 32
```

16-битный LoRA (нужно >=24 ГБ VRAM):

```bash
python -m scripts.finetune.train_lora \
  --data artifacts/finetune \
  --output artifacts/finetune/lfm3-sanya-lora-16bit \
  --no-qlora --max-length 2048
```

### CLI

| Флаг | По умолчанию | Смысл |
|---|---|---|
| `--data` | обязателен | JSONL или каталог с `train.jsonl` |
| `--output` | `artifacts/finetune/lfm3-sanya-lora` | каталог адаптера |
| `--model` | `LiquidAI/LFM3-1.7B` | базовая модель |
| `--model-class` | `auto` | `auto`, `causal` или `multimodal`; Gemma 4 / Qwen3.5 — multimodal |
| `--qlora/--no-qlora` | `--qlora` | 4-bit NF4 или 16-bit LoRA |
| `--epochs` | `2` | эпохи (можно дробное) |
| `--max-length` | `2048` | максимум токенов на пример |
| `--batch-size` | `1` | примеров на устройство |
| `--grad-accum` | `16` | эффективный батч = 1×16 |
| `--lr` | `2e-4` | learning rate |
| `--lora-r` | `16` | ранг LoRA |
| `--lora-alpha` | `32` | alpha LoRA |
| `--target-modules` | `auto` | модули LoRA; `auto` = LFM3/Qwen по имени модели, иначе `all-linear` |
| `--seed` | `42` | seed обучения |
| `--dry-run` | — | печать конфига и выход |
| `--validate-only` | — | только валидация данных |

Для Gemma 4 E4B: `--model-class multimodal`, `max_length 1024` (датасет
укладывается в 816 токенов), QLoRA. Vision/audio tower автоматически
исключаются из LoRA, а модель грузится с `attn_implementation="eager"`.

`--dry-run` и `--validate-only` взаимоисключающие. `--dry-run` печатает
конфиг в stdout, предупреждения и ошибки — в stderr; код возврата 1, если
данные невалидны.

### Гиперпараметры

- `r=16, alpha=32, lr=2e-4, epochs=2` — безопасный старт для 3–10 тыс.
  примеров.
- Меньше 1 тыс. примеров: `--lora-r 8 --lora-alpha 16 --epochs 2 --lr 1e-4`,
  иначе модель быстро переобучается на стиль отдельных реплик.
- Больше 20 тыс. примеров: можно оставить `r=16`, но следить за временем;
  `--epochs 1` часто достаточно.
- `--max-length 2048` покрывает системный промпт и ~6 сообщений контекста.
  Для более длинных диалогов поднимайте до 4096, если позволяет VRAM.

После обучения в `--output` лежат адаптер PEFT, токенизатор и
`training_summary.json` с конфигом, числом использованных/отброшенных
примеров и метриками.

## 4. VRAM и время

Оценки для QLoRA 4-bit, `r=16`, gradient checkpointing, `batch=1`.
Точные цифры зависят от драйвера, фрагментации и версии bitsandbytes.

| VRAM | `max-length` | Оценка пика | Комментарий |
|---|---|---|---|
| 6 ГБ | 2048 | ~3.2 ГБ | целевой режим, остаётся запас |
| 6 ГБ | 4096 | ~4.5 ГБ | возможно, но рискованно |
| 8 ГБ | 4096 | ~4.5 ГБ | комфортно |
| 12 ГБ | 8192 | ~6.5–7 ГБ | комфортно |
| 16 ГБ | 8192 | ~7 ГБ | можно пробовать 16-bit LoRA на 2048 |
| 24 ГБ | 4096 | ~6.5 ГБ | 16-bit LoRA тоже помещается |

Почему 16-bit LoRA не влезает в 6 ГБ: веса 1.73B в bf16 — это ~3.5 ГБ,
плюс активации (~1.5 ГБ на 2048), оптимизатор и контекст CUDA. Итого
~6.3 ГБ, то есть уже за пределом. QLoRA хранит веса в 4-bit (~1 ГБ) и
считает в bf16, поэтому пик ~3.2 ГБ.

Время: `токены = примеры × средняя длина × эпохи`. Ориентиры для
1 млн токенов QLoRA:

| GPU | Скорость, ток/с | 1 млн токенов |
|---|---|---|
| 6 ГБ ноутбук (RTX 3060 Mobile и похожие) | 250–450 | 37–67 мин |
| 12 ГБ (RTX 3060/4070) | 500–900 | 18–33 мин |
| 24 ГБ (RTX 4090) | 1800–2800 | 6–9 мин |
| A100 40 ГБ | 3000–5000 | 3–6 мин |

Пример: 5 тыс. примеров по ~600 токенов = 3 млн токенов за эпоху.
Две эпохи на 6-гиговой карте — примерно 3.5–6.5 часа, на 4090 — 35–55 минут.
Короткие примеры и padding снижают реальную пропускную способность.

## 5. Cloud GPU

Локальная 6-гиговая карта подходит для отладки, но для полного прогона
удобнее арендовать GPU. Ориентиры по ценам (меняются): RTX 4090 24 ГБ —
$0.3–0.7/час, A100 40 ГБ — $1.2–2/час, L4/A10 24 ГБ — $0.4–0.8/час.

- QLoRA: достаточно 8–12 ГБ, но 24 ГБ дадут больший `max-length` и скорость.
- 16-bit LoRA: берите 24 ГБ и больше.
- Диск: модель + чекпоинты + merged + GGUF — закладывайте 15–20 ГБ.
- Перед арендой проверьте, что у провайдера есть CUDA 12.x и Python 3.12.

Типовой сценарий:

```bash
# локально: отправить данные и код
rsync -av artifacts/finetune/ USER@HOST:/workspace/data/
rsync -av scripts/finetune/ USER@HOST:/workspace/scripts/finetune/

# на инстансе
cd /workspace
python -m venv .venv && . .venv/bin/activate
pip install --index-url https://download.pytorch.org/whl/cu124 "torch>=2.6,<3"
pip install -r scripts/finetune/requirements-finetune.txt
export HF_HOME=/workspace/hf-cache
python -m scripts.finetune.train_lora --data /workspace/data \
  --output /workspace/out/lfm3-sanya-lora --qlora --max-length 4096

# локально: забрать адаптер и остановить инстанс
rsync -av USER@HOST:/workspace/out/lfm3-sanya-lora/ artifacts/finetune/lfm3-sanya-lora/
```

`HF_HOME` на сетевом диске экономит повторную загрузку базовой модели.
Модель публичная, `HF_TOKEN` не нужен. Не оставляйте инстанс включённым
после скачивания адаптера.

## 6. Merge → GGUF → Ollama

### 6.1 Слить адаптер с базой

Нужно ~16 ГБ RAM и ~10 ГБ диска. Merge делается в bf16, не в 4-bit:
QLoRA-адаптер накладывается на полные веса.

```bash
python -m scripts.finetune.merge_lora \
  --adapter artifacts/finetune/lfm3-sanya-lora \
  --output artifacts/finetune/lfm3-sanya-merged
```

Скрипт грузит базу в bf16 на CPU, накладывает LoRA и сохраняет Safetensors.
Нужно ~16 ГБ RAM и ~10 ГБ диска. Если RAM мало, делайте merge на GPU с
`device_map="auto"` и `dtype=torch.bfloat16`.

Для мультимодальных баз (Gemma 4) укажите `--model-class multimodal` или
положитесь на автоопределение, а при нехватке RAM используйте
`--dtype fp16` (вдвое меньше памяти, для Q4-квантования разницы нет).
На WSL память поднимается в `C:\Users\<user>\.wslconfig`
(`memory=24GB`, затем `wsl --shutdown`).

### 6.2 Конвертировать в GGUF

Нужен свежий [llama.cpp](https://github.com/ggml-org/llama.cpp): архитектура
`lfm3` появилась не в самых старых релизах. Если конвертер пишет
`unknown model architecture: lfm3`, обновите репозиторий.

```bash
git clone https://github.com/ggml-org/llama.cpp
cd llama.cpp
python -m pip install -r requirements.txt
cmake -B build
cmake --build build --config Release -j

python convert_hf_to_gguf.py \
  ../artifacts/finetune/lfm3-sanya-merged \
  --outfile ../artifacts/finetune/lfm3-sanya-f16.gguf \
  --outtype f16

./build/bin/llama-quantize \
  ../artifacts/finetune/lfm3-sanya-f16.gguf \
  ../artifacts/finetune/lfm3-sanya-q4_k_m.gguf \
  Q4_K_M
```

На Windows бинарники лежат в `build\bin\Release\`, например
`llama-quantize.exe`. Для 6 ГБ VRAM берите `Q4_K_M`; если нужно ещё
компактнее — `Q4_K_S` или `Q3_K_M`, но качество просядет.

### 6.3 Загрузить в Ollama

У LFM3 уже есть официальная модель в библиотеке Ollama (`lfm3:1.7b`) с
правильным Go-шаблоном. Надёжный путь — взять её Modelfile и заменить
только `FROM` на свой GGUF, чтобы не собирать шаблон LFM3 вручную:

```bash
ollama pull lfm3:1.7b
ollama show --modelfile lfm3:1.7b > Modelfile.lfm3

# в Modelfile.lfm3 замените строку FROM на абсолютный путь к вашему GGUF:
# FROM C:/work/ponyeb-char/artifacts/finetune/lfm3-sanya-q4_k_m.gguf

ollama create lfm3-sanya -f Modelfile.lfm3
ollama run lfm3-sanya "Привет, как дела?"
```

Проверка, что шаблон и параметры подхватились:

```bash
ollama show --modelfile lfm3-sanya
ollama show --template lfm3-sanya
```

Если создавать модель из «голого» GGUF без Modelfile, Ollama попробует
взять шаблон из метаданных GGUF. Для сложного шаблона LFM3 (thinking,
tools) это не всегда заканчивается хорошо: проверяйте `ollama show
--template`, и при пустом/универсальном шаблоне используйте вариант с
официальным Modelfile выше.

Для Gemma 4 при создании через `/api/create` обязательно передавайте
шаблон диалога и стоп-токены вручную, иначе модель получает склеенный
текст без `<|turn>`-маркеров и отвечает мусором из 3–8 слов:

```
TEMPLATE "{{ if .System }}<bos><|turn>system
{{ .System }}<turn|>
{{ end }}{{ if .Prompt }}<|turn>user
{{ .Prompt }}<turn|>
{{ end }}<|turn>model
{{ .Response }}<turn|>
"
PARAMETER stop <bos>
PARAMETER stop <|turn>
PARAMETER stop <turn|>
PARAMETER stop <|turn>user
```

Сверяйтесь с `ollama show --modelfile sanya-llmfan46-heretic:q4`: рабочая
модель должна содержать `TEMPLATE`, а не только `RENDERER gemma4`.

В боте модель задаётся переменной `MODEL_NAME`:

```env
MODEL_NAME=lfm3-sanya:latest
```

После смены модели перезапустите бота. Контекст инференса (`num_ctx`)
выставляйте отдельно: обучение на 2–4 тыс. токенов не делает модель
специалистом на все 256K контекста.

## 7. Тесты и линт

Тесты не требуют GPU, torch, transformers, trl и peft: проверяются
аргументы, парсинг обоих форматов, ошибки валидации, конфиги QLoRA/LoRA и
`--dry-run` (в отдельном процессе дополнительно проверяется, что torch не
импортируется).

```bash
python -m pytest tests/test_train_lora.py -q
python -m ruff check scripts/finetune/train_lora.py tests/test_train_lora.py --select F,I
```

Ожидаемо: `36 passed` и `All checks passed!`.

## 8. Troubleshooting

| Симптом | Что делать |
|---|---|
| `ModuleNotFoundError: torch` | активировать `.venv-finetune`, поставить torch с CUDA-индексом |
| `CUDA out of memory` | уменьшить `--max-length` (2048 → 1024), оставить `--batch-size 1`, не выключать QLoRA |
| `bfloat16 is not supported` | тренер сам перейдёт на fp16; можно не вмешиваться |
| bitsandbytes падает на Windows | обновить до >=0.45, проверить CUDA-драйвер, при проблемах — WSL2/cloud |
| `tokenizer has no chat template` | проверьте `--model`, нужен `trust_remote_code=True` (уже включён) |
| примеры отбрасываются как длинные | поднять `--max-length` или сократить контекст в экспорте (`--context`) |
| loss не падает | проверить, что completion не пустой, снизить `--lr`, увеличить эпохи, посмотреть `--validate-only` |
| модель повторяет одно и то же | в данных много дублей; отчёт покажет `top repeats`, почистите датасет |
| `unknown model architecture: lfm3` | обновить llama.cpp/конвертер |
| Ollama отвечает мусором | проверить `ollama show --template`, собрать модель из официального Modelfile |
| в ответах `<think>` | LFM3 по умолчанию включает thinking; используйте официальный шаблон Ollama или уберите теги в боте |

## 9. Ограничения

- Обучение идёт только по последнему ответу ассистента в примере. Промежуточные
  реплики ассистента в промпте не дают лосса — это осознанный компромисс,
  чтобы один пример был одним ответом.
- Нет eval-цикла и early stopping; `val.jsonl`/`test.jsonl` нужны для ручной
  проверки. Метрики обучения пишутся в `training_summary.json`.
- QLoRA — это адаптер поверх 4-bit базы; merge делается в bf16 и может немного
  отличаться от того, что модель видела при обучении.
- `trust_remote_code=True` исполняет код из репозитория модели. Модель
  официальная (LiquidAI), но при смене `--model` на сторонний репозиторий это
  надо учитывать.
