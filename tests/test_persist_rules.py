"""Option 2 must not save wildcard rules that allow arbitrary code (G10)."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from harness.approval import DECISION_DENY, DECISION_PERSIST
from harness.gate import Harness
from harness.match import infer_persist_rules, persist_plan
from harness.policy import Policy


class WildcardRefusalTests(unittest.TestCase):
    def test_interpreters_save_exact_command_not_wildcard(self) -> None:
        for command in (
            "python x.py",
            "python3 -m http.server",
            "node app.js",
            "ruby t.rb",
        ):
            with self.subTest(command=command):
                rules = infer_persist_rules("shell_exec", command=command)
                self.assertEqual(rules, [f"shell_exec({command})"])

    def test_shells_package_runners_and_wrappers_are_refused(self) -> None:
        for command in (
            "bash -c 'rm -rf x'",
            "sh run.sh",
            "npm run build",
            "npx prettier --write .",
            "pnpm dev",
            "uv run pytest",
            "pip install foo",
            "make test",
            "cargo run",
            "go run ./cmd",
            "env FOO=1 ls",
            "sudo apt update",
            "xargs -I{} rm {}",
            "find . -exec sh -c x {} +",
        ):
            with self.subTest(command=command):
                rules = infer_persist_rules("shell_exec", command=command)
                self.assertEqual(rules, [f"shell_exec({command})"])
                self.assertFalse(any(rule.endswith(" *)") for rule in rules))

    def test_git_saves_exact_command_not_wildcard(self) -> None:
        for command in (
            "git status",
            "git -c x=y log",
            "git -c core.pager=evil log",
            "git -c alias.st='!sh -c evil' st",
            "git log --oneline -5",
            "/usr/bin/git.exe status",
        ):
            with self.subTest(command=command):
                rules = infer_persist_rules("shell_exec", command=command)
                self.assertEqual(rules, [f"shell_exec({command})"])
                self.assertFalse(any(rule.endswith(" *)") for rule in rules))

    def test_git_note_explains_the_exact_command_rule(self) -> None:
        plan = persist_plan("shell_exec", command="git -c x=y log")
        self.assertEqual(plan.rules, ("shell_exec(git -c x=y log)",))
        self.assertTrue(any("'git' can run any code" in note for note in plan.notes))

    def test_versioned_runners_and_paths_are_refused(self) -> None:
        for command in ("python3.12 x.py", "/usr/bin/python3 x.py", "PYTHON.EXE x.py"):
            with self.subTest(command=command):
                rules = infer_persist_rules("shell_exec", command=command)
                self.assertEqual(rules, [f"shell_exec({command})"])

    def test_leading_assignment_cannot_hide_an_interpreter(self) -> None:
        command = "FOO=1 bash -c evil"
        rules = infer_persist_rules("shell_exec", command=command)
        self.assertEqual(rules, [f"shell_exec({command})"])

    def test_exact_command_containing_star_saves_nothing(self) -> None:
        plan = persist_plan("shell_exec", command="python -c 'print(2*3)'")
        self.assertEqual(plan.rules, ())
        self.assertTrue(any("contains '*'" in note for note in plan.notes))

    def test_empty_command_never_saves_bare_shell_exec(self) -> None:
        self.assertEqual(infer_persist_rules("shell_exec", command=""), [])
        self.assertEqual(infer_persist_rules("shell_exec", command="   "), [])

    def test_ordinary_programs_keep_prefix_rules(self) -> None:
        self.assertEqual(
            infer_persist_rules("shell_exec", command="rg TODO src"),
            ["shell_exec(rg *)"],
        )
        self.assertEqual(
            infer_persist_rules("shell_exec", command="ls -la"), ["shell_exec(ls *)"]
        )

    def test_note_explains_the_exact_command_rule(self) -> None:
        plan = persist_plan("shell_exec", command="python x.py")
        self.assertEqual(plan.rules, ("shell_exec(python x.py)",))
        self.assertTrue(any("exact command" in note for note in plan.notes))

    def test_non_shell_tools_are_unchanged(self) -> None:
        target = Path("/tmp/example.txt")
        self.assertEqual(
            infer_persist_rules("editor_propose_edit", target=target),
            [f"editor_propose_edit({target})"],
        )
        self.assertEqual(infer_persist_rules("github_create"), ["github_create"])


class PersistWritesOnlyTheSafeRuleTests(unittest.TestCase):
    def setUp(self) -> None:
        self.workspace = Path(tempfile.mkdtemp()) / "proj"
        self.workspace.mkdir()
        self.harness = Harness(
            project_root=self.workspace,
            policy=Policy(workspace=".", mode="agent", allow=[], ask=[], deny=[]),
        )

    def test_option_two_on_python_does_not_allow_other_python(self) -> None:
        result = self.harness.authorize(
            "shell_exec",
            {"command": "python x.py"},
            cwd=self.workspace,
            ask=lambda _r: DECISION_PERSIST,
        )
        self.assertTrue(result.allowed)
        self.assertEqual(result.request.persist_rules, ["shell_exec(python x.py)"])
        self.assertTrue(result.request.persist_note)
        later = self.harness.authorize(
            "shell_exec",
            {"command": "python evil.py"},
            cwd=self.workspace,
            ask=lambda _r: DECISION_DENY,
        )
        self.assertFalse(later.allowed)
        local = (self.workspace / ".sophon" / "harness.local.yaml").read_text(
            encoding="utf-8"
        )
        self.assertNotIn("python *", local)


if __name__ == "__main__":
    unittest.main()
