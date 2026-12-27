"""The serve session store: limits, one turn at a time, failures logged, approvals by session."""

from __future__ import annotations

import sys
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.serve.sessions import SessionBusy, SessionLimit, SessionStore


class _Engine:
    def __init__(self, bus, approvals, behaviour: str) -> None:
        self.bus = bus
        self.approvals = approvals
        self.behaviour = behaviour
        self.finished = threading.Event()
        self.closed = False

    def begin_turn(self) -> None:
        self.finished.clear()

    def run_turn(self, text: str) -> None:
        try:
            if self.behaviour == "raise":
                raise RuntimeError("model exploded")
            if self.behaviour == "block":
                self.finished.wait(5.0)
        finally:
            self.finished.set()

    def interrupt(self) -> None:
        self.finished.set()

    def facts(self) -> dict:
        return {"model": "fake"}

    def close(self) -> None:
        self.closed = True


def _store(behaviour: str, **kwargs) -> SessionStore:
    return SessionStore(
        lambda bus, approvals: _Engine(bus, approvals, behaviour),
        approval_timeout_s=kwargs.pop("approval_timeout_s", 1.0),
        **kwargs,
    )


def _wait_for(predicate, timeout: float = 3.0) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.01)
    raise AssertionError("condition not met in time")


class SessionStoreTests(unittest.TestCase):
    def test_a_session_is_created_with_its_own_bus_and_approvals(self) -> None:
        store = _store("ok")
        first, second = store.create(), store.create()
        self.assertNotEqual(first.session_id, second.session_id)
        self.assertIsNot(first.bus, second.bus)
        self.assertIsNot(first.approvals, second.approvals)
        self.assertEqual(first.title, "Session 1")
        self.assertEqual(store.get(second.session_id), second)

    def test_limit_is_enforced(self) -> None:
        store = _store("ok", max_sessions=1)
        store.create()
        with self.assertRaises(SessionLimit):
            store.create()

    def test_one_turn_at_a_time(self) -> None:
        store = _store("block")
        session = store.create()
        self.assertEqual(session.submit("first"), 1)
        self.assertTrue(session.running)
        with self.assertRaises(SessionBusy):
            session.submit("second")
        session.interrupt()
        _wait_for(lambda: not session.running)
        self.assertEqual(session.submit("third"), 2)
        session.interrupt()
        _wait_for(lambda: not session.running)

    def test_a_failing_turn_is_logged_and_the_session_is_free_again(self) -> None:
        store = _store("raise")
        session = store.create()
        session.submit("boom")
        _wait_for(lambda: not session.running)
        self.assertEqual(session.turns, 1)

    def test_approval_is_answered_in_the_session_that_holds_it(self) -> None:
        store = _store("ok")
        owner, other = store.create(), store.create()
        pending = owner.approvals.open(SimpleNamespace(persist_offered=False, summary="ls"))
        self.assertFalse(store.answer_approval("apr_unknown000000", "once"))
        self.assertTrue(store.answer_approval(pending.request_id, "once"))
        self.assertEqual(other.approvals.pending_ids(), [])
        self.assertEqual(owner.approvals.wait(pending), ("once", "ui"))

    def test_snapshot_carries_facts_and_latest_records(self) -> None:
        store = _store("ok")
        session = store.create("notes")
        session.bus.publish(
            {"seq": 1, "type": "run.end", "data": {"status": "completed"}}
        )
        snap = session.snapshot()
        self.assertEqual(snap["session"]["title"], "notes")
        self.assertEqual(snap["facts"], {"model": "fake"})
        self.assertEqual(snap["latest"]["run.end"]["data"], {"status": "completed"})
        self.assertIsNone(snap["latest"]["turn.usage"])
        self.assertEqual(snap["last_seq"], 1)

    def test_close_closes_every_engine(self) -> None:
        store = _store("ok")
        engines = [store.get(store.create().session_id).engine for _ in range(2)]
        store.close()
        self.assertTrue(all(engine.closed for engine in engines))

    def test_approval_timeout_must_be_positive(self) -> None:
        with self.assertRaises(ValueError):
            _store("ok", approval_timeout_s=0)


if __name__ == "__main__":
    unittest.main()
