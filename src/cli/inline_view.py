"""The inline terminal view: the chat drawn in the normal scrollback, with no full-screen app.

Display comes from the event stream (an in-process tap on the session's event log), so the view
holds no state the events do not carry. Input comes from ChatIo: text output goes to the
renderer, the model's replies are plain text, and a permission request is answered with 1, 2,
3 or e on a line. Approvals without a terminal deny, as the chat always has.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import textwrap
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any, Self, TextIO

from cli.approval_registry import summary_cut
from cli.chat_events import event_listeners
from cli.inline_keys import CTRL_C, KeyWatcher, watch_supported
from cli.inline_model import InlineModel
from cli.inline_render import (
    InlineRenderer,
    detect_color_level,
    enable_vt_output,
    unicode_ok,
)
from cli.session_io import ChatIo, current_turn_cancel
from harness.approval import (
    DECISION_DENY,
    DECISION_ONCE,
    DECISION_PERSIST,
    PermissionRequest,
)

# The prompt takes a choice only after this many seconds: a key pressed as the prompt appears
# is ignored, as the Textual prompt ignores keys that arrive in its first moments.
QUIET_SECONDS = 0.7
_TICK_SECONDS = 1.0
_GIT_TIMEOUT_S = 3.0
_REPLY_WIDTH = 79


def git_branch(root: str) -> str | None:
    """The current branch of the project, or None outside a repository or without git."""
    if not root:
        return None
    try:
        proc = subprocess.run(
            ["git", "-C", root, "branch", "--show-current"],
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    name = proc.stdout.strip()
    return name if proc.returncode == 0 and name else None


class InlineView:
    """One inline view of one chat. Use it as a context manager around the chat loop."""

    def __init__(
        self,
        out: TextIO,
        *,
        env: Mapping[str, str],
        ansi: bool,
        prompt_tty: bool,
        encoding: str | None,
        ask: Callable[[str], str] = input,
        clock: Callable[[], float] = time.time,
        branch_of: Callable[[str], str | None] = git_branch,
        width: int | Callable[[], int] = 80,
        key_fd: int | None = None,
    ) -> None:
        self._out = out
        self._prompt_tty = prompt_tty
        self._key_fd = key_fd  # the terminal the keys are read from; None: no key watch
        self._ask = ask
        self._clock = clock
        self._branch_of = branch_of
        unicode = unicode_ok(encoding)
        level = detect_color_level(env, is_tty=ansi)
        keys_on = watch_supported(key_fd)
        self.model = InlineModel(
            unicode=unicode, stop_hint="esc or ctrl+c" if keys_on else "ctrl+c"
        )
        self.renderer = InlineRenderer(
            out, level=level, unicode=unicode, width=width, live=ansi
        )
        self._lock = threading.RLock()
        self._header_printed = False
        self._stop = threading.Event()
        self._ticker: threading.Thread | None = None
        self._listening: Any = None
        self._keys: KeyWatcher | None = None
        self._cancel: threading.Event | None = (
            None  # the turn's stop event, while it runs
        )
        self._turn_open = False
        self._stop_requested = False

    # -- lifecycle --------------------------------------------------------------------------

    def __enter__(self) -> Self:
        # Same thread as run_chat, which opens the session log: the listener is bound to it.
        self._listening = event_listeners(self.on_event)
        self._listening.__enter__()
        if self.renderer.live:
            self._ticker = threading.Thread(
                target=self._tick, name="inline-view", daemon=True
            )
            self._ticker.start()
        return self

    def __exit__(self, *_exc: object) -> None:
        self._stop_keys()
        self._stop.set()
        if self._ticker is not None:
            self._ticker.join(timeout=2.0)
        if self._listening is not None:
            self._listening.__exit__(None, None, None)
            self._listening = None
        with self._lock:
            self.renderer.write_lines(self.model.finish(self._clock()))
            self.renderer.set_live([])

    def _tick(self) -> None:
        while not self._stop.wait(_TICK_SECONDS):
            with self._lock:
                self._refresh_live()

    def _refresh_live(self) -> None:
        self.renderer.set_live(self.model.live(self._clock()))

    # -- events -----------------------------------------------------------------------------

    def on_event(self, record: Mapping[str, Any]) -> None:
        """The event tap: fold one record into the model and draw what it made final."""
        kind = record.get("type")
        with self._lock:
            lines = self.model.apply(record)
            if kind == "session.start" and not self._header_printed:
                self._header_printed = True
                root = str(record.get("data", {}).get("project_root") or "")
                branch = self._branch_of(root)
                lines = (*self.model.header(branch=branch), *lines)
            self.renderer.write_lines(lines)
            self._refresh_live()
            if kind == "turn.start":
                self._turn_open = True
                self._cancel = current_turn_cancel()
                self._stop_requested = False
        # Outside the lock: the watcher's key handler takes it, so joining the watcher here would wait on it.
        if (
            kind == "turn.start"
            and self._cancel is not None
            and watch_supported(self._key_fd)
        ):
            self._start_keys()
        elif kind == "turn.end":
            self._turn_open = False
            self._stop_keys()

    # -- keys during a turn -----------------------------------------------------------------

    def _start_keys(self) -> None:
        if self._key_fd is None:
            return
        self._keys = KeyWatcher(self._key_fd, self._on_key)
        try:
            self._keys.start()
        except OSError as exc:
            self._keys = None
            self.write_text(f"(esc to stop is unavailable: {exc}; ctrl+c still stops)")

    def _stop_keys(self) -> None:
        if self._keys is not None:
            self._keys.stop()
            self._keys = None

    def _on_key(self, key: str) -> None:
        """Runs on the watcher's thread. The first Esc or Ctrl+C asks the turn to stop; a second
        Ctrl+C stops it now, as Ctrl+C did before this view."""
        if self._stop_requested:
            if key == CTRL_C:
                os.kill(os.getpid(), signal.SIGINT)
            return
        cancel = self._cancel
        if cancel is None:
            return
        self._stop_requested = True
        cancel.set()
        with self._lock:
            self.model.request_stop()
            self._refresh_live()

    # -- ChatIo -----------------------------------------------------------------------------

    def io(self) -> ChatIo:
        """The ChatIo a chat session uses while this view is on."""
        return ChatIo(
            emit=self.write_text,
            on_assistant=self.write_reply,
            on_step=_ignore,
            on_heartbeat_end=_ignore_end,
            on_clear=_ignore_end,
            on_permission=self.answer_permission,
        )

    def write_text(self, text: str) -> None:
        with self._lock:
            self.renderer.write_text(text)

    def write_reply(self, text: str, trace: object | None = None) -> None:
        """The model's answer: plain text, wrapped to the view width, with a blank line before."""
        del trace  # the tool lines already show the trace, from the events
        body: list[str] = []
        for paragraph in str(text).splitlines() or [""]:
            body.extend(textwrap.wrap(paragraph, _REPLY_WIDTH) or [""])
        with self._lock:
            self.renderer.write_text("\n".join(["", *body]))

    def answer_permission(self, request: object) -> str:
        """Ask for a choice on a line. Returns once, persist or deny. Without a terminal: deny."""
        if not isinstance(request, PermissionRequest) or not self._prompt_tty:
            return DECISION_DENY
        self._stop_keys()  # the prompt reads a line: the terminal goes back to normal first
        with self._lock:
            self.renderer.pause_live()
        try:
            return self._read_choice(request)
        finally:
            with self._lock:
                self.renderer.resume_live()
            if (
                self._turn_open
                and self._cancel is not None
                and watch_supported(self._key_fd)
            ):
                self._start_keys()

    def _read_choice(self, request: PermissionRequest) -> str:
        cut = summary_cut(request)
        persist = request.persist_offered and not cut
        hint = "3" if cut else "1/2/3/e" if persist else "1/3/e"
        opened = self._clock()
        while True:
            try:
                raw = self._ask(f"permission [{hint}]: ").strip().lower()
            except EOFError:
                return DECISION_DENY
            if self._clock() - opened < QUIET_SECONDS:
                continue
            if raw == "1" and not cut:
                return DECISION_ONCE
            if raw == "2" and persist:
                return DECISION_PERSIST
            if raw == "3":
                return DECISION_DENY
            if raw == "e":
                # Editing a command is not in the terminal view yet: the call is declined.
                self.write_text("(edit is not in the terminal view yet: declined)")
                return DECISION_DENY
            if cut:
                self.write_text("(too long to show in full: it can only be declined)")
                continue
            if raw == "2":
                self.write_text("(always allow is not offered for this call)")
                continue
            self.write_text(f"enter {hint}")


