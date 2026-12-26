"""The inline view's line model: engine events in, display lines out. No terminal, no model."""

from __future__ import annotations

import datetime as dt
import sys
import unittest
from pathlib import Path
from typing import Any

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.inline_lines import format_count, format_elapsed
from cli.inline_model import InlineModel

_T0 = dt.datetime(2026, 12, 24, 10, 0, 0, tzinfo=dt.UTC)


def _ev(
    kind: str,
    at: float = 0.0,
    span: str = "",
    parent: str = "",
    **data: Any,
) -> dict[str, Any]:
    ts = (_T0 + dt.timedelta(seconds=at)).isoformat(timespec="milliseconds")
    return {
        "schema": 3,
        "seq": 0,
        "ts": ts,
        "session_id": "s",
        "type": kind,
        "span_id": span,
        "parent_span_id": parent,
        "data": data,
    }


def _config(**overrides: Any) -> dict[str, Any]:
    config = {
        "backend": "lmstudio",
        "model": "nemotron-4b",
        "sandbox_mode": "workspace-write",
        "tool_max_rounds": 30,
    }
    config.update(overrides)
    return _ev(
        "session.start",
        span="run",
        config=config,
        project_root="/home/me/projects/sophon",
        cwd="/home/me/projects/sophon",
    )


def _feed(model: InlineModel, *records: dict[str, Any]) -> list:
    out: list = []
    for record in records:
        out.extend(model.apply(record))
    return out


def _start(at: float, span: str, name: str, **args: Any) -> dict[str, Any]:
    return _ev(
        "tool.start", at, span=span, parent="turn", name=name, api=name, arguments=args
    )


def _call(
    at: float,
    span: str,
    name: str,
    status: str,
    text: str = "",
    latency: float = 0.2,
    **args: Any,
) -> dict[str, Any]:
    return _ev(
        "tool.call",
        at,
        span=span,
        parent="turn",
        name=name,
        api=name,
        arguments=args,
        result={"text": text, "truncated": False, "chars": len(text)},
        status=status,
        ok=status == "done",
        latency_s=latency,
    )


def _turn_end(at: float, outcome: str = "ok") -> dict[str, Any]:
    return _ev(
        "turn.end", at, span="turn", parent="run", outcome=outcome, elapsed_s=1.0
    )


