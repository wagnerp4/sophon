"""The serve layer started for the native window: its own port and token, and a clean stop."""

from __future__ import annotations

import sys
import unittest
import urllib.error
import urllib.request
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
_TESTS = Path(__file__).resolve().parent
if str(_TESTS) not in sys.path:
    sys.path.insert(0, str(_TESTS))

from serve_fakes import ScriptedEngine

from cli.native.server import start_server
from cli.serve.security import TOKEN_HEADER


class NativeServerTests(unittest.TestCase):
    def setUp(self) -> None:
        self.quits: list[int] = []
        self.running = start_server(
            ScriptedEngine, approval_timeout_s=5.0, on_quit=lambda: self.quits.append(1)
        )

    def tearDown(self) -> None:
        self.running.stop()

    def test_the_server_binds_an_ephemeral_loopback_port(self) -> None:
        self.assertGreater(self.running.port, 0)
        self.assertTrue(
            self.running.app_url.startswith(f"http://127.0.0.1:{self.running.port}/")
        )

    def test_the_start_address_carries_the_token_only_in_the_fragment(self) -> None:
        start = self.running.start_url
        self.assertEqual(start, f"{self.running.app_url}#token={self.running.token}")
        self.assertNotIn("token", self.running.app_url)
        self.assertGreaterEqual(len(self.running.token), 32)

    def test_the_page_is_served_with_the_strict_policy(self) -> None:
        with urllib.request.urlopen(self.running.app_url, timeout=5) as reply:
            self.assertEqual(reply.status, 200)
            self.assertIn(
                "default-src 'self'", reply.headers["Content-Security-Policy"]
            )
            self.assertIsNone(reply.headers.get("Access-Control-Allow-Origin"))

    def test_the_api_needs_the_token(self) -> None:
        url = f"http://127.0.0.1:{self.running.port}/api/sessions"
        with self.assertRaises(urllib.error.HTTPError) as refused:
            urllib.request.urlopen(url, timeout=5)
        self.assertEqual(refused.exception.code, 401)
        request = urllib.request.Request(
            url, headers={TOKEN_HEADER: self.running.token}
        )
        with urllib.request.urlopen(request, timeout=5) as reply:
            self.assertEqual(reply.status, 200)

    def test_stop_ends_the_server_and_frees_the_port(self) -> None:
        port = self.running.port
        self.running.stop()
        self.assertFalse(self.running._thread.is_alive())
        with self.assertRaises(OSError):
            urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=2)
        # tearDown calls stop() again; a second stop must be harmless
        self.running.stop()


if __name__ == "__main__":
    unittest.main()
