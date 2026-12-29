"""Speech to text for the message box. The page records, the model on this computer writes it down.

A recording is only ever in memory. The model is downloaded when the user says so, not before.
"""

from __future__ import annotations

import shutil
import sys
import threading
from collections.abc import Mapping
from functools import cache
from pathlib import Path
from typing import Any, BinaryIO

from cli.serve.security import (
    RequestRefused,
    check_json_post,
    check_post,
    read_body,
    read_json_body,
)

MAX_SECONDS = 300
_RATE = 16_000
_MAX_AUDIO_BYTES = MAX_SECONDS * _RATE * 2 + _RATE  # half a second more, for rounding
_FREE_AFTER_S = 600.0  # without a recording
_SPARE_DISK_BYTES = 2_000_000_000


class Dictation:
    """The one speech model of the app, for every chat."""

    def __init__(self, engine: Any = None) -> None:
        self._engine = engine
        self._lock = threading.Lock()
        self._loading: threading.Thread | None = None
        self._failed = ""
        self._ready = False
        self._timer: threading.Timer | None = None

    def data(self) -> dict[str, Any]:
        """If the model is there, and how far its download is."""
        from processing.audio.speech.backends import whisper

        with self._lock:
            loading = self._loading is not None
            if not self._ready and not loading:
                self._ready = whisper.model_folder() is not None
            state = "ready" if self._ready else "loading" if loading else "missing"
            failed = self._failed
        done = whisper.downloaded_bytes() if state == "loading" else 0
        return {
            "state": state,
            "done": done,
            "size": whisper.DOWNLOAD_BYTES,
            "error": failed,
        }

    def download(self) -> None:
        """Start to fetch the model, unless it is here or on its way."""
        from processing.audio.speech.backends import whisper

        if self.data()["state"] != "missing":
            return
        with self._lock:
            if self._loading is not None:
                return
            self._failed = ""
            needed = (
                whisper.DOWNLOAD_BYTES - whisper.downloaded_bytes() + _SPARE_DISK_BYTES
            )
            if shutil.disk_usage(Path.home()).free < needed:
                self._failed = (
                    f"There is not enough free space. It needs {needed / 1e9:.1f} GB."
                )
                return
            self._loading = threading.Thread(
                target=self._fetch, name="sophon-speech-model", daemon=True
            )
            self._loading.start()

    def _fetch(self) -> None:
        from processing.audio.speech.backends import whisper

        failed = ""
        try:
            whisper.download_model()
        except Exception as exc:  # noqa: BLE001 - the hub raises many kinds; the page shows it
            print(
                f"(serve: speech model: {type(exc).__name__}: {exc})",
                file=sys.stderr,
                flush=True,
            )
            failed = "The download did not work. Check the connection and try again; it goes on where it stopped."
        with self._lock:
            self._loading = None
            self._failed = failed

    def prepare(self) -> None:
        """Load the model while the user still speaks."""
        if self.data()["state"] == "ready":
            threading.Thread(
                target=self._warm, name="sophon-speech-load", daemon=True
            ).start()

    def _warm(self) -> None:
        try:
            self._whisper().load()
        except Exception as exc:  # noqa: BLE001 - the recording that follows tells the user
            print(
                f"(serve: speech model: {type(exc).__name__}: {exc})",
                file=sys.stderr,
                flush=True,
            )
        self._free_later()

    def _whisper(self) -> Any:
        from processing.audio.speech.backends.whisper import WhisperStt

        with self._lock:
            if self._engine is None:
                self._engine = WhisperStt()
            return self._engine

    def write_down(self, pcm: bytes) -> str:
        """The words in 16-bit mono sound at 16 kHz, or "" when nobody spoke."""
        import numpy as np

        if self.data()["state"] != "ready":
            raise RequestRefused(409, "the speech model is not on this computer yet")
        wave = (
            np.frombuffer(pcm[: len(pcm) // 2 * 2], dtype="<i2").astype(np.float32)
            / 32768
        )
        if not _has_sound(wave):
            return ""  # the model would make words up
        try:
            text = self._whisper().transcribe((wave, _RATE), None).text
            # A hum comes out as ".".
            return text if any(c.isalnum() for c in text) else ""
        except Exception as exc:  # a full graphics memory, a damaged model: many kinds
            print(
                f"(serve: dictation: {type(exc).__name__}: {exc})",
                file=sys.stderr,
                flush=True,
            )
            with self._lock:
                self._ready = False  # look again: its folder may have been deleted
            raise RequestRefused(
                500, "the recording could not be written down"
            ) from exc
        finally:
            self._free_later()

    def _free_later(self) -> None:
        with self._lock:
            if self._timer is not None:
                self._timer.cancel()
            self._timer = threading.Timer(_FREE_AFTER_S, self._whisper_unload)
            self._timer.daemon = True
            self._timer.start()

    def _whisper_unload(self) -> None:
        if self._engine is not None:
            self._engine.unload()

    def answer(
        self,
        method: str,
        action: list[str],
        headers: Mapping[str, str],
        rfile: BinaryIO,
        port: int,
    ) -> dict[str, Any]:
        """The routes below /api/dictation. Raises RequestRefused."""
        if action == ["audio"]:
            if method != "POST":
                raise RequestRefused(405, "method not allowed")
            check_post(headers, port, "application/octet-stream")
            return {
                "text": self.write_down(read_body(rfile, headers, cap=_MAX_AUDIO_BYTES))
            }
        if action:
            raise RequestRefused(404, "no such route")
        if method == "POST":
            check_json_post(headers, port)
            wanted = read_json_body(rfile, headers).get("do")
            if wanted == "download":
                self.download()
            elif wanted == "prepare":
                self.prepare()
            else:
                raise RequestRefused(400, "do must be download or prepare")
        elif method != "GET":
            raise RequestRefused(405, "method not allowed")
        return self.data()


@cache
def shared_dictation() -> Dictation:
    """One for the whole program: a change of the project must not load the model twice."""
    return Dictation()


def _has_sound(wave: Any) -> bool:
    """If any tenth of a second is louder than a quiet room."""
    import numpy as np

    from processing.audio.speech.capture import quiet_rms_threshold

    step = _RATE // 10
    if len(wave) < step:
        return False
    parts = wave[: len(wave) // step * step].reshape(-1, step)
    return bool(np.sqrt((parts**2).mean(axis=1)).max() >= quiet_rms_threshold())
