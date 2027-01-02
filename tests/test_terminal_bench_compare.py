"""The comparison script: equal settings for every agent, task gating and the report. No Harbor."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SCRIPT = (
    Path(__file__).resolve().parents[1]
    / "integrations"
    / "terminal_bench"
    / "scripts"
    / "compare_agents.py"
)
_SPEC = importlib.util.spec_from_file_location("compare_agents", _SCRIPT)
compare = importlib.util.module_from_spec(_SPEC)
sys.modules["compare_agents"] = compare  # dataclasses looks the module up by name
_SPEC.loader.exec_module(compare)


def _settings(folder: str = "/jobs") -> compare.Settings:
    return compare.Settings(
        model="gemma",
        host_url="http://127.0.0.1:1/v1",
        container_url="http://host.docker.internal:1/v1",
        context=65536,
        max_output=8192,
        timeout_s=1800,
        jobs_dir=Path(folder),
    )


def _trial(
    job: Path, agent: str, task: str, reward: float | None, **more: object
) -> None:
    folder = job / f"{task}__{agent}"
    folder.mkdir(parents=True)
    trial = {
        "task_name": task,
        "agent_info": {"name": agent},
        "verifier_result": None if reward is None else {"rewards": {"reward": reward}},
        "agent_result": {"n_input_tokens": 1000, "n_output_tokens": 50},
        "agent_execution": {
            "started_at": "2027-01-02T10:00:00.5Z",
            "finished_at": "2027-01-02T10:01:30.5Z",
        },
        "exception_info": None,
    }
    (folder / "result.json").write_text(json.dumps(trial | more), encoding="utf-8")


class AgentConfigTests(unittest.TestCase):
    def test_every_agent_gets_the_same_limits(self) -> None:
        for name in compare.AGENTS:
            with self.subTest(name):
                config = compare.agent_config(name, _settings())
                self.assertEqual(config["override_timeout_sec"], 1800)
                text = json.dumps(config)
                self.assertIn("gemma", config["model_name"])
                self.assertIn("65536", text)
                self.assertIn("8192", text)

    def test_sophon_stops_before_harbor_does(self) -> None:
        config = compare.agent_config("sophon", _settings())
        self.assertLess(config["kwargs"]["timeout_s"], config["override_timeout_sec"])

    def test_only_terminus_uses_the_address_of_this_computer(self) -> None:
        for name in compare.AGENTS:
            text = json.dumps(compare.agent_config(name, _settings()))
            self.assertEqual("127.0.0.1" in text, name == "terminus-2", name)

    def test_an_unknown_agent_is_refused(self) -> None:
        with self.assertRaisesRegex(ValueError, "unknown agent"):
            compare.agent_config("nope", _settings())


class TrialTests(unittest.TestCase):
    def setUp(self) -> None:
        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)
        self.jobs = Path(temp_dir.name)

    def test_only_tasks_with_a_passing_solution_are_used(self) -> None:
        _trial(self.jobs / "oracle", "oracle", "good", 1.0)
        _trial(self.jobs / "oracle", "oracle", "bad", 0.0)
        _trial(self.jobs / "oracle", "oracle", "crashed", None)
        self.assertEqual(compare.solvable_tasks(self.jobs / "oracle"), ["good"])

    def test_the_report_counts_each_agent(self) -> None:
        job = self.jobs / "gemma-run"
        late = {"exception_info": {"exception_type": "AgentTimeoutError"}}
        _trial(job, "sophon", "a", 1.0)
        _trial(job, "sophon", "b", 0.0, **late)
        stopped = {"n_input_tokens": 0, "metadata": {"status": "timeout"}}
        _trial(job, "sophon", "c", 0.0, agent_result=stopped)
        _trial(job, "pi", "a", None)
        text = compare.report(compare.trial_rows(job))
        self.assertIn("| sophon | 1 of 3 | 0 | 2 | 90 s | 2,100 |", text)
        self.assertIn("| pi | 0 of 1 | 1 | 0 | 90 s | 1,050 |", text)
        self.assertIn("| a | 0/1 | 1/1 |", text)
        self.assertIn("| b | - | 0/1 |", text)

    def test_a_report_without_trials_says_so(self) -> None:
        self.assertEqual(compare.report([]), "No finished trials yet.")

    def test_a_job_that_exists_is_carried_on(self) -> None:
        settings = _settings(str(self.jobs))
        config = compare.job_config("gemma-run", [], ["a"], settings)
        with (
            mock.patch.object(compare.platform, "system", return_value="Darwin"),
            mock.patch.object(compare.subprocess, "run") as run,
            contextlib.redirect_stdout(io.StringIO()),
        ):
            compare.run_harbor("harbor", config)
            first = run.call_args
            (self.jobs / "gemma-run").mkdir()
            (self.jobs / "gemma-run" / "config.json").write_text("{}", encoding="utf-8")
            compare.run_harbor("harbor", config)
            second = run.call_args
        self.assertEqual(first.args[0][:5], ["caffeinate", "-i", "harbor", "run", "-c"])
        self.assertEqual(first.kwargs["env"]["DOCKER_DEFAULT_PLATFORM"], "linux/amd64")
        self.assertIn("resume", second.args[0])


if __name__ == "__main__":
    unittest.main()
