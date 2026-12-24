from __future__ import annotations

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
