"""Looking at a file of the project in the app: which files it shows, and how."""

from __future__ import annotations

import base64
import io
import json
import os
import random
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from serve_fakes import ScriptedEngine

from cli.serve import file_view
from cli.serve.app import ServeApp
from cli.serve.engine import ChatSessionEngine
from cli.serve.file_view import NoView
from cli.serve.security import TOKEN_HEADER, RequestRefused
from cli.serve.sessions import SessionStore
from cli.text_parts import part_with, text_part

PORT = 8123


class _Project(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.top = Path(folder.name).resolve()
        self.root = self.top / "project"
        for name, text in {
            "src/app.py": "import os\nprint(1)\n",
            "src/deep/other.py": "x = 1\n",
            "a/same.py": "a\n",
            "b/same.py": "b\n",
            "notes.txt": "no line end",
            ".env": "KEY=1",
            ".env.example": "KEY=\n",
        }.items():
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        (self.top / "outside.py").write_text("secret\n", encoding="utf-8")
        self.engine = ChatSessionEngine(SimpleNamespace(project_root=str(self.root)))

    def view(self, name: str, part: int = 1) -> dict:
        shown = self.engine.view_file(name, part)
        json.dumps(shown, ensure_ascii=False, allow_nan=False).encode("utf-8")
        return shown


class ViewTests(_Project):
    def test_a_source_file(self) -> None:
        expected = {
            "path": "src/app.py", "part": 1, "kind": "text", "text": "import os\nprint(1)\n",
            "line": 1, "lines": 2, "next": None,
        }  # fmt: skip
        for name in (
            "src/app.py",
            "./src/app.py",
            str(self.root / "src" / "app.py"),
            "app.py",
        ):
            self.assertEqual(self.view(name), expected, name)
        self.assertEqual(self.view("deep/other.py")["path"], "src/deep/other.py")
        self.assertEqual(self.view(".env.example")["text"], "KEY=\n")

    def test_what_is_not_shown(self) -> None:
        (self.root / "link.py").symlink_to(self.top / "outside.py")
        (self.root / "secrets").symlink_to(self.root / ".env")
        os.mkfifo(self.root / "pipe")
        (self.root / "data.bin").write_bytes(b"\0\1\2" * 50)
        same_case = (self.root / ".ENV").exists()  # as on most Macs and on Windows
        for name, reason in {
            "": "not the name",
            "x" * 2000: "not the name",
            "a\0b": "not the name",
            "gone.py": "not here",
            "src": "not here",
            "pipe": "not here",
            "same.py": "2 files",
            "../outside.py": "not in the project",
            str(self.top / "outside.py"): "not in the project",
            "link.py": "not in the project",
            ".env": "secrets",
            "secrets": "secrets",
            **({".ENV": "secrets", "./.Env": "secrets"} if same_case else {}),
            "data.bin": "binary",
        }.items():
            with self.assertRaisesRegex(NoView, reason, msg=name[:30]):
                self.view(name)

    def test_a_long_file_comes_in_parts(self) -> None:
        text = "".join(f"line {number}\n" for number in range(20_000))
        (self.root / "long.txt").write_text(text, encoding="utf-8")
        got, number, line = "", 1, 1
        while number is not None:
            shown = self.view("long.txt", number)
            self.assertEqual(shown["line"], line)
            got, number, line = (
                got + shown["text"],
                shown["next"],
                line + shown["text"].count("\n"),
            )
        self.assertEqual(got, text)
        with self.assertRaisesRegex(NoView, "part"):
            self.view("long.txt", 99)

    def test_the_part_with_a_line(self) -> None:
        text = "".join(f"line {number}\n" for number in range(1, 20_001)) + "end"
        (self.root / "long.txt").write_text(text, encoding="utf-8")
        for line in (1, 5_555, 19_999, 20_001):
            shown = self.engine.view_file("long.txt", 1, line)
            at = shown["text"].split("\n")[line - shown["line"]]
            self.assertEqual(at, "end" if line == 20_001 else f"line {line}")
            self.assertEqual(self.view("long.txt", shown["part"]), shown)
        self.assertEqual(self.engine.view_file("long.txt", 1, 10**8)["part"], 1)
        dice = random.Random(3)
        for _ in range(3000):
            text = "".join(dice.choices("ab\n", k=dice.randrange(30)))
            limit, line = dice.randrange(1, 8), dice.randrange(1, 12)
            found = text_part(text, part_with(text, line, limit), limit)
            if line <= text.count("\n") and line > 1:
                self.assertTrue(
                    found.first_line <= line <= found.last_line, (text, line)
                )

    def test_keys_are_masked(self) -> None:
        key = "sk-" + "a1B2c3D4" * 5
        (self.root / "conf.txt").write_text(f"key = {key}\n", encoding="utf-8")
        self.assertNotIn(key, self.view("conf.txt")["text"])

    def test_a_picture_and_documents(self) -> None:
        from PIL import Image

        Image.new("RGB", (40, 20), "red").save(self.root / "red.png")
        shown = self.view("red.png")
        self.assertEqual((shown["kind"], shown["next"]), ("image", None))
        self.assertTrue(base64.b64decode(shown["picture"]).startswith(b"\xff\xd8"))
        (self.root / "bad.png").write_bytes(b"\x89PNG\r\n\x1a\n" + b"x" * 40)
        with self.assertRaisesRegex(NoView, "cannot be shown"):
            self.view("bad.png")
        cell = {"cell_type": "code", "source": "print(7)", "outputs": []}
        book = {"nbformat": 4, "metadata": {}, "cells": [cell]}
        (self.root / "n.ipynb").write_text(json.dumps(book), encoding="utf-8")
        shown = self.view("n.ipynb")
        self.assertEqual(shown["kind"], "document")
        self.assertIn("print(7)", shown["text"])
        self.assertNotIn("raw=true", shown["text"])

    def test_the_next_part_of_a_document(self) -> None:
        cell = {"cell_type": "markdown", "source": "words " * 20}
        book = {"nbformat": 4, "metadata": {}, "cells": [cell] * 2000}
        (self.root / "long.ipynb").write_text(json.dumps(book), encoding="utf-8")
        shown = self.view("long.ipynb")
        self.assertEqual(shown["next"], 2)
        self.assertNotIn("editor_read", shown["text"])
        self.assertEqual(self.view("long.ipynb", 2)["part"], 2)

    def test_any_name_and_any_file(self) -> None:
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, timeout=30)
        dice = random.Random(11)
        parts = [
            "src",
            "app.py",
            "/",
            "..",
            ".",
            "~",
            "\0",
            "ü",
            " ",
            "\\",
            "a",
            "*",
            ":",
            "-",
            "\ud800",
            ".env",
        ]
        for _ in range(10_000):
            name = "".join(dice.choices(parts, k=dice.randrange(1, 7)))
            try:
                shown = file_view.view_file(
                    self.root,
                    name,
                    1,
                    lambda end: self.engine._file_names.ending(self.root, end),
                )
            except NoView as exc:
                str(exc).encode("utf-8")
                continue
            self.assertFalse(shown["path"].endswith(".env"), name)
            self.assertTrue((self.root / shown["path"]).is_file())
        for _ in range(500):
            data = bytes(
                dice.choices(b"\xff\xfe\0ab\n\r{}<%PDF-", k=dice.randrange(60))
            )
            (self.root / "any.txt").write_bytes(data)
            try:
                self.view("any.txt")
            except NoView:
                pass


