from __future__ import annotations

import os
import platform
import subprocess
import sys
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from cli.host.event_log import (
    EventLog,
    capped_text,
    event_log_path_from_env,
    new_span_id,
    redact_value,
)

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
    error: str | None = None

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
        self.tool_calls = len(getattr(result, "tool_calls", None) or [])


@dataclass
class TurnSpan:
    span_id: str
    messages_added: int = 0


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
    return {
        "backend": str(getattr(state, "backend_id", "") or ""),
        "model": str(
            getattr(state, "server_model", None) or getattr(params, "model", None) or ""
        ),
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

    def __init__(self, log: EventLog, root: Path) -> None:
        self.log = log
        self.root = root
        self.run_span = new_span_id()
        self.turn_span: str | None = None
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
    ) -> Iterator[ModelCall]:
        span = new_span_id()
        parent = self.parent_span
        self.log.emit(
            "model.request",
            span_id=span,
            parent_span_id=parent,
            data={
                "provider": provider,
                "model": model,
                "purpose": purpose,
                "messages": messages,
                "tools": tools,
                "max_new_tokens": max_new_tokens,
                "temperature": temperature,
            },
        )
        call = ModelCall()
        t0 = time.perf_counter()
        try:
            yield call
        except BaseException as exc:
            call.error = type(exc).__name__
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
    ) -> None:
        self.log.emit(
            "tool.call",
            span_id=new_span_id(),
            parent_span_id=self.parent_span,
            data={
                "name": name,
                "api": api,
                "arguments": args,
                "result": capped_text(result),
                "ok": ok,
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

    def close(self) -> None:
        self.session_end()
        self.log.close()


def _role_counts(messages: list[dict[str, Any]]) -> dict[str, int]:
    counts: dict[str, int] = {}
    for item in messages:
        role = str(item.get("role") or "unknown")
        counts[role] = counts.get(role, 0) + 1
    return counts


def attach_chat_events(
    state: object, root: Path, *, mirror: TextIO | None = None
) -> ChatEvents | None:
    """Open the session log when SOPHON_EVENT_LOG allows it and record session.start.

    mirror, when given, also receives every event line (a headless run printing its events).
    """
    session_id = new_span_id()
    try:
        path = event_log_path_from_env(session_id)
        if path is None and mirror is None:
            return None
        log = EventLog(path, session_id, mirror=mirror)
    except OSError as exc:
        print(f"(event log disabled: {exc})", file=sys.stderr)
        return None
    events = ChatEvents(log, root)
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
    ) as call:
        yield call


def guard_event(state: object, *, kind: str, name: str, detail: str) -> None:
    """A tool-loop guard fired: round_cap, repeat, parse_error, truncated or cancelled."""
    events = events_of(state)
    if events is None:
        return
    events.guard(kind=kind, name=name, detail=detail)


def tool_event(
    state: object,
    *,
    name: str,
    api: str,
    args: dict[str, Any],
    result: str,
    ok: bool,
    latency_s: float,
) -> None:
    events = events_of(state)
    if events is None:
        return
    harness = getattr(state, "harness", None)
    profile = getattr(harness, "sandbox_profile", None)
    events.tool_call(
        name=name,
        api=api,
        args=args,
        result=result,
        ok=ok,
        latency_s=latency_s,
        permission=str(getattr(state, "last_permission", "") or ""),
        sandbox_mode=getattr(harness, "sandbox", None) if harness is not None else None,
        sandbox_profile=getattr(profile, "name", None),
    )
