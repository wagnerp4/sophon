"""A subagent's tool calls pass the parent's PreToolUse hooks. The parent allows shell_exec and its
hook denies it; the child must be denied too. Scripted model, fake hook engine, no subprocess."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ToolCall
from harness.gate import Harness
from harness.policy import Policy
from harness.subagent.driver import clone_child_session, run_in_process
from harness.subagent.types import SubagentStartRequest
from hooks.engine import PreToolVerdict

REASON = "no shell in this repo"


class _DenyingHooks:
    """Stands in for the parent's HookEngine: denies every PreToolUse and records the tools."""

    def __init__(self) -> None:
        self.tools: list[str] = []

    def pre_tool_use(self, tool: str, _args: dict) -> PreToolVerdict:
        self.tools.append(tool)
        return PreToolVerdict("deny", REASON, ())


def _parent(hooks: object | None) -> SimpleNamespace:
    root = Path(tempfile.mkdtemp())
    harness = Harness(
        project_root=root,
        policy=Policy(
            workspace=".", mode="agent", sandbox="full", allow=["shell_exec"]
        ),
    )
    harness.hooks = hooks
    return SimpleNamespace(
        harness=harness,
        messages=[],
        delegation_depth=0,
        quiet=False,
        tool_max_rounds=None,
        project_root=root,
        last_permission="",
    )


class SubagentHookTests(unittest.TestCase):
    def test_child_gate_carries_the_parent_hooks(self) -> None:
        hooks = _DenyingHooks()
        parent = _parent(hooks)
        self.assertFalse(
            parent.harness.authorize("shell_exec", {"command": "ls"}).allowed
        )
        child = clone_child_session(parent, depth=1, seed=[], agent_type="general")
        self.assertIs(child.harness.hooks, hooks)
        result = child.harness.authorize("shell_exec", {"command": "ls"})
        self.assertFalse(result.allowed)
        self.assertIn(REASON, result.message)
        self.assertEqual(hooks.tools, ["shell_exec", "shell_exec"])

    def test_child_without_parent_hooks_keeps_the_rules_answer(self) -> None:
        child = clone_child_session(
            _parent(None), depth=1, seed=[], agent_type="general"
        )
        self.assertIsNone(child.harness.hooks)
        self.assertTrue(
            child.harness.authorize("shell_exec", {"command": "ls"}).allowed
        )

    def test_a_delegated_tool_call_is_refused_and_the_child_sees_why(self) -> None:
        parent = _parent(_DenyingHooks())
        rounds: list[list[dict]] = []
        replies = [
            SimpleNamespace(
                text="",
                tool_calls=[
                    ToolCall(
                        id="c1",
                        name="shell_exec",
                        arguments={"command": "ls"},
                        parse_error="",
                    )
                ],
                finish_reason="tool_calls",
                prompt_tokens=None,
                completion_tokens=None,
                reasoning=None,
            ),
            SimpleNamespace(
                text="stopped",
                tool_calls=[],
                finish_reason="stop",
                prompt_tokens=None,
                completion_tokens=None,
                reasoning=None,
            ),
        ]

        def complete_turn(_state: object, messages: list, _tools: object) -> object:
            rounds.append([dict(m) for m in messages])
            return replies.pop(0)

        def execute_tool(state: object, call: ToolCall) -> str:
            # What the chat executor does: the child's own harness decides the call.
            result = state.harness.authorize(call.name, call.arguments, ask=None)  # type: ignore[attr-defined]
            return "ran" if result.allowed else (result.message or "denied")

        run = run_in_process(
            parent,
            SubagentStartRequest(prompt="list the files", description="ls"),
            "spawn",
            1,
            complete_turn=complete_turn,
            session_tools=lambda _state: (
                [{"type": "function", "function": {"name": "shell_exec"}}],
                None,
            ),
            execute_tool=execute_tool,
        )
        self.assertEqual(run.result.output, "stopped")
        tool_results = [
            str(m.get("content")) for m in rounds[1] if m.get("role") == "tool"
        ]
        self.assertEqual(len(tool_results), 1)
        self.assertIn(REASON, tool_results[0])


if __name__ == "__main__":
    unittest.main()
