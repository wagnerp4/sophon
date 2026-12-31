from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from harness.gate import Harness
from harness.policy import Policy, is_policy_path


class PolicyPathTests(unittest.TestCase):
    """Every file the harness reads at start is refused to the model's editor and memory tools."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-policy-paths-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "repo"
        self.home = self.tmp / "home"
        (self.root / ".sophon").mkdir(parents=True)
        self.home.mkdir()
        env = patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def test_project_policy_and_hook_files_are_protected(self) -> None:
        for name in (
            "harness.yaml",
            "harness.local.yaml",
            "hooks.yaml",
            "mcp.yaml",
            "injected.yaml",
        ):
            with self.subTest(name=name):
                self.assertTrue(is_policy_path(self.root / ".sophon" / name, self.root))

    def test_user_hooks_and_rules_trust_list_are_protected(self) -> None:
        self.assertTrue(is_policy_path(self.home / ".sophon" / "hooks.yaml", self.root))
        self.assertTrue(is_policy_path(self.home / ".sophon" / "instructions.md", self.root))
        self.assertTrue(
            is_policy_path(self.home / ".sophon" / "trusted-rules.txt", self.root)
        )

    def test_other_files_stay_writable_by_the_model(self) -> None:
        for path in (
            self.root / "src" / "app.py",
            self.root / ".sophon" / "keybinds.yaml",
            self.root / ".sophon" / "memory" / "facts.md",
            self.home / ".sophon" / "other.txt",
        ):
            with self.subTest(path=path):
                self.assertFalse(is_policy_path(path, self.root))

    def test_gate_refuses_model_edits_to_mcp_and_user_hooks(self) -> None:
        harness = Harness(project_root=self.root, policy=Policy())
        for target in (
            self.root / ".sophon" / "mcp.yaml",
            self.home / ".sophon" / "hooks.yaml",
        ):
            for tool in ("editor_propose_edit", "memory_propose"):
                with self.subTest(tool=tool, target=target.name):
                    result = harness.authorize(
                        tool, {"path": str(target)}, target=target
                    )
                    self.assertFalse(result.allowed)
                    self.assertIn("cannot be edited by the model", result.message)


if __name__ == "__main__":
    unittest.main()
