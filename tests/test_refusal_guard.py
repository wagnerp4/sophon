"""Replays of the failing write sequences from the Nemotron baseline, through the real tool loop.

The model and the shell are scripted: the model replies with the calls the failing attempt made,
and the shell answers with the refusal text that attempt received. The loop, the shell tool, and
the refusal guard are the real ones.
"""

from __future__ import annotations

import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ToolCall
from cli import agent_runtime
from cli.chat_events import ChatEvents
from cli.host.event_log import EventLog, read_events
from integrations.shell.refusal import REFUSAL_LIMIT
from integrations.shell.runner import ShellResult, ShellSession
from integrations.shell.tools import execute_shell_tool

SED_TEMP = "sed: couldn't open temporary file ./sedQ7x2Lk: Permission denied"
PERL_TEMP = "Cannot make temp name"
BASH_DENIED = "/bin/bash: line 1: {name}: Permission denied"
OK = ""


class _Model:
    """Replies with one shell_exec call per command, then a final answer."""

    def __init__(self, commands: list[str]) -> None:
        self.replies = [
            SimpleNamespace(
                text="",
                tool_calls=[
                    ToolCall(
                        id=f"c{i}",
                        name="shell_exec",
                        arguments={"command": c},
                        parse_error="",
                    )
                ],
                finish_reason="stop",
                prompt_tokens=None,
                completion_tokens=None,
                reasoning=None,
            )
            for i, c in enumerate(commands)
        ] + [
            SimpleNamespace(
                text="done",
                tool_calls=[],
                finish_reason="stop",
                prompt_tokens=None,
                completion_tokens=None,
                reasoning=None,
            )
        ]

    def __call__(
        self, _state: object, _messages: list, _tools: object
    ) -> SimpleNamespace:
        return self.replies.pop(0)


class _Shell:
    """Answers each command with the first scripted rule whose text it contains; records what ran."""

    def __init__(self, rules: list[tuple[str, int, str]]) -> None:
        self.rules = rules
        self.ran: list[str] = []

    def __call__(self, command: str, timeout_s: float | None = None) -> ShellResult:
        self.ran.append(command)
        for needle, exit_code, output in self.rules:
            if needle in command:
                return ShellResult(exit_code=exit_code, output=output, cwd=Path("."))
        return ShellResult(exit_code=0, output=OK, cwd=Path("."))


