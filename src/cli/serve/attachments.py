"""Files that the user attaches to a message in the app.

The page sends the bytes, because a browser does not say where a file lies. They wait in a folder
of the chat that is open, and move to the saved chat with the message, so that deleting the chat
removes them too. A name is only ever used as the last part of a path that is made here.
"""

from __future__ import annotations

import os
import re
import secrets
import shutil
import tempfile
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MAX_FILE_BYTES = 25 * 1024 * 1024
MAX_FILES = 10  # with one message
_MAX_WAITING_BYTES = 200 * 1024 * 1024
_MAX_NAME_CHARS = 120
_RESERVED = re.compile(r"(?i)(con|prn|aux|nul|com\d|lpt\d)(\..*)?")


class FileRefused(Exception):
    """The file cannot be attached; the text says why."""


class FileGone(FileRefused):
    """The file does not wait here any more, for example because its chat was closed since."""


@dataclass(frozen=True)
class Attached:
    id: str
    path: Path
    size: int
    kind: str  # image, text, the name of a document type, or what else it is
    readable: bool  # if the model gets what is in it, and not only its path

    def shown(self) -> dict[str, Any]:
        """What the page is told. No path in it."""
        return {
            "id": self.id,
            "name": self.path.name,
            "size": self.size,
            "kind": self.kind,
            "readable": self.readable,
        }


def clean_name(name: str) -> str:
    """A file name that every system takes, with its ending kept."""
    last = re.split(r"[/\\]", name)[-1]
    kept = "".join(c if c.isprintable() and c not in '<>:"|?*' else "_" for c in last)
    kept = kept.lstrip().rstrip(" .") or "file"
    stem, dot, ending = kept.rpartition(".")
    if dot and len(ending) <= 10:
        kept = f"{stem[: _MAX_NAME_CHARS - 11]}.{ending}"
    kept = kept[:_MAX_NAME_CHARS]
    while len(kept.encode()) > 240:  # a file system counts bytes
        kept = kept[1:]
    return f"_{kept}" if _RESERVED.fullmatch(kept) else kept


def _kind(path: Path) -> tuple[str, bool]:
    from cli.file_kinds import document_kind, not_text
    from cli.tui.paste_drop import looks_like_text
    from processing.vision.images import attach

    if not attach(path):
        return "image", True
    if kind := document_kind(path):
        return kind, True
    if what := not_text(path):
        return what, False
    if not looks_like_text(path):
        return "text that is not UTF-8", False
    return "text", True


class Attachments:
    """The files of one open chat that wait for a message."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._folder: Path | None = None
        self._waiting: dict[str, Attached] = {}
        self._closed = False

    def add(self, name: str, data: bytes) -> Attached:
        """Keep a file until its message is sent. Raises FileRefused and OSError."""
        if not data:
            raise FileRefused("this file is empty")
        if len(data) > MAX_FILE_BYTES:
            raise FileRefused(
                f"a file can have {MAX_FILE_BYTES // 1024 // 1024} MB at most"
            )
        with self._lock:
            if self._closed:  # while the file was on its way
                raise FileGone("the chat was closed; attach the file again")
            if (
                sum(file.size for file in self._waiting.values()) + len(data)
                > _MAX_WAITING_BYTES
            ):
                raise FileRefused(
                    "too many files wait in this chat; send or remove some first"
                )
            if self._folder is None:
                self._folder = Path(tempfile.mkdtemp(prefix="sophon-files-"))
            file_id = f"att_{secrets.token_hex(6)}"
            path = self._folder / file_id / clean_name(name)
            path.parent.mkdir(mode=0o700)
            path.write_bytes(data)
            kind, readable = _kind(path)
            self._waiting[file_id] = file = Attached(
                file_id, path, len(data), kind, readable
            )
            return file

    def remove(self, file_id: str) -> None:
        """Forget a file that the user took back."""
        with self._lock:
            file = self._waiting.pop(file_id, None)
        if file is not None:
            shutil.rmtree(file.path.parent, ignore_errors=True)

    def any(self) -> bool:
        """If a file waits."""
        with self._lock:
            return bool(self._waiting)

    def name(self, file_id: str) -> str:
        with self._lock:
            file = self._waiting.get(file_id)
        return file.path.name if file is not None else ""

    def check(self, ids: list[str]) -> None:
        """Raise FileRefused unless all of them wait here."""
        with self._lock:
            if len(ids) > MAX_FILES:
                raise FileRefused(f"a message can take {MAX_FILES} files at most")
            if len(set(ids)) != len(ids) or any(i not in self._waiting for i in ids):
                raise FileGone("a file is not here any more; attach it again")

    def take(self, ids: list[str], chat: Path | None) -> list[Attached]:
        """The files for a message, moved to the folder of the saved chat when there is one."""
        with self._lock:
            files = [self._waiting.pop(i) for i in ids if i in self._waiting]
        if chat is None or not chat.is_dir():
            return files
        return [_moved(file, chat / "files" / file.id) for file in files]

    def close(self) -> None:
        with self._lock:
            self._closed = True
            folder, self._folder = self._folder, None
            self._waiting.clear()
        if folder is not None:
            shutil.rmtree(folder, ignore_errors=True)


def _moved(file: Attached, folder: Path) -> Attached:
    try:
        folder.parent.mkdir(mode=0o700, exist_ok=True)
        shutil.move(os.fspath(file.path.parent), folder)
    except OSError:
        return file  # it can still be read where it is, as long as the chat is open
    path = folder / file.path.name
    kind, readable = _kind(path)  # an image is known by its path
    return Attached(file.id, path, file.size, kind, readable)
