from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ChatCompletionResult, ToolCall
from cli import chat
from cli.agent_runtime import run_tool_loop
from cli.approval_registry import ApprovalRegistry
from cli.chat_events import ChatEvents
from cli.headless_run import RunSpec, run_headless
from cli.host.event_log import SCHEMA_VERSION, EventLog
from cli.session_io import ChatIo, bound_session
from cli.turn_events import approval_requested, mark_refused, run_status
from harness.approval import DECISION_ONCE, PermissionRequest


def _events(buffer: io.StringIO) -> list[dict]:
    return [json.loads(line) for line in buffer.getvalue().splitlines() if line.strip()]


def _types(events: list[dict]) -> list[str]:
    return [event["type"] for event in events]


def _completion(
    calls: list[ToolCall] | None = None, text: str = ""
) -> ChatCompletionResult:
    return ChatCompletionResult(
        text=text,
        tool_calls=calls or [],
        prompt_tokens=10,
        completion_tokens=2,
        finish_reason="tool_calls" if calls else "stop",
    )


class ScriptedTurns:
    """Returns the scripted completions in order: tool calls first, then a final text."""

    def __init__(self, steps: list[ChatCompletionResult]) -> None:
        self._steps = list(steps)

    def __call__(
        self, state: object, messages: list, tools: list | None
    ) -> ChatCompletionResult:
        return self._steps.pop(0) if self._steps else _completion(text="done")


def _loop_state(
    buffer: io.StringIO, *, timeout_s: float | None = None
) -> SimpleNamespace:
    """A state the tool loop and the approval path both accept: an event stream, an io, a registry."""
    state = SimpleNamespace(
        quiet=False,
        tool_max_rounds=None,
        turn_cancel=None,
        backend_id="lmstudio",
        io=ChatIo(
            emit=lambda _m: None, on_assistant=lambda *_a: None, on_step=lambda _s: None
        ),
        approvals=ApprovalRegistry(timeout_s),
    )
    state.io = ChatIo(
        emit=lambda _m: None,
        on_assistant=lambda *_a: None,
        on_step=lambda _s: None,
        on_approval=lambda pending: state.approvals.answer(
            pending.request_id, DECISION_ONCE
        ),
    )
    state.events = ChatEvents(EventLog(None, "test-session", mirror=buffer), Path("."))
    return state


def _run_loop(
    state: SimpleNamespace, steps: list[ChatCompletionResult], execute
) -> object:
    with bound_session(state):
        return run_tool_loop(
            state,
            [{"role": "user", "content": "do two things"}],
            tools=[],
            execute_tool=execute,
            complete_turn=ScriptedTurns(steps),
        )


