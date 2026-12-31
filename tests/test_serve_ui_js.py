"""Runs the workspace page's JavaScript checks (reducer and SSE parser) when node is installed."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class UiScriptTests(unittest.TestCase):
    def _run(self, name: str) -> None:
        node = shutil.which("node")
        if node is None:
            self.skipTest(
                "node is not installed; the page's JavaScript checks did not run"
            )
        result = subprocess.run(
            [node, str(ROOT / "tests" / "js" / name)],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)

    def test_reducer_and_frame_parser(self) -> None:
        self._run("serve_ui_check.mjs")

    def test_a_menu_works_with_the_mouse(self) -> None:
        self._run("serve_menu_check.mjs")

    def test_the_settings_dialog(self) -> None:
        self._run("serve_settings_check.mjs")

    def test_attached_files(self) -> None:
        self._run("serve_attach_check.mjs")

    def test_dictation(self) -> None:
        self._run("serve_dictate_check.mjs")

    def test_reading_aloud(self) -> None:
        self._run("serve_speak_check.mjs")

    def test_conversation(self) -> None:
        self._run("serve_talk_check.mjs")

    def test_the_message_that_waits(self) -> None:
        self._run("serve_queue_check.mjs")

    def test_file_suggestions(self) -> None:
        self._run("serve_mentions_check.mjs")

    def test_telling_that_a_chat_is_ready(self) -> None:
        self._run("serve_tell_check.mjs")

    def test_find(self) -> None:
        self._run("serve_find_check.mjs")

    def test_file(self) -> None:
        self._run("serve_file_check.mjs")

    def test_work(self) -> None:
        self._run("serve_work_check.mjs")

    def test_edit(self) -> None:
        self._run("serve_edit_check.mjs")

    def test_commands(self) -> None:
        self._run("serve_commands_check.mjs")


if __name__ == "__main__":
    unittest.main()
