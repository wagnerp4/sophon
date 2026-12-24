"""Draft a skill, re-test it on the executor, verify it, and keep the result in scratch.

Nothing here writes to a skill folder or the Review queue. The caller decides whether to offer
the draft; run_draft only says whether the gate allows it (measured delta >= 0 and approval).
"""

from __future__ import annotations

import json
import os
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Protocol

from cli.key_prompt import redact_secrets
from eval.agent.attempt import AttemptSpec
from eval.agent.metrics import Clock
from eval.agent.task import AgentTask
from eval.skills.evidence import failure_evidence
from eval.skills.measure import ArmResult, Measurement, describe_arm, run_arm
from eval.skills.model_call import (
    CompleteFn,
    ModelRef,
    ModelReply,
    complete_with_model,
    parse_model_ref,
)
from eval.skills.verifier import Verdict, verify_draft
from eval.skills.writer import DraftError, SkillDraft, draft_skill

Emit = Callable[[str], None]
SKILL_WRITER_ENV = "SOPHON_SKILL_WRITER"
SKILL_VERIFIER_ENV = "SOPHON_SKILL_VERIFIER"


class EventSink(Protocol):
    """The part of cli.host.event_log.EventLog this module uses."""

    def emit(self, event_type: str, *, data: dict[str, Any] | None = None) -> None: ...


@dataclass(frozen=True)
class DraftRequest:
    tasks: list[AgentTask]
    executor: AttemptSpec
    writer: ModelRef
    verifier: ModelRef
    attempts: int
    project_root: Path
    tasks_dir: Path
    out_root: Path
    scratch_root: Path


@dataclass
class DraftOutcome:
    offered: bool
    reason: str
    draft: SkillDraft | None = None
    measurement: Measurement | None = None
    verdict: Verdict | None = None
    scratch_dir: Path | None = None
    model_calls: list[dict[str, Any]] = field(default_factory=list)


def gain_over_baseline(without: ArmResult, with_skill: ArmResult) -> bool:
    """The gate's measured test: strictly more passes, or equal passes with fewer tokens."""
    if with_skill.passes > without.passes:
        return True
    return with_skill.passes == without.passes and with_skill.tokens < without.tokens


def models_from_env(
    environ: dict[str, str] | None = None,
) -> tuple[ModelRef | None, ModelRef | None]:
    """Writer from SOPHON_SKILL_WRITER=backend:model; verifier from SOPHON_SKILL_VERIFIER or the writer."""
    env = os.environ if environ is None else environ
    writer = parse_model_ref(env.get(SKILL_WRITER_ENV))
    verifier = parse_model_ref(env.get(SKILL_VERIFIER_ENV)) or writer
    return writer, verifier


def default_complete(project_root: Path) -> CompleteFn:
    """The real model call: the chat's completion path, with the energy gate and the ledger."""

    def complete(
        ref: ModelRef, messages: list[dict[str, object]], purpose: str
    ) -> ModelReply:
        return complete_with_model(
            ref, messages, purpose=purpose, project_root=project_root
        )

    return complete


