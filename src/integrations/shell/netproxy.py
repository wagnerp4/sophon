"""Allow-list web proxy for a sandbox VM.

    netproxy.py ALLOW_FILE LOG_FILE [ROUTES_FILE ENV_FILE]

QEMU starts one of these per guest connection, with the connection on stdin and stdout, so nothing
listens on the host. The guest has no route and no DNS of its own. It reaches only this proxy, which
resolves names itself, refuses hosts that are not on the list or that resolve to a private address,
and logs every request. HTTPS goes through CONNECT to port 443, plain HTTP to port 80.

Credentials: a host with a route gets its credential here, never in the guest. The guest asks for
http://HOST/..., the proxy adds the header from ENV_FILE and speaks https to the real host. A route
line is "host<TAB>header<TAB>scheme<TAB>user<TAB>ENV_NAME", scheme being bearer, basic or raw.

Stdlib only: it runs under the system python3, inside WSL when sophon runs on Windows.
"""

from __future__ import annotations

import base64
import fnmatch
import ipaddress
import os
import select
import socket
import ssl
import sys
import time
from collections.abc import Callable

HEAD_LIMIT = 64 * 1024
IDLE_S = 300.0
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


def load_routes(path: str) -> dict[str, tuple[str, str, str, str]]:
    """host -> (header, scheme, user, env name)."""
    routes: dict[str, tuple[str, str, str, str]] = {}
    try:
        with open(path, encoding="utf-8") as handle:
            rows = [line.rstrip("\n").split("\t") for line in handle]
    except OSError:
        return routes
    for row in rows:
        if len(row) == 5 and row[0]:
            routes[row[0].lower()] = (row[1], row[2], row[3], row[4])
    return routes


def load_env(path: str) -> dict[str, str]:
    """KEY=VALUE lines of a .env file. Read at request time, so the secret has one home."""
    values: dict[str, str] = {}
    try:
        with open(path, encoding="utf-8") as handle:
            lines = [line.strip() for line in handle]
    except OSError:
        return values
    for line in lines:
        key, sep, value = line.removeprefix("export ").partition("=")
        if sep and key.strip() and not key.startswith("#"):
            values[key.strip()] = value.strip().strip("\"'")
    return values


def credential_line(route: tuple[str, str, str, str], secret: str) -> bytes:
    header, scheme, user, _env = route
    if scheme == "basic":
        value = "Basic " + base64.b64encode(f"{user}:{secret}".encode()).decode("ascii")
    else:
        value = f"Bearer {secret}" if scheme == "bearer" else secret
    return f"{header}: {value}".encode("latin-1")


def with_credential(
    request: bytes, route: tuple[str, str, str, str], secret: str
) -> bytes:
    """The request with the route's header set. Whatever the guest sent under that name is dropped."""
    lines = request.split(b"\r\n")
    name = route[0].lower().encode("latin-1") + b":"
    kept = [line for line in lines[1:] if not line.lower().startswith(name)]
    return b"\r\n".join([lines[0], credential_line(route, secret), *kept])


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
    *,
    to_port: int = 0,
) -> list[tuple]:
    """Where the request may go. to_port is where to connect when that is not the port asked for."""
    wanted = PORTS["CONNECT" if method == "CONNECT" else "plain"]
    if port != wanted:
        raise Refused(
            "403 Forbidden", f"port {port} is not allowed (only {wanted} here)"
        )
    if not host_allowed(host, patterns):
        raise Refused("403 Forbidden", f"{host} is not on this profile's allow-list")
    return public_addresses(host, to_port or port, resolve)


def _connect(targets: list[tuple]) -> socket.socket:
    last: OSError | None = None
    for family, sockaddr in targets:
        upstream = socket.socket(family, socket.SOCK_STREAM)
        upstream.settimeout(15)
        try:
            upstream.connect(sockaddr)
            upstream.settimeout(None)
            return upstream
        except OSError as exc:
            last = exc
            upstream.close()
    raise Refused("502 Bad Gateway", f"cannot connect: {last}")


