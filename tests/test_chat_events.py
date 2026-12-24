"""Span events for sessions, turns, tool calls and compaction, and the session event wiring."""

from __future__ import annotations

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

from cli import agent_runtime, chat_events
from cli.chat_events import (
    ChatEvents,
    attach_chat_events,
    end_chat_events,
    session_config,
)
from cli.host.event_log import MAX_TEXT_CHARS, EventLog, read_events


def _events_in(root: Path) -> tuple[ChatEvents, Path]:
    path = root / "events.jsonl"
    return ChatEvents(EventLog(path, "sess-1"), root), path


def _by_type(events: list[dict], kind: str) -> list[dict]:
    return [event for event in events if event["type"] == kind]


class SessionConfigTests(unittest.TestCase):
    def test_session_config_masks_secret_env_vars(self) -> None:
        state = SimpleNamespace(backend_id="openai", server_model="gpt", params=None)
        env = {"SOPHON_OPENAI_API_KEY": "sk-abcdefghijklmnop", "SOPHON_COMPACT": "1"}
        with mock.patch.dict(os.environ, env, clear=False):
            config = session_config(state)
        self.assertEqual(config["env"]["SOPHON_OPENAI_API_KEY"], "[redacted]")
        self.assertEqual(config["env"]["SOPHON_COMPACT"], "1")
        self.assertEqual(config["backend"], "openai")


