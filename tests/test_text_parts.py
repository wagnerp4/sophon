"""Long text files are read in parts, and nothing between the parts is lost."""

from __future__ import annotations

import random
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.assist_tools import execute_editor_tool
from cli.text_parts import text_part
from cli.tui.paste_drop import build_message_with_attachments


class TextPartsTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.state = SimpleNamespace(project_root=self.root, editor_workspace=None)

    def read(self, **more: object) -> str:
        return execute_editor_tool(self.state, "editor_read", {"path": "a.py", **more})

    def test_the_parts_are_the_text(self) -> None:
        rng = random.Random(1)
        for _ in range(500):
            text = "".join(
                rng.choice("ab\n\r\u2028é") for _ in range(rng.randrange(80))
            )
            limit, number, found, next_line = rng.randrange(1, 12), 1, "", 1
            while True:
                part = text_part(text, number, limit)
                self.assertLessEqual(len(part.text), limit)
                self.assertEqual(part.first_line, next_line)
                self.assertEqual(part.first_line, found.count("\n") + 1)
                found += part.text
                next_line = found.count("\n") + 1
                if not part.more:
                    break
                self.assertTrue(part.text)
                number += 1
            self.assertEqual(found, text)
            self.assertEqual(part.last_line, part.lines if text else 1)
            with self.assertRaisesRegex(ValueError, f"only {number} part"):
                text_part(text, number + 1, limit)

    def test_a_long_file_is_read_to_its_end(self) -> None:
        text = "".join(f"line {at} of the file\n" for at in range(1, 2001))
        (self.root / "a.py").write_text(text, encoding="utf-8")
        found, page = "", 1
        while True:
            said = self.read(page=page)
            self.assertLess(len(said), 12_000)
            head, _, body = said.partition("\n")
            self.assertRegex(head, rf"part {page}, lines \d+ to \d+ of 2000\)$")
            first = int(re.search(r"lines (\d+)", head)[1])
            self.assertTrue(body.startswith(f"line {first} of"))
            body, more, _ = body.partition("(more follows")
            found += body
            if not more:
                break
            self.assertIn(f"page={page + 1})", said)
            page += 1
        self.assertEqual(found, text)
        self.assertIn(f"only {page} parts", self.read(page=page + 1))

    def test_a_short_file_comes_as_before(self) -> None:
        (self.root / "a.py").write_text("one\ntwo", encoding="utf-8")
        said = f"{self.root / 'a.py'} (editor/disk, 7 chars)\none\ntwo"
        self.assertEqual(self.read(), said)
        self.assertEqual(self.read(page=1), said)
        self.assertEqual(self.read(page=2), "error: the file has only 1 part")
        self.assertIn("whole number from 1", self.read(page="x"))

    def test_a_line_that_is_cut_says_so(self) -> None:
        (self.root / "a.py").write_text("one\n" + "x" * 30_000, encoding="utf-8")
        self.assertIn("\n(more follows", self.read())
        self.assertIn("x\n(the rest of line 2 follows: call editor_read again with page=3)", self.read(page=2))  # fmt: skip
        said = self.read(page=4)
        self.assertIn("lines 2 to 2 of 2)", said)
        self.assertTrue(said.endswith("x"))

    def test_the_open_buffer_and_a_proposal_come_in_parts_too(self) -> None:
        path = self.root / "a.py"
        path.write_text("disk", encoding="utf-8")
        self.state.editor_open_path = str(path)
        self.state.editor_open_text = "buffer\n" * 3000
        self.assertIn("buffer\n(more follows", self.read())
        said = execute_editor_tool(self.state, "editor_propose_edit", {"path": "a.py", "content": "new\n" * 6000})  # fmt: skip
        self.assertTrue(said.startswith("pending"), said)
        self.assertIn("(pending proposal, 24000 chars, part 2, lines 2751 to", self.read(page=2))  # fmt: skip

    @unittest.skipIf(sys.platform == "win32", "Windows has no such long paths")
    def test_a_long_path_does_not_cut_the_part(self) -> None:
        folder = self.root.joinpath(*["d" * 200] * 4, "d" * 100)
        folder.mkdir(parents=True)
        (folder / "a.py").write_text("line\n" * 6000, encoding="utf-8")
        said = execute_editor_tool(self.state, "editor_read", {"path": str(folder / "a.py")})  # fmt: skip
        self.assertTrue(said.endswith("page=2)"), said[-80:])

    def test_a_long_attachment_says_what_reads_the_rest(self) -> None:
        (self.root / "a.py").write_text("x\n" * 20_000, encoding="utf-8")
        said = build_message_with_attachments("q", [self.root / "a.py"])
        self.assertIn("(truncated; editor_read reads the rest)", said)


if __name__ == "__main__":
    unittest.main()
