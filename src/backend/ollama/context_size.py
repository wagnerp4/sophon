"""Makes Ollama use the context size that a request asks for.

A model that runs on Ollama's MLX engine takes its context size only while it loads. When it is
loaded with another size, the "num_ctx" of a request is ignored without a word. So the model is
unloaded first, and the request loads it again with the right size.
"""

from __future__ import annotations

import json
import threading
import urllib.request
from http.client import HTTPException

_TIMEOUT_S = 10.0
_MAX_REPLY_BYTES = 5_000_000
_lock = threading.Lock()
_unloaded_for: dict[tuple[str, str], int] = {}


def ensure_context(base_url: str, model: str, tokens: int) -> None:
    """Unload the model when it is loaded with another context size than tokens. Never raises: the
    request that follows reports a server that is off. For one size this unloads only once in a
    row, so a server that settles on another size does not load the model again for each message."""
    key = (base_url, model)
    with _lock:
        try:
            loaded = _loaded_context(_call(f"{base_url}/api/ps"), model)
            if loaded is None:
                return
            if loaded == tokens:
                _unloaded_for.pop(key, None)
                return
            if _unloaded_for.get(key) != tokens:
                _call(f"{base_url}/api/generate", {"model": model, "keep_alive": 0})
                _unloaded_for[key] = tokens
        except (OSError, HTTPException, ValueError, RecursionError):
            return


def _loaded_context(shown: object, model: str) -> int | None:
    models = shown.get("models") if isinstance(shown, dict) else None
    for item in models if isinstance(models, list) else ():
        if isinstance(item, dict) and model in (item.get("name"), item.get("model")):
            size = item.get("context_length")
            return size if type(size) is int else None
    return None


def _call(url: str, body: dict[str, object] | None = None) -> object:
    data = None if body is None else json.dumps(body).encode("utf-8")
    request = urllib.request.Request(
        url, data=data, headers={"Content-Type": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=_TIMEOUT_S) as reply:
        return json.loads(reply.read(_MAX_REPLY_BYTES))
