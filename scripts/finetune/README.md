# Дообучение LFM3 под Саню

Пайплайн для SFT `LiquidAI/LFM3-1.7B` на экспортах Telegram. Тренируется только
стиль и манера, не факты: лор, железо и поиск остаются на заметках/RAG.

## Состав

| Файл | Что делает |
|---|---|
| `export_telegram_sft.py` | Telegram JSON → `prompt/completion` JSONL, PII, контекст, хронологический split |
| `train_lora.py` | валидация JSONL, QLoRA/LoRA-конфиг, запуск SFT через TRL |
| `eval_lfm3.py` | baseline/eval LFM3 против текущей модели на `cases*.jsonl` |
| `DATA.md` | формат данных, фильтры, PII, split, несколько экспортов |
| `TRAINING.md` | установка GPU-окружения, гиперпараметры, VRAM, GGUF/Ollama |
| `EVAL.md` | как гонять сравнение моделей и читать метрики |

## Данные

Сейчас используются три экспорта:

- личная переписка с одним кентом (`Downloads/Telegram Desktop/result.json`);
- личная переписка с другим (`Downloads/Telegram Desktop/ChatExport_2026-12-11/result.json`);
- обновлённый групповой чат (`Downloads/Telegram Desktop/ChatExport_2026-12-11 (1)/result.json`).

Старый групповой `result.json` в корне репозитория не использовать вместе с новым:
это тот же чат, будут дубли.

Комбинированный срез:

```text
145 885 сообщений, 3 источника
27 343 сообщения Сани после базовых фильтров
20 147 примеров: train 12 424 / val 4 190 / test 3 533
median 153 токена, p95 196, max 470 (лимит 2048)
```

Пересобрать:

```bash
python -m scripts.finetune.export_telegram_sft \
    --input \
      "$HOME/Downloads/Telegram Desktop/result.json" \
      "$HOME/Downloads/Telegram Desktop/ChatExport_2026-12-11/result.json" \
      "$HOME/Downloads/Telegram Desktop/ChatExport_2026-12-11 (1)/result.json" \
    --out-dir artifacts/finetune-combined
```

`artifacts/` в `.gitignore`. Реальные сообщения и `result.json` не коммитить.

## Проверка и обучение

```bash
python -m scripts.finetune.train_lora \
    --data artifacts/finetune-combined --validate-only

python -m scripts.finetune.train_lora \
    --data artifacts/finetune-combined --dry-run
```

QLoRA на 6 ГБ:

```bash
python -m scripts.finetune.train_lora \
    --data artifacts/finetune-combined \
    --output artifacts/finetune/lfm3-sanya-lora \
    --qlora --epochs 2 --max-length 2048 \
    --batch-size 1 --grad-accum 16 --lr 2e-4
```

Перед запуском нужно отдельное GPU-окружение:
`pip install -r scripts/finetune/requirements-finetune.txt` (torch — с CUDA-индексом,
см. `TRAINING.md`). 16-битный LoRA (`--no-qlora`) требует заметно больше VRAM.

## Eval

```bash
ssh -N -L 11435:127.0.0.1:11434 kunetska@192.168.1.106

python -m scripts.finetune.eval_lfm3 \
    --base-url http://127.0.0.1:11435 \
    --seeds 42 --skip-missing
```

Скрипт сравнивает `sanya-llmfan46-heretic:q4` и `lfm3:1.7b` на
`cases_v14.jsonl`, `cases_p0.jsonl`, `cases_p1.jsonl`, `cases_p2.jsonl`.
Это «голая» модель без истории и инструментов — baseline для выбора модели,
а не замена полному `scripts/eval`.

## Порядок работы

1. Проверить базовый LFM3 на eval **до** обучения.
2. Собрать данные и прогнать `--validate-only`.
3. QLoRA SFT (1–2 эпохи, completion-only loss).
4. Merge адаптера → GGUF → отдельная Ollama-модель.
5. Сравнить с текущей моделью на eval и вручную на отложенных диалогах.
6. Деплой только если стало лучше; иначе откат.

## Приватность

Экспорты содержат сообщения реальных людей. Не коммитить, не загружать в
публичные сервисы без согласия, по возможности тренировать локально или на
своём GPU. PII-плейсхолдеры не гарантируют, что модель не запомнит личные
факты — нужен отдельный тест на утечку.
