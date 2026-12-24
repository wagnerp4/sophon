"""Project-local skills follow the AGENTS.md trust gate; user-level skills do not (G11)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.rules_commands import project_skills_trusted
from processing.text.skills import open_skill_catalog
from processing.text.skills.catalog import SkillCatalog


def _write_skill(base: Path, name: str, description: str) -> None:
    folder = base / name
    folder.mkdir(parents=True)
    (folder / "SKILL.md").write_text(
        f"---\nname: {name}\ndescription: {description}\n---\n\nBody.\n",
        encoding="utf-8",
    )


class SkillTrustTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        self.repo = self.tmp / "repo"
        self.home.mkdir()
        self.repo.mkdir()
        _write_skill(self.repo / ".claude" / "skills", "repo-claude", "from the repo")
        _write_skill(self.repo / ".cursor" / "skills", "repo-cursor", "from the repo")
        _write_skill(self.repo / ".sophon" / "skills", "repo-sophon", "from the repo")
        _write_skill(self.home / ".claude" / "skills", "user-claude", "from the user")
        _write_skill(self.home / ".sophon" / "skills", "user-sophon", "from the user")
        env = {"HOME": str(self.home)}
        self.env = mock.patch.dict(os.environ, env)
        self.env.start()
        os.environ.pop("SOPHON_SKILLS_DIRS", None)
        os.environ.pop("SOPHON_SKILLS", None)

    def tearDown(self) -> None:
        self.env.stop()

    def _names(self, catalog: SkillCatalog | None) -> set[str]:
        assert catalog is not None
        return set(catalog.names())

    def test_untrusted_repo_loads_no_project_skills(self) -> None:
        catalog = open_skill_catalog(self.repo, project_trusted=False)
        self.assertEqual(self._names(catalog), {"user-claude", "user-sophon"})

    def test_trusted_repo_loads_project_skills(self) -> None:
        catalog = open_skill_catalog(self.repo, project_trusted=True)
        self.assertEqual(
            self._names(catalog),
            {"repo-claude", "repo-cursor", "repo-sophon", "user-claude", "user-sophon"},
        )

    def test_default_is_untrusted(self) -> None:
        catalog = open_skill_catalog(self.repo)
        self.assertNotIn("repo-claude", self._names(catalog))

    def test_untrusted_repo_reports_withheld_dirs(self) -> None:
        catalog = open_skill_catalog(self.repo, project_trusted=False)
        assert catalog is not None
        withheld = {
            Path(p).relative_to(self.repo).as_posix() for p in catalog.untrusted_dirs
        }
        self.assertEqual(
            withheld, {".sophon/skills", ".cursor/skills", ".claude/skills"}
        )

    def test_trusted_repo_reports_nothing_withheld(self) -> None:
        catalog = open_skill_catalog(self.repo, project_trusted=True)
        assert catalog is not None
        self.assertEqual(catalog.untrusted_dirs, [])

    def test_refresh_keeps_trust_setting(self) -> None:
        catalog = SkillCatalog(project_root=self.repo, project_trusted=False).refresh()
        self.assertNotIn("repo-claude", catalog.names())
        catalog.project_trusted = True
        catalog.refresh()
        self.assertIn("repo-claude", catalog.names())

    def test_override_dirs_are_user_configured_and_not_gated(self) -> None:
        override = self.tmp / "override"
        _write_skill(override, "override-skill", "user configured")
        with mock.patch.dict(os.environ, {"SOPHON_SKILLS_DIRS": str(override)}):
            catalog = open_skill_catalog(self.repo, project_trusted=False)
        self.assertEqual(self._names(catalog), {"override-skill"})


class TrustFileTests(unittest.TestCase):
    """The decision comes from the same ~/.sophon/trusted-rules.txt list as AGENTS.md."""

    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp())
        self.home = self.tmp / "home"
        self.repo = self.tmp / "repo"
        (self.repo / ".git").mkdir(parents=True)
        (self.repo / "sub").mkdir()
        self.home.mkdir()
        self.env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        self.env.start()

    def tearDown(self) -> None:
        self.env.stop()

    def _trust(self, root: Path) -> None:
        trust_file = self.home / ".sophon" / "trusted-rules.txt"
        trust_file.parent.mkdir(parents=True, exist_ok=True)
        trust_file.write_text(f"{root.resolve()}\n", encoding="utf-8")

    def test_no_trust_file_means_untrusted(self) -> None:
        self.assertFalse(project_skills_trusted(self.repo))

    def test_trusted_repo_root_enables_project_skills(self) -> None:
        self._trust(self.repo)
        self.assertTrue(project_skills_trusted(self.repo))

    def test_subdirectory_of_trusted_repo_uses_repo_root(self) -> None:
        self._trust(self.repo)
        self.assertTrue(project_skills_trusted(self.repo / "sub"))

    def test_other_repo_stays_untrusted(self) -> None:
        other = self.tmp / "other"
        other.mkdir()
        self._trust(other)
        self.assertFalse(project_skills_trusted(self.repo))


if __name__ == "__main__":
    unittest.main()
