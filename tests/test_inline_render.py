"""The inline renderer: colour levels, NO_COLOR, ASCII fallback, width and the live block."""

from __future__ import annotations

import io
import re
import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.inline_lines import Line
from cli.inline_render import (
    LEVEL_16,
    LEVEL_256,
    LEVEL_NONE,
    LEVEL_TRUECOLOR,
    InlineRenderer,
    detect_color_level,
    paint,
    render_rows,
    sgr,
    unicode_ok,
)

_ANSI = re.compile(r"\x1b\[[0-9;]*[A-Za-z]")


def _text(rows: list[list[tuple[str, str]]]) -> list[str]:
    return ["".join(segment for segment, _tone in row) for row in rows]


class ColorLevelTests(unittest.TestCase):
    def test_no_color_wins_over_everything(self) -> None:
        env = {"NO_COLOR": "1", "COLORTERM": "truecolor", "TERM": "xterm-256color"}
        self.assertEqual(detect_color_level(env, is_tty=True), LEVEL_NONE)

    def test_a_pipe_gets_no_colour(self) -> None:
        self.assertEqual(
            detect_color_level({"COLORTERM": "truecolor"}, is_tty=False), LEVEL_NONE
        )

    def test_dumb_terminals_get_no_colour(self) -> None:
        self.assertEqual(detect_color_level({"TERM": "dumb"}, is_tty=True), LEVEL_NONE)

    def test_truecolor_from_colorterm_or_windows_terminal(self) -> None:
        self.assertEqual(
            detect_color_level({"COLORTERM": "24bit"}, is_tty=True), LEVEL_TRUECOLOR
        )
        self.assertEqual(
            detect_color_level({"WT_SESSION": "abc"}, is_tty=True), LEVEL_TRUECOLOR
        )

    def test_256_colours_and_the_basic_fallback(self) -> None:
        self.assertEqual(
            detect_color_level({"TERM": "xterm-256color"}, is_tty=True), LEVEL_256
        )
        self.assertEqual(detect_color_level({"TERM": "xterm"}, is_tty=True), LEVEL_16)
        self.assertEqual(detect_color_level({}, is_tty=True), LEVEL_16)

    def test_utf8_encodings_are_recognised_and_others_are_not(self) -> None:
        for encoding in ("utf-8", "UTF8", "utf_8", "utf-8-sig"):
            with self.subTest(encoding=encoding):
                self.assertTrue(unicode_ok(encoding))
        for encoding in ("cp1252", "ascii", "cp437", "", None):
            with self.subTest(encoding=encoding):
                self.assertFalse(unicode_ok(encoding))


class SgrTests(unittest.TestCase):
    def test_the_design_colours_at_each_level(self) -> None:
        self.assertEqual(
            sgr("running", LEVEL_TRUECOLOR), "\x1b[38;2;107;160;255m"
        )  # #6ba0ff
        self.assertEqual(
            sgr("attention", LEVEL_TRUECOLOR), "\x1b[38;2;240;163;94m"
        )  # #f0a35e
        self.assertEqual(sgr("running", LEVEL_256), "\x1b[38;5;111m")
        self.assertEqual(sgr("attention", LEVEL_16), "\x1b[33m")
        self.assertEqual(sgr("done", LEVEL_16), "\x1b[96m")

    def test_no_colour_and_plain_tone_give_no_escape(self) -> None:
        self.assertEqual(sgr("running", LEVEL_NONE), "")
        self.assertEqual(sgr("plain", LEVEL_TRUECOLOR), "")

    def test_no_colour_paints_plain_text_only(self) -> None:
        rows = [[("✓ read     ", "done"), ("a.py", "plain"), ("  0.2s", "secondary")]]
        self.assertEqual(paint(rows[0], LEVEL_NONE), "✓ read     a.py  0.2s")
        self.assertNotIn("\x1b", paint(rows[0], LEVEL_NONE))

    def test_colour_resets_after_each_segment(self) -> None:
        painted = paint([("x", "attention"), ("y", "plain")], LEVEL_16)
        self.assertEqual(painted, "\x1b[33mx\x1b[0my")


