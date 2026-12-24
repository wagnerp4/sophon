"""Tool calls written into reply text: which shapes are read, what is refused, and the route switch."""

from __future__ import annotations

import os
import random
import sys
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend import openai_compat
from backend.text_tool_calls import (
    parse_text_tool_calls,
    text_tool_calls_enabled,
    unread_call_marker,
)
from cli.chat_events import ModelCall

# The reply Nemotron-3-Nano 4B gave in the financial-document-processor trial (#81 report, failure
# mode 2). Its tool-call block is malformed: a closing </parameter> with no opening tag and no
# function name. Nothing in it names a call, so it must stay text and dispatch nothing.
NEMOTRON_MALFORMED_REPLY = (
    "Now I need to move files. Let's move all PDFs to invoices and JPG to other. But need to check "
    "if any PDF is not invoice. Let's check other PDFs.\n\nCheck dx0AWchV01ZJ.pdf\n</parameter>\n"
    "</function>\n</tool_call>"
)

TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "shell_read",
            "description": "Read a file.",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "shell_run",
            "description": "Run a command.",
            "parameters": {
                "type": "object",
                "properties": {
                    "command": {"type": "string"},
                    "timeout_s": {"type": "integer"},
                    "check": {"type": "boolean"},
                },
                "required": ["command"],
            },
        },
    },
]


class MalformedSampleTests(unittest.TestCase):
    def test_nemotron_malformed_block_is_left_as_text(self) -> None:
        read = parse_text_tool_calls(NEMOTRON_MALFORMED_REPLY, TOOLS)
        self.assertEqual(read.calls, [])
        self.assertEqual(read.text, NEMOTRON_MALFORMED_REPLY)


class ShapeTests(unittest.TestCase):
    def test_hermes_json_tag_with_object_arguments(self) -> None:
        reply = 'I will read it.\n<tool_call>\n{"name": "shell_read", "arguments": {"path": "a.txt"}}\n</tool_call>'
        read = parse_text_tool_calls(reply, TOOLS)
        self.assertEqual([c.name for c in read.calls], ["shell_read"])
        self.assertEqual(read.calls[0].arguments, {"path": "a.txt"})
        self.assertEqual(read.calls[0].parse_error, "")
        self.assertEqual(read.calls[0].source, "text")
        self.assertEqual(read.text, "I will read it.")

    def test_hermes_json_tag_with_string_arguments(self) -> None:
        reply = '<tool_call>{"name": "shell_read", "arguments": "{\\"path\\": \\"b.txt\\"}"}</tool_call>'
        read = parse_text_tool_calls(reply, TOOLS)
        self.assertEqual(read.calls[0].arguments, {"path": "b.txt"})
        self.assertEqual(read.text, "")

    def test_function_parameter_xml_with_typed_values(self) -> None:
        reply = (
            "<tool_call>\n<function=shell_run>\n<parameter=command>\nls -la\n</parameter>\n"
            "<parameter=timeout_s>\n30\n</parameter>\n<parameter=check>\ntrue\n</parameter>\n"
            "</function>\n</tool_call>"
        )
        read = parse_text_tool_calls(reply, TOOLS)
        self.assertEqual(len(read.calls), 1)
        self.assertEqual(read.calls[0].name, "shell_run")
        self.assertEqual(
            read.calls[0].arguments,
            {"command": "ls -la", "timeout_s": 30, "check": True},
        )
        self.assertEqual(read.calls[0].parse_error, "")

    def test_bare_function_block_without_tag_is_read(self) -> None:
        reply = "<function=shell_read>\n<parameter=path>\nnotes.md\n</parameter>\n</function>"
        read = parse_text_tool_calls(reply, TOOLS)
        self.assertEqual(read.calls[0].arguments, {"path": "notes.md"})

    def test_fenced_json_is_read_only_when_it_is_the_whole_reply(self) -> None:
        whole = '```json\n{"name": "shell_read", "arguments": {"path": "c.txt"}}\n```'
        self.assertEqual(
            parse_text_tool_calls(whole, TOOLS).calls[0].arguments, {"path": "c.txt"}
        )
        in_prose = 'Example call:\n```json\n{"name": "shell_read", "arguments": {"path": "c.txt"}}\n```\nDone.'
        read = parse_text_tool_calls(in_prose, TOOLS)
        self.assertEqual(read.calls, [])
        self.assertEqual(read.text, in_prose)

    def test_two_calls_in_one_reply_keep_their_order(self) -> None:
        reply = (
            '<tool_call>{"name": "shell_read", "arguments": {"path": "1"}}</tool_call>\n'
            '<tool_call>{"name": "shell_read", "arguments": {"path": "2"}}</tool_call>'
        )
        read = parse_text_tool_calls(reply, TOOLS)
        self.assertEqual([c.arguments["path"] for c in read.calls], ["1", "2"])


