"""The text of a web page, a Jupyter notebook or an e-book (EPUB), for editor_read.

They can come from anyone, so they are parsed in a process of its own, as Office files are
(cli.office_text): this file, started as a script, gets the bytes on stdin and prints one JSON
object. It uses only the standard library and modules of Sophon that do the same.
"""

from __future__ import annotations

import json
import posixpath
import re
import sys
import zipfile
from collections.abc import Iterator
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

if __name__ == "__main__":
    # The child starts without a way to Sophon's modules.
    sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cli.html_text import PageText, decoded
from cli.office_text import Archive, Line, OfficeError, counted, cut_part, read_parts

_MAX_OUTPUT = 2_000  # characters of what one cell of a notebook printed
_HIDDEN = "(text that the page hides is left out)"
_COLORS = re.compile(r"\x1b\[[0-?]*[ -/]*[@-~]")


def read_page(name: str, data: bytes, kind: str, part: int = 1) -> str:
    """The text of one part of a file that holds data. kind: "HTML", "Jupyter" or "EPUB".

    Raises ValueError."""
    note = "(made from the file; raw=true gives its source, which an edit needs)"
    if data.startswith((b"\xff\xfe", b"\xfe\xff")):
        note = "(made from the file, which is in UTF-16 and cannot be edited here)"
    note = "" if kind == "EPUB" else note
    if name.lower().endswith(".xhtml") and data.lstrip()[:1] == b"<":
        data = b"<?xml?>" + data  # which it may leave out, but the parser goes by it
    return read_parts(Path(__file__), name, data, kind, part, note)


# From here on: what runs in the child.


def _html(data: bytes) -> tuple[str, Iterator[Line]]:
    page = PageText().read(decoded(data))

    def lines() -> Iterator[Line]:
        if page.title:
            yield "", f"Title: {page.title}"
        yield from (("", line) for line in page.lines)
        if not page.lines:
            yield "", "(no text in this page; it may need its scripts to show any)"
        if page.hidden:
            yield "", _HIDDEN

    return "", lines()


