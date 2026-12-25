"""The read-only tasks must be able to write their answer under the eval's sandbox.

The Linux sandbox refuses a new entry at the workspace root, so a task that asks for
answer.txt there needs the file in its fixture. A baseline run (nemotron-4b, 12 of 12 read
attempts) failed on exactly that: every write was denied and the checker found no answer.
The replay runs the first attempt's tool calls with a scripted backend, through the real
workspace-write sandbox. It is skipped where the sandbox cannot start here.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ChatCompletionResult, ToolCall
from eval.agent.attempt import AttemptSpec, run_attempt
from eval.agent.metrics import STOP_COMPLETED
from eval.agent.task import AgentTask, load_agent_tasks

TASKS_DIR = _ROOT / "data" / "agent_tasks"
READ_TASK_ID = "read-count-todos"
# The calls of the baseline's read-count-todos-1 attempt, before its write was refused.
FIRST_ATTEMPT_CALLS = (
    ("shell_ls", {"path": "src"}),
    ("shell_read", {"path": "src/a.py"}),
    ("shell_read", {"path": "src/b.py"}),
    ("shell_read", {"path": "src/c.py"}),
    ("shell_exec", {"command": "echo 3 > answer.txt"}),
)


def _call(index: int, name: str, arguments: dict) -> ChatCompletionResult:
    tool_call = ToolCall(id=f"c{index}", name=name, arguments=arguments)
    return ChatCompletionResult(
        text="",
        tool_calls=[tool_call],
        prompt_tokens=100,
        completion_tokens=10,
        finish_reason="tool_calls",
    )


def _replay_steps() -> list[ChatCompletionResult]:
    steps = [_call(i, name, args) for i, (name, args) in enumerate(FIRST_ATTEMPT_CALLS)]
    steps.append(
        ChatCompletionResult(
            text="3",
            prompt_tokens=120,
            completion_tokens=2,
            finish_reason="stop",
        )
    )
    return steps


class ScriptedBackend:
    """Returns the scripted completions in order."""

    def __init__(self, steps: list[ChatCompletionResult]) -> None:
        self._steps = list(steps)

    def __call__(
        self, state: object, messages: list, tools: list | None
    ) -> ChatCompletionResult:
        return self._steps.pop(0)


class ReadTaskAnswerFileTests(unittest.TestCase):
    def test_every_read_task_that_names_answer_txt_has_it_in_the_fixture(self) -> None:
        read_tasks = [
            task
            for task in load_agent_tasks(TASKS_DIR)
            if task.kind == "read-only" and "answer.txt" in task.instruction
        ]
        self.assertTrue(read_tasks, "expected read-only tasks that write answer.txt")
        for task in read_tasks:
            with self.subTest(task=task.id):
                self.assertEqual(task.fixture.get("answer.txt"), "")


class ReadTaskReplayTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.scratch = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _read_task(self) -> AgentTask:
        tasks = {task.id: task for task in load_agent_tasks(TASKS_DIR)}
        return tasks[READ_TASK_ID]

    def test_replayed_first_attempt_is_credited_under_workspace_write(self) -> None:
        spec = AttemptSpec(
            backend_id="lmstudio",
            model="fake-model",
            sandbox="workspace-write",
            completion_checks=0,
        )
        result = run_attempt(
            self._read_task(),
            spec,
            1,
            scratch_root=self.scratch,
            complete_turn=ScriptedBackend(_replay_steps()),
        )
        record = result.record
        if record.infra_error:
            self.skipTest(f"workspace-write sandbox unavailable here: {record.error}")
        self.assertTrue(record.passed, record.check_output)
        self.assertEqual(record.stop_reason, STOP_COMPLETED)
        self.assertEqual(record.tool_calls, len(FIRST_ATTEMPT_CALLS))


if __name__ == "__main__":
    unittest.main()
