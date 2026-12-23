"""DPO fine-tune on preference pairs (chosen = real Sanya reply).

Pairs come from ``build_dpo_pairs`` style files: ``prompt`` is the rendered
chat context, ``chosen`` is Sanya's real answer, ``rejected`` is the model
answer we want to discourage. Training is QLoRA with PEFT, so the reference
model is the same base with the adapter disabled.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .train_lora import _positive_float, _positive_int, resolve_target_modules


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.finetune.train_dpo",
        description="QLoRA DPO по парам chosen/rejected.",
    )
    parser.add_argument("--data", required=True, type=Path)
    parser.add_argument(
        "--model", default="Qwen/Qwen3-4B-Instruct-2507"
    )
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--epochs", type=_positive_float, default=1.0)
    parser.add_argument("--lr", type=_positive_float, default=5e-5)
    parser.add_argument("--beta", type=_positive_float, default=0.1)
    parser.add_argument("--batch-size", type=_positive_int, default=1)
    parser.add_argument("--grad-accum", type=_positive_int, default=8)
    parser.add_argument("--max-length", type=_positive_int, default=1024)
    parser.add_argument("--lora-r", type=_positive_int, default=16)
    parser.add_argument("--lora-alpha", type=_positive_int, default=32)
    parser.add_argument(
        "--target-modules",
        default="auto",
        help="comma-separated LoRA target modules, or 'auto' by model family",
    )
    parser.add_argument("--dry-run", action="store_true")
    return parser


def load_pairs(path: Path) -> list[dict[str, str]]:
    pairs: list[dict[str, str]] = []
    for number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"{path.name}:{number}: invalid JSON: {exc}") from exc
        if not isinstance(row, dict):
            raise ValueError(f"{path.name}:{number}: expected a JSON object")
        for field in ("prompt", "chosen", "rejected"):
            value = row.get(field)
            if value is not None and not isinstance(value, str):
                raise ValueError(
                    f"{path.name}:{number}: '{field}' must be a string"
                )
        prompt = (row.get("prompt") or "").strip()
        chosen = (row.get("chosen") or "").strip()
        rejected = (row.get("rejected") or "").strip()
        if not prompt or not chosen or not rejected or chosen == rejected:
            continue
        pairs.append(
            {"prompt": prompt, "chosen": chosen, "rejected": rejected}
        )
    return pairs


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        pairs = load_pairs(args.data)
    except (OSError, ValueError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    if not pairs:
        print("error: нет валидных пар", file=sys.stderr)
        return 1
    print(f"pairs: {len(pairs)}")
    if args.dry_run:
        return 0

    import torch
    from datasets import Dataset
    from peft import LoraConfig, prepare_model_for_kbit_training
    from transformers import (
        AutoModelForCausalLM,
        AutoTokenizer,
        BitsAndBytesConfig,
    )
    from trl import DPOConfig, DPOTrainer

    tokenizer = AutoTokenizer.from_pretrained(args.model, trust_remote_code=True)
    if tokenizer.pad_token_id is None:
        tokenizer.pad_token = tokenizer.eos_token

    def render_prompt(prompt: str) -> str:
        return tokenizer.apply_chat_template(
            [
                {
                    "role": "system",
                    "content": (
                        "Ты — Саня, участник дружеского Telegram-чата. "
                        "Отвечай коротко, живо и в своей манере."
                    ),
                },
                {"role": "user", "content": prompt},
            ],
            tokenize=False,
            add_generation_prompt=True,
        )

    rows = [
        {
            "prompt": render_prompt(pair["prompt"]),
            "chosen": pair["chosen"],
            "rejected": pair["rejected"],
        }
        for pair in pairs
    ]
    dataset = Dataset.from_list(rows)

    compute_dtype = (
        torch.bfloat16 if torch.cuda.is_bf16_supported() else torch.float16
    )
    quantization = BitsAndBytesConfig(
        load_in_4bit=True,
        bnb_4bit_quant_type="nf4",
        bnb_4bit_compute_dtype=compute_dtype,
        bnb_4bit_use_double_quant=True,
    )
    model = AutoModelForCausalLM.from_pretrained(
        args.model,
        trust_remote_code=True,
        device_map={"": 0},
        quantization_config=quantization,
        dtype=compute_dtype,
    )
    model = prepare_model_for_kbit_training(
        model, use_gradient_checkpointing=True
    )
    if hasattr(model, "enable_input_require_grads"):
        model.enable_input_require_grads()

    lora = LoraConfig(
        r=args.lora_r,
        lora_alpha=args.lora_alpha,
        lora_dropout=0.05,
        bias="none",
        task_type="CAUSAL_LM",
        target_modules=resolve_target_modules(args.model, args.target_modules),
    )

    config = DPOConfig(
        output_dir=str(args.output),
        num_train_epochs=args.epochs,
        learning_rate=args.lr,
        beta=args.beta,
        per_device_train_batch_size=args.batch_size,
        gradient_accumulation_steps=args.grad_accum,
        max_length=args.max_length,
        gradient_checkpointing=True,
        bf16=compute_dtype is torch.bfloat16,
        logging_steps=5,
        save_strategy="no",
        report_to=[],
        remove_unused_columns=False,
    )
    trainer = DPOTrainer(
        model=model,
        ref_model=None,
        args=config,
        train_dataset=dataset,
        processing_class=tokenizer,
        peft_config=lora,
    )
    trainer.train()
    args.output.mkdir(parents=True, exist_ok=True)
    trainer.save_model(str(args.output))
    tokenizer.save_pretrained(str(args.output))
    summary = {
        "model": args.model,
        "pairs": len(pairs),
        "epochs": args.epochs,
        "lr": args.lr,
        "beta": args.beta,
        "loss": trainer.state.log_history[-1] if trainer.state.log_history else {},
    }
    (args.output / "training_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"adapter saved: {args.output}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
