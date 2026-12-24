"""Route -> tool set selection: the window threshold, route globs, MCP allowlist, config errors."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from harness.policy import Policy, merge_policy, policy_from_mapping, policy_to_mapping
from harness.tools.registry import ListedTool
from harness.toolset import (
    CORE,
    CORE_TOOLS,
    FULL,
    SMALL_WINDOW,
    ToolSetChoice,
    choose_toolset,
    parse_toolset_config,
    schema_tokens,
    select_tools,
)


def _row(name: str, origin: str = "nexus", connector: str = "nexus") -> ListedTool:
    return ListedTool(
        name, origin, connector, {"type": "function", "function": {"name": name}}
    )


ALL_ROWS = [
    _row("shell_exec"),
    _row("shell_read"),
    _row("shell_ls"),
    _row("editor_read"),
    _row("editor_propose_edit"),
    _row("web_search"),
    _row("memory_propose"),
    _row("vault_search", "mcp", "obsidian"),
    _row("zotero_search", "mcp", "zotero"),
    _row("plug_tool", "injected", "injected"),
]


class ChooseToolsetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.config = parse_toolset_config({})

    def test_window_at_the_threshold_is_core_and_above_it_is_full(self) -> None:
        at = choose_toolset(
            self.config, route="lmstudio:qwen", context_window=SMALL_WINDOW
        )
        above = choose_toolset(
            self.config, route="lmstudio:qwen", context_window=SMALL_WINDOW + 1
        )
        self.assertEqual(at.name, CORE)
        self.assertEqual(above.name, FULL)

    def test_unknown_window_is_full(self) -> None:
        choice = choose_toolset(self.config, route="lmstudio:qwen", context_window=None)
        self.assertEqual(choice.name, FULL)

    def test_small_window_is_configurable(self) -> None:
        config = parse_toolset_config({"small_window": 8192})
        self.assertEqual(
            choose_toolset(config, route="x:y", context_window=8192).name, CORE
        )
        self.assertEqual(
            choose_toolset(config, route="x:y", context_window=32768).name, FULL
        )

    def test_core_and_full_route_globs_override_the_window(self) -> None:
        config = parse_toolset_config({"core": ["lmstudio:*"], "full": ["api:*"]})
        self.assertEqual(
            choose_toolset(config, route="lmstudio:qwen", context_window=131072).name,
            CORE,
        )
        self.assertEqual(
            choose_toolset(config, route="api:claude", context_window=4096).name, FULL
        )

    def test_route_globs_match_case_insensitively(self) -> None:
        config = parse_toolset_config({"core": ["LMStudio:*"]})
        self.assertEqual(
            choose_toolset(config, route="lmstudio:Qwen", context_window=None).name,
            CORE,
        )

    def test_a_route_listed_in_both_lists_is_full(self) -> None:
        config = parse_toolset_config({"core": ["x:*"], "full": ["x:big"]})
        self.assertEqual(
            choose_toolset(config, route="x:big", context_window=4096).name, FULL
        )
        self.assertEqual(
            choose_toolset(config, route="x:small", context_window=4096).name, CORE
        )

    def test_an_empty_route_matches_no_glob(self) -> None:
        config = parse_toolset_config({"core": ["*"]})
        self.assertEqual(
            choose_toolset(config, route="", context_window=None).name, FULL
        )


class SelectToolsTests(unittest.TestCase):
    def test_core_keeps_only_the_core_nexus_tools(self) -> None:
        choice = ToolSetChoice(CORE, "test")
        kept = select_tools(ALL_ROWS, choice, parse_toolset_config({}), route="x:y")
        self.assertEqual(
            {row.name for row in kept},
            {
                "shell_exec",
                "shell_read",
                "shell_ls",
                "editor_read",
                "editor_propose_edit",
            },
        )
        self.assertTrue({"shell_exec", "editor_propose_edit"} <= CORE_TOOLS)

    def test_full_keeps_every_nexus_and_injected_tool(self) -> None:
        choice = ToolSetChoice(FULL, "test")
        kept = select_tools(ALL_ROWS, choice, parse_toolset_config({}), route="x:y")
        self.assertEqual({row.name for row in kept}, {row.name for row in ALL_ROWS})

    def test_core_drops_mcp_tools_unless_a_row_names_their_connector(self) -> None:
        choice = ToolSetChoice(CORE, "test")
        none = select_tools(ALL_ROWS, choice, parse_toolset_config({}), route="x:y")
        self.assertNotIn("vault_search", {row.name for row in none})
        config = parse_toolset_config({"mcp": {"x:*": ["obsidian"]}})
        with_obsidian = select_tools(ALL_ROWS, choice, config, route="x:y")
        self.assertIn("vault_search", {row.name for row in with_obsidian})
        self.assertNotIn("zotero_search", {row.name for row in with_obsidian})

    def test_full_keeps_every_mcp_connector_unless_a_row_narrows_it(self) -> None:
        choice = ToolSetChoice(FULL, "test")
        all_kept = select_tools(ALL_ROWS, choice, parse_toolset_config({}), route="x:y")
        self.assertIn("zotero_search", {row.name for row in all_kept})
        config = parse_toolset_config({"mcp": {"x:*": []}})
        narrowed = select_tools(ALL_ROWS, choice, config, route="x:y")
        self.assertNotIn("zotero_search", {row.name for row in narrowed})

    def test_star_keeps_all_connectors_on_a_core_route(self) -> None:
        choice = ToolSetChoice(CORE, "test")
        config = parse_toolset_config({"mcp": {"*": ["*"]}})
        names = {
            row.name for row in select_tools(ALL_ROWS, choice, config, route="x:y")
        }
        self.assertIn("zotero_search", names)


class ConfigTests(unittest.TestCase):
    def test_empty_config_is_the_default(self) -> None:
        config = parse_toolset_config(None)
        self.assertEqual(config.small_window, SMALL_WINDOW)
        self.assertEqual(config.problems, ())

    def test_bad_fields_fall_back_and_are_reported(self) -> None:
        config = parse_toolset_config(
            {"small_window": "big", "core": "x:*", "mcp": ["obsidian"], "colour": 1}
        )
        self.assertEqual(config.small_window, SMALL_WINDOW)
        self.assertEqual(config.core_routes, ())
        self.assertEqual(len(config.problems), 4)
        self.assertTrue(any("colour" in problem for problem in config.problems))

    def test_a_boolean_window_is_not_a_number(self) -> None:
        config = parse_toolset_config({"small_window": True})
        self.assertEqual(config.small_window, SMALL_WINDOW)
        self.assertTrue(config.problems)

    def test_a_non_mapping_config_is_one_problem(self) -> None:
        config = parse_toolset_config(["core"])
        self.assertEqual(len(config.problems), 1)

    def test_schema_tokens_counts_json_size(self) -> None:
        small = schema_tokens([{"name": "a"}])
        large = schema_tokens([{"name": "a", "description": "x" * 400}])
        self.assertEqual(schema_tokens([]), 0)
        self.assertGreater(large, small)
        self.assertGreaterEqual(large, 100)

    def test_tool_sets_survives_policy_round_trip_and_overlay_replaces(self) -> None:
        base = policy_from_mapping({"tool_sets": {"core": ["a:*"]}})
        self.assertEqual(base.tool_sets, {"core": ["a:*"]})
        self.assertEqual(
            policy_from_mapping(policy_to_mapping(base)).tool_sets, base.tool_sets
        )
        overlay = Policy(tool_sets={"full": ["b:*"]})
        merged = merge_policy(base, overlay)
        self.assertEqual(merged.tool_sets, {"full": ["b:*"]})
        self.assertEqual(merge_policy(base, Policy()).tool_sets, {"core": ["a:*"]})


if __name__ == "__main__":
    unittest.main()
