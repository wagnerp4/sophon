"""Sandbox refusals name their rule and the working alternative; other failures stay unlabelled."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from integrations.shell.refusal import (
    DENIED,
    OUTSIDE,
    PROTECTED,
    READ_ONLY,
    ROOT_CREATE,
    ROOT_TEMP,
    classify,
    write_target,
)
from integrations.shell.runner import ShellResult, ShellSession
from integrations.shell.tools import execute_shell_tool

# The exact texts the Nemotron baseline's failing attempts received (see the failures report).
SED_TEMP = "sed: couldn't open temporary file ./sedQ7x2Lk: Permission denied\n(exit 4)"
PERL_TEMP = "Cannot make temp name\n(exit 255)"
BASH_DENIED = "/bin/bash: line 1: {name}: Permission denied\n(exit 1)"
BASH_READ_ONLY = "/bin/bash: line 1: {name}: Read-only file system\n(exit 1)"


class WriteTargetTests(unittest.TestCase):
    def test_redirect_names_its_file(self) -> None:
        self.assertEqual(
            write_target("cat > a.py <<'EOF'\nx\nEOF"), ("redirect", "a.py")
        )

    def test_in_place_edit_names_its_file_not_a_later_command(self) -> None:
        self.assertEqual(
            write_target("sed -i 's/a/b/' f.txt && cat f.txt"), ("in-place", "f.txt")
        )

    def test_perl_in_place_after_a_cd(self) -> None:
        self.assertEqual(
            write_target("cd x && perl -pi -e 's/a/b/' ./y.md"), ("in-place", "y.md")
        )

    def test_device_redirect_is_not_a_project_write_that_matters(self) -> None:
        self.assertEqual(
            write_target("echo hi > /dev/null 2>&1"), ("redirect", "/dev/null")
        )

    def test_read_only_command_writes_nothing(self) -> None:
        self.assertEqual(write_target("ls -la"), ("", ""))


class ClassifyTests(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name).resolve()
        (self.ws / "app.py").write_text("x\n", encoding="utf-8")
        (self.ws / "CHANGELOG.md").write_text("old\n", encoding="utf-8")
        (self.ws / "sub").mkdir()

    def classify(self, output: str, command: str = "", mode: str = "workspace-write"):
        return classify(
            output, mode=mode, workspace=self.ws, cwd=self.ws, command=command
        )

    def test_sed_in_place_on_an_existing_root_file_is_root_temp(self) -> None:
        refusal = self.classify(SED_TEMP, "sed -i 's/fetch_user/load_user/g' app.py")
        self.assertEqual(refusal.rule, ROOT_TEMP)
        self.assertEqual(refusal.target, "app.py")
        self.assertIn("cat > NAME <<'EOF'", refusal.line())
        self.assertTrue(refusal.line().startswith("harness: sandbox rule root-temp: "))

    def test_perl_in_place_temp_name_is_root_temp(self) -> None:
        refusal = self.classify(PERL_TEMP, "perl -i -pe 's/a/b/' CHANGELOG.md")
        self.assertEqual(refusal.rule, ROOT_TEMP)
        self.assertEqual(refusal.target, "CHANGELOG.md")

    def test_sed_in_place_inside_a_folder_is_not_a_root_rule(self) -> None:
        output = "sed: couldn't open temporary file sub/sedQ7x2Lk: Permission denied"
        refusal = self.classify(output, "sed -i 's/a/b/' sub/notes.md")
        self.assertIsNone(refusal)

    def test_new_file_at_the_root_is_root_create(self) -> None:
        refusal = self.classify(
            BASH_DENIED.format(name="unique.txt"), "echo a > unique.txt"
        )
        self.assertEqual(refusal.rule, ROOT_CREATE)
        self.assertEqual(refusal.target, "unique.txt")
        self.assertIn("does not allow creating new entries", refusal.hint)

    def test_existing_root_file_refused_by_permission_names_no_rule(self) -> None:
        refusal = self.classify(BASH_DENIED.format(name="app.py"), "echo a > app.py")
        self.assertIsNone(refusal)

    def test_a_path_outside_the_workspace_is_outside(self) -> None:
        output = "error: ls: cannot open directory '/home/someone': Permission denied"
        refusal = self.classify(output)
        self.assertEqual(refusal.rule, OUTSIDE)
        self.assertEqual(refusal.target, "/home/someone")

    def test_a_refused_cd_is_outside(self) -> None:
        refusal = self.classify("error: not a directory the sandbox can enter: /tmp/x")
        self.assertEqual(refusal.rule, OUTSIDE)

    def test_read_only_mode_names_the_read_only_rule(self) -> None:
        refusal = self.classify(
            BASH_READ_ONLY.format(name="answer.txt"),
            "echo 4 > answer.txt",
            mode="read-only",
        )
        self.assertEqual(refusal.rule, READ_ONLY)
        self.assertEqual(refusal.target, "answer.txt")

    def test_read_only_text_in_workspace_write_mode_is_still_attributed_by_path(
        self,
    ) -> None:
        refusal = self.classify(
            BASH_READ_ONLY.format(name="answer.txt"), "echo 4 > answer.txt"
        )
        self.assertEqual(refusal.rule, ROOT_CREATE)

    def test_protected_root_name_is_protected(self) -> None:
        refusal = self.classify(BASH_DENIED.format(name=".git"), "echo a > .git")
        self.assertEqual(refusal.rule, PROTECTED)

    def test_refusal_with_no_path_falls_back_to_denied(self) -> None:
        refusal = self.classify("Permission denied")
        self.assertEqual(refusal.rule, DENIED)
        self.assertEqual(refusal.target, "")

    def test_full_mode_is_never_a_sandbox_refusal(self) -> None:
        self.assertIsNone(
            self.classify(
                BASH_DENIED.format(name="unique.txt"),
                "echo a > unique.txt",
                mode="full",
            )
        )

    def test_success_is_not_a_refusal(self) -> None:
        self.assertIsNone(
            self.classify("(exit 0)", "cat > CHANGELOG.md <<'EOF'\nnew\nEOF")
        )


class ToolResultTests(unittest.TestCase):
    """The shell tool appends the line to the result the model gets, and keeps the refusal."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name).resolve()
        (self.ws / "app.py").write_text("x\n", encoding="utf-8")

    def session(
        self, output: str, *, exit_code: int = 4, mode: str = "workspace-write"
    ):
        session = ShellSession(cwd=self.ws)
        session.sandbox_mode = mode
        session.sandbox_workspace = self.ws
        session.run = lambda command, timeout_s=None: ShellResult(
            exit_code=exit_code, output=output, cwd=self.ws
        )
        return session

    def test_a_refused_sed_result_gets_the_harness_line(self) -> None:
        session = self.session(SED_TEMP)
        result = execute_shell_tool(
            session, "shell_exec", {"command": "sed -i 's/a/b/' app.py"}
        )
        self.assertTrue(result.startswith(SED_TEMP))
        self.assertIn("harness: sandbox rule root-temp:", result.splitlines()[-1])
        self.assertEqual(session.last_refusal.rule, ROOT_TEMP)

    def test_a_successful_command_gets_no_line_and_clears_the_refusal(self) -> None:
        session = self.session("(exit 0)", exit_code=0)
        session.last_refusal = object()
        result = execute_shell_tool(session, "shell_exec", {"command": "echo ok"})
        self.assertNotIn("harness:", result)
        self.assertIsNone(session.last_refusal)

    def test_a_human_typed_command_gets_no_line(self) -> None:
        session = self.session(SED_TEMP)
        result = execute_shell_tool(
            session, "shell_exec", {"command": "sed -i 's/a/b/' app.py"}, human=True
        )
        self.assertNotIn("harness:", result)


if __name__ == "__main__":
    unittest.main()
