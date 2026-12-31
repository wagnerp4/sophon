"""Search over the chats: what is found, what is not, and damaged files."""

from __future__ import annotations

import io
import json
import random
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from click.testing import CliRunner
from serve_fakes import ScriptedEngine

from cli.serve import chat_search, chats_command
from cli.serve.app import ServeApp
from cli.serve.chat_search import Source, search
from cli.serve.saved_chats import MAX_RECORDS, ChatFolder
from cli.serve.security import TOKEN_HEADER, RequestRefused
from cli.serve.sessions import SessionStore

PORT = 8123


def _records(*items: tuple) -> list[dict]:
    """(type, data[, span[, parent]]) as records."""
    made = []
    for number, (kind, data, *spans) in enumerate(items, 1):
        span, parent = (*spans, None, None)[:2]
        made.append(
            {
                "seq": number,
                "type": kind,
                "data": data,
                "span_id": span,
                "parent_span_id": parent,
            }
        )
    return made


def _source(*items: tuple, name: str = "a", title: str = "Chat") -> Source:
    return Source(name, title, lambda: _records(*items))


class SearchTests(unittest.TestCase):
    def test_the_newest_message_with_all_words(self) -> None:
        source = _source(
            ("message.user", {"text": "Fix the Login page"}),
            ("model.response", {"text": "The page for the login\nis fixed."}),
            ("message.user", {"text": "the page"}),
        )
        [chat] = search("LOGIN  page", [source])["chats"]
        self.assertEqual((chat["id"], chat["count"]), ("a", 2))
        self.assertEqual(
            chat["message"],
            {"seq": 2, "who": "sophon", "text": "The page for the login is fixed."},
        )

    def test_a_title_is_enough(self) -> None:
        [chat] = search("chat", [_source()])["chats"]
        self.assertEqual((chat["count"], chat["message"]), (0, None))

    def test_a_long_text_is_cut_around_the_word(self) -> None:
        text = "x" * 500 + " Größe " + "y" * 500
        source = _source(("message.user", {"text": {"text": text, "truncated": True}}))
        [chat] = search("größe", [source])["chats"]
        said = chat["message"]["text"]
        self.assertIn("Größe", said)
        self.assertTrue(said.startswith("…") and said.endswith("…") and len(said) < 150)

    def test_what_the_chat_does_not_show_is_not_found(self) -> None:
        source = _source(
            ("model.request", {"purpose": "compaction"}, "s1", "t"),
            ("model.response", {"text": "needle in a summary"}, "s1", "t"),
            ("subagent.start", {}, "sub", "t"),
            ("turn.start", {}, "turn", "sub"),
            ("model.response", {"text": "needle of a helper"}, "s2", "turn"),
            ("model.request", {"purpose": "chat"}, "s3", "t"),
            ("model.response", {"text": "the answer"}, "s3", "t"),
            ("tool.call", {"text": "needle", "result": "needle"}),
        )
        self.assertEqual(search("needle", [source])["chats"], [])
        self.assertEqual(len(search("answer", [source])["chats"]), 1)

    def test_nothing_to_look_for(self) -> None:
        for asked in ("", " ", "a", "\n"):
            self.assertEqual(search(asked, [_source()]), {"chats": [], "cut": False})
        self.assertEqual(search(".*", [_source()])["chats"], [], "no pattern")

    def test_it_says_when_there_is_more(self) -> None:
        many = [_source(name=str(n)) for n in range(chat_search.MAX_CHATS + 1)]
        found = search("chat", many)
        self.assertEqual(
            (len(found["chats"]), found["cut"]), (chat_search.MAX_CHATS, True)
        )
        self.assertFalse(search("chat", many[:-1])["cut"])
        with mock.patch.object(chat_search, "MAX_SECONDS", -1):
            self.assertEqual(search("chat", many), {"chats": [], "cut": True})

    def test_the_time_also_ends_one_long_chat(self) -> None:
        source = _source(*[("message.user", {"text": "a door"})] * 9)
        clock = mock.Mock(monotonic=mock.Mock(side_effect=range(99)))
        limit = mock.patch.object(chat_search, "MAX_SECONDS", 4)
        with mock.patch.object(chat_search, "time", clock), limit:
            found = search("door", [source, source])
        self.assertTrue(found["cut"])
        [chat] = found["chats"]
        self.assertEqual((chat["message"]["seq"], chat["count"]), (9, 3))


class StoreTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve() / "chats"

    def open(self, project: str = "/project") -> SessionStore:
        def factory(bus: object, approvals: object) -> ScriptedEngine:
            engine = ScriptedEngine(bus, approvals)
            run = engine.run_turn

            def run_turn(text: str) -> None:
                engine._publish("message.user", text=text)
                run(text)

            engine.run_turn = run_turn
            return engine

        store = SessionStore(
            factory,
            approval_timeout_s=1,
            chats=ChatFolder(self.folder, lambda: project),
        )
        self.addCleanup(store.close)
        return store

    def say(self, store: SessionStore, text: str) -> str:
        session = store.create()
        session.submit(text)
        end = time.monotonic() + 5
        while session.running and time.monotonic() < end:
            time.sleep(0.005)
        return session.session_id

    def ids(self, store: SessionStore, asked: str) -> list[str]:
        return [chat["id"] for chat in store.search(asked)["chats"]]

    def test_open_and_closed_chats_of_this_project(self) -> None:
        store = self.open()
        first = self.say(store, "the red door")
        store.close()
        store = self.open()
        self.assertEqual(self.ids(store, "door"), [first])
        time.sleep(0.002)
        second = self.say(store, "the blue door")
        store.create()  # an empty one
        self.assertEqual(
            self.ids(store, "door"), [second, first], "the last used first"
        )
        self.assertEqual(len(store.all()), 2, "a closed one is not opened")
        self.assertEqual(self.ids(self.open("/other"), "door"), [])

    def test_what_was_taken_back_is_not_found(self) -> None:
        store = self.open()
        session = store.get(self.say(store, "the red door"))
        session.engine._publish("chat.rewind", to=1)
        session.engine._publish("message.user", text="a window")
        session.rename("mine")
        self.assertEqual(self.ids(store, "door"), [])
        store.close()
        store = self.open()
        self.assertEqual(self.ids(store, "door"), [])
        self.assertEqual(self.ids(store, "window"), [session.session_id])

    def test_a_long_chat_is_searched_as_far_as_it_shows(self) -> None:
        store = self.open()
        found = self.say(store, "the red door")
        store.close()
        [path] = self.folder.glob("*/records.jsonl")
        with path.open("a", encoding="utf-8") as file:
            for number in range(100, 100 + MAX_RECORDS):
                file.write(f'{{"seq":{number},"type":"tool.call","data":{{}}}}\n')
        [chat] = self.open().search("door")["chats"]  # by its title
        self.assertEqual((chat["id"], chat["message"]), (found, None))
        lines = path.read_text(encoding="utf-8").splitlines(keepends=True)
        path.write_text("".join(lines[:-10]), encoding="utf-8")
        [chat] = self.open().search("door")["chats"]
        self.assertEqual(chat["message"]["seq"], 1)

    def test_the_numbers_are_those_of_the_page(self) -> None:
        """A chat that is only read writes a start each time, and those have the same number."""
        store = self.open()
        found = self.say(store, "the red door")
        store.close()
        [path] = self.folder.glob("*/records.jsonl")
        last = json.loads(path.read_text(encoding="utf-8").splitlines()[-1])["seq"]

        def line(seq: int, kind: str, **data: object) -> str:
            return (
                json.dumps(
                    {"seq": seq, "type": kind, "data": data}, separators=(",", ":")
                )
                + "\n"
            )

        with path.open("a", encoding="utf-8") as file:
            file.write(line(last + 1, "session.start") * 4)
            file.write(line(last + 2, "message.user", text="a blue door"))
            file.write(line(last + 3, "tool.call"))
            file.write(line(last + 4, "message.user", text="a green door"))
            file.write(line(last + 5, "tool.call"))
            file.write(line(last + 6, "chat.rewind", to=last + 4))
        [chat] = self.open().search("door")["chats"]
        self.assertEqual((chat["id"], chat["count"]), (found, 2))
        self.assertEqual(chat["message"]["seq"], last + 2)
        shown = self.open().get(found).bus.read_after(0)[0]
        self.assertIn(
            last + 2, [r["seq"] for r in shown if r["type"] == "message.user"]
        )

    def test_damaged_records_raise_nothing(self) -> None:
        store = self.open()
        self.say(store, "the red door")
        store.close()
        [path] = self.folder.glob("*/records.jsonl")
        rewind = b'{"seq":9,"type":"chat.rewind","data":{"to":2}}\n'
        inner = b'{"seq":10,"type":"model.request","span_id":"s","data":{"purpose":["x"]}}\n'
        whole = path.read_bytes() + rewind + inner
        dice = random.Random(7)
        store = self.open()
        for _ in range(3000):
            data = bytearray(whole)
            for _ in range(dice.randrange(1, 10)):
                data[dice.randrange(len(data))] = dice.choice(
                    b'"{}[],:0129ntruefalse\\\xff\n'
                )
            path.write_bytes(bytes(data))
            json.dumps(store.search("door"), ensure_ascii=False).encode("utf-8")

    def test_the_terminal(self) -> None:
        found = self.say(self.open(), "the red\x1b[31m door")
        with mock.patch.object(
            chats_command,
            "default_chat_folder",
            lambda: ChatFolder(self.folder, lambda: "/project"),
        ):
            run = CliRunner().invoke
            shown = run(chats_command.chats_command, ["search", "red", "DOOR"]).output
            self.assertIn(found, shown)
            self.assertIn("    you: the red[31m door", shown)
            self.assertNotIn("\x1b", shown)
            shown = run(chats_command.chats_command, ["search", "window"]).output
            self.assertEqual(shown, "nothing found\n")
            shown = run(chats_command.chats_command, ["search", "a"]).output
            self.assertIn("at least 2 characters", shown)

    def test_the_route(self) -> None:
        store = self.open()
        found = self.say(store, "the red door")
        app = ServeApp(token="t" * 43, port=PORT, store=store)
        headers = {"Host": f"127.0.0.1:{PORT}", TOKEN_HEADER: "t" * 43}

        def ask(method: str, query: dict) -> dict:
            return json.loads(
                app.handle(method, "/api/search", query, headers, io.BytesIO()).body
            )

        self.assertEqual(ask("GET", {"q": ["door"]})["chats"][0]["id"], found)
        self.assertEqual(ask("GET", {}), {"chats": [], "cut": False})
        with self.assertRaises(RequestRefused):
            ask("POST", {"q": ["door"]})


if __name__ == "__main__":
    unittest.main()
