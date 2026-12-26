"""Run a suite: every selected task N times, one workdir per attempt, then one report."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
import sys
import tempfile
import time
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from cli.key_prompt import redact_secrets
from eval.agent.attempt import AttemptResult, AttemptSpec, run_attempt, system_prompt
from eval.agent.hooks import hook_record
from eval.agent.metrics import Clock, CompleteFn, RunRecord
from eval.agent.report import SuiteReport, sophon_commit, summarize, write_report
from eval.agent.task import AgentTask
from eval.agent.tools import build_harness, task_allow_rules, task_tools
from integrations.shell.write_file import write_max_bytes

Emit = Callable[[str], None]


def run_suite(
    tasks: list[AgentTask],
    spec: AttemptSpec,
    *,
    attempts: int,
    out_root: Path,
    suite_name: str,
    tasks_dir: Path,
    project_root: Path,
    complete_turn: CompleteFn | None = None,
    keep_workdirs: bool = False,
    emit: Emit | None = None,
    clock: Clock = time.monotonic,
    system_extra: str | None = None,
) -> tuple[SuiteReport, Path]:
    """Run every task `attempts` times. Returns the report and the folder it was written to."""
    if attempts < 1:
        raise ValueError("attempts must be at least 1")
    if not tasks:
        raise ValueError("no tasks selected")
    created = datetime.now(UTC)
    run_dir = out_root / _run_id(created, spec)
    run_dir.mkdir(parents=True, exist_ok=True)
    scratch = Path(tempfile.mkdtemp(prefix="sophon-agent-eval-"))
    records: list[RunRecord] = []
    try:
        for task in tasks:
            for attempt in range(1, attempts + 1):
                result = run_attempt(
                    task,
                    spec,
                    attempt,
                    scratch_root=scratch,
                    complete_turn=complete_turn,
                    keep_workdir=keep_workdirs,
                    clock=clock,
                    energy_root=project_root,
                    system_extra=system_extra,
                )
                records.append(result.record)
                _write_transcript(run_dir, task.id, attempt, result)
                if emit is not None:
                    emit(_attempt_line(task.id, attempt, result))
    finally:
        shutil.rmtree(scratch)
    spec_dict = harness_spec(
        spec,
        tasks,
        tasks_dir,
        project_root,
        attempts=attempts,
        system_extra=system_extra,
    )
    report = summarize(suite_name, created.isoformat(), spec_dict, tasks, records)
    write_report(report, run_dir)
    return report, run_dir


def harness_spec(
    spec: AttemptSpec,
    tasks: list[AgentTask],
    tasks_dir: Path,
    project_root: Path,
    *,
    attempts: int,
    system_extra: str | None = None,
) -> dict[str, Any]:
    """Everything that defines the harness under test, so a number can be read against it."""
    profile = build_harness(project_root, spec.sandbox).sandbox_profile
    digest = hashlib.sha256()
    for task in sorted(tasks, key=lambda item: item.id):
        digest.update(
            task.path.read_bytes() if task.path.is_file() else task.id.encode("utf-8")
        )
    return {
        "model": {"backend": spec.backend_id, "name": spec.model},
        "sampling": {
            "temperature": spec.temperature,
            "top_p": spec.top_p,
            "max_new_tokens": spec.max_new_tokens,
        },
        "attempts_per_task": attempts,
        "sophon_commit": sophon_commit(project_root),
        "advisor": _advisor_spec(spec),
        "tools": [str(tool["function"]["name"]) for tool in task_tools(spec.write_tool)],
        "allow_rules": list(task_allow_rules(spec.write_tool)),
        # The write_file switch: max_bytes is the cap a write may carry, None when the tool is off.
        "write_tool": {
            "enabled": spec.write_tool,
            "max_bytes": write_max_bytes() if spec.write_tool else None,
        },
        "hooks": hook_record(spec.hooks),
        "completion_checks": spec.completion_checks,
        "context_length": spec.context_length,
        "system_prompt_sha256": hashlib.sha256(
            system_prompt(system_extra, write_tool=spec.write_tool).encode("utf-8")
        ).hexdigest()[:16],
        "system_extra_sha256": (
            hashlib.sha256(system_extra.encode("utf-8")).hexdigest()[:16]
            if system_extra and system_extra.strip()
            else None
        ),
        "sandbox": {
            "profile": spec.sandbox,
            "root_create": spec.root_create,
            "backend": profile.shell_backend if profile is not None else None,
            "net": profile.net if profile is not None else None,
            "command_timeout_s": spec.command_timeout_s,
            "check_timeout_s": spec.check_timeout_s,
        },
        "task_budgets": {
            task.id: {
                "max_rounds": task.budget.max_rounds,
                "timeout_s": task.budget.timeout_s,
            }
            for task in tasks
        },
        "task_suite": {
            "folder": str(tasks_dir),
            "tasks": len(tasks),
            "sha256": digest.hexdigest()[:16],
        },
        "platform": sys.platform,
        "python": ".".join(str(part) for part in sys.version_info[:3]),
    }


def _advisor_spec(spec: AttemptSpec) -> dict[str, Any] | None:
    """The advisor every attempt ran with, or None. Read against the advisor totals in the report."""
    config = spec.advisor
    if config is None:
        return None
    return {
        "provider": config.provider,
        "model": config.model,
        "max_session": config.max_session,
        "max_turn": config.max_turn,
        "failure_streak": config.failure_streak,
    }


def _run_id(created: datetime, spec: AttemptSpec) -> str:
    stamp = created.strftime("%Y%m%dT%H%M%SZ")
    model = re.sub(r"[^A-Za-z0-9._-]+", "-", spec.model).strip("-")[:48] or "model"
    return f"{stamp}_{spec.backend_id}_{model}"


def _write_transcript(
    run_dir: Path, task_id: str, attempt: int, result: AttemptResult
) -> None:
    folder = run_dir / "transcripts"
    folder.mkdir(exist_ok=True)
    lines = [
        redact_secrets(json.dumps(message, ensure_ascii=False))
        for message in result.transcript
    ]
    (folder / f"{task_id}-{attempt}.jsonl").write_text(
        "\n".join(lines) + "\n", encoding="utf-8"
    )


def _attempt_line(task_id: str, attempt: int, result: AttemptResult) -> str:
    record = result.record
    verdict = "pass" if record.passed else ("infra" if record.infra_error else "fail")
    line = (
        f"{task_id} #{attempt}: {verdict} stop={record.stop_reason} rounds={record.rounds} "
        f"calls={record.tool_calls} tokens={record.input_tokens + record.output_tokens} "
        f"{record.wall_s:.1f}s"
    )
    if record.error:
        line += f" error={record.error[:200]}"
    return line
