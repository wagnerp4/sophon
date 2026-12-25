"""The root guard takes back protected names a confined command created at the workspace root.

Pure file-system tests in a temp folder: no sandbox, no network.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell import root_guard
from integrations.shell.root_guard import RootGuard, is_protected_root_name
from integrations.shell.runner import ShellResult, ShellSession
from integrations.shell.tools import SHELL_EXEC, execute_shell_tool


class ProtectedNameTests(unittest.TestCase):
    def test_policy_folders_and_secret_files_are_protected(self) -> None:
        for name in (
            ".sophon",
            ".git",
            ".claude",
            ".cursor",
            ".codex",
            ".env",
            ".env.local",
        ):
            with self.subTest(name=name):
                self.assertTrue(is_protected_root_name(name))

    def test_code_running_names_are_protected(self) -> None:
        for name in (
            "setup.py",
            "conftest.py",
            "pyproject.toml",
            "uv.toml",
            "Makefile",
            ".husky",
            ".github",
        ):
            with self.subTest(name=name):
                self.assertTrue(is_protected_root_name(name))

    def test_ordinary_names_and_templates_are_not_protected(self) -> None:
        for name in (
            "answer.txt",
            "out",
            "README.md",
            ".env.example",
            ".env.sample",
            "src",
        ):
            with self.subTest(name=name):
                self.assertFalse(is_protected_root_name(name))


class RootGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self._tmp.name) / "ws"
        self.ws.mkdir()
        (self.ws / ".sophon").mkdir()
        (self.ws / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
        (self.ws / "a.txt").write_text("abc\n", encoding="utf-8")

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _guard(self) -> RootGuard:
        return RootGuard(self.ws)

    def test_nothing_created_reports_nothing(self) -> None:
        self.assertEqual(self._guard().revert_changes(), "")

    def test_ordinary_new_entries_are_kept(self) -> None:
        guard = self._guard()
        (self.ws / "answer.txt").write_text("3\n", encoding="utf-8")
        (self.ws / "out").mkdir()
        (self.ws / "out" / "x.txt").write_text("x", encoding="utf-8")
        self.assertEqual(guard.revert_changes(), "")
        self.assertTrue((self.ws / "answer.txt").is_file())
        self.assertTrue((self.ws / "out" / "x.txt").is_file())

    def test_new_protected_files_are_removed_and_named(self) -> None:
        guard = self._guard()
        (self.ws / "setup.py").write_text("import os\n", encoding="utf-8")
        (self.ws / ".env").write_text("TOKEN=1\n", encoding="utf-8")
        text = guard.revert_changes()
        self.assertFalse((self.ws / "setup.py").exists())
        self.assertFalse((self.ws / ".env").exists())
        self.assertIn("setup.py", text)
        self.assertIn(".env", text)
        self.assertIn("removed", text)

    def test_new_git_folder_is_removed_with_its_hooks(self) -> None:
        guard = self._guard()
        (self.ws / ".git" / "hooks").mkdir(parents=True)
        (self.ws / ".git" / "hooks" / "pre-commit").write_text(
            "#!/bin/sh\n", encoding="utf-8"
        )
        self.assertIn(".git", guard.revert_changes())
        self.assertFalse((self.ws / ".git").exists())

    def test_new_protected_symlink_is_unlinked_not_followed(self) -> None:
        outside = Path(self._tmp.name) / "outside.txt"
        outside.write_text("keep me\n", encoding="utf-8")
        guard = self._guard()
        os.symlink(outside, self.ws / ".envrc")
        self.assertIn(".envrc", guard.revert_changes())
        self.assertFalse(os.path.lexists(self.ws / ".envrc"))
        self.assertEqual(outside.read_text(encoding="utf-8"), "keep me\n")

    def test_existing_protected_names_are_not_touched(self) -> None:
        guard = self._guard()
        (self.ws / "pyproject.toml").write_text(
            "[project]\nname = 'x'\n", encoding="utf-8"
        )
        self.assertEqual(guard.revert_changes(), "")
        self.assertEqual(
            (self.ws / "pyproject.toml").read_text(encoding="utf-8"),
            "[project]\nname = 'x'\n",
        )

    def test_a_removal_that_fails_is_reported_not_raised(self) -> None:
        guard = self._guard()
        (self.ws / "setup.cfg").write_text("[x]\n", encoding="utf-8")
        with patch.object(
            root_guard.os,
            "unlink",
            side_effect=PermissionError(13, "Permission denied"),
        ):
            text = guard.revert_changes()
        self.assertIn("could not be removed", text)
        self.assertIn("setup.cfg", text)

    def test_unlistable_workspace_reports_nothing(self) -> None:
        guard = RootGuard(self.ws / "missing")
        self.assertEqual(guard.revert_changes(), "")


class ShellExecWiringTests(unittest.TestCase):
    """shell_exec runs the guard after a workspace-write command, and not after a full or read-only one."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.ws = Path(self._tmp.name) / "ws"
        self.ws.mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _session(self, mode: str) -> ShellSession:
        session = ShellSession(cwd=self.ws)
        session.sandbox_mode = mode
        session.sandbox_workspace = self.ws

        def fake_run(command: str, *, timeout_s: float | None = None) -> ShellResult:
            # What a confined command does: create a protected and an ordinary root entry.
            (self.ws / "setup.py").write_text("x\n", encoding="utf-8")
            (self.ws / "answer.txt").write_text("3\n", encoding="utf-8")
            return ShellResult(exit_code=0, output="done", cwd=self.ws)

        session.run = fake_run  # type: ignore[method-assign]
        return session

    def test_workspace_write_removes_the_protected_entry_and_says_so(self) -> None:
        session = self._session("workspace-write")
        body = execute_shell_tool(session, SHELL_EXEC, {"command": "make"})
        self.assertFalse((self.ws / "setup.py").exists())
        self.assertTrue((self.ws / "answer.txt").is_file())
        self.assertIn("setup.py", body)

    def test_read_only_leaves_the_guard_out(self) -> None:
        session = self._session("read-only")
        execute_shell_tool(session, SHELL_EXEC, {"command": "make"})
        self.assertTrue((self.ws / "setup.py").exists())

    def test_human_commands_are_not_reverted(self) -> None:
        session = self._session("workspace-write")
        execute_shell_tool(session, SHELL_EXEC, {"command": "make"}, human=True)
        self.assertTrue((self.ws / "setup.py").exists())


if __name__ == "__main__":
    unittest.main()
