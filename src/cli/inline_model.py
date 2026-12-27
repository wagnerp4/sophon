"""The inline terminal view as data: engine events in, display lines out.

Pure: no terminal codes, no I/O. A front end feeds it the schema-3 event records (the dicts the
JSONL log holds) and prints the lines it returns. cli.inline_render draws them with colour and
glyphs; a second front end, such as the web Terminal view, can reuse this module unchanged.

Each tool call has exactly one state: queued, running, done, failed or refused. A run ends with
exactly one status line, shown when its turn ends.
"""

from __future__ import annotations

import datetime as _dt
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

from cli.command_text import command_text
from cli.inline_lines import (
    TONE_ACCENT,
    TONE_ATTENTION,
    TONE_DONE,
    TONE_RUNNING,
    TONE_SECONDARY,
    Line,
    format_count,
    format_elapsed,
)
from cli.inline_tools import VERBS, WRITE_TOOLS, subject_of, tool_line

_REASON_WIDTH = 100
_LOCAL_BACKENDS = frozenset({"lmstudio", "ollama", "hf", "local"})

# run.end status -> (word, glyph key, reason when the event gives none).
_RUN_STATUS: dict[str, tuple[str, str, str]] = {
    "completed": ("done", "end_done", "the model gave a final answer"),
    "unverified": ("unverified", "end_unverified", "no check confirmed the result"),
    "truncated": ("truncated", "end_truncated", "the reply hit the token limit"),
    "timeout": ("timeout", "end_timeout", "the time budget ran out"),
    "max-rounds": ("max rounds", "end_max_rounds", "the tool round limit was reached"),
    "cancelled": ("stopped", "end_stopped", "stopped by you"),
    "error": ("error", "end_error", "the run failed"),
    "overflow": ("error", "end_error", "the context window was full"),
    "malformed-call": ("error", "end_error", "a tool call did not parse"),
}

_REASON_TEXT: dict[str, str] = {
    "shell_exec": "runs a shell command",
    "outside workspace": "touches a path outside the workspace",
    "ask rule": "asks before this",
}


@dataclass
class _Call:
    started: float
    name: str
    args: Mapping[str, Any]


@dataclass
class _Usage:
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    elapsed_s: float | None = None
    spend_today_usd: float | None = None


@dataclass
class _Turn:
    started: float | None = None
    closed: bool = False
    outcome: str = "ok"
    files: set[str] = field(default_factory=set)
    run_end: Mapping[str, Any] | None = None
    usage: _Usage = field(default_factory=_Usage)
    rounds: int = 0


def parse_ts(value: object) -> float:
    """The epoch seconds of an event's ts (ISO 8601 with an offset). Bad input reads as 0.0."""
    if not isinstance(value, str):
        return 0.0
    try:
        return _dt.datetime.fromisoformat(value).timestamp()
    except ValueError:
        return 0.0


