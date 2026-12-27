"""Window size and position: defaults, validation, atomic save, and the per-project lock path."""

from __future__ import annotations

import json
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.native.state import (
    DEFAULT_SIZE,
    WindowGeometry,
    load_geometry,
    lock_path_for,
    save_geometry,
)


class GeometryTests(unittest.TestCase):
    def setUp(self) -> None:
        self._dir = tempfile.TemporaryDirectory()
        self.path = Path(self._dir.name) / "window.json"

    def tearDown(self) -> None:
        self._dir.cleanup()

    def test_a_missing_file_gives_the_default(self) -> None:
        self.assertEqual(load_geometry(self.path), WindowGeometry())
        self.assertEqual(WindowGeometry().width, DEFAULT_SIZE[0])

    def test_a_saved_geometry_round_trips(self) -> None:
        saved = WindowGeometry(width=1440, height=900, x=120, y=44)
        save_geometry(self.path, saved)
        self.assertEqual(load_geometry(self.path), saved)
        self.assertFalse(self.path.with_suffix(".json.tmp").exists())

    def test_saves_from_many_threads_leave_one_whole_file(self) -> None:
        def save(offset: int) -> None:
            for step in range(20):
                save_geometry(self.path, WindowGeometry(x=offset * 1000 + step, y=0))

        with ThreadPoolExecutor(8) as pool:
            list(pool.map(save, range(8)))
        self.assertIsNotNone(load_geometry(self.path).x)

    def test_a_size_without_a_position_is_kept(self) -> None:
        self.path.write_text(
            json.dumps({"width": 1100, "height": 700, "x": None, "y": None})
        )
        self.assertEqual(load_geometry(self.path), WindowGeometry(1100, 700))

    def test_fractions_from_an_earlier_version_are_rounded(self) -> None:
        self.path.write_text(
            '{"width": 1100.0, "height": 720.4, "x": 224.0, "y": 129.7}',
            encoding="utf-8",
        )
        self.assertEqual(load_geometry(self.path), WindowGeometry(1100, 720, 224, 130))

    def test_infinite_and_deeply_nested_values_fall_back_to_the_default(self) -> None:
        for text in (
            '{"width": Infinity, "height": NaN, "x": 1, "y": 1}',
            "[" * 100_000,
        ):
            with self.subTest(text=text[:20]):
                self.path.write_text(text, encoding="utf-8")
                self.assertEqual(load_geometry(self.path), WindowGeometry())

    def test_a_damaged_file_falls_back_to_the_default(self) -> None:
        self.path.write_text("{not json")
        with self.assertLogs("cli.native.state", level="WARNING"):
            self.assertEqual(load_geometry(self.path), WindowGeometry())

    def test_values_out_of_range_fall_back_to_the_default(self) -> None:
        cases = [
            {"width": 10, "height": 700, "x": None, "y": None},
            {"width": 1100, "height": 10**9, "x": None, "y": None},
            {"width": True, "height": 700, "x": None, "y": None},
            {"width": 1100, "height": 700, "x": "left", "y": 0},
            {"width": 1100, "height": 700, "x": 5, "y": None},
            ["not", "an", "object"],
        ]
        for raw in cases:
            with self.subTest(raw=raw):
                self.path.write_text(json.dumps(raw))
                with self.assertLogs("cli.native.state", level="WARNING"):
                    self.assertEqual(load_geometry(self.path), WindowGeometry())

    def test_the_lock_path_is_per_project_and_stable(self) -> None:
        state = Path("/state")
        first = lock_path_for(Path("/work/a"), state)
        self.assertEqual(first, lock_path_for(Path("/work/a"), state))
        self.assertNotEqual(first, lock_path_for(Path("/work/b"), state))
        self.assertEqual(first.parent, state / "locks")


if __name__ == "__main__":
    unittest.main()
