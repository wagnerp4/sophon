from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from test_agent_eval_runner import _write_task

from cli.skill_draft_commands import run_skill_draft
from eval.skills.pipeline import DraftOutcome
from eval.skills.writer import SkillDraft

_DRAFT = (
    "---\n"
    "name: write-two-file\n"
    "description: Use when a task asks for a file to hold a word.\n"
    "---\n\n# Write a word\n\n1. echo two > a.txt\n"
)


class SkillDraftCommandTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.tasks_dir = self.root / "tasks"
        self.tasks_dir.mkdir()
        _write_task(self.tasks_dir, "write-two", smoke=True)
        self.env = mock.patch.dict(
            os.environ,
            {
                "SOPHON_AGENT_TASKS_DIR": str(self.tasks_dir),
                "SOPHON_AGENT_EVAL_OUT_DIR": str(self.root / "out"),
                "SOPHON_SKILL_WRITER": "anthropic:writer-model",
            },
        )
        self.env.start()
        self.state = SimpleNamespace(
            backend_id="lmstudio", server_model="exec-model", project_root=self.root
        )
        self.lines: list[str] = []

    def tearDown(self) -> None:
        self.env.stop()
        self._tmp.cleanup()

    def _run(self, args: str, runner=None, queue=None) -> None:
        run_skill_draft(
            self.state,
            args,
            self.lines.append,
            runner=runner or self._no_runner,
            queue=queue,
        )

    def _no_runner(self, *args, **kwargs):
        raise AssertionError("the pipeline must not run here")

    def test_no_arguments_prints_usage(self) -> None:
        self._run("")
        self.assertTrue(self.lines[0].startswith("usage: /skill draft"))

    def test_bad_attempt_count_prints_usage(self) -> None:
        self._run("smoke 0")
        self.assertTrue(self.lines[0].startswith("usage: /skill draft"))

    def test_api_executor_is_refused(self) -> None:
        self.state.backend_id = "anthropic"
        self._run("smoke")
        self.assertIn("local server model", self.lines[0])

    def test_missing_writer_setting_is_explained(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("SOPHON_SKILL_WRITER", None)
            self._run("smoke")
        self.assertIn("SOPHON_SKILL_WRITER", self.lines[0])

    def test_unknown_kind_is_reported_without_running(self) -> None:
        self._run("kind:nope")
        self.assertIn("unknown task kind", self.lines[0])

    def test_offered_draft_is_queued_for_review_under_the_project(self) -> None:
        draft = SkillDraft(name="write-two-file", description="d", text=_DRAFT)
        scratch = self.root / "scratch"
        scratch.mkdir()
        seen: dict = {}

        def runner(request, **kwargs):
            seen["tasks"] = [task.id for task in request.tasks]
            seen["writer"] = request.writer.label()
            return DraftOutcome(
                offered=True,
                reason="offer for Review: delta +1.000, verifier approved",
                draft=draft,
                scratch_dir=scratch,
                model_calls=[{"input_tokens": 10, "output_tokens": 3}],
            )

        queued: list = []

        def queue(state, proposal) -> str:
            queued.append(proposal)
            return "queued create of skill write-two-file. Accept or Decline in Review."

        self._run("smoke 2", runner=runner, queue=queue)
        self.assertEqual(
            seen, {"tasks": ["write-two"], "writer": "anthropic:writer-model"}
        )
        self.assertEqual(len(queued), 1)
        self.assertEqual(queued[0].name, "write-two-file")
        self.assertEqual(
            queued[0].path,
            self.root / ".sophon" / "skills" / "write-two-file" / "SKILL.md",
        )
        self.assertTrue(any("tokens in=10 out=3" in line for line in self.lines))
        self.assertTrue(any("queued create" in line for line in self.lines))

    def test_rejected_draft_is_reported_and_not_queued(self) -> None:
        def runner(request, **kwargs):
            return DraftOutcome(
                offered=False, reason="not offered: measured delta -0.500 is negative"
            )

        queued: list = []
        self._run(
            "smoke",
            runner=runner,
            queue=lambda state, proposal: queued.append(proposal) or "",
        )
        self.assertEqual(queued, [])
        self.assertTrue(any("is negative" in line for line in self.lines))

    def test_pipeline_error_is_shown_not_raised(self) -> None:
        def runner(request, **kwargs):
            raise RuntimeError("backend down")

        self._run("smoke", runner=runner)
        self.assertIn(
            "(skill draft failed: RuntimeError: backend down)", self.lines[-1]
        )


CLICK_AVAILABLE = importlib.util.find_spec("click") is not None


class HeadlessSkillDraftTests(unittest.TestCase):
    def test_headless_run_uses_the_pipeline_and_never_queues(self) -> None:
        from cli.skill_draft_commands import run_skill_draft_headless

        seen: dict = {}

        def runner(request, *, complete, events, emit, **kwargs):
            seen.update(
                tasks=[t.id for t in request.tasks],
                attempts=request.attempts,
                events=events,
            )
            return DraftOutcome(offered=False, reason="not offered: no gain (test)")

        with (
            tempfile.TemporaryDirectory() as tmp,
            mock.patch.dict(
                os.environ,
                {"SOPHON_AGENT_TASKS_DIR": "", "SOPHON_SKILL_WRITER": "anthropic:w"},
            ),
        ):
            tasks_dir = Path(tmp) / "tasks"
            tasks_dir.mkdir()
            _write_task(tasks_dir, "write-two", smoke=True)
            with mock.patch.dict(
                os.environ, {"SOPHON_AGENT_TASKS_DIR": str(tasks_dir)}
            ):
                lines: list[str] = []
                run_skill_draft_headless(
                    "smoke",
                    2,
                    "lmstudio",
                    "exec",
                    Path(tmp),
                    emit=lines.append,
                    runner=runner,
                )
        self.assertEqual(seen, {"tasks": ["write-two"], "attempts": 2, "events": None})
        self.assertTrue(any("no gain" in line for line in lines))

    @unittest.skipUnless(CLICK_AVAILABLE, "needs click (the cli extra)")
    def test_terminal_command_refuses_zero_attempts_and_needs_backend(self) -> None:
        from click.testing import CliRunner

        from cli.terminal import cli

        runner = CliRunner()
        result = runner.invoke(
            cli,
            [
                "skill-draft",
                "smoke",
                "--backend",
                "lmstudio",
                "--model",
                "m",
                "--attempts",
                "0",
            ],
        )
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("at least 1", result.output)
        missing = runner.invoke(cli, ["skill-draft", "smoke"])
        self.assertNotEqual(missing.exit_code, 0)
