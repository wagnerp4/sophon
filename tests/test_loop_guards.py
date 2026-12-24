"""Guards on the tool loop: the round cap, repeated calls, parse errors, cut-off replies and cancel."""

from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from unittest import mock

from backend import openai_compat
from backend.openai_compat import TRUNCATED_STOP_REASONS, ToolCall
from cli import agent_runtime
from cli.chat_events import ChatEvents
from cli.completion_check import completion_gate
from cli.host.event_log import EventLog, read_events
from cli.tool_guards import (
    DEFAULT_TOOL_MAX_ROUNDS,
    RepeatGuard,
    tool_max_rounds_from_text,
)
from eval.agent.metrics import STOP_MALFORMED, loop_stop_reason

# The financial-document-processor reply (Nemotron-3-Nano 4B, failure mode 2): a closing tag with
# no opening one. Same text as tests/test_text_tool_calls.py.
NEMOTRON_MALFORMED_REPLY = (
    "Now I need to move files. Let's move all PDFs to invoices and JPG to other. But need to check "
    "if any PDF is not invoice. Let's check other PDFs.\n\nCheck dx0AWchV01ZJ.pdf\n</parameter>\n"
    "</function>\n</tool_call>"
)
TEXT_TOOLS = [
    {
        "type": "function",
        "function": {
            "name": "shell_read",
            "parameters": {
                "type": "object",
                "properties": {"path": {"type": "string"}},
                "required": ["path"],
            },
        },
    }
]


def _completion(
    text: str = "", calls: list | None = None, finish: str = "stop"
) -> SimpleNamespace:
    return SimpleNamespace(
        text=text,
        tool_calls=list(calls or []),
        finish_reason=finish,
        prompt_tokens=None,
        completion_tokens=None,
        reasoning=None,
    )


def _call(
    name: str,
    args: dict | None = None,
    *,
    parse_error: str = "",
    cid: str | None = None,
) -> ToolCall:
    return ToolCall(
        id=cid or name, name=name, arguments=args or {}, parse_error=parse_error
    )


class _Script:
    """Replies to successive model rounds and records what each round was offered."""

    def __init__(self, replies: list[SimpleNamespace]) -> None:
        self.replies = list(replies)
        self.tools_seen: list[object] = []

    def __call__(
        self, _state: object, _messages: list, tools: object
    ) -> SimpleNamespace:
        self.tools_seen.append(tools)
        return self.replies.pop(0) if self.replies else _completion("done")


class _LoopCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.log_path = Path(self._tmp.name) / "events.jsonl"
        self.events = ChatEvents(EventLog(self.log_path, "sess"), Path(self._tmp.name))
        self.cancel = threading.Event()
        self.state = SimpleNamespace(
            quiet=True,
            tool_max_rounds=None,
            turn_cancel=self.cancel,
            events=self.events,
        )

    def run_loop(self, script: _Script, executed: list[str], **kwargs: object):
        def execute(_state: object, call: object) -> str:
            executed.append(str(getattr(call, "name", "")))
            return f"ran {getattr(call, 'name', '')}"

        return agent_runtime.run_tool_loop(
            self.state,
            [{"role": "user", "content": "go"}],
            tools=[{"type": "function"}],
            execute_tool=execute,
            complete_turn=script,
            **kwargs,
        )

    def guard_kinds(self) -> list[str]:
        self.events.close()
        return [
            e["data"]["kind"]
            for e in read_events(self.log_path)
            if e["type"] == "tool.guard"
        ]

    def guard_details(self) -> list[str]:
        self.events.close()
        return [
            e["data"]["detail"]["text"]
            for e in read_events(self.log_path)
            if e["type"] == "tool.guard"
        ]


class RepeatGuardTests(unittest.TestCase):
    def test_third_identical_call_in_a_row_fires(self) -> None:
        guard = RepeatGuard()
        streaks = [guard.observe("shell_ls", {"path": "."}) for _ in range(3)]
        self.assertEqual(streaks, [1, 2, 3])
        self.assertFalse(guard.fires(2))
        self.assertTrue(guard.fires(3))

    def test_a_different_call_starts_the_count_again(self) -> None:
        guard = RepeatGuard()
        guard.observe("shell_ls", {"path": "."})
        guard.observe("shell_ls", {"path": "."})
        self.assertEqual(guard.observe("shell_ls", {"path": "src"}), 1)

    def test_key_order_of_arguments_does_not_matter(self) -> None:
        guard = RepeatGuard()
        guard.observe("edit", {"a": 1, "b": 2})
        self.assertEqual(guard.observe("edit", {"b": 2, "a": 1}), 2)


