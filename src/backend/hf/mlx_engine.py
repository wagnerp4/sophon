"""MLX engine for local HF models on Apple Silicon.

A 4-bit MLX conversion next to the HF weights (`<model>-mlx-4bit`) replaces the bf16 PyTorch model
on MPS. The HF processor still templates, decodes and parses tool calls: MlxCausalLM only stands in
for the slice of the transformers model API that generate_response uses.
"""

from __future__ import annotations

import argparse
import copy
import gc
import os
import platform
import shutil
import sys
import threading
from concurrent.futures import ThreadPoolExecutor, wait
from concurrent.futures import TimeoutError as FuturesTimeout
from pathlib import Path
from types import SimpleNamespace
from typing import Any

MLX_SUFFIX = "-mlx-4bit"
# Tokens that open a chat turn (Gemma 4, Gemma 2/3, ChatML, Llama 3): the prompt-cache cut point.
TURN_TOKENS = ("<|turn>", "<start_of_turn>", "<|im_start|>", "<|start_header_id|>")
PREFILL_STEP = 2048


def mlx_dir(model_path: str) -> Path:
    return Path(str(model_path).rstrip("/\\") + MLX_SUFFIX)


def source_dir(model_path: str) -> str:
    """The HF folder a model loads from. /model on the conversion itself means its source: the
    processor, chat template and tool parsing come from there, and the engine is picked from it."""
    path = str(model_path).rstrip("/\\")
    if not path.endswith(MLX_SUFFIX):
        return model_path
    source = path[: -len(MLX_SUFFIX)]
    if not (Path(source) / "config.json").is_file():
        raise FileNotFoundError(
            f"{path} is an MLX conversion and needs its HF folder next to it ({source}) for the"
            " processor and chat template; that folder is missing"
        )
    return source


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


def turn_start_id(tokenizer: object | None) -> int | None:
    vocab = getattr(tokenizer, "get_vocab", dict)()
    return next((vocab[t] for t in TURN_TOKENS if t in vocab), None)


def _eos_ids(generation_config: object | None) -> set[int]:
    raw = getattr(generation_config, "eos_token_id", None)
    if isinstance(raw, int):
        return {raw}
    return {int(x) for x in raw or () if isinstance(x, int)}


def _suppressor(generation_config: object | None) -> list[Any]:
    """A logits processor for generation_config.suppress_tokens, as transformers applies it."""
    ids = sorted(
        {int(t) for t in getattr(generation_config, "suppress_tokens", None) or ()}
    )
    if not ids:
        return []
    import mlx.core as mx

    blocked = mx.array(ids)

    def suppress(_tokens: Any, logits: Any) -> Any:
        logits[..., blocked] = -float("inf")
        return logits

    return [suppress]


