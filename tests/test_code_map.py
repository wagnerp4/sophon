"""The code map: what is counted, how it is shown, and code that tries to break it."""

from __future__ import annotations

import json
import os
import random
import subprocess
import sys
import tempfile
import time
import unittest
import xml.etree.ElementTree as ET
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from click.testing import CliRunner

from cli import code_city, code_map
from cli.code_map import CodeMap, FileFacts, complexity
from integrations.git_diff import DiffError


class ComplexityTests(unittest.TestCase):
    def test_python_counts_the_most_complex_function(self) -> None:
        text = """
def a(x):
    if x and x > 1:
        return [y for y in x]
def b(x):
    for y in x:
        def inner():
            while y: pass
        try: pass
        except OSError: pass
"""
        self.assertEqual(complexity(text, "a.py"), (4, False))
        self.assertEqual(complexity("x = 1 if y else 2", "a.py"), (1, False))

    def test_other_languages_are_estimated(self) -> None:
        text = """function a() {
  if (x && y) { return "if if if"; } // if
}
function b() { for (;;) {} }
"""
        self.assertEqual(complexity(text, "a.js"), (3, True))
        self.assertEqual(complexity("def broken(:\n  if x", "a.py"), (2, True))

    def test_odd_code_never_raises_and_is_quick(self) -> None:
        rng = random.Random(3)
        pieces = ["def a():", "\n", " ", "if ", "(", ")", "[", "\"", "'", "\\", "//", "#", "\0", "\ud800", "class", "&&", "\t", "é"]  # fmt: skip
        for _ in range(10_000):
            text = "".join(rng.choice(pieces) for _ in range(rng.randrange(14)))
            for name in ("a.py", "a.js"):
                self.assertGreaterEqual(complexity(text, name)[0], 1)
        start = time.monotonic()
        for piece in (
            "(",
            '"',
            "'\\",
            "/",
            " #",
            "if ",
            "-",
            "x=[",
            "def a():\n ",
            "a.",
            "not ",
        ):
            complexity(piece * (400_000 // len(piece)), "a.py")
        self.assertLess(time.monotonic() - start, 20)


class MapTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "demo"
        self.root.mkdir()
        env = {
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
            "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
        }  # fmt: skip
        patch = mock.patch.dict(os.environ, env)
        patch.start()
        self.addCleanup(patch.stop)
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str) -> None:
        subprocess.run(
            ["git", "-C", str(self.root), *args], check=True, capture_output=True
        )

    def write(self, name: str, text: str, commit: bool = True) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        if commit:
            self.git("add", name)
            self.git("commit", "-q", "-m", name)

    def facts(self, folder: str = ".", **options: str) -> dict[str, tuple[int, int]]:
        found = code_map.read_map(self.root / folder, **options)
        return {file.path: (file.lines, file.commits) for file in found.files}

    def test_files_lines_and_commits_are_counted(self) -> None:
        self.write("src/a b.py", "1\n2")
        self.write("src/a b.py", "1\n2\n3\n")
        self.write("tests/é.py", "1\n")
        self.write("notes.md", "text\n")
        self.write("new.py", "1\n", commit=False)
        self.write(".gitignore", "skip.py\n")
        self.write("skip.py", "1\n", commit=False)
        self.write("gone.py", "1\n")
        (self.root / "gone.py").unlink()
        (self.root / "link.py").symlink_to("new.py")
        (self.root / "bin.py").write_bytes(b"\0")
        self.assertEqual(
            self.facts(), {"src/a b.py": (3, 2), "tests/é.py": (1, 1), "new.py": (1, 0)}
        )
        self.assertEqual(self.facts("src"), {"a b.py": (3, 2)})
        self.assertEqual(code_map.read_map(self.root / "src").name, "demo/src")

    def test_only_commits_since_the_date_count(self) -> None:
        with mock.patch.dict(
            os.environ, {"GIT_COMMITTER_DATE": "2020-01-01T00:00:00Z"}
        ):
            self.write("a.py", "1\n")
        self.assertIn(
            "(no commits since then)", code_map.table(code_map.read_map(self.root), 5)
        )
        self.write("a.py", "2\n")
        self.assertEqual(self.facts(since="2021-01-01"), {"a.py": (1, 1)})
        self.assertEqual(self.facts(since="2019-01-01"), {"a.py": (1, 2)})

    def test_a_project_without_commits_or_code(self) -> None:
        self.assertEqual(
            code_map.table(code_map.read_map(self.root), 5), ["no code files here"]
        )
        self.write("a.py", "1\n", commit=False)
        self.assertEqual(self.facts(), {"a.py": (1, 0)})
        with tempfile.TemporaryDirectory() as other, self.assertRaises(DiffError):
            code_map.read_map(Path(other))

    def test_settings_of_the_repo_run_nothing(self) -> None:
        mark = self.root / ".git" / "ran"
        script = self.root / ".git" / "evil"
        script.write_text(f"#!/bin/sh\ntouch '{mark}'\n", encoding="utf-8")
        script.chmod(0o755)
        self.write("a.py", "1\n")
        tree = subprocess.check_output(["git", "-C", str(self.root), "rev-parse", "HEAD^{tree}"], text=True).strip()  # fmt: skip
        signed = f"tree {tree}\nauthor t <t@t> 1790000000 +0000\ncommitter t <t@t> 1790000000 +0000\ngpgsig -----BEGIN PGP SIGNATURE-----\n x\n -----END PGP SIGNATURE-----\n\nm\n"
        commit = subprocess.check_output(["git", "-C", str(self.root), "hash-object", "-t", "commit", "-w", "--stdin"], input=signed, text=True).strip()  # fmt: skip
        self.git("reset", "-q", "--hard", commit)
        for key, value in (("log.showSignature", "true"), ("gpg.program", str(script)), ("diff.external", str(script)), ("core.fsmonitor", str(script)), ("core.pager", str(script))):  # fmt: skip
            self.git("config", key, value)
        mark.unlink(missing_ok=True)
        self.facts()
        self.assertFalse(mark.exists())

    def test_the_command_prints_a_table_json_and_a_picture(self) -> None:
        self.write("src/hot\x1b[31m.py", "def a(x):\n    if x: pass\n")
        self.write("src/web.js", "if (a) {}\n")
        run = CliRunner().invoke
        shown = run(code_map.map_command, [str(self.root)])
        self.assertEqual(shown.exit_code, 0, shown.output)
        self.assertIn(
            "demo",
            json.loads(run(code_map.map_command, [str(self.root), "--json"]).output)[
                "name"
            ],
        )
        self.assertIn("hot\\x1b[31m.py", shown.output)
        self.assertIn("~", shown.output)
        self.assertLessEqual(max(map(len, shown.output.split("\n"))), 80)
        picture = self.root / "city.svg"
        self.assertEqual(
            run(
                code_map.map_command, [str(self.root), "--svg", str(picture)]
            ).exit_code,
            0,
        )
        self.assertIn("demo: 2 files, 3 lines", picture.read_text(encoding="utf-8"))
        self.assertNotEqual(
            run(code_map.map_command, [tempfile.gettempdir()]).exit_code, 0
        )


class CityTests(unittest.TestCase):
    def test_a_hostile_name_stays_text(self) -> None:
        names = [
            "</title><script>x</script>",
            "a'\"&.py",
            "\u202e\x00\ud800.py",
            "x/" * 3000 + "deep.py",
            "a",
            "a/b.py",
        ]
        svg = code_city.draw(
            CodeMap("<b>&", "<i>", [FileFacts(name, 10, 2, 3) for name in names])
        )
        svg.encode("utf-8")
        root = ET.fromstring(svg)
        space = "{http://www.w3.org/2000/svg}"
        kinds = {node.tag.removeprefix(space) for node in root.iter()}
        self.assertEqual(kinds, {"svg", "title", "rect", "text", "g", "path"})
        self.assertEqual(len(root.findall(f"{space}g/{space}g")), len(names))

    def test_size_and_color_follow_the_numbers(self) -> None:
        small, large = FileFacts("a.py", 100, 1, 1), FileFacts("b.py", 900, 10, 60)
        shapes: list = []
        code_city._place(
            code_city._tree([small, large], "r"),
            code_city._Rect(0, 0, 100, 100),
            0,
            10,
            shapes,
        )
        found = {
            shape.file.path: shape
            for shape in shapes
            if isinstance(shape, code_city._Block)
        }
        area = {name: block.rect.w * block.rect.h for name, block in found.items()}
        self.assertAlmostEqual(area["b.py"] / area["a.py"], 9, delta=1)
        self.assertGreater(found["b.py"].height, found["a.py"].height * 5)
        svg = code_city.draw(CodeMap("r", "s", [small, large]))
        self.assertEqual(svg, code_city.draw(CodeMap("r", "s", [large, small])))
        for color in (code_city._COLORS[0], code_city._COLORS[-1]):
            self.assertIn(f"fill='{color}' stroke", svg)

    def test_a_large_project_is_drawn_in_part(self) -> None:
        files = [
            FileFacts(f"d{n % 40}/f{n}.py", n, n % 7, n % 60 + 1) for n in range(3500)
        ]
        svg = code_city.draw(CodeMap("r", "s", files))
        self.assertIn("(the 3,000 largest are drawn)", svg)
        self.assertEqual(svg.count("<g><title>"), 3000)


if __name__ == "__main__":
    unittest.main()
