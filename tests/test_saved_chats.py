"""Chats that outlive the server: what is written, what opens again, and damaged files."""

from __future__ import annotations

import json
import os
import random
import sqlite3
import sys
import tempfile
import time
import unittest
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from click.testing import CliRunner

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
sys.path.insert(0, str(Path(__file__).resolve().parent))

from serve_fakes import ScriptedEngine

from cli.serve import chats_command
from cli.serve.bus import EventBus
from cli.serve.engine import ChatSessionEngine, chat_engine_factory
from cli.serve.saved_chats import (
    ChatFolder,
    clean_title,
    default_chat_folder,
    forget_chat,
    missing_ends,
)
from cli.serve.sessions import SessionBusy, SessionLimit, SessionStore
from processing.text.memory import MemoryScope, SqliteMemoryStore

KEY = "sk-" + "a1B2c3D4" * 5


@dataclass(frozen=True)
class _Params:
    memory_session: str | None = None
    project_root: Path | None = None


class _Engine(ScriptedEngine):
    """Ends its turns, as the real engine does."""

    def run_turn(self, text: str) -> None:
        super().run_turn(text)
        self._publish("turn.end")


def _wait_until_idle(session) -> None:
    deadline = time.monotonic() + 5
    while session.running:
        if time.monotonic() > deadline:
            raise AssertionError("the turn did not end")
        time.sleep(0.005)


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)
        self.logs = self.root / "logs"
        self.logs.mkdir()
        self.project = "/work/demo"
        self.chats = ChatFolder(
            self.root / "chats", lambda: self.project, logs=self.logs
        )

    def store(self, **options) -> SessionStore:
        store = SessionStore(
            _Engine, approval_timeout_s=1.0, chats=self.chats, **options
        )
        self.addCleanup(store.close)
        return store

    def talk(self, store: SessionStore, text: str = "hello", session=None):
        session = session or store.create()
        session.submit(text)
        _wait_until_idle(session)
        return session


