"""Advisor route: a model with no tools is asked for a short plan or correction at fixed points in the
tool loop, and its reply goes into the executor's next turn as advice. Opt-in via SOPHON_ADVISOR."""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field, replace

from backend.cancellable import RequestCancelled
from cli.host.event_log import capped_text

ADVISOR_ENV = "SOPHON_ADVISOR"
ADVISOR_MODEL_ENV = "SOPHON_ADVISOR_MODEL"
ADVISOR_MAX_SESSION_ENV = "SOPHON_ADVISOR_MAX_SESSION"
ADVISOR_MAX_TURN_ENV = "SOPHON_ADVISOR_MAX_TURN"
ADVISOR_FAILURE_STREAK_ENV = "SOPHON_ADVISOR_FAILURE_STREAK"

DEFAULT_MAX_SESSION = 8
DEFAULT_MAX_TURN = 2
DEFAULT_FAILURE_STREAK = 3
# A turn whose request is shorter than this is not sent to the advisor at turn start.
NONTRIVIAL_TASK_CHARS = 200
ADVICE_MAX_TOKENS = 600
RECENT_ACTIONS = 6
BRIEF_TASK_CHARS = 1500
BRIEF_OUTPUT_CHARS = 1200
ADVICE_REPLY_CHARS = 1200

# Trigger points, in the order a turn can reach them.
TURN_START = "turn-start"
FAILURES = "failures"
LOOP_GUARD = "loop-guard"
BEFORE_DONE = "before-done"

ADVISOR_SYSTEM = (
    "You advise a coding agent that runs the work with tools. You have no tools and cannot "
    "act. Reply in at most six short lines of plain text: a plan step, a correction, or STOP "
    "with the reason. Name the next concrete check to run. Do not write the whole solution."
)


class AdvisorDeclined(Exception):
    """The route is not allowed to call the advisor now (for example the energy cap stopped it)."""


@dataclass(frozen=True)
class AdvisorConfig:
    provider: str
    model: str
    max_session: int = DEFAULT_MAX_SESSION
    max_turn: int = DEFAULT_MAX_TURN
    failure_streak: int = DEFAULT_FAILURE_STREAK


@dataclass
class AdvisorBudget:
    """Advisor calls allowed per session and per turn. A cap of 0 allows none."""

    max_session: int
    max_turn: int
    session_used: int = 0
    turn_used: int = 0

    def start_turn(self) -> None:
        self.turn_used = 0

    def refusal(self) -> str | None:
        """Why the next call is not allowed, or None when it is."""
        if self.session_used >= self.max_session:
            return f"session budget used ({self.session_used}/{self.max_session})"
        if self.turn_used >= self.max_turn:
            return f"turn budget used ({self.turn_used}/{self.max_turn})"
        return None

    def spend(self) -> None:
        self.session_used += 1
        self.turn_used += 1


@dataclass(frozen=True)
class Consult:
    """The result of one consult point: advised (with text), skipped (with reason), or error."""

    trigger: str
    outcome: str
    reason: str = ""
    text: str = ""


@dataclass
class _Action:
    name: str
    args_preview: str
    ok: bool


@dataclass
class TurnState:
    """What the advisor has seen in the current turn."""

    task: str = ""
    actions: list[_Action] = field(default_factory=list)
    failing_output: str = ""
    failure_streak: int = 0
    loop_guard_pending: bool = False
    fired: set[str] = field(default_factory=set)


def _int_env(env: Mapping[str, str], name: str, default: int) -> int:
    try:
        value = int(str(env.get(name, "") or "").strip())
    except ValueError:
        return default
    return value if value >= 0 else default


def parse_advisor_env(
    env: Mapping[str, str] | None = None,
) -> tuple[AdvisorConfig | None, str]:
    """The advisor config from the environment, or None with the reason it is off.

    SOPHON_ADVISOR=on turns the route on; SOPHON_ADVISOR_MODEL=provider:model names the advisor.
    """
    source = os.environ if env is None else env
    if str(source.get(ADVISOR_ENV, "") or "").strip().lower() not in (
        "1",
        "on",
        "true",
        "yes",
    ):
        return None, ""
    named, problem = parse_advisor_model(str(source.get(ADVISOR_MODEL_ENV, "") or ""))
    if named is None:
        return None, f"{ADVISOR_MODEL_ENV} {problem}"
    return (
        replace(
            named,
            max_session=_int_env(source, ADVISOR_MAX_SESSION_ENV, DEFAULT_MAX_SESSION),
            max_turn=_int_env(source, ADVISOR_MAX_TURN_ENV, DEFAULT_MAX_TURN),
            failure_streak=max(
                1, _int_env(source, ADVISOR_FAILURE_STREAK_ENV, DEFAULT_FAILURE_STREAK)
            ),
        ),
        "",
    )


