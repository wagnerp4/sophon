"""The words of an HTML page, line by line, without its scripts, styles and hidden parts.

Used by cli.page_text in a process of its own. It needs only the standard library.
"""

from __future__ import annotations

import codecs
import re
from collections import Counter
from html.parser import HTMLParser

from cli.css_hiding import Hiding

_VOID = frozenset(["area", "base", "basefont", "br", "col", "embed", "frame", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"])  # fmt: skip
_BLOCKS = frozenset(["address", "article", "aside", "blockquote", "body", "caption", "center", "dd", "details", "dialog", "dir", "div", "dl", "dt", "fieldset", "figcaption", "figure", "footer", "form", "h1", "h2", "h3", "h4", "h5", "h6", "header", "hgroup", "hr", "html", "legend", "li", "main", "menu", "nav", "ol", "optgroup", "option", "p", "pre", "section", "summary", "table", "tbody", "td", "tfoot", "th", "thead", "title", "tr", "ul"])  # fmt: skip
_LEFT_OUT = frozenset(["script", "style", "template", "noscript", "svg", "iframe", "canvas", "datalist", "rt", "rp", "noframes", "noembed", "video", "audio"])  # fmt: skip
_HEADINGS = {f"h{level}": "#" * level + " " for level in range(1, 7)}
_LISTS = frozenset(("ul", "ol", "menu", "dir"))
# In a cell of a table these begin a line, because the table only makes the layout then.
_BREAK_A_ROW = frozenset((*_HEADINGS, *_LISTS, "li", "pre", "table", "blockquote"))
_CELLS = frozenset(("td", "th"))
_ROWS = _CELLS | {"tr"}
# Tags that may stay open in HTML: what a new one of the same sort ends, and where to stop looking.
_LIST_STOPS = _LISTS | _CELLS | {"dl", "table"}
_ENDS: dict[str, tuple[frozenset[str], frozenset[str]]] = {
    "li": (frozenset(("li",)), _LIST_STOPS),
    **dict.fromkeys(("dt", "dd"), (frozenset(("dt", "dd")), _LIST_STOPS)),
    **dict.fromkeys(("option", "optgroup"), (frozenset(("option",)), frozenset(("select",)))),
    **dict.fromkeys(("td", "th"), (_CELLS, frozenset(("tr", "table")))),
    "tr": (_ROWS, frozenset(("table",))),
    **dict.fromkeys(("tbody", "thead", "tfoot"), (_ROWS | {"tbody", "thead", "tfoot", "caption"}, frozenset(("table",)))),
    "body": (frozenset(("head", "title")), frozenset()),
}  # fmt: skip
_END_A_PARAGRAPH = _BLOCKS - {"caption", "li", "dt", "dd", "option", "optgroup", *_ROWS, "tbody", "thead", "tfoot", "html", "body", "title"}  # fmt: skip
_PARAGRAPH = frozenset(("p",))
# What is in them never ends a tag around them. Others, such as a video, can stay open by mistake.
_WALLS = frozenset(("script", "style", "template", "noscript", "iframe", "noframes", "noembed"))  # fmt: skip
_MAYBE = "[the page may hide this:"
_LOOK_BACK = 200  # open tags; more are not nested in a real page
_UNSEEN = re.compile("[\0\u00ad\u200b\u2060\ufeff]")
_AROUND = {"del": "~~", "s": "~~", "strike": "~~", "q": '"'}
_CHARSET = re.compile(
    rb"(?:charset|encoding)\s*=\s*[\"']?\s*([\w.:-]{1,40})", re.IGNORECASE
)
_MAX_SPAN = 100


def decoded(data: bytes) -> str:
    """The characters of a page: by its mark, as UTF-8, by what it says, or as Windows-1252."""
    for mark, name in (
        (codecs.BOM_UTF8, "utf-8"),
        (codecs.BOM_UTF16_LE, "utf-16-le"),
        (codecs.BOM_UTF16_BE, "utf-16-be"),
    ):
        if data.startswith(mark):
            return data[len(mark) :].decode(name, "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        pass
    said = _CHARSET.search(data[:4096])
    name = said[1].decode("ascii", "replace").lower() if said else "cp1252"
    if name in ("iso-8859-1", "latin1", "latin-1", "us-ascii", "ascii"):
        name = "cp1252"  # what every browser takes it for
    try:
        return data.decode(name, "replace")
    except (LookupError, ValueError):
        return data.decode("cp1252", "replace")


class _Table:
    """Where the next cell of an open table stands."""

    def __init__(self) -> None:
        self.cells = 0  # that this row has so far
        self.below: dict[int, int] = {}  # column -> rows that a cell above still covers
        self.wide = 0  # further columns that the last cell covers
        self.whole = True  # if the row is still one line
        self.data = False  # if a row before was: the table is not there for the layout

    def next_row(self) -> None:
        for column, rows in self.below.items():
            # Right of the last cell, where nothing asked for them.
            if column >= self.cells + self.wide and rows:
                self.below[column] = rows - 1
        self.cells, self.wide, self.whole = 0, 0, True


class PageText(HTMLParser):
    """Collects lines and the title. Call read once."""

    def __init__(self, *, xml: bool = False) -> None:
        super().__init__(convert_charrefs=True)
        self._xml = xml  # <p/> is closed and CDATA is text; in HTML neither is so
        self._hiding = Hiding("")
        self.lines: list[str] = []
        self.title = ""
        self.hidden = False  # if some text was left out because the page hides it
        self._said: list[str] = []  # of the line that is being made
        # The open tags, and if one leaves its content out.
        self._open: list[tuple[str, bool]] = []
        self._maybe = 0  # the open tag that the style sheet may hide, counted from 1
        self._noted = False  # if the text says so already
        self._count: Counter[str] = Counter()  # of the open tags
        self._out: list[str] = []  # the open tags that leave their content out
        self._lists: list[int | None] = []  # open lists: the next number, or None
        self._mark = ""  # what the next line starts with
        self._tables: list[_Table] = []

    def read(self, text: str) -> PageText:
        self._xml = self._xml or text.lstrip().startswith("<?xml")
        self._hiding = Hiding(text)
        # Some versions of the parser do not see that these two are whole comments.
        self.feed(re.sub("<!---?>", "<!-- -->", text))
        self.close()
        while self._open:
            self._pop()
        self._end_line()
        return self

    def remarks(self) -> list[str]:
        """What the reader should know about text that is hidden."""
        said = ["(text that the page hides is left out)"] if self.hidden else []
        if self._hiding.cut:
            said.append("(the page's style sheet is too large: hidden text may stand here without a note)")  # fmt: skip
        return said

    # What HTMLParser calls.

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in _ENDS:
            self._end_open(*_ENDS[tag])
        elif tag in _END_A_PARAGRAPH and self._count["p"]:
            self._end_open(_PARAGRAPH, _BLOCKS - _PARAGRAPH)
        found = {name: value or "" for name, value in attrs}
        if tag in _VOID:
            if not self._out:
                self._void(tag, found)
            return
        hides = tag in _LEFT_OUT or self._hides(tag, found)
        if not self._out and not hides:
            self._begin(tag, found)
            if not self._maybe and self._hiding.may_hide(tag, found):
                self._maybe = len(self._open) + 1
        self._open.append((tag, hides))
        self._count[tag] += 1
        if hides:
            self._out.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID and (self._xml or self._count["svg"]):
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if not self._count[tag]:
            return
        for at in range(len(self._open) - 1, -1, -1):
            if self._open[at][0] == tag:
                while len(self._open) > at:
                    self._pop()
                return
            # A tag in a cell does not end what stands around the table.
            if self._open[at][0] == "table" or self._open[at][0] in _WALLS:
                return

    def handle_data(self, data: str) -> None:
        if self._out:
            self.hidden |= self._out[-1] not in _LEFT_OUT and bool(data.strip())
        elif self._open and self._open[-1][0] == "title":
            self.title = self.title or _one_line(data)
        else:
            self._say(data)

    def unknown_decl(self, data: str) -> None:
        if self._xml and data.startswith("CDATA["):
            self.handle_data(data[6:])

    # What becomes of them.

    def _end_open(self, ends: frozenset[str], stops: frozenset[str]) -> None:
        """Closes the outermost open tag of ends, with all that is open in it."""
        found = None
        for at in range(len(self._open) - 1, max(-1, len(self._open) - _LOOK_BACK), -1):
            tag = self._open[at][0]
            if tag in ends:
                found = at
            elif tag in stops or tag in _WALLS:
                break
        while found is not None and len(self._open) > found:
            self._pop()

    def _hides(self, tag: str, attrs: dict[str, str]) -> bool:
        return (
            "hidden" in attrs
            or "popover" in attrs
            or (tag == "dialog" and "open" not in attrs)
            or self._hiding.hides(tag, attrs)
        )

    def _void(self, tag: str, attrs: dict[str, str]) -> None:
        if tag in ("br", "hr"):
            self._break(tag)
        elif tag == "img" and (words := _one_line(attrs.get("alt", ""))):
            self._say(f"[image: {words}]")

    def _begin(self, tag: str, attrs: dict[str, str]) -> None:
        if tag in _CELLS and self._tables:
            self._cell(attrs)
        elif tag in _BLOCKS:
            self._break(tag)
        if tag in _HEADINGS:
            self._mark = _HEADINGS[tag]
        elif tag in _LISTS:
            start = attrs.get("start", "")
            first = int(start) if re.fullmatch(r"[0-9]{1,9}", start) else 1
            self._lists.append(first if tag == "ol" else None)
        elif tag == "li":
            self._item()
        elif tag == "table":
            if self._tables:
                self._tables[-1].whole = False
            self._tables.append(_Table())
        elif tag == "tr" and self._tables:
            self._tables[-1].next_row()
        elif tag == "sup":
            self._said.append("^")  # 10^6 must not turn into 106
        self._said.append(_AROUND.get(tag, ""))

    def _pop(self) -> None:
        tag, hides = self._open.pop()
        self._count[tag] -= 1
        if hides:
            self._out.pop()
        if self._out or hides:
            return
        if self._maybe > len(self._open):
            self._end_maybe()
        self._said.append(_AROUND.get(tag, ""))
        if tag in _CELLS and self._tables:
            return
        if tag in ("tr", "table"):
            if self._tables:
                table = self._tables[-1]
                table.data |= table.whole and table.cells > 1
            self._end_line()
        elif tag == "pre":
            self._end_line(as_is=True)
        elif tag in _BLOCKS:
            self._break(tag)
        if tag in _LISTS and self._lists:
            self._lists.pop()
        if tag in _LISTS or tag == "li" or tag in _HEADINGS:
            self._mark = ""
        elif tag == "table" and self._tables:
            self._tables.pop()

    def _say(self, text: str) -> None:
        if self._maybe and not self._noted and text.strip():
            self._noted = True
            self._said.append(f" {_MAYBE} ")
        self._said.append(text)

    def _end_maybe(self) -> None:
        self._maybe = 0
        if not self._noted:
            return
        self._noted = False
        if any(piece.strip() for piece in self._said) or not self.lines:
            self._said.append("] ")
        else:
            self.lines[-1] += "]"

    def _item(self) -> None:
        number = self._lists[-1] if self._lists else None
        self._mark = "- " if number is None else f"{number}. "
        if number is not None:
            self._lists[-1] = number + 1

    def _break(self, tag: str) -> None:
        """A new line, or a space where a line would tear the row of a table."""
        if self._count["pre"]:
            self._said.append("\n")
        elif self._tables and self._tables[-1].cells and tag not in _BREAK_A_ROW:
            self._said.append(" ")
        else:
            self._end_line()

    def _cell(self, attrs: dict[str, str]) -> None:
        table = self._tables[-1]
        for _ in range(table.wide):
            self._next_cell(table)
        while table.below.get(table.cells, 0) > 0:  # covered by a cell above
            table.below[table.cells] -= 1
            self._next_cell(table)
        self._next_cell(table)
        wide, high = _span(attrs.get("colspan")), _span(attrs.get("rowspan"))
        first = table.cells - 1
        for column in range(first, first + wide):
            table.below[column] = high - 1
        table.wide = wide - 1

    def _next_cell(self, table: _Table) -> None:
        if table.cells and table.whole:
            self._said.append(" | ")
        elif table.cells:
            self._end_line()
            if table.data:  # what follows keeps its column
                self._said.append(" | " * table.cells)
                table.whole = True
        table.cells += 1

    def _end_line(self, *, as_is: bool = False) -> None:
        text, self._said = _UNSEEN.sub("", "".join(self._said)), []
        inside = "  " * min(len(self._lists), 20)
        if as_is:
            rows = text.expandtabs(4).splitlines()
            while rows and not rows[0].strip():
                rows.pop(0)
            self.lines += [f"{inside}{row}".rstrip() for row in rows]
            return
        text = " ".join(text.split())
        if self._tables and self._tables[-1].cells and text:
            if not text.strip("| "):
                return
            self._tables[-1].whole = False
        if not text:
            return
        if self._mark:
            inside = inside[2:]
        self.lines.append(f"{inside}{self._mark}{text}")
        self._mark = ""


def _one_line(text: str) -> str:
    return " ".join(_UNSEEN.sub("", text).split())


def _span(value: str | None) -> int:
    text = (value or "").strip()
    return min(_MAX_SPAN, max(1, int(text))) if re.fullmatch(r"[0-9]{1,9}", text) else 1
