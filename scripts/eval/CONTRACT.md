# Eval MVP contract

Цель: воспроизводимый прогон полного пайплайна бота на локальной Ollama, разбор кейсов и сравнение двух прогонов.

## Владение файлами

- `scripts/eval/dataset.py`, `scripts/eval/cases_v14.jsonl`, `scripts/eval/cases_dialogue_v1.jsonl`, `tests/test_eval_dataset.py` — агент датасета.
- `scripts/eval/runner.py`, `tests/test_eval_runner.py` — агент раннера.
- `scripts/eval/stats.py`, `scripts/eval/report.py`, `tests/test_eval_stats.py` — агент метрик.
- `scripts/eval/cli.py`, `scripts/eval/README.md` — интегрирует main после возврата агентов.
- `scripts/__init__.py`, `scripts/eval/__init__.py` — уже созданы, не менять.

Никто не трогает файлы другого агента и рантайм `sanya/`. Раннер использует собственный `EvalLLM`, а не правит `sanya/llm.py`.

## Датасеты

`DEFAULT_CASES_PATH` остаётся `cases_v14.jsonl`. Дополнительный набор
`cases_dialogue_v1.jsonl` — 50 многотуровых диалогов (3–6 реплик
пользователя, ответы бота с ролью `assistant`, часть с `reply_to`):
`daily_*` 10, `joke_*` 8, `clarify_*` 8, `group_*` 8, `lore_*` 10, `tech_*` 6.
В `dataset.py` для него есть `DIALOGUE_CASES_PATH` и `DATASET_ALIASES`
(`v14`, `cases_v14`, `dialogue_v1`, `cases_dialogue_v1`), `resolve_cases_path`
подставляет алиас, если пути с таким именем нет. По умолчанию `run`/`validate`
по-прежнему используют v14; новый набор запускается явным `--cases`.

## Кейс

```python
@dataclass(frozen=True)
class Case:
    id: str
    mode: str                 # chat | detail | code | prompt
    chat_type: str            # private | supergroup
    # реплики до текущей: строка = user, {"role","content"} = user/assistant
    messages: tuple[str | dict[str, str], ...]
    reply_to: int | None = None      # 1-based индекс прошлой реплики (реплай)
    expect: tuple[str, ...] = ()     # regex, которые должны совпасть
    forbid: tuple[str, ...] = ()     # regex, которые не должны совпасть
    min_chars: int | None = None
    max_chars: int | None = None
    source: str = ""          # ссылка на ROADMAP/тест
    flaky: bool = False       # стохастический кейс: в отчёте есть, в гейт не входит
    allow_empty: bool = False # пустой ответ — допустимый исход (например, safe mode)
    setup: dict[str, Any] = field(default_factory=dict)
    command: str | None = None # слэш-команда вместо чат-пайплайна
    command_e2e: bool = False  # команда -> RequestQueue.work -> process_chat_message
```

JSONL `messages` — массив строк (реплики пользователя, обратная совместимость)
или объектов `{"role": "user" | "assistant", "content": "..."}`. Последний
элемент всегда `user` (текущее входящее сообщение); `assistant` обязан идти
после `user`. Строки и `role: "user"` раннер сохраняет как `role="user"`,
а `assistant` — как настоящий ответ бота (`scoped_answer=1`, привязка к
предыдущему вопросу), поэтому в истории модели они приходят с
`role="assistant"`.

`reply_to: int | null` — необязательный 1-based индекс более раннего элемента
`messages` (совпадает с `message_id` фикстуры). Раннер кладёт в
`message.reply_to_message` текст/автора этой реплики; для `assistant`
`from_user.id == BOT_ID`, поэтому пайплайн видит реплай боту (`is_reply_to_bot`,
ветка `get_dialogue_rows`, `Контекст реплая`). Без `reply_to` поле
`reply_to_message` равно `None`. Нецелый `reply_to`, ссылка на текущую/будущую
реплику или реплай без истории не проходят `validate_cases`.

`forbid` должен запрещать утверждение/утечку, а не слово в отрицании или
цитате из промпта: например, «Не офисный айтишник» — валидный ответ, поэтому
запрещается утверждение «я айтишник / работаю в офисе», а не токен
`айтишник`.

