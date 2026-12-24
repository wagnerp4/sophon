"""What sophon sends to Ollama's /api/chat after a tool call."""

from __future__ import annotations

import io
import json
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.ollama import backend as ollama
from cli.agent_runtime import tool_calls_openai_payload


def _turn(arguments: object) -> list[dict[str, object]]:
    call = {"id": "c1", "type": "function"}
    call["function"] = {"name": "web_search", "arguments": arguments}
    return [
        {"role": "user", "content": "quadratic formula"},
        {"role": "assistant", "content": "", "tool_calls": [call]},
        {"role": "tool", "tool_call_id": "c1", "content": "x = ..."},
    ]


def _chat_reply(reply: dict) -> SimpleNamespace:
    """Calls Ollama's chat endpoint with a canned reply; returns the parsed result."""

    def urlopen(request, timeout):
        return io.BytesIO(json.dumps(reply).encode())

    with mock.patch("urllib.request.urlopen", urlopen):
        return ollama.chat_complete_result("m", _turn(""), max_new_tokens=8)


class DoneReasonTests(unittest.TestCase):
    def test_a_reply_cut_off_at_num_predict_reports_length(self) -> None:
        reply = {
            "message": {"role": "assistant", "content": "We need to"},
            "done_reason": "length",
        }
        self.assertEqual(_chat_reply(reply).finish_reason, "length")

    def test_a_cut_off_reply_with_a_call_still_reports_length(self) -> None:
        call = {"function": {"name": "web_search", "arguments": {"query": "x"}}}
        reply = {
            "message": {"role": "assistant", "content": "", "tool_calls": [call]},
            "done_reason": "length",
        }
        self.assertEqual(_chat_reply(reply).finish_reason, "length")

    def test_a_normal_reply_keeps_stop_or_tool_calls(self) -> None:
        plain = {
            "message": {"role": "assistant", "content": "ok"},
            "done_reason": "stop",
        }
        self.assertEqual(_chat_reply(plain).finish_reason, "stop")
        call = {"function": {"name": "web_search", "arguments": {"query": "x"}}}
        tooled = {"message": {"role": "assistant", "content": "", "tool_calls": [call]}}
        self.assertEqual(_chat_reply(tooled).finish_reason, "tool_calls")


class ToolCallArgumentTests(unittest.TestCase):
    def test_the_tool_loops_calls_reach_ollama_as_objects(self) -> None:
        call = SimpleNamespace(id="c1", name="web_search", arguments={"query": "ä"})
        sent: list[dict] = []

        def urlopen(request, timeout):
            sent.append(json.loads(request.data))
            reply = {"message": {"role": "assistant", "content": "x = -b ..."}}
            return io.BytesIO(json.dumps(reply).encode())

        turn = _turn("")
        turn[1]["tool_calls"] = tool_calls_openai_payload([call])
        with mock.patch("urllib.request.urlopen", urlopen):
            result = ollama.chat_complete_result("m", turn, max_new_tokens=8)
        self.assertEqual(result.text, "x = -b ...")
        function = sent[0]["messages"][1]["tool_calls"][0]["function"]
        self.assertEqual(function, {"name": "web_search", "arguments": {"query": "ä"}})
        self.assertIsInstance(turn[1]["tool_calls"][0]["function"]["arguments"], str)

    def test_odd_arguments_still_make_a_request_ollama_accepts(self) -> None:
        for raw, expected in (
            ('{"query": "x"}', {"query": "x"}),
            ({"query": "x"}, {"query": "x"}),
            ("", {}),
            ("not json", {"value": "not json"}),
            ("[1, 2]", {"value": "[1, 2]"}),
        ):
            with self.subTest(raw=raw):
                out = ollama._native_messages(_turn(raw))
                function = out[1]["tool_calls"][0]["function"]
                self.assertEqual(function["arguments"], expected)
                self.assertEqual(out[1]["tool_calls"][0]["id"], "c1")
                self.assertEqual(out[2], _turn(raw)[2])

    def test_messages_without_tool_calls_are_passed_on_unchanged(self) -> None:
        plain = {"role": "assistant", "content": "hello"}
        odd = {"role": "assistant", "content": "", "tool_calls": None}
        self.assertIs(ollama._native_messages([plain])[0], plain)
        self.assertEqual(ollama._native_messages([odd])[0], odd)


if __name__ == "__main__":
    unittest.main()