class ToolStateTests(unittest.TestCase):
    def test_a_read_call_is_running_then_done_with_its_latency(self) -> None:
        model = InlineModel()
        _feed(model, _config(), _ev("turn.start", span="turn", parent="run"))
        _feed(model, _start(0.0, "t1", "read_file", path="src/eval/agent/tools.py"))
        live = model.live(now=_T0.timestamp() + 2.0)
        self.assertEqual(len(live), 1)
        self.assertEqual(
            (live[0].glyph, live[0].word, live[0].text),
            ("running", "read", "src/eval/agent/tools.py"),
        )
        self.assertEqual(live[0].meta, "2.0s")
        self.assertTrue(live[0].live)

        final = _feed(
            model,
            _call(
                0.2,
                "t1",
                "read_file",
                "done",
                "def f():\n",
                latency=0.2,
                path="src/eval/agent/tools.py",
            ),
        )
        self.assertEqual(len(final), 1)
        self.assertEqual((final[0].glyph, final[0].word), ("done", "read"))
        self.assertEqual(final[0].meta, "0.2s")
        self.assertEqual(model.live(now=_T0.timestamp() + 3.0), ())

    def test_a_refused_call_says_so_and_shows_the_refusal(self) -> None:
        model = InlineModel()
        _feed(model, _config(), _ev("turn.start", span="turn", parent="run"))
        _feed(model, _start(0.0, "t1", "shell_exec", command="touch notes.txt"))
        refusal = (
            "error: shell_exec was refused by the sandbox 1 times on notes.txt, so it was not run "
            "again. sandbox: new files in the project root are off (root_create: strict). "
            "Write into an existing folder, or overwrite an existing file."
        )
        (line,) = _feed(
            model,
            _call(
                0.1, "t1", "shell_exec", "refused", refusal, command="touch notes.txt"
            ),
        )
        self.assertEqual((line.glyph, line.word), ("refused", "refused"))
        self.assertEqual(line.text, "touch notes.txt")
        self.assertEqual(line.tone, "attention")
        self.assertEqual(
            line.details,
            (
                "sandbox: new files in the project root are off (root_create: strict).",
                "Write into an existing folder, or overwrite an existing file.",
            ),
        )

    def test_a_failed_run_differs_from_a_refused_one_by_glyph_and_word(self) -> None:
        model = InlineModel()
        _feed(model, _config(), _ev("turn.start", span="turn", parent="run"))
        _feed(model, _start(0.0, "t1", "shell_exec", command="uv run pytest -q"))
        output = "FAILED test_symlink_escape - AssertionError\nexit code 1"
        (line,) = _feed(
            model,
            _call(
                12.4,
                "t1",
                "shell_exec",
                "failed",
                output,
                latency=12.4,
                command="uv run pytest -q",
            ),
        )
        self.assertEqual((line.glyph, line.word), ("failed", "failed"))
        self.assertEqual(line.meta, "12.4s")
        self.assertEqual(line.tail, "exit 1")
        self.assertEqual(line.details, ("FAILED test_symlink_escape - AssertionError",))

    def test_a_guard_stop_has_no_start_and_still_gets_one_line(self) -> None:
        model = InlineModel()
        _feed(model, _config(), _ev("turn.start", span="turn", parent="run"))
        _feed(model, _ev("model.response", 0.0, span="m1", parent="turn", tool_calls=1))
        (line,) = _feed(
            model,
            _call(
                0.1, "g1", "shell_exec", "refused", "error: repeated call", command="ls"
            ),
        )
        self.assertEqual(line.word, "refused")
        self.assertEqual(model.live(now=_T0.timestamp()), ())

    def test_write_file_done_counts_a_changed_file_and_its_lines(self) -> None:
        model = InlineModel()
        _feed(model, _config(), _ev("turn.start", span="turn", parent="run"))
        _feed(
            model,
            _start(
                0.0,
                "w1",
                "write_file",
                path="tests/test_write_policy.py",
                content="a\nb\nc\n",
            ),
        )
        (line,) = _feed(
            model,
            _call(
                0.3,
                "w1",
                "write_file",
                "done",
                "wrote 6 bytes",
                path="tests/test_write_policy.py",
            ),
        )
        self.assertEqual(
            (line.glyph, line.word, line.text),
            ("done", "wrote", "tests/test_write_policy.py"),
        )
        self.assertEqual(line.meta, "+3 lines")


class QueuedAndThinkingTests(unittest.TestCase):
    def test_model_calls_show_queued_tools_then_thinking_with_the_round(self) -> None:
        model = InlineModel()
        _feed(model, _config(), _ev("turn.start", span="turn", parent="run"))
        _feed(
            model, _ev("model.request", 0.0, span="m1", parent="turn", purpose="chat")
        )
        live = model.live(now=_T0.timestamp() + 65.0)
        self.assertEqual([line.word for line in live], ["thinking"])
        self.assertEqual(live[0].text, "round 1 of 30 · 01:05 · ctrl+c to stop")

        _feed(model, _ev("model.response", 1.0, span="m1", parent="turn", tool_calls=2))
        self.assertEqual(
            [line.glyph for line in model.live(now=_T0.timestamp() + 1.0)],
            ["queued", "queued"],
        )

        _feed(model, _start(1.0, "t1", "read_file", path="a.py"))
        self.assertEqual(
            [line.glyph for line in model.live(now=_T0.timestamp() + 1.5)],
            ["queued", "running"],
        )


