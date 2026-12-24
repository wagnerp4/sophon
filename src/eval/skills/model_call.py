"""One completion on a named model, through the same energy gate and ledger as the chat.

The writer and the verifier are ordinary model calls. They use complete_chat_turn with their own
energy purpose, so an API call lands in data/energy/spend.jsonl under "skill-writer" or
"skill-verifier", and a cap stops it the same way it stops a chat turn.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from eval.agent.tools import AttemptState, SamplingParams

_ENERGY_STOP = "energy"


@dataclass(frozen=True)
class ModelRef:
    """A backend and a model name, written as backend:model in configuration."""

    backend_id: str
    model: str

    def label(self) -> str:
        return f"{self.backend_id}:{self.model}"


@dataclass(frozen=True)
class ModelReply:
    text: str
    input_tokens: int
    output_tokens: int
    blocked: bool


CompleteFn = Callable[[ModelRef, list[dict[str, object]], str], ModelReply]


def parse_model_ref(raw: str | None) -> ModelRef | None:
    """'backend:model' to a ModelRef. The model may itself contain colons; the backend may not."""
    text = str(raw or "").strip()
    backend, sep, model = text.partition(":")
    backend = backend.strip().lower()
    model = model.strip()
    if not sep or not backend or not model:
        return None
    return ModelRef(backend, model)


def complete_with_model(
    ref: ModelRef,
    messages: list[dict[str, object]],
    *,
    purpose: str,
    project_root: Path,
    max_new_tokens: int = 2048,
) -> ModelReply:
    """One completion with no tools. Raises whatever the backend raises; the caller decides."""
    from cli.agent_runtime import complete_chat_turn

    state = AttemptState(
        backend_id=ref.backend_id,
        server_model=ref.model,
        params=SamplingParams(max_new_tokens, 0.2, 1.0),
        project_root=project_root,
        tool_max_rounds=1,
    )
    state._energy_purpose = purpose  # read by complete_chat_turn for the ledger row
    result = complete_chat_turn(state, messages, None)
    return ModelReply(
        text=str(getattr(result, "text", "") or ""),
        input_tokens=int(getattr(result, "prompt_tokens", 0) or 0),
        output_tokens=int(getattr(result, "completion_tokens", 0) or 0),
        blocked=str(getattr(result, "finish_reason", "") or "") == _ENERGY_STOP,
    )
