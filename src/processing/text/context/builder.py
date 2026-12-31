from __future__ import annotations

import os
from typing import Iterable, TYPE_CHECKING

from ..retrieval.types import RetrievalResult

from .compact import restate_block
from .types import ContextBuildResult, Message

if TYPE_CHECKING:
    from ..memory.budget import MemoryPack

_DEFAULT_RETRIEVAL_HEADER = "Retrieved context (use only if relevant):"
_DEFAULT_MEMORY_HEADER = "Earlier conversation summary:"

STABLE_PREFIX_ENV = "SOPHON_STABLE_PREFIX"


def _chunk_to_text(chunk: dict, max_chars: int) -> str:
    text = chunk.get("text") or chunk.get("content") or chunk.get("value") or ""
    text_s = str(text).strip()
    if max_chars > 0 and len(text_s) > max_chars:
        text_s = text_s[: max_chars - 1].rstrip() + "\u2026"
    src = chunk.get("id") or chunk.get("source") or chunk.get("uri") or ""
    if src:
        return f"[{src}] {text_s}"
    return text_s


def render_retrieval_block(
    result: RetrievalResult | None,
    *,
    max_chunks: int = 5,
    max_chars_per_chunk: int = 800,
    header: str = _DEFAULT_RETRIEVAL_HEADER,
) -> str | None:
    """Format retrieval hits into a single block. Returns None when there is nothing useful to inject."""
    if result is None:
        return None
    chunks = list(result.chunks) if result.chunks else []
    if not chunks:
        return None
    selected = chunks[: max_chunks if max_chunks > 0 else len(chunks)]
    lines = [header]
    for i, chunk in enumerate(selected, start=1):
        lines.append(f"{i}. {_chunk_to_text(chunk, max_chars_per_chunk)}")
    return "\n".join(lines).strip()


def render_memory_block(
    turns: Iterable[dict | object],
    *,
    max_turns: int = 6,
    header: str = _DEFAULT_MEMORY_HEADER,
) -> str | None:
    """Render the trailing N turns (oldest first) as a compact text block."""
    materialized: list[tuple[str, str]] = []
    for turn in turns:
        role = getattr(turn, "role", None)
        content = getattr(turn, "content", None)
        if role is None and isinstance(turn, dict):
            role = turn.get("role")
            content = turn.get("content")
        if not role or content is None:
            continue
        materialized.append((str(role), str(content)))
    if not materialized:
        return None
    selected = materialized[-max_turns:] if max_turns > 0 else materialized
    lines = [header]
    for role, content in selected:
        lines.append(f"- {role}: {content.strip()}")
    return "\n".join(lines).strip()


def render_memory_pack(pack: "MemoryPack | None") -> str | None:
    """Render a budgeted five-tier memory pack into one system block."""
    if pack is None or pack.is_empty():
        return None
    lines = ["Memory (persisted across sessions; verify before acting):"]
    for section in pack.sections:
        if not section.lines:
            continue
        lines.append(f"{section.header}:")
        for item in section.lines:
            lines.append(f"- {item}")
    if pack.total_dropped > 0:
        lines.append(f"(memory: {pack.total_dropped} entr(y/ies) dropped for budget)")
    return "\n".join(lines).strip()


def stable_prefix_from_env() -> bool:
    """Stable prefix is on unless SOPHON_STABLE_PREFIX is 0, false, off or no."""
    raw = os.environ.get(STABLE_PREFIX_ENV, "").strip().lower()
    return raw not in {"0", "false", "off", "no"}


def _last_user_index(messages: list[Message]) -> int | None:
    for index in range(len(messages) - 1, -1, -1):
        if messages[index].get("role") == "user":
            return index
    return None


def _prepend_to_user_turn(message: Message, text: str) -> Message:
    """Copy of a user message with per-turn text placed before what the user wrote."""
    out = dict(message)
    content = message.get("content")
    if isinstance(content, list):
        out["content"] = [{"type": "text", "text": text}, *content]
    elif content:
        out["content"] = f"{text}\n\n{content}"
    else:
        out["content"] = text
    return out


