"""Which folders use which, and what a change adds against the way of the other uses."""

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

from cli import code_folders, folder_links
from cli.code_folders import HERE, Folders, as_data, as_lines, look_at_folders
from cli.code_links import Links
from cli.code_map import map_command
from cli.code_scan import FileCode
from cli.folder_links import _circles, _closing, _inside, _line_up, order
from cli.serve.engine import ChatSessionEngine
from integrations.git_diff import Diff, DiffError, uncommitted


class Project(unittest.TestCase):
    """app uses store and base, store uses base."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.git("init", "-q", "-b", "main")
        self.write("src/base/text.py", "def clean(value):\n    return value\n\n\ndef cut(value):\n    return value\n")  # fmt: skip
        self.write("src/store/disk.py", "from base.text import clean\n\n\ndef save(value):\n    return clean(value)\n")  # fmt: skip
        self.write("src/app/main.py", "from base.text import clean, cut\nfrom store.disk import save\n\n\ndef main():\n    save(clean(cut(1)))\n\n\ndef again():\n    save(2)\n")  # fmt: skip
        self.write("tests/test_all.py", "from app.main import main\n\n\ndef test_it():\n    main()\n")  # fmt: skip
        self.commit()

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-c", "user.name=t", "-c", "user.email=t@t", *args],
            cwd=self.root, check=True, capture_output=True, text=True, timeout=30,
        ).stdout  # fmt: skip

    def commit(self) -> None:
        self.git("add", "-A")
        self.git("commit", "-qm", "x")

    def write(self, path: str, text: str) -> None:
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")

    def look(self, path: str | None = None) -> Folders:
        return look_at_folders(self.root, path)

    def change(self, path: str | None = None) -> Folders:
        return look_at_folders(self.root, path, uncommitted(self.root))

    def cli(self, *args: str) -> tuple[int, str]:
        result = CliRunner().invoke(map_command, [str(self.root), *args])
        return result.exit_code, result.output

    @staticmethod
    def pairs(found: Folders, **wanted: bool) -> set[tuple[str, str]]:
        return {
            (at.user, at.used)
            for at in found.arrows
            if all(getattr(at, key) == value for key, value in wanted.items())
        }

    @staticmethod
    def new(found: Folders) -> list[tuple[str, str, str]]:
        return [(at.folder, at.user, at.used) for at in found.new_against]


class LookTest(Project):
    def test_what_uses_what_from_the_top_down(self) -> None:
        found = self.look()
        self.assertEqual(found.path, "src")
        self.assertEqual([(at.name, at.layer, at.files) for at in found.units], [("app", 0, 1), ("store", 1, 1), ("base", 2, 1)])  # fmt: skip
        self.assertEqual({(at.user, at.used): at.count for at in found.arrows}, {("app", "store"): 2, ("app", "base"): 2, ("store", "base"): 1})  # fmt: skip
        self.assertFalse(self.pairs(found, against=True) | self.pairs(found, new=True))
        self.assertEqual((found.new_against, found.compared, found.cut), ([], False, False))  # fmt: skip

    def test_the_weaker_side_of_a_circle_is_against(self) -> None:
        self.write("src/base/text.py", "def clean(value):\n    from app.main import again\n    return again()\n\n\ndef cut(value):\n    return value\n")  # fmt: skip
        found = self.look()
        self.assertEqual(self.pairs(found, against=True), {("base", "app")})
        (arrow,) = [at for at in found.arrows if at.against]
        self.assertEqual(arrow.places, [("src/base/text.py", "clean", "src/app/main.py", "again")])  # fmt: skip
        self.assertEqual([at.name for at in found.units], ["app", "store", "base"])

    def test_files_beside_the_folders_are_one_unit(self) -> None:
        self.write("src/run.py", "from app.main import main\n\nmain()\n")
        self.write("src/more.py", "import run\n\nrun.main()\n")
        found = self.look("src")
        self.assertEqual((found.units[0].name, found.units[0].files), (HERE, 2))
        self.assertIn((HERE, "app"), self.pairs(found))

    def test_a_use_shows_only_where_the_paths_part(self) -> None:
        self.write("src/app/deep/one/a.py", "from store.disk import save\n\nsave(1)\n")
        self.write("src/app/deep/two/b.py", "from app.deep.one.a import save\nfrom app.main import again\n\nagain()\n")  # fmt: skip
        self.assertEqual(self.pairs(self.look("src/app")), {("deep", HERE)})
        self.assertEqual(self.pairs(self.look("src/app/deep")), set())
        self.assertIn(("app", "store"), self.pairs(self.look("src")))

    def test_tests_and_guesses_do_not_count(self) -> None:
        self.write("src/base/guess.py", "def f(it):\n    it.only_here()\n")
        self.write("src/app/kind.py", "class Kind:\n    def only_here(self):\n        pass\n")  # fmt: skip
        self.write("src/base/tests/test_x.py", "from app.main import main\n\nmain()\n")
        self.write("src/app/tests/helper.py", "def aid():\n    pass\n")
        self.write("src/base/odd.py", "from app.tests.helper import aid\n\naid()\n")
        self.assertNotIn(("base", "app"), self.pairs(self.look()))

    def test_the_first_folder(self) -> None:
        for paths, wanted in (
            (["src/a/x.py", "src/b/y.py"], "src"),
            (["src/a/x.py", "lib/b/y.py"], ""),
            (["src/x.py", "src/y.py"], ""),
            (["x.py"], ""),
            (["src/pkg/a/x.py", "src/pkg/b/y.py", "src/pkg/z.py"], "src/pkg"),
        ):
            self.assertEqual(code_folders._first(paths), wanted, paths)

    def test_nothing_to_show(self) -> None:
        for path in ("tests", "gone", "src/app/main.py"):
            with self.assertRaises(DiffError):
                self.look(path)

    def test_a_file_that_cannot_be_parsed_is_named(self) -> None:
        self.write("src/app/broken.py", "def (\n")
        self.assertEqual(self.look().unplaced, ["src/app/broken.py"])


class ChangeTest(Project):
    def test_a_new_use_that_closes_a_circle(self) -> None:
        self.write("src/base/text.py", "from app.main import again\n\n\ndef clean(value):\n    return again()\n\n\ndef cut(value):\n    return value\n")  # fmt: skip
        for path in (None, "src", "src/app"):  # it is named from everywhere
            found = self.change(path)
            self.assertEqual(self.new(found), [("src", "base", "app")])
            self.assertTrue(found.compared)
        self.assertEqual(self.pairs(self.change(), new=True), {("base", "app")})
        self.assertEqual({at.name: at.changed for at in self.change().units}, {"app": 0, "store": 0, "base": 1})  # fmt: skip

    def test_a_circle_through_a_third_folder(self) -> None:
        self.write("src/app/main.py", "from store.disk import save\n\n\ndef main():\n    save(1)\n")  # fmt: skip
        self.commit()
        self.write("src/base/more.py", "from app.main import main\n\nmain()\n")
        self.assertEqual(self.new(self.change()), [("src", "base", "app")])

    def test_a_new_use_the_right_way_is_not_blamed(self) -> None:
        self.write("src/tool/x.py", "from app.main import main\n\nmain()\n")
        found = self.change()
        self.assertEqual(self.pairs(found, new=True), {("tool", "app")})
        self.assertEqual((found.new_against, found.compared), ([], True))

    def test_another_use_the_same_way_is_not_new(self) -> None:
        self.write("src/store/disk.py", "from base.text import cut\n\n\ndef save(value):\n    return cut(value)\n")  # fmt: skip
        self.assertEqual(self.pairs(self.change(), new=True), set())

    def test_the_new_use_is_blamed_also_when_it_is_the_stronger_one(self) -> None:
        self.write("src/app/main.py", "from store.disk import save\n\n\ndef main():\n    save(1)\n")  # fmt: skip
        self.commit()
        self.write("src/base/more.py", "from app.main import main\n\n\ndef a():\n    main()\n\n\ndef b():\n    main()\n\n\ndef c():\n    main()\n")  # fmt: skip
        found = self.change()
        self.assertEqual(self.new(found), [("src", "base", "app")])
        self.assertEqual(self.pairs(found, against=True), {("base", "app")})

    def test_one_more_use_of_a_known_way_is_not_new(self) -> None:
        self.write("src/base/more.py", "from app.main import main\n\nmain()\n")
        self.commit()
        self.write("src/base/yet.py", "from app.main import main\n\nmain()\n")
        found = self.change()
        self.assertEqual((found.new_against, self.pairs(found, new=True)), ([], set()))
        self.assertEqual(self.pairs(found, against=True), {("base", "app")})

    def test_a_whole_new_circle_blames_the_weaker_side(self) -> None:
        self.write("src/one/a.py", "from two.b import f, g\n\n\ndef h():\n    f()\n    g()\n")  # fmt: skip
        self.write("src/two/b.py", "def f():\n    from one.a import h\n    h()\n\n\ndef g():\n    pass\n")  # fmt: skip
        self.assertEqual(self.new(self.change()), [("src", "two", "one")])
        with unittest.mock.patch.object(folder_links, "MAX_UNITS", 1):
            self.assertEqual(self.new(self.change()), [("src", "two", "one")])

    def test_a_renamed_folder_brings_nothing_new(self) -> None:
        self.write("src/base/more.py", "from app.main import main\n\nmain()\n")
        self.commit()
        self.git("mv", "src/base", "src/core")
        for name in ("store/disk.py", "app/main.py"):
            file = self.root / "src" / name
            file.write_text(file.read_text().replace("base.", "core."), encoding="utf-8")  # fmt: skip
        found = self.change()
        self.assertIn(("core", "app"), self.pairs(found, against=True))
        self.assertEqual((found.new_against, self.pairs(found, new=True)), ([], set()))

    def test_a_file_that_moves_can_bring_something_new(self) -> None:
        self.write("src/app/help.py", "def aid():\n    pass\n\n\ndef other():\n    pass\n\n\ndef third():\n    pass\n")  # fmt: skip
        self.write("src/app/use.py", "from app.help import aid\n\naid()\n")
        self.write("src/base/keep.py", "")
        self.commit()
        self.git("mv", "src/app/use.py", "src/base/use.py")
        self.assertEqual(self.new(self.change()), [("src", "base", "app")])

    def test_a_file_that_gets_a_folder_of_its_own(self) -> None:
        self.write("src/app/help.py", "def aid():\n    pass\n\n\ndef other():\n    pass\n")  # fmt: skip
        self.write("src/base/more.py", "from app.help import aid\n\naid()\n")
        self.commit()
        self.git("mv", "src/app/help.py", "src/base/more.py", "src/")
        (self.root / "src/fresh").mkdir()
        self.git("mv", "src/help.py", "src/fresh/help.py")
        self.git("mv", "src/more.py", "src/base/more.py")
        self.write("src/base/more.py", "from fresh.help import aid\n\naid()\n")
        self.assertEqual(self.pairs(self.change(), new=True), {("base", "fresh")})

    def test_code_from_after_the_change_or_before_it(self) -> None:
        """A pull request can be looked at without a checkout."""
        self.write("src/base/more.py", "from app.main import main\n\nmain()\n")
        self.write("src/base/text.py", "from app.main import again\n\n\ndef clean(value):\n    return again()\n\n\ndef cut(value):\n    return value\n")  # fmt: skip
        diff = uncommitted(self.root)
        after = look_at_folders(self.root, None, diff)
        self.git("stash", "-qu")
        before = look_at_folders(self.root, None, diff)
        self.assertEqual(as_data(after), as_data(before))
        self.assertEqual(self.new(before), [("src", "base", "app")])

    def test_what_does_not_fit_is_not_called_new(self) -> None:
        self.write("src/base/text.py", "from app.main import again\n\n\ndef clean(value):\n    return again()\n\n\ndef cut(value):\n    return value\n")  # fmt: skip
        diff = uncommitted(self.root)
        self.write("src/base/text.py", "\n".join(f"x{at} = {at}" for at in range(30)))
        found = look_at_folders(self.root, None, diff)
        self.assertEqual((found.unplaced, found.new_against), (["src/base/text.py"], []))  # fmt: skip

    def test_when_the_time_is_up_nothing_is_called_new(self) -> None:
        self.write("src/base/more.py", "from app.main import main\n\nmain()\n")
        diff = uncommitted(self.root)

        def closing(_arrows: object, _old: object, fresh: set, links: Links) -> set:
            links.cut = True
            return fresh

        with unittest.mock.patch.object(folder_links, "_closing", closing):
            found = look_at_folders(self.root, None, diff)
        self.assertEqual((found.new_against, found.compared, found.cut), ([], False, True))  # fmt: skip
        self.assertFalse(self.pairs(found, new=True))

    def test_when_not_all_was_read_nothing_is_called_new(self) -> None:
        self.write("src/base/more.py", "from app.main import main\n\nmain()\n")
        diff = uncommitted(self.root)
        found = look_at_folders(self.root, None, Diff(diff.files, True))
        self.assertEqual((found.new_against, found.compared, found.cut), ([], False, True))  # fmt: skip
        self.assertFalse(self.pairs(found, new=True))
        self.assertIn("not all code could be read", "\n".join(as_lines(found, 20, True)))  # fmt: skip


class MoveTest(Project):
    """base uses app a little, and app uses base: a circle that every move leaves as it is."""

    def setUp(self) -> None:
        super().setUp()
        self.write("src/base/more.py", "from app.main import main\n\n\ndef more():\n    main()\n")  # fmt: skip
        self.write("src/base/sub/low.py", "from app.main import main\n\n\ndef low():\n    main()\n")  # fmt: skip
        self.write("src/base/z.py", "from app.main import main\n\n\ndef z():\n    main()\n")  # fmt: skip
        self.write("src/app/use.py", "from base.z import z\n\nz()\n")
        self.commit()

    def move(self, moves: dict[str, str], imports: dict[str, str]) -> None:
        for old, new in moves.items():
            (self.root / new).parent.mkdir(parents=True, exist_ok=True)
            self.git("mv", old, new)
        for file in self.root.rglob("*.py"):
            text = file.read_text(encoding="utf-8")
            for old, new in imports.items():
                text = text.replace(f"from {old}", f"from {new}")
            file.write_text(text, encoding="utf-8")

    def test_moves_bring_nothing_new(self) -> None:
        for moves, imports in (
            ({"src/base": "src/core"}, {"base.": "core."}),
            ({"src/base": "src/lib/base"}, {"base.": "lib.base."}),
            ({"src/app": "app", "src/base": "base", "src/store": "store"}, {}),
            ({"src": "pkg/src"}, {}),
            ({"src/base": "src/core", "src/core/z.py": "src/store/z.py"}, {"base.z": "store.z", "base.": "core."}),
            ({"src/base": "src/core", "src/core/z.py": "src/zoo/z.py"}, {"base.z": "zoo.z", "base.": "core."}),
            ({"src/base/sub": "src/y", "src/base": "src/core"}, {"base.": "core."}),
        ):  # fmt: skip
            for staged in (True, False):
                with self.subTest(moves=moves, staged=staged):
                    self.move(moves, imports)
                    if (
                        not staged
                    ):  # then git sees files that are gone and others that are new
                        self.git("reset", "-q")
                    found = self.change()
                    self.assertTrue(found.compared)
                    self.assertEqual(self.new(found), [])
                    self.assertTrue(self.pairs(found, against=True))
                    self.assertFalse(self.pairs(found, against=True, new=True))
                    self.git("reset", "-q", "--hard")
                    self.git("clean", "-qfd")

    def test_a_file_can_take_its_circle_to_another_folder(self) -> None:
        self.write("src/store/disk.py", "def save(value):\n    return value\n")
        self.commit()
        for moves, imports in (
            ({"src/base/z.py": "src/store/z.py"}, {"base.z": "store.z"}),
            ({"src/base/more.py": "src/store/more.py"}, {}),
            ({"src/base": "src/core", "src/core/z.py": "src/store/z.py"}, {"base.z": "store.z", "base.": "core."}),
        ):  # fmt: skip
            for staged in (True, False):
                with self.subTest(moves=moves, staged=staged):
                    self.move(moves, imports)
                    if not staged:
                        self.git("reset", "-q")
                    self.assertEqual(self.new(self.change()), [("src", "store", "app")])
                    self.git("reset", "-q", "--hard")
                    self.git("clean", "-qfd")

    def test_a_file_takes_its_whole_circle_to_a_folder_that_stood_alone(self) -> None:
        self.write("src/low/m.py", "from app.main import main\n\n\ndef m():\n    main()\n")  # fmt: skip
        self.write("src/app/m.py", "from low.m import m\n\nm()\n")
        self.write("src/far/x.py", "def x():\n    pass\n")
        self.write("src/ring/x.py", "from ring2.y import y\n\n\ndef x():\n    y()\n")
        self.write("src/ring2/y.py", "def y():\n    from ring.x import x\n    x()\n")
        self.commit()
        # Alone, in another circle, and new: a new folder only gets what was there.
        for to, wanted in (("far", 1), ("ring", 1), ("fresh", 0)):
            for staged in (True, False):
                with self.subTest(to=to, staged=staged):
                    self.move({"src/low/m.py": f"src/{to}/m.py"}, {"low.m": f"{to}.m"})
                    if not staged:
                        self.git("reset", "-q")
                    new = self.new(self.change())
                    self.assertEqual(len(new), wanted)
                    self.assertTrue(all({to, "app"} == set(at[1:]) for at in new), new)
                    self.git("reset", "-q", "--hard")
                    self.git("clean", "-qfd")

    def test_a_file_that_gets_another_name_and_folder(self) -> None:
        self.write("src/low/t.py", "from app.main import main\n\n\ndef t():\n    main()\n")  # fmt: skip
        self.write("src/app/t.py", "from low.t import t\n\nt()\n")
        self.commit()
        self.move({"src/low/t.py": "src/deep/u.py"}, {"low.t": "deep.u"})
        self.assertEqual(self.new(self.change()), [])
        self.git("reset", "-q")
        self.assertEqual(self.new(self.change()), [])

    def test_a_script_that_only_git_can_follow(self) -> None:
        self.write("src/low/t.py", "from app.main import main\n\nmain()\n")
        self.write("src/low/v.py", "def v():\n    pass\n")
        self.write("src/app/t.py", "from low.v import v\n\nv()\n")
        self.commit()
        self.move({"src/low/t.py": "src/deep/u.py", "src/low/v.py": "src/deep/v.py"}, {"low.v": "deep.v"})  # fmt: skip
        self.assertEqual(self.new(self.change()), [])

    def test_a_gone_file_of_the_same_name_hides_nothing(self) -> None:
        self.write("src/low/run.py", "from app.main import main\n\n\ndef one():\n    pass\n\n\nmain()\n")  # fmt: skip
        self.write("src/app/t.py", "from low.run import one\n\none()\n")
        self.write("src/q/run.py", "def run():\n    pass\n")
        self.commit()
        self.git("rm", "-q", "src/low/run.py", "src/q/run.py")
        self.write("src/x/q/run.py", "from app.main import main\n\n\ndef run():\n    pass\n\n\nmain()\n")  # fmt: skip
        self.write("src/app/t.py", "from x.q.run import run\n\nrun()\n")
        self.git("reset", "-q")
        (named,) = self.new(self.change())
        self.assertEqual(set(named[1:]), {"x", "app"})

    def test_the_closest_of_many_files_is_the_origin(self) -> None:
        code = FileCode()
        before = {f"src/p{at}/run.py": code for at in range(30)}
        after = {f"lib/{path}": code for path in before}
        found = code_folders._origins(Diff([], False), before, after)
        self.assertEqual(found, {f"lib/{path}": [path] for path in before})

    def test_many_files_of_one_name(self) -> None:
        for at in range(25):
            self.write(f"src/p{at:02}/run.py", "from app.main import main\n\n\ndef run():\n    main()\n")  # fmt: skip
        self.write("src/app/last.py", "from p24.run import run\n\nrun()\n")
        self.commit()
        self.move({"src": "lib/src"}, {})
        self.git("reset", "-q")
        self.assertEqual(self.new(self.change()), [])

    def test_files_with_the_same_text_that_git_can_mix_up(self) -> None:
        for name in ("a", "b"):
            self.write(f"src/{name}/run.py", "from app.main import main\n\n\ndef run():\n    main()\n")  # fmt: skip
        self.write("src/app/last.py", "from a.run import run\n\nrun()\n")
        self.commit()
        self.move({"src/a": "src/y", "src/b": "src/x"}, {"a.run": "y.run"})
        self.assertEqual(self.new(self.change()), [])

    def test_a_guess_does_not_hide_what_is_new(self) -> None:
        self.write("src/app/kind.py", "class Kind:\n    def only_here(self):\n        pass\n")  # fmt: skip
        self.write("src/low/f.py", "def f(it):\n    it.only_here()\n")
        self.write("src/app/f.py", "from low.f import f\n\nf(1)\n")
        self.commit()
        self.write("src/low/f.py", "from app.kind import Kind\n\n\ndef f(it):\n    Kind.only_here(it)\n")  # fmt: skip
        self.assertEqual(self.new(self.change()), [("src", "low", "app")])

    def test_a_script_that_defines_nothing_is_known_by_its_name(self) -> None:
        self.write("src/low/run.py", "from app.main import main\n\nmain()\n")
        self.write("src/low/v.py", "def v():\n    pass\n")
        self.write("src/app/v.py", "from low.v import v\n\nv()\n")
        self.commit()
        self.move({"src/low": "src/deep"}, {"low.": "deep."})
        self.git("reset", "-q")
        self.assertEqual(self.new(self.change()), [])

    def test_folders_that_become_one_can_make_a_circle(self) -> None:
        self.write("src/a/x.py", "def x():\n    pass\n")
        self.write("src/b/y.py", "from top.t import t\n\n\ndef a():\n    t()\n\n\ndef b():\n    t()\n\n\ndef c():\n    t()\n")  # fmt: skip
        self.write("src/top/t.py", "from a.x import x\n\n\ndef t():\n    x()\n\n\ndef u():\n    x()\n")  # fmt: skip
        self.commit()
        for into, wanted in (("c", ("top", "c")), ("a", ("a", "top"))):
            for staged in (True, False):
                moves = {"src/b/y.py": f"src/{into}/y.py"} | ({"src/a/x.py": "src/c/x.py"} if into == "c" else {})  # fmt: skip
                self.move(moves, {"a.x": f"{into}.x"})
                if not staged:
                    self.git("reset", "-q")
                (named,) = self.new(self.change())
                self.assertEqual(named[1:], wanted)
                self.git("reset", "-q", "--hard")
                self.git("clean", "-qfd")

    def test_a_circle_of_new_uses_whose_weakest_was_there(self) -> None:
        self.write("src/one/a.py", "from two.b import b\n\n\ndef a():\n    b()\n")
        self.write("src/two/b.py", "def b():\n    pass\n")
        self.commit()
        many = "".join(f"\n\ndef f{at}():\n    {{0}}()\n" for at in range(5))
        self.write("src/two/b.py", "from mid.m import f1 as go\n\n\ndef b():\n    pass\n" + many.format("go"))  # fmt: skip
        self.write("src/mid/m.py", "from one.a import a\n" + many.format("a"))
        (named,) = self.new(self.change())
        self.assertIn(named, [("src", "two", "mid"), ("src", "mid", "one")])

    def test_what_was_not_sure_before_is_not_new(self) -> None:
        self.write("src/low/t.py", "try:\n    from app.fast import go\nexcept ImportError:\n    from app.slow import go\n\n\ndef t():\n    go()\n")  # fmt: skip
        self.write("src/app/slow.py", "def go():\n    pass\n")
        self.write("src/app/fast.py", "def go():\n    pass\n")
        self.write("src/app/t.py", "from low.t import t\n\nt()\n")
        self.commit()
        self.write("src/low/t.py", "from app.slow import go\n\n\ndef t():\n    go()\n")  # fmt: skip
        found = self.change()
        self.assertEqual(self.new(found), [])
        self.assertNotIn(("low", "app"), self.pairs(found, new=True))

    def test_a_file_that_the_change_breaks(self) -> None:
        self.write("src/low/m.py", "from app.main import main\n\nmain()\n")
        self.write("src/low/v.py", "def v():\n    pass\n")
        self.write("src/app/v.py", "from low.v import v\n\nv()\n")
        self.commit()
        self.write("src/low/m.py", "from app.main import main\n\nmain((\n")
        self.write("src/low/n.py", "from app.main import main\n\nmain()\n")
        found = self.change()
        self.assertEqual((self.new(found), found.unplaced), ([], ["src/low/m.py"]))
        self.assertIn("in what could be followed", "\n".join(as_lines(found, 20, True)))  # fmt: skip

    def test_a_text_that_becomes_python(self) -> None:
        self.write("src/low/v.py", "def v():\n    pass\n")
        self.write("src/app/v.py", "from low.v import v\n\nv()\n")
        self.write("src/low/x.py.txt", "from app.main import main\n\nmain()\n")
        self.commit()
        self.git("mv", "src/low/x.py.txt", "src/low/x.py")
        diff = uncommitted(self.root)
        self.assertEqual(self.new(look_at_folders(self.root, None, diff)), [("src", "low", "app")])  # fmt: skip
        self.git("reset", "-q", "--hard")
        found = look_at_folders(self.root, None, diff)
        self.assertEqual((self.new(found), found.unplaced), ([], ["src/low/x.py"]))


class OrderTest(unittest.TestCase):
    @staticmethod
    def arrows(counts: dict[tuple[str, str], int]) -> dict:
        return {pair: [("", "", "", "")] * count for pair, count in counts.items()}

    def test_circles(self) -> None:
        """Beside asking for each pair of units if they reach each other."""
        chance = random.Random(4)
        for _ in range(400):
            names = "abcdefg"[: chance.randint(1, 7)]
            pairs = {(a, b) for a in names for b in names if a != b and chance.random() < 0.25}  # fmt: skip
            reach = set(pairs)
            for mid in names:
                reach |= {(a, b) for a in names for b in names if (a, mid) in reach and (mid, b) in reach}  # fmt: skip
            wanted = {pair for pair in pairs if pair[::-1] in reach}
            self.assertEqual(_inside(_circles(pairs), pairs), wanted)

    def test_no_new_circle_is_left_out_and_no_old_one_named(self) -> None:
        chance = random.Random(6)
        links = unittest.mock.Mock(late=lambda: False)
        made = 0
        for _ in range(6000):
            names = "abcdef"
            pairs = [(a, b) for a in names for b in names if a != b]
            before = {pair for pair in pairs if chance.random() < 0.12}
            after = {pair for pair in sorted(before) if chance.random() < 0.9} | {pair for pair in pairs if chance.random() < 0.08}  # fmt: skip
            circular = _inside(_circles(before), before) & after
            # The code of some new arrows was in a circle elsewhere.
            moved = {pair for pair in sorted(after - before) if chance.random() < 0.3}
            old = circular | moved
            counts = self.arrows({pair: chance.randint(1, 9) for pair in sorted(after)})
            named = _closing(counts, old, after - before, links)
            new = _inside(_circles(after), after) - old
            self.assertLessEqual(named, (new | moved) - circular)
            self.assertEqual(bool(named), bool(new))
            self.assertLessEqual(_inside(_circles(after - named), after - named), old)
            if new & (
                after - before
            ):  # what was there is named only for want of others
                self.assertTrue(named & (after - before))
            made += bool(new)
        self.assertGreater(made, 300)

    def test_the_new_arrow_is_named_also_when_its_code_was_in_a_circle(self) -> None:
        links = unittest.mock.Mock(late=lambda: False)
        moved = {("b", "a")}
        arrows = self.arrows({("a", "b"): 1, ("b", "a"): 5})
        self.assertEqual(_closing(arrows, moved, moved, links), moved)

    def test_few_uses_go_backwards(self) -> None:
        """Beside the best order of all, which a small project allows to try."""
        from itertools import permutations

        chance = random.Random(3)
        off = 0
        for _ in range(150):
            names = "abcde"
            counts = {(a, b): chance.randint(1, 9) for a in names for b in names if a != b and chance.random() < 0.5}  # fmt: skip

            def cost(line: object, counts: dict = counts) -> int:
                place = {name: at for at, name in enumerate(line)}
                return sum(count for (a, b), count in counts.items() if place[a] > place[b])  # fmt: skip

            off += cost(_line_up(list(names), counts)) - min(map(cost, permutations(names)))  # fmt: skip
        self.assertLess(off, 60)

    def test_layers_fit_the_arrows(self) -> None:
        chance = random.Random(5)
        for _ in range(300):
            names = [str(at) for at in range(chance.randint(1, 9))]
            counts = {(a, b): chance.randint(1, 9) for a in names for b in names if a != b and chance.random() < 0.3}  # fmt: skip
            against, layers = order(names, self.arrows(counts))
            self.assertEqual(layers.keys(), set(names))
            for user, used in counts:
                self.assertNotEqual((user, used) in against, layers[user] < layers[used])  # fmt: skip


class EngineTest(Project):
    def test_the_app_starts_where_the_project_is(self) -> None:
        self.write("src/app/deep/in/x.py", "from app.main import main\n\nmain()\n")
        engine = object.__new__(ChatSessionEngine)
        engine._change, engine._code = ("", None), None
        for root, path, wanted in (
            (self.root, "", "src"),
            (self.root, ".", ""),
            (self.root, "src/app", "src/app"),
            (self.root / "src/app", "", "src/app"),
        ):
            engine._root = lambda root=root: root  # type: ignore[method-assign]
            found = engine.folders(path, "changes")
            self.assertEqual((found["path"], found["compared"]), (wanted, True))
        inner = {at["name"]: at["inner"] for at in engine.folders("src", "")["units"]}
        self.assertEqual(inner, {"app": True, "store": False, "base": False})
        with self.assertRaises(DiffError):
            engine.folders("nowhere", "")


class OutputTest(Project):
    def test_the_command(self) -> None:
        code, text = self.cli("--folders")
        self.assertEqual(code, 0, text)
        self.assertIn("src: what is built on top first", text)
        self.assertIn("no use goes against the others", text)
        self.write("src/base/more.py", "from app.main import main\n\nmain()\n")
        code, text = self.cli("--folders", "--change", "changes")
        self.assertIn("  base -> app (in src), 1 use\n    src/base/more.py: the file uses main of src/app/main.py", text)  # fmt: skip
        self.assertIn("* base", text)
        code, text = self.cli("--folders", "--json", "--change", "changes")
        self.assertEqual(json.loads(text)["new_against"][0]["used"], "app")
        self.git("add", "-A")
        self.git("commit", "-qm", "y")
        self.write("src/app/x.py", "")
        self.assertIn("adds no use against", self.cli("--folders", "--change", "changes")[1])  # fmt: skip

    def test_a_folder_in_the_project(self) -> None:
        self.write("src/app/in/x.py", "from app.main import main\n\nmain()\n")
        result = CliRunner().invoke(map_command, [str(self.root / "src/app"), "--folders"])  # fmt: skip
        self.assertTrue(result.output.startswith("src/app: "), result.output)

    def test_what_does_not_go_together(self) -> None:
        self.assertIn("--svg draws files", self.cli("--folders", "--svg", "x.svg")[1])
        self.assertIn("needs a file or --folders", self.cli("--change", "changes")[1])
        file = str(self.root / "src/app/main.py")
        self.assertIn("needs a folder", CliRunner().invoke(map_command, [file, "--folders"]).output)  # fmt: skip
        self.assertEqual(self.cli("--folders", "--change", "nonsense")[0], 1)
        self.assertIn("--since counts commits", self.cli("--folders", "--since", "2026-01-01")[1])  # fmt: skip

    def test_names_from_strangers(self) -> None:
        secret = "ghp_" + "a1B2" * 9
        self.write(f"src/{secret}/x.py", "from app.main import main\n\nmain()\n")
        self.write("src/evil\u202e/x.py", "from app.main import main\n\nmain()\n")
        for args in ((), ("--json",)):
            text = self.cli("--folders", "--change", "changes", *args)[1]
            self.assertNotIn(secret, text)
            self.assertNotIn("\u202e", text)

    def test_long_lists_end(self) -> None:
        for at in range(6):
            self.write(f"src/n{at}/x.py", "from app.main import main\n\nmain()\n")
        self.assertIn("... and 7 more", self.cli("--folders", "--limit", "2")[1])
        with unittest.mock.patch.object(code_folders, "MAX_UNITS", 3):
            found = self.look()
        self.assertEqual((len(found.units), found.cut), (3, True))


if __name__ == "__main__":
    unittest.main()
