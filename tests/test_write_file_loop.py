"""Task-mode attempts that write their files with write_file, replayed by a scripted backend.

The two tasks are the real ones from data/agent_tasks: the scripted model writes the files a
model with the tool would write, and the task's own checker grades the folder. With the tool
off, the same write is an unknown tool call and the attempt does not pass.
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
from eval.agent.task import load_agent_task
from integrations.shell.refusal import ROOT_CREATE, refusal_for

TASKS_DIR = _ROOT / "data" / "agent_tasks"

RENAMED_USERS = (
    "def load_user(user_id):\n"
    '    users = {1: "ada", 2: "grace"}\n'
    "    return users.get(user_id)\n"
)
RENAMED_APP = (
    "from users import load_user\n"
    "\n"
    "\n"
    "def greeting(user_id):\n"
    "    name = load_user(user_id)\n"
    '    return f"hello {name}" if name else "unknown user"\n'
    "\n"
    "\n"
    'if __name__ == "__main__":\n'
    "    print(greeting(1))\n"
    "    print(greeting(3))\n"
)
FIXED_PAGING = (
    "def pages(items, size):\n"
    '    """Split items into lists of at most size. An empty list has no pages."""\n'
    "    if size <= 0:\n"
    '        raise ValueError("size must be positive")\n'
    "    return [items[i : i + size] for i in range(0, len(items), size)]\n"
)


def _write(path: str, content: str, call_id: str = "w1") -> ChatCompletionResult:
    call = ToolCall(
        id=call_id, name="write_file", arguments={"path": path, "content": content}
    )
    return ChatCompletionResult(
        text="",
        tool_calls=[call],
        prompt_tokens=100,
        completion_tokens=20,
        finish_reason="tool_calls",
    )


def _say(text: str) -> ChatCompletionResult:
    return ChatCompletionResult(
        text=text, prompt_tokens=120, completion_tokens=5, finish_reason="stop"
    )


class ScriptedBackend:
    """Returns the scripted completions in order; a folder with no script left gets a plain reply."""

    def __init__(self, steps: list[ChatCompletionResult]) -> None:
        self._steps = list(steps)
        self.tool_names_offered: list[list[str]] = []

    def __call__(
        self, state: object, messages: list, tools: list | None
    ) -> ChatCompletionResult:
        self.tool_names_offered.append(
            [str(t["function"]["name"]) for t in tools or []]
        )
        if not self._steps:
            return _say("nothing more to do")
        return self._steps.pop(0)


class WriteToolLoopTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="write-loop-")
        self.scratch = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(
        self,
        task_file: str,
        steps: list[ChatCompletionResult],
        *,
        write_tool: bool,
        sandbox: str = "full",
        root_create: str = "allow",
    ):
        task = load_agent_task(TASKS_DIR / task_file)
        spec = AttemptSpec(
            backend_id="lmstudio",
            model="fake-model",
            sandbox=sandbox,
            root_create=root_create,
            completion_checks=0,
            write_tool=write_tool,
        )
        backend = ScriptedBackend(steps)
        result = run_attempt(
            task, spec, 1, scratch_root=self.scratch, complete_turn=backend
        )
        return result, backend

    def test_refactor_rename_function_passes_with_the_tool_on(self) -> None:
        steps = [
            _write("users.py", RENAMED_USERS, "w1"),
            _write("app.py", RENAMED_APP, "w2"),
            _say("renamed fetch_user to load_user"),
        ]
        result, backend = self._run(
            "refactor-rename-function.yaml", steps, write_tool=True
        )
        record = result.record
        self.assertTrue(record.passed)
        self.assertEqual(record.stop_reason, STOP_COMPLETED)
        self.assertEqual(record.tool_calls, 2)
        self.assertEqual(record.invalid_tool_calls, 0)
        self.assertIn("write_file", backend.tool_names_offered[0])
        tool_rows = [m for m in result.transcript if m.get("role") == "tool"]
        self.assertEqual(
            [m.get("name") for m in tool_rows], ["write_file", "write_file"]
        )
        self.assertIn("(replaced)", str(tool_rows[0].get("content")))

    def test_bugfix_pagination_passes_with_the_tool_on(self) -> None:
        steps = [_write("paging.py", FIXED_PAGING), _say("kept the partial last page")]
        result, _backend = self._run("bugfix-pagination.yaml", steps, write_tool=True)
        self.assertTrue(result.record.passed)
        self.assertEqual(result.record.tool_calls, 1)
        self.assertEqual(result.record.check_exit, 0)

    def test_the_same_write_with_the_tool_off_is_an_invalid_call(self) -> None:
        steps = [_write("paging.py", FIXED_PAGING), _say("done")]
        result, backend = self._run("bugfix-pagination.yaml", steps, write_tool=False)
        self.assertNotIn("write_file", backend.tool_names_offered[0])
        self.assertEqual(result.record.invalid_tool_calls, 1)
        self.assertFalse(result.record.passed)

    def test_a_new_root_file_is_written_under_the_default_allow(self) -> None:
        # main's default root_create is allow: a new plain root file is written by write_file too.
        steps = [_write("answer.txt", "42\n"), _say("done")]
        result, _backend = self._run(
            "bugfix-pagination.yaml", steps, write_tool=True, sandbox="workspace-write"
        )
        tool_rows = [m for m in result.transcript if m.get("role") == "tool"]
        self.assertIn("(created)", str(tool_rows[0].get("content")))
        self.assertEqual(result.record.invalid_tool_calls, 0)

    def test_a_root_file_refused_three_times_is_stopped_on_the_fourth_call(
        self,
    ) -> None:
        # Different content each time, so the repeat guard does not stop the calls first.
        steps = [_write("answer.txt", f"{i}\n", f"w{i}") for i in range(4)] + [
            _say("gave up")
        ]
        result, _backend = self._run(
            "bugfix-pagination.yaml",
            steps,
            write_tool=True,
            sandbox="workspace-write",
            root_create="strict",
        )
        texts = [
            str(m.get("content")) for m in result.transcript if m.get("role") == "tool"
        ]
        self.assertEqual(len(texts), 4)
        for text in texts[:3]:
            self.assertIn(
                "error: write_file refused: a new entry in the project root", text
            )
            self.assertIn(refusal_for(ROOT_CREATE, "answer.txt").line(), text)
        self.assertIn("was refused by the sandbox 3 times on answer.txt", texts[3])
        self.assertFalse(result.record.passed)


if __name__ == "__main__":
    unittest.main()
