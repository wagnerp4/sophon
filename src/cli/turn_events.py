"""Events the views render: tool start and status, approvals, turn usage, context sections and run end.

Every function takes the session state and does nothing when the state has no event log, so
callers need no checks. The vocabulary (statuses, decisions, risk levels) is the one in
docs/direction/chat-app.md; the event shapes are in docs/reference/event-log.md.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from typing import TYPE_CHECKING, Any

from cli.chat_events import events_of
from cli.host.event_log import new_span_id

if TYPE_CHECKING:
    from cli.approval_registry import PendingApproval

TOOL_DONE = "done"
TOOL_FAILED = "failed"
TOOL_REFUSED = "refused"

# Set on the state before a tool call runs; a call that a guard or the harness refused sets it.
REFUSED_FLAG = "call_refused"


def tool_status(result: str, *, refused: bool) -> str:
    """done, failed or refused. A refusal wins; an error-shaped result is a failure."""
    if refused:
        return TOOL_REFUSED
    return TOOL_FAILED if str(result).lower().startswith("error:") else TOOL_DONE


def begin_tool_call(state: object) -> None:
    """Clear the refusal flag before a call, so only this call's refusal counts."""
    setattr(state, REFUSED_FLAG, False)


def mark_refused(state: object) -> None:
    """The harness or a guard refused the call in progress."""
    setattr(state, REFUSED_FLAG, True)


def call_refused(state: object) -> bool:
    return bool(getattr(state, REFUSED_FLAG, False))


def _parent(events: Any) -> str:
    return events.tool_span or events.parent_span


def tool_started(
    state: object, *, name: str, api: str, args: dict[str, Any], span_id: str | None
) -> None:
    """A tool is about to run. Its tool.call repeats span_id."""
    events = events_of(state)
    if events is None:
        return
    events.log.emit(
        "tool.start",
        span_id=span_id or new_span_id(),
        parent_span_id=events.parent_span,
        data={"name": name, "api": api, "arguments": args},
    )


@contextmanager
def live_tool_output(state: object, span_id: str | None) -> Iterator[None]:
    """Around one tool execution: what its command writes goes to the live view as tool.partial."""
    events = events_of(state)
    if events is None or span_id is None or not events.log.has_live_listener:
        yield
        return
    from cli.live_progress import LiveOutput
    from integrations.shell.live_output import live_output

    parent = events.parent_span

    def show(text: str) -> None:
        events.log.emit_live(
            "tool.partial", span_id=span_id, parent_span_id=parent, data={"text": text}
        )

    with live_output(LiveOutput(show)):
        yield


def approval_requested(state: object, pending: PendingApproval) -> str | None:
    """approval.request for a pending permission request. Returns its span id, or None without a log."""
    events = events_of(state)
    if events is None:
        return None
    request = pending.request
    span = new_span_id()
    events.log.emit(
        "approval.request",
        span_id=span,
        parent_span_id=_parent(events),
        data={
            "request_id": pending.request_id,
            "tool": request.tool,
            "summary": request.summary,
            "summary_cut": pending.cut,
            "reason": request.reason,
            "risk": request.risk,
            "in_project": request.in_project,
            "undo": request.undo,
            "network": request.network,
            "sandbox_mode": request.sandbox_mode,
            "sandbox_profile": request.sandbox_profile,
            "cwd": request.cwd,
            "workspace": request.workspace,
            "persist_rules": list(request.persist_rules),
            "persist_offered": pending.persist_offered,
            "timeout_s": pending.timeout_s,
        },
    )
    return span


def approval_decided(
    state: object,
    span: str | None,
    pending: PendingApproval,
    *,
    decision: str,
    source: str,
) -> None:
    """approval.decision: once, persist, deny or timeout, and whether a person or the clock decided."""
    events = events_of(state)
    if events is None or span is None:
        return
    events.log.emit(
        "approval.decision",
        span_id=span,
        parent_span_id=_parent(events),
        data={
            "request_id": pending.request_id,
            "tool": pending.request.tool,
            "decision": decision,
            "source": source,
        },
    )


def run_status(
    stop_reason: str,
    *,
    rounds: int,
    max_rounds: int | None,
    completion_status: str = "",
) -> str:
    """One run status, the words of headless RunReport.status. cancelled is the user's stop."""
    if stop_reason == "cancelled":
        return "cancelled"
    from eval.agent.metrics import loop_stop_reason

    limit = max_rounds if max_rounds is not None else rounds + 1
    return loop_stop_reason(stop_reason, rounds, limit, completion_status)


def run_ended(
    state: object,
    *,
    status: str,
    rounds: int,
    tool_calls: int,
    error: str | None = None,
) -> None:
    """run.end: the one status of a run, shared by interactive turns and headless runs."""
    events = events_of(state)
    if events is None:
        return
    events.log.emit(
        "run.end",
        span_id=new_span_id(),
        parent_span_id=events.parent_span,
        data={
            "status": status,
            "rounds": rounds,
            "tool_calls": tool_calls,
            "error": error,
        },
    )


def spend_usd_today(state: object) -> float | None:
    """Spend recorded today on an API backend, or None on a local one (nothing is recorded)."""
    from backend.energy.regime import ensure_energy, is_api_backend

    if not is_api_backend(str(getattr(state, "backend_id", "") or "")):
        return None
    from backend.energy.ledger import sum_today

    return sum_today(ensure_energy(state))


def turn_usage(
    state: object,
    *,
    prompt_tokens: int,
    completion_tokens: int,
    rounds: int,
    elapsed_s: float,
    spend_before: float | None,
) -> None:
    """turn.usage at the end of a turn: tokens, rounds, time, and this turn's spend when known."""
    events = events_of(state)
    if events is None:
        return
    after = spend_usd_today(state)
    spend = (
        None
        if after is None or spend_before is None
        else round(after - spend_before, 6)
    )
    events.log.emit(
        "turn.usage",
        span_id=new_span_id(),
        parent_span_id=events.parent_span,
        data={
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "rounds": rounds,
            "elapsed_s": round(elapsed_s, 3),
            "spend_usd": spend,
            "spend_today_usd": after,
        },
    )


def context_sections(state: object) -> None:
    """context.sections at the end of an interactive turn: what the next prompt would send, by section."""
    events = events_of(state)
    if events is None:
        return
    from cli.context_sections import build_report, tokenizer_counter
    from cli.context_tokens import section_texts

    window = int(
        getattr(getattr(state, "stats", None), "max_position_embeddings", 0) or 0
    )
    if not window:
        from cli import chat

        window = chat._context_length_for(state)  # type: ignore[arg-type]
    report = build_report(
        section_texts(state),  # type: ignore[arg-type]
        window=window,
        counter=tokenizer_counter(getattr(state, "processor", None)),
    )
    events.log.emit(
        "context.sections",
        span_id=new_span_id(),
        parent_span_id=events.parent_span,
        data={
            "method": report.method,
            "window": report.window,
            "total": report.total,
            "sections": [
                {"name": item.name, "tokens": item.tokens} for item in report.sections
            ],
        },
    )
