from __future__ import annotations

import hashlib
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from test_agent_eval_runner import _write_task

from backend.openai_compat import ChatCompletionResult, ToolCall
from eval.agent.attempt import AttemptSpec
from eval.agent.task import load_agent_tasks
from eval.skills.measure import describe_arm, run_arm

_MARKER = "SKILL-MARKER-WRITE-TWO"
_SKILL = f"## Skill\n{_MARKER}: write the word with echo."


def _executor(good_with_skill: bool = True):
    """Scripted executor: writes the right answer only when the skill marker is in its prompt."""

    def complete(
        state: object, messages: list, tools: list | None
    ) -> ChatCompletionResult:
        if any(message.get("role") == "tool" for message in messages):
            return ChatCompletionResult(
                text="done", prompt_tokens=10, completion_tokens=2
            )
        system = str(messages[0]["content"])
        has_skill = _MARKER in system
        word = "two" if (has_skill and good_with_skill) else "one"
        call = ToolCall(
            id="k", name="shell_exec", arguments={"command": f"echo {word} > a.txt"}
        )
        return ChatCompletionResult(
            text="", tool_calls=[call], prompt_tokens=30, completion_tokens=5
        )

    return complete


class MeasureTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.tasks_dir = self.root / "tasks"
        self.tasks_dir.mkdir()
        _write_task(self.tasks_dir, "write-two", smoke=True)
        self.tasks = load_agent_tasks(self.tasks_dir)
        self.spec = AttemptSpec(backend_id="lmstudio", model="fake", sandbox="full")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _arm(
        self, label: str, skill: str | None, executor, attempts: int = 2
    ) -> object:
        return run_arm(
            label,
            self.tasks,
            self.spec,
            attempts=attempts,
            out_root=self.root / "out",
            tasks_dir=self.tasks_dir,
            project_root=self.root,
            skill_text=skill,
            complete_turn=executor,
        )

    def test_without_arm_never_sees_the_draft(self) -> None:
        arm = self._arm("without", None, _executor())
        self.assertEqual(arm.passes, 0)
        self.assertEqual(arm.attempts, 2)
        self.assertIsNone(arm.skill_sha256)
        self.assertEqual(arm.task_passes, {"write-two": 0})
        self.assertEqual(len(arm.failed_runs), 2)

    def test_with_arm_records_the_draft_hash_and_its_gain(self) -> None:
        without = self._arm("without", None, _executor())
        with_skill = self._arm("with", _SKILL, _executor())
        self.assertEqual(with_skill.pass_rate, 1.0)
        self.assertEqual(len(with_skill.skill_sha256 or ""), 16)
        self.assertEqual(with_skill.skill_sha256, _hash_of(_SKILL))
        self.assertGreater(with_skill.pass_rate - without.pass_rate, 0)
        self.assertGreater(with_skill.tokens, 0)
        self.assertGreaterEqual(with_skill.wall_s, 0.0)

    def test_a_skill_that_hurts_gives_a_negative_delta(self) -> None:
        def hurt(
            state: object, messages: list, tools: list | None
        ) -> ChatCompletionResult:
            if any(message.get("role") == "tool" for message in messages):
                return ChatCompletionResult(
                    text="done", prompt_tokens=1, completion_tokens=1
                )
            call = ToolCall(
                id="k", name="shell_exec", arguments={"command": "echo two > a.txt"}
            )
            return ChatCompletionResult(
                text="", tool_calls=[call], prompt_tokens=1, completion_tokens=1
            )

        without = self._arm("without", None, hurt)
        with_skill = self._arm("with", _SKILL, _executor(good_with_skill=False))
        self.assertLess(with_skill.pass_rate - without.pass_rate, 0)

    def test_progress_line_names_the_arm(self) -> None:
        arm = self._arm("without", None, _executor(), attempts=1)
        self.assertTrue(
            describe_arm(arm).startswith("without: pass=0/1 (0.000) tokens=")
        )


def _hash_of(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:16]
