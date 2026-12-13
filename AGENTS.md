# AGENTS.md — рабочие правила этого репозитория

Короткая памятка для агента. Подробный runbook — в `docs/OPS.md`.

## Пуш в GitHub

В WSL у git **нет креденшелов**, `git push` падает с
`could not read Username for 'https://github.com'`. Поэтому пушим
из Windows-гита (там креды в Credential Manager):

```powershell
cd 'C:\Users\atsun\OneDrive\Документы\ponyeb-char'
git push origin main
```

Прокси настроен глобально (`http.proxy socks5h://…@192.168.1.253:1080`),
`git ls-remote` из WSL работает, но upload без кред падает.

## Деплой бота на сервер

Сервер `kunetska@192.168.1.106` — **не git-репозиторий**, а копия в
`/home/kunetska/sanya-bot`. Деплой = scp изменённых файлов + рестарт:

```bash
scp -i ~/.ssh/sanya-server sanya/prompts.py \
  kunetska@192.168.1.106:/home/kunetska/sanya-bot/sanya/prompts.py.new
ssh -i ~/.ssh/sanya-server kunetska@192.168.1.106 \
  'mv sanya-bot/sanya/prompts.py.new sanya-bot/sanya/prompts.py && systemctl --user restart sanya-bot'
```

Сначала бэкап: `cp sanya-bot/sanya/prompts.py sanya-bot/sanya/prompts.py.bak-$(date +%Y%m%dT%H%M%S)`.

## Ollama: создание моделей

CLI `ollama create` на сервере ломается, используем `/api/create` с блобом.
Для Gemma и Qwen **обязателен явный TEMPLATE**, иначе модель отвечает
мусором из 3–8 слов. Готовые скрипты: `recreate-ollama.py` (gemma4),
`recreate-qwen.py` (qwen3.5) на сервере в `~`.

## Обучение и eval

```bash
# датасет: export -> filter -> mix (см. docs/OPS.md)
~/.venvs/sanya-finetune/bin/python -m scripts.finetune.train_lora \
  --data /home/dev/sanya-finetune/train-merged-v3-filtered.jsonl \
  --model llmfan46/gemma-4-E4B-it-ultra-uncensored-heretic \
  --model-class multimodal --qlora --epochs 1 --max-length 1024 \
  --batch-size 1 --grad-accum 16 --lr 1e-4 \
  --output /home/dev/sanya-finetune/llmfan-sanya-lora-vN

# eval: туннель к ollama сервера + прогон
ssh -i ~/.ssh/sanya-server -N -L 11435:127.0.0.1:11434 kunetska@192.168.1.106 &
.venv/bin/python -m scripts.finetune.eval_lfm3 --models <model> \
  --seeds 42,1337 --base-url http://127.0.0.1:11435
```

## Текущее состояние (на 2026-12-14)

- Прод-модель бота: `sanya-llmfan46-heretic:q4` + блок `CORE_FACTS`
  в `sanya/prompts.py`.
- Лучший файнтюн: `llmfan-sanya-v2:q4` (v14 27.1%), но он хуже heretic —
  на бота не ставим.
- SFT/DPO/дистилляция на переписке дают потолок ~27% против 47% у heretic.
- На сервере держим только heretic, v2 и moondream; остальное удаляем.
