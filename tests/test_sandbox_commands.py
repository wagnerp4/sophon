from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import yaml

from harness.gate import load_harness
from harness.sandbox_commands import sandbox_command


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


if __name__ == "__main__":
    unittest.main()
