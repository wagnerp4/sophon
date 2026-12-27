from __future__ import annotations

import contextvars
import os
import platform
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from backend.model_tuning import tuning_of
from cli.host.event_log import (
    EventLog,
    capped_text,
    event_log_path_from_env,
    new_span_id,
    redact_value,
    request_capture_enabled,
)
from cli.host.request_log import RequestCapture
from cli.live_progress import LiveThinking
from cli.live_reply import LiveReply

EventListener = Callable[[dict[str, Any]], None]

# Span tree: run (session) > turn > model call | tool call | compaction.


@dataclass
class ModelCall:
    """Result fields of one model request, filled in by the caller before the span closes."""

    text: str | None = None
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    cached_tokens: int | None = None
    cache_write_tokens: int | None = None
    finish_reason: str | None = None
    tool_calls: int = 0
    tool_call_path: str | None = None  # "structured" or "text": which path produced the calls
    error: str | None = None
    live: LiveReply | None = None  # takes the text while it is written, when a view shows it
    live_thinking: LiveThinking | None = None  # the same for the thinking before it

    def record(self, result: object) -> None:
        """Copy the fields a ChatCompletionResult-shaped object carries."""
        self.text = str(getattr(result, "text", "") or "")
        self.prompt_tokens = _int_or_none(getattr(result, "prompt_tokens", None))
        self.completion_tokens = _int_or_none(
            getattr(result, "completion_tokens", None)
        )
        self.cached_tokens = _int_or_none(getattr(result, "cached_tokens", None))
        self.cache_write_tokens = _int_or_none(getattr(result, "cache_write_tokens", None))
        finish = getattr(result, "finish_reason", None)
        self.finish_reason = str(finish) if finish else None
        calls = list(getattr(result, "tool_calls", None) or [])
        self.tool_calls = len(calls)
        if calls:
            from_text = any(getattr(call, "source", "") == "text" for call in calls)
            self.tool_call_path = "text" if from_text else "structured"


@dataclass
class TurnSpan:
    span_id: str
    messages_added: int = 0


@dataclass
class SubagentSpan:
    """One subagent run. events is the child's view of the log; None when logging is off."""

    events: ChatEvents | None
    stop_reason: str = "completed"
    diagnostic: str | None = None
    output: str = ""


