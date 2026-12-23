# Дебаты: `scripts/eval/runner.py`

## Раунд 1

### Агент 1 — Архитектор / контракты

# scripts/eval/runner.py — раунд 1, агент 1 (Архитектор / контракты)

Крупный модуль (~1320 строк): изолированный прогон реального пайплайна `process_chat_message`
на временной SQLite и `EvalLLM` (Ollama по HTTP). Держит фикстуры, патчи side-каналов,
командный диспетч и агрегацию. Архитектурно это «второй рантайм» бота.

Теории/находки:

1. **Дублирование бюджетной логики production-клиента** (`EvalLLM._budget`, `_options`,
   `generate`, строки 362–476). EvalLLM вручную повторяет выбор `num_predict/temperature`
   из `sanya.llm.Ollama.generate` и `fit_prompt`. Любое изменение в проде (бюджеты,
   `CHAT_THINK_BUDGET`, политика thinking) требует ручной синхронизации; тесты
   фиксируют числа (2400/420/4500). Риск тихого расхождения метрик. Уверенность
   высокая. Проверка: сравнить с `sanya/llm.py` и `sanya/memory.py`.

2. **Дублирование агрегации с `eval_lfm3`** (`_metrics`, `_summary`, `_distribution`,
   строки 142–255, 1263–1297). Две независимые реализации summary/metrics с разным
   набором полей: runner отдаёт `metrics` (latency/queue/4-gram), eval_lfm3 — нет.
   Дрейф неизбежен. Уверенность высокая. Проверка: дифф `_summary` vs
   `eval_lfm3.summarize`.

3. **Глобальное состояние `random`** (`run_case`, строка 983: `random.seed(seed)`).
   Модуль мутирует глобальный RNG. Параллельные прогоны (asyncio tasks / процессы)
   будут интерферировать; детерминизм зависит от порядка. Уверенность средняя.
   Проверка: запуск двух `run_case` с разными seed в одном процессе.

4. **Хрупкая привязка к module-globals `sanya.services.chat`** (`_patched_pipeline`,
   строки 748–815). Патчи применяются к атрибутам модуля `sanya.services.chat`
   (`send_burst_messages`, `lookup_snippets`, `may_search` и т.д.). Если пайплайн
   импортирует функции по значению (`from ... import`) или переименует их, патчи
   молча не сработают. Уверенность средняя. Проверка: чтение импортов в
   `sanya/services/chat.py`.

5. **Связь с `dataset` через ленивый импорт** (`_evaluate_case`, строки 940–954).
   Runner зависит от `scripts.eval.dataset.evaluate_case`, но не фиксирует версию
   контракта. Любое изменение сигнатуры ломает прогон (статус `error`). Уверенность
   средняя. Проверка: `tests/test_eval_runner.py::test_missing_dataset_surfaces_clear_error`.

6. **Command e2e путь и жизненный цикл worker** (строки 1065–1103). `_TrackingRequestQueue`
   + `asyncio.create_task(queue.work(process))`; при исключении в `_run_command`
   worker отменяется в `finally`. Есть риск, что `done`-событие не выставится при
   ранней ошибке, но таймаут отлавливает. Сложность высокая при расширении
   команд. Уверенность средняя. Проверка: `CommandEndToEndTests`.

Итог: модуль функционален и хорошо покрыт тестами, но дублирование production-логики
(бюджеты) и агрегации — основной архитектурный риск. Рекомендуется вынести общие
формулы в `scripts/eval/common.py` и импортировать бюджеты из `sanya.llm`.

### Агент 2 — Скептик / баг-хантер

# scripts/eval/runner.py — раунд 1, агент 2 (Скептик / баг-хантер)

## Находки

