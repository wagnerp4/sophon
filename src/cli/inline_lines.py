"""The display vocabulary of the inline view: glyphs, colour roles, a display line, and the
number formats the lines use. Pure; no terminal codes.

cli.inline_model builds these lines from engine events and cli.inline_render draws them.
"""

from __future__ import annotations

from dataclasses import dataclass

# glyph key -> (unicode, ASCII fallback). The key, not the glyph, is what a line carries.
GLYPHS: dict[str, tuple[str, str]] = {
    "queued": ("○", "o"),
    "running": ("●", "*"),
    "done": ("✓", "+"),
    "failed": ("✗", "x"),
    "refused": ("!", "!"),
    "ask": ("?", "?"),
    "allowed": ("✓", "+"),
    "declined": ("✗", "x"),
    "thinking": ("●", "*"),
    "end_done": ("✓", "+"),
    "end_unverified": ("~", "~"),
    "end_truncated": ("…", "..."),
    "end_timeout": ("◷", "T"),
    "end_max_rounds": ("◎", "@"),
    "end_stopped": ("■", "#"),
    "end_error": ("✗", "x"),
    "wrapped": ("↪", ">"),
    "tree": ("│", "|"),
    "tree_end": ("└", "\\"),
}


# Tones are colour roles; the renderer maps them to the palette. Attention is only for things
# that need a person: an approval, a refusal, a failure, or a run that did not finish as done.
TONE_PLAIN = "plain"

TONE_ACCENT = "accent"

TONE_RUNNING = "running"

TONE_DONE = "done"

TONE_SECONDARY = "secondary"

TONE_ATTENTION = "attention"


@dataclass(frozen=True)
class Line:
    """One display line. glyph is a GLYPHS key or "" for a plain line; word is the state or verb.

    whole: the text is never shortened to the width. It goes on over as many rows as it needs.
    """

    glyph: str
    word: str
    text: str
    meta: str = ""
    tone: str = TONE_PLAIN
    details: tuple[str, ...] = ()
    tail: str = ""
    tree: bool = True
    live: bool = False
    whole: bool = False


def format_elapsed(seconds: float) -> str:
    """0.2s under a minute, mm:ss from a minute on."""
    if seconds < 60:
        return f"{seconds:.1f}s"
    whole = int(seconds)
    return f"{whole // 60:02d}:{whole % 60:02d}"


def format_count(value: int) -> str:
    """Token and byte counts: 812, 13.2k, 1.4M."""
    if value < 1000:
        return str(value)
    if value < 1_000_000:
        return f"{value / 1000:.1f}k".replace(".0k", "k")
    return f"{value / 1_000_000:.1f}M".replace(".0M", "M")
