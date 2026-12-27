"""How much context a server model gets and how hard it thinks: what each model offers, and what
the user chose for it.

Without a choice nothing is sent, so the server's own default applies, as before.
"""

from __future__ import annotations

import json
import urllib.request
from dataclasses import dataclass
from http.client import HTTPException
from typing import Any

OFF, ON = "off", "on"
LEVELS = ("minimal", "low", "medium", "high", "xhigh", "max")
MIN_CONTEXT = 2048
MAX_CONTEXT = 2**21
_CONTEXT_STEPS = tuple(2**power for power in range(12, 21))  # 4k to 1M
_SHOW_TIMEOUT_S = 5.0
_MAX_SHOW_BYTES = 50_000_000


@dataclass(frozen=True)
class Tuning:
    """What the user chose for one model. None and "" mean the server's default."""

    context_tokens: int | None = None
    reasoning: str = ""

    def request_args(self) -> dict[str, Any]:
        """The arguments of server_chat_complete that carry these choices."""
        args: dict[str, Any] = {}
        if self.context_tokens:
            args["context_tokens"] = self.context_tokens
        if self.reasoning:
            args["reasoning"] = self.reasoning
        return args


@dataclass(frozen=True)
class Abilities:
    """What a model lets the user choose. Empty: nothing, or the server did not say."""

    max_context: int | None = None
    reasoning: tuple[str, ...] = ()
    default_reasoning: str = ""
    answered: bool = True  # False: the server could not be asked, so this says nothing

    def allowed(self, chosen: Tuning) -> Tuning:
        """The choice without what this model does not offer (any more)."""
        if not self.answered:
            return chosen
        size, limit = chosen.context_tokens, self.max_context
        return Tuning(
            size if size and limit and MIN_CONTEXT <= size <= limit else None,
            chosen.reasoning if chosen.reasoning in self.reasoning else "",
        )

    def context_choices(self) -> tuple[int, ...]:
        if self.max_context is None:
            return ()
        steps = [step for step in _CONTEXT_STEPS if step < self.max_context]
        return (*steps, self.max_context)


def tuning_of(state: object) -> Tuning:
    """What was chosen for the model that the chat uses now."""
    kept = getattr(state, "tuning", None)
    found = kept.get(model_id(state)) if isinstance(kept, dict) else None
    return found if isinstance(found, Tuning) else Tuning()


def model_id(state: object) -> str:
    return f"{getattr(state, 'backend_id', '')}:{getattr(state, 'server_model', None) or ''}"


def parse_tuning(value: object) -> Tuning:
    """A choice read from a file. What is not valid counts as not chosen; never raises."""
    if not isinstance(value, dict):
        return Tuning()
    context, reasoning = value.get("context_tokens"), value.get("reasoning")
    if type(context) is not int or not MIN_CONTEXT <= context <= MAX_CONTEXT:
        context = None
    if not isinstance(reasoning, str) or reasoning not in (OFF, ON, *LEVELS):
        reasoning = ""
    return Tuning(context, reasoning)


def abilities(backend: str, model: str) -> Abilities:
    """What this model offers. Never raises: a server that is off or odd offers nothing."""
    if backend == "ollama" and model:
        try:
            return _ollama_abilities(_ollama_show(model))
        except (OSError, HTTPException, ValueError, RecursionError):
            return Abilities(answered=False)
    if backend == "openai":
        from backend.openai.backend import uses_max_completion_tokens

        fixed = ("-chat", "-pro")  # they take no level, or only one
        if uses_max_completion_tokens(model) and not any(
            part in model for part in fixed
        ):
            return Abilities(
                reasoning=("low", "medium", "high"), default_reasoning="medium"
            )
    return Abilities()


def _ollama_show(model: str) -> object:
    from backend.ollama.backend import ollama_base_url

    request = urllib.request.Request(
        f"{ollama_base_url()}/api/show",
        data=json.dumps({"model": model}).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    with urllib.request.urlopen(request, timeout=_SHOW_TIMEOUT_S) as reply:
        return json.loads(reply.read(_MAX_SHOW_BYTES))


def _ollama_abilities(shown: object) -> Abilities:
    if not isinstance(shown, dict):
        return Abilities()
    info = shown.get("model_info")
    limits = [
        value
        for key, value in (info.items() if isinstance(info, dict) else ())
        if key.endswith(".context_length") and type(value) is int
    ]
    limit = min(limits[0], MAX_CONTEXT) if limits else 0
    levels, default = _ollama_thinking(shown)
    return Abilities(limit if limit >= MIN_CONTEXT else None, levels, default)


def _ollama_thinking(shown: dict[str, Any]) -> tuple[tuple[str, ...], str]:
    """The model's thinking values as names. Ollama sends true, false and names of levels. A server
    too old to list them still says whether the model thinks; then it can be on or off."""
    thinking = shown.get("thinking")
    if isinstance(thinking, dict) and isinstance(thinking.get("values"), list):
        offered = [_thinking_name(value) for value in thinking["values"]]
        names = tuple(name for name in (OFF, ON, *LEVELS) if name in offered)
        default = _thinking_name(thinking.get("default"))
        return (
            (names, default if default in names else "") if len(names) > 1 else ((), "")
        )
    capabilities = shown.get("capabilities")
    if isinstance(capabilities, list) and "thinking" in capabilities:
        return (OFF, ON), ON
    return (), ""


def _thinking_name(value: object) -> str:
    if value is True:
        return ON
    if value is False or value == "none":
        return OFF
    return value if isinstance(value, str) else ""


def ollama_think(reasoning: str) -> bool | str:
    """The "think" field of an Ollama request."""
    return {OFF: False, ON: True}.get(reasoning, reasoning)