class ReopenTests(_Case):
    def test_a_chat_goes_on_after_a_restart(self) -> None:
        first = self.store()
        session = self.talk(first, "fix the parser")
        last_seq = session.bus.last_seq
        first.close()

        second = self.store()
        [meta] = second.saved()
        self.assertEqual(
            (meta.id, meta.title, meta.turns), (session.session_id, "fix the parser", 1)
        )
        again = second.get(session.session_id)
        self.assertEqual(second.saved(), [])
        records, lost = again.bus.read_after(0)
        self.assertEqual(
            [r["type"] for r in records],
            ["turn.start", "model.response", "run.end", "turn.end"],
        )
        self.assertIsNone(lost)
        self.assertEqual(
            again.engine.history(), [{"role": "user", "content": "fix the parser"}]
        )
        self.talk(second, "and the tests", again)
        records, _lost = again.bus.read_after(last_seq)
        self.assertEqual(
            [r["seq"] for r in records], [last_seq + n for n in (1, 2, 3, 4)]
        )
        self.assertEqual((again.turns, again.title), (2, "fix the parser"))

        third = self.store().get(session.session_id)
        self.assertEqual(len(third.bus.read_after(0)[0]), 8)
        self.assertEqual(len(third.engine.history()), 2)

    def test_a_message_whose_turn_the_restart_cut_off_is_remembered(self) -> None:
        store = self.store()
        session = store.create()
        session.submit("wait")
        while not session.engine.history():
            time.sleep(0.005)
        store.close()
        again = self.store().get(session.session_id)
        self.assertEqual(again.engine.history()[0]["content"], "wait")
        _wait_until_idle(session)  # its last save must not meet the cleanup

    def test_an_empty_chat_leaves_nothing_behind(self) -> None:
        store = self.store()
        session = store.create()
        session.bus.publish({"seq": 1, "type": "chat.note", "data": {"text": "hi"}})
        session.rename("named")
        self.assertFalse(self.chats.folder.exists())

    def test_only_the_chats_of_this_project_show(self) -> None:
        session = self.talk(self.store())
        self.project = "/work/other"
        store = self.store()
        self.assertEqual(store.saved(), [])
        self.assertIsNone(store.get(session.session_id))
        self.assertFalse(store.delete(session.session_id))

    def test_secrets_are_masked_on_disk(self) -> None:
        self.talk(self.store(), f"use {KEY} for it")
        text = "".join(p.read_text() for p in self.root.rglob("*.json*"))
        self.assertIn("for it", text)
        self.assertNotIn("a1B2", text)

    def test_the_longest_idle_chat_closes_at_the_limit(self) -> None:
        store = self.store(max_sessions=2)
        old = self.talk(store, "old")
        busy = store.create()
        busy.submit("wait")
        new = store.create()
        self.assertEqual(
            {s.session_id for s in store.all()}, {busy.session_id, new.session_id}
        )
        self.assertEqual([meta.id for meta in store.saved()], [old.session_id])
        with self.assertRaises(SessionBusy):
            old.submit("a turn on a closed chat")
        new.submit("wait")
        with self.assertRaises(SessionLimit):
            store.get(old.session_id)
        for session in (busy, new):
            session.interrupt()
            _wait_until_idle(session)
        self.assertEqual(store.get(old.session_id).title, "old")

    def test_two_readers_of_old_chats_do_not_close_each_other(self) -> None:
        store = self.store(max_sessions=2)
        ids = [self.talk(store, f"chat {n}").session_id for n in range(4)]
        first, second = store.get(ids[0]), store.get(ids[1])
        for _ in range(3):
            self.assertIs(store.get(ids[0]), first)
            self.assertIs(store.get(ids[1]), second)

    def test_a_chat_that_cannot_be_written_goes_on(self) -> None:
        self.chats.folder.write_text("a file, not a folder")
        with mock.patch("sys.stderr") as err:
            session = self.talk(self.store())
        self.assertEqual(session.bus.latest("run.end")["data"]["status"], "completed")
        said = "".join(str(call.args[0]) for call in err.write.call_args_list)
        self.assertEqual(said.count("not being saved"), 1)


