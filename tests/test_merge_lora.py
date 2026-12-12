"""Tests for the LoRA merge script.

The GPU stack is not installed here: only the parser and the model-class
resolution are exercised, so they must not import torch/transformers eagerly.
"""

from __future__ import annotations

import sys

import pytest

from scripts.finetune.merge_lora import build_parser, resolve_model_class


def make_args(*extra: str):
    return build_parser().parse_args(
        ["--adapter", "adapter", "--output", "merged", *extra]
    )


def test_parser_defaults() -> None:
    args = make_args()

    assert args.base == "LiquidAI/LFM3-1.7B"
    assert args.model_class == "auto"
    assert args.dtype == "bf16"
    assert args.device == "cpu"


def test_parser_accepts_flags() -> None:
    args = make_args(
        "--model-class",
        "multimodal",
        "--dtype",
        "fp16",
        "--device",
        "cuda",
    )

    assert args.model_class == "multimodal"
    assert args.dtype == "fp16"
    assert args.device == "cuda"


@pytest.mark.parametrize(
    "flag",
    [
        ("--model-class", "chat"),
        ("--dtype", "int8"),
        ("--device", "mps"),
    ],
)
def test_parser_rejects_unknown_choices(flag: tuple[str, str]) -> None:
    with pytest.raises(SystemExit):
        make_args(*flag)


def test_explicit_model_class_skips_autoconfig(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "transformers", None)

    assert resolve_model_class("anything", "causal") == "causal"
    assert resolve_model_class("anything", "multimodal") == "multimodal"


def test_auto_detects_multimodal_architecture(monkeypatch) -> None:
    class FakeConfig:
        architectures = ["Gemma4ForConditionalGeneration"]

        @classmethod
        def from_pretrained(cls, *_args, **_kwargs):
            return cls()

    class FakeTransformers:
        AutoConfig = FakeConfig

    monkeypatch.setitem(sys.modules, "transformers", FakeTransformers)

    assert resolve_model_class("model", "auto") == "multimodal"


def test_auto_detects_causal_architecture(monkeypatch) -> None:
    class FakeConfig:
        architectures = ["Qwen3ForCausalLM"]

        @classmethod
        def from_pretrained(cls, *_args, **_kwargs):
            return cls()

    class FakeTransformers:
        AutoConfig = FakeConfig

    monkeypatch.setitem(sys.modules, "transformers", FakeTransformers)

    assert resolve_model_class("model", "auto") == "causal"
