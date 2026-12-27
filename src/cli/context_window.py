"""How many tokens the model of a chat can see at once: the number the views compare use with."""

from __future__ import annotations

from typing import Any


def context_window(state: Any) -> tuple[int, bool]:
    """The size, and whether it is known. Not known: the server has not said, so it is the size that
    Sophon assumes. Asks a local Ollama what it loaded, so do not call it for every token."""
    from backend.energy.regime import ensure_energy
    from backend.model_tuning import tuning_of
    from cli.chat import _context_length_for

    assumed = _context_length_for(state)
    if (
        tuning_of(state).context_tokens
        or getattr(getattr(state, "stats", None), "max_position_embeddings", None)
        == assumed
    ):
        return assumed, True
    if state.backend_id == "ollama" and ensure_energy(state).regime != "api":
        from backend.ollama.context_size import loaded_context

        loaded = loaded_context(str(state.server_model or ""))
        if loaded:
            return loaded, True
    return assumed, False