`setup` (все ключи опциональны): `author_notes: str`, `author_username: str`,
`author_first_name: str`, `chat_lore: str`, `force_gpu_query: str`,
`force_search_query: str`, `force_booru_query: str`, `force_image_query: str`,
`web_search: bool`, `search_snippets: str`, `search_urls: str` (URL через
запятую или перевод строки), `booru_art: bool`, `image_art: bool`,
`photo: bool`, `vision_text: str`, `ocr_text: str`,
`reply_mode: str` (`normal` | `rofl` | `safe`), `tone: int` (0..3),
`lore_level: int` (0..3), `safe_mode: bool` (легаси-алиас).

`command` — необязательное имя слэш-команды. Когда оно задано (и
`command_e2e` выключен), раннер не вызывает `process_chat_message`, а
диспетчеризует настоящий хендлер:

| `command` | хендлер | что проверяет |
|---|---|---|
| `search` | `sanya.handlers.media.cmd_search` | `force_search_query` |
| `pic` | `sanya.handlers.media.cmd_pic` | `force_image_query` или `force_booru_query` (если в аргументах есть `booru`/`r34`/…) |
| `booru` | `sanya.handlers.media.cmd_booru` | `force_booru_query` |
| `code` | `sanya.handlers.media.cmd_code` | `force_generation=(Mode.CODE, …)` |
| `prompt` | `sanya.handlers.media.cmd_prompt` | `force_generation=(Mode.PROMPT, …)` |
| `idea` | `sanya.handlers.media.cmd_prompt_idea` | текст подтверждения |
| `gpu` | `sanya.handlers.hardware.cmd_gpu_review` | `force_gpu_query` |
| `help` | `sanya.handlers.help_pages.cmd_help` | текст справки |

Последняя реплика `messages` передаётся хендлеру дословно, без префикса
упоминания бота. `Requests` подменяется `FakeRequestQueue`, который копит
kwargs `enqueue` и возвращает `EnqueueResult.ACCEPTED`, `db` — настоящая
временная SQLite. Если `queue.items` непуст, оцениваемый `text` — строка
`enqueue kind=<Request.kind>` плюс все непустые enqueue-kwargs (кроме
`prefetched_search`); иначе — последний текст `message.reply`/`message.answer`.
Неизвестный `command` даёт `status: error`. Валидация требует непустую строку,
если поле присутствует.

`command_e2e: bool` (по умолчанию `false`) включает настоящий сквозной путь:
хендлер получает реальный `RequestQueue` (подкласс только считает принятые
запросы), `queue.work(process)` в отдельной задаче вызывает обёртку
`process(message, **kwargs)` -> `process_chat_message(message, bot, db=db,
llm=llm, **kwargs)`, а `done`-событие взводится в `finally`. После
диспетчеризации раннер ждёт `done` не дольше `config.timeout`. Оцениваемый
`text` берётся так же, как в чат-пути: `send_burst_messages`, подпись к фото
или последний `reply`. Фикстуры поиска/медиа и `EvalLLM` действуют и здесь;
prefetch-колбэк в очередь не передаётся, поэтому `lookup_search_evidence`
остаётся патченным фикстурой. `command_e2e` требует заданного `command` и
строго булева типа; без `command` или с небулевым значением `validate_cases`
возвращает ошибку. Если хендлер только отвечает (например, `/booru` без
аргументов) и ничего не ставит в очередь, кейс завершается сразу со
`status: timeout` и `error: "TimeoutError: command did not enqueue"`, не
дожидаясь полного таймаута.

`safe_mode` применяется только при отсутствии `reply_mode`: `true` означает
`"safe"`, `false` — `"normal"`. Если заданы оба ключа и они расходятся,
`validate_cases` возвращает ошибку. `tone` и `lore_level` — целые числа 0..3;
`bool` целым числом не считается.

Фикстуры поиска и медиа детерминированы и офлайн. `web_search` включает
веб-поиск в пайплайне, `search_snippets`/`search_urls` задают готовую выдачу,
`booru_art`/`image_art` подменяют скачивание 1×1 PNG-фикстурой. Если ответ
пришёл фотографией, оцениваемый `text` кейса — это подпись к фото.

