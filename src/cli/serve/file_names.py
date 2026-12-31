"""The files of the project that an @name can mean, for the suggestions in the message box."""

from __future__ import annotations

import os
import threading
import time
from pathlib import Path

MAX_SUGGESTIONS = 8
_MAX_NAMES = 50_000
_MAX_QUERY_CHARS = 300
_KEEP_SECONDS = 10.0
_WALK_SECONDS = 2.0


class FileNames:
    """Looks up names by a part of them. The list is read again when it is older than some seconds."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._root: Path | None = None
        self._names: list[str] = []
        self._read_at = 0.0

    def find(self, root: Path, part: str) -> list[str]:
        """The best names, seen from root, written as an @name takes them. Never raises."""
        part = part[:_MAX_QUERY_CHARS].replace("\\", "/").lower()
        names = [name for name in self._all(root) if _can_be_typed(name)]
        ranked = sorted(
            (rank, len(name), name)
            for name in names
            if (rank := _rank(name, part)) is not None
        )
        found: list[str] = []
        for _rank_, _length, name in ranked:
            if _is_there(root, name):
                found.append(name)
                if len(found) == MAX_SUGGESTIONS:
                    break
        return found

    def ending(self, root: Path, end: str) -> list[str]:
        """The files whose path ends with these parts, such as "serve/app.py". Never raises."""
        return [name for name in _ends_with(self._all(root), end) if name.isprintable() and _is_there(root, name)]

    def _all(self, root: Path) -> list[str]:
        with self._lock:
            if self._root != root or time.monotonic() - self._read_at > _KEEP_SECONDS:
                self._names = _listed(root)
                self._root, self._read_at = root, time.monotonic()
            return self._names


def _ends_with(names: list[str], end: str) -> list[str]:
    return [name for name in names if name == end or name.endswith(f"/{end}")]


def _rank(name: str, part: str) -> int | None:
    """Lower is better, None is no match. Without a part, what lies on top comes first."""
    if not part:
        return name.count("/")
    whole = name.lower()
    last = whole.rpartition("/")[2]
    if last.startswith(part):
        return 0
    if whole.startswith(part):
        return 1
    if part in last:
        return 2
    return 3 if part in whole else None


def _can_be_typed(name: str) -> bool:
    """An @name ends at a space, a mark at its end belongs to the sentence, and quotes around it go."""
    ends = name.endswith((".", ",", ";", ":", ")", "'", '"'))
    return name.isprintable() and " " not in name and not ends and name[0] not in "'\""


def _is_there(root: Path, name: str) -> bool:
    """git also lists a file that was deleted, and a link can lead out of the project."""
    path = root / name
    try:
        return path.is_file() and path.resolve().is_relative_to(root.resolve())
    except (OSError, RuntimeError):
        return False


def _listed(root: Path) -> list[str]:
    from integrations.git_diff import DiffError, git_names

    try:
        names, _more = git_names(
            root, "ls-files", "-z", "--cached", "--others", "--exclude-standard"
        )
    except (DiffError, OSError):
        return _walked(root)  # no git, or not a checkout
    return list(dict.fromkeys(names))[:_MAX_NAMES]


def _walked(root: Path) -> list[str]:
    from cli.tui.paste_drop import SKIP_SCAN_DIRS

    end = time.monotonic() + _WALK_SECONDS
    names: list[str] = []
    for folder, folders, files in os.walk(root):
        folders[:] = sorted(name for name in folders if name not in SKIP_SCAN_DIRS)
        inner = Path(folder).relative_to(root).as_posix()
        names.extend(name if inner == "." else f"{inner}/{name}" for name in files)
        if len(names) >= _MAX_NAMES or time.monotonic() > end:
            break
    return names[:_MAX_NAMES]
