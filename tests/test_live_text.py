"""Replies that stream: read as they arrive, put together, stopped, and shown while they grow."""

from __future__ import annotations

import io
import json
import sys
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.cancellable import RequestCancelled, cancel_scope
from backend.live_text import live_text
from backend.ollama.backend import chat_complete_result
from backend.openai_compat import chat_completions
from cli.chat_events import ChatEvents, model_span
from cli.host.event_log import MAX_TEXT_CHARS, EventLog
from cli.live_reply import LiveReply, showable
from cli.serve.bus import EventBus

TOOLS = [
    {
        "type": "function",
        "function": {"name": "shell_exec", "parameters": {"type": "object"}},
    }
]


class _Server(ThreadingHTTPServer):
    """Sends its chunks one by one. hold: after the last one, wait for the client to leave."""

    daemon_threads = True

    def __init__(
        self, chunks: list[bytes], *, pause_s: float = 0.0, hold: bool = False
    ) -> None:
        self.chunks = chunks
        self.pause_s = pause_s
        self.hold = hold
        self.refuse_stream = ""
        self.bodies: list[dict] = []
        self.client_left = threading.Event()
        super().__init__(("127.0.0.1", 0), _Handler)


class _Handler(BaseHTTPRequestHandler):
    def do_POST(self) -> None:
        server = self.server
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        server.bodies.append(body)
        if server.refuse_stream and body["stream"]:
            self.send_response(400)
            self.end_headers()
            self.wfile.write(server.refuse_stream.encode())
            return
        self.send_response(200)
        self.end_headers()
        try:
            for chunk in server.chunks:
                self.wfile.write(chunk)
                self.wfile.flush()
                time.sleep(server.pause_s)
            if server.hold and self.connection.recv(1) == b"":
                server.client_left.set()
        except OSError:
            server.client_left.set()

    def log_message(self, *_args: object) -> None:
        return None


def _ndjson(*items: dict) -> list[bytes]:
    return [json.dumps(item).encode() + b"\n" for item in items]


def _sse(*items: dict | str) -> list[bytes]:
    return [
        f"data: {item if isinstance(item, str) else json.dumps(item)}\n\n".encode()
        for item in items
    ]


