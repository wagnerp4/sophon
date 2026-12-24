from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eval.agent.tools import (
    EVAL_TOOLS,
    AttemptState,
    SamplingParams,
    ToolExecutor,
    argument_problem,
    build_harness,
    build_session,
)


def _schema(name: str) -> dict:
    for tool in EVAL_TOOLS:
        if tool["function"]["name"] == name:
            return tool["function"]
    raise KeyError(name)


def _call(name: str, arguments: object) -> SimpleNamespace:
    return SimpleNamespace(id="c", name=name, arguments=arguments)


class ArgumentProblemTests(unittest.TestCase):
    def test_unknown_tool_has_no_schema(self) -> None:
        self.assertEqual(argument_problem(None, {}), "no such tool")

    def test_arguments_must_be_an_object(self) -> None:
        self.assertEqual(
            argument_problem(_schema("shell_exec"), None),
            "arguments are not a JSON object",
        )

    def test_required_argument_is_checked(self) -> None:
        self.assertEqual(
            argument_problem(_schema("shell_exec"), {}),
            "missing required argument 'command'",
        )

    def test_unexpected_argument_is_rejected(self) -> None:
        self.assertEqual(
            argument_problem(_schema("shell_exec"), {"command": "ls", "cwd": "/"}),
            "unexpected argument 'cwd'",
        )

    def test_string_type_is_checked(self) -> None:
        self.assertEqual(
            argument_problem(_schema("shell_exec"), {"command": 7}),
            "argument 'command' must be a string",
        )

    def test_valid_arguments_pass(self) -> None:
        self.assertIsNone(argument_problem(_schema("shell_exec"), {"command": "ls"}))
        self.assertIsNone(argument_problem(_schema("shell_pwd"), {}))


class ExecutorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.workdir = Path(self._tmp.name).resolve()
        self.state = AttemptState(
            backend_id="lmstudio",
            server_model="m",
            params=SamplingParams(16, 0.0, 1.0),
            project_root=self.workdir,
            tool_max_rounds=3,
        )
        self.harness = build_harness(self.workdir, sandbox="full")
        self.session = build_session(self.harness, self.workdir, command_timeout_s=30)
        self.executor = ToolExecutor(self.harness, self.session)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_invalid_call_is_counted_and_not_run(self) -> None:
        reply = self.executor(self.state, _call("shell_exec", {}))
        self.assertTrue(reply.startswith("error: invalid tool call shell_exec"))
        self.assertEqual(self.executor.invalid_calls, 1)
        self.assertEqual(self.executor.denials, 0)

    def test_allowed_command_runs_in_the_workdir(self) -> None:
        reply = self.executor(
            self.state, _call("shell_exec", {"command": "echo hi > out.txt"})
        )
        self.assertNotIn("permission denied", reply)
        self.assertEqual(
            (self.workdir / "out.txt").read_text(encoding="utf-8").strip(), "hi"
        )
        self.assertEqual(self.executor.invalid_calls, 0)
        self.assertEqual(self.state.last_permission, "allow")

    def test_call_that_needs_a_prompt_is_denied_without_one(self) -> None:
        # The circuit breaker asks for a recursive delete of the root. There is nobody to ask.
        reply = self.executor(self.state, _call("shell_exec", {"command": "rm -rf /"}))
        self.assertIn("permission denied", reply)
        self.assertEqual(self.executor.denials, 1)
        self.assertEqual(self.state.last_permission, "ask:deny")

    def test_unknown_sandbox_profile_resolves_to_no_profile(self) -> None:
        harness = build_harness(self.workdir, sandbox="no-such-profile")
        self.assertIsNone(harness.sandbox_profile)
        self.assertIn("sandbox", harness.resolve_sandbox().error or "")


if __name__ == "__main__":
    unittest.main()