def parse_advisor_model(spec: str) -> tuple[AdvisorConfig | None, str]:
    """An advisor named as provider:model, with the default caps; None and the reason when it is
    not that form. Shared by the environment route and the suite flags."""
    provider, sep, model = str(spec or "").strip().partition(":")
    provider, model = provider.strip().lower(), model.strip()
    if not sep or not provider or not model:
        return None, "must be provider:model (for example anthropic:NAME)"
    return AdvisorConfig(provider=provider, model=model), ""


def task_is_nontrivial(task: str) -> bool:
    return len((task or "").strip()) >= NONTRIVIAL_TASK_CHARS


def build_brief(task: str, trigger: str, detail: str, turn: TurnState) -> str:
    """The compact context sent to the advisor. Every text part is redacted and capped."""
    lines = [
        "Task (the user's request):",
        capped_text(task, BRIEF_TASK_CHARS)["text"],
        f"Checkpoint: {trigger}" + (f" ({detail})" if detail else ""),
    ]
    if turn.actions:
        lines.append("Recent actions, oldest first:")
        for action in turn.actions[-RECENT_ACTIONS:]:
            status = "ok" if action.ok else "failed"
            lines.append(f"- {action.name} {action.args_preview} -> {status}")
    if turn.failing_output:
        lines.append("Latest failing output:")
        lines.append(turn.failing_output)
    return "\n".join(lines)


def advice_message(text: str, trigger: str) -> str:
    """The user-role note that carries the advice into the executor's next turn."""
    clean = capped_text(text, ADVICE_REPLY_CHARS)["text"]
    return (
        f"Advisor note ({trigger}; a stronger model with no tools, so advice and not a tool "
        f"result):\n{clean}\nWeigh it against the task and go on."
    )


class Advisor:
    """One turn's advisor state. ask(messages) returns the advisor's reply text; it may raise
    AdvisorDeclined (not allowed now) or any other error, which the loop reports and survives."""

    def __init__(
        self,
        config: AdvisorConfig,
        budget: AdvisorBudget,
        ask: Callable[[list[dict[str, str]]], str],
        *,
        owns_turns: bool = True,
    ) -> None:
        self.config = config
        self.budget = budget
        self._ask = ask
        self.turn = TurnState()
        # A subagent's advisor shares its parent's budget and must not reset the parent's turn count.
        self._owns_turns = owns_turns

    def begin_turn(self, task: str) -> None:
        if self._owns_turns:
            self.budget.start_turn()
        self.turn = TurnState(task=task)

    def wants(self, trigger: str) -> bool:
        """Whether this checkpoint is due now: it has not fired this turn and is reached."""
        if trigger in self.turn.fired:
            return False
        if trigger == TURN_START:
            return task_is_nontrivial(self.turn.task)
        if trigger == FAILURES:
            return self.turn.failure_streak >= self.config.failure_streak
        if trigger == LOOP_GUARD:
            return self.turn.loop_guard_pending
        return trigger == BEFORE_DONE

    def observe_call(self, name: str, args_preview: str, ok: bool, output: str) -> None:
        """Record one executed (or stood-in) tool call. Feeds the failure streak and the brief."""
        self.turn.actions.append(_Action(name=name, args_preview=args_preview, ok=ok))
        del self.turn.actions[:-RECENT_ACTIONS]
        if ok:
            self.turn.failure_streak = 0
        else:
            self.turn.failure_streak += 1
            self.turn.failing_output = capped_text(output, BRIEF_OUTPUT_CHARS)["text"]

    def note_loop_guard(self) -> None:
        """The repeat guard stopped a call; the next checkpoint asks the advisor."""
        self.turn.loop_guard_pending = True

    def consult(self, trigger: str, detail: str = "") -> Consult:
        """Ask the advisor at this checkpoint, if the budget and the energy cap allow it."""
        if trigger in self.turn.fired:
            return Consult(trigger, "skipped", "already asked this turn")
        # A checkpoint is answered once per turn, refused or not, so a refused one is not retried each round.
        self.turn.fired.add(trigger)
        self.turn.loop_guard_pending = False
        refusal = self.budget.refusal()
        if refusal:
            return Consult(trigger, "skipped", refusal)
        self.budget.spend()
        brief = build_brief(self.turn.task, trigger, detail, self.turn)
        messages = [
            {"role": "system", "content": ADVISOR_SYSTEM},
            {"role": "user", "content": brief},
        ]
        try:
            reply = self._ask(messages)
        except AdvisorDeclined as exc:
            return Consult(trigger, "skipped", str(exc))
        except RequestCancelled:
            # The tool loop sees the stop itself, before its next step.
            return Consult(trigger, "skipped", "stopped by the user")
        except (LookupError, OSError, RuntimeError, TypeError, ValueError) as exc:
            # What the API adapters raise: RuntimeError for HTTP and connection failures, the
            # rest for timeouts and reply shapes. The loop reports it and carries on without advice.
            return Consult(
                trigger,
                "error",
                capped_text(f"{type(exc).__name__}: {exc}", 300)["text"],
            )
        text = capped_text((reply or "").strip(), ADVICE_REPLY_CHARS)["text"]
        if not text:
            return Consult(trigger, "skipped", "empty reply")
        return Consult(trigger, "advised", text=text)
