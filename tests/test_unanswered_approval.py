from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli import chat
from cli.approval_registry import NO_ANSWER, ApprovalRegistry
from cli.assist_tools import execute_editor_tool
from cli.session_io import ChatIo, bound_session
from harness.approval import DECISION_DENY, DECISION_ONCE


class UnansweredTests(unittest.TestCase):
    """One prompt that nobody answers is enough: the model is told so and no other one opens."""

    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.asked: list[str] = []
        self.answer: str | None = None
        self.state = SimpleNamespace(
            project_root=self.root,
            editor_workspace=None,
            shell_session=None,
            harness=None,
            approvals=ApprovalRegistry(0.01),
            io=ChatIo(
                emit=lambda _m: None,
                on_assistant=lambda *_a: None,
                on_step=lambda _s: None,
                on_approval=self.on_approval,
                asks_for_edits=True,
            ),
        )

    def on_approval(self, pending) -> None:
        self.asked.append(pending.request.summary)
        if self.answer is not None:
            self.state.approvals.answer(pending.request_id, self.answer)

    def shell(self, command: str) -> str | None:
        with bound_session(self.state):
            return chat._authorize_tool(self.state, "shell_exec", {"command": command})

    def new_turn(self) -> None:
        with (
            mock.patch.object(chat, "apply_prompt_hook", return_value="stop here"),
        ):
            self.state.messages = []
            chat._run_bound_turn(self.state)

    def test_no_answer_is_not_called_a_refusal(self) -> None:
        self.assertEqual(self.shell("make a"), NO_ANSWER)
        self.assertNotIn("declined", NO_ANSWER)

    def test_a_refusal_still_is_one_and_the_next_call_is_asked(self) -> None:
        self.answer = DECISION_DENY
        for command in ("make a", "make b"):
            self.assertEqual(self.shell(command), "error: permission denied (declined)")
        self.assertEqual(len(self.asked), 2)

    def test_nothing_more_is_asked_until_the_next_message(self) -> None:
        self.shell("make a")
        self.answer = DECISION_ONCE
        self.assertEqual(self.shell("make b"), NO_ANSWER)
        self.assertEqual(self.asked, ["make a"])
        self.new_turn()
        self.assertIsNone(self.shell("make c"))
        self.assertEqual(self.asked, ["make a", "make c"])

    def test_what_needs_no_permission_still_runs(self) -> None:
        self.shell("make a")
        with bound_session(self.state):
            allowed = chat._authorize_tool(self.state, "editor_read", {"path": "x"})
        self.assertIsNone(allowed)

    def test_a_rule_that_denies_keeps_its_own_reason(self) -> None:
        self.shell("make a")
        self.state.harness.set_mode("plan")
        self.assertIn("plan mode", str(self.shell("make b")))

    def test_an_edit_nobody_answered_is_not_written_and_not_called_refused(
        self,
    ) -> None:
        with bound_session(self.state):
            for name in ("a.txt", "b.txt"):
                said = execute_editor_tool(
                    self.state, "editor_propose_edit", {"path": name, "content": "x"}
                )
                self.assertTrue(said.startswith(NO_ANSWER), said)
                self.assertIn(f"{name} was not changed", said)
                self.assertFalse((self.root / name).exists())
        self.assertEqual(len(self.asked), 1)


if __name__ == "__main__":
    unittest.main()
