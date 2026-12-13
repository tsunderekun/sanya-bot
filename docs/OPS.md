# OPS — как мы всё делаем

Runbook по данным, обучению, деплою и оценке. Обновлять при изменении
процесса. Короткая памятка — в `AGENTS.md`.

## 0. Окружение

| Что | Где |
| --- | --- |
| Репозиторий (Windows) | `C:\Users\atsun\OneDrive\Документы\ponyeb-char` |
| То же в WSL | `/mnt/c/Users/atsun/OneDrive/Документы/ponyeb-char` |
| Venv обучения (WSL) | `~/.venvs/sanya-finetune` |
| Venv бота/тестов (WSL) | `.venv` в репозитории |
| Сервер | `kunetska@192.168.1.106`, ключ `~/.ssh/sanya-server` (копия из `C:\Users\atsun\.ssh\id_ed25519`, chmod 600) |
| Прод-бот | `/home/kunetska/sanya-bot`, user-unit `sanya-bot`, ollama на `127.0.0.1:11434` |
| GPU | локально RTX 5070 12 ГБ, сервер RTX 3060 12 ГБ |

WSL по умолчанию 15 ГБ RAM; для merge нужен `C:\Users\atsun\.wslconfig`:

```ini
[wsl2]
memory=24GB
swap=8GB
```

После правки: `wsl --shutdown`.

## 1. Пуш в GitHub

В WSL нет креденшелов — `git push` падает с
`could not read Username for 'https://github.com'`. Пушим из Windows:

```powershell
cd 'C:\Users\atsun\OneDrive\Документы\ponyeb-char'
git push origin main
```

Проверка: `git ls-remote origin -h refs/heads/main` (работает и из WSL).

## 2. Деплой бота

Сервер — копия, не git. Бэкап, scp, рестарт:

```bash
ssh -i ~/.ssh/sanya-server kunetska@192.168.1.106 \
  'cp sanya-bot/sanya/prompts.py sanya-bot/sanya/prompts.py.bak-$(date +%Y%m%dT%H%M%S)'
scp -i ~/.ssh/sanya-server sanya/prompts.py \
  kunetska@192.168.1.106:/home/kunetska/sanya-bot/sanya/prompts.py.new
ssh -i ~/.ssh/sanya-server kunetska@192.168.1.106 \
  'mv sanya-bot/sanya/prompts.py.new sanya-bot/sanya/prompts.py && systemctl --user restart sanya-bot'
ssh -i ~/.ssh/sanya-server kunetska@192.168.1.106 systemctl --user is-active sanya-bot
```

Смена модели бота — файл `~/.local/state/sanya-bot/model_override`
(одна строка с именем модели) + рестарт. Бэкап прошлого значения держим
в `model_override.prev`.

## 3. Данные

Экспорты Telegram (три штуки, 145 885 сообщений):

- `C:\Users\atsun\Downloads\Telegram Desktop\result.json` — личка «Арсевка»
- `...\ChatExport_2026-12-11\result.json` — личка «Спермер»
- `...\ChatExport_2026-12-11 (1)\result.json` — группа «ХУЙ ВРАГАМ КУДРОВО»
- `result.json` в корне репо — **старый** экспорт, не смешивать.

Сборка:

```bash
# экспортёр склеивает подряд идущие сообщения Сани (≤180 c, ≤400 симв.)
# и подставляет reply-контекст; статистика печатается
python -m scripts.finetune.export_telegram_sft \
  --input <3 пути> --out-dir artifacts/finetune-combined-v2

# фильтр: короткие (<25 симв.), односложные, дубли, «продолжения себя»
python -m scripts.finetune.filter_sft \
  --input train-mixed.jsonl --output train-mixed-filtered.jsonl \
  --sanya-marker ponyeb228 --min-chars 25 --min-words 3 \
  --instruction-ratio 0.2 --drop-substring "ты че ебанько"
```

Правила:
- 20% инструкций из `~/sanya-finetune/ru-instructions/dataset.jsonl`.
- Формат для Gemma/Qwen — `messages` с `system` (иначе утечка «Taeta:»).
- Медиана ответа после фильтра — 45–50 символов, это норма.

## 4. SFT

```bash
~/.venvs/sanya-finetune/bin/python -m scripts.finetune.train_lora \
  --data /home/dev/sanya-finetune/train-merged-v3-filtered.jsonl \
  --model llmfan46/gemma-4-E4B-it-ultra-uncensored-heretic \
  --model-class multimodal --qlora --epochs 1 --max-length 1024 \
  --batch-size 1 --grad-accum 16 --lr 1e-4 \
  --output /home/dev/sanya-finetune/llmfan-sanya-lora-vN
```

- 1 эпоха на ~9.8k примеров ≈ 611 шагов ≈ 2.5 ч.
- 2 эпохи не помогли (v3 хуже v2), больше не крутим.
- Запускать через `setsid nohup … > log 2>&1 &`, чтобы не зависеть от сессии.

