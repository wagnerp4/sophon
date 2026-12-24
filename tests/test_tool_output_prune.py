"""Saved shell output is pruned by age and total size, and never the files this process wrote."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell import output_prune
from integrations.shell.output_prune import (
    max_age_days,
    max_total_bytes,
    prune_tool_output,
    remember_session_output,
)
from integrations.shell.runner import ShellSession

_DAY = 86_400.0
_NOW = 2_000_000_000.0


def _make(
    directory: Path, name: str, size: int, age_days: float, base: float = _NOW
) -> Path:
    path = directory / name
    path.write_bytes(b"x" * size)
    os.utime(path, (base - age_days * _DAY, base - age_days * _DAY))
    return path


class PruneTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.directory = Path(self._tmp.name)
        self.addCleanup(output_prune._session_outputs.clear)

    def test_files_older_than_the_age_limit_are_removed(self) -> None:
        old = _make(self.directory, "shell-1.txt", 10, age_days=20)
        fresh = _make(self.directory, "shell-2.txt", 10, age_days=1)
        report = prune_tool_output(
            self.directory, max_age_days=14, max_total_bytes=None, now=_NOW
        )
        self.assertFalse(old.exists())
        self.assertTrue(fresh.exists())
        self.assertEqual(report.removed, (old,))
        self.assertEqual(report.freed_bytes, 10)

    def test_size_cap_removes_the_oldest_first_until_within_the_cap(self) -> None:
        oldest = _make(self.directory, "shell-1.txt", 100, age_days=3)
        middle = _make(self.directory, "shell-2.txt", 100, age_days=2)
        newest = _make(self.directory, "shell-3.txt", 100, age_days=1)
        prune_tool_output(
            self.directory, max_age_days=None, max_total_bytes=250, now=_NOW
        )
        self.assertFalse(oldest.exists())
        self.assertTrue(middle.exists())
        self.assertTrue(newest.exists())

    def test_a_file_this_process_wrote_is_never_removed(self) -> None:
        own = _make(self.directory, "shell-1.txt", 100, age_days=90)
        other = _make(self.directory, "shell-2.txt", 100, age_days=80)
        remember_session_output(own)
        report = prune_tool_output(
            self.directory, max_age_days=14, max_total_bytes=50, now=_NOW
        )
        self.assertTrue(own.exists())
        self.assertFalse(other.exists())
        self.assertEqual(report.removed, (other,))

    def test_only_shell_output_files_are_touched(self) -> None:
        notes = self.directory / "notes.txt"
        notes.write_text("keep", encoding="utf-8")
        nested = self.directory / "shell-dir"
        nested.mkdir()
        os.utime(notes, (_NOW - 90 * _DAY, _NOW - 90 * _DAY))
        prune_tool_output(self.directory, max_age_days=1, max_total_bytes=1, now=_NOW)
        self.assertTrue(notes.exists())
        self.assertTrue(nested.is_dir())

    def test_a_missing_folder_is_an_empty_report(self) -> None:
        report = prune_tool_output(
            self.directory / "absent", max_age_days=1, max_total_bytes=1, now=_NOW
        )
        self.assertEqual(report.removed, ())

    def test_no_limits_removes_nothing(self) -> None:
        kept = _make(self.directory, "shell-1.txt", 100, age_days=900)
        prune_tool_output(
            self.directory, max_age_days=None, max_total_bytes=None, now=_NOW
        )
        self.assertTrue(kept.exists())


class SettingsTests(unittest.TestCase):
    def test_defaults_when_unset(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(output_prune.MAX_AGE_DAYS_ENV, None)
            os.environ.pop(output_prune.MAX_TOTAL_MB_ENV, None)
            self.assertEqual(max_age_days(), output_prune.DEFAULT_MAX_AGE_DAYS)
            self.assertEqual(max_total_bytes(), 200 * 1024 * 1024)

    def test_zero_turns_a_limit_off(self) -> None:
        env = {
            output_prune.MAX_AGE_DAYS_ENV: "0",
            output_prune.MAX_TOTAL_MB_ENV: "0",
        }
        with mock.patch.dict(os.environ, env):
            self.assertIsNone(max_age_days())
            self.assertIsNone(max_total_bytes())

    def test_invalid_or_negative_values_fall_back_to_the_default(self) -> None:
        env = {
            output_prune.MAX_AGE_DAYS_ENV: "soon",
            output_prune.MAX_TOTAL_MB_ENV: "-5",
        }
        with mock.patch.dict(os.environ, env):
            self.assertEqual(max_age_days(), output_prune.DEFAULT_MAX_AGE_DAYS)
            self.assertEqual(max_total_bytes(), 200 * 1024 * 1024)


class WriteTriggersPruneTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.addCleanup(output_prune._session_outputs.clear)
        self.root = Path(self._tmp.name)
        self.session = ShellSession(cwd=self.root)
        self.session.sandbox_workspace = self.root
        self.directory = self.root / ".sophon" / "tool-output"
        self.directory.mkdir(parents=True)

    def test_saving_a_long_output_prunes_older_files_and_keeps_its_own(self) -> None:
        # The write path prunes against the wall clock, so the stale file is dated from it.
        stale = _make(
            self.directory, "shell-1.txt", 5_000, age_days=100, base=time.time()
        )
        env = {output_prune.MAX_TOTAL_MB_ENV: "0.004"}  # about 4,194 bytes
        with mock.patch.dict(os.environ, env):
            out = self.session._fit("z" * 20_000)
        self.assertFalse(stale.exists())
        saved = list(self.directory.glob("shell-*.txt"))
        self.assertEqual(len(saved), 1)
        self.assertIn(str(saved[0]), out)


if __name__ == "__main__":
    unittest.main()
