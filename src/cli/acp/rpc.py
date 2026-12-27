"""JSON-RPC 2.0 over stdin and stdout, one message per line, as the Agent Client Protocol asks.

Only this module writes to the client. Everything else that prints, also a command that the model
runs, gets stderr as its stdout, so it cannot break the message stream.
"""

from __future__ import annotations

import json
import os
import sys
import threading
from collections.abc import Callable
from typing import Any, BinaryIO

PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
NOT_FOUND = -32002

MAX_LINE_BYTES = 32 * 1024 * 1024


class RpcError(Exception):
    """An error answer to one request. The text is shown to the user."""

    def __init__(self, code: int, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


def claim_stdio() -> tuple[BinaryIO, BinaryIO]:
    """Take stdin and stdout for the protocol. What the process prints from now on goes to stderr,
    and nothing else can read the client's messages."""
    sys.stdout.flush()
    reader = os.fdopen(os.dup(0), "rb")
    writer = os.fdopen(os.dup(1), "wb")
    nothing = os.open(os.devnull, os.O_RDONLY)
    os.dup2(nothing, 0)
    os.close(nothing)
    os.dup2(2, 1)
    return reader, writer


class Connection:
    """Both directions of the stream. Sending is thread-safe; run() reads until the client leaves."""

    def __init__(self, reader: BinaryIO, writer: BinaryIO) -> None:
        self._reader = reader
        self._writer = writer
        self._sending = threading.Lock()
        self._waiting: dict[str, Callable[[Any], None]] = {}
        self._count = 0

    def run(
        self,
        on_request: Callable[[Any, str, dict[str, Any]], None],
        on_notification: Callable[[str, dict[str, Any]], None],
    ) -> None:
        """Hand over each message, in order, on this thread. The handlers must not block."""
        while True:
            line = self._reader.readline(MAX_LINE_BYTES)
            if not line:
                return
            if len(line) == MAX_LINE_BYTES and not line.endswith(b"\n"):
                while line and not line.endswith(b"\n"):
                    line = self._reader.readline(MAX_LINE_BYTES)
                self.fail(None, PARSE_ERROR, "the message is too long")
                continue
            if line.strip():
                self._receive(line, on_request, on_notification)

    def _receive(
        self,
        line: bytes,
        on_request: Callable[[Any, str, dict[str, Any]], None],
        on_notification: Callable[[str, dict[str, Any]], None],
    ) -> None:
        try:
            message = json.loads(line)
        except (ValueError, RecursionError):
            self.fail(None, PARSE_ERROR, "the message is not JSON")
            return
        if not isinstance(message, dict):
            self.fail(None, INVALID_REQUEST, "a message must be one JSON object")
            return
        method, message_id = message.get("method"), message.get("id")
        if not isinstance(message_id, (str, int, type(None))) or isinstance(
            message_id, bool
        ):
            self.fail(None, INVALID_REQUEST, "id must be a string or a whole number")
            return
        if method is None and ("result" in message or "error" in message):
            answer = self._take(message_id)
            if answer is not None:
                answer(message.get("result"))
            return
        params = message.get("params")
        params = {} if params is None else params
        if not isinstance(method, str) or not isinstance(params, dict):
            self.fail(message_id, INVALID_REQUEST, "method or params is missing")
        elif "id" in message:
            on_request(message_id, method, params)
        else:
            on_notification(method, params)

    def _take(self, message_id: Any) -> Callable[[Any], None] | None:
        with self._sending:
            return self._waiting.pop(message_id, None)

    def request(
        self, method: str, params: dict[str, Any], on_result: Callable[[Any], None]
    ) -> None:
        """Ask the client. on_result gets its result on the reading thread, or None for an error."""
        with self._sending:
            self._count += 1
            message_id = f"sophon-{self._count}"
            self._waiting[message_id] = on_result
        self._send({"id": message_id, "method": method, "params": params})

    def notify(self, method: str, params: dict[str, Any]) -> None:
        self._send({"method": method, "params": params})

    def reply(self, message_id: Any, result: dict[str, Any]) -> None:
        self._send({"id": message_id, "result": result})

    def fail(self, message_id: Any, code: int, message: str) -> None:
        self._send({"id": message_id, "error": {"code": code, "message": message}})

    def _send(self, message: dict[str, Any]) -> None:
        # Plain ASCII: half characters and odd line separators cannot break the line.
        line = json.dumps({"jsonrpc": "2.0", **message}, separators=(",", ":"))
        with self._sending:
            try:
                self._writer.write(line.encode("ascii") + b"\n")
                self._writer.flush()
            except (OSError, ValueError):
                pass  # the client is gone; run() ends at the end of its input
