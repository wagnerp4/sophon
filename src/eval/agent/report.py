"""Suite aggregation: pass rate with an interval, cost per solved task, and the harness spec.

Infrastructure errors count as failed attempts in the pass rate, and are also reported on their
own, so a broken server cannot look like a model that cannot do the task.
"""

from __future__ import annotations

import json
import math
import subprocess
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from eval.agent.metrics import STOP_UNVERIFIED, RunRecord
from eval.agent.task import AgentTask

Z_95 = 1.959963984540054


def wilson_interval(passes: int, attempts: int, z: float = Z_95) -> tuple[float, float]:
    """Wilson score interval for a pass rate. Zero attempts gives (0, 0)."""
    if attempts <= 0:
        return (0.0, 0.0)
    p = passes / attempts
    denom = 1.0 + z * z / attempts
    centre = (p + z * z / (2 * attempts)) / denom
    half = (
        z
        * math.sqrt(p * (1 - p) / attempts + z * z / (4 * attempts * attempts))
        / denom
    )
    return (max(0.0, centre - half), min(1.0, centre + half))


def _ratio(numerator: float, denominator: float) -> float | None:
    return numerator / denominator if denominator else None


@dataclass
class TaskSummary:
    task_id: str
    kind: str
    smoke: bool
    attempts: int
    passes: int
    pass_rate: float
    infra_errors: int
    mean_rounds: float
    invalid_tool_calls: int
    input_tokens: int
    output_tokens: int
    wall_s: float
    tokens_per_solved: float | None
    seconds_per_solved: float | None


@dataclass
class SuiteReport:
    suite: str
    created_utc: str
    harness: dict[str, Any]
    attempts: int
    passes: int
    pass_rate: float
    pass_interval_95: tuple[float, float]
    infra_error_rate: float
    invalid_call_rate: float | None
    mean_rounds: float
    input_tokens: int
    output_tokens: int
    tokens_per_solved: float | None
    seconds_per_solved: float | None
    tokens_estimated: bool
    # The advisor's spend, kept out of the model totals above. Zero when no advisor ran.
    advisor_calls: int = 0
    advisor_input_tokens: int = 0
    advisor_output_tokens: int = 0
    hook_runs: int = 0
    hook_blocks: int = 0
    # Attempts that ended unverified, and completion-check turns sent. Zero when the checks were off.
    unverified: int = 0
    completion_checks: int = 0
    tasks: list[TaskSummary] = field(default_factory=list)
    runs: list[dict[str, Any]] = field(default_factory=list)

    def to_json(self) -> dict[str, Any]:
        return asdict(self)


def summarize(
    suite: str,
    created_utc: str,
    harness: dict[str, Any],
    tasks: Iterable[AgentTask],
    records: list[RunRecord],
) -> SuiteReport:
    """Aggregate attempts. Tokens and time per solved task divide all spend by the solved attempts."""
    by_task: dict[str, list[RunRecord]] = {}
    for record in records:
        by_task.setdefault(record.task_id, []).append(record)
    summaries: list[TaskSummary] = []
    for task in tasks:
        runs = by_task.get(task.id, [])
        if not runs:
            continue
        summaries.append(_task_summary(task, runs))
    attempts = len(records)
    passes = sum(1 for record in records if record.passed)
    tool_calls = sum(record.tool_calls for record in records)
    invalid = sum(record.invalid_tool_calls for record in records)
    input_tokens = sum(record.input_tokens for record in records)
    output_tokens = sum(record.output_tokens for record in records)
    wall = sum(record.wall_s for record in records)
    return SuiteReport(
        suite=suite,
        created_utc=created_utc,
        harness=harness,
        attempts=attempts,
        passes=passes,
        pass_rate=_ratio(passes, attempts) or 0.0,
        pass_interval_95=wilson_interval(passes, attempts),
        infra_error_rate=_ratio(sum(1 for r in records if r.infra_error), attempts)
        or 0.0,
        invalid_call_rate=_ratio(invalid, tool_calls),
        mean_rounds=_ratio(sum(r.rounds for r in records), attempts) or 0.0,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
        tokens_per_solved=_ratio(input_tokens + output_tokens, passes),
        seconds_per_solved=_ratio(wall, passes),
        tokens_estimated=any(record.tokens_estimated for record in records),
        advisor_calls=sum(record.advisor_calls for record in records),
        advisor_input_tokens=sum(record.advisor_input_tokens for record in records),
        advisor_output_tokens=sum(record.advisor_output_tokens for record in records),
        hook_runs=sum(record.hook_runs for record in records),
        hook_blocks=sum(record.hook_blocks for record in records),
        unverified=sum(1 for record in records if record.stop_reason == STOP_UNVERIFIED),
        completion_checks=sum(record.completion_checks for record in records),
        tasks=summaries,
        runs=[record.to_json() for record in records],
    )


