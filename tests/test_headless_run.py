from __future__ import annotations

import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ChatCompletionResult, ToolCall
from cli.agent_runtime import TRUNCATION_CONTINUES
from cli.headless_run import (
    EXIT_BUDGET,
    EXIT_COMPLETED,
    EXIT_ERROR,
    RunReport,
    RunSpec,
    main,
    run_headless,
)
from cli.host.event_log import read_events
from cli.request_budget import current_request_timeout_s


def _shell(command: str) -> ChatCompletionResult:
    call = ToolCall(id="c1", name="shell_exec", arguments={"command": command})
    return ChatCompletionResult(
        text="",
        tool_calls=[call],
        prompt_tokens=100,
        completion_tokens=10,
        finish_reason="tool_calls",
    )


def _say(text: str) -> ChatCompletionResult:
    return ChatCompletionResult(
        text=text, prompt_tokens=120, completion_tokens=5, finish_reason="stop"
    )


class ScriptedBackend:
    """Returns the scripted completions in order. An exception in the script is raised."""

    def __init__(self, steps: list[object]) -> None:
        self._steps = list(steps)
        self.calls = 0

    def __call__(
        self, state: object, messages: list, tools: list | None
    ) -> ChatCompletionResult:
        self.calls += 1
        if not self._steps:
            return _say("nothing more to do")
        step = self._steps.pop(0)
        if isinstance(step, BaseException):
            raise step
        assert isinstance(step, ChatCompletionResult)
        return step


class FakeClock:
    """Advances by step on every read, so a budget can run out between two model calls."""

    def __init__(self, step: float) -> None:
        self._now = 0.0
        self._step = step

    def __call__(self) -> float:
        self._now += self._step
        return self._now


class HeadlessRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-run-test-"))
        self.workdir = self.tmp / "project"
        self.workdir.mkdir()
        # Keep the session log out of the real home folder; tests that want one set their own path.
        env = mock.patch.dict(os.environ, {"SOPHON_EVENT_LOG": "0"})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _spec(self, **overrides: object) -> RunSpec:
        base: dict[str, object] = {
            "prompt": "make it so",
            "backend_id": "lmstudio",
            "model": "fake-model",
            "workdir": self.workdir,
            "max_rounds": 4,
            "max_new_tokens": 256,
            "temperature": 0.0,
            "top_p": 1.0,
            "sandbox": "full",
            "allow": (),
            "timeout_s": 120.0,
            "command_timeout_s": 30.0,
            "completion_checks": 0,
        }
        base.update(overrides)
        return RunSpec(**base)  # type: ignore[arg-type]

    def test_completed_run_with_allowed_shell(self) -> None:
        backend = ScriptedBackend([_shell("echo hi > out.txt"), _say("wrote out.txt")])
        report = run_headless(self._spec(allow=("shell_exec",)), complete_turn=backend)
        self.assertEqual(report.status, "completed")
        self.assertEqual(report.exit_code, EXIT_COMPLETED)
        self.assertEqual(report.final_message, "wrote out.txt")
        self.assertEqual(report.tool_calls, 1)
        self.assertEqual(report.rounds, 1)
        self.assertEqual(report.permission_denials, 0)
        self.assertTrue((self.workdir / "out.txt").is_file())

    def test_shell_exec_without_allow_is_denied_not_prompted(self) -> None:
        backend = ScriptedBackend([_shell("echo hi > out.txt"), _say("gave up")])
        report = run_headless(self._spec(), complete_turn=backend)
        self.assertEqual(report.status, "completed")
        self.assertEqual(report.exit_code, EXIT_COMPLETED)
        self.assertEqual(report.permission_denials, 1)
        self.assertFalse((self.workdir / "out.txt").exists())

    def test_round_cap_stops_with_budget_exit_code(self) -> None:
        backend = ScriptedBackend([_shell("true"), _say("summary after the cap")])
        report = run_headless(
            self._spec(allow=("shell_exec",), max_rounds=1), complete_turn=backend
        )
        self.assertEqual(report.status, "max-rounds")
        self.assertEqual(report.exit_code, EXIT_BUDGET)
        self.assertEqual(report.final_message, "summary after the cap")

    def test_a_reply_cut_off_after_the_continuations_is_truncated_not_completed(
        self,
    ) -> None:
        cut = ChatCompletionResult(
            text="We need to",
            prompt_tokens=120,
            completion_tokens=1024,
            finish_reason="length",
        )
        backend = ScriptedBackend([cut] * (TRUNCATION_CONTINUES + 1))
        report = run_headless(self._spec(), complete_turn=backend)
        self.assertEqual(report.status, "truncated")
        self.assertEqual(report.exit_code, EXIT_BUDGET)
        self.assertEqual(report.final_message, "We need to")
        self.assertEqual(backend.calls, TRUNCATION_CONTINUES + 1)

    def test_a_cut_off_reply_the_model_recovers_from_completes(self) -> None:
        cut = ChatCompletionResult(
            text="We need to",
            prompt_tokens=120,
            completion_tokens=1024,
            finish_reason="length",
        )
        report = run_headless(
            self._spec(), complete_turn=ScriptedBackend([cut, _say("finished")])
        )
        self.assertEqual(report.status, "completed")
        self.assertEqual(report.exit_code, EXIT_COMPLETED)
        self.assertEqual(report.final_message, "finished")

    def test_time_budget_stops_with_budget_exit_code(self) -> None:
        backend = ScriptedBackend([_say("never reached")])
        report = run_headless(
            self._spec(timeout_s=1.0), complete_turn=backend, clock=FakeClock(step=2.0)
        )
        self.assertEqual(report.status, "timeout")
        self.assertEqual(report.exit_code, EXIT_BUDGET)
        self.assertEqual(backend.calls, 0)

    def test_budget_below_the_minimum_ends_as_timeout_before_any_call(self) -> None:
        backend = ScriptedBackend([_say("never reached")])
        # 80 s with 30 s kept back leaves 50 s usable, under the 60 s minimum.
        report = run_headless(self._spec(timeout_s=80.0), complete_turn=backend)
        self.assertEqual(report.status, "timeout")
        self.assertEqual(report.exit_code, EXIT_BUDGET)
        self.assertEqual(report.model_calls, 0)
        self.assertEqual(backend.calls, 0)
        self.assertIn("minimum", report.error or "")

    def test_minimum_and_margin_come_from_the_spec(self) -> None:
        backend = ScriptedBackend([_say("done")])
        report = run_headless(
            self._spec(timeout_s=80.0, min_request_s=40.0), complete_turn=backend
        )
        self.assertEqual(report.status, "completed")
        self.assertEqual(report.model_calls, 1)

    def test_call_cut_at_the_budget_keeps_the_counts_already_made(self) -> None:
        class ManualClock:
            def __init__(self) -> None:
                self.now = 0.0

            def __call__(self) -> float:
                return self.now

        class CutAtBudget:
            """The first reply calls a tool; the second request runs into the budget's limit."""

            def __init__(self, clock: ManualClock) -> None:
                self.clock = clock
                self.calls = 0

            def __call__(
                self, state: object, messages: list, tools: list | None
            ) -> object:
                self.calls += 1
                if self.calls == 1:
                    return _shell("echo hi > out.txt")
                self.clock.now = 270.0  # 300 s budget less the 30 s margin
                raise TimeoutError("timed out")

        clock = ManualClock()
        with mock.patch.dict(os.environ, {"SOPHON_LM_STUDIO_TIMEOUT_S": ""}):
            report = run_headless(
                self._spec(allow=("shell_exec",), timeout_s=300.0),
                complete_turn=CutAtBudget(clock),
                clock=clock,
            )
        self.assertEqual(report.status, "timeout")
        self.assertEqual(report.exit_code, EXIT_BUDGET)
        self.assertEqual(report.model_calls, 2)
        self.assertEqual(report.rounds, 1)
        self.assertEqual(report.tool_calls, 1)
        self.assertIn("cut at the run budget", report.error or "")
        self.assertTrue((self.workdir / "out.txt").is_file())

    def test_request_timeout_is_capped_by_the_budget_and_the_configured_cap(
        self,
    ) -> None:
        seen: list[float | None] = []

        def backend(state: object, messages: list, tools: list | None) -> object:
            seen.append(current_request_timeout_s())
            return _say("done")

        with mock.patch.dict(os.environ, {"SOPHON_LM_STUDIO_TIMEOUT_S": ""}):
            run_headless(
                self._spec(timeout_s=3600.0, request_timeout_s=40.0),
                complete_turn=backend,
                clock=FakeClock(step=0.0),
            )
        self.assertEqual(seen, [40.0])

    def test_budget_flags_are_validated(self) -> None:
        for extra in (
            ["--min-request-s", "0"],
            ["--budget-margin-s", "-1"],
            ["--request-timeout-s", "0"],
        ):
            with (
                self.subTest(flag=extra[0]),
                mock.patch("sys.stderr", new=io.StringIO()),
            ):
                with self.assertRaises(SystemExit) as raised:
                    main(
                        ["--prompt", "x", "--model", "m", *extra], stdout=io.StringIO()
                    )
                self.assertEqual(raised.exception.code, 2)

    def test_backend_failure_is_an_error_with_exit_code_3(self) -> None:
        backend = ScriptedBackend([RuntimeError("server down")])
        report = run_headless(self._spec(), complete_turn=backend)
        self.assertEqual(report.status, "error")
        self.assertEqual(report.exit_code, EXIT_ERROR)
        self.assertEqual(report.error, "RuntimeError: server down")

    def test_calls_that_ran_are_counted_when_a_later_model_call_times_out(self) -> None:
        # The Gemma trial: a tool round ran, then the next model call timed out. The loop never
        # returned, so the counts must come from what ran, not stay at 0.
        backend = ScriptedBackend(
            [_shell("echo hi > out.txt"), TimeoutError("timed out")]
        )
        report = run_headless(self._spec(allow=("shell_exec",)), complete_turn=backend)
        self.assertEqual(report.status, "error")
        self.assertEqual(report.exit_code, EXIT_ERROR)
        self.assertEqual(report.tool_calls, 1)
        self.assertEqual(report.rounds, 1)
        self.assertEqual(report.model_calls, 2)
        self.assertTrue((self.workdir / "out.txt").is_file())

    def test_a_shell_that_is_switched_off_is_an_error_before_any_model_call(self) -> None:
        for value, status in (("0", "error"), ("off", "error"), ("", "completed"), ("1", "completed")):
            backend = ScriptedBackend([_say("done")])
            with (
                self.subTest(value),
                mock.patch.dict(os.environ, {"SOPHON_SHELL_TOOLS": value}),
            ):
                report = run_headless(
                    self._spec(completion_checks=0), complete_turn=backend
                )
                self.assertEqual(report.status, status)
                self.assertEqual(report.model_calls, int(status == "completed"))
                if status == "error":
                    self.assertIn("SOPHON_SHELL_TOOLS", report.error or "")

    def test_unknown_sandbox_profile_is_an_error_before_any_model_call(self) -> None:
        backend = ScriptedBackend([_say("never reached")])
        report = run_headless(
            self._spec(sandbox="no-such-profile"), complete_turn=backend
        )
        self.assertEqual(report.status, "error")
        self.assertEqual(report.exit_code, EXIT_ERROR)
        self.assertIsNotNone(report.error)
        self.assertEqual(backend.calls, 0)

    def test_result_json_shape(self) -> None:
        backend = ScriptedBackend([_shell("echo hi"), _say("done")])
        report = run_headless(self._spec(allow=("shell_exec",)), complete_turn=backend)
        data = report.to_json()
        self.assertEqual(
            set(data),
            {
                "schema",
                "status",
                "exit_code",
                "final_message",
                "error",
                "rounds",
                "tool_calls",
                "invalid_tool_calls",
                "permission_denials",
                "model_calls",
                "tokens",
                "cost_usd",
                "completion_checks",
                "wall_s",
                "event_log",
                "run",
            },
        )
        self.assertEqual(data["schema"], 1)
        self.assertEqual(data["model_calls"], 2)
        self.assertEqual(data["tokens"]["input"], 220)
        self.assertEqual(data["tokens"]["output"], 15)
        self.assertFalse(data["tokens"]["estimated"])
        self.assertIsNone(data["cost_usd"])
        self.assertIsNone(data["event_log"])
        self.assertEqual(data["run"]["sandbox"], "full")
        self.assertEqual(data["run"]["allow"], ["shell_exec"])
        json.dumps(data)

    def test_final_message_secrets_are_redacted_in_json(self) -> None:
        secret = "sk-" + "a" * 32
        backend = ScriptedBackend([_say(f"the key is {secret}")])
        report = run_headless(self._spec(), complete_turn=backend)
        self.assertNotIn(secret, json.dumps(report.to_json()))

    def test_main_prints_one_json_object_and_returns_exit_code(self) -> None:
        out = io.StringIO()
        backend = ScriptedBackend([_say("all done")])
        code = main(
            [
                "--prompt",
                "task",
                "--model",
                "fake-model",
                "--workdir",
                str(self.workdir),
                "--sandbox-profile",
                "full",
                "--completion-checks",
                "0",
                "--output-format",
                "json",
            ],
            stdout=out,
            complete_turn=backend,
        )
        self.assertEqual(code, EXIT_COMPLETED)
        payload = json.loads(out.getvalue())
        self.assertEqual(payload["status"], "completed")
        self.assertEqual(payload["final_message"], "all done")

    def test_main_reads_prompt_from_stdin(self) -> None:
        out = io.StringIO()
        backend = ScriptedBackend([_say("read it")])
        with mock.patch.object(sys, "stdin", io.StringIO("do the thing\n")):
            code = main(
                [
                    "--prompt",
                    "-",
                    "--model",
                    "m",
                    "--workdir",
                    str(self.workdir),
                    "--sandbox-profile",
                    "full",
                    "--completion-checks",
                    "0",
                ],
                stdout=out,
                complete_turn=backend,
            )
        self.assertEqual(code, EXIT_COMPLETED)
        self.assertEqual(out.getvalue().strip(), "read it")

    def test_main_usage_errors_exit_2(self) -> None:
        base = ["--model", "m", "--workdir", str(self.workdir)]
        cases = [
            ["--prompt", "   ", *base],
            ["--prompt", "x", "--model", "m", "--workdir", str(self.tmp / "missing")],
            ["--prompt", "x", *base, "--max-rounds", "0"],
            ["--prompt", "x", "--workdir", str(self.workdir)],
            ["--prompt", "x", *base, "--backend", "openai"],
        ]
        for argv in cases:
            with self.subTest(argv=argv), mock.patch("sys.stderr", io.StringIO()):
                with self.assertRaises(SystemExit) as caught:
                    main(argv, stdout=io.StringIO())
                self.assertEqual(caught.exception.code, 2)

    def test_event_log_is_written_and_named_in_the_result(self) -> None:
        log_path = self.tmp / "events.jsonl"
        backend = ScriptedBackend([_shell("echo hi"), _say("done")])
        with mock.patch.dict(os.environ, {"SOPHON_EVENT_LOG": str(log_path)}):
            report = run_headless(
                self._spec(allow=("shell_exec",)), complete_turn=backend
            )
        self.assertIsInstance(report, RunReport)
        self.assertEqual(report.event_log, str(log_path.resolve()))
        types = [event["type"] for event in read_events(log_path)]
        self.assertEqual(types[0], "session.start")
        self.assertEqual(types[-1], "session.end")
        # model.request/response come from complete_chat_turn, which the scripted backend replaces.
        for expected in ("turn.start", "tool.call", "turn.end"):
            self.assertIn(expected, types)

    def _stream_argv(self) -> list[str]:
        return [
            "--prompt",
            "task",
            "--model",
            "fake-model",
            "--workdir",
            str(self.workdir),
            "--sandbox-profile",
            "full",
            "--completion-checks",
            "0",
            "--allow",
            "shell_exec",
            "--output-format",
            "stream-json",
        ]

    def test_stream_json_prints_events_in_order_then_the_result(self) -> None:
        out = io.StringIO()
        backend = ScriptedBackend([_shell("echo hi"), _say("done")])
        code = main(self._stream_argv(), stdout=out, complete_turn=backend)
        self.assertEqual(code, EXIT_COMPLETED)
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        result, events = lines[-1], lines[:-1]
        self.assertEqual(result["type"], "result")
        self.assertEqual(result["final_message"], "done")
        self.assertIsNone(result["event_log"])
        self.assertEqual(events[0]["type"], "session.start")
        self.assertEqual(events[-1]["type"], "session.end")
        self.assertEqual(
            [event["seq"] for event in events], list(range(1, len(events) + 1))
        )
        types = {event["type"] for event in events}
        self.assertTrue({"turn.start", "tool.call", "turn.end"} <= types)
        self.assertNotIn("result", types)

    def test_stream_json_still_streams_when_the_session_file_is_off(self) -> None:
        # SOPHON_EVENT_LOG=0 is set in setUp: the stream is the only sink.
        out = io.StringIO()
        main(
            self._stream_argv(), stdout=out, complete_turn=ScriptedBackend([_say("ok")])
        )
        first = json.loads(out.getvalue().splitlines()[0])
        self.assertEqual(first["type"], "session.start")

    def test_stream_and_file_carry_the_same_events(self) -> None:
        log_path = self.tmp / "events.jsonl"
        out = io.StringIO()
        backend = ScriptedBackend([_shell("echo hi"), _say("done")])
        with mock.patch.dict(os.environ, {"SOPHON_EVENT_LOG": str(log_path)}):
            main(self._stream_argv(), stdout=out, complete_turn=backend)
        lines = [json.loads(line) for line in out.getvalue().splitlines()]
        streamed = lines[:-1]
        self.assertEqual(streamed, read_events(log_path))
        self.assertEqual(lines[-1]["event_log"], str(log_path.resolve()))


if __name__ == "__main__":
    unittest.main()
