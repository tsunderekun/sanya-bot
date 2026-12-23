# AGENTS.md — правила работы в ponyeb-char

Короткая памятка для людей и агентов. Подробный runbook — в `docs/OPS.md`,
модели и замеры — в `docs/MODELS.md`, контракт eval — в `scripts/eval/README.md`.

## 0. Базовые правила

- Пользователю отвечаем **по-русски** и коротко: что сделано, чем проверено,
  что задеплоено и какой коммит.
- Без явной просьбы **не менять**: прод-модель бота, `.env`, `model_override`,
  схему обучения, настройки сервера, состав установленных моделей.
- **Не светить и не принимать в чате** пароли, sudo-пароли, токены, SSH-ключи,
  прокси-креды. В ответах и логах маскировать секреты.
- Логи и прод-базу читаем **только на чтение** (`sqlite3 file:...?mode=ro`);
  диагностика не должна менять прод. Мутации — только осознанным фиксом/деплоем.
- **Минимальный дифф**: чиним/рефакторим только нужное, не тащим попутные
  переименования, зависимости и форматирование. См. скилл `ponytail`.
- Не коммитить и не отдавать агентам: `result.json`, `*.jsonl` с перепиской,
  `sanya_memory.db`, `.env*`, `*.bak-*`, `artifacts/`, `graphify-out/`,
  `scratch/`, приватные логи. `result.json` и БД уже в `.gitignore`.
- Секреты и персональные данные — **только на основной модели/оркестраторе**,
  см. раздел «Модели и агенты».

## 1. Структура проекта

| Путь | Назначение |
| --- | --- |
| `bot.py` | Точка входа Telegram-бота (aiogram 3). |
| `sanya/prompts.py` | `SYSTEM_PROMPT`, `CORE_FACTS`, `TOPICS`, форматы `Mode.*`, сборка промпта. |
| `sanya/dossier.py` | Публичные факты и темы из досье Сани (2026-12-23), единый источник. |
| `sanya/lore.py` | Профили кентов, алиасы, лор конф, стикерпаки, топ-стикеры. |
| `sanya/vocabulary.py` | `BUILTIN_WORDS`/`BUILTIN_INDEX`, определение слов и фраз. |
| `sanya/services/chat*.py` | Пайплайн ответа: директивы, медиа/поиск, генерация, ретраи. |
| `sanya/services/queue.py` | Очередь запросов, персистентность `queued_requests`. |
| `sanya/services/chess_game.py` | Шахматы: парсер нотации, состояние, Stockfish. |
| `sanya/services/meme_lore.py` | Короткие детерминированные ответы про локальные мемы. |
| `sanya/repository*.py`, `schema.py` | SQLite-репозиторий, миграции схемы. |
| `tests/` | Pytest/unittest-тесты, `FakeLLM`, временные SQLite-базы. |
| `scripts/eval/` | Полный pipeline-eval на реальной Ollama. |
| `scripts/finetune/` | Экспорт, фильтрация, SFT/DPO, eval LFM3 (обучение заморожено). |
| `docs/` | Runbook, модели, аудиты, ревью. |
| `skills/sanya-ponyeb/` | Справочник по персонажу и сленгу (не рантайм-промпт). |

## 2. Проверки перед коммитом

```bash
cd /mnt/c/Users/atsun/OneDrive/Документы/ponyeb-char

# быстрые тесты по изменённому модулю
.venv/bin/python -m pytest tests/test_prompts.py tests/test_chess_game.py -q

# полный прогон и линтер (обязательно перед пушем)
.venv/bin/python -m pytest -q
.venv/bin/python -m ruff check sanya tests scripts install.py update_kents_db.py
```

- Тесты на network/Telegram/Ollama подменяются моками и фикстурами; eval-раннер
  сам поднимает временную SQLite и `FakeLLM`/`EvalLLM`.
- Если локальному `.venv` не хватает пакета: `uv pip install --python .venv/bin/python <pkg>`.
- Для чисто конфигурационных/промптовых правок тоже нужен хотя бы targeted
  тест и `ruff`; для правок промпта — желательно короткий eval (см. ниже).

## 3. Модели, провайдеры и делегирование

### Основная модель и fallback

- **Основная модель проекта:** DeepSeek Flash.
- **Приоритетный провайдер:** OpenCode Go.
- Если у OpenCode Go закончились лимиты/подписка — переходим на **DeepSeek API**
  (не понижаем качество до случайных слабых моделей).
- Оркестратор (главная сессия) работает на основной модели и отвечает за:
  план, нарезку задач, приёмку результата, тесты, `ruff`, коммит, деплой и пуш.

### Дополнительные исполнители

