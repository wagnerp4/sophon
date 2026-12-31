"""The quit route that only the native window has: token, origin and content type all required."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from serve_fakes import ScriptedEngine

from cli.serve.app import ServeApp
from cli.serve.security import TOKEN_HEADER, RequestRefused
from cli.serve.sessions import SessionStore

PORT = 51234
TOKEN = "t" * 43
BODY = b"{}"


def _headers(**extra: str) -> dict[str, str]:
    base = {
        "Host": f"127.0.0.1:{PORT}",
        "Origin": f"http://127.0.0.1:{PORT}",
        "Content-Type": "application/json",
        "Content-Length": str(len(BODY)),
        TOKEN_HEADER: TOKEN,
    }
    base.update(extra)
    return base


class QuitRouteTests(unittest.TestCase):
    def setUp(self) -> None:
        self.quits: list[int] = []
        self.shown: list[tuple[int, bool]] = []
        self.store = SessionStore(ScriptedEngine, approval_timeout_s=5.0)
        self.app = ServeApp(
            token=TOKEN,
            port=PORT,
            store=self.store,
            on_quit=lambda: self.quits.append(1),
            on_attention=lambda *what: self.shown.append(what),
        )

    def tearDown(self) -> None:
        self.store.close()

    def _post(self, **overrides: str) -> object:
        return self.app.handle(
            "POST", "/api/app/quit", {}, _headers(**overrides), io.BytesIO(BODY)
        )

    def test_a_request_with_the_token_and_origin_quits_once(self) -> None:
        reply = self._post()
        self.assertEqual(reply.status, 200)
        self.assertEqual(self.quits, [1])

    def attention(self, body: bytes, **more: str) -> int:
        headers = _headers(**{"Content-Length": str(len(body)), **more})
        try:
            return self.app.handle(
                "POST", "/api/app/attention", {}, headers, io.BytesIO(body)
            ).status
        except RequestRefused as refused:
            return refused.status

    def test_the_page_can_ask_for_attention(self) -> None:
        self.assertEqual(self.attention(b'{"count": 2, "news": true}'), 200)
        self.assertEqual(self.shown, [(2, True)])
        for wrong in ("{}", '{"count": -1, "news": true}', '{"count": true, "news": true}', '{"count": 1000, "news": true}', '{"count": "1", "news": true}', '{"count": 1, "news": 1}'):  # fmt: skip
            self.assertEqual(self.attention(wrong.encode()), 400, wrong)
        good = b'{"count": 1, "news": true}'
        self.assertEqual(self.attention(good, Origin="https://evil.example"), 403)
        self.app.on_attention = None  # a browser
        self.assertEqual(self.attention(good), 404)
        self.assertEqual(self.shown, [(2, True)])

    def test_without_the_token_nothing_happens(self) -> None:
        with self.assertRaises(RequestRefused) as refused:
            self._post(**{TOKEN_HEADER: "wrong"})
        self.assertEqual(refused.exception.status, 401)
        self.assertEqual(self.quits, [])

    def test_a_cross_site_origin_is_refused(self) -> None:
        with self.assertRaises(RequestRefused) as refused:
            self._post(Origin="https://evil.example")
        self.assertEqual(refused.exception.status, 403)
        self.assertEqual(self.quits, [])

    def test_a_plain_form_post_is_refused(self) -> None:
        with self.assertRaises(RequestRefused) as refused:
            self._post(**{"Content-Type": "text/plain"})
        self.assertEqual(refused.exception.status, 415)
        self.assertEqual(self.quits, [])

    def test_only_post_is_allowed(self) -> None:
        with self.assertRaises(RequestRefused) as refused:
            self.app.handle("GET", "/api/app/quit", {}, _headers(), io.BytesIO(b""))
        self.assertEqual(refused.exception.status, 405)
        self.assertEqual(self.quits, [])

    def test_plain_serve_has_no_quit_route(self) -> None:
        plain = ServeApp(token=TOKEN, port=PORT, store=self.store)
        with self.assertRaises(RequestRefused) as refused:
            plain.handle("POST", "/api/app/quit", {}, _headers(), io.BytesIO(BODY))
        self.assertEqual(refused.exception.status, 404)


if __name__ == "__main__":
    unittest.main()
