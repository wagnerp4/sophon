"""Chat hooks come from the repo the chat was launched in, not from the sophon checkout."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.hook_wiring import attach_hooks, project_hooks_root
from hooks.approval import record_approval

HOOK_TEXT = "hooks:\n  PreToolUse:\n    - command: [launch-repo-hook]\n"


class LaunchRootTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-hooks-launch-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        (self.home / ".sophon").mkdir(parents=True)
        self.repo = self.tmp / "project"
        (self.repo / ".git").mkdir(parents=True)
        (self.repo / ".sophon").mkdir()
        (self.repo / ".sophon" / "hooks.yaml").write_text(HOOK_TEXT, encoding="utf-8")
        self.sub = self.repo / "src" / "pkg"
        self.sub.mkdir(parents=True)
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def trust(self, root: Path) -> None:
        with open(
            self.home / ".sophon" / "trusted-rules.txt", "a", encoding="utf-8"
        ) as handle:
            handle.write(os.path.normcase(str(root.resolve())) + "\n")

    def test_the_root_is_the_repo_of_the_editor_workspace(self) -> None:
        state = SimpleNamespace(editor_workspace=str(self.sub))
        self.assertEqual(project_hooks_root(state), self.repo.resolve())

    def test_without_a_workspace_the_root_is_the_repo_of_the_launch_folder(
        self,
    ) -> None:
        state = SimpleNamespace()
        with mock.patch("cli.host.launch.launch_dir", return_value=self.sub):
            self.assertEqual(project_hooks_root(state), self.repo.resolve())

    def test_a_trusted_and_approved_launch_repo_loads_its_hooks(self) -> None:
        state = SimpleNamespace(editor_workspace=str(self.sub))
        self.trust(self.repo)
        self.assertEqual(record_approval(self.repo, HOOK_TEXT), "")
        engine = attach_hooks(state, project_hooks_root(state), events=None)
        self.assertIsNotNone(engine)
        self.assertEqual([spec.argv for spec in engine.specs], [("launch-repo-hook",)])

    def test_an_untrusted_launch_repo_loads_nothing(self) -> None:
        state = SimpleNamespace(editor_workspace=str(self.sub))
        self.assertIsNone(attach_hooks(state, project_hooks_root(state), events=None))


if __name__ == "__main__":
    unittest.main()