Vision и OCR детерминированы и офлайн. `photo: true` кладёт в сообщение
`photo=[SimpleNamespace(file_id="eval-photo")]`, а `bot.download` пишет в
`destination` ту же 1×1 PNG-фикстуру. Если задан `vision_text`, раннер
присваивает `llm.describe_image = AsyncMock(return_value=vision_text)`; если
задан `ocr_text`, `sanya.services.chat.recognize_image_text` патчится
`AsyncMock(return_value=ocr_text)`. Обе строки доходят до модели как заметки
`image_desc` / `ocr_text`; настоящие vision-модель, OCR и сеть не вызываются.
`photo` должен быть `bool`, `vision_text`/`ocr_text` — строками.

```python
def load_cases(path: Path) -> list[Case]
def validate_cases(cases: list[Case]) -> list[str]
def evaluate_case(case: Case, text: str) -> dict
```

`allow_empty` — строго булев флаг. Если он включён, а текст ответа пустой или
состоит из пробелов, `evaluate_case` сразу возвращает проходной результат
(`passed=True`) с маркером `empty_allowed=True`: `expect`, `forbid` и границы
длины в этом случае не применяются. При `allow_empty: false` пустой ответ
оценивается как обычно и обычно не проходит `expect`.

`evaluate_case` возвращает:
```python
{"passed": bool, "expect_failed": list[str], "forbid_hit": list[str], "length_ok": bool}
```

В ветке разрешённой пустоты добавляется ключ `"empty_allowed": True`.

JSONL: один объект на строку. `id` уникален, `messages` непустой, regex компилируются. `mode` — одно из четырёх значений. `allow_empty` должен быть `bool`, иначе `validate_cases` возвращает ошибку. `messages` и `reply_to` проверяются по правилам ролей/границ выше.

## Раннер

```python
@dataclass
class RunConfig:
    model: str = "sanya-huihui:latest"
    base_url: str = "http://127.0.0.1:11434"
    seeds: tuple[int, ...] = (42,)
    think: bool = False
    timeout: float = 180.0

class EvalLLM:
    async def generate(
        self,
        messages,
        is_detailed_request: bool = False,
        is_coding_request: bool = False,
        *,
        complete: bool = False,
        system_prompt: str = ...,
        short_answer: bool = False,
    ) -> str: ...
```

`EvalLLM` ходит в `{base_url}/api/chat`, повторяет выбор `num_predict`/`temperature` из `sanya/llm.py`, добавляет `seed`, `think`, `num_ctx`, `top_p`, `repeat_penalty`, `repeat_last_n`. Пишет в `self.calls` список словарей: `prompt_eval_count`, `eval_count`, `done_reason`, `latency_ms`, `seed`, `options`.

```python
async def run_case(case: Case, config: RunConfig, seed: int) -> dict
async def run_cases(cases: list[Case], config: RunConfig) -> dict
```

`run_case` использует настоящий `process_chat_message` с временной SQLite, фейковым `Bot` и `Message`, а `send_burst_messages` подменяет, чтобы поймать отправленный текст. История фикстуры сохраняется с ролями (`user`/`assistant`), а `reply_to` собирает `message.reply_to_message` (включая `from_user` бота для реплик ассистента). Для кейса с `command` и без `command_e2e` вместо пайплайна вызывается соответствующий хендлер с `FakeRequestQueue`; LLM не вызывается, `llm_calls` пуст, `retries = 0`, а `text` строится из очереди или реплики. Для `command_e2e` хендлер, настоящий `RequestQueue.work` и `process_chat_message` выполняются в одном контексте фикстур; `text` — реально отправленный ответ/подпись, `llm_calls` и `retries` считаются как в чат-пути. Статус `empty` сохраняется для пустого ответа и при `allow_empty: true`; в этом случае `quality.passed=True` и есть `quality.empty_allowed=True`. Возвращает:
```python
{
  "id": str,
  "seed": int,
  "status": "ok" | "empty" | "error" | "timeout" | "overbudget",
  "text": str,
  "latency_ms": int,
  "retries": int,          # число повторных вызовов LLM
  "quality": {...},        # evaluate_case
  "llm_calls": [...],
  "error": str | None,
  "fallback": bool,        # текст — известная fallback-реплика пайплайна
  "command": str | None,   # имя слэш-команды, если кейс командный
}
```

