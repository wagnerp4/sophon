"""The per-request timeout of one model call in task mode, bounded by the run's remaining budget.

A task run (`sophon-cli run`, an eval attempt, the Terminal-Bench adapter) has one wall-clock
budget. UsageMeter (eval.agent.metrics) knows what is left before each call, plans the request
timeout, and passes it down through request_timeout_scope(). complete_chat_turn reads it and hands
it to the server backend. Outside task mode nothing is scoped, so each backend resolves its own
timeout exactly as before.

Precedence for a server backend in task mode:
    request timeout = min(upper bound, remaining budget minus the margin)
The upper bound is the backend's env override (SOPHON_LM_STUDIO_TIMEOUT_S and its siblings), or
its 600 s default when no override is set. A backend with no request timeout (in-process HF) gets
no per-request timeout; the run still refuses to start a call the budget cannot fit.
"""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

# A call is not started when less than this is left after the margin (configurable per run).
DEFAULT_MIN_REQUEST_S = 60.0
# Kept back from the budget for the final write and the report after the last call.
DEFAULT_BUDGET_MARGIN_S = 30.0
# What a server backend uses for one request when no env override is set (backend/*/backend.py).
BACKEND_DEFAULT_TIMEOUT_S = 600.0

# The env override of each server backend's per-request timeout.
_TIMEOUT_ENV = {
    "lmstudio": "SOPHON_LM_STUDIO_TIMEOUT_S",
    "ollama": "OLLAMA_CHAT_TIMEOUT_S",
    "openai": "SOPHON_OPENAI_TIMEOUT_S",
    "anthropic": "SOPHON_ANTHROPIC_TIMEOUT_S",
    "google": "SOPHON_GEMINI_TIMEOUT_S",
}

_request_timeout: ContextVar[float | None] = ContextVar(
    "sophon_request_timeout", default=None
)


def backend_request_cap(
    backend_id: str, configured_s: float | None = None
) -> float | None:
    """The upper bound on one request to backend_id: the smallest of the backend's env override
    and the configured cap (the run's --request-timeout-s). With neither, the 600 s default.

    None for a backend with no request timeout (in-process HF), which a budget cannot cut.
    """
    env_name = _TIMEOUT_ENV.get(backend_id)
    if env_name is None:
        return None
    raw = os.environ.get(env_name, "").strip()
    bounds = [
        value
        for value in (float(raw) if raw else None, configured_s)
        if value is not None
    ]
    return min(bounds) if bounds else BACKEND_DEFAULT_TIMEOUT_S


def budgeted_timeout(
    backend_id: str, usable_s: float, configured_s: float | None = None
) -> float | None:
    """The request timeout for one call: the backend's cap, shortened to the usable budget."""
    cap = backend_request_cap(backend_id, configured_s)
    return None if cap is None else min(cap, usable_s)


@contextmanager
def request_timeout_scope(timeout_s: float | None) -> Iterator[None]:
    """Set the request timeout for the model calls made inside the block. None means the default."""
    token = _request_timeout.set(timeout_s)
    try:
        yield
    finally:
        _request_timeout.reset(token)


def current_request_timeout_s() -> float | None:
    """The request timeout set by the enclosing request_timeout_scope, or None."""
    return _request_timeout.get()
