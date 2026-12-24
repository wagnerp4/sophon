from __future__ import annotations

import os
import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from harness.gate import Harness
from harness.policy import Policy, is_policy_path
from hooks.config import HookSpec
from hooks.engine import HookEngine


def _hook(argv: list[str]) -> HookSpec:
    return HookSpec(
        event="PreToolUse",
        argv=tuple(argv),
        matcher=None,
        timeout_s=20.0,
        on_failure="allow",
        source="user",
        origin="gate-test",
    )


class PreToolUseGateTests(unittest.TestCase):
    """The gate asks the hooks after the sandbox check and before the rules."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-hook-gate-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = self.tmp / "repo"
        self.root.mkdir()
        self.scripts = self.tmp / "hooks"
        self.scripts.mkdir()

    def _script(self, name: str, body: str) -> list[str]:
        path = self.scripts / name
        path.write_text(textwrap.dedent(body), encoding="utf-8")
        return [sys.executable, str(path)]

    def _harness(
        self, hook_argv: list[str] | None, *, policy: Policy | None = None
    ) -> Harness:
        harness = Harness(
            project_root=self.root,
            policy=policy or Policy(workspace=".", mode="agent", sandbox="full"),
        )
        if hook_argv is not None:
            harness.hooks = HookEngine(
                (_hook(hook_argv),), session_id="t", cwd=self.root
            )
        return harness

    def test_no_hooks_keeps_the_old_answer(self) -> None:
        # No prompt callback means an "ask" is declined: shell_exec without a rule is refused.
        result = self._harness(None).authorize("shell_exec", {"command": "ls"})
        self.assertFalse(result.allowed)

    def test_blocking_hook_denies_with_its_reason(self) -> None:
        guard = self._script(
            "guard.py",
            "import sys\nsys.stderr.write('shell is off here')\nsys.exit(2)\n",
        )
        result = self._harness(guard).authorize("shell_exec", {"command": "ls"})
        self.assertFalse(result.allowed)
        self.assertEqual(result.verdict, "deny")
        self.assertIn("blocked by hook: shell is off here", result.message)

    def test_allow_hook_skips_the_prompt_for_an_ask(self) -> None:
        allow = self._script(
            "allow.py",
            "import json\nprint(json.dumps({'permissionDecision': 'allow'}))\n",
        )
        result = self._harness(allow).authorize("shell_exec", {"command": "ls"})
        self.assertTrue(result.allowed)
        self.assertEqual(result.reason, "allow by hook")

    def test_allow_hook_does_not_override_a_deny_rule(self) -> None:
        allow = self._script(
            "allow2.py",
            "import json\nprint(json.dumps({'permissionDecision': 'allow'}))\n",
        )
        policy = Policy(
            workspace=".", mode="agent", sandbox="full", deny=["shell_exec"]
        )
        result = self._harness(allow, policy=policy).authorize(
            "shell_exec", {"command": "ls"}
        )
        self.assertFalse(result.allowed)
        self.assertEqual(result.reason, "deny rule")

    def test_allow_hook_does_not_override_the_circuit_breaker(self) -> None:
        allow = self._script(
            "allow3.py",
            "import json\nprint(json.dumps({'permissionDecision': 'allow'}))\n",
        )
        result = self._harness(allow).authorize("shell_exec", {"command": "rm -rf /"})
        self.assertFalse(result.allowed)

    def test_allow_hook_does_not_lift_plan_mode(self) -> None:
        allow = self._script(
            "allow4.py",
            "import json\nprint(json.dumps({'permissionDecision': 'allow'}))\n",
        )
        harness = self._harness(allow)
        harness.set_mode("plan")
        result = harness.authorize("shell_exec", {"command": "ls"})
        self.assertFalse(result.allowed)
        self.assertEqual(result.reason, "plan mode")

    def test_matching_only_reaches_the_named_tool(self) -> None:
        guard = self._script("guard2.py", "import sys\nsys.exit(2)\n")
        harness = Harness(
            project_root=self.root,
            policy=Policy(workspace=".", mode="agent", sandbox="full"),
        )
        spec = HookSpec(
            event="PreToolUse",
            argv=tuple(guard),
            matcher="shell_exec",
            timeout_s=20.0,
            on_failure="allow",
            source="user",
            origin="gate-test",
        )
        harness.hooks = HookEngine((spec,), session_id="t", cwd=self.root)
        self.assertFalse(harness.authorize("shell_exec", {"command": "ls"}).allowed)
        self.assertTrue(harness.authorize("shell_cd", {"path": str(self.root)}).allowed)

    def test_failing_hook_with_on_failure_block_denies(self) -> None:
        crash = self._script("crash.py", "raise SystemExit(5)\n")
        spec = HookSpec(
            event="PreToolUse",
            argv=tuple(crash),
            matcher=None,
            timeout_s=20.0,
            on_failure="block",
            source="user",
            origin="gate-test",
        )
        harness = Harness(
            project_root=self.root,
            policy=Policy(workspace=".", mode="agent", sandbox="full"),
        )
        harness.hooks = HookEngine((spec,), session_id="t", cwd=self.root)
        result = harness.authorize("shell_exec", {"command": "ls"})
        self.assertFalse(result.allowed)
        self.assertIn("hook failed: exit code 5", result.message)

    def test_the_model_cannot_edit_the_project_hook_file(self) -> None:
        self.assertTrue(is_policy_path(self.root / ".sophon" / "hooks.yaml", self.root))
        self.assertFalse(is_policy_path(self.root / "src" / "app.py", self.root))


class ProjectHooksTrustTests(unittest.TestCase):
    """attach_hooks reads the repo's hooks only for a trusted root."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-hook-trust-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.root = self.tmp / "repo"
        (self.root / ".sophon").mkdir(parents=True)
        (self.home / ".sophon").mkdir(parents=True)
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def test_project_hook_runs_only_after_the_root_is_trusted(self) -> None:
        from cli.hook_wiring import attach_hooks

        (self.root / ".sophon" / "hooks.yaml").write_text(
            "hooks:\n  PreToolUse:\n    - command: [project-hook]\n", encoding="utf-8"
        )
        state = type("State", (), {"project_root": self.root})()
        self.assertIsNone(attach_hooks(state, self.root, events=None))

        (self.home / ".sophon" / "trusted-rules.txt").write_text(
            os.path.normcase(str(self.root.resolve())) + "\n", encoding="utf-8"
        )
        self.assertIsNone(attach_hooks(state, self.root, events=None), "trusted is not approved")

        from hooks.approval import record_approval

        hooks_text = (self.root / ".sophon" / "hooks.yaml").read_text(encoding="utf-8")
        self.assertEqual(record_approval(self.root, hooks_text), "")
        engine = attach_hooks(state, self.root, events=None)
        self.assertIsNotNone(engine)
        self.assertEqual([spec.argv for spec in engine.specs], [("project-hook",)])
        self.assertIs(state.harness.hooks, engine)


if __name__ == "__main__":
    unittest.main()