class ToolLoopEventsTest(unittest.TestCase):
    def test_an_approval_says_when_its_command_is_cut(self) -> None:
        for command, cut in (("ls", False), ("echo " + "a" * 20_000 + "; rm -rf x", True)):
            with self.subTest(cut=cut):
                buffer = io.StringIO()
                state = _loop_state(buffer)
                pending = ApprovalRegistry().open(
                    PermissionRequest(tool="shell_exec", summary=command, persist_rules=[])
                )
                approval_requested(state, pending)
                data = _events(buffer)[-1]["data"]
                self.assertIs(data["summary_cut"], cut)
                self.assertEqual("rm -rf x" in data["summary"], False)

    def test_a_turn_with_two_tools_and_one_approval_emits_events_in_order(self) -> None:
        buffer = io.StringIO()
        state = _loop_state(buffer)

        def execute(state_arg: object, call: ToolCall) -> str:
            if call.name == "editor_propose_edit":
                return "proposed notes.md"
            request = PermissionRequest(
                tool="shell_exec", summary="ls", persist_rules=[]
            )
            decision = chat._ask_permission(request)
            return "ran ls" if decision == DECISION_ONCE else "error: denied"

        steps = [
            _completion(
                [
                    ToolCall(
                        id="c1",
                        name="editor_propose_edit",
                        arguments={"path": "notes.md"},
                    ),
                    ToolCall(id="c2", name="shell_exec", arguments={"command": "ls"}),
                ]
            ),
            _completion(text="all done"),
        ]
        outcome = _run_loop(state, steps, execute)
        events = _events(buffer)
        self.assertEqual(
            _types(events),
            [
                "tool.start",
                "tool.call",
                "tool.start",
                "approval.request",
                "approval.decision",
                "tool.call",
                "turn.usage",
            ],
        )
        self.assertEqual(outcome.text, "all done")

        start_edit, call_edit, start_shell, request, decision, call_shell, _usage = (
            events
        )
        self.assertEqual(start_edit["span_id"], call_edit["span_id"])
        self.assertEqual(start_shell["span_id"], call_shell["span_id"])
        self.assertEqual(call_edit["data"]["status"], "done")
        self.assertEqual(call_shell["data"]["status"], "done")
        self.assertEqual(request["parent_span_id"], start_shell["span_id"])
        self.assertEqual(request["data"]["request_id"], decision["data"]["request_id"])
        self.assertTrue(request["data"]["request_id"].startswith("apr_"))
        self.assertEqual(request["data"]["risk"], "leaves-sandbox-or-irreversible")
        self.assertFalse(request["data"]["persist_offered"])
        self.assertEqual(decision["data"]["decision"], "once")
        self.assertEqual(decision["data"]["source"], "ui")
        self.assertEqual(request["span_id"], decision["span_id"])

    def test_a_refused_call_and_a_failed_call_have_different_statuses(self) -> None:
        buffer = io.StringIO()
        state = _loop_state(buffer)

        def execute(state_arg: object, call: ToolCall) -> str:
            if call.name == "shell_exec":
                mark_refused(state_arg)
                return "error: shell_exec was refused by the sandbox 2 times on rm, so it was not run again."
            return "error: exit 2"

        steps = [
            _completion(
                [
                    ToolCall(id="c1", name="shell_exec", arguments={"command": "rm x"}),
                    ToolCall(id="c2", name="run_tests", arguments={}),
                ]
            ),
            _completion(text="stopped"),
        ]
        outcome = _run_loop(state, steps, execute)
        calls = [event for event in _events(buffer) if event["type"] == "tool.call"]
        self.assertEqual(
            [call["data"]["status"] for call in calls], ["refused", "failed"]
        )
        self.assertEqual([call["data"]["ok"] for call in calls], [False, False])
        self.assertEqual([row.ok for row in outcome.tools], [False, False])

    def test_a_flag_set_by_an_earlier_call_does_not_mark_the_next_one_refused(
        self,
    ) -> None:
        buffer = io.StringIO()
        state = _loop_state(buffer)

        def execute(state_arg: object, call: ToolCall) -> str:
            if call.id == "c1":
                mark_refused(state_arg)
                return "error: refused"
            return "error: exit 1"

        steps = [
            _completion(
                [
                    ToolCall(id="c1", name="shell_exec", arguments={"command": "a"}),
                    ToolCall(id="c2", name="shell_exec", arguments={"command": "b"}),
                ]
            ),
            _completion(text="x"),
        ]
        _run_loop(state, steps, execute)
        statuses = [
            e["data"]["status"] for e in _events(buffer) if e["type"] == "tool.call"
        ]
        self.assertEqual(statuses, ["refused", "failed"])

    def test_no_answer_in_time_denies_and_says_it_timed_out(self) -> None:
        buffer = io.StringIO()
        state = _loop_state(buffer, timeout_s=0.01)
        state.io = ChatIo(
            emit=lambda _m: None,
            on_assistant=lambda *_a: None,
            on_step=lambda _s: None,
            on_approval=lambda _pending: None,
        )
        seen: list[str] = []

        def execute(state_arg: object, call: ToolCall) -> str:
            decision = chat._ask_permission(
                PermissionRequest(tool="shell_exec", summary="ls", persist_rules=[])
            )
            seen.append(decision)
            return (
                "error: permission denied (declined)"
                if decision != DECISION_ONCE
                else "ok"
            )

        steps = [
            _completion(
                [ToolCall(id="c1", name="shell_exec", arguments={"command": "ls"})]
            ),
            _completion(text="x"),
        ]
        _run_loop(state, steps, execute)
        self.assertEqual(seen, ["deny"])
        decision = next(e for e in _events(buffer) if e["type"] == "approval.decision")
        self.assertEqual(
            (decision["data"]["decision"], decision["data"]["source"]),
            ("timeout", "timeout"),
        )
        self.assertEqual(state.approvals.pending_ids(), [])

    def test_two_pending_approvals_answered_out_of_order_each_reach_their_own_call(
        self,
    ) -> None:
        buffer = io.StringIO()
        state = _loop_state(buffer)
        opened: dict[str, object] = {}
        ready = threading.Event()

        def on_approval(pending) -> None:
            opened[pending.request.summary] = pending
            if len(opened) == 2:
                ready.set()

        state.io = ChatIo(
            emit=lambda _m: None,
            on_assistant=lambda *_a: None,
            on_step=lambda _s: None,
            on_approval=on_approval,
        )
        results: dict[str, str] = {}

        def ask(summary: str) -> None:
            with bound_session(state):
                results[summary] = chat._ask_permission(
                    PermissionRequest(
                        tool="shell_exec", summary=summary, persist_rules=[]
                    )
                )

        workers = [
            threading.Thread(target=ask, args=(name,)) for name in ("first", "second")
        ]
        for worker in workers:
            worker.start()
        self.assertTrue(ready.wait(timeout=5))
        self.assertTrue(state.approvals.answer(opened["second"].request_id, "deny"))
        self.assertTrue(state.approvals.answer(opened["first"].request_id, "once"))
        for worker in workers:
            worker.join(timeout=5)
        self.assertEqual(results, {"first": "once", "second": "deny"})
        self.assertFalse(state.approvals.answer(opened["first"].request_id, "once"))


