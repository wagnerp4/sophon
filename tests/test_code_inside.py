"""One Python file from the inside: its functions, their users, and what a change does to them."""

from __future__ import annotations

import json
import random
import subprocess
import sys
import tempfile
import unittest
import unittest.mock
from pathlib import Path

from click.testing import CliRunner

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli import code_inside
from cli.change_impact import impact
from cli.code_inside import Inside, Part, as_data, as_lines, look_inside
from cli.code_map import map_command
from cli.serve.engine import ChatSessionEngine
from integrations.git_diff import (
    Diff,
    DiffError,
    FileDiff,
    Hunk,
    Line,
    parse_diff,
    uncommitted,
)

_LIB = '''"""Reads things."""

import os

LIMIT = 3


@cached
def load(path):
    if path and LIMIT:
        return os.path.join(path, "x")
    return helper(path)


def helper(path):
    return path


class Store:
    size = LIMIT

    def __init__(self):
        self.path = load("a")

    @property
    def name(self):
        return self.path

    @name.setter
    def name(self, value):
        self.path = value


def lonely():
    return 1
'''


class Project(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.git("init", "-q", "-b", "main")
        self.write("pkg/lib.py", _LIB)
        self.write("pkg/app.py", "from lib import load, Store\n\n\ndef main():\n    Store()\n    return load(1)\n")  # fmt: skip
        self.write("tests/test_lib.py", "from pkg.lib import helper\n\n\ndef test_it():\n    helper(1)\n")  # fmt: skip
        self.commit()

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=self.root, check=True, capture_output=True, text=True, timeout=30,
        ).stdout  # fmt: skip

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-qm", "x")

    def write(self, name: str, text: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def look(self, path: str = "pkg/lib.py", change: str | None = None) -> Inside:
        diff = None if change is None else parse_diff(change)
        return look_inside(self.root, path, diff)

    def change(self, **files: str | None) -> str:
        """The diff of a change that is not checked out here."""
        for name, text in files.items():
            path = self.root / f"{name.replace('__', '/')}.py"
            path.unlink() if text is None else self.write(f"{name.replace('__', '/')}.py", text)  # fmt: skip
        self.git("add", "-A")
        diff = self.git("diff", "--cached", "--find-renames")
        self.git("reset", "-q", "--hard")
        return diff


def by_name(found: Inside) -> dict[str, Part]:
    return {part.name: part for part in found.parts}


class PartsTests(Project):
    def test_each_function_and_what_is_outside_of_them(self) -> None:
        found = self.look()
        self.assertEqual(
            [(part.name, part.kind, part.line, part.lines) for part in found.parts],
            [
                ("", "rest", 1, 13),
                ("load", "function", 8, 5),
                ("helper", "function", 15, 2),
                ("Store", "class", 19, 5),
                ("Store.__init__", "function", 22, 2),
                ("Store.name", "function", 25, 6),
                ("lonely", "function", 34, 2),
            ],
        )
        self.assertEqual(sum(part.lines for part in found.parts), found.lines)
        self.assertEqual(found.lines, len(_LIB.splitlines()))
        self.assertEqual(by_name(found)["load"].complexity, 3)
        self.assertEqual(by_name(found)["helper"].complexity, 1)
        self.assertTrue(found.fits)
        self.assertFalse(found.cut)

    def test_who_uses_a_part(self) -> None:
        parts = by_name(self.look())
        # Those in the same file first.
        users = [("pkg/lib.py", "Store.__init__", True), ("pkg/app.py", "main", True)]
        self.assertEqual(parts["load"].used_by, users)
        self.assertEqual((parts["load"].users, parts["load"].tests), (2, 0))
        self.assertEqual((parts["helper"].users, parts["helper"].tests), (1, 1))
        self.assertEqual(parts["helper"].used_by[-1][0], "tests/test_lib.py")
        self.assertEqual((parts["lonely"].users, parts["lonely"].tests), (0, 0))
        # A constant belongs to the rest of the file.
        users = {who for _, who, _ in parts[""].used_by}
        self.assertEqual(users, {"load", "Store"})

    def test_links_name_places_in_the_list(self) -> None:
        found = self.look()
        names = [part.name for part in found.parts]
        links = {(names[start], names[to]) for start, to, _ in found.links}
        self.assertEqual(
            links,
            {("load", ""), ("Store", ""), ("load", "helper"), ("Store.__init__", "load")},
        )  # fmt: skip

    def test_what_no_test_leads_to(self) -> None:
        parts = by_name(self.look())
        self.assertTrue(parts["helper"].tested)
        self.assertFalse(parts["lonely"].tested)
        with unittest.mock.patch.object(code_inside, "_MAX_SECONDS", -1.0):
            self.assertRaises(DiffError, self.look)  # nothing was read

    def test_the_time_limit_is_named(self) -> None:
        def late(links: code_inside.Links) -> bool:
            links.cut = True
            return True

        with unittest.mock.patch.object(code_inside.Links, "late", late):
            self.assertTrue(self.look().cut)
        found = look_inside(self.root, "pkg/lib.py", Diff([], True))
        self.assertTrue(found.cut)
        self.assertIn("more than was read", "\n".join(as_lines(found, 20)))

    def test_code_outside_functions_runs_with_any_of_them(self) -> None:
        parts = by_name(self.look())
        self.assertIs(parts[""].tested, True)
        self.write("pkg/one.py", "print(1)\n\n\nclass A:\n    x = 1\n\n    def go(self): pass\n\n\nclass B:\n    def no(self): pass\n")  # fmt: skip
        self.assertEqual([part.tested for part in self.look("pkg/one.py").parts], [None, False, False, False, False])  # fmt: skip
        self.write("tests/test_one.py", "def test_it(one):\n    one.go()\n")
        parts = by_name(self.look("pkg/one.py"))
        self.assertEqual({name: part.tested for name, part in parts.items()}, {"": True, "A": True, "A.go": True, "B": False, "B.no": False})  # fmt: skip

    def test_each_special_method_has_the_users_of_its_class(self) -> None:
        names = ["init", "enter", "exit", "len", "iter", "eq", "repr", "hash"]
        self.write("pkg/one.py", "class C:\n" + "".join(f"    def __{name}__(self): pass\n" for name in names))  # fmt: skip
        self.write("pkg/app.py", "from one import C\n\n\ndef main():\n    C()\n")
        found = self.look("pkg/one.py")
        self.assertEqual([part.users for part in found.parts], [1] * 9)
        self.assertFalse(found.cut)
        with unittest.mock.patch.object(code_inside, "_MAX_SPECIAL", 3):
            found = self.look("pkg/one.py")
        self.assertEqual([part.users for part in found.parts], [1] * 4 + [0] * 5)
        self.assertTrue(found.cut)

    def test_inner_functions_count_for_what_is_around_them(self) -> None:
        deep = "def deep(x):\n{0}    if x:\n{0}        if x: pass\n"
        self.write("pkg/one.py", "class O:\n    class I:\n        " + deep.format("        ") + "for a in b:\n    " + deep.format("    ") + "if a:\n    def own(x): return 1 if x else 2 if x else 3 if x else 4 if x else 5\n    class In:\n        def own(self, x): return 1 if x else 2 if x else 3 if x else 4 if x else 5\n")  # fmt: skip
        parts = by_name(self.look("pkg/one.py"))
        self.assertEqual({name: part.complexity for name, part in parts.items()}, {"O": 3, "own": 5, "In": 1, "In.own": 5, "": 3})  # fmt: skip

    def test_inner_functions_below_an_if(self) -> None:
        loop = "if a:\n    for b in c:\n        def deep(x): return 1 if x else 2 if x else 3\n"  # fmt: skip
        inside = "class A:\n    " + loop.replace("\n    ", "\n        ")
        self.write("pkg/one.py", loop + inside)
        parts = by_name(self.look("pkg/one.py"))
        self.assertEqual({name: part.complexity for name, part in parts.items()}, {"": 3, "A": 3})  # fmt: skip

    def test_a_property_counts_with_its_setter(self) -> None:
        getter = "class A:\n    @property\n    def x(self):\n        return self.y if self.y else 1\n\n"  # fmt: skip
        setter = "    @x.setter\n    def x(self, to):\n        self.y = to\n"
        self.write("pkg/one.py", getter + setter)
        part = by_name(self.look("pkg/one.py"))["A.x"]
        self.assertEqual((part.lines, part.complexity), (6, 2))
        self.commit()
        found = self.look("pkg/one.py", self.change(pkg__one=getter + setter.replace("= to", "= [to]")))  # fmt: skip
        self.assertEqual([part.name for part in found.parts if part.change], ["A.x"])

    def test_values_of_a_file_are_one_user(self) -> None:
        self.write("pkg/app.py", "from lib import lonely\n\nA = lonely()\nB = lonely()\nC, D = lonely(), 1\n")  # fmt: skip
        self.write("pkg/lib.py", _LIB + "\n\nE = lonely()\nF = lonely()\n")
        lonely = by_name(self.look())["lonely"]
        self.assertEqual(lonely.users, 2)
        self.assertEqual(sorted(lonely.used_by), [("pkg/app.py", "", True), ("pkg/lib.py", "", True)])  # fmt: skip

    def test_a_name_that_is_also_a_function_stays_a_user(self) -> None:
        self.write("pkg/app.py", "from lib import lonely\n\ntry:\n    go = None\nexcept OSError:\n    def go():\n        lonely()\n")  # fmt: skip
        self.assertEqual(by_name(self.look())["lonely"].used_by, [("pkg/app.py", "go", True)])  # fmt: skip

    def test_a_test_that_cannot_be_parsed_is_named(self) -> None:
        self.assertIs(by_name(self.look())["lonely"].tested, False)
        self.write("tests/broken_sample.py", "def (:\n")  # what a test reads, not a test
        self.assertIs(by_name(self.look())["lonely"].tested, False)
        for name in ("tests/test_bad.py", "tests/bad_test.py"):
            self.write(name, "def (:\n")
            found = self.look()
            self.assertEqual(found.unplaced, [name])
            self.assertEqual({part.tested for part in found.parts}, {None})
            (self.root / name).unlink()

    def test_a_broken_test_that_changes_is_named_once(self) -> None:
        self.write("tests/test_bad.py", "def (:\n")
        self.commit()
        found = self.look(change=self.change(tests__test_bad="def test_it(): pass\n"))
        self.assertEqual(found.unplaced, ["tests/test_bad.py"])

    def test_not_all_read_says_nothing_about_tests(self) -> None:
        with unittest.mock.patch("cli.change_impact._MAX_FILES", 2):
            found = self.look()
        self.assertTrue(found.cut)
        self.assertEqual({part.tested for part in found.parts}, {None})

    def test_what_changed_and_what_is_large_is_kept(self) -> None:
        text = (
            "def a(): return 1\ndef b():\n    c = 1\n    return c\ndef d(): return 1\n"
        )
        self.write("pkg/many.py", text)
        self.commit()
        with unittest.mock.patch.object(code_inside, "MAX_PARTS", 2):
            found = self.look("pkg/many.py", self.change(pkg__many=text.replace("def d(): return 1", "def d(): return 2")))  # fmt: skip
        self.assertEqual([part.name for part in found.parts], ["b", "d"])
        self.assertTrue(found.cut)
        with unittest.mock.patch.object(code_inside, "_MAX_LINKS", 2):
            found = self.look()
        self.assertEqual((len(found.parts), len(found.links)), (7, 2))
        self.assertTrue(found.cut)

    def test_large_files_are_shown_in_part(self) -> None:
        text = "def big():\n    a = 1\n    return a\n" + "".join(f"def f{at}(): return big()\n" for at in range(30))  # fmt: skip
        self.write("pkg/many.py", text)
        with (
            unittest.mock.patch.object(code_inside, "MAX_PARTS", 5),
            unittest.mock.patch.object(code_inside, "_MAX_LINKS", 2),
        ):
            found = self.look("pkg/many.py")
        self.assertEqual([part.name for part in found.parts], ["big", "f0", "f1", "f2", "f3"])  # fmt: skip
        self.assertTrue(found.cut)
        self.assertEqual(found.links, [(1, 0, True), (2, 0, True)])
        self.assertEqual((found.parts[0].users, len(found.parts[0].used_by)), (30, 20))


class ChangeTests(Project):
    def test_new_changed_and_removed(self) -> None:
        text = _LIB.replace("return path\n", "return [path]\n").replace("def lonely", "def other").replace("return self.path\n", "return self.path\n\n")  # fmt: skip
        found = self.look(change=self.change(pkg__lib=text))
        changes = {name: part.change for name, part in by_name(found).items() if part.change}  # fmt: skip
        self.assertEqual(changes, {"helper": "changed", "other": "new"})
        self.assertEqual(found.removed, ["lonely"])
        self.assertEqual((self.root / "pkg/lib.py").read_text(encoding="utf-8"), _LIB)

    def test_a_constant_and_a_class_value(self) -> None:
        for old, new, name in (("= 3", "= 4", ""), ("size =", "large =", "Store")):
            with self.subTest(name):
                found = self.look(change=self.change(pkg__lib=_LIB.replace(old, new)))
                self.assertEqual([part.name for part in found.parts if part.change], [name])  # fmt: skip

    def test_users_are_those_after_the_change(self) -> None:
        change = self.change(pkg__app="from lib import lonely\nlonely()\n")
        parts = by_name(self.look(change=change))
        self.assertEqual(parts["lonely"].used_by, [("pkg/app.py", "", True)])
        self.assertEqual({part.change for part in parts.values()}, {""})

    def test_a_moved_file_is_found_by_both_names(self) -> None:
        change = self.change(pkg__lib=None, pkg__store=_LIB.replace("return 1", "return 2"))  # fmt: skip
        self.assertIn("rename from", change)
        for path in ("pkg/lib.py", "pkg/store.py"):
            found = self.look(path, change)
            self.assertEqual(found.path, "pkg/store.py")
            self.assertEqual([part.name for part in found.parts if part.change], ["lonely"])  # fmt: skip

    def test_a_new_file_where_another_one_was(self) -> None:
        change = self.change(pkg__lib=None, pkg__store=_LIB)
        new = self.change(pkg__fresh="def a(): return 1\n")
        found = self.look(change=change + new.replace("pkg/fresh.py", "pkg/lib.py"))
        self.assertEqual((found.path, found.lines), ("pkg/lib.py", 1))

    def test_a_new_and_a_deleted_file(self) -> None:
        found = self.look("pkg/new.py", self.change(pkg__new="def a(): return 1\n"))
        self.assertEqual([part.change for part in found.parts], ["new"])
        with self.assertRaisesRegex(DiffError, "deletes"):
            self.look(change=self.change(pkg__lib=None))

    def test_a_change_that_repairs_a_broken_file(self) -> None:
        self.write("pkg/lib.py", "def (:\n")
        self.commit()
        found = self.look(change=self.change(pkg__lib="def a(): return 1\n"))
        self.assertEqual([part.change for part in found.parts], ["changed"])

    def test_a_repaired_file_marks_only_the_repair(self) -> None:
        good = "def f(): return 1\n\ndef h(): return 2\n\n"
        self.write("pkg/lib.py", good + "def x(:\n    pass\n")
        self.commit()
        found = self.look(change=self.change(pkg__lib=good + "def x():\n    pass\n"))
        self.assertEqual({part.name: part.change for part in found.parts}, {"f": "", "h": "", "x": "changed", "": ""})  # fmt: skip

    def test_another_file_that_does_not_fit_is_named(self) -> None:
        change = self.change(pkg__app="from lib import lonely\nlonely()\n")
        self.write("pkg/app.py", "def other():\n    return 5\n")
        found = self.look(change=change)
        self.assertEqual((found.unplaced, found.fits), (["pkg/app.py"], True))
        self.assertEqual({part.tested for part in found.parts}, {None})
        self.assertIn("uses can be missing: pkg/app.py", "\n".join(as_lines(found, 5)))
        self.assertEqual(as_data(found)["unplaced"], ["pkg/app.py"])

    def test_a_file_that_starts_with_a_byte_order_mark(self) -> None:
        self.write("pkg/new.py", "\ufeffdef f(): return 1\n")
        change = uncommitted(self.root)
        self.assertEqual([part.change for part in look_inside(self.root, "pkg/new.py", change).parts], ["new"])  # fmt: skip
        self.assertEqual(look_inside(self.root, "pkg/lib.py", change).unplaced, [])
        self.commit()
        diff = self.change(pkg__new="\ufeffdef f(): return 2\n")
        found = self.look("pkg/new.py", diff)
        self.assertEqual([part.change for part in found.parts], ["changed"])
        self.assertTrue(found.fits)
        marked = self.change(pkg__lib="\ufeff" + _LIB.replace("Reads", "Writes"))
        self.write("pkg/lib.py", "\ufeff" + _LIB.replace("Reads", "Writes"))
        self.assertTrue(self.look(change=marked).fits)
        new = self.change(pkg__other="\ufeffdef f(): return 1\n")  # which is not here
        found = self.look("pkg/other.py", new)
        self.assertEqual([part.name for part in found.parts], ["f"])

    def test_an_empty_file_that_changes_counts_as_followed(self) -> None:
        self.write("more/__init__.py", "")
        self.commit()
        changes = {
            "deleted": ["rm", "-q", "more/__init__.py"],
            "moved": ["mv", "more", "other"],
            "mode": ["update-index", "--chmod=+x", "more/__init__.py"],
        }
        for name, command in changes.items():
            with self.subTest(name):
                self.git(*command)
                diff = parse_diff(self.git("diff", "--cached", "--find-renames"))
                self.git("reset", "-q", "--hard")
                self.assertEqual(len(diff.files), 1)
                found = look_inside(self.root, "pkg/lib.py", diff)
                self.assertEqual(found.unplaced, [])
                self.assertIs(by_name(found)["lonely"].tested, False)
                self.assertEqual(impact(self.root, diff).unplaced, [])

    def test_a_link_that_becomes_a_file(self) -> None:
        link = self.root / "pkg/ln.py"
        link.symlink_to("lib.py")
        self.commit()
        link.unlink()
        self.write("pkg/ln.py", "def f(): return 1\n")
        found = look_inside(self.root, "pkg/ln.py", uncommitted(self.root))
        self.assertEqual([part.change for part in found.parts], ["new"])

    def test_a_moved_file_that_is_not_here(self) -> None:
        change = self.change(pkg__lib=None, pkg__new=_LIB)
        self.assertNotIn("@@", change)
        (self.root / "pkg/lib.py").unlink()
        with self.assertRaisesRegex(DiffError, "not here"):
            self.look("pkg/new.py", change)

    def test_an_empty_file_that_only_moves(self) -> None:
        self.write("pkg/empty.py", "")
        self.commit()
        change = self.change(pkg__empty=None, pkg__other="")
        self.write("pkg/other.py", "")
        with self.assertRaisesRegex(DiffError, "empty, .* or not here"):
            self.look("pkg/other.py", change)

    def test_a_new_file_without_text_to_show(self) -> None:
        self.write("pkg/empty.py", "")
        self.write("pkg/binary.py", "a = 1\0")
        self.write("pkg/large.py", "a = 1\n" * 400_000)
        (self.root / "pkg/link.py").symlink_to("lib.py")
        diff = uncommitted(self.root)
        for name in ("empty", "binary", "large", "link"):
            with self.subTest(name), self.assertRaisesRegex(DiffError, "empty, too large or not text"):  # fmt: skip
                look_inside(self.root, f"pkg/{name}.py", diff)

    def test_a_file_that_is_not_here(self) -> None:
        change = self.change(pkg__lib=_LIB.replace("return 1", "return 2"))
        (self.root / "pkg/lib.py").unlink()
        with self.assertRaisesRegex(DiffError, "not here"):
            self.look(change=change)
        # The old name counts only for a file that moved.
        with self.assertRaisesRegex(DiffError, "only Python"):
            self.look("", change)

    def test_a_change_that_does_not_fit_says_so(self) -> None:
        change = self.change(pkg__lib=_LIB.replace("return 1", "return 2"))
        self.write("pkg/lib.py", "def all_new():\n    return 0\n")
        found = self.look(change=change)
        self.assertEqual((found.fits, found.unplaced), (False, []))
        self.assertIn("differs too much", "\n".join(as_lines(found, 20)))


class RefusedTests(Project):
    def test_files_that_cannot_be_shown(self) -> None:
        self.write("pkg/broken.py", "def (:\n")
        self.write("pkg/long.py", "a = 1\n" * 60_000)
        self.write(".gitignore", "hidden.py\n")
        self.write("hidden.py", "a = 1\n")
        self.write("pkg/empty.py", "")
        for path, reason in (
            ("pkg/broken.py", "parsed"),
            ("pkg/long.py", "too long"),
            ("notes.md", "only Python"),
            ("", "only Python"),
            ("pkg/empty.py", "empty"),
            ("hidden.py", "not in this project"),
            ("../lib.py", "not in this project"),
            ("/etc/x.py", "not in this project"),
            ("pkg/\0.py", "not in this project"),
        ):
            with self.subTest(path), self.assertRaisesRegex(DiffError, reason):
                self.look(path)

    def test_an_empty_file(self) -> None:
        self.write("pkg/one.py", "\n")
        found = self.look("pkg/one.py")
        self.assertEqual([part.kind for part in found.parts], ["rest"])
        self.assertEqual(as_lines(found, 5)[0], "pkg/one.py: 1 line, 1 part")

    def test_random_code_and_changes_raise_nothing_else(self) -> None:
        pick = random.Random(7)
        blocks = [
            "def a(x):\n    return b(x)", "class A(B):\n    def a(self):\n        self.b()", "a = b = 1",
            "class B: x: int = 3", "if x:\n    def b(): pass\nelse:\n    class b: pass", "\x0c", "é = a",
            "from lib import *", "try: pass\nfinally: a()", "async def b():\n    await a()", "\r", "",
            "class A:\n    @property\n    def a(self): return a\n    @a.setter\n    def a(self, x): b.a = x",
        ]  # fmt: skip
        lines = [*"\n".join(blocks).split("\n"), "def (", '"""']
        code = code_inside.Code()
        opened = 0
        for _ in range(120):
            self.write("pkg/lib.py", "\n".join(pick.choices(blocks, k=pick.randint(0, 6)) + pick.choices(["", "def ("], [9, 1])))  # fmt: skip
            hunks = [
                Hunk("", [Line(pick.choice(" +-"), pick.choice(lines), pick.randint(1, 9), pick.randint(1, 9)) for _ in range(pick.randint(0, 5))])
                for _ in range(pick.randint(0, 3))
            ]  # fmt: skip
            status = pick.choice(["changed", "added", "renamed", "deleted"])
            old = pick.choice(["pkg/lib.py", "pkg/app.py", "gone.py"])
            diff = Diff([FileDiff("pkg/lib.py", status, old, hunks=hunks)], False)
            try:
                found = look_inside(self.root, "pkg/lib.py", pick.choice([None, diff]), code)  # fmt: skip
            except DiffError:
                continue
            opened += 1
            json.dumps(as_data(found))
            as_lines(found, 3)
            for start, to, _ in found.links:
                self.assertNotEqual(found.parts[start], found.parts[to])
        self.assertGreater(opened, 40)


class ShownTests(Project):
    def run_map(self, *args: str) -> str:
        result = CliRunner().invoke(map_command, list(args))
        return f"{result.exit_code}\n{result.output}"

    def test_the_command(self) -> None:
        self.write("pkg/lib.py", _LIB.replace("return path\n", "return [path]\n"))
        path = str(self.root / "pkg/lib.py")
        out = self.run_map(path, "--change", "changes", "--limit", "2")
        self.assertTrue(out.startswith("0\npkg/lib.py: 35 lines, 7 parts"), out)
        self.assertRegex(out, r"\* helper +15 +2 +1 +1 +1\n")
        self.assertIn("... and 5 more", out)
        self.assertLessEqual(max(map(len, out.split("\n"))), 80)
        data = json.loads(self.run_map(path, "--json").partition("\n")[2])
        self.assertEqual(data["path"], "pkg/lib.py")
        out = self.run_map(path)
        self.assertRegex(out, r"  lonely +34 +2 +1 +0 +none\n")
        self.assertIn("none: no test leads to it", out)
        self.assertEqual({part["change"] for part in data["parts"]}, {""})

    def test_a_file_that_only_the_change_has(self) -> None:
        self.git("switch", "-q", "-c", "more")
        self.write("new/deep.py", "def a(): return 1\n")
        self.commit()
        path = self.root / "new/deep.py"
        path.unlink()
        path.parent.rmdir()
        self.assertIn("* a ", self.run_map(str(path), "--change", "branch"))
        self.assertIn("does not exist", self.run_map(str(path)))

    def test_a_name_typed_in_another_case(self) -> None:
        path = self.root / "PKG/Lib.py"
        if not path.exists():
            self.skipTest("this file system tells upper from lower case")
        self.assertIn("pkg/lib.py: 35 lines", self.run_map(str(path)))

    def test_wrong_options(self) -> None:
        path = str(self.root / "pkg/lib.py")
        self.write("notes.md", "text")
        (self.root / "loop").symlink_to("loop")
        for args, reason in (
            ((path, "--svg", str(self.root / "a.svg")), "draws a folder"),
            ((path, "--change", "nonsense"), "usage"),
            ((str(self.root), "--change", "changes"), "needs a file"),
            ((str(self.root / "notes.md"),), "only Python"),
            ((str(self.root / "a.py"),), "does not exist"),
            ((str(self.root / f"{'a' * 300}.py"),), "does not exist"),
            (
                (str(self.root / f"{'a' * 300}.py"), "--change", "changes"),
                "not in this project",
            ),
            ((str(self.root / "loop/a.py"), "--change", "changes"), "cannot read"),
            ((str(self.root / "loop"),), "only Python"),
        ):
            with self.subTest(reason):
                out = self.run_map(*args)
                self.assertTrue(out.startswith("1\n"), out)
                self.assertIn(reason, out)

    def test_secrets_and_control_characters_are_hidden(self) -> None:
        key = "ghp_" + "a1B2" * 10
        found = Inside(f"{key}.py", 1, unplaced=[f"{key}.py"], parts= [Part(key, "function", 1, 1, used_by=[(f"{key}.py", key, True)])], removed=[key])  # fmt: skip
        self.assertNotIn(key, json.dumps(as_data(found)))
        self.assertNotIn(key[:20], "\n".join(as_lines(found, 5)))
        found = Inside("a\x1b[31m.py", 1, [])
        self.assertNotIn("\x1b", "\n".join(as_lines(found, 5)))

    def test_the_engine_uses_the_change_that_is_shown(self) -> None:
        self.write("pkg/lib.py", _LIB.replace("return 1", "return 2"))
        engine = ChatSessionEngine(unittest.mock.Mock())
        with unittest.mock.patch.object(engine, "_root", return_value=self.root):
            engine.review("changes")
            with unittest.mock.patch("cli.review.read", side_effect=AssertionError):
                data = engine.inside("pkg/lib.py", "changes")
                plain = engine.inside("pkg/lib.py", "")
            self.assertEqual(
                engine.inside("pkg/app.py", "changes")["path"], "pkg/app.py"
            )
        self.assertEqual([part["name"] for part in data["parts"] if part["change"]], ["lonely"])  # fmt: skip
        self.assertEqual({part["change"] for part in plain["parts"]}, {""})
        self.assertIsInstance(data["links"][0], (list, tuple))


if __name__ == "__main__":
    unittest.main()
