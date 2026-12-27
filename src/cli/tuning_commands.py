"""`/context` and `/thinking`: how much context the model gets and how hard it thinks.

The terminal and the chat window share these functions. A choice belongs to one model: another
model has its own, and coming back to the first one finds its choice again.
"""

from __future__ import annotations

import re
from dataclasses import replace
from typing import Any

from backend.model_tuning import Abilities, Tuning, abilities, model_id, tuning_of

DEFAULT = "default"


def tuning_options(state: Any) -> dict[str, Any]:
    """What can be chosen for the model of now, with what is chosen."""
    model = model_id(state)
    offered = _offered(state)
    keep_offered(state, model, offered)
    chosen = tuning_of(state)
    reasoning = [DEFAULT, *offered.reasoning] if offered.reasoning else []
    sizes = offered.context_choices()
    return {
        "context": [
            {
                "name": DEFAULT if size is None else str(size),
                "tokens": size,
                "current": size == chosen.context_tokens,
            }
            for size in ((None, *sizes) if sizes else ())
        ],
        "reasoning": [
            {"name": name, "current": name == (chosen.reasoning or DEFAULT)}
            for name in reasoning
        ],
        "default_reasoning": offered.default_reasoning,
    }


def set_context(state: Any, text: str) -> str:
    """Give the model this much context from the next message on. Returns what to tell the user.
    Raises ValueError, and changes nothing, for a size the model does not take."""
    from backend.model_tuning import MIN_CONTEXT

    size = None if text.strip().lower() == DEFAULT else _tokens(text)
    limit = _offered(state).max_context
    if size is not None and limit is None:
        raise ValueError("the context size of this model cannot be set from Sophon")
    if size is not None and not MIN_CONTEXT <= size <= limit:
        raise ValueError(
            f"this model takes {short_tokens(MIN_CONTEXT)} to {short_tokens(limit)} tokens"
        )
    _keep(state, replace(tuning_of(state), context_tokens=size))
    if size is None:
        return "The model server decides the context size again."
    return f"The context is now {short_tokens(size)} tokens. A larger one needs more memory."


def set_reasoning(state: Any, text: str) -> str:
    """Set how hard the model thinks from the next message on. As set_context."""
    levels, name = _offered(state).reasoning, text.strip().lower()
    if name != DEFAULT and not levels:
        raise ValueError("this model has no thinking levels to choose from")
    if name != DEFAULT and name not in levels:
        raise ValueError(f"this model offers: {', '.join((DEFAULT, *levels))}")
    _keep(state, replace(tuning_of(state), reasoning="" if name == DEFAULT else name))
    return f"Thinking is now: {name}."


def keep_offered(state: Any, model: str, offered: Abilities) -> None:
    """Drop a choice for this model that it does not offer any more, such as one from an old file.
    model: the one that offered belongs to; the chat can have changed to another since."""
    from cli.session_io import session_io

    chosen = state.tuning.get(model)
    if chosen is None or offered.allowed(chosen) == chosen:
        return
    state.tuning = {**state.tuning, model: offered.allowed(chosen)}
    session_io(state).emit(
        f"{model.partition(':')[2]} no longer offers the context size or thinking chosen for it, "
        "so its default applies."
    )


def short_tokens(count: int) -> str:
    return f"{count // 1024}k" if count % 1024 == 0 else f"{count:,}"


def _offered(state: Any) -> Abilities:
    return abilities(str(state.backend_id), str(state.server_model or ""))


def _keep(state: Any, chosen: Tuning) -> None:
    kept = dict(state.tuning)
    kept[model_id(state)] = chosen
    state.tuning = kept


def _tokens(text: str) -> int:
    match = re.fullmatch(r"([0-9]{1,8})\s*(k?)", text.strip().lower())
    if match is None:
        raise ValueError("give a number of tokens, such as 32k or 32768, or default")
    return int(match[1]) * (1024 if match[2] else 1)


def handle_context(state: Any, arg: str) -> bool:
    options = tuning_options(state)["context"]
    names = [
        DEFAULT if item["tokens"] is None else short_tokens(item["tokens"])
        for item in options
    ]
    chosen = tuning_of(state).context_tokens
    now = DEFAULT if chosen is None else short_tokens(chosen)
    return _handle(state, arg, set_context, "context", now, names)


def handle_thinking(state: Any, arg: str) -> bool:
    options = tuning_options(state)
    names = [item["name"] for item in options["reasoning"]]
    now = tuning_of(state).reasoning or DEFAULT
    if now == DEFAULT and options["default_reasoning"]:
        now = f"{DEFAULT} ({options['default_reasoning']})"
    return _handle(state, arg, set_reasoning, "thinking", now, names)


def _handle(
    state: Any, arg: str, change: Any, what: str, now: str, names: list[str]
) -> bool:
    """Show the choices without an argument, else make the choice. Keeps the chat running."""
    from cli.session_io import session_io

    say = session_io(state).emit
    if arg.strip():
        try:
            say(change(state, arg))
        except ValueError as exc:
            say(str(exc))
    elif names:
        say(f"{what}: {now}. Choices: {', '.join(names)}")
    else:
        say(f"{what}: {now}. This model and server offer no choice here.")
    return False