1. **Исключение из `process_chat_message` в `command_e2e` теряется, кейс может стать «успехом/пустым» (высокая).** В e2e-ветке (runner.py 1072-1103) обёртка `process()` делает `try: await process_chat_message(...) finally: done.set()` — исключение не подавляется, но и не сохраняется. `done.wait()` просыпается, затем worker отменяется/собирается, исключение задачи теряется. Если pipeline упал после частичного отправления/ничего не отправил, `run_case` оценит захваченный текст как обычный результат. Проверка: тест с `process_chat_message`, бросающим `RuntimeError` после `send_burst_messages`, в `command_e2e` — сейчас не будет `status=error`.

2. **`run_case` не ловит `asyncio.CancelledError`/BaseException (средняя).** Docstring обещает «Never raises; failures become `status: error`» (runner.py 979-983), но ловятся только `TimeoutError/httpx.TimeoutException/Exception` (1120-1125). `CancelledError` в Python 3.11 — `BaseException`, поэтому отмена прервёт run_case и может оставить частично записанный/несобранный отчёт в `run_cases`. Проверка: отменить task вокруг `run_case`; решить осознанно — либо пропускать cancel, но поправить контракт.

3. **Мутация injected LLM и неявный контракт describe_image (средняя).** При `photo=True` runner всегда присваивает `llm.describe_image = AsyncMock(...)` (1043-1046), даже если LLM передан снаружи. Это побочный эффект на чужом объекте. Одновременно для `owns_llm=True` describe_image не задаётся вообще, если `photo=False` — нормально, но контракт размазан. Для command non-e2e LLM не нужен, но объект всё равно может быть создан в обычном пути? (для command non-e2e llm создаётся только если owns_llm и ветка дошла до создания — да, создаётся до ветвления). Проверка: передать свой llm в photo-case и убедиться, что атрибут перезаписан.

4. **`_evaluate_case` ловит только `ImportError`, но импорт dataset может упасть иначе (низкая).** Строки 947-954: при `SyntaxError`/`AttributeError` внутри `scripts.eval.dataset` ошибка не оборачивается в понятный RuntimeError. Она всё равно будет поймана внешним `except Exception` в `run_case` (1149-1155), но сообщение будет менее ясным и нарушит ожидаемый контракт helper-а. Проверка: подменить модуль на объект, чьё обращение бросает `AttributeError`.

5. **Дедуп/предсказуемость git SHA зависит от cwd (низкая).** `_git_sha()` пробует `REPO_ROOT`, затем `Path.cwd()` REVISION (runner.py 1222-1226). В нестандартном запуске можно подхватить чужой `REVISION` из cwd и записать неверный `git_sha` в manifest. Это ухудшает воспроизводимость аудита. Проверка: тест есть на cwd fallback (test_eval_runner.py 919-930) — поведение осознанное, но риск стоит зафиксировать.

6. **Пробелы покрытия тестами (средняя).** Есть хорошие тесты на budget/timeout/retry/command e2e/metrics. Не покрыто: падение `process_chat_message` в e2e (п.1), отмена `run_case`, случай `len(cases)==0`/`seeds==()` (run_cases даст пустой отчёт; возможно ок), поведение при дублирующих case id в одном прогоне (сводится к stats.py), отсутствие `describe_image` на реальном EvalLLM при фото-пути без фото (не страшно).

## Итог
Самый опасный баг — **потерянное исключение worker-а в command_e2e** (п.1): он может превратить реальный краш пайплайна в валидный/пустой результат. Остальное — в основном контрактные шероховатости и скрытые побочные эффекты. В целом runner неплохо изолирует побочки (temp DB, patched network/Telegram), но e2e-ветка требует жёстче обращаться с ошибками задачи.

### Агент 3 — Тестировщик / регрессия

# scripts/eval/runner.py — раунд 1, агент 3 (Тестировщик / регрессия)

Тесты: `tests/test_eval_runner.py` (1327 строк) плюс косвенно
`tests/test_eval_stats.py` (markdown из реального summary). Покрытие хорошее,
но есть системные пробелы.

