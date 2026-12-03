"""MLX engine for local HF models on Apple Silicon.

A 4-bit MLX conversion next to the HF weights (`<model>-mlx-4bit`) replaces the bf16 PyTorch model
on MPS. The HF processor still templates, decodes and parses tool calls: MlxCausalLM only stands in
for the slice of the transformers model API that generate_response uses.
"""

from __future__ import annotations

import argparse
import os
import platform
import shutil
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

MLX_SUFFIX = "-mlx-4bit"


def mlx_dir(model_path: str) -> Path:
    return Path(str(model_path).rstrip("/\\") + MLX_SUFFIX)


def mlx_supported() -> bool:
    if sys.platform != "darwin" or platform.machine() != "arm64":
        return False
    try:
        import mlx_lm  # noqa: F401
    except ImportError:
        return False
    return True


def engine_for(model_path: str) -> str:
    """mlx when a conversion sits next to the weights on Apple Silicon, else torch.

    SOPHON_HF_ENGINE=torch forces PyTorch, for images or to compare.
    """
    if os.environ.get("SOPHON_HF_ENGINE", "").strip().lower() == "torch":
        return "torch"
    if (mlx_dir(model_path) / "config.json").is_file() and mlx_supported():
        return "mlx"
    return "torch"


def _eos_ids(generation_config: object | None) -> set[int]:
    raw = getattr(generation_config, "eos_token_id", None)
    if isinstance(raw, int):
        return {raw}
    return {int(x) for x in raw or () if isinstance(x, int)}


def sampling(
    generation_config: object | None,
    *,
    temperature: float | None,
    top_p: float | None,
    top_k: int | None,
    do_sample: bool | None,
) -> dict[str, float | int]:
    """make_sampler arguments, with the model's generation_config filling what the caller left out,
    as transformers does. Greedy (temp 0) unless sampling is on."""
    gen = generation_config
    if do_sample is None:
        do_sample = bool(getattr(gen, "do_sample", False))
    if not do_sample:
        return {"temp": 0.0, "top_p": 0.0, "top_k": 0}
    temp = temperature if temperature is not None else getattr(gen, "temperature", None)
    top_p = top_p if top_p is not None else getattr(gen, "top_p", None)
    top_k = top_k if top_k is not None else getattr(gen, "top_k", None)
    return {
        "temp": float(temp if temp is not None else 1.0),
        "top_p": float(top_p or 0.0),
        "top_k": int(top_k or 0),
    }


class MlxCausalLM:
    """An MLX model behind model.generate(input_ids, ...) -> tensor of prompt + new ids."""

    def __init__(
        self, model: Any, *, model_type: str | None, generation_config: object | None
    ) -> None:
        import torch

        self.model = model
        self.config = SimpleNamespace(model_type=model_type)
        self.generation_config = generation_config
        self.device = torch.device(
            "cpu"
        )  # the token ids stay host-side; MLX owns the weights
        self.dtype = None
        self.engine = "mlx"

    @classmethod
    def load(cls, model_path: str, *, model_type: str | None) -> MlxCausalLM:
        from mlx_lm.utils import load_model
        from transformers import GenerationConfig

        model, _config = load_model(mlx_dir(model_path))
        try:
            gen = GenerationConfig.from_pretrained(model_path, local_files_only=True)
        except OSError:
            gen = None
        return cls(model, model_type=model_type, generation_config=gen)

    def generate(
        self,
        input_ids: Any,
        *,
        max_new_tokens: int = 256,
        temperature: float | None = None,
        top_p: float | None = None,
        top_k: int | None = None,
        do_sample: bool | None = None,
        repetition_penalty: float | None = None,
        pixel_values: Any = None,
        **_unused: Any,  # attention_mask and token type ids: MLX builds its own masks
    ) -> Any:
        import mlx.core as mx
        import torch
        from mlx_lm.generate import generate_step
        from mlx_lm.sample_utils import make_logits_processors, make_sampler

        if pixel_values is not None:
            raise NotImplementedError(
                "images need the PyTorch engine: set SOPHON_HF_ENGINE=torch"
            )
        prompt = [int(t) for t in input_ids[0].tolist()]
        args = sampling(
            self.generation_config,
            temperature=temperature,
            top_p=top_p,
            top_k=top_k,
            do_sample=do_sample,
        )
        processors = (
            make_logits_processors(repetition_penalty=repetition_penalty)
            if repetition_penalty
            else None
        )
        eos = _eos_ids(self.generation_config)
        out: list[int] = []
        steps = generate_step(
            mx.array(prompt), self.model, max_tokens=int(max_new_tokens), sampler=make_sampler(**args),
            logits_processors=processors,
        )  # fmt: skip
        for token, _logprobs in steps:
            out.append(int(token.item() if hasattr(token, "item") else token))
            if out[-1] in eos:
                break
        return torch.tensor([prompt + out], dtype=torch.long)


def convert(model_path: str, *, bits: int = 4) -> Path:
    """Quantize the HF weights into <model>-mlx-4bit. Written to a .part folder first, so a
    conversion that stops half way never switches the model to MLX."""
    from mlx_lm.convert import convert as mlx_convert

    target = mlx_dir(model_path)
    if target.exists():
        raise FileExistsError(f"{target} exists; delete it to convert again")
    part = target.with_name(target.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    mlx_convert(
        hf_path=str(model_path),
        mlx_path=str(part),
        quantize=True,
        q_bits=bits,
        q_group_size=64,
    )
    part.rename(target)
    return target


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="sophon-mlx-convert",
        description="Convert a local HF model to 4-bit MLX next to it; sophon then loads it through MLX.",
    )
    parser.add_argument(
        "model_path",
        help="folder with the HF weights, e.g. models/google-gemma-4-12b-it",
    )
    args = parser.parse_args(argv)
    if not mlx_supported():
        print("error: needs Apple Silicon and `uv sync --extra mlx`", file=sys.stderr)
        return 1
    print(f"wrote {convert(args.model_path)}")
    return 0
