"""The serve event buffer: order, resume from a sequence number, dropped records, and waits."""

from __future__ import annotations

import sys
import threading
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.serve.bus import EventBus


def _record(seq: int, event_type: str = "turn.start", **data: object) -> dict:
    return {"seq": seq, "type": event_type, "data": data}


class EventBusTests(unittest.TestCase):
    def test_reads_after_a_sequence_number_in_order(self) -> None:
        bus = EventBus()
        for seq in (1, 2, 3):
            bus.publish(_record(seq))
        records, lost = bus.read_after(0)
        self.assertEqual([r["seq"] for r in records], [1, 2, 3])
        self.assertIsNone(lost)
        records, lost = bus.read_after(2)
        self.assertEqual([r["seq"] for r in records], [3])
        self.assertIsNone(lost)

    def test_reports_dropped_records_when_the_buffer_has_moved_on(self) -> None:
        bus = EventBus(capacity=2)
        for seq in range(1, 5):
            bus.publish(_record(seq))
        records, lost = bus.read_after(1)
        self.assertEqual([r["seq"] for r in records], [3, 4])
        self.assertEqual(lost, 3)

    def test_wait_returns_when_a_record_arrives(self) -> None:
        bus = EventBus()
        bus.publish(_record(1))
        self.assertFalse(bus.wait_after(1, timeout=0.01))

        def later() -> None:
            bus.publish(_record(2))

        threading.Timer(0.02, later).start()
        self.assertTrue(bus.wait_after(1, timeout=2.0))

    def test_close_wakes_waiters_and_drops_later_records(self) -> None:
        bus = EventBus()
        bus.close()
        bus.publish(_record(1))
        self.assertEqual(bus.read_after(0)[0], [])
        self.assertFalse(bus.wait_after(0, timeout=0.01))

    def test_keeps_the_latest_record_of_the_snapshot_types(self) -> None:
        bus = EventBus()
        bus.publish(_record(1, "turn.usage", tokens=10))
        bus.publish(_record(2, "run.end", status="completed"))
        bus.publish(_record(3, "turn.usage", tokens=25))
        self.assertEqual(bus.latest("turn.usage")["data"], {"tokens": 25})
        self.assertEqual(bus.latest("run.end")["data"], {"status": "completed"})
        self.assertIsNone(bus.latest("context.sections"))

    def test_rejects_an_empty_capacity(self) -> None:
        with self.assertRaises(ValueError):
            EventBus(capacity=0)


if __name__ == "__main__":
    unittest.main()