1. **Тест-файл наполовину мёртв при прямом запуске.** В
   `tests/test_eval_runner.py` блок `if __name__ == "__main__":
   unittest.main()` стоит на строках 955–956, а классы
   `CommandDispatchTests`, `CommandResultTextTests`, `CommandEndToEndTests` и
   `MetricsTests` определены после него (959–1327). `python
   tests/test_eval_runner.py` тихо прогонит только первые ~40 тестов, pytest
   соберёт все. Это классический источник ложного «зелёного». Уверенность:
   высокая. Проверка: сравнить число тестов при обоих запусках; блоку место в
   конце файла.

2. **EvalLLM дублирует бюджеты и опции `sanya.llm.Ollama.generate` без
   контрактного теста.** `_budget` (361–378) и `_options` (380–392) повторяют
   константы и формулы из `sanya/llm.py:162–176,195–202`. Уже есть
   расхождения: нет `keep_alive`, а `temperature`/`top_p` берутся из
   `RunConfig`. Тест
   `test_generate_parses_visible_text_and_records_options` фиксирует числа
   вручную (2400/0.70), поэтому при изменении рантайма eval продолжит мерить
   старое поведение и останется зелёным. Уверенность: высокая. Проверка: тест,
   импортирующий константы/логику из `sanya.llm`, либо сверка значений в
   одном месте.

3. **Утилиты продублированы между runner.py и eval_lfm3.py, и уже
   разошлись.** `_sha256_file` (1176–1182 vs eval_lfm3:99–105),
   `_plausible_sha` (1185–1190 vs 112–116), `_git_sha` (1200–1226 vs
   119–137), `_percentile` (93–103 vs stats.py:61–72), `_summary`
   (1263–1297 vs eval_lfm3:271–304). У `runner._git_sha` есть fallback на
   `REVISION`, у eval_lfm3 — нет; `STATUSES` у runner включает
   `overbudget` (62), у eval_lfm3 нет. Тесты тоже продублированы
   (`GitShaTests` в двух файлах). Уверенность: высокая. Проверка: сравнить
   функции; вынести общий хелпер.

4. **`_TrackingRequestQueue.accepted` считает только `ACCEPTED`, а ошибка
   говорит «did not enqueue».** `accepted += 1` только при
   `EnqueueResult.ACCEPTED` (741–745), а `run_case` при `not queue.accepted`
   бросает `TimeoutError("command did not enqueue")` (1086–1090). Если
   `enqueue` вернул `FULL`/`COOLDOWN`/`PERSIST_FAILED` (queue.py:326–385;
   очередь ограничена `MAX_QUEUE_SIZE`, queue.py:286), диагностика врёт: команда
   в очередь ходила. В e2e-кейсе воркер обычно разгружает очередь, поэтому
   вероятность низкая. Уверенность: средняя (факт по коду, влияние низкое).
   Проверка: тест с подменённым `enqueue`, возвращающим `FULL`.

5. **`EvalLLM._post` не классифицирует кривой ответ Ollama.** После
   `response.json()` идёт `data["message"]` (415) и `message.get(...)`: при
   ответе 200 без `message` будет `KeyError`, а при не-строковом `content` он
   молча превратится в `""` через `or ""` (416). `KeyError` упадёт как
   generic-ошибка кейса (`status: error`), но без понятного текста; в
   `sanya/llm.py` такие ошибки ловятся и логируются. Нет теста на
   `{"message": {}}`/`{"foo": 1}` в EvalLLM (в eval_lfm3 на это тесты есть).
   Уверенность: высокая. Проверка: httpx.MockTransport с такими телами.

6. **Дрейф списка fallback-реплик.** `_FALLBACK_REPLY_TEXTS` (68–77) и
   `_FALLBACK_PREFIXES` (78–82) вручную копируют тексты из
   `sanya/services/render.py` и пайплайна чата. Комментарий «Mirrors the
   pipeline's fallback list» не подкреплён тестом: после правки текста в
   `sanya/` метрика `fallback_rate` тихо занизится, а тесты останутся
   зелёными. Уверенность: средняя. Проверка: тест, который импортирует
   `CHAT_FALLBACK`/`CHAT_FAILURE_REPLIES` и сверяет множество, либо грепу по
   литералам.

