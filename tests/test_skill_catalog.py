from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from processing.text.skills import catalog
from processing.text.skills.spec import parse_skill

_REPO = Path(__file__).resolve().parents[1]


def _skill(root: Path, name: str, description: str) -> None:
    folder = root / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(f"---\nname: {name}\ndescription: {description}\n---\n\n# {name}\n", encoding="utf-8")


class CatalogBudgetTests(unittest.TestCase):
    def test_project_skills_survive_a_crowded_editor_tree(self) -> None:
        project, home = Path(tempfile.mkdtemp()), Path(tempfile.mkdtemp())
        for index in range(8):
            _skill(home / ".cursor" / "skills", f"a-editor-skill-{index}", "x" * 300)
        _skill(project / ".sophon" / "skills", "zz-project-skill", "the project's own procedure")
        with patch.object(catalog, "_home", return_value=home):
            lines, dropped = catalog.SkillCatalog(project_root=project).refresh().catalog_lines(cap_chars=1500)
        self.assertTrue(lines[0].startswith("- zz-project-skill (root=project)"))
        self.assertGreater(dropped, 0)


class BundledSkillTests(unittest.TestCase):
    def test_bundled_skills_are_spec_valid(self) -> None:
        for path in sorted((_REPO / ".sophon" / "skills").glob("*/SKILL.md")):
            spec, error = parse_skill(path.read_text(encoding="utf-8"))
            self.assertIsNone(error, f"{path}: {error}")
            self.assertEqual(spec.name, path.parent.name)


if __name__ == "__main__":
    unittest.main()
