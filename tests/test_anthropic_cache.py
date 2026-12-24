"""Anthropic prompt-cache breakpoints in the request, and cache usage read back from the response."""

from __future__ import annotations

import copy
import os
import sys
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.anthropic import backend as anthropic
from backend.energy.gate import estimate_usd
from cli.chat_events import ModelCall

_BREAKPOINT = {"type": "ephemeral"}


def _tool(name: str) -> dict[str, Any]:
    return {
        "type": "function",
        "function": {
            "name": name,
            "description": name,
            "parameters": {"type": "object"},
        },
    }


def _tool_turn_messages() -> list[dict[str, Any]]:
    """system, a user turn, one tool round (assistant tool_use, tool result) and a final user turn."""
    return [
        {"role": "system", "content": "Rules: be brief."},
        {"role": "user", "content": "find the file"},
        {
            "role": "assistant",
            "content": "",
            "tool_calls": [
                {
                    "id": "t1",
                    "type": "function",
                    "function": {"name": "search", "arguments": '{"q": "x"}'},
                }
            ],
        },
        {"role": "tool", "tool_call_id": "t1", "content": "found"},
        {"role": "user", "content": "[retrieval: per-turn hits]\nnow answer"},
    ]


def _usage_reply(**usage: int) -> dict[str, Any]:
    return {
        "content": [{"type": "text", "text": "ok"}],
        "stop_reason": "end_turn",
        "usage": usage,
    }


class _FakeClient:
    """Stands in for the HTTP call: records each request body and returns a scripted reply."""

    def __init__(self, reply: dict[str, Any]) -> None:
        self.reply = reply
        self.bodies: list[dict[str, Any]] = []

    def __call__(self, method: str, url: str, **kwargs: Any) -> dict[str, Any]:
        self.bodies.append(copy.deepcopy(kwargs["body"]))
        return copy.deepcopy(self.reply)


def _breakpoints(body: dict[str, Any]) -> list[str]:
    """Every cache_control location in a request body, as a dotted path."""
    found: list[str] = []
    system = body.get("system")
    if isinstance(system, list):
        for index, block in enumerate(system):
            if "cache_control" in block:
                found.append(f"system[{index}]")
    for index, tool in enumerate(body.get("tools") or []):
        if "cache_control" in tool:
            found.append(f"tools[{index}]")
    for m_index, message in enumerate(body.get("messages") or []):
        content = message.get("content")
        if isinstance(content, list):
            for b_index, block in enumerate(content):
                if "cache_control" in block:
                    found.append(f"messages[{m_index}].content[{b_index}]")
    return found


