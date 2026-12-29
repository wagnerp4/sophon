"""Whisper on this computer: speech to text in about a hundred languages, which it tells apart."""

from __future__ import annotations

import shutil
import threading
from pathlib import Path

import numpy as np

from processing.audio.speech.types import SttResult

MODEL = "openai/whisper-large-v3-turbo"
REVISION = "41f01f3fe87f28c78e2fbf8b568835947dd65ed9"
FILES = (
    "added_tokens.json",
    "config.json",
    "generation_config.json",
    "merges.txt",
    "model.safetensors",
    "normalizer.json",
    "preprocessor_config.json",
    "special_tokens_map.json",
    "tokenizer.json",
    "tokenizer_config.json",
    "vocab.json",
)
DOWNLOAD_BYTES = 1_622_000_000
RATE = 16_000
_WINDOW_S = 30  # what the model hears at once


def model_folder() -> Path | None:
    """Where the model lies, or None when it is not here, or not completely."""
    from huggingface_hub import snapshot_download
    from huggingface_hub.errors import LocalEntryNotFoundError

    try:
        folder = Path(
            snapshot_download(
                MODEL,
                revision=REVISION,
                allow_patterns=list(FILES),
                local_files_only=True,
            )
        )
    except (LocalEntryNotFoundError, OSError, ValueError):
        return None
    # The hub does not look: a download that was stopped, or failed at one file, leaves the others.
    return folder if all((folder / name).is_file() for name in FILES) else None


def download_model() -> None:
    """Get the model from Hugging Face, or the rest of it. Raises when it is not all here then."""
    from huggingface_hub import snapshot_download

    snapshot_download(MODEL, revision=REVISION, allow_patterns=list(FILES))
    # Without a connection the hub is content with what is here.
    if model_folder() is None:
        raise OSError("the speech model is not complete")


def free_bytes() -> int:
    """The free space where the model goes."""
    from huggingface_hub.constants import HF_HUB_CACHE

    folder = Path(HF_HUB_CACHE).absolute()
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    return shutil.disk_usage(folder).free


def downloaded_bytes() -> int:
    """How much of it is on the disk, also of a download that is not done."""
    from huggingface_hub.constants import HF_HUB_CACHE

    blobs = Path(HF_HUB_CACHE) / f"models--{MODEL.replace('/', '--')}" / "blobs"
    total = 0
    try:
        for path in blobs.iterdir():
            total += path.stat().st_size
    except OSError:
        pass  # none yet, or a part was just renamed
    return min(total, DOWNLOAD_BYTES)


class WhisperStt:
    """Loads on first use and stays until unload. One recording at a time."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._parts: tuple | None = None

    def load(self) -> None:
        with self._lock:
            self._loaded()

    def unload(self) -> None:
        """Give the memory back, about 3 GB."""
        import gc

        import torch

        with self._lock:
            if self._parts is None:
                return
            self._parts = None
            gc.collect()
            if torch.backends.mps.is_available():
                torch.mps.empty_cache()
            elif torch.cuda.is_available():
                torch.cuda.empty_cache()

    def transcribe(
        self, audio: tuple[np.ndarray, int], language: str | None = None
    ) -> SttResult:
        """The words of a recording at 16 kHz. language: a code such as de; None finds it out."""
        wave, rate = audio
        if rate != RATE:
            raise ValueError(f"Whisper needs {RATE} samples in a second")
        with self._lock:
            model, processor = self._loaded()
            long = len(wave) > _WINDOW_S * RATE
            more = {"truncation": False, "padding": "longest"} if long else {}
            heard = processor(
                wave,
                sampling_rate=RATE,
                return_tensors="pt",
                return_attention_mask=True,
                **more,
            )
            tokens = model.generate(
                heard.input_features.to(model.device, model.dtype),
                attention_mask=heard.attention_mask.to(model.device),
                task="transcribe",
                language=language,
                return_timestamps=long,
            )
            text = processor.batch_decode(tokens, skip_special_tokens=True)[0]
        return SttResult(text.strip(), language)

    def _loaded(self) -> tuple:
        if self._parts is None:
            import torch
            from transformers import WhisperForConditionalGeneration, WhisperProcessor

            folder = model_folder()
            if folder is None:
                raise FileNotFoundError(f"{MODEL} is not on this computer")
            device = "mps" if torch.backends.mps.is_available() else "cuda" if torch.cuda.is_available() else "cpu"  # fmt: skip
            dtype = torch.float32 if device == "cpu" else torch.float16
            model = WhisperForConditionalGeneration.from_pretrained(
                folder, dtype=dtype, local_files_only=True, use_safetensors=True
            )
            processor = WhisperProcessor.from_pretrained(folder, local_files_only=True)
            self._parts = (model.to(device).eval(), processor)
        return self._parts
