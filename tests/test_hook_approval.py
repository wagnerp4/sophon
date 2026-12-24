from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from harness.policy import is_policy_path
from hooks.approval import (
    approvals_path,
    approved_hashes,
    read_record,
    record_approval,
    snapshot_diff,
)
from hooks.config import (
    HookSpec,
    hook_hash,
    load_hook_set,
    parse_hooks_text,
    project_hooks_path,
)

SOURCE_PROJECT = "project"


def _spec(**overrides: object) -> HookSpec:
    fields: dict[str, object] = {
        "event": "PreToolUse",
        "argv": ("python3", "guard.py"),
        "matcher": "shell_exec",
        "timeout_s": 10.0,
        "on_failure": "allow",
        "source": SOURCE_PROJECT,
        "origin": "test",
    }
    fields.update(overrides)
    return HookSpec(**fields)  # type: ignore[arg-type]


class HookHashTests(unittest.TestCase):
    def test_same_content_gives_the_same_hash_whatever_the_source(self) -> None:
        self.assertEqual(
            hook_hash(_spec()), hook_hash(_spec(source="user", origin="other"))
        )

    def test_every_field_that_changes_what_runs_changes_the_hash(self) -> None:
        base = hook_hash(_spec())
        changes = {
            "argv": ("python3", "other.py"),
            "event": "Stop",
            "matcher": "editor_.*",
            "timeout_s": 11.0,
            "on_failure": "block",
        }
        for field, value in changes.items():
            with self.subTest(field=field):
                self.assertNotEqual(hook_hash(_spec(**{field: value})), base)

    def test_a_list_matcher_hashes_like_its_tuple(self) -> None:
        self.assertEqual(
            hook_hash(_spec(matcher=("a", "b"))), hook_hash(_spec(matcher=("a", "b")))
        )


