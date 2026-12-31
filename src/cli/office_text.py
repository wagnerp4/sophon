"""The text of a Word, Excel or PowerPoint file, for editor_read.

These files are ZIP archives of XML and can come from anyone, so they are parsed in a process of its
own, as PDFs are (cli.pdf_text): this file, started as a script, gets the bytes on stdin and prints
one JSON object. It uses only the standard library, and nothing of Sophon while it is a script.
"""

from __future__ import annotations

import io
import json
import posixpath
import re
import sys
import zipfile
from collections.abc import Callable, Iterator
from datetime import datetime, timedelta
from pathlib import Path
from xml.parsers import expat

MAX_ENTRIES = 20_000
MAX_UNPACKED = 200 * 1024 * 1024  # of all the parts that are read
# No real file comes near these. They keep a made-up one from filling the memory.
_MAX_DEPTH = 500
_MAX_PARAGRAPH = 5_000_000
_MAX_STRINGS = 3_000_000
_MAX_STRING_CHARS = 50_000_000  # of all of them
_MAX_CELL = 32_767  # characters, as many as Excel allows
_MAX_WAITING = 50_000_000  # characters of the rows that nobody took yet
_MAX_NAMES = 10_000  # different tags and attributes
_MAX_COLUMNS = 16_384  # as many as Excel has
_MAX_CELLS = 1_000  # of one row in Word or PowerPoint, which allow far fewer
_MAX_SPAN = 100
_MAX_LISTED = 100_000  # sheets, slides, styles or links
_MAX_TAG = 32 * 1024 * 1024
_CHUNK = 64 * 1024
_MAX_GAP = 20  # empty cells in a row that are written as such
_NUMBER_FORMATS_OF_DATES = {*range(14, 23), *range(27, 37), *range(45, 48), *range(50, 59)}  # fmt: skip
_LEGACY = b"\xd0\xcf\x11\xe0"

# Text for old programs that is there twice, what tracked changes took away, how a word is said.
_LEFT_OUT = frozenset({"Fallback", "del", "moveFrom", "rt"})
# Signs that Word writes as a tag. A "sym" is a picture from a font, with no letter of its own.
_SIGNS = {"tab": "\t", "ptab": "\t", "br": "\n", "cr": "\n", "noBreakHyphen": "-", "sym": "\N{REPLACEMENT CHARACTER}"}  # fmt: skip

_CUT = " (the rest of this cell is left out)"
_ODD = "the file holds something Office never writes"

Line = tuple[str, str]  # the heading that it stands under, and the text
Attrs = dict[str, str]


class OfficeError(ValueError):
    """The file cannot be read. The text says why."""


def read_office(path: Path, kind: str, part: int = 1) -> str:
    """The text of one part of the file, as much as fits, with a note on how to read the next.

    Raises ValueError, and OSError when the file cannot be opened."""
    return read_parts(Path(__file__), path.name, file_bytes(path), kind, part)


def file_bytes(path: Path) -> bytes:
    """What the file holds. Raises OfficeError when that is too much, and OSError."""
    from cli.pdf_text import MAX_BYTES

    with path.open("rb") as handle:
        data = handle.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise OfficeError(f"the file is larger than {MAX_BYTES // (1024 * 1024)} MB")
    return data


def read_parts(
    script: Path, name: str, data: bytes, kind: str, part: int, note: str = ""
) -> str:
    """What read_office returns, for a script that answers as this one does. note: a line of its own
    below the name. Raises ValueError."""
    from cli.pdf_text import run_parser

    found = run_parser(script, data, part, f"{kind} file", is_answer, kind)
    about = "".join(f", {word}" for word in [found["about"]] if word)
    place = f", part {part}" if part > 1 or found["more"] else ""
    lines = [f"{name} ({kind}{about}{place}, text only)", *([note] if note else [])]
    lines.append(found["text"])
    if found["more"]:
        lines.append(f"(more follows: call editor_read again with page={part + 1})")
    return "\n".join(lines)