class ChangeTests(_Case):
    def test_rename_an_open_and_a_closed_chat(self) -> None:
        store = self.store()
        session = self.talk(store)
        self.assertTrue(store.rename(session.session_id, "First"))
        self.talk(store, "more", session)
        store.close()
        store = self.store()
        self.assertEqual(store.saved()[0].title, "First")
        self.assertTrue(store.rename(session.session_id, "Second"))
        self.assertEqual(store.saved()[0].title, "Second")
        self.assertEqual(store.all(), [], "a rename does not open the chat")
        self.assertFalse(store.rename("ses_000000000000", "x"))

    def test_delete_removes_the_files_and_the_event_log(self) -> None:
        store = self.store()
        session = self.talk(store)
        session.bus.publish(
            {"seq": 9, "type": "chat.note", "session_id": "ab" * 8, "data": {}}
        )
        mine, other = (self.logs / f"events-{name * 8}.jsonl" for name in ("ab", "cd"))
        mine.touch()
        other.touch()
        self.assertTrue(store.delete(session.session_id))
        self.assertEqual(list(self.chats.folder.iterdir()), [])
        self.assertEqual((mine.exists(), other.exists()), (False, True))
        self.assertIsNone(store.get(session.session_id))
        self.assertTrue(session.bus.closed)

    def test_delete_finds_the_logs_of_records_that_no_longer_show(self) -> None:
        session = self.talk(self.store())
        logs = [self.logs / f"events-{name * 8}.jsonl" for name in ("ab", "cd")]
        lines = [{"type": "session.start", "session_id": "cd" * 8, "data": {}}]
        lines += [{"type": "chat.note", "session_id": "ab" * 8, "data": {}}]
        lines += [{"type": "chat.note", "session_id": "ef" * 8, "data": {}}] * 4100
        for log in logs:
            log.touch()
        file = self.chats.folder / session.session_id / "records.jsonl"
        file.write_text("\n".join(map(json.dumps, lines)))
        self.store().delete(session.session_id)
        self.assertEqual([log.exists() for log in logs], [False, False])

    def test_delete_removes_an_open_chat_whose_details_are_damaged(self) -> None:
        store = self.store()
        session = self.talk(store)
        (self.chats.folder / session.session_id / "meta.json").write_text("{")
        self.assertTrue(store.delete(session.session_id))
        self.assertEqual(list(self.chats.folder.iterdir()), [])

    def test_a_chat_that_the_memory_cannot_forget_stays(self) -> None:
        def forget(_chat_id: str) -> None:
            raise OSError(0, "locked")

        self.chats = ChatFolder(
            self.root / "chats", lambda: self.project, forget=forget
        )
        store = self.store()
        session = self.talk(store)
        with self.assertRaises(OSError):
            store.delete(session.session_id)
        self.assertEqual([meta.id for meta in store.saved()], [session.session_id])

    def test_the_memory_forgets_one_chat_and_keeps_the_others(self) -> None:
        path = self.root / "memory.db"
        memory = SqliteMemoryStore(path)
        for name in ("ses_00000000000a", "ses_00000000000b"):
            scope = MemoryScope(session_id=name, user_id=None)
            memory.append_turn(scope, "user", f"ORANGE {name}")
            memory.add_episode(scope, f"ORANGE summary {name}", 1)
        memory.close()
        notes = self.root / ".sophon" / "memory" / "scratch"
        notes.mkdir(parents=True)
        for name in ("a", "b"):
            (notes / f"ses_00000000000{name}.md").touch()
        env = "utils.device.env_bootstrap."
        with (
            mock.patch(f"{env}sophon_chat_audio_dir", lambda: self.root),
            mock.patch(f"{env}sophon_project_root", lambda: self.root),
            mock.patch.dict(os.environ, {"SOPHON_MEMORY_DIR": ""}),
        ):
            forget_chat("ses_00000000000a", str(path))
        self.assertEqual([p.name for p in notes.iterdir()], ["ses_00000000000b.md"])
        held = b"".join(p.read_bytes() for p in self.root.glob("memory.db*"))
        self.assertNotIn(b"ses_00000000000a", held)
        self.assertIn(b"ORANGE ses_00000000000b", held)
        self.assertIn(b"ORANGE summary ses_00000000000b", held)

    def test_the_memory_says_when_another_program_keeps_the_text(self) -> None:
        path = self.root / "memory.db"
        memory = SqliteMemoryStore(path)
        self.addCleanup(memory.close)
        memory._conn.execute("PRAGMA busy_timeout = 50;")
        memory.append_turn(MemoryScope(session_id="s", user_id=None), "user", "x")
        reader = sqlite3.connect(path)
        self.addCleanup(reader.close)
        reader.execute("BEGIN")
        reader.execute("SELECT * FROM messages").fetchall()
        with self.assertRaises(sqlite3.OperationalError):
            memory.forget_session("s")

    def test_a_chat_that_works_is_not_deleted(self) -> None:
        store = self.store()
        session = store.create()
        session.submit("wait")
        with self.assertRaises(SessionBusy):
            store.delete(session.session_id)
        session.interrupt()
        _wait_until_idle(session)
        self.assertTrue(store.delete(session.session_id))

    def test_names_that_are_no_chat_ids_reach_no_file(self) -> None:
        for name in (
            "..",
            "../logs",
            "",
            "ses_",
            "ses_00000000000g",
            "ses_000000000000/..",
        ):
            with self.subTest(name):
                self.assertIsNone(self.chats.find(name))
                with self.assertRaises(ValueError):
                    self.chats.chat(name)

    def test_a_linked_folder_is_not_a_chat(self) -> None:
        session = self.talk(self.store())
        link = self.chats.folder / "ses_000000000000"
        os.symlink(self.chats.folder / session.session_id, link)
        self.assertIsNone(self.chats.find(link.name))

    def test_titles_are_one_clean_line(self) -> None:
        self.assertEqual(clean_title(" a\n\tb\x1b[1m\u202e "), "a b[1m")
        self.assertEqual(len(clean_title("x" * 500)), 80)
        self.assertNotIn("a1B2", clean_title(KEY))
        self.assertNotIn("a1B2", clean_title(KEY[:3] + "\u200b" + KEY[3:]))

    def test_the_command_lists_renames_and_deletes(self) -> None:
        chat_id = self.talk(self.store(), "hello there").session_id
        run = CliRunner().invoke
        with mock.patch.object(
            chats_command, "default_chat_folder", lambda: self.chats
        ):
            command = chats_command.chats_command
            self.assertIn("hello there", run(command, ["list"]).output)
            self.assertEqual(run(command, ["rename", chat_id, "Other"]).exit_code, 0)
            self.assertIn("Other", run(command, ["list"]).output)
            self.assertEqual(
                run(command, ["delete", chat_id], input="n\n").exit_code, 1
            )
            self.assertEqual(run(command, ["delete", chat_id, "--yes"]).exit_code, 0)
            self.assertIn("no saved chats", run(command, ["list"]).output)
            self.assertEqual(run(command, ["rename", chat_id, "x"]).exit_code, 1)

    def test_saving_can_be_turned_off(self) -> None:
        with mock.patch.dict(os.environ, {"SOPHON_SAVE_CHATS": "0"}):
            self.assertIsNone(default_chat_folder())