class RouteTests(_Project):
    def test_the_route(self) -> None:
        def factory(bus: object, approvals: object) -> ScriptedEngine:
            engine = ScriptedEngine(bus, approvals)
            engine.view_file = self.engine.view_file
            return engine

        store = SessionStore(factory, approval_timeout_s=1)
        self.addCleanup(store.close)
        app = ServeApp(token="t" * 43, port=PORT, store=store)
        headers = {"Host": f"127.0.0.1:{PORT}", TOKEN_HEADER: "t" * 43}
        path = f"/api/sessions/{store.create().session_id}/file"

        def ask(method: str = "GET", **query: str) -> int:
            asked = {name: [value] for name, value in query.items()}
            try:
                return app.handle(method, path, asked, headers, io.BytesIO()).status
            except RequestRefused as exc:
                return exc.status

        self.assertEqual(ask(path="src/app.py"), 200)
        self.assertEqual(ask(path="src/app.py", part="2"), 400)
        self.assertEqual(ask(path="gone.py"), 400)
        self.assertEqual(ask(), 400)
        for part in ("0", "-1", "x", "", "²", "9" * 5000):
            self.assertEqual(ask(path="src/app.py", part=part), 400, part[:9])
        self.assertEqual(ask(path="src/app.py", line="2"), 200)
        self.assertEqual(ask(path="src/app.py", line="0"), 400)
        self.assertEqual(ask("POST", path="src/app.py"), 405)


if __name__ == "__main__":
    unittest.main()
