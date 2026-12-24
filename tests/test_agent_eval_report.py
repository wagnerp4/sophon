from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eval.agent.metrics import RunRecord
from eval.agent.report import (
    format_table,
    sophon_commit,
    summarize,
    wilson_interval,
    write_report,
)
from eval.agent.task import AgentTask, TaskBudget


def _task(task_id: str, kind: str = "file-edit", smoke: bool = False) -> AgentTask:
    return AgentTask(
        id=task_id,
        kind=kind,
        description="d",
        instruction="i",
        smoke=smoke,
        budget=TaskBudget(),
        fixture={},
        checker="pass",
        reference={},
        path=Path(f"{task_id}.yaml"),
    )


def _run(
    task_id: str,
    attempt: int,
    passed: bool,
    *,
    tokens: int = 100,
    wall: float = 2.0,
    rounds: int = 1,
    invalid: int = 0,
    tool_calls: int = 1,
    infra: bool = False,
) -> RunRecord:
    return RunRecord(
        task_id=task_id,
        attempt=attempt,
        passed=passed,
        stop_reason="completed",
        infra_error=infra,
        error=None,
        rounds=rounds,
        tool_calls=tool_calls,
        invalid_tool_calls=invalid,
        permission_denials=0,
        model_calls=rounds + 1,
        input_tokens=tokens,
        output_tokens=0,
        tokens_estimated=False,
        wall_s=wall,
        check_exit=0 if passed else 1,
        check_output="",
    )


HARNESS = {"model": {"backend": "lmstudio", "name": "fake-model"}}


class WilsonTests(unittest.TestCase):
    def test_fifty_of_a_hundred_matches_the_standard_interval(self) -> None:
        low, high = wilson_interval(50, 100)
        self.assertAlmostEqual(low, 0.4038, places=3)
        self.assertAlmostEqual(high, 0.5962, places=3)

    def test_edges_stay_inside_zero_and_one(self) -> None:
        low, high = wilson_interval(0, 5)
        self.assertEqual(low, 0.0)
        self.assertGreater(high, 0.0)
        low, high = wilson_interval(5, 5)
        self.assertLess(low, 1.0)
        self.assertEqual(high, 1.0)

    def test_no_attempts_gives_an_empty_interval(self) -> None:
        self.assertEqual(wilson_interval(0, 0), (0.0, 0.0))

    def test_more_attempts_narrow_the_interval(self) -> None:
        small = wilson_interval(3, 4)
        large = wilson_interval(30, 40)
        self.assertLess(large[1] - large[0], small[1] - small[0])


class SummaryTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tasks = [_task("alpha", "file-edit", smoke=True), _task("beta", "bug-fix")]
        self.records = [
            _run("alpha", 1, True, tokens=100, wall=2.0),
            _run("alpha", 2, False, tokens=300, wall=6.0, invalid=1),
            _run("beta", 1, True, tokens=500, wall=10.0, rounds=3),
            _run(
                "beta", 2, False, tokens=0, wall=1.0, infra=True, rounds=0, tool_calls=0
            ),
        ]

    def test_pass_rate_is_the_mean_over_attempts(self) -> None:
        report = summarize(
            "smoke", "2026-12-24T00:00:00+00:00", HARNESS, self.tasks, self.records
        )
        self.assertEqual(report.attempts, 4)
        self.assertEqual(report.passes, 2)
        self.assertEqual(report.pass_rate, 0.5)

    def test_cost_per_solved_divides_all_spend_by_solved_attempts(self) -> None:
        report = summarize("all", "t", HARNESS, self.tasks, self.records)
        self.assertEqual(report.input_tokens, 900)
        self.assertEqual(report.tokens_per_solved, 450.0)
        self.assertEqual(report.seconds_per_solved, 9.5)

    def test_infrastructure_errors_are_counted_on_their_own(self) -> None:
        report = summarize("all", "t", HARNESS, self.tasks, self.records)
        self.assertEqual(report.infra_error_rate, 0.25)
        beta = next(task for task in report.tasks if task.task_id == "beta")
        self.assertEqual(beta.infra_errors, 1)

    def test_invalid_call_rate_is_over_tool_calls(self) -> None:
        report = summarize("all", "t", HARNESS, self.tasks, self.records)
        self.assertAlmostEqual(report.invalid_call_rate or 0.0, 1 / 3)

    def test_zero_solved_has_no_cost_per_solved(self) -> None:
        records = [_run("alpha", 1, False)]
        report = summarize("x", "t", HARNESS, [_task("alpha")], records)
        self.assertIsNone(report.tokens_per_solved)
        self.assertIsNone(report.seconds_per_solved)

    def test_tasks_without_runs_are_left_out(self) -> None:
        report = summarize("x", "t", HARNESS, self.tasks, self.records[:2])
        self.assertEqual([task.task_id for task in report.tasks], ["alpha"])

    def test_table_names_every_task_and_the_interval(self) -> None:
        report = summarize("all", "t", HARNESS, self.tasks, self.records)
        table = format_table(report)
        self.assertIn("alpha", table)
        self.assertIn("beta", table)
        self.assertIn("95% interval", table)
        self.assertIn("fake-model", table)


class WriteTests(unittest.TestCase):
    def test_results_json_round_trips_and_keeps_the_spec(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = summarize(
                "smoke",
                "t",
                {"model": {"name": "m"}},
                [_task("alpha")],
                [_run("alpha", 1, True)],
            )
            path = write_report(report, Path(tmp) / "run")
            data = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(data["suite"], "smoke")
        self.assertEqual(data["harness"]["model"]["name"], "m")
        self.assertEqual(data["passes"], 1)
        self.assertEqual(len(data["runs"]), 1)
        self.assertEqual(data["tasks"][0]["task_id"], "alpha")

    def test_commit_is_none_outside_a_checkout(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            self.assertIsNone(sophon_commit(Path(tmp)))


if __name__ == "__main__":
    unittest.main()
