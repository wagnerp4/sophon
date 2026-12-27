"""sophon-004: AGENTS.md in chat — session wiring, /rules, trust, subagents. Needs the tui extra."""

from __future__ import annotations

import os
import re
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
_TESTS = Path(__file__).resolve().parent
if str(_TESTS) not in sys.path:
    sys.path.insert(0, str(_TESTS))

from cli import chat
from cli import rules_commands as rc
from processing.text.context.builder import build_messages_for_model

IS_ROOT = hasattr(os, "geteuid") and os.geteuid() == 0
SOPHON_REPO = Path(__file__).resolve().parents[1]


class _Session(unittest.TestCase):
    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        base = Path(self._tmp.name).resolve()
        self.home = base / "home"
        self.home.mkdir()
        self.root = base / "repo"
        (self.root / ".git").mkdir(parents=True)
        (self.root / "AGENTS.md").write_text(
            "### Git\n\nUse Refs: <item-id> footers.\n", "utf-8"
        )
        env = {k: v for k, v in os.environ.items() if not k.startswith("SOPHON_RULES")}
        env.pop("SOPHON_LAUNCH_DIR_TOKEN", None)
        env.update({"SOPHON_SKIP_DOTENV": "1", "HOME": str(self.home)})
        patches = [
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(Path, "home", classmethod(lambda cls: self.home)),
            mock.patch("cli.host.launch.launch_dir", return_value=self.root),
            mock.patch.object(chat, "_emit", side_effect=self.emitted_append),
        ]
        self.emitted: list[str] = []
        for patcher in patches:
            patcher.start()
            self.addCleanup(patcher.stop)
        self.state = chat._SessionState(processor=None, model=None, meta=None)
        self.state.system_text = "SYSTEM"
        self.state.messages = [{"role": "user", "content": "hi"}]

    def emitted_append(self, msg: str) -> None:
        self.emitted.append(msg)

    def trust(self, root: Path) -> None:
        trust_file = self.home / ".sophon" / "trusted-rules.txt"
        trust_file.parent.mkdir(exist_ok=True)
        with open(trust_file, "a", encoding="utf-8") as handle:
            handle.write(os.path.normcase(str(root.resolve())) + "\n")

    def call(self) -> tuple[list[dict], object]:
        return chat._build_call_messages(self.state, None)

    def command(self, line: str) -> list[str]:
        start = len(self.emitted)
        chat._dispatch_command(self.state, line)
        return self.emitted[start:]

    def code_from(self, lines: list[str]) -> str:
        match = re.search(r"/rules trust (\d{6})", " ".join(lines))
        self.assertIsNotNone(match, lines)
        return match.group(1)


class InjectionTests(_Session):
    def test_ac1_block_right_after_system_text(self) -> None:
        self.trust(self.root)
        messages, built = self.call()
        self.assertEqual(messages[0], {"role": "system", "content": "SYSTEM"})
        self.assertEqual(messages[1]["role"], "system")
        self.assertIn("Repository conventions for repo", messages[1]["content"])
        self.assertIn("Use Refs: <item-id> footers.", messages[1]["content"])
        self.assertIn("rules", built.injected_blocks)

    def test_ac1_order_before_memory_skills_retrieval(self) -> None:
        built = build_messages_for_model(
            [{"role": "user", "content": "u"}],
            system_text="S",
            rules_block="R",
            skills_block="K",
            memory_turns=[{"role": "user", "content": "old"}],
        )
        contents = [m["content"] for m in built.messages if m["role"] == "system"]
        self.assertEqual(contents[0], "S")
        self.assertEqual(contents[1], "R")
        self.assertEqual(built.injected_blocks[0], "rules")

    def test_ac9_builder_without_rules_unchanged(self) -> None:
        base = [{"role": "user", "content": "u"}]
        built = build_messages_for_model(base, system_text="S", skills_block="K")
        self.assertEqual(
            built.messages,
            [
                {"role": "system", "content": "S"},
                {"role": "system", "content": "K"},
                {"role": "user", "content": "u"},
            ],
        )
        self.assertEqual(built.injected_blocks, ["skills"])

    def test_ac5_env_off_and_toggle(self) -> None:
        self.trust(self.root)
        with mock.patch.dict(os.environ, {"SOPHON_RULES": "0"}):
            off_state = chat._SessionState(processor=None, model=None, meta=None)
        self.assertFalse(off_state.rules_enabled)
        self.command("/rules off")
        messages, _ = self.call()
        self.assertFalse(
            any("Repository conventions" in str(m["content"]) for m in messages)
        )
        self.command("/rules on")
        messages, _ = self.call()
        self.assertTrue(
            any("Repository conventions" in str(m["content"]) for m in messages)
        )

    def test_editor_workspace_and_open_nested_file(self) -> None:
        self.trust(self.root)
        nested = self.root / "pkg" / "AGENTS.md"
        nested.parent.mkdir()
        nested.write_text("Nested pkg rule.", "utf-8")
        self.state.editor_workspace = self.root
        self.state.editor_open_path = str(self.root / "pkg" / "mod.py")
        messages, _ = self.call()
        self.assertIn("Nested pkg rule.", messages[1]["content"])
        self.assertIn("Conventions for pkg/", messages[1]["content"])

    def test_trusted_root_without_agents_md_equals_rules_off(self) -> None:
        (self.root / "AGENTS.md").unlink()
        self.trust(self.root)
        with_rules, _ = self.call()
        self.state.rules_enabled = False
        without, _ = self.call()
        self.assertEqual(with_rules, without)

    def test_block_survives_compaction(self) -> None:
        from processing.text.context.compact import apply_summary

        self.trust(self.root)
        self.state.messages = apply_summary(
            "earlier talk", [{"role": "user", "content": "now"}]
        )
        messages, _ = self.call()
        self.assertTrue(
            any("Repository conventions" in str(m["content"]) for m in messages)
        )


