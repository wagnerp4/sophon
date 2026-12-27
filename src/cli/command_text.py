"""How a terminal view writes a command somebody is asked to allow: all of it, nothing hidden.

The browser page does the same (commandText in serve/static/js/render.js).
"""

from __future__ import annotations

import re

# Control, bidirectional, zero-width and unusual blank characters: they can make a command read
# as another one, or move the cursor over what was printed. The line break is handled apart.
_HIDDEN = re.compile(
    "[\u0000-\u0009\u000b-\u001f\u007f-\u00a0\u00ad\u034f\u061c\u115f\u1160\u1680\u17b4\u17b5"
    "\u180b-\u180f\u2000-\u200f\u2028-\u202f\u205f-\u206f\u2800\u3000\u3164\ufe00-\ufe0f\ufeff"
    "\uffa0\ufff0-\ufffb\ud800-\udfff\U000e0000-\U000e0fff]"
)
_BLANK_LINES = re.compile(r"\n(?:[^\S\n]*\n){4,}")
_BLANK_RUN = re.compile(r"(?:[^\S\n]|\u2800){40,}")


def show_hidden(text: str) -> str:
    """The text with every hidden character written out, as in \\u202e. Line breaks stay."""
    return _HIDDEN.sub(lambda match: f"\\u{ord(match.group()):04x}", text)


def command_text(text: str) -> str:
    """show_hidden, with long blank stretches named, so none pushes a part out of sight."""
    text = _BLANK_LINES.sub(
        lambda m: f"\n[{m.group().count(chr(10)) - 1} blank lines]\n", text
    )
    return show_hidden(
        _BLANK_RUN.sub(lambda m: f" [{len(m.group())} blank characters] ", text)
    )
