"""The event buffer behind one session's stream: recent records, resumable by sequence number.

The engine's event log hands every record to publish(). A stream reads what came after the
sequence number it last sent, and waits when there is nothing new. The buffer is bounded; when a
reader asks for records that were already dropped, read_after() says where the buffer starts, so
the reader can resynchronise from a snapshot instead of silently skipping events.
"""

from __future__ import annotations

import threading
from collections import deque
from typing import Any

# Kept as the latest record of their type, so a snapshot can show them without a replay.
LATEST_TYPES = frozenset({"context.sections", "turn.usage", "run.end"})


class EventBus:
    """Thread-safe buffer of event records, each a dict with an integer seq."""

    def __init__(self, capacity: int = 4000) -> None:
        if capacity < 1:
            raise ValueError("capacity must be at least 1")
        self._records: deque[dict[str, Any]] = deque(maxlen=capacity)
        self._latest: dict[str, dict[str, Any]] = {}
        self._last_seq = 0
        # The newest update of each reply or command in progress, by span: its number, the newest
        # record when it came (a reader gets that one first), and the update. Not records.
        self._live: dict[Any, tuple[int, int, dict[str, Any]]] = {}
        self._live_count = 0
        self._closed = False
        self._cond = threading.Condition()

    def publish(self, record: dict[str, Any]) -> None:
        """Add one record. Records arrive in seq order from one EventLog."""
        with self._cond:
            if self._closed:
                return
            self._records.append(record)
            self._last_seq = max(self._last_seq, int(record["seq"]))
            event_type = str(record.get("type", ""))
            if event_type in ("model.response", "tool.call"):
                self._live.pop(record.get("span_id"), None)  # the record replaces it
            elif event_type == "turn.end":
                self._live.clear()  # also what a failed turn never gave a record
            if event_type in LATEST_TYPES:
                self._latest[event_type] = record
            self._cond.notify_all()

    def publish_live(self, update: dict[str, Any]) -> None:
        """Replace the update of the same reply or command. Only the newest is kept."""
        with self._cond:
            if self._closed:
                return
            self._live_count += 1
            # Taken out first, so the updates stay in the order of their numbers.
            self._live.pop(update.get("span_id"), None)
            self._live[update.get("span_id")] = self._live_count, self._last_seq, update
            self._cond.notify_all()

    def read_live(self, seen: int, after: int) -> tuple[int, list[dict[str, Any]]]:
        """The updates with a number above seen, oldest first, and the number to pass next time.

        after is the last record the reader has. An update that came after a later one is held
        back until then: that record may say which reply, or whose, the update belongs to.
        """
        updates = []
        with self._cond:
            for number, came_after, update in self._live.values():
                if came_after > after:
                    return seen, updates
                if number > seen:
                    seen = number
                    updates.append(update)
            return self._live_count, updates

    def read_after(self, after: int) -> tuple[list[dict[str, Any]], int | None]:
        """Records with seq above after, and the oldest seq still held when some were dropped.

        The second item is None when nothing between after and the newest record was lost.
        """
        with self._cond:
            oldest = int(self._records[0]["seq"]) if self._records else None
            lost_from = oldest if oldest is not None and oldest > after + 1 else None
            records = [record for record in self._records if int(record["seq"]) > after]
        return records, lost_from

    def wait_after(self, after: int, timeout: float, live: int | None = None) -> bool:
        """Block until a record above after exists, the bus closes, or timeout passes. With live, an
        update with another number than that one also ends the wait."""
        with self._cond:
            if not self._news(after, live) and not self._closed:
                self._cond.wait(timeout)
            return self._news(after, live)

    def _news(self, after: int, live: int | None) -> bool:
        return self._last_seq > after or (live is not None and self._live_count != live)

    def latest(self, event_type: str) -> dict[str, Any] | None:
        """The most recent record of a type in LATEST_TYPES, or None."""
        with self._cond:
            return self._latest.get(event_type)

    def close(self) -> None:
        """No more records. Waiting readers wake and find nothing new."""
        with self._cond:
            self._closed = True
            self._cond.notify_all()

    @property
    def closed(self) -> bool:
        with self._cond:
            return self._closed

    @property
    def last_seq(self) -> int:
        with self._cond:
            return self._last_seq
