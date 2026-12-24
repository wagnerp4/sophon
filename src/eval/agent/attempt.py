"""One headless attempt at one task: fresh workdir, the shell tools, the tool loop, the checker.

The attempt drives cli.agent_runtime.run_tool_loop directly, so it runs the same loop the chat
uses, without the TUI or the chat session state. It never asks for approval: a call the harness
would prompt for is denied, and the run records the denial.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path

from cli.agent_runtime import complete_chat_turn, run_tool_loop
from eval.agent.metrics import (
    STOP_COMPLETED,
    STOP_ERROR,
    STOP_MAX_ROUNDS,
    STOP_TIMEOUT,
    AttemptTimeout,
    Clock,
    CompleteFn,
    RunRecord,
    UsageMeter,
)
from eval.agent.task import AgentTask
from eval.agent.tools import (
    EVAL_TOOLS,
    AttemptState,
    SamplingParams,
    ToolExecutor,
    build_harness,
    build_session,
)
from eval.agent.workdir import (
    DEFAULT_CHECK_TIMEOUT_S,
    make_workdir,
    remove_workdir,
    run_checker,
)

SYSTEM_PROMPT = (
    "You are working in a project folder on a shell. Use the shell_* tools to read and change "
    "files. Nobody answers questions during the task: finish the work in the folder, then reply "
    "with a one-line summary. Only the files in the folder are checked."
)


@dataclass(frozen=True)
class AttemptSpec:
    """The harness under test for a set of attempts. Recorded in every report."""

    backend_id: str
    model: str
    temperature: float = 0.0
    top_p: float = 1.0
    max_new_tokens: int = 1024
    sandbox: str = "workspace-write"
    command_timeout_s: float = 120.0
    check_timeout_s: float = DEFAULT_CHECK_TIMEOUT_S


@dataclass
class AttemptResult:
    record: RunRecord
    transcript: list[dict[str, object]]


def run_attempt(
    task: AgentTask,
    spec: AttemptSpec,
    attempt: int,
    *,
    scratch_root: Path,
    complete_turn: CompleteFn | None = None,
    keep_workdir: bool = False,
    clock: Clock = time.monotonic,
) -> AttemptResult:
    """Run one attempt in a fresh workdir and grade the state it ends in.

    complete_turn defaults to the chat backend; tests pass a scripted one. Anything the model or
    the backend does wrong is recorded in the RunRecord and never raised, so a suite keeps going.
    """
    started = clock()
    deadline = started + task.budget.timeout_s
    base = complete_turn or complete_chat_turn
    try:
        workdir = make_workdir(task, parent=scratch_root)
    except OSError as exc:
        return AttemptResult(
            _infra_record(task, attempt, started, clock, f"workdir: {exc}"), []
        )
    harness = build_harness(workdir, spec.sandbox)
    if harness.sandbox_profile is None:
        message = harness.resolve_sandbox().error or "sandbox unavailable"
        _discard(workdir, keep_workdir)
        return AttemptResult(_infra_record(task, attempt, started, clock, message), [])
    timeout_s = min(spec.command_timeout_s, task.budget.timeout_s)
    session = build_session(harness, workdir, timeout_s)
    executor = ToolExecutor(harness, session)
    meter = UsageMeter(base, deadline=deadline, clock=clock)
    state = AttemptState(
        backend_id=spec.backend_id,
        server_model=spec.model,
        params=SamplingParams(spec.max_new_tokens, spec.temperature, spec.top_p),
        project_root=workdir,
        tool_max_rounds=task.budget.max_rounds,
        harness=harness,
        shell_session=session,
    )
    messages: list[dict[str, object]] = [
        {"role": "system", "content": SYSTEM_PROMPT},
        {"role": "user", "content": task.instruction},
    ]
    stop = STOP_COMPLETED
    error: str | None = None
    rounds = 0
    tool_calls = 0
    try:
        outcome = run_tool_loop(
            state,
            messages,
            tools=list(EVAL_TOOLS),
            execute_tool=executor,
            complete_turn=meter,
        )
        rounds = outcome.rounds
        tool_calls = len(outcome.tools)
        messages = outcome.working
        if rounds >= task.budget.max_rounds:
            stop = STOP_MAX_ROUNDS
    except AttemptTimeout as exc:
        stop = STOP_TIMEOUT
        error = str(exc)
    except Exception as exc:  # noqa: BLE001 - attempt boundary: the suite goes on, the record names the error
        stop = STOP_ERROR
        error = f"{type(exc).__name__}: {exc}"

    check_exit: int | None = None
    check_output = ""
    passed = False
    if stop not in (STOP_TIMEOUT, STOP_ERROR):
        check = run_checker(
            task, workdir, scratch_root / "checks", timeout_s=spec.check_timeout_s
        )
        passed = check.passed
        check_exit = check.exit_code
        check_output = check.output
    record = RunRecord(
        task_id=task.id,
        attempt=attempt,
        passed=passed,
        stop_reason=stop,
        infra_error=meter.backend_failed or stop == STOP_ERROR,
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
        check_exit=check_exit,
        check_output=check_output,
        workdir=str(workdir) if keep_workdir else None,
    )
    _discard(workdir, keep_workdir)
    return AttemptResult(record, messages)


def _infra_record(
    task: AgentTask, attempt: int, started: float, clock: Clock, message: str
) -> RunRecord:
    return RunRecord(
        task_id=task.id,
        attempt=attempt,
        passed=False,
        stop_reason=STOP_ERROR,
        infra_error=True,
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
        check_exit=None,
        check_output="",
    )


def _discard(workdir: Path, keep: bool) -> None:
    if not keep:
        remove_workdir(workdir)
