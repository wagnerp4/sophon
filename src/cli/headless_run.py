"""`sophon-cli run`: one agent task run to completion, with no TUI and no approval prompts.

Permissions come only from the --allow rules given on the command line. A call that would ask
for approval is denied, because nobody answers. The shell tools, the executor and the usage meter
are the eval agent's (eval.agent.tools, eval.agent.metrics); the session event log is the chat's.

Exit codes: 0 completed, 1 stopped short (a budget: max rounds or timeout; a reply still cut off
by the token limit, status "truncated"; or a final answer the completion checks never verified,
status "unverified"), 2 usage error, 3 error (the backend or the sandbox failed). A denied call is
not an error: it is counted.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TextIO

from cli.agent_runtime import complete_chat_turn, run_tool_loop
from cli.chat_events import attach_chat_events, end_chat_events, turn_span
from cli.completion_check import DEFAULT_MAX_CHECKS, completion_gate
from cli.hook_wiring import apply_prompt_hook, attach_hooks
from cli.host.event_log import redact_text
from cli.request_budget import DEFAULT_BUDGET_MARGIN_S, DEFAULT_MIN_REQUEST_S
from cli.tool_switches import turned_off
from cli.turn_compact import TASK_CONTEXT_LENGTH, task_turn_budget
from cli.turn_events import run_ended
from eval.agent.metrics import (
    STOP_COMPLETED,
    STOP_ERROR,
    STOP_TIMEOUT,
    AttemptTimeout,
    Clock,
    CompleteFn,
    UsageMeter,
    loop_stop_reason,
)
from eval.agent.tools import (
    AttemptState,
    SamplingParams,
    ToolExecutor,
    build_session,
    task_tools,
)
from harness.gate import Harness
from harness.policy import Policy
from integrations.shell.tools import TASK_WRITE_TIP
from integrations.shell.write_file import (
    WRITE_FILE,
    resolve_write_tool,
    task_write_tip,
    write_max_bytes,
)
from utils.device.env_bootstrap import load_sophon_dotenv

# Local servers only, as in eval-agent: a cloud API would spend money without a decision.
LOCAL_BACKENDS = ("lmstudio", "ollama")
OUTPUT_FORMATS = ("text", "json", "stream-json")
DEFAULT_MAX_ROUNDS = 10
RESULT_SCHEMA = 1

EXIT_COMPLETED = 0
EXIT_BUDGET = 1
EXIT_USAGE = 2
EXIT_ERROR = 3

_SYSTEM_BASE = (
    "You are running headless in a project folder, with a shell. Use the shell_* tools to read "
    "and change files. Nobody answers questions during the run: finish the task, then reply with "
    "a short summary of what you did.\n"
)
SYSTEM_PROMPT = _SYSTEM_BASE + "\n".join(TASK_WRITE_TIP)


def system_prompt(write_tool: bool) -> str:
    """The run's system prompt: the write tip for the switch."""
    return _SYSTEM_BASE + "\n".join(task_write_tip(write_tool))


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
    # Hook files given on the command line. User hooks always load; the repo's only when trusted.
    hook_files: tuple[Path, ...] = ()
    # Completion checks before the run may end; 0 turns them off (cli.completion_check).
    completion_checks: int = DEFAULT_MAX_CHECKS
    # The model's context window, for the in-turn check that trims or stops an over-full turn.
    context_length: int = TASK_CONTEXT_LENGTH
    # The time budget's parts (cli.request_budget): the least usable time a model call may start
    # with, the time kept back for the report, and the configured cap on one request (None keeps
    # the backend's 600 s default). A backend's env override caps the request either way.
    min_request_s: float = DEFAULT_MIN_REQUEST_S
    budget_margin_s: float = DEFAULT_BUDGET_MARGIN_S
    request_timeout_s: float | None = None
    # Offer write_file (integrations.shell.write_file) and allow it: a headless run has no one to ask.
    write_tool: bool = False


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
    completion_checks: int = 0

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
            "completion_checks": self.completion_checks,
            "wall_s": self.wall_s,
            "event_log": self.event_log,
            "run": {
                "backend": self.spec.backend_id,
                "model": self.spec.model,
                "sandbox": self.spec.sandbox,
                "workdir": str(self.spec.workdir),
                "max_rounds": self.spec.max_rounds,
                "completion_checks_max": self.spec.completion_checks,
                "context_length": self.spec.context_length,
                "min_request_s": self.spec.min_request_s,
                "budget_margin_s": self.spec.budget_margin_s,
                "request_timeout_s": self.spec.request_timeout_s,
                "allow": list(self.spec.allow),
                "write_tool": {
                    "enabled": self.spec.write_tool,
                    "max_bytes": write_max_bytes() if self.spec.write_tool else None,
                },
                "hooks": [str(path) for path in self.spec.hook_files],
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
    event_mirror: TextIO | None = None,
) -> RunReport:
    """Run the task once. complete_turn defaults to the chat backend; tests pass a scripted one.

    event_mirror receives every event line as it is written (stream-json).

    Nothing the model or the backend does is raised out of here: a failure becomes status "error".
    """
    started = clock()
    harness = Harness(
        project_root=spec.workdir,
        policy=Policy(
            workspace=".",
            mode="agent",
            sandbox=spec.sandbox,
            allow=[*spec.allow, *([WRITE_FILE] if spec.write_tool else [])],
        ),
    )
    if turned_off("SOPHON_SHELL_TOOLS"):
        return _failed(spec, started, clock, "the shell is switched off (SOPHON_SHELL_TOOLS), and a run works through it")  # fmt: skip
    if harness.sandbox_profile is None:
        message = harness.resolve_sandbox().error or "sandbox unavailable"
        return _failed(spec, started, clock, message)
    session = build_session(
        harness, spec.workdir, min(spec.command_timeout_s, spec.timeout_s)
    )
    executor = ToolExecutor(harness, session, write_tool=spec.write_tool)
    state = AttemptState(
        backend_id=spec.backend_id,
        server_model=spec.model,
        params=SamplingParams(spec.max_new_tokens, spec.temperature, spec.top_p),
        project_root=spec.workdir,
        tool_max_rounds=spec.max_rounds,
        harness=harness,
        shell_session=session,
    )
    events = attach_chat_events(state, spec.workdir, mirror=event_mirror)
    state.events = events
    attach_hooks(state, spec.workdir, events=events, cli_paths=spec.hook_files)
    meter = UsageMeter(
        complete_turn or complete_chat_turn,
        deadline=started + spec.timeout_s,
        clock=clock,
        margin_s=spec.budget_margin_s,
        min_request_s=spec.min_request_s,
        request_cap_s=spec.request_timeout_s,
    )
    messages: list[dict[str, object]] = [
        {"role": "system", "content": system_prompt(spec.write_tool)},
        {"role": "user", "content": spec.prompt},
    ]
    blocked = apply_prompt_hook(state, messages)
    if blocked:
        # No one is there to answer for the prompt: the run ends as an error, with the reason.
        run_ended(state, status=STOP_ERROR, rounds=0, tool_calls=0, error="prompt blocked by hook")
        end_chat_events(state)
        return _failed(spec, started, clock, f"prompt blocked by hook: {blocked}")
    gate = completion_gate(spec.completion_checks)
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
                tools=list(task_tools(spec.write_tool)),
                execute_tool=executor,
                complete_turn=meter,
                gate=gate,
                budget=task_turn_budget(state, context_length=spec.context_length),
            )
        final = outcome.text
        rounds = outcome.rounds
        tool_calls = len(outcome.tools)
        stop = loop_stop_reason(
            outcome.stop_reason, rounds, spec.max_rounds, outcome.completion_status
        )
    except AttemptTimeout as exc:
        stop = STOP_TIMEOUT
        error = str(exc)
    except Exception as exc:  # noqa: BLE001 - run boundary: the result names the error and exit code 3
        stop = STOP_ERROR
        error = f"{type(exc).__name__}: {exc}"
    if error is not None:
        # The loop never returned, so its counts are lost: take them from what actually ran.
        rounds = meter.tool_replies
        tool_calls = executor.calls
    event_log = (
        None if events is None or events.log.path is None else str(events.log.path)
    )
    status, exit_code = _status_for(stop, meter.backend_failed)
    run_ended(state, status=status, rounds=rounds, tool_calls=tool_calls, error=error)
    end_chat_events(state)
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
        completion_checks=gate.checks_sent if gate is not None else 0,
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


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sophon-cli run",
        description=(
            "Run one agent task to completion with no prompts. Permissions come only from --allow; "
            "a call that would ask is denied. Exit: 0 completed, 1 stopped by a budget, "
            "2 usage error, 3 error."
        ),
    )
    parser.add_argument(
        "--prompt", required=True, help="task text, or - to read it from stdin"
    )
    parser.add_argument(
        "--output-format",
        choices=OUTPUT_FORMATS,
        default="text",
        help=(
            "text: the final message; json: one result object on stdout; "
            "stream-json: session events as JSONL, then the result as the last line"
        ),
    )
    parser.add_argument("--backend", choices=LOCAL_BACKENDS, default="lmstudio")
    parser.add_argument(
        "--model", required=True, help="model name as the server lists it"
    )
    parser.add_argument(
        "--max-rounds",
        type=int,
        default=DEFAULT_MAX_ROUNDS,
        metavar="N",
        help=f"tool rounds before a final answer is forced (default: {DEFAULT_MAX_ROUNDS})",
    )
    parser.add_argument(
        "--timeout-s",
        type=float,
        default=900.0,
        help="wall-clock budget for the run (default: 900)",
    )
    parser.add_argument(
        "--command-timeout-s",
        type=float,
        default=120.0,
        help="per shell command (default: 120)",
    )
    parser.add_argument(
        "--min-request-s",
        type=float,
        default=DEFAULT_MIN_REQUEST_S,
        help=(
            "a model call is not started with less than this usable (default: "
            f"{DEFAULT_MIN_REQUEST_S:.0f}); the run then ends as timeout"
        ),
    )
    parser.add_argument(
        "--budget-margin-s",
        type=float,
        default=DEFAULT_BUDGET_MARGIN_S,
        help=(
            "time kept back from --timeout-s for the final write and report, so no call runs "
            f"into it (default: {DEFAULT_BUDGET_MARGIN_S:.0f})"
        ),
    )
    parser.add_argument(
        "--request-timeout-s",
        type=float,
        default=None,
        metavar="S",
        help=(
            "cap on one model request, replacing the backend's 600 s default; a backend's env "
            "override (SOPHON_LM_STUDIO_TIMEOUT_S and siblings) still caps it (default: the "
            "backend's default). Each request is also shortened to the time left in --timeout-s"
        ),
    )
    parser.add_argument(
        "--max-new-tokens", type=int, default=2048, help="per model call"
    )
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--top-p", type=float, default=1.0)
    parser.add_argument(
        "--sandbox-profile",
        default="workspace-write",
        metavar="NAME",
        help="sandbox profile for the shell tools (default: workspace-write)",
    )
    parser.add_argument(
        "--workdir",
        default=".",
        help="folder the shell tools start in and stay in (default: current folder)",
    )
    parser.add_argument(
        "--allow",
        action="append",
        default=[],
        metavar="RULE",
        help="allow a tool without asking, e.g. shell_exec; repeat for more (default: none)",
    )
    parser.add_argument(
        "--write-tool",
        choices=("on", "off"),
        default=None,
        help=(
            "offer and allow the write_file tool, which writes a whole file under the project "
            "rules (default: SOPHON_TASK_WRITE_TOOLS, else off)"
        ),
    )
    parser.add_argument(
        "--completion-checks",
        type=int,
        default=DEFAULT_MAX_CHECKS,
        metavar="N",
        help=(
            "checklist turns before a final answer is accepted, and a zero-action nudge "
            f"(default: {DEFAULT_MAX_CHECKS}; 0 turns both off). Ending without evidence after "
            "the last turn is status unverified"
        ),
    )
    parser.add_argument(
        "--context-length",
        type=int,
        default=TASK_CONTEXT_LENGTH,
        metavar="TOKENS",
        help=f"the model's context window (default: {TASK_CONTEXT_LENGTH}); an over-full turn "
        "trims older tool results, then stops",
    )
    parser.add_argument(
        "--hooks",
        action="append",
        default=[],
        metavar="FILE",
        help="a hooks.yaml to run with this task; repeat for more. User hooks always load; "
        "the repo's .sophon/hooks.yaml only when the repo is trusted (/rules trust)",
    )
    return parser


