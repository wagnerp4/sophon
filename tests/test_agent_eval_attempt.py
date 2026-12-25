from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ChatCompletionResult, ToolCall
from cli.agent_runtime import TRUNCATION_CONTINUES
from eval.agent.attempt import AttemptResult, AttemptSpec, run_attempt
from eval.agent.metrics import (
    STOP_COMPLETED,
    STOP_ERROR,
    STOP_MAX_ROUNDS,
    STOP_TIMEOUT,
    STOP_TRUNCATED,
)
from eval.agent.task import AgentTask, TaskBudget

_FIX_CHECKER = (
    "import sys\n"
    "from pathlib import Path\n"
    "ok = Path('a.txt').read_text(encoding='utf-8') == 'two\\n'\n"
    "sys.exit(0 if ok else 1)\n"
)


def _task(budget: TaskBudget | None = None, checker: str = _FIX_CHECKER) -> AgentTask:
    return AgentTask(
        id="write-two",
        kind="file-edit",
        description="write two",
        instruction="Change a.txt so it holds the word two.",
        smoke=True,
        budget=budget or TaskBudget(max_rounds=4, timeout_s=120),
        fixture={"a.txt": "one\n"},
        checker=checker,
        reference={"a.txt": "two\n"},
        path=Path("write-two.yaml"),
    )


def _spec(sandbox: str = "full") -> AttemptSpec:
    return AttemptSpec(
        backend_id="lmstudio", model="fake-model", sandbox=sandbox, completion_checks=0
    )


def _shell(command: str, *, prompt: int = 100, out: int = 10) -> ChatCompletionResult:
    call = ToolCall(id="c1", name="shell_exec", arguments={"command": command})
    return ChatCompletionResult(
        text="",
        tool_calls=[call],
        prompt_tokens=prompt,
        completion_tokens=out,
        finish_reason="tool_calls",
    )