class CommandTests(_Session):
    def test_ac7_help_section_status_and_show(self) -> None:
        sections = dict(chat._HELP_SECTIONS)
        self.assertIn("rules", sections["skills"])
        self.trust(self.root)
        self.call()
        status = "\n".join(self.command("/rules"))
        self.assertIn(f"root: {self.root}", status)
        self.assertIn("trusted: yes", status)
        self.assertIn("cap: 12000 chars", status)
        self.assertIn("AGENTS.md", status)
        shown = "\n".join(self.command("/rules show"))
        from cli.key_prompt import redact_secrets

        self.assertIn(redact_secrets(self.state.last_rules.text), shown)

    def test_status_lists_skip_reasons(self) -> None:
        (self.root / "AGENTS.md").unlink()
        (self.root / "AGENTS.md").mkdir()
        status = "\n".join(self.command("/rules"))
        self.assertIn("skipped:", status)
        self.assertIn("(not a regular file)", status)

    def test_real_agents_md_is_safe_in_textual_transcript(self) -> None:
        from textual.content import Content

        from cli.chat_display import format_system_line
        from processing.text.context.rules import RulesLoader

        text = RulesLoader(100_000).build(SOPHON_REPO, None, lambda _r: True).text
        self.assertTrue(text)
        for line in [text, *text.split("\n")]:
            Content.from_markup(format_system_line(line, for_markup=True).markup)


