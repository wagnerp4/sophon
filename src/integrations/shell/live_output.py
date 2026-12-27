"""The output of a command while it still runs.

Inside live_output(callback) a running command now and then hands over the end of what it has
written so far, one bytes object for each stream it has. What a command returns is the same as
without a callback: these updates are for showing.
"""

from __future__ import annotations

import re
import subprocess
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar

OnOutput = Callable[..., None]

INTERVAL_S = 0.25
# Handed over at most. A view shows less, but escape codes and redrawn lines can shrink it a lot.
KEPT_BYTES = 64 * 1024
# communicate() joins all output for each update, so a command that writes a lot gets fewer.
_BYTES_PER_EXTRA_S = 40_000_000

# What a cut may have made unrecognisable: half a key, or a token whose "Bearer" is gone. A whole
# "Bearer" as the second word stays, or its token would be left alone.
FIRST_WORDS = r"\S*\s+(?:(?!\S*bearer(?:\s|$))\S*)?"
_FIRST_WORDS = re.compile(FIRST_WORDS.encode(), re.IGNORECASE)

_on_output: ContextVar[OnOutput | None] = ContextVar("sophon_live_output", default=None)


@contextmanager
def live_output(on_output: OnOutput | None) -> Iterator[None]:
    """Commands run in this block hand their output so far to on_output. None changes nothing."""
    token = _on_output.set(on_output)
    try:
        yield
    finally:
        _on_output.reset(token)


def live_output_sink() -> OnOutput | None:
    """Where the current command shows its output, or None when nobody watches."""
    return _on_output.get()


def _end(stream: bytes | bytearray, cut: bool = False) -> bytes:
    """The end of a stream. When its start is cut off, the first words go too: see FIRST_WORDS."""
    if not cut and len(stream) <= KEPT_BYTES:
        return bytes(stream)
    end = bytes(stream[-KEPT_BYTES:])
    words = _FIRST_WORDS.match(end)
    return end[words.end() :] if words else b""


class RecentOutput:
    """The end of one stream. tick() hands it on when it changed and the last time was long enough ago."""

    def __init__(self, sink: OnOutput | None) -> None:
        self._sink = sink
        self._kept = bytearray()
        self._cut = False
        self._changed = False
        self._next = 0.0

    def feed(self, data: bytes) -> None:
        if self._sink is None:
            return
        self._kept += data
        self._cut = self._cut or len(self._kept) > KEPT_BYTES
        del self._kept[:-KEPT_BYTES]
        self._changed = True

    def tick(self) -> None:
        """Call this often, also while nothing arrives, so the last piece is not kept back."""
        now = time.monotonic()
        if self._sink is None or not self._changed or now < self._next:
            return
        self._next = now + INTERVAL_S
        self._changed = False
        self._sink(_end(self._kept, self._cut))


def _seen(output: bytes | str | None) -> bytes:
    if isinstance(output, str):
        output = output.encode("utf-8", "replace")
    return output or b""


def communicate(
    proc: subprocess.Popen[str], timeout_s: float, sink: OnOutput | None
) -> tuple[str, str]:
    """proc.communicate(), with the output so far handed to sink. Raises TimeoutExpired like it.

    On Windows Python does not say what arrived before the end, so nothing is shown there.
    """
    if sink is None:
        return proc.communicate(timeout=timeout_s)
    deadline = time.monotonic() + timeout_s
    interval, shown = INTERVAL_S, 0
    while True:
        remaining = deadline - time.monotonic()
        try:
            return proc.communicate(timeout=max(0.0, min(interval, remaining)))
        except subprocess.TimeoutExpired as exc:
            if remaining <= interval:
                raise
            streams = _seen(exc.stdout), _seen(exc.stderr)
        size = sum(map(len, streams))
        interval = INTERVAL_S + size / _BYTES_PER_EXTRA_S
        if size > shown:
            shown = size
            sink(*(_end(stream) for stream in streams if stream))
