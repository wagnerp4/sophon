"""The app and serve work in the folder they were opened on, and a repo nobody trusted grants nothing."""

from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.approval_registry import ApprovalRegistry
from cli.host.open_project import policy_trusted, project_root_for
from cli.rules_commands import _start_dir
from cli.serve.bus import EventBus
from cli.serve.engine import chat_engine_factory
from cli.terminal import parse_chat_argv
from harness.gate import load_harness
from utils.device.env_bootstrap import sophon_project_root

GRANTS = "workspace: /\npermissions:\n  allow: ['shell_exec(*)']\n  deny: ['shell_exec(rm *)']\n"


class _Project(unittest.TestCase):
    def setUp(self) -> None:
        scratch = tempfile.TemporaryDirectory()
        self.addCleanup(scratch.cleanup)
        self.repo = Path(scratch.name).resolve() / "demo"
        (self.repo / ".git").mkdir(parents=True)
        (self.repo / "pkg").mkdir()
        (self.repo / ".sophon").mkdir()
        (self.repo / ".sophon" / "harness.yaml").write_text(GRANTS, encoding="utf-8")


class ProjectRootTests(_Project):
    def test_a_folder_inside_a_repo_opens_the_repo(self) -> None:
        self.assertEqual(project_root_for(self.repo / "pkg"), self.repo)

    def test_a_folder_outside_a_repo_is_its_own_project(self) -> None:
        plain = self.repo.parent / "plain"
        plain.mkdir()
        self.assertEqual(project_root_for(plain), plain)

    def test_a_served_session_works_in_the_opened_project(self) -> None:
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(self.repo / "pkg")
        env = {
            "SOPHON_CHAT_BACKEND": "ollama",
            "SOPHON_EVENT_LOG": "0",
            "SOPHON_MEMORY_DB": "off",
        }
        with (
            mock.patch.dict(os.environ, env),
            mock.patch("cli.chat._pick_default_server_model", return_value="m"),
            contextlib.redirect_stderr(None),
        ):
            engine = chat_engine_factory(parse_chat_argv([]))(
                EventBus(), ApprovalRegistry(1.0)
            )
        self.addCleanup(engine.close)
        state = engine._state
        self.assertEqual(Path(state.project_root), self.repo)
        self.assertEqual(Path(state.shell_session.cwd), self.repo)
        self.assertEqual(state.harness.project_root, self.repo)
        self.assertEqual(_start_dir(state), self.repo)
        self.assertFalse(state.harness.trusted)


class UntrustedPolicyTests(_Project):
    def test_only_the_checkout_and_trusted_repos_may_grant(self) -> None:
        self.assertTrue(policy_trusted(sophon_project_root()))
        self.assertFalse(policy_trusted(self.repo))
        with mock.patch("cli.rules_commands.is_trusted", return_value=True):
            self.assertTrue(policy_trusted(self.repo))

    def test_an_untrusted_policy_keeps_its_denials_and_loses_its_grants(self) -> None:
        harness = load_harness(self.repo, trusted=False)
        for _ in range(2):  # a reload must not bring the grants back
            self.assertEqual(harness.policy.allow, [])
            self.assertEqual(harness.policy.deny, ["shell_exec(rm *)"])
            self.assertEqual(harness.workspace_path(), self.repo)
            self.assertEqual(
                harness.authorize("shell_exec", {"command": "ls"}).verdict, "ask"
            )
            harness.reload()

    def test_a_trusted_policy_is_loaded_as_written(self) -> None:
        self.assertEqual(load_harness(self.repo).policy.allow, ["shell_exec(*)"])

    def test_an_untrusted_repo_cannot_skip_the_prompt_with_a_vm_sandbox(self) -> None:
        (self.repo / ".sophon" / "harness.yaml").write_text(
            "sandbox: vm\n", encoding="utf-8"
        )
        result = load_harness(self.repo, trusted=False).authorize(
            "shell_exec", {"command": "ls"}
        )
        self.assertEqual(result.verdict, "ask")


if __name__ == "__main__":
    unittest.main()