def _check(stop: threading.Event) -> None:
    """Raise in the worker when the caller pressed Ctrl+C."""
    if stop.is_set():
        raise KeyboardInterrupt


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
        self,
        model: Any,
        *,
        model_type: str | None,
        generation_config: object | None,
        turn_start: int | None = None,
        eos: set[int] | None = None,
        worker: ThreadPoolExecutor | None = None,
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
        self.turn_start = turn_start
        # The KV cache of the last prompt up to its final turn opening, and those tokens.
        self._prefix: tuple[list[int], list[Any]] | None = None
        self._prefix_lock = threading.Lock()
        self.eos = _eos_ids(generation_config) | set(eos or ())
        # MLX streams belong to the thread that made them, and the TUI loads in one worker
        # thread and runs each turn in another: every MLX call goes through this one thread.
        self._worker = worker
        self.closed = False

    def _on_worker(self, fn: Any, *args: Any, **kwargs: Any) -> Any:
        """Run fn on the worker. Ctrl+C sets the turn's own stop event (kwargs["stop"])."""
        if self._worker is None:
            return fn(*args, **kwargs)
        job = self._worker.submit(fn, *args, **kwargs)
        try:
            while True:
                try:
                    # A plain result() blocks SIGINT on macOS until the turn ends.
                    return job.result(timeout=0.1)
                except FuturesTimeout:
                    continue
        except KeyboardInterrupt:
            stop = kwargs.get("stop")
            if stop is not None:
                stop.set()
            wait([job], timeout=30)  # the loops stop at the next token or prefill chunk
            raise

    def close(self) -> None:
        """Free the weights and MLX's buffer cache, then stop the worker thread."""

        def free() -> None:
            import mlx.core as mx

            self.model = None
            with self._prefix_lock:
                self._prefix = None
            gc.collect()  # the module tree holds cycles; free the arrays before the cache
            mx.clear_cache()

        self.closed = True
        self._on_worker(free)
        if self._worker is not None:
            self._worker.shutdown(wait=True)
            self._worker = None

    @classmethod
    def load(
        cls, model_path: str, *, model_type: str | None, tokenizer: object | None = None
    ) -> MlxCausalLM:
        from transformers import GenerationConfig

        def load() -> Any:
            from mlx_lm.utils import load_model

            return load_model(mlx_dir(model_path))[0]

        worker = ThreadPoolExecutor(max_workers=1, thread_name_prefix="sophon-mlx")
        try:
            model = worker.submit(load).result()
        except BaseException:
            worker.shutdown(wait=False)
            raise
        try:
            gen = GenerationConfig.from_pretrained(model_path, local_files_only=True)
        except OSError:
            gen = None
        eos = getattr(tokenizer, "eos_token_id", None)
        return cls(
            model,
            model_type=model_type,
            generation_config=gen,
            turn_start=turn_start_id(tokenizer),
            eos={eos} if isinstance(eos, int) else set(),
            worker=worker,
        )

    def _cache_for(self, prompt: list[int]) -> tuple[list[Any], int]:
        """A cache already holding the saved prefix when prompt extends it, and its length."""
        from mlx_lm.models.cache import make_prompt_cache

        with self._prefix_lock:
            saved = self._prefix
        if (
            saved
            and len(saved[0]) < len(prompt)
            and prompt[: len(saved[0])] == saved[0]
        ):
            return copy.deepcopy(saved[1]), len(saved[0])
        return make_prompt_cache(self.model), 0

    def _prefill(
        self, cache: list[Any], prompt: list[int], start: int, stop: threading.Event
    ) -> int:
        """Run the prompt up to its last turn opening into cache and save that as the prefix.

        The next request re-renders everything before that point the same way: the history
        and the latest user or tool message. What follows it (the generation header, an
        empty thought channel) changes, and Gemma's sliding-window caches cannot be trimmed
        back, so the cut has to happen before it.
        """
        import mlx.core as mx

        cut = max((i for i, t in enumerate(prompt) if t == self.turn_start), default=0)
        if cut <= start:
            return start
        for i in range(start, cut, PREFILL_STEP):
            _check(stop)  # nothing saved: the cache is half filled
            self.model(
                mx.array(prompt[i : min(i + PREFILL_STEP, cut)])[None], cache=cache
            )
            mx.eval([c.state for c in cache])
        with self._prefix_lock:
            self._prefix = (prompt[:cut], copy.deepcopy(cache))
        return cut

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
        seed: int | None = None,
        pixel_values: Any = None,
        **_unused: Any,  # attention_mask and token type ids: MLX builds its own masks
    ) -> Any:
        import torch

        if pixel_values is not None:
            raise NotImplementedError(
                "images need the PyTorch engine: set SOPHON_HF_ENGINE=torch"
            )
        prompt = [int(t) for t in input_ids[0].tolist()]
        if self.closed:
            raise RuntimeError("this MLX model was unloaded; load it again")
        out = self._on_worker(
            self._generate, prompt, max_new_tokens=int(max_new_tokens), temperature=temperature,
            top_p=top_p, top_k=top_k, do_sample=do_sample, repetition_penalty=repetition_penalty,
            seed=seed, stop=threading.Event(),
        )  # fmt: skip
        return torch.tensor([prompt + out], dtype=torch.long)

    def _generate(
        self,
        prompt: list[int],
        *,
        max_new_tokens: int,
        temperature: float | None,
        top_p: float | None,
        top_k: int | None,
        do_sample: bool | None,
        repetition_penalty: float | None,
        seed: int | None,
        stop: threading.Event,
    ) -> list[int]:
        if self.model is None:  # queued behind close(); checked before mlx is needed
            raise RuntimeError("this MLX model was unloaded; load it again")
        import mlx.core as mx
        from mlx_lm.sample_utils import make_logits_processors

        if seed is not None:
            mx.random.seed(int(seed))
        args = sampling(
            self.generation_config,
            temperature=temperature,
            top_p=top_p,
            top_k=top_k,
            do_sample=do_sample,
        )
        penalty = repetition_penalty not in (None, 1.0)
        processors = list(_suppressor(self.generation_config))
        if penalty:
            # transformers penalises every token so far, the prompt too: so does this, and it
            # needs the whole prompt in view, so the cached prefix is not used.
            processors += make_logits_processors(
                repetition_penalty=repetition_penalty,
                repetition_context_size=len(prompt) + max_new_tokens,
            )
        with self._prefix_lock:
            before = self._prefix
        finished = False
        try:
            out = self._run(prompt, max_new_tokens, args, processors, penalty, stop)
            finished = not stop.is_set()
            return out
        finally:
            if not finished:
                # The caller drops a cancelled or failed turn, so its prompt will not come
                # back: keep the prefix it replaced, which the next prompt still extends.
                with self._prefix_lock:
                    self._prefix = before

    def _run(
        self,
        prompt: list[int],
        max_new_tokens: int,
        args: dict[str, Any],
        processors: list[Any],
        penalty: bool,
        stop: threading.Event,
    ) -> list[int]:
        import mlx.core as mx
        from mlx_lm.generate import generate_step
        from mlx_lm.models.cache import make_prompt_cache
        from mlx_lm.sample_utils import make_sampler

        if penalty:
            cache, start = make_prompt_cache(self.model), 0
        else:
            cache, start = self._cache_for(prompt)
            start = self._prefill(cache, prompt, start, stop)
        steps = generate_step(
            mx.array(prompt[start:]), self.model, max_tokens=max_new_tokens, sampler=make_sampler(**args),
            logits_processors=processors or None, prompt_cache=cache,
            prompt_progress_callback=lambda _done, _total: _check(stop),
        )  # fmt: skip
        out: list[int] = []
        for token, _logprobs in steps:
            if stop.is_set():
                break
            out.append(int(token.item() if hasattr(token, "item") else token))
            if out[-1] in self.eos:
                break
        return out


def convert(model_path: str, *, bits: int = 4) -> Path:
    """Quantize the HF weights into <model>-mlx-4bit. Written to a .part folder first, so a
    conversion that stops half way never switches the model to MLX."""
    from mlx_lm.convert import convert as mlx_convert

    if not (Path(model_path) / "config.json").is_file():
        # mlx_lm takes anything else for a Hub repo id and downloads it.
        raise FileNotFoundError(
            f"{model_path} is not a local HF model folder (no config.json)"
        )
    target = mlx_dir(model_path)
    if target.exists():
        raise FileExistsError(f"{target} exists; delete it to convert again")
    part = target.with_name(target.name + ".part")
    shutil.rmtree(part, ignore_errors=True)
    try:
        mlx_convert(
            hf_path=str(model_path),
            mlx_path=str(part),
            quantize=True,
            q_bits=bits,
            q_group_size=64,
        )
    except BaseException:
        shutil.rmtree(part, ignore_errors=True)  # several GB of half-written weights
        raise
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
    try:
        print(f"wrote {convert(args.model_path)}")
    except (FileExistsError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 1
    return 0
