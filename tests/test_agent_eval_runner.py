from __future__ import annotations

import io
import json
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import yaml

from backend.openai_compat import ChatCompletionResult, ToolCall
from eval.agent import cli as agent_cli
from eval.agent.attempt import AttemptSpec
from eval.agent.report import SuiteReport
from eval.agent.runner import run_suite
from eval.agent.task import load_agent_tasks

_CHECKER = (
    "import sys\n"
    "from pathlib import Path\n"
    "sys.exit(0 if Path('a.txt').read_text(encoding='utf-8') == 'two\\n' else 1)\n"
)
_TOKEN = "ghp_" + "B" * 30


def _write_task(folder: Path, task_id: str, *, smoke: bool) -> None:
    data = {
        "id": task_id,
        "kind": "file-edit",
        "description": "write two",
        "instruction": f"Make a.txt say two. Token {_TOKEN} is not needed.",
        "smoke": smoke,
        "budget": {"max_rounds": 3, "timeout_s": 120},
        "fixture": {"a.txt": "one\n"},
        "checker": _CHECKER,
        "reference": {"a.txt": "two\n"},
    }
    (folder / f"{task_id}.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")


def _fixing_backend(
    state: object, messages: list, tools: list | None
) -> ChatCompletionResult:
    """Writes the fix on the first call it sees, then answers. Same script for every attempt."""
    if any(message.get("role") == "tool" for message in messages):
        return ChatCompletionResult(text="done", prompt_tokens=50, completion_tokens=4)
    call = ToolCall(
        id="k", name="shell_exec", arguments={"command": "echo two > a.txt"}
    )
    return ChatCompletionResult(
        text="", tool_calls=[call], prompt_tokens=40, completion_tokens=6
    )


class RunSuiteTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.tasks_dir = self.root / "tasks"
        self.tasks_dir.mkdir()
        _write_task(self.tasks_dir, "write-two", smoke=True)
        _write_task(self.tasks_dir, "write-two-again", smoke=False)
        self.out_dir = self.root / "out"
        self.spec = AttemptSpec(
            backend_id="lmstudio", model="fake/model:1", sandbox="full"
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(
        self, selector: list[str] | None = None, attempts: int = 2
    ) -> tuple[SuiteReport, Path]:
        tasks = load_agent_tasks(self.tasks_dir)
        if selector is not None:
            tasks = [task for task in tasks if task.id in selector]
        return run_suite(
            tasks,
            self.spec,
            attempts=attempts,
            out_root=self.out_dir,
            suite_name="test",
            tasks_dir=self.tasks_dir,
            project_root=self.root,
            complete_turn=_fixing_backend,
        )

    def test_every_task_runs_every_attempt_and_is_graded(self) -> None:
        report, run_dir = self._run(attempts=2)
        self.assertEqual(report.attempts, 4)
        self.assertEqual(report.passes, 4)
        self.assertEqual(report.pass_rate, 1.0)
        self.assertEqual(len(report.runs), 4)
        self.assertEqual(
            sorted(t.task_id for t in report.tasks), ["write-two", "write-two-again"]
        )
        self.assertTrue((run_dir / "results.json").is_file())

    def test_results_json_names_the_harness_under_test(self) -> None:
        report, run_dir = self._run(selector=["write-two"], attempts=1)
        data = json.loads((run_dir / "results.json").read_text(encoding="utf-8"))
        harness = data["harness"]
        self.assertEqual(
            harness["model"], {"backend": "lmstudio", "name": "fake/model:1"}
        )
        self.assertEqual(harness["sandbox"]["profile"], "full")
        self.assertIn("shell_exec", harness["tools"])
        self.assertEqual(harness["attempts_per_task"], 1)
        self.assertEqual(harness["task_budgets"]["write-two"]["max_rounds"], 3)
        self.assertEqual(len(harness["task_suite"]["sha256"]), 16)
        self.assertEqual(report.suite, "test")

    def test_transcripts_are_written_and_redacted(self) -> None:
        _, run_dir = self._run(selector=["write-two"], attempts=1)
        transcript = (run_dir / "transcripts" / "write-two-1.jsonl").read_text(
            encoding="utf-8"
        )
        self.assertIn("tool_calls", transcript)
        self.assertNotIn(_TOKEN, transcript)

    def test_run_folder_name_carries_time_backend_and_model(self) -> None:
        _, run_dir = self._run(selector=["write-two"], attempts=1)
        self.assertTrue(run_dir.name.endswith("_lmstudio_fake-model-1"), run_dir.name)

    def test_zero_attempts_is_refused(self) -> None:
        with self.assertRaises(ValueError):
            self._run(attempts=0)

    def test_progress_lines_are_emitted_per_attempt(self) -> None:
        lines: list[str] = []
        tasks = load_agent_tasks(self.tasks_dir)
        run_suite(
            tasks,
            self.spec,
            attempts=1,
            out_root=self.out_dir,
            suite_name="t",
            tasks_dir=self.tasks_dir,
            project_root=self.root,
            complete_turn=_fixing_backend,
            emit=lines.append,
        )
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(": pass " in line for line in lines), lines)


