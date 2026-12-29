from __future__ import annotations

import json
import os
import shutil
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ChatCompletionResult, ToolCall
from cli.headless_run import RunSpec, run_headless
from cli.hook_wiring import (
    apply_prompt_hook,
    attach_hooks,
    stop_hook_block,
    with_post_tool_context,
)
from hooks.config import HookSpec
from hooks.engine import HookEngine


def _script(directory: Path, name: str, body: str) -> list[str]:
    path = directory / name
    path.write_text(textwrap.dedent(body), encoding="utf-8")
    return [sys.executable, str(path)]


def _spec(event: str, argv: list[str], *, matcher: str | None = None) -> HookSpec:
    return HookSpec(
        event=event,
        argv=tuple(argv),
        matcher=matcher,
        timeout_s=20.0,
        on_failure="allow",
        source="user",
        origin=f"test:{event}",
    )


class _State:
    """The attributes the hook wiring reads from a session state."""

    def __init__(self, engine: HookEngine | None) -> None:
        self.hooks = engine
        self.messages: list[dict[str, object]] = []


class EventWiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-hook-events-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def _engine(self, *specs: HookSpec) -> HookEngine:
        return HookEngine(specs, session_id="s", cwd=self.tmp)

    def test_post_tool_use_adds_context_after_the_result(self) -> None:
        note = _script(
            self.tmp,
            "note.py",
            "import json\nprint(json.dumps({'additionalContext': 'lint: 2 warnings'}))\n",
        )
        state = _State(self._engine(_spec("PostToolUse", note, matcher="shell_exec")))
        result = with_post_tool_context(
            state, "shell_exec", {"command": "ls"}, "exit 0\nfile.py"
        )
        self.assertEqual(result, "exit 0\nfile.py\n[hook] lint: 2 warnings")
        untouched = with_post_tool_context(state, "editor_propose_edit", {}, "ok")
        self.assertEqual(untouched, "ok")

    def test_post_tool_use_block_is_context_not_a_stop(self) -> None:
        refuse = _script(
            self.tmp,
            "refuse.py",
            "import sys\nsys.stderr.write('secret found')\nsys.exit(2)\n",
        )
        state = _State(self._engine(_spec("PostToolUse", refuse)))
        result = with_post_tool_context(state, "shell_exec", {}, "output")
        self.assertIn("output", result)
        self.assertIn("blocked this result: secret found", result)

    def test_no_engine_changes_nothing(self) -> None:
        state = _State(None)
        self.assertEqual(with_post_tool_context(state, "shell_exec", {}, "x"), "x")
        self.assertEqual(stop_hook_block(state, "done", active=False), "")
        self.assertEqual(
            apply_prompt_hook(state, [{"role": "user", "content": "hi"}]), ""
        )

    def test_user_prompt_submit_block_removes_the_prompt(self) -> None:
        refuse = _script(
            self.tmp,
            "no_secrets.py",
            "import sys\nsys.stderr.write('prompt has a key')\nsys.exit(2)\n",
        )
        state = _State(self._engine(_spec("UserPromptSubmit", refuse)))
        state.messages = [{"role": "user", "content": "my key is abc"}]
        reason = apply_prompt_hook(state, state.messages)
        self.assertEqual(reason, "prompt has a key")
        self.assertEqual(state.messages, [])
        self.assertTrue(state.turn_dropped)

    def test_user_prompt_submit_context_goes_on_the_prompt_once(self) -> None:
        note = _script(
            self.tmp,
            "ctx.py",
            "import json\nprint(json.dumps({'additionalContext': 'repo uses uv'}))\n",
        )
        state = _State(self._engine(_spec("UserPromptSubmit", note)))
        messages = [{"role": "user", "content": "fix the test"}]
        self.assertEqual(apply_prompt_hook(state, messages), "")
        self.assertEqual(messages[0]["content"], "fix the test\n\nrepo uses uv")
        # The same message is not checked twice, so a second generation does not add it again.
        self.assertEqual(apply_prompt_hook(state, messages), "")
        self.assertEqual(messages[0]["content"], "fix the test\n\nrepo uses uv")

    def test_stop_block_carries_the_reason_and_the_flag_is_passed(self) -> None:
        seen = self.tmp / "stop-input.json"
        check = _script(
            self.tmp,
            "stop.py",
            f"""
            import json, sys
            data = json.load(sys.stdin)
            open({str(seen)!r}, "w").write(json.dumps(data))
            if not data["stop_hook_active"]:
                print(json.dumps({{"decision": "block", "reason": "run the tests first"}}))
            """,
        )
        state = _State(self._engine(_spec("Stop", check)))
        self.assertEqual(
            stop_hook_block(state, "all done", active=False), "run the tests first"
        )
        payload = json.loads(seen.read_text(encoding="utf-8"))
        self.assertEqual(payload["hook_event_name"], "Stop")
        self.assertEqual(payload["last_assistant_message"], "all done")
        self.assertEqual(stop_hook_block(state, "tests ran", active=True), "")

    def test_session_start_context_reaches_the_first_prompt(self) -> None:
        from cli.hook_wiring import _start_session

        note = _script(
            self.tmp,
            "session.py",
            "import json\nprint(json.dumps({'additionalContext': 'branch: feat/x'}))\n",
        )
        engine = self._engine(_spec("SessionStart", note))
        _start_session(engine, None)
        state = _State(engine)
        messages = [{"role": "user", "content": "go"}]
        apply_prompt_hook(state, messages)
        self.assertEqual(messages[0]["content"], "go\n\nbranch: feat/x")
        self.assertEqual(engine.take_session_context(), [])

    def test_attach_hooks_runs_session_start_for_a_trusted_user_file(self) -> None:
        home = self.tmp / "home"
        (home / ".sophon").mkdir(parents=True)
        note = _script(
            self.tmp,
            "start.py",
            "import json\nprint(json.dumps({'additionalContext': 'hello'}))\n",
        )
        (home / ".sophon" / "hooks.yaml").write_text(
            "hooks:\n  SessionStart:\n    - command: " + json.dumps(note) + "\n",
            encoding="utf-8",
        )
        root = self.tmp / "repo"
        root.mkdir()
        with mock.patch.dict(os.environ, {"HOME": str(home)}):
            state = type("S", (), {"project_root": root})()
            engine = attach_hooks(state, root, events=None)
            messages = [{"role": "user", "content": "start"}]
            apply_prompt_hook(state, messages)
        self.assertIsNotNone(engine)
        self.assertEqual(messages[0]["content"], "start\n\nhello")