class InlineModel:
    """Folds the event stream into display lines. Feed it records in file order."""

    def __init__(self, *, unicode: bool = True, stop_hint: str = "ctrl+c") -> None:
        self.unicode = unicode
        self._stop_hint = stop_hint  # the keys the view watches while a turn runs
        self._stopping = False  # a stop was asked for: shown until the run.end
        self._config: Mapping[str, Any] = {}
        self._cwd = ""
        self._open_calls: dict[str, _Call] = {}
        self._open_models: dict[str, float] = {}
        self._queued = 0
        self._turn = _Turn()
        self._context: tuple[int, int] | None = None
        self._spend_today: float | None = None

    def request_stop(self) -> None:
        """A stop was asked for: the live block says so until the turn's status line."""
        self._stopping = True

    @property
    def stopping(self) -> bool:
        return self._stopping

    # -- header -----------------------------------------------------------------------------

    def header(self, *, branch: str | None = None) -> tuple[Line, ...]:
        """The two header lines: where, and the model, sandbox, context and spend."""
        model = str(self._config.get("model") or self._config.get("backend") or "model")
        backend = str(self._config.get("backend") or "")
        sandbox = str(self._config.get("sandbox_mode") or "full")
        where = " ".join(
            part for part in ("sophon", _short_path(self._cwd), branch or "") if part
        )
        bar = self._bar()
        window = self._context
        context = (
            f"{bar} {format_count(window[0])}/{format_count(window[1])}"
            if window
            else "n/a"
        )
        spend = (
            f"${self._spend_today:.2f}" if self._spend_today is not None else "$0.00"
        )
        label = f"{_place(backend)} {model}".strip()
        return (
            Line(glyph="", word="", text=where, tone=TONE_ACCENT),
            Line(
                glyph="",
                word="",
                text=(
                    f"{label}   sandbox {sandbox}   context {context}   spend {spend}"
                ),
                tone=TONE_SECONDARY,
            ),
        )

    def _bar(self) -> str:
        full, empty = ("█", "░") if self.unicode else ("#", "-")
        if not self._context or self._context[1] <= 0:
            return empty * 10
        filled = min(10, round(10 * self._context[0] / self._context[1]))
        return full * filled + empty * (10 - filled)

    # -- live region ------------------------------------------------------------------------

    def live(self, now: float) -> tuple[Line, ...]:
        """Lines that change while the turn runs: queued and running calls, and the model wait."""
        out: list[Line] = []
        for _ in range(self._queued):
            out.append(
                Line(
                    glyph="queued",
                    word="queued",
                    text="tool call",
                    tone=TONE_SECONDARY,
                    live=True,
                )
            )
        for call in self._open_calls.values():
            verb = VERBS.get(call.name, call.name)
            out.append(
                Line(
                    glyph="running",
                    word=verb,
                    text=subject_of(call.args),
                    meta=format_elapsed(max(0.0, now - call.started)),
                    tone=TONE_RUNNING,
                    live=True,
                )
            )
        if self._open_models:
            started = min(self._open_models.values())
            limit = self._config.get("tool_max_rounds")
            of = f" of {limit}" if isinstance(limit, int) and limit > 0 else ""
            turn_started = (
                self._turn.started if self._turn.started is not None else started
            )
            out.append(
                Line(
                    glyph="thinking",
                    word="thinking",
                    text=f"round {max(1, self._turn.rounds)}{of} · "
                    f"{format_elapsed(max(0.0, now - turn_started))} · {self._stop_text()}",
                    tone=TONE_RUNNING,
                    live=True,
                    tree=False,
                )
            )
        if self._stopping:
            out.append(
                Line(
                    glyph="end_stopped",
                    word="stopping…",
                    text="before the next tool call",
                    tone=TONE_SECONDARY,
                    live=True,
                    tree=False,
                )
            )
        return tuple(out)

    def _stop_text(self) -> str:
        if self._stopping:
            return "ctrl+c again to stop now"
        return f"{self._stop_hint} to stop"

    # -- events -----------------------------------------------------------------------------

    def apply(self, record: Mapping[str, Any]) -> tuple[Line, ...]:
        """Fold one event record in. Returns the lines that are now final, in order."""
        kind = str(record.get("type") or "")
        span = str(record.get("span_id") or "")
        data = record.get("data") if isinstance(record.get("data"), Mapping) else {}
        handler = _HANDLERS.get(kind)
        if handler is None:
            return ()
        return handler(self, span, data, parse_ts(record.get("ts")))

    def _on_session_start(
        self, _span: str, data: Mapping[str, Any], _ts: float
    ) -> tuple[Line, ...]:
        config = data.get("config")
        self._config = config if isinstance(config, Mapping) else {}
        self._cwd = str(data.get("project_root") or data.get("cwd") or "")
        return ()

    def _on_turn_start(
        self, _span: str, _data: Mapping[str, Any], ts: float
    ) -> tuple[Line, ...]:
        closed = self.finish(
            ts
        )  # a turn that never got its run.end is closed before the next
        self._turn = _Turn(started=ts)
        self._stopping = False
        self._queued = 0
        return closed

    def _on_model_request(
        self, span: str, _data: Mapping[str, Any], ts: float
    ) -> tuple[Line, ...]:
        self._open_models[span] = ts
        self._turn.rounds += 1
        return ()

    def _on_model_response(
        self, span: str, data: Mapping[str, Any], _ts: float
    ) -> tuple[Line, ...]:
        self._open_models.pop(span, None)
        calls = data.get("tool_calls")
        self._queued = calls if isinstance(calls, int) and calls > 0 else 0
        prompt = data.get("prompt_tokens")
        completion = data.get("completion_tokens")
        if isinstance(prompt, int):
            self._turn.usage.prompt_tokens = prompt
        if isinstance(completion, int):
            base = self._turn.usage.completion_tokens or 0
            self._turn.usage.completion_tokens = base + completion
        return ()

    def _on_tool_start(
        self, span: str, data: Mapping[str, Any], ts: float
    ) -> tuple[Line, ...]:
        args = (
            data.get("arguments") if isinstance(data.get("arguments"), Mapping) else {}
        )
        self._open_calls[span] = _Call(
            started=ts, name=str(data.get("name") or ""), args=args
        )
        self._queued = max(0, self._queued - 1)
        return ()

    def _on_tool_call(
        self, span: str, data: Mapping[str, Any], _ts: float
    ) -> tuple[Line, ...]:
        started = self._open_calls.pop(span, None)
        if started is None:
            self._queued = max(0, self._queued - 1)
        name = str(data.get("name") or (started.name if started else ""))
        args = (
            dict(data.get("arguments"))
            if isinstance(data.get("arguments"), Mapping)
            else {}
        )
        if started is not None:
            args = {**started.args, **args}
        status = str(data.get("status") or ("done" if data.get("ok") else "failed"))
        latency = data.get("latency_s")
        result = data.get("result")
        result_text = str(
            result.get("text", "") if isinstance(result, Mapping) else result or ""
        )
        if status == "done" and name in WRITE_TOOLS:
            target = subject_of(args)
            if target:
                self._turn.files.add(target)
        return (tool_line(name, args, status, latency, result_text),)

    def _on_approval_request(
        self, _span: str, data: Mapping[str, Any], _ts: float
    ) -> tuple[Line, ...]:
        tool = str(data.get("tool") or "tool")
        risk = str(data.get("risk") or "")
        persist = bool(data.get("persist_offered"))
        parts = [
            _REASON_TEXT.get(
                str(data.get("reason") or ""),
                str(data.get("reason") or "needs your answer"),
            )
        ]
        if risk == "in-project-undoable":
            parts.append("stays in the project")
            if data.get("undo"):
                parts.append(f"undo: {data['undo']}")
        else:
            parts.append("leaves the sandbox")
            parts.append("cannot be undone")
        options = (
            "[1] once   [2] always this exact command   [3] no   [e] edit"
            if persist
            else ("[1] once   [3] no   [e] edit")
        )
        if data.get("summary_cut"):
            options = "[3] no   (too long to show in full, so it can only be declined)"
        return (
            Line(
                glyph="ask",
                word="allow",
                text=command_text(f"{tool} {data.get('summary') or ''!s}".rstrip()),
                tone=TONE_ATTENTION,
                whole=True,
                details=(" · ".join(parts), options),
                tree=False,
            ),
        )

    def _on_approval_decision(
        self, _span: str, data: Mapping[str, Any], _ts: float
    ) -> tuple[Line, ...]:
        decision = str(data.get("decision") or "")
        if decision == "once":
            return (Line(glyph="allowed", word="allowed", text="once", tone=TONE_DONE),)
        if decision == "persist":
            return (
                Line(
                    glyph="allowed",
                    word="allowed",
                    text="always, rule saved",
                    tone=TONE_DONE,
                ),
            )
        if decision == "timeout":
            return (
                Line(
                    glyph="declined",
                    word="declined",
                    text="no answer in time",
                    tone=TONE_ATTENTION,
                ),
            )
        return (
            Line(
                glyph="declined",
                word="declined",
                text="you said no",
                tone=TONE_ATTENTION,
            ),
        )

    def _on_run_end(
        self, _span: str, data: Mapping[str, Any], ts: float
    ) -> tuple[Line, ...]:
        self._turn.run_end = dict(data)
        self._stopping = False  # the stop is over once the run has ended
        if self._turn.closed:
            # A headless run writes run.end after its turn has ended: the status is due now.
            return self._close_turn(ts)
        return ()

    def _on_turn_usage(
        self, _span: str, data: Mapping[str, Any], _ts: float
    ) -> tuple[Line, ...]:
        usage = self._turn.usage
        elapsed = data.get("elapsed_s")
        if isinstance(elapsed, int | float):
            usage.elapsed_s = float(elapsed)
        prompt = data.get("prompt_tokens")
        completion = data.get("completion_tokens")
        if isinstance(prompt, int):
            usage.prompt_tokens = prompt
        if isinstance(completion, int):
            usage.completion_tokens = completion
        spend = data.get("spend_today_usd")
        if isinstance(spend, int | float):
            self._spend_today = float(spend)
        return ()

    def _on_context_sections(
        self, _span: str, data: Mapping[str, Any], _ts: float
    ) -> tuple[Line, ...]:
        total = data.get("total")
        window = data.get("window")
        if isinstance(total, int) and isinstance(window, int) and window > 0:
            self._context = (total, window)
        return ()

    def _on_turn_end(
        self, _span: str, data: Mapping[str, Any], ts: float
    ) -> tuple[Line, ...]:
        self._turn.closed = True
        self._turn.outcome = str(data.get("outcome") or "ok")
        if self._turn.run_end is not None or self._turn.outcome == "cancelled":
            return self._close_turn(ts)
        # A headless run writes run.end after the turn: wait for it, or for the session's end.
        return ()

    def _on_session_end(
        self, _span: str, _data: Mapping[str, Any], ts: float
    ) -> tuple[Line, ...]:
        return self.finish(ts)

    def finish(self, ts: float = 0.0) -> tuple[Line, ...]:
        """The status of a turn still waiting for its run.end, when the session ends."""
        if self._turn.closed:
            return self._close_turn(ts)
        return ()

    def _close_turn(self, ts: float) -> tuple[Line, ...]:
        self._stopping = False
        run_end = self._turn.run_end
        if run_end is not None:
            status = str(run_end.get("status") or "error")
            error = str(run_end.get("error") or "")
        elif self._turn.outcome == "cancelled":
            status, error = "cancelled", ""
        elif self._turn.outcome.startswith("error:"):
            status, error = "error", self._turn.outcome
        else:
            status, error = "error", "the run ended without a status"
        line = self._status_line(status, error, ts)
        self._turn = _Turn()
        self._queued = 0
        self._open_calls.clear()
        self._open_models.clear()
        return (line,)

    def _status_line(self, status: str, error: str, ts: float) -> Line:
        word, glyph, reason = _RUN_STATUS.get(
            status, ("error", "end_error", "the run failed")
        )
        if status == "error" and error:
            reason = error.splitlines()[0][:_REASON_WIDTH]
        if status == "max-rounds" and self._turn.run_end is not None:
            rounds = self._turn.run_end.get("rounds")
            limit = self._config.get("tool_max_rounds")
            if isinstance(rounds, int) and isinstance(limit, int):
                reason = f"the tool round limit was reached ({rounds} of {limit})"
        usage = self._turn.usage
        elapsed = usage.elapsed_s
        if elapsed is None and self._turn.started is not None:
            elapsed = max(0.0, ts - self._turn.started)
        meta: list[str] = []
        files = len(self._turn.files)
        meta.append(f"{files} file{'s' if files != 1 else ''} changed")
        if elapsed is not None:
            meta.append(format_elapsed(elapsed))
        if usage.prompt_tokens is not None or usage.completion_tokens is not None:
            total = (usage.prompt_tokens or 0) + (usage.completion_tokens or 0)
            meta.append(f"{format_count(total)} tokens")
        tone = TONE_DONE if status == "completed" else TONE_ATTENTION
        return Line(
            glyph=glyph, word=word, text=reason, tail=" · ".join(meta), tone=tone
        )