class DamagedFileTests(_Case):
    def record(self, seq: int, kind: str, span: str | None = None, **data) -> dict:
        return {"seq": seq, "type": kind, "ts": "t", "session_id": "s", "span_id": span,
                "parent_span_id": None, "data": data}  # fmt: skip

    def test_a_turn_that_was_cut_off_is_ended(self) -> None:
        records = [
            self.record(1, "turn.start", "t"),
            self.record(
                2, "tool.start", "c", name="shell_exec", arguments={"command": "make"}
            ),
            self.record(3, "approval.request", "c", request_id="a"),
        ]
        ends = missing_ends(records)
        self.assertEqual(
            [(r["seq"], r["type"], r["span_id"]) for r in ends],
            [
                (4, "approval.decision", "c"),
                (5, "tool.call", "c"),
                (6, "run.end", None),
                (7, "turn.end", "t"),
            ],
        )
        self.assertEqual(ends[1]["data"]["arguments"], {"command": "make"})
        self.assertEqual(missing_ends(records + ends), [])
        told = records[:1] + [self.record(2, "run.end", status="completed")]
        self.assertEqual([r["type"] for r in missing_ends(told)], ["turn.end"])
        # The start of a very long turn is older than the records that were read.
        self.assertEqual(
            [r["type"] for r in missing_ends(records[1:])],
            ["approval.decision", "tool.call", "run.end"],
        )

    def test_a_crash_in_a_turn_and_in_a_line_loses_only_that(self) -> None:
        session = self.talk(self.store())
        file = self.chats.folder / session.session_id / "records.jsonl"
        with open(file, "a", encoding="utf-8") as out:
            out.write(
                json.dumps(self.record(9, "turn.start", "t")) + '\n{"seq": 10, "ty'
            )
        store = self.store()
        again = store.get(session.session_id)
        self.assertEqual(
            [r["type"] for r in again.bus.read_after(9)[0]], ["run.end", "turn.end"]
        )
        self.talk(store, "more", again)
        store.close()
        records, cut = self.chats.chat(session.session_id).records()
        self.assertFalse(cut)
        whole = ["turn.start", "model.response", "run.end", "turn.end"]
        self.assertEqual(
            [r["type"] for r in records],
            [*whole, "turn.start", "run.end", "turn.end", *whole],
        )

    def test_a_long_chat_says_that_its_start_is_missing(self) -> None:
        session = self.talk(self.store())
        file = self.chats.folder / session.session_id / "records.jsonl"
        lines = (
            json.dumps(self.record(n, "chat.note", text="x")) for n in range(1, 4101)
        )
        file.write_text("\n".join(lines) + "\n")
        bus = self.store().get(session.session_id).bus
        self.assertEqual(bus.read_after(0)[1], 101)

    def test_random_files_never_raise(self) -> None:
        session = self.talk(self.store())
        folder = self.chats.folder / session.session_id
        good = {path.name: path.read_bytes() for path in folder.iterdir()}
        values = [
            None,
            True,
            -1,
            1e999,
            2**70,
            "\ud800",
            [],
            {},
            "x",
            [[]],
            {"type": 1},
            {"role": "user"},
        ]
        rng = random.Random(4)
        for index in range(3400):
            for name, data in good.items():
                kind = rng.randrange(4)
                if kind == 0:
                    data = bytearray(data)
                    for _ in range(rng.randint(1, 6)):
                        data[rng.randrange(len(data))] = rng.randrange(256)
                elif kind == 1:
                    data = data[: rng.randrange(len(data))]
                elif kind == 2:
                    data = json.dumps(rng.choice(values)).encode()
                else:
                    line = json.loads(data.splitlines()[0])
                    target = line if isinstance(line, dict) else line[0]
                    target[rng.choice(list(target))] = rng.choice(values)
                    data = json.dumps(line).encode() + b"\n" + data
                (folder / name).write_bytes(bytes(data))
            chat = self.chats.chat(session.session_id)
            with self.subTest(index):
                list(self.chats.all())
                records, cut = chat.records()
                bus = EventBus(restored=records + missing_ends(records), cut=cut)
                json.dumps(
                    bus.read_after(0)[0], allow_nan=False, ensure_ascii=False
                ).encode()
                json.dumps(chat.messages(), ensure_ascii=False).encode()

    def test_deep_nesting_and_huge_numbers_are_left_out(self) -> None:
        session = self.talk(self.store())
        folder = self.chats.folder / session.session_id
        for text in ("[" * 200_000, '{"seq":' + "9" * 6000 + "}", '{"a":' * 90_000):
            for name in ("meta.json", "messages.json", "records.jsonl"):
                (folder / name).write_text(text)
            chat = self.chats.chat(session.session_id)
            self.assertEqual(
                (chat.meta(), chat.messages(), chat.records()), (None, [], ([], False))
            )


