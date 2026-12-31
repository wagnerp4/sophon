"""The text of a PDF, for editor_read.

A PDF can come from anyone, and the library that parses it is native code. So it runs in a process
of its own with a time limit: this file, started as a script, gets the bytes on stdin and prints one
JSON object. A file that crashes or stalls the parser ends that process, not the chat.
"""

from __future__ import annotations

import base64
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
_SEEN = "(this page is shown as a picture with this result)"
_LONGEST_SIDE = 1600  # dots of a picture; the models shrink larger ones anyway
_FEW = 200  # characters: a scan can have a stamp or a page number as text
# What a Python process needs to start. Not the rest: the environment holds the user's keys.
_ENV_NAMES = ("PATH", "SYSTEMROOT", "TEMP", "TMP", "TMPDIR", "LD_LIBRARY_PATH")


class PdfError(ValueError):
    """The document cannot be read. The text says why."""


class SlowError(PdfError):
    """The parser was stopped after TIMEOUT_S."""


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
    return read_pdf_pages(path, first)[0]


def read_pdf_pages(
    path: Path, first: int = 1, pictures: int = 0
) -> tuple[str, dict[int, str]]:
    """What read_pdf returns, and pictures (JPEG, in base64) of the scanned pages in it by their
    number. It ends before there are more of them than pictures."""
    data = content(path, "PDF")
    try:
        found = _extract(data, first, pictures)
    except SlowError:
        if not pictures:
            raise
        found = _extract(data, first)  # one page that takes long to draw must not cost the text
    count = found["pages"]
    pages = f"{count} page{'' if count == 1 else 's'}"
    seen = bool(found.get("pictures"))
    lines = [f"{path.name} (PDF, {pages}{'' if seen else ', text only'})"]
    for number, text in enumerate(found["text"], start=first):
        lines += [_page_mark(number), text]
    if found["cut"]:
        lines.append(f"(page {first} is longer than this; the rest of it is left out)")
    after = first + len(found["text"])
    if after <= count:
        lines.append(f"(more pages follow: call editor_read again with page={after})")
    return "\n".join(lines), dict(found.get("pictures", []))


def page_as_picture(path: Path, number: int) -> tuple[str, dict[int, str]]:
    """One page as it looks, for a chart or a layout. Raises as read_pdf."""
    data = content(path, "PDF")
    found = run_parser(Path(__file__), data, number, "PDF", _is_picture, "page")
    text = f"{path.name} (PDF, page {number} of {found['pages']} is shown as a picture with this result)"
    return text, {number: found["picture"]}


def content(path: Path, what: str) -> bytes:
    """The bytes of a file. what: the word for it. Raises PdfError when it is too large."""
    with path.open("rb") as handle:
        data = handle.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise PdfError(f"the {what} is larger than {MAX_BYTES // (1024 * 1024)} MB")
    return data


def _page_mark(number: int) -> str:
    return f"--- page {number} ---"


def _extract(data: bytes, first: int, pictures: int = 0) -> dict[str, Any]:
    more = ["text", str(pictures)] if pictures else []
    return run_parser(Path(__file__), data, first, "PDF", _is_answer, *more)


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
        raise SlowError(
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
        and _are_pictures(found.get("pictures", []))
    )


def _are_pictures(found: object) -> bool:
    return isinstance(found, list) and all(
        isinstance(one, list)
        and len(one) == 2
        and type(one[0]) is int
        and _is_base64(one[1])
        for one in found
    )


def _is_picture(found: object) -> bool:
    return (
        isinstance(found, dict)
        and type(found.get("pages")) is int
        and _is_base64(found.get("picture"))
    )


def _is_base64(value: object) -> bool:
    try:
        return isinstance(value, str) and bool(base64.b64decode(value, validate=True))
    except ValueError:
        return False


def _pages(
    data: bytes, first: int, limit: int, mode: str = "text", pictures: int = 0
) -> dict[str, Any]:
    """What the child prints: the page count and the text of the pages that fit, or an error. Mode
    "page" gives one picture instead."""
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
    if mode != "text":
        return {"pages": count, "picture": _picture(doc[first - 1])}
    texts: list[str] = []
    shown: list[tuple[int, str]] = []
    room = limit
    for index in range(first - 1, count):
        page = doc[index]
        text = _tidy(page.get_text("text", sort=True))
        scan = bool(pictures) and _is_scan(page, text)
        if scan and len(shown) == pictures:
            break
        if scan:
            text = f"{text}\n{_SEEN}".lstrip()
        text = text or _NO_TEXT
        size = len(text) + len(_page_mark(index + 1)) + 2  # 2: the ends of the lines
        if texts and size > room:
            break
        if scan:
            shown.append((index + 1, _picture(page)))
        texts.append(text[:room])
        if len(text) > room:
            return {"pages": count, "text": texts, "cut": True, "pictures": shown}
        room -= size
    return {"pages": count, "text": texts, "cut": False, "pictures": shown}


def _is_scan(page: Any, text: str) -> bool:
    """If the page says more as a picture: it has next to no text, and images cover half of it."""
    if not text:
        return True
    if len(text) > _FEW:
        return False
    images = (one["bbox"] for one in page.get_image_info())
    covered = sum(max(0, x1 - x0) * max(0, y1 - y0) for x0, y0, x1, y1 in images)
    return covered > abs(page.rect) / 2


def _picture(page: Any) -> str:
    import pymupdf

    zoom = _LONGEST_SIDE / max(page.rect.width, page.rect.height, 1)
    dots = page.get_pixmap(matrix=pymupdf.Matrix(zoom, zoom), alpha=False)
    if dots.colorspace is None or dots.colorspace.n != 3:
        dots = pymupdf.Pixmap(pymupdf.csRGB, dots)
    return base64.b64encode(dots.tobytes("jpeg", jpg_quality=85)).decode("ascii")


def _tidy(text: str) -> str:
    """The text without the padding that only draws the layout, and safe to write as UTF-8."""
    text = re.sub(r" {4,}", "   ", text.replace("\0", ""))  # three still show a column
    text = re.sub(r"\s*\n\s*\n\s*", "\n\n", text).strip()
    return text.encode("utf-8", "replace").decode("utf-8")


def _child() -> None:
    # The library prints its warnings to stdout, where only the answer belongs.
    answer = os.dup(1)
    os.dup2(2, 1)
    mode = sys.argv[3] if sys.argv[3:] else "text"
    try:
        found = _pages(
            sys.stdin.buffer.read(),
            int(sys.argv[1]),
            int(sys.argv[2]),
            mode,
            int(sys.argv[4]) if sys.argv[4:] else 0,
        )
    # Whatever fails in the parser is the file's fault, and the user is told.
    except Exception as exc:  # noqa: BLE001
        found = {"error": f"the PDF could not be read ({type(exc).__name__})"}
    with os.fdopen(answer, "w", encoding="utf-8") as out:
        json.dump(found, out)


if __name__ == "__main__":
    _child()
