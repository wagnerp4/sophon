"""The inline view end to end: real engine events from a scripted headless run, drawn with a
fake terminal, and the approval prompt answered by a scripted person. No model is run."""

from __future__ import annotations

import io
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ChatCompletionResult, ToolCall
from cli.headless_run import RunSpec, run_headless
from cli.inline_view import InlineView, stdio_view
from harness.approval import (
    DECISION_DENY,
    DECISION_ONCE,
    DECISION_PERSIST,
    RISK_HIGH,
    RISK_UNDOABLE,
    PermissionRequest,
)

_SGR = re.compile(r"\x1b\[[0-9;]*m")
_CURSOR = re.compile(r"\x1b\[[0-9;]*[AJ]")


class FakeTty(io.StringIO):
    """A stream that reports a terminal, with a chosen encoding."""

    def __init__(self, *, tty: bool = True, encoding: str = "utf-8") -> None:
        super().__init__()
        self._tty = tty
        self._encoding = encoding

    @property
    def encoding(self) -> str:  # type: ignore[override]
        return self._encoding

    def isatty(self) -> bool:
        return self._tty


def _shell(command: str) -> ChatCompletionResult:
    call = ToolCall(id="c1", name="shell_exec", arguments={"command": command})
    return ChatCompletionResult(
        text="",
        tool_calls=[call],
        prompt_tokens=100,
        completion_tokens=10,
        finish_reason="tool_calls",
    )


def _say(text: str) -> ChatCompletionResult:
    return ChatCompletionResult(
        text=text, prompt_tokens=120, completion_tokens=5, finish_reason="stop"
    )


class ScriptedBackend:
    def __init__(self, steps: list[ChatCompletionResult]) -> None:
        self._steps = list(steps)

    def __call__(
        self, state: object, messages: list, tools: list | None
    ) -> ChatCompletionResult:
        return self._steps.pop(0) if self._steps else _say("nothing more to do")


def _clock(*values: float):
    seq = list(values)

    def tick() -> float:
        return seq.pop(0) if len(seq) > 1 else seq[0]

    return tick


class InlineViewRunTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-inline-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.workdir = self.tmp / "project"
        self.workdir.mkdir()
        patch = mock.patch.dict(os.environ, {"SOPHON_EVENT_LOG": "0"})
        patch.start()
        self.addCleanup(patch.stop)

    def _spec(self, **overrides: object) -> RunSpec:
        base: dict[str, object] = {
            "prompt": "make it so",
            "backend_id": "lmstudio",
            "model": "fake-model",
            "workdir": self.workdir,
            "max_rounds": 4,
            "max_new_tokens": 256,
            "temperature": 0.0,
            "top_p": 1.0,
            "sandbox": "full",
            "allow": (),
            "timeout_s": 120.0,
            "command_timeout_s": 30.0,
            "completion_checks": 0,
        }
        base.update(overrides)
        return RunSpec(**base)  # type: ignore[arg-type]

    def _view(self, out: FakeTty, **overrides: object) -> InlineView:
        options: dict[str, object] = {
            "env": {"NO_COLOR": "1"},
            "ansi": False,
            "prompt_tty": False,
            "encoding": "utf-8",
            "branch_of": lambda _root: "feat/task-write-file",
        }
        options.update(overrides)
        return InlineView(out, **options)  # type: ignore[arg-type]

    def test_a_full_run_is_drawn_from_the_engine_events(self) -> None:
        out = FakeTty(tty=False)
        backend = ScriptedBackend([_shell("echo hi > out.txt"), _say("wrote out.txt")])
        with self._view(out) as view:
            report = run_headless(
                self._spec(allow=("shell_exec",)), complete_turn=backend
            )
        self.assertEqual(report.status, "completed")
        text = out.getvalue()
        lines = text.splitlines()
        self.assertTrue(lines[0].startswith("sophon "), lines[0])
        self.assertIn("feat/task-write-file", lines[0])
        self.assertIn("✓ run      echo hi > out.txt", text)
        self.assertNotIn("\x1b", text)
        status = [
            i for i, line in enumerate(lines) if line.lstrip().startswith("✓ done")
        ]
        self.assertEqual(len(status), 1)
        self.assertIn("the model gave a final answer", lines[status[0]])
        self.assertTrue(lines[status[0] + 1].startswith("    └ 0 files changed"), lines)
        self.assertEqual(
            sum(1 for line in lines if line.lstrip().startswith("✓ done")), 1
        )
        self.assertIsNotNone(view.model)

    def test_a_refused_call_reads_as_refused_and_the_run_ends_once(self) -> None:
        out = FakeTty(tty=False)
        backend = ScriptedBackend([_shell("echo hi > out.txt"), _say("gave up")])
        with self._view(out):
            report = run_headless(self._spec(), complete_turn=backend)
        self.assertEqual(report.permission_denials, 1)
        text = out.getvalue()
        self.assertIn("! refused", text)
        self.assertNotIn("✗ failed", text)
        status_lines = [
            line
            for line in text.splitlines()
            if line.lstrip().startswith(("✓ done", "✗ error", "~ unverified"))
        ]
        self.assertEqual(len(status_lines), 1, text)

    def test_colour_and_live_redraws_appear_only_on_a_colour_terminal(self) -> None:
        out = FakeTty(tty=True)
        backend = ScriptedBackend([_shell("true"), _say("ok")])
        with self._view(out, env={"TERM": "xterm-256color"}, ansi=True):
            run_headless(self._spec(allow=("shell_exec",)), complete_turn=backend)
        self.assertRegex(out.getvalue(), r"\x1b\[38;5;\d+m")

    def test_no_colour_on_a_terminal_still_has_no_colour_codes(self) -> None:
        out = FakeTty(tty=True)
        with self._view(
            out, env={"NO_COLOR": "1", "TERM": "xterm-256color"}, ansi=True
        ):
            run_headless(
                self._spec(allow=("shell_exec",)),
                complete_turn=ScriptedBackend([_shell("true"), _say("ok")]),
            )
        self.assertIsNone(_SGR.search(out.getvalue()))

    def test_an_ascii_terminal_gets_ascii_glyphs(self) -> None:
        out = FakeTty(tty=False, encoding="cp1252")
        with self._view(out, encoding="cp1252"):
            run_headless(
                self._spec(allow=("shell_exec",)),
                complete_turn=ScriptedBackend([_shell("true"), _say("ok")]),
            )
        text = out.getvalue()
        self.assertIn("+ done", text)
        self.assertNotIn("✓", text)
        self.assertNotIn("●", text)


