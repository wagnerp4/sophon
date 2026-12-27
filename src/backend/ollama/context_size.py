"""Makes Ollama use the context size that a request asks for.

A model that runs on Ollama's MLX engine takes its context size only while it loads. When it is
loaded with another size, the "num_ctx" of a request is ignored without a word. So the model is
unloaded first, and the request loads it again with the right size.
"""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from collections import defaultdict
from http.client import HTTPException

from backend.cancellable import raise_if_cancelled, read_response

_TIMEOUT_S = 3.0
_SHOW_WAIT_S = 1.0
_UNLOAD_WAIT_S = 5.0
_POLL_S = 0.05
_FAILURES = (OSError, HTTPException, ValueError, RecursionError)
_locks: defaultdict[tuple[str, str], threading.Lock] = defaultdict(threading.Lock)
# The size a server chose itself for a size it was asked for, and how often: (asked, chosen, times).
# A server that does so must not load the model again for every message. Once can also be another
# program that loaded the model in between.
_settled: dict[tuple[str, str], tuple[int, int, int]] = {}
_SURE = 2


def ensure_context(base_url: str, model: str, tokens: int) -> bool:
    """Unload the model when it is loaded with another context size than tokens. True: it was
    unloaded, and note_loaded must follow the request. Raises only RequestCancelled, after a stop:
    the request that follows reports a server that is off."""
    key = (base_url, model)
    lock = _locks[key]
    while not lock.acquire(timeout=_POLL_S):
        raise_if_cancelled()
    try:
        try:
            loaded = _loaded_context(base_url, model)
            if loaded in (None, tokens) or _settled.get(key) == (tokens, loaded, _SURE):
                return False
            _call(f"{base_url}/api/generate", {"model": model, "keep_alive": 0})
            deadline = time.monotonic() + _UNLOAD_WAIT_S
            while _loaded_context(base_url, model) == loaded:
                if time.monotonic() > deadline:
                    return False  # another chat still uses it; the next message tries again
                raise_if_cancelled()
                time.sleep(_POLL_S)
        except _FAILURES:
            return False
    finally:
        lock.release()
    return True


def note_loaded(base_url: str, model: str, tokens: int) -> None:
    """After a request that loaded the model again: remember when the server chose another size."""
    key = (base_url, model)
    try:
        loaded = _loaded_context(base_url, model)
    except _FAILURES:
        return
    if loaded is None or loaded == tokens:
        _settled.pop(key, None)
    else:
        asked, chosen, times = _settled.get(key, (0, 0, 0))
        again = (asked, chosen) == (tokens, loaded)
        _settled[key] = (tokens, loaded, min(times + 1, _SURE) if again else 1)


def loaded_context(model: str) -> int | None:
    """The size the model is loaded with now. None: it is not loaded, or the server does not say
    within a second. This is only for showing, so nobody should wait for a server that hangs."""
    from backend.ollama.backend import ollama_base_url

    found: list[int | None] = []

    def ask() -> None:
        try:
            found.append(_loaded_context(ollama_base_url(), model))
        except _FAILURES:
            pass

    worker = threading.Thread(target=ask, name="sophon-loaded-context", daemon=True)
    worker.start()
    worker.join(_SHOW_WAIT_S)
    return found[0] if found else None


def settled_context(model: str, tokens: int) -> int:
    """The size the server really used when it was last asked for tokens."""
    from backend.ollama.backend import ollama_base_url

    asked, chosen, _ = _settled.get((ollama_base_url(), model), (0, 0, 0))
    return chosen if asked == tokens else tokens


def _loaded_context(base_url: str, model: str) -> int | None:
    shown = _call(f"{base_url}/api/ps")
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
    return json.loads(read_response(request, timeout_s=_TIMEOUT_S))
