"""Web pages, notebooks and e-books as text, and their source for an edit."""

from __future__ import annotations

import io
import json
import os
import random
import re
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli import page_text
from cli.assist_tools import execute_editor_tool
from cli.file_kinds import document_kind
from cli.html_text import PageText, decoded
from cli.office_text import is_answer
from cli.tui.paste_drop import build_message_with_attachments
from integrations.shell.tools import ensure_shell_session, execute_shell_tool

LONG = "<p>filler</p>" * 1000


def lines(html: str) -> list[str]:
    return PageText().read(html).lines


def epub(chapters: dict[str, str], **more: str) -> bytes:
    items = "".join(f'<item id="c{at}" href="{name}" media-type="application/xhtml+xml"/>' for at, name in enumerate(chapters))  # fmt: skip
    spine = "".join(f'<itemref idref="c{at}"/>' for at in range(len(chapters)))
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as made:
        made.writestr("META-INF/container.xml", '<container><rootfiles><rootfile full-path="OPS/a.opf"/></rootfiles></container>')  # fmt: skip
        made.writestr("OPS/a.opf", f'<!DOCTYPE package><package xmlns:dc="d"><metadata><dc:title>A &amp; B</dc:title><dc:creator>Someone</dc:creator></metadata><manifest>{items}<item id="cov" href="c.svg" media-type="image/svg+xml"/></manifest><spine><itemref idref="cov"/>{spine}</spine></package>')  # fmt: skip
        for name, text in chapters.items():
            made.writestr(f"OPS/{name.replace('%20', ' ')}", text)
        for name, text in more.items():
            made.writestr(f"META-INF/{name}.xml", text)
    return out.getvalue()


def notebook(*cells: dict, **more: object) -> bytes:
    return json.dumps({"nbformat": 4, "metadata": {"language_info": {"name": "python"}}, "cells": cells, **more}).encode()  # fmt: skip


