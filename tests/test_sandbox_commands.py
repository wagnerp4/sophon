from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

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


if __name__ == "__main__":
    unittest.main()