def _int_or_none(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _git_commit(root: Path) -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(root), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    commit = proc.stdout.strip()
    return commit if proc.returncode == 0 and commit else None


def _sophon_version() -> str | None:
    from importlib import metadata

    try:
        return metadata.version("sophon")
    except metadata.PackageNotFoundError:
        return None


def session_config(state: object) -> dict[str, Any]:
    """Settings that shape a run, plus SOPHON_* env vars with secrets masked."""
    params = getattr(state, "params", None)
    harness = getattr(state, "harness", None)
    profile = getattr(harness, "sandbox_profile", None)
    env = {key: value for key, value in os.environ.items() if key.startswith("SOPHON_")}
    chosen = tuning_of(state)
    return {
        "backend": str(getattr(state, "backend_id", "") or ""),
        "model": str(
            getattr(state, "server_model", None) or getattr(params, "model", None) or ""
        ),
        "context_tokens": chosen.context_tokens,
        "reasoning": chosen.reasoning,
        "max_new_tokens": getattr(params, "max_new_tokens", None),
        "temperature": getattr(params, "temperature", None),
        "top_p": getattr(params, "top_p", None),
        "tool_max_rounds": getattr(state, "tool_max_rounds", None),
        "sandbox_mode": getattr(harness, "sandbox", None)
        if harness is not None
        else None,
        "sandbox_profile": getattr(profile, "name", None),
        "env": redact_value(env),
    }


class ChatEvents:
    """Emits the session's events, keeping the span ids that parent each new event."""

    def __init__(
        self,
        log: EventLog,
        root: Path,
        *,
        run_span: str | None = None,
        capture: RequestCapture | None = None,
    ) -> None:
        self.log = log
        self.root = root
        # Set only when SOPHON_EVENT_REQUESTS is on; subagent views share it with their parent.
        self.capture = capture
        # A subagent view passes its own span id as run_span, so its turns hang under the subagent.
        self.run_span = run_span or new_span_id()
        self.turn_span: str | None = None
        # The tool call being executed, so a subagent it starts can hang under that call.
        self.tool_span: str | None = None
        self.turns = 0
        self._ended = False

    @property
    def parent_span(self) -> str:
        return self.turn_span or self.run_span

    def session_start(self, config: dict[str, Any]) -> None:
        self.log.emit(
            "session.start",
            span_id=self.run_span,
            data={
                "sophon_version": _sophon_version(),
                "commit": _git_commit(self.root),
                "cwd": str(Path.cwd()),
                "project_root": str(self.root),
                "python": platform.python_version(),
                "platform": sys.platform,
                "config": config,
            },
        )

    def session_end(self) -> None:
        if self._ended:
            return
        self._ended = True
        self.log.emit(
            "session.end",
            span_id=self.run_span,
            data={"turns": self.turns},
        )

    @contextmanager
    def turn(self) -> Iterator[TurnSpan]:
        span = TurnSpan(span_id=new_span_id())
        self.log.emit("turn.start", span_id=span.span_id, parent_span_id=self.run_span)
        previous, self.turn_span = self.turn_span, span.span_id
        self.turns += 1
        t0 = time.perf_counter()
        outcome = "ok"
        try:
            yield span
        except KeyboardInterrupt:
            outcome = "cancelled"
            raise
        except Exception as exc:
            outcome = f"error:{type(exc).__name__}"
            raise
        finally:
            self.turn_span = previous
            self.log.emit(
                "turn.end",
                span_id=span.span_id,
                parent_span_id=self.run_span,
                data={
                    "outcome": outcome,
                    "messages_added": span.messages_added,
                    "elapsed_s": round(time.perf_counter() - t0, 3),
                },
            )

    @contextmanager
    def subagent(
        self,
        *,
        run_id: str,
        provider: str,
        depth: int,
        agent_type: str,
        label: str,
        prompt: str,
        seed_len: int,
    ) -> Iterator[SubagentSpan]:
        """A subagent run: its own turn tree, under the tool call that started it."""
        span = new_span_id()
        parent = self.tool_span or self.parent_span
        self.log.emit(
            "subagent.start",
            span_id=span,
            parent_span_id=parent,
            data={
                "run_id": run_id,
                "provider": provider,
                "depth": depth,
                "agent_type": agent_type,
                "label": label,
                "prompt": capped_text(prompt),
                "seed_len": seed_len,
            },
        )
        record = SubagentSpan(
            events=ChatEvents(self.log, self.root, run_span=span, capture=self.capture)
        )
        t0 = time.perf_counter()
        try:
            with record.events.turn():
                yield record
        except BaseException as exc:
            record.stop_reason = "error"
            record.diagnostic = type(exc).__name__
            raise
        finally:
            self.log.emit(
                "subagent.end",
                span_id=span,
                parent_span_id=parent,
                data={
                    "stop_reason": record.stop_reason,
                    "diagnostic": capped_text(record.diagnostic) if record.diagnostic else None,
                    "output": capped_text(record.output),
                    "elapsed_s": round(time.perf_counter() - t0, 3),
                },
            )

    @contextmanager
    def model_call(
        self,
        *,
        provider: str,
        model: str,
        purpose: str,
        messages: int,
        tools: int,
        max_new_tokens: int | None,
        temperature: float | None,
        request_messages: list[Any] | None = None,
        request_tools: list[Any] | None = None,
    ) -> Iterator[ModelCall]:
        span = new_span_id()
        parent = self.parent_span
        data: dict[str, Any] = {
            "provider": provider,
            "model": model,
            "purpose": purpose,
            "messages": messages,
            "tools": tools,
            "max_new_tokens": max_new_tokens,
            "temperature": temperature,
        }
        if self.capture is not None and request_messages is not None:
            # Items are written before the request that names them, so a reader meets them first.
            data["messages_ref"] = self.capture.refs(request_messages, parent_span_id=span)
            data["tools_ref"] = self.capture.refs(request_tools or [], parent_span_id=span)
        self.log.emit("model.request", span_id=span, parent_span_id=parent, data=data)
        call = ModelCall()
        if purpose == "chat" and self.log.has_live_listener:

            def show(**data: str) -> None:
                self.log.emit_live("model.partial", span_id=span, parent_span_id=parent, data=data)

            live = call.live = LiveReply(lambda text: show(text=text))
            # Once some of the reply is shown, that is what the user reads.
            call.live_thinking = LiveThinking(
                lambda thinking: None if live.shown else show(text="", thinking=thinking)
            )
        t0 = time.perf_counter()
        try:
            yield call
        except BaseException as exc:
            call.error = type(exc).__name__
            if call.text is None and call.live is not None and call.live.shown:
                call.text = call.live.shown  # what the user saw stays, also after a stop
            raise
        finally:
            self.log.emit(
                "model.response",
                span_id=span,
                parent_span_id=parent,
                data={
                    "latency_s": round(time.perf_counter() - t0, 3),
                    "finish_reason": call.finish_reason,
                    "prompt_tokens": call.prompt_tokens,
                    "completion_tokens": call.completion_tokens,
                    "cached_tokens": call.cached_tokens,
                    "cache_write_tokens": call.cache_write_tokens,
                    "tool_calls": call.tool_calls,
                    "tool_call_path": call.tool_call_path,
                    "error": call.error,
                    "text": capped_text(call.text) if call.text is not None else None,
                },
            )

    def tool_call(
        self,
        *,
        name: str,
        api: str,
        args: dict[str, Any],
        result: str,
        ok: bool,
        latency_s: float,
        permission: str,
        sandbox_mode: str | None,
        sandbox_profile: str | None,
        span_id: str | None = None,
        status: str | None = None,
    ) -> None:
        self.log.emit(
            "tool.call",
            span_id=span_id or new_span_id(),
            parent_span_id=self.parent_span,
            data={
                "name": name,
                "api": api,
                "arguments": args,
                "result": capped_text(result),
                "ok": ok,
                "status": status or ("done" if ok else "failed"),
                "latency_s": round(latency_s, 3),
                "permission": permission,
                "sandbox_mode": sandbox_mode,
                "sandbox_profile": sandbox_profile,
            },
        )

    def guard(self, *, kind: str, name: str, detail: str) -> None:
        self.log.emit(
            "tool.guard",
            span_id=new_span_id(),
            parent_span_id=self.parent_span,
            data={"kind": kind, "name": name, "detail": capped_text(detail)},
        )

    def file_write(self, *, path: str, bytes: int, outcome: str, reason: str) -> None:
        self.log.emit(
            "file.write",
            span_id=new_span_id(),
            parent_span_id=self.parent_span,
            data={"path": path, "bytes": bytes, "outcome": outcome, "reason": capped_text(reason)},
        )

    def completion(self, *, outcome: str, checks: int, max_checks: int, actions: int) -> None:
        self.log.emit(
            "completion.check",
            span_id=new_span_id(),
            parent_span_id=self.parent_span,
            data={
                "outcome": outcome,
                "checks": checks,
                "max_checks": max_checks,
                "actions": actions,
            },
        )

    def advisor(
        self, *, trigger: str, outcome: str, reason: str, text: str, provider: str, model: str
    ) -> None:
        self.log.emit(
            "advisor.consult",
            span_id=new_span_id(),
            parent_span_id=self.parent_span,
            data={
                "trigger": trigger,
                "outcome": outcome,
                "provider": provider,
                "model": model,
                "reason": capped_text(reason),
                "advice": capped_text(text),
            },
        )

    def compaction(
        self,
        *,
        dropped: list[dict[str, Any]],
        kept: list[dict[str, Any]],
        tokens_before: int,
        tokens_after: int,
        summary: str | None,
        failed: str | None = None,
    ) -> None:
        self.log.emit(
            "compaction",
            span_id=new_span_id(),
            parent_span_id=self.parent_span,
            data={
                "tokens_before": tokens_before,
                "tokens_after": tokens_after,
                "dropped_messages": len(dropped),
                "dropped_roles": _role_counts(dropped),
                "kept_messages": len(kept),
                "kept_roles": _role_counts(kept),
                "summary": capped_text(summary) if summary else None,
                "failed": failed,
            },
        )

    def trim(self, *, tokens_before: int, tokens_after: int, limit: int, elided_results: int) -> None:
        self.log.emit(
            "context.trim",
            span_id=new_span_id(),
            parent_span_id=self.parent_span,
            data={
                "tokens_before": tokens_before,
                "tokens_after": tokens_after,
                "limit": limit,
                "elided_results": elided_results,
            },
        )

    def overflow(
        self,
        *,
        tokens_before: int,
        tokens_after: int,
        limit: int,
        context_length: int,
        reserve: int,
        largest_item_tokens: int,
        reason: str,
    ) -> None:
        self.log.emit(
            "context.overflow",
            span_id=new_span_id(),
            parent_span_id=self.parent_span,
            data={
                "tokens_before": tokens_before,
                "tokens_after": tokens_after,
                "limit": limit,
                "context_length": context_length,
                "reserve": reserve,
                "largest_item_tokens": largest_item_tokens,
                "reason": reason,
            },
        )

    def budget(
        self,
        *,
        kind: str,
        reason: str,
        remaining_s: float | None,
        timeout_s: float | None,
        min_request_s: float,
        margin_s: float,
        model_calls: int,
    ) -> None:
        self.log.emit(
            "run.budget",
            span_id=new_span_id(),
            parent_span_id=self.parent_span,
            data={
                "kind": kind,
                "reason": capped_text(reason),
                "remaining_s": remaining_s,
                "timeout_s": timeout_s,
                "min_request_s": min_request_s,
                "margin_s": margin_s,
                "model_calls": model_calls,
            },
        )

    def close(self) -> None:
        self.session_end()
        self.log.close()


def _role_counts(messages: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in messages:
        role = str(item.get("role") or "unknown")
        counts[role] = counts.get(role, 0) + 1
    return counts


_listeners_for_next_log: contextvars.ContextVar[tuple[EventListener, ...]] = (
    contextvars.ContextVar("sophon_event_listeners", default=())
)


@contextmanager
def event_listeners(*listeners: EventListener) -> Iterator[None]:
    """Give every session log opened on this thread inside the block these listeners.

    The browser server opens a session inside this block, so the session's events reach its
    stream even when SOPHON_EVENT_LOG is off. Other threads and sessions are not affected.
    """
    token = _listeners_for_next_log.set((*_listeners_for_next_log.get(), *listeners))
    try:
        yield
    finally:
        _listeners_for_next_log.reset(token)


def attach_chat_events(
    state: object, root: Path, *, mirror: TextIO | None = None
) -> ChatEvents | None:
    """Open the session log when SOPHON_EVENT_LOG allows it and record session.start.

    mirror, when given, also receives every event line (a headless run printing its events).
    """
    session_id = new_span_id()
    listeners = _listeners_for_next_log.get()
    try:
        path = event_log_path_from_env(session_id)
        if path is None and mirror is None and not listeners:
            return None
        log = EventLog(path, session_id, mirror=mirror)
        for listener in listeners:
            log.add_listener(listener)
    except OSError as exc:
        print(f"(event log disabled: {exc})", file=sys.stderr)
        return None
    capture = RequestCapture(log) if request_capture_enabled() else None
    events = ChatEvents(log, root, capture=capture)
    events.session_start(session_config(state))
    return events


def end_chat_events(state: object) -> None:
    events = getattr(state, "events", None)
    if events is not None:
        events.close()


def events_of(state: object) -> ChatEvents | None:
    return getattr(state, "events", None)


@contextmanager
def turn_span(state: object) -> Iterator[TurnSpan | None]:
    events = events_of(state)
    if events is None:
        yield None
        return
    with events.turn() as span:
        yield span


@contextmanager
def model_span(
    state: object,
    *,
    messages: int,
    tools: int,
    max_new_tokens: int | None,
    temperature: float | None,
    request_messages: list[Any] | None = None,
    request_tools: list[Any] | None = None,
) -> Iterator[ModelCall]:
    """One model request. Without an event log, yields a throwaway ModelCall."""
    events = events_of(state)
    if events is None:
        yield ModelCall()
        return
    params = getattr(state, "params", None)
    with events.model_call(
        provider=str(getattr(state, "backend_id", "") or ""),
        model=str(
            getattr(state, "server_model", None) or getattr(params, "model", None) or ""
        ),
        purpose=str(getattr(state, "_energy_purpose", "chat") or "chat"),
        messages=messages,
        tools=tools,
        max_new_tokens=max_new_tokens,
        temperature=temperature,
        request_messages=request_messages,
        request_tools=request_tools,
    ) as call:
        yield call


@contextmanager
def tool_scope(state: object) -> Iterator[str | None]:
    """Around one tool execution: yields the span id its tool.call event will carry."""
    events = events_of(state)
    if events is None:
        yield None
        return
    span = new_span_id()
    previous, events.tool_span = events.tool_span, span
    try:
        yield span
    finally:
        events.tool_span = previous


@contextmanager
def subagent_span(
    state: object,
    *,
    run_id: str,
    provider: str,
    depth: int,
    agent_type: str,
    label: str,
    prompt: str,
    seed_len: int,
) -> Iterator[SubagentSpan]:
    """A subagent run under the current tool call. Without an event log, the span has no events."""
    events = events_of(state)
    if events is None:
        yield SubagentSpan(events=None)
        return
    with events.subagent(
        run_id=run_id,
        provider=provider,
        depth=depth,
        agent_type=agent_type,
        label=label,
        prompt=prompt,
        seed_len=seed_len,
    ) as span:
        yield span


def guard_event(state: object, *, kind: str, name: str, detail: str) -> None:
    """A tool-loop guard fired: round_cap, repeat, parse_error, truncated or cancelled."""
    events = events_of(state)
    if events is None:
        return
    events.guard(kind=kind, name=name, detail=detail)


def file_write_event(
    state: object, *, path: str, bytes: int, outcome: str, reason: str
) -> None:
    """One task-mode write_file call: its path, size, outcome (created, replaced, refused or error) and reason."""
    events = events_of(state)
    if events is None:
        return
    events.file_write(path=path, bytes=bytes, outcome=outcome, reason=reason)


def completion_event(
    state: object, *, outcome: str, checks: int, max_checks: int, actions: int
) -> None:
    """A task run's completion decision: zero-action, asked, verified or unverified."""
    events = events_of(state)
    if events is None:
        return
    events.completion(outcome=outcome, checks=checks, max_checks=max_checks, actions=actions)


def budget_event(state: object, **fields: Any) -> None:
    """The run's time budget decided: a model call was refused, or a call ran into the budget."""
    events = events_of(state)
    if events is None:
        return
    events.budget(**fields)


def advisor_event(
    state: object,
    *,
    trigger: str,
    outcome: str,
    reason: str,
    text: str,
    provider: str,
    model: str,
) -> None:
    """One advisor checkpoint: advised, skipped (budget, energy, empty) or error."""
    events = events_of(state)
    if events is None:
        return
    events.advisor(
        trigger=trigger,
        outcome=outcome,
        reason=reason,
        text=text,
        provider=provider,
        model=model,
    )


def tool_event(
    state: object,
    *,
    name: str,
    api: str,
    args: dict[str, Any],
    result: str,
    ok: bool,
    latency_s: float,
    span_id: str | None = None,
    status: str | None = None,
) -> None:
    events = events_of(state)
    if events is None:
        return
    harness = getattr(state, "harness", None)
    profile = getattr(harness, "sandbox_profile", None)
    events.tool_call(
        span_id=span_id,
        name=name,
        api=api,
        args=args,
        result=result,
        ok=ok,
        latency_s=latency_s,
        permission=str(getattr(state, "last_permission", "") or ""),
        sandbox_mode=getattr(harness, "sandbox", None) if harness is not None else None,
        sandbox_profile=getattr(profile, "name", None),
        status=status,
    )
