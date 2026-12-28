"""A tool that is switched off never runs, also when the model calls it and someone would approve."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli import chat, tool_switches
from cli.turn_events import begin_tool_call, call_refused
from harness.gate import Harness
from harness.policy import Policy
from integrations.zotero.tools import ZOTERO_TOOL_NAMES

_VOICE = {"speak": True, "transcribe": True}
# One tool of each group, and the setting that turns the group off.
_SETTINGS = {
    "shell_exec": "SOPHON_SHELL_TOOLS",
    "shell_read": "SOPHON_SHELL_TOOLS",
    "vm_type": "SOPHON_SHELL_TOOLS",
    "editor_read": "SOPHON_EDITOR_TOOLS",
    "editor_propose_edit": "SOPHON_EDITOR_TOOLS",
    "subagent": "SOPHON_SUBAGENT_TOOLS",
    "memory_propose": "SOPHON_MEMORY_TOOLS",
    "skill_read": "SOPHON_SKILL_TOOLS",
    "github_status": "SOPHON_GITHUB_TOOLS",
    "arxiv_search": "SOPHON_ARXIV_TOOLS",
    "vault_read": "SOPHON_OBSIDIAN_TOOLS",
    "zotero_read": "SOPHON_ZOTERO_TOOLS",
    "overleaf_read": "SOPHON_OVERLEAF_TOOLS",
    "gmail_read": "SOPHON_GOOGLE_TOOLS",
    "web_search": "SOPHON_WEB_SEARCH_TOOLS",
    "speak": "SOPHON_TTS_TOOL",
    "transcribe": "SOPHON_SST_TOOL",
}


class SwitchedOffTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.state = chat._SessionState(processor=None, model=None, meta=None)
        self.state.project_root = str(self.root)
        # Every rule says yes: only the switch can stop a call.
        self.state.harness = Harness(
            project_root=self.root, policy=Policy(allow=["*", *_SETTINGS])
        )
        self.asked: list[str] = []

    def call(self, name: str, arguments: dict | None = None, **more) -> str:
        def ask(request) -> str:
            self.asked.append(request.tool)
            return "once"

        begin_tool_call(self.state)
        call = SimpleNamespace(name=name, arguments=arguments or {}, **more)
        with mock.patch.object(chat, "_ask_permission", ask):
            return chat._execute_one_tool(self.state, call)

    def test_a_command_does_not_run_and_nobody_is_asked(self) -> None:
        made = self.root / "made"
        for value in ("0", ""):
            with mock.patch.dict(os.environ, {"SOPHON_SHELL_TOOLS": value}):
                said = self.call("shell_exec", {"command": f"touch '{made}'"})
            self.assertIn("error: shell_exec is switched off", said)
            self.assertIn("SOPHON_SHELL_TOOLS", said)
            self.assertFalse(made.exists())
            self.assertEqual(self.asked, [])
            self.assertEqual(self.state.last_permission, "off")
            self.assertTrue(call_refused(self.state))

    def test_the_same_command_runs_when_the_shell_is_on(self) -> None:
        with mock.patch.dict(os.environ, {"SOPHON_SHELL_TOOLS": "1"}):
            self.call("shell_exec", {"command": "echo hello"})
        self.assertNotEqual(self.state.last_permission, "off")

    def test_what_the_user_types_still_runs(self) -> None:
        with mock.patch.dict(os.environ, {"SOPHON_SHELL_TOOLS": "0"}):
            said = self.call("shell_exec", {"command": "echo typed"}, human=True)
        self.assertNotIn("switched off", said)

    def test_switched_off_while_the_question_is_open(self) -> None:
        made = self.root / "made"

        def authorize(*_args, **_more) -> None:
            os.environ["SOPHON_SHELL_TOOLS"] = "0"

        with (
            mock.patch.dict(os.environ, {"SOPHON_SHELL_TOOLS": "1"}),
            mock.patch.object(chat, "_authorize_tool", authorize),
        ):
            said = self.call("shell_exec", {"command": f"touch '{made}'"})
        self.assertIn("switched off", said)
        self.assertFalse(made.exists())

    def test_a_zotero_that_does_not_answer_is_not_switched_off(self) -> None:
        with (
            mock.patch.dict(os.environ, {"SOPHON_ZOTERO_TOOLS": ""}),
            mock.patch("integrations.zotero.client.zotero_available", return_value=False),
        ):  # fmt: skip
            for name in ZOTERO_TOOL_NAMES:
                self.assertIsNone(tool_switches.switched_off(name, voice=_VOICE))

    def test_every_group_is_stopped_by_its_own_setting(self) -> None:
        for name, setting in _SETTINGS.items():
            with (
                self.subTest(name),
                mock.patch.dict(os.environ, {setting: "0"}),
                mock.patch.object(Harness, "authorize", side_effect=AssertionError("asked")),
            ):  # fmt: skip
                self.assertIn(f"{name} is switched off", self.call(name))
                self.assertIn(setting, self.call(name))

    def test_a_tool_that_is_on_is_let_through(self) -> None:
        on = {setting: "1" for setting in _SETTINGS.values()}
        with (
            mock.patch.dict(os.environ, on),
            mock.patch("integrations.google.tools.list_accounts", return_value=["me"]),
            mock.patch(
                "integrations.overleaf.client.overleaf_available", return_value=True
            ),
        ):
            for name in _SETTINGS:
                with self.subTest(name):
                    self.assertIsNone(tool_switches.switched_off(name, voice=_VOICE))

    def test_every_tool_that_chat_can_run_has_a_switch(self) -> None:
        off = {setting: "0" for setting in _SETTINGS.values()}
        names = {name for group, _, _ in tool_switches._families() for name in group}
        self.assertLessEqual(_SETTINGS.keys() - _VOICE.keys(), names)
        with (
            mock.patch.dict(os.environ, off),
            mock.patch("integrations.google.tools.bookmarks_available", return_value=False),
        ):  # fmt: skip
            for name in names:
                with self.subTest(name):
                    said = tool_switches.switched_off(name, voice=_VOICE)
                    self.assertIn("switched off", said or "")

    def test_a_tool_of_someone_else_is_not_judged_here(self) -> None:
        self.assertIsNone(tool_switches.switched_off("their_tool", voice=_VOICE))
        self.assertIsNone(tool_switches.switched_off("", voice=_VOICE))


if __name__ == "__main__":
    unittest.main()
