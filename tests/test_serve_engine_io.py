"""The browser session's io never reads the terminal: prompts it cannot answer are declined."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import tempfile

from cli.serve.engine import _git_branch, serve_io


class ServeIoTests(unittest.TestCase):
    def test_approvals_are_answered_by_id_not_by_a_prompt(self) -> None:
        io = serve_io(lambda text: None)
        self.assertIsNotNone(io.on_approval)
        self.assertIsNone(io.on_approval(object()))

    def test_choices_and_model_picks_are_declined(self) -> None:
        io = serve_io(lambda text: None)
        self.assertIsNone(io.on_choice("pick", [("a", "A", True)], None))
        self.assertIsNone(io.on_pick_model("pick a model"))

    def test_plain_output_goes_to_the_emit_hook(self) -> None:
        seen: list[str] = []
        io = serve_io(seen.append)
        io.emit("hello")
        self.assertEqual(seen, ["hello"])


class GitBranchTests(unittest.TestCase):
    def test_a_folder_that_is_not_a_checkout_has_no_branch(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            self.assertIsNone(_git_branch(folder))

    def test_no_root_has_no_branch(self) -> None:
        self.assertIsNone(_git_branch(""))


if __name__ == "__main__":
    unittest.main()
