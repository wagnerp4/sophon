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
        # The newest update of a reply in progress, and how many there were. Not a record.
        self._live: dict[str, Any] | None = None
        self._live_count = 0
        self._live_after = 0  # the newest record when it came: a reader gets that one first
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
            ends = event_type == "model.response" and self._live is not None
            if ends and record.get("span_id") == self._live.get("span_id"):
                self._live = None  # the record replaces it
            if event_type in LATEST_TYPES:
                self._latest[event_type] = record
            self._cond.notify_all()

    def publish_live(self, update: dict[str, Any]) -> None:
        """Replace the update of the reply in progress. Only the newest is kept."""
        with self._cond:
            if self._closed:
                return
            self._live = update
            self._live_count += 1
            self._live_after = self._last_seq
            self._cond.notify_all()

    def read_live(self, seen: int, after: int) -> tuple[int, dict[str, Any] | None]:
        """The newest update and its number, or None for it when it is gone or its number is seen.

        after is the last record the reader has. An update that came after a later one is held
        back until then: that record may say which reply, or whose, the update belongs to.
        """
        with self._cond:
            if self._live is not None and self._live_after > after:
                return seen, None
            return self._live_count, self._live if self._live_count != seen else None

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
