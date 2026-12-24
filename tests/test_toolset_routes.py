"""The route's tool set through the harness and the chat's schema path, with the profile override."""

from __future__ import annotations

import importlib.util
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from harness.gate import Harness, ensure_harness, load_harness
from harness.policy import Policy
from harness.tools.registry import ListedTool, model_schemas

ALL_ROWS = [
    ListedTool(
        "shell_exec",
        "nexus",
        "nexus",
        {"type": "function", "function": {"name": "shell_exec"}},
    ),
    ListedTool(
        "shell_read",
        "nexus",
        "nexus",
        {"type": "function", "function": {"name": "shell_read"}},
    ),
    ListedTool(
        "editor_read",
        "nexus",
        "nexus",
        {"type": "function", "function": {"name": "editor_read"}},
    ),
    ListedTool(
        "editor_propose_edit",
        "nexus",
        "nexus",
        {"type": "function", "function": {"name": "editor_propose_edit"}},
    ),
    ListedTool(
        "web_search",
        "nexus",
        "nexus",
        {"type": "function", "function": {"name": "web_search"}},
    ),
    ListedTool(
        "memory_propose",
        "nexus",
        "nexus",
        {"type": "function", "function": {"name": "memory_propose"}},
    ),
    ListedTool(
        "vault_search",
        "mcp",
        "obsidian",
        {"type": "function", "function": {"name": "vault_search"}},
    ),
    ListedTool(
        "plug_tool",
        "injected",
        "injected",
        {"type": "function", "function": {"name": "plug_tool"}},
    ),
]
CORE_NAMES = {"shell_exec", "shell_read", "editor_read", "editor_propose_edit"}


def _names(rows: list[ListedTool]) -> set[str]:
    return {row.name for row in rows}


def _harness(policy: Policy, route: str) -> Harness:
    harness = Harness(project_root=Path(tempfile.mkdtemp()).resolve(), policy=policy)
    harness.route = route
    return harness


class HarnessToolSetTests(unittest.TestCase):
    def test_a_small_window_route_is_offered_the_core_set(self) -> None:
        harness = _harness(Policy(), "lmstudio:qwen")
        offered = harness.filter_schema(ALL_ROWS, context_window=8192)
        self.assertEqual(_names(offered), CORE_NAMES)

    def test_a_large_window_route_keeps_every_tool(self) -> None:
        harness = _harness(Policy(), "api:claude")
        offered = harness.filter_schema(ALL_ROWS, context_window=131072)
        self.assertEqual(_names(offered), _names(ALL_ROWS))

    def test_without_a_window_every_row_is_kept_as_before(self) -> None:
        harness = _harness(Policy(), "lmstudio:qwen")
        self.assertEqual(_names(harness.filter_schema(ALL_ROWS)), _names(ALL_ROWS))

    def test_a_profile_tools_list_replaces_the_core_default(self) -> None:
        policy = Policy(sandbox="narrow", sandboxes={"narrow": {"tools": ["web_*"]}})
        harness = _harness(policy, "lmstudio:qwen")
        self.assertEqual(
            _names(harness.filter_schema(ALL_ROWS, context_window=8192)), {"web_search"}
        )

    def test_a_profile_tools_list_can_widen_past_the_core_set(self) -> None:
        policy = Policy(
            sandbox="wide", sandboxes={"wide": {"tools": ["memory_*", "shell_*"]}}
        )
        harness = _harness(policy, "lmstudio:qwen")
        offered = _names(harness.filter_schema(ALL_ROWS, context_window=8192))
        self.assertIn("memory_propose", offered)
        self.assertNotIn("web_search", offered)

    def test_the_default_full_profile_still_narrows_a_small_route(self) -> None:
        harness = _harness(Policy(sandbox="full"), "lmstudio:qwen")
        self.assertEqual(harness.toolset_choice(8192).name, "core")

    def test_the_route_globs_in_the_policy_decide_the_set(self) -> None:
        policy = Policy(tool_sets={"core": ["lmstudio:*"], "full": ["api:*"]})
        self.assertEqual(
            _names(
                _harness(policy, "lmstudio:qwen").filter_schema(
                    ALL_ROWS, context_window=131072
                )
            ),
            CORE_NAMES,
        )
        self.assertEqual(
            _names(
                _harness(policy, "api:claude").filter_schema(
                    ALL_ROWS, context_window=4096
                )
            ),
            _names(ALL_ROWS),
        )

    def test_mcp_rows_follow_the_route_allowlist(self) -> None:
        policy = Policy(tool_sets={"mcp": {"lmstudio:*": ["obsidian"]}})
        harness = _harness(policy, "lmstudio:qwen")
        offered = _names(harness.filter_schema(ALL_ROWS, context_window=8192))
        self.assertEqual(offered, CORE_NAMES | {"vault_search"})

    def test_tool_sets_load_from_harness_yaml(self) -> None:
        root = Path(tempfile.mkdtemp()).resolve()
        (root / ".sophon").mkdir()
        (root / ".sophon" / "harness.yaml").write_text(
            "tool_sets:\n  small_window: 8192\n  core:\n    - 'lmstudio:*'\n",
            encoding="utf-8",
        )
        harness = load_harness(root)
        config = harness.toolset_config()
        self.assertEqual(config.small_window, 8192)
        self.assertEqual(config.core_routes, ("lmstudio:*",))
        self.assertEqual(config.problems, ())

    def test_model_schemas_of_the_core_set_are_smaller(self) -> None:
        harness = _harness(Policy(), "lmstudio:qwen")
        core = model_schemas(harness.filter_schema(ALL_ROWS, context_window=8192))
        full = model_schemas(harness.filter_schema(ALL_ROWS))
        self.assertLess(len(core), len(full))


