"""HOOK-5 surfaces: /hooks in chat and sophon-cli hooks, over one approval record."""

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

from hooks.approval import approvals_path, approved_hashes

# The chat and the CLI need the tui extra (click, textual). Without it the light CI job collects
# this module and skips it; the local full run (uv run --extra tui pytest) covers it.
try:
    from click.testing import CliRunner

    from cli import chat
    from cli.hooks_cli import hooks_group
except ImportError as exc:
    chat = None
    _MISSING = f"needs the tui extra: {exc.name or exc}"
else:
    _MISSING = ""

HOOKS_V1 = (
    "hooks:\n  PreToolUse:\n    - command: [guard-one]\n    - command: [guard-two]\n"
)
HOOKS_V2 = HOOKS_V1.replace("[guard-two]", "[guard-two-changed]")


@unittest.skipIf(chat is None, _MISSING)
class _Repo(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.home = base / "home"
        (self.home / ".sophon").mkdir(parents=True)
        self.root = base / "repo"
        (self.root / ".git").mkdir(parents=True)
        (self.root / ".sophon").mkdir()
        (self.root / ".sophon" / "hooks.yaml").write_text(HOOKS_V1, encoding="utf-8")
        env = {k: v for k, v in os.environ.items() if not k.startswith("SOPHON_RULES")}
        env.pop("SOPHON_LAUNCH_DIR_TOKEN", None)
        env.update({"SOPHON_SKIP_DOTENV": "1", "HOME": str(self.home)})
        self.emitted: list[str] = []
        patches = [
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(Path, "home", classmethod(lambda cls: self.home)),
            mock.patch("cli.host.launch.launch_dir", return_value=self.root),
            mock.patch("cli.hooks_commands.hooks_root", return_value=self.root),
            mock.patch.object(chat, "_emit", side_effect=self.emitted.append),
        ]
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state = chat._SessionState(processor=None, model=None, meta=None)

    def trust(self) -> None:
        with open(
            self.home / ".sophon" / "trusted-rules.txt", "a", encoding="utf-8"
        ) as handle:
            handle.write(os.path.normcase(str(self.root.resolve())) + "\n")

    def hooks(self, line: str) -> list[str]:
        start = len(self.emitted)
        chat._dispatch_command(self.state, line)
        return self.emitted[start:]

    def write_hooks(self, text: str) -> None:
        (self.root / ".sophon" / "hooks.yaml").write_text(text, encoding="utf-8")


class ChatHooksTests(_Repo):
    def test_status_says_untrusted_and_nothing_approved(self) -> None:
        out = "\n".join(self.hooks("/hooks"))
        self.assertIn("repo trusted: no", out)
        self.assertIn("NOT approved: PreToolUse runs guard-one", out)

    def test_approve_refuses_an_untrusted_repo(self) -> None:
        out = "\n".join(self.hooks("/hooks approve"))
        self.assertIn("trust this repo first", out)
        self.assertFalse(approvals_path().exists())

    def test_approve_then_status_shows_both_hooks_approved(self) -> None:
        self.trust()
        self.hooks("/hooks approve")
        out = "\n".join(self.hooks("/hooks"))
        self.assertEqual(out.count("approved: PreToolUse"), 2)
        self.assertNotIn("NOT approved", out)
        self.assertNotIn("changed since", out)

    def test_a_changed_hook_shows_a_diff_and_stays_unapproved(self) -> None:
        self.trust()
        self.hooks("/hooks approve")
        self.write_hooks(HOOKS_V2)
        out = "\n".join(self.hooks("/hooks"))
        self.assertIn("changed since the last approval", out)
        self.assertIn("-    - command: [guard-two]", out)
        self.assertIn("+    - command: [guard-two-changed]", out)
        self.assertIn("NOT approved: PreToolUse runs guard-two-changed", out)
        self.assertIn("approved: PreToolUse runs guard-one", out)

    def test_approving_the_changed_file_clears_the_diff(self) -> None:
        self.trust()
        self.hooks("/hooks approve")
        self.write_hooks(HOOKS_V2)
        self.hooks("/hooks approve")
        out = "\n".join(self.hooks("/hooks"))
        self.assertNotIn("changed since", out)
        self.assertNotIn("NOT approved", out)

    def test_an_unknown_subcommand_is_a_usage_line(self) -> None:
        self.assertEqual(
            self.hooks("/hooks frobnicate"), ["usage: /hooks [status | approve]"]
        )

    def test_hooks_is_in_the_command_list_and_reachable(self) -> None:
        self.assertIn("hooks", chat._COMMANDS)
        self.assertTrue(self.hooks("/hooks")[0].startswith("project hooks:"))


class TerminalHooksTests(_Repo):
    def run_cli(self, *args: str):
        return CliRunner().invoke(hooks_group, list(args), catch_exceptions=False)

    def test_status_matches_chat(self) -> None:
        result = self.run_cli("status", "--repo", str(self.root))
        self.assertEqual(result.exit_code, 0)
        self.assertIn("NOT approved: PreToolUse runs guard-one", result.output)

    def test_approve_refuses_without_a_terminal_or_yes(self) -> None:
        self.trust()
        result = self.run_cli("approve", "--repo", str(self.root))
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("approval asks first", result.output)
        self.assertFalse(approvals_path().exists())

    def test_approve_with_yes_records_the_hashes_chat_reads(self) -> None:
        self.trust()
        result = self.run_cli("approve", "--repo", str(self.root), "--yes")
        self.assertEqual(result.exit_code, 0, result.output)
        self.assertIn("approved 2 project hook(s)", result.output)
        self.assertEqual(len(approved_hashes(self.root)), 2)
        out = "\n".join(self.hooks("/hooks"))
        self.assertNotIn("NOT approved", out)

    def test_approve_refuses_an_untrusted_repo_even_with_yes(self) -> None:
        result = self.run_cli("approve", "--repo", str(self.root), "--yes")
        self.assertNotEqual(result.exit_code, 0)
        self.assertIn("trust this repo first", result.output)


if __name__ == "__main__":
    unittest.main()