Дополнительно: `_summary` (1269–1270) индексирует `result["quality"]`
напрямую — кастомный/старый результат без `quality` уронит агрегацию
`KeyError`, в отличие от `_metrics`, который использует `.get`. Уверенность:
высокая, влияние низкое (run_case всегда кладёт quality).

## Раунд 2

### Агент 1 — Архитектор / контракты

# scripts/eval/runner.py — раунд 2, агент 1 (Архитектор / контракты)

Агент 1 (раунд 1) указал на дублирование бюджетов/агрегации, глобальный random,
хрупкие патчи и связь с dataset. Агент 2 добавил потерянное исключение в
command_e2e, CancelledError, мутацию injected LLM. Агент 3 — дрейф утилит и
тестовый дефект с `__main__`.

## Согласия / споры

- **Потерянное исключение worker-а (высокий риск).** agent2 п.1 подтверждается
  кодом: `process()` ловит `finally: done.set()`, но не сохраняет исключение;
  `done.wait()` просыпается, worker отменяется, исключение задачи теряется.
  Это нарушает контракт «Never raises → status error» для e2e-команд. Нужно
  сохранить `exc_info` и пробросить в `run_case`, либо обернуть worker в
  try/except с установкой `error`.
- **CancelledError (средний риск).** agent2 п.2 корректен: `except Exception`
  не ловит `BaseException`. Но это может быть осознанным (отмена должна
  прерывать). Рекомендация: либо ловить `BaseException` и возвращать status,
  либо явно документировать, что отмена прерывает прогон. Текущий docstring
  обещает «Never raises», поэтому противоречие реально.
- **Дублирование бюджетов (высокий архитектурный риск).** agent1 п.1 и agent3
  п.2 сходятся: EvalLLM вручную повторяет `sanya.llm.Ollama.generate`.
  Тесты фиксируют числа, поэтому дрейф не ловится. Лучшее решение — импортировать
  бюджетную функцию/константы из `sanya.llm`, а не дублировать.
- **Глобальный random (средний риск).** agent1 п.3: `random.seed(seed)` мутирует
  глобальный RNG. Параллельные прогоны интерферируют. Можно заменить на локальный
  `random.Random(seed)`, если пайплайн не использует глобальный random напрямую
  (нужно проверить).
- **Мутация injected LLM (средний риск).** agent2 п.3: при photo=True runner
  перезаписывает `llm.describe_image` даже на внешнем объекте. Это побочный
  эффект; лучше применять только если атрибута нет, либо не мутировать injected.
- **Дрейф утилит с eval_lfm3 (средний риск).** agent3 п.3: `_git_sha`,
  `_sha256_file`, `_percentile`, `_summary` продублированы и уже разошлись
  (REVISION fallback, overbudget в STATUSES). Вынести в `scripts/eval/common.py`.
- **Хрупкие module-level патчи (средний риск).** agent1 п.4: если пайплайн
  изменит импорты, патчи молча не сработают. Проверить импорты в
  `sanya/services/chat.py`.
- **`_evaluate_case` ImportError-only (низкий риск).** agent2 п.4: catch только
  ImportError, но внешний except Exception всё равно ловит. Косметика.

## Приоритизированные риски

1. Высокий: потерянное исключение в command_e2e.
2. Высокий: дублирование бюджетов production-клиента.
3. Средний: дрейф утилит с eval_lfm3.
4. Средний: глобальный random + мутация injected LLM.
5. Средний: CancelledError vs «Never raises».
6. Низкий: хрупкие патчи, ImportError-only.

## Итоговая оценка модуля

Модуль функционален и хорошо покрыт тестами, но e2e-ветка и дублирование
production-логики — реальные архитектурные долги. Оценка: **хорошее рабочее
состояние, требует жёсткой обработки ошибок в worker и синхронизации с sanya.llm**.

### Агент 2 — Скептик / баг-хантер

# scripts/eval/runner.py — раунд 2, агент 2 (Скептик / баг-хантер)

## По раунду 1