def _shell(command: str) -> ChatCompletionResult:
    call = ToolCall(id="c1", name="shell_exec", arguments={"command": command})
    return ChatCompletionResult(
        text="",
        tool_calls=[call],
        prompt_tokens=10,
        completion_tokens=5,
        finish_reason="tool_calls",
    )


def _say(text: str) -> ChatCompletionResult:
    return ChatCompletionResult(
        text=text, prompt_tokens=10, completion_tokens=5, finish_reason="stop"
    )


class RecordingBackend:
    """Scripted replies in order; records the messages each call saw."""

    def __init__(self, steps: list[ChatCompletionResult]) -> None:
        self._steps = list(steps)
        self.seen: list[list[dict]] = []

    def __call__(
        self, state: object, messages: list, tools: list | None
    ) -> ChatCompletionResult:
        self.seen.append([dict(m) for m in messages])
        return self._steps.pop(0) if self._steps else _say("done")


class HeadlessEventTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-hook-run-events-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        (self.home / ".sophon").mkdir(parents=True)
        self.workdir = self.tmp / "repo"
        self.workdir.mkdir()
        env = mock.patch.dict(
            os.environ, {"HOME": str(self.home), "SOPHON_EVENT_LOG": "0"}
        )
        env.start()
        self.addCleanup(env.stop)

    def _write_hooks(self, command_argv: str, event: str, matcher: str = "") -> None:
        row = (
            "    - "
            + (f"matcher: {matcher}\n      " if matcher else "")
            + f"command: {command_argv}\n"
        )
        text = f"hooks:\n  {event}:\n{row}"
        (self.home / ".sophon" / "hooks.yaml").write_text(text, encoding="utf-8")

    def _argv(self, body: str, name: str) -> str:
        path = self.tmp / name
        path.write_text(textwrap.dedent(body), encoding="utf-8")
        return json.dumps([sys.executable, str(path)])

    def _spec(self, **overrides: object) -> RunSpec:
        base: dict[str, object] = {
            "prompt": "do the task",
            "backend_id": "lmstudio",
            "model": "fake",
            "workdir": self.workdir,
            "max_rounds": 4,
            "max_new_tokens": 128,
            "temperature": 0.0,
            "top_p": 1.0,
            "sandbox": "full",
            "allow": ("shell_exec",),
            "timeout_s": 120.0,
            "command_timeout_s": 30.0,
            "completion_checks": 0,
        }
        base.update(overrides)
        return RunSpec(**base)  # type: ignore[arg-type]

    def test_stop_hook_continues_once_then_the_turn_ends(self) -> None:
        check = self._argv(
            """
            import json, sys
            data = json.load(sys.stdin)
            if not data["stop_hook_active"]:
                print(json.dumps({"decision": "block", "reason": "run the tests first"}))
            """,
            "stop_once.py",
        )
        self._write_hooks(check, "Stop")
        backend = RecordingBackend([_say("all done"), _say("tests ran, done")])
        report = run_headless(self._spec(), complete_turn=backend)
        self.assertEqual(report.status, "completed")
        self.assertEqual(report.final_message, "tests ran, done")
        self.assertEqual(len(backend.seen), 2)
        self.assertEqual(backend.seen[1][-1]["role"], "user")
        self.assertEqual(
            backend.seen[1][-1]["content"],
            "A hook stopped this reply: run the tests first",
        )
        self.assertEqual(report.rounds, 1)

    def test_a_stop_hook_that_never_relents_is_bounded_by_the_round_budget(
        self,
    ) -> None:
        always = self._argv(
            """
            import json
            print(json.dumps({"decision": "block", "reason": "again"}))
            """,
            "always.py",
        )
        self._write_hooks(always, "Stop")
        backend = RecordingBackend(
            [_say("a"), _say("b"), _say("c"), _say("d"), _say("e")]
        )
        report = run_headless(self._spec(max_rounds=2), complete_turn=backend)
        self.assertLessEqual(
            len(backend.seen), 4
        )  # the budget ends it: no endless continuation
        self.assertEqual(report.status, "max-rounds")

    def test_a_blocked_prompt_ends_the_run_with_the_reason(self) -> None:
        refuse = self._argv(
            """
            import sys
            sys.stderr.write("no tasks about prod")
            sys.exit(2)
            """,
            "refuse.py",
        )
        self._write_hooks(refuse, "UserPromptSubmit")
        backend = RecordingBackend([_say("should not be called")])
        report = run_headless(self._spec(), complete_turn=backend)
        self.assertEqual(backend.seen, [])
        self.assertEqual(report.status, "error")
        self.assertIn("prompt blocked by hook: no tasks about prod", report.error or "")

    def test_post_tool_use_context_reaches_the_next_model_call(self) -> None:
        note = self._argv(
            """
            import json
            print(json.dumps({"additionalContext": "exit code was checked"}))
            """,
            "post.py",
        )
        self._write_hooks(note, "PostToolUse", matcher="shell_exec")
        backend = RecordingBackend([_shell("echo hi"), _say("finished")])
        report = run_headless(self._spec(), complete_turn=backend)
        self.assertEqual(report.status, "completed")
        tool_rows = [m for m in backend.seen[1] if m.get("role") == "tool"]
        self.assertTrue(tool_rows)
        self.assertIn("[hook] exit code was checked", str(tool_rows[-1]["content"]))


if __name__ == "__main__":
    unittest.main()
