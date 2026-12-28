"""What a change can break: who uses the functions that it touches."""

from __future__ import annotations

import json
import math
import random
import subprocess
import sys
import tempfile
import time
import tracemalloc
import types
import unittest
import unittest.mock
from pathlib import Path

from click.testing import CliRunner

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.change_impact import Code, as_data, as_lines, impact
from cli.code_links import Links
from cli.code_scan import scan
from cli.serve.engine import ChatSessionEngine
from integrations.git_diff import (
    Diff,
    FileDiff,
    Hunk,
    Line,
    parse_diff,
    uncommitted,
)

_LIB = """import os

LIMIT = 3


def load(path):
    text = os.path.join(path, "x")
    return text


def save(path):
    return helper(path)


def helper(path):
    return path


class Store:
    size = 1

    def __init__(self, path):
        self.path = path

    def fetch_all(self):
        return self.pick()

    def pick(self):
        return LIMIT
"""


def links(**files: str) -> dict[str, set[str]]:
    """Who uses what, as "file:name" -> {"file:name"}; a ? marks what is not sure."""
    code = {name.replace("INIT", "_").replace("__", "/").replace("/_", "/__init__") + ".py": scan(text) for name, text in files.items()}  # fmt: skip
    found = Links(code)  # type: ignore[arg-type]
    return {
        f"{path[:-3]}:{name}": {
            f"{at[:-3]}:{who}{'' if sure else '?'}"
            for (at, who), sure in found.users_of((path, name)).items()
        }
        for path, name in list(found.users)
    }


class LinkTests(unittest.TestCase):
    def test_the_ways_to_name_a_function(self) -> None:
        found = links(
            src__lib="def load(): pass\n",
            src__a="from lib import load as read\ndef one(): return read()\n",
            src__b="import lib\ndef two(): return lib.load()\n",
            src__c="import lib as l\nclass C:\n    x = l.load()\n",
            src__d="from .lib import load\nwith open(load()): pass\n",
            src__e="from lib import *\nVALUE = load\n",
            src__f="from a import read\ndef six():\n    def inner(): read()\n",
            src__g="def seven(load): return load()\n",
            src__h="from other import load\nload()\n",
        )
        users = {
            "src/a:one",
            "src/b:two",
            "src/c:C",
            "src/d:",
            "src/e:VALUE",
            "src/f:six",
        }
        self.assertEqual(found["src/lib:load"], users)

    def test_packages_and_folders(self) -> None:
        found = links(
            pkg__INIT="from .deep.core import run_it\n",
            pkg__deep__INIT="",
            pkg__deep__core="def run_it(): pass\ndef other(): pass\n",
            pkg__deep__side="from ..deep import core\nfrom . import core as c\n"
            "def up(): core.run_it(); c.other()\n",
            app="import pkg.deep.core\nimport pkg\n"
            "def main(): pkg.deep.core.other()\ndef again(): pkg.run_it()\n",
        )
        self.assertEqual(
            found["pkg/deep/core:run_it"], {"pkg/deep/side:up", "app:again"}
        )
        self.assertEqual(found["pkg/deep/core:other"], {"pkg/deep/side:up", "app:main"})

    def test_methods(self) -> None:
        found = links(
            lib=_LIB,
            use="from lib import Store\ndef build(): return Store('x').fetch_all()\n",
            far="def later(store): store.fetch_all(); store.append(1); store.size\n",
        )
        self.assertEqual(found["lib:Store.fetch_all"], {"use:build?", "far:later?"})
        self.assertEqual(found["lib:Store.pick"], {"lib:Store.fetch_all"})
        self.assertEqual(found["lib:LIMIT"], {"lib:Store.pick"})
        code = {
            "lib.py": scan(_LIB),
            "use.py": scan("from lib import Store\nx = Store(1)\n"),
        }
        users = Links(code).users_of(("lib.py", "Store.__init__"))  # type: ignore[arg-type]
        self.assertEqual(users, {("use.py", "x"): True})

    def test_a_name_with_more_than_one_meaning(self) -> None:
        body = "from o import load\n    return load()"
        found = links(
            o="def load(): pass\n",
            fast="def load(): pass\n",
            a=f"def load(): pass\ndef one():\n    {body}\ndef two(): return load()\n",
            b="try:\n    from fast import load\nexcept ImportError:\n    def load(): pass\n"
            "def g(): return load()\n",
            c="try:\n    from fast import load\nexcept ImportError:\n    from o import load\n",
            d="import c\ndef h(): return c.load()\n",
            e="try:\n    from orjson import load\nexcept ImportError:\n    def load(): pass\n"
            "def k(): return load()\n",
        )
        self.assertEqual(found["o:load"], {"a:one", "d:h?"})
        self.assertEqual(found["fast:load"], {"b:g?", "d:h?"})
        self.assertEqual(found["a:load"], {"a:two"})
        self.assertEqual(found["b:load"], {"b:g?"})
        self.assertEqual(found["e:load"], {"e:k?"})

    def test_names_that_mean_something_else_in_a_function(self) -> None:
        found = links(
            lib="def load(): pass\n",
            a="from lib import load\ndef arg(load): return load()\n"
            "def nested():\n    def load(): pass\n    return load()\n"
            "def outer(load):\n    def inner(): return load()\n    return inner\n"
            "def small(): return [lambda load: load(), load()]\n"
            "def stored():\n    load = 1\n    return load\n"
            "def caught():\n    try: pass\n    except E as load: load()\n"
            "def matched(x):\n    match x:\n        case [*load]: load()\n"
            "def again():\n    from lib import load\n    load = load()\n"
            "def default(load=load): pass\n"
            "def typed(x: load): pass\n"
            "def method():\n    class A:\n        def load(self): pass\n    load()\n"
            "def world():\n    global load\n    load = load()\n",
        )
        self.assertEqual(
            found["lib:load"],
            {"a:small", "a:again", "a:default", "a:typed", "a:method", "a:world"},
        )

    def test_names_passed_on_by_import_star(self) -> None:
        found = links(
            pkg__INIT="from .api import *\n",
            pkg__api="from .core import load\nfrom .deep import *\n",
            pkg__core="def load(): pass\n",
            pkg__deep="from .deeper import *\nfrom .api import *\n",
            pkg__deeper="def save(): pass\n",
            use="import pkg\nfrom pkg import save\ndef f(): pkg.load(); save()\n",
        )
        self.assertEqual(found["pkg/core:load"], {"use:f"})
        self.assertEqual(found["pkg/deeper:save"], {"use:f"})

    def test_a_package_does_not_find_its_own_files_by_their_short_name(self) -> None:
        use = "from json import dumps\ndef f(): dumps()\n"
        dumps = "def dumps(): pass\n"
        self.assertEqual(links(pkg__INIT="", pkg__json=dumps, pkg__a=use), {})
        found = links(scripts__json=dumps, scripts__a=use)
        self.assertEqual(found["scripts/json:dumps"], {"scripts/a:f"})

    def test_a_file_that_is_not_known(self) -> None:
        self.assertEqual(Links({}).origins(("x.py", "f")), [("x.py", "f")])

    def test_what_is_gone_is_found_only_where_nothing_else_has_the_name(self) -> None:
        use = scan("from lib import load\ndef f(): return load()\n")
        core = scan("def load(): pass\n")
        gone = {("lib.py", "load")}
        for files, wanted in (
            ({}, "lib.py"),
            ({"lib.py": scan("")}, "lib.py"),
            ({"lib/__init__.py": core}, "lib/__init__.py"),
            ({"src/lib.py": core}, "src/lib.py"),
            ({"lib.py": scan("from core import load\n"), "core.py": core}, "core.py"),
            ({"lib.py": scan("from core import *\n"), "core.py": core}, "core.py"),
        ):
            with self.subTest(list(files)):
                found = Links({"use.py": use, **files}, gone)
                self.assertEqual(set(found.users), {(wanted, "load")})

    def test_a_name_that_lists_and_files_have_is_not_guessed(self) -> None:
        own = "class Log:\n    def append(self): pass\n    def append_all(self): pass\n"
        found = links(own=own, far="def f(x): x.append(1); x.append_all()\n")
        self.assertNotIn("own:Log.append", found)
        self.assertEqual(found["own:Log.append_all"], {"far:f?"})

    def test_a_sure_use_stays_sure(self) -> None:
        found = Links({})
        for order in ((True, False), (False, True)):
            for sure in order:
                found._add(("a.py", str(order)), ("b.py", "f"), sure)
        self.assertEqual(set(found.users_of(("b.py", "f")).values()), {True})

    def test_a_method_that_many_classes_have_is_not_guessed(self) -> None:
        two = (
            "class A:\n    def go_on(self): pass\nclass B:\n    def go_on(self): pass\n"
        )
        self.assertNotIn("two:A.go_on", links(two=two, far="def f(x): x.go_on()\n"))
        near = links(two=two, near="from two import A\ndef f(x): x.go_on()\n")
        self.assertEqual(near["two:A.go_on"], {"near:f?"})
        self.assertNotIn("two:B.go_on", near)


class ImpactTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.git("init", "-q", "-b", "main")
        self.write("lib.py", _LIB)
        self.write("use.py", "from lib import Store, load, save\n\n\ndef first(p):\n    return load(p)\n\n\ndef second(p):\n    return save(p), Store(p)\n")  # fmt: skip
        self.write("top.py", "import use\n\n\ndef main():\n    use.first(1)\n")
        self.write("tests/test_lib.py", "from lib import save\n\n\ndef test_save():\n    save(1)\n")  # fmt: skip
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "one")

    def git(self, *args: str) -> str:
        return subprocess.run(
            ["git", "-C", str(self.root), *args],
            check=True, capture_output=True, text=True, timeout=30,
        ).stdout  # fmt: skip

    def write(self, name: str, text: str) -> None:
        path = self.root / name
        path.parent.mkdir(exist_ok=True)
        path.write_text(text, encoding="utf-8")

    def both_ways(self, *swaps: tuple[str, str], name: str = "lib.py") -> dict:
        """The impact of an edit, laid over the code after it and before it: the same."""
        text = (self.root / name).read_text(encoding="utf-8")
        new = text
        for old, other in swaps:
            self.assertIn(old, new)
            new = new.replace(old, other, 1)
        self.write(name, new)
        diff = parse_diff(self.git("diff", "HEAD"))
        after = as_data(impact(self.root, diff))
        self.write(name, text)
        before = as_data(impact(self.root, diff))
        self.assertEqual(before, after)
        self.assertEqual(after["unplaced"], [])
        return after

    def whole(self, files: dict[str, str | None]) -> dict:
        """The impact of new texts for files (None: deleted), with the change checked out or not."""
        for name, text in files.items():
            if text is None:
                (self.root / name).unlink()
            else:
                self.write(name, text)
        self.git("add", "-A")
        diff = parse_diff(self.git("diff", "HEAD", "--find-renames"))
        after = as_data(impact(self.root, diff))
        self.git("reset", "-q", "--hard")
        before = as_data(impact(self.root, diff))
        self.assertEqual(before, after)
        self.assertEqual(after["unplaced"], [])
        return after

    @staticmethod
    def uses(found: dict) -> set[str]:
        return {
            f"{file['path']}:{who} {'uses' if sure else 'may use'} {name}{' (gone)' * gone}"
            for file in found["uses"]
            for who, name, _, sure, gone in file["calls"]
        }

    def test_a_changed_line_leads_to_the_users_of_its_function(self) -> None:
        found = self.both_ways(('"x")', '"y")'))
        self.assertEqual(self.uses(found), {"use.py:first uses load"})
        self.assertEqual(found["far"], ["top.py"])
        self.assertEqual(found["untested"], [["lib.py", "load"]])

    def test_a_test_reaches_what_it_uses_through_others(self) -> None:
        found = self.both_ways(
            ("def helper(path):\n    return path", "def helper(path):\n    return 1")
        )
        self.assertEqual(self.uses(found), {"lib.py:save uses helper"})
        self.assertEqual(found["untested"], [])

    def test_lines_at_the_edges_of_a_function(self) -> None:
        for name, swap in {
            "at its end": ("    return text\n", "    return text\n    print(1)\n"),
            "at its start": ("def load(path):\n", "def load(path):\n    print(1)\n"),
            "its first line": ("def load(path):", "def load(path, more=1):"),
            "a decorator": ("def load(path):", "@cached\ndef load(path):"),
            "a line less": ('    text = os.path.join(path, "x")\n', ""),
            "an inner function": (
                "    return text\n",
                "    def deep():\n        pass\n    return text\n",
            ),
        }.items():
            with self.subTest(name):
                self.assertEqual(
                    self.uses(self.both_ways(swap)), {"use.py:first uses load"}
                )

    def test_what_is_new_has_no_users(self) -> None:
        for name, swap in {
            "a function": ("def save(", "def extra():\n    return 1\n\n\ndef save("),
            "a method": (
                "    def pick(",
                "    @property\n    def extra(self):\n        return 1\n\n    def pick(",
            ),
            "the last method": (
                "        return LIMIT\n",
                "        return LIMIT\n\n    def extra(self):\n        return 1\n",
            ),
            "an empty line": ("    return text\n", "\n    return text\n"),
            "a constant": ("LIMIT = 3\n", "LIMIT = 3\nMORE: dict = {\n    1: 2,\n}\n"),
            "an import": ("import os\n", "import os\nimport re\n"),
        }.items():
            with self.subTest(name):
                self.assertEqual(self.uses(self.both_ways(swap)), set())

    def test_classes_and_constants(self) -> None:
        self.assertEqual(
            self.uses(self.both_ways(("size = 1", "size = 2"))),
            {"use.py:second uses Store"},
        )
        self.assertEqual(
            self.uses(self.both_ways(("self.path = path", "self.path = 1"))),
            {"use.py:second uses Store.__init__"},
        )
        self.assertEqual(
            self.uses(self.both_ways(("LIMIT = 3", "LIMIT = 4"))),
            {"lib.py:Store.pick uses LIMIT"},
        )

    def test_whoever_uses_what_is_removed_is_named(self) -> None:
        found = self.both_ways(('def load(path):\n    text = os.path.join(path, "x")\n    return text\n\n\n', ""))  # fmt: skip
        self.assertEqual(self.uses(found), {"use.py:first uses load (gone)"})
        found = self.both_ways(("def load(", "def read_in("))
        self.assertEqual(self.uses(found), {"use.py:first uses load (gone)"})
        found = self.both_ways(("    def pick(self):\n        return LIMIT\n", ""))
        self.assertEqual(
            self.uses(found), {"lib.py:Store.fetch_all uses Store.pick (gone)"}
        )

    def test_a_new_file_takes_the_name_of_one_that_moves(self) -> None:
        moved = _LIB.replace('"x")', '"y")')
        user = (self.root / "use.py").read_text(encoding="utf-8").replace("from lib", "from core")  # fmt: skip
        (self.root / "lib.py").unlink()
        self.write("core.py", moved)
        self.write("use.py", user)
        self.git("add", "-A")
        diff = self.git("diff", "HEAD", "--find-renames")
        self.git("reset", "-q", "--hard")
        new = [Line("+", "def fresh(): return 1", None, 1)]
        files = [FileDiff("lib.py", "added", hunks=[Hunk("", new)])]
        files += parse_diff(diff).files
        found = as_data(impact(self.root, Diff(files, False)))
        self.assertEqual(found["unplaced"], [])
        self.assertIn("use.py:first uses load", self.uses(found))
        self.assertIn("tests/test_lib.py:test_save uses save (gone)", self.uses(found))

    def test_what_uses_removed_code_comes_first(self) -> None:
        self.write("use.py", "from lib import load, save\n\ndef a():\n    load(1)\n\ndef z():\n    save(1)\n")  # fmt: skip
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "two")
        self.write("lib.py", _LIB.replace("return text", "return [text]").replace("def save", "def store"))  # fmt: skip
        calls = as_data(impact(self.root, uncommitted(self.root)))["uses"]
        calls = next(use["calls"] for use in calls if use["path"] == "use.py")
        self.assertEqual([(call[1], call[4]) for call in calls][-1], ("load", False))
        self.assertEqual(calls[0][1:2] + calls[0][4:], ["save", True])

    def test_a_removed_constant_and_a_new_file(self) -> None:
        found = self.both_ways(("LIMIT = 3\n", ""))
        self.assertEqual(self.uses(found), {"lib.py:Store.pick uses LIMIT (gone)"})
        self.assertEqual(found["untested"], [])
        self.write("new.py", "from lib import load\nA = 1\ndef b(): return A\n")
        self.git("add", "new.py")
        self.assertEqual(
            as_data(impact(self.root, parse_diff(self.git("diff", "HEAD"))))["touched"],
            0,
        )

    def test_a_function_that_moved_but_is_still_passed_on_is_not_gone(self) -> None:
        load = 'def load(path):\n    text = os.path.join(path, "x")\n    return text\n'
        rest = _LIB.replace(load, "")
        for passed_on, moved, wanted in (
            ("from core import load\n", load, set()),
            ("from core import *\n", load, set()),
            ("from core import load\n", load + "    # more\n    print(1)\n", {"use.py:first uses load"}),
            ("from elsewhere import load\n", "", {"use.py:first uses load"}),
        ):  # fmt: skip
            with self.subTest(passed_on + moved):
                files = {
                    "lib.py": rest.replace("import os\n", passed_on),
                    "core.py": "import os\n\n\n" + moved,
                }
                found = self.whole(files)
                self.assertEqual(self.uses(found), wanted)

    def test_a_file_that_is_deleted_or_renamed(self) -> None:
        everything = {"use.py:first uses load (gone)", "use.py:second uses Store (gone)", "use.py:second uses save (gone)", "tests/test_lib.py:test_save uses save (gone)"}  # fmt: skip
        for command in (["rm", "-q", "lib.py"], ["mv", "lib.py", "moved.py"]):
            with self.subTest(command[0]):
                self.git(*command)
                diff = parse_diff(self.git("diff", "HEAD", "--find-renames"))
                after = self.uses(as_data(impact(self.root, diff)))
                self.git("reset", "-q", "--hard")
                before = self.uses(as_data(impact(self.root, diff)))
                self.assertLessEqual(everything, after)
                self.assertLessEqual(everything, before)

    def test_changed_code_that_still_uses_what_is_gone_is_named(self) -> None:
        load = 'def load(path):\n    text = os.path.join(path, "x")\n    return text\n'
        use = (self.root / "use.py").read_text(encoding="utf-8")
        gone = {"lib.py": _LIB.replace(load, "")}
        found = self.whole({**gone, "use.py": use.replace("    return load", "    print(1)\n    return load")})  # fmt: skip
        main = {"top.py:main uses first"}  # it changed too
        self.assertEqual(self.uses(found), {"use.py:first uses load (gone)", *main})
        found = self.whole({**gone, "use.py": use.replace("load(p)", "1")})
        self.assertEqual(
            self.uses(found), {"use.py: uses load (gone)", *main}
        )  # the import
        fixed = use.replace("load(p)", "1").replace("load, ", "")
        self.assertEqual(self.uses(self.whole({**gone, "use.py": fixed})), main)
        new = {**gone, "use.py": fixed, "new.py": "import lib\nlib.load(1)\n"}
        self.assertEqual(
            self.uses(self.whole(new)), {"new.py: uses load (gone)", *main}
        )

    def test_what_a_file_no_longer_passes_on_is_gone(self) -> None:
        self.write("pkg/__init__.py", "import os\nfrom lib import load\n")
        self.write("more.py", "from pkg import load\n")
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "two")
        found = self.whole({"pkg/__init__.py": ""})
        self.assertEqual(self.uses(found), {"more.py: uses load (gone)"})
        self.assertEqual(found["touched"], 1)

    def test_a_file_that_moved_but_is_found_by_the_same_name(self) -> None:
        for place in ("lib/__init__.py", "src/lib.py"):
            with self.subTest(place):
                found = self.whole({"lib.py": None, place: _LIB})
                self.assertEqual(self.uses(found), set())
                text = _LIB.replace('"x")', '"y")')
                found = self.whole({"lib.py": None, place: text})
                self.assertEqual(self.uses(found), {"use.py:first uses load"})

    def test_a_method_that_moved_to_another_class(self) -> None:
        pick = "    def pick(self):\n        return LIMIT\n"
        for head, gone in (("class Other:\n", " (gone)"), ("class Base:\n", "")):
            text = _LIB.replace(pick, "").replace("class Store:", head + pick + "\n\nclass Store:")  # fmt: skip
            if not gone:
                text = text.replace("class Store:", "class Store(Base):")
            with self.subTest(head):
                self.assertIn(
                    f"lib.py:Store.fetch_all uses Store.pick{gone}",
                    self.uses(self.whole({"lib.py": text})),
                )

    def commit(self, **files: str) -> None:
        for name, text in files.items():
            self.write(name.replace("__", "/") + ".py", text)
        self.git("add", "-A")
        self.git(
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "--allow-empty",
            "-qm",
            "more",
        )

    def test_a_file_that_a_package_no_longer_imports_is_not_gone(self) -> None:
        self.commit(
            pkg__core="def load():\n    return 1\n",
            tests__test_core="from pkg import core\nimport pkg.core\n\n\ndef test_load():\n    core.load()\n    pkg.core.load()\n",
        )  # fmt: skip
        start, core = "pkg/__init__.py", "def load():\n    return 2\n"
        self.commit(pkg__folder__a="def far():\n    return 1\n", more="from pkg import folder\nfrom pkg.folder import a\n")  # fmt: skip
        self.write(start, "from . import folder\n")
        self.commit()
        self.assertEqual(self.uses(self.whole({start: ""})), set())
        for text in ("from . import core\n", "from pkg import core\n", "from ..pkg import core\n"):  # fmt: skip
            with self.subTest(text):
                self.write(start, text)
                self.commit()
                found = self.whole({start: ""})
                self.assertEqual((found["touched"], self.uses(found)), (0, set()))
                found = self.whole({start: "", "pkg/core.py": core})
                self.assertEqual(self.uses(found), {"tests/test_core.py:test_load uses load"})  # fmt: skip
                self.assertEqual(found["untested"], [])

    def test_a_file_that_goes_with_its_import(self) -> None:
        self.commit(pkg__core="x = 1\n", u="from pkg import core\n")  # fmt: skip
        self.write("pkg/__init__.py", "from . import core\n")
        self.commit()
        found = self.whole({"pkg/__init__.py": "", "pkg/core.py": None})
        self.assertEqual(self.uses(found), {"u.py: uses core (gone)"})

    def test_a_function_with_the_name_of_its_file(self) -> None:
        load, start = "def load():\n    return 1\n", "pkg/__init__.py"
        self.commit(
            pkg__load=load, u="from pkg import load\n\n\ndef f():\n    load()\n"
        )
        for text in ("from .load import load\n", load):
            for after in ("", None):
                with self.subTest(text=text, after=after):
                    self.write(start, text)
                    self.commit()
                    found = self.whole({start: after})
                    self.assertEqual(self.uses(found), {"u.py:f uses load (gone)"})

    def test_a_method_that_no_base_class_has_is_gone(self) -> None:
        self.commit(
            base="class Base:\n    kept = 1\n    def held(self):\n        return 1\n",
            u="from s import S\n\n\ndef g():\n    return S.size, S.held, S.kept\n",
        )
        body = "    a = 1\n" + "".join(f"    def {name}(self):\n        return 1\n" for name in ("size", "held", "kept"))  # fmt: skip
        every = {f"u.py:g uses S.{name}" for name in ("size", "held", "kept")}
        for head, inherited in (
            ("import abc\nclass S(abc.ABC):\n", set()),
            ("from base import Base\nclass S(Base[int]):\n", {"held", "kept"}),
            ("import base\nclass M(base.Base): pass\nclass S(M):\n", {"held", "kept"}),
            (
                "class M:\n    def __getattr__(self, name): pass\nclass S(M):\n",
                {"size", "held", "kept"},
            ),
            ("from elsewhere import B\nclass S(B):\n", {"size", "held", "kept"}),
            ("class S(make()):\n", {"size", "held", "kept"}),
        ):
            with self.subTest(head):
                self.write("s.py", head + body)
                self.commit()
                used = self.uses(self.whole({"s.py": head + "    a = 1\n"}))
                wanted = {use if use.split(".")[-1] in inherited else f"{use} (gone)" for use in every}  # fmt: skip
                self.assertEqual(used, wanted)

    def test_a_removed_function_with_a_name_that_python_has(self) -> None:
        self.commit(m="def open():\n    return 1\n", u="from m import open\n")
        self.assertEqual(self.uses(self.whole({"m.py": ""})), {"u.py: uses open (gone)"})  # fmt: skip
        listed = "__all__ = ['open']\n"
        self.assertEqual(self.uses(self.whole({"m.py": listed})), {"u.py: uses open (gone)"})  # fmt: skip
        lazy = "def __getattr__(name):\n    return 1\n"
        self.assertEqual(self.uses(self.whole({"m.py": lazy})), {"u.py: uses open (gone)"})  # fmt: skip

    def test_what_can_still_be_used_is_not_called_gone(self) -> None:
        size = "    @property\n    def size(self):\n        return 1\n"
        head = "class S:\n    def __init__(self):\n        self.a = 1\n\n"
        self.commit(
            s=head + size,
            m="LIMIT = 1\nfrom six.moves import range\nx = range(3)\n",
            u="from s import S\nfrom m import LIMIT\n\n\ndef g(s: S):\n    return s.size, LIMIT\n",
        )  # fmt: skip
        for name, text in (
            ("s.py", head.replace("self.a = 1", "self.size = 1")),
            ("s.py", head + "    size: int = 1\n"),
            ("s.py", head + "    def __getattr__(self, name):\n        return 1\n"),
        ):
            with self.subTest(text):
                found = self.whole({name: text})
                self.assertIn("u.py:g may use S.size", self.uses(found))
                self.assertNotIn("gone", str(self.uses(found)))
        for text in (
            "with open('x') as LIMIT:\n    pass\nx = range(3)\n",
            "_LATER = {'LIMIT': 1}\n\n\ndef __getattr__(name):\n    return _LATER[name]\n\n\nx = range(3)\n",
        ):
            with self.subTest(text):
                used = {use for use in self.uses(self.whole({"m.py": text})) if "gone" in use}  # fmt: skip
                self.assertEqual(used, set())
        found = self.whole({"s.py": head.replace("self.a", "self.size.a")})
        self.assertLessEqual({"s.py:S.__init__ uses S.size (gone)", "u.py:g may use S.size (gone)"}, self.uses(found))  # fmt: skip

    def test_a_class_that_moved_with_a_changed_method(self) -> None:
        a = _LIB.index("class Store")
        core = "LIMIT = 3\n\n\n" + _LIB[a:].replace("self.pick()", "self.pick() + 1")
        found = self.whole({"lib.py": _LIB[:a] + "from core import Store\n", "core.py": core})  # fmt: skip
        self.assertEqual((found["touched"], self.uses(found)), (1, set()))
        self.assertEqual(found["untested"], [["core.py", "Store.fetch_all"]])

    def test_a_file_that_only_moved_touches_nothing(self) -> None:
        found = self.whole({"lib.py": None, "lib/__init__.py": _LIB})
        self.assertEqual(found["touched"], 0)

    def test_a_value_of_an_object_is_no_method_of_another_class(self) -> None:
        self.commit(
            s="class S:\n    def _origin(self):\n        return 1\n",
            t="class T:\n    def __init__(self):\n        self._origin = 1\n\n    def go(self):\n        return self._origin\n",
        )  # fmt: skip
        self.assertEqual(self.uses(self.whole({"s.py": "class S:\n    pass\n"})), set())

    def test_many_removed_names_do_not_take_long(self) -> None:
        many = "".join(f"n{at} = " for at in range(2_000)) + '"""' + "x 'y' " * 40_000 + '"""\n'  # fmt: skip
        lazy = "def __getattr__(name):\n    return name\n\n\n" + many
        self.commit(lazy=lazy + "".join(f"m{at} = " for at in range(2_000)) + "1\n")
        names = "".join(f"from . import f{at}\n" for at in range(6_000))
        self.write("pkg/__init__.py", names)
        for at in range(1_000):
            (self.root / f"pkg/f{at}.py").write_text("x = 1\n", encoding="utf-8")
        self.commit()
        self.write("lazy.py", lazy)
        self.write("pkg/__init__.py", "")
        diff = parse_diff(self.git("diff", "HEAD"))
        start = time.monotonic()
        found = impact(self.root, diff)
        self.assertLess(time.monotonic() - start, 15)
        self.assertEqual(sum(found.touched.values()), 2_000)

    def test_the_time_limit_holds_for_what_is_removed(self) -> None:
        stars = "".join(f"from m{at} import *\n" for at in range(12_000))
        names = ", ".join(f"n{at}" for at in range(8_000))
        self.write("m1.py", "from lib import *\n")
        for limit, cut in ((50, False), (-1, True)):
            start = time.monotonic()
            self.write("lib.py", stars)
            hunk = Hunk("", [Line("-", f"{names} = q", 12_001, None), Line(" ", "", 12_002, 12_001)])  # fmt: skip
            hunk.lines[:0] = [Line(" ", f"from m{at} import *", at + 1, at + 1) for at in range(11_990, 12_000)]  # fmt: skip
            with unittest.mock.patch("cli.change_impact._MAX_SECONDS", limit):
                found = impact(self.root, Diff([FileDiff("lib.py", hunks=[hunk])]))
            self.assertEqual((found.cut, len(found.touched)), (cut, 0 if cut else 8_000))  # fmt: skip
            self.assertLess(time.monotonic() - start, 15)

    def test_definitions_that_come_in_two_or_together(self) -> None:
        text = (
            "import sys\n\nA, (B, *C) = 1, (2, 3)\n\nif sys.platform == 'win32':\n"
            "    def where():\n        return 1\nelse:\n    def where():\n        return 2\n\n\n"
            "class P:\n    @property\n    def side(self):\n        return 3\n\n"
            "    @side.setter\n    def side(self, value):\n        pass\n"
        )
        self.write("two.py", text)
        self.write("uses.py", "from two import B, C, P, where\n\n\ndef f(p: P):\n    return where(), p.side\n\n\ndef g():\n    return B, C\n")  # fmt: skip
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "two")
        for old, wanted in (
            ("return 1", {"uses.py:f uses where"}),
            ("return 2", {"uses.py:f uses where"}),
            ("return 3", {"uses.py:f may use P.side"}),
            ("(2, 3)", {"uses.py:g uses B", "uses.py:g uses C"}),
        ):
            with self.subTest(old):
                found = self.both_ways((old, old + "+ 1" if old[0] == "r" else "(2, 4)"), name="two.py")  # fmt: skip
                self.assertEqual(self.uses(found), wanted)

    def test_a_test_in_the_same_change_counts(self) -> None:
        text = "from lib import load\n\n\ndef test_load():\n    load(1)\n"
        change = {"lib.py": _LIB.replace('"x")', '"y")')}
        self.assertEqual(self.whole(change)["untested"], [["lib.py", "load"]])
        new = {"tests/test_load.py": text, "new.py": "import lib\nlib.load(1)\n"}
        found = self.whole({**change, **new})
        self.assertEqual(found["untested"], [])
        self.assertEqual(self.uses(found), {"use.py:first uses load"})

    def test_an_empty_file_that_gets_code(self) -> None:
        self.write("empty.py", "")
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "two")
        self.assertEqual(self.uses(self.whole({"empty.py": "x = 1\n"})), set())

    def test_a_test_that_cannot_be_parsed_is_named(self) -> None:
        change = {"lib.py": _LIB.replace('"x")', '"y")')}
        self.assertEqual(self.whole(change)["untested"], [["lib.py", "load"]])
        self.commit(test_bad="def (:\n")
        self.write("lib.py", change["lib.py"])
        found = as_data(impact(self.root, uncommitted(self.root)))
        self.assertEqual((found["unplaced"], found["untested"]), (["test_bad.py"], []))

    def test_a_broken_test_that_only_the_change_has(self) -> None:
        self.commit(test_old="def test_it(): pass\n")
        for name in ("test_new.py", "test_old.py"):
            with self.subTest(name):
                self.write("lib.py", _LIB.replace('"x")', '"y")'))
                self.write(name, "def test_it(:\n")
                self.git("add", "-A")
                diff = parse_diff(self.git("diff", "HEAD"))
                self.git("reset", "-q", "--hard")
                found = impact(self.root, diff)
                self.assertEqual((found.unplaced, found.untested), ([name], []))
                self.assertIn(("lib.py", "load"), found.touched)

    def test_nothing_is_called_untested_when_not_all_was_read(self) -> None:
        self.write("lib.py", _LIB.replace('"x")', '"y")'))
        diff = parse_diff(self.git("diff", "HEAD"))
        self.assertEqual(as_data(impact(self.root, diff))["cut"], False)
        diff.cut = True
        found = as_data(impact(self.root, diff))
        self.assertEqual((found["cut"], found["untested"]), (True, []))
        diff.cut = False
        with unittest.mock.patch("cli.change_impact.MAX_USING_FILES", 0):
            self.assertTrue(impact(self.root, diff).cut)
        files, lines, _ = Code().read(self.root, math.inf, {"lib.py"})
        read = types.SimpleNamespace(read=lambda *_: (files, lines, False), unread_tests=list)
        for code in (None, read):  # the time is up while reading, or after it
            with unittest.mock.patch("cli.change_impact._MAX_SECONDS", -1):
                found = impact(self.root, diff, code)  # type: ignore[arg-type]
            self.assertEqual((found.cut, found.untested, found.uses), (True, [], {}))

    def test_a_file_that_is_too_long(self) -> None:
        self.commit(big="x = 1\n" * 60_000)
        self.write("big.py", "y = 1\n" + "x = 1\n" * 60_000)
        diff = parse_diff(self.git("diff", "HEAD"))
        found = impact(self.root, diff)
        self.assertEqual((found.unplaced, found.touched), (["big.py"], {}))
        self.assertEqual(Code().read(self.root, math.inf, {"big.py"})[1], {"big.py": None})  # fmt: skip

    def test_a_class_that_becomes_a_dataclass(self) -> None:
        text = "class S:\n    def __init__(self, a):\n        self.a = a\n"
        self.commit(s=text, u="from s import S\n\n\ndef f():\n    S(1)\n")
        new = (
            "from dataclasses import dataclass\n\n\n@dataclass\nclass S:\n    a: int\n"
        )
        used = self.uses(self.whole({"s.py": new}))
        self.assertEqual(used, {"u.py:f uses S", "u.py:f uses S.__init__"})

    def test_methods_that_python_calls_itself(self) -> None:
        init, one = "    def __init__(self, a):\n        pass\n", "        return 1\n"
        many = "".join(f"    def __m{at}__(self):\n{one}" for at in range(8))
        text = "class S:\n" + many + init + "    def __repr__(self):\n" + one
        self.commit(s=text, u="from s import S\n\n\ndef f():\n    S(1)\n")
        wider = init.replace("a)", "a, b)")
        found = self.whole({"s.py": "class S:\n" + wider + "    b = 1\n"})
        used = self.uses(found)
        self.assertIn("u.py:f uses S.__init__", used)
        self.assertEqual(sum("gone" in use for use in used), 4)
        for old, wanted in ((init, " (gone)"), ("    def __repr__(self):\n" + one, "")):  # fmt: skip
            found = self.whole({"s.py": text.replace(old, "")})
            name = old.split("def ")[1].split("(")[0]
            self.assertEqual(self.uses(found), {f"u.py:f uses S.{name}{wanted}"})

    def test_a_removed_and_a_changed_method(self) -> None:
        body = "class S:\n    def __init__(self):\n        self.a = 1\n\n"
        self.commit(s=body + "    def __call__(self):\n        return 1\n", u="from s import S\n\n\ndef f():\n    S()()\n")  # fmt: skip
        found = self.whole({"s.py": body.replace("1", "2")})
        self.assertEqual(
            self.uses(found),
            {"u.py:f uses S.__call__ (gone)", "u.py:f uses S.__init__"},
        )

    def test_many_methods_and_users_do_not_multiply(self) -> None:
        methods = "".join(
            f"    def __a{at}__(self):\n        return 1\n" for at in range(1_000)
        )
        users = "".join(f"def f{at}():\n    return S()\n" for at in range(4_000))
        twice = ("".join(f"k{at} = " for at in range(4_000)) + '"""' + "x\n" * 50_000 + '"""\n') * 2  # fmt: skip
        self.commit(s="class S:\n" + methods, u="from s import S\n" + users, t=twice)
        self.write("s.py", ("class S:\n" + methods).replace("return 1", "return 2"))
        self.write("t.py", twice + "x = 1\n")
        diff = parse_diff(self.git("diff", "HEAD"))
        tracemalloc.start()
        self.addCleanup(tracemalloc.stop)
        found = impact(self.root, diff)
        self.assertLess(tracemalloc.get_traced_memory()[1], 400_000_000)
        self.assertEqual(sum(map(len, found.uses.values())), 5 * 4_000)
        self.assertEqual(found.unplaced, [])

    def test_the_time_can_run_out_in_each_step(self) -> None:
        self.write("lib.py", _LIB.replace('"x")', '"y")'))
        diff = parse_diff(self.git("diff", "HEAD"))
        files, lines, _ = Code().read(self.root, math.inf, {"lib.py"})
        for early, late in ((0.0, 9.0), (9.0, 0.0)):  # when linking, when comparing
            code = types.SimpleNamespace(read=lambda *_: (dict(files), dict(lines), False), unread_tests=list)  # fmt: skip
            ticks = iter([0.0])
            clock = types.SimpleNamespace(monotonic=lambda: next(ticks, early))  # noqa: B023
            other = types.SimpleNamespace(monotonic=lambda: late)  # noqa: B023
            with (
                unittest.mock.patch("cli.change_impact.time", clock),
                unittest.mock.patch("cli.code_links.time", other),
                unittest.mock.patch("cli.change_impact._MAX_SECONDS", 5.0),
            ):
                found = impact(self.root, diff, code)  # type: ignore[arg-type]
            self.assertEqual((found.cut, found.uses), (True, {}))

    def test_a_deleted_file_whose_lines_are_not_shown(self) -> None:
        found = impact(self.root, Diff([FileDiff("lib.py", "deleted")]))
        self.assertIn(("lib.py", "load"), found.touched)
        self.assertTrue(all(found.touched.values()))

    def test_secrets_in_names_are_masked(self) -> None:
        key = "ghp_" + "a1B2" * 9
        self.write("lib.py", f"def {key}():\n    return 1\n")
        self.write("use.py", f"import lib\n\n\ndef by_{key}():\n    lib.{key}()\n\n\ndef {key}():\n    lib.{key}()\n")  # fmt: skip
        self.git("add", "-A")
        self.git("-c", "user.name=t", "-c", "user.email=t@t", "commit", "-qm", "two")
        self.write("lib.py", f"def {key}():\n    return 2\n")
        found = impact(self.root, parse_diff(self.git("diff", "HEAD")))
        self.assertEqual(len(found.uses["use.py"]), 2)
        self.assertNotIn("a1B2a1B2a1B2a1B2 uses", "\n".join(as_lines(found)))
        self.assertNotIn(f'"{key}"', json.dumps(as_data(found)))

    def test_many_uses_in_one_file_are_counted_but_not_all_sent(self) -> None:
        callers = "".join(f"def f{at}():\n    load(1)\n\n\n" for at in range(25))
        self.write("many.py", "from lib import load\n\n\n" + callers)
        self.write("lib.py", _LIB.replace('"x")', '"y")'))
        found = as_data(impact(self.root, parse_diff(self.git("diff", "HEAD"))))
        many = next(file for file in found["uses"] if file["path"] == "many.py")
        self.assertEqual((many["total"], len(many["calls"])), (25, 20))

    def test_code_that_moved_is_found_and_other_code_is_named(self) -> None:
        self.write("lib.py", _LIB.replace('"x")', '"y")'))
        diff = parse_diff(self.git("diff", "HEAD"))
        self.write("lib.py", "# more\n" * 9 + _LIB)
        found = as_data(impact(self.root, diff))
        self.assertEqual(self.uses(found), {"use.py:first uses load"})
        self.write("lib.py", "def load(p):\n    return 2\n")
        found = as_data(impact(self.root, diff))
        self.assertEqual((self.uses(found), found["unplaced"]), (set(), ["lib.py"]))
        self.write("lib.py", "def load(p:\n")
        self.assertEqual(as_data(impact(self.root, diff))["unplaced"], ["lib.py"])

    def test_the_nearest_of_equal_places_is_taken(self) -> None:
        body = "def f{}():\n    a = 1\n    b = 2\n    c = 3\n    d = 4\n    e = 5\n\n\n"
        text = "".join(body.format(at) for at in range(9))
        self.write("same.py", text)
        lines = [Line(" ", "    a = 1", 36, 36), Line(" ", "    b = 2", 37, 37), Line("-", "    c = 3", 38, None), Line("+", "    c = 0", None, 38), Line(" ", "    d = 4", 39, 39)]  # fmt: skip
        found = impact(self.root, Diff([FileDiff("same.py", hunks=[Hunk("", lines)])]))
        self.assertEqual(list(found.touched), [("same.py", "f4")])

    def test_what_tests_use_leads_no_further(self) -> None:
        self.write(
            "tests/test_more.py", "from tests.test_lib import test_save\ntest_save()\n"
        )
        self.write("tests/helper.py", "x = 1\n")
        self.write("plain.py", "from tests.test_lib import test_save\ntest_save()\n")
        found = self.both_ways(("def save(path):\n", "def save(path):\n    print(1)\n"))
        self.assertEqual(found["far"], [])

    def test_code_is_read_again_only_when_it_changed(self) -> None:
        code = Code()
        first = code.read(self.root, math.inf, ())[0]
        self.write("use.py", "x = 1\n")
        again, lines, _ = code.read(self.root, math.inf, {"use.py"})
        self.assertEqual(lines, {"use.py": "x = 1\n"})
        self.assertIs(first["lib.py"], again["lib.py"])
        self.assertEqual(list(again["use.py"].definitions), ["x"])

    def test_the_engine_and_the_command(self) -> None:
        engine = ChatSessionEngine(types.SimpleNamespace(project_root=str(self.root)))
        self.write("lib.py", _LIB.replace('"x")', '"y")  # ghp_' + "a1B2" * 9))
        self.assertNotIn("a1B2a1B2", str(engine.review("changes")))
        self.assertEqual(
            self.uses(engine.impact("changes")), {"use.py:first uses load"}
        )
        engine.review("branch")
        self.assertEqual(
            self.uses(engine.impact("changes")), {"use.py:first uses load"}
        )
        from cli.review import review_command

        with unittest.mock.patch(
            "cli.host.open_project.project_root_for", return_value=self.root
        ):
            said = CliRunner().invoke(review_command, ["changes", "--uses"])
            plain = CliRunner().invoke(review_command, ["changes"])
        self.assertEqual((said.exit_code, plain.exit_code), (0, 0), said.output)
        self.assertIn("use.py: first uses load\n", said.output)
        self.assertIn("some calls through objects are missed", said.output)
        self.assertNotIn("uses", plain.output)

    def test_random_code_and_changes_never_raise(self) -> None:
        pick = random.Random(3)
        words = ["def f(a):", "class C:", "    def m(self):", "        return self.m()", "import os", "from . import x", "from .... import y as z", "from lib import *", "import lib.a.b", "    pass", "x = f(1).m.n", "@d", "", "\t", "if 1:", "try:", "except E:", "    x: int = 3", "a, *b = c", "global q", "lambda: f", "'''", "\\", "é = 1", "\x00", "with a as f:", "match x:", "    case C(): m"]  # fmt: skip
        files = ["lib.py", "use.py", "é.py", "../x.py", "", "a/b.py", "/dev/null"]
        for _ in range(150):
            text = "\n".join(pick.choices(words, k=pick.randrange(12)))
            self.write("lib.py", text)
            made = []
            for _ in range(pick.randrange(4)):
                lines = [Line(pick.choice(" +-"), pick.choice(words), pick.choice([None, 0, 1, 5, 10**9]), pick.choice([None, 0, 2, 3, 10**9])) for _ in range(pick.randrange(8))]  # fmt: skip
                made.append(FileDiff(pick.choice(files), pick.choice(["changed", "added", "deleted", "renamed", "?"]), pick.choice(files), "", [Hunk("", lines[:3]), Hunk("", lines[3:])]))  # fmt: skip
            found = impact(self.root, Diff(made))
            as_data(found), as_lines(found)

    def test_code_made_to_take_long_does_not(self) -> None:
        many = 7_500
        for name, text in {
            "one method in many classes": "".join(f"class A{at}:\n def go_on(s): s.go_on()\n" for at in range(many)),
            "many meanings": "".join(f"from m{at} import f as x\n" for at in range(many)) + "".join(f"x.a{at}\n" for at in range(many)),
            "long chains": "a" + ".b" * 90 + "\n" + ("a" + ".b" * 900 + "\n") * 100,
            "one function": "def f():\n" + "    f()\n" * (many * 2),
        }.items():  # fmt: skip
            with self.subTest(name):
                self.write("lib.py", text)
                lines = [Line("-", "    f()", at, None) for at in range(1, 10_000)]
                hunks = [
                    Hunk("", [Line(" ", "    f()", at, at)] * 4)
                    for at in range(1, 2_000)
                ]
                start = time.monotonic()
                impact(
                    self.root,
                    Diff([FileDiff("lib.py", hunks=[Hunk("", lines), *hunks])]),
                )
                self.assertLess(time.monotonic() - start, 15)


if __name__ == "__main__":
    unittest.main()
