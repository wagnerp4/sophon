"""The chat header is a compact box plus two lines, in the REPL and the TUI."""

from __future__ import annotations

import random
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from rich.cells import cell_len

from cli import chat_display

try:
    from textual.content import Content
except ImportError:  # the tui extra is optional
    Content = None

_HOSTILE = "a[/( b]\\[#$@x漢🙂\x1b\n\t -/"


def _rendered(markup: str) -> str:
    """What the TUI transcript (a Textual Static with markup) shows for this line."""
    return Content.from_markup(markup).plain.replace("\u200b", "")


@unittest.skipIf(Content is None, "textual not installed")
class HeaderBoxTests(unittest.TestCase):
    def test_box_fits_width_and_escapes(self) -> None:
        rows = [[("a [b]", "bold")], [("x" * 90, "")]]
        lines = chat_display._header_box(rows, 40, True)
        self.assertEqual([len(line.plain) for line in lines], [40] * 4)
        self.assertEqual(lines[1].plain, "│ a [b]" + " " * 32 + "│")
        self.assertTrue(lines[2].plain.endswith("… │"))
        for line in lines:
            self.assertEqual(_rendered(line.markup), line.plain)
        plain = chat_display._header_box(rows[:1], 80, False)
        self.assertEqual(plain[0].plain, "╭" + "─" * 7 + "╮")
        self.assertEqual(
            [line.markup for line in plain], [line.plain for line in plain]
        )

    def test_wide_characters_keep_the_box_straight(self) -> None:
        for width in (40, 41, 100):
            rows = [[("~/漢字" * 30, "")], [("🙂 ok", "dim")]]
            lines = chat_display._header_box(rows, width, True)
            cells = {cell_len(line.plain) for line in lines}
            self.assertEqual(len(cells), 1, (width, cells))
            self.assertLessEqual(cells.pop(), width)

    def test_hostile_segments_render_as_plain_text(self) -> None:
        rng = random.Random(17)
        for _ in range(3000):
            rows = [
                [
                    ("label: ", "dim"),
                    ("".join(rng.choices(_HOSTILE, k=rng.randint(0, 30))), ""),
                ]
                for _ in range(2)
            ]
            width = rng.choice((40, 41, 60, 120))
            for line in chat_display._header_box(rows, width, True):
                self.assertEqual(_rendered(line.markup), line.plain, rows)
                self.assertNotIn("\n", line.plain)
                self.assertLessEqual(cell_len(line.plain), width)

    def test_home_is_shortened(self) -> None:
        home = str(Path.home())
        self.assertEqual(chat_display._home_short(home + "/code/x"), "~/code/x")
        self.assertEqual(chat_display._home_short(home + "x"), home + "x")


@unittest.skipIf(Content is None, "textual not installed")
class SessionHeaderTests(unittest.TestCase):
    def _header(
        self, *, width: int, ready: bool = True, directory: str = "~/proj"
    ) -> list:
        state = SimpleNamespace(backend_id="lmstudio")
        patches = [
            mock.patch.object(
                chat_display, "_model_identity", return_value="lmstudio · gemma"
            ),
            mock.patch.object(
                chat_display, "_gen_params_summary", return_value="max=2048"
            ),
            mock.patch.object(
                chat_display, "_context_summary", return_value="ctx: server"
            ),
            mock.patch.object(
                chat_display, "_header_directory", return_value=directory
            ),
            mock.patch.object(chat_display, "_harness_mode_name", return_value="agent"),
            mock.patch.object(
                chat_display,
                "_status_integration_bits",
                return_value=["sst off", "google on", "tts off"],
            ),
            mock.patch.object(
                chat_display,
                "_status_runtime_bits",
                return_value=["shell on", "mem s1"],
            ),
            mock.patch.object(
                chat_display, "_inventory_line", return_value=" Skills: 1"
            ),
            mock.patch("backend.energy.regime.ensure_energy", return_value=None),
            mock.patch(
                "backend.energy.regime.status_line", return_value="energy=local"
            ),
            mock.patch("backend.energy.ledger.sum_today", return_value=0.0),
            mock.patch("cli.chat.chat_session_ready", return_value=ready),
            mock.patch(
                "utils.device.env_bootstrap.sophon_version_string",
                return_value="v0.1.0",
            ),
        ]
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        return chat_display.chat_session_header_lines(
            state, for_markup=True, width=width
        )

    def test_box_then_hint_and_status(self) -> None:
        lines = [line.plain for line in self._header(width=100)]
        self.assertEqual(len(lines), 8)
        self.assertTrue(lines[0].startswith("╭") and lines[5].startswith("╰"))
        self.assertIn(">_ sophon nexus (v0.1.0)", lines[1])
        self.assertIn("model:     lmstudio · gemma · max=2048 · ctx: server", lines[2])
        self.assertIn("directory: ~/proj", lines[3])
        self.assertIn("mode:      agent · sbx=full · energy=local", lines[4])
        self.assertEqual(lines[6], chat_display._HEADER_HINT)
        self.assertEqual(lines[7], "google on · Skills: 1 · shell on · mem s1")
        self.assertEqual(len({len(row) for row in lines[:6]}), 1)
        self.assertFalse(any("NEXUS" in line or "███" in line for line in lines))

    def test_hostile_directory_renders_exactly(self) -> None:
        for directory in (
            "a[/( b",
            "~/proj [WIP]",
            "~/a[$accent]b",
            "C:\\me\\[draft",
            "C:\\",
        ):
            for line in self._header(width=100, directory=directory):
                self.assertEqual(_rendered(line.markup), line.plain, directory)
        row = self._header(width=100, directory="~/proj [WIP]")[3].plain
        self.assertIn("directory: ~/proj [WIP]", row)

    def test_fits_a_narrow_terminal(self) -> None:
        lines = self._header(width=60, ready=False, directory="~/" + "d" * 120)
        self.assertTrue(all(len(line.plain) <= 60 for line in lines))
        self.assertTrue(lines[3].plain.rstrip(" │").endswith("…"))
        self.assertIn("no lmstudio model selected", lines[6].plain)
        for line in lines:
            self.assertEqual(_rendered(line.markup), line.plain)


if __name__ == "__main__":
    unittest.main()
