"""Sending the last message of a chat again, as it was or with a new text."""

from __future__ import annotations

import io
import json
import sqlite3
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.host.event_log import redact_text
from cli.serve.app import ServeApp
from cli.serve.attachments import Attached
from cli.serve.bus import EventBus
from cli.serve.engine import ChatSessionEngine
from cli.serve.last_message import CannotRepeat
from cli.serve.saved_chats import ChatFolder
from cli.serve.security import TOKEN_HEADER, RequestRefused
from cli.serve.sessions import SessionStore
from processing.text.context.compact import SUMMARY_MARK
from processing.text.memory.sqlite_memory import SqliteMemoryStore
from processing.text.memory.types import MemoryScope

PORT = 8123


class _Chat:
    """The real engine over a state of its own; answer(messages) is the model."""

    def __init__(self, bus: EventBus) -> None:
        self.bus = bus
        self.count = 0
        self.asked: list[list[dict]] = []
        self.answers = True
        log = SimpleNamespace(emit=self.emit)
        self.state = SimpleNamespace(
            messages=[{"role": "system", "content": "rules"}],
            pending_images=[],
            project_root="/",
            events=SimpleNamespace(log=log, run_span="run"),
            turn_dropped=False,
            turn_cancel=SimpleNamespace(clear=lambda: None, set=lambda: None),
            io=SimpleNamespace(emit=lambda _text: None),
        )
        self.engine = ChatSessionEngine(self.state, bus=bus)

    def emit(self, kind: str, data: dict, **_spans: object) -> None:
        self.count += 1
        self.bus.publish(
            {"seq": self.count, "type": kind, "span_id": None, "data": data}
        )

    def generate(self, state: SimpleNamespace, **_more: object) -> None:
        self.asked.append([dict(item) for item in state.messages[1:]])
        if not self.answers:
            state.messages.pop()
            state.turn_dropped = True
            return
        state.messages[-1]["content"] += " +hook"
        state.messages.append(
            {"role": "assistant", "content": f"answer {len(self.asked)}"}
        )
        self.emit("run.end", {"status": "completed"})


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.chats: list[_Chat] = []
        for patch in (
            mock.patch(
                "cli.chat.prepare_user_message_text", side_effect=lambda _s, text: text
            ),
            mock.patch("cli.chat.run_chat_generation", side_effect=self.generate),
            mock.patch(
                "cli.chat_events.events_of", side_effect=lambda state: state.events
            ),
            mock.patch("cli.chat.close_chat_session"),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def generate(self, state: SimpleNamespace, **more: object) -> None:
        next(chat for chat in self.chats if chat.state is state).generate(state, **more)

    def factory(self, bus: EventBus, _approvals: object) -> ChatSessionEngine:
        self.chats.append(_Chat(bus))
        return self.chats[-1].engine

    def open(self) -> SessionStore:
        store = SessionStore(
            self.factory,
            approval_timeout_s=1,
            chats=ChatFolder(self.folder / "chats", lambda: "/project"),
        )
        self.addCleanup(store.close)
        return store

    def said(self, chat: _Chat) -> list[str]:
        return [item["content"] for item in chat.state.messages[1:]]

    def wait(self, session: object) -> None:
        end = time.monotonic() + 5
        while session.running and time.monotonic() < end:  # type: ignore[attr-defined]
            time.sleep(0.005)
        self.assertFalse(session.running)  # type: ignore[attr-defined]


class AgainTests(_Case):
    def setUp(self) -> None:
        super().setUp()
        self.store = self.open()
        self.session = self.store.create()
        self.chat = self.chats[0]
        for text in ("one", "two"):
            self.send(text)

    def send(self, text: str, **more: object) -> int:
        self.session.submit(text, **more)
        self.wait(self.session)
        return self.last()

    def last(self) -> int:
        return self.session.bus.last_message()[0]

    def again(self, text: str | None = None, shown: str = "") -> None:
        self.session.again(self.last(), text, shown)
        self.wait(self.session)

    def test_the_same_message_replaces_the_last_answer(self) -> None:
        before = self.last()
        self.again()
        self.assertEqual(
            self.said(self.chat), ["one +hook", "answer 1", "two +hook", "answer 3"]
        )
        self.assertEqual(
            self.chat.asked[-1][-1]["content"], "two", "without what a hook added"
        )
        records, _ = self.session.bus.read_after(0)
        kinds = [
            (r["type"], r["data"].get("to") or r["data"].get("text")) for r in records
        ]
        self.assertEqual(
            kinds[-3:-1], [("chat.rewind", before), ("message.user", "two")]
        )
        self.again()
        self.assertEqual(self.said(self.chat)[-1], "answer 4")

    def test_a_new_text_replaces_the_message(self) -> None:
        self.again("three")
        self.assertEqual(
            self.said(self.chat), ["one +hook", "answer 1", "three +hook", "answer 3"]
        )
        self.assertEqual(self.session.bus.last_message()[1], {"text": "three"})

    def test_a_chat_named_after_its_first_message_gets_the_new_name(self) -> None:
        self.assertEqual(self.session.title, "one")
        self.again("three")
        self.assertEqual(self.session.title, "one")
        self.session = self.store.create()
        self.send("first try")
        self.again("second try")
        self.assertEqual(self.session.title, "second try")
        self.session.rename("mine")
        self.again("third try")
        self.assertEqual(self.session.title, "mine")

    def test_the_memory_of_past_chats_forgets_it_too(self) -> None:
        store, scope = SqliteMemoryStore(":memory:"), MemoryScope("s")
        self.addCleanup(store.close)
        self.chat.state.memory, self.chat.state.memory_scope = store, scope
        for role, text in (
            ("user", "two +hook"), ("assistant", "an older one"), ("user", "one"),
            ("user", "two +hook"), ("assistant", "answer 2"),
        ):  # fmt: skip
            store.append_turn(scope, role, text)
        store.append_turn(MemoryScope("other"), "user", "two +hook")
        self.again("three")
        left = [turn.content for turn in store.load_recent_turns(scope, 9)]
        self.assertEqual(left, ["two +hook", "an older one", "one"])
        self.assertEqual(len(store.load_recent_turns(MemoryScope("other"), 9)), 1)
        self.assertFalse(store.forget_exchange(scope, lambda _text: False))
        secret = "key sk-ant-api03-" + "a" * 40
        store.append_turn(scope, "user", secret)
        self.chat.state.messages[-2]["content"] = redact_text(
            secret
        )  # as after it was closed
        self.assertNotEqual(redact_text(secret), secret)
        self.again("four")
        self.assertEqual(len(store.load_recent_turns(scope, 9)), 3)
        with mock.patch.object(
            store, "forget_exchange", side_effect=sqlite3.OperationalError("x")
        ):
            self.again("five")
        self.assertEqual(self.said(self.chat)[-2], "five +hook")

    def test_the_same_text_further_back_stays_in_that_memory(self) -> None:
        store, scope = SqliteMemoryStore(":memory:"), MemoryScope("s")
        self.addCleanup(store.close)
        self.chat.state.memory, self.chat.state.memory_scope = store, scope
        for role, text in (("user", "go on"), ("assistant", "old"), ("user", "x")):
            store.append_turn(scope, role, text)
        self.assertFalse(store.forget_exchange(scope, lambda text: text == "go on"))
        store.append_turn(scope, "user", "go on")
        # Sophon was closed while it worked on the second one, so only the chat has that.
        self.chat.state.messages.append({"role": "user", "content": "go on"})
        self.chat.engine._last._kept = self.last()
        self.chat.engine.take_back(self.last())
        self.assertEqual(len(store.load_recent_turns(scope, 9)), 4)

    def test_a_damaged_record_raises_nothing_else(self) -> None:
        last = self.chat.engine._last
        last._sent = None
        for files in (5, True, 1.5, "x", {}, None, [5, None]):
            for same in (True, False):
                try:
                    last.check(self.last(), {"files": files}, same=same)
                except CannotRepeat:
                    pass

    def test_a_message_without_an_answer_is_sent_again(self) -> None:
        self.chat.answers = False
        self.send("three")
        self.again()
        self.again("four")
        self.assertEqual(self.said(self.chat)[-2:], ["two +hook", "answer 2"])
        self.chat.answers = True
        self.again()
        self.assertEqual(
            self.said(self.chat)[-4:],
            ["two +hook", "answer 2", "four +hook", "answer 6"],
        )

    def test_only_the_last_message(self) -> None:
        for number in (1, 0, -1, self.last() + 1):
            with self.assertRaises(CannotRepeat):
                self.session.again(number, None)
        self.assertFalse(self.session.running)
        self.assertEqual(len(self.said(self.chat)), 4)

    def test_a_shortened_chat_refuses(self) -> None:
        self.chat.state.messages[1:] = [
            {"role": "user", "content": f"{SUMMARY_MARK}\nall"}
        ]
        for text in (None, "new"):
            with self.assertRaisesRegex(CannotRepeat, "shortened"):
                self.session.again(self.last(), text)

    def test_what_sophon_wrote_can_be_sent_again_but_not_edited(self) -> None:
        self.send("a long task", shown="Review of the changes")
        with self.assertRaisesRegex(CannotRepeat, "wrote"):
            self.session.again(self.last(), "new")
        self.again()
        self.assertEqual(self.chat.asked[-1][-1]["content"], "a long task")
        self.assertEqual(
            self.session.bus.last_message()[1],
            {"text": "Review of the changes", "written": True},
        )

    def test_files_go_along(self) -> None:
        picture = Attached("a", self.folder / "a.png", 3, "image", True)
        earlier = "/earlier.png"
        self.chat.state.pending_images.append(earlier)
        self.chat.answers = False
        engine = self.chat.engine
        engine.run_turn("look", files=[picture])
        self.chat.state.pending_images[:] = [
            earlier,
            str(picture.path),
        ]  # as after no answer
        for text in (None, "look here", None):
            engine.check_again(self.last(), same=text is None)
            engine.take_back(self.last())(text, "")
            sent = self.chat.asked[-1][-1]
            self.assertEqual(sent["images"], [earlier, str(picture.path)], text)
            self.assertEqual(self.chat.state.pending_images, [], text)
            self.assertEqual(
                self.session.bus.last_message()[1]["files"][0]["name"], "a.png"
            )
            self.chat.state.pending_images[:] = [earlier, str(picture.path)]

    def test_after_the_chat_was_closed(self) -> None:
        self.again("three")
        self.store.close()
        session = self.open().get(self.session.session_id)
        chat = self.chats[-1]
        self.assertEqual(
            self.said(chat), ["one +hook", "answer 1", "three +hook", "answer 3"]
        )
        shown = [
            r["data"]["text"]
            for r in session.bus.read_after(0)[0]
            if r["type"] == "message.user"
        ]
        self.assertEqual(shown, ["one", "three"], "what was taken back is gone")
        for text in (None, "four"):
            session.again(session.bus.last_message()[0], text)
            self.wait(session)
        self.assertEqual(
            self.said(chat), ["one +hook", "answer 1", "four +hook", "answer 2"]
        )

    def test_after_a_crash_in_the_middle(self) -> None:
        saved = self.folder / "chats" / self.session.session_id / "messages.json"
        old = saved.read_bytes()
        self.send("three")
        self.store.close()
        saved.write_bytes(old)  # the end of that turn was never written
        session = self.open().get(self.session.session_id)
        with self.assertRaisesRegex(CannotRepeat, "Edit it"):
            session.again(session.bus.last_message()[0], None)
        session.again(session.bus.last_message()[0], "three")
        self.wait(session)
        self.assertEqual(
            self.said(self.chats[-1])[-4:],
            ["two +hook", "answer 2", "three +hook", "answer 1"],
        )

    def test_a_chat_of_an_older_sophon_refuses_until_the_next_message(self) -> None:
        self.store.close()
        saved = self.folder / "chats" / self.session.session_id / "messages.json"
        messages = json.loads(saved.read_text(encoding="utf-8"))
        for wrong in (None, "4", True, 1.5):
            for item in messages:
                item.pop("seq", None)
                if wrong is not None:
                    item["seq"] = wrong
            saved.write_text(json.dumps(messages), encoding="utf-8")
            store = self.open()
            session = store.get(self.session.session_id)
            with self.assertRaisesRegex(CannotRepeat, "older"):
                session.again(session.bus.last_message()[0], None)
            store.close()
        session = self.open().get(self.session.session_id)
        session.submit("three")
        self.wait(session)
        session.again(session.bus.last_message()[0], None)
        self.wait(session)
        self.assertEqual(self.said(self.chats[-1])[-1], "answer 2")


class RouteTests(_Case):
    def setUp(self) -> None:
        super().setUp()
        store = self.open()
        self.app = ServeApp(token="t" * 43, port=PORT, store=store)
        self.session = store.create()
        self.session.submit("one")
        self.wait(self.session)

    def post(self, body: object) -> int:
        raw = json.dumps(body).encode()
        headers = {
            "Host": f"127.0.0.1:{PORT}",
            TOKEN_HEADER: "t" * 43,
            "Origin": f"http://127.0.0.1:{PORT}",
            "Content-Type": "application/json",
            "Content-Length": str(len(raw)),
        }
        path = f"/api/sessions/{self.session.session_id}/again"
        try:
            return self.app.handle("POST", path, {}, headers, io.BytesIO(raw)).status
        except RequestRefused as exc:
            return exc.status

    def test_the_route(self) -> None:
        to = self.session.bus.last_message()[0]
        for wrong in (
            {},
            {"to": "1"},
            {"to": True},
            {"to": 99},
            {"to": to, "text": " "},
            {"to": to, "text": None},
        ):
            self.assertEqual(self.post(wrong), 400, wrong)
        self.assertEqual(self.post({"to": to, "text": "two"}), 202)
        self.wait(self.session)
        self.assertEqual(self.said(self.chats[0]), ["two +hook", "answer 2"])
        self.session._running = True
        self.assertEqual(self.post({"to": self.session.bus.last_message()[0]}), 409)
        self.session._running = False


if __name__ == "__main__":
    unittest.main()