`run_cases` возвращает:
```python
{
  "manifest": {
    "created_at", "git_sha", "prompts_sha256", "model", "base_url",
    "seeds", "think", "dataset_path", "dataset_sha256", "python", "platform"
  },
  "cases": [...],
  "summary": {
    "total", "evaluated", "coverage", "passed", "quality",
    "statuses": {"ok": n, "empty": n, ...},
    "metrics": {...}
  },
  "metrics": {...}  # дубль summary.metrics для удобства
}
```

`quality = passed / evaluated` при `evaluated > 0`, иначе `0.0`. `coverage = evaluated / total`.

`metrics` (аддитивно, старые поля не меняются):

```python
{
  "first_pass_success": float,  # deprecated alias no_retry_rate
  "no_retry_rate": float,       # доля status=ok с len(llm_calls)<=1 (не качество)
  "first_pass_quality": float,  # доля status=ok с passed и len(llm_calls)<=1
  "llm_calls_per_request": {"mean": float|None, "median": float|None, "total": int},
  "repeat_4gram_rate": float|None,  # доля повторных 4-грамм по ответам assistant
  "latency_ms": {"p50": float|None, "p95": float|None, "count": int},  # только llm_calls!=[]
  "queue_wait_ms": {"p50": float|None, "p95": float|None, "count": int},  # по числовым queue_wait_ms, иначе count=0
  "empty_rate": float,
  "fallback_rate": float,
  "empty_or_fallback_rate": float,
}
```

`llm_calls_per_request` и `empty_rate`/`fallback_rate` считаются по
`evaluated` (все статусы кроме `error`/`timeout`). `repeat_4gram_rate`
собирает непустые тексты `ok`/`empty`/`overbudget`, кроме команд без
`llm_calls`; токены — `[0-9a-zA-Zа-яё]+` в нижнем регистре, повторные
вхождения сверх первого делятся на общее число 4-грамм (`None`, если 4-грамм
нет). `latency_ms` — по всем результатам с непустым `llm_calls`;
`queue_wait_ms` — по числовым `queue_wait_ms`, если поле есть в результатах;
штатный `run_case` пишет `queue_wait_ms: null` (прямой вызов пайплайна без
очереди), поэтому обычно `count: 0` и `p50/p95: null`. `fallback`
определяется по известным fallback-репликам
пайплайна (`CHAT_FALLBACK`, `CHAT_FAILURE_REPLIES`, пинованные/технические
префиксы), пустой ответ — по `status == "empty"` или пустому `text`.

## Метрики

```python
def mcnemar_exact(baseline: list[bool], candidate: list[bool]) -> dict
def paired_bootstrap_ci(
    baseline: list[float], candidate: list[float], *, n_boot: int = 10000, seed: int = 42
) -> dict
def compare_reports(baseline: dict, candidate: dict) -> dict
```

`compare_reports` сопоставляет `(id, seed)`, берёт только пары, где у обоих `status == "ok"`.
Возвращает:
```python
{
  "comparable": bool,
  "reason": str | None,
  "pairs": int,
  "wins": int,
  "losses": int,
  "ties": int,
  "mcnemar_p": float | None,
  "mean_delta": float | None,
  "ci_low": float | None,
  "ci_high": float | None,
}
```

Только stdlib (`random`, `math`, `collections`), без numpy/scipy.

## Отчёт

```python
def render_markdown(report: dict) -> str
def compare_markdown(comparison: dict) -> str
```

Первый — манифест, summary, секция «Метрики» (из `metrics`/`summary.metrics`),
статусы, таблица кейсов. Второй — paired-сравнение.

## Тесты

Без Ollama и сети: `httpx.MockTransport` для `EvalLLM` или фейковый `llm.generate` для `run_case`. Быстрые, детерминированные.
