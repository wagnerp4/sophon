"""`/skill draft <ids|smoke|all|kind:KIND> [N]`: draft a skill with the writer model, re-test it on
the session's local executor, verify it, and queue it for Review only when the gate allows it."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from eval.agent.attempt import AttemptSpec
from eval.agent.cli import LOCAL_BACKENDS, default_out_dir, default_tasks_dir
from eval.agent.task import load_agent_tasks
from eval.skills.pipeline import (
    DraftOutcome,
    DraftRequest,
    default_complete,
    models_from_env,
    run_draft,
)
from eval.skills.selection import select_family
from processing.text.skills import draft_proposal

DEFAULT_DRAFT_ATTEMPTS = 5
Emit = Callable[[str], None]
Queue = Callable[[object, Any], str]
Runner = Callable[..., DraftOutcome]
USAGE = "usage: /skill draft <ids|smoke|all|kind:KIND> [N]"


def run_skill_draft(
    state: object,
    args: str,
    emit: Emit,
    *,
    runner: Runner = run_draft,
    queue: Queue | None = None,
) -> None:
    """Parse the arguments, run the pipeline, and queue an offered draft. Output goes through emit."""
    parts = args.split()
    if not parts or len(parts) > 2:
        emit(USAGE)
        return
    attempts = DEFAULT_DRAFT_ATTEMPTS
    if len(parts) == 2:
        if not parts[1].isdigit() or int(parts[1]) < 1:
            emit(USAGE)
            return
        attempts = int(parts[1])
    backend = str(getattr(state, "backend_id", "") or "")
    model = str(getattr(state, "server_model", "") or "")
    if backend not in LOCAL_BACKENDS or not model:
        emit(
            "(skill draft: the executor is a local server model: "
            "/backend lmstudio or /backend ollama, then /model NAME)"
        )
        return
    writer, verifier = models_from_env()
    if writer is None or verifier is None:
        emit(
            "(skill draft: set SOPHON_SKILL_WRITER=backend:model, e.g. anthropic:claude-sonnet-5-6)"
        )
        return
    project_root = Path(str(getattr(state, "project_root", "") or "."))
    tasks_dir = default_tasks_dir()
    try:
        tasks = select_family(load_agent_tasks(tasks_dir), parts[0])
    except (OSError, ValueError) as exc:
        emit(f"(skill draft: {exc})")
        return
    request = DraftRequest(
        tasks=tasks,
        executor=AttemptSpec(backend_id=backend, model=model),
        writer=writer,
        verifier=verifier,
        attempts=attempts,
        project_root=project_root,
        tasks_dir=tasks_dir,
        out_root=default_out_dir(),
        scratch_root=project_root / ".sophon" / "skill-drafts",
    )
    events = getattr(getattr(state, "events", None), "log", None)
    emit(
        f"skill draft: {len(tasks)} task(s) x {attempts} attempt(s) on {backend}:{model}; "
        f"writer {writer.label()}, verifier {verifier.label()}"
    )
    try:
        outcome = runner(
            request, complete=default_complete(project_root), events=events, emit=emit
        )
    except Exception as exc:  # noqa: BLE001 - UI boundary: the chat stays up and the error is shown
        emit(f"(skill draft failed: {type(exc).__name__}: {exc})")
        return
    tokens_in = sum(int(call["input_tokens"]) for call in outcome.model_calls)
    tokens_out = sum(int(call["output_tokens"]) for call in outcome.model_calls)
    if outcome.model_calls:
        emit(f"(writer and verifier tokens in={tokens_in} out={tokens_out})")
    emit(f"(skill draft: {outcome.reason})")
    if outcome.scratch_dir is not None:
        emit(f"(draft kept in scratch: {outcome.scratch_dir})")
    if not outcome.offered or outcome.draft is None:
        return
    if queue is None:
        from cli.chat import _queue_skill_proposal as queue
    proposal = draft_proposal(project_root, outcome.draft.text)
    emit(f"(skill {queue(state, proposal)})")


def run_skill_draft_headless(
    selector: str,
    attempts: int,
    backend: str,
    model: str,
    project_root: Path,
    *,
    emit: Emit = print,
    runner: Runner = run_draft,
) -> None:
    """`sophon-cli skill-draft`: the same pipeline with no chat. Nothing is queued; the draft is
    kept in scratch and the chat command to accept it is printed."""

    def queue_for_chat(state: object, proposal: Any) -> str:
        return (
            "not queued (headless): accept it in the chat with "
            f"/skill import <draft folder above>/SKILL.md (proposed name {proposal.name})"
        )

    state = SimpleNamespace(
        backend_id=backend, server_model=model, project_root=project_root
    )
    run_skill_draft(
        state, f"{selector} {attempts}", emit, runner=runner, queue=queue_for_chat
    )
