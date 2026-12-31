"""Files attached in the app: names, limits, where they are kept, and what the model gets."""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from serve_fakes import ScriptedEngine

from backend import image_input
from cli import agent_runtime
from cli.serve import attachments, engine
from cli.serve.app import ServeApp
from cli.serve.attachments import Attachments, FileGone, FileRefused, clean_name
from cli.serve.saved_chats import ChatFolder
from cli.serve.security import TOKEN_HEADER, RequestRefused
from cli.serve.sessions import SessionStore
from cli.vision_commands import drop_failed_turn

PNG = b"\x89PNG\r\n\x1a\n" + b"\0" * 40
PORT = 8123
TOKEN = "t" * 40


class NameTests(unittest.TestCase):
    def test_a_name_stays_one_part_of_a_path(self) -> None:
        for given, kept in {
            "a.md": "a.md",
            "../../etc/passwd": "passwd",
            "C:\\x\\b.txt": "b.txt",
            "..": "file",
            "": "file",
            "a\nb\u202e.txt": "a_b_.txt",
            "con.txt": "_con.txt",
            ".env": ".env",
            "x. ": "x",
            "\ud800.md": "_.md",
        }.items():
            with self.subTest(given=given):
                self.assertEqual(clean_name(given), kept)

    def test_a_long_name_keeps_its_ending(self) -> None:
        for letter in ("a", "ü", "漢", "😀"):
            kept = clean_name(letter * 400 + ".pdf")
            self.assertTrue(kept.endswith(letter + ".pdf"))
            self.assertLessEqual(len(kept.encode()), 240)


