"""The native window's link policy: the app's own page stays, web links leave, the rest is refused."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.native.links import LinkAction, decide_link

PORT = 51234


class LinkPolicyTests(unittest.TestCase):
    def test_the_app_page_stays_in_the_window(self) -> None:
        url = f"http://127.0.0.1:{PORT}/?shell=app#token=abc"
        self.assertEqual(decide_link(url, PORT).action, LinkAction.STAY)

    def test_a_blank_page_stays(self) -> None:
        self.assertEqual(decide_link("about:blank", PORT).action, LinkAction.STAY)
        self.assertEqual(decide_link("", PORT).action, LinkAction.STAY)

    def test_another_site_opens_in_the_system_browser(self) -> None:
        decision = decide_link("https://example.org/docs?x=1", PORT)
        self.assertEqual(decision.action, LinkAction.OPEN_EXTERNAL)
        self.assertEqual(decision.url, "https://example.org/docs?x=1")

    def test_the_same_host_on_another_port_is_not_the_app(self) -> None:
        self.assertEqual(
            decide_link(f"http://127.0.0.1:{PORT + 1}/", PORT).action,
            LinkAction.OPEN_EXTERNAL,
        )

    def test_localhost_by_name_is_treated_as_another_site(self) -> None:
        self.assertEqual(
            decide_link(f"http://localhost:{PORT}/", PORT).action,
            LinkAction.OPEN_EXTERNAL,
        )

    def test_other_schemes_are_refused_not_opened(self) -> None:
        for url in (
            "file:///etc/passwd",
            "javascript:alert(1)",
            "mailto:a@example.org",
        ):
            with self.subTest(url=url):
                self.assertEqual(decide_link(url, PORT).action, LinkAction.REFUSE)


if __name__ == "__main__":
    unittest.main()