class ApprovalTests(unittest.TestCase):
    def _request(self, **overrides: Any) -> dict[str, Any]:
        data: dict[str, Any] = {
            "request_id": "apr_0123456789ab",
            "tool": "shell_exec",
            "summary": 'git commit -m "test: symlink escape for write_file"',
            "reason": "shell_exec",
            "risk": "leaves-sandbox-or-irreversible",
            "in_project": True,
            "undo": "",
            "persist_offered": False,
        }
        data.update(overrides)
        return _ev("approval.request", 0.0, span="a1", parent="t1", **data)

    def test_the_lower_risk_level_offers_always_allow_and_says_it_stays_in_the_project(
        self,
    ) -> None:
        model = InlineModel()
        (line,) = _feed(
            model,
            self._request(
                tool="editor_propose_edit",
                summary="src/x.py",
                reason="ask rule",
                risk="in-project-undoable",
                undo="reject in the editor review tab",
                persist_offered=True,
            ),
        )
        self.assertEqual(
            (line.glyph, line.word, line.tone), ("ask", "allow", "attention")
        )
        self.assertTrue(
            line.details[0].startswith("asks before this · stays in the project")
        )
        self.assertIn("undo: reject in the editor review tab", line.details[0])
        self.assertEqual(
            line.details[1],
            "[1] once   [2] always this exact command   [3] no   [e] edit",
        )

    def test_the_higher_risk_level_has_no_always_allow_and_says_it_cannot_be_undone(
        self,
    ) -> None:
        model = InlineModel()
        (line,) = _feed(model, self._request())
        self.assertIn("leaves the sandbox · cannot be undone", line.details[0])
        self.assertEqual(line.details[1], "[1] once   [3] no   [e] edit")
        self.assertNotIn("[2]", line.details[1])

    def test_decisions_are_lines_of_their_own(self) -> None:
        model = InlineModel()
        once = _feed(
            model,
            _ev(
                "approval.decision",
                1.0,
                span="a1",
                parent="t1",
                request_id="x",
                decision="once",
                source="ui",
            ),
        )
        self.assertEqual(
            (once[0].glyph, once[0].word, once[0].text), ("allowed", "allowed", "once")
        )
        timed = _feed(
            model,
            _ev(
                "approval.decision",
                1.0,
                span="a1",
                parent="t1",
                request_id="x",
                decision="timeout",
                source="timeout",
            ),
        )
        self.assertEqual(
            (timed[0].word, timed[0].text), ("declined", "no answer in time")
        )
        no = _feed(
            model,
            _ev(
                "approval.decision",
                1.0,
                span="a1",
                parent="t1",
                request_id="x",
                decision="deny",
                source="ui",
            ),
        )
        self.assertEqual(no[0].word, "declined")


class RunEndTests(unittest.TestCase):
    def _end(self, status: str, **data: Any) -> list:
        model = InlineModel()
        _feed(model, _config(), _ev("turn.start", span="turn", parent="run"))
        _feed(
            model,
            _call(0.1, "w1", "write_file", "done", "ok", path="a.txt", content="x\n"),
        )
        _feed(
            model,
            _ev(
                "turn.usage",
                1.0,
                span="turn",
                parent="turn",
                prompt_tokens=12000,
                completion_tokens=1200,
                elapsed_s=12.4,
            ),
        )
        _feed(
            model,
            _ev(
                "run.end",
                1.0,
                span="run-turn",
                parent="turn",
                status=status,
                rounds=30,
                tool_calls=3,
                error=None,
                **data,
            ),
        )
        return _feed(model, _turn_end(2.0))

    def test_every_status_ends_the_run_with_exactly_one_line(self) -> None:
        cases = {
            "completed": ("done", "end_done", "the model gave a final answer"),
            "unverified": (
                "unverified",
                "end_unverified",
                "no check confirmed the result",
            ),
            "truncated": (
                "truncated",
                "end_truncated",
                "the reply hit the token limit",
            ),
            "timeout": ("timeout", "end_timeout", "the time budget ran out"),
            "max-rounds": (
                "max rounds",
                "end_max_rounds",
                "the tool round limit was reached (30 of 30)",
            ),
            "cancelled": ("stopped", "end_stopped", "stopped by you"),
            "error": ("error", "end_error", "the run failed"),
            "overflow": ("error", "end_error", "the context window was full"),
            "malformed-call": ("error", "end_error", "a tool call did not parse"),
        }
        for status, (word, glyph, reason) in cases.items():
            with self.subTest(status=status):
                lines = self._end(status)
                ends = [line for line in lines if line.glyph.startswith("end_")]
                self.assertEqual(len(ends), 1)
                self.assertEqual(
                    (ends[0].word, ends[0].glyph, ends[0].text), (word, glyph, reason)
                )
                self.assertEqual(ends[0].tail, "1 file changed · 12.4s · 13.2k tokens")

    def test_done_is_the_only_status_in_the_done_tone(self) -> None:
        done = self._end("completed")[-1]
        other = self._end("truncated")[-1]
        self.assertEqual(done.tone, "done")
        self.assertEqual(other.tone, "attention")

    def test_a_run_error_gives_its_first_line_as_the_reason(self) -> None:
        model = InlineModel()
        _feed(model, _config(), _ev("turn.start", span="turn", parent="run"))
        _feed(
            model,
            _ev(
                "run.end",
                1.0,
                span="r",
                parent="turn",
                status="error",
                rounds=0,
                tool_calls=0,
                error="backend down\nmore",
            ),
        )
        (line,) = _feed(model, _turn_end(1.5))
        self.assertEqual((line.word, line.text), ("error", "backend down"))

    def test_a_turn_stopped_before_run_end_is_stopped_not_missing(self) -> None:
        model = InlineModel()
        _feed(model, _config(), _ev("turn.start", span="turn", parent="run"))
        (line,) = _feed(model, _turn_end(3.0, outcome="cancelled"))
        self.assertEqual((line.word, line.glyph), ("stopped", "end_stopped"))

    def test_a_turn_with_no_status_at_all_reads_as_an_error_when_the_session_ends(
        self,
    ) -> None:
        model = InlineModel()
        _feed(model, _config(), _ev("turn.start", span="turn", parent="run"))
        # The turn ended with an error and no run.end: a headless run writes run.end after it.
        self.assertEqual(_feed(model, _turn_end(3.0, outcome="error:RuntimeError")), [])
        (line,) = _feed(model, _ev("session.end", 4.0, span="run", data={"turns": 1}))
        self.assertEqual((line.word, line.text), ("error", "error:RuntimeError"))

    def test_a_headless_run_end_after_its_turn_still_gets_one_status_line(self) -> None:
        model = InlineModel()
        _feed(model, _config(), _ev("turn.start", span="turn", parent="run"))
        self.assertEqual(_feed(model, _turn_end(2.0)), [])
        (line,) = _feed(
            model,
            _ev(
                "run.end",
                2.1,
                span="run",
                parent="run",
                status="max-rounds",
                rounds=4,
                tool_calls=2,
                error=None,
            ),
        )
        self.assertEqual((line.word, line.glyph), ("max rounds", "end_max_rounds"))
        self.assertEqual(_feed(model, _ev("session.end", 2.2, span="run")), [])

    def test_run_end_is_held_until_the_turn_closes(self) -> None:
        model = InlineModel()
        _feed(model, _config(), _ev("turn.start", span="turn", parent="run"))
        self.assertEqual(
            _feed(
                model,
                _ev(
                    "run.end",
                    1.0,
                    span="r",
                    parent="turn",
                    status="completed",
                    rounds=1,
                    tool_calls=0,
                    error=None,
                ),
            ),
            [],
        )


