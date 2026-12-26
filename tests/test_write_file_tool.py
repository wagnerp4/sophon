"""The write_file tool: what a call writes, the size cap, the switches, and what the log may keep."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell.refusal import ROOT_CREATE
from integrations.shell.tools import TASK_WRITE_TIP
from integrations.shell.write_file import (
    DEFAULT_MAX_BYTES,
    MAX_BYTES_ENV,
    TOOL_ENV,
    WRITE_FILE,
    WRITE_FILE_TIP,
    WRITE_FILE_TOOL,
    execute_write_file,
    loggable_args,
    parse_switch,
    resolve_write_tool,
    task_write_default,
    task_write_tip,
    write_max_bytes,
)


class ToolCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="write-tool-")
        self.root = Path(self._tmp.name) / "project"
        self.root.mkdir()
        (self.root / "src").mkdir()
        self.session = SimpleNamespace(
            cwd=self.root,
            sandbox_mode="workspace-write",
            sandbox_workspace=self.root,
            sandbox_root_create=False,
            last_refusal=None,
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def write(self, path: str, content: str, *, max_bytes: int = DEFAULT_MAX_BYTES):
        return execute_write_file(
            self.session, {"path": path, "content": content}, max_bytes=max_bytes
        )


class WriteTests(ToolCase):
    def test_a_new_file_gets_its_bytes_and_the_created_verb(self) -> None:
        outcome = self.write("src/app.py", "a = 1\nb = 2\n")
        self.assertEqual(outcome.text, "wrote 12 bytes to src/app.py (created)")
        self.assertEqual(outcome.outcome, "created")
        self.assertEqual((self.root / "src" / "app.py").read_bytes(), b"a = 1\nb = 2\n")

    def test_line_breaks_are_written_as_given(self) -> None:
        self.write("src/crlf.txt", "one\r\ntwo\r\n")
        self.assertEqual(
            (self.root / "src" / "crlf.txt").read_bytes(), b"one\r\ntwo\r\n"
        )

    def test_a_literal_backslash_n_stays_two_characters(self) -> None:
        self.write("src/literal.txt", "a\\nb\n")
        self.assertEqual((self.root / "src" / "literal.txt").read_bytes(), b"a\\nb\n")

    def test_an_existing_file_is_overwritten_and_says_replaced(self) -> None:
        (self.root / "src" / "app.py").write_text("old\n", encoding="utf-8")
        outcome = self.write("src/app.py", "new\n")
        self.assertEqual(outcome.outcome, "replaced")
        self.assertTrue(outcome.text.endswith("(replaced)"))
        self.assertEqual(
            (self.root / "src" / "app.py").read_text(encoding="utf-8"), "new\n"
        )

    def test_missing_folders_are_created_inside_the_project(self) -> None:
        outcome = self.write("src/deep/er/mod.py", "x\n")
        self.assertEqual(outcome.outcome, "created")
        self.assertTrue((self.root / "src" / "deep" / "er" / "mod.py").is_file())

    def test_an_empty_file_is_a_valid_write(self) -> None:
        outcome = self.write("src/empty.txt", "")
        self.assertEqual(outcome.text, "wrote 0 bytes to src/empty.txt (created)")

    def test_a_write_through_a_file_that_is_not_a_folder_fails_cleanly(self) -> None:
        (self.root / "src" / "file.txt").write_text("x", encoding="utf-8")
        outcome = self.write("src/file.txt/inner.txt", "x")
        self.assertEqual(outcome.outcome, "error")
        self.assertTrue(outcome.text.startswith("error: write_file: could not write:"))
        self.assertIsNone(self.session.last_refusal)


class CapTests(ToolCase):
    def test_content_over_the_cap_is_refused_with_the_numbers(self) -> None:
        outcome = self.write("src/big.txt", "x" * 11, max_bytes=10)
        self.assertEqual(outcome.outcome, "error")
        self.assertEqual(
            outcome.text,
            f"error: write_file: content is 11 bytes; the cap is 10 bytes ({MAX_BYTES_ENV})",
        )
        self.assertFalse((self.root / "src" / "big.txt").exists())
        self.assertIsNone(self.session.last_refusal)

    def test_content_at_the_cap_is_written(self) -> None:
        self.assertEqual(
            self.write("src/ok.txt", "x" * 10, max_bytes=10).outcome, "created"
        )

    def test_the_cap_counts_utf8_bytes_not_characters(self) -> None:
        outcome = self.write("src/e.txt", "é" * 6, max_bytes=11)  # 12 bytes
        self.assertEqual(outcome.outcome, "error")

    def test_a_lone_surrogate_is_not_valid_utf8(self) -> None:
        outcome = self.write("src/bad.txt", "\ud800")
        self.assertEqual(outcome.outcome, "error")
        self.assertIn("not valid UTF-8", outcome.text)

    def test_the_default_cap_is_256_kib_unless_the_environment_sets_one(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(MAX_BYTES_ENV, None)
            self.assertEqual(write_max_bytes(), 256 * 1024)
        with mock.patch.dict(os.environ, {MAX_BYTES_ENV: "4096"}):
            self.assertEqual(write_max_bytes(), 4096)

    def test_a_cap_that_is_not_a_positive_number_is_an_error(self) -> None:
        for raw in ("0", "-5", "lots", "1.5"):
            with (
                self.subTest(raw=raw),
                mock.patch.dict(os.environ, {MAX_BYTES_ENV: raw}),
            ):
                self.assertRaises(ValueError, write_max_bytes)


class RefusalTests(ToolCase):
    def test_a_policy_refusal_gets_the_harness_line_and_is_left_for_the_guard(
        self,
    ) -> None:
        outcome = self.write("answer.txt", "42\n")
        self.assertEqual(outcome.outcome, "refused")
        self.assertEqual(outcome.reason, ROOT_CREATE)
        self.assertTrue(
            outcome.text.startswith(
                "error: write_file refused: a new entry in the project root"
            )
        )
        self.assertIn("harness: sandbox rule root-create:", outcome.text)
        self.assertEqual(self.session.last_refusal.rule, ROOT_CREATE)
        self.assertFalse((self.root / "answer.txt").exists())

    def test_a_write_that_succeeds_clears_the_last_refusal(self) -> None:
        self.write("answer.txt", "x")
        self.write("src/ok.txt", "x")
        self.assertIsNone(self.session.last_refusal)


class EventFieldTests(ToolCase):
    def test_the_event_fields_name_the_path_size_outcome_and_reason(self) -> None:
        created = self.write("src/a.txt", "abc")
        self.assertEqual(
            created.event_fields(),
            {"path": "src/a.txt", "bytes": 3, "outcome": "created", "reason": ""},
        )
        refused = self.write("answer.txt", "abc")
        self.assertEqual(refused.event_fields()["bytes"], 0)
        self.assertEqual(refused.event_fields()["reason"], ROOT_CREATE)

    def test_the_logged_arguments_leave_the_content_out(self) -> None:
        logged = loggable_args(
            WRITE_FILE, {"path": "src/a.txt", "content": "secret body\n"}
        )
        self.assertEqual(logged, {"path": "src/a.txt", "content_bytes": 12})
        self.assertNotIn("content", logged)

    def test_other_tools_keep_their_arguments(self) -> None:
        args = {"command": "ls"}
        self.assertIs(loggable_args("shell_exec", args), args)


class SwitchTests(unittest.TestCase):
    def test_the_environment_default_is_off_unless_it_says_on(self) -> None:
        for raw, expected in (
            ("", False),
            ("0", False),
            ("off", False),
            ("1", True),
            ("ON", True),
            ("yes", True),
        ):
            with self.subTest(raw=raw), mock.patch.dict(os.environ, {TOOL_ENV: raw}):
                self.assertIs(task_write_default(), expected)
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(TOOL_ENV, None)
            self.assertFalse(task_write_default())

    def test_a_command_line_value_overrides_the_environment(self) -> None:
        with mock.patch.dict(os.environ, {TOOL_ENV: "1"}):
            self.assertFalse(resolve_write_tool("off"))
            self.assertTrue(resolve_write_tool(None))
        with mock.patch.dict(os.environ, {TOOL_ENV: "0"}):
            self.assertTrue(resolve_write_tool("on"))

    def test_a_switch_value_other_than_on_or_off_is_an_error(self) -> None:
        self.assertTrue(parse_switch("ON"))
        with self.assertRaises(ValueError):
            parse_switch("yes")

    def test_the_schema_requires_both_arguments_and_no_others(self) -> None:
        parameters = WRITE_FILE_TOOL["function"]["parameters"]
        self.assertEqual(WRITE_FILE_TOOL["function"]["name"], WRITE_FILE)
        self.assertEqual(sorted(parameters["required"]), ["content", "path"])
        self.assertFalse(parameters["additionalProperties"])

    def test_the_tip_names_the_tool_when_it_is_on_and_the_heredoc_tip_when_off(
        self,
    ) -> None:
        self.assertEqual(task_write_tip(True), (WRITE_FILE_TIP,))
        self.assertIn("write_file", WRITE_FILE_TIP)
        self.assertNotIn("<<", WRITE_FILE_TIP)
        self.assertEqual(task_write_tip(False), TASK_WRITE_TIP)


if __name__ == "__main__":
    unittest.main()