class TrustTests(_Session):
    def test_the_app_names_a_way_that_works_without_slash_commands(self) -> None:
        from cli.rules_commands import _untrusted_note
        from cli.serve.engine import serve_io
        from cli.session_io import bound_io

        self.assertIn("/rules shows it", _untrusted_note())
        with bound_io(serve_io(lambda _text: None)):
            self.assertNotIn("/rules", _untrusted_note())  # the page asks the question itself

    def test_ac12_untrusted_notice_once_and_no_injection(self) -> None:
        first, _ = self.call()
        self.call()
        notices = [m for m in self.emitted if "not trusted" in m]
        self.assertEqual(len(notices), 1)
        self.assertNotIn(
            str(self.root), notices[0]
        )  # unprompted notice carries no path
        self.assertFalse(
            any("Repository conventions" in str(m["content"]) for m in first)
        )

    def test_ac12_trust_flow(self) -> None:
        trust_file = self.home / ".sophon" / "trusted-rules.txt"
        code = self.code_from(self.command("/rules trust"))
        self.assertFalse(trust_file.exists())
        self.command(
            "/rules trust 000000" if code != "000000" else "/rules trust 111111"
        )
        self.assertFalse(trust_file.exists())
        self.command(f"/rules trust {code}")  # the wrong attempt used up the code
        self.assertFalse(trust_file.exists())
        code = self.code_from(self.command("/rules trust"))
        self.command(f"/rules trust {code}")
        self.assertTrue(rc.is_trusted(self.root))
        messages, _ = self.call()
        self.assertIn("Repository conventions", messages[1]["content"])
        self.command("/rules untrust")
        self.assertFalse(rc.is_trusted(self.root))

    def test_ac12_code_from_other_root_or_earlier_request_rejected(self) -> None:
        other = Path(self._tmp.name).resolve() / "other"
        (other / ".git").mkdir(parents=True)
        code_a = self.code_from(self.command("/rules trust"))
        self.state.editor_workspace = other
        self.command(f"/rules trust {code_a}")
        self.assertFalse(rc.is_trusted(other))
        self.state.editor_workspace = None
        first = self.code_from(self.command("/rules trust"))
        second = self.code_from(self.command("/rules trust"))
        self.assertNotEqual(first, second)
        self.command(f"/rules trust {first}")
        self.assertFalse(rc.is_trusted(self.root))

    def test_ac12_code_expires(self) -> None:
        code = self.code_from(self.command("/rules trust"))
        key = rc._key(self.root)
        value, _deadline = self.state.rules_trust_codes[key]
        self.state.rules_trust_codes[key] = (value, 0.0)
        self.command(f"/rules trust {code}")
        self.assertFalse(rc.is_trusted(self.root))

    def test_ac12_exact_match_and_sophon_checkout_untrusted(self) -> None:
        self.trust(self.root)
        child = self.root / "sub"
        (child / ".git").mkdir(parents=True)
        self.assertFalse(rc.is_trusted(child))
        self.assertFalse(rc.is_trusted(SOPHON_REPO))

    def test_ac12_bad_trust_files_mean_untrusted(self) -> None:
        trust_file = self.home / ".sophon" / "trusted-rules.txt"
        trust_file.parent.mkdir()
        trust_file.write_bytes(b"\xff\xfe not utf8")
        self.assertFalse(rc.is_trusted(self.root))
        trust_file.write_bytes(b"x" * (rc._MAX_TRUST_FILE_BYTES + 10))
        self.assertFalse(rc.is_trusted(self.root))
        trust_file.unlink()
        trust_file.mkdir()  # unreadable as a file
        self.assertFalse(rc.is_trusted(self.root))

    def test_ac12_trust_path_resolved_at_call_time_and_policy_protected(self) -> None:
        from harness.policy import is_policy_path, trusted_rules_path

        self.assertEqual(
            trusted_rules_path(), self.home / ".sophon" / "trusted-rules.txt"
        )
        self.assertTrue(is_policy_path(trusted_rules_path(), SOPHON_REPO))

    @unittest.skipIf(IS_ROOT or os.name != "posix", "needs non-root POSIX")
    def test_trust_with_unwritable_home_dir_reports(self) -> None:
        sophon_dir = self.home / ".sophon"
        sophon_dir.mkdir()
        sophon_dir.chmod(0o500)
        self.addCleanup(sophon_dir.chmod, 0o755)
        code = self.code_from(self.command("/rules trust"))
        out = self.command(f"/rules trust {code}")
        self.assertTrue(any("could not write" in line for line in out), out)
        self.assertFalse(rc.is_trusted(self.root))

    def test_refuses_root_with_control_characters(self) -> None:
        odd = Path(self._tmp.name).resolve() / "odd\nname"
        (odd / ".git").mkdir(parents=True)
        self.state.editor_workspace = odd
        out = self.command("/rules trust")
        self.assertTrue(any("control characters" in line for line in out), out)


class SubagentTests(unittest.TestCase):
    def _first_call_system(self, parent: object) -> str:
        from test_subagent import _FakeCompletion

        from harness.subagent.driver import run_in_process
        from harness.subagent.types import SubagentStartRequest

        captured: dict = {}

        def complete_turn(state, messages, tools):
            captured.setdefault("messages", [dict(m) for m in messages])
            return _FakeCompletion("ok")

        run_in_process(
            parent,
            SubagentStartRequest(prompt="go", description="job"),
            "spawn",
            1,
            complete_turn=complete_turn,
            session_tools=lambda _s: ([], None),
            execute_tool=lambda *_a, **_k: "unused",
        )
        return "\n".join(
            str(m.get("content"))
            for m in captured["messages"]
            if m.get("role") == "system"
        )

    def test_ac8_parent_rules_in_front_of_delegation_scope(self) -> None:
        from test_subagent import _parent

        from harness.subagent.types import DELEGATION_SCOPE

        parent = _parent(
            rules_enabled=True, last_rules=SimpleNamespace(text="PARENT-RULES")
        )
        system = self._first_call_system(parent)
        self.assertIn("PARENT-RULES", system)
        self.assertLess(
            system.index("PARENT-RULES"), system.index(DELEGATION_SCOPE[:40])
        )
        off = _parent(
            rules_enabled=False, last_rules=SimpleNamespace(text="PARENT-RULES")
        )
        self.assertNotIn("PARENT-RULES", self._first_call_system(off))
        self.assertNotIn("PARENT-RULES", self._first_call_system(_parent()))


if __name__ == "__main__":
    unittest.main()