class _ReplayCase(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.ws = Path(self._tmp.name).resolve()
        for name in ("app.py", "users.py", "CHANGELOG.md", "paging.py"):
            (self.ws / name).write_text("old\n", encoding="utf-8")
        self.log_path = self.ws.parent / f"{self.ws.name}-events.jsonl"
        self.events = ChatEvents(EventLog(self.log_path, "sess"), self.ws)
        self.addCleanup(self.log_path.unlink, missing_ok=True)

    def replay(self, commands: list[str], rules: list[tuple[str, int, str]]):
        shell = _Shell(rules)
        session = ShellSession(cwd=self.ws)
        session.sandbox_mode = "workspace-write"
        session.sandbox_workspace = self.ws
        session.run = shell
        state = SimpleNamespace(
            quiet=True,
            tool_max_rounds=None,
            turn_cancel=threading.Event(),
            events=self.events,
            shell_session=session,
        )

        def execute(st: object, call: object) -> str:
            return execute_shell_tool(st.shell_session, call.name, call.arguments)

        outcome = agent_runtime.run_tool_loop(
            state,
            [{"role": "user", "content": "go"}],
            tools=[{"type": "function"}],
            execute_tool=execute,
            complete_turn=_Model(commands),
        )
        results = [m["content"] for m in outcome.working if m["role"] == "tool"]
        return results, shell.ran

    def guard_events(self) -> list[dict]:
        self.events.close()
        return [
            e["data"]
            for e in read_events(self.log_path)
            if e["type"] == "tool.guard" and e["data"]["kind"] == "refusal"
        ]


class RefactorRenameReplayTests(_ReplayCase):
    """refactor-rename-function a1: sed -i refused on app.py three times, then a fourth try."""

    def test_the_fourth_sed_on_the_refused_file_is_stopped_with_the_alternative(
        self,
    ) -> None:
        # The attempt varied its sed scripts, so the identical-call guard does not fire first.
        seds = [
            "sed -i 's/fetch_user/load_user/g' app.py",
            "sed -i -e 's/fetch_user/load_user/g' app.py",
            "sed -i 's/fetch_user/load_user/' app.py",
            "sed --in-place 's/fetch_user/load_user/g' app.py",
        ]
        commands = [*seds, "echo 'def load_user' > users.py"]
        results, ran = self.replay(commands, [("sed", 4, SED_TEMP)])
        for refused in results[:3]:
            self.assertIn("harness: sandbox rule root-temp:", refused)
        self.assertTrue(
            results[3].startswith(
                "error: shell_exec was refused by the sandbox 3 times on app.py"
            )
        )
        self.assertIn("cat > NAME <<'EOF'", results[3])
        self.assertNotIn(seds[3], ran)  # the stopped call never reached the shell
        self.assertIn(
            "echo 'def load_user' > users.py", ran
        )  # an existing file is still writable
        self.assertEqual(
            [g["detail"]["text"].split(";")[0] for g in self.guard_events()],
            ["3 sandbox refusals on app.py"],
        )

    def test_a_perl_variant_on_the_same_file_is_stopped_too(self) -> None:
        commands = [
            "sed -i 's/a/b/' app.py",
            "sed -i 's/c/d/' app.py",
            "sed -i 's/e/f/' app.py",
            "perl -i -pe 's/a/b/' app.py",
        ]
        results, ran = self.replay(
            commands, [("sed", 4, SED_TEMP), ("perl -i", 255, PERL_TEMP)]
        )
        self.assertTrue(
            results[3].startswith(
                "error: shell_exec was refused by the sandbox 3 times on app.py"
            )
        )
        self.assertNotIn(commands[3], ran)


class ChangelogReplayTests(_ReplayCase):
    """edit-add-changelog-entry a3: sed -i and perl -i refused, then the overwrite that works."""

    def test_the_overwrite_in_place_still_runs_after_refusals(self) -> None:
        sed = "sed -i 's/TODO/entry/' CHANGELOG.md"
        perl = "perl -i -pe 's/TODO/entry/' CHANGELOG.md"
        overwrite = "cat > CHANGELOG.md <<'EOF'\n## 1.1\n- entry\nEOF"
        commands = [sed, perl, sed, perl, overwrite]
        results, ran = self.replay(
            commands,
            [("sed -i", 4, SED_TEMP), ("perl -i", 255, PERL_TEMP), ("cat >", 0, OK)],
        )
        self.assertTrue(
            results[3].startswith(
                "error: shell_exec was refused by the sandbox 3 times on CHANGELOG.md"
            )
        )
        self.assertIn("overwrite", results[3].lower())
        self.assertIn(overwrite, ran)
        self.assertNotIn(
            "harness:", results[4]
        )  # the overwrite ran and was not refused
        self.assertEqual(
            ran.count(perl), 1
        )  # the first perl was refused; the second was stopped

    def test_the_refusal_names_the_rule_on_each_of_the_first_results(self) -> None:
        results, _ = self.replay(
            ["sed -i 's/a/b/' CHANGELOG.md", "perl -i -pe 's/a/b/' CHANGELOG.md"],
            [("sed -i", 4, SED_TEMP), ("perl -i", 255, PERL_TEMP)],
        )
        self.assertIn("harness: sandbox rule root-temp:", results[0])
        self.assertIn("harness: sandbox rule root-temp:", results[1])


class DedupeReplayTests(_ReplayCase):
    """data-dedupe-emails a1: a new unique.txt at the root is refused, whatever the variant."""

    def test_new_root_file_variants_are_stopped_after_the_limit(self) -> None:
        refused = BASH_DENIED.format(name="unique.txt")
        commands = [
            "echo a > unique.txt",
            "printf 'a\\n' > unique.txt",
            "touch unique.txt",
            "echo b > unique.txt",
        ]
        results, ran = self.replay(commands, [("unique.txt", 1, refused)])
        self.assertEqual(REFUSAL_LIMIT, 3)
        self.assertTrue(
            results[3].startswith(
                "error: shell_exec was refused by the sandbox 3 times on unique.txt"
            )
        )
        self.assertEqual(len(ran), 3)
        self.assertEqual(
            self.guard_events()[0]["detail"]["text"].split(";")[0],
            "3 sandbox refusals on unique.txt",
        )


class PaginationReplayTests(_ReplayCase):
    """bugfix-pagination a3: printf rewrites of an existing file succeed, so the guard stays quiet."""

    def test_successful_rewrites_of_an_existing_file_are_never_stopped(self) -> None:
        commands = [f"printf 'v{i}\\n' > paging.py" for i in range(5)]
        results, ran = self.replay(commands, [])
        self.assertEqual(ran, commands)
        self.assertTrue(
            all("harness:" not in r and "refused" not in r for r in results)
        )
        self.assertEqual(self.guard_events(), [])


if __name__ == "__main__":
    unittest.main()
