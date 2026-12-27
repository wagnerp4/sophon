"""How many tokens the model of a chat can see at once: the number the views compare use with."""

from __future__ import annotations

from typing import Any


def context_window(state: Any) -> tuple[int, bool]:
    """The size, and whether it is known. Not known: the server has not said, or is one that does
    not say, so it is the size Sophon assumes. This can ask a local Ollama, for a second at most."""
    from backend.energy.regime import ensure_energy
    from backend.model_tuning import tuning_of
    from backend.ollama.context_size import loaded_context, settled_context
    from cli.chat import _context_length_for

    assumed = _context_length_for(state)
    model = str(getattr(state, "server_model", None) or "")
    ollama = state.backend_id == "ollama" and ensure_energy(state).regime != "api"
    if tuning_of(state).context_tokens:
        return (settled_context(model, assumed) if ollama else assumed), True
    if getattr(getattr(state, "stats", None), "max_position_embeddings", None):
        return assumed, True
    loaded = loaded_context(model) if ollama else None
    return (loaded, True) if loaded else (assumed, False)
