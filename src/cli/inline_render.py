"""Draws inline_model lines in a terminal: colour level, glyph set, width and the live block.

Plain ANSI only: no Rich, no prompt_toolkit, so the view needs no new dependency. Layout is pure
(render_rows), and the writer (InlineRenderer) is the one place that emits escape codes.
"""

from __future__ import annotations

import os
import textwrap
import threading
from collections.abc import Callable, Mapping, Sequence
from typing import TextIO

from cli.command_text import rows_of
from cli.inline_lines import (
    GLYPHS,
    TONE_ACCENT,
    TONE_ATTENTION,
    TONE_DONE,
    TONE_PLAIN,
    TONE_RUNNING,
    TONE_SECONDARY,
    Line,
)

LEVEL_NONE = "none"
LEVEL_16 = "16"
LEVEL_256 = "256"
LEVEL_TRUECOLOR = "truecolor"

# The design's colours: blue for running and the prompt, light blue for done, silver for secondary
# text, amber only for what needs a person. The 16 and 256 values are the nearest basic codes.
_RGB: dict[str, str] = {
    TONE_ACCENT: "4c8dff",
    TONE_RUNNING: "6ba0ff",
    TONE_DONE: "8fb6ff",
    TONE_SECONDARY: "a9b6c7",
    TONE_ATTENTION: "f0a35e",
}
_BASIC: dict[str, int] = {
    TONE_ACCENT: 94,
    TONE_RUNNING: 94,
    TONE_DONE: 96,
    TONE_SECONDARY: 37,
    TONE_ATTENTION: 33,
}
_RESET = "\x1b[0m"
_MAX_WIDTH = 80
_DETAIL_INDENT = 4
_LINE_INDENT = 2


def detect_color_level(env: Mapping[str, str], *, is_tty: bool) -> str:
    """The colour depth this terminal takes. NO_COLOR, a pipe or TERM=dumb give none."""
    if env.get("NO_COLOR", ""):
        return LEVEL_NONE
    if not is_tty:
        return LEVEL_NONE
    term = env.get("TERM", "").lower()
    if term == "dumb":
        return LEVEL_NONE
    colorterm = env.get("COLORTERM", "").lower()
    if colorterm in {"truecolor", "24bit"} or env.get("WT_SESSION"):
        return LEVEL_TRUECOLOR
    if "256color" in term:
        return LEVEL_256
    return LEVEL_16


def unicode_ok(encoding: str | None) -> bool:
    """True when the stream encoding is UTF-8, so the block and symbol glyphs can be written."""
    return (encoding or "").lower().replace("-", "").replace("_", "") in {
        "utf8",
        "utf8sig",
    }


def sgr(tone: str, level: str) -> str:
    """The escape that starts a tone at this colour level. Plain tone and no colour give ''."""
    if level == LEVEL_NONE or tone not in _RGB:
        return ""
    if level == LEVEL_TRUECOLOR:
        red, green, blue = (int(_RGB[tone][i : i + 2], 16) for i in (0, 2, 4))
        return f"\x1b[38;2;{red};{green};{blue}m"
    if level == LEVEL_256:
        return f"\x1b[38;5;{_xterm_index(_RGB[tone])}m"
    return f"\x1b[{_BASIC[tone]}m"


def _xterm_index(hex_rgb: str) -> int:
    """The nearest colour of the 6x6x6 cube in the 256-colour palette."""
    levels = [round(int(hex_rgb[i : i + 2], 16) / 255 * 5) for i in (0, 2, 4)]
    return 16 + 36 * levels[0] + 6 * levels[1] + levels[2]


def paint(segments: Sequence[tuple[str, str]], level: str) -> str:
    """One row as text with its colours. Each segment resets after itself."""
    out: list[str] = []
    for text, tone in segments:
        start = sgr(tone, level)
        out.append(f"{start}{text}{_RESET}" if start else text)
    return "".join(out)


def _ellipsis(unicode: bool) -> str:
    return "…" if unicode else "..."


def _fit(text: str, width: int, unicode: bool) -> str:
    if len(text) <= width:
        return text
    ellipsis = _ellipsis(unicode)
    if width <= len(ellipsis):
        return text[:width]
    return text[: width - len(ellipsis)] + ellipsis


