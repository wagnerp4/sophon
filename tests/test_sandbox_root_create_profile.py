"""root_create is strict unless a profile or the suite asks for allow, and allow is refused where it
cannot be kept safe. The eval replay runs the read task without the answer.txt fixture, through the
real workspace-write sandbox, and is skipped where that sandbox cannot start here.
"""

from __future__ import annotations

import dataclasses
import sys
import tempfile
import unittest
from pathlib import Path

_ROOT = Path(__file__).resolve().parents[1]
_SRC = _ROOT / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ChatCompletionResult, ToolCall
from eval.agent.attempt import AttemptSpec, run_attempt
from eval.agent.metrics import STOP_COMPLETED
from eval.agent.task import load_agent_tasks
from eval.agent.tools import build_harness, build_session
from harness.sandbox_profile import ProfileError, combine, parse_profile

TASKS_DIR = _ROOT / "data" / "agent_tasks"
READ_TASK_ID = "read-count-todos"
FIRST_ATTEMPT_CALLS = (
    ("shell_ls", {"path": "src"}),
    ("shell_read", {"path": "src/a.py"}),
    ("shell_read", {"path": "src/b.py"}),
    ("shell_read", {"path": "src/c.py"}),
    ("shell_exec", {"command": "echo 3 > answer.txt"}),
)


class RootCreateProfileTests(unittest.TestCase):
    def test_allow_is_the_default_and_is_not_explicit(self) -> None:
        profile = parse_profile("writer", {"workspace": "rw"})
        self.assertEqual(profile.root_create, "allow")
        self.assertFalse(profile.root_create_explicit)

    def test_strict_and_allow_are_explicit_when_named(self) -> None:
        strict = parse_profile("writer", {"workspace": "rw", "root_create": "strict"})
        self.assertEqual(
            (strict.root_create, strict.root_create_explicit), ("strict", True)
        )
        allow = parse_profile("writer", {"workspace": "rw", "root_create": "allow"})
        self.assertTrue(allow.root_create_explicit)

    def test_builtin_workspace_write_defaults_to_allow(self) -> None:
        from harness.sandbox_profile import BUILTINS

        self.assertEqual(BUILTINS["workspace-write"].root_create, "allow")
        self.assertFalse(BUILTINS["workspace-write"].root_create_explicit)

    def test_allow_is_accepted_for_auto_and_bwrap_on_a_writable_workspace(self) -> None:
        for backend in ("auto", "bwrap"):
            with self.subTest(backend=backend):
                profile = parse_profile(
                    "writer",
                    {"backend": backend, "workspace": "rw", "root_create": "allow"},
                )
                self.assertEqual(profile.root_create, "allow")

    def test_allow_is_refused_where_it_cannot_be_kept_safe(self) -> None:
        cases = {
            "landlock alone": {
                "backend": "landlock",
                "workspace": "rw",
                "root_create": "allow",
            },
            "read-only workspace": {"backend": "auto", "root_create": "allow"},
            "seatbelt": {
                "backend": "seatbelt",
                "workspace": "rw",
                "root_create": "allow",
            },
            "unknown value": {
                "backend": "auto",
                "workspace": "rw",
                "root_create": "maybe",
            },
        }
        for label, data in cases.items():
            with self.subTest(case=label), self.assertRaises(ProfileError):
                parse_profile("writer", data)

    def test_a_child_gets_allow_only_when_the_parent_allows_too(self) -> None:
        allow = parse_profile(
            "a", {"backend": "bwrap", "workspace": "rw", "root_create": "allow"}
        )
        strict = parse_profile(
            "s", {"backend": "bwrap", "workspace": "rw", "root_create": "strict"}
        )
        self.assertEqual(combine(allow, allow).root_create, "allow")
        self.assertEqual(combine(allow, strict).root_create, "strict")
        self.assertEqual(combine(strict, allow).root_create, "strict")

    def test_a_child_can_narrow_a_default_allow_parent_to_strict(self) -> None:
        parent = parse_profile("p", {"backend": "bwrap", "workspace": "rw"})
        child = parse_profile(
            "c", {"backend": "bwrap", "workspace": "rw", "root_create": "strict"}
        )
        narrowed = combine(parent, child)
        self.assertEqual(narrowed.root_create, "strict")
        self.assertEqual(combine(child, parent).root_create, "strict")
        self.assertEqual(combine(parent, parent).root_create, "allow")


