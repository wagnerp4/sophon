from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from harness.gate import GATED_TOOLS, Harness
from harness.policy import Policy
from harness.sandbox_profile import (
    BUILTINS,
    VM_ACTING_TOOLS,
    VM_TOOL_NAMES,
    parse_profile,
)
from harness.subagent.filter import child_blocked_names
from integrations.shell import vm_tools


class VmToolTests(unittest.TestCase):
    def test_schema_is_offered_with_the_shell_tools(self) -> None:
        with mock.patch.dict(os.environ, {"SOPHON_SHELL_TOOLS": "1"}):
            offered = vm_tools.vm_chat_tools()
        self.assertEqual({tool["function"]["name"] for tool in offered}, VM_TOOL_NAMES)
        for tool in offered:
            self.assertTrue(tool["function"]["description"])
            self.assertEqual(tool["function"]["parameters"]["type"], "object")
        with mock.patch.dict(os.environ, {"SOPHON_SHELL_TOOLS": "0"}):
            self.assertEqual(vm_tools.vm_chat_tools(), [])


class VmToolPolicyTests(unittest.TestCase):
    def test_only_a_vm_profile_has_them(self) -> None:
        for name in ("full", "workspace-write", "read-only"):
            self.assertFalse(BUILTINS[name].allows_tool("vm_screenshot"), name)
        self.assertTrue(BUILTINS["vm"].allows_tool("vm_click"))
        narrow = parse_profile(
            "narrow", {"backend": "vm", "tools": ["shell_*", "vm_screenshot"]}
        )
        self.assertTrue(narrow.allows_tool("vm_screenshot"))
        self.assertFalse(narrow.allows_tool("vm_restore"))

    def test_tools_that_change_the_vm_are_gated_and_kept_from_research(self) -> None:
        self.assertLessEqual(VM_ACTING_TOOLS, GATED_TOOLS)
        self.assertLessEqual(VM_ACTING_TOOLS, child_blocked_names("research"))
        self.assertFalse({"vm_screenshot", "vm_snapshots"} & GATED_TOOLS)

    def test_each_asks_first_and_the_prompt_shows_what_is_asked(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            harness = Harness(project_root=Path(folder), policy=Policy(sandbox="vm"))
            harness.mode_override = "plan"
            self.assertIn(
                "plan mode", harness.authorize("vm_restore", {"name": "good"}).message
            )
            harness.mode_override = "agent"
            for tool in sorted(
                VM_TOOL_NAMES
            ):  # without anyone to ask, asking is a refusal
                self.assertFalse(harness.authorize(tool, {}).allowed, tool)
            asked: list[object] = []
            granted = harness.authorize(
                "vm_type",
                {"text": "sudo rm -rf /\x1b]52;c;x\x07\n"},
                ask=lambda request: asked.append(request) or "once",
            )
            self.assertTrue(granted.allowed)
            self.assertEqual(
                asked[0].summary, "vm_type text='sudo rm -rf /\\x1b]52;c;x\\x07\\n'"
            )
            harness.authorize(
                "vm_restore",
                {"name": "old"},
                ask=lambda request: asked.append(request) or "deny",
            )
            self.assertEqual(asked[1].summary, "vm_restore name='old'")
            self.assertIn("everything done in it since is lost", asked[1].reason)
            harness.policy.allow.append("vm_restore")
            self.assertTrue(harness.authorize("vm_restore", {"name": "good"}).allowed)
            harness.policy.sandbox = "workspace-write"
            self.assertIn(
                "does not allow vm_restore",
                harness.authorize("vm_restore", {"name": "good"}).message,
            )


if __name__ == "__main__":
    unittest.main()
