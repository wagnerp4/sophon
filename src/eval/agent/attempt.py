"""One headless attempt at one task: fresh workdir, the shell tools, the tool loop, the checker.

The attempt drives cli.agent_runtime.run_tool_loop directly, so it runs the same loop the chat
uses, without the TUI or the chat session state. It never asks for approval: a call the harness
would prompt for is denied, and the run records the denial.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace

from cli.advisor import Advisor, AdvisorBudget, AdvisorConfig
from cli.advisor_call import advisor_complete
from cli.agent_runtime import complete_chat_turn, run_tool_loop
from cli.completion_check import DEFAULT_MAX_CHECKS, completion_gate
from cli.turn_compact import TASK_CONTEXT_LENGTH, task_turn_budget
from eval.agent.hooks import SuiteHooks, attach_suite_hooks
from eval.agent.metrics import (
    STOP_COMPLETED,
    STOP_ERROR,
    STOP_TIMEOUT,
    AdvisorMeter,
    AttemptTimeout,
    Clock,
    CompleteFn,
    RunRecord,
    UsageMeter,
    loop_stop_reason,
)
from eval.agent.task import AgentTask
from eval.agent.tools import (
    AttemptState,
    SamplingParams,
    ToolExecutor,
    build_harness,
    build_session,
    task_tools,
)
from eval.agent.workdir import (
    DEFAULT_CHECK_TIMEOUT_S,
    make_workdir,
    remove_workdir,
    run_checker,
)
from hooks.contract import HookResult
from integrations.shell.write_file import task_write_tip

_PROMPT_BASE = (
    "You are working in a project folder on a shell. Use the shell_* tools to read and change "
    "files. Nobody answers questions during the task: finish the work in the folder, then reply "
    "with a one-line summary. Only the files in the folder are checked.\n"
)
SYSTEM_PROMPT = _PROMPT_BASE + "\n".join(task_write_tip(False))


def system_prompt(system_extra: str | None = None, *, write_tool: bool = False) -> str:
    """The attempt's system prompt: the write tip for the switch, then optional extra text after a blank line."""
    base = _PROMPT_BASE + "\n".join(task_write_tip(write_tool))
    extra = (system_extra or "").strip()
    return base if not extra else f"{base}\n\n{extra}"


