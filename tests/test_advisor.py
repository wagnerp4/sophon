"""The advisor route: config from the environment, the per-session and per-turn budget, the trigger
points, the redacted brief, and what a consult returns. The advisor is a fake callable, no model."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.advisor import (
    BEFORE_DONE,
    FAILURES,
    LOOP_GUARD,
    NONTRIVIAL_TASK_CHARS,
    TURN_START,
    Advisor,
    AdvisorBudget,
    AdvisorConfig,
    AdvisorDeclined,
    advice_message,
    build_brief,
    parse_advisor_env,
    task_is_nontrivial,
)

LONG_TASK = "refactor the parser " * 20


class _FakeAdvisor:
    """Records each request and replies in order; an item that is an exception is raised."""

    def __init__(self, replies: list[object]) -> None:
        self.replies = list(replies)
        self.requests: list[list[dict[str, str]]] = []

    def __call__(self, messages: list[dict[str, str]]) -> str:
        self.requests.append(messages)
        reply = self.replies.pop(0) if self.replies else "stop: nothing to add"
        if isinstance(reply, BaseException):
            raise reply
        return str(reply)


def _advisor(
    replies: list[object], *, max_session: int = 8, max_turn: int = 2, streak: int = 3
):
    config = AdvisorConfig(
        provider="anthropic",
        model="claude-opus-5-6",
        max_session=max_session,
        max_turn=max_turn,
        failure_streak=streak,
    )
    fake = _FakeAdvisor(replies)
    budget = AdvisorBudget(max_session=max_session, max_turn=max_turn)
    return Advisor(config, budget, fake), fake


class ParseEnvTests(unittest.TestCase):
    def test_off_unless_switched_on(self) -> None:
        self.assertEqual(parse_advisor_env({}), (None, ""))
        self.assertEqual(
            parse_advisor_env(
                {"SOPHON_ADVISOR": "0", "SOPHON_ADVISOR_MODEL": "anthropic:x"}
            ),
            (None, ""),
        )

    def test_model_must_name_provider_and_model(self) -> None:
        config, problem = parse_advisor_env({"SOPHON_ADVISOR": "on"})
        self.assertIsNone(config)
        self.assertIn("provider:model", problem)
        config, problem = parse_advisor_env(
            {"SOPHON_ADVISOR": "on", "SOPHON_ADVISOR_MODEL": "anthropic:"}
        )
        self.assertIsNone(config)
        self.assertIn("SOPHON_ADVISOR_MODEL", problem)

    def test_reads_provider_model_and_budgets(self) -> None:
        config, problem = parse_advisor_env(
            {
                "SOPHON_ADVISOR": "on",
                "SOPHON_ADVISOR_MODEL": " Anthropic : claude-opus-5-6 ",
                "SOPHON_ADVISOR_MAX_SESSION": "4",
                "SOPHON_ADVISOR_MAX_TURN": "1",
                "SOPHON_ADVISOR_FAILURE_STREAK": "2",
            }
        )
        self.assertEqual(problem, "")
        assert config is not None
        self.assertEqual(
            (
                config.provider,
                config.model,
                config.max_session,
                config.max_turn,
                config.failure_streak,
            ),
            ("anthropic", "claude-opus-5-6", 4, 1, 2),
        )

    def test_bad_numbers_fall_back_to_defaults(self) -> None:
        config, _ = parse_advisor_env(
            {
                "SOPHON_ADVISOR": "on",
                "SOPHON_ADVISOR_MODEL": "openai:m",
                "SOPHON_ADVISOR_MAX_SESSION": "many",
                "SOPHON_ADVISOR_FAILURE_STREAK": "0",
            }
        )
        assert config is not None
        self.assertEqual(config.max_session, 8)
        self.assertEqual(config.failure_streak, 1)


class BudgetTests(unittest.TestCase):
    def test_turn_cap_resets_each_turn_but_session_cap_does_not(self) -> None:
        budget = AdvisorBudget(max_session=3, max_turn=1)
        budget.start_turn()
        self.assertIsNone(budget.refusal())
        budget.spend()
        self.assertIn("turn budget", budget.refusal() or "")
        budget.start_turn()
        self.assertIsNone(budget.refusal())
        budget.spend()
        budget.start_turn()
        budget.spend()
        self.assertIn("session budget", budget.refusal() or "")

    def test_zero_cap_allows_nothing(self) -> None:
        budget = AdvisorBudget(max_session=0, max_turn=2)
        self.assertIn("session budget", budget.refusal() or "")


class TriggerTests(unittest.TestCase):
    def test_turn_start_only_for_nontrivial_tasks(self) -> None:
        self.assertFalse(task_is_nontrivial("hi"))
        self.assertTrue(task_is_nontrivial("x" * NONTRIVIAL_TASK_CHARS))
        advisor, _ = _advisor([])
        advisor.begin_turn("what time is it")
        self.assertFalse(advisor.wants(TURN_START))
        advisor.begin_turn(LONG_TASK)
        self.assertTrue(advisor.wants(TURN_START))

    def test_failure_streak_counts_consecutive_failures_only(self) -> None:
        advisor, _ = _advisor([], streak=2)
        advisor.begin_turn(LONG_TASK)
        advisor.observe_call("run", "make test", False, "error: exit 1")
        self.assertFalse(advisor.wants(FAILURES))
        advisor.observe_call("read", "a.py", True, "ok")
        advisor.observe_call("run", "make test", False, "error: exit 1")
        self.assertFalse(advisor.wants(FAILURES))
        advisor.observe_call("run", "make test", False, "error: exit 2")
        self.assertTrue(advisor.wants(FAILURES))

    def test_loop_guard_is_due_once_the_guard_has_noted_it(self) -> None:
        advisor, _ = _advisor([])
        advisor.begin_turn(LONG_TASK)
        self.assertFalse(advisor.wants(LOOP_GUARD))
        advisor.note_loop_guard()
        self.assertTrue(advisor.wants(LOOP_GUARD))

    def test_each_checkpoint_asks_at_most_once_per_turn(self) -> None:
        advisor, fake = _advisor(["plan A", "plan B"])
        advisor.begin_turn(LONG_TASK)
        first = advisor.consult(FAILURES)
        second = advisor.consult(FAILURES)
        self.assertEqual(first.outcome, "advised")
        self.assertEqual(
            (second.outcome, second.reason), ("skipped", "already asked this turn")
        )
        self.assertFalse(advisor.wants(FAILURES))
        self.assertEqual(len(fake.requests), 1)
        advisor.begin_turn(LONG_TASK)
        self.assertTrue(advisor.consult(FAILURES).outcome == "advised")


class ConsultTests(unittest.TestCase):
    def test_advice_text_is_returned_and_brief_is_sent_with_no_tools(self) -> None:
        advisor, fake = _advisor(["  Check the lock file first.  "])
        advisor.begin_turn(LONG_TASK)
        advisor.observe_call("read_file", "pyproject.toml", True, "ok")
        result = advisor.consult(BEFORE_DONE)
        self.assertEqual(result.outcome, "advised")
        self.assertEqual(result.text, "Check the lock file first.")
        system, user = fake.requests[0]
        self.assertEqual(system["role"], "system")
        self.assertIn("no tools", system["content"])
        self.assertIn("Checkpoint: before-done", user["content"])
        self.assertIn("- read_file pyproject.toml -> ok", user["content"])

    def test_budget_refusal_skips_without_calling(self) -> None:
        advisor, fake = _advisor(["unused"], max_turn=0)
        advisor.begin_turn(LONG_TASK)
        result = advisor.consult(TURN_START)
        self.assertEqual(result.outcome, "skipped")
        self.assertIn("turn budget", result.reason)
        self.assertEqual(fake.requests, [])

    def test_declined_call_is_a_skip_and_still_uses_budget(self) -> None:
        advisor, _ = _advisor([AdvisorDeclined("energy: daily cap")], max_turn=2)
        advisor.begin_turn(LONG_TASK)
        result = advisor.consult(FAILURES)
        self.assertEqual(
            (result.outcome, result.reason), ("skipped", "energy: daily cap")
        )
        self.assertEqual(advisor.budget.turn_used, 1)

    def test_other_errors_are_reported_not_raised_and_redacted(self) -> None:
        secret = "sk-ant-api03-" + "A" * 30
        advisor, _ = _advisor([RuntimeError(f"HTTP 500 for key {secret}")])
        advisor.begin_turn(LONG_TASK)
        result = advisor.consult(FAILURES)
        self.assertEqual(result.outcome, "error")
        self.assertIn("RuntimeError", result.reason)
        self.assertNotIn(secret, result.reason)

    def test_empty_reply_is_a_skip(self) -> None:
        advisor, _ = _advisor(["   "])
        advisor.begin_turn(LONG_TASK)
        self.assertEqual(advisor.consult(BEFORE_DONE).reason, "empty reply")


class BriefTests(unittest.TestCase):
    def test_brief_redacts_secrets_in_the_task_and_failing_output(self) -> None:
        secret = "sk-ant-api03-" + "B" * 30
        advisor, fake = _advisor(["ok"])
        advisor.begin_turn(f"use key {secret} to deploy " + "x" * 200)
        advisor.observe_call("run", "deploy", False, f"auth failed for {secret}")
        advisor.consult(FAILURES)
        sent = fake.requests[0][1]["content"]
        self.assertNotIn(secret, sent)
        self.assertIn("auth failed", sent)

    def test_brief_keeps_only_recent_actions_and_caps_output(self) -> None:
        turn = _advisor([])[0]
        turn.begin_turn(LONG_TASK)
        for index in range(10):
            turn.observe_call("tool", f"arg{index}", True, "ok")
        turn.observe_call("tool", "last", False, "y" * 5000)
        brief = build_brief(LONG_TASK, FAILURES, "3 in a row", turn.turn)
        self.assertNotIn("arg0 ", brief)
        self.assertIn("- tool last -> failed", brief)
        self.assertIn("[truncated", brief)

    def test_advice_message_is_labelled_as_advice_not_a_tool_result(self) -> None:
        note = advice_message("Read the config before retrying.", LOOP_GUARD)
        self.assertIn("advice and not a tool result", note)
        self.assertIn("Read the config before retrying.", note)


if __name__ == "__main__":
    unittest.main()
