"""The advisor wired into the tool loop: a scripted executor and a scripted advisor, no model.
Each checkpoint, the budgets, a failing advisor, and the energy ledger row of a real advisor call."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ToolCall
from cli import agent_runtime
from cli.advisor import (
    FAILURES,
    TURN_START,
    Advisor,
    AdvisorBudget,
    AdvisorConfig,
)
from cli.chat_events import ChatEvents
from cli.host.event_log import EventLog, read_events

LONG_TASK = "investigate why the parser drops tokens " * 10


def _completion(text: str = "", calls: list | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        tool_calls=list(calls or []),
        finish_reason="stop",
        prompt_tokens=None,
        completion_tokens=None,
        reasoning=None,
    )


def _call(name: str, args: dict | None = None) -> ToolCall:
    return ToolCall(id=name, name=name, arguments=args or {}, parse_error="")


class _Executor:
    """Stands in for the model: answers each round with the next scripted completion and keeps
    the messages each round was given."""

    def __init__(self, replies: list[SimpleNamespace]) -> None:
        self.replies = list(replies)
        self.rounds: list[list[dict]] = []

    def __call__(
        self, _state: object, messages: list, _tools: object
    ) -> SimpleNamespace:
        self.rounds.append([dict(m) for m in messages])
        return self.replies.pop(0)


class _Advisor:
    """Stands in for the advisor model: replies in order and records each request."""

    def __init__(self, replies: list[object]) -> None:
        self.replies = list(replies)
        self.requests: list[str] = []

    def __call__(self, messages: list[dict[str, str]]) -> str:
        self.requests.append(messages[-1]["content"])
        reply = self.replies.pop(0) if self.replies else ""
        if isinstance(reply, BaseException):
            raise reply
        return str(reply)


def _advisor(
    replies: list[object],
    *,
    max_session: int = 8,
    max_turn: int = 2,
    budget: AdvisorBudget | None = None,
) -> tuple[Advisor, _Advisor]:
    fake = _Advisor(replies)
    config = AdvisorConfig(
        provider="anthropic",
        model="claude-opus-5-6",
        max_session=max_session,
        max_turn=max_turn,
    )
    shared = budget or AdvisorBudget(max_session=max_session, max_turn=max_turn)
    return Advisor(config, shared, fake), fake


def _execute(_state: object, call: ToolCall) -> str:
    return "error: boom" if call.name == "bad" else "ok"


def _run(
    executor: _Executor,
    *,
    task: str,
    advisor: Advisor | None,
    lines: list[str] | None = None,
) -> agent_runtime.ToolLoopOutcome:
    state = SimpleNamespace(quiet=False, tool_max_rounds=None, turn_cancel=None)
    messages = [
        {"role": "system", "content": "you are the executor"},
        {"role": "user", "content": task},
    ]
    return agent_runtime.run_tool_loop(
        state,
        messages,
        tools=[{"type": "function", "function": {"name": "bad"}}],
        execute_tool=_execute,
        complete_turn=executor,
        emit_line=(lines.append if lines is not None else None),
        advisor=advisor,
    )


def _notes(messages: list[dict]) -> list[str]:
    return [
        str(m.get("content"))
        for m in messages
        if "Advisor note" in str(m.get("content"))
    ]


class LoopCheckpointTests(unittest.TestCase):
    def test_turn_start_advice_reaches_the_first_executor_turn(self) -> None:
        advisor, fake = _advisor(["Start by reproducing the drop."])
        executor = _Executor([_completion(text="done")])
        outcome = _run(executor, task=LONG_TASK, advisor=advisor)
        self.assertEqual(outcome.text, "done")
        self.assertEqual(len(fake.requests), 1)
        self.assertIn("Checkpoint: turn-start", fake.requests[0])
        self.assertEqual(len(_notes(executor.rounds[0])), 1)
        self.assertIn("Start by reproducing the drop.", _notes(executor.rounds[0])[0])

    def test_short_request_gets_no_turn_start_consult(self) -> None:
        advisor, fake = _advisor(["unused"])
        _run(_Executor([_completion(text="hi")]), task="hi", advisor=advisor)
        self.assertEqual(fake.requests, [])

    def test_failure_streak_consults_and_the_advice_follows_the_failures(self) -> None:
        advisor, fake = _advisor(["t", "Read the failing test first.", "b"], max_turn=5)
        replies = [_completion(calls=[_call("bad", {"i": n})]) for n in range(3)] + [
            _completion(text="gave up"),
            _completion(text="final"),
        ]
        executor = _Executor(replies)
        _run(executor, task=LONG_TASK, advisor=advisor)
        checkpoints = [r.split("Checkpoint: ")[1].split()[0] for r in fake.requests]
        self.assertEqual(checkpoints[:2], [TURN_START, FAILURES])
        self.assertIn(
            "Read the failing test first.", "\n".join(_notes(executor.rounds[-1]))
        )
        self.assertIn("Latest failing output:", fake.requests[1])

    def test_loop_guard_firing_is_a_checkpoint(self) -> None:
        advisor, fake = _advisor(["Stop repeating the same call."], max_turn=1)
        same = {"path": "a.txt"}
        replies = [_completion(calls=[_call("ok", same)]) for _ in range(3)] + [
            _completion(text="final")
        ]
        executor = _Executor(replies)
        _run(executor, task="short task", advisor=advisor)
        self.assertEqual(len(fake.requests), 1)
        self.assertIn("Checkpoint: loop-guard", fake.requests[0])
        self.assertIn(
            "Stop repeating the same call.", "\n".join(_notes(executor.rounds[-1]))
        )

    def test_before_done_gives_the_executor_one_more_turn_with_the_advice(self) -> None:
        advisor, fake = _advisor(["Check the lock file before you finish."], max_turn=2)
        executor = _Executor(
            [
                _completion(calls=[_call("ok", {"n": 1})]),
                _completion(text="done for now"),
                _completion(text="final answer"),
            ]
        )
        outcome = _run(executor, task="fix the lexer", advisor=advisor)
        self.assertEqual(outcome.text, "final answer")
        self.assertIn("Checkpoint: before-done", fake.requests[-1])
        third = executor.rounds[2]
        self.assertEqual(third[-2], {"role": "assistant", "content": "done for now"})
        self.assertIn("Check the lock file before you finish.", _notes(third)[0])

    def test_before_done_is_not_asked_for_a_turn_without_tools(self) -> None:
        advisor, fake = _advisor(["unused"], max_turn=2)
        advisor.begin_turn("short")
        executor = _Executor([_completion(text="just an answer")])
        _run(executor, task="short", advisor=advisor)
        self.assertEqual(fake.requests, [])


class BudgetAndFailureTests(unittest.TestCase):
    def test_session_budget_is_shared_across_turns(self) -> None:
        budget = AdvisorBudget(max_session=1, max_turn=5)
        advisor, fake = _advisor(["first turn advice"], budget=budget)
        _run(_Executor([_completion(text="a")]), task=LONG_TASK, advisor=advisor)
        executor = _Executor([_completion(text="b")])
        _run(executor, task=LONG_TASK, advisor=advisor)
        self.assertEqual(len(fake.requests), 1)
        self.assertEqual(_notes(executor.rounds[0]), [])

    def test_advisor_error_is_reported_and_the_loop_goes_on(self) -> None:
        advisor, _ = _advisor([RuntimeError("HTTP 503 on https://api.example")])
        lines: list[str] = []
        outcome = _run(
            _Executor([_completion(text="answer anyway")]),
            task=LONG_TASK,
            advisor=advisor,
            lines=lines,
        )
        self.assertEqual(outcome.text, "answer anyway")
        self.assertTrue(
            any("(advisor unavailable: RuntimeError" in line for line in lines)
        )

    def test_no_advisor_means_the_loop_is_unchanged(self) -> None:
        executor = _Executor(
            [_completion(calls=[_call("bad", {"i": 1})]), _completion(text="x")]
        )
        outcome = _run(executor, task=LONG_TASK, advisor=None)
        self.assertEqual(outcome.text, "x")
        self.assertTrue(
            all(_notes(round_messages) == [] for round_messages in executor.rounds)
        )


class EventLogTests(unittest.TestCase):
    def test_each_consult_is_written_to_the_event_log(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log_path = Path(tmp) / "events.jsonl"
            events = ChatEvents(EventLog(log_path, "sess"), Path(tmp))
            state = SimpleNamespace(
                events=events, quiet=True, tool_max_rounds=None, turn_cancel=None
            )
            advisor, _ = _advisor(["Plan: read the lexer first."], max_turn=1)
            executor = _Executor([_completion(text="ok")])
            messages = [{"role": "user", "content": LONG_TASK}]
            agent_runtime.run_tool_loop(
                state,
                messages,
                tools=[{"type": "function", "function": {"name": "bad"}}],
                execute_tool=_execute,
                complete_turn=executor,
                advisor=advisor,
            )
            events.close()
            consults = [
                e for e in read_events(log_path) if e["type"] == "advisor.consult"
            ]
        self.assertEqual(len(consults), 1)
        data = consults[0]["data"]
        self.assertEqual(
            (data["trigger"], data["outcome"], data["provider"], data["model"]),
            ("turn-start", "advised", "anthropic", "claude-opus-5-6"),
        )
        self.assertIn("Plan: read the lexer first.", data["advice"]["text"])


if __name__ == "__main__":
    unittest.main()