def _task_summary(task: AgentTask, runs: list[RunRecord]) -> TaskSummary:
    attempts = len(runs)
    passes = sum(1 for run in runs if run.passed)
    tokens = sum(run.input_tokens + run.output_tokens for run in runs)
    wall = sum(run.wall_s for run in runs)
    return TaskSummary(
        task_id=task.id,
        kind=task.kind,
        smoke=task.smoke,
        attempts=attempts,
        passes=passes,
        pass_rate=passes / attempts,
        infra_errors=sum(1 for run in runs if run.infra_error),
        mean_rounds=sum(run.rounds for run in runs) / attempts,
        invalid_tool_calls=sum(run.invalid_tool_calls for run in runs),
        input_tokens=sum(run.input_tokens for run in runs),
        output_tokens=sum(run.output_tokens for run in runs),
        wall_s=round(wall, 3),
        tokens_per_solved=_ratio(tokens, passes),
        seconds_per_solved=_ratio(wall, passes),
    )


def write_report(report: SuiteReport, run_dir: Path) -> Path:
    """Write results.json into run_dir and return its path."""
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / "results.json"
    path.write_text(
        json.dumps(report.to_json(), ensure_ascii=False, indent=2), encoding="utf-8"
    )
    return path


def format_table(report: SuiteReport) -> str:
    """A short table for a terminal: one row per task, then the suite totals."""
    low, high = report.pass_interval_95
    model_name = report.harness.get("model", {}).get("name", "?")
    header = f"{'task':<28} {'kind':<11} {'pass':>5} {'rate':>6} {'rounds':>6} {'tok/solved':>11} {'s/solved':>9}"
    lines = [
        (
            f"agent eval: suite={report.suite} attempts={report.attempts} model={model_name}"
        ),
        (
            f"pass rate {report.pass_rate:.1%}  95% interval {low:.1%} to {high:.1%}  "
            f"infra errors {report.infra_error_rate:.1%}"
        ),
        "",
        header,
    ]
    for task in report.tasks:
        lines.append(
            f"{task.task_id:<28} {task.kind:<11} {task.passes:>2}/{task.attempts:<2} "
            f"{task.pass_rate:>6.0%} {task.mean_rounds:>6.1f} "
            f"{_fmt(task.tokens_per_solved, '{:,.0f}'):>11} {_fmt(task.seconds_per_solved, '{:,.1f}'):>9}"
        )
    lines.append("")
    lines.append(
        f"tokens {report.input_tokens + report.output_tokens:,} "
        f"({'estimated' if report.tokens_estimated else 'reported'})  "
        f"tokens per solved {_fmt(report.tokens_per_solved, '{:,.0f}')}  "
        f"seconds per solved {_fmt(report.seconds_per_solved, '{:,.1f}')}  "
        f"invalid calls {_fmt(report.invalid_call_rate, '{:.1%}')}"
    )
    advisor = report.harness.get("advisor")
    if advisor:
        lines.append(
            f"advisor {advisor['provider']}:{advisor['model']}  calls {report.advisor_calls}  "
            f"tokens {report.advisor_input_tokens + report.advisor_output_tokens:,} "
            "(not in the totals above)"
        )
    else:
        lines.append("advisor off")
    hooks = report.harness.get("hooks") or {}
    if hooks.get("hooks"):
        lines.append(
            f"hooks {len(hooks['hooks'])} from file {str(hooks.get('file_sha256'))[:12]}  "
            f"runs {report.hook_runs}  blocks {report.hook_blocks}"
        )
    else:
        lines.append("hooks off")
    return "\n".join(lines)


def _fmt(value: float | None, pattern: str) -> str:
    return "-" if value is None else pattern.format(value)


def sophon_commit(repo_root: Path) -> str | None:
    """HEAD of the Sophon checkout, or None outside a git checkout. Recorded in the harness spec."""
    try:
        proc = subprocess.run(
            ["git", "rev-parse", "HEAD"],
            cwd=repo_root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    commit = proc.stdout.strip()
    return commit if proc.returncode == 0 and commit else None