class RefusalTests(unittest.TestCase):
    def test_unknown_tool_name_is_not_a_call(self) -> None:
        reply = '<tool_call>{"name": "rm_everything", "arguments": {}}</tool_call>'
        read = parse_text_tool_calls(reply, TOOLS)
        self.assertEqual(read.calls, [])
        self.assertEqual(read.text, reply)

    def test_no_tools_offered_changes_nothing(self) -> None:
        reply = (
            '<tool_call>{"name": "shell_read", "arguments": {"path": "x"}}</tool_call>'
        )
        self.assertEqual(parse_text_tool_calls(reply, []).calls, [])
        self.assertEqual(parse_text_tool_calls(reply, None).text, reply)

    def test_missing_required_argument_is_an_error_not_a_run(self) -> None:
        reply = '<tool_call>{"name": "shell_read", "arguments": {}}</tool_call>'
        read = parse_text_tool_calls(reply, TOOLS)
        self.assertEqual(len(read.calls), 1)
        self.assertIn("missing required argument 'path'", read.calls[0].parse_error)
        self.assertEqual(read.calls[0].arguments, {})

    def test_invalid_json_arguments_are_an_error_not_a_run(self) -> None:
        reply = '<tool_call>{"name": "shell_read", "arguments": "{path: x"}</tool_call>'
        read = parse_text_tool_calls(reply, TOOLS)
        self.assertEqual(len(read.calls), 1)
        self.assertIn("invalid JSON", read.calls[0].parse_error)

    def test_wrong_type_is_an_error_not_a_run(self) -> None:
        reply = (
            "<function=shell_run>\n<parameter=command>\nls\n</parameter>\n"
            "<parameter=timeout_s>\nsoon\n</parameter>\n</function>"
        )
        read = parse_text_tool_calls(reply, TOOLS)
        self.assertEqual(len(read.calls), 1)
        self.assertIn("'timeout_s' must be integer", read.calls[0].parse_error)

    def test_boolean_is_not_an_integer(self) -> None:
        reply = '<tool_call>{"name": "shell_run", "arguments": {"command": "ls", "timeout_s": true}}</tool_call>'
        read = parse_text_tool_calls(reply, TOOLS)
        self.assertIn("must be integer, not boolean", read.calls[0].parse_error)

    def test_broken_json_in_tag_stays_text(self) -> None:
        reply = '<tool_call>{"name": "shell_read", "arguments": </tool_call>'
        read = parse_text_tool_calls(reply, TOOLS)
        self.assertEqual(read.calls, [])
        self.assertEqual(read.text, reply)


