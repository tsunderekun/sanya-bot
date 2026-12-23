"""Merge a PEFT LoRA adapter into its base model.

The adapter is trained by ``train_lora.py``. The merged directory can be
imported by Ollama directly (``FROM /path/to/merged``) or converted to GGUF.
"""

from __future__ import annotations

import argparse
import sys
import traceback
from pathlib import Path


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="python -m scripts.finetune.merge_lora",
        description="Merge a PEFT LoRA adapter into its base model and save Safetensors.",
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
    parser.add_argument(
        "--model-class",
        default="auto",
        choices=("auto", "causal", "multimodal"),
        help="auto-detect AutoModelForCausalLM / AutoModelForMultimodalLM",
    )
    parser.add_argument(
        "--dtype",
        default="bf16",
        choices=("bf16", "fp16"),
        help="saved weight dtype; fp16 halves RAM needs for large bases",
    )
    parser.add_argument(
        "--device",
        default="cpu",
        choices=("cpu", "cuda"),
        help="merge on CPU or on GPU (cuda); GPU needs the full model in VRAM",
    )
    return parser


def resolve_model_class(model_id: str, requested: str) -> str:
    """Return ``causal`` or ``multimodal`` for the given model."""
    if requested != "auto":
        return requested
    from transformers import AutoConfig

    model_config = AutoConfig.from_pretrained(model_id, trust_remote_code=True)
    architecture = (getattr(model_config, "architectures", None) or [""])[0]
    if any(
        marker in architecture for marker in ("ConditionalGeneration", "Multimodal")
    ):
        return "multimodal"
    return "causal"


_TOKENIZER_FILES = (
    "tokenizer_config.json",
    "tokenizer.json",
    "tokenizer.model",
    "special_tokens_map.json",
    "vocab.json",
)


def tokenizer_source(base: str, adapter: str) -> str:
    adapter_path = Path(adapter)
    if adapter_path.is_dir() and any(
        (adapter_path / name).exists() for name in _TOKENIZER_FILES
    ):
        return str(adapter_path)
    return base


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not Path(args.adapter).exists():
        print(f"error: adapter not found: {args.adapter}", file=sys.stderr)
        return 1
    try:
        import torch
        from peft import PeftModel
        from transformers import AutoTokenizer

        if args.device == "cuda" and not torch.cuda.is_available():
            print("error: --device cuda requested, but CUDA is not available", file=sys.stderr)
            return 1
        dtype = torch.bfloat16 if args.dtype == "bf16" else torch.float16
        model_class = resolve_model_class(args.base, args.model_class)
        if model_class == "multimodal":
            from transformers import AutoModelForMultimodalLM

            loader = AutoModelForMultimodalLM
        else:
            from transformers import AutoModelForCausalLM

            loader = AutoModelForCausalLM
        model_kwargs = {
            "trust_remote_code": True,
            "dtype": dtype,
            "low_cpu_mem_usage": True,
            "device_map": {"": 0} if args.device == "cuda" else "cpu",
        }
        if model_class == "multimodal":
            model_kwargs["attn_implementation"] = "eager"

        output = Path(args.output)
        output.mkdir(parents=True, exist_ok=True)

        print(
            f"loading base: {args.base} ({model_class}, {args.dtype}, {args.device})",
            file=sys.stderr,
        )
        model = loader.from_pretrained(args.base, **model_kwargs)
        print(f"loading adapter: {args.adapter}", file=sys.stderr)
        model = PeftModel.from_pretrained(model, args.adapter)
        print("merging adapter", file=sys.stderr)
        model = model.merge_and_unload()
        model.save_pretrained(
            output, safe_serialization=True, max_shard_size="3GB"
        )
        tokenizer = AutoTokenizer.from_pretrained(
            tokenizer_source(args.base, args.adapter), trust_remote_code=True
        )
        tokenizer.save_pretrained(output)
        print(f"merged model saved: {output}")
        return 0
    except Exception as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        traceback.print_exc()
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