class HeadlessEventsTest(unittest.TestCase):
    def setUp(self) -> None:
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.workdir = Path(directory.name).resolve()
        self.log_path = self.workdir / "events.jsonl"
        env = mock.patch.dict(os.environ, {"SOPHON_EVENT_LOG": str(self.log_path)})
        env.start()
        self.addCleanup(env.stop)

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
            "context_length": 8192,
            "min_request_s": 1.0,
            "budget_margin_s": 0.0,
            "request_timeout_s": None,
        }
        base.update(overrides)
        return RunSpec(**base)  # type: ignore[arg-type]

    def test_a_denied_shell_call_is_refused_and_the_run_ends_with_the_report_status(
        self,
    ) -> None:
        call = ToolCall(id="c1", name="shell_exec", arguments={"command": "echo hi"})
        turns = ScriptedTurns([_completion([call]), _completion(text="gave up")])
        mirror = io.StringIO()
        report = run_headless(self._spec(), complete_turn=turns, event_mirror=mirror)
        events = _events(mirror)
        calls = [event for event in events if event["type"] == "tool.call"]
        self.assertEqual([event["data"]["status"] for event in calls], ["refused"])
        # The harness refuses inside the executor, so the call was dispatched: tool.start comes first.
        self.assertEqual(_types(events).count("tool.start"), 1)
        self.assertLess(
            _types(events).index("tool.start"), _types(events).index("tool.call")
        )
        ends = [event for event in events if event["type"] == "run.end"]
        self.assertEqual(len(ends), 1)
        self.assertEqual(ends[0]["data"]["status"], report.status)
        self.assertLess(
            _types(events).index("run.end"), _types(events).index("session.end")
        )

    def test_an_allowed_call_starts_before_it_is_reported(self) -> None:
        call = ToolCall(id="c1", name="shell_exec", arguments={"command": "echo hi"})
        turns = ScriptedTurns([_completion([call]), _completion(text="done")])
        mirror = io.StringIO()
        report = run_headless(
            self._spec(allow=("shell_exec",)), complete_turn=turns, event_mirror=mirror
        )
        events = _events(mirror)
        types = _types(events)
        self.assertLess(types.index("tool.start"), types.index("tool.call"))
        start = events[types.index("tool.start")]
        call_event = events[types.index("tool.call")]
        self.assertEqual(start["span_id"], call_event["span_id"])
        self.assertEqual(call_event["data"]["status"], "done")
        usage = events[types.index("turn.usage")]
        self.assertIsNone(usage["data"]["spend_usd"])
        self.assertEqual(usage["data"]["rounds"], report.rounds)
        self.assertEqual(
            events[types.index("run.end")]["data"]["status"], report.status
        )

    def test_every_event_carries_the_new_schema_version(self) -> None:
        mirror = io.StringIO()
        run_headless(
            self._spec(),
            complete_turn=ScriptedTurns([_completion(text="hi")]),
            event_mirror=mirror,
        )
        self.assertEqual(SCHEMA_VERSION, 3)
        self.assertTrue(all(event["schema"] == 3 for event in _events(mirror)))


class ContextSectionsTest(unittest.TestCase):
    def test_turn_end_reports_each_prompt_section_with_a_total(self) -> None:
        from cli.context_sections import SECTION_NAMES
        from cli.turn_events import context_sections

        buffer = io.StringIO()
        state = chat._SessionState(processor=None, model=None, meta=None)
        with tempfile.TemporaryDirectory() as directory:
            state.project_root = Path(directory)
            state.events = ChatEvents(
                EventLog(None, "s", mirror=buffer), Path(directory)
            )
            state.messages = [
                {"role": "system", "content": "sys"},
                {"role": "user", "content": "hi"},
            ]
            with mock.patch("cli.context_window.context_window", return_value=(8192, False)):
                context_sections(state)
        (event,) = _events(buffer)
        self.assertEqual(event["type"], "context.sections")
        self.assertEqual((event["data"]["window"], event["data"]["window_known"]), (8192, False))
        names = [item["name"] for item in event["data"]["sections"]]
        self.assertEqual(tuple(names), SECTION_NAMES)
        self.assertEqual(
            event["data"]["total"],
            sum(item["tokens"] for item in event["data"]["sections"]),
        )
        self.assertEqual(event["data"]["method"], "estimate, chars/4")


class RunStatusTest(unittest.TestCase):
    def test_each_loop_stop_maps_to_the_headless_status_words(self) -> None:
        cases = {
            ("stop", 1, None, ""): "completed",
            ("cancelled", 1, None, ""): "cancelled",
            ("length", 1, None, ""): "truncated",
            ("overflow", 1, None, ""): "overflow",
            ("malformed_call", 1, None, ""): "malformed-call",
            ("stop", 4, 4, ""): "max-rounds",
            ("stop", 1, None, "unverified"): "unverified",
        }
        for (stop, rounds, max_rounds, completion), expected in cases.items():
            with self.subTest(stop=stop, completion=completion):
                self.assertEqual(
                    run_status(
                        stop,
                        rounds=rounds,
                        max_rounds=max_rounds,
                        completion_status=completion,
                    ),
                    expected,
                )

    def test_the_interactive_stop_is_not_limited_by_a_round_cap_it_does_not_have(
        self,
    ) -> None:
        self.assertEqual(run_status("stop", rounds=999, max_rounds=None), "completed")


if __name__ == "__main__":
    unittest.main()
