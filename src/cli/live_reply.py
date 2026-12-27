"""What a view may show of a reply that is still being written.

LiveReply takes the pieces of a reply and now and then publishes the text so far. Each update holds
all of the text, so a view that missed some loses nothing, and secrets are masked in the text as a
whole: one that arrives in two pieces is still seen. model.response stays the record of the reply.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable

from backend.live_text import whole_characters
from cli.host.event_log import MAX_TEXT_CHARS, redact_text

# An update every 0.1 s, and slower for a long text, which costs more to send and to draw.
MIN_INTERVAL_S = 0.1
CHARS_PER_EXTRA_S = 40_000
# Text from here on may be a tool call the model writes as text. It is not part of the answer.
_CALL_START = re.compile(r"<tool_call>|<function=|<parameter=", re.IGNORECASE)
# The last word may not be complete: it could be the start of a key, or of a call marker.
_HALVES = "".join(
    chr(code) for code in range(0xD800, 0xDC00)
)  # a character still cut in two
_WORD = "".join(chr(code) for code in range(0x21, 0x7F))


def showable(text: str) -> str:
    """The part of an unfinished reply that can be shown: no half words, tool calls or secrets."""
    text = (
        whole_characters(text.rstrip(_HALVES)).lstrip()[:MAX_TEXT_CHARS].rstrip(_WORD)
    )
    if text.startswith("```"):
        opening, _, inside = text.partition("\n")
        if opening.strip("` \t").lower() in ("", "json") and inside.lstrip()[:1] in (
            "",
            "{",
            "[",
        ):
            return ""  # a reply that is one JSON block can be a tool call
    call = _CALL_START.search(text)
    return redact_text(text[: call.start()] if call else text).rstrip()


class LiveReply:
    """Collects one reply. Call it with each new piece; publish gets the text to show so far."""

    def __init__(
        self,
        publish: Callable[[str], None],
        *,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._publish = publish
        self._clock = clock
        self._pieces: list[str] = []
        self._chars = 0
        self._next = 0.0
        self.shown = ""

    def __call__(self, piece: str) -> None:
        if self._chars >= MAX_TEXT_CHARS:
            return  # the record of the reply is cut there too
        self._pieces.append(piece)
        self._chars += len(piece)
        now = self._clock()
        if now < self._next and self._chars < MAX_TEXT_CHARS:
            return
        self._next = now + MIN_INTERVAL_S + self._chars / CHARS_PER_EXTRA_S
        text = showable("".join(self._pieces))
        if text and text != self.shown:
            self.shown = text
            self._publish(text)
