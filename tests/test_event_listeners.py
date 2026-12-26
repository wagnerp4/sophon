"""Session events reach a listener with the log file off: what the inline terminal view needs."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.chat_events import attach_chat_events, event_listeners
from cli.host.event_log import EventLog


class EventListenerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-listener-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_a_listener_gets_every_record_with_the_log_closed(self) -> None:
        seen: list[dict] = []
        log = EventLog(None, "sess")
        log.add_listener(seen.append)
        self.assertFalse(log.closed)
        log.emit("turn.start", span_id="t", parent_span_id="r", data={"a": 1})
        self.assertEqual([r["type"] for r in seen], ["turn.start"])
        self.assertEqual(seen[0]["seq"], 1)

    def test_no_listener_and_no_file_writes_nothing(self) -> None:
        log = EventLog(None, "sess")
        self.assertTrue(log.closed)
        log.emit("turn.start", span_id="t")

    def test_a_session_opened_in_the_block_reaches_its_listener_with_the_log_off(
        self,
    ) -> None:
        seen: list[dict] = []
        with mock.patch.dict(os.environ, {"SOPHON_EVENT_LOG": "0"}):
            self.assertIsNone(attach_chat_events(object(), self.tmp))
            with event_listeners(seen.append):
                events = attach_chat_events(object(), self.tmp)
        self.assertIsNotNone(events)
        self.assertEqual([r["type"] for r in seen], ["session.start"])


if __name__ == "__main__":
    unittest.main()
