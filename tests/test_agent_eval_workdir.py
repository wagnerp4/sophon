from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eval.agent.task import AgentTask, TaskBudget
from eval.agent.workdir import make_workdir, remove_workdir, run_checker, write_checker


def _task(checker: str, fixture: dict[str, str] | None = None) -> AgentTask:
    return AgentTask(
        id="unit-task",
        kind="file-edit",
        description="unit",
        instruction="unit",
        smoke=False,
        budget=TaskBudget(),
        fixture=fixture
        if fixture is not None
        else {"a.txt": "one\n", "src/b.py": "x = 1\n"},
        checker=checker,
        reference={},
        path=Path("unit-task.yaml"),
    )


class WorkdirTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_fixture_is_written_with_nested_folders(self) -> None:
        workdir = make_workdir(_task("pass"), parent=self.root)
        self.assertEqual((workdir / "a.txt").read_text(encoding="utf-8"), "one\n")
        self.assertEqual(
            (workdir / "src" / "b.py").read_text(encoding="utf-8"), "x = 1\n"
        )
        remove_workdir(workdir)
        self.assertFalse(workdir.exists())

    def test_each_attempt_gets_its_own_folder(self) -> None:
        first = make_workdir(_task("pass"), parent=self.root)
        second = make_workdir(_task("pass"), parent=self.root)
        self.assertNotEqual(first, second)
        (first / "a.txt").write_text("changed\n", encoding="utf-8")
        self.assertEqual((second / "a.txt").read_text(encoding="utf-8"), "one\n")

    def test_checker_source_lives_outside_the_workdir(self) -> None:
        task = _task("pass")
        workdir = make_workdir(task, parent=self.root)
        scratch = self.root / "scratch"
        script = write_checker(task, scratch)
        self.assertFalse(str(script).startswith(str(workdir)))
        self.assertEqual(script.read_text(encoding="utf-8"), "pass")


class CheckerTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_exit_zero_passes(self) -> None:
        task = _task("import sys\nsys.exit(0)\n")
        workdir = make_workdir(task, parent=self.root)
        result = run_checker(task, workdir, self.root / "s")
        self.assertTrue(result.passed)
        self.assertEqual(result.exit_code, 0)
        self.assertFalse(result.timed_out)

    def test_checker_runs_in_the_workdir_and_reads_its_state(self) -> None:
        checker = (
            "import sys\n"
            "from pathlib import Path\n"
            "text = Path('a.txt').read_text(encoding='utf-8')\n"
            "sys.exit(0 if text == 'two\\n' else 1)\n"
        )
        task = _task(checker)
        workdir = make_workdir(task, parent=self.root)
        self.assertFalse(run_checker(task, workdir, self.root / "s").passed)
        (workdir / "a.txt").write_text("two\n", encoding="utf-8")
        self.assertTrue(run_checker(task, workdir, self.root / "s").passed)

    def test_nonzero_exit_fails_and_keeps_output(self) -> None:
        task = _task("print('expected two, got one')\nraise SystemExit(3)\n")
        workdir = make_workdir(task, parent=self.root)
        result = run_checker(task, workdir, self.root / "s")
        self.assertFalse(result.passed)
        self.assertEqual(result.exit_code, 3)
        self.assertIn("expected two, got one", result.output)

    def test_timeout_is_a_failure_not_a_pass(self) -> None:
        task = _task("import time\ntime.sleep(30)\n")
        workdir = make_workdir(task, parent=self.root)
        result = run_checker(task, workdir, self.root / "s", timeout_s=0.5)
        self.assertFalse(result.passed)
        self.assertTrue(result.timed_out)
        self.assertIsNone(result.exit_code)

    def test_checker_output_is_redacted(self) -> None:
        token = "ghp_" + "A" * 30
        task = _task(f"print('leaked {token}')\nraise SystemExit(1)\n")
        workdir = make_workdir(task, parent=self.root)
        result = run_checker(task, workdir, self.root / "s")
        self.assertNotIn(token, result.output)


if __name__ == "__main__":
    unittest.main()
