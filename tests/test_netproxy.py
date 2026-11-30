from __future__ import annotations

import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell import netproxy


def _resolver(address: str):
    family = socket.AF_INET6 if ":" in address else socket.AF_INET
    return lambda host, port, type=0: [(family, type, 0, "", (address, port))]


class RuleTests(unittest.TestCase):
    def test_patterns(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "allow.txt"
            path.write_text(
                "# mirrors\nDeb.Debian.org\n*.debian.org  # all of them\n\ngithub.com\n",
                encoding="utf-8",
            )
            patterns = netproxy.load_allow(str(path))
            self.assertEqual(netproxy.load_allow(str(Path(folder) / "absent.txt")), [])
        self.assertEqual(patterns, ["deb.debian.org", "*.debian.org", "github.com"])
        for host in (
            "deb.debian.org",
            "DEB.debian.org.",
            "security.debian.org",
            "github.com",
        ):
            self.assertTrue(netproxy.host_allowed(host, patterns), host)
        for host in (
            "debian.org",
            "evil-debian.org",
            "github.com.evil.net",
            "api.github.com",
            "",
        ):
            self.assertFalse(netproxy.host_allowed(host, patterns), host)

    def test_a_listed_name_must_still_be_a_public_address(self) -> None:
        allow = ["mirror.example"]
        self.assertEqual(
            netproxy.decide(
                "CONNECT", "mirror.example", 443, allow, _resolver("1.1.1.1")
            ),
            [(socket.AF_INET, ("1.1.1.1", 443))],
        )
        for private in (
            "127.0.0.1",
            "10.0.2.2",
            "192.168.1.10",
            "172.16.0.5",
            "169.254.169.254",
            "::1",
            "fd00::1",
        ):
            with self.assertRaisesRegex(
                netproxy.Refused, "private address", msg=private
            ):
                netproxy.decide(
                    "CONNECT", "mirror.example", 443, allow, _resolver(private)
                )

    def test_what_is_refused_before_any_lookup(self) -> None:
        def no_lookup(*_args: object, **_kwargs: object) -> list:
            raise AssertionError("resolved a host that should have been refused first")

        with self.assertRaisesRegex(
            netproxy.Refused, "not on this profile's allow-list"
        ):
            netproxy.decide(
                "CONNECT", "example.com", 443, ["mirror.example"], no_lookup
            )
        with self.assertRaisesRegex(netproxy.Refused, "port 22"):
            netproxy.decide(
                "CONNECT", "mirror.example", 22, ["mirror.example"], no_lookup
            )
        with self.assertRaisesRegex(netproxy.Refused, "port 8080"):
            netproxy.decide(
                "GET", "mirror.example", 8080, ["mirror.example"], no_lookup
            )

    def test_request_heads(self) -> None:
        self.assertEqual(
            netproxy.parse_head(
                b"CONNECT deb.debian.org:443 HTTP/1.1\r\nHost: deb.debian.org:443"
            ),
            ("CONNECT", "deb.debian.org", 443, b""),
        )
        method, host, port, request = netproxy.parse_head(
            b"GET http://deb.debian.org/debian/dists/trixie/InRelease HTTP/1.1\r\nHost: deb.debian.org\r\n"
            b"Proxy-Connection: keep-alive\r\nConnection: keep-alive\r\nUser-Agent: apt"
        )
        self.assertEqual((method, host, port), ("GET", "deb.debian.org", 80))
        self.assertEqual(
            request,
            b"GET /debian/dists/trixie/InRelease HTTP/1.1\r\nHost: deb.debian.org\r\nUser-Agent: apt\r\nConnection: close\r\n\r\n",
        )
        for bad in (
            b"GET / HTTP/1.1",
            b"CONNECT nohost HTTP/1.1",
            b"garbage",
            b"GET ftp://x/ HTTP/1.1",
        ):
            with self.assertRaises(netproxy.Refused, msg=bad):
                netproxy.parse_head(bad)


class RelayTests(unittest.TestCase):
    """handle() between a socket pair and a local server. The connector is injected: by design the
    real one never reaches a loopback address."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.allow = str(Path(folder.name) / "allow.txt")
        self.log = str(Path(folder.name) / "proxy.log")
        Path(self.allow).write_text("mirror.example\n", encoding="utf-8")
        self.server = socket.create_server(("127.0.0.1", 0))
        self.addCleanup(self.server.close)
        self.received = b""

    def serve(self, reply: bytes) -> None:
        def run() -> None:
            conn, _ = self.server.accept()
            with conn:
                self.received = conn.recv(65536)
                conn.sendall(reply)

        threading.Thread(target=run, daemon=True).start()

    def ask(self, request: bytes) -> bytes:
        guest, proxy_side = socket.socketpair()
        self.addCleanup(guest.close)

        def run() -> None:
            with proxy_side:
                netproxy.handle(
                    proxy_side.fileno(), proxy_side.fileno(), self.allow, self.log,
                    resolve=_resolver("1.1.1.1"), connect=lambda _targets: socket.create_connection(self.server.getsockname()),
                )  # fmt: skip

        worker = threading.Thread(target=run, daemon=True)
        worker.start()
        guest.sendall(request)
        answer = b""
        while chunk := guest.recv(65536):
            answer += chunk
        worker.join(5)
        return answer

    def test_plain_request_goes_out_in_origin_form(self) -> None:
        self.serve(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\nok")
        answer = self.ask(
            b"GET http://mirror.example/file HTTP/1.1\r\nHost: mirror.example\r\n\r\n"
        )
        self.assertTrue(answer.endswith(b"\r\n\r\nok"))
        self.assertEqual(
            self.received,
            b"GET /file HTTP/1.1\r\nHost: mirror.example\r\nConnection: close\r\n\r\n",
        )
        self.assertRegex(
            Path(self.log).read_text(),
            r"Z allow GET mirror\.example:80 up=\d+ down=\d+\n$",
        )

    def test_connect_opens_a_tunnel_and_passes_early_bytes(self) -> None:
        self.serve(b"server-hello")
        answer = self.ask(b"CONNECT mirror.example:443 HTTP/1.1\r\n\r\nclient-hello")
        self.assertEqual(
            answer, b"HTTP/1.1 200 Connection established\r\n\r\nserver-hello"
        )
        self.assertEqual(self.received, b"client-hello")

    def test_a_host_off_the_list_gets_403_and_a_log_line(self) -> None:
        answer = self.ask(b"CONNECT example.com:443 HTTP/1.1\r\n\r\n")
        self.assertTrue(answer.startswith(b"HTTP/1.1 403 Forbidden\r\n"))
        self.assertIn(b"example.com is not on this profile's allow-list", answer)
        self.assertIn("deny  CONNECT example.com:443", Path(self.log).read_text())


if __name__ == "__main__":
    unittest.main()
