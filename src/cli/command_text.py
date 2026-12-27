"""How a terminal view writes a command somebody is asked to allow: all of it, nothing hidden.

The browser page does the same (commandText in serve/static/js/render.js).
"""

from __future__ import annotations

import re
import unicodedata

# Control, format, unassigned, surrogate, private and blank characters: they can make a command read as another
# one, or move the cursor over what was printed.
_HIDDEN_KINDS = frozenset({"Cc", "Cf", "Cn", "Cs", "Co", "Zl", "Zp", "Zs"})
# Drawn as nothing or as a blank, but counted as letters, marks or symbols.
_BLANK_LOOKING = frozenset(
    "\u034f\u115f\u1160\u17b4\u17b5\u180b\u180c\u180d\u180f\u2800\u3164\uffa0\U00016fe4\U0001d159"
)
_VARIANTS = ((0xFE00, 0xFE0F), (0xE0000, 0xE0FFF))
_BLANK_LINES = re.compile(r"\n(?:[^\S\n]*\n){4,}")
_BLANK_RUN = re.compile(r"(?:[^\S\n]|\u2800){40,}")


def _shown(character: str) -> str:
    code = ord(character)
    if (
        unicodedata.category(character) in _HIDDEN_KINDS
        or character in _BLANK_LOOKING
        or any(first <= code <= last for first, last in _VARIANTS)
    ):
        return f"\\u{code:04x}" if code <= 0xFFFF else f"\\u{{{code:x}}}"
    return character


def show_hidden(text: str) -> str:
    """The text with every hidden character written out, as in \\u202e. Line breaks stay."""
    return "".join(c if c == "\n" or " " <= c <= "~" else _shown(c) for c in text)


def command_text(text: str) -> str:
    """show_hidden, with long blank stretches named, so none pushes a part out of sight."""
    text = _BLANK_LINES.sub(
        lambda m: f"\n[{m.group().count(chr(10)) - 1} blank lines]\n", text
    )
    return show_hidden(
        _BLANK_RUN.sub(lambda m: f" [{len(m.group())} blank characters] ", text)
    )


def columns(character: str) -> int:
    """The most columns a terminal may give a character: 2 for all but the plain alphabets."""
    return 1 if character < "\u1100" else 2


def rows_of(text: str, width: int) -> list[tuple[str, bool]]:
    """All of the text in rows that fit width columns, each with whether it goes on the row before.

    No terminal wraps such a row itself, so no part of the text can start a line of its own.
    """
    rows: list[tuple[str, bool]] = []
    for line in text.split("\n"):
        start = used = 0
        for index, character in enumerate(line):
            if used + columns(character) > width and index > start:
                rows.append((line[start:index], start > 0))
                start, used = index, 0
            used += columns(character)
        rows.append((line[start:], start > 0))
    return rows
