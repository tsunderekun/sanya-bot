"""Baseline-прогон LFM3-1.7B против текущей модели на наборах ``cases*.jsonl``.

Скрипт не запускает бота и ничего не меняет в ``sanya/``: он ходит в Ollama по
HTTP ``/api/chat``, оценивает ответы теми же regex-правилами, что и
``scripts/eval``, и складывает JSON/Markdown-артефакты в один каталог.
Сравнение качества делается по парам ``(id, seed)`` через
``scripts.eval.stats.compare_reports``.

Пример:

    python -m scripts.finetune.eval_lfm3 \
        --models sanya-llmfan46-heretic:q4,lfm3:1.7b \
        --seeds 42,1337 \
        --base-url http://127.0.0.1:11435 \
        --skip-missing

Подробности — в ``scripts/finetune/EVAL.md``.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import platform
import re
import subprocess
import sys
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from time import monotonic
from typing import Any, Callable, Sequence

from scripts.eval.dataset import (
    Case,
    evaluate_case,
    load_cases,
    message_role,
    message_text,
    validate_cases,
)
from scripts.eval.report import render_markdown
from scripts.eval.stats import compare_reports

REPO_ROOT = Path(__file__).resolve().parents[2]
EVAL_DIR = REPO_ROOT / "scripts" / "eval"
DEFAULT_MODELS = (
    "sanya-llmfan46-heretic:q4",
    "lfm3:1.7b",
)
DEFAULT_CASE_NAMES = (
    "cases_v14.jsonl",
    "cases_p0.jsonl",
    "cases_p1.jsonl",
    "cases_p2.jsonl",
)
DEFAULT_OUT_DIR = Path("artifacts/eval/lfm3")
DEFAULT_BASE_URL = "http://127.0.0.1:11434"
DEFAULT_TIMEOUT = 120.0
DEFAULT_NUM_PREDICT = 512
MAX_FAILURES_PER_RUN = 30

STATUSES = ("ok", "empty", "error", "timeout")


class OllamaError(RuntimeError):
    """Ollama вернула ошибку или неожиданный ответ."""


class OllamaTimeout(OllamaError):
    """Запрос к Ollama не уложился в таймаут."""


@dataclass(frozen=True)
class ChatRequest:
    """Один запрос к ``/api/chat``; удобно подменять в тестах."""

    base_url: str
    model: str
    messages: tuple[dict[str, str], ...]
    seed: int
    timeout: float = DEFAULT_TIMEOUT
    options: dict[str, Any] = field(default_factory=dict)
    think: bool = False


ChatFn = Callable[[ChatRequest], str]
ResultCallback = Callable[[str, Path, dict], None]


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _sha256_file(path: Path | str | None) -> str:
    if not path:
        return ""
    try:
        return hashlib.sha256(Path(path).read_bytes()).hexdigest()
    except OSError:
        return ""


def _sha256_text(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _plausible_sha(value: str) -> str:
    sha = value.strip()
    if 7 <= len(sha) <= 40 and all(char in "0123456789abcdefABCDEF" for char in sha):
        return sha
    return ""


def _git_sha() -> str:
    """``GIT_SHA``, затем ``git rev-parse HEAD``; иначе пустая строка."""
    sha = _plausible_sha(os.environ.get("GIT_SHA", ""))
    if sha:
        return sha
    try:
        result = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=str(REPO_ROOT),
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        result = None
    if result is not None and result.returncode == 0:
        sha = _plausible_sha(result.stdout)
        if sha:
            return sha
    for directory in (REPO_ROOT, Path.cwd()):
        for name in ("REVISION", ".revision"):
            try:
                sha = _plausible_sha((directory / name).read_text(encoding="utf-8"))
            except (OSError, UnicodeError):
                continue
            if sha:
                return sha
    return ""


def default_system_prompt() -> tuple[str, str]:
    """Системный промпт бота, чтобы сравнивать модели в одинаковой рамке.

    Импорт ленивый: модуль остаётся работоспособным (и тестируемым) без
    установленного ``sanya``. Возвращает ``(текст, источник)``.
    """
    try:
        from sanya.prompts import SYSTEM_PROMPT
    except ImportError:  # pragma: no cover - зависит от окружения
        return "", "none"
    return SYSTEM_PROMPT, "sanya.prompts.SYSTEM_PROMPT"


def _post_json(url: str, payload: dict, timeout: float) -> dict:
    data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    request = urllib.request.Request(
        url,
        data=data,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        raw = response.read()
    try:
        return json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise OllamaError(f"Ollama вернула не JSON: {exc}") from exc


def chat(request: ChatRequest) -> str:
    """Вызвать ``/api/chat`` без стриминга и вернуть ``message.content``."""
    payload = {
        "model": request.model,
        "messages": list(request.messages),
        "stream": False,
        "think": request.think,
        "options": {**request.options, "seed": request.seed},
    }
    url = request.base_url.rstrip("/") + "/api/chat"
    try:
        body = _post_json(url, payload, request.timeout)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:300]
        raise OllamaError(f"HTTP {exc.code}: {detail or exc.reason}") from exc
    except urllib.error.URLError as exc:
        if isinstance(exc.reason, TimeoutError):
            raise OllamaTimeout(f"таймаут {request.timeout:g} с") from exc
        raise OllamaError(f"нет соединения с {url}: {exc.reason}") from exc
    except TimeoutError as exc:
        raise OllamaTimeout(f"таймаут {request.timeout:g} с") from exc

    if not isinstance(body, dict):
        raise OllamaError("ответ /api/chat должен быть JSON-объектом")
    if isinstance(body.get("error"), str) and body["error"]:
        raise OllamaError(f"Ollama: {body['error']}")
    message = body.get("message")
    content = message.get("content") if isinstance(message, dict) else None
    if not isinstance(content, str):
        raise OllamaError("в ответе /api/chat нет строки message.content")
    return content


def build_messages(case: Case, system_prompt: str) -> tuple[dict[str, str], ...]:
    messages: list[dict[str, str]] = []
    if system_prompt.strip():
        messages.append({"role": "system", "content": system_prompt})
    for message in case.messages:
        messages.append(
            {"role": message_role(message), "content": message_text(message)}
        )
    return tuple(messages)


def run_case(
    case: Case,
    *,
    seed: int,
    model: str,
    base_url: str,
    system_prompt: str,
    options: dict[str, Any] | None,
    timeout: float,
    think: bool = False,
    chat_fn: ChatFn,
) -> dict:
    started = monotonic()
    status = "ok"
    error: str | None = None
    text = ""
    request = ChatRequest(
        base_url=base_url,
        model=model,
        messages=build_messages(case, system_prompt),
        seed=seed,
        timeout=timeout,
        options=dict(options or {}),
        think=think,
    )
    try:
        text = chat_fn(request)
    except OllamaTimeout as exc:
        status = "timeout"
        error = str(exc)
    except OllamaError as exc:
        status = "error"
        error = str(exc)
    except Exception as exc:
        status = "error"
        error = f"{type(exc).__name__}: {exc}"

    if not isinstance(text, str):
        status = "error"
        error = error or f"модель вернула не строку: {type(text).__name__}"
        text = ""
    text = text.strip()
    if status == "ok" and not text:
        status = "empty"
    try:
        quality = evaluate_case(case, text)
    except Exception as exc:
        status = "error"
        error = error or f"evaluate_case: {type(exc).__name__}: {exc}"
        quality = {
            "passed": False,
            "expect_failed": [],
            "forbid_hit": [],
            "length_ok": True,
        }
    return {
        "id": case.id,
        "seed": seed,
        "status": status,
        "text": text,
        "latency_ms": int((monotonic() - started) * 1000),
        "retries": 0,
        "flaky": case.flaky,
        "quality": quality,
        "error": error,
    }


def summarize(results: list[dict]) -> dict:
    total = len(results)
    evaluated_results = [
        result for result in results if result["status"] not in ("error", "timeout")
    ]
    evaluated = len(evaluated_results)
    passed = sum(
        1 for result in evaluated_results if result["quality"].get("passed")
    )
    stable_results = [r for r in evaluated_results if not r.get("flaky")]
    stable_passed = sum(
        1 for result in stable_results if result["quality"].get("passed")
    )
    flaky_results = [r for r in evaluated_results if r.get("flaky")]
    flaky_failed = sum(
        1 for result in flaky_results if not result["quality"].get("passed")
    )
    statuses = {status: 0 for status in STATUSES}
    for result in results:
        status = result["status"]
        statuses[status] = statuses.get(status, 0) + 1
    latencies = sorted(
        float(result["latency_ms"])
        for result in results
        if isinstance(result.get("latency_ms"), (int, float))
    )

    def percentile(q: float) -> float:
        if not latencies:
            return 0.0
        if len(latencies) == 1:
            return latencies[0]
        position = (len(latencies) - 1) * q
        lower = int(position)
        upper = min(lower + 1, len(latencies) - 1)
        fraction = position - lower
        return latencies[lower] + (latencies[upper] - latencies[lower]) * fraction

    empty_rate = (
        sum(1 for result in results if result.get("status") == "empty") / total
        if total
        else 0.0
    )
    quality = passed / evaluated if evaluated else 0.0
    return {
        "total": total,
        "evaluated": evaluated,
        "coverage": evaluated / total if total else 0.0,
        "passed": passed,
        "quality": quality,
        "stable_total": len(stable_results),
        "stable_passed": stable_passed,
        "stable_quality": stable_passed / len(stable_results) if stable_results else 0.0,
        "flaky_total": len(flaky_results),
        "flaky_failed": flaky_failed,
        "statuses": statuses,
        "metrics": {
            "llm_calls_per_request": {
                "mean": 1.0 if total else None,
                "median": 1.0 if total else None,
                "total": total,
            },
            "latency_ms": {
                "count": len(latencies),
                "p50": percentile(0.5),
                "p95": percentile(0.95),
            },
            "no_retry_rate": 1.0 if results else None,
            "first_pass_quality": quality,
            "empty_rate": empty_rate,
            "fallback_rate": 0.0,
            "empty_or_fallback_rate": empty_rate,
            "repeat_4gram_rate": None,
        },
    }


def _manifest(
    *,
    model: str,
    base_url: str,
    seeds: Sequence[int],
    dataset_path: Path,
    system_prompt: str,
    system_prompt_source: str,
    options: dict[str, Any],
    think: bool = False,
) -> dict:
    return {
        **options,
        "created_at": _utc_now(),
        "git_sha": _git_sha(),
        "model": model,
        "base_url": base_url,
        "seeds": list(seeds),
        "dataset_path": str(dataset_path),
        "dataset_sha256": _sha256_file(dataset_path),
        "system_prompt_source": system_prompt_source,
        "system_prompt_sha256": _sha256_text(system_prompt),
        "system_prompt_chars": len(system_prompt),
        "think": think,
        "python": platform.python_version(),
        "platform": sys.platform,
    }


def run_dataset(
    dataset_path: Path,
    cases: list[Case],
    *,
    model: str,
    seeds: Sequence[int],
    base_url: str,
    system_prompt: str,
    system_prompt_source: str,
    options: dict[str, Any] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    think: bool = False,
    chat_fn: ChatFn | None = None,
    on_result: ResultCallback | None = None,
) -> dict:
    """Прогнать один датасет одной моделью и вернуть отчёт как у eval runner."""
    chat_fn = chat if chat_fn is None else chat_fn
    options = dict(options or {})
    results = []
    for case in cases:
        for seed in seeds:
            result = run_case(
                case,
                seed=seed,
                model=model,
                base_url=base_url,
                system_prompt=system_prompt,
                options=options,
                timeout=timeout,
                think=think,
                chat_fn=chat_fn,
            )
            results.append(result)
            if on_result is not None:
                on_result(model, dataset_path, result)
    return {
        "manifest": _manifest(
            model=model,
            base_url=base_url,
            seeds=seeds,
            dataset_path=dataset_path,
            system_prompt=system_prompt,
            system_prompt_source=system_prompt_source,
            options=options,
            think=think,
        ),
        "cases": results,
        "summary": summarize(results),
    }


def slugify_model(model: str) -> str:
    slug = re.sub(r"[^0-9A-Za-z._-]+", "_", model).strip("._-")
    return slug or "model"


def _unique_names(values: Sequence[str]) -> list[str]:
    used: set[str] = set()
    names: list[str] = []
    for value in values:
        base = value
        name = base
        suffix = 2
        while name in used:
            name = f"{base}_{suffix}"
            suffix += 1
        used.add(name)
        names.append(name)
    return names


def model_slugs(models: Sequence[str]) -> list[str]:
    return _unique_names([slugify_model(model) for model in models])


def dataset_labels(paths: Sequence[Path]) -> list[str]:
    return _unique_names([path.stem for path in paths])


def resolve_case_path(value: str) -> Path:
    """Сначала путь относительно cwd, иначе — в ``scripts/eval`` для имени файла."""
    path = Path(value).expanduser()
    if path.is_absolute() or path.exists():
        return path
    if path.parent == Path("."):
        return EVAL_DIR / path
    return path


def select_case_files(
    values: Sequence[str], *, skip_missing: bool
) -> tuple[list[Path], list[Path]]:
    """Вернуть ``(существующие, отсутствующие)`` без дублей, сохранив порядок."""
    existing: list[Path] = []
    missing: list[Path] = []
    seen: set[Path] = set()
    for value in values:
        path = resolve_case_path(value)
        key = path.resolve()
        if key in seen:
            continue
        seen.add(key)
        if path.is_file():
            existing.append(path)
        else:
            missing.append(path)
    if skip_missing:
        for path in missing:
            print(f"warning: пропускаю отсутствующий датасет: {path}", file=sys.stderr)
        missing = []
    return existing, missing


def parse_seeds(value: str) -> tuple[int, ...]:
    seeds = []
    for part in value.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            seeds.append(int(part))
        except ValueError as exc:
            raise argparse.ArgumentTypeError(f"плохой seed: {part!r}") from exc
    if not seeds:
        raise argparse.ArgumentTypeError("нужен хотя бы один seed")
    return tuple(seeds)


def parse_models(values: Sequence[str]) -> list[str]:
    models: list[str] = []
    for value in values:
        for part in value.split(","):
            model = part.strip()
            if model and model not in models:
                models.append(model)
    if not models:
        raise argparse.ArgumentTypeError("нужна хотя бы одна модель")
    return models


def load_style_cases(path: Path) -> list[dict[str, str]]:
    """Прочитать JSONL стилевого набора: ``prompt`` и опциональный ``reference``."""
    rows: list[dict[str, str]] = []
    with path.open("r", encoding="utf-8") as stream:
        for line_no, line in enumerate(stream, 1):
            if not line.strip():
                continue
            where = f"{path.name}:{line_no}"
            try:
                raw = json.loads(line)
            except json.JSONDecodeError as exc:
                raise ValueError(f"{where}: невалидный JSON: {exc.msg}") from exc
            if not isinstance(raw, dict):
                raise ValueError(f"{where}: строка должна быть JSON-объектом")
            unknown = sorted(set(raw) - {"prompt", "reference"})
            if unknown:
                raise ValueError(f"{where}: неизвестные поля: {', '.join(unknown)}")
            prompt = raw.get("prompt")
            reference = raw.get("reference", "")
            if not isinstance(prompt, str) or not prompt.strip():
                raise ValueError(f"{where}: 'prompt' должен быть непустой строкой")
            if not isinstance(reference, str):
                raise ValueError(f"{where}: 'reference' должен быть строкой")
            rows.append({"prompt": prompt, "reference": reference})
    return rows


def _cell(value: Any) -> str:
    text = str(value).replace("\r\n", "\n").replace("\r", "\n").replace("|", "\\|")
    return text.replace("\n", "<br>")


def _short(value: Any, limit: int = 140) -> str:
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def _ratio(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value * 100:.1f}%"
    return "—"


def _p_value(value: Any) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "—"
    if value < 0.0001:
        return "< 0.0001"
    return f"{value:.4f}"


def _delta(value: Any) -> str:
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        return f"{value * 100:+.1f} п.п."
    return "—"


def _interval(low: Any, high: Any) -> str:
    if isinstance(low, (int, float)) and isinstance(high, (int, float)):
        return f"[{low * 100:+.1f}; {high * 100:+.1f}] п.п."
    return "—"


def _verdict(metrics: dict) -> str:
    if not metrics.get("comparable"):
        reason = metrics.get("reason") or "недостаточно сопоставимых пар"
        return f"несостоятельно: {reason}"
    p_value = metrics.get("mcnemar_p")
    mean_delta = metrics.get("mean_delta")
    low = metrics.get("ci_low")
    high = metrics.get("ci_high")
    if not isinstance(p_value, (int, float)) or not isinstance(
        mean_delta, (int, float)
    ):
        return "—"
    p_text = _p_value(p_value)
    interval = _interval(low, high)
    ci_excludes_zero = (
        isinstance(low, (int, float))
        and isinstance(high, (int, float))
        and (low > 0 or high < 0)
    )
    if p_value < 0.05 and ci_excludes_zero:
        direction = "candidate лучше" if mean_delta > 0 else "candidate хуже"
        return (
            f"{direction} (p = {p_text}, средняя разница {_delta(mean_delta)}, "
            f"95% CI {interval})"
        )
    if p_value < 0.05:
        return f"неоднозначно: p = {p_text}, но 95% CI {interval} включает 0"
    return f"нет значимой разницы (p = {p_text}, 95% CI {interval})"


def _failure_line(result: dict) -> str:
    quality = result.get("quality") or {}
    parts = [f"`{result.get('id', '—')}` seed={result.get('seed', '—')}"]
    status = result.get("status")
    if status and status != "ok":
        parts.append(f"status={status}")
    if result.get("error"):
        parts.append(f"ошибка: {_short(result['error'])}")
    if quality.get("expect_failed"):
        parts.append("не найдено: " + ", ".join(f"`{p}`" for p in quality["expect_failed"]))
    if quality.get("forbid_hit"):
        parts.append("запрещено: " + ", ".join(f"`{p}`" for p in quality["forbid_hit"]))
    if quality.get("length_ok") is False:
        parts.append("длина вне границ")
    text = result.get("text") or ""
    if text:
        parts.append(f"ответ: «{_short(text)}»")
    return "- " + "; ".join(parts)


def build_comparison_markdown(
    records: Sequence[dict],
    comparisons: Sequence[dict],
    *,
    meta: dict,
) -> str:
    """Собрать markdown: сводка, провалы, парное сравнение."""
    lines = [
        "# LFM3 baseline: сравнение прогонов",
        "",
        f"- создано: {meta.get('created_at', '—')}",
        f"- модели: {', '.join(meta.get('models', []))}",
        f"- seeds: {', '.join(str(seed) for seed in meta.get('seeds', []))}",
        f"- base_url: {meta.get('base_url', '—')}",
        f"- системный промпт: {meta.get('system_prompt_source', '—')}",
        "",
        "## Сводка по датасетам",
        "",
        "| dataset | model | cases | evaluated | coverage | passed | quality | "
        "error | timeout | empty |",
        "| --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | ---: | ---: |",
    ]
    for record in records:
        summary = record.get("summary") or {}
        statuses = summary.get("statuses") or {}
        lines.append(
            "| {dataset} | {model} | {total} | {evaluated} | {coverage} | "
            "{passed} | {quality} | {error} | {timeout} | {empty} |".format(
                dataset=_cell(record.get("dataset_label", "—")),
                model=_cell(record.get("model", "—")),
                total=summary.get("total", "—"),
                evaluated=summary.get("evaluated", "—"),
                coverage=_ratio(summary.get("coverage")),
                passed=summary.get("passed", "—"),
                quality=_ratio(summary.get("quality")),
                error=statuses.get("error", 0),
                timeout=statuses.get("timeout", 0),
                empty=statuses.get("empty", 0),
            )
        )

    lines += ["", "## Провалы", ""]
    any_failures = False
    for record in records:
        failures = [
            result
            for result in (record.get("report") or {}).get("cases", [])
            if result.get("status") in ("error", "timeout")
            or not (result.get("quality") or {}).get("passed")
        ]
        if not failures:
            continue
        any_failures = True
        lines.append(
            f"### {_cell(record.get('dataset_label', '—'))} / "
            f"{_cell(record.get('model', '—'))}"
        )
        lines.append("")
        for result in failures[:MAX_FAILURES_PER_RUN]:
            lines.append(_failure_line(result))
        if len(failures) > MAX_FAILURES_PER_RUN:
            lines.append(
                f"- … ещё {len(failures) - MAX_FAILURES_PER_RUN} провал(ов)"
            )
        lines.append("")
    if not any_failures:
        lines += ["_Провалов нет._", ""]

    lines += ["## Парное сравнение", ""]
    if not comparisons:
        lines += ["_Нужны минимум две модели, чтобы сравнивать._", ""]
        return "\n".join(lines).rstrip() + "\n"

    lines += [
        "| dataset | baseline | candidate | pairs | wins | losses | ties | "
        "p | mean delta | 95% CI | вывод |",
        "| --- | --- | --- | ---: | ---: | ---: | ---: | ---: | ---: | --- | --- |",
    ]
    for row in comparisons:
        metrics = row.get("metrics") or {}
        lines.append(
            "| {dataset} | {baseline} | {candidate} | {pairs} | {wins} | "
            "{losses} | {ties} | {p} | {delta} | {interval} | {verdict} |".format(
                dataset=_cell(row.get("dataset", "—")),
                baseline=_cell(row.get("baseline", "—")),
                candidate=_cell(row.get("candidate", "—")),
                pairs=metrics.get("pairs", "—"),
                wins=metrics.get("wins", "—"),
                losses=metrics.get("losses", "—"),
                ties=metrics.get("ties", "—"),
                p=_p_value(metrics.get("mcnemar_p")),
                delta=_delta(metrics.get("mean_delta")),
                interval=_interval(metrics.get("ci_low"), metrics.get("ci_high")),
                verdict=_cell(_verdict(metrics)),
            )
        )
    lines.append("")
    return "\n".join(lines).rstrip() + "\n"


def render_style_markdown(
    rows: Sequence[dict[str, str]], models: Sequence[str], *, source: str
) -> str:
    """Side-by-side шаблон для ручной оценки стиля; модели не вызываются."""
    header = "| # | prompt | reference | " + " | ".join(_cell(m) for m in models) + " |"
    divider = "|---:|---|---|" + "---|" * len(models)
    lines = [
        "# Style eval (side-by-side)",
        "",
        f"Источник: `{source}`; строк: {len(rows)}.",
        "",
        "Колонки моделей заполняются вручную: автоматической оценки стиля здесь "
        "нет, чтобы не выдавать эвристику за вкус.",
        "",
        header,
        divider,
    ]
    for index, row in enumerate(rows, 1):
        cells = " | ".join("" for _ in models)
        lines.append(
            f"| {index} | {_cell(row['prompt'])} | "
            f"{_cell(row['reference'] or '—')} | {cells} |"
        )
    lines.append("")
    return "\n".join(lines) + "\n"


def _write_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )


def _write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def run_all(
    datasets: Sequence[tuple[Path, list[Case]]],
    *,
    models: Sequence[str],
    seeds: Sequence[int],
    out_dir: Path,
    base_url: str,
    system_prompt: str,
    system_prompt_source: str,
    options: dict[str, Any] | None = None,
    timeout: float = DEFAULT_TIMEOUT,
    think: bool = False,
    chat_fn: ChatFn | None = None,
    on_result: ResultCallback | None = None,
) -> tuple[dict, str]:
    """Прогнать все пары ``модель × датасет``, записать артефакты.

    Возвращает ``(result, comparison_markdown)``; ``result`` пригоден для
    ``comparison.json``, а markdown — для ``comparison.md``.
    """
    chat_fn = chat if chat_fn is None else chat_fn
    slugs = model_slugs(models)
    labels = dataset_labels([path for path, _ in datasets])
    records: list[dict] = []
    comparisons: list[dict] = []

    for (dataset_path, cases), label in zip(datasets, labels):
        dataset_records: list[dict] = []
        for model, slug in zip(models, slugs):
            report = run_dataset(
                dataset_path,
                cases,
                model=model,
                seeds=seeds,
                base_url=base_url,
                system_prompt=system_prompt,
                system_prompt_source=system_prompt_source,
                options=options,
                timeout=timeout,
                think=think,
                chat_fn=chat_fn,
                on_result=on_result,
            )
            json_path = out_dir / slug / f"{label}.json"
            markdown_path = out_dir / slug / f"{label}.md"
            _write_json(json_path, report)
            _write_text(markdown_path, render_markdown(report))
            record = {
                "model": model,
                "slug": slug,
                "dataset": str(dataset_path),
                "dataset_label": label,
                "summary": report["summary"],
                "json": str(json_path),
                "markdown": str(markdown_path),
                "report": report,
            }
            records.append(record)
            dataset_records.append(record)

        baseline = dataset_records[0]
        for candidate in dataset_records[1:]:
            metrics = compare_reports(
                baseline["report"],
                candidate["report"],
                allow_model_change=True,
            )
            comparisons.append(
                {
                    "dataset": label,
                    "dataset_path": str(dataset_path),
                    "baseline": baseline["model"],
                    "candidate": candidate["model"],
                    "metrics": metrics,
                }
            )

    meta = {
        "created_at": _utc_now(),
        "models": list(models),
        "seeds": list(seeds),
        "base_url": base_url,
        "out_dir": str(out_dir),
        "system_prompt_source": system_prompt_source,
    }
    markdown = build_comparison_markdown(records, comparisons, meta=meta)
    public_records = [
        {key: value for key, value in record.items() if key != "report"}
        for record in records
    ]
    result = {**meta, "runs": public_records, "comparisons": comparisons}
    _write_json(out_dir / "comparison.json", result)
    _write_text(out_dir / "comparison.md", markdown)
    return result, markdown


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.finetune.eval_lfm3",
        description=(
            "Прогнать cases*.jsonl на нескольких моделях Ollama и собрать "
            "markdown-сравнение качества/покрытия/провалов."
        ),
    )
    parser.add_argument(
        "--models",
        nargs="+",
        default=list(DEFAULT_MODELS),
        help="модели через запятую или пробел (по умолчанию: текущая и lfm3)",
    )
    parser.add_argument(
        "--seeds",
        type=parse_seeds,
        default=(42,),
        help="seed'ы через запятую, например 42,1337",
    )
    parser.add_argument(
        "--cases",
        nargs="+",
        default=None,
        help=(
            "JSONL-датасеты; имя файла без каталога ищется в cwd, затем в "
            "scripts/eval (по умолчанию cases_v14.jsonl, cases_p0..p2.jsonl)"
        ),
    )
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=DEFAULT_OUT_DIR,
        help=f"каталог артефактов (по умолчанию {DEFAULT_OUT_DIR})",
    )
    parser.add_argument(
        "--base-url",
        default=DEFAULT_BASE_URL,
        help=f"корень Ollama API (по умолчанию {DEFAULT_BASE_URL})",
    )
    parser.add_argument(
        "--skip-missing",
        action="store_true",
        help="пропускать отсутствующие файлы датасетов с предупреждением",
    )
    parser.add_argument(
        "--system-prompt",
        type=Path,
        default=None,
        help="файл с system prompt (по умолчанию sanya.prompts.SYSTEM_PROMPT)",
    )
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT)
    parser.add_argument(
        "--think",
        action="store_true",
        help="разрешить thinking-режим (по умолчанию выключен, как в боте)",
    )
    parser.add_argument("--temperature", type=float, default=None)
    parser.add_argument("--top-p", dest="top_p", type=float, default=None)
    parser.add_argument("--top-k", dest="top_k", type=int, default=None)
    parser.add_argument(
        "--num-predict",
        dest="num_predict",
        type=int,
        default=DEFAULT_NUM_PREDICT,
        help="лимит новых токенов на ответ (по умолчанию 512)",
    )
    parser.add_argument(
        "--style-file",
        type=Path,
        default=None,
        help="JSONL с prompt/reference для side-by-side шаблона ручной оценки",
    )
    parser.add_argument(
        "--print",
        action="store_true",
        help="напечатать comparison.md в stdout",
    )
    return parser


def _options_from_args(args: argparse.Namespace) -> dict[str, Any]:
    options: dict[str, Any] = {}
    for key in ("temperature", "top_p", "top_k", "num_predict"):
        value = getattr(args, key)
        if value is not None:
            options[key] = value
    return options


def _load_datasets(paths: Sequence[Path]) -> list[tuple[Path, list[Case]]]:
    datasets: list[tuple[Path, list[Case]]] = []
    for path in paths:
        cases = load_cases(path)
        errors = validate_cases(cases)
        if errors:
            for error in errors:
                print(f"error: {error}", file=sys.stderr)
            raise SystemExit(1)
        if not cases:
            print(f"error: датасет пуст: {path}", file=sys.stderr)
            raise SystemExit(1)
        datasets.append((path, cases))
    return datasets


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        models = parse_models(args.models)
    except argparse.ArgumentTypeError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1

    case_values = args.cases if args.cases else list(DEFAULT_CASE_NAMES)
    existing, missing = select_case_files(
        case_values, skip_missing=args.skip_missing
    )
    if missing:
        for path in missing:
            print(f"error: нет датасета: {path}", file=sys.stderr)
        print(
            "подсказка: добавьте --skip-missing, если часть наборов не нужна",
            file=sys.stderr,
        )
        return 1
    if not existing:
        print("error: не найдено ни одного датасета", file=sys.stderr)
        return 1

    try:
        datasets = _load_datasets(existing)
    except (OSError, ValueError) as exc:
        print(f"error: не удалось прочитать датасет: {exc}", file=sys.stderr)
        return 1
    except SystemExit as exc:
        return int(exc.code or 1)

    if args.system_prompt is not None:
        try:
            system_prompt = args.system_prompt.read_text(encoding="utf-8")
        except OSError as exc:
            print(
                f"error: не удалось прочитать {args.system_prompt}: {exc}",
                file=sys.stderr,
            )
            return 1
        system_prompt_source = str(args.system_prompt)
    else:
        system_prompt, system_prompt_source = default_system_prompt()

    style_rows: list[dict[str, str]] | None = None
    if args.style_file is not None:
        try:
            style_rows = load_style_cases(args.style_file)
        except (OSError, ValueError) as exc:
            print(f"error: style-file: {exc}", file=sys.stderr)
            return 1

    total = sum(len(cases) for _, cases in datasets) * len(args.seeds)
    total *= len(models)
    done = 0

    def progress(model: str, dataset: Path, result: dict) -> None:
        nonlocal done
        done += 1
        passed = bool((result.get("quality") or {}).get("passed"))
        print(
            f"[{done}/{total}] {model} {dataset.stem} {result['id']} "
            f"seed={result['seed']} {result['status']} "
            f"passed={'yes' if passed else 'no'} {result['latency_ms']} ms",
            file=sys.stderr,
            flush=True,
        )

    result, markdown = run_all(
        datasets,
        models=models,
        seeds=args.seeds,
        out_dir=args.out_dir,
        base_url=args.base_url,
        system_prompt=system_prompt,
        system_prompt_source=system_prompt_source,
        options=_options_from_args(args),
        timeout=args.timeout,
        think=args.think,
        on_result=progress,
    )

    if style_rows is not None and args.style_file is not None:
        style_markdown = render_style_markdown(
            style_rows, models, source=str(args.style_file)
        )
        _write_text(args.out_dir / "style-eval.md", style_markdown)

    if args.print:
        print(markdown)
    print(
        f"runs={len(result['runs'])} datasets={len(datasets)} "
        f"models={len(models)} seeds={len(args.seeds)}"
    )
    for record in result["runs"]:
        summary = record["summary"]
        print(
            f"{record['model']} {record['dataset_label']}: "
            f"coverage={summary['coverage'] * 100:.1f}% "
            f"quality={summary['quality'] * 100:.1f}% "
            f"failed={summary['evaluated'] - summary['passed']}"
        )
    print(f"artifacts: {args.out_dir}")
    print(f"comparison: {args.out_dir / 'comparison.md'}")
    if style_rows is not None:
        print(f"style-eval: {args.out_dir / 'style-eval.md'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
