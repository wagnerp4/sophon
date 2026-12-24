from __future__ import annotations

import importlib.util
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from eval.agent import slash
from eval.agent.report import SuiteReport


def _report() -> SuiteReport:
    return SuiteReport(
        suite="smoke",
        created_utc="t",
        harness={"model": {"name": "m"}},
        attempts=3,
        passes=2,
        pass_rate=2 / 3,
        pass_interval_95=(0.1, 0.9),
        infra_error_rate=0.0,
        invalid_call_rate=0.0,
        mean_rounds=1.0,
        input_tokens=10,
        output_tokens=5,
        tokens_per_solved=7.5,
        seconds_per_solved=1.0,
        tokens_estimated=False,
    )


class SlashTests(unittest.TestCase):
    def test_refuses_a_remote_backend(self) -> None:
        lines: list[str] = []
        state = SimpleNamespace(backend_id="openai", server_model="gpt")
        with mock.patch.object(slash, "run_suite") as run:
            slash.run_agent_slash(state, [], lines.append)
        run.assert_not_called()
        self.assertIn("local server model", lines[0])

    def test_refuses_when_no_model_is_selected(self) -> None:
        lines: list[str] = []
        state = SimpleNamespace(backend_id="lmstudio", server_model="")
        with mock.patch.object(slash, "run_suite") as run:
            slash.run_agent_slash(state, [], lines.append)
        run.assert_not_called()

    def test_defaults_to_the_smoke_subset_and_three_attempts(self) -> None:
        lines: list[str] = []
        state = SimpleNamespace(backend_id="lmstudio", server_model="m")
        with mock.patch.object(
            slash, "run_suite", return_value=(_report(), Path("/x"))
        ) as run:
            slash.run_agent_slash(state, [], lines.append)
        tasks, spec = run.call_args.args[0], run.call_args.args[1]
        self.assertTrue(tasks and all(task.smoke for task in tasks))
        self.assertEqual(run.call_args.kwargs["attempts"], 3)
        self.assertEqual((spec.backend_id, spec.model), ("lmstudio", "m"))
        self.assertEqual(spec.sandbox, "workspace-write")
        self.assertTrue(any("pass=0.667" in line for line in lines))

    def test_selector_and_attempt_count_are_read(self) -> None:
        lines: list[str] = []
        state = SimpleNamespace(backend_id="ollama", server_model="q")
        with mock.patch.object(
            slash, "run_suite", return_value=(_report(), Path("/x"))
        ) as run:
            slash.run_agent_slash(
                state, ["bugfix-pagination,read-package-version", "2"], lines.append
            )
        self.assertEqual(
            [t.id for t in run.call_args.args[0]],
            ["bugfix-pagination", "read-package-version"],
        )
        self.assertEqual(run.call_args.kwargs["attempts"], 2)

    def test_bad_attempt_count_is_a_usage_message(self) -> None:
        lines: list[str] = []
        state = SimpleNamespace(backend_id="lmstudio", server_model="m")
        with mock.patch.object(slash, "run_suite") as run:
            slash.run_agent_slash(state, ["smoke", "0"], lines.append)
        run.assert_not_called()
        self.assertIn("usage: /eval agent", lines[0])

    def test_unknown_task_id_is_reported_not_raised(self) -> None:
        lines: list[str] = []
        state = SimpleNamespace(backend_id="lmstudio", server_model="m")
        with mock.patch.object(slash, "run_suite") as run:
            slash.run_agent_slash(state, ["no-such-task"], lines.append)
        run.assert_not_called()
        self.assertIn("unknown agent task", lines[0])


class HelpTests(unittest.TestCase):
    @unittest.skipUnless(
        importlib.util.find_spec("torch"), "cli.eval_commands imports torch"
    )
    def test_eval_help_lists_the_agent_suite(self) -> None:
        from cli.eval_commands import format_eval_help

        self.assertIn("/eval agent", format_eval_help())


if __name__ == "__main__":
    unittest.main()
