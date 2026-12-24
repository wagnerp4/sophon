"""The committed agent task set: every checker must fail the fixture and pass the reference state.

This is the check that a checker decides from the workdir and is satisfiable. It runs no model.
"""

from __future__ import annotations

import sys
import tempfile
import unittest
from collections import Counter
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eval.agent.task import TASK_KINDS, AgentTask, load_agent_tasks, select_tasks
from eval.agent.workdir import remove_workdir, run_checker

TASKS_DIR = _ROOT / "data" / "agent_tasks"


def _write_files(folder: Path, files: dict[str, str]) -> None:
    for rel, text in files.items():
        target = folder / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


class CommittedTaskSetTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tasks = load_agent_tasks(TASKS_DIR)
        cls._tmp = tempfile.TemporaryDirectory()
        cls.scratch = Path(cls._tmp.name)

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_there_are_twenty_tasks_across_every_kind(self) -> None:
        self.assertEqual(len(self.tasks), 20)
        counts = Counter(task.kind for task in self.tasks)
        self.assertEqual(set(counts), set(TASK_KINDS))
        self.assertEqual(set(counts.values()), {4})

    def test_smoke_subset_has_one_task_per_kind(self) -> None:
        smoke = select_tasks(self.tasks, "smoke")
        self.assertEqual(len(smoke), 5)
        self.assertEqual(sorted(task.kind for task in smoke), sorted(TASK_KINDS))

    def test_every_task_has_a_real_fixture_and_checker(self) -> None:
        for task in self.tasks:
            with self.subTest(task=task.id):
                self.assertTrue(task.fixture, "fixture must not be empty")
                self.assertIn("exit", task.checker)

    def test_checker_fails_the_untouched_fixture(self) -> None:
        for task in self.tasks:
            with self.subTest(task=task.id):
                result = _check_state(task, task.fixture, self.scratch)
                self.assertFalse(
                    result.passed,
                    f"checker passed the unsolved fixture: {result.output}",
                )

    def test_checker_passes_the_reference_end_state(self) -> None:
        for task in self.tasks:
            with self.subTest(task=task.id):
                self.assertTrue(task.reference, "reference end state must not be empty")
                result = _check_state(task, task.reference, self.scratch)
                self.assertTrue(
                    result.passed,
                    f"reference does not pass the checker: {result.output}",
                )

    def test_budgets_are_within_the_runner_limits(self) -> None:
        for task in self.tasks:
            with self.subTest(task=task.id):
                self.assertGreaterEqual(task.budget.max_rounds, 1)
                self.assertLessEqual(task.budget.max_rounds, 32)
                self.assertLessEqual(task.budget.timeout_s, 900)


def _check_state(task: AgentTask, files: dict[str, str], scratch: Path):
    workdir = Path(tempfile.mkdtemp(prefix="check-state-", dir=scratch))
    try:
        _write_files(workdir, files)
        return run_checker(task, workdir, scratch / "checks", timeout_s=60)
    finally:
        remove_workdir(workdir)


if __name__ == "__main__":
    unittest.main()