class KeepingTests(unittest.TestCase):
    def setUp(self) -> None:
        self.files = Attachments()
        self.addCleanup(self.files.close)

    def test_what_kind_it_is(self) -> None:
        for name, data, kind, readable in (
            ("a.png", PNG, "image", True),
            ("a.txt", b"hello", "text", True),
            ("a.pdf", b"%PDF-1.4", None, True),
        ):
            shown = self.files.add(name, data).shown()
            self.assertEqual((shown["name"], shown["readable"]), (name, readable))
            self.assertNotIn("path", shown)
            if kind:
                self.assertEqual(shown["kind"], kind)
        self.assertNotEqual(self.files.add("fake.png", b"not a picture").kind, "image")
        self.assertFalse(self.files.add("a.zip", b"PK\x03\x04\0\0\0").readable)

    def test_the_chip_and_the_message_agree(self) -> None:
        """Also when the look at the first bytes ends within a character."""
        long, latin = "a" + "ä" * 3000, "größer".encode("latin-1")
        for name, data, readable in (
            ("x.tex", long.encode(), True),
            ("y.tex", latin, False),
            ("short.tex", "café".encode("latin-1"), False),
            ("z.txt", latin, True),
        ):
            file = self.files.add(name, data)
            self.assertIs(file.readable, readable, name)
            said = engine._with_files(SimpleNamespace(pending_images=[]), "", [file])
            self.assertIs("path only" not in said, readable, name)

    def test_a_file_that_comes_after_the_chat_closed(self) -> None:
        self.files.close()
        with self.assertRaises(FileGone):
            self.files.add("a", b"1")
        self.assertIsNone(self.files._folder)

    def test_limits(self) -> None:
        with self.assertRaises(FileRefused):
            self.files.add("a", b"")
        with (
            mock.patch.object(attachments, "MAX_FILE_BYTES", 3),
            self.assertRaises(FileRefused),
        ):
            self.files.add("a", b"1234")
        with mock.patch.object(attachments, "_MAX_WAITING_BYTES", 5):
            self.files.add("a", b"123")
            with self.assertRaises(FileRefused):
                self.files.add("a", b"123")
        ids = [self.files.add("a", b"1").id for _ in range(11)]
        self.files.check(ids[:10])
        for bad in (ids, ["att_none"], [ids[0], ids[0]]):
            with self.assertRaises(FileRefused):
                self.files.check(bad)

    def test_a_removed_file_and_a_closed_chat_leave_nothing(self) -> None:
        one, two = self.files.add("a", b"1"), self.files.add("a", b"2")
        self.files.remove(one.id)
        self.files.remove("att_none")
        self.assertFalse(one.path.exists())
        self.assertTrue(two.path.exists())
        self.files.close()
        self.assertFalse(two.path.parent.parent.exists())

    def test_a_sent_file_moves_to_the_saved_chat(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            one, two = self.files.add("a.png", PNG), self.files.add("b.txt", b"2")
            [moved] = self.files.take([one.id], Path(folder))
            self.assertEqual(moved.path, Path(folder) / "files" / one.id / "a.png")
            self.assertEqual((moved.path.read_bytes(), moved.kind), (PNG, "image"))
            self.assertFalse(one.path.exists())
            with self.assertRaises(FileRefused):
                self.files.check([one.id])
            # Chats are not saved: it stays where it is until the chat closes.
            self.assertEqual(self.files.take([two.id], None), [two])
            self.assertTrue(two.path.exists())

    def test_a_file_that_cannot_move_is_still_there(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            one = self.files.add("a.txt", b"1")
            (Path(folder) / "files").write_text("in the way", encoding="utf-8")
            self.assertEqual(self.files.take([one.id], Path(folder)), [one])
            self.assertTrue(one.path.exists())


class RouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.got: list[tuple] = []
        got = self.got

        class Engine(ScriptedEngine):
            def run_turn(self, text: str, shown: str = "", files=()) -> None:
                got.append((text, [file.path.name for file in files]))
                super().run_turn(text)

        self.store = SessionStore(Engine, approval_timeout_s=0.3, max_sessions=2)
        self.addCleanup(self.store.close)
        self.app = ServeApp(token=TOKEN, port=PORT, store=self.store)
        reply = self.post("/api/sessions", b"{}")
        self.at = f"/api/sessions/{reply['id']}"
        self.session = self.store.get(reply["id"])

    def post(
        self, path: str, body: bytes, kind: str = "application/json", **query: str
    ) -> dict:
        headers = {
            "Host": f"127.0.0.1:{PORT}",
            "Origin": f"http://127.0.0.1:{PORT}",
            TOKEN_HEADER: TOKEN,
            "Content-Type": kind,
            "Content-Length": str(len(body)),
        }
        listed = {name: [value] for name, value in query.items()}
        return json.loads(
            self.app.handle("POST", path, listed, headers, io.BytesIO(body)).body
        )

    def add(self, name: str = "a.txt", body: bytes = b"hi") -> dict:
        return self.post(
            f"{self.at}/files", body, "application/octet-stream", name=name
        )

    def refused(
        self, status: int, path: str, body: bytes, kind: str = "application/json"
    ) -> str:
        with self.assertRaises(RequestRefused) as caught:
            self.post(path, body, kind)
        self.assertEqual(caught.exception.status, status)
        return caught.exception.message

    def wait_idle(self) -> None:
        for _ in range(500):
            if not self.session.running:
                return
            threading.Event().wait(0.01)
        self.fail("turn did not finish")

    def test_files_go_with_a_message_that_may_be_empty(self) -> None:
        first, second = self.add("one.txt"), self.add("two.txt")
        ids = [first["id"], second["id"]]
        self.post(
            f"{self.at}/messages", json.dumps({"text": "", "files": ids}).encode()
        )
        self.wait_idle()
        self.assertEqual(self.got, [("", ["one.txt", "two.txt"])])
        self.assertEqual(self.session.title, "one.txt")
        said = self.refused(
            410, f"{self.at}/messages", json.dumps({"files": ids}).encode()
        )
        self.assertIn("attach it again", said)

    def test_what_is_refused(self) -> None:
        self.refused(415, f"{self.at}/files", b"hi")
        self.refused(400, f"{self.at}/files", b"", "application/octet-stream")
        self.refused(404, f"{self.at}/files/x/y", b"{}")
        for files in ("x", [1], {"a": 1}, None):
            self.refused(
                400,
                f"{self.at}/messages",
                json.dumps({"text": "a", "files": files}).encode(),
            )
        self.refused(400, f"{self.at}/messages", b'{"text": "", "files": []}')
        self.refused(400, f"{self.at}/messages", b'{"text": 5, "files": ["x"]}')
        with mock.patch("cli.serve.app.MAX_FILE_BYTES", 1):
            self.refused(413, f"{self.at}/files", b"hi", "application/octet-stream")
        with mock.patch.object(
            Path, "write_bytes", side_effect=OSError(28, "No space left")
        ):
            self.assertIn(
                "No space left",
                self.refused(
                    500, f"{self.at}/files", b"hi", "application/octet-stream"
                ),
            )
        self.assertEqual(self.got, [])

    def test_a_removed_file_cannot_be_sent(self) -> None:
        file = self.add()
        self.assertEqual(
            self.post(f"{self.at}/files/{file['id']}/remove", b"{}"), {"ok": True}
        )
        self.refused(
            410,
            f"{self.at}/messages",
            json.dumps({"text": "a", "files": [file["id"]]}).encode(),
        )

    def test_a_busy_chat_keeps_the_files(self) -> None:
        file = self.add()
        self.post(f"{self.at}/messages", b'{"text": "wait"}')
        body = json.dumps({"text": "a", "files": [file["id"]]}).encode()
        self.refused(409, f"{self.at}/messages", body)
        self.session.engine.stop.set()
        self.wait_idle()
        self.post(f"{self.at}/messages", body)
        self.wait_idle()
        self.assertEqual(self.got[-1], ("a", ["a.txt"]))

    def test_a_saved_chat_keeps_them_until_it_is_deleted(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            chats = ChatFolder(
                Path(folder) / "chats", lambda: "/work", logs=Path(folder)
            )
            store = SessionStore(
                type(self.session.engine), approval_timeout_s=0.3, chats=chats
            )
            self.addCleanup(store.close)
            self.session = session = store.create()
            sent, waits = (
                session.files.add("a.md", b"hi"),
                session.files.add("b.md", b"hi"),
            )
            session.submit("look", files=[sent.id])
            self.wait_idle()
            self.assertTrue(
                (session.chat.folder / "files" / sent.id / "a.md").is_file()
            )
            store.delete(session.session_id)
            self.assertFalse(session.chat.folder.exists())
            self.assertFalse(waits.path.exists())

    def test_a_chat_with_waiting_files_makes_room_last(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            chats = ChatFolder(
                Path(folder) / "chats", lambda: "/work", logs=Path(folder)
            )
            store = SessionStore(
                type(self.session.engine),
                approval_timeout_s=0.3,
                chats=chats,
                max_sessions=2,
            )
            self.addCleanup(store.close)
            oldest, other = store.create(), store.create()
            oldest.files.add("a.md", b"hi")
            store.create()
            self.assertIn(oldest, store.all())
            self.assertNotIn(other, store.all())

    def test_closing_the_app_removes_waiting_files(self) -> None:
        self.add()
        folder = self.session.files._folder
        self.store.close()
        self.assertFalse(folder.exists())


class ModelTests(unittest.TestCase):
    def setUp(self) -> None:
        self.files = Attachments()
        self.addCleanup(self.files.close)
        self.state = SimpleNamespace(pending_images=[])

    def test_images_go_as_images_and_text_as_text(self) -> None:
        picture, note = (
            self.files.add("a.png", PNG),
            self.files.add("n.md", b"the word is plum"),
        )
        said = engine._with_files(self.state, "look", [picture, note])
        self.assertEqual(self.state.pending_images, [str(picture.path)])
        self.assertIn("look", said)
        self.assertIn("the word is plum", said)
        self.assertNotIn("a.png", said)
        self.assertEqual(
            engine._with_files(self.state, "", [picture]),
            "Please look at the attached image.",
        )
        self.assertEqual(engine._with_files(self.state, "look", []), "look")

    def test_files_after_a_long_one_are_still_named(self) -> None:
        files = [self.files.add(f"{i}.md", b"x" * 20_000) for i in range(3)]
        files.append(self.files.add("last.pdf", b"%PDF-1.4"))
        said = engine._with_files(self.state, "look", files)
        self.assertEqual(said.count("x" * 1000 + "\n--- end"), 2)
        self.assertIn("1.md (truncated; editor_read reads the rest)", said)
        self.assertIn("2.md (path only, no room left", said)
        self.assertIn("last.pdf", said)

    def test_a_turn_has_them(self) -> None:
        state = SimpleNamespace(
            project_root="/", messages=[], auto_attach=True, pending_images=[]
        )
        events = SimpleNamespace(log=mock.Mock(), run_span="s")
        files = [
            self.files.add("a.png", PNG),
            self.files.add("n.md", b"the word is plum"),
        ]
        with (
            mock.patch("cli.chat.run_chat_generation"),
            mock.patch("cli.chat_events.events_of", return_value=events),
        ):
            engine.ChatSessionEngine(state).run_turn("look", files=files)
        [message] = state.messages
        self.assertIn("the word is plum", message["content"])
        self.assertEqual(message["images"], [str(files[0].path)])
        told = events.log.emit.call_args.kwargs["data"]
        self.assertEqual([file["name"] for file in told["files"]], ["a.png", "n.md"])

    def test_a_turn_without_an_answer_says_what_to_attach_again(self) -> None:
        files = [self.files.add("a.png", PNG), self.files.add("n.md", b"x")]
        said: list[str] = []
        state = SimpleNamespace(
            project_root="/",
            messages=[],
            auto_attach=True,
            pending_images=[],
            io=SimpleNamespace(emit=said.append),
        )
        note = "(no answer, so attach again what you still need: {})"
        for ends, told in (
            ("answered", []),
            ("failed", [note.format("n.md")]),  # the image goes with the next message
            ("blocked", [note.format("a.png, n.md")]),
        ):
            said.clear()
            state.pending_images.clear()

            def run(state, _ends=ends, **_: object) -> None:
                state.messages = [dict(m) for m in state.messages]  # as compaction does
                if _ends == "failed":
                    drop_failed_turn(state, lambda _text: None)
                if _ends == "blocked":  # as a hook does
                    state.messages.pop()
                    state.turn_dropped = True

            with (
                mock.patch("cli.chat.run_chat_generation", side_effect=run),
                mock.patch("cli.chat_events.events_of", return_value=None),
            ):
                engine.ChatSessionEngine(state).run_turn("look", files=files)
            self.assertEqual(said, told)

    def test_the_transcript_names_them_without_a_path(self) -> None:
        note = self.files.add("n.md", b"x")
        self.assertEqual(
            engine._shown_files([note]),
            {"files": [{"name": "n.md", "size": 1, "kind": "text"}]},
        )
        self.assertEqual(engine._shown_files([]), {})


class ServerAsksTests(unittest.TestCase):
    def setUp(self) -> None:
        patch = mock.patch.dict(image_input._SAID, clear=True)
        patch.start()
        self.addCleanup(patch.stop)

    def test_ollama_says_it_once(self) -> None:
        for shown, takes in (
            ({"capabilities": ["vision"]}, True),
            ({"capabilities": ["tools"]}, False),
            ({}, False),
            ([], False),
        ):
            image_input._SAID.clear()
            with mock.patch(
                "backend.model_tuning._ollama_show", return_value=shown
            ) as ask:
                self.assertIs(image_input.server_takes_images("ollama", "m"), takes)
                image_input.server_takes_images("ollama", "m")
                self.assertEqual(ask.call_count, 1)

    def test_no_answer_is_no_and_is_asked_again(self) -> None:
        for error in (OSError(), ValueError(), RecursionError()):
            with mock.patch("backend.model_tuning._ollama_show", side_effect=error):
                self.assertFalse(image_input.server_takes_images("ollama", "m"))
        with mock.patch(
            "backend.model_tuning._ollama_show",
            return_value={"capabilities": ["vision"]},
        ):
            self.assertTrue(image_input.server_takes_images("ollama", "m"))
        self.assertFalse(image_input.server_takes_images("ollama", ""))

    def test_lm_studio_lists_the_type(self) -> None:
        rows = {
            "data": [None, {"id": "see", "type": "vlm"}, {"id": "read", "type": "llm"}]
        }
        for body, model, takes in (
            (rows, "see", True),
            (rows, "read", False),
        ):
            image_input._SAID.clear()
            answer = io.BytesIO(json.dumps(body).encode())
            with mock.patch("urllib.request.urlopen", return_value=answer) as ask:
                self.assertIs(image_input.server_takes_images("lmstudio", model), takes)
                self.assertTrue(
                    ask.call_args.args[0].full_url.endswith(":1234/api/v0/models")
                )

    def test_lm_studio_gets_its_key_and_is_asked_again_for_a_model_it_does_not_list(
        self,
    ) -> None:
        for body in ({"data": [{"id": "x", "type": "vlm"}]}, [], {"data": 3}):
            with (
                mock.patch.dict(os.environ, {"SOPHON_LM_STUDIO_API_KEY": "made-up"}),
                mock.patch(
                    "urllib.request.urlopen",
                    side_effect=lambda *_, _body=body, **__: io.BytesIO(
                        json.dumps(_body).encode()
                    ),
                ) as ask,
            ):
                self.assertFalse(image_input.server_takes_images("lmstudio", "m"))
                self.assertFalse(image_input.server_takes_images("lmstudio", "m"))
            self.assertEqual(ask.call_count, 2)
            self.assertEqual(
                ask.call_args.args[0].get_header("Authorization"), "Bearer made-up"
            )

    def test_auto_asks_and_a_setting_wins(self) -> None:
        state = SimpleNamespace(
            backend_id="ollama", vision="", model="m", ollama_model="m"
        )
        with mock.patch(
            "backend.image_input.server_takes_images", return_value=True
        ) as ask:
            self.assertTrue(agent_runtime.vision_on(state))
            state.vision = "off"
            self.assertFalse(agent_runtime.vision_on(state))
            self.assertEqual(ask.call_count, 1)


if __name__ == "__main__":
    unittest.main()
