# Деплой на production

`scripts/deploy.sh` обновляет бота на сервере одним запуском: проверяет git, гоняет тесты и Ruff, делает бэкап, заливает `HEAD` через `git archive`, проверяет, что серверный venv импортирует нужные модули, перезапускает `sanya-bot.service` и проверяет журнал. При сбое на любом шаге после распаковки (включая проверку зависимостей и рестарт) скрипт сам возвращает бэкап текущего запуска. После распаковки архива деплой пишет `REVISION` с полным SHA задеплоенного коммита в `$DEPLOY_PATH`, чтобы eval-манифесты на сервере (где нет git-репозитория) знали точную ревизию.

## Запуск

```bash
scripts/deploy.sh                  # обычный деплой текущей ветки
scripts/deploy.sh --skip-tests     # без pytest и ruff
scripts/deploy.sh --install-deps   # доставить зависимости из requirements.txt перед проверкой
scripts/deploy.sh --dry-run        # показать план, ничего не меняя
scripts/deploy.sh --rollback       # вернуть самый свежий бэкап и перезапустить службу
```

Деплой разрешён только из чистого рабочего дерева на ветке. Если правки нужно выкатить без коммита, задай `ALLOW_DIRTY=1`; detached HEAD не допускается.

`--dry-run` печатает все локальные и удалённые команды, не подключается к серверу и ничего не изменяет. Его можно совмещать с `--skip-tests`, `--install-deps` и `--rollback`.

`--install-deps` включает установку зависимостей на сервере перед их проверкой. Обычный деплой флаг не подразумевает: pip запускается только по явному запросу.

## Переменные окружения

| Переменная | По умолчанию | Назначение |
| --- | --- | --- |
| `DEPLOY_HOST` | `kunetska@192.168.1.106` | SSH-адрес сервера. |
| `DEPLOY_SSH` | `ssh` | SSH-клиент. Из WSL можно указать `/mnt/c/Windows/System32/OpenSSH/ssh.exe`, если у Linux-клиента нет ключей. |
| `DEPLOY_PATH` | `/home/kunetska/sanya-bot` | Каталог установки на сервере. |
| `DEPLOY_SERVICE` | `sanya-bot.service` | Пользовательская служба systemd. |
| `DEPLOY_KEEP_BACKUPS` | `5` | Сколько последних бэкапов хранить. |
| `PYTHON` | `.venv/bin/python`, иначе `python3` | Интерпретатор для pytest и Ruff. |
| `ALLOW_DIRTY` | не задана | `1` разрешает деплой из грязного дерева. |

Пример:

```bash
DEPLOY_KEEP_BACKUPS=10 PYTHON=.venv/bin/python scripts/deploy.sh
```

## Бэкапы и откат

Архивы `sanya-bot-backup-YYYYmmdd-HHMMSS.tgz` лежат рядом с каталогом установки, то есть по умолчанию в `/home/kunetska/`. В архив не попадают `venv/`, `.env`, `*.db*`, `data/` и `__pycache__`, поэтому база и секреты при откате не перетираются. После деплоя остаются только `DEPLOY_KEEP_BACKUPS` самых свежих архивов.

`--rollback` распаковывает самый свежий архив поверх `DEPLOY_PATH` (рабочие данные и `.env` сохраняются) и перезапускает службу. Если откат нужен к конкретному архиву, проще распаковать его вручную:

```bash
ssh kunetska@192.168.1.106 'tar -xzf ~/sanya-bot-backup-20260101-120000.tgz -C ~/sanya-bot'
ssh kunetska@192.168.1.106 'systemctl --user restart sanya-bot.service'
```

## Проверка зависимостей

Сразу после распаковки архива и удаления устаревших файлов скрипт проверяет серверный venv:

```bash
cd /home/kunetska/sanya-bot && venv/bin/python -c "import httpx, aiogram, aiohttp_socks"
```

Если импорт падает (например, venv пересоздали или он остался от другого релиза), деплой не перезапускает службу: он восстанавливает бэкап текущего запуска, перезапускает бота на старом коде и завершается с ненулевым кодом. Так `ModuleNotFoundError` не превращается в серию падений в журнале.

С флагом `--install-deps` перед проверкой выполняется установка из `requirements.txt`:

```bash
cd /home/kunetska/sanya-bot && venv/bin/python -m pip install --disable-pip-version-check --quiet -r requirements.txt
```

Если pip падает, срабатывает тот же откат на бэкап. Флаг удобен после изменения `requirements.txt`; в обычных деплоях он не нужен.

## Проверки после рестарта

Скрипт ждёт до 15 секунд статус `active` в `systemctl --user is-active`, затем печатает последние 100 строк журнала за две минуты. Наличие `Traceback (most recent call last)` считается провалом: выполняется откат на бэкап этого запуска и повторный рестарт, код выхода — ненулевой.

Логи вручную:

```bash
ssh kunetska@192.168.1.106 'journalctl --user -u sanya-bot.service -n 100 --no-pager'
```

## Тесты

Скрипт покрыт `tests/test_deploy_script.py`. Тесты запускают только безопасные режимы — `--help`, `--dry-run`, `--dry-run --skip-tests`, `--dry-run --install-deps`, `--dry-run --rollback` и заведомо неверные опции — и никогда не делают настоящий деплой. В dry-run подставляется несуществующий `DEPLOY_SSH`, поэтому любой реальный вызов ssh уронил бы тест; отдельная проверка с ssh-заглушкой убеждается, что к серверу никто не подключался.

```bash
python -m pytest -q tests/test_deploy_script.py
```

CI дополнительно проверяет синтаксис (`bash -n scripts/deploy.sh`) перед pytest.

## Member roster worker (MTProto)

Обычный Bot API не умеет перечислять участников группы. Отдельный процесс
`sanya.member_worker` подключается к Telegram по MTProto (Telethon) и обновляет
таблицы `chat_members` / `chat_member_sync`, чтобы `/all` мог тегать полный
список без запроса `getChatMember` по каждому пользователю.

Перед первым запуском:

1. Получи `api_id` и `api_hash` на https://my.telegram.org (раздел API development tools).
2. Добавь в `~/sanya-bot/.env`:
   ```
   TELEGRAM_API_ID=...
   TELEGRAM_API_HASH=...
   ```
3. Бот должен быть администратором в группах, где нужен полный список.
4. Установи зависимости: `venv/bin/python -m pip install -r requirements.txt`.
5. Поставь unit-файл и запусти службу:
   ```bash
   cp deploy/sanya-member-worker.service ~/.config/systemd/user/
   systemctl --user daemon-reload
   systemctl --user enable --now sanya-member-worker.service
   ```

Проверка: `systemctl --user status sanya-member-worker` и
`journalctl --user -u sanya-member-worker -n 50 --no-pager`. Если `TELEGRAM_API_ID`
или `TELEGRAM_API_HASH` не заданы, воркер пишет причину в журнал и завершается
без перезапуска (`Restart=on-failure`). Без воркера `/all` продолжает работать
в старом режиме: зовёт только тех, кого удалось проверить через `getChatMember`.

