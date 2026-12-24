"""`/setup measure`: run the tool-call probe and the smoke set on the top local candidates without a result.

Results go to the agent eval cache, so the next /setup ranks by them. Each candidate is run on
the server it is listed on, the same way /eval agent runs the session's model. No model is loaded
or switched here, and the session is left as it was.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path

from cli.setup_recommend import MEASURED_BACKENDS, SetupCombo
from eval.agent.attempt import AttemptSpec
from eval.agent.cli import default_out_dir, default_tasks_dir
from eval.agent.metrics import CompleteFn
from eval.agent.probe import run_probe
from eval.agent.report import SuiteReport
from eval.agent.results_cache import ModelKey, record_probe, record_report
from eval.agent.runner import run_suite
from eval.agent.task import AgentTask, load_agent_tasks, select_tasks

MEASURE_LIMIT = 3
MEASURE_ATTEMPTS = 3
Emit = Callable[[str], None]


def measure_targets(
    ranked: list[SetupCombo], limit: int = MEASURE_LIMIT
) -> list[SetupCombo]:
    """The first `limit` local server candidates in rank order that have no smoke result yet."""
    picked: list[SetupCombo] = []
    seen: set[tuple[str, str, str]] = set()
    for combo in ranked:
        if combo.backend not in MEASURED_BACKENDS or combo.smoke_pass_rate is not None:
            continue
        identity = (combo.backend, combo.model_id, combo.quant)
        if identity in seen:
            continue
        seen.add(identity)
        picked.append(combo)
        if len(picked) == limit:
            break
    return picked


def run_measure(
    project_root: Path,
    targets: list[SetupCombo],
    *,
    emit: Emit,
    complete_turn: CompleteFn | None = None,
    tasks_dir: Path | None = None,
    out_root: Path | None = None,
    sandbox: str = "workspace-write",
) -> None:
    """Probe, then run the smoke set, for each target. Every result is cached or its reason is shown."""
    try:
        tasks = select_tasks(
            load_agent_tasks(tasks_dir or default_tasks_dir()), "smoke"
        )
    except (OSError, ValueError) as exc:
        emit(f"(setup measure: {exc})")
        return
    if not tasks:
        emit("(setup measure: the smoke set is empty)")
        return
    for combo in targets:
        key = ModelKey(combo.backend, combo.model_id, combo.quant)
        emit(
            f"measure {combo.backend}:{combo.model_id} ({combo.quant}): "
            f"tool probe, then {len(tasks)} smoke task(s) x {MEASURE_ATTEMPTS}"
        )
        probe = run_probe(
            combo.backend,
            combo.model_id,
            project_root=project_root,
            complete_turn=complete_turn,
        )
        emit(
            f"  tool probe: parse-valid {_pct(probe.parse_valid_rate)} "
            f"correct-tool {_pct(probe.correct_tool_rate)} ({probe.answered} answered)"
        )
        emit(record_probe(project_root, key, probe))
        _measure_smoke(
            project_root,
            key,
            combo,
            tasks,
            emit,
            complete_turn,
            tasks_dir,
            out_root,
            sandbox,
        )


def _measure_smoke(
    project_root: Path,
    key: ModelKey,
    combo: SetupCombo,
    tasks: list[AgentTask],
    emit: Emit,
    complete_turn: CompleteFn | None,
    tasks_dir: Path | None,
    out_root: Path | None,
    sandbox: str,
) -> None:
    spec = AttemptSpec(backend_id=combo.backend, model=combo.model_id, sandbox=sandbox)
    try:
        report, run_dir = run_suite(
            tasks,
            spec,
            attempts=MEASURE_ATTEMPTS,
            out_root=out_root or default_out_dir(),
            suite_name="smoke",
            tasks_dir=tasks_dir or default_tasks_dir(),
            project_root=project_root,
            complete_turn=complete_turn,
            emit=emit,
        )
    except (OSError, ValueError) as exc:
        emit(f"(setup measure smoke failed: {exc})")
        return
    emit(_smoke_line(report))
    emit(record_report(project_root, key, report, run_dir))


def _smoke_line(report: SuiteReport) -> str:
    return (
        f"  smoke: pass {report.pass_rate:.0%} ({report.passes}/{report.attempts})"
        f" infra {report.infra_error_rate:.0%}"
    )


def _pct(rate: float | None) -> str:
    return "-" if rate is None else f"{rate:.0%}"
