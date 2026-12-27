from __future__ import annotations

import datetime as _dt
import json
import math
import os
import re
import sys
import threading
import uuid
from collections.abc import Callable
from pathlib import Path
from typing import Any, TextIO

# Bump when a field is renamed, removed or changes meaning. Adding fields keeps the version.
SCHEMA_VERSION = 3
# Per string value in an event. Longer text keeps its head and says how much was cut.
MAX_TEXT_CHARS = 16_000
REDACTED = "[redacted]"
_MAX_DEPTH = 24
_OFF_VALUES = frozenset({"0", "false", "no", "off"})
_ON_VALUES = frozenset({"", "1", "true", "yes", "on"})
_SECRET_KEY_PARTS = (
    "api_key",
    "apikey",
    "password",
    "passwd",
    "secret",
    "authorization",
    "cookie",
    "credential",
    "private_key",
)
_BEARER = re.compile(r"(?i)\bbearer\s+[A-Za-z0-9._~+/=-]+")


def new_span_id() -> str:
    """A random id for one span (run, turn, model call, tool call or compaction)."""
    return uuid.uuid4().hex[:16]


def is_secret_key(key: str) -> bool:
    """True for names such as api_key or access_token; token counts stay visible."""
    lowered = key.lower()
    if lowered.endswith("tokens"):
        return False
    if lowered == "token" or lowered.endswith(("_token", "-token")):
        return True
    return any(part in lowered for part in _SECRET_KEY_PARTS)


def redact_text(text: str) -> str:
    """Mask key-shaped strings and bearer credentials in free text."""
    from cli.key_prompt import redact_secrets

    return _BEARER.sub("Bearer " + REDACTED, redact_secrets(text))


def redact_value(value: Any, *, depth: int = 0) -> Any:
    """A JSON-ready copy of value with secrets masked and long strings capped."""
    if depth > _MAX_DEPTH:
        return REDACTED
    if isinstance(value, dict):
        out: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            out[name] = (
                REDACTED if is_secret_key(name) else redact_value(item, depth=depth + 1)
            )
        return out
    if isinstance(value, (list, tuple, set)):
        return [redact_value(item, depth=depth + 1) for item in value]
    if isinstance(value, str):
        return capped_text(value)["text"]
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if value is None or isinstance(value, (bool, int, float)):
        return value
    return capped_text(str(value))["text"]


def capped_text(text: str, limit: int = MAX_TEXT_CHARS) -> dict[str, Any]:
    """Redacted text up to limit characters, with a marker and flags when cut."""
    raw_len = len(text)
    clean = redact_text(text)
    if len(clean) <= limit:
        return {"text": clean, "truncated": False, "chars": raw_len}
    omitted = len(clean) - limit
    marker = f"\n[truncated: {omitted} chars omitted]"
    return {"text": clean[:limit] + marker, "truncated": True, "chars": raw_len}


def event_log_path_from_env(session_id: str) -> Path | None:
    """SOPHON_EVENT_LOG: 0/off disables; 1/on or unset writes one file per session; any other value is the file."""
    raw = os.environ.get("SOPHON_EVENT_LOG", "1").strip()
    lowered = raw.lower()
    if lowered in _OFF_VALUES:
        return None
    if lowered in _ON_VALUES:
        from utils.device.env_bootstrap import sophon_chat_logs_dir

        return sophon_chat_logs_dir() / f"events-{session_id}.jsonl"
    return Path(raw).expanduser()


def request_capture_enabled() -> bool:
    """SOPHON_EVENT_REQUESTS: on to record the full request of every model call. Off by default."""
    raw = os.environ.get("SOPHON_EVENT_REQUESTS", "0").strip().lower()
    return raw in {"1", "true", "yes", "on"}