def is_answer(found: object) -> bool:
    return (
        isinstance(found, dict)
        and isinstance(found.get("text"), str)
        and isinstance(found.get("about"), str)
        and type(found.get("more")) is bool
    )


# From here on: what runs in the child.


class Archive:
    """The parts of the file, with a cap on what they unpack to."""

    def __init__(self, data: bytes) -> None:
        if data.startswith(_LEGACY):
            raise OfficeError("the file has a password or is in the old Office format (.doc, .xls, .ppt). Save it without one as .docx, .xlsx or .pptx")  # fmt: skip
        if data.count(b"PK\x01\x02") > MAX_ENTRIES:
            raise OfficeError("the file has too many parts")
        self._zip = zipfile.ZipFile(io.BytesIO(data))
        self._names = {info.filename.lower(): info for info in self._zip.infolist()}
        self._left = MAX_UNPACKED

    def has(self, name: str) -> bool:
        return name.lower() in self._names

    def content(self, name: str) -> bytes:
        """One part as it is, for a reader that does not want its tags."""
        return b"".join(self._unpacked(name))

    def _unpacked(self, name: str) -> Iterator[bytes]:
        info = self._names[name.lower()]
        if info.flag_bits & 1:
            raise OfficeError("the file is locked with a password")
        if info.compress_type not in (zipfile.ZIP_STORED, zipfile.ZIP_DEFLATED):
            raise OfficeError("the file is packed in a way this kind does not use")
        with self._zip.open(info) as part:
            while piece := part.read(_CHUNK):
                self._left -= len(piece)
                if self._left < 0:
                    raise OfficeError(f"the file unpacks to more than {MAX_UNPACKED // (1024 * 1024)} MB")  # fmt: skip
                yield piece

    def walk(
        self,
        name: str,
        start: Callable[[str, Attrs], None],
        end: Callable[[str], None] = lambda tag: None,
        text: Callable[[str], None] = lambda text: None,
    ) -> Iterator[None]:
        """Parses one part and calls back for each tag, named without its namespace. Stops after
        each piece, so that the caller can take what it got."""
        parser = expat.ParserCreate()
        parser.buffer_text = True
        parser.StartDoctypeDeclHandler = _no_doctype
        depth = quiet = 0
        names: set[str] = set()

        def opened(tag: str, attrs: Attrs) -> None:
            nonlocal depth, quiet
            depth, quiet = depth + 1, 0
            names.add(tag)
            names.update(attrs)
            if depth > _MAX_DEPTH or len(names) > _MAX_NAMES:
                raise OfficeError(_ODD)
            # Both names of an attribute, because two can differ in the namespace only.
            named = {_local(key): value for key, value in attrs.items()}
            start(_local(tag), {**named, **attrs})

        def closed(tag: str) -> None:
            nonlocal depth, quiet
            depth, quiet = depth - 1, 0
            end(_local(tag))

        def said(piece: str) -> None:
            nonlocal quiet
            quiet = 0
            text(piece)

        parser.StartElementHandler, parser.EndElementHandler = opened, closed
        parser.CharacterDataHandler = said
        for piece in self._unpacked(name):
            quiet += len(piece)  # since the last tag or text ended
            if quiet > _MAX_TAG:
                raise OfficeError(_ODD)
            parser.Parse(piece)
            yield
        parser.Parse(b"", True)
        yield

    def read(self, name: str, *handlers: Callable) -> None:
        for _ in self.walk(name, *handlers):
            pass

    def links(self, name: str) -> dict[str, tuple[str, str]]:
        """What a part points to: id -> (the last word of its type, the part)."""
        folder, _, own = name.rpartition("/")
        rels = f"{folder}/_rels/{own}.rels".lstrip("/")
        found: dict[str, tuple[str, str]] = {}

        def start(tag: str, attrs: Attrs) -> None:
            if tag == "Relationship" and attrs.get("TargetMode") != "External":
                target = posixpath.normpath(posixpath.join("/", folder, attrs.get("Target", "")))  # fmt: skip
                kind = attrs.get("Type", "").rpartition("/")[2]
                found[attrs.get("Id", "")] = kind, target.lstrip("/")
                if len(found) > _MAX_LISTED:
                    raise OfficeError(_ODD)

        if self.has(rels):
            self.read(rels, start)
        return found


