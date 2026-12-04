from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from processing.vision import images


class ImageMessageTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.shots = []
        for index in range(4):
            path = self.folder / f"shot{index}.png"
            path.write_bytes(b"\x89PNG" + bytes([index]))
            self.shots.append(str(path))

    def test_what_can_be_attached(self) -> None:
        self.assertEqual(images.image_error(self.shots[0]), "")
        self.assertIn("no such file", images.image_error(self.folder / "absent.png"))
        self.assertIn(
            "not an image type", images.image_error(self.folder / "notes.txt")
        )
        big = self.folder / "big.png"
        big.write_bytes(b"x")
        with mock.patch.object(images, "MAX_IMAGE_BYTES", 0):
            self.assertIn("larger than", images.image_error(big))

    def test_who_takes_images(self) -> None:
        self.assertTrue(images.vision_enabled("hf", hf_takes_images=True))
        self.assertFalse(
            images.vision_enabled("hf", hf_takes_images=True, override="off")
        )
        self.assertFalse(
            images.vision_enabled("hf", hf_takes_images=False, override="on")
        )
        self.assertTrue(images.vision_enabled("anthropic"))
        self.assertFalse(images.vision_enabled("anthropic", override="off"))
        self.assertFalse(images.vision_enabled("lmstudio"))
        self.assertTrue(images.vision_enabled("ollama", override="on"))

    def test_keep_comes_from_the_environment(self) -> None:
        with mock.patch.dict(os.environ, {"SOPHON_IMAGE_KEEP": "5"}):
            self.assertEqual(images.image_keep(), 5)
        with mock.patch.dict(os.environ, {"SOPHON_IMAGE_KEEP": "many"}):
            self.assertEqual(images.image_keep(), 3)


if __name__ == "__main__":
    unittest.main()
