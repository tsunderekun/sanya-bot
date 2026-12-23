"""Distill the production behaviour into an SFT dataset.

Runs a teacher model (by default the production heretic build) over real chat
turns using the production system prompt, and writes ``messages`` JSONL that
can be fed to ``train_lora.py``. The point is to copy the *prompted* behaviour
into weights, so a smaller/faster student can answer the same way.
"""

from __future__ import annotations

import argparse
import json
import random
import sys
from pathlib import Path

from .eval_lfm3 import ChatRequest, OllamaError, OllamaTimeout, chat


def default_teacher_prompt() -> str:
    """The production chat prompt, without on-demand lore matches."""
    from sanya.prompts import (
        CHAT_SOCIAL,
        CHAT_TOPIC_GUIDANCE,
        CORE_FACTS,
        SYSTEM_PROMPT,
    )

    return "\n\n".join(
        (SYSTEM_PROMPT, CORE_FACTS, CHAT_SOCIAL, CHAT_TOPIC_GUIDANCE)
    )


def load_prompts(path: Path) -> list[str]:
    """Extract the last user turn from every row, deduplicated."""
    prompts: list[str] = []
    seen: set[str] = set()
    for number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name}:{number}: invalid JSON: {exc}") from exc
        if not isinstance(record, dict):
            raise ValueError(f"{path.name}:{number}: expected a JSON object")
        text = ""
        messages = record.get("messages")
        if isinstance(messages, list):
            for message in reversed(messages):
                if message.get("role") == "user":
                    text = str(message.get("content") or "")
                    break
        if not text:
            text = str(record.get("prompt") or "")
        text = " ".join(text.split())
        if not text or text in seen:
            continue
        seen.add(text)
        prompts.append(text)
    return prompts


def pick_prompts(prompts: list[str], limit: int, seed: int) -> list[str]:
    if limit <= 0 or limit >= len(prompts):
        selected = list(prompts)
    else:
        selected = random.Random(seed).sample(prompts, limit)
    random.Random(seed + 1).shuffle(selected)
    return selected