def _no_doctype(*_: object) -> None:
    raise OfficeError(_ODD)


def _local(tag: str) -> str:
    return tag.rpartition(":")[2]


class _Text:
    """Gathers paragraphs and tables, which Word and PowerPoint write alike."""

    def __init__(self, styles: dict[str, str] | None = None) -> None:
        self.done: list[str] = []
        self.hidden = False  # if some text was left out because the file hides it
        self._styles = styles or {}  # style -> what stands before its paragraphs
        self._line: list[str] = []
        self._prefix = ""
        # A text box stands in a paragraph and has paragraphs of its own.
        self._around: list[tuple[list[str], str, list[str], list[bool], bool]] = []
        self._size = 0  # of the open paragraphs
        self._cells: list[list[list[str]]] = []  # of each open row: cells of paragraphs
        self._held = 0  # characters in those
        self._spans: list[int] = []  # how many columns each open cell is wide
        self._in_text = 0
        self._skip = 0
        self._run: list[str] = []
        self._runs: list[bool] = []  # the open ones: if what stands around is hidden
        self._vanish = False

    def start(self, tag: str, attrs: Attrs) -> None:
        if self._skip or tag in _LEFT_OUT or tag.endswith("PrChange") or (tag == "fld" and attrs.get("type") == "slidenum"):  # fmt: skip
            self._skip += 1
        elif tag == "t":
            self._in_text += 1
        elif tag == "r":
            around = self._vanish and bool(self._runs)
            if self._runs:
                self._end_run()  # what stands before the inner one
            self._run, self._vanish = [], False
            self._runs.append(around)
        elif tag == "vanish":
            self._vanish = attrs.get("val", "1") not in ("0", "false", "off")
        elif tag in _SIGNS and (
            tag != "sym" or "char" in attrs
        ):  # else it names a font
            self._put(_SIGNS[tag])
        elif tag == "p":
            self._around.append((self._line, self._prefix, self._run, self._runs, self._vanish))  # fmt: skip
            self._line, self._prefix, self._run = [], "", []
            self._runs, self._vanish = [], False
        elif tag == "pStyle":
            self._prefix = self._styles.get(attrs.get("val", ""), "")
        elif tag == "numId":
            if attrs.get("val") != "0":
                self._prefix = self._prefix or "- "
            elif self._prefix == "- ":  # 0 takes away what the style brings
                self._prefix = ""
        elif tag == "tr":
            self._cells.append([])
        elif tag == "tc" and self._cells:
            self._cell()
            self._spans.append(1)
        elif tag == "gridSpan" and self._spans:
            self._spans[-1] = min(_number(attrs.get("val"), 1), _MAX_SPAN)
        elif tag == "gridBefore" and self._cells:
            for _ in range(min(_number(attrs.get("val"), 0), _MAX_SPAN)):
                self._cell()

    def end(self, tag: str) -> None:
        if self._skip:
            self._skip -= 1
        elif tag == "t":
            self._in_text -= 1
        elif tag in ("r", "fld"):
            self._end_run()
            if tag == "r" and self._runs:
                self._vanish = self._runs.pop()
        elif tag == "br" and not self._runs:
            self._end_run()  # PowerPoint has it beside the runs
        elif tag == "p":
            self._end_paragraph()
        elif tag == "tc" and self._spans:
            for _ in range(self._spans.pop() - 1):
                self._cell()
        elif tag == "tr" and self._cells:
            row = [" / ".join(cell) for cell in self._cells.pop()]
            if any(row):
                self._add(" | ".join(row))
            if not self._cells:
                self._held = 0

    def text(self, text: str) -> None:
        if self._in_text and not self._skip:
            self._put(text)

    def take(self) -> list[str]:
        done, self.done = self.done, []
        return done

    def _put(self, text: str) -> None:
        self._run.append(text)
        self._size += len(text)
        if self._size > _MAX_PARAGRAPH:
            raise OfficeError(_ODD)

    def _cell(self) -> None:
        self._cells[-1].append([])
        if len(self._cells[-1]) > _MAX_CELLS:
            raise OfficeError(_ODD)

    def _end_run(self) -> None:
        if self._vanish and "".join(self._run).strip():
            self.hidden = True
        else:
            self._line += self._run
        self._run, self._vanish = [], False

    def _end_paragraph(self) -> None:
        self._end_run()
        text = "".join(self._line).strip()
        if text:
            self._add(self._prefix + text)
        self._line, self._prefix, self._run, self._runs, self._vanish = self._around.pop()  # fmt: skip
        if not self._around:
            self._size = 0

    def _add(self, text: str) -> None:
        if self._cells and self._cells[-1]:
            # Each table around it copies the text once more.
            self._held += len(text)
            if self._held > _MAX_PARAGRAPH:
                raise OfficeError(_ODD)
            self._cells[-1][-1].append(" ".join(text.split()))
        else:
            self.done.append(text)


