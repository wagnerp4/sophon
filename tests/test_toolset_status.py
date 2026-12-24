"""The /tokens readout: the offered tool set, its schema cost, and the full set for comparison."""

from __future__ import annotations

import importlib.util
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.toolset_status import toolset_status_lines
from harness.gate import Harness
from harness.policy import Policy
from harness.tools.registry import ListedTool


def _row(name: str, origin: str = "nexus", connector: str = "nexus") -> ListedTool:
    schema = {
        "type": "function",
        "function": {
            "name": name,
            "description": "x" * 200,
            "parameters": {"type": "object"},
        },
    }
    return ListedTool(name, origin, connector, schema)


ROWS = [
    _row("shell_exec"),
    _row("shell_read"),
    _row("editor_read"),
    _row("editor_propose_edit"),
    _row("web_search"),
    _row("memory_propose"),
    _row("vault_search", "mcp", "obsidian"),
]


def _harness(policy: Policy, route: str) -> Harness:
    harness = Harness(project_root=Path(tempfile.mkdtemp()).resolve(), policy=policy)
    harness.route = route
    return harness


class ToolSetStatusTests(unittest.TestCase):
    def test_a_small_route_shows_the_core_set_and_both_costs(self) -> None:
        lines = toolset_status_lines(_harness(Policy(), "lmstudio:qwen"), ROWS, 8192)
        self.assertTrue(lines[0].startswith("tools: core set · 4 offered, ~"))
        self.assertIn("(full set: 7, ~", lines[0])
        self.assertEqual(
            lines[1], "  route lmstudio:qwen: window 8192 <= small_window 32768"
        )
        self.assertIn("shell_exec", "\n".join(lines[2:]))
        self.assertNotIn("web_search", "\n".join(lines[2:]))

    def test_the_core_set_costs_fewer_tokens_than_the_full_set(self) -> None:
        lines = toolset_status_lines(_harness(Policy(), "lmstudio:qwen"), ROWS, 8192)
        match = re.search(r"~(\d+) tokens \(full set: \d+, ~(\d+)\)", lines[0])
        self.assertIsNotNone(match)
        self.assertLess(int(match.group(1)), int(match.group(2)))

    def test_a_large_route_shows_the_full_set(self) -> None:
        lines = toolset_status_lines(_harness(Policy(), "api:claude"), ROWS, 131072)
        self.assertTrue(lines[0].startswith("tools: full set · 7 offered"))

    def test_a_profile_list_is_named_as_the_override(self) -> None:
        policy = Policy(sandbox="narrow", sandboxes={"narrow": {"tools": ["web_*"]}})
        lines = toolset_status_lines(_harness(policy, "lmstudio:qwen"), ROWS, 8192)
        self.assertTrue(lines[0].startswith("tools: profile set · 1 offered"))
        self.assertEqual(lines[1], "  route lmstudio:qwen: profile narrow sets tools:")

    def test_no_window_is_reported_as_the_full_set(self) -> None:
        lines = toolset_status_lines(_harness(Policy(), "lmstudio:qwen"), ROWS, None)
        self.assertTrue(lines[0].startswith("tools: full set · 7 offered"))

    @unittest.skipUnless(importlib.util.find_spec("torch"), "cli.chat imports torch")
    def test_the_tokens_command_prints_the_tool_set(self) -> None:
        from cli import chat
        from cli.chat_stats import SessionStats

        state = chat._SessionState(processor=None, model=None, meta=None)
        state.project_root = str(Path(tempfile.mkdtemp()).resolve())
        state.backend_id, state.server_model = "lmstudio", "qwen"
        state.stats = SessionStats(max_position_embeddings=8192)
        state.harness = Harness(project_root=Path(state.project_root), policy=Policy())
        printed: list[str] = []
        with (
            mock.patch.object(chat, "_emit", side_effect=printed.append),
            mock.patch.object(chat, "_listed_tools", return_value=ROWS),
        ):
            chat._cmd_tokens(state, "")
        self.assertTrue(any(line.startswith("tools: core set") for line in printed))
        self.assertTrue(any(line.startswith("context:") for line in printed))


if __name__ == "__main__":
    unittest.main()