class EngineHistoryTests(unittest.TestCase):
    def test_the_system_text_is_the_new_one(self) -> None:
        state = SimpleNamespace(messages=[{"role": "system", "content": "new rules"}])
        engine = ChatSessionEngine(state)
        engine.restore([{"role": "user", "content": "hi"}])
        self.assertEqual([m["content"] for m in state.messages], ["new rules", "hi"])
        self.assertEqual(engine.history(), [{"role": "user", "content": "hi"}])

    def test_a_chat_that_was_only_looked_at_adds_no_summary(self) -> None:
        state = SimpleNamespace(messages=[])
        engine = ChatSessionEngine(state)
        engine.restore([{"role": "user", "content": "hi"}])
        with mock.patch("cli.chat.close_chat_session") as close:
            engine.close()
        close.assert_called_once_with(state)
        self.assertEqual(state.messages, [])

    def test_the_memory_keeps_the_turns_under_the_id_of_the_chat(self) -> None:
        for named, expected in ((None, "ses_00000000000a"), ("mine", "mine")):
            with (
                mock.patch(
                    "cli.chat.prepare_chat_session_or_shell",
                    side_effect=lambda params: SimpleNamespace(
                        messages=[], seen=params
                    ),
                ),
                mock.patch("cli.serve.engine.start_with", return_value=""),
            ):
                make = chat_engine_factory(_Params(memory_session=named))
                engine = make(EventBus(chat_id="ses_00000000000a"), mock.Mock())
            self.assertEqual(engine._state.seen.memory_session, expected)


if __name__ == "__main__":
    unittest.main()
