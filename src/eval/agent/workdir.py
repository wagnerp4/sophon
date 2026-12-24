"""Fresh workdirs for agent attempts, and the checker that grades the state they end in.

The checker source is written outside the workdir and run with `python -I` in the workdir, so
the agent can neither edit the checker nor make it import a planted module.
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from cli.key_prompt import redact_secrets
from eval.agent.task import AgentTask

DEFAULT_CHECK_TIMEOUT_S = 60.0
_OUTPUT_TAIL_CHARS = 2000


@dataclass(frozen=True)
class CheckResult:
    passed: bool
    exit_code: int | None  # None when the checker did not finish
    timed_out: bool
    output: str  # tail of the checker's stdout and stderr, secrets redacted


def make_workdir(task: AgentTask, parent: Path | None = None) -> Path:
    """A new folder holding the task's fixture. Each call gives a folder of its own."""
    workdir = Path(tempfile.mkdtemp(prefix=f"sophon-agent-{task.id}-", dir=parent))
    for rel, text in task.fixture.items():
        target = workdir / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
    return workdir


def write_checker(task: AgentTask, scratch: Path) -> Path:
    """The checker source, in a folder that is not the workdir."""
    scratch.mkdir(parents=True, exist_ok=True)
    script = scratch / f"check-{task.id}.py"
    script.write_text(task.checker, encoding="utf-8")
    return script


def run_checker(
    task: AgentTask,
    workdir: Path,
    scratch: Path,
    *,
    timeout_s: float = DEFAULT_CHECK_TIMEOUT_S,
) -> CheckResult:
    """Run the checker in the workdir. Exit 0 passes. A timeout or a crash is a failure."""
    script = write_checker(task, scratch)
    argv = [sys.executable, "-I", str(script)]
    try:
        proc = subprocess.run(
            argv,
            cwd=workdir,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=timeout_s,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        output = _tail(_as_text(exc.stdout) + _as_text(exc.stderr))
        return CheckResult(passed=False, exit_code=None, timed_out=True, output=output)
    output = _tail(f"{proc.stdout}{proc.stderr}")
    return CheckResult(
        passed=proc.returncode == 0,
        exit_code=proc.returncode,
        timed_out=False,
        output=output,
    )


def remove_workdir(workdir: Path) -> None:
    """Delete a workdir made by make_workdir. Its fixture is never shared, so nothing else is lost."""
    shutil.rmtree(workdir)


def _as_text(value: object) -> str:
    # TimeoutExpired can carry the partial output as bytes even when the run asked for text.
    if isinstance(value, bytes):
        return value.decode("utf-8", errors="replace")
    return value if isinstance(value, str) else ""


def _tail(text: str) -> str:
    return redact_secrets(text[-_OUTPUT_TAIL_CHARS:]).strip()
