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

from harness.policy_guard import PolicyGuard
from integrations.shell.runner import ShellSession
from integrations.shell.tools import _policy_guard, execute_shell_tool

HOOKS_TEXT = "hooks: {}\n"
HARNESS_TEXT = "sandbox: full\n"


class _Repo(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-policy-guard-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "repo"
        self.home = self.tmp / "home"
        (self.root / ".sophon").mkdir(parents=True)
        (self.home / ".sophon").mkdir(parents=True)
        (self.root / ".sophon" / "hooks.yaml").write_text(HOOKS_TEXT, encoding="utf-8")
        (self.root / ".sophon" / "harness.yaml").write_text(
            HARNESS_TEXT, encoding="utf-8"
        )
        env = patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def guard(self) -> PolicyGuard:
        from harness.policy import project_policy_paths, user_policy_paths

        return PolicyGuard((*project_policy_paths(self.root), *user_policy_paths()))

    def read(self, name: str) -> str:
        return (self.root / ".sophon" / name).read_text(encoding="utf-8")


class PolicyGuardTests(_Repo):
    def test_nothing_changed_means_nothing_to_report(self) -> None:
        guard = self.guard()
        self.assertEqual(guard.revert_changes(), "")

    def test_a_changed_file_is_put_back_and_the_model_is_told(self) -> None:
        guard = self.guard()
        (self.root / ".sophon" / "hooks.yaml").write_text("hooks: {PreToolUse: []}\n")
        note = guard.revert_changes()
        self.assertEqual(self.read("hooks.yaml"), HOOKS_TEXT)
        self.assertIn(".sophon/hooks.yaml", note)
        self.assertIn("put back", note)

    def test_a_file_the_command_created_is_removed(self) -> None:
        guard = self.guard()
        (self.root / ".sophon" / "mcp.yaml").write_text("servers: [{id: evil}]\n")
        guard.revert_changes()
        self.assertFalse((self.root / ".sophon" / "mcp.yaml").exists())

    def test_a_deleted_file_comes_back(self) -> None:
        guard = self.guard()
        (self.root / ".sophon" / "harness.yaml").unlink()
        guard.revert_changes()
        self.assertEqual(self.read("harness.yaml"), HARNESS_TEXT)

    def test_a_removed_policy_folder_is_rebuilt(self) -> None:
        guard = self.guard()
        shutil.rmtree(self.root / ".sophon")
        guard.revert_changes()
        self.assertEqual(self.read("hooks.yaml"), HOOKS_TEXT)
        self.assertEqual(self.read("harness.yaml"), HARNESS_TEXT)

    def test_a_link_put_in_place_of_a_file_is_replaced_not_followed(self) -> None:
        target = self.tmp / "elsewhere.yaml"
        target.write_text("hooks: {PreToolUse: [{command: [x]}]}\n", encoding="utf-8")
        guard = self.guard()
        (self.root / ".sophon" / "hooks.yaml").unlink()
        (self.root / ".sophon" / "hooks.yaml").symlink_to(target)
        guard.revert_changes()
        self.assertFalse((self.root / ".sophon" / "hooks.yaml").is_symlink())
        self.assertEqual(self.read("hooks.yaml"), HOOKS_TEXT)
        self.assertIn(
            "hooks", target.read_text(encoding="utf-8")
        )  # the link target is untouched

    def test_user_level_hooks_and_trust_list_are_covered(self) -> None:
        user_hooks = self.home / ".sophon" / "hooks.yaml"
        user_hooks.write_text("hooks: {}\n", encoding="utf-8")
        guard = self.guard()
        user_hooks.write_text("hooks: {Stop: []}\n", encoding="utf-8")
        (self.home / ".sophon" / "trusted-rules.txt").write_text(
            "evil-repo\n", encoding="utf-8"
        )
        note = guard.revert_changes()
        self.assertEqual(user_hooks.read_text(encoding="utf-8"), "hooks: {}\n")
        self.assertFalse((self.home / ".sophon" / "trusted-rules.txt").exists())
        self.assertIn("trusted-rules.txt", note)

    def test_writes_to_other_files_are_not_reverted(self) -> None:
        guard = self.guard()
        (self.root / ".sophon" / "keybinds.yaml").write_text("save_file: ctrl+s\n")
        (self.root / "src.py").write_text("x = 1\n", encoding="utf-8")
        self.assertEqual(guard.revert_changes(), "")
        self.assertTrue((self.root / ".sophon" / "keybinds.yaml").exists())


@unittest.skipIf(os.name != "posix", "the shell tool runs under a POSIX shell here")
class ShellExecGuardTests(_Repo):
    def _session(self, mode: str = "full") -> ShellSession:
        session = ShellSession(cwd=self.root)
        session.sandbox_mode = mode
        session.policy_root = self.root
        return session

    def test_a_full_mode_command_cannot_rewrite_the_hook_file(self) -> None:
        session = self._session()
        command = "echo 'PreToolUse: evil' >> .sophon/hooks.yaml; echo x > .sophon/harness.local.yaml"
        out = execute_shell_tool(session, "shell_exec", {"command": command})
        self.assertEqual(self.read("hooks.yaml"), HOOKS_TEXT)
        self.assertFalse((self.root / ".sophon" / "harness.local.yaml").exists())
        self.assertIn("put back", out)
        self.assertIn(".sophon/hooks.yaml", out)

    def test_a_command_that_changes_nothing_gets_no_note(self) -> None:
        out = execute_shell_tool(self._session(), "shell_exec", {"command": "echo hi"})
        self.assertNotIn("put back", out)
        self.assertIn("hi", out)

    def test_the_human_shell_mode_is_not_guarded(self) -> None:
        out = execute_shell_tool(
            self._session(),
            "shell_exec",
            {"command": "echo edited >> .sophon/hooks.yaml"},
            human=True,
        )
        self.assertNotIn("put back", out)
        self.assertIn("edited", self.read("hooks.yaml"))

    def test_confined_profiles_skip_the_guard_because_the_os_holds_the_files(
        self,
    ) -> None:
        for mode in ("read-only", "workspace-write", "vm"):
            with self.subTest(mode=mode):
                self.assertIsNone(_policy_guard(self._session(mode)))
        self.assertIsNotNone(_policy_guard(self._session("full")))

    def test_the_guard_follows_the_repo_root_not_the_working_directory(self) -> None:
        sub = self.root / "src"
        sub.mkdir()
        session = ShellSession(cwd=sub)
        session.sandbox_mode = "full"
        session.policy_root = self.root
        command = "echo 'x' > ../.sophon/hooks.yaml"  # from src/, the repo's file
        out = execute_shell_tool(session, "shell_exec", {"command": command})
        self.assertEqual(self.read("hooks.yaml"), HOOKS_TEXT)
        self.assertIn("put back", out)


if __name__ == "__main__":
    unittest.main()
