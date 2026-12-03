"""MLX engine for local HF models on Apple Silicon.

A 4-bit MLX conversion next to the HF weights (`<model>-mlx-4bit`) replaces the bf16 PyTorch model
on MPS. The HF processor still templates, decodes and parses tool calls: MlxCausalLM only stands in
for the slice of the transformers model API that generate_response uses.
"""

from __future__ import annotations

import os
import platform
import sys
from pathlib import Path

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
