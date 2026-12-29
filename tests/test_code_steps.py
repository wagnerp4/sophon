"""A change block by block: what is in each block, and which one comes first."""

from __future__ import annotations

import json
import random
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from collections import Counter
from pathlib import Path

from click.testing import CliRunner

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli import code_steps
from cli.code_inside import look_inside
from cli.code_steps import Change, Step, Steps, as_data, as_lines, steps_of, take
from cli.review import Review, read, review_command
from cli.serve.engine import ChatSessionEngine
from integrations.git_diff import Diff, FileDiff, Hunk, Line, parse_diff

_LIB = '''"""Reads things."""

LIMIT = 3


def load(path):
    if path and LIMIT:
        return path
    return helper(path)


def helper(path):
    return path


def old(path):
    return path


class Store:
    size = LIMIT

    def get(self):
        return load("a")


class Gone:
    def one(self):
        return 1
'''
_APP = """from lib import Gone, Store, load, old


def main():
    Store().get()
    return load(old(1))


def other():
    return load(2), Gone()
"""


class StepsTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.git("init", "-q", "-b", "main")
        self.write("pkg/lib.py", _LIB)
        self.write("pkg/app.py", _APP)
        self.write("tests/test_lib.py", "from pkg.lib import load\n\n\ndef test_load():\n    load(1)\n")  # fmt: skip
        self.git("add", "-A")
        self.git("commit", "-qm", "x")

    def git(self, *args: str) -> str:
        done = subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=self.root,
            check=True,
            capture_output=True,
            text=True,
            timeout=30,
        )
        return done.stdout

    def write(self, name: str, text: str) -> None:
        path = self.root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def edit(self, name: str, *pairs: tuple[str, str]) -> None:
        text = (self.root / name).read_text(encoding="utf-8")
        for old, new in pairs:
            self.assertIn(old, text)
            text = text.replace(old, new)
        self.write(name, text)

    def look(self) -> Steps:
        return steps_of(self.root, take(read(self.root, "changes")))

    def of(self, diff: Diff) -> tuple[Steps, Change]:
        change = take(Review("changes", "x", "", diff))
        return steps_of(self.root, change), change

    def test_a_block_for_each_function_with_only_its_own_lines(self) -> None:
        self.edit("pkg/lib.py", ("LIMIT = 3", "LIMIT = 4"), ("return helper(path)", "return helper(path, 1)"), ("def helper(path):\n    return path", "def helper(path, by):\n    return path"))  # fmt: skip
        found = self.look()
        self.assertEqual([(step.name, step.kind, step.change, step.line, step.added, step.removed) for step in found.steps], [
            ("load", "function", "changed", 9, 1, 1),
            ("", "rest", "changed", 3, 1, 1),
            ("helper", "function", "changed", 12, 1, 1),
        ])  # fmt: skip
        load = found.steps[0]
        self.assertEqual([[line[0] + line[3] for line in hunk["lines"]] for hunk in load.hunks], [
            [" def load(path):", "     if path and LIMIT:", "         return path", "-    return helper(path)", "+    return helper(path, 1)"],
        ])  # fmt: skip
        self.assertEqual((load.users, load.tests, load.tested), (3, 1, True))
        self.assertEqual(load.used_by[0], ("pkg/app.py", "main", "load", True, False))
        self.assertEqual(
            (found.steps[1].users, found.steps[1].tested, found.steps[2].users),
            (2, None, 1),
        )
        self.assertEqual((found.unplaced, found.cut), ([], False))

    def test_what_is_removed_and_still_used_comes_first(self) -> None:
        self.edit("pkg/lib.py", ("def old(path):\n    return path\n", ""), ("class Gone:\n    def one(self):\n        return 1\n", ""), ("return helper(path)", "return helper(1)"))  # fmt: skip
        steps = self.look().steps
        self.assertEqual([(step.name, step.kind, step.change, step.breaks) for step in steps], [
            ("old", "function", "removed", True),
            ("Gone", "class", "removed", True),
            ("load", "function", "changed", False),
        ])  # fmt: skip
        self.assertEqual((steps[1].removed, steps[1].tested), (3, None))
        text = "\n".join(as_lines(self.look()))
        self.assertIn("   1. old: removed, line 16, +0 -2, 1 user\n      pkg/app.py: main uses old, which is removed", text)  # fmt: skip

    def test_new_functions_say_who_uses_them_and_if_a_test_does(self) -> None:
        self.write("pkg/new.py", "import lib\n\n\ndef used():\n    return lib.helper(1)\n\n\ndef alone():\n    return used()\n\n\nclass Box:\n    def put(self):\n        return used()\n")  # fmt: skip
        self.write("tests/test_new.py", "from pkg.new import Box\n\n\ndef test_box():\n    Box().put()\n")  # fmt: skip
        steps = self.look().steps
        self.assertEqual([(step.path, step.name, step.kind, step.change, step.users, step.tests, step.tested) for step in steps], [
            ("pkg/new.py", "used", "function", "new", 2, 0, True),
            ("pkg/new.py", "", "rest", "new", 0, 0, None),
            ("pkg/new.py", "alone", "function", "new", 0, 0, False),
            ("pkg/new.py", "Box", "class", "new", 0, 1, True),
            ("pkg/new.py", "Box.put", "function", "new", 0, 1, True),
            ("tests/test_new.py", "", "file", "new", 0, 0, None),
        ])  # fmt: skip

    def test_code_then_tests_then_documents(self) -> None:
        self.write("README.md", "hello\n")
        self.write("web.js", "go();\n")
        self.edit("tests/test_lib.py", ("load(1)", "load(2)"))
        self.edit("pkg/app.py", ("load(2)", "load(3)"))
        self.assertEqual([(step.path, step.kind, step.change) for step in self.look().steps], [
            ("pkg/app.py", "function", "changed"),
            ("web.js", "file", "new"),
            ("tests/test_lib.py", "file", "changed"),
            ("README.md", "file", "new"),
        ])  # fmt: skip

    def test_the_blocks_of_a_file_stay_together(self) -> None:
        self.edit("pkg/lib.py", ("return helper(path)", "return helper(1)"), ("LIMIT = 3", "LIMIT = 1"))  # fmt: skip
        self.edit("pkg/app.py", ("return load(2)", "return load(4)"))
        self.assertEqual([step.path for step in self.look().steps], ["pkg/lib.py", "pkg/lib.py", "pkg/app.py"])  # fmt: skip

    def test_files_that_are_deleted_moved_empty_or_only_have_new_empty_lines(
        self,
    ) -> None:
        self.write("pkg/empty.py", "")
        self.git("mv", "pkg/lib.py", "pkg/moved.py")
        self.edit("pkg/app.py", ("\n\n\ndef other", "\n\n\n\ndef other"))
        (self.root / "tests/test_lib.py").unlink()
        self.git("add", "-A")
        steps = {step.path: step for step in self.look().steps}
        self.assertEqual({path: (step.kind, step.change, step.added, step.removed) for path, step in steps.items()}, {
            "pkg/empty.py": ("file", "new", 0, 0),
            "pkg/moved.py": ("file", "changed", 0, 0),
            "pkg/app.py": ("file", "changed", 1, 0),
            "tests/test_lib.py": ("file", "removed", 0, 5),
        })  # fmt: skip
        # Those that still import it from the old place are named there.
        self.assertTrue(steps["pkg/moved.py"].breaks)
        self.assertEqual(
            {use[0] for use in steps["pkg/moved.py"].used_by}, {"pkg/app.py"}
        )

    def test_a_file_that_differs_too_much_is_shown_as_a_whole(self) -> None:
        self.edit("pkg/lib.py", ("return helper(path)", "return helper(1)"))
        diff = self.git("diff")
        self.git("checkout", "-q", ".")
        found, _ = self.of(parse_diff(diff))
        self.assertEqual([step.name for step in found.steps], ["load"])
        self.edit("pkg/lib.py", ("    ", "        "))
        found, _ = self.of(parse_diff(diff))
        self.assertEqual(
            [(step.name, step.kind) for step in found.steps], [("", "file")]
        )
        self.assertIn("Shown as a whole", found.steps[0].note)
        self.assertEqual(found.unplaced, ["pkg/lib.py"])
        self.write("pkg/lib.py", "def (")
        self.assertIn("Shown as a whole", next(step for step in self.look().steps if step.path == "pkg/lib.py").note)  # fmt: skip

    def test_a_change_that_is_not_checked_out_and_stands_at_other_lines(self) -> None:
        self.edit("pkg/lib.py", ("return helper(path)", "return helper(1)"))
        diff = self.git("diff")
        self.git("checkout", "-q", ".")
        self.write("pkg/lib.py", "import os\n" * 30 + _LIB)
        found, _ = self.of(parse_diff(diff))
        # The numbers are those of the change, as in the Review view.
        self.assertEqual([(step.name, step.line, step.added, step.removed) for step in found.steps], [("load", 9, 1, 1)])  # fmt: skip

    def test_a_file_that_is_not_here_is_shown_as_a_whole(self) -> None:
        self.edit("pkg/lib.py", ("LIMIT = 3", "LIMIT = 4"))
        diff = self.git("diff").replace("pkg/lib.py", "pkg/else.py")
        self.git("checkout", "-q", ".")
        found, _ = self.of(parse_diff(diff))
        self.assertEqual([(step.name, step.kind, step.added) for step in found.steps], [("", "file", 1)])  # fmt: skip
        self.assertIn("Shown as a whole", found.steps[0].note)

    def test_the_users_are_those_of_the_inside_of_the_file(self) -> None:
        self.write(
            "pkg/lib.py", _LIB + "\n\nMORE = LIMIT + 1\nMOST = LIMIT + helper(2)\n"
        )
        self.write("pkg/app.py", _APP + "".join(f"\n\nV{at} = load({at})" for at in range(9)))  # fmt: skip
        self.git("add", "-A")
        self.git("commit", "-qm", "y")
        text = (self.root / "pkg/lib.py").read_text(encoding="utf-8")
        load = text[text.index("def load") : text.index("def helper")]
        self.write("pkg/lib.py", text.replace(load, "").replace("LIMIT = 3", "LIMIT = 4").replace("class Gone", load + "class Gone"))  # fmt: skip
        self.edit("pkg/lib.py", ("def helper(path):\n    return path", "def helper(path):\n    return path  "))  # fmt: skip
        steps = {step.name: step for step in self.look().steps}
        parts = {part.name: part for part in look_inside(self.root, "pkg/lib.py").parts}
        for name in ("helper", "load"):
            self.assertEqual((steps[name].users, steps[name].tests), (parts[name].users, parts[name].tests), name)  # fmt: skip
        self.assertEqual((steps["load"].users, steps["helper"].users), (4, 2))
        self.assertEqual({use[1] for use in steps[""].used_by}, {"load", "Store"})

    def test_untested_is_only_said_when_all_was_followed(self) -> None:
        self.edit("pkg/lib.py", ("def old(path):\n    return path", "def old(path):\n    return 1"))  # fmt: skip
        self.assertIs(self.look().steps[0].tested, False)
        self.write("pkg/app.py", "def (")
        old = next(step for step in self.look().steps if step.name == "old")
        self.assertIsNone(old.tested)

    def test_the_note_of_a_file_stands_with_its_blocks(self) -> None:
        self.edit("pkg/lib.py", ("return helper(path)", "return helper(1)"))
        diff = parse_diff(self.git("diff"))
        diff.files[0].note = "The rest of this file is not shown."
        self.assertEqual(self.of(diff)[0].steps[0].note, "The rest of this file is not shown.")  # fmt: skip

    def test_a_file_that_is_only_taken_out_of_git_removes_nothing(self) -> None:
        self.git("rm", "-q", "--cached", "pkg/lib.py")
        found = self.look()
        self.assertFalse(any(step.breaks for step in found.steps))
        self.assertEqual({step.path for step in found.steps}, {"pkg/lib.py"})

    def test_a_new_file_that_takes_the_name_of_a_moved_one_has_its_own_users(
        self,
    ) -> None:
        self.git("mv", "pkg/lib.py", "pkg/core.py")
        self.edit("pkg/core.py", ("return helper(path)", "return helper(1)"))
        self.write("pkg/lib.py", "def load(path):\n    return 2\n")  # not added to git
        steps = {(step.path, step.name): step for step in self.look().steps}
        self.assertEqual({use[1:3] for use in steps["pkg/lib.py", "load"].used_by}, {("main", "load"), ("other", "load"), ("test_load", "load")})  # fmt: skip
        # What the old file does not have any more is told where that file went.
        self.assertEqual({use[1:] for use in steps["pkg/core.py", "load"].used_by}, {("Store.get", "load", True, False), ("main", "Store", True, True), ("other", "Gone", True, True)})  # fmt: skip

    def test_users_of_a_constant_when_the_file_was_only_taken_out_of_git(self) -> None:
        self.edit("pkg/app.py", ("Gone, ", "LIMIT, Gone, "), ("return load(2)", "return LIMIT, load(2)"))  # fmt: skip
        self.git("add", "-A")
        self.git("commit", "-qm", "y")
        self.git("rm", "-q", "--cached", "pkg/lib.py")
        steps = {(step.change, step.name): step for step in self.look().steps}
        self.assertEqual(steps["removed", ""].users, 0)
        self.assertIn("other", {use[1] for use in steps["new", ""].used_by})

    def test_a_class_with_many_users_and_methods_does_not_take_long(self) -> None:
        self.write("pkg/big.py", "class Box:\n" + "".join(f"    def __m{at}__(self): pass\n" for at in range(300)))  # fmt: skip
        self.write("pkg/users.py", "from big import Box\n" + "".join(f"def f{at}(): Box()\n" for at in range(6000)))  # fmt: skip
        self.git("add", "pkg/users.py")
        self.git("commit", "-qm", "y")
        start = time.monotonic()
        found = self.look()
        self.assertLess(time.monotonic() - start, 15)
        self.assertTrue(found.cut)
        self.assertEqual({step.users for step in found.steps if step.kind == "function"}, {0, 6000})  # fmt: skip

    def test_a_single_carriage_return_does_not_shift_the_lines(self) -> None:
        self.write("pkg/lib.py", "# a" + "\r# b" * 9 + "\n" + _LIB.replace("return helper(path)", "return helper(1)"))  # fmt: skip
        steps = {step.name: step for step in self.look().steps}
        self.assertEqual((steps["load"].added, steps["load"].removed, steps[""].added), (1, 1, 1))  # fmt: skip
        # Python counts more lines than the diff does, but the other functions did not change.
        self.assertEqual({use[2] for use in steps[""].used_by} - {"LIMIT"}, set())

    def test_a_block_that_uses_what_it_removes_breaks(self) -> None:
        self.write("pkg/two.py", "ONE = 1\nTWO = ONE\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "y")
        self.write("pkg/two.py", "TWO = ONE\n")
        self.assertEqual([step.breaks for step in self.look().steps], [True])

    def test_a_deleted_file_is_one_block(self) -> None:
        (self.root / "pkg/lib.py").unlink()
        steps = self.look().steps
        self.assertEqual([(step.name, step.kind, step.change, step.breaks) for step in steps], [("", "file", "removed", True)])  # fmt: skip

    def test_the_first_import_of_a_file_changes_it(self) -> None:
        self.write("pkg/plain.py", "def one():\n    return 1\n")
        self.git("add", "-A")
        self.git("commit", "-qm", "y")
        self.write("pkg/plain.py", "import os\ndef one():\n    return 1\n")
        self.assertEqual([(step.kind, step.change) for step in self.look().steps], [("rest", "changed")])  # fmt: skip

    def test_a_class_counts_as_tested_when_a_method_does(self) -> None:
        self.write("pkg/new.py", "class Box:\n    size = 1\n\n    def put(self):\n        return 1\n")  # fmt: skip
        self.write("tests/test_new.py", "from pkg import new\n\n\ndef test_box(box):\n    box.put()\n")  # fmt: skip
        steps = {step.name: step for step in self.look().steps}
        self.assertEqual((steps["Box.put"].tested, steps["Box"].tested, steps["Box"].tests), (True, True, 0))  # fmt: skip

    def test_whole_files_go_by_size_and_blocks_by_place(self) -> None:
        self.write("a.js", "x\n")
        self.write("b.js", "x\n" * 3)
        self.write("c.py", "def one(): pass\n\n\ndef two():\n    # long\n    # long\n    pass\n")  # fmt: skip
        self.assertEqual([(step.path, step.name) for step in self.look().steps], [("c.py", "one"), ("c.py", "two"), ("b.js", ""), ("a.js", "")])  # fmt: skip

    def test_many_users_are_counted_but_not_all_listed(self) -> None:
        self.write("pkg/new.py", "def used(): pass\n" + "".join(f"def f{at}(): used()\n" for at in range(30)))  # fmt: skip
        step = self.look().steps[0]
        self.assertEqual((step.name, step.users, len(step.used_by)), ("used", 30, 20))

    def test_what_is_removed_wins_over_what_the_same_user_uses_too(self) -> None:
        self.write("pkg/two.py", "ONE = 1\nTWO = 2\n")
        self.write("pkg/user.py", "from two import ONE, TWO\n\n\ndef both():\n    return ONE, TWO\n")  # fmt: skip
        self.git("add", "-A")
        self.git("commit", "-qm", "y")
        self.write("pkg/two.py", "ONE = 3\n")
        step = self.look().steps[0]
        self.assertEqual((step.kind, step.users, step.breaks), ("rest", 1, True))
        self.assertEqual(step.used_by, [("pkg/user.py", "both", "TWO", True, True)])

    def test_a_cut_change_says_so(self) -> None:
        found, _ = self.of(Diff([], True))
        self.assertEqual((found.steps, found.cut), ([], True))

    def test_the_time_can_run_out(self) -> None:
        self.edit("pkg/lib.py", ("return helper(path)", "return helper(1)"))
        with unittest.mock.patch.object(code_steps, "_MAX_SECONDS", -1.0):
            found = self.look()
        self.assertEqual(
            [(step.kind, step.added) for step in found.steps], [("file", 1)]
        )
        self.assertTrue(found.cut)

    def test_many_blocks_are_cut(self) -> None:
        self.write("pkg/many.py", "".join(f"def f{at}(): pass\n" for at in range(9)))
        with unittest.mock.patch.object(code_steps, "MAX_STEPS", 4):
            found = self.look()
        self.assertEqual((len(found.steps), found.cut), (4, True))
        self.assertIn("there is more than was read", as_lines(found)[-1])

    def test_secrets_are_masked_in_what_is_shown(self) -> None:
        secret = "ghp_" + "a1B2" * 9
        self.write("pkg/new.py", f"def {secret}():\n    return '{secret}'\n\n\ndef two():\n    return {secret}()\n")  # fmt: skip
        change = take(read(self.root, "changes"))
        found = steps_of(self.root, change)
        self.assertEqual([step.users for step in found.steps], [1, 0])
        with unittest.mock.patch.object(code_steps, "_MAX_SPECIAL", 0):
            self.write(
                "pkg/box.py", "class Box:\n    def __init__(self): pass\n\n\nBox()\n"
            )
            self.assertTrue(self.look().cut)
        self.assertNotIn(secret, json.dumps(as_data(found, change)))
        self.assertNotIn(secret, "\n".join(as_lines(found, True)))

    def test_the_engine_uses_the_change_that_the_page_shows(self) -> None:
        engine = ChatSessionEngine(unittest.mock.Mock(project_root=str(self.root)))
        self.edit("pkg/lib.py", ("return helper(path)", "return helper(1)"))
        shown = engine.review("changes")
        self.edit("pkg/app.py", ("load(2)", "load(3)"))
        data = json.loads(json.dumps(engine.steps("changes")))
        self.assertEqual([step["path"] for step in data["steps"]], [file["path"] for file in shown["files"]])  # fmt: skip
        self.assertEqual((data["source"], data["title"], data["cut"]), ("changes", "Uncommitted changes", False))  # fmt: skip
        self.assertEqual(data["steps"][0]["used_by"][0], ["pkg/app.py", "main", "load", True, False])  # fmt: skip
        engine.review("branch")
        self.assertEqual(len(engine.steps("changes")["steps"]), 2)

    def test_the_command(self) -> None:
        self.edit("pkg/lib.py", ("return helper(path)", "return helper(1)"))
        with unittest.mock.patch("cli.host.open_project.project_root_for", return_value=self.root):  # fmt: skip
            short = CliRunner().invoke(review_command, ["--steps"])
            long = CliRunner().invoke(review_command, ["--steps", "--patch"])
        self.assertEqual((short.exit_code, long.exit_code), (0, 0))
        self.assertIn("1 block to look at, what can break most first:\n\npkg/lib.py\n   1. load: changed, line 9, +1 -1, 3 users\n", short.output)  # fmt: skip
        self.assertNotIn("helper(1)", short.output)
        self.assertEqual(long.output.count("+    return helper(1)"), 1)

    def test_every_changed_line_stands_in_one_block(self) -> None:
        pick = random.Random(5)
        words = ["def f(a):", "def g():", "class C:", "    def m(self):", "        return self.m()", "import os", "    pass", "x = f(1)", "@d", "", "\t", "if 1:", "    x: int = 3", "# note", "'''", "é = 1", "a\rb = 1", "\x0c"]  # fmt: skip
        split = 0
        for turn in range(120):
            old, new = ("\n".join(pick.choices(words, k=pick.randrange(25))) for _ in range(2))  # fmt: skip
            if (
                turn % 4
            ):  # pieces that can be parsed, in another order and some of them other ones
                pieces = [f"def f{at}(a):\n    return a\n\n" for at in range(4)] + ["class C:\n    x = 1\n\n    def m(self):\n        pass\n\n    @d\n    def n(self): pass\n", "import os\n", "# note\n", "\n\n", "if x:\n    def g(): pass\nelse:\n    y = 1\n", "z = 1; w = 2\n"]  # fmt: skip
                old = "".join(pick.choices(pieces, k=pick.randrange(1, 9)))
                new = "".join(pick.choices(pieces, k=pick.randrange(1, 9)))
                new = new.replace(*pick.choice([("return a", "return 2"), ("x = 1", "x = 3"), ("\n\n", "\n\n\n"), ("    pass", "    os.go()")]))  # fmt: skip
            self.write("pkg/lib.py", old)
            self.git("add", "-A")
            self.write("pkg/lib.py", new)
            diff = parse_diff(self.git("diff", f"-U{pick.randrange(5)}"))
            found, change = self.of(diff)
            split += any(step.kind != "file" for step in found.steps)
            wanted = Counter(tuple(line) for file in change.shown["files"] for hunk in file["hunks"] for line in hunk["lines"] if line[0] != " " and line[3].strip())  # fmt: skip
            got = Counter(tuple(line) for step in found.steps for hunk in step.hunks for line in hunk["lines"] if line[0] != " " and line[3].strip())  # fmt: skip
            self.assertEqual(got, wanted)
        self.assertGreater(split, 60)

    def test_random_changes_never_raise(self) -> None:
        pick = random.Random(3)
        words = ["def f(a):", "class C:", "    def m(self):", "        return self.m()", "from . import x", "    pass", "@d", "", "'''", "\x00", "x = 1"]  # fmt: skip
        files = [
            "pkg/lib.py",
            "use.py",
            "é.py",
            "../x.py",
            "",
            "a/b.py",
            "/dev/null",
            "a.js",
        ]
        for _ in range(150):
            made = []
            for _ in range(pick.randrange(5)):
                lines = [Line(pick.choice(" +-"), pick.choice(words), pick.choice([None, 0, 1, 5, 10**9]), pick.choice([None, 0, 2, 3, 10**9])) for _ in range(pick.randrange(8))]  # fmt: skip
                made.append(FileDiff(pick.choice(files), pick.choice(["changed", "added", "deleted", "renamed", "?"]), pick.choice(files), "", [Hunk("", lines[:3]), Hunk("", lines[3:])]))  # fmt: skip
            found, change = self.of(Diff(made))
            as_data(found, change), as_lines(found, True)
            self.assertGreaterEqual(len(found.steps), len(made))

    def test_the_words_for_one_block(self) -> None:
        step = Step("a.py", "C", "class", "changed", 3, 1, 2, tested=False)
        self.assertIn("   1. C (class): changed, line 3, +1 -2, no test leads to it", as_lines(Steps([step], ["b.py"])))  # fmt: skip
        self.assertIn("  b.py", as_lines(Steps([step], ["b.py"])))


if __name__ == "__main__":
    unittest.main()
