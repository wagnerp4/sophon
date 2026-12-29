"""The socket layer of sophon serve: a loopback HTTP server that hands each request to ServeApp.

Stdlib only (http.server). Each request is one connection (HTTP/1.0), so a stream ends when its
response does. Replies carry a strict content security policy and no CORS headers.
"""

from __future__ import annotations

import json
import sys
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import parse_qs, urlsplit

from cli.serve.app import EventStream, Reply, ServeApp, json_reply
from cli.serve.security import RequestRefused

LOOPBACK_ADDRESS = "127.0.0.1"
PING_INTERVAL_S = 15.0
# No inline script or style, and nothing from another origin: the page is one file set.
CONTENT_SECURITY_POLICY = (
    "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
    "connect-src 'self'; base-uri 'none'; form-action 'none'; frame-ancestors 'none'"
)
SECURITY_HEADERS = (
    ("Content-Security-Policy", CONTENT_SECURITY_POLICY),
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "no-referrer"),
    ("X-Frame-Options", "DENY"),
    ("Cache-Control", "no-store"),
)


class ServeHTTPServer(ThreadingHTTPServer):
    """Listens on 127.0.0.1 only. app is set once the bound port is known."""

    daemon_threads = True
    # The page asks for all its files at once. With the default of 5 waiting connections one was
    # turned away now and then, and the page stayed dead.
    request_queue_size = 128
    allow_reuse_address = False

    def __init__(self, requested_port: int) -> None:
        super().__init__((LOOPBACK_ADDRESS, requested_port), _Handler)
        self.app: ServeApp | None = None

    @property
    def port(self) -> int:
        return int(self.server_address[1])


class _Handler(BaseHTTPRequestHandler):
    server_version = "sophon-serve"
    sys_version = ""
    # A client that stalls mid-request cannot hold a thread forever.
    timeout = 30

    def log_message(self, format: str, *args: Any) -> None:
        return  # the access log would print session ids and paths; errors are logged elsewhere

    def do_GET(self) -> None:
        self._route("GET")

    def do_HEAD(self) -> None:
        self._route("HEAD")

    def do_POST(self) -> None:
        self._route("POST")

    def do_PUT(self) -> None:
        self._route("PUT")

    def do_DELETE(self) -> None:
        self._route("DELETE")

    def _route(self, method: str) -> None:
        app = self.server.app  # type: ignore[attr-defined]
        try:
            parts = urlsplit(self.path)
            result = app.handle(
                method, parts.path, parse_qs(parts.query), self.headers, self.rfile
            )
        except RequestRefused as exc:
            result = json_reply(exc.status, {"error": exc.message})
        except Exception:  # noqa: BLE001 - a request boundary: the error is logged, the server lives
            print(f"(serve: request failed)\n{traceback.format_exc()}", file=sys.stderr)
            result = json_reply(500, {"error": "internal error; see the terminal"})
        if isinstance(result, EventStream):
            self._stream(app, result)
        else:
            self._send(result)

    def _send(self, reply: Reply) -> None:
        self.send_response(reply.status)
        self.send_header("Content-Type", reply.content_type)
        self.send_header("Content-Length", str(len(reply.body)))
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(reply.body)

    def _stream(self, app: ServeApp, stream: EventStream) -> None:
        session = app.store.get(stream.session_id)
        if session is None:
            self._send(json_reply(404, {"error": "no such session"}))
            return
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        for name, value in SECURITY_HEADERS:
            self.send_header(name, value)
        self.end_headers()
        bus = session.bus
        after = stream.after
        live_seen = 0
        try:
            while True:
                records, lost_from = bus.read_after(after)
                if lost_from is not None:
                    # Records were dropped from the buffer: the client should resync from a snapshot.
                    self._frame("gap", {"after": after, "oldest_held": lost_from}, None)
                for record in records:
                    self._frame(str(record["type"]), record, int(record["seq"]))
                    after = int(record["seq"])
                live_seen, updates = bus.read_live(live_seen, after)
                for update in updates:
                    # No id: a client that reconnects resumes after the last record.
                    self._frame(str(update["type"]), update, None)
                if not records and not updates and lost_from is None:
                    if bus.closed:
                        break
                    if not bus.wait_after(after, PING_INTERVAL_S, live_seen):
                        self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except OSError:
            return  # the client went away; nothing else to do for this stream

    def _frame(self, event: str, payload: dict[str, Any], event_id: int | None) -> None:
        lines = [] if event_id is None else [f"id: {event_id}"]
        lines.append(f"event: {event}")
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
        lines.append(f"data: {data}")
        self.wfile.write(("\n".join(lines) + "\n\n").encode("utf-8"))
