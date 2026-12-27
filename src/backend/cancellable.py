"""HTTP reads that a stop request can end.

A model request blocks until the whole reply is there. Inside cancel_scope(event), read_response()
runs the request on its own thread and returns as soon as the event is set, whatever the request is
doing: resolving a name, connecting, in a TLS handshake, or reading. It also closes the socket, so
the server sees the client leave and stops generating. Outside a scope, or with no event, it is a
plain urlopen.
"""

from __future__ import annotations

import http.client
import io
import socket
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar

_POLL_S = 0.05

_cancel: ContextVar[threading.Event | None] = ContextVar(
    "sophon_request_cancel", default=None
)


class RequestCancelled(Exception):
    """The user stopped the turn while a model request was running."""


@contextmanager
def cancel_scope(event: object) -> Iterator[None]:
    """Requests made in this block end when event is set. Anything but an Event changes nothing."""
    token = _cancel.set(event if isinstance(event, threading.Event) else None)
    try:
        yield
    finally:
        _cancel.reset(token)


def read_response(request: urllib.request.Request, *, timeout_s: float) -> bytes:
    """The response body. Raises what urlopen raises, or RequestCancelled after a stop."""
    cancel = _cancel.get()
    if cancel is None:
        with urllib.request.urlopen(request, timeout=timeout_s) as response:
            return response.read()
    if cancel.is_set():
        raise RequestCancelled
    running = _RunningRequest(request, timeout_s)
    try:
        while not running.done.wait(_POLL_S):
            if cancel.is_set():
                raise RequestCancelled
    finally:
        # Also on Ctrl-C, which reaches this thread as KeyboardInterrupt.
        if not running.done.is_set():
            running.abandon()
    if running.error is not None:
        raise running.error
    return running.body


class _RunningRequest:
    """One request on a daemon thread. After abandon() its result is dropped and its socket closed."""

    def __init__(self, request: urllib.request.Request, timeout_s: float) -> None:
        self.done = threading.Event()
        self.body = b""
        self.error: Exception | None = None
        self._abandoned = threading.Event()
        self._sockets: list[socket.socket] = []
        threading.Thread(
            target=self._run,
            args=(request, timeout_s),
            name="sophon-request",
            daemon=True,
        ).start()

    def abandon(self) -> None:
        self._abandoned.set()
        for sock in list(self._sockets):
            _shut(sock)

    def _run(self, request: urllib.request.Request, timeout_s: float) -> None:
        try:
            with self._opener().open(request, timeout=timeout_s) as response:
                self.body = response.read()
        except urllib.error.HTTPError as exc:
            self.error = _with_body_read(exc)
        except Exception as exc:  # noqa: BLE001 - raised again in the thread that waits
            self.error = exc
        finally:
            self.done.set()

    def _connected(self, sock: socket.socket) -> None:
        """Track a new connection. One that is up only after a stop is closed before it is used."""
        self._sockets.append(sock)
        if self._abandoned.is_set():
            _shut(sock)

    def _opener(self) -> urllib.request.OpenerDirector:
        """An opener like urlopen's (proxies included) that reports the sockets it opens."""
        connected = self._connected

        class TrackedHTTP(http.client.HTTPConnection):
            def connect(self) -> None:
                super().connect()
                connected(self.sock)

        class TrackedHTTPS(http.client.HTTPSConnection):
            def connect(self) -> None:
                super().connect()
                connected(self.sock)

        class HTTPHandler(urllib.request.HTTPHandler):
            def http_open(
                self, req: urllib.request.Request
            ) -> http.client.HTTPResponse:
                return self.do_open(TrackedHTTP, req)

        class HTTPSHandler(urllib.request.HTTPSHandler):
            def https_open(
                self, req: urllib.request.Request
            ) -> http.client.HTTPResponse:
                return self.do_open(TrackedHTTPS, req)

        return urllib.request.build_opener(HTTPHandler, HTTPSHandler)


def _shut(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass  # already closed: there is nothing left to stop


def _with_body_read(exc: urllib.error.HTTPError) -> urllib.error.HTTPError:
    """The same error with its body in memory, so the caller's read cannot block on the server."""
    try:
        body = exc.read()
    except (OSError, http.client.HTTPException) as failure:
        body = f"(the error body could not be read: {failure})".encode()
    finally:
        exc.close()
    return urllib.error.HTTPError(
        exc.url, exc.code, exc.msg, exc.headers, io.BytesIO(body)
    )
