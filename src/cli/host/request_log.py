"""Opt-in capture of the full request sent to each model call, stored once per distinct item."""

from __future__ import annotations

import hashlib
import json
from typing import Any

from cli.host.event_log import EventLog, new_span_id, redact_value

# Hex digits kept from the sha256 of an item. 128 bits: collisions are not a practical risk here.
_DIGEST_HEX = 32


def digest_of(item: Any) -> str:
    """Stable id of one redacted JSON item (a message or a tool definition)."""
    canonical = json.dumps(
        item, sort_keys=True, ensure_ascii=False, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()[:_DIGEST_HEX]


class RequestCapture:
    """Writes each distinct item once per log; a model request then lists the digests it used.

    A stable prefix (the same system prompt and history across turns) is therefore stored once,
    and each later call costs one digest per message instead of the whole message again.
    """

    def __init__(self, log: EventLog) -> None:
        self._log = log
        self._written: set[str] = set()

    def refs(self, items: list[Any], *, parent_span_id: str) -> list[str]:
        """Digests of items, in order. Items not yet in the log are written under the call first."""
        out: list[str] = []
        for item in items:
            clean = redact_value(item)
            digest = digest_of(clean)
            if digest not in self._written:
                self._written.add(digest)
                self._log.emit(
                    "request.item",
                    span_id=new_span_id(),
                    parent_span_id=parent_span_id,
                    data={"hash": digest, "body": clean},
                )
            out.append(digest)
        return out
