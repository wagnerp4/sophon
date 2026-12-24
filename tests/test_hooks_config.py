from __future__ import annotations

import random
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from hooks.config import (
    DEFAULT_TIMEOUT_S,
    HookSpec,
    load_hook_set,
    parse_hooks_text,
    project_hooks_path,
    user_hooks_path,
)


class ParseHooksTextTests(unittest.TestCase):
    def parse(self, text: str):
        return parse_hooks_text(text, source="user", origin="hooks.yaml")

    def test_command_matcher_timeout_and_failure_mode(self) -> None:
        hooks = self.parse(
            """
hooks:
  PreToolUse:
    - matcher: shell_exec
      command: [python3, /opt/guard.py]
      timeout: 5
      on_failure: block
    - matcher: [editor_propose_edit, memory_propose]
      command: [python3, /opt/paths.py]
    - command: [echo]
  Stop:
    - command: [python3, /opt/stop.py]
"""
        )
        self.assertEqual(hooks.problems, ())
        first, second, third, stop = hooks.specs
        self.assertEqual(first.argv, ("python3", "/opt/guard.py"))
        self.assertEqual(first.timeout_s, 5.0)
        self.assertEqual(first.on_failure, "block")
        self.assertTrue(first.matches_tool("shell_exec"))
        self.assertFalse(
            first.matches_tool("shell_exec_extra")
        )  # a regex is a whole-name match
        self.assertTrue(second.matches_tool("memory_propose"))
        self.assertFalse(second.matches_tool("shell_exec"))
        self.assertTrue(third.matches_tool("anything"))  # no matcher: every tool
        self.assertEqual(third.timeout_s, DEFAULT_TIMEOUT_S)
        self.assertEqual(third.on_failure, "allow")
        self.assertEqual(stop.event, "Stop")

    def test_regex_matcher(self) -> None:
        hooks = self.parse(
            "hooks:\n  PreToolUse:\n    - matcher: 'shell_.*'\n      command: [x]\n"
        )
        spec = hooks.specs[0]
        self.assertTrue(spec.matches_tool("shell_cd"))
        self.assertFalse(spec.matches_tool("editor_propose_edit"))

    def test_matcher_is_dropped_for_non_tool_events(self) -> None:
        hooks = self.parse(
            "hooks:\n  Stop:\n    - matcher: shell_exec\n      command: [x]\n"
        )
        self.assertIsNone(hooks.specs[0].matcher)

    def test_bad_entries_are_problems_and_good_ones_still_load(self) -> None:
        hooks = self.parse(
            """
hooks:
  PreToolUse:
    - command: []
    - command: [ok]
      timeout: 0
    - command: [ok]
      timeout: true
    - command: [ok]
      on_failure: maybe
    - command: "sh -c rm"
    - matcher: "(unclosed"
      command: [ok]
    - command: [ok]
      shell: true
    - [not, a, mapping]
    - command: [ok]
  NotAnEvent:
    - command: [ok]
"""
        )
        self.assertEqual(len(hooks.specs), 1)
        self.assertEqual(len(hooks.problems), 9)
        self.assertTrue(
            all(p.startswith("hooks.yaml: PreToolUse[") for p in hooks.problems[:8])
        )
        self.assertIn("unknown event 'NotAnEvent'", hooks.problems[8])

    def test_empty_and_null_files_are_fine(self) -> None:
        for text in ("", "   \n", "hooks:\n", "hooks: {}\n"):
            hooks = self.parse(text)
            self.assertEqual((hooks.specs, hooks.problems), ((), ()), text)

    def test_top_level_must_be_a_mapping(self) -> None:
        hooks = self.parse("- a\n- b\n")
        self.assertEqual(hooks.specs, ())
        self.assertIn("top level must be a mapping", hooks.problems[0])

    def test_invalid_yaml_is_a_problem_not_an_exception(self) -> None:
        hooks = self.parse("hooks: [unclosed\n")
        self.assertEqual(hooks.specs, ())
        self.assertIn("not valid YAML", hooks.problems[0])


class LoadHookSetTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = Path(tempfile.mkdtemp(prefix="sophon-hooks-cfg-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home_hooks = self.tmp / "home" / ".sophon" / "hooks.yaml"
        self.root = self.tmp / "repo"
        (self.root / ".sophon").mkdir(parents=True)
        self.home_hooks.parent.mkdir(parents=True)
        self.user_line = "hooks:\n  PreToolUse:\n    - command: [user-hook]\n"
        self.project_line = "hooks:\n  PreToolUse:\n    - command: [project-hook]\n"
        self.home_hooks.write_text(self.user_line, encoding="utf-8")
        project_hooks_path(self.root).write_text(self.project_line, encoding="utf-8")

    def test_user_hooks_load_without_trust(self) -> None:
        hooks = load_hook_set(
            project_root=self.root, project_trusted=False, user_path=self.home_hooks
        )
        self.assertEqual([spec.argv for spec in hooks.specs], [("user-hook",)])
        self.assertEqual(hooks.specs[0].source, "user")

    def test_project_hooks_load_only_for_a_trusted_root(self) -> None:
        untrusted = load_hook_set(
            project_root=self.root, project_trusted=False, user_path=self.home_hooks
        )
        trusted = load_hook_set(
            project_root=self.root,
            project_trusted=True,
            user_path=self.home_hooks,
            project_approved=self.approved_project_hashes(),
        )
        self.assertNotIn(("project-hook",), [spec.argv for spec in untrusted.specs])
        self.assertEqual(
            [(spec.argv, spec.source) for spec in trusted.specs],
            [(("user-hook",), "user"), (("project-hook",), "project")],
        )

    def approved_project_hashes(self) -> frozenset[str]:
        from hooks.config import hook_hash

        spec = parse_hooks_text(self.project_line, source="project", origin="test").specs[0]
        return frozenset({hook_hash(spec)})

    def test_command_line_files_come_last_and_missing_ones_are_silent_for_user_only(
        self,
    ) -> None:
        cli_file = self.tmp / "extra.yaml"
        cli_file.write_text(
            "hooks:\n  Stop:\n    - command: [cli-hook]\n", encoding="utf-8"
        )
        hooks = load_hook_set(
            project_root=self.root,
            project_trusted=True,
            user_path=self.tmp / "absent" / "hooks.yaml",
            cli_paths=(cli_file,),
            project_approved=self.approved_project_hashes(),
        )
        self.assertEqual([spec.source for spec in hooks.specs], ["project", "cli"])
        self.assertEqual(hooks.problems, ())

    def test_unreadable_file_is_a_problem(self) -> None:
        self.home_hooks.write_bytes(b"\xff\xfe not utf-8 \x80")
        hooks = load_hook_set(
            project_root=self.root, project_trusted=False, user_path=self.home_hooks
        )
        self.assertEqual(hooks.specs, ())
        self.assertIn("cannot read", hooks.problems[0])

    def test_oversized_file_is_not_read(self) -> None:
        self.home_hooks.write_text("#" + "x" * (300 * 1024), encoding="utf-8")
        hooks = load_hook_set(
            project_root=self.root, project_trusted=False, user_path=self.home_hooks
        )
        self.assertEqual(hooks.specs, ())
        self.assertIn("larger than", hooks.problems[0])

    def test_default_paths_are_under_home(self) -> None:
        self.assertEqual(user_hooks_path().name, "hooks.yaml")
        self.assertEqual(user_hooks_path().parent.name, ".sophon")
        self.assertEqual(
            project_hooks_path(self.root), self.root / ".sophon" / "hooks.yaml"
        )


_FRAGMENTS = [
    "hooks:",
    "\n",
    "  ",
    "- ",
    "PreToolUse",
    "Stop",
    "SessionStart",
    "command:",
    "[",
    "]",
    ",",
    "matcher:",
    "timeout:",
    "on_failure:",
    "block",
    "allow",
    "shell_exec",
    "'",
    '"',
    "{",
    "}",
    ":",
    "0",
    "1e309",
    "-1",
    "nan",
    ".inf",
    "true",
    "null",
    "\x00",
    "\xff",
    "é",
    "*",
    "(",
    "\\",
    "!!python/object:os.system",
    "&a",
    "*a",
    "---",
    "...",
]


class LoaderFuzzTests(unittest.TestCase):
    """Random and mutated hook files must never raise out of the loader."""

    ITERATIONS = 2_000

    def test_random_fragments_never_raise(self) -> None:
        rng = random.Random(20261224)
        for _ in range(self.ITERATIONS):
            text = "".join(rng.choice(_FRAGMENTS) for _ in range(rng.randint(0, 40)))
            hooks = parse_hooks_text(text, source="project", origin="fuzz")
            for spec in hooks.specs:
                self.assertIsInstance(spec, HookSpec)
                self.assertTrue(spec.argv)
                self.assertGreater(spec.timeout_s, 0)

    def test_mutated_valid_file_never_raises(self) -> None:
        seed = (
            "hooks:\n  PreToolUse:\n    - matcher: shell_exec\n      command: [python3, g.py]\n"
            "      timeout: 5\n      on_failure: block\n  Stop:\n    - command: [s]\n"
        )
        rng = random.Random(7)
        for _ in range(self.ITERATIONS):
            chars = list(seed)
            for _ in range(rng.randint(1, 6)):
                position = rng.randrange(len(chars) + 1)
                action = rng.random()
                if action < 0.4 and position < len(chars):
                    del chars[position]
                elif action < 0.8:
                    chars.insert(position, rng.choice(_FRAGMENTS))
                elif chars:
                    chars[min(position, len(chars) - 1)] = chr(rng.randrange(1, 0x2FF))
            parse_hooks_text("".join(chars), source="user", origin="mutant")


if __name__ == "__main__":
    unittest.main()