class SessionEventTests(unittest.TestCase):
    def test_session_start_and_end_bracket_the_run(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            state = SimpleNamespace(backend_id="hf", server_model="", params=None)
            target = Path(tmp) / "session.jsonl"
            with mock.patch.dict(os.environ, {"SOPHON_EVENT_LOG": str(target)}):
                state.events = attach_chat_events(state, Path(tmp))
                end_chat_events(state)
                end_chat_events(state)  # closing twice is harmless
            events = read_events(target)
        self.assertEqual([e["type"] for e in events], ["session.start", "session.end"])
        start = events[0]
        self.assertEqual(start["span_id"], events[1]["span_id"])
        self.assertIn("cwd", start["data"])
        self.assertIn("sophon_version", start["data"])
        self.assertEqual(start["data"]["config"]["backend"], "hf")

    def test_disabled_switch_attaches_nothing(self) -> None:
        state = SimpleNamespace(backend_id="hf")
        with mock.patch.dict(os.environ, {"SOPHON_EVENT_LOG": "0"}):
            self.assertIsNone(attach_chat_events(state, Path.cwd()))


class SpanTreeTests(unittest.TestCase):
    def test_model_and_tool_spans_hang_under_their_turn(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            events, path = _events_in(Path(tmp))
            state = SimpleNamespace(
                events=events, backend_id="lmstudio", server_model="m"
            )
            with events.turn() as turn:
                with chat_events.model_span(
                    state, messages=3, tools=1, max_new_tokens=64, temperature=0.2
                ) as call:
                    call.text = "hello"
                    call.prompt_tokens = 10
                    call.completion_tokens = 2
                    call.finish_reason = "stop"
                turn.messages_added = 2
                chat_events.tool_event(
                    state,
                    name="read_file",
                    api="local",
                    args={"path": "a.txt"},
                    result="content",
                    ok=True,
                    latency_s=0.01,
                )
            events.close()
            rows = read_events(path)

        turn_start = _by_type(rows, "turn.start")[0]
        turn_end = _by_type(rows, "turn.end")[0]
        self.assertEqual(turn_start["parent_span_id"], events.run_span)
        self.assertEqual(turn_end["span_id"], turn_start["span_id"])
        self.assertEqual(turn_end["data"]["messages_added"], 2)
        self.assertEqual(turn_end["data"]["outcome"], "ok")
        request = _by_type(rows, "model.request")[0]
        self.assertEqual(request["parent_span_id"], turn_start["span_id"])
        self.assertEqual(request["data"]["provider"], "lmstudio")
        self.assertEqual(request["data"]["model"], "m")
        self.assertEqual(request["data"]["tools"], 1)
        self.assertEqual(request["data"]["purpose"], "chat")
        response = _by_type(rows, "model.response")[0]
        self.assertEqual(response["span_id"], request["span_id"])
        self.assertEqual(response["data"]["prompt_tokens"], 10)
        self.assertEqual(response["data"]["completion_tokens"], 2)
        self.assertIsNone(response["data"]["cached_tokens"])
        self.assertEqual(response["data"]["text"]["text"], "hello")
        tool = _by_type(rows, "tool.call")[0]
        self.assertEqual(tool["parent_span_id"], turn_start["span_id"])
        self.assertEqual(tool["data"]["arguments"], {"path": "a.txt"})
        self.assertTrue(tool["data"]["ok"])
        self.assertEqual(tool["data"]["result"]["text"], "content")
        self.assertEqual([r["seq"] for r in rows], list(range(1, len(rows) + 1)))

    def test_failing_turn_is_closed_with_its_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            events, path = _events_in(Path(tmp))
            with self.assertRaises(RuntimeError), events.turn():
                raise RuntimeError("boom")
            events.close()
            end = _by_type(read_events(path), "turn.end")[0]
        self.assertEqual(end["data"]["outcome"], "error:RuntimeError")

    def test_model_error_is_recorded_and_reraised(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            events, path = _events_in(Path(tmp))
            state = SimpleNamespace(events=events, backend_id="hf")
            with (
                self.assertRaises(ConnectionError),
                chat_events.model_span(
                    state, messages=1, tools=0, max_new_tokens=8, temperature=0.0
                ),
            ):
                raise ConnectionError("down")
            events.close()
            response = _by_type(read_events(path), "model.response")[0]
        self.assertEqual(response["data"]["error"], "ConnectionError")


class CompactionEventTests(unittest.TestCase):
    def test_compaction_records_counts_roles_and_summary(self) -> None:
        dropped = [
            {"role": "user", "content": "old question"},
            {"role": "assistant", "content": "old answer"},
            {"role": "tool", "content": "old result"},
        ]
        kept = [{"role": "user", "content": "recent"}]
        with tempfile.TemporaryDirectory() as tmp:
            events, path = _events_in(Path(tmp))
            events.compaction(
                dropped=dropped,
                kept=kept,
                tokens_before=900,
                tokens_after=120,
                summary="decisions: use JSONL",
            )
            events.close()
            event = _by_type(read_events(path), "compaction")[0]
        data = event["data"]
        self.assertEqual(data["tokens_before"], 900)
        self.assertEqual(data["tokens_after"], 120)
        self.assertEqual(data["dropped_messages"], 3)
        self.assertEqual(data["dropped_roles"], {"user": 1, "assistant": 1, "tool": 1})
        self.assertEqual(data["kept_roles"], {"user": 1})
        self.assertEqual(data["summary"]["text"], "decisions: use JSONL")
        self.assertIsNone(data["failed"])

    def test_failed_compaction_is_recorded_with_reason(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            events, path = _events_in(Path(tmp))
            events.compaction(
                dropped=[{"role": "user", "content": "x"}],
                kept=[],
                tokens_before=50,
                tokens_after=50,
                summary=None,
                failed="empty summary",
            )
            events.close()
            data = _by_type(read_events(path), "compaction")[0]["data"]
        self.assertEqual(data["failed"], "empty summary")
        self.assertIsNone(data["summary"])


if __name__ == "__main__":
    unittest.main()


class ModelCallEmissionTests(unittest.TestCase):
    """complete_chat_turn is the path the tool loop uses; it must emit request and response."""

    def test_complete_chat_turn_emits_tokens_cache_and_stop_reason(self) -> None:
        from backend.openai_compat import ChatCompletionResult

        result = ChatCompletionResult(
            text="answer",
            prompt_tokens=40,
            completion_tokens=5,
            cached_tokens=32,
            finish_reason="stop",
        )
        with tempfile.TemporaryDirectory() as tmp:
            events, path = _events_in(Path(tmp))
            state = SimpleNamespace(
                events=events,
                backend_id="lmstudio",
                server_model="qwen",
                params=SimpleNamespace(max_new_tokens=32, temperature=0.5, top_p=1.0),
            )
            with (
                mock.patch("backend.energy.gate.guard_completion", return_value=None),
                mock.patch("backend.energy.gate.record_completion"),
                mock.patch(
                    "backend.chat_resolve.server_chat_complete", return_value=result
                ),
            ):
                out = agent_runtime.complete_chat_turn(
                    state, [{"role": "user", "content": "hi"}], None
                )
            events.close()
            rows = read_events(path)
        self.assertIs(out, result)
        response = _by_type(rows, "model.response")[0]
        self.assertEqual(response["data"]["prompt_tokens"], 40)
        self.assertEqual(response["data"]["cached_tokens"], 32)
        self.assertEqual(response["data"]["finish_reason"], "stop")
        self.assertGreaterEqual(response["data"]["latency_s"], 0.0)
        self.assertEqual(_by_type(rows, "model.request")[0]["data"]["model"], "qwen")


class ToolLoopEmissionTests(unittest.TestCase):
    def test_tool_call_logs_full_redacted_args_result_and_permission(self) -> None:
        calls = iter(
            [
                SimpleNamespace(
                    text="",
                    tool_calls=[
                        SimpleNamespace(
                            id="c1",
                            name="web_fetch",
                            arguments={
                                "url": "https://example.test",
                                "api_key": "sk-abcdefghijk",
                            },
                        )
                    ],
                    prompt_tokens=5,
                    completion_tokens=1,
                    finish_reason="tool_calls",
                ),
                SimpleNamespace(
                    text="done",
                    tool_calls=[],
                    prompt_tokens=9,
                    completion_tokens=1,
                    finish_reason="stop",
                ),
            ]
        )

        def fake_complete(_state, _messages, _tools):
            return next(calls)

        with tempfile.TemporaryDirectory() as tmp:
            events, path = _events_in(Path(tmp))
            state = SimpleNamespace(
                events=events,
                last_permission="allow",
                tool_max_rounds=None,
                quiet=True,
            )
            with events.turn():
                agent_runtime.run_tool_loop(
                    state,
                    [{"role": "user", "content": "go"}],
                    tools=[],
                    execute_tool=lambda _state, _call: (
                        "fetched " + "x" * (MAX_TEXT_CHARS + 10)
                    ),
                    complete_turn=fake_complete,
                )
            events.close()
            rows = read_events(path)

        tool = _by_type(rows, "tool.call")[0]
        data = tool["data"]
        self.assertEqual(data["name"], "web_fetch")
        self.assertEqual(data["arguments"]["url"], "https://example.test")
        self.assertEqual(data["arguments"]["api_key"], "[redacted]")
        self.assertEqual(data["permission"], "allow")
        self.assertTrue(data["ok"])
        self.assertTrue(data["result"]["truncated"])
        self.assertIn("[truncated:", data["result"]["text"])
        self.assertIsNone(data["sandbox_profile"])
        self.assertEqual(
            _by_type(rows, "turn.start")[0]["span_id"], tool["parent_span_id"]
        )


if __name__ == "__main__":
    unittest.main()
