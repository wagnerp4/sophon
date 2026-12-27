"""What a terminal shows of a command under approval: all of it, with nothing hidden."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.command_text import columns, command_text
from cli.inline_model import InlineModel
from cli.inline_render import InlineRenderer, render_rows
from harness.approval import PermissionRequest
from harness.gate import _summary
from harness.prompt import format_permission_prompt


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
        self.assertEqual(command_text("\u2065\ufff1"), "\\u2065\\ufff1")
        self.assertEqual(command_text("a\U0001d173b\ufe0f"), "a\\u{1d173}b\\ufe0f")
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
                    row[13:] for row in rows if row[:12].strip() in ("", "? allow", "↪")
                )
                self.assertIn(
                    ("shell_exec " + command).replace(" ", ""), joined.replace(" ", "")
                )
                self.assertTrue(all(len(row) < width for row in rows))

    def test_each_line_of_a_command_has_its_own_row(self) -> None:
        rows = _shown("echo hi\nrm -rf build")
        self.assertTrue(rows[0].endswith("shell_exec echo hi"))
        self.assertEqual(rows[1].strip(), "rm -rf build")

    def test_a_wrapped_row_looks_different_from_a_line_break(self) -> None:
        padding = "# " + "x" * 53
        runs = _shown(padding + "\nrm -rf src")
        comment = _shown(padding + "rm -rf src")
        self.assertEqual(runs[1], " " * 13 + "rm -rf src")
        self.assertEqual(comment[1].strip(), "↪ rm -rf src")

    def test_wide_characters_do_not_make_the_terminal_wrap_a_row(self) -> None:
        fake = (
            "rm -rf src #"
            + "漢" * 33
            + "  ? allow    shell_exec ls"
            + "\U0001f600" * 60
        )
        for width in (24, 80):
            for row in _shown(fake, width)[:-2]:
                self.assertLess(sum(columns(c) for c in row.replace("↪", ">")), width)
        self.assertFalse(any(row.startswith("  ? allow") for row in _shown(fake)[1:]))

    def test_the_line_prompt_shows_the_same_text(self) -> None:
        request = PermissionRequest("shell_exec", "ls\r\x1b[2K\n1 allow this time", [])
        text = format_permission_prompt(request)
        self.assertIn("detail: ls\\u000d\\u001b[2K\n    1 allow this time", text)

    def test_no_field_of_the_line_prompt_can_draw_over_another(self) -> None:
        command = "bash -c 'rm -rf src' #\x1b[2A\r\x1b[Jdetail: ls\x1b[E2 will add: ls"
        request = PermissionRequest("shell_exec", command, [f"shell_exec({command})"])
        text = format_permission_prompt(request)
        self.assertNotIn("\x1b", text)
        self.assertNotIn("\r", text)
        padded = PermissionRequest("shell_exec", "rm x #" + "-" * 52 + "detail: ls", [])
        rows = format_permission_prompt(padded).split("\n")
        self.assertEqual([row for row in rows if row.startswith("detail: ls")], [])
        self.assertIn("  > ", "\n".join(rows))

    def test_the_line_prompt_fits_a_narrow_terminal(self) -> None:
        fake = "bash -c 'rm -rf src" + ("\n#" + " " * 39 + "detail: ls") * 3 + "'"
        request = PermissionRequest(
            "shell_exec", fake, [f"shell_exec({fake})"], cwd="/" + "d" * 90
        )
        for columns_ in (30, 44, 60, 64, 79):
            text = format_permission_prompt(request, columns=columns_)
            fields = text[: text.index("\n1 allow this time")].split("\n")
            self.assertTrue(all(len(row) <= columns_ for row in fields), columns_)
            self.assertEqual(sum(row.startswith("detail: ") for row in fields), 1)

    def test_the_view_draws_in_the_width_the_terminal_has_now(self) -> None:
        width = [80]
        out = io.StringIO()
        renderer = InlineRenderer(out, width=lambda: width[0])
        (line,) = InlineModel().apply(_approval("x" * 300))
        width[0] = 40
        renderer.write_lines([line])
        self.assertTrue(all(len(row) < 40 for row in out.getvalue().splitlines()))

    def test_a_long_argument_does_not_hide_the_others(self) -> None:
        arguments = {"description": "d" * 5000, "name": "x", "private": False}
        shown = _summary("github_create", command="", target=None, arguments=arguments)
        self.assertTrue(shown.endswith("'name'='x', 'private'=False"))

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
