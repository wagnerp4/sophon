"""The write_file switch as each entry point sets it: env default, /eval agent, eval-agent, run,
the Terminal-Bench adapter's command, the report's harness spec, the prompt tip and the event log.

Nothing here runs a model: the scripted backends replay the calls, and the suite runner is mocked
where only the spec it receives matters.
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
for _path in (_SRC, _ROOT / "integrations" / "terminal_bench"):
    if str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

from sophon_tb.command import SophonRunSettings, build_run_command

from backend.openai_compat import ChatCompletionResult, ToolCall
from cli.headless_run import RunSpec, run_headless, system_prompt
from cli.headless_run import main as headless_main
from cli.host.event_log import read_events
from eval.agent import cli as agent_cli
from eval.agent import slash
from eval.agent.attempt import AttemptSpec
from eval.agent.attempt import system_prompt as attempt_system_prompt
from eval.agent.report import SuiteReport
from eval.agent.runner import harness_spec
from eval.agent.task import load_agent_tasks
from eval.agent.tools import ToolExecutor, build_harness, build_session
from integrations.shell.tools import TASK_WRITE_TIP
from integrations.shell.write_file import (
    MAX_BYTES_ENV,
    TOOL_ENV,
    WRITE_FILE,
    WRITE_FILE_TIP,
    resolve_write_tool,
)

TASKS_DIR = _ROOT / "data" / "agent_tasks"


def _write(path: str, content: str) -> ChatCompletionResult:
    call = ToolCall(
        id="w1", name=WRITE_FILE, arguments={"path": path, "content": content}
    )
    return ChatCompletionResult(
        text="",
        tool_calls=[call],
        prompt_tokens=10,
        completion_tokens=5,
        finish_reason="tool_calls",
    )


def _say(text: str) -> ChatCompletionResult:
    return ChatCompletionResult(
        text=text, prompt_tokens=10, completion_tokens=2, finish_reason="stop"
    )


class ScriptedBackend:
    def __init__(self, steps: list[ChatCompletionResult]) -> None:
        self._steps = list(steps)

    def __call__(
        self, state: object, messages: list, tools: list | None
    ) -> ChatCompletionResult:
        return self._steps.pop(0) if self._steps else _say("done")


class EnvDefaultTests(unittest.TestCase):
    def test_the_environment_turns_the_tool_on_when_no_switch_is_given(self) -> None:
        with mock.patch.dict(os.environ, {TOOL_ENV: "1"}):
            self.assertTrue(resolve_write_tool(None))
            self.assertFalse(resolve_write_tool("off"))

    def test_the_tool_is_off_by_default(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(TOOL_ENV, None)
            self.assertFalse(resolve_write_tool(None))


def _suite_report() -> SuiteReport:
    return SuiteReport(
        suite="smoke",
        created_utc="t",
        harness={"model": {"name": "m"}},
        attempts=3,
        passes=2,
        pass_rate=2 / 3,
        pass_interval_95=(0.1, 0.9),
        infra_error_rate=0.0,
        invalid_call_rate=0.0,
        mean_rounds=1.0,
        input_tokens=10,
        output_tokens=5,
        tokens_per_solved=7.5,
        seconds_per_solved=1.0,
        tokens_estimated=False,
    )


class SlashSwitchTests(unittest.TestCase):
    def _run(self, args: list[str]) -> tuple[list[str], mock.MagicMock]:
        lines: list[str] = []
        state = SimpleNamespace(backend_id="lmstudio", server_model="m")
        suite = mock.patch.object(
            slash, "run_suite", return_value=(_suite_report(), Path("/x"))
        )
        table = mock.patch.object(slash, "format_table", return_value="")
        env = mock.patch.dict(os.environ, {}, clear=False)
        with suite as run, table, env:
            os.environ.pop(TOOL_ENV, None)
            slash.run_agent_slash(state, args, lines.append)
        return lines, run

    def test_write_tool_on_reaches_the_attempt_spec(self) -> None:
        _lines, run = self._run(["smoke", "--write-tool", "on"])
        self.assertTrue(run.call_args.args[1].write_tool)

    def test_the_equals_form_is_read_and_the_default_is_off(self) -> None:
        _lines, run = self._run(["--write-tool=on"])
        self.assertTrue(run.call_args.args[1].write_tool)
        _lines, run = self._run(["smoke"])
        self.assertFalse(run.call_args.args[1].write_tool)

    def test_a_bad_switch_value_is_reported_and_nothing_runs(self) -> None:
        lines, run = self._run(["--write-tool", "maybe"])
        run.assert_not_called()
        self.assertIn("write-tool must be on or off", lines[0])


class EvalAgentCliTests(unittest.TestCase):
    def _main(
        self, argv: list[str], env: dict[str, str] | None = None
    ) -> tuple[int, mock.MagicMock]:
        # OSError from the mocked suite ends the run after the spec is built, with no model.
        suite = mock.patch.object(agent_cli, "run_suite", side_effect=OSError("stop"))
        env_patch = mock.patch.dict(os.environ, {}, clear=False)
        with (
            env_patch,
            suite as run,
            redirect_stdout(io.StringIO()),
            redirect_stderr(io.StringIO()),
        ):
            os.environ.pop(TOOL_ENV, None)
            os.environ.pop(MAX_BYTES_ENV, None)
            os.environ.update(env or {})
            code = agent_cli.main(argv)
        return code, run

    def test_write_tool_flag_sets_the_spec_for_every_attempt(self) -> None:
        argv = ["--backend", "lmstudio", "--model", "m", "--tasks-dir", str(TASKS_DIR)]
        _code, run = self._main([*argv, "--write-tool", "on"])
        self.assertTrue(run.call_args.args[1].write_tool)

    def test_default_is_off(self) -> None:
        argv = ["--backend", "lmstudio", "--model", "m", "--tasks-dir", str(TASKS_DIR)]
        _code, run = self._main(argv)
        self.assertFalse(run.call_args.args[1].write_tool)

    def test_the_environment_default_turns_it_on(self) -> None:
        argv = ["--backend", "lmstudio", "--model", "m", "--tasks-dir", str(TASKS_DIR)]
        _code, run = self._main(argv, env={TOOL_ENV: "1"})
        self.assertTrue(run.call_args.args[1].write_tool)

    def test_a_bad_max_bytes_setting_is_a_usage_error_before_any_run(self) -> None:
        argv = ["--backend", "lmstudio", "--model", "m", "--tasks-dir", str(TASKS_DIR)]
        code, run = self._main(argv, env={TOOL_ENV: "on", MAX_BYTES_ENV: "0"})
        self.assertEqual(code, 2)
        run.assert_not_called()


class HarnessSpecTests(unittest.TestCase):
    def _spec(self, write_tool: bool) -> dict:
        tasks = load_agent_tasks(TASKS_DIR)[:1]
        spec = AttemptSpec(backend_id="lmstudio", model="m", write_tool=write_tool)
        with mock.patch.dict(os.environ, {"SOPHON_TASK_WRITE_MAX_BYTES": "4096"}):
            return harness_spec(spec, tasks, TASKS_DIR, _ROOT, attempts=1)

    def test_the_report_names_the_switch_its_cap_and_the_tool(self) -> None:
        on = self._spec(True)
        self.assertEqual(on["write_tool"], {"enabled": True, "max_bytes": 4096})
        self.assertIn(WRITE_FILE, on["tools"])
        self.assertIn(WRITE_FILE, on["allow_rules"])

    def test_off_records_no_cap_and_no_write_tool(self) -> None:
        off = self._spec(False)
        self.assertEqual(off["write_tool"], {"enabled": False, "max_bytes": None})
        self.assertNotIn(WRITE_FILE, off["tools"])
        self.assertNotIn(WRITE_FILE, off["allow_rules"])

    def test_the_system_prompt_hash_follows_the_tip(self) -> None:
        self.assertNotEqual(
            self._spec(True)["system_prompt_sha256"],
            self._spec(False)["system_prompt_sha256"],
        )

    def test_the_prompt_tip_points_at_the_tool_when_on(self) -> None:
        self.assertIn(WRITE_FILE_TIP, attempt_system_prompt(write_tool=True))
        self.assertNotIn(TASK_WRITE_TIP[0], attempt_system_prompt(write_tool=True))
        self.assertIn(TASK_WRITE_TIP[0], attempt_system_prompt(write_tool=False))
        self.assertIn("write_file", system_prompt(True))
        self.assertNotIn("write_file", system_prompt(False))


class TerminalBenchCommandTests(unittest.TestCase):
    def _settings(self, **overrides: object) -> SophonRunSettings:
        base: dict[str, object] = {
            "instruction": "Fix it",
            "backend": "lmstudio",
            "model": "qwen2.5-coder-7b",
        }
        base.update(overrides)
        return SophonRunSettings(**base)  # type: ignore[arg-type]

    @staticmethod
    def _switch(command: str) -> str:
        argv = command.split(" ")
        return argv[argv.index("--write-tool") + 1]

    def test_the_adapter_passes_the_switch_as_on_or_off_either_way(self) -> None:
        self.assertEqual(self._switch(build_run_command(self._settings())), "off")
        self.assertEqual(
            self._switch(build_run_command(self._settings(write_tool=True))), "on"
        )


class GateTests(unittest.TestCase):
    """The harness gate: write_file asks, so a task run without an allow rule is denied, not prompted."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.workdir = Path(self._tmp.name) / "project"
        self.workdir.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _call(self, executor: ToolExecutor, path: str) -> str:
        call = SimpleNamespace(
            name=WRITE_FILE, arguments={"path": path, "content": "x\n"}
        )
        state = SimpleNamespace(events=None)
        return executor(state, call)  # type: ignore[arg-type]

    def test_without_an_allow_rule_the_write_is_denied_and_not_made(self) -> None:
        harness = build_harness(self.workdir, "full", write_tool=False)
        session = build_session(harness, self.workdir, 30.0)
        executor = ToolExecutor(harness, session, write_tool=True)
        text = self._call(executor, "src/app.py")
        self.assertIn("permission", text.lower())
        self.assertEqual(executor.denials, 1)
        self.assertFalse((self.workdir / "src" / "app.py").exists())

    def test_with_the_switch_on_the_allow_rule_lets_the_write_through(self) -> None:
        harness = build_harness(self.workdir, "full", write_tool=True)
        session = build_session(harness, self.workdir, 30.0)
        executor = ToolExecutor(harness, session, write_tool=True)
        self.assertIn("(created)", self._call(executor, "src/app.py"))
        self.assertEqual(executor.denials, 0)
        self.assertTrue((self.workdir / "src" / "app.py").is_file())


class HeadlessWriteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.workdir = self.tmp / "project"
        self.workdir.mkdir()
        (self.workdir / "src").mkdir()

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)
        self._tmp.cleanup()

    def _spec(self, write_tool: bool) -> RunSpec:
        return RunSpec(
            prompt="write the file",
            backend_id="lmstudio",
            model="fake-model",
            workdir=self.workdir,
            max_rounds=4,
            max_new_tokens=256,
            temperature=0.0,
            top_p=1.0,
            sandbox="full",
            allow=(),
            timeout_s=120.0,
            command_timeout_s=30.0,
            completion_checks=0,
            write_tool=write_tool,
        )

    def test_a_write_runs_with_the_switch_on_and_is_logged_without_its_content(
        self,
    ) -> None:
        log_path = self.tmp / "events.jsonl"
        backend = ScriptedBackend([_write("src/app.py", "x = 1\n"), _say("done")])
        with mock.patch.dict(os.environ, {"SOPHON_EVENT_LOG": str(log_path)}):
            report = run_headless(self._spec(True), complete_turn=backend)
        self.assertEqual(
            (self.workdir / "src" / "app.py").read_text(encoding="utf-8"), "x = 1\n"
        )
        self.assertTrue(report.to_json()["run"]["write_tool"]["enabled"])
        events = read_events(log_path)
        writes = [event["data"] for event in events if event["type"] == "file.write"]
        self.assertEqual(len(writes), 1)
        self.assertEqual(
            {key: writes[0][key] for key in ("path", "bytes", "outcome")},
            {"path": "src/app.py", "bytes": 6, "outcome": "created"},
        )
        calls = [event for event in events if event["type"] == "tool.call"]
        self.assertTrue(all("x = 1" not in json.dumps(event) for event in calls))

    def test_with_the_switch_off_the_tool_is_not_offered_and_nothing_is_written(
        self,
    ) -> None:
        backend = ScriptedBackend([_write("src/app.py", "x = 1\n"), _say("done")])
        report = run_headless(self._spec(False), complete_turn=backend)
        self.assertFalse((self.workdir / "src" / "app.py").exists())
        self.assertGreaterEqual(report.invalid_tool_calls, 1)
        self.assertFalse(report.to_json()["run"]["write_tool"]["enabled"])

    def test_run_flag_is_read_and_checked_before_a_model_call(self) -> None:
        calls: list[object] = []
        env = mock.patch.dict(os.environ, {TOOL_ENV: "off"})
        with self.assertRaises(SystemExit) as bad, env, redirect_stdout(io.StringIO()):
            headless_main(
                ["--prompt", "x", "--model", "m", "--write-tool", "maybe"],
                complete_turn=lambda *a: calls.append(a),
            )
        self.assertEqual(bad.exception.code, 2)
        self.assertEqual(calls, [])


if __name__ == "__main__":
    unittest.main()
