"""A subagent run gets the parent's advisor route and spends the parent's budget. No model: the
advisor's API call and the child's completion are scripted."""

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

from cli.advisor import AdvisorBudget, AdvisorConfig
from harness.subagent.driver import run_in_process
from harness.subagent.types import SubagentStartRequest

LONG_PROMPT = "trace why the scheduler drops the last job of each batch " * 6
CONFIG = AdvisorConfig(
    provider="anthropic", model="claude-opus-5-6", max_session=8, max_turn=2
)


class _Completion(SimpleNamespace):
    pass


def _completion(text: str) -> _Completion:
    return _Completion(
        text=text,
        tool_calls=[],
        finish_reason="stop",
        prompt_tokens=None,
        completion_tokens=None,
        reasoning=None,
    )


def _parent(budget: AdvisorBudget | None = None) -> SimpleNamespace:
    state = SimpleNamespace(
        backend_id="lmstudio",
        server_model="local-model",
        messages=[],
        delegation_depth=0,
        quiet=False,
        tool_max_rounds=None,
        harness=None,
        project_root=Path(tempfile.mkdtemp()),
        last_permission="",
        _advisor_switch="on",
    )
    if budget is not None:
        state._advisor_budget = budget
    return state


class _ScriptedAdvisor:
    """Stands in for the advisor model. Records each request it was asked."""

    def __init__(self) -> None:
        self.requests: list[str] = []

    def __call__(self, _state: object, _config: object, messages: list[dict]) -> str:
        self.requests.append(str(messages[-1]["content"]))
        return "check the batch boundary first"


class _Child:
    """Stands in for the child model: one answer per run, recording the messages it was given."""

    def __init__(self) -> None:
        self.seen: list[list[dict]] = []

    def __call__(self, _state: object, messages: list, _tools: object) -> _Completion:
        self.seen.append([dict(m) for m in messages])
        return _completion("child done")


def _run(parent: SimpleNamespace, child: _Child, prompt: str = LONG_PROMPT) -> object:
    return run_in_process(
        parent,
        SubagentStartRequest(prompt=prompt, description="job"),
        "spawn",
        1,
        complete_turn=child,
        session_tools=lambda _state: ([], None),
        execute_tool=lambda *_a, **_k: "unused",
    )


def _advised(child: _Child) -> bool:
    return any("Advisor note" in str(m.get("content")) for m in child.seen[0])


class SubagentAdvisorTests(unittest.TestCase):
    def test_child_is_advised_and_spends_the_parent_budget(self) -> None:
        parent = _parent()
        advisor = _ScriptedAdvisor()
        child = _Child()
        with (
            patch("cli.advisor_call.advisor_config_for", return_value=(CONFIG, "")),
            patch("cli.advisor_call.advisor_complete", side_effect=advisor),
        ):
            run = _run(parent, child)
        self.assertEqual(run.result.output, "child done")
        self.assertTrue(_advised(child))
        self.assertEqual(len(advisor.requests), 1)
        self.assertIn("scheduler drops", advisor.requests[0])
        budget = parent._advisor_budget
        self.assertEqual(budget.session_used, 1)
        self.assertEqual(budget.turn_used, 1)

    def test_session_cap_is_shared_across_subagent_runs(self) -> None:
        parent = _parent(AdvisorBudget(max_session=1, max_turn=2))
        advisor = _ScriptedAdvisor()
        first, second = _Child(), _Child()
        capped = replace(CONFIG, max_session=1)
        with (
            patch("cli.advisor_call.advisor_config_for", return_value=(capped, "")),
            patch("cli.advisor_call.advisor_complete", side_effect=advisor),
        ):
            _run(parent, first)
            _run(parent, second)
        self.assertTrue(_advised(first))
        self.assertFalse(_advised(second))
        self.assertEqual(len(advisor.requests), 1)
        self.assertEqual(parent._advisor_budget.session_used, 1)

    def test_child_does_not_reset_the_parent_turn_budget(self) -> None:
        # The parent has already spent its one turn call; a child starting now must not reset that.
        parent = _parent(AdvisorBudget(max_session=8, max_turn=1, turn_used=1))
        advisor = _ScriptedAdvisor()
        child = _Child()
        capped = replace(CONFIG, max_turn=1)
        with (
            patch("cli.advisor_call.advisor_config_for", return_value=(capped, "")),
            patch("cli.advisor_call.advisor_complete", side_effect=advisor),
        ):
            run = _run(parent, child)
        self.assertEqual(run.result.output, "child done")
        self.assertFalse(_advised(child))
        self.assertEqual(advisor.requests, [])
        self.assertEqual(parent._advisor_budget.turn_used, 1)

    def test_advisor_off_leaves_the_child_unadvised_and_creates_no_budget(self) -> None:
        parent = _parent()
        advisor = _ScriptedAdvisor()
        child = _Child()
        with (
            patch("cli.advisor_call.advisor_config_for", return_value=(None, "")),
            patch("cli.advisor_call.advisor_complete", side_effect=advisor),
        ):
            run = _run(parent, child)
        self.assertEqual(run.result.output, "child done")
        self.assertFalse(_advised(child))
        self.assertEqual(advisor.requests, [])
        self.assertFalse(hasattr(parent, "_advisor_budget"))


if __name__ == "__main__":
    unittest.main()