class HtmlTests(unittest.TestCase):
    def test_headings_paragraphs_and_lists(self) -> None:
        self.assertEqual(
            lines("<h1>Big  <b>news</b></h1>One<p>Two<br>three<ul><li>a<li>b<ol start=3><li><p>c</p><p>more</p><li>d</ol></ul>end"),
            ["# Big news", "One", "Two", "three", "- a", "- b", "  3. c", "    more", "  4. d", "end"],
        )  # fmt: skip

    def test_the_cells_of_a_table_stay_in_their_columns(self) -> None:
        self.assertEqual(
            lines("<table><tr><th>N<th>A<th>B<tr><td rowspan=2>x<td>1<td>2<tr><td>3<td><p>4</p><p>5</p><tr><td><td>6<tr><td colspan=2>w<td>z</table>"),
            ["N | A | B", "x | 1 | 2", "| 3 | 4 5", "| 6", "w | | z"],
        )  # fmt: skip
        self.assertEqual(
            lines("<table><tr><td>a<td rowspan=3>b<tr><td>c<tr><td>d<tr><td>e<td>f</table>"),
            ["a | b", "c", "d", "e | f"],
        )  # fmt: skip

    def test_a_table_that_only_makes_the_layout(self) -> None:
        self.assertEqual(
            lines("<table><tr><td><h2>Menu</h2><p>text</p><td><table><tr><td>in<td>ner</table><td>end</table>"),
            ["## Menu", "text", "in | ner", "end"],
        )  # fmt: skip

    def test_code_keeps_its_lines(self) -> None:
        self.assertEqual(
            lines("<pre>\ndef f():\n\n    return 1\n</pre>x"),
            ["def f():", "", "    return 1", "x"],
        )

    def test_signs_with_a_meaning(self) -> None:
        self.assertEqual(
            lines("10<sup>6</sup> <del>old</del> <q>said</q> soft&shy;ly <img alt='a cat'><img alt=''>"),
            ['10^6 ~~old~~ "said" softly [image: a cat]'],
        )  # fmt: skip

    def test_what_is_not_shown_is_left_out(self) -> None:
        for html, shown, hides in (
            ("<head><title>T</title><style>a{}</style></head><script>'<p>no'</script>yes", ["yes"], False),
            ("<svg><title>no</title></svg><template>no</template><noscript>no</noscript>yes", ["yes"], False),
            ("<div hidden>no<p>no</div>yes", ["yes"], True),
            ("<p style='color:red; DISPLAY : none'>no<p>yes", ["yes"], True),
            ("<div>a<span style='visibility:hidden'>no</div>yes", ["a", "yes"], True),
            ("<table><tr><td hidden>no</div><td>yes</table>", ["yes"], True),
            ("<dialog>no</dialog><dialog open>yes</dialog>", ["yes"], True),
            ("<div hidden> </div>yes", ["yes"], False),
        ):  # fmt: skip
            page = PageText().read(html)
            self.assertEqual((page.lines, page.hidden), (shown, hides), html)

    def test_what_the_style_sheet_of_the_page_hides(self) -> None:
        for css, tag, hidden in (
            (".x{display:none}", "p class='a x'", True),
            ("a{color:red} P.x , b { color:red; Display : None }", "p class=x", True),
            ("#i{visibility:hidden}", "p id=i", True),
            ("/*{*/.x{/**/dis\\70lay:n\\6fne/**/}", "p class=x", True),
            (".x.y{display:none}", "p class='y x'", True),
            ("@import 'a';@media print{.y{color:red}} .x{display:none}", "p class=x", True),
            (".x{display:none", "p class=x", True),
            (".x{display:none}.x{display:block}", "p class=x", False),
            (".x.open{display:block}.x{display:none}", "p class='x open'", False),
            (".x{display:none!important}.x{display:block}", "p class=x", True),
            (".x{display:none}", "p class=x style='display:block'", False),
            (".x{display:none!important}", "p class=x style='display:block'", True),
            ("@media print{.x{display:none}}", "p class=x", False),
            (".no .x{display:none}", "p class=x", False),
            (".x:hover{display:none}", "p class=x", False),
            (".x{color:red;.y{display:none}}", "p class=x", False),
            (".x.y{display:none}", "p class=x", False),
            ("p{backface-visibility:hidden}", "p", False),
            (".x{display:block;display:none}", "p class=x", True),
            (".x{display:none;display:block}", "p class=x", False),
            (".x{display:none;display:foo}", "p class=x", True),
            ("<!-- .x{display:none} -->", "p class=x", True),
            ("<![CDATA[ .x{display:none} ]]>", "p class=x", True),
            ("}.x{display:none}", "p class=x", True),
            (".a{content:'}'}.x{display:none}", "p class=x", True),
        ):  # fmt: skip
            page = PageText().read(f"<style>{css}</style><{tag}>text</p><p title=t>yes")
            text = "[the page may hide this: text]" if hidden else "text"
            self.assertEqual((page.lines, page.hidden), ([text, "yes"], False), css)
        for html in (
            "<style media='print'>.x{display:none}</style><p class=x>text",
            "<style>body{display:none}html{visibility:hidden}</style><html><body>text",
        ):
            self.assertEqual(lines(html), ["text"], html)

    def test_how_the_note_on_hidden_text_stands_in_the_text(self) -> None:
        style = "<style>.x{display:none}</style>"
        for html, shown in (
            ("a<b class=x>b<i class=x>c</i></b> d", ["a [the page may hide this: bc] d"]),
            ("a <b class=x> </b>c<div class=x><div></div></div>", ["a c"]),
            ("<div class=x><h2>T</h2><ul><li>two</ul></div>e", ["## [the page may hide this: T", "- two]", "e"]),
            ("<table><tr><td>a<td class=x>b<td>c</table>", ["a | [the page may hide this: b] | c"]),
            ("<ul><li class=x>b<li>c</ul>", ["- [the page may hide this: b]", "- c"]),
            ("<div class=x>open", ["[the page may hide this: open]"]),
            ("<div class=x hidden>no</div>a", ["a"]),
            ("price 5 <span class=x><div></div></span> after", ["price 5", "after"]),
            ("<h2>Title <span class=x><div></div></span></h2>", ["## Title"]),
            ("<table><tr><td>a<td>b<td class=x><ul></ul><td>c</table>", ["a | b |", "c"]),
            ("<table><tr class=x><td>a<td></table>", ["[the page may hide this: a | ]"]),
        ):  # fmt: skip
            self.assertEqual(lines(style + html), shown, html)

    def test_a_style_sheet_never_makes_words_disappear(self) -> None:
        pick = random.Random(3)
        tags = [
            "p",
            "div",
            "span",
            "b",
            "ul",
            "li",
            "table",
            "tr",
            "td",
            "h2",
            "pre",
            "br",
            "section",
            "sup",
        ]
        notes = 0
        for _ in range(3000):
            html = ""
            for at in range(pick.randrange(2, 14)):
                tag = pick.choice(tags)
                html += pick.choice((f"<{tag}>", f"<{tag} class=x>", f"</{tag}>", f"w{at} ", " "))  # fmt: skip
            plain = " ".join(lines(html))
            styled = " ".join(lines(f"<style>.x{{display:none}}</style>{html}"))
            notes += styled.count("may hide")
            self.assertEqual(styled.count("[the page"), styled.count("]"), html)
            styled = styled.replace("[the page may hide this:", " ").replace("]", " ")
            self.assertEqual(re.findall(r"w\d+", styled), re.findall(r"w\d+", plain), html)  # fmt: skip
        self.assertGreater(notes, 500)

    def test_what_a_browser_does_not_show(self) -> None:
        for html in (
            "<![CDATA[no]]>yes",
            "<div hidden/>no</div>yes",
            "<div popover>no</div>yes",
            "<noframes>no</noframes><noembed>no</noembed><video>no</video>yes",
        ):
            self.assertEqual(lines(html), ["yes"], html)
        for html in (
            "<p hidden><span>no<div>yes</div>",
            "<table><tr><td><div hidden>no<td>yes</table>",
            "<ul><li hidden><b>no<li>yes</ul>",
            "<p style='/**/display:\\6eone'>no<p>yes",
            "<p>yes<noscript><div>no</div></p>no</noscript>",
            "<ul><li>yes<template><li>no</template></ul>",
            "<svg><path/><g/></svg><!-->yes<!-- x -->",
            "<div><video src=a controls /></div><p>yes",
            "<table><tr><td><canvas></td><td>yes</table>",
            "<p><audio src=a /><p>yes",
            "<svg><defs><style/></defs><path/></svg><p>yes",
            "<ruby><rt>no</ruby>yes",
        ):
            self.assertEqual("".join(lines(html)).strip("-| "), "yes", html)
        page = PageText(xml=True).read("<div hidden=''/><p><![CDATA[yes]]></p>")
        self.assertEqual(page.lines, ["yes"])

    def test_a_list_in_a_cell_leaves_the_next_ones_in_their_columns(self) -> None:
        self.assertEqual(
            lines("<table><tr><th>N<th>Tags<th>Old<th>New<tr><td>x<td><ul><li>t</ul><td><td>7</table>"),
            ["N | Tags | Old | New", "x |", "- t", "| | | 7"],
        )  # fmt: skip

    def test_the_letters_of_old_pages(self) -> None:
        for data, text in (
            ("ä€".encode("cp1252"), "ä€"),
            ("<meta charset=iso-8859-1>€".encode("cp1252"), "<meta charset=iso-8859-1>€"),
            (b"<?xml encoding='koi8-r'?>" + "ж".encode("koi8-r"), "<?xml encoding='koi8-r'?>ж"),
            (b"<meta charset=hex>\xff", "<meta charset=hex>ÿ"),
            (b"<meta charset=undefined>\xff", "<meta charset=undefined>ÿ"),
            ("ä".encode("utf-16"), "ä"),
            (b"\xef\xbb\xbfx", "x"),
        ):  # fmt: skip
            self.assertEqual(decoded(data), text)