class RoundCapTests(_LoopCase):
    def test_unset_gives_the_finite_default(self) -> None:
        self.assertEqual(tool_max_rounds_from_text(""), DEFAULT_TOOL_MAX_ROUNDS)
        self.assertEqual(DEFAULT_TOOL_MAX_ROUNDS, 25)

    def test_invalid_or_non_positive_gives_the_default(self) -> None:
        for raw in ("abc", "-3", " "):
            self.assertEqual(
                tool_max_rounds_from_text(raw), DEFAULT_TOOL_MAX_ROUNDS, raw
            )

    def test_explicit_values_are_kept(self) -> None:
        self.assertEqual(tool_max_rounds_from_text("7"), 7)
        for raw in ("unlimited", "inf", "none", "0"):
            self.assertIsNone(tool_max_rounds_from_text(raw), raw)

    def test_cap_gives_a_final_answer_without_tools(self) -> None:
        script = _Script(
            [
                _completion("", [_call("shell_ls", {"path": str(i)}, cid=f"c{i}")])
                for i in range(2)
            ]
            + [_completion("final")]
        )
        self.state.tool_max_rounds = 2
        executed: list[str] = []
        outcome = self.run_loop(script, executed)
        self.assertEqual(outcome.text, "final")
        self.assertEqual(outcome.rounds, 2)
        self.assertEqual(len(executed), 2)
        self.assertIsNone(script.tools_seen[-1])
        self.assertEqual(self.guard_kinds(), ["round_cap"])


class RepeatedCallLoopTests(_LoopCase):
    def test_third_identical_call_is_answered_not_run(self) -> None:
        same = {"path": "."}
        script = _Script(
            [_completion("", [_call("shell_ls", same, cid=f"c{i}")]) for i in range(4)]
            + [_completion("stopped")]
        )
        executed: list[str] = []
        outcome = self.run_loop(script, executed)
        self.assertEqual(executed, ["shell_ls", "shell_ls"])
        tool_rows = [m for m in outcome.working if m["role"] == "tool"]
        self.assertIn("called 3 times in a row", tool_rows[2]["content"])
        self.assertTrue(tool_rows[2]["content"].startswith("error:"))
        self.assertEqual(self.guard_kinds(), ["repeat", "repeat"])

    def test_a_changed_call_resets_the_count(self) -> None:
        calls = [
            _call("shell_ls", {"path": "a"}),
            _call("shell_ls", {"path": "a"}),
            _call("shell_ls", {"path": "b"}),
            _call("shell_ls", {"path": "b"}),
        ]
        script = _Script([_completion("", [c]) for c in calls] + [_completion("ok")])
        executed: list[str] = []
        self.run_loop(script, executed)
        self.assertEqual(len(executed), 4)
        self.assertEqual(self.guard_kinds(), [])


class ParseErrorLoopTests(_LoopCase):
    def test_unparsable_arguments_are_returned_to_the_model(self) -> None:
        bad = _call(
            "shell_exec", parse_error="invalid JSON: Expecting value at character 0"
        )
        script = _Script([_completion("", [bad]), _completion("retrying")])
        executed: list[str] = []
        outcome = self.run_loop(script, executed)
        self.assertEqual(executed, [])
        tool_row = next(m for m in outcome.working if m["role"] == "tool")
        self.assertIn("could not be read", tool_row["content"])
        self.assertTrue(tool_row["content"].startswith("error:"))
        self.assertEqual(self.guard_kinds(), ["parse_error"])


