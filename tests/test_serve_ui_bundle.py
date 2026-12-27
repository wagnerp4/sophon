"""The workspace page's files: no inline script or style, no outside URLs, no HTML sinks, and only
allow-listed files referenced. These are the rules that keep model text from running as markup."""

from __future__ import annotations

import re
import sys
import unittest
from html.parser import HTMLParser
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
_SRC = ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.serve.static import _ASSETS, STATIC_DIR, read_asset

HTML_SINKS = (
    "innerHTML",
    "outerHTML",
    "insertAdjacentHTML",
    "document.write",
    "eval(",
    "new Function",
    'setAttribute("style"',
    "setAttribute('style'",
)
URL_PATTERN = re.compile(r"(https?:)?//[a-zA-Z0-9]", re.IGNORECASE)


def _static_text_files() -> list[Path]:
    return sorted(
        p
        for p in STATIC_DIR.rglob("*")
        if p.is_file() and p.suffix in {".html", ".css", ".js"}
    )


class _Refs(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.scripts_inline = 0
        self.attributes_on = []
        self.inline_styles = []
        self.refs: list[str] = []

    def handle_starttag(self, tag: str, attrs) -> None:
        for name, value in attrs:
            if name.startswith("on"):
                self.attributes_on.append((tag, name))
            if name == "style":
                self.inline_styles.append(tag)
            if name in {"src", "href"} and value:
                self.refs.append(value)
        if tag == "script" and not any(name == "src" for name, _ in attrs):
            self.scripts_inline += 1


class UiBundleTests(unittest.TestCase):
    def test_every_file_of_the_page_is_served(self) -> None:
        for path in _static_text_files():
            name = "/" + path.relative_to(STATIC_DIR).as_posix()
            with self.subTest(name):
                served = read_asset("/" if name == "/index.html" else name)
                self.assertEqual(served[0] if served else None, path.read_bytes())

    def setUp(self) -> None:
        self.index = (STATIC_DIR / "index.html").read_text(encoding="utf-8")
        self.parser = _Refs()
        self.parser.feed(self.index)

    def test_the_page_has_no_inline_script_handlers_or_styles(self) -> None:
        self.assertEqual(self.parser.scripts_inline, 0)
        self.assertEqual(self.parser.attributes_on, [])
        self.assertEqual(self.parser.inline_styles, [])

    def test_every_referenced_file_is_allow_listed_and_present(self) -> None:
        allowed_paths = set(_ASSETS)
        for ref in self.parser.refs:
            if ref.startswith("#"):
                continue  # a fragment inside this page, such as the skip link
            with self.subTest(ref=ref):
                self.assertFalse(ref.startswith(("http:", "https:", "//")), ref)
                served = "/" + ref.lstrip("/")
                self.assertIn(served, allowed_paths)
                self.assertTrue((STATIC_DIR / served.lstrip("/")).is_file(), served)

    def test_no_file_names_an_outside_url(self) -> None:
        for path in _static_text_files():
            with self.subTest(file=path.name):
                text = path.read_text(encoding="utf-8")
                self.assertIsNone(
                    URL_PATTERN.search(text), f"{path.name} names an outside URL"
                )

    def test_no_script_writes_markup_from_text(self) -> None:
        for path in _static_text_files():
            if path.suffix != ".js":
                continue
            text = path.read_text(encoding="utf-8")
            for sink in HTML_SINKS:
                with self.subTest(file=path.name, sink=sink):
                    self.assertNotIn(sink, text)

    def test_the_stylesheet_loads_nothing(self) -> None:
        css = (STATIC_DIR / "app.css").read_text(encoding="utf-8")
        self.assertNotIn("@import", css)
        self.assertNotIn("url(", css)
        self.assertNotIn("@font-face", css)


if __name__ == "__main__":
    unittest.main()
