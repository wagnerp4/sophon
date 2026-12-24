"""Opt-in capture of each model call's full request, and rebuilding a call from the log."""

from __future__ import annotations

import contextlib
import io
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli import chat_events
from cli.chat_events import attach_chat_events, end_chat_events
from cli.host import replay
from cli.host.event_log import read_events, request_capture_enabled

SYSTEM = {"role": "system", "content": "You are sophon. Rules: be brief."}
FIRST = {"role": "user", "content": "list files"}
TOOL_DEF = {
    "type": "function",
    "function": {"name": "read_file", "parameters": {"type": "object"}},
}


def _call(state: object, messages: list, tools: list) -> None:
    with chat_events.model_span(
        state,
        messages=len(messages),
        tools=len(tools),
        max_new_tokens=8,
        temperature=0.0,
        request_messages=messages,
        request_tools=tools,
    ) as call:
        call.text = "ok"


class SwitchTests(unittest.TestCase):
    def test_capture_is_off_by_default(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SOPHON_EVENT_REQUESTS", None)
            self.assertFalse(request_capture_enabled())

    def test_on_values_turn_capture_on(self) -> None:
        for raw in ("1", "on", "TRUE", "yes"):
            with mock.patch.dict(os.environ, {"SOPHON_EVENT_REQUESTS": raw}):
                self.assertTrue(request_capture_enabled(), raw)
        for raw in ("0", "off", "no", ""):
            with mock.patch.dict(os.environ, {"SOPHON_EVENT_REQUESTS": raw}):
                self.assertFalse(request_capture_enabled(), raw)


class CaptureTests(unittest.TestCase):
    def _session(self, root: Path, capture: bool) -> tuple[SimpleNamespace, Path]:
        path = root / "events.jsonl"
        env = {
            "SOPHON_EVENT_LOG": str(path),
            "SOPHON_EVENT_REQUESTS": "1" if capture else "0",
        }
        state = SimpleNamespace(backend_id="lmstudio", server_model="m", params=None)
        with mock.patch.dict(os.environ, env):
            state.events = attach_chat_events(state, root)
        return state, path

    def test_default_session_logs_counts_only(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state, path = self._session(Path(tmp), capture=False)
            with state.events.turn():
                _call(state, [SYSTEM, FIRST], [TOOL_DEF])
            end_chat_events(state)
            rows = read_events(path)
        request = next(r for r in rows if r["type"] == "model.request")
        self.assertEqual(request["data"]["messages"], 2)
        self.assertNotIn("messages_ref", request["data"])
        self.assertEqual([r for r in rows if r["type"] == "request.item"], [])

    def test_shared_prefix_is_written_once_and_rebuilds_exactly(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state, path = self._session(Path(tmp), capture=True)
            first = [SYSTEM, FIRST]
            second = first + [
                {"role": "assistant", "content": "a.txt"},
                {"role": "user", "content": "more"},
            ]
            with state.events.turn():
                _call(state, first, [TOOL_DEF])
            with state.events.turn():
                _call(state, second, [TOOL_DEF])
            end_chat_events(state)
            rows = read_events(path)

        items = [r for r in rows if r["type"] == "request.item"]
        # system, first user, second assistant, second user, and the one tool definition.
        self.assertEqual(len(items), 5)
        self.assertEqual(len({item["data"]["hash"] for item in items}), 5)
        calls = replay.captured_calls(rows)
        self.assertEqual(len(calls), 2)
        self.assertEqual(
            calls[0]["data"]["messages_ref"], calls[1]["data"]["messages_ref"][:2]
        )
        call_spans = {call["span_id"] for call in calls}
        for item in items:
            self.assertIn(item["parent_span_id"], call_spans)

        rebuilt = replay.rebuild_request(rows, calls[1]["span_id"])
        self.assertEqual(rebuilt.messages, second)
        self.assertEqual(rebuilt.tools, [TOOL_DEF])
        self.assertEqual(rebuilt.provider, "lmstudio")

    def test_secrets_are_redacted_before_they_are_stored(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state, path = self._session(Path(tmp), capture=True)
            leaky = {"role": "user", "content": "use Bearer abcdef123456secret now"}
            with state.events.turn():
                _call(
                    state,
                    [leaky],
                    [{"type": "function", "api_key": "sk-abcdefghijklmnop"}],
                )
            end_chat_events(state)
            rows = read_events(path)
        rebuilt = replay.rebuild_request(
            rows, replay.captured_calls(rows)[0]["span_id"]
        )
        self.assertNotIn("abcdef123456secret", rebuilt.messages[0]["content"])
        self.assertNotIn("sk-abcdefghijklmnop", str(rebuilt.tools))

    def test_subagent_calls_are_captured_under_their_span(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state, path = self._session(Path(tmp), capture=True)
            with (
                state.events.turn(),
                state.events.subagent(
                    run_id="r1",
                    provider="spawn",
                    depth=1,
                    agent_type="general",
                    label="l",
                    prompt="p",
                    seed_len=0,
                ) as span,
            ):
                child = SimpleNamespace(
                    backend_id="lmstudio",
                    server_model="m",
                    params=None,
                    events=span.events,
                )
                _call(child, [FIRST], [])
            end_chat_events(state)
            rows = read_events(path)
        call = replay.captured_calls(rows)[0]
        starts = [r for r in rows if r["type"] == "subagent.start"]
        child_turn = next(
            r
            for r in rows
            if r["type"] == "turn.start" and r["parent_span_id"] == starts[0]["span_id"]
        )
        self.assertEqual(call["parent_span_id"], child_turn["span_id"])
        self.assertEqual(
            replay.rebuild_request(rows, call["span_id"]).messages, [FIRST]
        )


class ReplayTests(unittest.TestCase):
    def test_uncaptured_call_says_how_to_capture(self) -> None:
        rows = [{"type": "model.request", "span_id": "abc", "data": {"messages": 1}}]
        with self.assertRaisesRegex(ValueError, "SOPHON_EVENT_REQUESTS=1"):
            replay.rebuild_request(rows, "abc")

    def test_missing_item_is_an_error_not_a_partial_request(self) -> None:
        rows = [
            {
                "type": "model.request",
                "span_id": "s",
                "data": {"messages_ref": ["nope"], "tools_ref": []},
            }
        ]
        with self.assertRaisesRegex(ValueError, "missing"):
            replay.rebuild_request(rows, "s")

    def test_command_line_lists_calls_and_prints_one_request(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = SimpleNamespace(
                backend_id="lmstudio", server_model="m", params=None
            )
            path = Path(tmp) / "e.jsonl"
            with mock.patch.dict(
                os.environ,
                {"SOPHON_EVENT_LOG": str(path), "SOPHON_EVENT_REQUESTS": "1"},
            ):
                state.events = attach_chat_events(state, Path(tmp))
            with state.events.turn():
                _call(state, [FIRST], [])
            end_chat_events(state)
            span = replay.captured_calls(read_events(path))[0]["span_id"]

            listing = io.StringIO()
            with contextlib.redirect_stdout(listing):
                self.assertEqual(replay.main([str(path)]), 0)
            self.assertIn(span, listing.getvalue())
            self.assertIn("1 messages", listing.getvalue())

            printed = io.StringIO()
            with contextlib.redirect_stdout(printed):
                self.assertEqual(replay.main([str(path), span]), 0)
            self.assertIn('"content": "list files"', printed.getvalue())


if __name__ == "__main__":
    unittest.main()