class _Folder(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.state = SimpleNamespace(project_root=self.root, editor_workspace=None)

    def tool(self, name: str, **arguments: object) -> str:
        return execute_editor_tool(self.state, name, arguments)

    def read(self, name: str, data: bytes, **more: object) -> str:
        (self.root / name).write_bytes(data)
        return self.tool("editor_read", path=name, **more)


class FileTests(_Folder):
    def test_a_short_page_comes_as_its_source(self) -> None:
        self.assertIn("<p>x</p>", self.read("a.html", b"<p>x</p>"))

    def test_a_long_page_comes_as_text_and_raw_gives_its_source(self) -> None:
        data = f"<title>My page</title><h1>Hi</h1>{LONG}<p>end</p>".encode()
        said = self.read("a.html", data).split("\n")
        self.assertEqual(said[0], "a.html (HTML, text only)")
        self.assertIn("raw=true gives its source", said[1])
        self.assertEqual(said[2:5], ["Title: My page", "# Hi", "filler"])
        self.assertEqual(said[-1], "end")
        raw = self.read("a.html", data, raw=True)
        self.assertIn("<h1>Hi</h1><p>filler", raw)
        self.assertIn("page=2 and raw=true)", raw)
        self.assertIn("<p>end</p>", self.read("a.html", data, raw="true", page=2))

    def test_an_edit_needs_the_source_and_shows_in_the_text(self) -> None:
        self.read("a.html", f"<h1>\nHi</h1>{LONG}".encode())
        said = self.tool("editor_propose_edit", path="a.html", old_string="# Hi", new_string="# Ho")  # fmt: skip
        self.assertIn("raw=true first", said)
        said = self.tool("editor_propose_edit", path="a.html", old_string="\nHi", new_string="\nHö")  # fmt: skip
        self.assertTrue(said.startswith("pending"), said)
        self.assertIn("# Hö\n", self.tool("editor_read", path="a.html"))

    def test_a_page_without_text_says_so(self) -> None:
        said = self.read("a.htm", b"<script>" + b"x" * 12_000 + b"</script>")
        self.assertIn("(no text in this page", said)

    def test_a_notebook(self) -> None:
        said = self.read(
            "a.ipynb",
            notebook(
                {"cell_type": "markdown", "source": ["# Hi\n", "there"]},
                {"cell_type": "code", "source": "a = 1\n\nb", "outputs": [
                    {"output_type": "stream", "text": ["one\n"]},
                    {"output_type": "display_data", "data": {"image/png": "iVBOR", "text/plain": "<Figure>"}},
                    {"output_type": "display_data", "data": {"image/png": "iVBOR"}},
                    {"output_type": "execute_result", "data": {"text/html": "<b>bold</b>"}},
                    {"output_type": "error", "ename": "E", "evalue": "bad", "traceback": ["\x1b[31mline 1\x1b[0m"]},
                ]},
                {"cell_type": "code", "source": "c", "outputs": [{"output_type": "stream", "text": "x" * 5000}]},
            ),
        ).split("\n")  # fmt: skip
        self.assertEqual(said[0], "a.ipynb (Jupyter, 3 cells, python, text only)")
        self.assertEqual(
            said[2:],
            ["--- cell 1, markdown ---", "# Hi", "there", "--- cell 2, code ---", "a = 1", "", "b", "Output:", "one", "<Figure>", "(a picture)",
             "(a picture)", "bold", "line 1", "E: bad", "--- cell 3, code ---", "c", "Output:", "x" * 2000,
             "(3000 more characters of output are left out)"],
        )  # fmt: skip

    def test_an_error_is_not_cut_off_and_names_stay_on_their_line(self) -> None:
        said = self.read(
            "a.ipynb",
            notebook(
                {"cell_type": "code\n--- cell 9 ---", "source": "a", "outputs": [
                    {"output_type": "stream", "text": "x" * 5000},
                    {"output_type": "display_data", "data": {"application/json\nz": {}}},
                    {"output_type": "display_data", "data": {"text/latex": "$y$"}},
                    {"output_type": "error", "ename": "ValueError", "evalue": "BOOM", "traceback": ["t" * 5000]},
                ]},
                metadata={"language_info": {"name": "py\nthon"}},
            ),
        )  # fmt: skip
        self.assertIn("(Jupyter, 1 cell, py thon, text only)\n", said)
        self.assertIn("\n--- cell 1, code --- cell 9 --- ---\n", said)
        self.assertTrue(said.endswith("more characters of output are left out)\n" + "t" * 1000 + "\nValueError: BOOM"), said[-99:])  # fmt: skip
        said = self.read("a.ipynb", notebook({"outputs": [{"data": {"application/json\nz": {}}}, {"data": {"text/latex": "$y$"}}]}))  # fmt: skip
        self.assertIn("(output of another type: application/json z)\n$y$", said)

    def test_a_notebook_of_the_old_form(self) -> None:
        data = json.dumps({"nbformat": 3, "worksheets": [{"cells": [{"cell_type": "heading", "level": 2, "source": "T"}, {"cell_type": "code", "input": "a", "outputs": [{"output_type": "pyout", "text": "1", "png": "x"}]}]}]})  # fmt: skip
        said = self.read("a.ipynb", data.encode())
        self.assertIn("## T\n", said)
        self.assertIn("a\nOutput:\n1\n(a picture)", said)

    def test_an_e_book(self) -> None:
        book = epub({"one%20x.xhtml": "<title/><h1>I</h1><p>first</p>", "two.xhtml": "<p>second</p><p hidden='hidden'>no</p>"})  # fmt: skip
        self.assertEqual(
            self.read("a.epub", book).split("\n"),
            ["a.epub (EPUB, 2 sections, text only)", "Title: A & B", "By: Someone", "--- section 1 of 2 ---", "# I", "first",
             "--- section 2 of 2 ---", "second", "(text that the page hides is left out)"],
        )  # fmt: skip
        said = self.tool("editor_propose_edit", path="a.epub", content="x")
        self.assertIn("is an EPUB file. It can be read, but not edited", said)

    def test_a_locked_e_book_says_so(self) -> None:
        for name, locked in (("two.xhtml", True), ("font.otf", False)):
            lock = f'<encryption><enc:EncryptedData><enc:CipherReference URI="OPS/{name}"/></enc:EncryptedData></encryption>'  # fmt: skip
            said = self.read("a.epub", epub({"two.xhtml": "<p>x</p>"}, encryption=lock))
            self.assertEqual("locked by its shop" in said, locked, said)

    def test_what_cannot_be_read_says_why(self) -> None:
        empty = io.BytesIO()
        with zipfile.ZipFile(empty, "w") as made:
            made.writestr("x", "y")
        for name, data, reason in (
            ("a.epub", empty.getvalue(), "is not an e-book"),
            ("a.epub", b"PK\x03\x04 broken", "damaged"),
            ("a.epub", epub({})[:-30], "damaged"),
            ("a.ipynb", b'{"cells": [', "damaged"),
            ("a.ipynb", b"[" * 5 + b"{}", None),
            ("a.ipynb", b'{"a": 1}', "is not a notebook"),
            ("a.ipynb", b'{"cells": ' + b"[" * 100_000, "could not be read"),
        ):
            said = self.read(name, data)
            self.assertEqual(said.startswith("error: "), reason is not None, said)
            self.assertIn(reason or "", said)
        self.assertIn("only 1 part", self.read("a.epub", epub({"a": "x"}), page=2))

    def test_the_kind_needs_the_name_and_the_start(self) -> None:
        long = b"x" * 12_000
        for name, data, kind in (
            ("a.html", long, "HTML"),
            ("a.HTM", "x".encode("utf-16"), "HTML"),
            ("a.html", b"x", None),
            ("a.html", b"\x89PNG" + long, None),
            ("a.txt", long, None),
            ("a.ipynb", b'\xef\xbb\xbf \n{"', "Jupyter"),
            ("a.ipynb", b"", None),
            ("a.epub", b"PK\x03\x04", "EPUB"),
            ("a.epub", b"text", None),
        ):
            (self.root / name).write_bytes(data)
            self.assertEqual(document_kind(self.root / name), kind, name)

    def test_a_style_sheet_that_is_too_large_is_said(self) -> None:
        style = "<style>" + "p.a{display:none}" * 6000 + "</style>"
        said = self.read("a.html", f"{style}<p class=a>x".encode())
        self.assertIn("style sheet is too large: hidden text may", said)
        style = "<style>" + "p{display:block}" * 4000 + "</style>"
        said = self.read("a.html", (style + "<p>x" * 900).encode(), page=1)
        self.assertIn("style sheet is too large: hidden text may", said)

    def test_the_ending_says_that_empty_tags_are_closed(self) -> None:
        data = f"<html><div hidden=''/><p>yes</p>{LONG}</html>".encode()
        self.assertIn("\nyes\n", self.read("a.xhtml", data))
        self.assertIn("\nyes\n", self.read("a.xhtml", b"\xef\xbb\xbf" + data))
        self.assertNotIn("\nyes\n", self.read("a.html", data))

    def test_a_page_in_utf_16_is_not_offered_for_an_edit(self) -> None:
        said = self.read("a.html", "<h1>Hä</h1>".encode("utf-16"))
        self.assertIn("in UTF-16 and cannot be edited here)\n# Hä", said)

    def test_without_the_reading_tool_the_source_comes_with_the_message(self) -> None:
        (self.root / "a.ipynb").write_bytes(notebook({"source": "a = 1"}))
        for tools, words in (("1", "(Jupyter, path only"), ("0", "a = 1")):
            with mock.patch.dict(os.environ, {"SOPHON_EDITOR_TOOLS": tools}):
                said = build_message_with_attachments("q", [self.root / "a.ipynb"])
            self.assertIn(words, said)

    def test_the_other_ways_to_a_file_name_the_tool_that_reads_it(self) -> None:
        path = self.root / "a.epub"
        path.write_bytes(epub({"a": "x"}))
        said = build_message_with_attachments("q", [path])
        self.assertIn("(EPUB, path only; editor_read reads its text)", said)
        said = execute_shell_tool(ensure_shell_session(self.root), "shell_read", {"path": str(path)})  # fmt: skip
        self.assertIn("an e-book, not text. editor_read", said)


class DamagedTests(unittest.TestCase):
    def test_damaged_files_only_ever_give_an_answer_or_an_error(self) -> None:
        pick = random.Random(7)
        page = "<title>t</title><ul><li hidden>a<li>b</ul><table><tr><td rowspan=2>x<td colspan=3>y<tr><td><pre>z</pre></table><h1>q</h1>"  # fmt: skip
        book = notebook({"cell_type": "code", "source": ["a"], "outputs": [{"data": {"text/plain": "x"}}, {"output_type": "error", "traceback": ["t"]}]})  # fmt: skip
        tags = [b"<", b">", b"</", b"<td>", b"</table>", b"<table>", b"<li>", b"</li>", b"<pre>", b"</pre>", b"<!", b"<![CDATA[", b"&#0;", b"\xff", b"</ul>", b"<div hidden>", b"</div>", b"<svg>", b"<style>", b"</style>", b".x{display:none}", b"{", b"}", b" class=x "]  # fmt: skip
        json_bits = [b"null", b"[]", b"{}", b"1", b'"a"', b",", b"true", b"-1", b""]
        answers = 0
        for _ in range(3000):
            kind = pick.choice(("HTML", "Jupyter", "EPUB"))
            data = bytearray(book if kind == "Jupyter" else page.encode())
            for _ in range(pick.randrange(1, 5)):
                at = pick.randrange(len(data) + 1)
                data[at : at + pick.randrange(9)] = pick.choice(json_bits if kind == "Jupyter" else tags)  # fmt: skip
            if kind == "EPUB":
                data = bytearray(epub({"a.xhtml": data.decode("latin-1")}))
                if pick.random() < 0.5:
                    data[pick.randrange(len(data))] = pick.randrange(256)
            found = page_text._child(bytes(data), pick.choice((1, 1, 2)), 300, kind)
            self.assertTrue(is_answer(found) or isinstance(found.get("error"), str))
            self.assertNotRegex(str(found.get("error")), r"could not be read \((Type|Attribute|Index|Key|Name|Recursion)Error")  # fmt: skip
            answers += "text" in found
        self.assertGreater(answers, 1000)


if __name__ == "__main__":
    unittest.main()
