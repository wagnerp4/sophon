"""Esc and Ctrl+C during a turn: the key decoder, the terminal watch, and what the view does."""

from __future__ import annotations

import io
import os
import select
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.inline_keys import CTRL_C, ESC, KeyWatcher, key_for, watch_supported
from cli.inline_model import InlineModel
from cli.inline_view import InlineView


class KeyForTests(unittest.TestCase):
    def test_a_lone_escape_byte_is_esc(self) -> None:
        self.assertEqual(key_for(b"\x1b"), ESC)

    def test_arrow_keys_and_other_sequences_are_not_esc(self) -> None:
        self.assertIsNone(key_for(b"\x1b[A"))
        self.assertIsNone(key_for(b"\x1bOP"))

    def test_ctrl_c_anywhere_in_a_read(self) -> None:
        self.assertEqual(key_for(b"\x03"), CTRL_C)
        self.assertEqual(key_for(b"ab\x03"), CTRL_C)

    def test_ordinary_text_is_no_key(self) -> None:
        self.assertIsNone(key_for(b"hello\n"))


@unittest.skipUnless(os.name == "posix", "the key watch needs a POSIX terminal")
class KeyWatcherOnPtyTests(unittest.TestCase):
    def setUp(self) -> None:
        self.master, self.slave = os.openpty()
        self.addCleanup(os.close, self.master)
        self.addCleanup(os.close, self.slave)

    def _wait_for(self, seen: list[str], count: int) -> None:
        deadline = time.monotonic() + 3
        while len(seen) < count and time.monotonic() < deadline:
            time.sleep(0.01)

    def test_esc_and_ctrl_c_are_passed_on_and_the_terminal_is_restored(self) -> None:
        import termios

        before = termios.tcgetattr(self.slave)
        seen: list[str] = []
        watcher = KeyWatcher(self.slave, seen.append)
        watcher.start()
        try:
            self.assertEqual(termios.tcgetattr(self.slave)[3] & termios.ISIG, 0)
            os.write(self.master, b"\x1b")
            self._wait_for(seen, 1)
            os.write(self.master, b"\x03")
            self._wait_for(seen, 2)
        finally:
            watcher.stop()
        self.assertEqual(seen, [ESC, CTRL_C])
        # macOS sets PENDIN when canonical mode returns until the next input.
        # Exercise that input before comparing every restored terminal setting.
        os.write(self.master, b"ok\n")
        self.assertTrue(select.select([self.slave], [], [], 3)[0])
        self.assertEqual(os.read(self.slave, 3), b"ok\n")
        self.assertEqual(termios.tcgetattr(self.slave), before)

    def test_watch_supported_needs_a_terminal(self) -> None:
        self.assertTrue(watch_supported(self.slave))
        self.assertFalse(watch_supported(None))
        read_end, write_end = os.pipe()
        self.addCleanup(os.close, read_end)
        self.addCleanup(os.close, write_end)
        self.assertFalse(watch_supported(read_end))


class ModelStoppingTests(unittest.TestCase):
    def test_a_stop_request_shows_stopping_until_the_turn_closes(self) -> None:
        model = InlineModel(unicode=False)
        model.apply(
            {"type": "turn.start", "span_id": "t", "ts": "2026-12-27T10:00:00Z"}
        )
        model.apply(
            {
                "type": "model.request",
                "span_id": "m",
                "parent_span_id": "t",
                "ts": "2026-12-27T10:00:00Z",
                "data": {},
            }
        )
        model.request_stop()
        words = [line.word for line in model.live(0.0)]
        self.assertIn("stopping…", words)
        self.assertIn(
            "ctrl+c again to stop now", " ".join(line.text for line in model.live(0.0))
        )
        model.apply(
            {
                "type": "run.end",
                "span_id": "r",
                "parent_span_id": "t",
                "ts": "2026-12-27T10:00:01Z",
                "data": {"status": "cancelled"},
            }
        )
        self.assertNotIn("stopping…", [line.word for line in model.live(1.0)])

    def test_the_stop_hint_names_the_keys_the_view_watches(self) -> None:
        model = InlineModel(unicode=False, stop_hint="esc or ctrl+c")
        model.apply(
            {"type": "turn.start", "span_id": "t", "ts": "2026-12-27T10:00:00Z"}
        )
        model.apply(
            {
                "type": "model.request",
                "span_id": "m",
                "parent_span_id": "t",
                "ts": "2026-12-27T10:00:00Z",
                "data": {},
            }
        )
        texts = " ".join(line.text for line in model.live(0.5))
        self.assertIn("esc or ctrl+c to stop", texts)


class ViewStopTests(unittest.TestCase):
    def _view(self) -> InlineView:
        return InlineView(
            io.StringIO(),
            env={"NO_COLOR": "1"},
            ansi=False,
            prompt_tty=False,
            encoding="utf-8",
            clock=lambda: 0.0,
            branch_of=lambda _root: None,
        )

    def test_the_first_key_sets_the_stop_event_once(self) -> None:
        view = self._view()
        cancel = threading.Event()
        view._cancel = cancel
        view._on_key(ESC)
        self.assertTrue(cancel.is_set())
        self.assertTrue(view.model.stopping)
        view._on_key(ESC)  # a second Esc changes nothing

    def test_a_second_ctrl_c_sends_sigint_to_stop_now(self) -> None:
        view = self._view()
        view._cancel = threading.Event()
        view._on_key(ESC)
        with mock.patch("cli.inline_view.os.kill") as kill:
            view._on_key(CTRL_C)
        kill.assert_called_once()
        self.assertEqual(kill.call_args.args[0], os.getpid())

    def test_a_key_with_no_turn_running_does_nothing(self) -> None:
        view = self._view()
        view._on_key(ESC)
        self.assertFalse(view.model.stopping)


if __name__ == "__main__":
    unittest.main()
