"""`sophon-cli eval-agent`: run the agent task suite without the TUI, for scripts and CI.

Exit codes: 0 when the suite ran, 1 when --fail-below is set and the pass rate is under it,
2 for a usage or setup error, 3 when any attempt failed for infrastructure reasons (its pass rate
says nothing about the model). A task that fails is not an error: it is in the report.
"""

from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path

from cli.advisor_call import suite_advisor
from cli.completion_check import DEFAULT_MAX_CHECKS
from cli.setup_recommend import server_quant_label
from cli.turn_compact import TASK_CONTEXT_LENGTH
from eval.agent.attempt import AttemptSpec
from eval.agent.hooks import load_suite_hooks
from eval.agent.report import format_table
from eval.agent.results_cache import ModelKey, record_report
from eval.agent.runner import run_suite
from eval.agent.task import AgentTask, load_agent_tasks, select_tasks
from integrations.shell.write_file import resolve_write_tool, write_max_bytes
from utils.device.env_bootstrap import load_sophon_dotenv, sophon_project_root

# Local servers only. An API backend would spend money, so it is added with its own decision.
LOCAL_BACKENDS = ("lmstudio", "ollama")


def default_tasks_dir() -> Path:
    env = os.environ.get("SOPHON_AGENT_TASKS_DIR", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return (sophon_project_root() / "data" / "agent_tasks").resolve()


def default_out_dir() -> Path:
    env = os.environ.get("SOPHON_AGENT_EVAL_OUT_DIR", "").strip()
    if env:
        return Path(env).expanduser().resolve()
    return (sophon_project_root() / "data" / "exps" / "agent").resolve()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="sophon-cli eval-agent",
        description="Run agent tasks headlessly N times each and report pass rate, cost and time.",
    )
    parser.add_argument(
        "--tasks",
        default="smoke",
        help="all, smoke, or comma-separated task ids (default: smoke)",
    )
    parser.add_argument("--list", action="store_true", help="list the tasks and exit")
    parser.add_argument(
        "--attempts", type=int, default=3, help="attempts per task (default: 3)"
    )
    parser.add_argument(
        "--backend",
        choices=LOCAL_BACKENDS,
        default="lmstudio",
        help="local model server",
    )
    parser.add_argument(
        "--model",
        default=None,
        help="model name as the server lists it (required to run)",
    )
    parser.add_argument("--temperature", type=float, default=0.0)
    parser.add_argument("--top-p", type=float, default=1.0)
    parser.add_argument(
        "--max-new-tokens", type=int, default=2048, help="per model call"
    )
    parser.add_argument(
        "--sandbox",
        default="workspace-write",
        help="sandbox profile (default: workspace-write)",
    )
    parser.add_argument(
        "--root-create",
        choices=("strict", "allow"),
        default=None,
        help="strict or allow: whether a command may create plain new entries at the workspace root."
        " Default allow; where the route cannot keep it, it falls back to strict with a notice unless"
        " allow is given here",
    )
    parser.add_argument(
        "--command-timeout-s", type=float, default=120.0, help="per shell command"
    )
    parser.add_argument(
        "--tasks-dir", default=None, help="task folder (default: data/agent_tasks)"
    )
    parser.add_argument(
        "--out-dir", default=None, help="results folder (default: data/exps/agent)"
    )
    parser.add_argument(
        "--advisor",
        default=None,
        metavar="PROVIDER:MODEL",
        help="advisor model for every attempt, a hosted API (default: none)",
    )
    parser.add_argument(
        "--write-tool",
        choices=("on", "off"),
        default=None,
        help="offer the write_file tool to every attempt (default: SOPHON_TASK_WRITE_TOOLS, else off)",
    )
    parser.add_argument(
        "--completion-checks",
        type=int,
        default=DEFAULT_MAX_CHECKS,
        metavar="N",
        help=f"completion checks per attempt (default: {DEFAULT_MAX_CHECKS}; 0 turns them off)",
    )
    parser.add_argument(
        "--context-length",
        type=int,
        default=TASK_CONTEXT_LENGTH,
        metavar="TOKENS",
        help=f"the model's context window (default: {TASK_CONTEXT_LENGTH})",
    )
    parser.add_argument(
        "--hooks",
        default=None,
        metavar="FILE",
        help="a hooks.yaml every attempt runs; the user's and the repo's hooks are not read",
    )
    parser.add_argument(
        "--keep-workdirs",
        action="store_true",
        help="keep each attempt's folder for inspection",
    )
    parser.add_argument(
        "--fail-below",
        type=float,
        default=None,
        metavar="RATE",
        help="exit 1 when the pass rate (0 to 1) is below RATE",
    )
    return parser


