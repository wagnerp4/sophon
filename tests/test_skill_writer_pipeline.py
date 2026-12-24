from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from test_agent_eval_runner import _write_task

from backend.openai_compat import ChatCompletionResult, ToolCall
from eval.agent.attempt import AttemptSpec
from eval.agent.task import load_agent_tasks
from eval.skills.measure import ArmResult
from eval.skills.model_call import ModelRef, ModelReply
from eval.skills.pipeline import (
    DraftRequest,
    gain_over_baseline,
    models_from_env,
    run_draft,
)

_MARKER = "SKILL-MARKER-WRITE-TWO"
_DRAFT = (
    "---\n"
    "name: write-two-file\n"
    "description: Use when a task asks for a file to hold a word. Writes it with echo.\n"
    "---\n\n"
    f"# Write a word\n\n{_MARKER}: run echo two > a.txt.\n"
)


class _Sink:
    def __init__(self) -> None:
        self.events: list[tuple[str, dict]] = []

    def emit(self, event_type: str, *, data: dict | None = None) -> None:
        self.events.append((event_type, data or {}))

    def types(self) -> list[str]:
        return [name for name, _ in self.events]


def _executor(skill_helps: bool = True, skill_hurts: bool = False):
    """Scripted executor: right answer only with the skill (or only without it, when hurting)."""

    def turn(state: object, messages: list, tools: list | None) -> ChatCompletionResult:
        if any(message.get("role") == "tool" for message in messages):
            return ChatCompletionResult(
                text="done", prompt_tokens=10, completion_tokens=2
            )
        has_skill = _MARKER in str(messages[0]["content"])
        right = has_skill if not skill_hurts else not has_skill
        word = "two" if (right and skill_helps) or (skill_hurts and right) else "one"
        call = ToolCall(
            id="k", name="shell_exec", arguments={"command": f"echo {word} > a.txt"}
        )
        return ChatCompletionResult(
            text="", tool_calls=[call], prompt_tokens=30, completion_tokens=5
        )

    return turn


class PipelineTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.root = Path(self._tmp.name)
        self.tasks_dir = self.root / "tasks"
        self.tasks_dir.mkdir()
        _write_task(self.tasks_dir, "write-two", smoke=True)
        self.calls: dict[str, list] = {"skill-writer": [], "skill-verifier": []}

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _request(self) -> DraftRequest:
        return DraftRequest(
            tasks=load_agent_tasks(self.tasks_dir),
            executor=AttemptSpec(backend_id="lmstudio", model="exec", sandbox="full"),
            writer=ModelRef("anthropic", "writer-model"),
            verifier=ModelRef("anthropic", "verifier-model"),
            attempts=2,
            project_root=self.root,
            tasks_dir=self.tasks_dir,
            out_root=self.root / "out",
            scratch_root=self.root / "scratch",
        )

    def _models(self, draft: str, verdict: str):
        def complete(ref: ModelRef, messages: list, purpose: str) -> ModelReply:
            self.calls.setdefault(purpose, []).append((ref, messages))
            if purpose == "skill-writer":
                return ModelReply(f"```markdown\n{draft}```", 900, 300, False)
            return ModelReply(verdict, 400, 40, False)

        return complete

    def test_offered_when_delta_is_positive_and_verifier_approves(self) -> None:
        sink = _Sink()
        outcome = run_draft(
            self._request(),
            complete=self._models(
                _DRAFT, '{"verdict": "approve", "reason": "fits the task"}'
            ),
            executor_turn=_executor(),
            events=sink,
        )
        self.assertTrue(outcome.offered, outcome.reason)
        self.assertEqual(outcome.measurement.delta, 1.0)
        self.assertEqual(outcome.verdict.reason, "fits the task")
        self.assertTrue(outcome.scratch_dir and outcome.scratch_dir.is_dir())
        self.assertEqual(
            (outcome.scratch_dir / "SKILL.md").read_text(encoding="utf-8"), _DRAFT
        )
        record = json.loads(
            (outcome.scratch_dir / "draft.json").read_text(encoding="utf-8")
        )
        self.assertEqual(record["delta"], 1.0)
        self.assertEqual(record["writer"], "anthropic:writer-model")
        self.assertEqual(record["without"]["passes"], 0)
        self.assertEqual(record["with"]["passes"], 2)
        self.assertEqual(
            sink.types(),
            [
                "skill.draft.start",
                "skill.measure",
                "skill.model",
                "skill.measure",
                "skill.model",
                "skill.verify",
                "skill.draft.end",
            ],
        )

    def test_writer_and_verifier_each_got_one_fresh_conversation(self) -> None:
        run_draft(
            self._request(),
            complete=self._models(_DRAFT, '{"verdict": "approve", "reason": "ok"}'),
            executor_turn=_executor(),
        )
        self.assertEqual(len(self.calls["skill-writer"]), 1)
        self.assertEqual(len(self.calls["skill-verifier"]), 1)
        verifier_text = str(self.calls["skill-verifier"][0][1][1]["content"])
        self.assertIn("Measured results", verifier_text)
        self.assertNotIn("Write the SKILL.md now", verifier_text)

    def test_rejected_draft_is_kept_in_scratch_but_not_offered(self) -> None:
        outcome = run_draft(
            self._request(),
            complete=self._models(
                _DRAFT, '{"verdict": "reject", "reason": "claims too much"}'
            ),
            executor_turn=_executor(),
        )
        self.assertFalse(outcome.offered)
        self.assertIn("verifier rejected (claims too much)", outcome.reason)
        self.assertTrue((outcome.scratch_dir / "SKILL.md").is_file())

    def test_negative_delta_is_not_offered_even_when_approved(self) -> None:
        outcome = run_draft(
            self._request(),
            complete=self._models(_DRAFT, '{"verdict": "approve", "reason": "ok"}'),
            executor_turn=_executor(skill_hurts=True),
        )
        self.assertFalse(outcome.offered)
        self.assertLess(outcome.measurement.delta, 0)
        self.assertIn("negative", outcome.reason)

    def test_invalid_draft_stops_before_the_skill_arm(self) -> None:
        sink = _Sink()
        outcome = run_draft(
            self._request(),
            complete=self._models(
                "no frontmatter here", '{"verdict": "approve", "reason": "x"}'
            ),
            executor_turn=_executor(),
            events=sink,
        )
        self.assertFalse(outcome.offered)
        self.assertIsNone(outcome.draft)
        self.assertIsNone(outcome.scratch_dir)
        arms = [data["arm"] for name, data in sink.events if name == "skill.measure"]
        self.assertEqual(arms, ["without"])
        self.assertNotIn("skill.verify", sink.types())

    def test_verifier_defaults_to_the_writer_model(self) -> None:
        writer, verifier = models_from_env(
            {"SOPHON_SKILL_WRITER": "anthropic:claude-sonnet-5-6"}
        )
        self.assertEqual(writer, verifier)
        self.assertEqual(writer.model, "claude-sonnet-5-6")

    def test_verifier_env_overrides_and_unset_writer_means_no_models(self) -> None:
        writer, verifier = models_from_env(
            {"SOPHON_SKILL_WRITER": "anthropic:w", "SOPHON_SKILL_VERIFIER": "openai:v"}
        )
        self.assertEqual(
            (writer.backend_id, verifier.backend_id), ("anthropic", "openai")
        )
        self.assertEqual(models_from_env({}), (None, None))


def _arm(passes: int, tokens: int) -> ArmResult:
    return ArmResult(
        label="x",
        passes=passes,
        attempts=5,
        pass_rate=passes / 5,
        tokens=tokens,
        wall_s=1.0,
        skill_sha256=None,
        task_passes={},
        failed_runs=[],
        run_dir=Path("/unused"),
    )


class GainRuleTests(unittest.TestCase):
    def test_strictly_more_passes_is_a_gain(self) -> None:
        self.assertTrue(gain_over_baseline(_arm(2, 900), _arm(3, 5000)))

    def test_equal_passes_need_fewer_tokens(self) -> None:
        self.assertTrue(gain_over_baseline(_arm(3, 900), _arm(3, 500)))
        self.assertFalse(gain_over_baseline(_arm(3, 900), _arm(3, 900)))
        self.assertFalse(gain_over_baseline(_arm(3, 900), _arm(3, 1200)))

    def test_fewer_passes_is_never_a_gain(self) -> None:
        self.assertFalse(gain_over_baseline(_arm(3, 900), _arm(2, 10)))
