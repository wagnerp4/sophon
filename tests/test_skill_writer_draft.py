from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eval.agent.task import AgentTask, TaskBudget
from eval.skills.model_call import (
    ModelRef,
    ModelReply,
)
from eval.skills.writer import DraftError, draft_skill, parse_draft, writer_messages

_TOKEN = "ghp_" + "C" * 30
_SKILL = (
    "---\n"
    "name: write-two-file\n"
    "description: Use when a task asks to set a file to a word. Writes the text with echo.\n"
    "---\n\n"
    "# Write a word to a file\n\n1. Use shell_exec with echo WORD > file.\n"
)


def _task(task_id: str = "write-two") -> AgentTask:
    return AgentTask(
        id=task_id,
        kind="file-edit",
        description="write two",
        instruction=f"Make a.txt say two. Token {_TOKEN} is not needed.",
        smoke=True,
        budget=TaskBudget(max_rounds=3, timeout_s=60),
        fixture={"a.txt": "one\n"},
        checker="SECRET_CHECKER_SOURCE",
        reference={"a.txt": "two\n"},
        path=Path("write-two.yaml"),
    )


class ParseDraftTests(unittest.TestCase):
    def test_fenced_reply_is_extracted_and_checked(self) -> None:
        draft = parse_draft("Here you go:\n```markdown\n" + _SKILL + "```\n")
        self.assertEqual(draft.name, "write-two-file")
        self.assertTrue(draft.text.startswith("---\nname: write-two-file"))
        self.assertEqual(len(draft.sha256), 16)

    def test_unfenced_reply_with_preamble_is_accepted(self) -> None:
        draft = parse_draft("Sure.\n" + _SKILL)
        self.assertEqual(draft.name, "write-two-file")

    def test_reply_without_frontmatter_is_refused(self) -> None:
        with self.assertRaises(DraftError):
            parse_draft("# Just prose\n\nNo frontmatter here.")

    def test_invalid_name_is_refused(self) -> None:
        bad = _SKILL.replace("name: write-two-file", "name: Write Two")
        with self.assertRaises(DraftError):
            parse_draft(bad)

    def test_secrets_in_the_reply_are_redacted(self) -> None:
        draft = parse_draft(_SKILL + f"\nNever paste {_TOKEN} here.\n")
        self.assertNotIn(_TOKEN, draft.text)


class WriterMessagesTests(unittest.TestCase):
    def test_context_has_the_task_and_evidence_but_not_the_checker(self) -> None:
        messages = writer_messages([_task()], "write-two #1: stop=completed")
        joined = "\n".join(str(message["content"]) for message in messages)
        self.assertIn("write-two (kind file-edit)", joined)
        self.assertIn("write-two #1: stop=completed", joined)
        self.assertNotIn("SECRET_CHECKER_SOURCE", joined)
        self.assertNotIn(_TOKEN, joined)

    def test_draft_skill_uses_the_writer_purpose_and_parses_the_reply(self) -> None:
        seen: dict[str, object] = {}

        def fake(ref: ModelRef, messages: list, purpose: str) -> ModelReply:
            seen.update(ref=ref, purpose=purpose)
            return ModelReply(
                text="```markdown\n" + _SKILL + "```",
                input_tokens=9,
                output_tokens=3,
                blocked=False,
            )

        draft = draft_skill(
            ModelRef("anthropic", "claude-sonnet-5-6"),
            [_task()],
            "(none)",
            complete=fake,
        )
        self.assertEqual(draft.name, "write-two-file")
        self.assertEqual(seen["purpose"], "skill-writer")
        self.assertEqual(seen["ref"], ModelRef("anthropic", "claude-sonnet-5-6"))

    def test_energy_stop_is_a_draft_error(self) -> None:
        def blocked(ref: ModelRef, messages: list, purpose: str) -> ModelReply:
            return ModelReply(
                text="(energy stop)", input_tokens=0, output_tokens=0, blocked=True
            )

        with self.assertRaises(DraftError):
            draft_skill(ModelRef("openai", "gpt"), [_task()], "", complete=blocked)
