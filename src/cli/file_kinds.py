"""What kind of file a path is, for the tools that show text: a document with a reader of its own, or
one whose bytes say nothing to a model."""

from __future__ import annotations

from pathlib import Path

from cli.office_text import read_office
from cli.pdf_text import is_pdf, page_number, read_pdf

_HEAD_BYTES = 8192  # git looks as far for the same question
_OFFICE = {
    **dict.fromkeys((".docx", ".docm", ".dotx", ".dotm"), "Word"),
    **dict.fromkeys((".xlsx", ".xlsm", ".xltx", ".xltm"), "Excel"),
    **dict.fromkeys((".pptx", ".pptm", ".ppsx", ".ppsm", ".potx", ".potm"), "PowerPoint"),
}  # fmt: skip
_ZIP, _LEGACY = b"PK\x03\x04", b"\xd0\xcf\x11\xe0"
_UTF_16 = (b"\xff\xfe", b"\xfe\xff")
_WORDS = (b"GIF8", b"ID3", b"fLaC", b"OggS")  # a text can start with these too
_STARTS = (
    (b"\x89PNG", "an image"),
    (b"\xff\xd8\xff", "an image"),
    (b"GIF8", "an image"),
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
    """PDF, Word, Excel or PowerPoint, when the file starts as one does."""
    if is_pdf(path):
        return "PDF"
    kind = _OFFICE.get(path.suffix.lower())
    return kind if kind and _head(path).startswith((_ZIP, _LEGACY)) else None


def read_document(path: Path, kind: str, page: object) -> str:
    """The text of a document from a page or part on. Raises ValueError and OSError."""
    if kind == "PDF":
        return read_pdf(path, page_number(page))
    return read_office(path, kind, page_number(page))


def not_text(path: Path) -> str | None:
    """What the file is, when it is not text. None: it is, or it cannot be opened."""
    head = _head(path)
    for start, name in _STARTS:
        if head.startswith(start) and (start not in _WORDS or b"\0" in head):
            return name
    if head[:4] == b"RIFF" and head[8:12] in (b"WEBP", b"WAVE"):
        return "an image" if head[8:12] == b"WEBP" else "an audio file"
    if head.startswith(_UTF_16):
        return "in UTF-16 and not in UTF-8"
    return "a binary file" if b"\0" in head else None