class _Tags(HTMLParser):
    """The tags of an XML file without their namespace, and the text right after each. Takes what a
    strict parser refuses, and follows no entity."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: list[tuple[str, dict[str, str], str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        named = {name: value or "" for name, value in attrs}
        self.found.append((tag.rpartition(":")[2], named, ""))

    def handle_data(self, data: str) -> None:
        if self.found and not self.found[-1][2]:
            self.found[-1] = (*self.found[-1][:2], data.strip())


def _tags(archive: Archive, name: str) -> list[tuple[str, dict[str, str], str]]:
    parser = _Tags()
    parser.feed(decoded(archive.content(name)))
    parser.close()
    return parser.found


def _epub(data: bytes) -> tuple[str, Iterator[Line]]:
    archive = Archive(data)
    container = "META-INF/container.xml"
    if not archive.has(container):
        raise OfficeError("the file is not an e-book")
    books = [attrs.get("full-path", "") for tag, attrs, _ in _tags(archive, container) if tag == "rootfile"]  # fmt: skip
    book = next((unquote(name) for name in books if archive.has(unquote(name))), "")
    if not book:
        raise OfficeError("the e-book does not say what is in it")
    about: list[str] = []
    files: dict[str, tuple[str, str]] = {}
    order: list[str] = []
    for tag, attrs, text in _tags(archive, book):
        if tag in ("title", "creator") and text:
            about.append(f"{'Title' if tag == 'title' else 'By'}: {' '.join(text.split())}")  # fmt: skip
        elif tag == "item":
            files[attrs.get("id", "")] = _inside(book, attrs.get("href", "")), attrs.get("media-type", "")  # fmt: skip
        elif tag == "itemref":
            order.append(attrs.get("idref", ""))
    chapters = [files[at] for at in dict.fromkeys(order) if at in files]
    # A cover can be a picture.
    names = [name for name, kind in chapters if "html" in kind or "dtbook" in kind]
    locked = _locked(archive)
    if locked.intersection(name.lower() for name in names):
        raise OfficeError("the e-book is locked by its shop (DRM), so only its own reader opens it")  # fmt: skip

    def lines() -> Iterator[Line]:
        yield from (("", line) for line in about[:20])
        for number, name in enumerate(names, start=1):
            heading = f"section {number} of {len(names)}"
            if not archive.has(name):
                yield heading, "(missing in the file)"
                continue
            page = PageText(xml=True).read(decoded(archive.content(name)))
            yield from ((heading, line) for line in page.lines)
            if page.hidden:
                yield heading, _HIDDEN

    return counted(len(names), "section"), lines()


def _inside(book: str, href: str) -> str:
    path = posixpath.join("/", posixpath.dirname(book), unquote(href.partition("#")[0]))
    return posixpath.normpath(path).lstrip("/")


def _locked(archive: Archive) -> set[str]:
    """The parts that are encrypted. Often it is only the fonts."""
    name = "META-INF/encryption.xml"
    if not archive.has(name):
        return set()
    found = (attrs.get("uri", "") for tag, attrs, _ in _tags(archive, name) if tag == "cipherreference")  # fmt: skip
    return {_inside("", uri).lower() for uri in found}


def _notebook(data: bytes) -> tuple[str, Iterator[Line]]:
    book = json.loads(data.decode("utf-8-sig", "replace"))
    cells = _list(_dict(book).get("cells"))
    for sheet in _list(_dict(book).get("worksheets")):  # before 2015
        cells = cells + _list(_dict(sheet).get("cells"))
    if not cells and "nbformat" not in _dict(book):
        raise OfficeError("the file is not a notebook")
    language = _dict(_dict(_dict(book).get("metadata")).get("language_info")).get("name")  # fmt: skip
    language = _short(language) if isinstance(language, str) else ""

    def lines() -> Iterator[Line]:
        for number, cell in enumerate(map(_dict, cells), start=1):
            kind = _short(str(cell.get("cell_type") or "code"))
            heading = f"cell {number}, {kind}"
            source = _text(cell.get("source", cell.get("input")))
            if kind == "heading":
                source = f"{'#' * min(6, _whole(cell.get('level')))} {source}"
            yield from ((heading, line) for line in source.splitlines())
            outputs = [_dict(one) for one in _list(cell.get("outputs"))]
            printed = "\n".join(filter(None, map(_output, outputs)))
            errors = [_error(one) for one in outputs if _failed(one)]
            if printed or errors:
                yield heading, "Output:"
                yield from ((heading, line) for line in printed[:_MAX_OUTPUT].splitlines())  # fmt: skip
            if len(printed) > _MAX_OUTPUT:
                yield heading, f"({len(printed) - _MAX_OUTPUT} more characters of output are left out)"  # fmt: skip
            # Not cut off by what was printed before.
            for error in errors[:10]:
                yield from ((heading, line) for line in error.splitlines())

    about = counted(len(cells), "cell")
    return f"{about}, {language}" if language else about, lines()


def _failed(output: dict) -> bool:
    return output.get("output_type") in ("error", "pyerr")


def _error(output: dict) -> str:
    """The end of the trace, which says what went wrong."""
    trace = _COLORS.sub("", "\n".join(map(_text, _list(output.get("traceback")))))
    said = f"{_text(output.get('ename'))}: {_text(output.get('evalue'))}"
    end = trace[-_MAX_OUTPUT // 2 :]
    return end if said in end else f"{end}\n{said[:_MAX_OUTPUT]}"


def _output(found: dict) -> str:
    if _failed(found):
        return ""
    data = _dict(found.get("data")) or found  # the older form has them side by side
    picture = any(key.startswith(("image/", "png", "jpeg", "svg")) for key in data)
    for name in ("text/markdown", "text/plain", "text", "text/latex", "latex"):
        if text := _text(data.get(name)).strip("\n"):
            return _COLORS.sub("", text) + ("\n(a picture)" if picture else "")
    if page := _text(data.get("text/html", data.get("html"))):
        shown = PageText().read(page)
        return "\n".join([*shown.lines, *([_HIDDEN] if shown.hidden else [])])
    if picture:
        return "(a picture)"
    if "data" in found and data:
        return f"(output of another type: {_short(', '.join(data))})"
    return ""


def _short(text: str) -> str:
    """A name from the file, for a line that is not the file's own."""
    return " ".join(text.split())[:60]


def _dict(value: object) -> dict:
    return value if isinstance(value, dict) else {}


def _list(value: object) -> list:
    return value if isinstance(value, list) else []


def _whole(value: object) -> int:
    return value if type(value) is int and value > 0 else 1


def _text(value: object) -> str:
    """A notebook keeps a text as one piece or as a list of lines."""
    if isinstance(value, list):
        return "".join(piece for piece in value if isinstance(piece, str))
    return value if isinstance(value, str) else ""


_READERS = {"HTML": _html, "Jupyter": _notebook, "EPUB": _epub}


def _child(data: bytes, part: int, limit: int, kind: str) -> dict[str, object]:
    try:
        about, lines = _READERS[kind](data)
        text, more = cut_part(lines, part, limit)
    except OfficeError as exc:
        return {"error": str(exc)}
    except (zipfile.BadZipFile, json.JSONDecodeError, EOFError):
        return {"error": "the file is damaged and could not be read"}
    # Whatever else fails in parsing is the file's fault, and the user is told.
    except Exception as exc:  # noqa: BLE001
        return {"error": f"the file could not be read ({type(exc).__name__})"}
    return {"text": text, "about": about, "more": more}


if __name__ == "__main__":
    json.dump(
        _child(
            sys.stdin.buffer.read(), int(sys.argv[1]), int(sys.argv[2]), sys.argv[3]
        ),
        sys.stdout,
    )