class _Repo(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-hook-approval-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = self.tmp / "home"
        self.root = self.tmp / "repo"
        (self.home / ".sophon").mkdir(parents=True)
        (self.root / ".sophon").mkdir(parents=True)
        env = mock.patch.dict(os.environ, {"HOME": str(self.home)})
        env.start()
        self.addCleanup(env.stop)

    def write_hooks(self, text: str) -> None:
        project_hooks_path(self.root).write_text(text, encoding="utf-8")

    def load(self) -> tuple[tuple[str, ...], ...]:
        hooks = load_hook_set(
            project_root=self.root,
            project_trusted=True,
            user_path=self.home / "absent.yaml",
            project_approved=approved_hashes(self.root),
        )
        return tuple(spec.argv for spec in hooks.specs if spec.source == SOURCE_PROJECT)


class ApprovalGateTests(_Repo):
    TWO_HOOKS = (
        "hooks:\n  PreToolUse:\n"
        "    - command: [guard-one]\n"
        "    - command: [guard-two]\n"
    )

    def test_an_unapproved_project_hook_does_not_run(self) -> None:
        self.write_hooks(self.TWO_HOOKS)
        self.assertEqual(self.load(), ())

    def test_approved_hooks_run(self) -> None:
        self.write_hooks(self.TWO_HOOKS)
        self.assertEqual(record_approval(self.root, self.TWO_HOOKS), "")
        self.assertEqual(self.load(), (("guard-one",), ("guard-two",)))

    def test_a_changed_hook_is_skipped_and_its_neighbour_still_runs(self) -> None:
        self.write_hooks(self.TWO_HOOKS)
        record_approval(self.root, self.TWO_HOOKS)
        changed = self.TWO_HOOKS.replace("[guard-two]", "[guard-two-but-evil]")
        self.write_hooks(changed)
        self.assertEqual(self.load(), (("guard-one",),))

    def test_a_changed_timeout_or_failure_mode_counts_as_a_change(self) -> None:
        self.write_hooks(self.TWO_HOOKS)
        record_approval(self.root, self.TWO_HOOKS)
        self.write_hooks(
            self.TWO_HOOKS.replace(
                "    - command: [guard-one]",
                "    - command: [guard-one]\n      on_failure: block",
            )
        )
        self.assertEqual(self.load(), (("guard-two",),))

    def test_the_skipped_hook_is_reported_as_a_problem(self) -> None:
        self.write_hooks(self.TWO_HOOKS)
        hooks = load_hook_set(
            project_root=self.root,
            project_trusted=True,
            user_path=self.home / "absent.yaml",
            project_approved=frozenset(),
        )
        self.assertEqual(len(hooks.problems), 2)
        self.assertIn("not approved yet", hooks.problems[0])
        self.assertIn("/hooks approve", hooks.problems[0])

    def test_user_hooks_need_no_approval(self) -> None:
        user_file = self.home / "hooks.yaml"
        user_file.write_text(
            "hooks:\n  Stop:\n    - command: [mine]\n", encoding="utf-8"
        )
        hooks = load_hook_set(
            project_root=self.root,
            project_trusted=False,
            user_path=user_file,
            project_approved=frozenset(),
        )
        self.assertEqual([spec.argv for spec in hooks.specs], [("mine",)])


class ApprovalRecordTests(_Repo):
    def test_the_record_lives_under_the_home_and_the_model_cannot_write_it(
        self,
    ) -> None:
        self.assertEqual(
            approvals_path(), self.home / ".sophon" / "hook-approvals.json"
        )
        self.assertTrue(is_policy_path(approvals_path(), self.root))

    def test_approval_is_per_repo(self) -> None:
        other = self.tmp / "other"
        (other / ".sophon").mkdir(parents=True)
        text = "hooks:\n  Stop:\n    - command: [shared]\n"
        self.write_hooks(text)
        project_hooks_path(other).write_text(text, encoding="utf-8")
        record_approval(self.root, text)
        self.assertTrue(approved_hashes(self.root))
        self.assertFalse(
            approved_hashes(other), "approving one repo does not approve another"
        )

    def test_a_second_approval_keeps_the_first_repos_record(self) -> None:
        other = self.tmp / "other"
        (other / ".sophon").mkdir(parents=True)
        text = "hooks:\n  Stop:\n    - command: [one]\n"
        record_approval(self.root, text)
        record_approval(other, "hooks:\n  Stop:\n    - command: [two]\n")
        self.assertEqual(len(read_record().approvals), 2)
        self.assertTrue(approved_hashes(self.root))
        self.assertTrue(approved_hashes(other))

    def test_an_unreadable_record_approves_nothing_and_is_not_overwritten(self) -> None:
        approvals_path().write_text("{not json", encoding="utf-8")
        self.write_hooks("hooks:\n  Stop:\n    - command: [x]\n")
        self.assertEqual(approved_hashes(self.root), frozenset())
        error = record_approval(self.root, "hooks:\n  Stop:\n    - command: [x]\n")
        self.assertIn("not overwritten", error)
        self.assertEqual(approvals_path().read_text(encoding="utf-8"), "{not json")
        self.assertEqual(self.load(), ())

    def test_a_record_of_the_wrong_shape_is_unusable(self) -> None:
        approvals_path().write_text('{"repos": {"x": {"hashes": 3}}}', encoding="utf-8")
        self.assertIn("not a hook approval record", read_record().problem)

    def test_a_missing_record_is_empty_not_a_problem(self) -> None:
        record = read_record()
        self.assertEqual((record.approvals, record.problem), ({}, ""))


class SnapshotDiffTests(_Repo):
    def test_no_diff_before_anything_is_approved(self) -> None:
        self.assertEqual(snapshot_diff(self.root, "hooks: {}\n"), "")

    def test_no_diff_when_the_file_is_as_approved(self) -> None:
        text = "hooks:\n  Stop:\n    - command: [a]\n"
        record_approval(self.root, text)
        self.assertEqual(snapshot_diff(self.root, text), "")

    def test_the_diff_shows_what_changed_since_the_approval(self) -> None:
        approved = "hooks:\n  Stop:\n    - command: [a]\n"
        record_approval(self.root, approved)
        now = "hooks:\n  Stop:\n    - command: [b]\n"
        diff = snapshot_diff(self.root, now)
        self.assertIn("-    - command: [a]", diff)
        self.assertIn("+    - command: [b]", diff)
        self.assertIn("approved", diff)
        self.assertIn("current", diff)


class ParseSanityTests(unittest.TestCase):
    def test_the_hash_is_over_the_parsed_spec_not_the_text(self) -> None:
        one = parse_hooks_text(
            "hooks:\n  Stop:\n    - command: [a]\n", source=SOURCE_PROJECT, origin="x"
        )
        two = parse_hooks_text(
            "hooks:\n  Stop:\n    - {command: [a]}\n", source=SOURCE_PROJECT, origin="y"
        )
        self.assertEqual(hook_hash(one.specs[0]), hook_hash(two.specs[0]))


if __name__ == "__main__":
    unittest.main()
