"""Keys pressed while a turn runs: Esc or Ctrl+C asks the turn to stop.

On a POSIX terminal the tty is put in cbreak mode with ISIG off, so Ctrl+C arrives as a byte
and the view decides what it means. The stop is then the same soft stop as the TUI's Esc: the
tool loop ends before its next tool call and keeps what it has. Elsewhere nothing is watched and
Ctrl+C keeps its signal behaviour.
"""

from __future__ import annotations

import os
import select
import threading
from collections.abc import Callable

ESC = "esc"
CTRL_C = "ctrl-c"

_POLL_SECONDS = 0.05
_JOIN_SECONDS = 1.0


def key_for(data: bytes) -> str | None:
    """The key a raw read means, or None. A lone ESC byte is Esc; arrow keys and other escape
    sequences start with ESC and carry more bytes, so they are not Esc."""
    if data == b"\x1b":
        return ESC
    if b"\x03" in data:
        return CTRL_C
    return None


def watch_supported(fd: int | None) -> bool:
    """True when a key watcher can run on fd: POSIX and a terminal."""
    if fd is None or os.name != "posix":
        return False
    try:
        return os.isatty(fd)
    except OSError:
        return False


class KeyWatcher:
    """Reads keys from a terminal on a thread and passes each to on_key until stop()."""

    def __init__(self, fd: int, on_key: Callable[[str], None]) -> None:
        self._fd = fd
        self._on_key = on_key
        self._saved: list | None = None
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None

    def start(self) -> None:
        """Put the terminal in cbreak mode without signals and start reading."""
        import termios
        import tty

        self._saved = termios.tcgetattr(self._fd)
        tty.setcbreak(self._fd)
        attrs = termios.tcgetattr(self._fd)
        attrs[3] &= ~termios.ISIG
        termios.tcsetattr(self._fd, termios.TCSANOW, attrs)
        self._stop.clear()
        self._thread = threading.Thread(
            target=self._read, name="inline-keys", daemon=True
        )
        self._thread.start()

    def stop(self) -> None:
        """Stop reading and give the terminal back as it was."""
        import termios

        self._stop.set()
        if self._thread is not None:
            self._thread.join(timeout=_JOIN_SECONDS)
            self._thread = None
        if self._saved is not None:
            termios.tcsetattr(self._fd, termios.TCSADRAIN, self._saved)
            self._saved = None

    def _read(self) -> None:
        while not self._stop.is_set():
            try:
                ready, _, _ = select.select([self._fd], [], [], _POLL_SECONDS)
                if not ready:
                    continue
                key = key_for(os.read(self._fd, 32))
            except OSError:
                return  # the terminal went away: nothing more to watch
            if key is not None:
                self._on_key(key)
