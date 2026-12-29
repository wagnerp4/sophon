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
            path.write_bytes(b"\x89PNG\r\n\x1a\n" + bytes([index]))
            self.assertEqual(images.attach(path), "")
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

    def test_paths_after_the_image_command(self) -> None:
        spaced = self.folder / "my shots" / "a b.png"
        spaced.parent.mkdir()
        spaced.write_bytes(b"\x89PNG\r\n\x1a\n")
        self.assertEqual(
            images.attachments("my shots/a b.png", self.folder),
            ([str(spaced.resolve())], []),
        )
        paths, errors = images.attachments(
            f"shot0.png {self.shots[1]} absent.png notes.txt", self.folder
        )
        self.assertEqual(
            paths,
            [str(Path(self.shots[0]).resolve()), str(Path(self.shots[1]).resolve())],
        )
        self.assertEqual(len(errors), 2)
        self.assertIn("no such file", errors[0])

    def test_names_the_system_cannot_look_at_are_refused_not_raised(self) -> None:
        quote = self.folder / "what's up.png"
        quote.write_bytes(b"\x89PNG\r\n\x1a\n")
        self.assertEqual(
            images.attachments("what's up.png", self.folder),
            ([str(quote.resolve())], []),
        )
        for text in ("it's gone.png", "~nosuchuser_x/a.png", "x" * 5000 + ".png"):
            paths, errors = images.attachments(text, self.folder)
            self.assertEqual((paths, len(errors)), ([], 1), text)
        locked = self.folder / "locked"
        locked.mkdir()
        locked.chmod(0)
        try:
            paths, errors = images.attachments("locked/a.png", self.folder)
        finally:
            locked.chmod(0o755)
        self.assertEqual((paths, len(errors)), ([], 1))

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
        for spelling in ("false", "0", "no", "disabled", "nope"):
            self.assertFalse(images.vision_enabled("anthropic", override=spelling))
            self.assertFalse(
                images.vision_enabled("hf", hf_takes_images=True, override=spelling)
            )
        self.assertTrue(images.vision_enabled("ollama", override=" TRUE "))

    def test_a_model_without_vision_gets_a_note_instead(self) -> None:
        history = [
            {"role": "user", "content": "look", "images": self.shots[:1]},
            {"role": "assistant", "content": "ok"},
        ]
        out = images.prepare(history, vision=False)
        self.assertEqual(
            out[0],
            {
                "role": "user",
                "content": "look\n[image not shown: shot0.png (this model does not take images)]",
            },
        )
        self.assertIs(out[1], history[1])
        self.assertEqual(
            history[0]["images"], self.shots[:1]
        )  # the history itself is untouched

    def test_only_the_latest_images_stay_attached(self) -> None:
        history = [
            {"role": "user", "content": "first", "images": self.shots[:2]},
            {"role": "tool", "content": "screenshot", "images": [self.shots[2]]},
            {
                "role": "tool",
                "content": "gone",
                "images": [str(self.folder / "absent.png")],
            },
            {"role": "tool", "content": "latest", "images": [self.shots[3]]},
        ]
        out = images.prepare(history, vision=True, keep=3)
        self.assertEqual(
            [images.message_images(m) for m in out],
            [self.shots[:2], [self.shots[2]], [], [self.shots[3]]],
        )
        later = [*history, {"role": "user", "content": "x", "images": self.shots[3:]}]
        out = images.prepare(later, vision=True, keep=3)
        self.assertEqual(
            [images.message_images(m) for m in out],
            [[self.shots[1]], [self.shots[2]], [], [self.shots[3]], self.shots[3:]],
        )
        self.assertIn(
            "[image not shown: shot0.png (older or missing", out[0]["content"]
        )
        self.assertIn("absent.png", out[2]["content"])
        self.assertEqual(out[3]["content"], "latest")
        none = images.prepare(history, vision=True, keep=0)
        self.assertEqual([images.message_images(m) for m in none], [[], [], [], []])

    def test_all_images_of_the_latest_message_go_out(self) -> None:
        asked = {"role": "user", "content": "which?", "images": self.shots}
        tool = {"role": "tool", "content": "x", "images": self.shots[:1]}
        out = images.prepare([tool, asked, tool, tool], vision=True, keep=1)
        self.assertEqual(
            [images.message_images(m) for m in out],
            [[], self.shots, [], self.shots[:1]],
        )
        nudge = {"role": "user", "content": "go on"}  # as the tool loop writes them
        out = images.prepare([asked, tool, nudge], vision=True, keep=1)
        self.assertEqual(images.message_images(out[0]), self.shots)
        out = images.prepare([tool, asked, tool], vision=True, keep=2)
        self.assertEqual(images.message_images(out[0]), self.shots[:1])

    def test_only_what_was_attached_is_sent(self) -> None:
        secret = self.folder / "secret.txt"
        secret.write_bytes(b"\x89PNG\r\n\x1a\nTOP-SECRET")
        swapped, edited = Path(self.shots[0]), Path(self.shots[1])
        swapped.unlink()
        swapped.symlink_to(secret)  # what a confined command can do to an attached file
        edited.write_bytes(b"\x89PNG\r\n\x1a\nother")
        never = self.folder / "never.png"
        never.write_bytes(b"\x89PNG\r\n\x1a\n")
        for path in (swapped, edited, never):
            self.assertIsNone(images.image_bytes(path), path)
            self.assertEqual(images.data_url(path), "")
        message = {"role": "user", "content": "x", "images": [str(swapped), str(never)]}
        self.assertEqual(
            images.openai_content("x", images.message_images(message)),
            [{"type": "text", "text": "x"}],
        )
        out = images.prepare([message], vision=True, keep=3)
        self.assertNotIn("images", out[0])
        self.assertIn("no longer attached", out[0]["content"])

    def test_attach_refuses_what_it_could_not_send(self) -> None:
        fake = self.folder / "fake.png"
        fake.write_text("not a picture")
        self.assertIn("not a .png image", images.attach(fake))
        locked = self.folder / "locked.png"
        locked.write_bytes(b"\x89PNG\r\n\x1a\n")
        locked.chmod(0)
        try:
            self.assertIn("cannot be read", images.attach(locked))
        finally:
            locked.chmod(0o644)
        webp = self.folder / "a.webp"
        webp.write_bytes(b"RIFF\0\0\0\0WEBPVP8 ")
        self.assertEqual(images.attach(webp), "")
        paths, _ = images.attachments(f"{self.shots[2]} {self.shots[2]}", self.folder)
        self.assertEqual(len(paths), 1)

    def test_images_are_read_in_binary_and_only_as_many_as_kept(self) -> None:
        flags: list[int] = []
        real_open = os.open
        binary = 1 << 30  # Windows has O_BINARY; a text-mode read cuts images at 0x1A

        def spy(path, mode, *rest):
            flags.append(mode)
            return real_open(path, mode & ~binary, *rest)

        with (
            mock.patch.object(images.os, "O_BINARY", binary, create=True),
            mock.patch.object(images.os, "open", spy),
        ):
            self.assertIsNotNone(images.image_bytes(self.shots[0]))
        self.assertTrue(flags and all(flag & binary for flag in flags))
        history = [{"role": "user", "content": "x", "images": self.shots}]
        history.append({"role": "tool", "content": "", "images": self.shots[:1]})
        history.append({"role": "user", "content": "", "images": self.shots[:1]})
        with mock.patch.object(images, "image_bytes", wraps=images.image_bytes) as read:
            out = images.prepare(history, vision=True, keep=1)
        self.assertEqual([len(images.message_images(m)) for m in out], [0, 1, 1])
        self.assertEqual(read.call_count, 2)  # older images are not read at all

    def test_fewer_images_than_keep_all_go_out(self) -> None:
        for keep in range(2, 6):
            out = images.prepare(
                [{"role": "user", "content": "x", "images": self.shots[:2]}],
                vision=True,
                keep=keep,
            )
            self.assertEqual(images.message_images(out[0]), self.shots[:2], keep)
        out = images.prepare(
            [
                {"role": "user", "content": "a", "images": self.shots[:1]},
                {"role": "user", "content": "b", "images": self.shots[1:3]},
            ],
            vision=True,
            keep=3,
        )
        self.assertEqual(
            [images.message_images(m) for m in out], [self.shots[:1], self.shots[1:3]]
        )

    def test_content_parts_per_backend(self) -> None:
        user = {"role": "user", "content": "what is this?", "images": self.shots[:1]}
        tool = {"role": "tool", "content": "screenshot 1x1", "images": self.shots[:1]}
        image = {"type": "image", "url": images.data_url(self.shots[0])}
        self.assertEqual(
            images.hf_content(user), [image, {"type": "text", "text": "what is this?"}]
        )
        self.assertEqual(
            images.hf_content(tool), [{"type": "text", "text": "screenshot 1x1"}, image]
        )
        self.assertEqual(
            images.hf_content({"role": "user", "content": "plain"}), "plain"
        )
        parts = images.openai_content("what is this?", self.shots[:1])
        self.assertEqual([part["type"] for part in parts], ["image_url", "text"])
        media, data = images.split_data_url(parts[0]["image_url"]["url"])
        self.assertEqual((media, data), ("image/png", "iVBORw0KGgoA"))
        self.assertEqual(images.split_data_url("https://example.org/a.png"), ("", ""))

    def test_keep_comes_from_the_environment(self) -> None:
        with mock.patch.dict(os.environ, {"SOPHON_IMAGE_KEEP": "5"}):
            self.assertEqual(images.image_keep(), 5)
        with mock.patch.dict(os.environ, {"SOPHON_IMAGE_KEEP": "many"}):
            self.assertEqual(images.image_keep(), 3)


if __name__ == "__main__":
    unittest.main()
