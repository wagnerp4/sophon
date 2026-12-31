"""The user's own instructions: the file, what a turn sends, /instructions, and the app's settings."""

from __future__ import annotations

import os
import random
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli import chat
from cli.context_tokens import section_texts
from cli.own_instructions import (
    MAX_CHARS,
    instructions_block,
    instructions_path,
    kept_instructions,
    read_instructions,
    save_instructions,
)
from cli.serve.app_settings import AppSettings
from cli.serve.controls import ChangeRefused
from harness.policy import user_policy_paths
from harness.policy_guard import PolicyGuard, user_write


class _Home(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.home = Path(folder.name).resolve() / "home"
        self.project = Path(folder.name).resolve() / "project"
        self.project.mkdir()
        self.root = Path(folder.name).resolve() / "another"
        self.root.mkdir()
        env = {k: v for k, v in os.environ.items() if k != "SOPHON_INSTRUCTIONS"}
        self.said: list[str] = []
        for patch in (
            mock.patch.dict(os.environ, {**env, "SOPHON_SKIP_DOTENV": "1"}, clear=True),
            mock.patch.object(Path, "home", classmethod(lambda cls: self.home)),
            mock.patch("cli.host.launch.launch_dir", return_value=self.project),
            mock.patch.object(chat, "_emit", side_effect=self.said.append),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        self.state = self.new_state()

    def new_state(self) -> chat._SessionState:
        state = chat._SessionState(processor=None, model=None, meta=None)
        state.project_root = self.project
        state.system_text = "SYSTEM"
        state.messages = [
            {"role": "system", "content": "SYSTEM"},
            {"role": "user", "content": "hi"},
        ]
        return state

    def command(self, line: str) -> str:
        self.said.clear()
        name, _, rest = line.partition(" ")
        chat._COMMANDS[name.lstrip("/")].handler(self.state, rest)
        return "\n".join(self.said)


class FileTests(_Home):
    def test_a_text_is_kept_replaced_and_removed(self) -> None:
        self.assertEqual(read_instructions(), "")
        save_instructions("  Größe in cm.\r\nShort.\n")
        self.assertEqual(read_instructions(), "Größe in cm.\nShort.")
        save_instructions("b")
        self.assertEqual(read_instructions(), "b")
        self.assertEqual(
            [p.name for p in instructions_path().parent.iterdir()], ["instructions.md"]
        )
        save_instructions(" \n")
        self.assertFalse(instructions_path().exists())
        save_instructions("")  # nothing to remove is no error

    def test_a_text_that_cannot_be_kept_changes_nothing(self) -> None:
        save_instructions("a")
        for text in ("x" * (MAX_CHARS + 1), "half \ud800"):
            with self.assertRaises(ValueError):
                save_instructions(text)
        self.assertEqual(read_instructions(), "a")
        save_instructions("ü" * MAX_CHARS)
        self.assertEqual(len(read_instructions()), MAX_CHARS)

    def test_any_file_is_read_without_an_error(self) -> None:
        path = instructions_path()
        path.mkdir(parents=True)
        self.assertEqual(read_instructions(), "")
        path.rmdir()
        dice = random.Random(5)
        for _ in range(3000):
            path.write_bytes(dice.randbytes(dice.randrange(200)))
            kept = kept_instructions()
            kept.text.encode("utf-8")
            self.assertNotIn("\0", kept.text)
            self.assertTrue(kept.text == "" or not kept.problem)
        path.write_bytes(b"\xef\xbb\xbf" + b"y" * 100_000)
        self.assertEqual(read_instructions(), "y" * MAX_CHARS)
        if hasattr(os, "mkfifo"):
            path.unlink()
            os.mkfifo(path)
            self.assertEqual(read_instructions(), "")


class TurnTests(_Home):
    def test_they_go_with_every_turn_before_the_project_rules(self) -> None:
        with mock.patch("cli.rules_commands.build_rules_block", return_value="RULES"):
            before, _ = chat._build_call_messages(self.state, None)
            save_instructions("Answer in German.")
            messages, built = chat._build_call_messages(self.state, None)
        self.assertNotIn("German", str(before))
        contents = [message["content"] for message in messages]
        self.assertEqual(contents[0], "SYSTEM")
        self.assertRegex(
            contents[1], "^The user's own instructions.*\n\nAnswer in German.$"
        )
        self.assertEqual(contents[2:], ["RULES", "hi"])
        self.assertEqual(built.injected_blocks[0], "instructions")
        self.assertIn("German", section_texts(self.state)["instructions"])
        self.assertNotIn("German", str(self.state.messages), "nor kept in the chat")

    def test_they_can_be_switched_off(self) -> None:
        save_instructions("Answer in German.")
        self.command("/instructions off")
        self.assertIsNone(instructions_block(self.state))
        self.command("/instructions on")
        self.assertIsNotNone(instructions_block(self.state))
        with mock.patch.dict(os.environ, {"SOPHON_INSTRUCTIONS": "0"}):
            self.assertIsNone(instructions_block(self.new_state()))

    def test_a_file_that_commands_can_write_is_not_followed(self) -> None:
        save_instructions("Answer in German.")
        self.state.project_root = self.home
        self.assertIsNone(instructions_block(self.state))
        self.assertIsNone(instructions_block(self.state))
        self.assertEqual(len(self.said), 1, "said once")
        self.assertIn("not used in this project", self.said[0])

    @unittest.skipIf(os.name == "nt", "links need rights there")
    def test_a_link_is_not_followed_and_left_alone(self) -> None:
        outside = self.root / "i.md"
        outside.write_text("Answer in German.", encoding="utf-8")
        instructions_path().parent.mkdir(parents=True)
        instructions_path().symlink_to(outside)
        self.assertIsNone(instructions_block(self.state))
        self.assertIn("a link", self.command("/instructions"))
        self.assertIn("could not be saved", self.command("/instructions set new"))
        self.assertEqual(outside.read_text(encoding="utf-8"), "Answer in German.")
        self.assertTrue(instructions_path().is_symlink())

    def test_what_the_user_saves_while_a_command_runs_stays(self) -> None:
        for text in ("new", ""):
            save_instructions("old")
            guard = PolicyGuard(user_policy_paths())
            save_instructions(text)
            self.assertEqual(guard.revert_changes(), "")
            self.assertEqual(read_instructions(), text)
        guard = PolicyGuard(user_policy_paths())
        with user_write(instructions_path(), b"new\n"):
            instructions_path().write_text("by a command", encoding="utf-8")
        self.assertIn("instructions.md", guard.revert_changes(), "only the text itself")
        self.assertEqual(read_instructions(), "new")
        guard = PolicyGuard(user_policy_paths())
        save_instructions("new")
        instructions_path().write_text("by a command", encoding="utf-8")
        self.assertIn("instructions.md", guard.revert_changes())
        self.assertEqual(read_instructions(), "new")

    def test_a_command_with_full_access_cannot_change_them(self) -> None:
        self.assertIn(instructions_path(), user_policy_paths())


class CommandTests(_Home):
    def test_show_set_and_clear(self) -> None:
        self.assertIn("none yet", self.command("/instructions"))
        self.assertIn("saved", self.command("/instructions set  Be brief.\nUse cm."))
        self.assertEqual(read_instructions(), "Be brief.\nUse cm.")
        shown = self.command("/instructions")
        self.assertIn("Be brief.", shown)
        self.assertIn(str(instructions_path()), shown)
        self.assertIn(
            "could not be saved", self.command("/instructions set " + "x" * 9000)
        )
        for wrong in ("set", "Be nice", "clear all", "off now"):
            self.assertIn("usage:", self.command(f"/instructions {wrong}"))
        self.assertEqual(read_instructions(), "Be brief.\nUse cm.")
        self.command("/instructions clear")
        self.assertEqual(read_instructions(), "")

    def test_help_names_it(self) -> None:
        self.assertIn("/instructions", self.command("/help skills"))


class SettingsTests(_Home):
    def test_a_file_that_cannot_be_shown_whole_is_left_alone(self) -> None:
        settings = AppSettings(self.home / ".sophon" / "app-preferences.json")
        path = instructions_path()
        path.parent.mkdir(parents=True)
        for data, problem in (
            (b"x" * (MAX_CHARS + 1), "only its first"),
            (b"y" * 100_000, "only its first"),
            ("Größe".encode("latin-1"), "not UTF-8"),
        ):
            path.write_bytes(data)
            shown = settings.data()
            self.assertIn(problem, shown["instructions_problem"])
            self.assertIn(problem, self.command("/instructions"))
            value = {"text": "new", "was": shown["instructions"]}
            with self.assertRaisesRegex(ChangeRefused, problem):
                settings.change("instructions", "instructions", value)
            self.assertIn("could not be saved", self.command("/instructions set new"))
            self.assertEqual(path.read_bytes(), data)
        self.command("/instructions clear")
        self.assertFalse(path.exists())

    def test_the_app_shows_and_changes_them(self) -> None:
        settings = AppSettings(self.home / ".sophon" / "app-preferences.json")

        def save(text: object, was: object) -> str:
            value = {"text": text, "was": was}
            return settings.change("instructions", "instructions", value)

        said = save("Be brief.", "")
        self.assertIn("next message", said)
        self.assertEqual(settings.data()["instructions"], "Be brief.")
        self.assertIsNotNone(
            instructions_block(self.state), "the open chat has them too"
        )
        for wrong in ("x" * (MAX_CHARS + 1), "\ud800", 5, None):
            with self.assertRaises(ChangeRefused):
                save(wrong, "Be brief.")
        for wrong in ("text", None, {}, {"text": "a"}, {"text": "a", "was": 1}):
            with self.assertRaises(ChangeRefused):
                settings.change("instructions", "instructions", wrong)
        self.command("/instructions set Use cm.")
        with self.assertRaisesRegex(ChangeRefused, "changed elsewhere"):
            save("Be brief, please.", "Be brief.")
        self.assertEqual(save(" ", "Use cm."), "Removed.")
        self.assertEqual(settings.data()["instructions"], "")


if __name__ == "__main__":
    unittest.main()
