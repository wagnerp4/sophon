"""HTTP reads that a stop request can end.

A model request blocks until the whole reply is there. Inside cancel_scope(event), read_response()
runs the request on its own thread and returns as soon as the event is set, whatever the request is
doing: resolving a name, connecting, in a TLS handshake, or reading. It also closes the socket, so
the server sees the client leave and stops generating. Outside a scope, or with no event, it is a
plain urlopen. read_lines() does the same for a reply that arrives line by line.
"""

from __future__ import annotations

import http.client
import io
import queue
import socket
import threading
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Iterator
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


def raise_if_cancelled() -> None:
    """For work between two requests: raises RequestCancelled after a stop."""
    cancel = _cancel.get()
    if cancel is not None and cancel.is_set():
        raise RequestCancelled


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


def read_lines(
    request: urllib.request.Request, *, timeout_s: float, on_line: Callable[[bytes], bool]
) -> None:
    """Hand each line of the response to on_line, on this thread, as it arrives, until the
    response ends or on_line returns True. A server may keep the connection open after that.

    Raises what urlopen raises, RequestCancelled after a stop, what on_line raises, and
    TimeoutError when the whole reply took longer than timeout_s: a server that keeps sending
    does not get more time than one that answers at once.
    """
    cancel = _cancel.get()
    if cancel is not None and cancel.is_set():
        raise RequestCancelled
    deadline = time.monotonic() + timeout_s
    lines: queue.SimpleQueue[bytes | None] = queue.SimpleQueue()
    running = _RunningRequest(request, timeout_s, lines)
    try:
        while True:
            try:
                line = lines.get(timeout=_POLL_S)
            except queue.Empty:
                line = b""
            if cancel is not None and cancel.is_set():
                raise RequestCancelled
            if line is None:
                break
            if time.monotonic() > deadline:
                raise TimeoutError(f"the reply took longer than {timeout_s:g}s")
            if line and on_line(line):
                return
    finally:
        if not running.done.is_set():
            running.abandon()
    if running.error is not None:
        raise running.error


class _RunningRequest:
    """One request on a daemon thread. After abandon() its result is dropped and its socket closed.

    With lines, each line goes there as it arrives and None follows the last one, also after an
    error. Without, the whole body is kept.
    """

    def __init__(
        self,
        request: urllib.request.Request,
        timeout_s: float,
        lines: queue.SimpleQueue[bytes | None] | None = None,
    ) -> None:
        self._lines = lines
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
                if self._lines is None:
                    self.body = response.read()
                else:
                    for line in response:
                        if self._abandoned.is_set():
                            break
                        self._lines.put(line)
        except urllib.error.HTTPError as exc:
            self.error = _with_body_read(exc)
        except Exception as exc:  # noqa: BLE001 - raised again in the thread that waits
            self.error = exc
        finally:
            self.done.set()
            if self._lines is not None:
                self._lines.put(None)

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
