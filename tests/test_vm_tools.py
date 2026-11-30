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
from harness.sandbox_profile import BUILTINS, parse_profile
from harness.subagent.filter import child_blocked_names
from integrations.shell import vm_tools


class VmToolTests(unittest.TestCase):
    def run_tool(
        self, tool: str, reply: tuple[int, str] = (0, "ok"), **arguments: object
    ) -> str:
        self.calls: list[tuple] = []

        def desktop(verb: str, rest: str = "", *, name: str = "") -> tuple[int, str]:
            self.calls.append((verb, rest, name))
            return reply

        with mock.patch.object(vm_tools, "vm_desktop", desktop):
            return vm_tools.execute_vm_tool(tool, arguments, vm="desk")

    def test_arguments_become_the_verb_and_its_text(self) -> None:
        table = [
            ("vm_screenshot", {}, ("screenshot", "", "desk")),
            ("vm_type", {"text": " ls -la\n"}, ("type", " ls -la\n", "desk")),
            ("vm_key", {"combo": " super+ret "}, ("key", "super+ret", "desk")),
            ("vm_click", {"x": 640.0, "y": "400"}, ("click", "640 400 left", "desk")),
            (
                "vm_click",
                {"x": 1, "y": 2, "button": "right"},
                ("click", "1 2 right", "desk"),
            ),
            ("vm_click", {"x": "middle"}, ("click", "? ? left", "desk")),
            ("vm_reboot", {}, ("reboot", "", "desk")),
            ("vm_reboot", {"hard": True}, ("reboot", "--hard", "desk")),
            ("vm_reboot", {"hard": "yes"}, ("reboot", "", "desk")),
            ("vm_snapshot", {"name": "good"}, ("snapshot", "good", "desk")),
            ("vm_restore", {"name": "good"}, ("restore", "good", "desk")),
            ("vm_snapshots", {}, ("snapshots", "", "desk")),
        ]
        for name, arguments, expected in table:
            self.assertEqual(self.run_tool(name, **arguments), "ok", name)
            self.assertEqual(self.calls, [expected])

    def test_failures_read_as_errors(self) -> None:
        self.assertEqual(
            self.run_tool("vm_key", (2, "usage: /vm key COMBO"), combo=""),
            "error: usage: /vm key COMBO",
        )
        self.assertEqual(
            self.run_tool("vm_restore", (1, "error: no snapshot 'x'"), name="x"),
            "error: no snapshot 'x'",
        )
        self.assertIn("unknown vm tool", self.run_tool("vm_destroy"))
        self.assertEqual(self.calls, [])

    def test_schema_is_offered_with_the_shell_tools(self) -> None:
        with mock.patch.dict(os.environ, {"SOPHON_SHELL_TOOLS": "1"}):
            offered = vm_tools.vm_chat_tools()
        self.assertEqual(
            {tool["function"]["name"] for tool in offered}, vm_tools.VM_TOOL_NAMES
        )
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

    def test_tools_that_change_the_vm_are_gated(self) -> None:
        self.assertEqual(
            vm_tools.VM_ACTING_TOOLS & GATED_TOOLS, vm_tools.VM_ACTING_TOOLS
        )
        self.assertEqual(
            vm_tools.VM_ACTING_TOOLS & child_blocked_names("research"),
            vm_tools.VM_ACTING_TOOLS,
        )
        self.assertFalse({"vm_screenshot", "vm_snapshots"} & GATED_TOOLS)

    def test_plan_mode_looks_but_does_not_touch(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            harness = Harness(project_root=Path(folder), policy=Policy(sandbox="vm"))
            harness.mode_override = "plan"
            self.assertFalse(harness.authorize("vm_restore", {"name": "good"}).allowed)
            self.assertTrue(harness.authorize("vm_snapshots", {}).allowed)
            harness.mode_override = "agent"
            # A new tool asks by default. Without anyone to ask, that is a refusal.
            self.assertFalse(harness.authorize("vm_restore", {"name": "good"}).allowed)
            asked: list[str] = []
            granted = harness.authorize(
                "vm_restore",
                {"name": "good"},
                ask=lambda request: asked.append(request.tool) or "once",
            )
            self.assertEqual((granted.allowed, asked), (True, ["vm_restore"]))
            self.assertTrue(
                harness.authorize("vm_screenshot", {}).allowed
            )  # looking needs no prompt
            harness.policy.allow.append("vm_restore")
            self.assertTrue(harness.authorize("vm_restore", {"name": "good"}).allowed)
            harness.policy.sandbox = "workspace-write"
            self.assertIn(
                "does not allow vm_restore",
                harness.authorize("vm_restore", {"name": "good"}).message,
            )


if __name__ == "__main__":
    unittest.main()