class RouteSwitchTests(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = {k: v for k, v in os.environ.items() if "TEXT_TOOL_CALLS" in k}
        for key in self._saved:
            del os.environ[key]

    def tearDown(self) -> None:
        for key in [k for k in os.environ if "TEXT_TOOL_CALLS" in k]:
            del os.environ[key]
        os.environ.update(self._saved)

    def test_local_routes_default_on_and_cloud_routes_off(self) -> None:
        self.assertTrue(text_tool_calls_enabled("lmstudio"))
        self.assertTrue(text_tool_calls_enabled("hf"))
        self.assertFalse(text_tool_calls_enabled("openai"))
        self.assertFalse(text_tool_calls_enabled("google"))

    def test_route_variable_overrides_the_default(self) -> None:
        os.environ["SOPHON_LMSTUDIO_TEXT_TOOL_CALLS"] = "off"
        self.assertFalse(text_tool_calls_enabled("lmstudio"))
        os.environ["SOPHON_OPENAI_TEXT_TOOL_CALLS"] = "on"
        self.assertTrue(text_tool_calls_enabled("openai"))

    def test_global_variable_applies_to_every_route(self) -> None:
        os.environ["SOPHON_TEXT_TOOL_CALLS"] = "off"
        self.assertFalse(text_tool_calls_enabled("lmstudio"))
        os.environ["SOPHON_TEXT_TOOL_CALLS"] = "on"
        self.assertTrue(text_tool_calls_enabled("openai"))

    def test_unknown_value_is_refused_not_guessed(self) -> None:
        os.environ["SOPHON_TEXT_TOOL_CALLS"] = "maybe"
        with self.assertRaises(ValueError):
            text_tool_calls_enabled("lmstudio")


class ChatCompletionsTests(unittest.TestCase):
    """The OpenAI-compatible path with the HTTP call replaced by a canned response."""

    def _reply(self, message: dict) -> dict:
        return {"choices": [{"message": message, "finish_reason": "stop"}]}

    def _run(
        self, message: dict, *, text_tool_calls: bool
    ) -> openai_compat.ChatCompletionResult:
        with mock.patch.object(
            openai_compat, "_http_json", return_value=self._reply(message)
        ):
            return openai_compat.chat_completions(
                "http://127.0.0.1:1234/v1",
                model="nemotron",
                messages=[{"role": "user", "content": "read a.txt"}],
                max_tokens=64,
                tools=TOOLS,
                text_tool_calls=text_tool_calls,
            )

    def test_text_call_is_read_when_the_route_allows_it(self) -> None:
        message = {
            "role": "assistant",
            "content": '<tool_call>{"name": "shell_read", "arguments": {"path": "a.txt"}}</tool_call>',
        }
        result = self._run(message, text_tool_calls=True)
        self.assertEqual(len(result.tool_calls), 1)
        self.assertEqual(result.tool_calls[0].source, "text")
        self.assertEqual(result.text, "")

    def test_text_call_is_left_alone_when_the_route_does_not(self) -> None:
        content = '<tool_call>{"name": "shell_read", "arguments": {"path": "a.txt"}}</tool_call>'
        result = self._run(
            {"role": "assistant", "content": content}, text_tool_calls=False
        )
        self.assertEqual(result.tool_calls, [])
        self.assertEqual(result.text, content)

    def test_structured_calls_win_over_text(self) -> None:
        message = {
            "role": "assistant",
            "content": '<tool_call>{"name": "shell_read", "arguments": {"path": "text.txt"}}</tool_call>',
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {
                        "name": "shell_read",
                        "arguments": '{"path": "structured.txt"}',
                    },
                }
            ],
        }
        result = self._run(message, text_tool_calls=True)
        self.assertEqual([c.source for c in result.tool_calls], ["structured"])
        self.assertEqual(result.tool_calls[0].arguments, {"path": "structured.txt"})

    def test_malformed_sample_gets_no_call_and_keeps_its_text(self) -> None:
        result = self._run(
            {"role": "assistant", "content": NEMOTRON_MALFORMED_REPLY},
            text_tool_calls=True,
        )
        self.assertEqual(result.tool_calls, [])
        self.assertEqual(result.text, NEMOTRON_MALFORMED_REPLY)