def _read_prompt(raw: str) -> str:
    return sys.stdin.read() if raw == "-" else raw


def main(
    argv: list[str] | None = None,
    *,
    stdout: TextIO | None = None,
    complete_turn: CompleteFn | None = None,
) -> int:
    """Parse argv, run the task, print the result. Returns the exit code.

    complete_turn replaces the chat backend; tests pass a scripted one.
    """
    load_sophon_dotenv()
    parser = build_parser()
    args = parser.parse_args(argv)
    out = stdout if stdout is not None else sys.stdout
    prompt = _read_prompt(args.prompt).strip()
    if not prompt:
        parser.error("--prompt is empty")
    workdir = Path(args.workdir).expanduser().resolve()
    if not workdir.is_dir():
        parser.error(f"--workdir is not a folder: {workdir}")
    if args.max_rounds < 1:
        parser.error("--max-rounds must be at least 1")
    if args.timeout_s <= 0 or args.command_timeout_s <= 0:
        parser.error("--timeout-s and --command-timeout-s must be positive")
    if args.min_request_s <= 0:
        parser.error("--min-request-s must be positive")
    if args.budget_margin_s < 0:
        parser.error("--budget-margin-s cannot be negative")
    if args.request_timeout_s is not None and args.request_timeout_s <= 0:
        parser.error("--request-timeout-s must be positive")
    if args.completion_checks < 0:
        parser.error("--completion-checks cannot be negative")
    if args.context_length < 1:
        parser.error("--context-length must be positive")
    try:
        write_tool = resolve_write_tool(args.write_tool)
        if write_tool:
            write_max_bytes()  # validates SOPHON_TASK_WRITE_MAX_BYTES before the run starts
    except ValueError as exc:
        parser.error(str(exc))
    hook_files = tuple(Path(raw).expanduser().resolve() for raw in args.hooks)
    for path in hook_files:
        if not path.is_file():
            parser.error(f"--hooks is not a file: {path}")
    spec = RunSpec(
        prompt=prompt,
        backend_id=args.backend,
        model=args.model,
        workdir=workdir,
        max_rounds=args.max_rounds,
        max_new_tokens=args.max_new_tokens,
        temperature=args.temperature,
        top_p=args.top_p,
        sandbox=args.sandbox_profile,
        allow=tuple(args.allow),
        timeout_s=args.timeout_s,
        command_timeout_s=args.command_timeout_s,
        hook_files=hook_files,
        completion_checks=args.completion_checks,
        context_length=args.context_length,
        min_request_s=args.min_request_s,
        budget_margin_s=args.budget_margin_s,
        request_timeout_s=args.request_timeout_s,
        write_tool=write_tool,
    )
    mirror = out if args.output_format == "stream-json" else None
    report = run_headless(spec, complete_turn=complete_turn, event_mirror=mirror)
    _print_report(report, args.output_format, out)
    return report.exit_code


def _print_report(report: RunReport, output_format: str, out: TextIO) -> None:
    if output_format == "text":
        if report.final_message:
            print(redact_text(report.final_message), file=out)
        if report.error:
            print(f"sophon-cli run: {redact_text(report.error)}", file=sys.stderr)
        return
    if output_format == "stream-json":
        # One line, after the events: a consumer reads "type": "result" as the end of the run.
        line = {"type": "result", **report.to_json()}
        print(json.dumps(line, ensure_ascii=False, separators=(",", ":")), file=out)
        return
    print(json.dumps(report.to_json(), ensure_ascii=False, indent=2), file=out)
