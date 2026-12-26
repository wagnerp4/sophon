"""Runs the workspace page's JavaScript checks (reducer and SSE parser) when node is installed."""

from __future__ import annotations

import shutil
import subprocess
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


class UiScriptTests(unittest.TestCase):
    def test_reducer_and_frame_parser(self) -> None:
        node = shutil.which("node")
        if node is None:
            self.skipTest(
                "node is not installed; the page's JavaScript checks did not run"
            )
        result = subprocess.run(
            [node, str(ROOT / "tests" / "js" / "serve_ui_check.mjs")],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        self.assertEqual(result.returncode, 0, result.stderr or result.stdout)


if __name__ == "__main__":
    unittest.main()
