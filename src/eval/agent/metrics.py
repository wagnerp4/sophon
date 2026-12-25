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
from cli.completion_check import STATUS_UNVERIFIED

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


class UsageMeter:
    """Counts model calls and sums the usage each completion reports. Enforces the time budget.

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
    ) -> None:
        self._complete = complete
        self._deadline = deadline
        self._clock = clock
        self.model_calls = 0
        self.input_tokens = 0
        self.output_tokens = 0
        self.estimated = False
        self.backend_failed = False
        # Replies that carried tool calls: one tool round each. Counted here because the loop's own
        # round count is lost when the loop raises.
        self.tool_replies = 0

    def __call__(
        self, state: object, messages: list[dict[str, object]], tools: list[dict] | None
    ) -> Any:
        if self._deadline is not None and self._clock() > self._deadline:
            raise AttemptTimeout("attempt time budget exhausted")
        self.model_calls += 1
        try:
            result = self._complete(state, messages, tools)
        except Exception:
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
