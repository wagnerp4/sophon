"""A long text file in parts, for editor_read. The parts put together are the text, unchanged."""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass


@dataclass(frozen=True)
class TextPart:
    text: str
    first_line: int  # from 1
    last_line: int
    lines: int  # of the whole text
    more: bool


def text_part(text: str, number: int, limit: int) -> TextPart:
    """Part number (from 1), of limit characters at most. It ends with a line, and only a line that
    is longer than a part is split. Raises ValueError when there are not so many parts."""
    total = _lines(text)
    line = 1
    count = 0
    for start, end in _bounds(text, limit):
        count += 1
        body = text[start:end]
        if count == number:
            last = line + max(0, _lines(body) - 1)
            return TextPart(body, line, last, total, end < len(text))
        line += body.count("\n")
    raise ValueError(f"the file has only {count} part{'' if count == 1 else 's'}")


def part_with(text: str, line: int, limit: int) -> int:
    """The number of the part where a line (from 1) begins; 1 when there is no such line."""
    at = 0
    for _ in range(line - 1):
        at = text.find("\n", at) + 1
        if not at:
            return 1
    for number, (start, end) in enumerate(_bounds(text, limit), 1):
        if start <= at < end:
            return number
    return 1


def _lines(text: str) -> int:
    return text.count("\n") + (not text.endswith("\n"))


def _bounds(text: str, limit: int) -> Iterator[tuple[int, int]]:
    start = 0
    while True:
        end = min(len(text), start + limit)
        if end < len(text):
            end = text.rfind("\n", start, end) + 1 or end
        yield start, end
        if end >= len(text):
            return
        start = end
