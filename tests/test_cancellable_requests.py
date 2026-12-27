"""A stop request ends a running model request: the socket closes, and the tool loop ends as cancelled."""

from __future__ import annotations

import socket
import sys
import threading
import time
import unittest
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.cancellable import RequestCancelled, cancel_scope, read_response
from backend.ollama.backend import chat_complete_result
from cli.advisor import Advisor, AdvisorBudget, AdvisorConfig
from cli.agent_runtime import STOPPED_REPLY, run_tool_loop
from cli.turn_budget import TurnBudget


class _SlowServer(ThreadingHTTPServer):
    """Accepts a request and holds its reply until the client leaves or release is set."""

    daemon_threads = True

    def __init__(self) -> None:
        self.arrived = threading.Event()
        self.client_left = threading.Event()
        self.release = threading.Event()
        super().__init__(("127.0.0.1", 0), _Handler)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server_address[1]}"


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        server = self.server
        self.rfile.read(int(self.headers.get("Content-Length", 0)))
        server.arrived.set()
        self.connection.settimeout(0.05)
        while not server.release.is_set():
            try:
                if self.connection.recv(1) == b"":
                    server.client_left.set()
                    return
            except TimeoutError:
                continue
        body = (
            b'{"message":{"role":"assistant","content":"hello"},"done_reason":"stop"}'
        )
        self.send_response(200)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: object) -> None:
        return None


class CancellableRequestTests(unittest.TestCase):
    def setUp(self) -> None:
        self.server = _SlowServer()
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)
        self.addCleanup(self.server.release.set)

    def _stop_once_arrived(self, cancel: threading.Event) -> None:
        def stop() -> None:
            self.server.arrived.wait(5)
            cancel.set()

        threading.Thread(target=stop, daemon=True).start()

    def test_a_stop_ends_the_request_and_the_server_sees_the_client_leave(self) -> None:
        cancel = threading.Event()
        self._stop_once_arrived(cancel)
        started = time.monotonic()
        with cancel_scope(cancel), self.assertRaises(RequestCancelled):
            chat_complete_result(
                "m", [], max_new_tokens=8, base_url=self.server.url, timeout_s=20
            )
        self.assertLess(time.monotonic() - started, 5)
        self.assertTrue(self.server.client_left.wait(5))

    def test_a_request_that_is_not_stopped_returns_its_reply(self) -> None:
        self.server.release.set()
        with cancel_scope(threading.Event()):
            result = chat_complete_result(
                "m", [], max_new_tokens=8, base_url=self.server.url, timeout_s=20
            )
        self.assertEqual(result.text, "hello")

    def test_a_stop_before_the_request_sends_nothing(self) -> None:
        cancel = threading.Event()
        cancel.set()
        with cancel_scope(cancel), self.assertRaises(RequestCancelled):
            read_response(
                urllib.request.Request(self.server.url, data=b"x"), timeout_s=5
            )
        self.assertFalse(self.server.arrived.is_set())

    def _seconds_to_stop(self, url: str) -> float:
        cancel = threading.Event()
        threading.Timer(0.2, cancel.set).start()
        started = time.monotonic()
        with cancel_scope(cancel), self.assertRaises(RequestCancelled):
            read_response(urllib.request.Request(url, data=b"x"), timeout_s=20)
        return time.monotonic() - started

    def test_a_stop_ends_a_request_that_is_still_in_the_tls_handshake(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as silent:
            url = f"https://127.0.0.1:{silent.getsockname()[1]}/"
            self.assertLess(self._seconds_to_stop(url), 3)

    def test_a_stop_ends_the_read_of_a_stalled_error_body(self) -> None:
        with socket.create_server(("127.0.0.1", 0)) as server:

            def fail() -> None:
                connection, _ = server.accept()
                connection.recv(65536)
                connection.sendall(
                    b"HTTP/1.1 500 Oops\r\nContent-Length: 99\r\n\r\npart"
                )
                self.server.release.wait(10)
                connection.close()

            threading.Thread(target=fail, daemon=True).start()
            url = f"http://127.0.0.1:{server.getsockname()[1]}/"
            self.assertLess(self._seconds_to_stop(url), 3)

    def test_a_stop_ends_an_advisor_request_without_advice(self) -> None:
        def ask(_messages: object) -> str:
            raise RequestCancelled

        config = AdvisorConfig(provider="anthropic", model="m")
        advisor = Advisor(config, AdvisorBudget(max_session=5, max_turn=5), ask)
        self.assertEqual(advisor.consult("turn-start").outcome, "skipped")

    def test_an_unreachable_server_keeps_its_own_error(self) -> None:
        dead = _SlowServer()
        url = dead.url
        dead.server_close()
        with (
            cancel_scope(threading.Event()),
            self.assertRaisesRegex(RuntimeError, "unreachable"),
        ):
            chat_complete_result("m", [], max_new_tokens=8, base_url=url, timeout_s=5)

    def test_a_model_is_not_asked_after_a_stop(self) -> None:
        cancel = threading.Event()
        cancel.set()
        outcome = run_tool_loop(
            SimpleNamespace(turn_cancel=cancel, quiet=True),
            [{"role": "user", "content": "hi"}],
            tools=[],
            execute_tool=lambda *_a: "",
            complete_turn=lambda *_a: self.fail("the model was asked"),
        )
        self.assertEqual(
            (outcome.text, outcome.stop_reason), (STOPPED_REPLY, "cancelled")
        )

    def test_a_stop_during_compaction_in_the_loop_ends_it_as_cancelled(self) -> None:
        with mock.patch("cli.agent_runtime.fit_request", side_effect=RequestCancelled):
            outcome = run_tool_loop(
                SimpleNamespace(turn_cancel=threading.Event(), quiet=True),
                [{"role": "user", "content": "hi"}],
                tools=[],
                execute_tool=lambda *_a: "",
                complete_turn=lambda *_a: self.fail("the model was asked"),
                budget=TurnBudget(context_length=1000, reserve=100),
            )
        self.assertEqual(
            (outcome.text, outcome.stop_reason), (STOPPED_REPLY, "cancelled")
        )

    def test_the_tool_loop_ends_as_cancelled(self) -> None:
        def complete(*_args: object) -> object:
            raise RequestCancelled

        outcome = run_tool_loop(
            SimpleNamespace(turn_cancel=threading.Event(), quiet=True),
            [{"role": "user", "content": "hi"}],
            tools=[],
            execute_tool=lambda *_a: "",
            complete_turn=complete,
        )
        self.assertEqual(outcome.stop_reason, "cancelled")
        self.assertEqual(outcome.text, STOPPED_REPLY)


if __name__ == "__main__":
    unittest.main()
