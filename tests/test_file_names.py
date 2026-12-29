"""The files an @name can mean: which are suggested, in which order, and which one is attached."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.serve import file_names
from cli.serve.engine import ChatSessionEngine
from cli.serve.file_names import FileNames
from cli.tui.paste_drop import mention_roots, resolve_mention_path


class _Case(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve() / "project"
        self.root.mkdir()

    def write(self, *names: str) -> None:
        for name in names:
            path = self.root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(name, encoding="utf-8")

    def git(self, *args: str) -> None:
        subprocess.run(
            ["git", "-C", str(self.root), *args],
            check=True,
            capture_output=True,
            timeout=20,
        )


class SuggestTests(_Case):
    def test_the_best_match_comes_first(self) -> None:
        self.write(
            "src/app.py",
            "docs/myapp.md",
            "app/one.txt",
            "lib/map/x.py",
            "wapp/y.c",
            "other.txt",
        )
        find = FileNames().find
        self.assertEqual(
            find(self.root, "app"),
            ["src/app.py", "app/one.txt", "docs/myapp.md", "wapp/y.c"],
        )
        self.assertEqual(find(self.root, "APP.P"), ["src/app.py"])
        self.assertEqual(find(self.root, "map\\x"), ["lib/map/x.py"])
        self.assertEqual(find(self.root, "none"), [])
        self.assertEqual(find(self.root, "")[0], "other.txt")

    def test_only_what_an_at_name_can_say(self) -> None:
        self.write("a b.md", "a.md", "a,", "ü.md", "'q.md", "q'")
        self.assertEqual(sorted(FileNames().find(self.root, "")), ["a.md", "ü.md"])

    def test_git_leaves_out_what_is_ignored_or_gone(self) -> None:
        self.write("keep.py", "gone.py", "new.py", "secret.log", ".gitignore")
        (self.root / ".gitignore").write_text("*.log\n", encoding="utf-8")
        self.git("init", "-q")
        self.git("add", "keep.py", "gone.py")
        (self.root / "gone.py").unlink()
        self.assertEqual(
            sorted(FileNames().find(self.root, "")), [".gitignore", "keep.py", "new.py"]
        )

    def test_without_git_big_folders_are_left_out(self) -> None:
        self.write("node_modules/a.js", ".venv/a.js", "src/a.js")
        self.assertEqual(FileNames().find(self.root, "a.js"), ["src/a.js"])

    def test_a_few_and_not_read_each_time(self) -> None:
        self.write(*(f"f{i}.txt" for i in range(12)))
        names = FileNames()
        with mock.patch.object(file_names, "_listed", wraps=file_names._listed) as read:
            self.assertEqual(len(names.find(self.root, "f")), 8)
            names.find(self.root, "f1")
            self.assertEqual(read.call_count, 1)
            names.find(self.root / "..", "f")
            self.assertEqual(read.call_count, 2)
            with mock.patch.object(file_names, "_KEEP_SECONDS", -1):
                names.find(self.root / "..", "f")
            self.assertEqual(read.call_count, 3)

    def test_a_link_out_of_the_project_is_not_suggested(self) -> None:
        self.write("a.md")
        (self.root.parent / "out.md").write_text("private", encoding="utf-8")
        (self.root / "out.md").symlink_to("../out.md")
        (self.root / "in.md").symlink_to("a.md")
        (self.root / "ring.md").symlink_to("ring.md")
        self.assertEqual(sorted(FileNames().find(self.root, "")), ["a.md", "in.md"])

    def test_odd_questions(self) -> None:
        self.write("a.md")
        for part in ("\0", "../", "*", "[", "\ud800", "x" * 100_000):
            self.assertEqual(FileNames().find(self.root, part), [], repr(part[:9]))
        self.assertEqual(FileNames().find(self.root / "missing", ""), [])

    def test_the_engine_looks_in_its_project(self) -> None:
        self.write("a.md")
        engine = ChatSessionEngine(SimpleNamespace(project_root=str(self.root)))
        self.assertEqual(engine.file_names("a"), ["a.md"])


class ResolveTests(_Case):
    def test_a_folder_of_the_project_comes_before_the_next_root(self) -> None:
        self.write("sub/one.md", "sub/today.md")
        other = self.root.parent / "other"
        (other / "notes").mkdir(parents=True)
        for name in ("one.md", "notes/today.md"):
            (other / name).write_text("x", encoding="utf-8")
        for name, wanted in {
            "one.md": self.root / "sub/one.md",
            "ONE.md": self.root / "sub/one.md",
            "notes/today.md": other / "notes/today.md",
            "gone/today.md": self.root / "sub/today.md",
        }.items():
            self.assertEqual(resolve_mention_path(name, [self.root, other]), wanted)

    def test_an_unknown_name_is_looked_for_once(self) -> None:
        with mock.patch("cli.tui.paste_drop.os.walk", return_value=[]) as walk:
            self.assertIsNone(resolve_mention_path("john", [self.root]))
        self.assertEqual(walk.call_count, 1)

    def test_an_unknown_user_is_a_name_like_any_other(self) -> None:
        self.write("~nobody-here.md")
        self.assertIsNone(resolve_mention_path("~nobody-there", [self.root]))
        self.assertIsNone(resolve_mention_path("~a\0b", [self.root]))
        self.assertEqual(
            resolve_mention_path("~nobody-here.md", [self.root]),
            self.root / "~nobody-here.md",
        )

    def test_the_open_project_comes_before_every_other_folder(self) -> None:
        """README.md is also in Sophon's own folder and where it was started."""
        self.write("README.md", "docs/README.md")
        elsewhere = self.root.parent / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "README.md").write_text("wrong", encoding="utf-8")
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(elsewhere)
        roots = mention_roots([self.root])
        self.assertEqual(roots[0], self.root)
        self.assertEqual(
            resolve_mention_path("README.md", roots), self.root / "README.md"
        )
        self.assertEqual(
            resolve_mention_path(str(elsewhere / "README.md"), roots),
            elsewhere / "README.md",
        )


if __name__ == "__main__":
    unittest.main()