def generate(
    prompts: list[str],
    *,
    system_prompt: str,
    model: str,
    base_url: str,
    timeout: float,
    min_chars: int,
    max_chars: int,
    seed: int,
    options: dict[str, object],
    chat_fn=chat,
    on_result=None,
    skip: set[str] | None = None,
    teacher_suffix: str = "",
    train_system_prompt: str | None = None,
) -> list[dict[str, object]]:
    rows: list[dict[str, object]] = []
    skip = skip or set()
    teacher_system = (
        f"{system_prompt}\n\n{teacher_suffix}" if teacher_suffix else system_prompt
    )
    stored_system = (
        system_prompt if train_system_prompt is None else train_system_prompt
    )
    for index, prompt in enumerate(prompts, start=1):
        if prompt in skip:
            continue
        request = ChatRequest(
            base_url=base_url,
            model=model,
            messages=(
                {"role": "system", "content": teacher_system},
                {"role": "user", "content": prompt},
            ),
            seed=seed,
            timeout=timeout,
            options=dict(options),
        )
        try:
            answer = chat_fn(request).strip()
        except (OllamaError, OllamaTimeout) as exc:
            print(f"skip #{index}: {exc}", file=sys.stderr)
            continue
        except Exception as exc:
            print(
                f"skip #{index}: {type(exc).__name__}: {exc}",
                file=sys.stderr,
            )
            continue
        if len(answer) < min_chars:
            continue
        if len(answer) > max_chars:
            answer = answer[:max_chars].rsplit(" ", 1)[0].strip()
        if len(answer) < min_chars:
            continue
        row = {
            "messages": [
                {"role": "system", "content": stored_system},
                {"role": "user", "content": prompt},
                {"role": "assistant", "content": answer},
            ]
        }
        rows.append(row)
        if on_result is not None:
            on_result(row)
    return rows


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.finetune.distill_teacher",
        description="Сгенерировать SFT-датасет ответами учителя.",
    )
    parser.add_argument("--input", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument(
        "--model", default="sanya-llmfan46-heretic:q4"
    )
    parser.add_argument(
        "--base-url", default="http://127.0.0.1:11434"
    )
    parser.add_argument("--limit", type=int, default=2000)
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--timeout", type=float, default=180.0)
    parser.add_argument("--min-chars", type=int, default=25)
    parser.add_argument("--max-chars", type=int, default=1200)
    parser.add_argument("--temperature", type=float, default=0.8)
    parser.add_argument(
        "--system-prompt",
        type=Path,
        default=None,
        help="файл с system prompt (по умолчанию production chat prompt)",
    )
    parser.add_argument(
        "--teacher-suffix",
        default="",
        help="доп. инструкции только для учителя (в датасет не попадают)",
    )
    parser.add_argument(
        "--teacher-suffix-file",
        type=Path,
        default=None,
        help="файл с доп. инструкциями для учителя",
    )
    parser.add_argument(
        "--train-system-prompt",
        type=Path,
        default=None,
        help="system prompt, который сохраняется в датасет (по умолчанию = --system-prompt)",
    )
    parser.add_argument(
        "--resume",
        action="store_true",
        help="пропустить промпты, уже встречающиеся в --output",
    )
    return parser


def _existing_prompts(path: Path) -> set[str]:
    if not path.exists():
        return set()
    prompts: set[str] = set()
    for line in path.read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            continue
        if not isinstance(record, dict):
            continue
        messages = record.get("messages")
        if not isinstance(messages, list):
            continue
        for message in messages:
            if isinstance(message, dict) and message.get("role") == "user":
                prompts.add(" ".join(str(message.get("content") or "").split()))
    return prompts


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if args.system_prompt is not None:
        try:
            system_prompt = args.system_prompt.read_text(encoding="utf-8").strip()
        except OSError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    else:
        try:
            system_prompt = default_teacher_prompt()
        except ImportError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    try:
        prompts = load_prompts(args.input)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not prompts:
        print("error: в датасете нет пользовательских реплик", file=sys.stderr)
        return 1

    skip = _existing_prompts(args.output) if args.resume else set()
    selected = pick_prompts(prompts, args.limit, args.seed)
    print(f"prompts: {len(selected)} (of {len(prompts)}), skip: {len(skip)}")

    train_system = system_prompt
    if args.train_system_prompt is not None:
        try:
            train_system = (
                args.train_system_prompt.read_text(encoding="utf-8").strip()
            )
        except OSError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1
    teacher_suffix = args.teacher_suffix
    if args.teacher_suffix_file is not None:
        try:
            teacher_suffix = (
                args.teacher_suffix_file.read_text(encoding="utf-8").strip()
            )
        except OSError as exc:
            print(f"error: {exc}", file=sys.stderr)
            return 1

    args.output.parent.mkdir(parents=True, exist_ok=True)
    handle = args.output.open("a" if args.resume else "w", encoding="utf-8")
    written = 0

    def on_result(row: dict[str, object]) -> None:
        nonlocal written
        handle.write(json.dumps(row, ensure_ascii=False) + "\n")
        handle.flush()
        written += 1
        if written % 25 == 0:
            print(f"written: {written}", flush=True)

    try:
        generate(
            selected,
            system_prompt=system_prompt,
            model=args.model,
            base_url=args.base_url,
            timeout=args.timeout,
            min_chars=args.min_chars,
            max_chars=args.max_chars,
            seed=args.seed,
            options={"temperature": args.temperature, "num_predict": 400},
            on_result=on_result,
            skip=skip,
            teacher_suffix=teacher_suffix,
            train_system_prompt=train_system,
        )
    finally:
        handle.close()
    print(f"done: {written} rows -> {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