@dataclass(frozen=True)
class AttemptSpec:
    """The harness under test for a set of attempts. Recorded in every report."""

    backend_id: str
    model: str
    temperature: float = 0.0
    top_p: float = 1.0
    max_new_tokens: int = 2048
    sandbox: str = "workspace-write"
    # allow (the default) or strict: whether a command may create plain entries at the workspace
    # root (see sandbox_profile.ROOT_CREATE_MODES). root_create_explicit: the user chose it on the
    # command line; an explicit allow the route cannot keep is an error, the default falls back.
    root_create: str = "allow"
    root_create_explicit: bool = False
    command_timeout_s: float = 120.0
    check_timeout_s: float = DEFAULT_CHECK_TIMEOUT_S
    # The advisor every attempt runs with, or None for none. It is part of the suite, not the
    # environment: SOPHON_ADVISOR does not reach an eval run.
    advisor: AdvisorConfig | None = None
    # The hooks every attempt runs with, or None for none: the file the suite names, nothing more.
    hooks: SuiteHooks | None = None
    # Completion checks per attempt (cli.completion_check): 0 turns them off, as before they existed.
    completion_checks: int = DEFAULT_MAX_CHECKS
    # The model's context window, for the in-turn trim-or-stop check (cli.turn_compact).
    context_length: int = TASK_CONTEXT_LENGTH
    # Offer the write_file tool (integrations.shell.write_file). Off by default, as the chat's editor is.
    write_tool: bool = False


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
    energy_root: Path | None = None,
    system_extra: str | None = None,
) -> AttemptResult:
    """Run one attempt in a fresh workdir and grade the state it ends in.

    complete_turn defaults to the chat backend; tests pass a scripted one. Anything the model or
    the backend does wrong is recorded in the RunRecord and never raised, so a suite keeps going.
    energy_root is the folder whose energy ledger records advisor spend. It must outlive the
    attempt's workdir, so the suite passes the sophon checkout. Needed when spec.advisor is set.
    system_extra is appended to the system prompt, for example a draft skill under test.
    """
    if spec.advisor is not None and energy_root is None:
        raise ValueError(
            "an advisor run needs energy_root, where its spend is recorded"
        )
    started = clock()
    deadline = started + task.budget.timeout_s
    base = complete_turn or complete_chat_turn
    try:
        workdir = make_workdir(task, parent=scratch_root)
    except OSError as exc:
        return AttemptResult(
            _infra_record(task, attempt, started, clock, f"workdir: {exc}"), []
        )
    harness = build_harness(workdir, spec.sandbox, write_tool=spec.write_tool)
    if harness.sandbox_profile is None:
        message = harness.resolve_sandbox().error or "sandbox unavailable"
        _discard(workdir, keep_workdir)
        return AttemptResult(_infra_record(task, attempt, started, clock, message), [])
    timeout_s = min(spec.command_timeout_s, task.budget.timeout_s)
    session = build_session(
        harness,
        workdir,
        timeout_s,
        root_create=spec.root_create == "allow",
        root_create_explicit=spec.root_create_explicit,
    )
    executor = ToolExecutor(harness, session, write_tool=spec.write_tool)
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
    advisor_meter = AdvisorMeter()
    advisor = _attempt_advisor(spec.advisor, state, energy_root, advisor_meter)
    hook_runs: list[HookResult] = []
    if spec.hooks is not None:
        attach_suite_hooks(state, harness, workdir, spec.hooks, hook_runs)
    messages: list[dict[str, object]] = [
        {
            "role": "system",
            "content": system_prompt(system_extra, write_tool=spec.write_tool),
        },
        {"role": "user", "content": task.instruction},
    ]
    gate = completion_gate(spec.completion_checks)
    stop = STOP_COMPLETED
    error: str | None = None
    rounds = 0
    tool_calls = 0
    try:
        outcome = run_tool_loop(
            state,
            messages,
            tools=list(task_tools(spec.write_tool)),
            execute_tool=executor,
            complete_turn=meter,
            advisor=advisor,
            gate=gate,
            budget=task_turn_budget(state, context_length=spec.context_length),
        )
        rounds = outcome.rounds
        tool_calls = len(outcome.tools)
        messages = outcome.working
        stop = loop_stop_reason(
            outcome.stop_reason,
            rounds,
            task.budget.max_rounds,
            outcome.completion_status,
        )
    except AttemptTimeout as exc:
        stop = STOP_TIMEOUT
        error = str(exc)
    except Exception as exc:  # noqa: BLE001 - attempt boundary: the suite goes on, the record names the error
        stop = STOP_ERROR
        error = f"{type(exc).__name__}: {exc}"
    if error is not None:
        # The loop never returned, so its counts are lost: take them from what actually ran.
        rounds = meter.tool_replies
        tool_calls = executor.calls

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
        advisor_calls=advisor_meter.calls,
        advisor_input_tokens=advisor_meter.input_tokens,
        advisor_output_tokens=advisor_meter.output_tokens,
        hook_runs=len(hook_runs),
        hook_blocks=sum(1 for run in hook_runs if run.blocks),
        completion_checks=gate.checks_sent if gate is not None else 0,
    )
    _discard(workdir, keep_workdir)
    return AttemptResult(record, messages)


def _attempt_advisor(
    config: AdvisorConfig | None,
    state: AttemptState,
    energy_root: Path | None,
    meter: AdvisorMeter,
) -> Advisor | None:
    """The advisor for one attempt: its own budget (an attempt is one session), and spend that is
    ledgered under energy_root, not under the workdir that is removed after the attempt."""
    if config is None or energy_root is None:
        return None
    ledger_state = SimpleNamespace(
        project_root=energy_root, events=state.events, memory_session=""
    )
    budget = AdvisorBudget(max_session=config.max_session, max_turn=config.max_turn)
    return Advisor(
        config,
        budget,
        lambda messages: advisor_complete(
            ledger_state, config, messages, on_usage=meter.add
        ),
    )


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