class UnreadMarkerTests(unittest.TestCase):
    """A reply that shows a call marker but reads no call is flagged, so the loop asks again."""

    def _read(self, reply: str, *, text_tool_calls: bool = True, tools=TOOLS):
        with mock.patch.object(
            openai_compat,
            "_http_json",
            return_value={
                "choices": [
                    {"message": {"role": "assistant", "content": reply}, "finish_reason": "stop"}
                ]
            },
        ):
            return openai_compat.chat_completions(
                "http://127.0.0.1:1234/v1",
                model="nemotron-4b",
                messages=[{"role": "user", "content": "move the files"}],
                max_tokens=64,
                tools=tools,
                text_tool_calls=text_tool_calls,
            )

    def test_financial_document_reply_is_flagged_and_keeps_its_text(self) -> None:
        result = self._read(NEMOTRON_MALFORMED_REPLY)
        self.assertEqual(result.tool_calls, [])
        self.assertEqual(result.malformed_call, "</tool_call>")
        self.assertEqual(result.text, NEMOTRON_MALFORMED_REPLY)

    def test_unclosed_function_block_is_flagged(self) -> None:
        result = self._read("<function=shell_read>\n<parameter=path>\na.txt")
        self.assertEqual(result.tool_calls, [])
        self.assertEqual(result.malformed_call, "<function=")

    def test_a_read_call_is_not_flagged(self) -> None:
        result = self._read(
            '<tool_call>{"name": "shell_read", "arguments": {"path": "a.txt"}}</tool_call>'
        )
        self.assertEqual(len(result.tool_calls), 1)
        self.assertEqual(result.malformed_call, "")

    def test_a_structured_call_is_not_flagged(self) -> None:
        message = {
            "role": "assistant",
            "content": NEMOTRON_MALFORMED_REPLY,
            "tool_calls": [
                {
                    "id": "c1",
                    "type": "function",
                    "function": {"name": "shell_read", "arguments": '{"path": "a.txt"}'},
                }
            ],
        }
        with mock.patch.object(
            openai_compat,
            "_http_json",
            return_value={"choices": [{"message": message, "finish_reason": "tool_calls"}]},
        ):
            result = openai_compat.chat_completions(
                "http://127.0.0.1:1234/v1",
                model="nemotron-4b",
                messages=[{"role": "user", "content": "go"}],
                max_tokens=64,
                tools=TOOLS,
                text_tool_calls=True,
            )
        self.assertEqual(result.malformed_call, "")

    def test_plain_prose_is_not_flagged(self) -> None:
        self.assertEqual(self._read("The files are moved.").malformed_call, "")

    def test_an_answer_that_shows_the_format_in_a_code_fence_is_not_flagged(self) -> None:
        reply = "The parser reads this shape:\n```\n<tool_call>{...}</tool_call>\n```\nDone."
        self.assertEqual(self._read(reply).malformed_call, "")

    def test_no_flag_when_the_route_reads_no_text_calls(self) -> None:
        result = self._read(NEMOTRON_MALFORMED_REPLY, text_tool_calls=False)
        self.assertEqual(result.malformed_call, "")

    def test_no_flag_when_no_tools_are_offered(self) -> None:
        self.assertEqual(self._read(NEMOTRON_MALFORMED_REPLY, tools=None).malformed_call, "")
        self.assertEqual(unread_call_marker(NEMOTRON_MALFORMED_REPLY, []), "")


class EventPathTests(unittest.TestCase):
    def test_model_call_records_which_path_made_the_calls(self) -> None:
        from backend.openai_compat import ChatCompletionResult, ToolCall

        text_call = ToolCall(id="t", name="shell_read", arguments={}, source="text")
        structured = ToolCall(id="s", name="shell_read", arguments={})

        call = ModelCall()
        call.record(ChatCompletionResult(text="", tool_calls=[text_call]))
        self.assertEqual(call.tool_call_path, "text")
        self.assertEqual(call.tool_calls, 1)

        call = ModelCall()
        call.record(ChatCompletionResult(text="", tool_calls=[structured]))
        self.assertEqual(call.tool_call_path, "structured")

        call = ModelCall()
        call.record(ChatCompletionResult(text="hello"))
        self.assertIsNone(call.tool_call_path)


class NoCrashTests(unittest.TestCase):
    """Model output is untrusted: random and mutated replies must parse without raising."""

    def test_random_and_mutated_replies_never_raise(self) -> None:
        seeds = [
            NEMOTRON_MALFORMED_REPLY,
            '<tool_call>{"name": "shell_read", "arguments": {"path": "a"}}</tool_call>',
            "<function=shell_run>\n<parameter=command>\nls\n</parameter>\n</function>",
            '```json\n{"name": "shell_read", "arguments": {"path": "a"}}\n```',
        ]
        alphabet = (
            "<>/{}[]\"'`\\=:,\n \tabcnameargumentsparameterfunction_tool_call0123456789"
        )
        rng = random.Random(81)
        for i in range(10_000):
            base = rng.choice(seeds)
            chars = list(base)
            for _ in range(rng.randint(0, 6)):
                op = rng.random()
                pos = rng.randint(0, len(chars))
                if op < 0.4 and chars:
                    del chars[min(pos, len(chars) - 1)]
                elif op < 0.8:
                    chars.insert(pos, rng.choice(alphabet))
                else:
                    chars = list(base[: rng.randint(0, len(base))])
            text = "".join(chars)
            read = parse_text_tool_calls(
                text, TOOLS
            )  # an escaping exception fails the test
            self.assertIsInstance(read.text, str, msg=f"input {i}: {text!r}")


if __name__ == "__main__":
    unittest.main()