class TruncatedReplyLoopTests(_LoopCase):
    def test_calls_from_a_cut_off_reply_are_not_run(self) -> None:
        for reason in sorted(TRUNCATED_STOP_REASONS):
            with self.subTest(reason=reason):
                script = _Script(
                    [
                        _completion(
                            "half a sent",
                            [_call("shell_exec", {"command": "rm"})],
                            finish=reason,
                        ),
                        _completion("short answer"),
                    ]
                )
                executed: list[str] = []
                outcome = self.run_loop(script, executed)
                self.assertEqual(executed, [])
                self.assertEqual(outcome.rounds, 0)
                self.assertEqual(outcome.text, "short answer")

    def test_a_cut_off_reply_is_continued_not_taken_as_final(self) -> None:
        for reason in sorted(TRUNCATED_STOP_REASONS):
            with self.subTest(reason=reason):
                script = _Script(
                    [
                        _completion(
                            "We need to build it. Not possible.", finish=reason
                        ),
                        _completion("", [_call("shell_ls", {"path": "."})]),
                        _completion("built"),
                    ]
                )
                executed: list[str] = []
                outcome = self.run_loop(script, executed)
                self.assertEqual(executed, ["shell_ls"])
                self.assertEqual(outcome.text, "built")
                self.assertEqual(outcome.stop_reason, "stop")
                self.assertEqual(outcome.rounds, 1)
                cut = [m for m in outcome.working if m["role"] == "user"]
                self.assertEqual(cut[-1]["content"], agent_runtime.TRUNCATION_REQUEST)

    def test_a_continuation_is_logged_as_a_truncated_guard(self) -> None:
        script = _Script([_completion("cut", finish="length"), _completion("done")])
        self.run_loop(script, [])
        self.assertEqual(self.guard_kinds(), ["truncated"])

    def test_still_cut_off_after_the_cap_ends_the_turn_truncated(self) -> None:
        reason = "length"
        cap = agent_runtime.TRUNCATION_CONTINUES
        script = _Script(
            [_completion("still thinking", finish=reason) for _ in range(cap + 1)]
            + [_completion("never asked")]
        )
        executed: list[str] = []
        outcome = self.run_loop(script, executed)
        self.assertEqual(outcome.stop_reason, reason)
        self.assertEqual(outcome.text, "still thinking")
        self.assertEqual(outcome.rounds, 0)
        self.assertEqual(len(script.tools_seen), cap + 1)
        self.assertEqual(self.guard_kinds(), ["truncated"] * (cap + 1))

    def test_task_mode_cut_off_reasoning_gets_the_next_call_nudge(self) -> None:
        script = _Script(
            [
                _completion("We need to build it. Not possible.", finish="length"),
                _completion("", [_call("shell_ls", {"path": "."})]),
                _completion("built"),
            ]
        )
        executed: list[str] = []
        outcome = self.run_loop(script, executed, gate=completion_gate(2))
        self.assertEqual(executed, ["shell_ls"])
        requests = [m["content"] for m in outcome.working if m["role"] == "user"]
        self.assertIn(agent_runtime.TRUNCATION_NUDGE, requests)
        self.assertNotIn(agent_runtime.TRUNCATION_REQUEST, requests)
        self.assertIn("tool-call format", agent_runtime.TRUNCATION_NUDGE)
        self.assertIn("Stop reasoning", agent_runtime.TRUNCATION_NUDGE)
        self.assertTrue(self.guard_details()[0].endswith("path=nudge"))

    def test_outside_task_mode_the_generic_continue_is_kept(self) -> None:
        script = _Script([_completion("cut", finish="length"), _completion("done")])
        outcome = self.run_loop(script, [])
        requests = [m["content"] for m in outcome.working if m["role"] == "user"]
        self.assertEqual(requests, ["go", agent_runtime.TRUNCATION_REQUEST])
        self.assertTrue(self.guard_details()[0].endswith("path=generic"))

    def test_task_mode_cut_off_reply_with_a_call_keeps_the_generic_request(self) -> None:
        script = _Script(
            [
                _completion(
                    "", [_call("shell_ls", {"path": "."})], finish="length"
                ),
                _completion("done"),
            ]
        )
        outcome = self.run_loop(script, [], gate=completion_gate(2))
        requests = [m["content"] for m in outcome.working if m["role"] == "user"]
        self.assertIn(agent_runtime.TRUNCATION_REQUEST, requests)
        self.assertTrue(self.guard_details()[0].endswith("path=generic"))

    def test_a_truncated_reply_with_calls_still_runs_none_of_them(self) -> None:
        script = _Script(
            [
                _completion(
                    "", [_call("shell_exec", {"command": "rm"})], finish="length"
                ),
                _completion("", [_call("shell_ls", {"path": "."})]),
                _completion("ok"),
            ]
        )
        executed: list[str] = []
        self.run_loop(script, executed)
        self.assertEqual(executed, ["shell_ls"])

    def test_a_normal_stop_still_runs_its_calls(self) -> None:
        script = _Script(
            [
                _completion("", [_call("shell_ls")], finish="tool_calls"),
                _completion("ok"),
            ]
        )
        executed: list[str] = []
        self.run_loop(script, executed)
        self.assertEqual(executed, ["shell_ls"])


def _parsed_reply(content: str) -> openai_compat.ChatCompletionResult:
    """A reply as the OpenAI-compatible backend returns it, with the text-call read on."""
    reply = {"choices": [{"message": {"role": "assistant", "content": content}, "finish_reason": "stop"}]}
    with mock.patch.object(openai_compat, "_http_json", return_value=reply):
        return openai_compat.chat_completions(
            "http://127.0.0.1:1234/v1",
            model="nemotron-4b",
            messages=[{"role": "user", "content": "move the files"}],
            max_tokens=64,
            tools=TEXT_TOOLS,
            text_tool_calls=True,
        )


