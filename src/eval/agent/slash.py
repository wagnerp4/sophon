"""`/eval agent [smoke|all|IDS] [N]` in the chat. Runs the task suite on the session's local model."""

from __future__ import annotations

from collections.abc import Callable

from cli.advisor_call import suite_advisor
from cli.setup_recommend import server_quant_label
from eval.agent.attempt import AttemptSpec
from eval.agent.cli import LOCAL_BACKENDS, default_out_dir, default_tasks_dir
from eval.agent.report import format_table
from eval.agent.results_cache import ModelKey, record_report
from eval.agent.runner import run_suite
from eval.agent.task import load_agent_tasks, select_tasks
from integrations.shell.write_file import resolve_write_tool, write_max_bytes
from utils.device.env_bootstrap import sophon_project_root

DEFAULT_SLASH_ATTEMPTS = 3
ADVISOR_TOKEN = "advisor="
WRITE_TOOL_FLAG = "--write-tool"
Emit = Callable[[str], None]


def _split_advisor(args: list[str]) -> tuple[list[str], str | None]:
    """The arguments without an advisor=PROVIDER:MODEL token, and that token's value if any."""
    rest: list[str] = []
    advisor: str | None = None
    for token in args:
        if token.lower().startswith(ADVISOR_TOKEN):
            advisor = token[len(ADVISOR_TOKEN) :]
        else:
            rest.append(token)
    return rest, advisor


def _split_write_tool(args: list[str]) -> tuple[list[str], str | None]:
    """The arguments without --write-tool VALUE or --write-tool=VALUE, and the value if one was given."""
    rest: list[str] = []
    value: str | None = None
    tokens = iter(args)
    for token in tokens:
        if token == WRITE_TOOL_FLAG:
            value = next(tokens, "")
        elif token.startswith(WRITE_TOOL_FLAG + "="):
            value = token[len(WRITE_TOOL_FLAG) + 1 :]
        else:
            rest.append(token)
    return rest, value


def run_agent_slash(state: object, args: list[str], emit: Emit) -> None:
    """Run the suite on the session's server model. Output goes through emit, like /eval model."""
    backend = str(getattr(state, "backend_id", "") or "")
    model = str(getattr(state, "server_model", "") or "")
    if backend not in LOCAL_BACKENDS or not model:
        emit(
            "(eval agent runs on a local server model: /backend lmstudio or /backend ollama, then /model NAME)"
        )
        return
    args, advisor_spec = _split_advisor(args)
    args, write_value = _split_write_tool(args)
    usage = "usage: /eval agent [smoke|all|IDS] [N] [advisor=PROVIDER:MODEL] [--write-tool on|off]"
    try:
        write_tool = resolve_write_tool(write_value)
        if write_tool:
            write_max_bytes()  # validates SOPHON_TASK_WRITE_MAX_BYTES before the suite starts
    except ValueError as exc:
        emit(f"(eval agent: {exc})")
        return
    advisor = None
    if advisor_spec is not None:
        advisor, problem = suite_advisor(advisor_spec)
        if advisor is None:
            emit(f"(eval agent: advisor {problem})")
            return
    selector = args[0] if args else "smoke"
    attempts = DEFAULT_SLASH_ATTEMPTS
    if len(args) >= 2:
        if not args[1].isdigit() or int(args[1]) < 1:
            emit(usage)
            return
        attempts = int(args[1])
    tasks_dir = default_tasks_dir()
    try:
        tasks = select_tasks(load_agent_tasks(tasks_dir), selector)
    except (OSError, ValueError) as exc:
        emit(f"(eval agent: {exc})")
        return
    if not tasks:
        emit("(eval agent: no tasks selected)")
        return
    spec = AttemptSpec(backend_id=backend, model=model, advisor=advisor, write_tool=write_tool)
    note = f" with advisor {advisor.provider}:{advisor.model}" if advisor else ""
    note += " with write_file" if write_tool else ""
    emit(
        f"eval agent: {len(tasks)} task(s) x {attempts} attempt(s) on {backend}:{model}{note}"
    )
    try:
        report, run_dir = run_suite(
            tasks,
            spec,
            attempts=attempts,
            out_root=default_out_dir(),
            suite_name=selector,
            tasks_dir=tasks_dir,
            project_root=sophon_project_root(),
            emit=emit,
        )
    except (OSError, ValueError) as exc:
        emit(f"(eval agent failed: {exc})")
        return
    for line in format_table(report).splitlines():
        emit(line)
    emit(
        f"(eval agent done pass={report.pass_rate:.3f} n={report.attempts} out={run_dir / 'results.json'})"
    )
    key = ModelKey(backend, model, server_quant_label(model))
    emit(record_report(sophon_project_root(), key, report, run_dir))