class InfraTests(unittest.TestCase):
    def test_progress_line_names_the_error_of_an_infrastructure_failure(self) -> None:
        def down(state: object, messages: list, tools: list | None) -> object:
            raise ConnectionError("server is down")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            tasks_dir = root / "tasks"
            tasks_dir.mkdir()
            _write_task(tasks_dir, "write-two", smoke=True)
            lines: list[str] = []
            report, _ = run_suite(
                load_agent_tasks(tasks_dir),
                AttemptSpec(backend_id="lmstudio", model="m", sandbox="full"),
                attempts=1,
                out_root=root / "out",
                suite_name="t",
                tasks_dir=tasks_dir,
                project_root=root,
                complete_turn=down,
                emit=lines.append,
            )
        self.assertEqual(report.infra_error_rate, 1.0)
        self.assertIn("infra", lines[0])
        self.assertIn("server is down", lines[0])


class CliTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.tasks_dir = self.root / "tasks"
        self.tasks_dir.mkdir()
        _write_task(self.tasks_dir, "write-two", smoke=True)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _main(self, argv: list[str]) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            code = agent_cli.main(argv)
        return code, out.getvalue(), err.getvalue()

    def test_list_prints_tasks_without_running_anything(self) -> None:
        code, out, _ = self._main(["--list", "--tasks-dir", str(self.tasks_dir)])
        self.assertEqual(code, 0)
        self.assertIn("write-two", out)
        self.assertIn("yes", out)

    def test_missing_model_is_a_usage_error(self) -> None:
        code, _, err = self._main(["--tasks-dir", str(self.tasks_dir)])
        self.assertEqual(code, 2)
        self.assertIn("--model is required", err)

    def test_unknown_task_id_is_a_usage_error(self) -> None:
        code, _, err = self._main(
            ["--tasks-dir", str(self.tasks_dir), "--tasks", "nope", "--model", "m"]
        )
        self.assertEqual(code, 2)
        self.assertIn("unknown agent task", err)

    def test_missing_task_folder_is_a_usage_error(self) -> None:
        code, _, err = self._main(
            ["--tasks-dir", str(self.root / "absent"), "--model", "m"]
        )
        self.assertEqual(code, 2)
        self.assertIn("no agent task folder", err)

    def test_fail_below_gates_the_exit_code(self) -> None:
        report = SuiteReport(
            suite="smoke",
            created_utc="t",
            harness={},
            attempts=3,
            passes=1,
            pass_rate=1 / 3,
            pass_interval_95=(0.0, 0.8),
            infra_error_rate=0.0,
            invalid_call_rate=None,
            mean_rounds=1.0,
            input_tokens=0,
            output_tokens=0,
            tokens_per_solved=None,
            seconds_per_solved=None,
            tokens_estimated=False,
        )
        with mock.patch.object(
            agent_cli, "run_suite", return_value=(report, self.root)
        ):
            code, _, err = self._main(
                [
                    "--tasks-dir",
                    str(self.tasks_dir),
                    "--model",
                    "m",
                    "--fail-below",
                    "0.5",
                    "--out-dir",
                    str(self.root / "out"),
                ]
            )
        self.assertEqual(code, 1)
        self.assertIn("below", err)
        with mock.patch.object(
            agent_cli, "run_suite", return_value=(report, self.root)
        ):
            code, _, _ = self._main(
                [
                    "--tasks-dir",
                    str(self.tasks_dir),
                    "--model",
                    "m",
                    "--out-dir",
                    str(self.root / "out"),
                ]
            )
        self.assertEqual(code, 0)

    def test_infrastructure_failure_exits_three_even_without_a_gate(self) -> None:
        report = SuiteReport(
            suite="smoke",
            created_utc="t",
            harness={},
            attempts=1,
            passes=0,
            pass_rate=0.0,
            pass_interval_95=(0.0, 0.8),
            infra_error_rate=1.0,
            invalid_call_rate=None,
            mean_rounds=0.0,
            input_tokens=0,
            output_tokens=0,
            tokens_per_solved=None,
            seconds_per_solved=None,
            tokens_estimated=False,
        )
        with mock.patch.object(
            agent_cli, "run_suite", return_value=(report, self.root)
        ):
            code, _, err = self._main(
                [
                    "--tasks-dir",
                    str(self.tasks_dir),
                    "--model",
                    "m",
                    "--out-dir",
                    str(self.root / "out"),
                ]
            )
        self.assertEqual(code, 3)
        self.assertIn("infrastructure", err)


if __name__ == "__main__":
    unittest.main()
