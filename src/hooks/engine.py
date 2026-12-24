"""Select the hooks for an event, run them in config order, and combine their answers.

A block stops the run at once, so later hooks do not run for an action already refused. Each run
is passed to ``on_run`` (the event log), whether or not it blocked.
"""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from hooks.config import HookSpec
from hooks.contract import DECISION_ALLOW, HookResult, build_payload
from hooks.runner import Confine, run_hook

RunLog = Callable[[HookResult, dict[str, object]], None]


@dataclass(frozen=True)
class EventVerdict:
    """What the hooks for a non-PreToolUse event said. contexts are text for the model."""

    blocked: bool = False
    reason: str = ""
    contexts: tuple[str, ...] = ()
    runs: tuple[HookResult, ...] = field(default=())


@dataclass(frozen=True)
class PreToolVerdict:
    """What the PreToolUse hooks decided for one tool call.

    decision: "deny" stops the call with reason; "allow" lets the gate skip its ask prompt (a
    deny rule still stands); "" means no hook had an opinion.
    """

    decision: str = ""
    reason: str = ""
    runs: tuple[HookResult, ...] = field(default=())


class HookEngine:
    """Runs the configured hooks for one session. Holds no state between events."""

    def __init__(
        self,
        specs: tuple[HookSpec, ...],
        *,
        session_id: str,
        cwd: Path,
        confine: Confine | None = None,
        on_run: RunLog | None = None,
    ) -> None:
        self.specs = tuple(specs)
        self.session_id = session_id
        self.cwd = Path(cwd)
        self.confine = confine
        self.on_run = on_run
        # SessionStart context, given to the first prompt of the session and then dropped.
        self._session_context: list[str] = []

    def keep_session_context(self, contexts: tuple[str, ...]) -> None:
        self._session_context.extend(contexts)

    def take_session_context(self) -> list[str]:
        taken, self._session_context = self._session_context, []
        return taken

    def run_event(
        self, event: str, fields: dict[str, object], *, tool: str = ""
    ) -> EventVerdict:
        """Run the hooks for an event other than PreToolUse, in config order.

        A block stops the run. On PostToolUse a block cannot stop the call, which already ran, so it
        becomes context for the model instead.
        """
        if not self.has(event):
            return EventVerdict()
        payload = build_payload(
            event, session_id=self.session_id, cwd=str(self.cwd), **fields
        )
        text = _dumps(payload)
        runs: list[HookResult] = []
        contexts: list[str] = []
        for spec in self.specs:
            if spec.event != event or (tool and not spec.matches_tool(tool)):
                continue
            result = run_hook(spec, text, cwd=self.cwd, confine=self.confine)
            if self.on_run is not None:
                self.on_run(result, {"event": event, "tool": tool})
            runs.append(result)
            if result.additional_context:
                contexts.append(result.additional_context)
            if result.blocks and event != "PostToolUse":
                return EventVerdict(True, _reason(result), tuple(contexts), tuple(runs))
            if result.blocks:
                contexts.append(
                    f"hook {spec.origin} blocked this result: {_reason(result)}"
                )
        return EventVerdict(False, "", tuple(contexts), tuple(runs))

    def has(self, event: str) -> bool:
        """True when at least one hook is configured for this event (skips building payloads)."""
        return any(spec.event == event for spec in self.specs)

    def pre_tool_use(self, tool: str, tool_input: dict[str, object]) -> PreToolVerdict:
        """Run PreToolUse hooks that match the tool. Stops at the first deny."""
        if not self.has("PreToolUse"):
            return PreToolVerdict()
        payload = build_payload(
            "PreToolUse",
            session_id=self.session_id,
            cwd=str(self.cwd),
            tool_name=tool,
            tool_input=tool_input,
        )
        runs: list[HookResult] = []
        allowed = False
        for spec in self.specs:
            if spec.event != "PreToolUse" or not spec.matches_tool(tool):
                continue
            result = self._run(spec, payload, tool)
            runs.append(result)
            if result.blocks:
                return PreToolVerdict("deny", _reason(result), tuple(runs))
            if result.decision == DECISION_ALLOW:
                allowed = True
        return PreToolVerdict(DECISION_ALLOW if allowed else "", "", tuple(runs))

    def _run(self, spec: HookSpec, payload: dict[str, object], tool: str) -> HookResult:
        result = run_hook(spec, _dumps(payload), cwd=self.cwd, confine=self.confine)
        if self.on_run is not None:
            self.on_run(result, {"event": spec.event, "tool": tool})
        return result


def _reason(result: HookResult) -> str:
    if result.reason:
        return result.reason
    if result.failure:
        return f"hook failed: {result.failure}"
    return "blocked by hook"


def _dumps(payload: dict[str, object]) -> str:
    return json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