- Можно использовать модели **NIM-провайдера** и бесплатные/безлимитные
  OpenCode-модели для изолированных задач по коду.
- Эти модели **обучаются на передаваемых данных**. Им можно давать только
  фрагменты, где нет секретов и приватных данных:
  - ✅ код без кредов, чистые тесты, документация, публичные константы,
    изолированный рефакторинг, поиск по публичным файлам;
  - ❌ `.env*`, токены, ключи SSH/прокси, `sanya_memory.db`, `result.json`,
    экспорт чатов, приватные логи, серверные доступы, платёжные/личные данные,
    пути и хосты с креденшелами.
- Если задача требует секретов/прода/приватных данных — делает сам оркестратор
  на основной модели. Не копировать туда содержимое `.env`, `env`,
  `printenv`, ключей и дампов.
- Субагенту даём: цель, точный список файлов, запрет трогать секреты/прод,
  ожидаемый артефакт и команду проверки. Не отдаём весь репозиторий и всю
  историю без нужды.

### Роли

- **Оркестратор:** единственный, кто деплоит, пушит, меняет прод и финально
  проверяет дифф. Раздаёт независимые задачи, следит, чтобы два агента не
  писали в один файл, сводит результат, запускает тесты/ruff/eval.
- **Analyst / Explore:** read-only анализ архитектуры, логов, логики кода,
  рисков и регрессий. Ничего не правит и не деплоит.
- **Developer:** реализация ограниченной задачи + тесты в отдельном worktree
  или согласованных файлах. Не пушит, не деплоит, не трогает `.env`/прод.
- **Reviewer:** проверяет дифф на баги, безопасность, краевые случаи и
  соответствие контрактам. Не переписывает всё сам без запроса.
- **Eval / model-eval:** гоняет `scripts.eval`/`scripts.finetune`, собирает
  цифры и сравнения; не меняет промпт/модель без явной просьбы.
- **Docs:** обновляет `AGENTS.md`, `README.md`, `docs/*` по факту изменений.

Правила делегирования:
- Независимые задачи запускаем параллельно; зависимые — последовательно.
- Один файл — один писатель. Конфликты решает оркестратор после проверки.
- Отчёт субагента — это гипотеза: оркестратор сам смотрит `git diff`, тесты,
  логи и только потом коммитит/деплоит.
- Для параллельной правки используем worktree/ветки OpenCode, затем сводим
  изменения и прогоняем полный `pytest` + `ruff`.

## 4. Деплой бота на сервер

Сервер `kunetska@192.168.1.106` — **не git-репозиторий**, а копия кода в
`/home/kunetska/sanya-bot`. Ключ: `~/.ssh/sanya-server`.

```bash
# 1) бэкап изменяемого файла на сервере
ssh -i ~/.ssh/sanya-server kunetska@192.168.1.106 \
  'TS=$(date +%Y%m%dT%H%M%S); cp sanya-bot/sanya/prompts.py sanya-bot/sanya/prompts.py.bak-$TS'

# 2) scp в .new и атомарная замена
scp -i ~/.ssh/sanya-server sanya/prompts.py \
  kunetska@192.168.1.106:/home/kunetska/sanya-bot/sanya/prompts.py.new
ssh -i ~/.ssh/sanya-server kunetska@192.168.1.106 \
  'mv sanya-bot/sanya/prompts.py.new sanya-bot/sanya/prompts.py'

# 3) компиляция, рестарт, проверка
ssh -i ~/.ssh/sanya-server kunetska@192.168.1.106 \
  'sanya-bot/venv/bin/python -m py_compile sanya-bot/sanya/prompts.py && systemctl --user restart sanya-bot'
ssh -i ~/.ssh/sanya-server kunetska@192.168.1.106 'systemctl --user is-active sanya-bot'
ssh -i ~/.ssh/sanya-server kunetska@192.168.1.106 \
  'journalctl --user -u sanya-bot --since "-3min" --no-pager -o short-iso | tail -30'
```

- Деплоит **только оркестратор** после тестов и коммита.
- Меняем только изменённые файлы; `requirements.txt`/`schema.py`/новые модули —
  отдельно проверить, что они попали в `/home/kunetska/sanya-bot`.
- После рестарта обязательно `is-active` и хвост лога без `Traceback`/ошибок.
- Прод-модель/`.env` на сервере не трогаем без явного указания пользователя.

## 5. Git и пуш

В WSL у git нет креденшелов: `git push` падает с
`could not read Username for 'https://github.com'`.

- `git status/diff/add/commit/log` — можно из WSL/агента.
- **`git push origin main` — только из Windows-гита:**

```powershell
cd 'C:\Users\atsun\OneDrive\Документы\ponyeb-char'
git push origin main
```