def _send(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        view = view[os.write(fd, view) :]


def _read_head(fd: int) -> tuple[bytes, bytes]:
    """The request head and whatever came after it (a body, or the start of the TLS handshake)."""
    data = b""
    while b"\r\n\r\n" not in data:
        if len(data) > HEAD_LIMIT or not select.select([fd], [], [], 30.0)[0]:
            raise Refused("400 Bad Request", "no complete request head")
        chunk = os.read(fd, 65536)
        if not chunk:
            raise Refused("400 Bad Request", "connection closed before a request")
        data += chunk
    head, _, rest = data.partition(b"\r\n\r\n")
    return head, rest


def _pump(client_in: int, client_out: int, upstream: socket.socket) -> tuple[int, int]:
    """Relay until the server closes or nothing moves for IDLE_S. Returns bytes up and down."""
    up = down = 0
    watching = [client_in, upstream]
    while upstream in watching:
        ready = select.select(watching, [], [], IDLE_S)[0]
        if not ready:
            break
        if client_in in ready:
            chunk = os.read(client_in, 65536)
            if chunk:
                upstream.sendall(chunk)
                up += len(chunk)
            else:  # the guest is done sending; the answer may still be on its way
                watching.remove(client_in)
                if not isinstance(upstream, ssl.SSLSocket):
                    upstream.shutdown(socket.SHUT_WR)
        if upstream in ready:
            chunk = upstream.recv(65536)
            if not chunk:
                break
            while getattr(
                upstream, "pending", lambda: 0
            )():  # TLS holds decrypted bytes select cannot see
                chunk += upstream.recv(65536)
            _send(client_out, chunk)
            down += len(chunk)
    return up, down


def _log(path: str, line: str) -> None:
    try:
        with open(path, "a", encoding="utf-8") as handle:
            handle.write(
                time.strftime("%Y-%m-%dT%H:%M:%SZ ", time.gmtime()) + line + "\n"
            )
    except OSError:
        pass


def _tls(upstream: socket.socket, host: str) -> socket.socket:
    try:
        return ssl.create_default_context().wrap_socket(upstream, server_hostname=host)
    except (OSError, ssl.SSLError) as exc:
        upstream.close()
        raise Refused(
            "502 Bad Gateway", f"no trusted https connection to {host}: {exc}"
        ) from exc


def handle(
    client_in: int,
    client_out: int,
    allow_file: str,
    log_file: str,
    routes_file: str = "",
    env_file: str = "",
    *,
    resolve: Callable = socket.getaddrinfo,
    connect: Callable[[list[tuple]], socket.socket] = _connect,
    tls: Callable[[socket.socket, str], socket.socket] = _tls,
) -> None:
    what = "?"
    try:
        head, rest = _read_head(client_in)
        method, host, port, request = parse_head(head)
        what = f"{method} {host}:{port}"
        route = (
            load_routes(routes_file).get(host.lower())
            if routes_file and method != "CONNECT"
            else None
        )
        if route is None:
            upstream = connect(
                decide(method, host, port, load_allow(allow_file), resolve)
            )
        else:
            # The guest spoke plain http to a host with a credential: add it, and go out over https.
            targets = decide(
                method, host, port, load_allow(allow_file), resolve, to_port=443
            )
            secret = load_env(env_file).get(route[3], "")
            if not secret:
                raise Refused(
                    "502 Bad Gateway",
                    f"credential {route[3]} for {host} is not set on the host",
                )
            request = with_credential(request, route, secret)
            upstream = tls(connect(targets), host)
            what += f" +credential {route[3]} over https"
    except Refused as exc:
        _log(log_file, f"deny  {what} ({exc.reason})")
        body = f"sophon sandbox: {exc.reason}\n".encode()
        answer = f"HTTP/1.1 {exc.status}\r\nContent-Type: text/plain\r\nContent-Length: {len(body)}\r\nConnection: close\r\n\r\n"
        _send(client_out, answer.encode() + body)
        return
    try:
        if method == "CONNECT":
            _send(client_out, b"HTTP/1.1 200 Connection established\r\n\r\n")
        upstream.sendall(request + rest)
        up, down = _pump(client_in, client_out, upstream)
        _log(log_file, f"allow {what} up={up + len(request) + len(rest)} down={down}")
    except OSError as exc:
        _log(log_file, f"allow {what} (broken off: {exc})")
    finally:
        upstream.close()


if __name__ == "__main__":
    if len(sys.argv) not in (3, 5):
        raise SystemExit(__doc__.strip())
    handle(0, 1, *sys.argv[1:])
