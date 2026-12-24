from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from test_agent_eval_runner import _write_task

from backend.openai_compat import ChatCompletionResult, ToolCall
from eval.agent.attempt import SYSTEM_PROMPT, AttemptSpec, system_prompt
from eval.agent.runner import run_suite
from eval.agent.task import load_agent_tasks

_SKILL = "## Skill: write files\nUse echo with a redirect."


class SystemExtraTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.tasks_dir = self.root / "tasks"
        self.tasks_dir.mkdir()
        _write_task(self.tasks_dir, "write-two", smoke=True)
        self.seen: list[str] = []

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _backend(self, state: object, messages: list, tools: list | None):
        self.seen.append(str(messages[0]["content"]))
        if any(message.get("role") == "tool" for message in messages):
            return ChatCompletionResult(
                text="done", prompt_tokens=5, completion_tokens=1
            )
        call = ToolCall(
            id="k", name="shell_exec", arguments={"command": "echo two > a.txt"}
        )
        return ChatCompletionResult(
            text="", tool_calls=[call], prompt_tokens=5, completion_tokens=1
        )

    def _run(self, system_extra: str | None) -> dict:
        self.seen.clear()
        _report, run_dir = run_suite(
            load_agent_tasks(self.tasks_dir),
            AttemptSpec(backend_id="lmstudio", model="fake", sandbox="full"),
            attempts=1,
            out_root=self.root / "out",
            suite_name="test",
            tasks_dir=self.tasks_dir,
            project_root=self.root,
            complete_turn=self._backend,
            system_extra=system_extra,
        )
        return json.loads((run_dir / "results.json").read_text(encoding="utf-8"))

    def test_extra_text_reaches_the_system_prompt(self) -> None:
        self._run(_SKILL)
        self.assertTrue(self.seen)
        self.assertTrue(all(text == system_prompt(_SKILL) for text in self.seen))
        self.assertTrue(self.seen[0].startswith(SYSTEM_PROMPT))
        self.assertIn(_SKILL, self.seen[0])

    def test_no_extra_keeps_the_plain_prompt(self) -> None:
        harness = self._run(None)["harness"]
        self.assertTrue(all(text == SYSTEM_PROMPT for text in self.seen))
        self.assertIsNone(harness["system_extra_sha256"])

    def test_results_name_the_extra_text_by_hash(self) -> None:
        harness = self._run(_SKILL)["harness"]
        self.assertEqual(len(harness["system_extra_sha256"]), 16)
        self.assertNotEqual(
            harness["system_prompt_sha256"],
            self._run(None)["harness"]["system_prompt_sha256"],
        )