class InlineViewPermissionTests(unittest.TestCase):
    def _request(self, risk: str, persist: bool) -> PermissionRequest:
        return PermissionRequest(
            tool="shell_exec",
            summary="git commit -m test",
            persist_rules=["git commit"] if persist else [],
            risk=risk,
        )

    def _view(
        self, answers: list[str], *, clock=None, tty: bool = True
    ) -> tuple[InlineView, FakeTty, list[str]]:
        out = FakeTty(tty=tty)
        asked: list[str] = []

        def ask(prompt: str) -> str:
            asked.append(prompt)
            if not answers:
                raise EOFError
            return answers.pop(0)

        view = InlineView(
            out,
            env={"NO_COLOR": "1"},
            ansi=False,
            prompt_tty=tty,
            encoding="utf-8",
            ask=ask,
            clock=clock or _clock(0.0, 5.0, 5.0, 6.0, 7.0),
            branch_of=lambda _r: None,
        )
        return view, out, asked

    def test_the_higher_risk_level_offers_once_and_no_always_allow(self) -> None:
        view, _out, asked = self._view(["2", "1"])
        self.assertEqual(
            view.answer_permission(self._request(RISK_HIGH, persist=False)),
            DECISION_ONCE,
        )
        self.assertEqual(asked, ["permission [1/3/e]: ", "permission [1/3/e]: "])

    def test_always_allow_is_taken_only_where_it_is_offered(self) -> None:
        view, _out, _asked = self._view(["2"])
        self.assertEqual(
            view.answer_permission(self._request(RISK_UNDOABLE, persist=True)),
            DECISION_PERSIST,
        )

    def test_a_command_too_long_to_show_can_only_be_declined(self) -> None:
        request = PermissionRequest(
            tool="shell_exec",
            summary="echo " + "a" * 20_000 + "; rm -rf x",
            persist_rules=["shell_exec(x)"],
            risk=RISK_UNDOABLE,
        )
        view, out, asked = self._view(["1", "2", "3"])
        self.assertEqual(view.answer_permission(request), DECISION_DENY)
        self.assertEqual(asked, ["permission [3]: "] * 3)
        self.assertIn("it can only be declined", out.getvalue())

    def test_a_key_pressed_as_the_prompt_opens_is_ignored(self) -> None:
        view, _out, _asked = self._view(["1", "3"], clock=_clock(0.0, 0.1, 2.0))
        self.assertEqual(
            view.answer_permission(self._request(RISK_HIGH, persist=False)),
            DECISION_DENY,
        )

    def test_e_declines_and_says_editing_is_not_there_yet(self) -> None:
        view, out, _asked = self._view(["e"])
        self.assertEqual(
            view.answer_permission(self._request(RISK_HIGH, persist=False)),
            DECISION_DENY,
        )
        self.assertIn(
            "(edit is not in the terminal view yet: declined)", out.getvalue()
        )

    def test_without_a_terminal_the_call_is_denied_and_nobody_is_asked(self) -> None:
        view, _out, asked = self._view(["1"], tty=False)
        self.assertEqual(
            view.answer_permission(self._request(RISK_HIGH, persist=False)),
            DECISION_DENY,
        )
        self.assertEqual(asked, [])

    def test_end_of_input_denies(self) -> None:
        view, _out, _asked = self._view([])
        self.assertEqual(
            view.answer_permission(self._request(RISK_HIGH, persist=False)),
            DECISION_DENY,
        )

    def test_the_io_routes_text_and_replies_to_the_terminal(self) -> None:
        view, out, _asked = self._view([])
        io_ = view.io()
        io_.emit("(hello)")
        io_.on_assistant("a reply that is long enough to need a wrap " * 3)
        text = out.getvalue()
        self.assertIn("(hello)\n", text)
        self.assertTrue(all(len(line) <= 79 for line in text.splitlines()), text)


class StdioViewTests(unittest.TestCase):
    def test_a_pipe_gets_no_escape_codes_and_no_prompt_terminal(self) -> None:
        out = FakeTty(tty=False)
        view = stdio_view(
            out=out, inp=FakeTty(tty=False), env={"TERM": "xterm-256color"}
        )
        self.assertFalse(view.renderer.live)
        self.assertFalse(view._prompt_tty)

    def test_utf8_terminal_gets_unicode_glyphs(self) -> None:
        view = stdio_view(
            out=FakeTty(tty=False, encoding="utf-8"), inp=FakeTty(tty=False), env={}
        )
        self.assertTrue(view.model.unicode)


if __name__ == "__main__":
    unittest.main()
