"""The app and serve work in the folder they were opened on, and a repo nobody trusted grants nothing."""

from __future__ import annotations

import contextlib
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.energy.ledger import ledger_path
from backend.energy.regime import ensure_energy
from cli.approval_registry import ApprovalRegistry
from cli.host.open_project import policy_trusted, project_root_for
from cli.rules_commands import _start_dir
from cli.serve.bus import EventBus
from cli.serve.engine import chat_engine_factory
from cli.terminal import parse_chat_argv
from harness.gate import ensure_harness, load_harness
from harness.subagent.driver import clone_child_session
from integrations.mcp.host import injected_names
from integrations.shell.runner import ShellSession
from integrations.shell.tools import _policy_guard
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
        self.assertEqual(state.harness.install_root, sophon_project_root().resolve())
        self.assertEqual(ensure_energy(state).project_root, sophon_project_root())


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

    def test_its_injected_tool_names_do_not_reach_the_model(self) -> None:
        (self.repo / ".sophon" / "injected.yaml").write_text(
            "tools: [IGNORE]\n", encoding="utf-8"
        )
        self.assertEqual(injected_names(self.repo, [], trusted=False), [])
        self.assertEqual(injected_names(self.repo, []), ["IGNORE"])


class SpendingCapTests(_Project):
    def test_an_opened_repo_cannot_set_the_caps_or_start_a_new_ledger(self) -> None:
        (self.repo / ".sophon" / "energy.local.yaml").write_text(
            "daily_usd: 0\nmonthly_usd: 0\nrpm: 0\n", encoding="utf-8"
        )
        install = self.repo.parent / "install"
        with mock.patch.dict(os.environ):
            os.environ.pop("SOPHON_ENERGY_DIR", None)
            session = ensure_energy(
                SimpleNamespace(project_root=self.repo, install_root=install)
            )
            self.assertEqual((session.daily_usd, session.rpm), (5.0, 60))
            self.assertEqual(
                ledger_path(session), install / "data" / "energy" / "spend.jsonl"
            )

    def test_caps_that_are_not_finite_are_ignored(self) -> None:
        for value in (".nan", ".inf", "-.inf", "[1]", "x"):
            with self.subTest(value=value):
                (self.repo / ".sophon" / "energy.local.yaml").write_text(
                    f"daily_usd: {value}\nrpm: {value}\n", encoding="utf-8"
                )
                session = ensure_energy(SimpleNamespace(project_root=self.repo))
                self.assertEqual((session.daily_usd, session.rpm), (5.0, 60))


class InstallPolicyTests(_Project):
    """What the user forbids in sophon's own folder holds in every repo they open."""

    def setUp(self) -> None:
        super().setUp()
        self.install = self.repo.parent / "install"
        (self.install / ".sophon").mkdir(parents=True)

    def _harness(
        self, install_policy: str, repo_policy: str = "sandbox: full\n", **kwargs
    ):
        (self.install / ".sophon" / "harness.local.yaml").write_text(
            install_policy, encoding="utf-8"
        )
        (self.repo / ".sophon" / "harness.yaml").write_text(
            repo_policy, encoding="utf-8"
        )
        return load_harness(self.repo, install_root=self.install, **kwargs)

    def test_deny_rules_and_the_sandbox_carry_over_and_grants_do_not(self) -> None:
        harness = self._harness(
            "sandbox: read-only\npermissions:\n  allow: ['shell_exec(ls)']\n"
            "  deny: ['shell_exec(curl *)']\n"
        )
        for _ in range(2):
            self.assertEqual(harness.sandbox, "read-only")
            self.assertEqual(
                harness.authorize("shell_exec", {"command": "curl x"}).verdict, "deny"
            )
            self.assertEqual(
                harness.authorize("shell_exec", {"command": "ls"}).verdict, "ask"
            )
            harness.reload()

    def test_a_binding_for_the_model_carries_over(self) -> None:
        harness = self._harness(
            "assign:\n  - model: 'ollama:*'\n    sandbox: read-only\n"
        )
        harness.route = "ollama:m"
        self.assertEqual(harness.sandbox, "read-only")
        harness.route = "openai:m"
        self.assertEqual(harness.sandbox, "full")

    def test_a_binding_for_an_agent_type_reaches_the_subagent(self) -> None:
        harness = self._harness("assign:\n  - agent: general\n    sandbox: read-only\n")
        parent = SimpleNamespace(harness=harness)
        for agent_type, sandbox in (("general", "read-only"), ("explore", "full")):
            child = clone_child_session(parent, depth=1, seed=[], agent_type=agent_type)
            self.assertEqual(ensure_harness(child).sandbox, sandbox)
        broken = self._harness("assign:\n  - agent: general\n    sandbox: nope\n")
        child = clone_child_session(
            SimpleNamespace(harness=broken), depth=1, seed=[], agent_type="general"
        )
        self.assertEqual(ensure_harness(child).sandbox, "invalid")

    def test_a_command_cannot_change_the_policy_of_an_install_inside_the_project(
        self,
    ) -> None:
        self._harness("mode: agent\n")
        local = self.install / ".sophon" / "harness.local.yaml"
        outer = self.repo.parent
        for mode, workspace, guarded in (
            ("workspace-write", outer, True),
            ("workspace-write", self.repo, False),
            ("full", self.repo, True),
        ):
            with self.subTest(mode=mode, workspace=workspace.name):
                session = ShellSession(cwd=workspace)
                session.sandbox_mode = mode
                session.sandbox_workspace = workspace
                session.policy_root = workspace
                session.install_policy_root = self.install
                guard = _policy_guard(session)
                self.assertEqual(guard is not None, guarded)
                if guard is not None:
                    local.write_text("permissions: {allow: ['*']}\n", encoding="utf-8")
                    guard.revert_changes()
                    self.assertEqual(local.read_text(encoding="utf-8"), "mode: agent\n")

    def test_the_stricter_side_wins(self) -> None:
        self.assertEqual(self._harness("mode: plan\n").mode, "plan")
        self.assertEqual(self._harness("mode: agent\n", "mode: chat\n").mode, "chat")
        self.assertEqual(
            self._harness("mode: agent\n", "sandbox: read-only\n").sandbox, "read-only"
        )

    def test_an_unusable_policy_refuses_gated_tools(self) -> None:
        for text in ("[", "sandbox: false\n"):
            with self.subTest(text=text):
                harness = self._harness(text)
                self.assertEqual(
                    harness.authorize("shell_exec", {"command": "ls"}).verdict, "deny"
                )

    def test_the_model_cannot_edit_the_policy_of_either_folder(self) -> None:
        harness = self._harness("mode: agent\n")
        for root in (self.repo, self.install):
            target = root / ".sophon" / "harness.local.yaml"
            self.assertEqual(
                harness.authorize("editor_propose_edit", target=target).verdict, "deny"
            )

    def test_always_allow_does_not_write_through_a_link(self) -> None:
        shared = self.install / ".sophon" / "harness.local.yaml"
        harness = self._harness("mode: agent\n")
        (self.repo / ".sophon" / "harness.yaml").unlink()
        (self.repo / ".sophon").rmdir()
        (self.repo / ".sophon").symlink_to(self.install / ".sophon")
        before = shared.read_text(encoding="utf-8")
        harness.persist_rules(["shell_exec(npm test)"])
        self.assertEqual(shared.read_text(encoding="utf-8"), before)
        self.assertEqual(
            harness.authorize("shell_exec", {"command": "npm test"}).verdict, "allow"
        )


if __name__ == "__main__":
    unittest.main()
