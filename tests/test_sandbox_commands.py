from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from types import SimpleNamespace
from unittest import mock

import yaml

from harness.gate import load_harness
from harness.sandbox_commands import enter_shell, leave_shell, sandbox_command


def _harness(yaml_text: str = ""):
    root = Path(tempfile.mkdtemp())
    (root / ".sophon").mkdir()
    (root / ".sophon" / "harness.yaml").write_text(
        yaml_text or "sandbox: workspace-write\n", encoding="utf-8"
    )
    harness = load_harness(root)
    harness.route = "lmstudio:qwen3.8-27b"
    return harness


class SandboxCommandTests(unittest.TestCase):
    def test_status_and_list(self) -> None:
        harness = _harness(
            "sandbox: read-only\nsandboxes:\n  scratch: {backend: vm, description: box}\n  bad: {net: x}\n"
        )
        lines, _ = sandbox_command(harness, "")
        self.assertIn(
            "sandbox: read-only (mode read-only, backend auto) [default] route=lmstudio:qwen3.8-27b",
            lines[0],
        )
        listing = "\n".join(sandbox_command(harness, "list")[0])
        self.assertIn("* read-only", listing)
        self.assertIn("scratch          mode vm, backend vm  box", listing)
        self.assertIn("bad              INVALID", listing)

    def test_switch_and_refuse_unknown(self) -> None:
        harness = _harness()
        self.assertEqual(sandbox_command(harness, "read_only")[1], "read-only")
        self.assertEqual(harness.sandbox, "read-only")
        lines, switched = sandbox_command(harness, "nope")
        self.assertEqual(switched, "")
        self.assertTrue(lines[0].startswith("error:"))

    def test_assign_current_route_then_persist(self) -> None:
        harness = _harness("sandboxes:\n  scratch: {backend: bwrap, workspace: rw}\n")
        sandbox_command(harness, "assign scratch")
        sandbox_command(harness, "assign hf:* read-only")
        self.assertEqual(harness.sandbox_profile.name, "scratch")
        lines, _ = sandbox_command(harness, "persist")
        self.assertIn("wrote", lines[0])
        local = yaml.safe_load(
            (harness.project_root / ".sophon" / "harness.local.yaml").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(local["assign"], [{"model": "hf:*", "sandbox": "read-only"},
                                           {"model": "lmstudio:qwen3.8-27b", "sandbox": "scratch"}])  # fmt: skip
        self.assertEqual(harness.session_bindings, [])
        self.assertEqual(harness.sandbox_profile.name, "scratch")
        harness.route = "hf:gemma4_12b_it"
        self.assertEqual(harness.sandbox, "read-only")

    def test_override_shadows_a_new_binding_until_default(self) -> None:
        harness = _harness()
        sandbox_command(harness, "read-only")
        lines, _ = sandbox_command(harness, "assign vm")
        self.assertIn("still wins", lines[1])
        self.assertEqual(harness.sandbox, "read-only")
        sandbox_command(harness, "default")
        self.assertEqual(harness.sandbox, "vm")

    def test_assign_rejects_unknown_profiles(self) -> None:
        harness = _harness()
        self.assertTrue(
            sandbox_command(harness, "assign hf:* ghost")[0][0].startswith("error:")
        )
        self.assertEqual(harness.session_bindings, [])


class PersistTests(unittest.TestCase):
    def test_persist_says_when_comments_are_lost(self) -> None:
        harness = _harness()
        local = harness.project_root / ".sophon" / "harness.local.yaml"
        local.write_text("# mine\nallow: [x]  # why\n", encoding="utf-8")
        harness.reload()
        sandbox_command(harness, "read-only")
        lines = sandbox_command(harness, "persist")[0]
        self.assertIn("comments in harness.local.yaml were not kept", lines[-1])
        self.assertEqual(
            yaml.safe_load(local.read_text(encoding="utf-8"))["allow"], ["x"]
        )
        sandbox_command(harness, "vm")
        self.assertNotIn("comments", sandbox_command(harness, "persist")[0][-1])


class EnterLeaveTests(unittest.TestCase):
    def test_enter_named_sandbox_then_leave_restores_the_previous_override(
        self,
    ) -> None:
        harness = _harness()
        state = SimpleNamespace(shell_mode=False)
        sandbox_command(harness, "vm")
        _lines, profile = enter_shell(state, harness, "read-only")
        self.assertEqual(
            (profile.name, state.shell_mode, harness.sandbox),
            ("read-only", True, "read-only"),
        )
        enter_shell(state, harness, "full")
        leave_shell(state, harness)
        self.assertEqual((state.shell_mode, harness.sandbox_override), (False, "vm"))

    def test_enter_refuses_unknown_and_locked(self) -> None:
        harness = _harness(
            "assign:\n  - {model: 'lmstudio:*', sandbox: read-only, lock: true}\n"
        )
        state = SimpleNamespace(shell_mode=False)
        self.assertEqual(enter_shell(state, harness, "full")[1], None)
        self.assertFalse(state.shell_mode)
        _lines, profile = enter_shell(state, harness, "")
        self.assertEqual(profile.name, "read-only")
        self.assertEqual(
            leave_shell(state, harness), ["(left the sandbox; sbx=read-only)"]
        )

    def test_leave_keeps_a_sandbox_chosen_inside_and_persist_skips_the_temporary_one(
        self,
    ) -> None:
        harness = _harness()
        state = SimpleNamespace(shell_mode=False)
        with mock.patch.dict(os.environ, {}, clear=True):
            enter_shell(state, harness, "full")
            self.assertEqual(os.environ.get("SOPHON_SHELL_TOOLS"), "1")
            self.assertIn(
                "nothing to persist", sandbox_command(harness, "persist")[0][0]
            )
            sandbox_command(harness, "read-only")  # on purpose, "this session only"
            leave_shell(state, harness)
            self.assertNotIn(
                "SOPHON_SHELL_TOOLS", os.environ
            )  # the model loses the shell tools again
        self.assertEqual(harness.sandbox_override, "read-only")
        self.assertIn("sandbox: read-only", sandbox_command(harness, "persist")[0][1])

    def test_persist_inside_enter_keeps_both_overrides(self) -> None:
        # Round 3, minor 1: persist cleared the temporary override, and leave then could not
        # restore the human's read-only, so the session fell to the default.
        harness = _harness("sandbox: full\n")
        state = SimpleNamespace(shell_mode=False)
        with mock.patch.dict(os.environ, {}, clear=True):
            sandbox_command(harness, "read-only")
            enter_shell(state, harness, "workspace-write")
            sandbox_command(harness, "assign ollama:* vm")
            self.assertIn("wrote", sandbox_command(harness, "persist")[0][0])
            self.assertEqual(harness.sandbox, "workspace-write")
            leave_shell(state, harness)
        self.assertEqual(harness.sandbox, "read-only")

    def test_leave_without_enter_is_plain_shell_off(self) -> None:
        state = SimpleNamespace(shell_mode=True)
        self.assertEqual(leave_shell(state, _harness()), ["(shell mode off)"])


if __name__ == "__main__":
    unittest.main()