class RequestShapeTests(unittest.TestCase):
    def _call(
        self, messages: list[dict[str, Any]], tools: list | None, env: str | None = None
    ) -> dict:
        client = _FakeClient(_usage_reply(input_tokens=10, output_tokens=2))
        patched = {"SOPHON_ANTHROPIC_API_KEY": "test-key"}
        if env is not None:
            patched["SOPHON_ANTHROPIC_PROMPT_CACHE"] = env
        with (
            mock.patch.dict(os.environ, patched, clear=False),
            mock.patch.object(anthropic, "_http_json", side_effect=client),
        ):
            if env is None:
                os.environ.pop("SOPHON_ANTHROPIC_PROMPT_CACHE", None)
            anthropic.chat_complete(
                "claude-sonnet-5", messages, max_new_tokens=64, tools=tools
            )
        return client.bodies[0]

    def test_breakpoints_sit_on_tools_system_and_stable_message(self) -> None:
        body = self._call(_tool_turn_messages(), [_tool("search"), _tool("read")])
        self.assertEqual(
            _breakpoints(body),
            ["system[0]", "tools[1]", "messages[2].content[0]"],
        )
        self.assertEqual(body["system"][0]["text"], "Rules: be brief.")
        self.assertEqual(body["system"][0]["cache_control"], _BREAKPOINT)
        self.assertNotIn("cache_control", body["tools"][0])
        # the per-turn final message is plain text and never carries a breakpoint
        self.assertIsInstance(body["messages"][-1]["content"], str)

    def test_never_more_than_four_breakpoints(self) -> None:
        body = self._call(_tool_turn_messages(), [_tool("search")])
        self.assertLessEqual(len(_breakpoints(body)), 4)

    def test_single_user_turn_gets_system_and_tools_only(self) -> None:
        messages = [
            {"role": "system", "content": "Rules."},
            {"role": "user", "content": "hi"},
        ]
        body = self._call(messages, [_tool("search")])
        self.assertEqual(_breakpoints(body), ["system[0]", "tools[0]"])
        self.assertEqual(body["messages"], [{"role": "user", "content": "hi"}])

    def test_breakpoint_on_assistant_tool_use_block_in_a_tool_loop(self) -> None:
        messages = _tool_turn_messages()[
            :4
        ]  # ends with the tool result, the next round follows
        body = self._call(messages, None)
        self.assertEqual(_breakpoints(body), ["system[0]", "messages[1].content[0]"])
        tool_use = body["messages"][1]["content"][-1]
        self.assertEqual(tool_use["type"], "tool_use")
        self.assertEqual(tool_use["cache_control"], _BREAKPOINT)

    def test_no_tools_means_no_tools_key_and_no_tool_breakpoint(self) -> None:
        body = self._call(_tool_turn_messages(), None)
        self.assertNotIn("tools", body)
        self.assertEqual(_breakpoints(body), ["system[0]", "messages[2].content[0]"])

    def test_env_zero_sends_the_plain_request(self) -> None:
        body = self._call(_tool_turn_messages(), [_tool("search")], env="0")
        self.assertEqual(body["system"], "Rules: be brief.")
        self.assertEqual(_breakpoints(body), [])

    def test_env_off_values_disable_the_breakpoints(self) -> None:
        for value in ("false", "no", "OFF"):
            with self.subTest(value=value):
                body = self._call(_tool_turn_messages(), [_tool("search")], env=value)
                self.assertEqual(_breakpoints(body), [])

    def test_apply_prompt_cache_does_not_mutate_its_inputs(self) -> None:
        messages = _tool_turn_messages()
        converted = [_tool("search")]
        _, anth_messages = anthropic.openai_messages_to_anthropic(messages)
        before = copy.deepcopy(anth_messages)
        system, tools, marked = anthropic.apply_prompt_cache(
            "Rules.", converted, anth_messages
        )
        self.assertEqual(anth_messages, before)
        self.assertNotIn("cache_control", converted[0])
        self.assertIsInstance(system, list)
        self.assertIsNotNone(tools)
        self.assertIn("cache_control", marked[-2]["content"][-1])

    def test_empty_system_and_tools_get_no_breakpoint(self) -> None:
        system, tools, marked = anthropic.apply_prompt_cache(
            "", None, [{"role": "user", "content": "x"}]
        )
        self.assertEqual(system, "")
        self.assertIsNone(tools)
        self.assertEqual(marked, [{"role": "user", "content": "x"}])

    def test_prompt_cache_enabled_reads_the_env_flag(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SOPHON_ANTHROPIC_PROMPT_CACHE", None)
            self.assertTrue(anthropic.prompt_cache_enabled())
            os.environ["SOPHON_ANTHROPIC_PROMPT_CACHE"] = "0"
            self.assertFalse(anthropic.prompt_cache_enabled())


class UsageParsingTests(unittest.TestCase):
    def test_cache_read_and_write_are_split_out_and_counted_in_the_prompt(self) -> None:
        result = anthropic._parse_anthropic_response(
            _usage_reply(
                input_tokens=100,
                output_tokens=7,
                cache_read_input_tokens=2000,
                cache_creation_input_tokens=500,
            )
        )
        self.assertEqual(result.prompt_tokens, 2600)
        self.assertEqual(result.cached_tokens, 2000)
        self.assertEqual(result.cache_write_tokens, 500)
        self.assertEqual(result.completion_tokens, 7)

    def test_absent_cache_counters_leave_the_prompt_as_input_tokens(self) -> None:
        result = anthropic._parse_anthropic_response(
            _usage_reply(input_tokens=40, output_tokens=3)
        )
        self.assertEqual(result.prompt_tokens, 40)
        self.assertIsNone(result.cached_tokens)
        self.assertIsNone(result.cache_write_tokens)

    def test_non_integer_counters_are_ignored(self) -> None:
        result = anthropic._parse_anthropic_response(
            _usage_reply(input_tokens=40, output_tokens=3, cache_read_input_tokens=True)
        )
        self.assertIsNone(result.cached_tokens)
        self.assertEqual(result.prompt_tokens, 40)

    def test_chat_complete_returns_the_parsed_cache_usage(self) -> None:
        client = _FakeClient(
            _usage_reply(
                input_tokens=5, output_tokens=1, cache_creation_input_tokens=900
            )
        )
        with (
            mock.patch.dict(os.environ, {"SOPHON_ANTHROPIC_API_KEY": "k"}),
            mock.patch.object(anthropic, "_http_json", side_effect=client),
        ):
            result = anthropic.chat_complete(
                "claude-sonnet-5", _tool_turn_messages(), max_new_tokens=8
            )
        self.assertEqual(result.cache_write_tokens, 900)
        self.assertEqual(result.prompt_tokens, 905)


class CostAndEventTests(unittest.TestCase):
    def test_cache_reads_bill_at_a_tenth_and_writes_at_one_and_a_quarter(self) -> None:
        # claude-sonnet-4-5 base input is $3.00 per million tokens; output $15.00.
        plain, _ = estimate_usd("anthropic", "claude-sonnet-4-5", 1_000_000, 0)
        split, _ = estimate_usd(
            "anthropic",
            "claude-sonnet-4-5",
            1_000_000,
            0,
            cache_read_tokens=600_000,
            cache_write_tokens=100_000,
        )
        self.assertAlmostEqual(plain, 3.00)
        # 300k uncached at $3, 600k read at $0.30, 100k written at $3.75
        self.assertAlmostEqual(split, 0.9 + 0.18 + 0.375)

    def test_cache_split_is_ignored_for_other_providers(self) -> None:
        plain, _ = estimate_usd("openai", "gpt-4o", 1_000, 0)
        split, _ = estimate_usd("openai", "gpt-4o", 1_000, 0, cache_read_tokens=500)
        self.assertEqual(plain, split)

    def test_model_call_records_cache_write_tokens_from_the_result(self) -> None:
        call = ModelCall()
        call.record(
            _FakeResult(prompt_tokens=2600, cached_tokens=2000, cache_write_tokens=500)
        )
        self.assertEqual(call.cached_tokens, 2000)
        self.assertEqual(call.cache_write_tokens, 500)

    def test_model_call_without_cache_fields_leaves_them_none(self) -> None:
        call = ModelCall()
        call.record(_FakeResult(prompt_tokens=10))
        self.assertIsNone(call.cache_write_tokens)


class _FakeResult:
    def __init__(self, **fields: Any) -> None:
        self.text = "ok"
        self.prompt_tokens = fields.get("prompt_tokens")
        self.completion_tokens = None
        self.cached_tokens = fields.get("cached_tokens")
        self.cache_write_tokens = fields.get("cache_write_tokens")
        self.finish_reason = "stop"
        self.tool_calls: list[Any] = []


if __name__ == "__main__":
    unittest.main()
