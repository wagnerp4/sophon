"""The in-turn context check in task mode: an over-full turn trims older tool results, or stops
with status overflow. A scripted model, no model server, no network."""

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
from cli.headless_run import RunSpec, run_headless
from cli.turn_budget import ELIDED_MARK, TurnBudget
from cli.turn_compact import task_turn_budget
from eval.agent.metrics import STOP_OVERFLOW, loop_stop_reason


def _shell(command: str) -> ChatCompletionResult:
    call = ToolCall(id=command[:8], name="shell_exec", arguments={"command": command})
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
    """Returns the scripted completions in order and keeps what each call was sent."""

    def __init__(self, steps: list[ChatCompletionResult]) -> None:
        self._steps = list(steps)
        self.calls = 0
        self.sent: list[list[dict]] = []

    def __call__(
        self, state: object, messages: list, tools: list | None
    ) -> ChatCompletionResult:
        self.calls += 1
        self.sent.append([dict(m) for m in messages])
        return self._steps.pop(0) if self._steps else _say("done")


class TaskTurnBudgetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-budget-test-"))
        self.workdir = self.tmp / "project"
        self.workdir.mkdir()
        env = mock.patch.dict(os.environ, {"SOPHON_EVENT_LOG": "0"})
        env.start()
        self.addCleanup(env.stop)
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _spec(self, context_length: int) -> RunSpec:
        return RunSpec(
            prompt="list the numbers",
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
            completion_checks=0,
            context_length=context_length,
        )

    def test_older_tool_result_is_trimmed_when_the_turn_is_over_full(self) -> None:
        # Two results that together overflow the window, so the older one is cut: together they do not fit
        # the 1326 input tokens left in a 1582-token window, and the older one is cut once the newer one
        # is in, so the third request fits. 1582 is 1500 plus the 82 estimated tokens of the task write tip.
        backend = ScriptedBackend(
            [_shell("seq 1 350"), _shell("seq 1 350"), _say("done")]
        )
        report = run_headless(self._spec(context_length=1582), complete_turn=backend)
        self.assertEqual(report.status, "completed")
        self.assertEqual(report.tool_calls, 2)
        # The third request still fits: the older tool result was cut, not sent whole.
        last_request = backend.sent[2]
        self.assertTrue(
            any(ELIDED_MARK in str(m.get("content", "")) for m in last_request),
            "the older tool result should carry the elision marker",
        )

    def test_turn_that_cannot_fit_stops_before_the_model_is_called(self) -> None:
        backend = ScriptedBackend([_say("never reached")])
        # 256 tokens of reply reserve leaves no room for the prompt in a 260-token window.
        report = run_headless(self._spec(context_length=260), complete_turn=backend)
        self.assertEqual(report.status, "overflow")
        self.assertEqual(report.exit_code, 1)
        self.assertEqual(backend.calls, 0)

    def test_overflow_is_a_stop_not_a_completed_run(self) -> None:
        self.assertEqual(loop_stop_reason("overflow", 1, 10), STOP_OVERFLOW)

    def test_task_budget_has_no_summarizer(self) -> None:
        state = type(
            "State", (), {"params": type("P", (), {"max_new_tokens": 256})()}
        )()
        budget = task_turn_budget(state, context_length=32768)
        self.assertIsInstance(budget, TurnBudget)
        self.assertIsNone(budget.summarize)
        self.assertEqual(budget.limit, 32768 - 256)


if __name__ == "__main__":
    unittest.main()
