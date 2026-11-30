"""Allow-list web proxy for a sandbox VM.

    netproxy.py ALLOW_FILE LOG_FILE

QEMU starts one of these per guest connection, with the connection on stdin and stdout, so nothing
listens on the host. The guest has no route and no DNS of its own. It reaches only this proxy, which
resolves names itself, refuses hosts that are not on the list or that resolve to a private address,
and logs every request. HTTPS goes through CONNECT to port 443, plain HTTP to port 80.

Stdlib only: it runs under the system python3, inside WSL when sophon runs on Windows.
"""

from __future__ import annotations

import fnmatch
import ipaddress
import socket
from collections.abc import Callable

PORTS = {"CONNECT": 443, "plain": 80}


class Refused(Exception):
    def __init__(self, status: str, reason: str) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason


def load_allow(path: str) -> list[str]:
    """Host patterns, one per line: a name, or a glob such as *.debian.org. # starts a comment."""
    try:
        with open(path, encoding="utf-8") as handle:
            lines = [line.split("#", 1)[0].strip().lower() for line in handle]
    except OSError:
        return []
    return [line for line in lines if line]


def host_allowed(host: str, patterns: list[str]) -> bool:
    name = host.lower().rstrip(".")
    return any(fnmatch.fnmatchcase(name, pattern) for pattern in patterns)


def public_addresses(
    host: str, port: int, resolve: Callable = socket.getaddrinfo
) -> list[tuple]:
    """Where to connect. A name that resolves to the host itself, the LAN or a link-local address is
    refused whole: the allow-list must never become a way to local services."""
    try:
        found = resolve(host, port, type=socket.SOCK_STREAM)
    except OSError as exc:
        raise Refused("502 Bad Gateway", f"cannot resolve {host}: {exc}") from exc
    targets = [(family, sockaddr) for family, _type, _proto, _name, sockaddr in found]
    if not targets or not all(
        ipaddress.ip_address(sockaddr[0]).is_global for _family, sockaddr in targets
    ):
        raise Refused("403 Forbidden", f"{host} resolves to a private address")
    return targets


def parse_head(head: bytes) -> tuple[str, str, int, bytes]:
    """(method, host, port, bytes to send upstream). CONNECT sends nothing; a plain request is
    rewritten to origin form and asks the server to close after one response."""
    lines = head.split(b"\r\n")
    try:
        method, target, version = lines[0].decode("latin-1").split(" ")
    except ValueError as exc:
        raise Refused("400 Bad Request", "not an HTTP request") from exc
    if method == "CONNECT":
        host, _, port = target.rpartition(":")
        if not host or not port.isdigit():
            raise Refused("400 Bad Request", "CONNECT needs host:port")
        return method, host.strip("[]"), int(port), b""
    if not target.lower().startswith("http://"):
        raise Refused(
            "400 Bad Request", "only CONNECT and http:// requests go through this proxy"
        )
    authority, _slash, path = target[len("http://") :].partition("/")
    host, _, port = authority.partition(":")
    kept = [
        line
        for line in lines[1:]
        if line and not line.lower().startswith((b"proxy-", b"connection:"))
    ]
    request = f"{method} /{path} {version}".encode("latin-1")
    return (
        method,
        host,
        int(port) if port.isdigit() else 80,
        b"\r\n".join([request, *kept, b"Connection: close", b"", b""]),
    )


def decide(
    method: str,
    host: str,
    port: int,
    patterns: list[str],
    resolve: Callable = socket.getaddrinfo,
) -> list[tuple]:
    wanted = PORTS["CONNECT" if method == "CONNECT" else "plain"]
    if port != wanted:
        raise Refused(
            "403 Forbidden", f"port {port} is not allowed (only {wanted} here)"
        )
    if not host_allowed(host, patterns):
        raise Refused("403 Forbidden", f"{host} is not on this profile's allow-list")
    return public_addresses(host, port, resolve)
