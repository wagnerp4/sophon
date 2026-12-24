"""Agent task files: one YAML per task under data/agent_tasks/.

A task is an instruction, a fixture (files written into a fresh workdir), a budget, and a
checker. The checker is a Python script that decides pass or fail from the workdir state only.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

TASK_KINDS = ("file-edit", "bug-fix", "shell-data", "refactor", "read-only")
DEFAULT_MAX_ROUNDS = 12
DEFAULT_TIMEOUT_S = 300.0
_ID_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}$")


@dataclass(frozen=True)
class TaskBudget:
    max_rounds: int = (
        DEFAULT_MAX_ROUNDS  # tool-loop rounds before the model must answer
    )
    timeout_s: float = (
        DEFAULT_TIMEOUT_S  # wall clock for one attempt, model calls included
    )


@dataclass(frozen=True)
class AgentTask:
    id: str
    kind: str
    description: str
    instruction: str
    smoke: bool
    budget: TaskBudget
    fixture: dict[str, str]  # relative path in the workdir -> file text
    checker: str  # Python source; exit 0 passes. Runs in the workdir with python -I.
    reference: dict[
        str, str
    ]  # files that make the checker pass; used by tests, never by runs
    path: Path


def _require_mapping(obj: object, where: str) -> dict[str, Any]:
    if not isinstance(obj, dict):
        raise TypeError(f"{where}: expected a mapping, got {type(obj).__name__}")
    return obj


def _require_text(obj: object, where: str) -> str:
    if not isinstance(obj, str) or not obj.strip():
        raise ValueError(f"{where}: expected non-empty text")
    return obj


def safe_relative_path(raw: object, where: str) -> str:
    """A path inside the workdir: relative, no parent references, no drive or home prefix."""
    text = _require_text(raw, where)
    path = Path(text)
    if path.is_absolute() or text.startswith(("~", "\\")) or ".." in path.parts:
        raise ValueError(
            f"{where}: {text!r} must be a relative path inside the workdir"
        )
    return path.as_posix()


def _files(obj: object, where: str) -> dict[str, str]:
    files: dict[str, str] = {}
    for key, value in _require_mapping(obj if obj is not None else {}, where).items():
        rel = safe_relative_path(key, f"{where} path")
        if not isinstance(value, str):
            raise TypeError(f"{where}.{rel}: file text must be a string")
        files[rel] = value
    return files


def _budget(raw: object, where: str) -> TaskBudget:
    data = _require_mapping(raw if raw is not None else {}, where)
    max_rounds = data.get("max_rounds", DEFAULT_MAX_ROUNDS)
    timeout_s = data.get("timeout_s", DEFAULT_TIMEOUT_S)
    if (
        isinstance(max_rounds, bool)
        or not isinstance(max_rounds, int)
        or max_rounds < 1
    ):
        raise ValueError(f"{where}.max_rounds: expected an integer of at least 1")
    if (
        isinstance(timeout_s, bool)
        or not isinstance(timeout_s, (int, float))
        or timeout_s <= 0
    ):
        raise ValueError(f"{where}.timeout_s: expected a positive number")
    return TaskBudget(max_rounds=max_rounds, timeout_s=float(timeout_s))


def parse_task(raw: object, path: Path) -> AgentTask:
    """Validate one parsed task file. Raises ValueError naming the file and the bad field."""
    where = str(path.name)
    data = _require_mapping(raw, where)
    task_id = _require_text(data.get("id"), f"{where}: id")
    if not _ID_RE.match(task_id):
        raise ValueError(
            f"{where}: id {task_id!r} must be lowercase letters, digits and hyphens"
        )
    if task_id != path.stem:
        raise ValueError(f"{where}: id {task_id!r} must match the file name")
    kind = _require_text(data.get("kind"), f"{where}: kind")
    if kind not in TASK_KINDS:
        raise ValueError(f"{where}: kind must be one of {', '.join(TASK_KINDS)}")
    smoke = data.get("smoke", False)
    if not isinstance(smoke, bool):
        raise TypeError(f"{where}: smoke must be true or false")
    checker = _require_text(data.get("checker"), f"{where}: checker")
    return AgentTask(
        id=task_id,
        kind=kind,
        description=_require_text(data.get("description"), f"{where}: description"),
        instruction=_require_text(data.get("instruction"), f"{where}: instruction"),
        smoke=smoke,
        budget=_budget(data.get("budget"), f"{where}: budget"),
        fixture=_files(data.get("fixture"), f"{where}: fixture"),
        checker=checker,
        reference=_files(data.get("reference"), f"{where}: reference"),
        path=path,
    )


def load_agent_task(path: Path) -> AgentTask:
    with path.open(encoding="utf-8") as handle:
        raw = yaml.safe_load(handle)
    return parse_task(raw, path)


def load_agent_tasks(data_dir: Path) -> list[AgentTask]:
    """Every task under data_dir, sorted by id. A file's stem is its id, so ids cannot clash."""
    if not data_dir.is_dir():
        raise FileNotFoundError(f"no agent task folder at {data_dir}")
    tasks = [load_agent_task(path) for path in sorted(data_dir.glob("*.yaml"))]
    return sorted(tasks, key=lambda task: task.id)


def select_tasks(tasks: list[AgentTask], selector: str) -> list[AgentTask]:
    """'all', 'smoke', or a comma-separated list of ids. Unknown ids are an error, not skipped."""
    token = (selector or "").strip().lower()
    if token in ("", "all"):
        return list(tasks)
    if token == "smoke":
        return [task for task in tasks if task.smoke]
    by_id = {task.id: task for task in tasks}
    picked: list[AgentTask] = []
    for raw_id in selector.split(","):
        task_id = raw_id.strip()
        if not task_id:
            continue
        if task_id not in by_id:
            raise ValueError(f"unknown agent task {task_id!r}")
        picked.append(by_id[task_id])
    return picked
