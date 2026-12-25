"""The two task-mode prompts carry the write tip: the eval attempt and the headless run."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli import headless_run
from eval.agent.attempt import SYSTEM_PROMPT, system_prompt
from integrations.shell.tools import TASK_WRITE_TIP


class WriteTipTests(unittest.TestCase):
    def test_the_tip_is_two_lines(self) -> None:
        self.assertEqual(len(TASK_WRITE_TIP), 2)
        self.assertIn("cat > path <<'EOF'", TASK_WRITE_TIP[0])
        self.assertIn("sed -i", TASK_WRITE_TIP[1])

    def test_the_eval_prompt_ends_with_the_tip(self) -> None:
        self.assertTrue(SYSTEM_PROMPT.endswith("\n".join(TASK_WRITE_TIP)))
        self.assertIn("Only the files in the folder are checked.", SYSTEM_PROMPT)

    def test_extra_text_goes_after_the_tip(self) -> None:
        text = system_prompt("Skill: use the changelog format.")
        self.assertTrue(text.startswith(SYSTEM_PROMPT))
        self.assertTrue(text.endswith("Skill: use the changelog format."))

    def test_the_headless_prompt_ends_with_the_tip(self) -> None:
        self.assertTrue(headless_run.SYSTEM_PROMPT.endswith("\n".join(TASK_WRITE_TIP)))
        self.assertIn("a short summary of what you did.", headless_run.SYSTEM_PROMPT)


if __name__ == "__main__":
    unittest.main()
