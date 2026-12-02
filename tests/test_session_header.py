"""The chat header is a compact box plus two lines, in the REPL and the TUI."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from rich.text import Text

from cli import chat_display


class HeaderBoxTests(unittest.TestCase):
    def test_box_fits_width_and_escapes(self) -> None:
        rows = [("a [b]", "[bold]a \\[b][/]"), ("x" * 90, "x" * 90)]
        lines = chat_display._header_box(rows, 40, True)
        self.assertEqual([len(line.plain) for line in lines], [40] * 4)
        self.assertEqual(lines[1].plain, "│ a [b]" + " " * 32 + "│")
        self.assertTrue(lines[2].plain.endswith("… │"))
        for line in lines:
            self.assertEqual(Text.from_markup(line.markup).plain, line.plain)
        plain = chat_display._header_box(rows[:1], 80, False)
        self.assertEqual(plain[0].plain, "╭" + "─" * 7 + "╮")
        self.assertEqual(
            [line.markup for line in plain], [line.plain for line in plain]
        )

    def test_home_is_shortened(self) -> None:
        home = str(Path.home())
        self.assertEqual(chat_display._home_short(home + "/code/x"), "~/code/x")
        self.assertEqual(chat_display._home_short(home + "x"), home + "x")


if __name__ == "__main__":
    unittest.main()
