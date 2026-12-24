"""Argument parse errors from the OpenAI-compatible and HF tool-call parsers are flagged, not hidden."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.hf.tool_parse import parse_generated_tool_calls
from backend.openai_compat import _parse_tool_calls


class ParserTests(unittest.TestCase):
    def test_openai_arguments_that_do_not_parse_are_flagged(self) -> None:
        message = {
            "tool_calls": [
                {"id": "1", "function": {"name": "a", "arguments": "{bad"}},
                {"id": "2", "function": {"name": "b", "arguments": '{"path": "."}'}},
                {"id": "3", "function": {"name": "c", "arguments": "[1, 2]"}},
                {"id": "4", "function": {"name": "d", "arguments": ""}},
            ]
        }
        calls = _parse_tool_calls(message)
        self.assertIn("invalid JSON", calls[0].parse_error)
        self.assertEqual(calls[0].arguments, {})
        self.assertEqual(
            (calls[1].parse_error, calls[1].arguments), ("", {"path": "."})
        )
        self.assertIn("not a JSON object", calls[2].parse_error)
        self.assertEqual((calls[3].parse_error, calls[3].arguments), ("", {}))

    def test_hf_arguments_that_do_not_parse_are_flagged(self) -> None:
        raw = '<tool_call>{"name": "shell_exec", "arguments": "{oops"}</tool_call>'
        calls = parse_generated_tool_calls(raw, raw)
        self.assertEqual(len(calls), 1)
        self.assertTrue(calls[0].parse_error)
        self.assertEqual(calls[0].arguments, {})
        self.assertEqual(calls[0].name, "shell_exec")

    def test_hf_valid_arguments_are_not_flagged(self) -> None:
        raw = '<tool_call>{"name": "shell_ls", "arguments": {"path": "."}}</tool_call>'
        calls = parse_generated_tool_calls(raw, raw)
        self.assertEqual(
            (calls[0].parse_error, calls[0].arguments), ("", {"path": "."})
        )


if __name__ == "__main__":
    unittest.main()
