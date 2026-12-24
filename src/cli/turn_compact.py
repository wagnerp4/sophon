"""Chat-side wiring of the in-turn context check: the budget of a turn and its summarizer.

The summarizer follows the gates of /compact (compact.md): local compaction when auto is on,
API compaction only after /compact billed on and a confirmed estimate. Compaction in a turn
also folds the conversation held in the session, so the next turn does not summarize again.
"""

from __future__ import annotations

from collections.abc import Callable

from cli.turn_budget import TurnBudget, fold, split_for_turn

# The window a task run assumes when none is given: the llama.cpp setting the Nemotron runs used.
TASK_CONTEXT_LENGTH = 32768


def task_turn_budget(state: object, *, context_length: int) -> TurnBudget:
    """The in-turn budget of a task run (run, eval attempt, Terminal-Bench trial). The run has no
    chat session to compact, so an over-full turn trims its older tool results and otherwise
    stops with the overflow message; it never calls a model to summarize."""
    return turn_budget_for(
        state, context_length=context_length, auto=False, say=lambda _line: None
    )


def turn_budget_for(
    state: object,
    *,
    context_length: int,
    auto: bool,
    say: Callable[[str], None],
) -> TurnBudget:
    """The budget the tool loop checks against: the window, the reply reserve, and the summarizer."""
    reserve = int(getattr(getattr(state, "params", None), "max_new_tokens", 0) or 0)
    summarize = _summarizer(state, say) if auto else None
    return TurnBudget(
        context_length=context_length, reserve=reserve, summarize=summarize
    )


def _summarizer(
    state: object, say: Callable[[str], None]
) -> Callable[[list], str | None]:
    def summarize(prefix: list[dict[str, object]]) -> str | None:
        return _summarize_prefix(state, prefix, say)

    return summarize


def _summarize_prefix(
    state: object, prefix: list[dict[str, object]], say: Callable[[str], None]
) -> str | None:
    from backend.energy.gate import estimate_usd
    from backend.energy.regime import ensure_energy, is_api_backend
    from cli.agent_runtime import complete_chat_turn
    from processing.text.context.compact import (
        estimate_tokens,
        pin_summary,
        summary_messages,
    )

    if getattr(state, "compact_failed", False):
        return None
    api = ensure_energy(state).regime == "api" or is_api_backend(
        getattr(state, "backend_id", "")
    )
    if api:
        if not getattr(state, "compact_billed", False):
            say("(in-turn compact skipped: api, /compact billed on allows it)")
            return None
        from cli.chat import prompt_choice

        usd, tag = estimate_usd(
            state.backend_id,
            str(state.server_model or ""),
            estimate_tokens(prefix),
            800,
        )
        choice = prompt_choice(
            f"In-turn compact will bill about ${usd:.2f} ({tag})",
            [("continue", "1 continue", True), ("stop", "3 stop", True)],
            ensure_energy(state).ask_timeout_s,
        )
        if choice != "continue":
            say("(in-turn compact skipped: not confirmed)")
            return None
    state._energy_purpose = "compact"
    try:
        result = complete_chat_turn(state, summary_messages(prefix), None)
    finally:
        state._energy_purpose = "chat"
    text = str(getattr(result, "text", "") or "").strip()
    if (
        getattr(result, "finish_reason", "") == "energy"
        or not text
        or text.startswith("(energy stop")
    ):
        state.compact_failed = True
        say(text or "(in-turn compact failed; auto disabled for this session)")
        return None
    text = pin_summary(text, prefix)
    _fold_session(state, text)
    return text


def _fold_session(state: object, summary: str) -> None:
    """The same fold on the session's own messages, so the next turn starts from the summary."""
    messages = [
        dict(item) for item in getattr(state, "messages", []) if isinstance(item, dict)
    ]
    prefix, tail = split_for_turn(messages)
    if prefix:
        state.messages = fold(tail, summary)