def _list_tasks(tasks: list[AgentTask]) -> None:
    print(f"{'id':<28} {'kind':<11} smoke  rounds  timeout_s")
    for task in tasks:
        smoke = "yes" if task.smoke else "-"
        print(
            f"{task.id:<28} {task.kind:<11} {smoke:<6} {task.budget.max_rounds:>6}  {task.budget.timeout_s:>9.0f}"
        )


def main(argv: list[str] | None = None) -> int:
    load_sophon_dotenv()
    args = build_parser().parse_args(argv)
    tasks_dir = (
        Path(args.tasks_dir).expanduser().resolve()
        if args.tasks_dir
        else default_tasks_dir()
    )
    try:
        tasks = load_agent_tasks(tasks_dir)
    except (OSError, ValueError) as exc:
        print(f"sophon-cli eval-agent: {exc}", file=sys.stderr)
        return 2
    if args.list:
        _list_tasks(tasks)
        return 0
    try:
        selected = select_tasks(tasks, args.tasks)
    except ValueError as exc:
        print(f"sophon-cli eval-agent: {exc}", file=sys.stderr)
        return 2
    if not args.model:
        print(
            "sophon-cli eval-agent: --model is required (the model the server lists)",
            file=sys.stderr,
        )
        return 2
    if args.completion_checks < 0:
        print("sophon-cli eval-agent: --completion-checks cannot be negative", file=sys.stderr)
        return 2
    try:
        write_tool = resolve_write_tool(args.write_tool)
        if write_tool:
            write_max_bytes()  # validates SOPHON_TASK_WRITE_MAX_BYTES before any attempt starts
    except ValueError as exc:
        print(f"sophon-cli eval-agent: {exc}", file=sys.stderr)
        return 2
    if args.attempts < 1 or not selected:
        print(
            "sophon-cli eval-agent: --attempts must be at least 1 and some task must be selected",
            file=sys.stderr,
        )
        return 2
    hooks = None
    if args.hooks:
        hooks, problem = load_suite_hooks(Path(args.hooks).expanduser().resolve())
        if hooks is None:
            print(f"sophon-cli eval-agent: --hooks {problem}", file=sys.stderr)
            return 2
    advisor = None
    if args.advisor:
        advisor, problem = suite_advisor(args.advisor)
        if advisor is None:
            print(f"sophon-cli eval-agent: --advisor {problem}", file=sys.stderr)
            return 2
    spec = AttemptSpec(
        backend_id=args.backend,
        model=args.model,
        temperature=args.temperature,
        top_p=args.top_p,
        max_new_tokens=args.max_new_tokens,
        sandbox=args.sandbox,
        root_create=args.root_create or "allow",
        root_create_explicit=args.root_create is not None,
        command_timeout_s=args.command_timeout_s,
        advisor=advisor,
        hooks=hooks,
        completion_checks=args.completion_checks,
        context_length=args.context_length,
        write_tool=write_tool,
    )
    out_dir = (
        Path(args.out_dir).expanduser().resolve() if args.out_dir else default_out_dir()
    )
    print(
        f"sophon-cli eval-agent: {len(selected)} task(s) x {args.attempts} attempt(s), {args.backend}:{args.model}"
    )
    try:
        report, run_dir = run_suite(
            selected,
            spec,
            attempts=args.attempts,
            out_root=out_dir,
            suite_name=args.tasks,
            tasks_dir=tasks_dir,
            project_root=sophon_project_root(),
            keep_workdirs=args.keep_workdirs,
            emit=lambda line: print(line, flush=True),
        )
    except (OSError, ValueError) as exc:
        print(f"sophon-cli eval-agent: {exc}", file=sys.stderr)
        return 2
    print()
    print(format_table(report))
    print(f"results: {run_dir / 'results.json'}")
    key = ModelKey(args.backend, args.model, server_quant_label(args.model))
    print(record_report(sophon_project_root(), key, report, run_dir))
    if report.infra_error_rate > 0:
        print(
            f"sophon-cli eval-agent: {report.infra_error_rate:.0%} of attempts failed for "
            "infrastructure reasons (server, sandbox or harness), so the pass rate is not a model result",
            file=sys.stderr,
        )
        return 3
    if args.fail_below is not None and report.pass_rate < args.fail_below:
        print(
            f"sophon-cli eval-agent: pass rate {report.pass_rate:.3f} is below {args.fail_below:.3f}",
            file=sys.stderr,
        )
        return 1
    return 0