class MalformedCallLoopTests(_LoopCase):
    def run_text_loop(self, replies: list[object], executed: list[str]):
        script = _Script(replies)

        def execute(_state: object, call: object) -> str:
            executed.append(str(getattr(call, "name", "")))
            return "ran"

        outcome = agent_runtime.run_tool_loop(
            self.state,
            [{"role": "user", "content": "go"}],
            tools=TEXT_TOOLS,
            execute_tool=execute,
            complete_turn=script,
        )
        return outcome, script

    def test_a_malformed_call_is_sent_back_and_a_valid_retry_runs(self) -> None:
        executed: list[str] = []
        outcome, script = self.run_text_loop(
            [
                _parsed_reply(NEMOTRON_MALFORMED_REPLY),
                _parsed_reply('<tool_call>{"name": "shell_read", "arguments": {"path": "a"}}</tool_call>'),
                _parsed_reply("moved"),
            ],
            executed,
        )
        self.assertEqual(executed, ["shell_read"])
        self.assertEqual(outcome.text, "moved")
        self.assertEqual(outcome.stop_reason, "stop")
        self.assertEqual(len(script.tools_seen), 3)
        requests = [m["content"] for m in outcome.working if m["role"] == "user"]
        self.assertIn(agent_runtime.malformed_call_request(TEXT_TOOLS, "</tool_call>"), requests)
        self.assertIn("Tools offered: shell_read.", requests[1])
        self.assertTrue(self.guard_details()[0].endswith("path=malformed-retry"))

    def test_the_retries_run_out_and_the_turn_ends_malformed(self) -> None:
        executed: list[str] = []
        limit = agent_runtime.MALFORMED_CALL_RETRIES
        outcome, script = self.run_text_loop(
            [_parsed_reply(NEMOTRON_MALFORMED_REPLY) for _ in range(limit + 1)]
            + [_completion("never asked")],
            executed,
        )
        self.assertEqual(executed, [])
        self.assertEqual(outcome.stop_reason, agent_runtime.MALFORMED_CALL_STOP)
        self.assertEqual(outcome.text, NEMOTRON_MALFORMED_REPLY)
        self.assertEqual(len(script.tools_seen), limit + 1)
        self.assertEqual(self.guard_kinds(), ["parse_error"] * (limit + 1))

    def test_each_retry_spends_a_round_so_the_round_cap_bounds_them(self) -> None:
        self.state.tool_max_rounds = 1
        outcome, script = self.run_text_loop(
            [_parsed_reply(NEMOTRON_MALFORMED_REPLY) for _ in range(5)], []
        )
        self.assertEqual(len(script.tools_seen), 2)
        self.assertEqual(outcome.stop_reason, agent_runtime.MALFORMED_CALL_STOP)

    def test_a_malformed_reply_is_not_a_completed_run(self) -> None:
        self.assertEqual(
            loop_stop_reason(agent_runtime.MALFORMED_CALL_STOP, 0, 30), STOP_MALFORMED
        )
        self.assertEqual(STOP_MALFORMED, "malformed-call")


class CancelLoopTests(_LoopCase):
    def test_stop_between_calls_skips_the_rest_and_the_next_round(self) -> None:
        calls = [
            _call("shell_ls", {"path": "a"}, cid="c1"),
            _call("shell_ls", {"path": "b"}, cid="c2"),
        ]
        script = _Script([_completion("", calls), _completion("never asked")])
        executed: list[str] = []

        def execute(_state: object, call: object) -> str:
            executed.append(str(call.name))  # type: ignore[attr-defined]
            self.cancel.set()  # the TUI's Esc arrives while the first tool runs
            return "listed"

        outcome = agent_runtime.run_tool_loop(
            self.state,
            [{"role": "user", "content": "go"}],
            tools=[{"type": "function"}],
            execute_tool=execute,
            complete_turn=script,
        )
        self.assertEqual(executed, ["shell_ls"])
        self.assertEqual(outcome.stop_reason, "cancelled")
        self.assertEqual(len(script.tools_seen), 1)  # no model call after the stop
        skipped = [m for m in outcome.working if m["role"] == "tool"][1]
        self.assertIn("cancelled by the user", skipped["content"])
        self.assertEqual(self.guard_kinds(), ["cancelled"])


class EventLogTests(_LoopCase):
    def test_guard_events_carry_the_kind_and_tool_name(self) -> None:
        script = _Script(
            [
                _completion("", [_call("shell_exec", parse_error="not an object")]),
                _completion("ok"),
            ]
        )
        self.run_loop(script, [])
        self.events.close()
        guards = [e for e in read_events(self.log_path) if e["type"] == "tool.guard"]
        self.assertEqual(len(guards), 1)
        self.assertEqual(guards[0]["data"]["name"], "shell_exec")
        self.assertIn("not an object", guards[0]["data"]["detail"]["text"])


if __name__ == "__main__":
    unittest.main()