def _paragraph_styles(archive: Archive, name: str) -> dict[str, str]:
    """What stands before the paragraphs of a style. Each language has its own ids for the
    headings, but Word always writes the English name beside them."""
    found: dict[str, str] = {}
    style = [""]

    def start(tag: str, attrs: Attrs) -> None:
        if tag == "style":
            style[0] = attrs.get("styleId", "")
        elif tag == "name" and style[0] and len(found) < _MAX_LISTED:
            said = attrs.get("val", "").lower()
            if match := re.fullmatch(r"heading ([1-9])", said):
                found[style[0]] = "#" * min(int(match[1]), 6) + " "
            elif said == "title":
                found[style[0]] = "# "
            elif re.fullmatch(r"list (bullet|number)( [2-5])?", said):
                found[style[0]] = "- "

    if archive.has(name):
        archive.read(name, start)
    return found


def _paragraphs(archive: Archive, name: str, heading: str, styles: dict[str, str] | None = None) -> Iterator[Line]:  # fmt: skip
    found = _Text(styles)
    for _ in archive.walk(name, found.start, found.end, found.text):
        yield from ((heading, text) for text in found.take())
    if found.hidden:
        yield heading, "(text that the file hides is left out)"


def _word(archive: Archive, main: str) -> tuple[str, Iterator[Line]]:
    def lines() -> Iterator[Line]:
        linked = dict(archive.links(main).values())
        styles = _paragraph_styles(archive, linked.get("styles", ""))
        yield from _paragraphs(archive, main, "", styles)
        for kind in ("footnotes", "endnotes", "comments"):
            if archive.has(linked.get(kind, "")):
                yield from _paragraphs(archive, linked[kind], kind, styles)

    return "", lines()


def _powerpoint(archive: Archive, main: str) -> tuple[str, Iterator[Line]]:
    links = archive.links(main)
    slides: list[str] = []

    def start(tag: str, attrs: Attrs) -> None:
        # It has an id of its own and, in some namespace, the id of the link.
        if tag == "sldId":
            slides.extend({links[value][1]: None for value in attrs.values() if value in links})  # fmt: skip
            if len(slides) > _MAX_LISTED:
                raise OfficeError(_ODD)

    archive.read(main, start)

    def lines() -> Iterator[Line]:
        for number, name in enumerate(slides, start=1):
            if not archive.has(name):
                continue
            shown = [True]

            def first(tag: str, attrs: Attrs, shown: list[bool] = shown) -> None:
                if tag == "sld":
                    shown[0] = attrs.get("show", "1") not in ("0", "false")

            next(archive.walk(name, first), None)
            title = f"slide {number}{'' if shown[0] else ' (hidden)'}"
            empty = True
            for line in _paragraphs(archive, name, title):
                empty = False
                yield line
            if empty:
                yield title, "(no text on this slide)"
            for kind, notes in archive.links(name).values():
                if kind == "notesSlide" and archive.has(notes):
                    yield from _paragraphs(archive, notes, f"notes of slide {number}")

    return counted(len(slides), "slide"), lines()


