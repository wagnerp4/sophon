"""Dictation in the app: the model's download, what counts as sound, and the routes."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.serve import dictation
from cli.serve.dictation import Dictation
from cli.serve.security import RequestRefused
from processing.audio.speech.backends import whisper

PORT = 8123


class _Engine:
    def __init__(self, text: str = "hello") -> None:
        self.text = text
        self.heard: list[tuple[np.ndarray, int]] = []
        self.loads = self.unloads = 0

    def load(self) -> None:
        self.loads += 1

    def unload(self) -> None:
        self.unloads += 1

    def transcribe(self, audio, language):
        if isinstance(self.text, Exception):
            raise self.text
        self.heard.append(audio)
        return SimpleNamespace(text=self.text)


def _tone(seconds: float = 1.0, loud: float = 0.2) -> bytes:
    t = np.arange(int(16_000 * seconds)) / 16_000
    return (np.sin(t * 2764) * loud * 32767).astype("<i2").tobytes()


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        self.folder: Path | None = Path("/model")
        self.free = 10**12
        for name, value in (
            ("model_folder", lambda: self.folder),
            ("downloaded_bytes", lambda: 7),
            ("download_model", self.fetch),
            ("free_bytes", lambda: self.free),
        ):
            patch = mock.patch.object(whisper, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.go = threading.Event()
        self.failure: Exception | None = None
        self.fetches = 0
        self.engine = _Engine()
        self.dictation = Dictation(self.engine)
        self.addCleanup(
            lambda: self.dictation._timer and self.dictation._timer.cancel()
        )

    def fetch(self) -> None:
        self.fetches += 1
        self.go.wait(5)
        if self.failure:
            raise self.failure
        self.folder = Path("/model")

    def ask(
        self,
        method: str = "GET",
        *action: str,
        body: bytes = b"",
        kind: str = "application/json",
    ):
        headers = {
            "Origin": f"http://127.0.0.1:{PORT}",
            "Content-Type": kind,
            "Content-Length": str(len(body)),
        }
        return self.dictation.answer(
            method, list(action), headers, io.BytesIO(body), PORT
        )


class WritingTests(_Case):
    def test_the_words_of_a_recording(self) -> None:
        said = self.ask(
            "POST", "audio", body=_tone() + b"\1", kind="application/octet-stream"
        )
        self.assertEqual(said, {"text": "hello"})
        [(wave, rate)] = self.engine.heard
        self.assertEqual((len(wave), rate, wave.dtype), (16_000, 16_000, np.float32))
        self.assertAlmostEqual(float(wave.max()), 0.2, places=2)

    def test_silence_is_not_given_to_the_model(self) -> None:
        for pcm in (b"", b"\1", _tone(0.05), bytes(64_000), _tone(loud=0.005)):
            self.assertEqual(self.dictation.write_down(pcm), "")
        self.assertEqual(self.engine.heard, [])
        self.dictation.write_down(bytes(64_000) + _tone(0.2) + bytes(64_000))
        self.assertEqual(len(self.engine.heard), 1)

    def test_only_signs_are_nothing(self) -> None:
        for text, kept in ((" . ", ""), ("...", ""), ("Ja.", "Ja."), ("你好", "你好")):
            self.engine.text = text
            self.assertEqual(self.dictation.write_down(_tone()), kept)

    def test_a_failure_is_told_and_not_raised_as_it_is(self) -> None:
        self.engine.text = RuntimeError("out of memory")
        with (
            mock.patch("sys.stderr", io.StringIO()) as log,
            self.assertRaises(RequestRefused) as caught,
        ):
            self.dictation.write_down(_tone())
        self.assertEqual(caught.exception.status, 500)
        self.assertIn("out of memory", log.getvalue())
        self.assertEqual(self.ask()["state"], "ready")
        with mock.patch("sys.stderr", io.StringIO()), self.assertRaises(RequestRefused):
            self.dictation.write_down(_tone())
        self.folder = None
        self.assertEqual(self.ask()["state"], "missing")

    def test_the_memory_is_given_back(self) -> None:
        with mock.patch.object(dictation, "_FREE_AFTER_S", 0.05):
            self.dictation.write_down(_tone())
            first = self.dictation._timer
            self.dictation.write_down(_tone())
            self.assertTrue(first.finished.is_set())
            self.dictation._timer.join(2)
        self.assertEqual(self.engine.unloads, 1)

    def test_refused_requests(self) -> None:
        for status, args in (
            (405, {"method": "GET", "action": ("audio",)}),
            (415, {"method": "POST", "action": ("audio",), "body": b"{}"}),
            (404, {"method": "POST", "action": ("other",)}),
            (405, {"method": "PUT", "action": ()}),
            (400, {"method": "POST", "action": (), "body": b'{"do": "other"}'}),
            (400, {"method": "POST", "action": (), "body": b'{"do": ["download"]}'}),
        ):
            method, action = args.pop("method"), args.pop("action")
            with self.assertRaises(RequestRefused) as caught:
                self.ask(method, *action, **args)
            self.assertEqual(caught.exception.status, status, (method, action))
        with (
            mock.patch.object(dictation, "_MAX_AUDIO_BYTES", 10),
            self.assertRaises(RequestRefused) as caught,
        ):
            self.ask("POST", "audio", body=_tone(), kind="application/octet-stream")
        self.assertEqual(caught.exception.status, 413)
        with self.assertRaises(RequestRefused) as caught:
            self.dictation.answer(
                "POST", [], {"Origin": "http://evil.example"}, io.BytesIO(), PORT
            )
        self.assertEqual(caught.exception.status, 403)


class ModelTests(_Case):
    def setUp(self) -> None:
        super().setUp()
        self.folder = None

    def wait(self) -> None:
        self.go.set()
        thread = self.dictation._loading
        if thread is not None:
            thread.join(5)

    def test_nothing_is_downloaded_unasked(self) -> None:
        self.assertEqual(self.ask()["state"], "missing")
        self.ask("POST", body=b'{"do": "prepare"}')
        with self.assertRaises(RequestRefused) as caught:
            self.dictation.write_down(_tone())
        self.assertEqual(
            (caught.exception.status, self.fetches, self.engine.loads), (409, 0, 0)
        )

    def test_one_download_and_then_it_is_ready(self) -> None:
        said = self.ask("POST", body=b'{"do": "download"}')
        self.assertEqual((said["state"], said["done"]), ("loading", 7))
        self.ask("POST", body=b'{"do": "download"}')
        self.wait()
        self.assertEqual((self.ask()["state"], self.fetches), ("ready", 1))
        self.ask("POST", body=b'{"do": "download"}')
        self.assertEqual(self.fetches, 1)
        self.ask("POST", body=b'{"do": "prepare"}')
        for thread in threading.enumerate():
            if thread.name == "sophon-speech-load":
                thread.join(5)
        self.assertEqual(self.engine.loads, 1)

    def test_a_failed_download_can_be_tried_again(self) -> None:
        self.failure = OSError("offline")
        with mock.patch("sys.stderr", io.StringIO()):
            self.dictation.download()
            self.wait()
        said = self.ask()
        self.assertEqual(said["state"], "missing")
        self.assertIn("try again", said["error"])
        self.failure = None
        self.dictation.download()
        self.wait()
        said = self.ask()
        self.assertEqual((said["state"], said["error"]), ("ready", ""))

    def test_a_full_disk(self) -> None:
        self.free = 10**9
        self.dictation.download()
        self.assertEqual(self.fetches, 0)
        self.assertIn("3.6 GB", self.ask()["error"])


class FolderTests(unittest.TestCase):
    def test_a_stopped_download_is_no_model(self) -> None:
        from huggingface_hub.errors import LocalEntryNotFoundError

        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch("huggingface_hub.snapshot_download", return_value=folder) as get,
        ):
            for name in whisper.FILES:
                self.assertIsNone(whisper.model_folder(), f"without {name}")
                with self.assertRaises(OSError):
                    whisper.download_model()
                (Path(folder) / name).write_bytes(b"x")
            whisper.download_model()
            self.assertEqual(whisper.model_folder(), Path(folder))
            self.assertTrue(get.call_args.kwargs["local_files_only"])
            self.assertEqual(get.call_args.kwargs["revision"], whisper.REVISION)
            get.side_effect = LocalEntryNotFoundError("none")
            self.assertIsNone(whisper.model_folder())

    def test_the_free_space_is_that_of_the_model_folder(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            usage = mock.patch.object(
                whisper.shutil, "disk_usage", return_value=SimpleNamespace(free=9)
            )
            there = mock.patch(
                "huggingface_hub.constants.HF_HUB_CACHE", f"{folder}/not/yet"
            )
            with there, usage as asked:
                self.assertEqual(whisper.free_bytes(), 9)
            asked.assert_called_once_with(Path(folder))

    def test_how_much_is_here(self) -> None:
        with (
            tempfile.TemporaryDirectory() as folder,
            mock.patch("huggingface_hub.constants.HF_HUB_CACHE", folder),
        ):
            self.assertEqual(whisper.downloaded_bytes(), 0)
            blobs = Path(folder) / "models--openai--whisper-large-v3-turbo" / "blobs"
            blobs.mkdir(parents=True)
            (blobs / "a.incomplete").write_bytes(b"123")
            (blobs / "b").write_bytes(b"45")
            self.assertEqual(whisper.downloaded_bytes(), 5)

    @unittest.skipUnless(
        os.environ.get("SOPHON_TEST_SPEECH"),
        "needs the model; set SOPHON_TEST_SPEECH=1",
    )
    def test_the_real_model_loads_and_goes(self) -> None:
        engine = whisper.WhisperStt()
        wave = np.sin(np.arange(16_000 * 35) / 20).astype(np.float32) * 0.1
        self.assertIsInstance(engine.transcribe((wave, 16_000)).text, str)
        engine.unload()
        self.assertIsNone(engine._parts)


if __name__ == "__main__":
    unittest.main()
