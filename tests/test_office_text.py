"""Word, Excel and PowerPoint files as text, and what is said about files that are not text."""

from __future__ import annotations

import io
import os
import random
import subprocess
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

from cli import office_text, pdf_text
from cli.assist_tools import EDITOR_READ_TOOL, execute_editor_tool
from cli.file_kinds import document_kind, not_text
from cli.tui.paste_drop import build_message_with_attachments
from integrations.shell.tools import ensure_shell_session, execute_shell_tool

_MAIN = {
    "word/document.xml": "word",
    "xl/workbook.xml": "xl",
    "ppt/presentation.xml": "ppt",
}


def rels(**links: tuple[str, str]) -> str:
    return "<Relationships>" + "".join(f'<Relationship Id="{name}" Type="http://x/{kind}" Target="{to}"/>' for name, (kind, to) in links.items()) + "</Relationships>"  # fmt: skip


def office(parts: dict[str, str | bytes], packed: int = zipfile.ZIP_DEFLATED) -> bytes:
    main = next(name for name in parts if name in _MAIN)
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", packed) as made:
        made.writestr("_rels/.rels", rels(r1=("officeDocument", main)))
        for name, text in parts.items():
            made.writestr(name, text)
    return out.getvalue()


STYLES = "<w:styles>" + "".join(f'<w:style w:styleId="{at}"><w:name w:val="{name}"/></w:style>' for at, name in (("Title", "Title"), ("Heading2", "heading 2"), ("berschrift1", "heading 1"), ("Titre3", "heading 3"), ("Bul", "List Bullet"), ("ListParagraph", "List Paragraph"))) + "</w:styles>"  # fmt: skip


def word(body: str, **more: str) -> bytes:
    more = {"styles": STYLES, **more}
    links = rels(**{name: (name, f"{name}.xml") for name in more})
    return office({"word/document.xml": f'<w:document xmlns:w="w"><w:body>{body}</w:body></w:document>', "word/_rels/document.xml.rels": links, **{f"word/{name}.xml": text for name, text in more.items()}})  # fmt: skip


def p(text: str, props: str = "", run: str = "") -> str:
    return f"<w:p><w:pPr>{props}</w:pPr><w:r><w:rPr>{run}</w:rPr><w:t>{text}</w:t></w:r></w:p>"


def excel(sheets: dict[str, str], shared: str = "", styles: str = "", book: str = "", states: dict[str, str] | None = None) -> bytes:  # fmt: skip
    links = {f"s{at}": ("worksheet", f"worksheets/s{at}.xml") for at in range(len(sheets))}  # fmt: skip
    links |= {"sst": ("sharedStrings", "/xl/shared.xml"), "sty": ("styles", "styles.xml")}  # fmt: skip
    named = "".join(f'<sheet name="{name}" sheetId="{at}" r:id="s{at}" state="{(states or {}).get(name, "visible")}"/>' for at, name in enumerate(sheets))  # fmt: skip
    parts = {
        "xl/workbook.xml": f"<workbook>{book}<sheets>{named}</sheets></workbook>".replace("<workbook>", '<workbook xmlns:r="r">'),
        "xl/_rels/workbook.xml.rels": rels(**links),
        "xl/shared.xml": f"<sst>{shared}</sst>",
        "xl/styles.xml": f"<styleSheet>{styles}</styleSheet>",
    }  # fmt: skip
    for at, rows in enumerate(sheets.values()):
        parts[f"xl/worksheets/s{at}.xml"] = f"<worksheet><sheetData>{rows}</sheetData></worksheet>"  # fmt: skip
    return office(parts)