class RootCreateSuiteTests(unittest.TestCase):
    def test_build_session_defaults_to_the_profile_allow(self) -> None:
        workdir = Path(tempfile.mkdtemp(prefix="sophon-root-suite-"))
        harness = build_harness(workdir, "workspace-write")
        session = build_session(harness, workdir, 10.0)
        self.assertTrue(session.sandbox_root_create)
        self.assertFalse(session.sandbox_root_create_explicit)

    def test_an_explicit_suite_strict_is_honoured_and_explicit(self) -> None:
        workdir = Path(tempfile.mkdtemp(prefix="sophon-root-suite-"))
        harness = build_harness(workdir, "workspace-write")
        session = build_session(
            harness, workdir, 10.0, root_create=False, root_create_explicit=True
        )
        self.assertFalse(session.sandbox_root_create)
        self.assertTrue(session.sandbox_root_create_explicit)


class ScriptedBackend:
    def __init__(self, steps: list[ChatCompletionResult]) -> None:
        self._steps = list(steps)

    def __call__(
        self, state: object, messages: list, tools: list | None
    ) -> ChatCompletionResult:
        return self._steps.pop(0)


def _replay_steps() -> list[ChatCompletionResult]:
    steps = [
        ChatCompletionResult(
            text="",
            tool_calls=[ToolCall(id=f"c{i}", name=name, arguments=args)],
            prompt_tokens=100,
            completion_tokens=10,
            finish_reason="tool_calls",
        )
        for i, (name, args) in enumerate(FIRST_ATTEMPT_CALLS)
    ]
    steps.append(
        ChatCompletionResult(
            text="3", prompt_tokens=120, completion_tokens=2, finish_reason="stop"
        )
    )
    return steps


class ReadTaskWithoutFixtureReplayTests(unittest.TestCase):
    """PR #97 gave the read task its answer.txt in the fixture. Here the fixture has none."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.scratch = Path(self._tmp.name)
        task = {item.id: item for item in load_agent_tasks(TASKS_DIR)}[READ_TASK_ID]
        fixture = {
            name: text for name, text in task.fixture.items() if name != "answer.txt"
        }
        self.task = dataclasses.replace(task, fixture=fixture)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def _run(self, root_create: str):
        spec = AttemptSpec(
            backend_id="lmstudio",
            model="fake-model",
            sandbox="workspace-write",
            root_create=root_create,
            completion_checks=0,
        )
        return run_attempt(
            self.task,
            spec,
            1,
            scratch_root=self.scratch,
            complete_turn=ScriptedBackend(_replay_steps()),
        ).record

    def test_allow_lets_the_replayed_first_attempt_write_its_answer(self) -> None:
        record = self._run("allow")
        if record.infra_error:
            self.skipTest(f"workspace-write sandbox unavailable here: {record.error}")
        self.assertTrue(record.passed, record.check_output)
        self.assertEqual(record.stop_reason, STOP_COMPLETED)

    def test_strict_replay_respects_the_host_sandbox(self) -> None:
        record = self._run("strict")
        if record.infra_error:
            self.skipTest(f"workspace-write sandbox unavailable here: {record.error}")
        if sys.platform == "darwin":
            # Seatbelt allows ordinary root entries regardless of the Landlock setting.
            self.assertTrue(record.passed, record.check_output)
            self.assertEqual(record.stop_reason, STOP_COMPLETED)
        else:
            self.assertFalse(record.passed)


if __name__ == "__main__":
    unittest.main()
