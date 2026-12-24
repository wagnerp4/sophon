"""The verifier: a fresh session that checks a draft against the task and the measured results.

It is built from the draft, the task briefs and the numbers only. It never receives the writer's
messages or reasoning, so its verdict is not the writer agreeing with itself (SKL-2).
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass

from eval.agent.task import AgentTask
from eval.skills.measure import Measurement
from eval.skills.model_call import CompleteFn, ModelRef

VERIFIER_PURPOSE = "skill-verifier"

VERIFIER_SYSTEM = (
    "You check a draft agent skill for a small local model. You did not write it and you see "
    "none of the writer's reasoning. Decide whether the measured results support keeping it: the "
    "skill teaches a procedure the tasks need, it does not state task answers as facts that may not "
    "hold, and it does not claim anything the numbers do not show.\n"
    'Reply with one JSON object on one line: {"verdict": "approve" or "reject", "reason": "<one sentence>"}.'
)

_JSON_OBJECT = re.compile(r"\{.*\}", re.DOTALL)


@dataclass(frozen=True)
class Verdict:
    approved: bool
    reason: str


def measurement_summary(measurement: Measurement) -> str:
    """The numbers the verifier judges by: pass counts per task for each arm, and the delta."""
    lines = []
    for arm in (measurement.without, measurement.with_skill):
        per_task = ", ".join(
            f"{task}={count}" for task, count in sorted(arm.task_passes.items())
        )
        lines.append(
            f"{arm.label}: pass {arm.passes}/{arm.attempts} ({arm.pass_rate:.3f}); per task: {per_task}"
        )
    lines.append(f"delta (with minus without): {measurement.delta:+.3f}")
    return "\n".join(lines)


def verifier_messages(
    draft_text: str,
    tasks: list[AgentTask],
    summary: str,
    evidence: str,
) -> list[dict[str, object]]:
    """A new conversation: the skill, the tasks, the numbers, and the failures with the skill."""
    task_lines = "\n".join(
        f"- {task.id} ({task.kind}): {task.description}" for task in tasks
    )
    body = (
        "Draft skill (SKILL.md):\n```markdown\n"
        + draft_text
        + "\n```\n\nTasks:\n"
        + task_lines
        + "\n\nMeasured results:\n"
        + summary
        + "\n\nFailed attempts in the run with the skill:\n"
        + evidence
        + "\n\nReply with the JSON verdict now."
    )
    return [
        {"role": "system", "content": VERIFIER_SYSTEM},
        {"role": "user", "content": body},
    ]


def parse_verdict(reply: str) -> Verdict:
    """The first JSON object in the reply. Anything else is a rejection: the gate fails closed."""
    match = _JSON_OBJECT.search(reply or "")
    if match is None:
        return Verdict(False, "verifier reply had no JSON verdict")
    try:
        data = json.loads(match.group(0))
    except json.JSONDecodeError:
        return Verdict(False, "verifier reply was not valid JSON")
    if not isinstance(data, dict):
        return Verdict(False, "verifier reply was not an object")
    verdict = str(data.get("verdict", "")).strip().lower()
    reason = " ".join(str(data.get("reason", "")).split()) or "no reason given"
    if verdict not in ("approve", "reject"):
        return Verdict(False, f"unknown verdict {verdict!r}")
    return Verdict(verdict == "approve", reason)


def verify_draft(
    ref: ModelRef,
    draft_text: str,
    tasks: list[AgentTask],
    measurement: Measurement,
    evidence: str,
    *,
    complete: CompleteFn,
) -> Verdict:
    """One verifier call in a fresh conversation. Energy stops and bad replies are rejections."""
    messages = verifier_messages(
        draft_text, tasks, measurement_summary(measurement), evidence
    )
    reply = complete(ref, messages, VERIFIER_PURPOSE)
    if reply.blocked:
        return Verdict(False, "energy cap stopped the verifier call")
    return parse_verdict(reply.text)
