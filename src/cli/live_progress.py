"""What a view may show of the model's thinking and of a command's output while they go on.

Both can be long, and only their end says what happens now. So an update holds the end of the text,
with secrets masked before it is cut. Neither is a record: the thinking is not kept, and tool.call
holds a command's output.
"""

from __future__ import annotations

import codecs
import re
import time
from collections.abc import Callable

from backend.live_text import whole_characters
from cli.host.event_log import redact_text
from cli.live_reply import CHARS_PER_EXTRA_S, MIN_INTERVAL_S

SHOWN_CHARS = 4_000
_KEPT_CHARS = 64_000
# Colours, cursor moves and window titles, also one that is not complete yet.
_ESCAPES = re.compile(
    r"\x1b(?:\[[0-?]*[ -/]*(?:[@-~]|$)|\][^\x07\x1b]*(?:\x07|\x1b\\|\x1b?$)|[ -/]*[0-~]?)"
)
_CONTROL = re.compile(r"[\x00-\x08\x0b-\x1f\x7f-\x9f]")


def recent(text: str) -> str:
    """The end of a text that still grows: no half words, no secrets, from the start of a line."""
    last = text.rsplit(None, 1)[-1] if text.strip() and not text[-1].isspace() else ""
    if re.search(
        r"[A-Za-z0-9]", last
    ):  # maybe a key; the dots of a progress line are not one
        text = text[: -len(last)]
    text = redact_text(text).strip("\n").rstrip()
    if len(text) <= SHOWN_CHARS:
        return text
    end = text[-SHOWN_CHARS:]
    _, newline, whole_lines = end.partition("\n")
    return whole_lines if newline and whole_lines else end


def _overwritten(line: str) -> str:
    """What a terminal shows of a line that a progress display writes again and again."""
    return next((part for part in reversed(line.split("\r")) if part.strip()), "")


def output_text(stream: bytes) -> str:
    """The output of a running command as text to show."""
    text = codecs.getincrementaldecoder("utf-8")("replace").decode(stream)
    text = _ESCAPES.sub("", text).replace("\r\n", "\n")
    if "\r" in text:
        text = "\n".join(map(_overwritten, text.split("\n")))
    return recent(_CONTROL.sub("", text))


class LiveThinking:
    """Collects the thinking of one model call. Call it with each new piece."""

    def __init__(
        self,
        publish: Callable[[str], None],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._publish = publish
        self._clock = clock
        self._text = ""
        self._next = 0.0
        self._shown = ""

    def __call__(self, piece: str) -> None:
        self._text = (self._text + piece)[-_KEPT_CHARS:]
        now = self._clock()
        if now < self._next:
            return
        self._next = now + MIN_INTERVAL_S + len(self._text) / CHARS_PER_EXTRA_S
        text = recent(whole_characters(self._text))
        if text and text != self._shown:
            self._shown = text
            self._publish(text)


class LiveOutput:
    """Takes the output of one running command, one bytes object for each stream."""

    def __init__(self, publish: Callable[[str], None]) -> None:
        self._publish = publish
        self._shown = ""

    def __call__(self, *streams: bytes) -> None:
        text = "\n".join(filter(None, map(output_text, streams)))[-SHOWN_CHARS:]
        if text and text != self._shown:
            self._shown = text
            self._publish(text)