class RowTests(unittest.TestCase):
    def test_a_done_row_has_glyph_word_subject_and_meta(self) -> None:
        line = Line(
            glyph="done",
            word="read",
            text="src/eval/agent/tools.py",
            meta="0.2s",
            tone="done",
        )
        rows = render_rows(line, unicode=True, width=80)
        text = _text(rows)[0]
        self.assertEqual(text[:2], "  ")
        self.assertIn("✓ read     src/eval/agent/tools.py", text)
        self.assertTrue(text.endswith("0.2s"))
        self.assertLessEqual(len(text), 79)

    def test_failed_and_refused_differ_by_glyph_and_word(self) -> None:
        failed = _text(
            render_rows(
                Line(glyph="failed", word="failed", text="pytest"), unicode=True
            )
        )[0]
        refused = _text(
            render_rows(
                Line(glyph="refused", word="refused", text="touch notes.txt"),
                unicode=True,
            )
        )[0]
        self.assertIn("✗ failed", failed)
        self.assertIn("! refused", refused)
        self.assertNotEqual(failed.split()[0], refused.split()[0])

    def test_the_ascii_fallback_uses_the_second_glyph_column(self) -> None:
        rows = _text(
            render_rows(
                Line(glyph="running", word="run", text="uv run pytest"), unicode=False
            )
        )
        self.assertTrue(rows[0].lstrip().startswith("* run"))
        self.assertNotIn("●", rows[0])
        for detail in _text(
            render_rows(
                Line(glyph="done", word="run", text="x", details=("out",), tone="done"),
                unicode=False,
            )
        ):
            self.assertNotIn("│", detail)
            self.assertNotIn("…", detail)

    def test_details_and_the_tail_hang_under_the_line_with_tree_glyphs(self) -> None:
        line = Line(
            glyph="failed",
            word="failed",
            text="run uv run pytest",
            meta="12.4s",
            tone="attention",
            details=(
                "tests/test_write_policy.py ......F.",
                "FAILED test_symlink_escape",
            ),
            tail="exit 1",
        )
        text = _text(render_rows(line, unicode=True))
        self.assertEqual(text[1], "    │ tests/test_write_policy.py ......F.")
        self.assertEqual(text[2], "    │ FAILED test_symlink_escape")
        self.assertEqual(text[3], "    └ exit 1")

    def test_a_non_tree_detail_is_indented_without_glyphs(self) -> None:
        line = Line(
            glyph="ask",
            word="allow",
            text="git commit",
            tone="attention",
            details=("stays in the project",),
            tree=False,
        )
        self.assertEqual(
            _text(render_rows(line, unicode=True))[1], "    stays in the project"
        )

    def test_long_text_is_cut_with_an_ellipsis_and_fits_the_width(self) -> None:
        line = Line(glyph="done", word="run", text="x" * 200, meta="1.0s", tone="done")
        for row in render_rows(line, unicode=True, width=80):
            self.assertLessEqual(len("".join(segment for segment, _ in row)), 79)
        self.assertIn("…", _text(render_rows(line, unicode=True, width=80))[0])
        self.assertIn("...", _text(render_rows(line, unicode=False, width=80))[0])

    def test_details_wrap_to_the_width(self) -> None:
        detail = "word " * 40
        rows = _text(
            render_rows(
                Line(glyph="refused", word="refused", text="x", details=(detail,)),
                unicode=True,
                width=60,
            )
        )
        self.assertGreater(len(rows), 2)
        for row in rows:
            self.assertLessEqual(len(row), 59)

    def test_the_width_never_goes_past_80_columns_or_below_a_floor(self) -> None:
        line = Line(glyph="done", word="run", text="y" * 300)
        for width in (10, 40, 200):
            for row in render_rows(line, unicode=True, width=width):
                self.assertLessEqual(len("".join(s for s, _ in row)), 79)

    def test_a_plain_line_keeps_its_tone(self) -> None:
        rows = render_rows(
            Line(glyph="", word="", text="sophon ~/x main", tone="accent"), unicode=True
        )
        self.assertEqual(rows, [[("sophon ~/x main", "accent")]])


