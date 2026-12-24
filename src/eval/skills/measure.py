"""Re-test a draft skill: the same tasks on the executor, once without it and once with it."""

from __future__ import annotations

import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from eval.agent.attempt import AttemptSpec
from eval.agent.metrics import Clock, CompleteFn
from eval.agent.runner import run_suite
from eval.agent.task import AgentTask

Emit = Callable[[str], None]


@dataclass(frozen=True)
class ArmResult:
    """One arm of the comparison: every task, every attempt, in fresh sessions."""

    label: str
    passes: int
    attempts: int
    pass_rate: float
    tokens: int
    wall_s: float
    skill_sha256: str | None
    task_passes: dict[str, int]
    failed_runs: list[dict[str, Any]]
    run_dir: Path


@dataclass(frozen=True)
class Measurement:
    """The paired comparison a verifier and a person read before a draft is offered."""

    without: ArmResult
    with_skill: ArmResult

    @property
    def delta(self) -> float:
        return self.with_skill.pass_rate - self.without.pass_rate


def run_arm(
    label: str,
    tasks: list[AgentTask],
    spec: AttemptSpec,
    *,
    attempts: int,
    out_root: Path,
    tasks_dir: Path,
    project_root: Path,
    skill_text: str | None = None,
    complete_turn: CompleteFn | None = None,
    emit: Emit | None = None,
    clock: Clock = time.monotonic,
) -> ArmResult:
    """Run the suite once. skill_text, when given, is the only difference between arms."""
    report, run_dir = run_suite(
        tasks,
        spec,
        attempts=attempts,
        out_root=out_root,
        suite_name=f"skill-draft:{label}",
        tasks_dir=tasks_dir,
        project_root=project_root,
        complete_turn=complete_turn,
        emit=emit,
        clock=clock,
        system_extra=skill_text,
    )
    runs = list(report.runs)
    task_passes: dict[str, int] = {task.id: 0 for task in tasks}
    for run in runs:
        if run.get("passed"):
            task_passes[str(run.get("task_id", ""))] = (
                task_passes.get(str(run.get("task_id", "")), 0) + 1
            )
    harness = report.harness
    return ArmResult(
        label=label,
        passes=report.passes,
        attempts=report.attempts,
        pass_rate=report.pass_rate,
        tokens=report.input_tokens + report.output_tokens,
        wall_s=round(sum(float(run.get("wall_s") or 0.0) for run in runs), 3),
        skill_sha256=harness.get("system_extra_sha256"),
        task_passes=task_passes,
        failed_runs=[run for run in runs if not run.get("passed")],
        run_dir=run_dir,
    )


def describe_arm(arm: ArmResult) -> str:
    """One progress line: passes, tokens and time for an arm."""
    return (
        f"{arm.label}: pass={arm.passes}/{arm.attempts} ({arm.pass_rate:.3f}) "
        f"tokens={arm.tokens} wall={arm.wall_s:.1f}s out={arm.run_dir}"
    )