def slides(*texts: str, notes: str = "", ids: str = 'id="256" r:id="{}"') -> bytes:
    listed = "".join(f"<p:sldId {ids.format(f'r{at}')}/>" for at in range(len(texts)))
    parts = {
        "ppt/presentation.xml": f'<p:presentation xmlns:p="p" xmlns:r="r"><p:sldIdLst>{listed}</p:sldIdLst></p:presentation>',
        "ppt/_rels/presentation.xml.rels": rels(**{f"r{at}": ("slide", f"slides/s{9 - at}.xml") for at in range(len(texts))}),
    }  # fmt: skip
    for at, text in enumerate(texts):
        parts[f"ppt/slides/s{9 - at}.xml"] = text if text.startswith("<p:sld") else f'<p:sld xmlns:p="p" xmlns:a="a">{text}</p:sld>'  # fmt: skip
    if notes:
        parts["ppt/slides/_rels/s9.xml.rels"] = rels(n=("notesSlide", "../notes/n1.xml"))  # fmt: skip
        parts["ppt/notes/n1.xml"] = f'<p:notes xmlns:p="p" xmlns:a="a">{notes}</p:notes>'  # fmt: skip
    return office(parts)


def a(text: str) -> str:
    return f"<a:p><a:r><a:t>{text}</a:t></a:r></a:p>"


