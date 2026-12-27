"""What an ACP client is shown: replies, tools, questions. And the real command, as a client starts it."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.acp.approvals import MAX_DIFF_CHARS, permission_request
from cli.acp.translate import Translator, ending, text_content, tool_kind, tool_title
from cli.code_assist import FileEdit


def live(text: str, thinking: str = "", span: str = "m") -> dict:
    data = {"text": text, "thinking": thinking}
    return {"type": "model.partial", "span_id": span, "data": data}


class TranslatorTests(unittest.TestCase):
    def setUp(self) -> None:
        self.translator = Translator()

    def said(self, *records: dict, kind: str = "agent_message_chunk") -> list[str]:
        updates = [u for r in records for u in self.translator.updates(r)]
        return [u["content"]["text"] for u in updates if u["sessionUpdate"] == kind]

    def test_only_new_text_is_sent(self) -> None:
        done = {
            "seq": 1,
            "type": "model.response",
            "span_id": "m",
            "data": {"text": " One two three."},
        }
        self.assertEqual(
            self.said(
                live("One"), live("One two"), live("One"), live("One two three"), done
            ),
            ["One", " two", " three", "."],
        )

    def test_a_reply_that_changed_is_sent_whole_as_a_new_message(self) -> None:
        self.translator.updates(live("the key is"))
        done = {
            "type": "model.response",
            "span_id": "m",
            "data": {"text": "[masked] is"},
        }
        update = self.translator.updates(done)[0]
        self.assertEqual(update["content"]["text"], "[masked] is")
        self.assertNotEqual(update["messageId"], "m")

    def test_thinking_goes_on_when_its_start_is_cut(self) -> None:
        words = " ".join(str(number) for number in range(400))
        said = self.said(
            live("", "I look in `"),
            live("", "I look in"),
            live("", "I look in `a.py`"),
            live("", words[:1000], "n"),
            live("", words[300:1200], "n"),
            live("", "other", "n"),
            kind="agent_thought_chunk",
        )
        self.assertEqual(
            said,
            ["I look in `", "a.py`", words[:1000], words[1000:1200], "\n…\nother"],
        )

    def test_a_subagent_shows_only_its_tools(self) -> None:
        def record(kind: str, span: str, parent: str, **data: object) -> dict:
            return {
                "type": kind,
                "span_id": span,
                "parent_span_id": parent,
                "data": data,
            }

        self.translator.updates(record("subagent.start", "s", "t"))
        self.translator.updates(record("turn.start", "u", "s"))
        inner = record("model.response", "m", "u", text="for the other agent")
        self.assertEqual(self.translator.updates(inner), [])
        call = self.translator.updates(
            record("tool.start", "c", "u", name="web_search")
        )
        self.assertEqual(call[0]["kind"], "search")

    def test_a_tool_that_never_started_still_shows(self) -> None:
        record = {
            "type": "tool.call",
            "span_id": "g",
            "data": {"name": "shell_exec", "status": "refused", "result": "no"},
        }
        updates = self.translator.updates(record)
        self.assertEqual([u["sessionUpdate"] for u in updates], ["tool_call", "tool_call_update"])  # fmt: skip
        self.assertEqual(updates[1]["status"], "failed")

    def test_damaged_records_do_no_harm(self) -> None:
        kinds = ("model.partial", "model.response", "tool.start", "tool.partial", "tool.call", "context.sections", "chat.note", "message.user", "run.end")  # fmt: skip
        for kind in kinds:
            for data in (None, [], {}, {"text": 5}, {"name": 5, "arguments": 5, "total": True, "window": "x"}):  # fmt: skip
                self.translator.updates({"type": kind, "data": data}, replay=True)

    def test_titles_kinds_and_output(self) -> None:
        self.assertEqual(tool_title("shell_exec", {"command": "ls\nrm x"}), "ls…")
        self.assertEqual(tool_title("vault_read", {"path": "a"}), "vault read: a")
        self.assertEqual(tool_kind("zotero_search"), "search")
        self.assertEqual(tool_kind("anything"), "other")
        fenced = text_content("```\nx")[0]["content"]["text"]
        self.assertTrue(fenced.startswith("````\n"))

    def test_an_unknown_ending_is_an_error(self) -> None:
        self.assertEqual(ending({"status": "error", "error": "off"}), ("", "off"))
        self.assertIn("odd", ending({"status": "odd"})[1])


class PermissionTests(unittest.TestCase):
    def ask(self, edit: FileEdit | None = None, **data: object) -> tuple:
        return permission_request({"tool": "shell_exec", "summary": "ls", **data}, "t", edit)  # fmt: skip

    def test_all_of_the_command_is_in_the_question(self) -> None:
        command = "echo a\n" * 50 + "rm -rf \u200bx"
        shown, asked = self.ask(summary=command, cwd="/w", sandbox_profile="full")
        text = command.replace("\u200b", "\\u200b")
        self.assertNotIn("title", asked["toolCall"])
        self.assertTrue(asked["toolCall"]["rawInput"].startswith(text))
        self.assertIn("without a sandbox", asked["toolCall"]["rawInput"])
        self.assertIn(text, shown["content"][0]["content"]["text"])
        # Longer than Orca shows there: then it is the title, which is not cut.
        call = self.ask(summary=command * 20)[1]["toolCall"]
        self.assertEqual(call["title"], text * 20)
        self.assertNotIn("rawInput", call)

    def test_always_allow_only_where_the_engine_offers_it(self) -> None:
        def options(**data: object) -> list[str]:
            return [item["optionId"] for item in self.ask(**data)[1]["options"]]

        safe = {"persist_offered": True, "risk": "in-project-undoable"}
        self.assertEqual(options(**safe), ["once", "persist", "deny"])
        self.assertEqual(options(**{**safe, "risk": "other"}), ["once", "deny"])
        self.assertEqual(options(**safe, summary_cut=True), ["deny"])

    def test_an_edit_is_a_diff(self) -> None:
        path = Path("/w/a.py")
        edit = FileEdit(path, "\tone\n", "\ttwo\u202e\n")
        data = {"tool": "apply_edit", "summary": "-one\n+two", "in_project": True}
        call, asked = self.ask(edit, **data)
        self.assertTrue(asked["toolCall"]["rawInput"].startswith("-one\n+two"))
        self.assertEqual(
            call["content"],
            [{"type": "diff", "path": str(path), "oldText": "\tone\n", "newText": "\ttwo\\u202e\n"}],
        )  # fmt: skip
        new = self.ask(FileEdit(path, "", "x\n"), **data)[0]
        self.assertNotIn("oldText", new["content"][0])
        for other in (None, FileEdit(path, "", "x" * (MAX_DIFF_CHARS + 1))):
            shown = self.ask(other, **data)[0]["content"][0]
            self.assertIn("+two", shown["content"]["text"])
        outside = self.ask(edit, **{**data, "in_project": False})[0]
        self.assertIn("outside the project", outside["title"])
        long = self.ask(edit, **{**data, "summary": "+x\n" * 3000})[1]["toolCall"]
        self.assertIn("Read it in the chat above", long["title"])


class CommandTests(unittest.TestCase):
    def test_only_messages_reach_the_client(self) -> None:
        """Started from another folder, the way a client may do it."""
        code = (
            "import sys; sys.argv[0] = 'sophon-cli'; import cli.acp.server as s\n"
            "import os\n"
            "def loud(self, params):\n"
            "    print('noise'); os.system('echo noise; cat'); return {}\n"
            "s.AcpServer._initialize = loud\n"
            "from cli.terminal import main; main()"
        )
        with tempfile.TemporaryDirectory() as home:
            done = subprocess.run(
                [sys.executable, "-P", "-c", code, "acp"],
                input=b'{"id": 1, "method": "initialize"}\n{"id": 2, "method": "x"}\n',
                capture_output=True,
                cwd=home,
                env={**os.environ, "HOME": home, "PYTHONPATH": str(_SRC)},
                timeout=60,
                check=False,
            )
        answers = [json.loads(line) for line in done.stdout.splitlines()]
        self.assertEqual(done.returncode, 0, done.stderr.decode())
        self.assertEqual(sorted(answer["id"] for answer in answers), [1, 2])
        self.assertEqual(done.stderr.count(b"noise"), 2)


if __name__ == "__main__":
    unittest.main()
