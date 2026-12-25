"""Hooks in the agent eval: the suite's own hooks file, run by each attempt and recorded in the spec.
A scripted model asks for a shell command; the hook is a real small script, no model is needed."""

from __future__ import annotations

import hashlib
import io
import json
import os
import sys
import tempfile
import textwrap
import unittest
from contextlib import redirect_stderr
from pathlib import Path
from unittest.mock import patch

import yaml

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ChatCompletionResult, ToolCall
from eval.agent.attempt import AttemptSpec, run_attempt
from eval.agent.cli import main as eval_main
from eval.agent.hooks import hook_record, load_suite_hooks
from eval.agent.runner import harness_spec
from eval.agent.task import AgentTask, TaskBudget

REASON = "no shell in this suite"


def _task() -> AgentTask:
    return AgentTask(
        id="list-files",
        kind="read-only",
        description="list files",
        instruction="List the files in this folder with a shell command.",
        smoke=True,
        # 120 s: a call needs 60 s usable after the 30 s margin (cli.request_budget).
        budget=TaskBudget(max_rounds=3, timeout_s=120),
        fixture={"a.txt": "one\n"},
        checker="import sys\nsys.exit(0)\n",
        reference={"a.txt": "one\n"},
        path=Path("list-files.yaml"),
    )


class _Model:
    """Asks for one shell command, then stops. Records what it was told about the call."""

    def __init__(self) -> None:
        self.calls = 0

    def __call__(
        self, _state: object, messages: list, _tools: object
    ) -> ChatCompletionResult:
        self.calls += 1
        if self.calls == 1:
            call = ToolCall(
                id="c1", name="shell_exec", arguments={"command": "ls"}, parse_error=""
            )
            return ChatCompletionResult(
                text="",
                tool_calls=[call],
                prompt_tokens=10,
                completion_tokens=2,
                finish_reason="tool_calls",
            )
        return ChatCompletionResult(
            text="done", prompt_tokens=10, completion_tokens=2, finish_reason="stop"
        )


class SuiteHooksTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.scripts = self.root / "scripts"
        self.scripts.mkdir()
        self.hooks_file = self.root / "hooks.yaml"
        (self.root / "scratch").mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _script(self, name: str, body: str) -> list[str]:
        path = self.scripts / name
        path.write_text(textwrap.dedent(body), encoding="utf-8")
        return [sys.executable, str(path)]

    def _write_hooks(self, argv: list[str], *, on_failure: str = "allow") -> None:
        data = {
            "hooks": {
                "PreToolUse": [
                    {"matcher": "shell_exec", "command": argv, "on_failure": on_failure}
                ]
            }
        }
        self.hooks_file.write_text(yaml.safe_dump(data), encoding="utf-8")

    def _attempt(self, hooks):
        spec = AttemptSpec(
            backend_id="lmstudio", model="fake", sandbox="full", hooks=hooks
        )
        return run_attempt(
            _task(),
            spec,
            1,
            scratch_root=self.root / "scratch",
            complete_turn=_Model(),
            energy_root=None,
        )

    def test_the_named_file_is_loaded_and_recorded_without_its_commands(self) -> None:
        self._write_hooks(self._script("guard.py", "import sys\nsys.exit(0)\n"))
        hooks, problem = load_suite_hooks(self.hooks_file)
        self.assertEqual(problem, "")
        self.assertEqual(len(hooks.specs), 1)
        self.assertEqual(
            hooks.file_sha256, hashlib.sha256(self.hooks_file.read_bytes()).hexdigest()
        )
        record = hook_record(hooks)
        self.assertEqual(record["hooks"][0]["event"], "PreToolUse")
        self.assertEqual(record["hooks"][0]["matcher"], "shell_exec")
        self.assertNotIn("command", json.dumps(record))
        self.assertNotIn("guard.py", json.dumps(record))

    def test_the_users_own_hooks_are_not_read(self) -> None:
        home = self.root / "home"
        (home / ".sophon").mkdir(parents=True)
        self._write_hooks(self._script("guard.py", "import sys\nsys.exit(2)\n"))
        (home / ".sophon" / "hooks.yaml").write_text(
            yaml.safe_dump({"hooks": {"Stop": [{"command": ["true"]}]}}),
            encoding="utf-8",
        )
        empty = self.root / "empty.yaml"
        empty.write_text("hooks: {}\n", encoding="utf-8")
        with patch.dict(os.environ, {"HOME": str(home)}):
            hooks, problem = load_suite_hooks(empty)
        self.assertEqual(problem, "")
        self.assertEqual(hooks.specs, ())

    def test_a_broken_file_is_a_problem_not_a_silent_drop(self) -> None:
        self.hooks_file.write_text("hooks: [not, a, mapping\n", encoding="utf-8")
        hooks, problem = load_suite_hooks(self.hooks_file)
        self.assertIsNone(hooks)
        self.assertIn("not valid YAML", problem)

    def test_a_blocking_hook_denies_the_shell_call_in_every_attempt(self) -> None:
        guard = self._script(
            "guard.py",
            f"import sys\nsys.stderr.write({REASON!r})\nsys.exit(2)\n",
        )
        self._write_hooks(guard)
        hooks, _problem = load_suite_hooks(self.hooks_file)
        result = self._attempt(hooks)
        record = result.record
        self.assertEqual(record.permission_denials, 1)
        self.assertEqual(record.hook_runs, 1)
        self.assertEqual(record.hook_blocks, 1)
        tool_text = [
            str(m.get("content")) for m in result.transcript if m.get("role") == "tool"
        ]
        self.assertEqual(len(tool_text), 1)
        self.assertIn(REASON, tool_text[0])

    def test_an_allowing_hook_runs_without_blocking(self) -> None:
        allow = self._script("allow.py", "import sys\nsys.exit(0)\n")
        self._write_hooks(allow)
        hooks, _problem = load_suite_hooks(self.hooks_file)
        record = self._attempt(hooks).record
        self.assertEqual(record.hook_runs, 1)
        self.assertEqual(record.hook_blocks, 0)
        self.assertEqual(record.permission_denials, 0)

    def test_no_hooks_runs_none_and_the_spec_says_so(self) -> None:
        record = self._attempt(None).record
        self.assertEqual(record.hook_runs, 0)
        self.assertEqual(hook_record(None), {"file_sha256": None, "hooks": []})

    def test_the_spec_records_the_hook_set(self) -> None:
        self._write_hooks(self._script("guard.py", "import sys\nsys.exit(0)\n"))
        hooks, _problem = load_suite_hooks(self.hooks_file)
        spec = AttemptSpec(
            backend_id="lmstudio", model="fake", sandbox="full", hooks=hooks
        )
        harness = harness_spec(spec, [_task()], self.root, self.root, attempts=1)
        self.assertEqual(harness["hooks"]["file_sha256"], hooks.file_sha256)
        self.assertEqual(len(harness["hooks"]["hooks"]), 1)

    def test_the_cli_refuses_a_hooks_file_it_cannot_load(self) -> None:
        err = io.StringIO()
        with redirect_stderr(err):
            code = eval_main(
                ["--model", "fake", "--hooks", str(self.root / "missing.yaml")]
            )
        self.assertEqual(code, 2)
        self.assertIn("--hooks", err.getvalue())


if __name__ == "__main__":
    unittest.main()
