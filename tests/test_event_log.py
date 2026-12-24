"""The JSONL event writer: file shape, crash safety, redaction, caps, and the on/off switch."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.host.event_log import (
    MAX_TEXT_CHARS,
    SCHEMA_VERSION,
    EventLog,
    capped_text,
    event_log_path_from_env,
    read_events,
    redact_value,
)


class EventLogFileTests(unittest.TestCase):
    def test_lines_carry_common_fields_and_monotonic_seq(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            log = EventLog(Path(tmp) / "e.jsonl", "sess-1")
            log.emit("a", span_id="s1")
            log.emit("b", span_id="s2", parent_span_id="s1", data={"x": 1})
            log.close()
            events = read_events(Path(tmp) / "e.jsonl")
        self.assertEqual([e["seq"] for e in events], [1, 2])
        for event in events:
            self.assertEqual(event["schema"], SCHEMA_VERSION)
            self.assertEqual(event["session_id"], "sess-1")
            self.assertTrue(event["ts"].endswith("+00:00"))
        self.assertEqual(events[1]["parent_span_id"], "s1")
        self.assertEqual(events[1]["data"], {"x": 1})

    def test_append_keeps_earlier_lines(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "e.jsonl"
            first = EventLog(path, "one")
            first.emit("a")
            first.close()
            second = EventLog(path, "two")
            second.emit("b")
            second.close()
            events = read_events(path)
        self.assertEqual([e["session_id"] for e in events], ["one", "two"])

    def test_closed_log_ignores_further_events(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "e.jsonl"
            log = EventLog(path, "s")
            log.close()
            log.emit("late")
            self.assertEqual(read_events(path), [])


class CrashSafetyTests(unittest.TestCase):
    def test_hard_exit_mid_session_leaves_a_valid_prefix(self) -> None:
        """A real process dies with os._exit (no close, no flush of anything else)."""
        script = (
            "import os, sys\n"
            "from pathlib import Path\n"
            "from cli.host.event_log import EventLog\n"
            "log = EventLog(Path(sys.argv[1]), 'crash')\n"
            "for i in range(50):\n"
            "    log.emit('tool.call', span_id=str(i), data={'result': 'x' * (i * 300)})\n"
            "# Half of a line, as if the kill landed inside the write.\n"
            'log._file.write(\'{"schema":1,"seq":51,"ty\')\n'
            "log._file.flush()\n"
            "os._exit(0)\n"
        )
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "crash.jsonl"
            env = dict(os.environ, PYTHONPATH=str(_SRC))
            proc = subprocess.run(
                [sys.executable, "-c", script, str(path)],
                env=env,
                capture_output=True,
                text=True,
                timeout=60,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, proc.stderr)
            raw_lines = path.read_text(encoding="utf-8").split("\n")
            complete = [line for line in raw_lines[:-1] if line]
            for line in complete:
                json.loads(line)  # every finished line is a JSON object on its own
            events = read_events(path)
        self.assertEqual(len(events), 50)
        self.assertEqual([e["seq"] for e in events], list(range(1, 51)))

    def test_torn_tail_is_dropped_but_middle_damage_raises(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "torn.jsonl"
            good = json.dumps({"schema": 1, "seq": 1, "type": "a", "data": {}})
            path.write_text(good + "\n" + '{"schema":1,"se', encoding="utf-8")
            self.assertEqual(len(read_events(path)), 1)
            path.write_text('{"broken\n' + good + "\n", encoding="utf-8")
            with self.assertRaises(ValueError):
                read_events(path)


class RedactionTests(unittest.TestCase):
    def test_secret_keys_are_masked_and_token_counts_kept(self) -> None:
        value = {
            "api_key": "anything",
            "Authorization": "Basic abc",
            "access_token": "t0k",
            "password": "hunter2",
            "prompt_tokens": 120,
            "max_tokens": 512,
            "name": "read_file",
        }
        out = redact_value(value)
        self.assertEqual(out["api_key"], "[redacted]")
        self.assertEqual(out["Authorization"], "[redacted]")
        self.assertEqual(out["access_token"], "[redacted]")
        self.assertEqual(out["password"], "[redacted]")
        self.assertEqual(out["prompt_tokens"], 120)
        self.assertEqual(out["max_tokens"], 512)
        self.assertEqual(out["name"], "read_file")

    def test_secret_shaped_strings_are_masked_in_nested_values(self) -> None:
        out = redact_value(
            {
                "args": {"cmd": "curl -H 'Bearer abc.def-123' key=sk-abcdefghijklmnop"},
                "list": ["ghp_abcdefghijklmnop", "fine"],
            }
        )
        text = json.dumps(out)
        self.assertNotIn("abcdefghijklmnop", text)
        self.assertNotIn("abc.def-123", text)
        self.assertIn("fine", text)

    def test_non_finite_floats_become_null_so_lines_stay_valid_json(self) -> None:
        self.assertIsNone(redact_value(float("nan")))
        self.assertIsNone(redact_value(float("inf")))


class CapTests(unittest.TestCase):
    def test_long_result_is_cut_with_marker_and_flags(self) -> None:
        body = "a" * (MAX_TEXT_CHARS + 500)
        out = capped_text(body)
        self.assertTrue(out["truncated"])
        self.assertEqual(out["chars"], MAX_TEXT_CHARS + 500)
        self.assertIn("[truncated: 500 chars omitted]", out["text"])
        self.assertLessEqual(len(out["text"]), MAX_TEXT_CHARS + 60)

    def test_short_result_is_whole(self) -> None:
        out = capped_text("ok")
        self.assertEqual(out, {"text": "ok", "truncated": False, "chars": 2})


class SwitchTests(unittest.TestCase):
    def test_off_values_disable_the_log(self) -> None:
        for raw in ("0", "false", "OFF", "no"):
            with (
                self.subTest(raw=raw),
                mock.patch.dict(os.environ, {"SOPHON_EVENT_LOG": raw}),
            ):
                self.assertIsNone(event_log_path_from_env("s"))

    def test_a_path_value_is_the_log_file(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            target = Path(tmp) / "custom.jsonl"
            with mock.patch.dict(os.environ, {"SOPHON_EVENT_LOG": str(target)}):
                self.assertEqual(event_log_path_from_env("s"), target)

    def test_default_location_is_the_chat_logs_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            env = mock.patch.dict(os.environ, {"SOPHON_EVENT_LOG": ""})
            logs_dir = mock.patch(
                "utils.device.env_bootstrap.sophon_chat_logs_dir",
                return_value=Path(tmp),
            )
            with env, logs_dir:
                self.assertEqual(
                    event_log_path_from_env("abc"), Path(tmp) / "events-abc.jsonl"
                )


if __name__ == "__main__":
    unittest.main()
