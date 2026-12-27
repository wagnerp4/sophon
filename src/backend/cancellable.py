"""HTTP reads that a stop request can end.

A model request blocks until the whole reply is there. Inside cancel_scope(event), read_response()
closes the request's socket as soon as the event is set, so the server sees the client leave (and
stops generating) and the caller gets RequestCancelled at once. Outside a scope, or with no event,
it is a plain urlopen.
"""

from __future__ import annotations

import http.client
import socket
import threading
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
    sockets: list[socket.socket] = []
    done = threading.Event()
    watcher = threading.Thread(
        target=_close_on_cancel,
        args=(cancel, done, sockets),
        name="sophon-request-stop",
        daemon=True,
    )
    watcher.start()
    try:
        with _tracking_opener(sockets).open(request, timeout=timeout_s) as response:
            body = response.read()
    except Exception:
        # Closing the socket surfaces as whichever error the read was in; the stop is the cause.
        if cancel.is_set():
            raise RequestCancelled from None
        raise
    finally:
        done.set()
        watcher.join()
    if cancel.is_set():
        raise RequestCancelled  # a reply without a length can end early without an error
    return body


def _close_on_cancel(
    cancel: threading.Event, done: threading.Event, sockets: list[socket.socket]
) -> None:
    while not done.is_set():
        if cancel.wait(_POLL_S) and sockets:
            for sock in list(sockets):
                try:
                    sock.shutdown(socket.SHUT_RDWR)
                except OSError:
                    pass  # already closed: there is nothing left to stop
            return
        if cancel.is_set():
            done.wait(_POLL_S)  # still connecting; the socket appears once it has


def _tracking_opener(sockets: list[socket.socket]) -> urllib.request.OpenerDirector:
    """An opener like urlopen's (proxies included) that records the sockets it opens."""

    class TrackedHTTP(http.client.HTTPConnection):
        def connect(self) -> None:
            super().connect()
            sockets.append(self.sock)

    class TrackedHTTPS(http.client.HTTPSConnection):
        def connect(self) -> None:
            super().connect()
            sockets.append(self.sock)

    class HTTPHandler(urllib.request.HTTPHandler):
        def http_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
            return self.do_open(TrackedHTTP, req)

    class HTTPSHandler(urllib.request.HTTPSHandler):
        def https_open(self, req: urllib.request.Request) -> http.client.HTTPResponse:
            return self.do_open(TrackedHTTPS, req)

    return urllib.request.build_opener(HTTPHandler, HTTPSHandler)
