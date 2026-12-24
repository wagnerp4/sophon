"""The advisor in the agent eval: opt-in per suite, its spend kept apart from the model's, and
recorded in the harness spec. The model and the advisor are both scripted; no network."""

from __future__ import annotations

import sys
import tempfile
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ChatCompletionResult
from cli.advisor import AdvisorConfig
from cli.advisor_call import suite_advisor
from eval.agent.attempt import AttemptSpec, run_attempt
from eval.agent.metrics import STOP_COMPLETED
from eval.agent.report import summarize
from eval.agent.runner import harness_spec
from eval.agent.slash import _split_advisor, run_agent_slash
from eval.agent.task import AgentTask, TaskBudget

LONG_INSTRUCTION = (
    "Change a.txt so it holds the word two, and keep every other file. " * 5
)
CHECKER = "import sys\nsys.exit(1)\n"
CONFIG = AdvisorConfig(provider="anthropic", model="claude-opus-5-6")


def _task() -> AgentTask:
    return AgentTask(
        id="write-two",
        kind="file-edit",
        description="write two",
        instruction=LONG_INSTRUCTION,
        smoke=True,
        budget=TaskBudget(max_rounds=4, timeout_s=120),
        fixture={"a.txt": "one\n"},
        checker=CHECKER,
        reference={"a.txt": "two\n"},
        path=Path("write-two.yaml"),
    )


def _say(text: str) -> ChatCompletionResult:
    return ChatCompletionResult(
        text=text, prompt_tokens=120, completion_tokens=5, finish_reason="stop"
    )


class _Model:
    """The model under test: one plain reply. Records every message list it was given."""

    def __init__(self) -> None:
        self.given: list[list[dict]] = []

    def __call__(
        self, _state: object, messages: list, _tools: object
    ) -> ChatCompletionResult:
        self.given.append([dict(m) for m in messages])
        return _say("done")


class _Advisor:
    """Stands in for the advisor's API call: reports fixed tokens, records each request."""

    def __init__(self) -> None:
        self.states: list[object] = []
        self.requests: list[str] = []

    def __call__(self, state, config, messages, on_usage=None) -> str:
        self.states.append(state)
        self.requests.append(str(messages[-1]["content"]))
        if on_usage is not None:
            on_usage(30, 7)
        return "check the fixture first"


def _spec(advisor: AdvisorConfig | None = None) -> AttemptSpec:
    return AttemptSpec(
        backend_id="lmstudio",
        model="fake-model",
        sandbox="full",
        advisor=advisor,
        completion_checks=0,
    )


class AgentEvalAdvisorTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.scratch = Path(self._tmp.name) / "scratch"
        self.scratch.mkdir()
        self.energy_root = Path(self._tmp.name) / "sophon"
        self.energy_root.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _attempt(self, spec: AttemptSpec, model: _Model, attempt: int = 1):
        return run_attempt(
            _task(),
            spec,
            attempt,
            scratch_root=self.scratch,
            complete_turn=model,
            energy_root=self.energy_root,
        )

    def test_no_advisor_by_default(self) -> None:
        model = _Model()
        with patch("eval.agent.attempt.advisor_complete", side_effect=AssertionError):
            result = self._attempt(_spec(), model)
        self.assertEqual(result.record.stop_reason, STOP_COMPLETED)
        self.assertEqual(result.record.advisor_calls, 0)
        self.assertEqual(result.record.advisor_input_tokens, 0)

    def test_advisor_advises_at_turn_start_and_its_spend_stays_out_of_the_model_totals(
        self,
    ) -> None:
        model = _Model()
        advisor = _Advisor()
        with patch("eval.agent.attempt.advisor_complete", side_effect=advisor):
            result = self._attempt(_spec(CONFIG), model)
        record = result.record
        self.assertEqual(record.advisor_calls, 1)
        self.assertEqual(record.advisor_input_tokens, 30)
        self.assertEqual(record.advisor_output_tokens, 7)
        # The model saw the advice before its first reply; the model's own totals are unchanged.
        self.assertTrue(
            any("Advisor note" in str(m.get("content")) for m in model.given[0])
        )
        self.assertEqual(record.input_tokens, 120)
        self.assertEqual(record.output_tokens, 5)
        # The advisor's spend goes to the sophon checkout's ledger, not the removed workdir.
        self.assertEqual(advisor.states[0].project_root, self.energy_root)
        self.assertIn("a.txt", advisor.requests[0])

    def test_each_attempt_gets_its_own_advisor_session_budget(self) -> None:
        capped = replace(CONFIG, max_session=1)
        advisor = _Advisor()
        with patch("eval.agent.attempt.advisor_complete", side_effect=advisor):
            first = self._attempt(_spec(capped), _Model(), attempt=1)
            second = self._attempt(_spec(capped), _Model(), attempt=2)
        self.assertEqual(first.record.advisor_calls, 1)
        self.assertEqual(second.record.advisor_calls, 1)
        self.assertEqual(len(advisor.requests), 2)

    def test_advisor_run_needs_the_energy_root(self) -> None:
        with self.assertRaises(ValueError):
            run_attempt(
                _task(),
                _spec(CONFIG),
                1,
                scratch_root=self.scratch,
                complete_turn=_Model(),
            )

    def test_harness_spec_records_the_advisor(self) -> None:
        tasks = [_task()]
        with tempfile.TemporaryDirectory() as root:
            with_advisor = harness_spec(
                _spec(CONFIG), tasks, Path(root), Path(root), attempts=1
            )
            without = harness_spec(_spec(), tasks, Path(root), Path(root), attempts=1)
        self.assertEqual(
            with_advisor["advisor"],
            {
                "provider": "anthropic",
                "model": "claude-opus-5-6",
                "max_session": CONFIG.max_session,
                "max_turn": CONFIG.max_turn,
                "failure_streak": CONFIG.failure_streak,
            },
        )
        self.assertIsNone(without["advisor"])
        self.assertEqual(with_advisor["hooks"], {"file_sha256": None, "hooks": []})

    def test_suite_totals_count_advisor_calls_apart_from_model_tokens(self) -> None:
        advisor = _Advisor()
        with patch("eval.agent.attempt.advisor_complete", side_effect=advisor):
            result = self._attempt(_spec(CONFIG), _Model())
        report = summarize(
            "smoke",
            "now",
            {"advisor": {"provider": "anthropic", "model": "m"}},
            [_task()],
            [result.record],
        )
        self.assertEqual(report.advisor_calls, 1)
        self.assertEqual(report.advisor_input_tokens, 30)
        self.assertEqual(report.input_tokens, 120)


class SuiteAdvisorTests(unittest.TestCase):
    def test_a_suite_names_a_hosted_advisor_with_a_key(self) -> None:
        with patch("cli.advisor_call.provider_api_key", return_value="key"):
            config, problem = suite_advisor("Anthropic:claude-opus-5-6")
        self.assertEqual(problem, "")
        self.assertEqual(
            config, AdvisorConfig(provider="anthropic", model="claude-opus-5-6")
        )

    def test_a_suite_refuses_a_malformed_or_unkeyed_advisor(self) -> None:
        config, problem = suite_advisor("claude-opus")
        self.assertIsNone(config)
        self.assertIn("provider:model", problem)
        with patch("cli.advisor_call.provider_api_key", return_value=None):
            config, problem = suite_advisor("anthropic:claude-opus-5-6")
        self.assertIsNone(config)
        self.assertIn("no API key", problem)

    def test_a_suite_refuses_a_local_advisor(self) -> None:
        config, problem = suite_advisor("lmstudio:qwen")
        self.assertIsNone(config)
        self.assertIn("not a hosted API", problem)

    def test_slash_takes_the_advisor_as_a_token(self) -> None:
        rest, advisor = _split_advisor(
            ["all", "2", "advisor=anthropic:claude-opus-5-6"]
        )
        self.assertEqual(rest, ["all", "2"])
        self.assertEqual(advisor, "anthropic:claude-opus-5-6")
        self.assertEqual(_split_advisor(["smoke"]), (["smoke"], None))

    def test_slash_reports_a_bad_advisor_without_running_the_suite(self) -> None:
        lines: list[str] = []
        state = SimpleNamespace(backend_id="lmstudio", server_model="qwen")
        run_agent_slash(state, ["smoke", "advisor=lmstudio:qwen"], lines.append)
        self.assertEqual(len(lines), 1)
        self.assertIn("advisor", lines[0])
        self.assertIn("not a hosted API", lines[0])


if __name__ == "__main__":
    unittest.main()