- Агент 1, п.1 (дублирование budget/options с `sanya.llm`): подтверждаю. Это главный drift-risk: eval будет мерить не то, что делает прод.
- Агент 1, п.2 (дублирование summary/metrics с eval_lfm3): подтверждаю, maintenance risk.
- Агент 1, п.3 (`random.seed()` глобально): подтверждаю. Потенциальная гонка/утечка состояния при параллельных задачах; сейчас run_cases последовательный.
- Агент 1, п.4 (патчи module-globals chat): стандартно для тестового harness, но хрупко к рефакторингу импортов.
- Агент 1, п.5 (lazy import dataset): нормальный компромисс; ошибка всё равно превращается в status=error.
- Агент 1, п.6 (command e2e «может висеть если done не выставится»): **не подтверждаю как сформулировано**. `done.set()` стоит в `finally` обёртки process (1076-1078), поэтому зависание по этому пути маловероятно. Реальная проблема другая — см. мой риск №1.
- Агент 3, п.1 (`if __name__ == "__main__"` в середине файла): подтверждаю по коду (955-957, далее ещё тесты до ~1327). Pytest их соберёт, но `python tests/test_eval_runner.py` тихо пропустит хвост. Это реальная дыра в локальном/быстром запуске.
- Агент 3, п.2 (EvalLLM дублирует sanya.llm без keep_alive и с config override): подтверждаю, усиливает агент 1 п.1.
- Агент 3, п.3 (дублирование git_sha/percentile/summary): подтверждаю, плюс расхождение с eval_lfm3 (`overbudget`, REVISION fallback).
- Агент 3, п.4 (`accepted` только ACCEPTED -> timeout «did not enqueue»): подтверждаю. Семантика вводит в заблуждение при FULL/COOLDOWN/PERSIST_FAILED.
- Агент 3, п.5 (EvalLLM._post KeyError на malformed JSON): подтверждаю; будет поймано как error, но сообщение хуже, чем могло бы быть.
- Агент 3, п.6 (дублирование fallback-списков): подтверждаю drift-risk.

## Приоритизированные риски

1. **Высокий — command_e2e теряет исключение pipeline task.** Обёртка process ставит `done` в `finally`, но не сохраняет exception (1072-1078). Ждущий код просыпается, worker отменяется, исключение теряется; run_case может вернуть ok/empty по частичному capture. Нужен `future/result` или явный `error_holder`.
2. **Средний — дрейф eval-бюджетов относительно прода.** `_budget/_options/generate` вручную копируют `sanya.llm`/memory. Любое изменение прод-логики silently сделает eval нерепрезентативным.
3. **Средний — структура теста скрывает хвост файла.** `unittest.main()` в середине `tests/test_eval_runner.py` ломает прямой запуск файла.
4. **Средний — ложный timeout при не-ACCEPTED enqueue.** Реальный статус очереди (FULL/COOLDOWN/PERSIST_FAILED) маскируется под «did not enqueue».
5. **Низкий — глобальный `random.seed`, мутация injected LLM, грубая обработка malformed Ollama JSON.**

## Что проверить/исправить первым

- Написать failing test на exception внутри command_e2e process и починить сохранение ошибки.
- Убрать/переместить `unittest.main()` в конец `tests/test_eval_runner.py`; проверить `pytest -q tests/test_eval_runner.py`.
- Для queue e2e различать «не enqueued по причине X» и «enqueued, но не обработан».
- Долгосрочно: вынести общий budget/manifest/summary helper или импортировать из одного места.

## Итоговая оценка

Состояние модуля **среднее**. Изоляция хорошая (temp DB, патчи сети/Telegram, фикстуры), но e2e-ветка имеет реальный баг потери ошибки, а представительность eval подвержена тихому дрейфу от production-логики.

### Агент 3 — Тестировщик / регрессия

﻿# scripts/eval/runner.py — Раунд 2, Агент 3 (Тестировщик / регрессия)

