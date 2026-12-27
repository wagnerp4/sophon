"""Recent projects: most recent first, no repeats, only folders that exist, and damaged files ignored."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.native.recent import MAX_RECENT, load_recent, remember


class RecentTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.root = Path(self._dir.name).resolve()
        self.path = self.root / "state" / "recent.json"

    def tearDown(self) -> None:
        self._dir.cleanup()

    def _folder(self, name: str) -> Path:
        folder = self.root / name
        folder.mkdir(exist_ok=True)
        return folder

    def test_the_latest_project_is_first_and_repeats_move_up(self) -> None:
        a, b = self._folder("a"), self._folder("b")
        remember(self.path, a)
        remember(self.path, b)
        remember(self.path, a)
        self.assertEqual(load_recent(self.path), [a, b])

    def test_the_list_is_capped(self) -> None:
        for index in range(MAX_RECENT + 3):
            remember(self.path, self._folder(f"p{index}"))
        self.assertEqual(len(load_recent(self.path)), MAX_RECENT)

    def test_a_folder_that_no_longer_exists_is_skipped(self) -> None:
        a, b = self._folder("a"), self._folder("b")
        remember(self.path, a)
        remember(self.path, b)
        b.rmdir()
        self.assertEqual(load_recent(self.path), [a])

    def test_a_missing_file_is_an_empty_list(self) -> None:
        self.assertEqual(load_recent(self.path), [])

    def test_a_damaged_file_is_logged_and_ignored(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text("{oops", encoding="utf-8")
        with self.assertLogs("cli.native.recent", level="WARNING"):
            self.assertEqual(load_recent(self.path), [])

    def test_a_file_that_is_not_a_list_is_ignored(self) -> None:
        self.path.parent.mkdir(parents=True)
        self.path.write_text('{"a": 1}', encoding="utf-8")
        with self.assertLogs("cli.native.recent", level="WARNING"):
            self.assertEqual(load_recent(self.path), [])


if __name__ == "__main__":
    unittest.main()