def render_rows(
    line: Line, *, unicode: bool, width: int = _MAX_WIDTH
) -> list[list[tuple[str, str]]]:
    """One model line as display rows: each row is (text, tone) segments, at most width columns."""
    width = max(
        20, min(width, _MAX_WIDTH) - 1
    )  # one column spare: no terminal auto-wrap
    rows: list[list[tuple[str, str]]] = []
    if not line.glyph and not line.word:
        for part in textwrap.wrap(line.text, width) or [""]:
            rows.append([(part, line.tone)])
        return rows

    symbol = ""
    if line.glyph:
        pair = GLYPHS.get(line.glyph, ("·", "."))
        symbol = pair[0] if unicode else pair[1]
    head = f"{' ' * _LINE_INDENT}{symbol} {line.word:<8} "
    # The meta column is right-aligned; the subject gives way to it when the row is too narrow.
    meta_room = len(line.meta) + 2 if line.meta else 0
    room = max(width - len(head) - meta_room, 8)
    more: list[tuple[str, bool]] = []
    if line.whole:
        (text, _), *more = rows_of(line.text, room)
    else:
        text = _fit(line.text, room, unicode)
    segments: list[tuple[str, str]] = [(head, line.tone), (text, TONE_PLAIN)]
    if line.meta:
        gap = max(2, width - len(head) - len(text) - len(line.meta))
        segments.append((" " * gap + line.meta, TONE_SECONDARY))
    rows.append(segments)
    # The mark stands left of the text, where no command can write: it tells a row that was only
    # too long from a line break, which starts a new command.
    mark = GLYPHS["wrapped"][0 if unicode else 1].rjust(len(head) - 1) + " "
    rows += [
        [(mark if wrapped else " " * len(head), TONE_SECONDARY), (part, TONE_PLAIN)]
        for part, wrapped in more
    ]

    prefix_mid = f"{' ' * _DETAIL_INDENT}{GLYPHS['tree'][0 if unicode else 1]} "
    prefix_end = f"{' ' * _DETAIL_INDENT}{GLYPHS['tree_end'][0 if unicode else 1]} "
    plain_prefix = " " * _DETAIL_INDENT
    for detail in line.details:
        prefix = prefix_mid if line.tree else plain_prefix
        for part in textwrap.wrap(detail, max(10, width - len(prefix))) or [""]:
            rows.append([(prefix + part, TONE_SECONDARY)])
    if line.tail:
        rows.append([(prefix_end + line.tail, TONE_SECONDARY)])
    return rows


class InlineRenderer:
    """Writes rows to a stream. A live block (running calls, the model wait) is redrawn in place.

    When live is off (a pipe, a dumb terminal) the live block is never drawn: only final lines
    are written, so the output reads as a plain log.
    """

    def __init__(
        self,
        out: TextIO,
        *,
        level: str = LEVEL_NONE,
        unicode: bool = False,
        width: int | Callable[[], int] = _MAX_WIDTH,
        live: bool = False,
    ) -> None:
        self.out = out
        self.level = level
        self.unicode = unicode
        self._width = width
        self.live = live
        self._lock = threading.RLock()
        self._live_lines: list[Line] = []
        self._drawn_rows: list[str] = []
        self._paused = False

    @property
    def width(self) -> int:
        """The columns to draw in, asked for at each use when the caller gave a function."""
        return self._width() if callable(self._width) else self._width

    def write_lines(self, lines: Sequence[Line]) -> None:
        """Final lines: they stay in the scrollback. The live block is redrawn below them."""
        with self._lock:
            if not lines:
                return
            self._erase_live()
            for line in lines:
                for row in render_rows(line, unicode=self.unicode, width=self.width):
                    self._write_row(row)
            if self.live and not self._paused:
                self._draw(self._painted_live())

    def write_text(self, text: str) -> None:
        """Plain text lines (a command's output, a notice)."""
        with self._lock:
            self._erase_live()
            for raw in text.splitlines() or [""]:
                self._write_row([(raw, TONE_PLAIN)])
            if self.live and not self._paused:
                self._draw(self._painted_live())

    def set_live(self, lines: Sequence[Line]) -> None:
        """Replace the live block. It is redrawn only when its rows change, so a tick that changes
        nothing writes nothing. Nothing is drawn when live is off or the block is paused."""
        with self._lock:
            self._live_lines = list(lines)
            if self._paused or not self.live:
                return
            rows = self._painted_live()
            if rows == self._drawn_rows:
                return
            self._erase_live()
            self._draw(rows)

    def pause_live(self) -> None:
        """Clear the live block and stop drawing it, for a prompt that waits for a person."""
        with self._lock:
            self._paused = True
            self._erase_live()

    def resume_live(self) -> None:
        with self._lock:
            self._paused = False
            if self.live:
                self._draw(self._painted_live())

    def _write_row(self, segments: list[tuple[str, str]]) -> None:
        self.out.write(paint(segments, self.level) + "\n")
        self.out.flush()

    def _painted_live(self) -> list[str]:
        return [
            paint(row, self.level)
            for line in self._live_lines
            for row in render_rows(line, unicode=self.unicode, width=self.width)
        ]

    def _erase_live(self) -> None:
        if self._drawn_rows and self.live:
            self.out.write(f"\x1b[{len(self._drawn_rows)}A\r\x1b[J")
            self.out.flush()
        self._drawn_rows = []

    def _draw(self, rows: list[str]) -> None:
        if not rows:
            return
        self.out.write("".join(row + "\n" for row in rows))
        self.out.flush()
        self._drawn_rows = rows


def enable_vt_output() -> bool:
    """Windows consoles need VT processing turned on before ANSI codes show. True when it is on."""
    if os.name != "nt":
        return True
    try:
        import ctypes

        kernel = ctypes.windll.kernel32  # type: ignore[attr-defined]
        handle = kernel.GetStdHandle(-11)  # STD_OUTPUT_HANDLE
        mode = ctypes.c_uint32()
        if not kernel.GetConsoleMode(handle, ctypes.byref(mode)):
            return False
        enable_vt = 0x0004  # ENABLE_VIRTUAL_TERMINAL_PROCESSING
        return bool(kernel.SetConsoleMode(handle, mode.value | enable_vt))
    except (OSError, AttributeError):
        # No console API here (a redirected handle, or not Windows after all): plain text instead.
        return False
