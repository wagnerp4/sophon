"""Per-attempt measurements, read from what the chat harness already reports.

UsageMeter wraps the completion function the tool loop calls. Everything a RunRecord holds comes
from that wrapper, the loop's outcome, the tool executor, or the checker. Nothing is read from the
model's own account of what it did. A future event-log reader can produce the same RunRecord.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import asdict, dataclass, field
from typing import Any

from backend.openai_compat import TRUNCATED_STOP_REASONS
from cli.agent_runtime import MALFORMED_CALL_STOP, content_to_text, estimate_token_count
from cli.chat_events import budget_event
from cli.completion_check import STATUS_UNVERIFIED
from cli.request_budget import (
    DEFAULT_BUDGET_MARGIN_S,
    DEFAULT_MIN_REQUEST_S,
    budgeted_timeout,
    request_timeout_scope,
)

CompleteFn = Callable[[object, list[dict[str, object]], list[dict] | None], Any]
Clock = Callable[[], float]

STOP_COMPLETED = "completed"
STOP_MAX_ROUNDS = "max-rounds"
STOP_TIMEOUT = "timeout"
STOP_ERROR = "error"
# The last reply was still cut off by the token limit after the loop's continuations.
STOP_TRUNCATED = "truncated"
# The model declared done without evidence, and the completion checks ran out (see cli.completion_check).
STOP_UNVERIFIED = "unverified"
# The turn would not fit the context window even after trimming, so the loop stopped before a call.
STOP_OVERFLOW = "overflow"
# A tool call written in the reply text did not parse, and the retries ran out before a valid call.
STOP_MALFORMED = "malformed-call"


def loop_stop_reason(
    finish_reason: str, rounds: int, max_rounds: int, completion_status: str = ""
) -> str:
    """How a finished tool loop ends. A reply still cut off is not a completed run, whatever the
    round count; the round cap comes next, then a final answer the completion checks never verified."""
    if finish_reason in TRUNCATED_STOP_REASONS:
        return STOP_TRUNCATED
    if finish_reason == "overflow":
        return STOP_OVERFLOW
    if finish_reason == MALFORMED_CALL_STOP:
        return STOP_MALFORMED
    if rounds >= max_rounds:
        return STOP_MAX_ROUNDS
    if completion_status == STATUS_UNVERIFIED:
        return STOP_UNVERIFIED
    return STOP_COMPLETED


class AttemptTimeout(Exception):
    """The attempt's wall-clock budget ran out between two model calls."""


@dataclass
class RunRecord:
    task_id: str
    attempt: int
    passed: bool
    stop_reason: str
    infra_error: bool
    error: str | None
    rounds: int
    tool_calls: int
    invalid_tool_calls: int
    permission_denials: int
    model_calls: int
    input_tokens: int
    output_tokens: int
    tokens_estimated: bool
    wall_s: float
    check_exit: int | None
    check_output: str
    workdir: str | None = None
    extra: dict[str, Any] = field(default_factory=dict)
    # The advisor's spend, apart from the model under test. Zero when the suite ran no advisor.
    advisor_calls: int = 0
    advisor_input_tokens: int = 0
    advisor_output_tokens: int = 0
    # Hook runs in this attempt, and how many of them blocked a call or a reply.
    hook_runs: int = 0
    hook_blocks: int = 0
    # Completion-check turns the harness sent in this attempt (zero-action nudges not counted).
    completion_checks: int = 0

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


class AdvisorMeter:
    """Counts the advisor's completed calls and their reported tokens for one attempt."""

    def __init__(self) -> None:
        self.calls = 0
        self.input_tokens = 0
        self.output_tokens = 0

    def add(self, input_tokens: int, output_tokens: int) -> None:
        self.calls += 1
        self.input_tokens += input_tokens
        self.output_tokens += output_tokens


# Clock jitter allowed when a call's own timeout is read against the budget's limit.
_CUT_SLACK_S = 1.0


def _is_timeout(exc: BaseException) -> bool:
    """A request that ran out of time, whichever layer raised it (socket, urllib or a backend)."""
    return isinstance(exc, TimeoutError) or "timed out" in str(exc).lower()


