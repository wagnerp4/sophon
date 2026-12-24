"""Task mode's completion checks: the zero-action nudge, the checklist turn and its cap, with a
scripted model. No model, no network: each test drives run_headless with fake completions."""

from __future__ import annotations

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
from cli.completion_check import (
    CHECKLIST,
    OUTCOME_ASKED,
    OUTCOME_UNVERIFIED,
    OUTCOME_VERIFIED,
    OUTCOME_ZERO_ACTION,
    STATUS_UNVERIFIED,
    CompletionCheck,
    completion_gate,
)
from cli.headless_run import EXIT_BUDGET, EXIT_COMPLETED, RunSpec, run_headless
from cli.host.event_log import read_events
from eval.agent.metrics import STOP_COMPLETED, STOP_UNVERIFIED, loop_stop_reason


def _shell(command: str) -> ChatCompletionResult:
    call = ToolCall(id="c1", name="shell_exec", arguments={"command": command})
    return ChatCompletionResult(
        text="",
        tool_calls=[call],
        prompt_tokens=100,
        completion_tokens=10,
        finish_reason="tool_calls",
    )


def _say(text: str = "done") -> ChatCompletionResult:
    return ChatCompletionResult(
        text=text, prompt_tokens=120, completion_tokens=5, finish_reason="stop"
    )


class ScriptedBackend:
    """Returns the scripted completions in order; once they run out, it answers with no tool call."""

    def __init__(self, steps: list[ChatCompletionResult]) -> None:
        self._steps = list(steps)
        self.calls = 0
        self.messages: list[list[dict]] = []

    def __call__(
        self, state: object, messages: list, tools: list | None
    ) -> ChatCompletionResult:
        self.calls += 1
        self.messages.append([dict(m) for m in messages])
        if not self._steps:
            return _say("done")
        return self._steps.pop(0)


class CompletionCheckUnitTests(unittest.TestCase):
    def test_zero_action_answer_is_nudged_once_then_unverified(self) -> None:
        gate = CompletionCheck(2)
        first = gate.on_final_answer()
        self.assertEqual(first.outcome, OUTCOME_ZERO_ACTION)
        self.assertTrue(first.continues)
        second = gate.on_final_answer()
        self.assertEqual(second.outcome, OUTCOME_UNVERIFIED)
        self.assertFalse(second.continues)
        self.assertEqual(gate.status, STATUS_UNVERIFIED)

    def test_checklist_is_asked_before_the_first_accepted_done(self) -> None:
        gate = CompletionCheck(2)
        gate.count_actions(1)
        decision = gate.on_final_answer()
        self.assertEqual(decision.outcome, OUTCOME_ASKED)
        self.assertEqual(decision.message, CHECKLIST)
        self.assertEqual(gate.checks_sent, 1)

    def test_tool_calls_after_a_check_make_the_next_done_verified(self) -> None:
        gate = CompletionCheck(2)
        gate.count_actions(1)
        gate.on_final_answer()
        gate.count_actions(1)
        self.assertEqual(gate.on_final_answer().outcome, OUTCOME_VERIFIED)
        self.assertEqual(gate.status, "verified")

    def test_no_gate_when_checks_are_off(self) -> None:
        self.assertIsNone(completion_gate(0))
        with self.assertRaises(ValueError):
            completion_gate(-1)
        with self.assertRaises(ValueError):
            CompletionCheck(0)

    def test_unverified_stop_reason_only_when_the_run_was_not_cut_short(self) -> None:
        self.assertEqual(loop_stop_reason("stop", 2, 10, "unverified"), STOP_UNVERIFIED)
        self.assertEqual(loop_stop_reason("stop", 2, 10, "verified"), STOP_COMPLETED)
        self.assertEqual(loop_stop_reason("stop", 2, 10, ""), STOP_COMPLETED)


class HeadlessCompletionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-completion-test-"))
        self.workdir = self.tmp / "project"
        self.workdir.mkdir()
        env = mock.patch.dict(os.environ, {"SOPHON_EVENT_LOG": "0"})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _spec(self, checks: int = 2) -> RunSpec:
        return RunSpec(
            prompt="write the file a.txt",
            backend_id="lmstudio",
            model="fake-model",
            workdir=self.workdir,
            max_rounds=6,
            max_new_tokens=256,
            temperature=0.0,
            top_p=1.0,
            sandbox="full",
            allow=("shell_exec",),
            timeout_s=120.0,
            command_timeout_s=30.0,
            completion_checks=checks,
        )

    def test_zero_call_final_answer_is_not_accepted(self) -> None:
        backend = ScriptedBackend(
            [
                _say("all done"),  # no tool call yet: nudged
                _shell("echo x > a.txt"),
                _say("done"),  # asked to check
                _shell("cat a.txt"),
                _say("done"),  # checked with tools: verified
            ]
        )
        report = run_headless(self._spec(), complete_turn=backend)
        self.assertEqual(report.status, STOP_COMPLETED)
        self.assertEqual(report.exit_code, EXIT_COMPLETED)
        self.assertEqual(report.tool_calls, 2)
        self.assertEqual(report.completion_checks, 1)
        self.assertEqual(backend.calls, 5)
        self.assertIn("Start now", str(backend.messages[1][-1]["content"]))
        self.assertTrue((self.workdir / "a.txt").exists())

    def test_done_then_fixed_is_accepted_after_the_check(self) -> None:
        backend = ScriptedBackend(
            [
                _shell("echo wrong > a.txt"),
                _say("done"),  # asked to check
                _shell("echo fixed > a.txt"),
                _say("done"),  # fixed with tools after the check: accepted
            ]
        )
        report = run_headless(self._spec(), complete_turn=backend)
        self.assertEqual(report.status, STOP_COMPLETED)
        self.assertEqual(report.completion_checks, 1)
        self.assertEqual(backend.messages[2][-1]["content"], CHECKLIST)
        self.assertEqual(
            (self.workdir / "a.txt").read_text(encoding="utf-8").strip(), "fixed"
        )

    def test_cap_reached_without_evidence_ends_unverified(self) -> None:
        backend = ScriptedBackend(
            [_shell("echo x > a.txt"), _say("done"), _say("done"), _say("done")]
        )
        report = run_headless(self._spec(checks=2), complete_turn=backend)
        self.assertEqual(report.status, STOP_UNVERIFIED)
        self.assertEqual(report.exit_code, EXIT_BUDGET)
        self.assertEqual(report.completion_checks, 2)
        self.assertEqual(backend.calls, 4)
        self.assertEqual(report.to_json()["status"], "unverified")

    def test_checks_off_accepts_the_first_final_answer(self) -> None:
        backend = ScriptedBackend([_say("done")])
        report = run_headless(self._spec(checks=0), complete_turn=backend)
        self.assertEqual(report.status, STOP_COMPLETED)
        self.assertEqual(report.completion_checks, 0)
        self.assertEqual(backend.calls, 1)

    def test_each_decision_is_written_to_the_event_log(self) -> None:
        log_path = self.tmp / "events.jsonl"
        backend = ScriptedBackend(
            [
                _say("done"),
                _shell("echo x > a.txt"),
                _say("done"),
                _shell("ls"),
                _say("done"),
            ]
        )
        with mock.patch.dict(os.environ, {"SOPHON_EVENT_LOG": str(log_path)}):
            run_headless(self._spec(), complete_turn=backend)
        outcomes = [
            event["data"]["outcome"]
            for event in read_events(log_path)
            if event["type"] == "completion.check"
        ]
        self.assertEqual(
            outcomes, [OUTCOME_ZERO_ACTION, OUTCOME_ASKED, OUTCOME_VERIFIED]
        )


if __name__ == "__main__":
    unittest.main()
