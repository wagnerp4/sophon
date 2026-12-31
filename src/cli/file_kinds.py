"""What kind of file a path is, for the tools that show text: a document with a reader of its own, or
one whose bytes say nothing to a model."""

from __future__ import annotations

from pathlib import Path

from cli.office_text import file_bytes, read_office
from cli.page_text import read_page
from cli.pdf_text import MAX_CHARS, is_pdf, page_number, read_pdf

_HEAD_BYTES = 8192  # git looks as far for the same question
_OFFICE = {
    **dict.fromkeys((".docx", ".docm", ".dotx", ".dotm"), "Word"),
    **dict.fromkeys((".xlsx", ".xlsm", ".xltx", ".xltm"), "Excel"),
    **dict.fromkeys((".pptx", ".pptm", ".ppsx", ".ppsm", ".potx", ".potm"), "PowerPoint"),
}  # fmt: skip
_WEB = (".html", ".htm", ".xhtml")
# These are text files too: their source can be read and edited.
SOURCE_KINDS = frozenset(("HTML", "Jupyter"))
_ZIP, _LEGACY = b"PK\x03\x04", b"\xd0\xcf\x11\xe0"
_UTF_16 = (b"\xff\xfe", b"\xfe\xff")
_WORDS = (b"GIF8", b"BM", b"ID3", b"fLaC", b"OggS")  # a text can start with these too
IMAGE = "an image"
_STARTS = (
    (b"\x89PNG", IMAGE),
    (b"\xff\xd8\xff", IMAGE),
    (b"GIF8", IMAGE),
    (b"II*\0", IMAGE),
    (b"MM\0*", IMAGE),
    (b"BM", IMAGE),
    (b"ID3", "an audio file"),
    (b"fLaC", "an audio file"),
    (b"OggS", "an audio file"),
    (_ZIP, "a ZIP archive"),
    (b"\x1f\x8b", "a packed file"),
    (_LEGACY, "a file in the old Office format"),
    (b"SQLite format 3\0", "a database"),
)


def _head(path: Path) -> bytes:
    """The first bytes, or none for anything that is not a file or cannot be opened."""
    try:
        if not path.is_file():
            return b""
        with path.open("rb") as handle:
            return handle.read(_HEAD_BYTES)
    except OSError:
        return b""


def document_kind(path: Path) -> str | None:
    """What the file is read as, by its name and its start: PDF, Word, Excel, PowerPoint, EPUB,
    Jupyter, or HTML. A web page whose source fits into one answer is no document but a text."""
    if is_pdf(path):
        return "PDF"
    ending = path.suffix.lower()
    if ending in _WEB:
        return "HTML" if _long_or_utf_16(path) else None
    if ending == ".ipynb":
        start = _head(path).removeprefix(b"\xef\xbb\xbf").lstrip()
        return "Jupyter" if start.startswith(b"{") else None
    if ending == ".epub":
        return "EPUB" if _head(path).startswith(_ZIP) else None
    kind = _OFFICE.get(ending)
    return kind if kind and _head(path).startswith((_ZIP, _LEGACY)) else None


def _long_or_utf_16(path: Path) -> bool:
    head = _head(path)
    if not_text(path) and not head.startswith(_UTF_16):
        return False
    try:
        return bool(head) and (
            path.stat().st_size > MAX_CHARS or head.startswith(_UTF_16)
        )
    except OSError:
        return False


def read_document(path: Path, kind: str, page: object, text: str | None = None) -> str:
    """The text of a document from a page or part on. text: for the SOURCE_KINDS, what the file
    will hold when that is not on the disk yet. Raises ValueError and OSError."""
    if kind == "PDF":
        return read_pdf(path, page_number(page))
    if kind in SOURCE_KINDS or kind == "EPUB":
        data = file_bytes(path) if text is None else text.encode("utf-8", "replace")
        return read_page(path.name, data, kind, page_number(page))
    return read_office(path, kind, page_number(page))


def not_text(path: Path) -> str | None:
    """What the file is, when it is not text. None: it is, or it cannot be opened."""
    head = _head(path)
    for start, name in _STARTS:
        if head.startswith(start) and (start not in _WORDS or b"\0" in head):
            return name
    if head[:4] == b"RIFF" and head[8:12] in (b"WEBP", b"WAVE"):
        return IMAGE if head[8:12] == b"WEBP" else "an audio file"
    if head.startswith(_UTF_16):
        return "in UTF-16 and not in UTF-8"
    return "a binary file" if b"\0" in head else None
