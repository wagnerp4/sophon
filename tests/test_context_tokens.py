"""/tokens per-section accounting: counting, tokenizer fallback, and the chat command wiring."""

from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.context_sections import (
    ESTIMATE_METHOD,
    SECTION_NAMES,
    TOKENIZER_METHOD,
    build_report,
    estimate_tokens,
    format_report,
    tokenizer_counter,
)


class _WordTokenizer:
    """Stand-in for an HF tokenizer: one token per whitespace-separated word."""

    def __init__(self) -> None:
        self.calls: list[dict] = []

    def encode(self, text: str, add_special_tokens: bool = True) -> list[str]:
        self.calls.append({"add_special_tokens": add_special_tokens})
        return text.split()


class _PlainTokenizer:
    """Tokenizer whose encode() takes no keyword arguments."""

    def encode(self, text: str) -> list[str]:
        return list(text)


class _BrokenTokenizer:
    def encode(self, text: str, add_special_tokens: bool = True) -> list[str]:
        raise ValueError("bad vocab")


class CountingTests(unittest.TestCase):
    def test_estimate_is_chars_over_four_rounded_up(self) -> None:
        self.assertEqual(estimate_tokens(""), 0)
        self.assertEqual(estimate_tokens("   "), 0)
        self.assertEqual(estimate_tokens("abcd"), 1)
        self.assertEqual(estimate_tokens("abcde"), 2)

    def test_report_lists_every_section_in_order_and_totals_them(self) -> None:
        texts = {"system prompt": "a" * 40, "conversation": "b" * 80}
        report = build_report(texts, window=1000)
        self.assertEqual(tuple(s.name for s in report.sections), SECTION_NAMES)
        self.assertEqual(report.sections[0].tokens, 10)
        self.assertEqual(report.sections[-1].tokens, 20)
        self.assertEqual(report.total, 30)
        self.assertEqual(report.method, ESTIMATE_METHOD)

    def test_tokenizer_counts_replace_the_estimate(self) -> None:
        tokenizer = _WordTokenizer()
        counter = tokenizer_counter(SimpleNamespace(tokenizer=tokenizer))
        report = build_report(
            {"conversation": "one two three"}, window=100, counter=counter
        )
        conversation = report.sections[-1]
        self.assertEqual(conversation.tokens, 3)
        self.assertEqual(report.method, TOKENIZER_METHOD)
        self.assertEqual(tokenizer.calls[0], {"add_special_tokens": False})

    def test_tokenizer_without_keyword_argument_is_still_used(self) -> None:
        counter = tokenizer_counter(_PlainTokenizer())
        self.assertIsNotNone(counter)
        self.assertEqual(counter("abc"), 3)

    def test_processor_without_encode_gives_no_counter(self) -> None:
        self.assertIsNone(tokenizer_counter(None))
        self.assertIsNone(tokenizer_counter(object()))

    def test_failing_tokenizer_falls_back_and_says_so(self) -> None:
        counter = tokenizer_counter(_BrokenTokenizer())
        report = build_report(
            {"system prompt": "abcdefgh"}, window=100, counter=counter
        )
        self.assertEqual(report.sections[0].tokens, 2)
        self.assertIn("tokenizer failed: ValueError", report.method)

    def test_percent_of_window_and_lines_fit_80_columns(self) -> None:
        report = build_report({"tool schemas": "x" * 400}, window=400)
        lines = format_report(report, window_note=" assumed")
        self.assertIn("window 400 assumed", lines[0])
        tool_line = next(line for line in lines if line.startswith("  tool schemas"))
        self.assertIn("25.0%", tool_line)
        total_line = lines[-1]
        self.assertTrue(total_line.startswith("  total"))
        self.assertTrue(all(len(line) <= 80 for line in lines))


@unittest.skipUnless(importlib.util.find_spec("torch"), "cli.chat imports torch")
class ChatTokensCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        from cli import chat

        self.chat = chat
        self.emitted: list[str] = []
        patches = [
            mock.patch.object(chat, "_emit", side_effect=self.emitted.append),
            mock.patch("cli.rules_commands.build_rules_block", return_value=None),
            mock.patch.object(chat, "_build_memory_pack", return_value=None),
            mock.patch.object(chat, "_load_memory_turns", return_value=[]),
            mock.patch.object(chat, "_build_skills_block", return_value=None),
            mock.patch.object(
                chat, "_session_tool_parts", return_value=([], "HINT", None)
            ),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state = chat._SessionState(processor=None, model=None, meta=None)
        self.state.system_text = "SYSTEM"
        self.state.messages = [{"role": "user", "content": "hi"}]

    def _section_tokens(self) -> dict[str, int]:
        out: dict[str, int] = {}
        for line in self.emitted:
            for name in SECTION_NAMES:
                if line.startswith(f"  {name}"):
                    out[name] = int(line[len(f"  {name}") :].split()[0])
        return out

    def test_tokens_prints_each_section_and_the_total(self) -> None:
        self.chat._cmd_tokens(self.state, "")
        tokens = self._section_tokens()
        self.assertEqual(tuple(tokens), SECTION_NAMES)
        # "SYSTEM\n\nHINT" is 12 chars; "hi" is 2 chars.
        self.assertEqual(tokens["system prompt"], 3)
        self.assertEqual(tokens["conversation"], 1)
        self.assertEqual(tokens["tool schemas"], 0)
        total_line = next(line for line in self.emitted if line.startswith("  total"))
        self.assertEqual(int(total_line.split()[1]), sum(tokens.values()))
        self.assertTrue(any("window 32768 assumed" in line for line in self.emitted))

    def test_retrieval_section_uses_the_last_turns_hits(self) -> None:
        from processing.text.retrieval.types import RetrievalResult

        self.state.last_retrieval = RetrievalResult(
            chunks=[{"id": "a.md", "text": "x" * 40}]
        )
        self.chat._cmd_tokens(self.state, "")
        self.assertGreater(self._section_tokens()["retrieval"], 0)

    def test_editor_buffer_has_its_own_row(self) -> None:
        self.chat._session_tool_parts = lambda state: (
            [],
            "HINT",
            "Open buffer:\nx = 2",
        )
        self.chat._cmd_tokens(self.state, "")
        tokens = self._section_tokens()
        # "Open buffer:\nx = 2" is 18 chars; the system prompt no longer carries it.
        self.assertEqual(tokens["editor context"], 5)
        self.assertEqual(tokens["system prompt"], 3)

    def test_tokens_uses_the_loaded_tokenizer_when_there_is_one(self) -> None:
        self.state.processor = SimpleNamespace(tokenizer=_WordTokenizer())
        self.chat._cmd_tokens(self.state, "")
        self.assertTrue(any(TOKENIZER_METHOD in line for line in self.emitted))
        self.assertEqual(self._section_tokens()["conversation"], 1)


if __name__ == "__main__":
    unittest.main()