class _Folder(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.state = SimpleNamespace(project_root=self.root, editor_workspace=None)

    def read(self, name: str, data: bytes, **more: object) -> str:
        (self.root / name).write_bytes(data)
        return execute_editor_tool(self.state, "editor_read", {"path": name, **more})


class WordTests(_Folder):
    def lines(self, body: str, **more: str) -> list[str]:
        return self.read("a.docx", word(body, **more)).split("\n")

    def test_paragraphs_headings_and_lists(self) -> None:
        said = self.lines(
            p("Report", '<w:pStyle w:val="Title"/>')
            + p(
                "Costs",
                '<w:pStyle w:val="Heading2"/><w:numPr><w:numId w:val="3"/></w:numPr>',
            )
            + p("Kosten", '<w:pStyle w:val="berschrift1"/>')
            + p("Trois", '<w:pStyle w:val="Titre3"/>')
            + p("one", '<w:numPr><w:numId w:val="1"/></w:numPr>')
            + p("two", '<w:pStyle w:val="Bul"/>')
            + p(
                "no",
                '<w:pStyle w:val="ListParagraph"/><w:numPr><w:numId w:val="0"/></w:numPr>',
            )
            + p("off", '<w:pStyle w:val="Bul"/><w:numPr><w:numId w:val="0"/></w:numPr>')
            + p("")
            + "<w:p><w:r><w:t>a</w:t><w:tab/><w:t>b</w:t><w:br/><w:t>c &amp; é</w:t></w:r></w:p>"
        )
        self.assertEqual(said, ["a.docx (Word, text only)", "# Report", "## Costs", "# Kosten", "### Trois", "- one", "- two", "no", "off", "a\tb", "c & é"])  # fmt: skip

    def test_a_table_and_one_inside_it(self) -> None:
        def row(*cells: str) -> str:
            return "<w:tr>" + "".join(f"<w:tc>{cell}</w:tc>" for cell in cells) + "</w:tr>"  # fmt: skip

        inner = f"<w:tbl>{row(p('x'), p('y'))}</w:tbl>"
        said = self.lines(f"<w:tbl>{row(p('a') + p('b'), p(''), p('c'))}{row(inner, p('d'), p('e'))}</w:tbl>{p('after')}")  # fmt: skip
        self.assertEqual(said[1:], ["a / b |  | c", "x | y | d | e", "after"])

    def test_signs_that_are_tags(self) -> None:
        said = self.lines('<w:p><w:r><w:t>2020</w:t><w:noBreakHyphen/><w:t>2024, </w:t><w:noBreakHyphen/><w:t>5</w:t><w:ptab/><w:sym w:font="Wingdings" w:char="F0E0"/><w:t>b</w:t></w:r></w:p>')  # fmt: skip
        self.assertEqual(said[1:], ["2020-2024, -5\t\ufffdb"])

    def test_tracked_changes_show_the_text_as_it_is_now(self) -> None:
        run = "<w:r><w:t>{}</w:t></w:r>"
        said = self.lines(
            f"<w:p><w:moveFrom>{run.format('Clause')}</w:moveFrom></w:p><w:p><w:moveTo>{run.format('Clause')}</w:moveTo></w:p>"
            + p("seen", run="<w:rPrChange><w:rPr><w:vanish/></w:rPr></w:rPrChange>")
            + p("body", '<w:pPrChange><w:pPr><w:pStyle w:val="Title"/></w:pPr></w:pPrChange>')
            + "<w:p><w:del><w:r><w:noBreakHyphen/></w:r></w:del></w:p>"
        )  # fmt: skip
        self.assertEqual(said[1:], ["Clause", "seen", "body"])

    def test_cells_over_several_columns_keep_the_others_in_place(self) -> None:
        def cell(text: str, wide: str = "") -> str:
            return f"<w:tc><w:tcPr>{wide}</w:tcPr>{p(text)}</w:tc>"

        def table(row: str) -> str:
            return f"<w:tbl><w:tr>{row}</w:tr></w:tbl>"

        two = '<w:gridSpan w:val="2"/>'
        for row, wanted in (
            (cell("Total", two) + cell("119"), "Total |  | 119"),
            ('<w:trPr><w:gridBefore w:val="2"/></w:trPr>' + cell("119"), " |  | 119"),
            (f"<w:tc><w:tcPr>{two}</w:tcPr>{table(cell('in', two) + cell('x'))}</w:tc>" + cell("y"), "in | | x |  | y"),
        ):  # fmt: skip
            self.assertEqual(self.lines(table(row))[1:], [wanted])

    def test_a_text_box_leaves_the_paragraph_around_it_alone(self) -> None:
        said = self.lines(f'<w:p><w:pPr><w:pStyle w:val="Title"/></w:pPr><w:r><w:t>He</w:t><w:txbxContent>{p("box")}</w:txbxContent><w:t>ad</w:t></w:r></w:p>')  # fmt: skip
        self.assertEqual(said[1:], ["box", "# Head"])

    def test_hidden_text_stays_hidden_after_a_line_break(self) -> None:
        said = self.lines("<w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>one</w:t><w:br/><w:t>two</w:t></w:r></w:p>")  # fmt: skip
        self.assertEqual(said[1:], ["(text that the file hides is left out)"])

    def test_how_a_word_is_said_is_left_out(self) -> None:
        said = self.lines("<w:p><w:r><w:ruby><w:rt><w:r><w:t>kana</w:t></w:r></w:rt><w:rubyBase><w:r><w:t>KANJI</w:t></w:r></w:rubyBase></w:ruby></w:r></w:p>")  # fmt: skip
        self.assertEqual(said[1:], ["KANJI"])

    def test_a_run_inside_a_run(self) -> None:
        inner = "<w:r><w:t>K</w:t></w:r>"
        said = self.lines(f"<w:p><w:r><w:t>before </w:t>{inner}<w:t> after</w:t></w:r></w:p><w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>no</w:t>{inner}<w:t>no</w:t></w:r></w:p>")  # fmt: skip
        self.assertEqual(said[1:3], ["before K after", "K"])

    def test_what_the_file_hides_or_deleted_or_says_twice(self) -> None:
        said = self.lines(
            p("secret", run="<w:vanish/>")
            + p("seen", run='<w:vanish w:val="0"/>')
            + "<w:p><w:del><w:r><w:delText>old</w:delText></w:r></w:del><w:ins><w:r><w:t>new</w:t></w:r></w:ins></w:p>"
            + "<w:p><w:r><w:instrText>PAGE</w:instrText></w:r></w:p>"
            + f"<mc:AlternateContent><mc:Choice>{p('box')}</mc:Choice><mc:Fallback>{p('box')}</mc:Fallback></mc:AlternateContent>"
        )
        self.assertEqual(said[1:], ["seen", "new", "box", "(text that the file hides is left out)"])  # fmt: skip

    def test_notes_and_comments_stand_at_the_end(self) -> None:
        said = self.lines(p("text"), footnotes=f"<w:footnotes>{p('foot')}</w:footnotes>", endnotes=f"<w:endnotes>{p('end')}</w:endnotes>", comments=f"<w:comments>{p('why?')}</w:comments>")  # fmt: skip
        self.assertEqual(said[1:], ["text", "--- footnotes ---", "foot", "--- endnotes ---", "end", "--- comments ---", "why?"])  # fmt: skip

    def test_a_long_file_is_read_in_parts_and_nothing_is_lost(self) -> None:
        words = [f"w{at}" for at in range(9000)]
        body = "".join(p(" ".join(words[at : at + 40])) for at in range(0, 5000, 40)) + p(" ".join(words[5000:]))  # fmt: skip
        seen, part, calls = "", 1, 0
        while part:
            said = self.read("a.docx", word(body), page=part)
            self.assertLessEqual(len(said), 12_000)
            self.assertNotIn("…", said)
            self.assertIn(f"part {part}", said.split("\n")[0])
            seen += "".join(line for line in said.split("\n")[1:] if not line.startswith("(more follows"))  # fmt: skip
            calls += 1
            part = part + 1 if f"editor_read again with page={part + 1})" in said else 0
        self.assertGreater(calls, 3)
        self.assertEqual(seen.replace(" ", ""), "".join(words))
        self.assertIn("has only", self.read("a.docx", word(body), page=calls + 1))

    def test_a_file_without_text(self) -> None:
        self.assertEqual(self.lines("")[1:], ["(no text in this file)"])


class ExcelTests(_Folder):
    def lines(self, *given: object, **more: object) -> list[str]:
        return self.read("a.xlsx", excel(*given, **more)).split("\n")  # type: ignore[arg-type]

    def test_cells_stand_where_they_are(self) -> None:
        rows = (
            '<row r="2"><c r="A2" t="s"><v>1</v></c><c r="D2"><v>1.5</v></c></row>'
            '<row r="4"><c r="B4" t="b"><v>1</v></c><c r="AZ4" t="inlineStr"><is><t>far</t></is></c></row>'
            '<row><c t="str"><f>A1</f><v>made</v></c><c><f>SUM(A1)</f></c><c t="e"><v>#REF!</v></c><c t="s"><v>99</v></c></row><row/>'
        )
        shared = "<si><t>no</t></si><si><r><t>two </t></r><r><t>runs\nhere</t></r><rPh><t>said</t></rPh></si>"
        said = self.lines({"Data": rows, "Empty": "", "Old": ""}, shared, states={"Old": "veryHidden"})  # fmt: skip
        self.assertEqual(said, [
            "a.xlsx (Excel, 3 sheets, text only)", "--- sheet Data ---",
            "2 | two runs here |  |  | 1.5", "4 |  | TRUE | AZ: far", "5 | made | =SUM(A1) | #REF!",
            "--- sheet Empty ---", "(no cells with text; a chart has none)",
            "--- sheet Old (hidden) ---", "(no cells with text; a chart has none)",
        ])  # fmt: skip

    def test_formulas_without_a_result(self) -> None:
        said = self.lines({"S": '<row><c t="str"><f>IF(B1="","",B1)</f><v></v></c><c><f t="shared" si="0">B1</f></c><c><f t="shared" si="0"/></c></row>'})  # fmt: skip
        self.assertEqual(
            said[-1], "1 |  | =B1 | =(as in a cell before it, no result yet)"
        )

    def test_a_formula_without_any_result(self) -> None:
        said = self.lines({"S": '<row><c t="str"><f>A1</f></c></row>'})
        self.assertEqual(said[-1], "1 | =A1")

    def test_how_a_word_is_said_is_left_out(self) -> None:
        said = self.lines({"S": '<row><c t="inlineStr"><is><t>KANJI</t><rPh sb="0"><t>kana</t></rPh></is></c><c><v>5</v></c></row>'})  # fmt: skip
        self.assertEqual(said[-1], "1 | KANJI | 5")

    def test_dates_times_and_hours(self) -> None:
        styles = (
            '<numFmts><numFmt numFmtId="164" formatCode="dd/mm/yyyy"/><numFmt numFmtId="165" formatCode="[h]:mm"/>'
            '<numFmt numFmtId="166" formatCode="0 &quot;days&quot;"/><numFmt numFmtId="167" formatCode="[Red]0.0"/></numFmts>'
            '<cellStyleXfs><xf numFmtId="14"/></cellStyleXfs><cellXfs>'
            + "".join(
                f'<xf numFmtId="{at}"/>' for at in (0, 14, 164, 165, 166, 167, 46)
            )
            + "</cellXfs>"
        )
        cells = [(46384, 0), (46384, 1), (46384.5, 2), (1.25, 3), (3, 4), (5, 5), (1.5, 6), (0.75, 1), (1, 1), (61, 1), ("x", 1), ("1e99", 1), (-1.5, 3), ("inf", 3), ("nan", 1)]  # fmt: skip
        row = "<row>" + "".join(f'<c s="{style}"><v>{value}</v></c>' for value, style in cells) + "</row>"  # fmt: skip
        dates = "46384 | 2026-12-28 | 2026-12-28 12:00:00 | 30:00:00 | 3 | 5 | 36:00:00 | 18:00:00 | 1900-01-01 | 1900-03-01 | x | 1e99 | -36:00:00 | inf | nan"
        self.assertEqual(self.lines({"S": row}, "", styles)[2], f"1 | {dates}")
        said = self.lines({"S": '<row><c s="1"><v>1</v></c></row>'}, "", styles, '<workbookPr date1904="1"/>')  # fmt: skip
        self.assertEqual(said[2], "1 | 1904-01-02")

    def test_a_long_sheet_says_that_it_goes_on(self) -> None:
        rows = "".join(f"<row><c><v>{at}</v></c></row>" for at in range(3000))
        said = self.read("a.xlsx", excel({"S": rows, "T": "<row><c><v>7</v></c></row>"}), page=2)  # fmt: skip
        self.assertIn("(Excel, 2 sheets, part 2, text only)\n--- sheet S (continued) ---\n", said)  # fmt: skip


class PowerPointTests(_Folder):
    def test_slides_in_their_order_with_notes(self) -> None:
        number = '<a:p><a:fld type="slidenum"><a:t>1</a:t></a:fld></a:p>'
        hidden = f'<p:sld xmlns:p="p" xmlns:a="a" show="0">{a("two")}</p:sld>'
        table = f"<a:tbl><a:tr><a:tc><a:txBody>{a('x')}</a:txBody></a:tc><a:tc><a:txBody>{a('y')}</a:txBody></a:tc></a:tr></a:tbl>"
        broken = "<a:p><a:r><a:t>up</a:t></a:r><a:br><a:rPr/></a:br><a:r><a:t>down</a:t></a:r></a:p>"  # fmt: skip
        want = [
            "a.pptx (PowerPoint, 4 slides, text only)",
            *("--- slide 1 ---", "one", "--- notes of slide 1 ---", "say this"),
            *("--- slide 2 (hidden) ---", "two", "--- slide 3 ---", "x | y"),
            *("up", "down", "--- slide 4 ---", "(no text on this slide)"),
        ]
        for ids in ('id="256" r:id="{}"', 'r:id="{}" id="256"'):
            made = slides(a("one") + number, hidden, table + broken, "", notes=a("say this") + number, ids=ids)  # fmt: skip
            self.assertEqual(self.read("a.pptx", made).split("\n"), want)


class RefusedTests(_Folder):
    def test_the_font_for_signs_is_no_sign(self) -> None:
        text = '<a:p><a:r><a:rPr><a:sym typeface="Wingdings"/></a:rPr><a:t>x</a:t></a:r></a:p>'
        self.assertEqual(self.read("a.pptx", slides(text)).split("\n")[-1], "x")

    def test_what_cannot_be_read_says_why(self) -> None:
        good = word(p("x"))
        locked = bytearray(good)
        for mark, at in ((b"PK\x01\x02", 8), (b"PK\x03\x04", 6)):
            place = -1
            while (place := good.find(mark, place + 1)) >= 0:
                locked[place + at] |= 1
        for name, data, reason in (
            ("old.docx", b"\xd0\xcf\x11\xe0" + b"x" * 99, "old Office format"),
            ("half.docx", good[: len(good) // 2], "damaged"),
            ("start.docx", b"PK\x03\x04", "damaged"),
            ("locked.docx", bytes(locked), "locked with a password"),
            ("packed.docx", office({"word/document.xml": "<document/>"}, zipfile.ZIP_BZIP2), "does not use"),
            ("xml.docx", word("<w:p>"), "damaged"),
            ("other.docx", office({"word/document.xml": "<html/>"}), "not a Word, Excel or PowerPoint file"),
            ("many.docx", b"PK\x03\x04" + b"PK\x01\x02" * 20_001, "too many parts"),
        ):  # fmt: skip
            with self.subTest(name):
                said = self.read(name, data)
                self.assertTrue(said.startswith("error: "), said)
                self.assertIn(reason, said)

    def test_a_file_of_another_office_kind_is_read_as_what_it_is(self) -> None:
        self.assertIn("--- slide 1 ---\nhi", self.read("a.docx", slides(a("hi"))))

    def test_entities_and_outside_links_are_not_followed(self) -> None:
        bomb = '<!DOCTYPE x [<!ENTITY a "aaaa">]><w:document xmlns:w="w"><w:body><w:p><w:r><w:t>&a;</w:t></w:r></w:p></w:body></w:document>'
        for text in (bomb, bomb.encode("utf-16")):
            self.assertIn("never writes", self.read("a.docx", office({"word/document.xml": text})))  # fmt: skip
        links = rels(f=("footnotes", "f.xml")).replace("/>", ' TargetMode="External"/>')
        outside = office({"word/document.xml": f"<document><body>{p('x')}</body></document>", "word/_rels/document.xml.rels": links, "word/f.xml": f"<footnotes>{p('no')}</footnotes>"})  # fmt: skip
        self.assertNotIn("no", self.read("a.docx", outside).split("\n"))
        with (
            mock.patch.object(office_text, "MAX_UNPACKED", 1000),
            self.assertRaisesRegex(office_text.OfficeError, "unpacks to more"),
        ):
            archive = office_text._Archive(word(p("x" * 5000)))
            archive.read("word/document.xml", lambda *_: None)

    def test_a_file_made_to_fill_the_memory_is_refused(self) -> None:
        many = "<si/>" * 30
        with mock.patch.multiple(office_text, _MAX_STRINGS=20, _MAX_PARAGRAPH=50, _MAX_DEPTH=20):  # fmt: skip
            for data, reason in (
                (word("<w:tr><w:tc>" * 20 + "</w:tc></w:tr>" * 20), "never writes"),
                (word(p("x" * 51)), "never writes"),
                (excel({"S": ""}, many), "too large"),
                (
                    word(f"<w:tr><w:tc>{p('x' * 40)}{p('x' * 40)}" + "</w:tc></w:tr>"),
                    "never writes",
                ),
                (
                    excel(
                        {
                            "S": f"<row><c><v>{'1' * 30}</v></c><c><v>{'1' * 30}</v></c></row>"
                        }
                    ),
                    "a row",
                ),
                (
                    excel(
                        {"S": '<row><c t="s"><v>0</v></c><c t="s"><v>0</v></c></row>'},
                        f"<si><t>{'x' * 30}</t></si>",
                    ),
                    "a row",
                ),
            ):
                self.assertIn(reason, str(office_text._child(data, 1, 900)["error"]))
            fine = word("".join(p("x" * 40) for _ in range(5)))
            self.assertIn("text", office_text._child(fine, 1, 900))
            for part in (1, 2):
                text = str(office_text._child(fine, part, 100)["text"])
                self.assertTrue(40 <= len(text) <= 100, text)
        for name, most, data in (
            ("_MAX_CELLS", 3, word("<w:tr>" + "<w:tc/>" * 4 + "</w:tr>")),
            ("_MAX_LISTED", 9, excel({}, book="<sheet/>" * 10)),
            ("_MAX_LISTED", 9, excel({"S": ""}, styles="<cellXfs>" + "<xf/>" * 10 + "</cellXfs>")),
            ("_MAX_LISTED", 1, slides(a("x"), a("y"))),
            ("_MAX_STRING_CHARS", 20, excel({"S": ""}, "<si><t>" + "x" * 21 + "</t></si>")),
            ("_MAX_WAITING", 90, excel({"S": '<row><c t="s"><v>0</v></c></row>' * 4}, f"<si><t>{'x' * 30}</t></si>")),
            ("_MAX_NAMES", 90, word("".join(f"<w:a{at}/>" for at in range(99)))),
            ("_MAX_TAG", 200_000, word("<!--" + "x" * 300_000 + "-->" + p("x"))),
        ):  # fmt: skip
            self.assertIn("text", office_text._child(data, 1, 900), name)
            with mock.patch.object(office_text, name, most):
                self.assertIn("error", office_text._child(data, 1, 900), name)
        # Only what waits counts, so a long workbook is read to its end.
        rows = "<row><c><v>12345678</v></c></row>" * 200
        with mock.patch.multiple(office_text, _MAX_WAITING=500, _CHUNK=200):
            self.assertIn("200 | 1", str(office_text._child(excel({"S": rows}), 1, 9000)["text"]))  # fmt: skip
        with mock.patch.object(office_text, "_MAX_CELL", 5):
            found = office_text._child(excel({"S": '<row><c t="s"><v>0</v></c></row>'}, "<si><t>1234567</t></si>"), 1, 900)  # fmt: skip
            self.assertIn("12345 (the rest", str(found["text"]))
        with mock.patch.object(office_text, "_MAX_COLUMNS", 3):
            found = office_text._child(excel({"S": "<row>" + "<c><v>1</v></c>" * 9 + "</row>"}), 1, 900)  # fmt: skip
            self.assertIn("1 | 1 | 1 | 1", str(found["text"]))
            self.assertNotIn("1 | 1 | 1 | 1 | 1", str(found["text"]))

    def test_damaged_files_only_ever_give_an_error(self) -> None:
        pick = random.Random(5)
        rows = '<row r="1"><c r="A1" t="s" s="1"><v>0</v></c><c><f>A</f></c></row>'
        good = [
            word(p("x", '<w:pStyle w:val="Heading1"/>') + f"<w:tbl><w:tr><w:tc>{p('y')}</w:tc></w:tr></w:tbl>", comments="<c/>"),
            excel({"S": rows}, "<si><t>a</t></si>", '<cellXfs><xf numFmtId="14"/></cellXfs>'),
            slides(a("one"), notes=a("n")),
        ]  # fmt: skip
        odd = office_text._child(
            excel({"S": "<row><c><v><c>1</c></v></c></row>"}), 1, 900
        )
        self.assertIn("text", odd)
        words = [b"<", b">", b"/", b"w:tc", b"</w:tr>", b"\0", b"-1", b"9" * 20, b"&#0;", b"r1", b""]  # fmt: skip
        answers = 0
        for _ in range(1500):
            archive = zipfile.ZipFile(io.BytesIO(pick.choice(good)))
            parts = {name: bytearray(archive.read(name)) for name in archive.namelist()}
            for part in pick.choices(list(parts.values()), k=2):
                at = pick.randrange(len(part) + 1)
                part[at : at + pick.randrange(4)] = pick.choice(words)
            out = io.BytesIO()
            with zipfile.ZipFile(out, "w") as made:
                for name, text in parts.items():
                    if pick.random() > 0.02:
                        made.writestr(name, bytes(text))
            data = bytearray(out.getvalue())
            if pick.random() < 0.3:
                data[pick.randrange(len(data))] = pick.randrange(256)
            found = office_text._child(bytes(data), pick.choice((1, 1, 2)), 300)
            self.assertTrue(office_text._is_answer(found) or isinstance(found.get("error"), str))  # fmt: skip
            self.assertNotRegex(str(found.get("error")), r"could not be read \((Type|Attribute|Index|Key|Name)Error")  # fmt: skip
            answers += "text" in found
        self.assertGreater(answers, 40)

    def test_the_parser_runs_on_its_own(self) -> None:
        self.assertIn("larger than", self._limited(MAX_BYTES=50))
        stalled = subprocess.TimeoutExpired("python", 20)
        with mock.patch.object(pdf_text.subprocess, "run", side_effect=stalled):
            self.assertIn("Word file took longer than 20", self.read("a.docx", word("")))  # fmt: skip
        for printed in (b"", b"{}", b'{"text": 5, "about": "", "more": false}', b'{"text": "", "about": ""}'):  # fmt: skip
            done = SimpleNamespace(stdout=printed, returncode=-11)
            with mock.patch.object(pdf_text.subprocess, "run", return_value=done) as run:  # fmt: skip
                self.assertIn("damaged", self.read("a.docx", word("")))
        self.assertEqual(run.call_args.args[0][1], "-I")
        self.assertEqual(run.call_args.kwargs["timeout"], pdf_text.TIMEOUT_S)

    def _limited(self, **limits: int) -> str:
        with mock.patch.multiple(pdf_text, **limits):
            return self.read("a.docx", word(p("x")))


class KindTests(_Folder):
    def file(self, name: str, data: bytes) -> Path:
        (self.root / name).write_bytes(data)
        return self.root / name

    def test_files_that_are_not_text_say_what_they_are(self) -> None:
        for data, what in (
            (b"\x89PNG\r\n\x1a\n\0", "an image"),
            (b"RIFF\0\0\0\0WEBPVP8 ", "an image"),
            (b"ID3\x04\0", "an audio file"),
            (b"GIF89a\x01\0", "an image"),
            (b"\xff\xd8\xff\xe0", "an image"),
            (b"\x1f\x8b\x08", "a packed file"),
            ("a,b".encode("utf-16"), "in UTF-16 and not in UTF-8"),
            (b"PK\x03\x04\0", "a ZIP archive"),
            (b"\x7fELF\0", "a binary file"),
        ):
            path = self.file("a.bin", data)
            self.assertEqual(not_text(path), what)
            self.assertIn(
                f"is {what}, so it cannot be read as text", self.read("a.bin", data)
            )
            said = execute_editor_tool(self.state, "editor_propose_edit", {"path": "a.bin", "content": "x"})  # fmt: skip
            self.assertIn("cannot be edited as text", said)
            self.assertEqual(path.read_bytes(), data)
            self.assertIn("path only", build_message_with_attachments("x", [self.file("a.txt", data)]))  # fmt: skip
        for data in (
            b"",
            b"text",
            b"ID3,ID4",
            b"GIF89a is a format",
            "Grüße".encode("latin-1"),
            "é".encode(),
        ):
            self.assertIsNone(not_text(self.file("a.txt", data)))
        self.assertIsNone(not_text(self.root))
        self.assertIsNone(not_text(self.root / "missing"))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs named pipes")
    def test_a_named_pipe_is_not_waited_for(self) -> None:
        os.mkfifo(self.root / "pipe.docx")
        self.assertIsNone(document_kind(self.root / "pipe.docx"))
        self.assertIsNone(not_text(self.root / "pipe.docx"))

    def test_the_kind_needs_the_name_and_the_start(self) -> None:
        for name, data, kind in (
            ("a.DOCX", b"PK\x03\x04", "Word"),
            ("a.xlsm", b"PK\x03\x04", "Excel"),
            ("a.pptx", b"\xd0\xcf\x11\xe0", "PowerPoint"),
            ("a.docx", b"only text", None),
            ("a.zip", b"PK\x03\x04", None),
            ("a.bin", b"%PDF-1.4", "PDF"),
        ):
            self.assertEqual(document_kind(self.file(name, data)), kind, name)

    def test_an_office_file_is_not_edited_as_text(self) -> None:
        path = self.file("a.docx", word(p("x")))
        before = path.read_bytes()
        said = execute_editor_tool(self.state, "editor_propose_edit", {"path": "a.docx", "content": "x"})  # fmt: skip
        self.assertIn("a Word file. It can be read, but not edited", said)
        self.assertEqual(path.read_bytes(), before)

    def test_the_other_ways_to_a_file_name_the_tool_that_reads_it(self) -> None:
        self.assertIn(".xlsx", EDITOR_READ_TOOL["function"]["description"])
        session = ensure_shell_session(self.root)
        for name, data, words in (
            ("a.docx", word(p("x")), "editor_read"),
            ("a.zip", b"PK\x03\x04", "a ZIP archive"),
            ("a.pdf", b"%PDF-1.4\n(plain)", "editor_read"),
            ("a.bin", b"a\0b", "binary, not text"),
        ):
            path = self.file(name, data)
            said = execute_shell_tool(session, "shell_read", {"path": str(path)})
            self.assertTrue(said.startswith("error: ") and words in said, said)
        for name, kind in (("a.docx", "Word"), ("a.pdf", "PDF")):
            said = build_message_with_attachments("q", [self.root / name])
            self.assertIn(f"({kind}, path only; editor_read reads its text)", said)


if __name__ == "__main__":
    unittest.main()