def _delta(finish: str | None = None, **delta: object) -> dict:
    return {"choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


def _part(text: str) -> dict:
    return {"message": {"role": "assistant", "content": text}, "done": False}


class _ServerCase(unittest.TestCase):
    def serve(self, chunks: list[bytes], **options: object) -> tuple[_Server, str]:
        server = _Server(chunks, **options)  # type: ignore[arg-type]
        threading.Thread(
            target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True
        ).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server, f"http://127.0.0.1:{server.server_address[1]}"


class OllamaStreamTests(_ServerCase):
    def ask(self, url: str, seen: list[str] | None, timeout_s: float = 5.0):
        with live_text(None if seen is None else seen.append):
            return chat_complete_result(
                "m",
                [{"role": "user", "content": "x"}],
                max_new_tokens=8,
                base_url=url,
                timeout_s=timeout_s,
            )

    def test_the_pieces_arrive_and_the_result_is_the_whole_reply(self) -> None:
        call = {"function": {"name": "shell_exec", "arguments": {"command": "ls"}}}
        server, url = self.serve(
            _ndjson(
                {
                    "message": {"role": "assistant", "content": "", "thinking": "hm"},
                    "done": False,
                },
                _part("Hel"),
                _part("lo é"),
                {
                    "message": {
                        "role": "assistant",
                        "content": "",
                        "tool_calls": [call],
                    },
                    "done": False,
                },
                {
                    **_part(""),
                    "done": True,
                    "done_reason": "length",
                    "prompt_eval_count": 3,
                    "eval_count": 4,
                },
            )
        )
        seen: list[str] = []
        result = self.ask(url, seen)
        self.assertEqual(seen, ["Hel", "lo é"])
        self.assertEqual(
            (result.text, result.reasoning, result.finish_reason),
            ("Hello é", "hm", "length"),
        )
        self.assertEqual((result.prompt_tokens, result.completion_tokens), (3, 4))
        self.assertEqual(result.tool_calls[0].arguments, {"command": "ls"})
        self.assertIs(server.bodies[0]["stream"], True)

    def test_without_a_watcher_nothing_is_streamed(self) -> None:
        server, url = self.serve(_ndjson({**_part("hi"), "done": True}))
        self.assertEqual(self.ask(url, None).text, "hi")
        self.assertIs(server.bodies[0]["stream"], False)

    def test_a_stream_that_breaks_off_or_reports_an_error_fails(self) -> None:
        for chunks, message in (
            (_ndjson(_part("half")), "before it was complete"),
            (_ndjson(_part("half"), {"error": "out of memory"}), "out of memory"),
            ([b"<html>\n"], "not JSON"),
            ([b"[1]\n"], "not an object"),
        ):
            with self.subTest(message), self.assertRaisesRegex(RuntimeError, message):
                self.ask(self.serve(chunks)[1], [])

    def test_a_stop_ends_a_stream_and_the_server_sees_the_client_leave(self) -> None:
        server, url = self.serve(_ndjson(_part("one ")), hold=True)
        cancel = threading.Event()

        def on_text(_text: str) -> None:
            cancel.set()

        started = time.monotonic()
        with (
            cancel_scope(cancel),
            live_text(on_text),
            self.assertRaises(RequestCancelled),
        ):
            chat_complete_result("m", [], max_new_tokens=8, base_url=url, timeout_s=30)
        self.assertLess(time.monotonic() - started, 2)
        self.assertTrue(server.client_left.wait(2))

    def test_a_reply_that_keeps_coming_still_ends_at_the_time_limit(self) -> None:
        _server, url = self.serve(_ndjson(*[_part("x ")] * 200), pause_s=0.05)
        started = time.monotonic()
        with self.assertRaisesRegex(RuntimeError, "timed out"):
            self.ask(url, [], timeout_s=0.4)
        self.assertLess(time.monotonic() - started, 2)


class OpenAiStreamTests(_ServerCase):
    def ask(self, url: str, seen: list[str], **options: object):
        with live_text(seen.append):
            return chat_completions(
                url, model="m", messages=[], max_tokens=8, timeout_s=5, **options
            )  # type: ignore[arg-type]

    def test_the_pieces_of_text_and_calls_are_put_together(self) -> None:
        def call(index: int, **fields: object) -> dict:
            return _delta(tool_calls=[{"index": index, **fields}])

        server, url = self.serve(
            _sse(
                _delta(role="assistant", content=""),
                _delta(reasoning_content="hm"),
                _delta(content="Let me "),
                _delta(content="look."),
                call(0, id="c0", function={"name": "shell_exec", "arguments": ""}),
                call(0, function={"arguments": '{"comm'}),
                call(
                    1,
                    id="c1",
                    function={"name": "shell_exec", "arguments": '{"command":"b"}'},
                ),
                call(0, function={"arguments": 'and":"a"}'}),
                _delta("tool_calls"),
                {"choices": [], "usage": {"prompt_tokens": 5, "completion_tokens": 6}},
                "[DONE]",
            )
        )
        seen: list[str] = []
        result = self.ask(url, seen, tools=TOOLS)
        self.assertEqual("".join(seen), "Let me look.")
        self.assertEqual((result.text, result.reasoning), ("Let me look.", "hm"))
        self.assertEqual(
            [(c.id, c.arguments) for c in result.tool_calls],
            [("c0", {"command": "a"}), ("c1", {"command": "b"})],
        )
        self.assertEqual(
            (result.finish_reason, result.prompt_tokens, result.completion_tokens),
            ("tool_calls", 5, 6),
        )
        self.assertEqual(server.bodies[0]["stream_options"], {"include_usage": True})

    def test_calls_are_never_mixed_up_however_the_server_marks_them(self) -> None:
        def piece(**fields: object) -> dict:
            function = {k: fields.pop(k) for k in ("name", "arguments") if k in fields}
            return {**fields, "function": function}

        first = {"name": "shell_exec", "arguments": ""}
        second = {"name": "write_file", "arguments": '{"path":'}
        rest = {"arguments": '"p"}'}
        want = [("shell_exec", {}), ("write_file", {"path": "p"})]
        for label, calls in {
            "same index": [
                piece(index=0, id="a", **first),
                piece(index=0, id="b", **second),
                piece(index=0, **rest),
            ],
            "no index": [
                piece(id="a", **first),
                piece(id="b", **second),
                piece(**rest),
            ],
            "no index or id": [piece(**first), piece(**second), piece(**rest)],
            "one id for all": [
                piece(index=0, id="a", **first),
                piece(index=1, id="a", **second),
                piece(index=1, id="a", **rest),
            ],
            "a new id with each piece": [
                piece(index=0, id="a", **first),
                piece(index=1, id="b", **second),
                piece(index=1, id="c", **rest),
            ],
            "id each time": [
                piece(index=0, id="a", **first),
                piece(index=1, id="b", **second),
                piece(index=1, id="b", **rest),
            ],
        }.items():
            for grouped in (False, True):
                with self.subTest(label, grouped=grouped):
                    deltas = [calls] if grouped else [[call] for call in calls]
                    chunks = _sse(
                        *[_delta(tool_calls=group) for group in deltas],
                        _delta("tool_calls"),
                        "[DONE]",
                    )
                    result = self.ask(self.serve(chunks)[1], [])
                    self.assertEqual(
                        [(c.name, c.arguments) for c in result.tool_calls], want
                    )
                    self.assertEqual(
                        [c.parse_error for c in result.tool_calls], ["", ""]
                    )

    def test_arguments_of_a_wrong_type_stay_an_error(self) -> None:
        call = {
            "index": 0,
            "id": "a",
            "function": {"name": "shell_exec", "arguments": ["ls"]},
        }
        chunks = _sse(_delta(tool_calls=[call]), _delta("tool_calls"))
        self.assertIn(
            "not a JSON object",
            self.ask(self.serve(chunks)[1], []).tool_calls[0].parse_error,
        )

    def test_a_message_that_repeats_the_pieces_does_not_double_them(self) -> None:
        last = {"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}
        chunks = _sse(_delta(content="hi"), last)
        self.assertEqual(self.ask(self.serve(chunks)[1], []).text, "hi")

    def test_no_piece_is_lost_in_the_other_shapes(self) -> None:
        call = {
            "id": "a",
            "function": {"name": "shell_exec", "arguments": '{"command":"ls"}'},
        }

        def message(**fields: object) -> dict:
            return {"choices": [{"message": fields}]}

        def text(piece: str) -> dict:
            return {"choices": [{"text": piece}]}

        for label, chunks, want, calls in (
            ("text", [text("one "), text("two "), text("three")], "one two three", 0),
            (
                "messages",
                [message(content="one "), message(content="two")],
                "one two",
                0,
            ),
            (
                "growing",
                [message(content="one "), message(content="one two")],
                "one two",
                0,
            ),
            (
                "thinking first",
                [_delta(reasoning="hm"), message(content="hi")],
                "hi",
                0,
            ),
            (
                "call last",
                [_delta(content="hi"), message(content="hi", tool_calls=[call])],
                "hi",
                1,
            ),
            (
                "call repeated",
                [
                    _delta(content="hi", tool_calls=[{"index": 0, **call}]),
                    message(tool_calls=[call]),
                ],
                "hi",
                1,
            ),
            (
                "two calls",
                [
                    message(content="hi", tool_calls=[call]),
                    message(tool_calls=[{**call, "id": "b"}]),
                ],
                "hi",
                2,
            ),
        ):
            with self.subTest(label):
                seen: list[str] = []
                url = self.serve(_sse(*chunks, _delta("stop")))[1]
                result = self.ask(url, seen)
                self.assertEqual((result.text, "".join(seen)), (want, want))
                self.assertEqual(
                    [c.arguments for c in result.tool_calls],
                    [{"command": "ls"}] * calls,
                )

    def test_a_character_cut_in_two_in_the_arguments_is_put_together(self) -> None:
        def call(arguments: str, **fields: object) -> dict:
            return _delta(
                tool_calls=[
                    {"index": 0, "function": {**fields, "arguments": arguments}}
                ]
            )

        chunks = _sse(
            call('{"command":"\ud83d', name="shell_exec"),
            call('\ude00"}'),
            _delta("tool_calls"),
        )
        result = self.ask(self.serve(chunks)[1], [])
        self.assertEqual(result.tool_calls[0].arguments, {"command": "\U0001f600"})

    def test_other_shapes_of_text_are_read(self) -> None:
        for choice in (
            {"delta": {"content": [{"type": "text", "text": "hi"}]}},
            {"message": {"content": "hi"}},
            {"text": "hi"},
        ):
            with self.subTest(choice=choice):
                chunks = _sse({"choices": [{**choice, "finish_reason": "stop"}]})
                self.assertEqual(self.ask(self.serve(chunks)[1], []).text, "hi")

    def test_a_character_cut_in_two_is_put_together(self) -> None:
        chunks = _sse(
            _delta(content="ok \ud83d"), _delta(content="\ude00 \ud83d"), _delta("stop")
        )
        seen: list[str] = []
        self.assertEqual(
            self.ask(self.serve(chunks)[1], seen).text, "ok \U0001f600 \ufffd"
        )
        self.assertEqual(showable("ok \ud83d"), "ok")
        self.assertEqual(showable("".join(seen) + " "), "ok \U0001f600 \ufffd")

    def test_a_complete_reply_does_not_wait_for_the_connection_to_close(self) -> None:
        started = time.monotonic()
        server, url = self.serve(
            _sse(_delta("stop", content="hi"), "[DONE]"), hold=True
        )
        self.assertEqual(self.ask(url, []).text, "hi")
        self.assertTrue(server.client_left.wait(2))
        self.assertLess(time.monotonic() - started, 3)

    def test_a_server_that_answers_in_one_piece_is_read_too(self) -> None:
        whole = {"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}
        _server, url = self.serve([json.dumps(whole, indent=1).encode()])
        self.assertEqual(self.ask(url, []).text, "hi")

    def test_a_server_that_refuses_to_stream_is_asked_again_without(self) -> None:
        whole = {"choices": [{"message": {"content": "hi"}, "finish_reason": "stop"}]}
        server, url = self.serve([json.dumps(whole).encode()])
        server.refuse_stream = "you must be verified to stream this model"
        self.assertEqual(self.ask(url, []).text, "hi")
        self.assertEqual([body["stream"] for body in server.bodies], [True, False])
        server.refuse_stream = "context too long"
        with self.assertRaisesRegex(RuntimeError, "context too long"):
            self.ask(url, [])

    def test_a_stream_that_breaks_off_or_reports_an_error_fails(self) -> None:
        for chunks, message in (
            (_sse(_delta(content="half")), "before it was complete"),
            (
                _sse(_delta(content="half"), {"error": {"message": "overloaded"}}),
                "overloaded",
            ),
        ):
            with self.subTest(message), self.assertRaisesRegex(RuntimeError, message):
                self.ask(self.serve(chunks)[1], [])


class ShowableTests(unittest.TestCase):
    def test_the_last_word_waits_until_it_is_complete(self) -> None:
        self.assertEqual(showable("Hello wor"), "Hello")
        self.assertEqual(showable("Hello world "), "Hello world")
        self.assertEqual(showable("你好世界"), "你好世界")

    def test_a_secret_is_masked_and_never_shown_in_part(self) -> None:
        secret = "sk-" + "a1B2" * 10
        text = f"The key is {secret} and Bearer abc.def.ghi ends."
        for end in range(len(text) + 1):
            shown = showable(text[:end])
            self.assertNotIn("sk-", shown)
            self.assertNotIn("abc", shown)
        self.assertIn("The key is [redacted] and", showable(text + " "))

    def test_a_call_written_as_text_is_not_shown(self) -> None:
        for call in (
            '<tool_call>{"name": "shell_exec"} ',
            "<function=shell_exec> <parameter=x> ",
        ):
            text = "I will look. " + call
            for end in range(len(text) + 1):
                self.assertNotIn("<", showable(text[:end]))
            self.assertEqual(showable(text), "I will look.")
        self.assertEqual(showable('```json\n{"name": "shell_exec", '), "")
        self.assertEqual(showable("```python\nprint(1) \n"), "```python\nprint(1)")

    def test_a_long_text_without_blanks_is_quick(self) -> None:
        started = time.perf_counter()
        showable("a" * (MAX_TEXT_CHARS - 1) + " ")
        showable("<" * (MAX_TEXT_CHARS - 1) + "\n")
        self.assertLess(time.perf_counter() - started, 0.5)


class LiveReplyTests(unittest.TestCase):
    def test_updates_are_spaced_out_and_hold_the_whole_text(self) -> None:
        now = [0.0]
        out: list[str] = []
        live = LiveReply(out.append, clock=lambda: now[0])
        for index in range(100):
            now[0] += 0.01
            live(f"w{index} ")
        self.assertLessEqual(len(out), 11)
        self.assertTrue(out[-1].startswith("w0 w1 ") and out[-1] == live.shown)

    def test_the_text_stops_where_the_record_is_cut(self) -> None:
        now = [0.0]
        out: list[str] = []
        live = LiveReply(out.append, clock=lambda: now[0])
        for _ in range(MAX_TEXT_CHARS):
            now[0] += 1
            live("word " * 4)
        self.assertLessEqual(len(out[-1]), MAX_TEXT_CHARS)
        self.assertLess(len(out), MAX_TEXT_CHARS / 10)


class ModelPartialTests(unittest.TestCase):
    def setUp(self) -> None:
        self.file = io.StringIO()
        log = EventLog(None, "s", mirror=self.file)
        self.bus = EventBus()
        log.add_listener(self.bus.publish)
        self.log = log
        self.state = SimpleNamespace(
            events=ChatEvents(log, Path.cwd()), backend_id="ollama", params=None
        )

    def span(self):
        return model_span(
            self.state, messages=1, tools=0, max_new_tokens=1, temperature=0
        )

    def test_nobody_watching_means_no_stream(self) -> None:
        with self.span() as call:
            self.assertIsNone(call.live)
        self.log.set_live_listener(self.bus.publish_live)
        self.state._energy_purpose = "compact"
        with self.span() as call:
            self.assertIsNone(call.live)

    def test_updates_reach_the_bus_but_not_the_log_and_the_record_ends_them(
        self,
    ) -> None:
        self.log.set_live_listener(self.bus.publish_live)
        with self.span() as call:
            call.live("Hello there ")
            count, [update] = self.bus.read_live(0, 99)
            self.assertEqual(
                (update["type"], update["data"]),
                ("model.partial", {"text": "Hello there"}),
            )
            self.assertNotIn("seq", update)
            self.assertEqual(self.bus.read_live(count, 99), (count, []))
            call.record(SimpleNamespace(text="Hello there you"))
        self.assertEqual(self.bus.read_live(0, 99)[1], [])
        self.assertNotIn("model.partial", self.file.getvalue())
        records, _lost = self.bus.read_after(0)
        self.assertEqual(records[-1]["data"]["text"]["text"], "Hello there you")
        self.assertEqual(records[-1]["span_id"], update["span_id"])

    def test_after_a_stop_the_record_holds_what_was_shown(self) -> None:
        self.log.set_live_listener(self.bus.publish_live)
        with self.assertRaises(RequestCancelled), self.span() as call:
            call.live("Hello there wor")
            raise RequestCancelled
        data = self.bus.read_after(0)[0][-1]["data"]
        self.assertEqual(
            (data["error"], data["text"]["text"]), ("RequestCancelled", "Hello there")
        )

    def test_an_update_waits_until_the_reader_has_the_records_before_it(self) -> None:
        self.bus.publish({"seq": 1, "type": "subagent.start"})
        self.bus.publish_live({"type": "model.partial"})
        self.assertEqual(self.bus.read_live(0, 0), (0, []))
        self.assertEqual(self.bus.read_live(0, 1)[1], [{"type": "model.partial"}])

    def test_an_update_wakes_a_waiting_reader(self) -> None:
        threading.Timer(
            0.05, self.bus.publish_live, ({"type": "model.partial"},)
        ).start()
        started = time.monotonic()
        self.assertTrue(self.bus.wait_after(0, 5, 0))
        self.assertLess(time.monotonic() - started, 2)
        self.assertFalse(self.bus.wait_after(0, 0.01, 1))


if __name__ == "__main__":
    unittest.main()
