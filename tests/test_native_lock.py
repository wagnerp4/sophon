"""The project lock: a second holder is refused, and the lock is free again after release."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.native.lock import ProjectAlreadyOpen, project_lock


def _take_lock(path: Path) -> None:
    with project_lock(path):
        pass


@unittest.skipIf(os.name == "nt", "the lock test uses POSIX flock semantics")
class ProjectLockTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.path = Path(self._dir.name) / "locks" / "one.lock"

    def tearDown(self) -> None:
        self._dir.cleanup()

    def test_a_second_holder_is_refused_while_the_first_holds_it(self) -> None:
        with project_lock(self.path):
            self.assertRaises(ProjectAlreadyOpen, _take_lock, self.path)

    def test_the_lock_is_free_after_release(self) -> None:
        with project_lock(self.path):
            pass
        with project_lock(self.path):
            pass

    def test_the_lock_file_names_the_holder_process(self) -> None:
        with project_lock(self.path):
            self.assertEqual(
                self.path.read_text(encoding="utf-8").strip(), str(os.getpid())
            )


if __name__ == "__main__":
    unittest.main()
