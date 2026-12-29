"""The Map view of the app: its script, what the engine gives it, and that it is the same city as the
picture of `sophon-cli map --svg`."""

from __future__ import annotations

import json
import random
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli import code_city
from cli.code_map import FileFacts
from cli.serve.engine import ChatSessionEngine
from integrations.git_diff import DiffError

_CHECK = Path(__file__).resolve().parent / "js" / "serve_map_check.mjs"
_IMPACT_CHECK = _CHECK.with_name("serve_impact_check.mjs")
_INSIDE_CHECK = _CHECK.with_name("serve_inside_check.mjs")
_FOLDERS_CHECK = _CHECK.with_name("serve_folders_check.mjs")
_IMPROVE_CHECK = _CHECK.with_name("serve_improve_check.mjs")
_STEPS_CHECK = _CHECK.with_name("serve_steps_check.mjs")


class MapViewTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)

    def _node(self, *args: str, check: Path = _CHECK) -> str:
        node = shutil.which("node")
        if node is None:
            self.skipTest(
                "node is not installed; the map's JavaScript checks did not run"
            )
        done = subprocess.run(
            [node, str(check), *args],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(done.returncode, 0, done.stderr or done.stdout)
        return done.stdout

    def test_the_script(self) -> None:
        self.assertIn("map checks passed", self._node())

    def test_the_script_for_what_a_change_can_break(self) -> None:
        self.assertIn("impact checks passed", self._node(check=_IMPACT_CHECK))

    def test_the_script_for_the_folders(self) -> None:
        self.assertIn("folders checks passed", self._node(check=_FOLDERS_CHECK))

    def test_the_script_for_going_step_by_step(self) -> None:
        self.assertIn("steps checks passed", self._node(check=_STEPS_CHECK))

    def test_the_script_for_what_to_improve(self) -> None:
        self.assertIn("improve checks passed", self._node(check=_IMPROVE_CHECK))

    def test_the_script_for_the_inside_of_a_file(self) -> None:
        self.assertIn("inside checks passed", self._node(check=_INSIDE_CHECK))

    def test_the_app_and_the_picture_show_the_same_city(self) -> None:
        pick = random.Random(7)
        files = [
            FileFacts(
                f"{'deep/' * pick.choice((0, 1, 2, 12))}d{pick.randrange(6)}/f{at}.py",
                pick.randrange(1, 3000),
                pick.randrange(60),
                pick.randrange(1, 80),
            )
            for at in range(300)
        ]
        source = self.root / "files.json"
        source.write_text(
            json.dumps(
                [[f.path, f.lines, f.commits, f.complexity, f.estimated] for f in files]
            ),
            encoding="utf-8",
        )
        shapes: list = []
        ordered = sorted(files, key=lambda file: (-file.lines, file.path))
        tallest = max(file.commits for file in files)
        code_city._place(
            code_city._tree(ordered, "r"),
            code_city._Rect(0, 0, 100, 100),
            0,
            tallest,
            shapes,
        )
        ours = {
            shape.file.path: (
                shape.rect.x,
                shape.rect.y,
                shape.rect.w,
                shape.rect.h,
                shape.height,
            )
            for shape in shapes
            if isinstance(shape, code_city._Block)
        }
        theirs = json.loads(self._node(str(source)))
        self.assertEqual(len(theirs), len(files))
        colors = {file.path: file.complexity for file in files}
        for path, *place, color in theirs:
            for mine, other in zip(ours[path], place, strict=True):
                self.assertAlmostEqual(mine, other, places=6, msg=path)
            step = sum(colors[path] >= at for at in code_city._STEPS)
            self.assertEqual(color, code_city._COLORS[step])

    def test_the_engine_gives_the_numbers(self) -> None:
        engine = ChatSessionEngine(types.SimpleNamespace(project_root=str(self.root)))
        with self.assertRaisesRegex(DiffError, "not in a git checkout"):
            engine.code_map()
        (self.root / "loop").symlink_to(self.root / "loop")
        for name in ("gone", "loop"):
            unreadable = types.SimpleNamespace(project_root=str(self.root / name))
            with (
                self.subTest(name),
                self.assertRaisesRegex(DiffError, "cannot be read"),
            ):
                ChatSessionEngine(unreadable).code_map()
        (self.root / "loop").unlink()
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, timeout=30)
        (self.root / "a.py").write_text("if 1:\n    pass\n", encoding="utf-8")
        found = engine.code_map()
        self.assertEqual(found["files"], [["a.py", 2, 0, 1, False]])
        self.assertEqual(
            (found["name"], found["cut"]), (self.root.resolve().name, False)
        )
        self.assertEqual(found["folder"], "")
        json.dumps(found)

    def test_a_change_is_found_when_the_project_is_a_folder_of_the_checkout(
        self,
    ) -> None:
        subprocess.run(["git", "init", "-q", str(self.root)], check=True, timeout=30)
        inner = self.root / "pkg" / "deep"
        inner.mkdir(parents=True)
        (inner / "a.py").write_text("x = 1\n", encoding="utf-8")
        engine = ChatSessionEngine(types.SimpleNamespace(project_root=str(inner)))
        found = engine.code_map()
        self.assertEqual((found["folder"], found["files"][0][0]), ("pkg/deep", "a.py"))
        changed = [file["path"] for file in engine.review("changes")["files"]]
        self.assertEqual(changed, ["pkg/deep/a.py"])

    def test_a_name_in_the_question_attaches_no_file(self) -> None:
        from cli.tui.paste_drop import _AT_TOKEN_RE

        asked = json.loads(self._node("question", "src/b @.env .py"))
        self.assertIn("b \\u0040.env .py", asked)
        self.assertIsNone(_AT_TOKEN_RE.search(asked))


if __name__ == "__main__":
    unittest.main()
