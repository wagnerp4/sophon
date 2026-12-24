from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import yaml

from eval.agent.task import (
    AgentTask,
    load_agent_tasks,
    parse_task,
    safe_relative_path,
    select_tasks,
)


def _raw(**overrides: object) -> dict:
    data: dict = {
        "id": "edit-one",
        "kind": "file-edit",
        "description": "one edit",
        "instruction": "Edit notes.txt.",
        "smoke": True,
        "fixture": {"notes.txt": "old\n"},
        "checker": "import sys\nsys.exit(0)\n",
        "reference": {"notes.txt": "new\n"},
    }
    data.update(overrides)
    return data


def _write(folder: Path, name: str, data: dict) -> Path:
    path = folder / name
    path.write_text(yaml.safe_dump(data), encoding="utf-8")
    return path


class ParseTaskTests(unittest.TestCase):
    def test_valid_task_gets_defaults(self) -> None:
        task = parse_task(_raw(), Path("edit-one.yaml"))
        self.assertIsInstance(task, AgentTask)
        self.assertEqual(task.budget.max_rounds, 12)
        self.assertEqual(task.budget.timeout_s, 300.0)
        self.assertEqual(task.fixture, {"notes.txt": "old\n"})
        self.assertTrue(task.smoke)

    def test_budget_is_read_when_given(self) -> None:
        raw = _raw(budget={"max_rounds": 4, "timeout_s": 90})
        task = parse_task(raw, Path("edit-one.yaml"))
        self.assertEqual(task.budget.max_rounds, 4)
        self.assertEqual(task.budget.timeout_s, 90.0)

    def test_id_must_match_file_name(self) -> None:
        with self.assertRaisesRegex(ValueError, "must match the file name"):
            parse_task(_raw(), Path("other.yaml"))

    def test_unknown_kind_is_rejected(self) -> None:
        with self.assertRaisesRegex(ValueError, "kind must be one of"):
            parse_task(_raw(kind="chat"), Path("edit-one.yaml"))

    def test_missing_checker_is_rejected(self) -> None:
        raw = _raw()
        del raw["checker"]
        with self.assertRaisesRegex(ValueError, "checker"):
            parse_task(raw, Path("edit-one.yaml"))

    def test_smoke_must_be_boolean(self) -> None:
        with self.assertRaisesRegex(TypeError, "smoke must be true or false"):
            parse_task(_raw(smoke="yes"), Path("edit-one.yaml"))

    def test_budget_rejects_non_positive_values(self) -> None:
        with self.assertRaisesRegex(ValueError, "max_rounds"):
            parse_task(_raw(budget={"max_rounds": 0}), Path("edit-one.yaml"))
        with self.assertRaisesRegex(ValueError, "timeout_s"):
            parse_task(_raw(budget={"timeout_s": True}), Path("edit-one.yaml"))

    def test_fixture_paths_must_stay_inside_the_workdir(self) -> None:
        for bad in ("../escape.txt", "/etc/passwd", "~/x", "a/../../b"):
            with self.subTest(path=bad), self.assertRaises(ValueError):
                parse_task(_raw(fixture={bad: "x"}), Path("edit-one.yaml"))

    def test_fixture_text_must_be_a_string(self) -> None:
        with self.assertRaisesRegex(TypeError, "must be a string"):
            parse_task(_raw(fixture={"n.txt": 3}), Path("edit-one.yaml"))


class SafePathTests(unittest.TestCase):
    def test_nested_relative_path_is_kept(self) -> None:
        self.assertEqual(safe_relative_path("src/app.py", "p"), "src/app.py")

    def test_empty_path_is_rejected(self) -> None:
        with self.assertRaises(ValueError):
            safe_relative_path("  ", "p")


class LoadAndSelectTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self._tmp.name)
        _write(self.folder, "edit-one.yaml", _raw())
        _write(
            self.folder,
            "bug-two.yaml",
            _raw(id="bug-two", kind="bug-fix", smoke=False),
        )
        _write(
            self.folder,
            "read-three.yaml",
            _raw(id="read-three", kind="read-only", smoke=True),
        )

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_loads_sorted_by_id(self) -> None:
        tasks = load_agent_tasks(self.folder)
        self.assertEqual([t.id for t in tasks], ["bug-two", "edit-one", "read-three"])

    def test_missing_folder_is_an_error(self) -> None:
        with self.assertRaises(FileNotFoundError):
            load_agent_tasks(self.folder / "missing")

    def test_one_bad_file_fails_the_whole_load(self) -> None:
        _write(self.folder, "broken.yaml", _raw(id="broken", kind="chat"))
        with self.assertRaisesRegex(ValueError, "broken.yaml: kind"):
            load_agent_tasks(self.folder)

    def test_select_smoke_all_and_ids(self) -> None:
        tasks = load_agent_tasks(self.folder)
        self.assertEqual(
            [t.id for t in select_tasks(tasks, "smoke")], ["edit-one", "read-three"]
        )
        self.assertEqual(len(select_tasks(tasks, "all")), 3)
        self.assertEqual(
            [t.id for t in select_tasks(tasks, "bug-two, edit-one")],
            ["bug-two", "edit-one"],
        )

    def test_unknown_id_is_an_error_not_a_skip(self) -> None:
        tasks = load_agent_tasks(self.folder)
        with self.assertRaisesRegex(ValueError, "unknown agent task 'nope'"):
            select_tasks(tasks, "edit-one,nope")


if __name__ == "__main__":
    unittest.main()
