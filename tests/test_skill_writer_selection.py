from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import yaml

from eval.agent.task import load_agent_tasks
from eval.skills.selection import select_family


def _task(folder: Path, task_id: str, kind: str) -> None:
    data = {
        "id": task_id,
        "kind": kind,
        "description": "d",
        "instruction": "i",
        "smoke": task_id == "a-edit",
        "budget": {"max_rounds": 3, "timeout_s": 60},
        "fixture": {"a.txt": "one\n"},
        "checker": "import sys\nsys.exit(0)\n",
        "reference": {"a.txt": "two\n"},
    }
    (folder / f"{task_id}.yaml").write_text(yaml.safe_dump(data), encoding="utf-8")


class SelectFamilyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        folder = Path(self._tmp.name)
        _task(folder, "a-edit", "file-edit")
        _task(folder, "b-edit", "file-edit")
        _task(folder, "c-bug", "bug-fix")
        self.tasks = load_agent_tasks(folder)

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def test_kind_selects_every_task_of_that_kind(self) -> None:
        ids = [task.id for task in select_family(self.tasks, "kind:file-edit")]
        self.assertEqual(ids, ["a-edit", "b-edit"])

    def test_kind_is_case_insensitive_and_unknown_kinds_are_refused(self) -> None:
        self.assertEqual(len(select_family(self.tasks, "KIND: bug-fix")), 1)
        with self.assertRaises(ValueError):
            select_family(self.tasks, "kind:nope")
        with self.assertRaises(ValueError):
            select_family(self.tasks, "kind:read-only")

    def test_other_selectors_are_the_eval_selectors(self) -> None:
        self.assertEqual([t.id for t in select_family(self.tasks, "smoke")], ["a-edit"])
        self.assertEqual([t.id for t in select_family(self.tasks, "c-bug")], ["c-bug"])
        with self.assertRaises(ValueError):
            select_family(self.tasks, "missing")
