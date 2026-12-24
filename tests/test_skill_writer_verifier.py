from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eval.agent.task import AgentTask, TaskBudget
from eval.skills.measure import ArmResult, Measurement
from eval.skills.model_call import ModelRef, ModelReply
from eval.skills.verifier import (
    Verdict,
    measurement_summary,
    parse_verdict,
    verifier_messages,
    verify_draft,
)


def _arm(label: str, passes: int, attempts: int = 2) -> ArmResult:
    return ArmResult(
        label=label,
        passes=passes,
        attempts=attempts,
        pass_rate=passes / attempts,
        tokens=100,
        wall_s=1.0,
        skill_sha256=None,
        task_passes={"write-two": passes},
        failed_runs=[],
        run_dir=Path("/unused"),
    )


def _task() -> AgentTask:
    return AgentTask(
        id="write-two",
        kind="file-edit",
        description="write two",
        instruction="Make a.txt say two.",
        smoke=True,
        budget=TaskBudget(max_rounds=3, timeout_s=60),
        fixture={"a.txt": "one\n"},
        checker="",
        reference={"a.txt": "two\n"},
        path=Path("write-two.yaml"),
    )


class VerdictParsingTests(unittest.TestCase):
    def test_approve_and_reject_are_read(self) -> None:
        self.assertEqual(
            parse_verdict('{"verdict": "approve", "reason": "fits"}'),
            Verdict(True, "fits"),
        )
        self.assertEqual(
            parse_verdict('Sure: {"verdict": "reject", "reason": "no"}').approved, False
        )

    def test_anything_else_is_a_rejection(self) -> None:
        for reply in (
            "",
            "maybe",
            '{"verdict": "yes"}',
            "[1, 2]",
            '{"verdict": "approve"',
        ):
            self.assertFalse(parse_verdict(reply).approved, reply)


class VerifierCallTests(unittest.TestCase):
    def setUp(self) -> None:
        self.measurement = Measurement(
            without=_arm("without", 0), with_skill=_arm("with", 2)
        )

    def test_summary_carries_both_arms_and_the_delta(self) -> None:
        text = measurement_summary(self.measurement)
        self.assertIn("without: pass 0/2 (0.000)", text)
        self.assertIn("with: pass 2/2 (1.000)", text)
        self.assertIn("delta (with minus without): +1.000", text)

    def test_verifier_sees_one_fresh_conversation_with_no_writer_context(self) -> None:
        seen: list[list] = []

        def fake(ref: ModelRef, messages: list, purpose: str) -> ModelReply:
            seen.append(messages)
            self.assertEqual(purpose, "skill-verifier")
            return ModelReply(
                text='{"verdict": "approve", "reason": "ok"}',
                input_tokens=1,
                output_tokens=1,
                blocked=False,
            )

        verdict = verify_draft(
            ModelRef("openai", "gpt"),
            "---\nname: x\n---\n",
            [_task()],
            self.measurement,
            "(none)",
            complete=fake,
        )
        self.assertTrue(verdict.approved)
        self.assertEqual(len(seen), 1)
        self.assertEqual([m["role"] for m in seen[0]], ["system", "user"])
        self.assertNotIn(
            "writer", seen[0][1]["content"].lower().replace("writer's reasoning", "")
        )
        self.assertIn("Measured results", seen[0][1]["content"])

    def test_energy_stop_rejects(self) -> None:
        def blocked(ref: ModelRef, messages: list, purpose: str) -> ModelReply:
            return ModelReply(
                text="(energy stop)", input_tokens=0, output_tokens=0, blocked=True
            )

        verdict = verify_draft(
            ModelRef("openai", "gpt"),
            "x",
            [_task()],
            self.measurement,
            "",
            complete=blocked,
        )
        self.assertFalse(verdict.approved)
        self.assertIn("energy cap", verdict.reason)

    def test_messages_list_the_task_and_the_draft(self) -> None:
        messages = verifier_messages(
            "DRAFT-TEXT", [_task()], "summary-line", "evidence-line"
        )
        body = str(messages[1]["content"])
        self.assertIn("DRAFT-TEXT", body)
        self.assertIn("write-two (file-edit)", body)
        self.assertIn("summary-line", body)
        self.assertIn("evidence-line", body)
