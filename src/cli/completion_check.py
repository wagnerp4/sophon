"""Task mode's two checks before a run may end: the zero-action guard and the pre-completion check.

A small local model often writes its final answer before it has acted, or declares the work done
without looking at the result. The tool loop does not take such an answer as the end of the task.
It sends one short turn instead: first "start working" when nothing was done yet, then a checklist
that asks for evidence. The check is bounded, so a model that will not verify ends the run as
"unverified" and not as "completed". Interactive chat does not pass a gate, so its loop is unchanged.
"""

from __future__ import annotations

from dataclasses import dataclass

DEFAULT_MAX_CHECKS = 2

ZERO_ACTION_NUDGE = (
    "You have not used any tool yet, and this task needs work in the project folder. Start now: "
    "use the shell_* tools to look at the files and make the change. Give your final answer only "
    "after the work is done."
)
CHECKLIST = (
    "Before you finish, check your work. Restate each deliverable of the task in one short line. "
    "For each one, run the command or test that proves it, or list the file, using the tools. Fix "
    "anything missing or failing with the tools. Then reply with a one-line summary."
)

# The outcomes a completion.check event records.
OUTCOME_ZERO_ACTION = "zero-action"
OUTCOME_ASKED = "asked"
OUTCOME_VERIFIED = "verified"
OUTCOME_UNVERIFIED = "unverified"

# The completion status a finished loop reports. Empty when a check did not decide the end.
STATUS_VERIFIED = "verified"
STATUS_UNVERIFIED = "unverified"


@dataclass(frozen=True)
class CompletionDecision:
    """What the loop does with a final answer: end the turn (empty message) or send message."""

    outcome: str
    message: str = ""

    @property
    def continues(self) -> bool:
        """Whether the loop sends the message and goes on instead of ending the turn."""
        return bool(self.message)


class CompletionCheck:
    """One run's completion gate. The loop calls it on each final answer and counts its tool calls.

    At most max_checks checklist turns are sent. The zero-action nudge is sent once, on top of them.
    A final answer is accepted as verified when the model made tool calls after the last checklist
    turn; one that made none after the cap is accepted as unverified.
    """

    def __init__(self, max_checks: int = DEFAULT_MAX_CHECKS) -> None:
        if max_checks < 1:
            raise ValueError(
                "max_checks must be at least 1; pass no gate to turn the checks off"
            )
        self.max_checks = max_checks
        self.checks_sent = 0
        self.actions = 0
        self.status = ""
        self._actions_at_check = 0
        self._nudged = False

    def count_actions(self, calls: int) -> None:
        """Add the tool calls of one model reply, stand-ins included."""
        self.actions += calls

    def on_final_answer(self) -> CompletionDecision:
        """A reply with no tool call: decide whether the run may end on it."""
        if self.actions == 0:
            if not self._nudged:
                self._nudged = True
                return CompletionDecision(OUTCOME_ZERO_ACTION, ZERO_ACTION_NUDGE)
            self.status = STATUS_UNVERIFIED
            return CompletionDecision(OUTCOME_UNVERIFIED)
        if self.checks_sent > 0 and self.actions > self._actions_at_check:
            self.status = STATUS_VERIFIED
            return CompletionDecision(OUTCOME_VERIFIED)
        if self.checks_sent < self.max_checks:
            self.checks_sent += 1
            self._actions_at_check = self.actions
            return CompletionDecision(OUTCOME_ASKED, CHECKLIST)
        self.status = STATUS_UNVERIFIED
        return CompletionDecision(OUTCOME_UNVERIFIED)


def completion_gate(max_checks: int) -> CompletionCheck | None:
    """The gate for a task run, or None when the checks are off (max_checks of 0)."""
    if max_checks < 0:
        raise ValueError("completion checks cannot be negative")
    return CompletionCheck(max_checks) if max_checks > 0 else None
