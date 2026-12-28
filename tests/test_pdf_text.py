from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli import pdf_text
from cli.assist_tools import EDITOR_READ_TOOL, execute_editor_tool
from cli.pdf_text import PdfError, is_pdf, page_number, read_pdf
from integrations.shell.tools import ensure_shell_session, execute_shell_tool

try:
    import pymupdf
except ImportError:
    pymupdf = None


class _Folder(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.state = SimpleNamespace(project_root=self.root, editor_workspace=None)

    def file(self, name: str, data: bytes) -> Path:
        path = self.root / name
        path.write_bytes(data)
        return path

    def read(self, **arguments: object) -> str:
        return execute_editor_tool(self.state, "editor_read", arguments)


class WithoutTheLibraryTests(_Folder):
    def test_a_pdf_is_known_by_its_start(self) -> None:
        self.assertTrue(is_pdf(self.file("a.bin", b"%PDF-1.4\n")))
        self.assertTrue(is_pdf(self.file("b.bin", b"\n  %PDF-1.4\n")))
        self.assertTrue(is_pdf(self.file("c.PDF", b"junk before\n%PDF-1.4\n")))
        self.assertFalse(is_pdf(self.file("notes.md", b"A PDF starts with %PDF-1.4\n")))
        self.assertFalse(is_pdf(self.file("empty.pdf", b"")))
        self.assertFalse(is_pdf(self.root))
        self.assertFalse(is_pdf(self.root / "missing.pdf"))

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs named pipes")
    def test_a_named_pipe_is_not_waited_for(self) -> None:
        os.mkfifo(self.root / "pipe.pdf")
        self.assertFalse(is_pdf(self.root / "pipe.pdf"))

    def test_the_page_asked_for(self) -> None:
        self.assertEqual(
            [page_number(v) for v in (None, "", 3, "3", " 3 ")], [1, 1, 3, 3, 3]
        )
        for wrong in (0, -1, "two", True, 1.5, [1], {}):
            with self.assertRaises(PdfError, msg=repr(wrong)):
                page_number(wrong)

    def test_the_model_is_told_that_pdfs_can_be_read(self) -> None:
        function = EDITOR_READ_TOOL["function"]
        self.assertIn("PDF", function["description"])
        self.assertIn("page", function["parameters"]["properties"])

    def test_a_pdf_is_not_edited_as_text(self) -> None:
        path = self.file("a.pdf", b"%PDF-1.4\n")
        said = execute_editor_tool(
            self.state, "editor_propose_edit", {"path": "a.pdf", "content": "x"}
        )
        self.assertIn("not edited as text", said)
        self.assertEqual(path.read_bytes(), b"%PDF-1.4\n")

    def test_shell_read_names_the_tool_that_can(self) -> None:
        path = self.file("a.pdf", b"%PDF-1.4\nbinary")
        said = execute_shell_tool(
            ensure_shell_session(self.root), "shell_read", {"path": str(path)}
        )
        self.assertTrue(said.startswith("error: "))
        self.assertIn("editor_read", said)

    def test_a_file_over_the_limit_is_refused_unparsed(self) -> None:
        path = self.file("big.pdf", b"%PDF-1.4\n" + b"x" * 100)
        with (
            mock.patch.object(pdf_text, "MAX_BYTES", 50),
            mock.patch.object(pdf_text, "_extract") as parsed,
            self.assertRaisesRegex(PdfError, "larger than"),
        ):
            read_pdf(path)
        parsed.assert_not_called()

    def test_a_stalled_or_crashed_parser_is_an_error_not_a_crash(self) -> None:
        self.file("a.pdf", b"%PDF-1.4\n")
        stalled = subprocess.TimeoutExpired("python", 20)
        with mock.patch.object(pdf_text.subprocess, "run", side_effect=stalled):
            self.assertIn("longer than 20 seconds", self.read(path="a.pdf"))
        for printed in (
            *(
                b"",
                b"{",
                b"\xff",
                b"5",
                b"[]",
                b"null",
                b"{}",
                b'"error"',
                b"[" * 100_000,
            ),
            *(b'{"pages": 1, "text": 5, "cut": false}', b'{"error": 5}'),
            *(b'{"pages": "1", "text": ["x"], "cut": false}',),
            *(b'{"pages": 1, "text": [], "cut": false}',),
            *(b'{"pages": 1, "text": [5], "cut": false}',),
            *(b'{"pages": 1, "text": ["x"]}',),
        ):
            done = SimpleNamespace(stdout=printed, returncode=-11)
            with mock.patch.object(pdf_text.subprocess, "run", return_value=done):
                self.assertIn("damaged", self.read(path="a.pdf"))

    def test_the_parser_gets_a_time_limit_and_none_of_the_keys(self) -> None:
        done = SimpleNamespace(stdout=b'{"pages": 1, "text": ["x"], "cut": false}')
        self.file("a.pdf", b"%PDF-1.4\n")
        with (
            mock.patch.dict(os.environ, {"SOME_API_KEY": "k"}),
            mock.patch.object(pdf_text.subprocess, "run", return_value=done) as run,
        ):
            self.read(path="a.pdf")
        self.assertEqual(run.call_args.kwargs["timeout"], pdf_text.TIMEOUT_S)
        self.assertNotIn("SOME_API_KEY", run.call_args.kwargs["env"])
        self.assertEqual(run.call_args.args[0][1], "-I")


@unittest.skipIf(pymupdf is None, "needs pymupdf")
class ReadingTests(_Folder):
    def pdf(self, name: str, *pages: str, **saving: object) -> Path:
        doc = pymupdf.open()
        for text in pages:
            page = doc.new_page()
            if text:
                page.insert_textbox(page.rect, text, fontsize=4)
        doc.save(self.root / name, **saving)
        doc.close()
        return self.root / name

    def test_every_page_with_its_number(self) -> None:
        self.pdf("a.pdf", "hello", "", "world")
        said = self.read(path="a.pdf")
        self.assertIn("(PDF, 3 pages, text only)", said)
        self.assertIn("--- page 1 ---\nhello", said)
        self.assertIn("--- page 2 ---\n(no text on this page; it may be a scan)", said)
        self.assertTrue(said.endswith("--- page 3 ---\nworld"))

    def test_a_pdf_outside_the_project_folder(self) -> None:
        path = self.pdf("a.pdf", "hello")
        self.state.project_root = self.root / "project"
        self.assertIn("hello", self.read(path=str(path)))

    def test_the_open_preview_does_not_stand_in_for_the_file(self) -> None:
        path = self.pdf("a.pdf", "hello")
        self.state.editor_open_path = str(path)
        self.state.editor_open_text = "Preview-only."
        self.assertIn("hello", self.read(path=""))

    def test_a_long_pdf_is_read_in_parts_and_nothing_is_lost(self) -> None:
        words = [" ".join(f"w{page}x{n}" for n in range(700)) for page in range(6)]
        self.pdf("long.pdf", *words)
        seen, page, calls = "", 1, 0
        while page:
            said = self.read(path="long.pdf", page=page)
            self.assertLessEqual(len(said), 12_000)
            self.assertNotIn("…", said)
            seen += said
            calls += 1
            after = said.rpartition("editor_read again with page=")[2]
            page = int(after.rstrip(")")) if "more pages follow" in said else 0
        self.assertGreater(calls, 1)
        for text in words:
            self.assertEqual([w for w in text.split() if w not in seen.split()], [])

    def test_many_pages_without_text_still_name_the_next_one(self) -> None:
        self.pdf("scan.pdf", *[""] * 600)
        page, seen = 1, 0
        while page:
            said = self.read(path="scan.pdf", page=page)
            self.assertLessEqual(len(said), 12_000)
            seen += said.count("--- page ")
            after = said.rpartition("editor_read again with page=")
            page = int(after[2].rstrip(")")) if after[1] else 0
        self.assertEqual(seen, 600)

    def test_a_page_that_is_too_long_says_so(self) -> None:
        self.pdf("a.pdf", "hello world", "next")
        with mock.patch.object(pdf_text, "MAX_CHARS", 5):
            said = self.read(path="a.pdf")
        self.assertIn("--- page 1 ---\nhello\n(page 1 is longer than this", said)
        self.assertIn("page=2", said)

    def test_what_cannot_be_read_says_why(self) -> None:
        self.pdf("a.pdf", "hello")
        self.assertIn("only 1 page", self.read(path="a.pdf", page=2))
        self.pdf(
            "locked.pdf",
            "secret",
            encryption=pymupdf.PDF_ENCRYPT_AES_256,
            user_pw="u",
            owner_pw="o",
        )
        self.assertIn("password", self.read(path="locked.pdf"))
        self.file("broken.pdf", b"%PDF-1.4\nnothing else")
        self.assertTrue(self.read(path="broken.pdf").startswith("error: the PDF "))

    def test_padding_is_dropped_and_the_text_can_be_written(self) -> None:
        self.assertEqual(
            pdf_text._tidy(" a        b\n \n\n  \nc\0 \ud800\n"), "a   b\n\nc ?"
        )


if __name__ == "__main__":
    unittest.main()
