"""Image files and scanned PDF pages, shown to a model that can see."""

from __future__ import annotations

import base64
import io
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

from PIL import Image

from cli import pdf_text, pictures
from cli.assist_tools import execute_editor_tool
from cli.tui.paste_drop import build_message_with_attachments
from processing.vision.images import attach

try:
    import pymupdf
except ImportError:
    pymupdf = None

PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNk+M9QDwADhgGAWjR9awAAAABJRU5ErkJggg==")  # fmt: skip


class _Folder(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.state = SimpleNamespace(
            project_root=self.root,
            editor_workspace=None,
            backend_id="ollama",
            vision="on",
            tool_images=[],
        )
        self.enterContext(mock.patch.dict(os.environ, {"SOPHON_IMAGE_KEEP": "3"}))

    def read(self, name: str, **more: object) -> str:
        self.state.tool_images = []
        return execute_editor_tool(self.state, "editor_read", {"path": name, **more})


class ImageFileTests(_Folder):
    def test_an_image_is_shown_as_a_copy(self) -> None:
        (self.root / "a.png").write_bytes(PNG)
        self.assertEqual(self.read("a.png"), "a.png (image, shown with this result)")
        (copy,) = self.state.tool_images
        self.assertEqual(attach(copy), "")
        with Image.open(copy) as image:
            self.assertEqual((image.format, image.size), ("JPEG", (1, 1)))

    def test_a_model_that_cannot_see_is_told_so(self) -> None:
        (self.root / "a.png").write_bytes(PNG)
        self.state.vision = "off"
        self.assertRegex(self.read("a.png"), "^error: .*is not sent images")
        self.assertEqual(self.state.tool_images, [])
        self.state.vision = "on"
        with mock.patch.dict(os.environ, {"SOPHON_IMAGE_KEEP": "0"}):
            self.assertRegex(self.read("a.png"), "^error: .*is not sent images")
        del self.state.tool_images
        said = execute_editor_tool(self.state, "editor_read", {"path": "a.png"})
        self.assertRegex(said, "^error: .*is not sent images")

    def test_a_message_names_the_tool_that_shows_it(self) -> None:
        (self.root / "a.png").write_bytes(PNG)
        said = build_message_with_attachments("q", [self.root / "a.png"])
        self.assertIn("(an image, path only; editor_read shows it if you can see", said)

    def test_a_damaged_image_is_not_sent(self) -> None:
        # A backend refuses the whole request for one of these, and the turn is lost.
        whole = io.BytesIO()
        Image.effect_noise((200, 200), 90).save(whole, "PNG")
        for name, data in {
            "cut.png": whole.getvalue()[:300],
            "mark.png": b"\x89PNG\r\n\x1a\n",
            "bad.tif": b"II*\0 no more",
        }.items():
            (self.root / name).write_bytes(data)
            self.assertRegex(
                self.read(name), "^error: the image could not be read", name
            )
            self.assertEqual(self.state.tool_images, [])

    def test_a_file_that_some_backend_cannot_decode_becomes_one_that_all_can(
        self,
    ) -> None:
        frames = [Image.new("RGB", (30, 20), color) for color in ("red", "blue")]
        frames[0].save(self.root / "a.webp", save_all=True, append_images=frames[1:])
        whole = io.BytesIO()
        frames[0].save(whole, "PNG")
        (self.root / "no-end.png").write_bytes(whole.getvalue()[:-12])
        for name in ("a.webp", "no-end.png"):
            self.assertIn("shown with this result", self.read(name))
            with Image.open(self.state.tool_images[0]) as copy:
                self.assertEqual(copy.format, "JPEG")
                copy.load()

    def test_a_copy_does_not_say_where_a_photo_was_taken(self) -> None:
        data = Image.Exif()
        data[0x010E] = "a secret place"
        Image.new("RGB", (30, 20)).save(
            self.root / "a.jpg", exif=data, comment=b"a secret place"
        )
        self.read("a.jpg")
        self.assertNotIn(b"secret", Path(self.state.tool_images[0]).read_bytes())

    def test_a_scan_in_black_and_white_is_made_smaller_smoothly(self) -> None:
        dots = Image.new("1", (3200, 3200), 1)
        dots.paste(0, (0, 0, 3200, 1))
        dots.save(self.root / "a.tif")
        self.read("a.tif")
        with Image.open(self.state.tool_images[0]) as copy:
            self.assertTrue(30 < copy.convert("L").getpixel((800, 0)) < 225)

    def test_an_image_with_too_many_dots_is_shown_smaller(self) -> None:
        Image.new("L", (100, 8001)).save(self.root / "long.png")
        self.assertIn("shown with this result", self.read("long.png"))
        with Image.open(self.state.tool_images[0]) as copy:
            self.assertEqual(copy.size, (20, 1600))
        Image.new("1", (15_000, 15_000)).save(self.root / "huge.png")
        self.assertIn("too large (15000 x 15000 dots)", self.read("huge.png"))

    def test_every_kind_of_dot_becomes_a_copy(self) -> None:
        for mode in ("1", "L", "LA", "P", "RGB", "RGBA", "CMYK", "I;16", "I", "F"):
            Image.new(mode, (30, 20)).save(self.root / "a.tif")
            self.assertIn("shown with this result", self.read("a.tif"), mode)
            self.assertEqual(attach(self.state.tool_images[0]), "")
        Image.new("RGB", (30, 20)).save(self.root / "a.webp")
        (self.root / "b.png").write_bytes((self.root / "a.webp").read_bytes())
        self.assertIn("shown with this result", self.read("a.webp"))
        self.assertIn("shown with this result", self.read("b.png"))

    def test_a_tiff_is_shown_page_by_page(self) -> None:
        pages = [Image.new("L", (30 + i, 20), 80 * i) for i in range(3)]
        pages[0].save(self.root / "a.tif", save_all=True, append_images=pages[1:])
        self.assertIn("(page 1 of 3; call editor_read", self.read("a.tif"))
        self.assertIn("(page 3 of 3;", self.read("a.tif", page=3))
        with Image.open(self.state.tool_images[0]) as copy:
            self.assertEqual(copy.size, (32, 20))
        self.assertIn("error: the image has only 3 pages", self.read("a.tif", page=4))

    def test_what_the_parser_prints_is_checked(self) -> None:
        (self.root / "a.tif").write_bytes(b"II*\0" + b"x" * 50)
        for printed in (b"", b"{}", b'{"pages": 1, "picture": ""}', b'{"pages": 1, "picture": "%%"}', b'{"pages": 1, "picture": 5}'):  # fmt: skip
            done = SimpleNamespace(stdout=printed, returncode=0)
            with mock.patch.object(pdf_text.subprocess, "run", return_value=done):
                self.assertIn("the image is damaged", self.read("a.tif"))
        stalled = subprocess.TimeoutExpired("python", 20)
        with mock.patch.object(pdf_text.subprocess, "run", side_effect=stalled):
            self.assertIn("reading the image took longer", self.read("a.tif"))
        self.assertEqual(self.state.tool_images, [])


@unittest.skipIf(pymupdf is None, "needs pymupdf")
class RenderedTests(_Folder):
    def dots(self, width: int, height: int) -> pymupdf.Pixmap:
        dots = pymupdf.Pixmap(pymupdf.csRGB, pymupdf.IRect(0, 0, width, height))
        dots.clear_with(200)
        return dots

    def pdf(self, *pages: str) -> None:
        """Pages by what is on them: "scan", "stamped" (a scan with a little text), or a text."""
        doc = pymupdf.open()
        for what in pages:
            page = doc.new_page()
            if what in ("scan", "stamped"):
                page.insert_image(page.rect, pixmap=self.dots(60, 80))
            if what != "scan":
                page.insert_text((72, 72), "page 7" if what == "stamped" else what)
        doc.save(self.root / "a.pdf")

    def shown(self) -> list[tuple[int, int]]:
        sizes = []
        for path in self.state.tool_images:
            self.assertEqual(attach(path), "")
            image = pymupdf.Pixmap(path)
            sizes.append((image.width, image.height))
        return sizes

    def test_scanned_pages_are_shown_and_the_others_read(self) -> None:
        self.pdf("words", "scan", "stamped")
        said = self.read("a.pdf")
        self.assertIn("--- page 1 ---\nwords\n--- page 2 ---\n(this page is shown as a picture with this result)", said)  # fmt: skip
        self.assertTrue(said.startswith("a.pdf (PDF, 3 pages)\n"), said)
        self.assertIn("--- page 3 ---\npage 7\n(this page is shown", said)
        names = [Path(path).name for path in self.state.tool_images]
        self.assertEqual(names, ["a.pdf-page-2.jpg", "a.pdf-page-3.jpg"])
        for width, height in self.shown():
            self.assertEqual(height, 1600)
            self.assertLess(width, 1300)

    def test_no_more_pictures_than_a_model_keeps(self) -> None:
        self.pdf(*["scan"] * 5)
        self.assertIn("call editor_read again with page=4)", self.read("a.pdf"))
        self.assertEqual(len(self.shown()), 3)
        self.assertNotIn("follow", self.read("a.pdf", page=4).partition("\n")[2][-60:])
        self.assertEqual(len(self.shown()), 2)
        with mock.patch.dict(os.environ, {"SOPHON_IMAGE_KEEP": "1"}):
            self.assertIn("page=2)", self.read("a.pdf"))
        self.assertEqual(len(self.shown()), 1)

    def test_a_page_that_does_not_fit_sends_no_picture(self) -> None:
        self.pdf("words", "scan")
        with mock.patch.object(pdf_text, "MAX_CHARS", 40):
            self.assertIn("page=2)", self.read("a.pdf"))
        self.assertEqual(self.state.tool_images, [])

    def test_without_sight_a_scan_is_only_named(self) -> None:
        self.pdf("scan")
        self.state.vision = "off"
        self.assertIn("(no text on this page; it may be a scan)", self.read("a.pdf"))
        self.assertEqual(self.state.tool_images, [])
        self.assertIn("error: this model is not sent", self.read("a.pdf", picture=True))

    def test_a_page_with_text_is_shown_when_asked_for(self) -> None:
        self.pdf("one", "two")
        said = self.read("a.pdf", page=2, picture=True)
        self.assertIn("(PDF, page 2 of 2 is shown as a picture", said)
        self.assertEqual(len(self.shown()), 1)
        self.assertIn("only 2 pages", self.read("a.pdf", page=3, picture=True))

    def test_images_that_no_model_takes_become_ones_that_do(self) -> None:
        dots = self.dots(3000, 1500)
        dots.save(self.root / "a.png")
        (self.root / "wrong.jpg").write_bytes((self.root / "a.png").read_bytes())
        dots.pil_image().save(self.root / "a.tif")
        dots.pil_image().save(self.root / "a.bmp")
        for name in ("wrong.jpg", "a.tif", "a.bmp"):
            self.assertIn("shown with this result", self.read(name), name)
            self.assertEqual(self.shown(), [(1600, 800)])

    def test_a_slow_drawing_does_not_cost_the_text(self) -> None:
        self.pdf("words", "scan")
        run = pdf_text.subprocess.run

        def slow(argv: list[str], **more: object) -> object:
            if "text" in argv:
                raise subprocess.TimeoutExpired("python", 20)
            return run(argv, **more)

        with mock.patch.object(pdf_text.subprocess, "run", side_effect=slow):
            said = self.read("a.pdf")
        self.assertIn("words\n--- page 2 ---\n(no text on this page", said)
        self.assertIn(", text only)", said)
        self.assertEqual(self.state.tool_images, [])

    def test_the_copies_are_for_the_user_only(self) -> None:
        self.pdf("scan")
        self.read("a.pdf")
        path = Path(self.state.tool_images[0])
        self.assertEqual(path.parent.parent, pictures._folder)
        if os.name == "posix":
            self.assertEqual(path.parent.stat().st_mode & 0o077, 0)


if __name__ == "__main__":
    unittest.main()