def _excel(archive: Archive, main: str) -> tuple[str, Iterator[Line]]:
    links = archive.links(main)
    linked = dict(links.values())
    sheets: list[tuple[str, str]] = []
    base = [datetime(1899, 12, 30)]

    def start(tag: str, attrs: Attrs) -> None:
        if tag == "workbookPr" and attrs.get("date1904") in ("1", "true"):
            base[0] = datetime(1904, 1, 1)
        elif tag == "sheet":
            name = attrs.get("name", "") + ("" if attrs.get("state", "visible") == "visible" else " (hidden)")  # fmt: skip
            sheets.append((f"sheet {name}", links.get(attrs.get("id", ""), ("", ""))[1]))  # fmt: skip
            if len(sheets) > _MAX_LISTED:
                raise OfficeError("the workbook is too large")

    archive.read(main, start)
    names = linked.get("sharedStrings", ""), linked.get("styles", "")

    def lines() -> Iterator[Line]:
        shared = _shared_strings(archive, names[0]) if archive.has(names[0]) else []
        dates = _date_styles(archive, names[1]) if archive.has(names[1]) else {}
        for title, name in sheets:
            if not archive.has(name):
                continue
            rows = _Rows(shared, dates, base[0])
            empty = True
            for _ in archive.walk(name, rows.start, rows.end, rows.text):
                for row in rows.take():
                    empty = False
                    yield title, row
            if empty:
                yield title, "(no cells with text; a chart has none)"

    return counted(len(sheets), "sheet"), lines()


def _shared_strings(archive: Archive, name: str) -> list[str]:
    found: list[str] = []
    state = {"text": False, "skip": False}
    parts: list[str] = []
    size = [0]

    def start(tag: str, _attrs: Attrs) -> None:
        if tag == "si":
            parts.clear()
        elif tag == "rPh":  # how a Japanese word is said, beside the word
            state["skip"] = True
        elif tag == "t":
            state["text"] = not state["skip"]

    def end(tag: str) -> None:
        if tag == "si":
            text = "".join(parts)
            found.append(text if len(text) <= _MAX_CELL else text[:_MAX_CELL] + _CUT)
            if len(found) > _MAX_STRINGS:
                raise OfficeError("the workbook is too large")
        elif tag == "rPh":
            state["skip"] = False
        elif tag == "t":
            state["text"] = False

    def text(piece: str) -> None:
        if state["text"]:
            parts.append(piece)
            size[0] += len(piece)
            if size[0] > _MAX_STRING_CHARS:
                raise OfficeError("the workbook is too large")

    archive.read(name, start, end, text)
    return found


def _date_styles(archive: Archive, name: str) -> dict[int, str]:
    """The cell styles that show a number as a "date" (or time) or as "hours", which can pass 24."""
    own: dict[int, str] = {}
    styles: list[int] = []
    inside = [False]

    def start(tag: str, attrs: Attrs) -> None:
        if tag == "numFmt":
            code = re.sub(r'"[^"]*"|\\.|_.|\*.|\[[^\]]*\]', "", attrs.get("formatCode", ""))  # fmt: skip
            hours = re.search(r"(?i)\[[hms]+\]", attrs.get("formatCode", ""))
            own[_number(attrs.get("numFmtId"))] = "hours" if hours else "date" if re.search(r"(?i)[ymdhs]", code) else ""  # fmt: skip
        elif tag == "cellXfs":
            inside[0] = True
        elif tag == "xf" and inside[0]:
            styles.append(_number(attrs.get("numFmtId")))
        if max(len(styles), len(own)) > _MAX_LISTED:
            raise OfficeError("the workbook is too large")

    def end(tag: str) -> None:
        if tag == "cellXfs":
            inside[0] = False

    archive.read(name, start, end)
    known = {**dict.fromkeys(_NUMBER_FORMATS_OF_DATES, "date"), 46: "hours", **own}
    return {at: known[form] for at, form in enumerate(styles) if known.get(form)}


