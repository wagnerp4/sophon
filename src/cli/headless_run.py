"""One agent task run to completion with no TUI and no approval prompts (`sophon-cli run`).

Permissions come only from the spec's allow rules. A call that would ask for approval is denied,
because nobody answers. The shell tools, the executor and the usage meter are the eval agent's
(eval.agent.tools, eval.agent.metrics); the session event log is the chat's.

Exit codes: 0 completed, 1 stopped by a budget (max rounds or timeout), 3 error (the backend or
the sandbox failed). A denied call is not an error: it is counted.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cli.agent_runtime import complete_chat_turn, run_tool_loop
from cli.chat_events import attach_chat_events, end_chat_events, turn_span
from cli.host.event_log import redact_text
from eval.agent.metrics import (
    STOP_COMPLETED,
    STOP_ERROR,
    STOP_MAX_ROUNDS,
    STOP_TIMEOUT,
    AttemptTimeout,
    Clock,
    CompleteFn,
    UsageMeter,
)
from eval.agent.tools import (
    EVAL_TOOLS,
    AttemptState,
    SamplingParams,
    ToolExecutor,
    build_session,
)
from harness.gate import Harness
from harness.policy import Policy

RESULT_SCHEMA = 1

EXIT_COMPLETED = 0
EXIT_BUDGET = 1
EXIT_USAGE = 2
EXIT_ERROR = 3

SYSTEM_PROMPT = (
    "You are running headless in a project folder, with a shell. Use the shell_* tools to read "
    "and change files. Nobody answers questions during the run: finish the task, then reply with "
    "a short summary of what you did."
)


@dataclass(frozen=True)
class RunSpec:
    """Everything one run needs. Recorded in the result, so a run can be reproduced."""

    prompt: str
    backend_id: str
    model: str
    workdir: Path
    max_rounds: int
    max_new_tokens: int
    temperature: float
    top_p: float
    sandbox: str
    allow: tuple[str, ...]
    timeout_s: float
    command_timeout_s: float


@dataclass
class RunReport:
    """The final result of one run. to_json() is the documented result shape."""

    spec: RunSpec
    status: str
    exit_code: int
    final_message: str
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
    event_log: str | None

    def to_json(self) -> dict[str, Any]:
        """The result object. Text is redacted; cost is null because local backends have none."""
        return {
            "schema": RESULT_SCHEMA,
            "status": self.status,
            "exit_code": self.exit_code,
            "final_message": redact_text(self.final_message),
            "error": None if self.error is None else redact_text(self.error),
            "rounds": self.rounds,
            "tool_calls": self.tool_calls,
            "invalid_tool_calls": self.invalid_tool_calls,
            "permission_denials": self.permission_denials,
            "model_calls": self.model_calls,
            "tokens": {
                "input": self.input_tokens,
                "output": self.output_tokens,
                "estimated": self.tokens_estimated,
            },
            "cost_usd": None,
            "wall_s": self.wall_s,
            "event_log": self.event_log,
            "run": {
                "backend": self.spec.backend_id,
                "model": self.spec.model,
                "sandbox": self.spec.sandbox,
                "workdir": str(self.spec.workdir),
                "max_rounds": self.spec.max_rounds,
                "allow": list(self.spec.allow),
            },
        }


def _status_for(stop: str, backend_failed: bool) -> tuple[str, int]:
    """The result status and exit code for the loop's stop reason."""
    if stop == STOP_ERROR or backend_failed:
        return STOP_ERROR, EXIT_ERROR
    if stop == STOP_COMPLETED:
        return STOP_COMPLETED, EXIT_COMPLETED
    return stop, EXIT_BUDGET


def run_headless(
    spec: RunSpec,
    *,
    complete_turn: CompleteFn | None = None,
    clock: Clock = time.monotonic,
) -> RunReport:
    """Run the task once. complete_turn defaults to the chat backend; tests pass a scripted one.

    Nothing the model or the backend does is raised out of here: a failure becomes status "error".
    """
    started = clock()
    harness = Harness(
        project_root=spec.workdir,
        policy=Policy(
            workspace=".", mode="agent", sandbox=spec.sandbox, allow=list(spec.allow)
        ),
    )
    if harness.sandbox_profile is None:
        message = harness.resolve_sandbox().error or "sandbox unavailable"
        return _failed(spec, started, clock, message)
    session = build_session(
        harness, spec.workdir, min(spec.command_timeout_s, spec.timeout_s)
    )
    executor = ToolExecutor(harness, session)
    state = AttemptState(
        backend_id=spec.backend_id,
        server_model=spec.model,
        params=SamplingParams(spec.max_new_tokens, spec.temperature, spec.top_p),
        project_root=spec.workdir,
        tool_max_rounds=spec.max_rounds,
        harness=harness,
        shell_session=session,
    )
    events = attach_chat_events(state, spec.workdir)
    state.events = events
    meter = UsageMeter(
        complete_turn or complete_chat_turn,
        deadline=started + spec.timeout_s,
        clock=clock,
    )
    messages: list[dict[str, object]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": spec.prompt},
    ]
    stop = STOP_COMPLETED
    error: str | None = None
    final = ""
    rounds = 0
    tool_calls = 0
    try:
        with turn_span(state):
            outcome = run_tool_loop(
                state,
                messages,
                tools=list(EVAL_TOOLS),
                execute_tool=executor,
                complete_turn=meter,
            )
        final = outcome.text
        rounds = outcome.rounds
        tool_calls = len(outcome.tools)
        if rounds >= spec.max_rounds:
            stop = STOP_MAX_ROUNDS
    except AttemptTimeout as exc:
        stop = STOP_TIMEOUT
        error = str(exc)
    except Exception as exc:  # noqa: BLE001 - run boundary: the result names the error and exit code 3
        stop = STOP_ERROR
        error = f"{type(exc).__name__}: {exc}"
    event_log = str(events.log.path) if events is not None else None
    end_chat_events(state)
    status, exit_code = _status_for(stop, meter.backend_failed)
    return RunReport(
        spec=spec,
        status=status,
        exit_code=exit_code,
        final_message=final,
        error=error,
        rounds=rounds,
        tool_calls=tool_calls,
        invalid_tool_calls=executor.invalid_calls,
        permission_denials=executor.denials,
        model_calls=meter.model_calls,
        input_tokens=meter.input_tokens,
        output_tokens=meter.output_tokens,
        tokens_estimated=meter.estimated,
        wall_s=round(clock() - started, 3),
        event_log=event_log,
    )


def _failed(spec: RunSpec, started: float, clock: Clock, message: str) -> RunReport:
    """A run that never started its loop: the sandbox did not resolve."""
    return RunReport(
        spec=spec,
        status=STOP_ERROR,
        exit_code=EXIT_ERROR,
        final_message="",
        error=message,
        rounds=0,
        tool_calls=0,
        invalid_tool_calls=0,
        permission_denials=0,
        model_calls=0,
        input_tokens=0,
        output_tokens=0,
        tokens_estimated=False,
        wall_s=round(clock() - started, 3),
        event_log=None,
    )