Прокси настроен глобально в окружении; креды из него в ответы не выводить.
Не коммитить секреты, `.env`, `result.json`, `*.db`, логи и артефакты.

## 6. Ollama, модели и eval

- Прод-модель: `sanya-llmfan46-heretic:q4`, `ENABLE_THINKING=false`.
- `heretic` в Ollama не поддерживает thinking (HTTP 400); политика
  `always/auto` к нему неприменима.
- Модель на сервере: `ollama` на `127.0.0.1:11434`; для eval поднимаем туннель:

```bash
ssh -i ~/.ssh/sanya-server -N -L 11435:127.0.0.1:11434 kunetska@192.168.1.106 &
.venv/bin/python -m scripts.eval.cli validate --cases dialogue_v1
.venv/bin/python -m scripts.eval.cli run --cases dialogue_v1 \
  --model sanya-llmfan46-heretic:q4 --base-url http://127.0.0.1:11435 \
  --seeds 42,1337 --thinking-policy never \
  --out artifacts/eval/dialogue.json
.venv/bin/python -m scripts.eval.cli run --cases v14 \
  --model sanya-llmfan46-heretic:q4 --base-url http://127.0.0.1:11435 \
  --seeds 42,1337 --thinking-policy never --out artifacts/eval/v14.json
```

- Основная метрика — полный pipeline (`scripts.eval`), а не прямой
  `eval_lfm3`. Учитывай стохастику: сравнивай парные прогоны и смотри
  `quality`, `stable_quality`, `first_pass_quality`.
- `scripts.finetune`/SFT/DPO/дистилляция **заморожены** до отдельной просьбы.
- Скрипты пересоздания моделей и шаблоны Ollama — в `~` на сервере
  (`recreate-ollama.py`, `recreate-qwen.py`, `recreate-giga.py`).
  Для Gemma/Qwen обязателен явный `TEMPLATE`, иначе модель отвечает мусором.

## 7. Скиллы в разработке

Перед задачей, подходящей под описание скилла, сначала загрузи его через
инструмент `skill` и следуй инструкциям. Не загружай все скиллы подряд.

| Скилл | Когда использовать |
| --- | --- |
| `ponytail` | Дефолтный режим для багфиксов/рефакторинга: минимальное изменение, которое полностью решает задачу. |
| `linux-dev` | Bash/POSIX-скрипты, systemd-юниты, ssh/scp, диагностика Linux, сборка/зависимости. |
| `linux-ops-deep` | Пошаговые серверные runbook'и: деплой, hardening, инциденты, бэкапы, мониторинг. |
| `graphify` | Вопросы об архитектуре/связях кода, когда есть `graphify-out/` — сначала graph-запрос, потом чтение файлов. |
| `domain-modeling` | Термины проекта, `GLOSSARY.md`, ADR, границы домена (промпты, лор, режимы). |
| `avoid-ai-writing` | Чистка документации, README и текстов промптов от «нейрослопа» и канцелярита. |
| `opencode` | Настройка агентов, провайдеров, моделей, скиллов и работы OpenCode. |
| `mars` | Аудит production-readiness перед релизом/крупным рефакторингом. |
| `grilling` | Стресс-тест плана или решения, когда пользователь просит «прогрилить». |
| `report` | Оформление бага OpenCode через `gh` (диагностика + issue). |

Дополнительно в репозитории:
- `.opencode/agents/model-eval.md` — сабагент для прогонов моделей; не меняет
  бота/прод/`.env`.
- `skills/sanya-ponyeb/SKILL.md` — справочник по персонажу и лексике для
  текстов/примеров, **не** источник истины по фактам (часть устарела, есть
  лишняя токсичность). Факты брать из `sanya/dossier.py`, `sanya/lore.py`,
  `sanya/prompts.py`.

## 8. Текущее состояние (2026-12-23)

- Прод: `sanya-llmfan46-heretic:q4` + `CORE_FACTS`; `ENABLE_THINKING=false`,
  `STYLE_PROFILE` по умолчанию выключен (`STYLE_PROFILE=0`).
- Досье Сани вынесено в `sanya/dossier.py` (публичные факты, темы, мемы;
  оскорбительные разделы и NSFW не включены).
- Шахматы: `python-chess 2.0.0` в venv и `Stockfish 19` в
  `/home/kunetska/sanya-bot/bin/stockfish`; состояние в таблице `chess_games`,
  один матч на чат.
- Лучший файнтюн `llmfan-sanya-v2:q4` (v14 ~27%) хуже heretic — на бота не
  ставим. На сервере держим heretic, v2 и `moondream`.
- Тесты: полный `pytest` и `ruff` должны быть зелёными до коммита.
