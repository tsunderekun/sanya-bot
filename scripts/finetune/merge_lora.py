"""Merge a PEFT LoRA adapter into the LFM3 base model.

The adapter is trained by ``train_lora.py``. The merged directory can be
imported by Ollama directly (``FROM /path/to/merged``) or converted to GGUF.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.finetune.merge_lora",
        description="Merge a PEFT LoRA adapter into LFM3 and save Safetensors.",
    )
    parser.add_argument(
        "--base",
        default="LiquidAI/LFM3-1.7B",
        help="base model id or local directory (default: LiquidAI/LFM3-1.7B)",
    )
    parser.add_argument(
        "--adapter",
        required=True,
        help="adapter directory produced by train_lora.py",
    )
    parser.add_argument(
        "--output",
        required=True,
        help="directory for the merged Safetensors model",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:
        import torch
        from peft import PeftModel
        from transformers import AutoModelForCausalLM, AutoTokenizer

        output = Path(args.output)
        output.mkdir(parents=True, exist_ok=True)

        print(f"loading base: {args.base}", file=sys.stderr)
        model = AutoModelForCausalLM.from_pretrained(
            args.base,
            trust_remote_code=True,
            torch_dtype=torch.bfloat16,
            device_map="cpu",
        )
        print(f"loading adapter: {args.adapter}", file=sys.stderr)
        model = PeftModel.from_pretrained(model, args.adapter)
        print("merging adapter", file=sys.stderr)
        model = model.merge_and_unload()
        model.save_pretrained(output, safe_serialization=True)
        tokenizer = AutoTokenizer.from_pretrained(
            args.base, trust_remote_code=True
        )
        tokenizer.save_pretrained(output)
        print(f"merged model saved: {output}")
        return 0
    except Exception as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
