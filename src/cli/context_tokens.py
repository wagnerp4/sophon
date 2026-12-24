"""Gathers each prompt section for /tokens. Counting and layout live in cli.context_sections."""

from __future__ import annotations

import json
from typing import TYPE_CHECKING

from cli.agent_runtime import content_to_text
from cli.context_sections import build_report, format_report, tokenizer_counter

if TYPE_CHECKING:
    from cli.chat import _SessionState


def _conversation_text(state: _SessionState) -> str:
    parts = []
    for message in state.messages:
        if message.get("role") == "system":
            continue
        parts.append(content_to_text(message.get("content")))
    return "\n".join(parts)


def section_texts(state: _SessionState) -> dict[str, str]:
    """Text of each prompt section, as the next turn would send it (retrieval: last turn)."""
    from cli import chat
    from cli.rules_commands import build_rules_block
    from processing.text.context.builder import (
        render_memory_block,
        render_memory_pack,
        render_retrieval_block,
    )

    memory_pack = chat._build_memory_pack(state)
    memory_turns = [] if memory_pack is not None else chat._load_memory_turns(state)
    tools, tool_hint, runtime = chat._session_tool_parts(state)
    retrieval_text = render_retrieval_block(
        state.last_retrieval, max_chunks=state.retrieval_top_k
    )
    return {
        "system prompt": "\n\n".join(
            part for part in (state.system_text, tool_hint) if part
        ),
        "tool schemas": json.dumps(tools, ensure_ascii=False) if tools else "",
        "rules": build_rules_block(state) or "",
        "memory pack": render_memory_pack(memory_pack)
        or render_memory_block(memory_turns)
        or "",
        "skills catalog": chat._build_skills_block(state) or "",
        "retrieval": retrieval_text or "",
        "editor context": runtime or "",
        "conversation": _conversation_text(state),
    }


def section_lines(state: _SessionState) -> list[str]:
    """Report lines for /tokens: per-section tokens and their share of the window."""
    from cli import chat

    mx = state.stats.max_position_embeddings
    if mx:
        window, note = int(mx), ""
    else:
        window, note = chat._context_length_for(state), " assumed"
    report = build_report(
        section_texts(state),
        window=window,
        counter=tokenizer_counter(state.processor),
    )
    return format_report(report, window_note=note)