class _Rows:
    """The rows of a sheet as "12 | a | b", with the number that Excel shows."""

    def __init__(
        self, shared: list[str], dates: dict[int, str], base: datetime
    ) -> None:
        self._shared, self._dates, self._base = shared, dates, base
        self._done: list[str] = []
        self._row = self._column = 0
        self._cells: list[tuple[int, str]] = []
        self._cell: Attrs = {}
        self._inside = ""
        self._found: dict[str, list[str]] = {}
        self._said = False  # inside how a Japanese word is said, beside the word
        self._size = 0  # of the row so far
        self._waiting = 0  # of the rows in _done

    def start(self, tag: str, attrs: Attrs) -> None:
        if tag == "row":
            self._row = _number(attrs.get("r"), self._row + 1)
            self._cells, self._column, self._size = [], 0, 0
        elif tag == "c":
            self._cell, self._found = attrs, {}
            letters = re.match(r"[A-Za-z]{1,3}", attrs.get("r", ""))
            self._column = _column(letters[0]) if letters else self._column + 1
        elif tag == "rPh":
            self._said = True
        elif tag in ("v", "t", "f") and not self._said:
            self._inside = tag
            self._found.setdefault(tag, [])

    def end(self, tag: str) -> None:
        if tag == "row":
            self._end_row()
        elif tag == "c":
            text = " ".join(self._value().split())
            self._grow(len(text))
            if text and len(self._cells) < _MAX_COLUMNS:
                self._cells.append((self._column, text))
        elif tag == "rPh":
            self._said = False
        elif tag in ("v", "t", "f"):
            self._inside = ""

    def text(self, text: str) -> None:
        if self._inside:
            self._grow(len(text))
            self._found.setdefault(self._inside, []).append(text)

    def _grow(self, size: int) -> None:
        self._size += size
        if self._size > _MAX_PARAGRAPH:
            raise OfficeError("a row of the workbook is too large")

    def take(self) -> list[str]:
        done, self._done = self._done, []
        self._waiting = 0
        return done

    def _end_row(self) -> None:
        out, last = [str(self._row)], 0
        for column, text in self._cells:
            gap = column - last - 1
            if 0 <= gap <= _MAX_GAP:
                out += [""] * gap + [text]
            else:
                out.append(f"{_letters(column)}: {text}")
            last = column
        if self._cells:
            self._done.append(" | ".join(out))
            self._waiting += len(self._done[-1])
            if self._waiting > _MAX_WAITING:
                raise OfficeError("the workbook is too large")
        self._cells = []

    def _value(self) -> str:
        value, kind = "".join(self._found.get("v", [])), self._cell.get("t", "n")
        if kind == "inlineStr":
            return "".join(self._found.get("t", []))
        if (
            not value
            and "f" in self._found
            and not (kind == "str" and "v" in self._found)
        ):  # "str": the result is no text
            # No program has worked it out yet. One that is filled down stands in its first cell only.
            return "=" + ("".join(self._found["f"]) or "(as in a cell before it, no result yet)")  # fmt: skip
        if kind == "s":
            at = _number(value, -1)
            return self._shared[at] if 0 <= at < len(self._shared) else ""
        if kind == "b":
            return "TRUE" if value.strip() == "1" else "FALSE"
        style = (
            self._dates.get(_number(self._cell.get("s"), 0)) if kind == "n" else None
        )
        if style == "hours":
            return _hours(value)
        return _date(value, self._base) if style else value