class HeaderTests(unittest.TestCase):
    def test_the_header_names_the_place_the_model_and_the_context(self) -> None:
        model = InlineModel()
        _feed(
            model,
            _config(),
            _ev(
                "context.sections",
                0.0,
                span="turn",
                parent="turn",
                total=13200,
                window=32000,
            ),
        )
        where, bar = model.header(branch="feat/task-write-file")
        self.assertEqual(
            where.text, "sophon /home/me/projects/sophon feat/task-write-file"
        )
        self.assertEqual(
            bar.text,
            "local nemotron-4b   sandbox workspace-write   context ████░░░░░░ 13.2k/32k   spend $0.00",
        )

    def test_the_ascii_fallback_draws_the_context_bar_without_block_characters(
        self,
    ) -> None:
        model = InlineModel(unicode=False)
        _feed(
            model,
            _config(),
            _ev(
                "context.sections",
                0.0,
                span="turn",
                parent="turn",
                total=16000,
                window=32000,
            ),
        )
        self.assertIn("context #####----- 16k/32k", model.header()[1].text)

    def test_unknown_or_malformed_records_are_ignored(self) -> None:
        model = InlineModel()
        self.assertEqual(_feed(model, {"type": "no.such.event"}), [])
        # A tool.call that is not a mapping still gets one line: every call has a terminal state.
        self.assertEqual(len(_feed(model, {"type": "tool.call", "data": "x"})), 1)
        self.assertEqual(model.apply({"ts": "not a time", "type": "turn.start"}), ())


class FormatTests(unittest.TestCase):
    def test_elapsed_and_counts(self) -> None:
        self.assertEqual(format_elapsed(0.2), "0.2s")
        self.assertEqual(format_elapsed(12.4), "12.4s")
        self.assertEqual(format_elapsed(102.0), "01:42")
        self.assertEqual(format_count(812), "812")
        self.assertEqual(format_count(13200), "13.2k")
        self.assertEqual(format_count(32000), "32k")
        self.assertEqual(format_count(1_400_000), "1.4M")


if __name__ == "__main__":
    unittest.main()