class EventLog:
    """Appends one JSON object per line to a file and/or a stream, flushing each line.

    path None with a mirror writes to the stream only (a headless run that prints its events).
    """

    def __init__(
        self, path: Path | None, session_id: str, *, mirror: TextIO | None = None
    ) -> None:
        self.path = path.expanduser().resolve() if path is not None else None
        self.session_id = session_id
        self._file: TextIO | None = None
        if self.path is not None:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            # Held open for the session; closed by close(), not by a with-block.
            self._file = open(self.path, "a", encoding="utf-8")  # noqa: SIM115
        self._mirror: TextIO | None = mirror
        # Each listener gets every record, in seq order, as a dict. The browser server uses one.
        self._listeners: list[Callable[[dict[str, Any]], None]] = []
        # Gets updates that are not records: see emit_live.
        self._live_listener: Callable[[dict[str, Any]], None] | None = None
        self._lock = threading.Lock()
        self._seq = 0

    def add_listener(self, listener: Callable[[dict[str, Any]], None]) -> None:
        """Also hand each record to listener, which must be quick: it runs under the log's lock."""
        with self._lock:
            self._listeners.append(listener)

    def set_live_listener(self, listener: Callable[[dict[str, Any]], None]) -> None:
        """Hand updates about work in progress to listener. Without one nobody makes them."""
        self._live_listener = listener

    @property
    def has_live_listener(self) -> bool:
        return self._live_listener is not None

    def emit_live(
        self, event_type: str, *, span_id: str, parent_span_id: str | None, data: dict[str, Any]
    ) -> None:
        """An update that the next one, or the span's own record, replaces. It has no sequence number
        and is not written to the log. The caller masks secrets."""
        listener = self._live_listener
        if listener is not None:
            listener(
                {
                    "type": event_type,
                    "span_id": span_id,
                    "parent_span_id": parent_span_id,
                    "data": data,
                }
            )

    @property
    def closed(self) -> bool:
        return self._file is None and self._mirror is None and not self._listeners

    def emit(
        self,
        event_type: str,
        *,
        span_id: str | None = None,
        parent_span_id: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> None:
        """Write one event. A write error turns the log off and says so on stderr; the chat goes on."""
        with self._lock:
            if self.closed:
                return
            self._seq += 1
            record = {
                "schema": SCHEMA_VERSION,
                "seq": self._seq,
                "ts": _dt.datetime.now(_dt.UTC).isoformat(timespec="milliseconds"),
                "session_id": self.session_id,
                "type": event_type,
                "span_id": span_id,
                "parent_span_id": parent_span_id,
                "data": redact_value(data or {}),
            }
            line = json.dumps(
                record, ensure_ascii=False, separators=(",", ":"), allow_nan=False
            )
            if self._file is not None:
                try:
                    self._file.write(line + "\n")
                    self._file.flush()
                except OSError as exc:
                    print(f"(event log disabled: {exc})", file=sys.stderr)
                    self._file.close()
                    self._file = None
            if self._mirror is not None:
                try:
                    self._mirror.write(line + "\n")
                    self._mirror.flush()
                except OSError as exc:
                    print(f"(event stream disabled: {exc})", file=sys.stderr)
                    self._mirror = None
            for listener in self._listeners:
                listener(record)

    def close(self) -> None:
        with self._lock:
            if self._file is not None:
                self._file.close()
                self._file = None
            # The mirror is the caller's stream: it is flushed, never closed here.
            self._mirror = None
            self._listeners = []
            self._live_listener = None


def read_events(path: Path) -> list[dict[str, Any]]:
    """Parse a log. A torn last line (crash mid-write) is dropped; a bad line elsewhere raises."""
    raw = Path(path).read_text(encoding="utf-8")
    lines = raw.split("\n")
    events: list[dict[str, Any]] = []
    for index, line in enumerate(lines):
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except json.JSONDecodeError as exc:
            if index == len(lines) - 1:
                break
            raise ValueError(f"{path}: line {index + 1} is not JSON: {exc}") from exc
        if not isinstance(item, dict):
            raise ValueError(f"{path}: line {index + 1} is not a JSON object")  # noqa: TRY004
        events.append(item)
    return events
