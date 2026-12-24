from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ChatCompletionResult, ToolCall
from cli.headless_run import RunSpec, run_headless
from cli.host.event_log import read_events


def _shell(command: str) -> ChatCompletionResult:
    call = ToolCall(id="c1", name="shell_exec", arguments={"command": command})
    return ChatCompletionResult(
        text="",
        tool_calls=[call],
        prompt_tokens=10,
        completion_tokens=5,
        finish_reason="tool_calls",
    )


def _say(text: str) -> ChatCompletionResult:
    return ChatCompletionResult(
        text=text, prompt_tokens=10, completion_tokens=5, finish_reason="stop"
    )


class ScriptedBackend:
    def __init__(self, steps: list[ChatCompletionResult]) -> None:
        self._steps = list(steps)

    def __call__(
        self, state: object, messages: list, tools: list | None
    ) -> ChatCompletionResult:
        return self._steps.pop(0) if self._steps else _say("done")


_BLOCK_SHELL = textwrap.dedent(
    """
    import sys
    sys.stderr.write("shell is blocked in this run")
    sys.exit(2)
    """
)


class HeadlessHookTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-hook-headless-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        (self.home / ".sophon").mkdir(parents=True)
        self.workdir = self.tmp / "repo"
        (self.workdir / ".sophon").mkdir(parents=True)
        self.guard = self.tmp / "guard.py"
        self.guard.write_text(_BLOCK_SHELL, encoding="utf-8")
        self.marker = self.workdir / "out.txt"
        self.log_path = self.tmp / "events.jsonl"
        env = mock.patch.dict(
            os.environ, {"HOME": str(self.home), "SOPHON_EVENT_LOG": str(self.log_path)}
        )
        env.start()
        self.addCleanup(env.stop)

    def _spec(self, **overrides: object) -> RunSpec:
        base: dict[str, object] = {
            "prompt": "write the file",
            "backend_id": "lmstudio",
            "model": "fake-model",
            "workdir": self.workdir,
            "max_rounds": 4,
            "max_new_tokens": 256,
            "temperature": 0.0,
            "top_p": 1.0,
            "sandbox": "full",
            "allow": ("shell_exec",),
            "timeout_s": 120.0,
            "command_timeout_s": 30.0,
            "completion_checks": 0,
        }
        base.update(overrides)
        return RunSpec(**base)  # type: ignore[arg-type]

    def _run(self, **overrides: object):
        backend = ScriptedBackend([_shell("echo hi > out.txt"), _say("finished")])
        return run_headless(self._spec(**overrides), complete_turn=backend)

    def _argv(self) -> str:
        return json.dumps(
            [sys.executable, str(self.guard)]
        )  # a JSON list is a valid YAML flow list

    def _write_user_hooks(self) -> None:
        (self.home / ".sophon" / "hooks.yaml").write_text(
            "hooks:\n  PreToolUse:\n    - matcher: shell_exec\n      command: "
            + self._argv()
            + "\n",
            encoding="utf-8",
        )

    def _write_project_hooks(self) -> None:
        (self.workdir / ".sophon" / "hooks.yaml").write_text(
            "hooks:\n  PreToolUse:\n    - command: " + self._argv() + "\n",
            encoding="utf-8",
        )

    def _trust(self) -> None:
        """Trust the repo and approve its project hooks, as /rules trust and /hooks approve do."""
        from hooks.approval import record_approval

        (self.home / ".sophon" / "trusted-rules.txt").write_text(
            os.path.normcase(str(self.workdir.resolve())) + "\n", encoding="utf-8"
        )
        hooks_file = self.workdir / ".sophon" / "hooks.yaml"
        if hooks_file.is_file():
            with mock.patch.dict(os.environ, {"HOME": str(self.home)}):
                error = record_approval(self.workdir, hooks_file.read_text(encoding="utf-8"))
            assert not error, error

    def test_user_hook_blocks_the_tool_and_the_log_says_so(self) -> None:
        self._write_user_hooks()
        report = self._run()
        self.assertFalse(self.marker.exists())
        self.assertEqual(report.permission_denials, 1)
        self.assertEqual(report.status, "completed")
        hook_runs = [e for e in read_events(self.log_path) if e["type"] == "hook.run"]
        self.assertEqual(len(hook_runs), 1)
        data = hook_runs[0]["data"]
        self.assertTrue(data["blocks"])
        self.assertEqual(data["decision"], "deny")
        self.assertEqual(data["reason"], "shell is blocked in this run")
        self.assertEqual(data["tool"], "shell_exec")
        self.assertEqual(data["source"], "user")

    def test_command_line_hook_file_is_used(self) -> None:
        extra = self.tmp / "extra.yaml"
        extra.write_text(
            "hooks:\n  PreToolUse:\n    - command: " + self._argv() + "\n",
            encoding="utf-8",
        )
        report = self._run(hook_files=(extra,))
        self.assertFalse(self.marker.exists())
        self.assertEqual(report.to_json()["run"]["hooks"], [str(extra)])

    def test_project_hook_is_ignored_until_the_repo_is_trusted(self) -> None:
        self._write_project_hooks()
        self._run()
        self.assertTrue(self.marker.exists(), "an untrusted repo's hook must not run")

    def test_project_hook_runs_once_the_repo_is_trusted(self) -> None:
        self._write_project_hooks()
        self._trust()
        self._run()
        self.assertFalse(self.marker.exists())

    def test_a_bad_hook_file_is_logged_as_a_config_problem(self) -> None:
        (self.home / ".sophon" / "hooks.yaml").write_text(
            "hooks:\n  Nope:\n    - command: [x]\n", encoding="utf-8"
        )
        self._run()
        problems = [e for e in read_events(self.log_path) if e["type"] == "hook.config"]
        self.assertEqual(len(problems), 1)
        self.assertIn("unknown event 'Nope'", problems[0]["data"]["problem"])


class ConfinerTests(unittest.TestCase):
    def test_full_profile_runs_the_hook_unwrapped(self) -> None:
        from cli.hook_wiring import sandbox_confiner

        harness = type("H", (), {})()
        harness.sandbox_profile = type("P", (), {"mode": "full"})()
        confine = sandbox_confiner(harness)
        self.assertEqual(confine(["hook", "--x"], Path(".")), (["hook", "--x"], None))

    def test_confined_profile_wraps_the_hook_or_refuses_with_a_reason(self) -> None:
        from cli.hook_wiring import sandbox_confiner

        if sys.platform != "linux":
            self.skipTest("the confined wrapper is checked on Linux here")
        tmp = Path(tempfile.mkdtemp(prefix="sophon-hook-confine-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        harness = type("H", (), {})()
        harness.sandbox_profile = type(
            "P", (), {"mode": "read-only", "shell_backend": "auto"}
        )()
        harness.workspace_path = lambda: tmp
        harness.resolve_sandbox = lambda: type("R", (), {"error": "error: x"})()
        result = sandbox_confiner(harness)(["/usr/bin/python3", "hook.py"], tmp)
        if isinstance(result, str):
            self.assertTrue(result.startswith("error:"))
        else:
            argv, _env = result
            self.assertNotEqual(argv, ["/usr/bin/python3", "hook.py"])
            self.assertIn("hook.py", argv[-1])


if __name__ == "__main__":
    unittest.main()
