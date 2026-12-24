"""The hook wire contract: the JSON a hook reads on stdin and the answer it gives (phase 1).

Exit 0 with no output: no change. Exit 0 with a JSON object: the object is applied. Exit 2: a
blocking error; stderr is the reason. Any other exit code, a timeout, a start failure or
unparseable JSON is a failure, and the hook's on_failure decides what it means. This follows the
Claude Code and Codex vocabulary (see docs/direction/hooks.md).
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from typing import Any

from hooks.config import HookSpec

EXIT_OK = 0
EXIT_BLOCK = 2
MAX_REASON_CHARS = 2_000
MAX_CONTEXT_CHARS = 8_000

DECISION_ALLOW = "allow"
DECISION_DENY = "deny"
DECISION_ASK = "ask"
DECISION_BLOCK = "block"
_PERMISSION_VALUES = frozenset({DECISION_ALLOW, DECISION_DENY, DECISION_ASK})


def build_payload(
    event: str, *, session_id: str, cwd: str, **fields: Any
) -> dict[str, Any]:
    """The stdin object: common fields, then the event's own. Values are made JSON-safe here."""
    payload: dict[str, Any] = {
        "session_id": session_id,
        "cwd": cwd,
        "hook_event_name": event,
    }
    for key, value in fields.items():
        payload[key] = _jsonable(value)
    return payload


def _jsonable(value: object) -> Any:
    try:
        return json.loads(json.dumps(value, ensure_ascii=False, default=str))
    except (TypeError, ValueError, RecursionError):
        return repr(value)


@dataclass(frozen=True)
class HookResult:
    """What one hook run said, after the exit-code and JSON rules were applied."""

    spec: HookSpec
    exit_code: int | None
    stdout: str
    stderr: str
    duration_s: float
    timed_out: bool = False
    failure: str = ""  # why the run counts as a failure; "" when it did not fail
    decision: str = ""  # "", allow, deny, ask or block
    reason: str = ""
    additional_context: str = ""

    @property
    def failed(self) -> bool:
        return bool(self.failure)

    @property
    def blocks(self) -> bool:
        """True when this run stops the action: an explicit block, or a failure with on_failure block."""
        if self.decision in (DECISION_DENY, DECISION_BLOCK):
            return True
        return self.failed and self.spec.on_failure == "block"


def interpret(
    spec: HookSpec,
    *,
    exit_code: int | None,
    stdout: str,
    stderr: str,
    duration_s: float,
    timed_out: bool = False,
    start_error: str = "",
) -> HookResult:
    """Apply the exit-code and JSON rules to one run's raw output."""
    base = {
        "spec": spec,
        "exit_code": exit_code,
        "stdout": stdout,
        "stderr": stderr,
        "duration_s": duration_s,
    }
    if timed_out:
        return HookResult(
            **base, timed_out=True, failure=f"timed out after {spec.timeout_s:g}s"
        )
    if start_error:
        return HookResult(**base, failure=f"could not start: {start_error}")
    if exit_code == EXIT_BLOCK:
        reason = _clip(stderr.strip(), MAX_REASON_CHARS) or "blocked by hook"
        return HookResult(**base, decision=_block_word(spec), reason=reason)
    if exit_code != EXIT_OK:
        return HookResult(**base, failure=f"exit code {exit_code}")
    if not stdout.strip():
        return HookResult(**base)
    try:
        data = json.loads(stdout)
    except ValueError:
        return HookResult(**base, failure="stdout is not JSON")
    if not isinstance(data, dict):
        return HookResult(**base, failure="stdout JSON must be an object")
    return _from_object(spec, data, base)


def _block_word(spec: HookSpec) -> str:
    return DECISION_DENY if spec.event == "PreToolUse" else DECISION_BLOCK


def _from_object(
    spec: HookSpec, data: dict[str, Any], base: dict[str, Any]
) -> HookResult:
    specific = data.get("hookSpecificOutput")
    if not isinstance(specific, dict):
        specific = {}
    decision, reason = "", ""
    permission = data.get("permissionDecision", specific.get("permissionDecision"))
    if permission is not None:
        if permission not in _PERMISSION_VALUES:
            return HookResult(
                **base,
                failure=f"permissionDecision {permission!r} is not allow, deny or ask",
            )
        decision = str(permission)
    if data.get("decision") == DECISION_BLOCK:
        decision = _block_word(spec)
    elif data.get("decision") is not None and data.get("decision") != DECISION_BLOCK:
        return HookResult(**base, failure="decision must be 'block' when given")
    raw_reason = data.get("reason", specific.get("reason", ""))
    if raw_reason is not None and not isinstance(raw_reason, str):
        return HookResult(**base, failure="reason must be a string")
    reason = _clip((raw_reason or "").strip(), MAX_REASON_CHARS)
    raw_context = data.get("additionalContext", specific.get("additionalContext", ""))
    if raw_context is not None and not isinstance(raw_context, str):
        return HookResult(**base, failure="additionalContext must be a string")
    context = _clip((raw_context or "").strip(), MAX_CONTEXT_CHARS)
    if decision in (DECISION_DENY, DECISION_BLOCK) and not reason:
        reason = "blocked by hook"
    return HookResult(
        **base, decision=decision, reason=reason, additional_context=context
    )


def _clip(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"... ({len(text) - limit} more characters)"
