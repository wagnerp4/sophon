"""A subagent run writes its own span subtree under the tool call that started it."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli import chat_events
from cli.chat_events import ChatEvents, tool_scope
from cli.host.event_log import EventLog, read_events
from harness.subagent.driver import run_in_process
from harness.subagent.types import SubagentStartRequest


def _completion(text: str = "", tool_calls: list | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        tool_calls=tool_calls or [],
        finish_reason="tool_calls" if tool_calls else "stop",
        prompt_tokens=5,
        completion_tokens=2,
        cached_tokens=None,
        cache_write_tokens=None,
    )


class _ScriptedChild:
    """Stands in for the model: asks for one tool call, then answers. Logs a model span per call."""

    def __init__(self) -> None:
        self.replies = [
            _completion(
                tool_calls=[
                    SimpleNamespace(id="c1", name="read_file", arguments={"path": "a"})
                ]
            ),
            _completion(text="child answer"),
        ]

    def complete(self, state: object, messages: list, tools: list | None) -> object:
        reply = self.replies.pop(0)
        with chat_events.model_span(
            state,
            messages=len(messages),
            tools=len(tools or []),
            max_new_tokens=8,
            temperature=0.0,
        ) as call:
            call.record(reply)
        return reply


def _by_type(rows: list[dict], kind: str) -> list[dict]:
    return [row for row in rows if row["type"] == kind]


class SubagentSpanTests(unittest.TestCase):
    def _run(self, root: Path) -> tuple[list[dict], dict]:
        path = root / "events.jsonl"
        events = ChatEvents(EventLog(path, "sess-1"), root)
        parent = SimpleNamespace(
            events=events,
            backend_id="lmstudio",
            server_model="m",
            messages=[],
            delegation_depth=0,
            harness=None,
        )
        child_model = _ScriptedChild()
        request = SubagentStartRequest(prompt="find a", description="look")
        with events.turn():
            with tool_scope(parent) as tool_span:
                run = run_in_process(
                    parent,
                    request,
                    "spawn",
                    1,
                    complete_turn=child_model.complete,
                    session_tools=lambda _child: ([], None),
                    execute_tool=lambda _state, _call: "file body",
                )
            chat_events.tool_event(
                parent,
                name="subagent",
                api="local",
                args={"prompt": "find a"},
                result=run.result.output,
                ok=True,
                latency_s=0.0,
                span_id=tool_span,
            )
        events.close()
        return read_events(path), {"tool_span": tool_span, "run": run}

    def test_subagent_tree_hangs_under_the_tool_call(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rows, info = self._run(Path(tmp))
        tool_span = info["tool_span"]
        parent_turn = _by_type(rows, "turn.start")[0]["span_id"]

        tool_calls = _by_type(rows, "tool.call")
        tool_call = next(
            row for row in tool_calls if row["parent_span_id"] == parent_turn
        )
        self.assertEqual(tool_call["span_id"], tool_span)
        self.assertEqual(tool_call["parent_span_id"], parent_turn)

        start = _by_type(rows, "subagent.start")[0]
        end = _by_type(rows, "subagent.end")[0]
        self.assertEqual(start["parent_span_id"], tool_span)
        self.assertEqual(end["span_id"], start["span_id"])
        self.assertEqual(start["data"]["run_id"], info["run"].id)
        self.assertEqual(start["data"]["depth"], 1)
        self.assertEqual(end["data"]["stop_reason"], "completed")
        self.assertEqual(end["data"]["output"]["text"], "child answer")

        child_turn = _by_type(rows, "turn.start")[1]
        self.assertEqual(child_turn["parent_span_id"], start["span_id"])
        child_end = next(
            r
            for r in _by_type(rows, "turn.end")
            if r["span_id"] == child_turn["span_id"]
        )
        self.assertEqual(child_end["parent_span_id"], start["span_id"])

        child_requests = _by_type(rows, "model.request")
        self.assertEqual(
            [r["parent_span_id"] for r in child_requests], [child_turn["span_id"]] * 2
        )
        child_tools = [r for r in tool_calls if r is not tool_call]
        self.assertEqual(len(child_tools), 1)
        self.assertEqual(child_tools[0]["parent_span_id"], child_turn["span_id"])
        self.assertEqual(child_tools[0]["data"]["result"]["text"], "file body")

    def test_no_event_is_orphaned_and_seq_is_contiguous(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            rows, _ = self._run(Path(tmp))
        known = {row["span_id"] for row in rows if row["span_id"]}
        known.add(rows[0]["span_id"])  # session.start owns the run span
        for row in rows:
            parent = row["parent_span_id"]
            if parent is not None:
                self.assertIn(parent, known, row["type"])
        self.assertEqual([row["seq"] for row in rows], list(range(1, len(rows) + 1)))

    def test_child_error_is_reported_on_subagent_end(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            events = ChatEvents(EventLog(Path(tmp) / "e.jsonl", "s"), Path(tmp))
            parent = SimpleNamespace(
                events=events, messages=[], delegation_depth=0, harness=None
            )

            def broken(_state: object, _messages: list, _tools: list | None) -> object:
                raise ConnectionError("down")

            with events.turn():
                run = run_in_process(
                    parent,
                    SubagentStartRequest(prompt="p", description="d"),
                    "spawn",
                    1,
                    complete_turn=broken,
                    session_tools=lambda _child: ([], None),
                    execute_tool=lambda *_a: "unused",
                )
            events.close()
            end = _by_type(read_events(Path(tmp) / "e.jsonl"), "subagent.end")[0]
        self.assertEqual(run.result.stop_reason, "error")
        self.assertEqual(end["data"]["stop_reason"], "error")
        self.assertEqual(end["data"]["diagnostic"]["text"], "down")

    def test_without_an_event_log_the_run_is_unchanged(self) -> None:
        parent = SimpleNamespace(messages=[], delegation_depth=0, harness=None)
        run = run_in_process(
            parent,
            SubagentStartRequest(prompt="p", description="d"),
            "spawn",
            1,
            complete_turn=_ScriptedChild().complete,
            session_tools=lambda _child: ([], None),
            execute_tool=lambda *_a: "file body",
        )
        self.assertEqual(run.result.output, "child answer")


if __name__ == "__main__":
    unittest.main()
