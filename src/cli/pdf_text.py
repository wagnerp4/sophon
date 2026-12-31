"""The text of a PDF, for editor_read.

A PDF can come from anyone, and the library that parses it is native code. So it runs in a process
of its own with a time limit: this file, started as a script, gets the bytes on stdin and prints one
JSON object. A file that crashes or stalls the parser ends that process, not the chat.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

MAX_BYTES = 64 * 1024 * 1024
TIMEOUT_S = 20.0
# Below the cap of editor_read, so that the header and the note about more pages are never cut off.
MAX_CHARS = 11_000
_MARK = b"%PDF-"
_HEAD_BYTES = 1024
_NO_TEXT = "(no text on this page; it may be a scan)"
# What a Python process needs to start. Not the rest: the environment holds the user's keys.
_ENV_NAMES = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "LD_LIBRARY_PATH")


class PdfError(ValueError):
    """The document cannot be read. The text says why."""


def is_pdf(path: Path) -> bool:
    """Whether the file starts as a PDF does. False for anything that cannot be opened."""
    try:
        if not path.is_file():
            return False
        with path.open("rb") as handle:
            head = handle.read(_HEAD_BYTES)
    except OSError:
        return False
    # Readers accept bytes before the mark. In a file of another name it may just be mentioned.
    return head.lstrip().startswith(_MARK) or (
        path.suffix.lower() == ".pdf" and _MARK in head
    )


def page_number(value: object) -> int:
    """The page a model asked for: 1 when it named none. Raises PdfError."""
    if value is None or value == "":
        return 1
    try:
        number = int(str(value).strip())
    except ValueError:
        number = 0
    if number < 1:
        raise PdfError("page must be a whole number from 1")
    return number


def read_pdf(path: Path, first: int = 1) -> str:
    """The text from page first on, as many pages as fit, with a note on how to read the rest.

    Raises PdfError, and OSError when the file cannot be opened."""
    with path.open("rb") as handle:
        data = handle.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise PdfError(f"the PDF is larger than {MAX_BYTES // (1024 * 1024)} MB")
    found = _extract(data, first)
    count = found["pages"]
    lines = [f"{path.name} (PDF, {count} page{'' if count == 1 else 's'}, text only)"]
    for number, text in enumerate(found["text"], start=first):
        lines += [_page_mark(number), text]
    if found["cut"]:
        lines.append(f"(page {first} is longer than this; the rest of it is left out)")
    after = first + len(found["text"])
    if after <= count:
        lines.append(f"(more pages follow: call editor_read again with page={after})")
    return "\n".join(lines)


def _page_mark(number: int) -> str:
    return f"--- page {number} ---"


def _extract(data: bytes, first: int) -> dict[str, Any]:
    return run_parser(Path(__file__), data, first, "PDF", _is_answer)


def run_parser(
    script: Path,
    data: bytes,
    page: int,
    what: str,
    is_answer: Callable[[object], bool],
    *more: str,
) -> dict[str, Any]:
    """What the script prints for a file, when run in a process of its own that gets the file on
    stdin, the page, how much text fits, and more. what: the word for the file. Raises PdfError."""
    argv = [
        sys.executable,
        "-I",
        str(script.resolve()),
        str(page),
        str(MAX_CHARS),
        *more,
    ]
    try:
        done = subprocess.run(
            argv,
            input=data,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            timeout=TIMEOUT_S,
            check=False,
            env={name: os.environ[name] for name in _ENV_NAMES if name in os.environ},
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
    except subprocess.TimeoutExpired as exc:
        raise PdfError(
            f"reading the {what} took longer than {TIMEOUT_S:g} seconds"
        ) from exc
    try:
        found = json.loads(done.stdout)
    except (ValueError, RecursionError) as exc:
        raise PdfError(f"the {what} is damaged and could not be read") from exc
    if isinstance(found, dict) and isinstance(found.get("error"), str):
        raise PdfError(found["error"])
    if not is_answer(found):  # a parser that was taken over could print anything
        raise PdfError(f"the {what} is damaged and could not be read")
    return found


def _is_answer(found: object) -> bool:
    """Whether this is what _pages returns for a PDF that could be read."""
    if not isinstance(found, dict):
        return False
    texts = found.get("text")
    return (
        type(found.get("pages")) is int
        and type(found.get("cut")) is bool
        and isinstance(texts, list)
        and bool(texts)
        and all(isinstance(text, str) for text in texts)
    )


def _pages(data: bytes, first: int, limit: int) -> dict[str, Any]:
    """What the child prints: the page count and the text of the pages that fit, or an error."""
    try:
        import pymupdf
    except ImportError:
        return {
            "error": "reading a PDF needs pymupdf. Install the tui extra (uv sync --extra tui)"
        }
    doc = pymupdf.open(stream=data, filetype="pdf")
    if doc.needs_pass:
        return {"error": "the PDF is locked with a password"}
    count = doc.page_count
    if count < 1:
        return {"error": "the PDF has no pages"}
    if first > count:
        return {"error": f"the PDF has only {count} page{'' if count == 1 else 's'}"}
    texts: list[str] = []
    room = limit
    for index in range(first - 1, count):
        text = _tidy(doc[index].get_text("text", sort=True)) or _NO_TEXT
        size = len(text) + len(_page_mark(index + 1)) + 2  # 2: the ends of the lines
        if texts and size > room:
            break
        texts.append(text[:room])
        if len(text) > room:
            return {"pages": count, "text": texts, "cut": True}
        room -= size
    return {"pages": count, "text": texts, "cut": False}


def _tidy(text: str) -> str:
    """The text without the padding that only draws the layout, and safe to write as UTF-8."""
    text = re.sub(r" {4,}", "   ", text.replace("\0", ""))  # three still show a column
    text = re.sub(r"\s*\n\s*\n\s*", "\n\n", text).strip()
    return text.encode("utf-8", "replace").decode("utf-8")


def _child() -> None:
    # The library prints its warnings to stdout, where only the answer belongs.
    answer = os.dup(1)
    os.dup2(2, 1)
    try:
        found = _pages(sys.stdin.buffer.read(), int(sys.argv[1]), int(sys.argv[2]))
    # Whatever fails in the parser is the file's fault, and the user is told.
    except Exception as exc:  # noqa: BLE001
        found = {"error": f"the PDF could not be read ({type(exc).__name__})"}
    with os.fdopen(answer, "w", encoding="utf-8") as out:
        json.dump(found, out)


if __name__ == "__main__":
    _child()