class RendererWriterTests(unittest.TestCase):
    def _stream(self) -> io.StringIO:
        stream = io.StringIO()
        return stream

    def test_a_pipe_gets_final_lines_only_and_no_escape_codes(self) -> None:
        out = self._stream()
        renderer = InlineRenderer(out, level=LEVEL_NONE, unicode=True, live=False)
        renderer.set_live(
            [Line(glyph="running", word="run", text="uv run pytest", tone="running")]
        )
        self.assertEqual(out.getvalue(), "")
        renderer.write_lines(
            [
                Line(
                    glyph="done",
                    word="run",
                    text="uv run pytest",
                    meta="12.4s",
                    tone="done",
                )
            ]
        )
        self.assertEqual(out.getvalue().count("\n"), 1)
        self.assertNotIn("\x1b", out.getvalue())
        self.assertNotIn("running", out.getvalue())

    def test_a_terminal_redraws_the_live_block_in_place(self) -> None:
        out = self._stream()
        renderer = InlineRenderer(out, level=LEVEL_NONE, unicode=True, live=True)
        renderer.set_live(
            [
                Line(
                    glyph="running",
                    word="run",
                    text="uv run pytest",
                    meta="1.0s",
                    tone="running",
                    live=True,
                )
            ]
        )
        first = out.getvalue()
        self.assertEqual(first.count("\n"), 1)
        renderer.set_live(
            [
                Line(
                    glyph="running",
                    word="run",
                    text="uv run pytest",
                    meta="2.0s",
                    tone="running",
                    live=True,
                )
            ]
        )
        second = out.getvalue()[len(first) :]
        self.assertTrue(
            second.startswith("\x1b[1A\r\x1b[J")
        )  # up one row, clear to the end
        self.assertIn("2.0s", second)

    def test_final_lines_go_above_the_live_block_and_the_block_is_redrawn_below(
        self,
    ) -> None:
        out = self._stream()
        renderer = InlineRenderer(out, level=LEVEL_NONE, unicode=True, live=True)
        renderer.set_live(
            [Line(glyph="running", word="read", text="a.py", tone="running")]
        )
        renderer.write_lines(
            [Line(glyph="done", word="read", text="a.py", meta="0.1s", tone="done")]
        )
        # After the erase, the final row comes first and the live row is redrawn beneath it.
        after = out.getvalue().split("\x1b[1A\r\x1b[J")[-1].splitlines()
        self.assertIn("✓ read     a.py", after[0])
        self.assertIn("● read     a.py", after[1])

    def test_a_tick_that_changes_nothing_writes_nothing(self) -> None:
        out = self._stream()
        renderer = InlineRenderer(out, level=LEVEL_NONE, unicode=True, live=True)
        block = [
            Line(glyph="running", word="run", text="x", meta="1.0s", tone="running")
        ]
        renderer.set_live(block)
        drawn = out.getvalue()
        renderer.set_live(block)
        self.assertEqual(out.getvalue(), drawn)

    def test_a_paused_block_is_cleared_and_not_drawn_until_resumed(self) -> None:
        out = self._stream()
        renderer = InlineRenderer(out, level=LEVEL_NONE, unicode=True, live=True)
        renderer.set_live([Line(glyph="running", word="run", text="x", tone="running")])
        renderer.pause_live()
        before = out.getvalue()
        renderer.set_live([Line(glyph="running", word="run", text="y", tone="running")])
        self.assertEqual(out.getvalue(), before)
        renderer.resume_live()
        self.assertIn("y", out.getvalue()[len(before) :])


if __name__ == "__main__":
    unittest.main()
