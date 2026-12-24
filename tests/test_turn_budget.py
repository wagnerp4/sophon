"""In-turn context check: trim older tool results, compact earlier turns, or stop the turn."""

from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ToolCall
from cli import agent_runtime
from cli.chat_events import ChatEvents
from cli.host.event_log import EventLog, read_events
from cli.turn_budget import (
    ELIDED_MARK,
    TRIM_LIMIT_CHARS,
    TurnBudget,
    elide_text,
    fit_request,
    latest_round_start,
    request_tokens,
)
from processing.text.context.compact import SUMMARY_MARK

# A 1,000-token window with a 100-token reply reserve leaves 900 tokens (3,600 characters).
WINDOW = 1000
RESERVE = 100


def _completion(text: str = "", calls: list | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        tool_calls=list(calls or []),
        finish_reason="stop",
        prompt_tokens=None,
        completion_tokens=None,
        reasoning=None,
    )


def _call(name: str, cid: str) -> ToolCall:
    return ToolCall(id=cid, name=name, arguments={}, parse_error="")


class _Backend:
    """Replies to successive model calls and keeps a copy of the messages each call received."""

    def __init__(self, replies: list[SimpleNamespace]) -> None:
        self.replies = list(replies)
        self.seen: list[list[dict]] = []

    def __call__(
        self, _state: object, messages: list, _tools: object
    ) -> SimpleNamespace:
        self.seen.append([dict(m) for m in messages])
        return self.replies.pop(0) if self.replies else _completion("done")


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.log_path = Path(self._tmp.name) / "events.jsonl"
        self.events = ChatEvents(EventLog(self.log_path, "sess"), Path(self._tmp.name))
        self.state = SimpleNamespace(
            quiet=True,
            tool_max_rounds=None,
            turn_cancel=threading.Event(),
            events=self.events,
        )
        self.summaries: list[list[dict]] = []

    def summarize(self, prefix: list[dict]) -> str | None:
        self.summaries.append(prefix)
        return "decisions: kept going"

    def budget(self, summarize: object = "default") -> TurnBudget:
        if summarize == "default":
            summarize = self.summarize
        return TurnBudget(context_length=WINDOW, reserve=RESERVE, summarize=summarize)

    def run_loop(
        self, messages: list[dict], backend: _Backend, results: dict[str, str], **kw
    ):
        def execute(_state: object, call: object) -> str:
            return results[str(getattr(call, "name", ""))]

        return agent_runtime.run_tool_loop(
            self.state,
            messages,
            tools=[{"type": "function"}],
            execute_tool=execute,
            complete_turn=backend,
            budget=kw.pop("budget", self.budget()),
            **kw,
        )

    def events_of(self, event_type: str) -> list[dict]:
        return [
            e["data"] for e in read_events(self.log_path) if e["type"] == event_type
        ]


class ElisionRuleTests(unittest.TestCase):
    def test_short_results_are_left_alone(self) -> None:
        self.assertIsNone(elide_text("x" * 100))

    def test_long_result_keeps_head_tail_and_a_marker(self) -> None:
        text = "H" * 500 + "M" * 4000 + "T" * 500
        short = elide_text(text)
        self.assertIsNotNone(short)
        assert short is not None
        self.assertTrue(short.startswith("H" * 100))
        self.assertTrue(short.endswith("T" * 100))
        self.assertIn(ELIDED_MARK, short)
        self.assertLessEqual(len(short), TRIM_LIMIT_CHARS)

    def test_elision_is_idempotent(self) -> None:
        once = elide_text("z" * 5000)
        assert once is not None
        self.assertIsNone(elide_text(once))

    def test_latest_round_is_the_last_assistant_with_tool_calls(self) -> None:
        messages = [
            {"role": "user", "content": "go"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "1"}]},
            {"role": "tool", "content": "a"},
            {"role": "assistant", "content": None, "tool_calls": [{"id": "2"}]},
            {"role": "tool", "content": "b"},
        ]
        self.assertEqual(latest_round_start(messages), 3)


class TrimStageTests(_Case):
    def test_older_tool_result_is_elided_and_the_latest_is_kept(self) -> None:
        backend = _Backend(
            [
                _completion(calls=[_call("read", "c1")]),
                _completion(calls=[_call("read", "c2")]),
                _completion("done"),
            ]
        )
        outcome = self.run_loop(
            [{"role": "user", "content": "go"}],
            backend,
            {"read": "x" * 2000},
        )
        self.assertEqual(outcome.stop_reason, "stop")
        self.assertEqual(outcome.text, "done")
        third_call = backend.seen[2]
        tool_results = [m["content"] for m in third_call if m.get("role") == "tool"]
        self.assertIn(ELIDED_MARK, tool_results[0])
        self.assertEqual(tool_results[1], "x" * 2000)
        trims = self.events_of("context.trim")
        self.assertEqual(len(trims), 1)
        self.assertEqual(trims[0]["elided_results"], 1)
        self.assertLessEqual(trims[0]["tokens_after"], WINDOW - RESERVE)
        self.assertGreater(trims[0]["tokens_before"], trims[0]["tokens_after"])
        self.assertEqual(self.summaries, [])
        self.assertEqual(self.events_of("compaction"), [])