def run_draft(
    request: DraftRequest,
    *,
    complete: CompleteFn,
    executor_turn: Any = None,
    events: EventSink | None = None,
    emit: Emit | None = None,
    clock: Clock = time.monotonic,
) -> DraftOutcome:
    """Baseline, writer, with-skill arm, verifier, then scratch. executor_turn is for tests only."""
    calls: list[dict[str, Any]] = []

    def logged(
        ref: ModelRef, messages: list[dict[str, object]], purpose: str
    ) -> ModelReply:
        reply = complete(ref, messages, purpose)
        row = {
            "purpose": purpose,
            "provider": ref.backend_id,
            "model": ref.model,
            "input_tokens": reply.input_tokens,
            "output_tokens": reply.output_tokens,
            "blocked": reply.blocked,
        }
        calls.append(row)
        _event(events, "skill.model", row)
        return reply

    _event(
        events,
        "skill.draft.start",
        {"tasks": [t.id for t in request.tasks], "writer": request.writer.label()},
    )
    arm_args = {
        "attempts": request.attempts,
        "out_root": request.out_root,
        "tasks_dir": request.tasks_dir,
        "project_root": request.project_root,
        "complete_turn": executor_turn,
        "emit": emit,
        "clock": clock,
    }
    without = run_arm("without", request.tasks, request.executor, **arm_args)
    _arm_event(events, without)
    if emit is not None:
        emit(describe_arm(without))
    evidence = failure_evidence(without.run_dir, without.failed_runs)

    try:
        draft = draft_skill(request.writer, request.tasks, evidence, complete=logged)
    except DraftError as exc:
        outcome = DraftOutcome(False, f"no draft: {exc}", model_calls=calls)
        _event(events, "skill.draft.end", {"offered": False, "reason": outcome.reason})
        return outcome

    with_skill = run_arm(
        "with", request.tasks, request.executor, skill_text=draft.text, **arm_args
    )
    _arm_event(events, with_skill)
    if emit is not None:
        emit(describe_arm(with_skill))
    measurement = Measurement(without=without, with_skill=with_skill)

    verdict = verify_draft(
        request.verifier,
        draft.text,
        request.tasks,
        measurement,
        failure_evidence(with_skill.run_dir, with_skill.failed_runs),
        complete=logged,
    )
    _event(
        events, "skill.verify", {"approved": verdict.approved, "reason": verdict.reason}
    )

    gain = gain_over_baseline(without, with_skill)
    offered = gain and verdict.approved
    if with_skill.passes < without.passes:
        reason = f"not offered: measured delta {measurement.delta:+.3f} is negative"
    elif not gain:
        reason = (
            f"not offered: no gain (delta {measurement.delta:+.3f}, "
            f"tokens {with_skill.tokens} vs {without.tokens})"
        )
    elif not verdict.approved:
        reason = f"not offered: verifier rejected ({verdict.reason})"
    else:
        reason = f"offer for Review: delta {measurement.delta:+.3f}, verifier approved"
    scratch = _write_scratch(request, draft, measurement, verdict, calls, reason)
    outcome = DraftOutcome(
        offered=offered,
        reason=reason,
        draft=draft,
        measurement=measurement,
        verdict=verdict,
        scratch_dir=scratch,
        model_calls=calls,
    )
    _event(
        events,
        "skill.draft.end",
        {"offered": offered, "reason": reason, "scratch": str(scratch)},
    )
    return outcome


def _event(events: EventSink | None, event_type: str, data: dict[str, Any]) -> None:
    if events is not None:
        events.emit(event_type, data=data)


def _arm_event(events: EventSink | None, arm: ArmResult) -> None:
    _event(
        events,
        "skill.measure",
        {
            "arm": arm.label,
            "passes": arm.passes,
            "attempts": arm.attempts,
            "pass_rate": arm.pass_rate,
            "tokens": arm.tokens,
            "wall_s": arm.wall_s,
            "skill_sha256": arm.skill_sha256,
        },
    )


def _write_scratch(
    request: DraftRequest,
    draft: SkillDraft,
    measurement: Measurement,
    verdict: Verdict,
    calls: list[dict[str, Any]],
    reason: str,
) -> Path:
    stamp = datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")
    folder = request.scratch_root / f"{draft.name}-{stamp}-{draft.sha256[:8]}"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "SKILL.md").write_text(draft.text, encoding="utf-8")
    record = {
        "name": draft.name,
        "skill_sha256": draft.sha256,
        "writer": request.writer.label(),
        "verifier": request.verifier.label(),
        "executor": f"{request.executor.backend_id}:{request.executor.model}",
        "tasks": [task.id for task in request.tasks],
        "attempts_per_task": request.attempts,
        "delta": round(measurement.delta, 6),
        "without": _arm_json(measurement.without),
        "with": _arm_json(measurement.with_skill),
        "verdict": {
            "approved": verdict.approved,
            "reason": redact_secrets(verdict.reason),
        },
        "decision": redact_secrets(reason),
        "model_calls": calls,
        "created_utc": stamp,
    }
    text = json.dumps(record, indent=2, ensure_ascii=False) + "\n"
    (folder / "draft.json").write_text(text, encoding="utf-8")
    return folder


def _arm_json(arm: ArmResult) -> dict[str, Any]:
    return {
        "passes": arm.passes,
        "attempts": arm.attempts,
        "pass_rate": arm.pass_rate,
        "tokens": arm.tokens,
        "wall_s": arm.wall_s,
        "skill_sha256": arm.skill_sha256,
        "run_dir": str(arm.run_dir),
    }
