"""Listeners on the event log: every record reaches them in seq order, with no file written."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.chat_events import attach_chat_events, event_listeners
from cli.host.event_log import EventLog


class _FakeState:
    params = None
    harness = None


class ListenerTests(unittest.TestCase):
    def test_listener_gets_each_record_in_seq_order(self) -> None:
        seen: list[dict] = []
        log = EventLog(None, "sess")
        log.add_listener(seen.append)
        log.emit("turn.start", span_id="a")
        log.emit("turn.end", span_id="a", data={"outcome": "ok"})
        self.assertEqual([record["seq"] for record in seen], [1, 2])
        self.assertEqual(seen[1]["type"], "turn.end")
        self.assertEqual(seen[1]["data"], {"outcome": "ok"})

    def test_log_with_only_a_listener_is_not_closed(self) -> None:
        log = EventLog(None, "sess")
        self.assertTrue(log.closed)
        log.add_listener(lambda record: None)
        self.assertFalse(log.closed)

    def test_close_drops_listeners(self) -> None:
        seen: list[dict] = []
        log = EventLog(None, "sess")
        log.add_listener(seen.append)
        log.close()
        log.emit("turn.start", span_id="a")
        self.assertEqual(seen, [])

    def test_records_keep_order_across_emits(self) -> None:
        seen: list[int] = []

        def listener(record: dict) -> None:
            seen.append(record["seq"])

        log = EventLog(None, "sess")
        log.add_listener(listener)
        for _ in range(3):
            log.emit("tool.start", span_id="t")
        self.assertEqual(seen, [1, 2, 3])

    def test_attach_uses_listeners_from_the_context_without_a_file(self) -> None:
        seen: list[dict] = []
        previous = os.environ.get("SOPHON_EVENT_LOG")
        os.environ["SOPHON_EVENT_LOG"] = "0"
        try:
            with event_listeners(seen.append):
                events = attach_chat_events(_FakeState(), Path.cwd())
            self.assertIsNotNone(events)
            self.assertEqual(seen[0]["type"], "session.start")
            outside = attach_chat_events(_FakeState(), Path.cwd())
            self.assertIsNone(outside)
        finally:
            if previous is None:
                os.environ.pop("SOPHON_EVENT_LOG", None)
            else:
                os.environ["SOPHON_EVENT_LOG"] = previous


if __name__ == "__main__":
    unittest.main()
