"""Put back the policy and hook files that a full-mode shell command changed.

The confined profiles keep .sophon read-only in the operating system (bubblewrap, Landlock,
Seatbelt). `full` runs a command as the user with nothing in between, so no mount can stop a write
there. The guard reads the protected files before a model's shell command and writes back any that
differ after it exits. It does not cover a process the command leaves running, and it does not run
for the human's own shell (`!`). Sophon's own writes (option 2, /sandbox persist) happen outside a
command, so they are never put back; what the user can change at any time goes through user_write.
"""

from __future__ import annotations

import logging
import os
import shutil
import stat
import threading
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from weakref import WeakSet

_log = logging.getLogger(__name__)

_ABSENT = "absent"
_FILE = "file"
_OTHER = "other"  # a folder, a link or a device: not a file the guard can put back
_UNREADABLE = "unreadable"


@dataclass(frozen=True)
class _State:
    kind: str
    data: bytes = b""


def _state(path: Path) -> _State:
    """What the path holds now. lstat: a link is never followed to the file it names."""
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return _State(_ABSENT)
    except OSError:
        return _State(_UNREADABLE)
    if not stat.S_ISREG(info.st_mode):
        return _State(_OTHER)
    try:
        with open(path, "rb") as handle:
            return _State(_FILE, handle.read())
    except OSError:
        return _State(_UNREADABLE)


def _display(path: Path) -> str:
    return f"{path.parent.name}/{path.name}"  # .sophon/hooks.yaml, also for the user's ~/.sophon


def _clear(path: Path) -> None:
    """Remove whatever the command left at path: a file, a link (not its target) or a folder."""
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path)
    elif os.path.lexists(path):
        os.unlink(path)


def _put_back(path: Path, before: _State) -> str:
    """Restore one path to its state before the command. "" when done, else the reason it was not."""
    if before.kind in (_OTHER, _UNREADABLE):
        return ""  # the guard never knew its bytes: nothing it can restore
    try:
        _clear(path)
        if before.kind == _ABSENT:
            return ""
        path.parent.mkdir(parents=True, exist_ok=True)
        with open(path, "wb") as handle:
            handle.write(before.data)
        return ""
    except OSError as exc:
        return f"{_display(path)}: {exc.strerror or type(exc).__name__}"


_WRITING = threading.RLock()
_guards: WeakSet[PolicyGuard] = WeakSet()


@contextmanager
def user_write(path: Path, data: bytes | None) -> Iterator[None]:
    """Write a protected file for the user in this block, or remove it for None. A command that runs meanwhile, in any chat
    of this process, does not make a guard put the old text back."""
    with _WRITING:
        yield
        for guard in _guards:
            guard.accept(path, _State(_ABSENT) if data is None else _State(_FILE, data))


class PolicyGuard:
    """Snapshot of the protected files taken before one shell command."""

    def __init__(self, paths: Iterable[Path]) -> None:
        with _WRITING:
            self._before = {Path(path): _state(Path(path)) for path in paths}
            _guards.add(self)

    def accept(self, path: Path, state: _State) -> None:
        """This is what the file is to hold now."""
        if path in self._before:
            self._before[path] = state

    def revert_changes(self) -> str:
        """Put back every protected file that differs from the snapshot. "" when none changed.

        The text names the files restored and the ones that could not be, so the model is told
        why a file it wrote is not there.
        """
        with _WRITING:
            return self._revert()

    def _revert(self) -> str:
        restored: list[str] = []
        failed: list[str] = []
        for path, before in self._before.items():
            if _state(path) == before:
                continue
            problem = _put_back(path, before)
            if problem:
                failed.append(problem)
            else:
                restored.append(_display(path))
        if not restored and not failed:
            return ""
        if restored:
            _log.warning(
                "shell command changed policy files; put back: %s", ", ".join(restored)
            )
        parts = []
        if restored:
            parts.append(
                "policy files changed by this command were put back: "
                + ", ".join(restored)
                + ". The model cannot change them; the human does, from the chat or the shell."
            )
        if failed:
            parts.append(
                "policy files that could not be put back: " + "; ".join(failed)
            )
        return "\n".join(parts)
