"""What a terminal shows of a command under approval: all of it, with nothing hidden."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.command_text import command_text
from cli.inline_model import InlineModel
from cli.inline_render import InlineRenderer, render_rows


def _approval(summary: str, **data: object) -> dict[str, object]:
    body = {"tool": "shell_exec", "summary": summary, "reason": "ask rule", **data}
    return {
        "type": "approval.request",
        "span_id": "a",
        "ts": "2026-12-27T10:00:00+00:00",
        "data": body,
    }


def _shown(summary: str, width: int = 80, **data: object) -> list[str]:
    (line,) = InlineModel().apply(_approval(summary, **data))
    return [
        "".join(text for text, _ in row)
        for row in render_rows(line, unicode=True, width=width)
    ]


class CommandTextTests(unittest.TestCase):
    def test_hidden_characters_are_written_out(self) -> None:
        self.assertEqual(
            command_text("a\u202eb\x1b[2K\rc\td"), "a\\u202eb\\u001b[2K\\u000dc\\u0009d"
        )
        self.assertEqual(
            command_text("ls caf\u00e9 | wc -l\npwd"), "ls caf\u00e9 | wc -l\npwd"
        )

    def test_blank_stretches_are_named(self) -> None:
        self.assertEqual(
            command_text("ls" + " " * 300 + "; rm x"),
            "ls [300 blank characters] ; rm x",
        )
        self.assertEqual(
            command_text("ls" + "\n" * 50 + "rm x"), "ls\n[49 blank lines]\nrm x"
        )
        self.assertEqual(command_text("a\n\n\nb"), "a\n\n\nb")


class ApprovalLineTests(unittest.TestCase):
    def test_a_command_longer_than_the_row_is_shown_to_its_end(self) -> None:
        command = "echo " + "a" * 200 + " && rm -rf build"
        for width in (24, 80):
            with self.subTest(width=width):
                rows = _shown(command, width)
                joined = "".join(
                    row[13:] for row in rows if row[:12].strip() in ("", "? allow")
                )
                self.assertIn(
                    ("shell_exec " + command).replace(" ", ""), joined.replace(" ", "")
                )
                self.assertTrue(all(len(row) < width for row in rows))

    def test_each_line_of_a_command_has_its_own_row(self) -> None:
        rows = _shown("echo hi\nrm -rf build")
        self.assertTrue(rows[0].endswith("shell_exec echo hi"))
        self.assertEqual(rows[1].strip(), "rm -rf build")

    def test_a_command_cannot_write_escape_codes_to_the_terminal(self) -> None:
        out = io.StringIO()
        (line,) = InlineModel().apply(_approval("rm -rf x\r\x1b[2Kls"))
        InlineRenderer(out, width=80).write_lines([line])
        self.assertNotIn("\x1b", out.getvalue())
        self.assertNotIn("\r", out.getvalue())
        self.assertIn("rm -rf x", out.getvalue())

    def test_a_cut_command_offers_only_no(self) -> None:
        text = "\n".join(_shown("echo a", summary_cut=True, persist_offered=True))
        self.assertIn("[3] no", text)
        self.assertNotIn("[1]", text)
        self.assertNotIn("[2]", text)


if __name__ == "__main__":
    unittest.main()