def _date(value: str, base: datetime) -> str:
    try:
        days = float(value)
        when = base + timedelta(seconds=round(days * 86_400))
    except (ValueError, OverflowError):
        return value
    if 0 <= days < 1:
        return f"{when:%H:%M:%S}"
    if base.year == 1899 and days < 61:
        when += timedelta(days=1)  # Excel has a 29 February 1900
    return when.isoformat(" ").removesuffix(" 00:00:00")


def _hours(value: str) -> str:
    try:
        seconds = round(float(value) * 86_400)
    except (ValueError, OverflowError):
        return value
    sign, seconds = "-" if seconds < 0 else "", abs(seconds)
    return f"{sign}{seconds // 3600}:{seconds // 60 % 60:02}:{seconds % 60:02}"


def _number(value: str | None, other: int = -1) -> int:
    text = (value or "").strip()
    return int(text) if re.fullmatch(r"[0-9]{1,9}", text) else other


def _column(letters: str) -> int:
    found = 0
    for letter in letters.upper():
        found = found * 26 + ord(letter) - 64
    return found


def _letters(column: int) -> str:
    found = ""
    while column:
        column, rest = divmod(column - 1, 26)
        found = chr(65 + rest) + found
    return found


def counted(number: int, word: str) -> str:
    return f"{number} {word}{'' if number == 1 else 's'}"


_READERS = {"document": _word, "workbook": _excel, "presentation": _powerpoint}


def _find(archive: Archive) -> tuple[str, Iterator[Line]]:
    """The reader that fits what the file holds, whatever its name says."""
    main = next((name for kind, name in archive.links("").values() if kind == "officeDocument"), "")  # fmt: skip
    if not archive.has(main):
        raise OfficeError("the file is not a Word, Excel or PowerPoint file")
    root: list[str] = []
    next(archive.walk(main, lambda tag, _attrs: root.append(tag)), None)
    if not root or root[0] not in _READERS:
        raise OfficeError("the file is not a Word, Excel or PowerPoint file")
    return _READERS[root[0]](archive, main)


def cut_part(lines: Iterator[Line], wanted: int, limit: int) -> tuple[str, bool]:
    """The text of one part, and if there is more. A line that is longer than a part is split."""
    part, room = 1, limit
    kept: list[str] = []
    before = None

    def pieces() -> Iterator[Line]:
        for heading, line in lines:
            line = line.replace("\0", "").encode("utf-8", "replace").decode("utf-8")
            size = max(1, limit - 200)  # beside a heading
            for at in range(0, max(1, len(line)), size):
                yield heading[:150], line[at : at + size]

    for heading, line in pieces():
        mark = f"--- {heading} ---" if heading and heading != before else ""
        size = len(line) + len(mark) + 2
        if size > room and room < limit:
            if part == wanted:
                return "\n".join(kept), True
            part, room = part + 1, limit
            mark = f"--- {heading}{' (continued)' if heading == before else ''} ---" if heading else ""  # fmt: skip
            size = len(line) + len(mark) + 2
        if part == wanted:
            kept += [mark, line] if mark else [line]
        room -= size
        before = heading
    if part < wanted:
        raise OfficeError(f"the file has only {counted(part, 'part')}")
    return "\n".join(kept) or "(no text in this file)", False


def _child(data: bytes, part: int, limit: int) -> dict[str, object]:
    try:
        about, lines = _find(Archive(data))
        text, more = cut_part(lines, part, limit)
    except OfficeError as exc:
        return {"error": str(exc)}
    except (zipfile.BadZipFile, expat.ExpatError, EOFError):
        return {"error": "the file is damaged and could not be read"}
    # Whatever else fails in parsing is the file's fault, and the user is told.
    except Exception as exc:  # noqa: BLE001
        return {"error": f"the file could not be read ({type(exc).__name__})"}
    return {"text": text, "about": about, "more": more}


if __name__ == "__main__":
    json.dump(
        _child(sys.stdin.buffer.read(), int(sys.argv[1]), int(sys.argv[2])), sys.stdout
    )