class CompactStageTests(_Case):
    def test_earlier_turns_are_summarized_when_trimming_is_not_enough(self) -> None:
        big_answer = "old " * 1000  # about 1,000 tokens on its own
        messages = [
            {"role": "user", "content": "old question"},
            {"role": "assistant", "content": big_answer},
            {"role": "user", "content": "go"},
        ]
        backend = _Backend([_completion("done")])
        outcome = self.run_loop(messages, backend, {})
        self.assertEqual(outcome.stop_reason, "stop")
        self.assertEqual(len(self.summaries), 1)
        self.assertEqual(
            [m["content"] for m in self.summaries[0]], ["old question", big_answer]
        )
        sent = backend.seen[0]
        self.assertTrue(str(sent[0]["content"]).startswith(SUMMARY_MARK))
        self.assertEqual(sent[-1]["content"], "go")
        compactions = self.events_of("compaction")
        self.assertEqual(len(compactions), 1)
        self.assertGreater(
            compactions[0]["tokens_before"], compactions[0]["tokens_after"]
        )
        self.assertEqual(compactions[0]["dropped_messages"], 2)
        self.assertEqual(compactions[0]["kept_messages"], 1)
        self.assertEqual(self.events_of("context.trim"), [])

    def test_failed_summary_moves_on_to_the_overflow_stop(self) -> None:
        messages = [
            {"role": "user", "content": "old question"},
            {"role": "assistant", "content": "old " * 1000},
            {"role": "user", "content": "go"},
        ]
        backend = _Backend([])
        outcome = self.run_loop(
            messages, backend, {}, budget=self.budget(lambda _p: None)
        )
        self.assertEqual(outcome.stop_reason, "overflow")
        self.assertEqual(backend.seen, [])
        compactions = self.events_of("compaction")
        self.assertEqual(compactions[0]["failed"], "not applied during the turn")


class OverflowStageTests(_Case):
    def test_a_single_item_that_refills_the_window_stops_the_turn(self) -> None:
        backend = _Backend([])
        outcome = self.run_loop([{"role": "user", "content": "x" * 4000}], backend, {})
        self.assertEqual(outcome.stop_reason, "overflow")
        self.assertIn("Turn stopped", outcome.text)
        self.assertIn("one item alone", outcome.text)
        self.assertEqual(backend.seen, [])
        self.assertEqual(self.summaries, [])
        overflow = self.events_of("context.overflow")
        self.assertEqual(len(overflow), 1)
        self.assertEqual(overflow[0]["context_length"], WINDOW)
        self.assertEqual(overflow[0]["reserve"], RESERVE)
        self.assertGreater(overflow[0]["largest_item_tokens"], WINDOW - RESERVE)

    def test_latest_result_too_big_for_the_window_is_not_trimmed(self) -> None:
        backend = _Backend([_completion(calls=[_call("read", "c1")])])
        outcome = self.run_loop(
            [{"role": "user", "content": "go"}], backend, {"read": "y" * 4000}
        )
        self.assertEqual(outcome.stop_reason, "overflow")
        self.assertEqual(len(backend.seen), 1)
        self.assertEqual(self.events_of("context.trim"), [])
        self.assertEqual(self.events_of("compaction"), [])
        self.assertEqual(len(self.events_of("context.overflow")), 1)

    def test_final_answer_after_the_round_cap_is_checked_too(self) -> None:
        backend = _Backend([_completion(calls=[_call("read", "c1")])])
        self.state.tool_max_rounds = 1
        outcome = self.run_loop(
            [{"role": "user", "content": "go"}], backend, {"read": "y" * 4000}
        )
        self.assertEqual(outcome.stop_reason, "overflow")
        self.assertEqual(len(backend.seen), 1)

    def test_no_budget_leaves_the_loop_as_it_was(self) -> None:
        backend = _Backend([_completion("done")])
        outcome = self.run_loop(
            [{"role": "user", "content": "x" * 40000}], backend, {}, budget=None
        )
        self.assertEqual(outcome.stop_reason, "stop")
        self.assertEqual(len(backend.seen), 1)


class FitRequestTests(_Case):
    def test_a_request_under_the_limit_is_returned_unchanged(self) -> None:
        messages = [{"role": "user", "content": "hi"}]
        fit = fit_request(self.state, messages, self.budget(), overhead=0)
        self.assertIsNone(fit.overflow)
        self.assertEqual(fit.messages, messages)

    def test_token_estimate_counts_tool_call_arguments(self) -> None:
        plain = request_tokens([{"role": "assistant", "content": ""}])
        with_call = request_tokens(
            [
                {
                    "role": "assistant",
                    "content": "",
                    "tool_calls": [{"function": {"arguments": "a" * 400}}],
                }
            ]
        )
        self.assertGreater(with_call, plain + 90)


if __name__ == "__main__":
    unittest.main()
