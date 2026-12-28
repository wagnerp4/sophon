"""Pending permission requests. Each has an id; an answer is one-shot and matched by that id.

An answer for an unknown, expired or already-answered id changes nothing and is reported as
refused, so the engine denies. The wait on a request can time out, and a timeout denies.
"""

from __future__ import annotations

import os
import secrets
import sys
import threading
import time
from concurrent.futures import Future
from concurrent.futures import TimeoutError as FutureTimeout
from dataclasses import dataclass, field

from cli.host.event_log import capped_text
from harness.approval import (
    DECISION_DENY,
    DECISION_ONCE,
    DECISION_PERSIST,
    PermissionRequest,
)

# The decision a request ends with when nobody answered in time. It denies the tool call.
DECISION_TIMEOUT = "timeout"
SOURCE_UI = "ui"
SOURCE_TIMEOUT = "timeout"
TIMEOUT_ENV = "SOPHON_APPROVAL_TIMEOUT_S"
# What the model is told instead of "declined": nobody refused, so it must not look for a way around.
NO_ANSWER = (
    "error: permission denied (nobody answered in time). This was not run, and the user did not "
    "refuse it. The user seems to be away and is not asked again in this turn. Finish with what you "
    "have, and tell the user what is still waiting for their permission."
)
_ANSWERABLE = frozenset({DECISION_ONCE, DECISION_PERSIST, DECISION_DENY})


def approval_timeout_from_env() -> float | None:
    """SOPHON_APPROVAL_TIMEOUT_S: seconds to wait for an answer. Unset or invalid means no timeout."""
    raw = os.environ.get(TIMEOUT_ENV, "").strip()
    if not raw:
        return None
    try:
        seconds = float(raw)
    except ValueError:
        print(
            f"({TIMEOUT_ENV} is not a number; approvals wait without a timeout)",
            file=sys.stderr,
        )
        return None
    if seconds <= 0:
        print(
            f"({TIMEOUT_ENV} must be positive; approvals wait without a timeout)",
            file=sys.stderr,
        )
        return None
    return seconds


def summary_cut(request: PermissionRequest) -> bool:
    """Whether the event log cuts this request's text. Nobody may approve what they were not shown."""
    return bool(capped_text(str(request.summary))["truncated"])


@dataclass
class PendingApproval:
    request_id: str
    request: PermissionRequest
    timeout_s: float | None
    opened_at: float
    future: Future[str] = field(default_factory=Future)

    @property
    def persist_offered(self) -> bool:
        return self.request.persist_offered

    @property
    def cut(self) -> bool:
        """The views got only a part of the request, so an answer by id can only deny it."""
        return summary_cut(self.request)


def new_request_id() -> str:
    return "apr_" + secrets.token_hex(6)


class ApprovalRegistry:
    """The approvals one session has open. Thread-safe: the answer may come from another thread."""

    def __init__(self, timeout_s: float | None = None, *, clock=time.monotonic) -> None:
        self.timeout_s = timeout_s
        # The last request ran out of time. Nothing more is asked until the next turn starts.
        self.unanswered = False
        self._clock = clock
        self._lock = threading.Lock()
        self._pending: dict[str, PendingApproval] = {}

    def open(self, request: PermissionRequest) -> PendingApproval:
        """Register a request and return it with its new id. Nothing is decided yet."""
        with self._lock:
            request_id = new_request_id()
            while request_id in self._pending:
                request_id = new_request_id()
            pending = PendingApproval(
                request_id=request_id,
                request=request,
                timeout_s=self.timeout_s,
                opened_at=self._clock(),
            )
            self._pending[request_id] = pending
        return pending

    def pending_ids(self) -> list[str]:
        with self._lock:
            return list(self._pending)

    def answer(self, request_id: str, decision: str) -> bool:
        """Answer a pending request by id. False when the id is unknown, expired or answered,
        the decision is not one of once, persist or deny, persist is not offered for it, or the
        request was cut and the answer would allow it."""
        if decision not in _ANSWERABLE:
            return False
        with self._lock:
            pending = self._pending.get(request_id)
            if pending is None:
                return False
            if decision == DECISION_PERSIST and not pending.persist_offered:
                return False
            if decision != DECISION_DENY and pending.cut:
                return False
            del self._pending[request_id]
            pending.future.set_result(decision)
        return True

    def resolve_local(self, pending: PendingApproval, decision: str) -> None:
        """Answer from a prompt that blocks on its own (the terminal, the Textual modal).

        Those prompts predate ids and may answer any choice they show, so the persist rule is not
        applied here. Anything that is not once or persist is a deny.
        """
        with self._lock:
            if pending.request_id not in self._pending:
                return
            del self._pending[pending.request_id]
            pending.future.set_result(
                decision if decision in _ANSWERABLE else DECISION_DENY
            )

    def wait(self, pending: PendingApproval) -> tuple[str, str]:
        """Block for the decision. Returns (decision, source); a timeout is DECISION_TIMEOUT."""
        try:
            decision = pending.future.result(timeout=pending.timeout_s)
            return decision, SOURCE_UI
        except FutureTimeout:
            pass
        with self._lock:
            still_open = self._pending.pop(pending.request_id, None) is not None
            if not still_open:
                # An answer arrived as the time ran out: it stands.
                return pending.future.result(), SOURCE_UI
        self.unanswered = True
        return DECISION_TIMEOUT, SOURCE_TIMEOUT


_process_registry: ApprovalRegistry | None = None


def process_registry() -> ApprovalRegistry:
    """The registry for sessions that have none of their own (a state built outside a session)."""
    global _process_registry
    if _process_registry is None:
        _process_registry = ApprovalRegistry(approval_timeout_from_env())
    return _process_registry
