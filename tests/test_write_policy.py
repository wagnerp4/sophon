"""The policy a task-mode write_file applies itself: paths, protected names, root rules, profiles.

Each case builds a temp project and a session stand-in with the fields the sandbox sets. No sandbox
runs here: the policy is the thing under test, and it must hold without one.
"""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell.refusal import (
    DENIED,
    OUTSIDE,
    PROTECTED,
    READ_ONLY,
    ROOT_CREATE,
    refusal_for,
)
from integrations.shell.write_policy import WriteRefused, check_write, write_refusal


class PolicyCase(unittest.TestCase):
    """A project folder with an existing src/ and build file, and a session in the given profile."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory(prefix="write-policy-")
        self.root = Path(self._tmp.name) / "project"
        self.root.mkdir()
        self.outside = Path(self._tmp.name) / "outside"
        self.outside.mkdir()
        (self.outside / "secret.txt").write_text("keep\n", encoding="utf-8")
        (self.root / "src").mkdir()
        (self.root / "src" / "app.py").write_text("x = 1\n", encoding="utf-8")
        (self.root / "notes.txt").write_text("old\n", encoding="utf-8")
        (self.root / "pyproject.toml").write_text("[project]\n", encoding="utf-8")
        (self.root / ".git").mkdir()
        (self.root / ".git" / "hooks").mkdir()

    def tearDown(self) -> None:
        self._tmp.cleanup()

    def session(
        self,
        mode: str = "workspace-write",
        *,
        root_create: bool = False,
        cwd: Path | None = None,
    ) -> SimpleNamespace:
        return SimpleNamespace(
            cwd=cwd or self.root,
            sandbox_mode=mode,
            sandbox_workspace=self.root,
            sandbox_root_create=root_create,
            last_refusal=None,
        )

    def refused(self, path: str, **kwargs: object) -> WriteRefused:
        with self.assertRaises(WriteRefused) as raised:
            check_write(self.session(**kwargs), path)  # type: ignore[arg-type]
        return raised.exception


class PathTests(PolicyCase):
    def test_a_nested_file_in_an_existing_folder_is_allowed(self) -> None:
        plan = check_write(self.session(), "src/pkg/mod.py")
        self.assertEqual(plan.target, (self.root / "src" / "pkg" / "mod.py").resolve())
        self.assertTrue(plan.created)

    def test_an_existing_file_is_replaced_not_created(self) -> None:
        plan = check_write(self.session(), "notes.txt")
        self.assertFalse(plan.created)

    def test_dot_dot_out_of_the_project_is_refused(self) -> None:
        self.assertEqual(self.refused("../outside/secret.txt").refusal.rule, OUTSIDE)

    def test_dot_dot_through_a_folder_is_refused(self) -> None:
        self.assertEqual(self.refused("src/../../outside/x.txt").refusal.rule, OUTSIDE)

    def test_an_absolute_path_outside_is_refused(self) -> None:
        target = self.outside / "x.txt"
        self.assertEqual(self.refused(str(target)).refusal.rule, OUTSIDE)

    def test_a_home_path_is_refused_as_outside(self) -> None:
        self.assertEqual(self.refused("~/x.txt").refusal.rule, OUTSIDE)

    def test_a_file_symlink_to_outside_is_refused(self) -> None:
        os.symlink(self.outside / "secret.txt", self.root / "src" / "link.txt")
        self.assertEqual(self.refused("src/link.txt").refusal.rule, OUTSIDE)

    def test_a_folder_symlink_to_outside_is_refused_in_full_mode(self) -> None:
        os.symlink(self.outside, self.root / "alias")
        self.assertEqual(self.refused("alias/x.txt", mode="full").refusal.rule, OUTSIDE)

    def test_a_top_level_link_is_refused_in_workspace_write(self) -> None:
        os.symlink(self.root / "src", self.root / "alias")
        self.assertEqual(self.refused("alias/x.py").refusal.rule, DENIED)

    def test_a_link_into_a_protected_folder_is_refused(self) -> None:
        os.symlink(self.root / ".git" / "hooks", self.root / "src" / "hooks")
        self.assertEqual(self.refused("src/hooks/post-commit").refusal.rule, PROTECTED)

    def test_the_project_folder_itself_is_not_a_file(self) -> None:
        with self.assertRaises(ValueError):
            check_write(self.session(), ".")

    def test_a_folder_is_not_written_over(self) -> None:
        with self.assertRaises(ValueError):
            check_write(self.session(), "src")

    def test_an_empty_path_and_a_nul_byte_are_not_usable(self) -> None:
        with self.assertRaises(ValueError):
            check_write(self.session(), "  ")
        with self.assertRaises(ValueError):
            check_write(self.session(), "a\x00b.txt")

    def test_a_relative_path_follows_the_current_folder(self) -> None:
        plan = check_write(self.session(cwd=self.root / "src"), "new.py")
        self.assertEqual(plan.target, (self.root / "src" / "new.py").resolve())


class ProtectedNameTests(PolicyCase):
    def test_each_protected_name_is_refused_at_any_depth(self) -> None:
        for path in (
            ".sophon/harness.yaml",
            ".git/config",
            "src/.git/x",
            ".claude/settings.json",
            "src/.cursor/rules",
            ".codex/config.toml",
            ".env",
            ".env.local",
            "src/.env.production",
            ".env.example",
        ):
            with self.subTest(path=path):
                self.assertEqual(self.refused(path).refusal.rule, PROTECTED)

    def test_an_existing_protected_name_is_refused_too(self) -> None:
        self.assertEqual(self.refused(".git/hooks/pre-push").refusal.rule, PROTECTED)

    def test_an_environment_name_that_only_contains_env_is_not_refused(self) -> None:
        plan = check_write(self.session(), "src/environment.py")
        self.assertTrue(plan.created)


class RootRuleTests(PolicyCase):
    def test_a_new_root_file_is_refused_under_strict(self) -> None:
        refusal = self.refused("answer.txt", root_create=False).refusal
        self.assertEqual(refusal.rule, ROOT_CREATE)
        self.assertEqual(refusal.line(), refusal_for(ROOT_CREATE, "answer.txt").line())

    def test_a_new_root_folder_is_refused_under_strict(self) -> None:
        self.assertEqual(self.refused("data/out.csv").refusal.rule, ROOT_CREATE)

    def test_a_new_root_file_is_created_under_allow(self) -> None:
        plan = check_write(self.session(root_create=True), "answer.txt")
        self.assertTrue(plan.created)

    def test_an_existing_root_file_is_replaced_under_strict(self) -> None:
        plan = check_write(self.session(root_create=False), "notes.txt")
        self.assertFalse(plan.created)

    def test_a_dot_dot_back_to_a_new_root_name_is_still_a_root_create(self) -> None:
        self.assertEqual(self.refused("src/../answer.txt").refusal.rule, ROOT_CREATE)

    def test_an_existing_build_file_is_replaced_like_the_shell_allows(self) -> None:
        plan = check_write(self.session(), "pyproject.toml")
        self.assertFalse(plan.created)

    def test_a_new_root_name_the_root_guard_protects_is_refused_under_allow(
        self,
    ) -> None:
        for name in ("setup.py", "Makefile", ".github/ci.yml", ".envrc"):
            with self.subTest(name=name):
                refusal = self.refused(name, root_create=True).refusal
                self.assertEqual(refusal.rule, PROTECTED)

    def test_the_root_rule_applies_to_the_confined_modes_only(self) -> None:
        # Under full the shell is not confined, so no root rule is named; the protected names still are.
        plan = check_write(self.session(mode="full"), "answer.txt")
        self.assertTrue(plan.created)
        self.assertEqual(self.refused("setup.py", mode="full").refusal.rule, PROTECTED)
        self.assertEqual(self.refused(".git/x", mode="full").refusal.rule, PROTECTED)


class ProfileTests(PolicyCase):
    def test_a_read_only_profile_refuses_every_write(self) -> None:
        self.assertEqual(
            self.refused("src/app.py", mode="read-only").refusal.rule, READ_ONLY
        )

    def test_a_vm_profile_is_not_a_host_folder(self) -> None:
        with self.assertRaises(ValueError):
            check_write(self.session(mode="vm"), "src/app.py")

    def test_write_refusal_reports_the_rule_or_nothing(self) -> None:
        self.assertIsNone(write_refusal(self.session(), "src/app.py"))
        self.assertEqual(write_refusal(self.session(), ".env").rule, PROTECTED)
        self.assertIsNone(write_refusal(self.session(), ""))


if __name__ == "__main__":
    unittest.main()