def _chat():
    # cli.chat imports torch at module top, so the light CI skips these tests.
    from cli import chat

    return chat


@unittest.skipUnless(importlib.util.find_spec("torch"), "cli.chat imports torch")
class ChatSchemaPathTests(unittest.TestCase):
    """_session_tool_bundle is what the chat loop and the subagent driver send to the backend."""

    def _state(self, window: int | None, route: tuple[str, str] = ("lmstudio", "qwen")):
        from cli.chat_stats import SessionStats

        state = _chat()._SessionState(processor=None, model=None, meta=None)
        state.project_root = str(Path(tempfile.mkdtemp()).resolve())
        state.backend_id, state.server_model = route
        state.stats = SessionStats(max_position_embeddings=window)
        state.harness = Harness(project_root=Path(state.project_root), policy=Policy())
        return state

    def _tool_names(self, state) -> set[str]:
        chat = _chat()
        with mock.patch.object(chat, "_listed_tools", return_value=ALL_ROWS):
            tools, _hint = chat._session_tool_bundle(state)
        return {tool["function"]["name"] for tool in tools}

    def test_a_small_window_sends_only_the_core_schemas(self) -> None:
        self.assertEqual(self._tool_names(self._state(8192)), CORE_NAMES)

    def test_a_large_window_sends_every_schema(self) -> None:
        self.assertEqual(
            self._tool_names(self._state(131072)), {row.name for row in ALL_ROWS}
        )

    def test_an_unknown_local_window_takes_the_default_32k_rule(self) -> None:
        # _context_length_for falls back to 32768 for a local route, which is at the threshold.
        self.assertEqual(self._tool_names(self._state(None)), CORE_NAMES)

    def test_ensure_harness_sets_the_route_the_choice_uses(self) -> None:
        from cli.chat_stats import SessionStats

        chat = _chat()
        state = self._state(8192, ("anthropic", "claude"))
        ensure_harness(state)
        self.assertEqual(state.harness.route, "anthropic:claude")
        # API routes report a 128k window when unknown, so the route is not narrowed.
        state.stats = SessionStats(max_position_embeddings=None)
        with mock.patch.object(chat, "_listed_tools", return_value=ALL_ROWS):
            tools, _hint = chat._session_tool_bundle(state)
        self.assertEqual(len(tools), len(ALL_ROWS))


if __name__ == "__main__":
    unittest.main()
