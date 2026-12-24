"""Per-route switch for a model's reasoning (thinking) mode, sent as chat template arguments.

Nemotron-3-Nano 4B and other templates that support thinking read an `enable_thinking` argument
when the chat template is rendered. An OpenAI-compatible server that renders the template with
the request's `chat_template_kwargs` (llama.cpp, vLLM) passes it through. The switch is off by
default: with the variable unset, the request is sent exactly as before.
See docs/reference/reasoning-control.md for what each server supports.
"""

from __future__ import annotations

import os

_ON = frozenset({"on", "1", "true", "yes"})
_OFF = frozenset({"off", "0", "false", "no"})
_UNSET = frozenset({"", "default"})


def reasoning_template_kwargs(route: str) -> dict[str, bool] | None:
    """The chat template arguments for one route, or None when the variable is unset ("default").
    SOPHON_<ROUTE>_REASONING=on or off sets enable_thinking. Any other value is refused."""
    token = str(route or "").strip().lower()
    key = f"SOPHON_{token.upper()}_REASONING"
    raw = os.environ.get(key, "").strip().lower()
    if raw in _UNSET:
        return None
    if raw in _ON:
        return {"enable_thinking": True}
    if raw in _OFF:
        return {"enable_thinking": False}
    raise ValueError(f"{key} must be on, off or default, not {raw!r}")
