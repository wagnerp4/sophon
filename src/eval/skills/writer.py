"""The writer: a strong model drafts one SKILL.md for the executor from task evidence."""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from cli.key_prompt import redact_secrets
from eval.agent.task import AgentTask
from eval.skills.model_call import CompleteFn, ModelRef
from processing.text.skills.spec import parse_skill

WRITER_PURPOSE = "skill-writer"
MAX_TASK_CHARS = 1500

WRITER_SYSTEM = (
    "You write one agent skill for a small local model that will do the tasks described below. "
    "Reply with exactly one SKILL.md in a single ```markdown block, and nothing else.\n"
    "The file has YAML frontmatter with `name` (lowercase letters, digits and single hyphens, at "
    "most 64 characters) and `description` (third person; say what the skill does and when to use "
    "it), then a short markdown body: numbered steps the model can follow with shell_* tools, and "
    "one concrete example.\n"
    "Teach the procedure the failures show is missing. Do not copy answers, file contents or "
    "checker details into the skill. Do not write secrets or absolute paths."
)

_FENCE = re.compile(r"```[ \t]*(?:markdown|md)?[ \t]*\n(.*?)\n```", re.DOTALL)
_FRONTMATTER_START = re.compile(r"^---[ \t]*$", re.MULTILINE)


class DraftError(ValueError):
    """The writer's reply is not a valid SKILL.md."""


@dataclass(frozen=True)
class SkillDraft:
    name: str
    description: str
    text: str

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode("utf-8")).hexdigest()[:16]


def _task_block(task: AgentTask) -> str:
    instruction = redact_secrets(task.instruction or "").strip()
    if len(instruction) > MAX_TASK_CHARS:
        instruction = instruction[:MAX_TASK_CHARS] + " [...]"
    return f"- {task.id} (kind {task.kind}): {task.description}\n  instruction: {instruction}"


def writer_messages(tasks: list[AgentTask], evidence: str) -> list[dict[str, object]]:
    """The writer's whole context: fixed instructions, the task family, and the failure evidence."""
    body = (
        "Tasks the executor must do:\n"
        + "\n".join(_task_block(task) for task in tasks)
        + "\n\nFailed attempts of the executor without a skill (may be empty):\n"
        + evidence
        + "\n\nWrite the SKILL.md now."
    )
    return [
        {"role": "system", "content": WRITER_SYSTEM},
        {"role": "user", "content": body},
    ]


def parse_draft(reply: str) -> SkillDraft:
    """Pull the SKILL.md out of a reply and check it with the same parser the catalog uses."""
    fenced = _FENCE.search(reply or "")
    candidate = fenced.group(1) if fenced else (reply or "")
    start = _FRONTMATTER_START.search(candidate)
    if start is None:
        raise DraftError("reply has no SKILL.md frontmatter")
    text = redact_secrets(candidate[start.start() :]).strip() + "\n"
    spec, error = parse_skill(text)
    if spec is None or error is not None:
        raise DraftError(f"invalid skill: {error}")
    return SkillDraft(name=spec.name, description=spec.description, text=text)


def draft_skill(
    ref: ModelRef,
    tasks: list[AgentTask],
    evidence: str,
    *,
    complete: CompleteFn,
) -> SkillDraft:
    """Ask the writer once. A reply that is not a valid skill raises DraftError; nothing is retried."""
    reply = complete(ref, writer_messages(tasks, evidence), WRITER_PURPOSE)
    if reply.blocked:
        raise DraftError("energy cap stopped the writer call")
    return parse_draft(reply.text)