## Что подтвердилось / отклонилось / непроверено
- Подтвердилось: в `command_e2e` (1065-1103) исключение внутри `process_chat_message` теряется. `process()` делает `try/await process_chat_message(...) finally: done.set()` без сохранения ошибки; воркер завершается, `done.wait()` возвращается, `run_case` продолжает и может вернуть `ok/empty` вместо `error`. Это реальный риск ложнозелёного e2e.
- Подтвердилось: `run_case` ловит `(TimeoutError, httpx.TimeoutException)` и `Exception` (1120-1125), но не `CancelledError`/`BaseException`. В Python 3.11 `CancelledError` не попадёт в `Exception`, значит кейс/прогон может оборваться нештатно вопреки контракту "never raises".
- Подтвердилось: `_TrackingRequestQueue.accepted` растёт только на `EnqueueResult.ACCEPTED` (741-745), а `run_case` трактует `not queue.accepted` как "command did not enqueue" (1086-1090). Для `FULL/COOLDOWN/PERSIST_FAILED` это будет неточный диагноз, но не silent pass.
- Подтвердилось: при `photo=True` runner всегда патчит `llm.describe_image = AsyncMock(...)` (1043-1046), даже для injected LLM. Это side effect на переданном объекте; тестов на "не мутирует чужой llm" нет.
- Подтвердилось: `_evaluate_case` импортирует `scripts.eval.dataset` лениво (947-954) и оборачивает только `ImportError/SyntaxError` в понятный `RuntimeError`; прочие исключения от dataset всплывают, но затем `run_case` ловит их как `Exception` и переводит кейс в `status=error` (1147-1155). Поведение приемлемое, но сообщение менее диагностичное.
- Частично подтвердилось: `EvalLLM` бюджет/опции расходятся с `sanya.llm.Ollama.generate` (нет `keep_alive`, фиксированные budget-эвристики). Это может давать дрейф метрик относительно прода, но не является доказанным багом без парного прогона.
- Тестовая гигиена: `tests/test_eval_runner.py` содержит ранний `if __name__ == "__main__": unittest.main()` (около 955-956), после которого объявлены ещё классы тестов. При запуске файла напрямую хвост не выполнится; `pytest -q` их соберёт, но это ловушка для локального запуска.

## Приоритетные проверки перед правкой
1. Воспроизвести command_e2e, где `process_chat_message` бросает исключение после enqueue: сейчас ожидаем ложный `ok/empty`.
2. Воспроизвести `CancelledError` внутри `run_case` (mock process_chat_message) и зафиксировать желаемый контракт: считать error или пропускать cancel.
3. Проверить сценарии очереди `FULL/COOLDOWN/PERSIST_FAILED` для command_e2e — текст ошибки должен различать "не enqueue" и "enqueue отклонён".
4. Прогнать `pytest tests/test_eval_runner.py -q` и отдельно `python tests/test_eval_runner.py` для оценки масштаба скрытых тестов.

## План тестов (smoke / edge / negative)
- Smoke: существующие `CommandEndToEndTests` + happy-path `run_case` chat/photo/command; убедиться, что статус/текст/llm_calls стабильны.
- Edge: command_e2e, где worker падает после `done.set()` — добавить тест на `status == "error"` и сохранённый `error`.
- Edge: command handler без enqueue (пустые args/ошибка валидации) — уже покрыто косвенно, закрепить явным тестом на сообщение об ошибке.
- Negative: `process_chat_message` поднимает `asyncio.CancelledError` — тест на то, что `run_case` возвращает контролируемый dict (или документированно пробрасывает; но лучше контролируемо).
- Negative: `queue.enqueue` возвращает `EnqueueResult.FULL` при `command_e2e` — ожидать ошибку с явным reason, не "did not enqueue" как общий случай.
- Regression: injected LLM в photo-case не должен приобретать неожиданные атрибуты/моки без явной opt-in (зафиксировать текущий контракт тестом перед изменением).
- Regression: `_evaluate_case` при `evaluate_case` raising `ValueError` даёт `status="error"` и `quality_stub` (уже близко покрыто) — добавить кейс с `overbudget`/`empty` переходом.
