"""Which tasks a draft is measured on: explicit ids, the suite selectors, or a task kind."""

from __future__ import annotations

from eval.agent.task import TASK_KINDS, AgentTask, select_tasks

KIND_PREFIX = "kind:"


def select_family(tasks: list[AgentTask], selector: str) -> list[AgentTask]:
    """`kind:<kind>` picks every task of one kind; anything else is /eval agent's selector."""
    text = (selector or "").strip()
    if not text.lower().startswith(KIND_PREFIX):
        return select_tasks(tasks, text)
    kind = text[len(KIND_PREFIX) :].strip().lower()
    if kind not in TASK_KINDS:
        raise ValueError(f"unknown task kind {kind!r}; kinds: {', '.join(TASK_KINDS)}")
    picked = [task for task in tasks if task.kind == kind]
    if not picked:
        raise ValueError(f"no tasks of kind {kind!r}")
    return picked
