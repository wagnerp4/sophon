"""Request checks for the local server: the token, the Host and Origin headers, and JSON bodies.

The server listens on 127.0.0.1 only. These checks stop a web page in another tab from driving it
(DNS rebinding, cross-site forms and fetches) and keep a request body from growing without limit.
"""

from __future__ import annotations

import hmac
import json
import secrets
from collections.abc import Mapping
from typing import Any

TOKEN_HEADER = "X-Sophon-Token"
MAX_BODY_BYTES = 64 * 1024
LOOPBACK_HOSTS = ("127.0.0.1", "localhost")


class RequestRefused(Exception):
    """A request that must get an error status. status is the HTTP code; message is for the client."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def new_token() -> str:
    """A fresh per-process token: 32 random bytes, URL-safe."""
    return secrets.token_urlsafe(32)


def token_matches(expected: str, presented: str | None) -> bool:
    """True when the presented token is the expected one. Compared in constant time."""
    if not presented:
        return False
    return hmac.compare_digest(expected.encode("utf-8"), presented.encode("utf-8"))


def loopback_origins(port: int) -> frozenset[str]:
    """The origins a page served by this server may come from."""
    return frozenset(f"http://{host}:{port}" for host in LOOPBACK_HOSTS)


def host_allowed(host_header: str | None, port: int) -> bool:
    """True when the Host header names this server on loopback (not another name that resolves to it)."""
    if not host_header:
        return False
    return host_header in {f"{host}:{port}" for host in LOOPBACK_HOSTS}


def origin_allowed(origin_header: str | None, port: int) -> bool:
    """True when the Origin header is this server's own origin."""
    if not origin_header:
        return False
    return origin_header in loopback_origins(port)


def check_json_post(headers: Mapping[str, str], port: int) -> None:
    """Refuse a state-changing request that is not JSON from this server's own page."""
    check_post(headers, port, "application/json")


def check_post(headers: Mapping[str, str], port: int, wanted: str) -> None:
    """Refuse a state-changing request that does not carry this server's own origin and content type.

    A cross-site form cannot set such a content type or the custom header, and a cross-site fetch
    cannot read the reply. Both checks therefore stop a page in another tab from posting here.
    """
    if not origin_allowed(headers.get("Origin"), port):
        raise RequestRefused(403, "origin not allowed")
    media = _media_type(headers.get("Content-Type"))
    if media != wanted:
        raise RequestRefused(415, f"content type must be {wanted}")


def read_json_body(
    rfile: Any, headers: Mapping[str, str], *, cap: int = MAX_BODY_BYTES
) -> dict[str, Any]:
    """Read one JSON object from the request body. Refuses a missing, oversized or bad body."""
    data = read_body(rfile, headers, cap=cap)
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (ValueError, RecursionError):  # also a number too long, or nested too deep
        raise RequestRefused(400, "body is not valid JSON") from None
    if not isinstance(parsed, dict):
        raise RequestRefused(400, "body must be a JSON object")
    return parsed


def read_body(rfile: Any, headers: Mapping[str, str], *, cap: int) -> bytes:
    """Read the request body. Refuses a missing, oversized or short one."""
    raw_length = headers.get("Content-Length")
    if raw_length is None or not (raw_length.isascii() and raw_length.isdigit()):
        raise RequestRefused(411, "Content-Length is required")
    # Python refuses to read a number of thousands of digits.
    if len(raw_length) > 20 or int(raw_length) > cap:
        raise RequestRefused(413, f"body is larger than {cap} bytes")
    length = int(raw_length)
    data = rfile.read(length) if length else b""
    if len(data) != length:
        raise RequestRefused(400, "body ended early")
    return data


def _media_type(value: str | None) -> str:
    if not value:
        return ""
    return value.split(";", 1)[0].strip().lower()
