"""What shows while the model thinks and while a command runs."""

from __future__ import annotations

import itertools
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.live_text import OllamaStream, OpenAiStream, live_text
from cli.chat_events import ChatEvents, model_span
from cli.host.event_log import EventLog
from cli.live_progress import (
    _KEPT_CHARS,
    SHOWN_CHARS,
    LiveOutput,
    LiveThinking,
    output_text,
    recent,
)
from cli.serve.bus import EventBus
from cli.turn_events import live_tool_output
from integrations.shell.live_output import (
    KEPT_BYTES,
    RecentOutput,
    _end,
    live_output,
    live_output_sink,
)
from integrations.shell.runner import ShellSession
from integrations.shell.sandbox import popen_captured

KEY = "sk-" + "a1B2c3D4" * 5
HALF_KEY = "a1B2|B2c3|c3D4|D4a1"
SECRET_LINES = (
    f"key {KEY} end\n",
    f"> Authorization: Bearer {KEY[3:]}\n",
    f'{{"Authorization": "Bearer {KEY[3:]}"}}\n',
    f"key: bearer \n {KEY[3:]} end\n",
)


class RecentTests(unittest.TestCase):
    def test_a_word_that_may_be_a_key_is_held_back_and_a_key_is_masked(self) -> None:
        self.assertEqual(recent(f"use {KEY[:12]}"), "use")
        self.assertNotIn("a1B2", recent(f"use {KEY} now "))
        self.assertEqual(recent("test_a.py ....."), "test_a.py .....")
        self.assertEqual((recent(""), recent(" \n"), recent("one")), ("", "", ""))

    def test_a_long_text_shows_its_end_from_the_start_of_a_line(self) -> None:
        text = recent("".join(f"line {n}\n" for n in range(5000)))
        self.assertLessEqual(len(text), SHOWN_CHARS)
        self.assertTrue(text.startswith("line ") and text.endswith("line 4999"))

    def test_a_key_across_the_cut_is_masked_before_it_is_cut(self) -> None:
        text = recent(f"{KEY} " + "x" * (SHOWN_CHARS - 10) + " ")
        self.assertNotIn("a1B2", text)

    def test_terminal_output_reads_as_the_terminal_shows_it(self) -> None:
        for raw, shown in (
            (b"\x1b[32mok\x1b[0m\r\nnext\n", "ok\nnext"),
            (b"\x1b]0;title\x07text\n\x1b[3", "text"),
            (b"10 %\r50 %\r90 %\r", "90 %"),
            ("caf\u00e9 \u2713".encode()[:-1], "caf\u00e9"),
            (b"a\x00b\x07\n", "ab"),
            (b"\xff\xfe \n", "\ufffd\ufffd"),
        ):
            with self.subTest(raw):
                self.assertEqual(output_text(raw), shown)

    def test_a_key_that_control_codes_touch_is_masked_as_in_the_record(self) -> None:
        for raw in (
            f"Bearer\r{KEY[3:]} \n",
            f"Bearer\x0c{KEY[3:]}\n",
            f"x\x07Bearer {KEY[3:]}\n",
            f"\x1b{KEY}\n",
            f"\x1b[{KEY}\n",
            f"sk-\x1b[1m{KEY[3:]}\x1b[0m\n",
        ):
            with self.subTest(repr(raw)):
                self.assertNotIn("a1B2", output_text(raw.encode()))
        shown: list[str] = []
        LiveOutput(shown.append)(b"Authorization: Bearer ", f"{KEY[3:]}\n".encode())
        self.assertNotIn("a1B2", shown[0])

    def test_no_cut_through_a_line_with_a_secret_shows_it(self) -> None:
        for line in SECRET_LINES:
            for cut in range(len(line) + 1):
                # The redraws shrink to one line, so the start of the window is in view.
                redraws = b"\r12%" * (KEPT_BYTES // 4)
                redraws = redraws[: KEPT_BYTES - (len(line) - cut) - 6] + b"\ndone\n"
                stream = line.encode() + redraws
                self.assertEqual(
                    stream[-KEPT_BYTES:][:8], (line[cut:].encode() + redraws)[:8]
                )
                shown: list[str] = []
                LiveOutput(shown.append)(_end(stream))
                piecewise = RecentOutput(LiveOutput(shown.append))
                for at in range(0, len(stream), 8192):
                    piecewise.feed(stream[at : at + 8192])
                piecewise.tick()
                with self.subTest(line=line, cut=cut):
                    self.assertTrue(shown[0].endswith("done"))
                    self.assertEqual(len(shown), 2)
                    self.assertNotRegex("".join(shown), HALF_KEY)
        self.assertEqual(_end(b"x" * (KEPT_BYTES + 1)), b"")

    def test_hostile_output_does_not_take_long(self) -> None:
        started = time.perf_counter()
        for piece in (b"a", b".", b"\x1b[", b"\x1b]0;", b"x\r", b"sk-", b"\n"):
            output_text((piece * 65536)[:65536])
        self.assertLess(time.perf_counter() - started, 2)


class ThinkingTests(unittest.TestCase):
    def test_both_servers_hand_over_their_thinking(self) -> None:
        text: list[str] = []
        thinking: list[str] = []
        with live_text(text.append, thinking.append):
            ollama, openai = OllamaStream(text.append), OpenAiStream(text.append)
        ollama.feed(b'{"message": {"thinking": "a"}}')
        ollama.feed(b'{"message": {"thinking": "", "content": "b"}}')
        openai.feed(
            b'data: {"choices": [{"delta": {"reasoning": "c", "reasoning_content": "c"}}]}'
        )
        openai.feed(b'data: {"choices": [{"delta": {"content": "d"}}]}')
        self.assertEqual((text, thinking), (["b", "d"], ["a", "c"]))

    def test_updates_are_spaced_out(self) -> None:
        now = [0.0]
        out: list[str] = []
        live = LiveThinking(out.append, clock=lambda: now[0])
        for index in range(100):
            now[0] += 0.01
            live(f"w{index} ")
        self.assertLessEqual(len(out), 11)
        self.assertTrue(out[-1].startswith("w0 w1 "))

    def test_no_cut_through_long_thinking_shows_a_secret(self) -> None:
        for line in SECRET_LINES:
            for cut in range(len(line) + 1):
                out: list[str] = []
                live = LiveThinking(
                    out.append, clock=itertools.count(step=100).__next__
                )
                end = "\n" * (_KEPT_CHARS - (len(line) - cut))
                live("x " * (_KEPT_CHARS // 2))
                live(
                    line + end
                )  # past twice the limit: the cut comes at this place in the line
                with self.subTest(line=line, cut=cut):
                    self.assertNotRegex("".join(out), HALF_KEY)

    def test_thinking_stops_showing_once_the_reply_shows(self) -> None:
        log, bus = EventLog(None, "s"), EventBus()
        log.set_live_listener(bus.publish_live)
        state = SimpleNamespace(
            events=ChatEvents(log, Path.cwd()), backend_id="ollama", params=None
        )
        with model_span(
            state, messages=1, tools=0, max_new_tokens=1, temperature=0
        ) as call:
            call.live_thinking("Let me see ")
            self.assertEqual(
                bus.read_live(0, 0)[1][0]["data"],
                {"text": "", "thinking": "Let me see"},
            )
            call.live("Hello ")
            time.sleep(0.12)
            call.live_thinking("more ")
            self.assertEqual(bus.read_live(0, 0)[1][0]["data"], {"text": "Hello"})


@unittest.skipIf(sys.platform == "win32", "Windows does not show output early")
class CommandOutputTests(unittest.TestCase):
    SCRIPT = "echo one; sleep 0.8; echo two; echo problem >&2; exit 3"

    def test_output_shows_while_the_command_runs_and_the_result_is_the_same(
        self,
    ) -> None:
        def pipes() -> tuple[int, str]:
            return popen_captured(
                ["sh", "-c", self.SCRIPT], cwd=Path.cwd(), timeout_s=20, isolate=True
            )

        def terminal() -> tuple[int, str]:
            return ShellSession()._run_pty(["sh", "-c", self.SCRIPT], timeout_s=20)

        for run in (pipes, terminal):
            with self.subTest(run.__name__):
                seen: list[tuple[float, str]] = []
                started = time.monotonic()
                show = LiveOutput(
                    lambda text, seen=seen: seen.append((time.monotonic(), text))
                )
                with live_output(show):
                    watched = run()
                ended = time.monotonic()
                self.assertEqual(seen[0][1], "one")
                self.assertLess(seen[0][0] - started, ended - started - 0.2)
                self.assertEqual(watched, run())
                self.assertEqual(watched[0], 3)

    def test_the_last_piece_before_a_pause_is_not_kept_back(self) -> None:
        for name in ("pipes", "terminal"):
            seen: list[str] = []
            script = "echo a; sleep 0.1; echo b; sleep 0.1; echo c; sleep 1"
            with self.subTest(name), live_output(LiveOutput(seen.append)):
                if name == "pipes":
                    popen_captured(["sh", "-c", script], cwd=Path.cwd(), timeout_s=20)
                else:
                    ShellSession()._run_pty(["sh", "-c", script], timeout_s=20)
                self.assertEqual(seen[-1], "a\nb\nc")

    def test_a_watched_command_still_ends_at_its_time_limit(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            late = Path(folder) / "late"
            script = f"(sleep 1.2; touch '{late}') & echo x; wait"
            started = time.monotonic()
            with live_output(lambda *_streams: None):
                code, text = popen_captured(
                    ["sh", "-c", script], cwd=Path(folder), timeout_s=0.6, isolate=True
                )
            self.assertLess(time.monotonic() - started, 1.1)
            self.assertEqual((code, "timed out" in text), (124, True))
            time.sleep(1)
            self.assertFalse(late.exists(), "the command's child survived")

    def test_a_lot_of_output_arrives_whole(self) -> None:
        script = "import sys; sys.stdout.write('x' * 5_000_000); sys.stderr.write('y' * 200_000)"
        with live_output(lambda *_streams: None):
            code, text = popen_captured(
                [sys.executable, "-c", script], cwd=Path.cwd(), timeout_s=30
            )
        self.assertEqual((code, len(text)), (0, 5_200_000))

    def test_without_a_watcher_the_time_limit_is_the_same(self) -> None:
        self.assertIsNone(live_output_sink())
        with self.assertRaises(subprocess.TimeoutExpired):
            from integrations.shell.live_output import communicate

            proc = subprocess.Popen(["sleep", "5"], stdout=subprocess.PIPE, text=True)
            self.addCleanup(proc.wait)
            self.addCleanup(proc.kill)
            self.addCleanup(proc.stdout.close)
            communicate(proc, 0.1, None)


class ToolPartialTests(unittest.TestCase):
    def setUp(self) -> None:
        self.log, self.bus = EventLog(None, "s"), EventBus()
        self.state = SimpleNamespace(events=ChatEvents(self.log, Path.cwd()))

    def test_updates_carry_the_span_of_the_call(self) -> None:
        with live_tool_output(self.state, "t"):
            self.assertIsNone(live_output_sink(), "nobody watches yet")
        self.log.set_live_listener(self.bus.publish_live)
        with live_tool_output(self.state, "t"):
            live_output_sink()(b"out \n", b"err \n")
        self.assertIsNone(live_output_sink())
        [update] = self.bus.read_live(0, 0)[1]
        self.assertEqual((update["type"], update["span_id"]), ("tool.partial", "t"))
        self.assertEqual(update["data"], {"text": "out\nerr"})

    def test_the_bus_keeps_one_update_for_each_call_until_its_record(self) -> None:
        def update(span: str, text: str) -> dict:
            return {"type": "tool.partial", "span_id": span, "data": {"text": text}}

        for item in (update("a", "1"), update("b", "1"), update("a", "2")):
            self.bus.publish_live(item)
        count, updates = self.bus.read_live(0, 0)
        self.assertEqual(updates, [update("b", "1"), update("a", "2")])
        self.assertEqual(self.bus.read_live(count, 0), (count, []))
        self.bus.publish({"seq": 1, "type": "tool.call", "span_id": "a"})
        self.bus.publish_live(update("b", "2"))
        self.assertEqual(self.bus.read_live(count, 0), (count, []), "after record 1")
        self.assertEqual(self.bus.read_live(count, 1), (4, [update("b", "2")]))
        self.bus.publish({"seq": 2, "type": "turn.end", "span_id": "x"})
        self.assertEqual(self.bus.read_live(0, 2), (4, []))


if __name__ == "__main__":
    unittest.main()