class UsageMeter:
    """Counts model calls and sums the usage each completion reports. Enforces the time budget.

    Before each call the meter works out what the run has left. It refuses the call when less than
    min_request_s is usable after margin_s is kept back, and otherwise scopes the request timeout to
    the usable time (see cli.request_budget). A call cut by the budget raises AttemptTimeout, not a
    backend failure.

    A backend that reports no token counts is estimated from the text, and `estimated` says so.
    `backend_failed` is set when the completion itself raises, so a dead server reads as an
    infrastructure error and not as a model failure.
    """

    def __init__(
        self,
        complete: CompleteFn,
        *,
        deadline: float | None,
        clock: Clock = time.monotonic,
        margin_s: float = DEFAULT_BUDGET_MARGIN_S,
        min_request_s: float = DEFAULT_MIN_REQUEST_S,
        request_cap_s: float | None = None,
    ) -> None:
        self._complete = complete
        self._deadline = deadline
        self._clock = clock
        self._margin_s = margin_s
        self._min_request_s = min_request_s
        self._request_cap_s = request_cap_s
        self.model_calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.estimated = False
        self.backend_failed = False
        # Replies that carried tool calls: one tool round each. Counted here because the loop's own
        # round count is lost when the loop raises.
        self.tool_replies = 0

    def _plan_request(self, state: object) -> float | None:
        """The request timeout for the next call, or AttemptTimeout when the budget cannot fit one."""
        if self._deadline is None:
            return None
        remaining = self._deadline - self._clock()
        usable = remaining - self._margin_s
        if remaining <= 0:
            self._record_budget(
                state, "stop", None, reason="attempt time budget exhausted"
            )
            raise AttemptTimeout("attempt time budget exhausted")
        if usable < self._min_request_s:
            reason = (
                f"{remaining:.0f} s of the run budget left, {self._margin_s:.0f} s kept for the "
                f"final report, under the {self._min_request_s:.0f} s minimum for a model request"
            )
            self._record_budget(state, "stop", None, reason=reason)
            raise AttemptTimeout(reason)
        backend_id = str(getattr(state, "backend_id", "") or "")
        return budgeted_timeout(backend_id, usable, self._request_cap_s)

    def _cut_by_budget(self, exc: BaseException, timeout_s: float | None) -> bool:
        """True when the call failed by timing out at the budget's own limit, not the backend's."""
        if self._deadline is None or timeout_s is None or not _is_timeout(exc):
            return False
        # The budget's limit ends at deadline - margin; allow a second of clock jitter.
        return self._clock() >= self._deadline - self._margin_s - _CUT_SLACK_S

    def _record_budget(
        self, state: object, kind: str, timeout_s: float | None, *, reason: str = ""
    ) -> None:
        remaining = None if self._deadline is None else self._deadline - self._clock()
        budget_event(
            state,
            kind=kind,
            reason=reason or "model request ran into the run budget",
            remaining_s=None if remaining is None else round(remaining, 3),
            timeout_s=None if timeout_s is None else round(timeout_s, 3),
            min_request_s=self._min_request_s,
            margin_s=self._margin_s,
            model_calls=self.model_calls,
        )

    def __call__(
        self, state: object, messages: list[dict[str, object]], tools: list[dict] | None
    ) -> Any:
        timeout_s = self._plan_request(state)
        self.model_calls += 1
        try:
            with request_timeout_scope(timeout_s):
                result = self._complete(state, messages, tools)
        except Exception as exc:
            if self._cut_by_budget(exc, timeout_s):
                self._record_budget(state, "cut", timeout_s)
                raise AttemptTimeout(
                    f"model request cut at the run budget after {timeout_s:.0f} s"
                ) from exc
            self.backend_failed = True
            raise
        if getattr(result, "tool_calls", None):
            self.tool_replies += 1
        prompt = getattr(result, "prompt_tokens", None)
        completion = getattr(result, "completion_tokens", None)
        if isinstance(prompt, int) and not isinstance(prompt, bool):
            self.input_tokens += prompt
        else:
            self.input_tokens += sum(
                estimate_token_count(content_to_text(message.get("content")))
                for message in messages
            )
            self.estimated = True
        if isinstance(completion, int) and not isinstance(completion, bool):
            self.output_tokens += completion
        else:
            self.output_tokens += estimate_token_count(
                str(getattr(result, "text", "") or "")
            )
            self.estimated = True
        return result