def _say(text: str, *, prompt: int = 120, out: int = 5) -> ChatCompletionResult:
    return ChatCompletionResult(
        text=text, prompt_tokens=prompt, completion_tokens=out, finish_reason="stop"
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
    def __init__(self, step: float) -> None:
        self._now = 0.0
        self._step = step

    def __call__(self) -> float:
        self._now += self._step
        return self._now


class AttemptTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.scratch = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(
        self,
        task: AgentTask,
        steps: list[object],
        *,
        spec: AttemptSpec | None = None,
        keep_workdir: bool = False,
    ) -> tuple[AttemptResult, ScriptedBackend]:
        backend = ScriptedBackend(steps)
        result = run_attempt(
            task,
            spec or _spec(),
            1,
            scratch_root=self.scratch,
            complete_turn=backend,
            keep_workdir=keep_workdir,
        )
        return result, backend

    def test_passing_attempt_counts_rounds_calls_and_tokens(self) -> None:
        steps = [_shell("echo two > a.txt"), _say("done")]
        result, backend = self._run(_task(), steps)
        record = result.record
        self.assertTrue(record.passed)
        self.assertEqual(record.stop_reason, STOP_COMPLETED)
        self.assertFalse(record.infra_error)
        self.assertEqual(record.rounds, 1)
        self.assertEqual(record.tool_calls, 1)
        self.assertEqual(record.invalid_tool_calls, 0)
        self.assertEqual(record.model_calls, 2)
        self.assertEqual(record.input_tokens, 220)
        self.assertEqual(record.output_tokens, 15)
        self.assertFalse(record.tokens_estimated)
        self.assertEqual(record.check_exit, 0)
        self.assertEqual(backend.calls, 2)

    def test_a_reply_cut_off_after_the_continuations_ends_truncated(self) -> None:
        cut = ChatCompletionResult(
            text="We need to",
            prompt_tokens=100,
            completion_tokens=5,
            finish_reason="length",
        )
        steps = [cut] * (TRUNCATION_CONTINUES + 1)
        result, backend = self._run(_task(), steps)
        record = result.record
        self.assertEqual(record.stop_reason, STOP_TRUNCATED)
        self.assertFalse(record.infra_error)
        self.assertEqual(record.rounds, 0)
        self.assertEqual(backend.calls, TRUNCATION_CONTINUES + 1)
        self.assertEqual(record.check_exit, 1)  # still graded: a.txt was never changed

    def test_a_cut_off_reply_the_model_recovers_from_completes(self) -> None:
        cut = ChatCompletionResult(
            text="We need to",
            prompt_tokens=100,
            completion_tokens=5,
            finish_reason="length",
        )
        steps = [cut, _shell("echo two > a.txt"), _say("done")]
        result, _backend = self._run(_task(), steps)
        self.assertEqual(result.record.stop_reason, STOP_COMPLETED)
        self.assertTrue(result.record.passed)

    def test_transcript_holds_the_tool_result(self) -> None:
        result, _ = self._run(_task(), [_shell("echo two > a.txt"), _say("done")])
        tool_rows = [m for m in result.transcript if m.get("role") == "tool"]
        self.assertEqual(len(tool_rows), 1)
        self.assertEqual(tool_rows[0].get("name"), "shell_exec")

    def test_unknown_tool_and_bad_arguments_are_invalid_calls(self) -> None:
        bad_name = ChatCompletionResult(
            text="",
            tool_calls=[ToolCall(id="x", name="delete_everything", arguments={})],
            prompt_tokens=10,
            completion_tokens=1,
        )
        missing = ChatCompletionResult(
            text="",
            tool_calls=[ToolCall(id="y", name="shell_exec", arguments={})],
            prompt_tokens=10,
            completion_tokens=1,
        )
        wrong_type = ChatCompletionResult(
            text="",
            tool_calls=[ToolCall(id="z", name="shell_exec", arguments={"command": 7})],
            prompt_tokens=10,
            completion_tokens=1,
        )
        result, _ = self._run(_task(), [bad_name, missing, wrong_type, _say("gave up")])
        self.assertEqual(result.record.invalid_tool_calls, 3)
        self.assertEqual(result.record.tool_calls, 3)
        self.assertFalse(result.record.passed)
        self.assertFalse(result.record.infra_error)

    def test_call_the_harness_would_prompt_for_is_denied_not_run(self) -> None:
        # The circuit breaker asks for rm -rf /, and with no one to ask the call is refused.
        result, _ = self._run(_task(), [_shell("rm -rf /"), _say("ok")])
        self.assertEqual(result.record.permission_denials, 1)
        self.assertEqual(result.record.invalid_tool_calls, 0)
        tool_rows = [m for m in result.transcript if m.get("role") == "tool"]
        self.assertIn("permission denied", str(tool_rows[0].get("content")))

    def test_max_rounds_ends_the_loop_and_still_grades_the_state(self) -> None:
        steps = [_shell("true"), _shell("true"), _say("final")]
        result, backend = self._run(
            _task(TaskBudget(max_rounds=2, timeout_s=120)), steps
        )
        record = result.record
        self.assertEqual(record.stop_reason, STOP_MAX_ROUNDS)
        self.assertEqual(record.rounds, 2)
        self.assertEqual(record.model_calls, 3)
        self.assertEqual(backend.calls, 3)
        self.assertFalse(
            record.passed
        )  # a.txt was never changed, so the checker fails it

    def test_time_budget_stops_before_the_next_model_call(self) -> None:
        backend = ScriptedBackend([_say("never reached")])
        result = run_attempt(
            _task(TaskBudget(max_rounds=4, timeout_s=1)),
            _spec(),
            1,
            scratch_root=self.scratch,
            complete_turn=backend,
            clock=FakeClock(step=5.0),
        )
        record = result.record
        self.assertEqual(record.stop_reason, STOP_TIMEOUT)
        self.assertEqual(backend.calls, 0)
        self.assertFalse(record.passed)
        self.assertIsNone(record.check_exit)  # a timed-out attempt is not graded
        self.assertFalse(record.infra_error)

    def test_backend_failure_is_an_infrastructure_error(self) -> None:
        result, _ = self._run(_task(), [ConnectionError("server down")])
        record = result.record
        self.assertTrue(record.infra_error)
        self.assertEqual(record.stop_reason, STOP_ERROR)
        self.assertIn("server down", record.error or "")
        self.assertFalse(record.passed)

    def test_calls_that_ran_are_counted_when_a_later_model_call_times_out(self) -> None:
        # A tool round ran, then the next model call timed out: the record keeps the round and call.
        result, _ = self._run(
            _task(), [_shell("echo hi > out.txt"), TimeoutError("timed out")]
        )
        record = result.record
        self.assertEqual(record.stop_reason, STOP_ERROR)
        self.assertEqual(record.tool_calls, 1)
        self.assertEqual(record.rounds, 1)

    def test_unknown_sandbox_profile_is_an_infrastructure_error(self) -> None:
        result, backend = self._run(
            _task(), [_say("unused")], spec=_spec(sandbox="no-such-profile")
        )
        self.assertTrue(result.record.infra_error)
        self.assertIn("sandbox", result.record.error or "")
        self.assertEqual(backend.calls, 0)

    def test_missing_token_counts_are_estimated_and_flagged(self) -> None:
        bare = ChatCompletionResult(
            text="", tool_calls=[], prompt_tokens=None, completion_tokens=None
        )
        result, _ = self._run(_task(), [bare])
        self.assertTrue(result.record.tokens_estimated)
        self.assertGreater(result.record.input_tokens, 0)

    def test_workdir_is_removed_unless_kept(self) -> None:
        result, _ = self._run(_task(), [_say("nothing")])
        self.assertIsNone(result.record.workdir)
        kept, _ = self._run(_task(), [_say("nothing")], keep_workdir=True)
        self.assertIsNotNone(kept.record.workdir)
        self.assertTrue(Path(kept.record.workdir or "").is_dir())
        shutil.rmtree(kept.record.workdir)

    def test_default_sandbox_confines_a_real_shell_command(self) -> None:
        if shutil.which("bwrap") is None:
            self.skipTest("bubblewrap is not installed")
        result, _ = self._run(
            _task(),
            [_shell("echo two > a.txt"), _say("done")],
            spec=_spec("workspace-write"),
        )
        self.assertTrue(result.record.passed, result.record.check_output)


if __name__ == "__main__":
    unittest.main()