def _short_path(path: str, limit: int = 36) -> str:
    """The project path for the header: under the home folder it starts with ~, and a long one
    keeps its last two parts behind an ellipsis."""
    if not path:
        return ""
    home = os.path.expanduser("~")
    shown = (
        "~" + path[len(home) :]
        if home and home != "~" and path.startswith(home)
        else path
    )
    if len(shown) <= limit:
        return shown
    parts = [part for part in shown.replace("\\", "/").split("/") if part]
    return "…/" + "/".join(parts[-2:])


def _place(backend: str) -> str:
    """How the header names the backend: 'local' for the on-machine ones, as the design says."""
    return "local" if backend in _LOCAL_BACKENDS or not backend else backend


_HANDLERS = {
    "session.start": InlineModel._on_session_start,
    "turn.start": InlineModel._on_turn_start,
    "model.request": InlineModel._on_model_request,
    "model.response": InlineModel._on_model_response,
    "tool.start": InlineModel._on_tool_start,
    "tool.call": InlineModel._on_tool_call,
    "approval.request": InlineModel._on_approval_request,
    "approval.decision": InlineModel._on_approval_decision,
    "run.end": InlineModel._on_run_end,
    "turn.usage": InlineModel._on_turn_usage,
    "context.sections": InlineModel._on_context_sections,
    "turn.end": InlineModel._on_turn_end,
    "session.end": InlineModel._on_session_end,
}