def _ignore(_step: object) -> None:
    return None


def _ignore_end() -> None:
    return None


def stdio_view(
    *,
    out: TextIO | None = None,
    inp: TextIO | None = None,
    env: Mapping[str, str] | None = None,
) -> InlineView:
    """The view on the process's own terminal, with colour, live lines and prompts as the stream
    allows. A pipe gets plain final lines; Windows consoles get VT processing when they take it."""
    stream = out if out is not None else sys.stdout
    stdin = inp if inp is not None else sys.stdin
    is_tty = _isatty(stream)
    ansi = is_tty and enable_vt_output()
    prompt_tty = _isatty(stdin)
    return InlineView(
        stream,
        env=env if env is not None else os.environ,
        ansi=ansi,
        prompt_tty=prompt_tty,
        width=lambda: _columns(stream),
        encoding=getattr(stream, "encoding", None),
        key_fd=_fileno(stdin) if prompt_tty else None,
    )


def _columns(stream: object) -> int:
    """The terminal's width now: it may have been resized. 80 when it has none."""
    try:
        return os.get_terminal_size(stream.fileno()).columns or 80  # type: ignore[attr-defined]
    except (AttributeError, ValueError, OSError):
        return 80


def _fileno(stream: object) -> int | None:
    try:
        return stream.fileno()  # type: ignore[attr-defined]
    except (AttributeError, ValueError, OSError):
        return None


def _isatty(stream: object) -> bool:
    try:
        return bool(stream.isatty())  # type: ignore[attr-defined]
    except (AttributeError, ValueError):
        return False
