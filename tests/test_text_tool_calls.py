"""Tool calls written into reply text: which shapes are read, what is refused, and the route switch."""

from __future__ import annotations

import random
import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.text_tool_calls import parse_text_tool_calls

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
