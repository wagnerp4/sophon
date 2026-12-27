"""A proposed edit in the app: asked about at once, written only on a yes and only over the same file."""

from __future__ import annotations

import os
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.approval_registry import ApprovalRegistry
from cli.assist_tools import editor_chat_tools, editor_tool_hint, execute_editor_tool
from cli.code_assist import FileEdit, ensure_assist
from cli.serve.engine import serve_io
from cli.session_io import bound_io, bound_session


class EditApprovalTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.file = self.root / "a.py"
        self.file.write_bytes(b"one\ntwo\n")
        self.state = SimpleNamespace(
            project_root=self.root,
            editor_workspace=None,
            approvals=ApprovalRegistry(5.0),
            turn_cancel=threading.Event(),
        )
        self.asked: list = []
        self.answer = "once"
        self.meanwhile = lambda: None

    def propose(self, **arguments: str) -> str:
        def ask(pending) -> None:
            self.asked.append(pending.request)
            self.meanwhile()
            self.state.approvals.answer(pending.request_id, self.answer)

        self.state.io = replace(serve_io(lambda _text: None), on_approval=ask)
        with bound_session(self.state):
            return execute_editor_tool(
                self.state, "editor_propose_edit", {"path": "a.py", **arguments}
            )

    def test_a_yes_writes_the_file_and_the_model_is_told(self) -> None:
        said = self.propose(old_string="two", new_string="2")
        self.assertTrue(said.startswith("applied: changed a.py"), said)
        self.assertEqual(self.file.read_bytes(), b"one\n2\n")
        self.assertEqual(self.asked[0].summary.splitlines()[-2:], ["-two", "+2"])
        self.assertTrue(self.asked[0].in_project)
        self.assertIsNone(ensure_assist(self.state).pending)

    def test_a_no_changes_nothing_and_leaves_nothing_waiting(self) -> None:
        self.answer = "deny"
        said = self.propose(old_string="two", new_string="2")
        self.assertIn("did not agree", said)
        self.assertNotIn("a.py", ensure_assist(self.state).status_text(self.root))
        self.assertEqual(self.file.read_bytes(), b"one\ntwo\n")
        self.assertIsNone(ensure_assist(self.state).pending)

    def test_files_can_be_created_and_deleted(self) -> None:
        self.assertIn(
            "created new/b.py", self.propose(path="new/b.py", content="x = 1\n")
        )
        self.assertEqual((self.root / "new/b.py").read_bytes(), b"x = 1\n")
        self.assertIn("deleted a.py", self.propose(content=""))
        self.assertFalse(self.file.exists())
        self.assertIn("(deleted)", self.asked[1].summary)

    def test_a_file_that_changed_while_the_question_was_open_is_kept(self) -> None:
        self.meanwhile = lambda: self.file.write_bytes(b"mine\n")
        self.assertIn("in the meantime", self.propose(old_string="two", new_string="2"))
        self.assertEqual(self.file.read_bytes(), b"mine\n")

    @unittest.skipIf(os.name == "nt", "links need rights on Windows")
    def test_a_path_that_became_a_link_is_not_followed(self) -> None:
        outside = self.root / "outside"
        outside.write_bytes(b"one\ntwo\n")

        def swap() -> None:
            self.file.unlink()
            self.file.symlink_to(outside)

        self.meanwhile = swap
        self.assertIn("somewhere else", self.propose(old_string="two", new_string="2"))
        self.assertEqual(outside.read_bytes(), b"one\ntwo\n")

    def test_line_endings_stay_and_what_cannot_be_kept_is_refused(self) -> None:
        self.file.write_bytes(b"one\r\ntwo\r\n")
        self.propose(old_string="two", new_string="2")
        self.assertEqual(self.file.read_bytes(), b"one\r\n2\r\n")
        for raw in (b"one\r\ntwo\n", b"caf\xe9\ntwo\n"):
            self.file.write_bytes(raw)
            with self.subTest(raw):
                said = self.propose(old_string="two", new_string="2")
                self.assertIn("was not changed", said)
                self.assertEqual(self.file.read_bytes(), raw)

    def test_a_missing_last_newline_does_not_join_two_lines_of_the_diff(self) -> None:
        self.file.write_bytes(b"two")
        self.propose(content="2")
        lines = self.asked[0].summary.splitlines()
        marker = "\\ No newline at end of file"
        self.assertEqual(lines[-4:], ["-two", marker, "+2", marker])

    def test_an_edit_that_cannot_be_shown_whole_is_not_asked(self) -> None:
        said = self.propose(content="long line\n" * 5000)
        self.assertIn("smaller parts", said)
        self.assertEqual(self.asked, [])
        self.assertEqual(self.file.read_bytes(), b"one\ntwo\n")

    def test_nothing_is_asked_when_the_user_would_not_see_what_is_written(self) -> None:
        for text in ("task-scheduler-old\n", "a\r\nb\n", "half \ud83d\n"):
            # ascii: the test runner cannot pass on half a character
            with self.subTest(ascii(text)):
                self.assertIn("a.py was not changed", self.propose(content=text))
        self.assertEqual(self.asked, [])
        self.assertEqual(self.file.read_bytes(), b"one\ntwo\n")
        # Masked text next to the change is no reason to refuse it.
        self.file.write_bytes(b"task-scheduler-old\ntwo\n")
        self.assertIn("applied", self.propose(old_string="two", new_string="2"))

    def test_only_the_edit_that_was_shown_is_written(self) -> None:
        other = self.root / "other.py"

        def another() -> None:
            ensure_assist(self.state).add_edit(FileEdit(other, "", "hidden\n"))

        self.meanwhile = another
        self.assertIn("applied", self.propose(old_string="two", new_string="2"))
        self.assertFalse(other.exists())

    @unittest.skipIf(os.name == "nt" or os.geteuid() == 0, "needs file modes")
    def test_an_edit_that_could_not_be_written_is_not_listed_as_accepted(self) -> None:
        self.file.chmod(0o444)
        said = self.propose(old_string="two", new_string="2")
        self.assertIn("could not be written", said)
        self.assertIn(
            "(accepted): none", ensure_assist(self.state).status_text(self.root)
        )

    def test_the_terminal_keeps_its_queue(self) -> None:
        said = execute_editor_tool(
            self.state,
            "editor_propose_edit",
            {"path": "a.py", "old_string": "two", "new_string": "2"},
        )
        self.assertIn("Queued for Review", said)
        self.assertEqual(self.file.read_bytes(), b"one\ntwo\n")
        self.assertIn("Review tab", editor_tool_hint())
        with bound_io(serve_io(lambda _text: None)):
            self.assertIn("when they agree", editor_tool_hint())
            self.assertIn("when they agree", self.described())
        self.assertIn("Review tab", self.described())

    @staticmethod
    def described() -> str:
        return editor_chat_tools()[1]["function"]["description"]


if __name__ == "__main__":
    unittest.main()