def build_messages_for_model(
    base_messages: list[Message],
    *,
    retrieval: RetrievalResult | None = None,
    memory_turns: Iterable[object] | None = None,
    memory_pack: "MemoryPack | None" = None,
    skills_block: str | None = None,
    system_text: str | None = None,
    instructions_block: str | None = None,
    rules_block: str | None = None,
    turn_context: str | None = None,
    stable_prefix: bool | None = None,
    max_retrieval_chunks: int = 5,
    max_retrieval_chars: int = 800,
    max_memory_turns: int = 6,
) -> ContextBuildResult:
    """
    Compose the message list passed to generate_response for this turn only.

    The returned list is a fresh copy of base_messages. With the stable prefix (default), the
    system text, the user's instructions, rules and skills catalog come first, then the
    conversation, and every block that changes per turn (memory, retrieval, turn_context) is placed
    in front of the last user message.
    The prefix then stays byte-identical across turns, so the runtime can reuse its KV cache.
    With stable_prefix=False (SOPHON_STABLE_PREFIX=0) those blocks are system messages between the
    rules and the conversation, as before.
    """
    if stable_prefix is None:
        stable_prefix = stable_prefix_from_env()
    out: list[Message] = []
    injected: list[str] = []
    if system_text is not None and str(system_text).strip():
        out.append({"role": "system", "content": str(system_text).strip()})
    if instructions_block:
        out.append({"role": "system", "content": instructions_block})
        injected.append("instructions")
    if rules_block and str(rules_block).strip():
        # sophon-004: repo AGENTS.md right after the system prompt; it changes rarely,
        # so a stable position helps prefix caching.
        out.append({"role": "system", "content": str(rules_block).strip()})
        injected.append("rules")

    retrieval_block = render_retrieval_block(
        retrieval,
        max_chunks=max_retrieval_chunks,
        max_chars_per_chunk=max_retrieval_chars,
    )
    pack_block = render_memory_pack(memory_pack)
    if pack_block:
        memory_block = pack_block
    else:
        memory_block = render_memory_block(memory_turns or (), max_turns=max_memory_turns)
    context_block = str(turn_context).strip() if turn_context and str(turn_context).strip() else None
    # The summary's pinned constraints sit at the start of a long history; restating them next to
    # the question keeps them in view. Only this per-turn block changes, never the prefix.
    constraints_block = restate_block(base_messages)

    per_turn: list[tuple[str, str]] = []
    if memory_block:
        per_turn.append(("memory", memory_block))
    if retrieval_block:
        per_turn.append(("retrieval", retrieval_block))
    if context_block:
        per_turn.append(("context", context_block))
    if constraints_block:
        per_turn.append(("constraints", constraints_block))

    skills_text = str(skills_block).strip() if skills_block and str(skills_block).strip() else None
    if not stable_prefix:
        if memory_block:
            out.append({"role": "system", "content": memory_block})
            injected.append("memory")
        if skills_text:
            out.append({"role": "system", "content": skills_text})
            injected.append("skills")
        if retrieval_block:
            out.append({"role": "system", "content": retrieval_block})
            injected.append("retrieval")
        if context_block:
            out.append({"role": "system", "content": context_block})
            injected.append("context")
        if constraints_block:
            out.append({"role": "system", "content": constraints_block})
            injected.append("constraints")
    elif skills_text:
        out.append({"role": "system", "content": skills_text})
        injected.append("skills")

    body: list[Message] = []
    for msg in base_messages:
        if not isinstance(msg, dict):
            continue
        if system_text is not None and msg.get("role") == "system":
            continue
        body.append(dict(msg))

    user_index = _last_user_index(body) if stable_prefix and per_turn else None
    if user_index is not None:
        turn_text = "\n\n".join(text for _, text in per_turn)
        body[user_index] = _prepend_to_user_turn(body[user_index], turn_text)
        injected.extend(name for name, _ in per_turn)
    elif stable_prefix and per_turn:
        # No user turn to carry the blocks (a tool-only tail): keep them as system messages.
        for name, text in per_turn:
            out.append({"role": "system", "content": text})
            injected.append(name)
    out.extend(body)

    return ContextBuildResult(
        messages=out,
        retrieval_used=bool(retrieval_block),
        memory_used=bool(memory_block),
        injected_blocks=injected,
    )