## 5. DPO (эксперимент, не дал результата)

```bash
python -m scripts.finetune.train_dpo \
  --data dpo-pairs.jsonl --output qwen-dpo-lora \
  --epochs 1 --lr 5e-5 --beta 0.1 --max-length 1024
```

Пары: `prompt` (чат-контекст), `chosen` (реальный ответ Сани),
`rejected` (ответ модели с тиком). DPO на таких парах ломает модель:
ответы становятся длинными и бессвязными. Нужна сначала SFT-стабилизация
и ручная/LLM-разметка пар.

## 6. Дистилляция (эксперимент)

```bash
python -m scripts.finetune.distill_teacher \
  --input prompts.jsonl --output distill.jsonl \
  --model sanya-llmfan46-heretic:q4 --base-url http://127.0.0.1:11435 \
  --limit 600 --temperature 0.6 --teacher-suffix-file suffix.txt
```

Учитель = heretic + production prompt. Важно: не цитировать в промпте
фразы-паразиты — модель начинает их пародировать (так вылезло
«ты че ебанько» в 38% ответов). После чистки промпта доля упала, но
пригодных примеров всё равно мало.

## 7. Merge → GGUF → Ollama

```bash
# merge (мультимодальные базы — --model-class multimodal; память 24 ГБ)
~/.venvs/sanya-finetune/bin/python -m scripts.finetune.merge_lora \
  --base llmfan46/gemma-4-E4B-it-ultra-uncensored-heretic \
  --adapter ~/sanya-finetune/llmfan-sanya-lora-vN \
  --output ~/sanya-finetune/llmfan-sanya-merged-vN

# GGUF bf16
cd ~/llama.cpp && ~/.venvs/sanya-finetune/bin/python convert_hf_to_gguf.py \
  ~/sanya-finetune/llmfan-sanya-merged-vN \
  --outfile ~/sanya-finetune/model-bf16.gguf --outtype bf16

# Q4_K_M (готовый бинарь в ~/sanya-finetune/llama-bin/llama-b13171)
cd ~/sanya-finetune/llama-bin/llama-b13171 && \
  ./llama-quantize ~/sanya-finetune/model-bf16.gguf ~/sanya-finetune/model-q4.gguf Q4_K_M
```

Загрузка и регистрация:

```bash
scp -i ~/.ssh/sanya-server model-q4.gguf kunetska@192.168.1.106:/home/kunetska/
ssh -i ~/.ssh/sanya-server kunetska@192.168.1.106 sha256sum model-q4.gguf
ssh -i ~/.ssh/sanya-server kunetska@192.168.1.106 \
  'mv model-q4.gguf .ollama/models/blobs/sha256-<sha>'
ssh -i ~/.ssh/sanya-server kunetska@192.168.1.106 \
  'python3 recreate-ollama.py <name> <sha>'   # gemma4, с TEMPLATE
# для Qwen: recreate-qwen.py (renderer/parser qwen3.5 + ChatML TEMPLATE)
```

`ollama create` CLI на сервере не работает (`unexpected EOF`) — только API.

## 8. Eval

```bash
ssh -i ~/.ssh/sanya-server -N -L 11435:127.0.0.1:11434 kunetska@192.168.1.106 &
cd <repo> && .venv/bin/python -m scripts.finetune.eval_lfm3 \
  --models <model> --seeds 42,1337 \
  --base-url http://127.0.0.1:11435 \
  --out-dir artifacts/eval/<label>
```

Наборы: `cases_v14.jsonl` + `cases_p0..p2.jsonl`, 2 сида. Результат —
`comparison.md`. Базовые цифры heretic: 47.0 / 42.9 / 56.2 / 75.0.
С `CORE_FACTS`: 44.0 / 42.9 / 81.2 / 100.

Метрика regex-based: «провал» часто значит «нет нужного ключевого слова»,
а не глупость. Для честных выводов добавлять ручное side-by-side.

## 9. Гигиена

- На сервере держим: `sanya-llmfan46-heretic:q4`, `llmfan-sanya-v2:q4`,
  `moondream:latest`. Остальное — `ollama rm`.
- Локально чистим merged/bf16/q4 после деплоя: адаптеры (~70–430 МБ)
  оставляем, промежуточные 15 ГБ файлы удаляем.
- Блобы чистить только через `ollama rm`, не руками.

## 10. Уроки

- FU на переписке даёт потолок ~27% против 47% у heretic: данные учат
  манере, но не фактам. Без RAG/промпта не взлетит.
- Склейка разбитых сообщений и reply-контекст улучшают данные, но не eval.
- Фразы-примеры в промпте модель копирует дословно — не цитировать
  ругательства и мемы в инструкциях.
- Для Gemma/Qwen в Ollama обязателен TEMPLATE, иначе мусор.
- Прогресс обучения смотреть в логе (`tail -c`), там tqdm; loss пишется
  в конце прогона.
