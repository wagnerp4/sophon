"""Whether a model on a local server takes images. Ollama and LM Studio both say so when asked."""

from __future__ import annotations

import json
import threading
import urllib.request
from http.client import HTTPException

_TIMEOUT_S = 3.0
_MAX_BYTES = 10_000_000
# An answer holds for the run: a model does not change.
_SAID: dict[tuple[str, str], bool] = {}
_LOCK = threading.Lock()


def server_takes_images(backend: str, model: str) -> bool:
    """False also when the server does not say or cannot be asked. Never raises."""
    if not model:
        return False
    with _LOCK:
        known = _SAID.get((backend, model))
    if known is not None:
        return known
    try:
        said = _ask(backend, model)
    except (OSError, HTTPException, ValueError, RecursionError):
        return False  # asked again next time
    with _LOCK:
        _SAID[backend, model] = said
    return said


def _ask(backend: str, model: str) -> bool:
    if backend == "ollama":
        from backend.model_tuning import _ollama_show

        shown = _ollama_show(model)
        can = shown.get("capabilities") if isinstance(shown, dict) else None
        return isinstance(can, list) and "vision" in can
    if backend == "lmstudio":
        from backend.lmstudio.backend import lmstudio_api_key, lmstudio_base_url

        url = lmstudio_base_url().rstrip("/").removesuffix("/v1") + "/api/v0/models"
        key = lmstudio_api_key()
        request = urllib.request.Request(url, headers={"Authorization": f"Bearer {key}"} if key else {})  # fmt: skip
        with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as reply:
            listed = json.loads(reply.read(_MAX_BYTES))
        rows = listed.get("data") if isinstance(listed, dict) else None
        for row in rows if isinstance(rows, list) else []:
            if isinstance(row, dict) and row.get("id") == model:
                return row.get("type") == "vlm"
        raise ValueError("the server does not list this model")
    return False
