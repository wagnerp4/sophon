"""Serve request checks: token comparison, Host and Origin, JSON content type, and body caps."""

from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.serve.security import (
    MAX_BODY_BYTES,
    RequestRefused,
    check_json_post,
    host_allowed,
    new_token,
    origin_allowed,
    read_json_body,
    token_matches,
)

PORT = 8123


def _refusal_status(fn, *args) -> int:
    try:
        fn(*args)
    except RequestRefused as exc:
        return exc.status
    raise AssertionError("expected a RequestRefused")


class TokenTests(unittest.TestCase):
    def test_new_tokens_are_long_and_differ(self) -> None:
        first, second = new_token(), new_token()
        self.assertGreaterEqual(len(first), 40)
        self.assertNotEqual(first, second)

    def test_only_the_exact_token_matches(self) -> None:
        token = new_token()
        self.assertTrue(token_matches(token, token))
        self.assertFalse(token_matches(token, token + "x"))
        self.assertFalse(token_matches(token, None))
        self.assertFalse(token_matches(token, ""))


class HostOriginTests(unittest.TestCase):
    def test_host_must_be_loopback_with_this_port(self) -> None:
        self.assertTrue(host_allowed(f"127.0.0.1:{PORT}", PORT))
        self.assertTrue(host_allowed(f"localhost:{PORT}", PORT))
        self.assertFalse(host_allowed(f"127.0.0.1:{PORT + 1}", PORT))
        self.assertFalse(host_allowed(f"evil.example:{PORT}", PORT))
        self.assertFalse(host_allowed(None, PORT))

    def test_origin_must_be_this_server(self) -> None:
        self.assertTrue(origin_allowed(f"http://127.0.0.1:{PORT}", PORT))
        self.assertTrue(origin_allowed(f"http://localhost:{PORT}", PORT))
        self.assertFalse(origin_allowed(f"https://127.0.0.1:{PORT}", PORT))
        self.assertFalse(origin_allowed("http://attacker.example", PORT))
        self.assertFalse(origin_allowed(None, PORT))

    def test_json_post_needs_origin_and_json_content_type(self) -> None:
        good = {
            "Origin": f"http://127.0.0.1:{PORT}",
            "Content-Type": "application/json",
        }
        check_json_post(good, PORT)
        charset = dict(good, **{"Content-Type": "Application/JSON; charset=utf-8"})
        check_json_post(charset, PORT)
        no_origin = {"Content-Type": "application/json"}
        self.assertEqual(_refusal_status(check_json_post, no_origin, PORT), 403)
        form = dict(good, **{"Content-Type": "text/plain"})
        self.assertEqual(_refusal_status(check_json_post, form, PORT), 415)


class BodyTests(unittest.TestCase):
    def _read(
        self, payload: bytes, length: str | None = None, cap: int = MAX_BODY_BYTES
    ):
        headers = {"Content-Length": str(len(payload)) if length is None else length}
        return read_json_body(io.BytesIO(payload), headers, cap=cap)

    def test_reads_a_json_object(self) -> None:
        self.assertEqual(self._read(b'{"text": "hi"}'), {"text": "hi"})

    def test_missing_length_is_refused(self) -> None:
        with self.assertRaises(RequestRefused) as caught:
            read_json_body(io.BytesIO(b"{}"), {})
        self.assertEqual(caught.exception.status, 411)

    def test_oversized_body_is_refused_before_it_is_read(self) -> None:
        stream = io.BytesIO(b"x" * 10)
        with self.assertRaises(RequestRefused) as caught:
            read_json_body(stream, {"Content-Length": str(MAX_BODY_BYTES + 1)})
        self.assertEqual(caught.exception.status, 413)
        self.assertEqual(stream.tell(), 0)

    def test_bad_json_and_non_objects_are_400(self) -> None:
        for payload in (b"{not json", b"[1, 2]", b"\xff\xfe", b'"text"'):
            with self.subTest(payload=payload):
                with self.assertRaises(RequestRefused) as caught:
                    self._read(payload)
                self.assertEqual(caught.exception.status, 400)

    def test_short_body_is_400(self) -> None:
        with self.assertRaises(RequestRefused) as caught:
            self._read(b'{"a": 1}', length="50")
        self.assertEqual(caught.exception.status, 400)

    def test_an_odd_length_is_refused_and_not_an_error(self) -> None:
        for length, status in (("²", 411), ("9" * 5000, 413), ("0" * 5000, 413)):
            with self.assertRaises(RequestRefused) as caught:
                read_json_body(io.BytesIO(b"{}"), {"Content-Length": length})
            self.assertEqual(caught.exception.status, status)

    def test_a_non_numeric_length_is_411(self) -> None:
        with self.assertRaises(RequestRefused) as caught:
            read_json_body(io.BytesIO(b"{}"), {"Content-Length": "-1"})
        self.assertEqual(caught.exception.status, 411)


if __name__ == "__main__":
    unittest.main()
