"""What to improve: complicated functions, large files and uses against the others."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

from click.testing import CliRunner

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli import code_advice
from cli.code_advice import COMPLEX, LARGE, Advice, advise, as_data, as_lines
from cli.code_inside import look_inside
from cli.code_map import map_command, read_map
from cli.serve.engine import ChatSessionEngine


def hard(name: str, complexity: int) -> str:
    """A function with that complexity, which is 1 plus its decisions."""
    return f"def {name}(x):\n" + "    if x:\n        x = 1\n" * (complexity - 1) + "    return x\n\n\n"  # fmt: skip


class AdviceTest(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.git("init", "-q", "-b", "main")

    def git(self, *args: str, date: str = "") -> None:
        subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=self.root, check=True, capture_output=True, timeout=30,
            env={**os.environ, **({"GIT_COMMITTER_DATE": date} if date else {})},
        )  # fmt: skip

    def write(self, path: str, text: str, commits: int = 1) -> None:
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        for at in range(commits):
            file.write_text(f"{text}# {at}\n", encoding="utf-8")
            self.git("add", "-A")
            self.git("commit", "-qm", "x")

    def cli(self, *args: str, at: str = "") -> tuple[int, str]:
        result = CliRunner().invoke(map_command, [str(self.root / at), *args])
        return result.exit_code, result.output

    def test_functions_that_are_complicated_and_change_often_come_first(self) -> None:
        self.write(
            "src/calm.py", hard("worst", COMPLEX * 2) + hard("fine", COMPLEX - 1)
        )
        self.write("src/busy.py", "\n" + hard("edge", COMPLEX), commits=5)
        self.write("tests/test_it.py", hard("test_all", COMPLEX * 3), commits=6)
        found = advise(self.root)
        self.assertEqual([(at.path, at.name, at.line, at.lines, at.complexity, at.commits, at.more) for at in found.functions], [
            ("src/busy.py", "edge", 2, 2 * COMPLEX, COMPLEX, 5, 0),
            ("src/calm.py", "worst", 1, 4 * COMPLEX, 2 * COMPLEX, 1, 0),
        ])  # fmt: skip
        self.assertEqual((found.files, found.uses, found.unplaced, found.cut), ([], [], [], False))  # fmt: skip

    def test_code_that_has_no_row_of_its_own_counts_for_what_is_around_it(self) -> None:
        inner = "        " + hard("deep", COMPLEX).strip().replace("\n", "\n        ")
        self.write("A.PY", f"class One:\n    class Two:\n{inner}\n\n\nfor at in 1, 2:\n{inner}\n")  # fmt: skip
        found = advise(self.root)
        self.assertEqual([(at.name, at.kind) for at in found.functions], [("One", "class"), ("", "rest")])  # fmt: skip
        text = "\n".join(as_lines(found, 5))
        self.assertIn("  One (class): complexity", text)
        self.assertIn("  (outside functions): complexity", text)

    def test_the_numbers_are_those_of_the_inside_of_the_file(self) -> None:
        for name, end in (("a.py", "\r\r\n"), ("b.py", "\r\n"), ("c.py", "\n")):
            text = "x = 1\n" + hard("one", COMPLEX)
            (self.root / name).write_bytes(text.replace("\n", end).encode())
        found = advise(self.root)
        self.assertEqual([(at.path, at.line, at.lines) for at in found.functions], [(name, 2, 2 * COMPLEX) for name in ("a.py", "b.py", "c.py")])  # fmt: skip
        for at in found.functions:
            part = next(part for part in look_inside(self.root, at.path).parts if part.name == at.name)  # fmt: skip
            self.assertEqual((part.line, part.lines, part.complexity), (at.line, at.lines, at.complexity))  # fmt: skip

    def test_one_file_does_not_fill_the_list(self) -> None:
        self.write("a.py", "".join(hard(f"f{at}", COMPLEX + at) for at in range(5)))
        found = advise(self.root)
        self.assertEqual([(at.name, at.more) for at in found.functions], [("f4", 2), ("f3", 2), ("f2", 2)])  # fmt: skip
        text = "\n".join(as_lines(found, 20))
        self.assertEqual(text.count("and 2 more like it in this file"), 1)
        self.assertLess(text.index("f2:"), text.index("and 2 more"))

    def test_large_files_of_any_language(self) -> None:
        self.write("big.js", "x();\n" * (LARGE - 1), commits=2)
        self.write("bigger.py", "x = 1\n" * LARGE)
        self.write("small.py", "x = 1\n" * (LARGE - 2))
        self.write("tests/big.py", "x = 1\n" * LARGE)
        found = advise(self.root)
        self.assertEqual([(at.path, at.lines, at.commits) for at in found.files], [("big.js", LARGE, 2), ("bigger.py", LARGE + 1, 1)])  # fmt: skip

    def folders(self) -> None:
        """app uses base twice, base uses app once; the files beside them use both ways."""
        self.write("src/app/a.py", "from base.b import one, two\n\n\ndef go():\n    one(two())\n\n\ndef stop():\n    pass\n")  # fmt: skip
        self.write("src/base/b.py", "from app.a import stop\n\n\ndef one(x=1):\n    stop()\n\n\ndef two():\n    pass\n")  # fmt: skip
        self.write("src/make.py", "from app.kinds.k import kind\n\n\ndef shared():\n    kind()\n")  # fmt: skip
        self.write("src/app/kinds/k.py", "from make import shared\n\n\ndef kind():\n    shared()\n")  # fmt: skip

    def test_uses_against_the_others_but_not_those_of_files_beside_them(self) -> None:
        self.folders()
        found = advise(self.root)
        self.assertEqual([(at.folder, at.user, at.used, at.count, at.against, at.new) for at in found.uses], [("src", "base", "app", 1, True, False)])  # fmt: skip
        self.assertEqual(found.uses[0].places, [("src/base/b.py", "one", "src/app/a.py", "stop")])  # fmt: skip
        self.assertIn("  base -> app in src, 1 use\n    src/base/b.py: one uses stop of src/app/a.py", "\n".join(as_lines(found, 5)))  # fmt: skip

    def test_the_use_with_the_fewest_places_comes_first(self) -> None:
        self.folders()
        self.write("src/low/l.py", "from high.h import a, b\n\n\ndef one():\n    a()\n    b()\n")  # fmt: skip
        self.write("src/high/h.py", "from low.l import one\n\n\ndef a():\n    one()\n\n\ndef b():\n    one()\n\n\ndef c():\n    one()\n")  # fmt: skip
        found = advise(self.root)
        self.assertEqual([(at.user, at.used, at.count) for at in found.uses], [("base", "app", 1), ("low", "high", 2)])  # fmt: skip

    def test_a_folder_shows_only_what_lies_in_it(self) -> None:
        self.folders()
        self.write("src/app/deep.py", hard("deep", COMPLEX))
        self.write("other.py", hard("other", COMPLEX))
        self.write("src/broken.py", "def (")
        found = advise(self.root / "src" / "app")
        self.assertEqual([at.path for at in found.functions], ["src/app/deep.py"])
        self.assertEqual((found.uses, found.unplaced), ([], []))
        self.assertEqual(len(advise(self.root / "src").uses), 1)

    def test_files_that_cannot_be_parsed_are_named_once(self) -> None:
        self.write("broken.py", "def (\n" + "    if x\n" * 20)
        self.write("tests/broken.py", "def (")
        found = advise(self.root)
        self.assertEqual((found.unplaced, found.functions), (["broken.py"], []))
        self.assertIn("not parsed, so something can be missing: broken.py", "\n".join(as_lines(found, 5)))  # fmt: skip

        names = as_lines(Advice(unplaced=[f"{at}.py" for at in range(7)]), 5)
        self.assertTrue(any(line.endswith("4.py and 2 more") for line in names))

    def test_it_says_when_there_is_more(self) -> None:
        self.write("a.py", hard("one", COMPLEX) + hard("two", COMPLEX))
        with unittest.mock.patch.object(code_advice, "_MOST", 1):
            found = advise(self.root)
        self.assertEqual((len(found.functions), found.cut), (1, True))
        self.assertIn("(there is more than was read or is shown)", as_lines(found, 5))
        with unittest.mock.patch.object(code_advice, "_MAX_SECONDS", -1.0):
            found = advise(self.root)
        self.assertEqual((found.functions, found.cut), ([], True))
        self.folders()
        with unittest.mock.patch.object(code_advice, "MAX_UNITS", 1):
            found = advise(self.root)
        self.assertEqual((found.uses, found.cut), ([], True))

    def test_each_part_that_was_not_read_counts(self) -> None:
        self.write("a.py", hard("one", COMPLEX))
        self.assertFalse(advise(self.root).cut)
        for name, change in {
            "read_map": lambda *args: replace(read_map(*args), cut=True),
            "read_texts": lambda *_args: iter([("a.py", None)]),
            "Code": lambda: SimpleNamespace(
                read=lambda *_args: ({}, {}, True), unread=[]
            ),
            "Links": lambda *_args: SimpleNamespace(users={}, cut=True),
        }.items():
            with (
                self.subTest(name),
                unittest.mock.patch.object(code_advice, name, change),
            ):
                self.assertTrue(advise(self.root).cut)

    def test_the_command(self) -> None:
        self.write("a.py", hard("one", COMPLEX) + hard("two", COMPLEX))
        code, text = self.cli("--improve", "--limit", "1")
        self.assertEqual(code, 0, text)
        self.assertIn(f"  one: complexity {COMPLEX}, {2 * COMPLEX} lines, 1 commit to its file\n    a.py:1\n  ... and 1 more", text)  # fmt: skip
        self.assertEqual(json.loads(self.cli("--improve", "--json")[1]), as_data(advise(self.root)))  # fmt: skip
        self.git("commit", "-q", "--amend", "--no-edit", date="2020-01-01T00:00:00Z")
        self.assertIn("0 commits", self.cli("--improve")[1])
        self.assertIn(
            "(no commits to these files since then)", self.cli("--improve")[1]
        )
        self.assertNotIn(
            "(no commits", self.cli("--improve", "--since", "2019-01-01")[1]
        )
        self.assertIn("1 commit ", self.cli("--improve", "--since", "2019-01-01")[1])
        for more in (["--folders"], ["--change", "changes"], ["--svg", "x.svg"]):
            code, text = self.cli("--improve", *more)
            self.assertEqual((code, "goes with" in text), (1, True), text)
        code, text = self.cli("--improve", at="a.py")
        self.assertEqual((code, "needs a folder" in text), (1, True), text)
        self.assertFalse((self.root / "x.svg").exists())

    def test_nothing_to_say_and_no_checkout(self) -> None:
        self.assertEqual(as_lines(Advice(), 5)[0], "nothing stands out here")
        with tempfile.TemporaryDirectory() as folder:
            result = CliRunner().invoke(map_command, [folder, "--improve"])
        self.assertEqual(result.exit_code, 1)
        self.assertNotIn("Traceback", result.output)

    def test_names_from_strangers_are_masked_and_visible(self) -> None:
        secret = "ghp_" + "a1B2" * 9
        self.write(f"{secret}\u202e.py", hard("one", COMPLEX))
        found = advise(self.root)
        self.assertNotIn(secret, json.dumps(as_data(found)))
        text = "\n".join(as_lines(found, 5))
        self.assertNotIn(secret, text)
        self.assertNotIn("\u202e", text)

    def test_the_app_gets_the_same(self) -> None:
        self.folders()
        engine = ChatSessionEngine(SimpleNamespace(project_root=str(self.root)))
        self.assertEqual(engine.improve(), as_data(advise(self.root)))


if __name__ == "__main__":
    unittest.main()
