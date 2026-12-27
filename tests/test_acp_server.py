"""The ACP agent against a scripted engine: what a client sends, and what it gets back."""

from __future__ import annotations

import json
import os
import random
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from serve_fakes import ScriptedEngine

from cli.acp.rpc import Connection
from cli.acp.server import AcpServer
from cli.rules_commands import UNTRUSTED_NOTE
from cli.serve.bus import EventBus
from cli.serve.controls import ChangeRefused
from cli.serve.sessions import Session, SessionStore


class AcpEngine(ScriptedEngine):
    """The scripted engine, with menus, and turns that stream, ask with a tool, and fail."""

    model = "ollama:one"

    def options(self) -> dict:
        return {
            "models": [
                {"id": f"ollama:{name}", "name": name, "backend": "ollama", "current": self.model == f"ollama:{name}"}
                for name in ("one", "two")
            ] + [{"id": "openai:far", "name": "far", "backend": "openai", "current": False, "asks": True}],
            "access": {
                "locked": False,
                "profiles": [{"name": "full", "network": True, "current": True}],
            },
                    }  # fmt: skip

    def change(self, kind: str, value: dict) -> None:
        if value["name"] not in ("ollama:one", "ollama:two"):
            raise ChangeRefused("that model is not available now")
        self.model = value["name"]
        self._publish("chat.note", text="The model is now another one.")

    def run_turn(self, text: str) -> None:
        if text == "boom":
            raise RuntimeError("no engine")
        if text not in ("tool", "cut", "rounds", "broken"):
            super().run_turn(text)
            return
        self._publish("turn.start")
        if text == "rounds":
            self._publish("run.end", status="max-rounds")
            return
        if text == "broken":
            self._publish("run.end", status="error", error="the model server is off")
            return
        self.bus.publish_live(
            {
                "type": "model.partial",
                "span_id": "m",
                "data": {"text": "", "thinking": "Hm"},
            }
        )
        self._publish("model.response", text="I look.")
        self._span("tool.start", "t", name="shell_exec", arguments={"command": "ls"})
        from harness.approval import PermissionRequest

        pending = self.approvals.open(PermissionRequest("shell_exec", "ls", []))
        self._span(
            "approval.request",
            "a",
            "t",
            request_id=pending.request_id,
            tool="shell_exec",
            summary="ls \u202e",
            summary_cut=text == "cut",
            risk="leaves-sandbox-or-irreversible",
        )
        decision, _source = self.approvals.wait(pending)
        done = decision == "once"
        self._span("tool.call", "t", name="shell_exec", status="done" if done else "refused", result="a.py")  # fmt: skip
        self._publish("run.end", status="completed")

    def _span(
        self, kind: str, span: str, parent: str | None = None, **data: object
    ) -> None:
        self.seq += 1
        self.bus.publish(
            {
                "seq": self.seq,
                "type": kind,
                "span_id": span,
                "parent_span_id": parent,
                "data": data,
            }
        )


class Client:
    """The other end of the stream. Answers permission requests with `answer`."""

    def __init__(self, factory=AcpEngine) -> None:
        to_agent, self._to_agent = os.pipe()
        self._from_agent, from_agent = os.pipe()
        self.engines: list = []
        self.updates: list[dict] = []
        self.asked: list[dict] = []
        self.answer: dict | None = {"outcome": "selected", "optionId": "once"}
        self._answers: dict = {}
        self._news = threading.Condition()
        self._count = 0

        def engine(bus, approvals):
            self.engines.append(factory(bus, approvals))
            return self.engines[-1]

        self.opened: list[Path] = []

        def open_store(folder: Path) -> SessionStore:
            self.opened.append(folder)
            return SessionStore(engine, approval_timeout_s=3.0)

        self.server = AcpServer(
            Connection(os.fdopen(to_agent, "rb"), os.fdopen(from_agent, "wb")),
            open_store,
            version="1",
        )
        self.thread = threading.Thread(target=self.server.run, daemon=True)
        self.thread.start()
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        with os.fdopen(self._from_agent, "rb") as stream:
            for line in stream:
                message = json.loads(line)
                assert message["jsonrpc"] == "2.0"
                with self._news:
                    if message.get("method") == "session/update":
                        self.updates.append(message["params"]["update"])
                    elif message.get("method") == "session/request_permission":
                        self.asked.append(message["params"])
                        if self.answer is not None:
                            self.write(
                                {
                                    "id": message["id"],
                                    "result": {"outcome": self.answer},
                                }
                            )
                    else:
                        self._answers[message["id"]] = message
                    self._news.notify_all()

    def raw(self, line: bytes) -> None:
        os.write(self._to_agent, line + b"\n")

    def write(self, message: dict) -> None:
        self.raw(json.dumps({"jsonrpc": "2.0", **message}).encode())

    def send(self, method: str, **params: object) -> int:
        self._count += 1
        self.write({"id": self._count, "method": method, "params": params})
        return self._count

    def wait(self, message_id: object) -> dict:
        self.until(lambda: message_id in self._answers)
        return self._answers.pop(message_id)

    def until(self, ready) -> None:
        with self._news:
            if not self._news.wait_for(ready, 5):
                raise AssertionError("no answer")

    def call(self, method: str, **params: object) -> dict:
        return self.wait(self.send(method, **params))

    def close(self) -> None:
        os.close(self._to_agent)
        self.thread.join(5)


def text(words: str) -> list[dict]:
    return [{"type": "text", "text": words}]


class AcpServerTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name).resolve()
        self.client = Client()
        self.addCleanup(self.client.close)

    def new(self) -> str:
        answer = self.client.call("session/new", cwd=str(self.folder), mcpServers=[])
        return answer["result"]["sessionId"]

    def prompt(self, name: str, words: str) -> dict:
        return self.client.call("session/prompt", sessionId=name, prompt=text(words))

    def said(self) -> list[str]:
        return [
            update["content"]["text"]
            for update in self.client.updates
            if update["sessionUpdate"] == "agent_message_chunk"
        ]

    def test_a_chat_from_the_start_to_the_answer(self) -> None:
        hello = self.client.call("initialize", protocolVersion=1)["result"]
        self.assertEqual(hello["protocolVersion"], 1)
        self.assertTrue(hello["agentCapabilities"]["loadSession"])
        name = self.new()
        self.assertEqual(
            self.prompt(name, "hello")["result"], {"stopReason": "end_turn"}
        )
        self.assertEqual(self.said(), ["hi"])

    def test_a_command_is_asked_about_and_the_answer_counts(self) -> None:
        name = self.new()
        self.prompt(name, "tool")
        asked = self.client.asked[0]
        self.assertEqual(asked["toolCall"]["toolCallId"], "t")
        self.assertTrue(asked["toolCall"]["rawInput"].startswith("ls \\u202e\n"))
        self.assertEqual(
            [item["kind"] for item in asked["options"]], ["allow_once", "reject_once"]
        )
        kinds = [update["sessionUpdate"] for update in self.client.updates]
        self.assertIn("agent_thought_chunk", kinds)
        self.assertLess(kinds.index("tool_call"), kinds.index("tool_call_update"))
        self.assertEqual(self.client.updates[-1]["status"], "completed")

    def test_whatever_is_not_a_yes_is_a_no(self) -> None:
        name = self.new()
        for answer in (
            {"outcome": "cancelled"},
            {"outcome": "selected", "optionId": "persist"},
            {"outcome": "selected", "optionId": ["once"]},
            {"outcome": "selected"},
            "once",
            {},
        ):
            with self.subTest(answer):
                self.client.answer = answer
                self.client.updates.clear()
                self.prompt(name, "tool")
                self.assertEqual(self.client.updates[-1]["status"], "failed")

    def test_a_command_that_is_not_shown_in_full_can_only_be_denied(self) -> None:
        name = self.new()
        self.client.answer = {"outcome": "selected", "optionId": "deny"}
        self.prompt(name, "cut")
        self.assertEqual(
            [item["optionId"] for item in self.client.asked[0]["options"]], ["deny"]
        )

    def test_a_stop_ends_the_turn_even_right_after_the_message(self) -> None:
        name = self.new()
        for _ in range(20):
            sent = self.client.send(
                "session/prompt", sessionId=name, prompt=text("wait")
            )
            self.client.write(
                {"method": "session/cancel", "params": {"sessionId": name}}
            )
            self.assertEqual(
                self.client.wait(sent)["result"], {"stopReason": "cancelled"}
            )

    def test_a_stop_ends_an_open_question(self) -> None:
        name = self.new()
        self.client.answer = None
        sent = self.client.send("session/prompt", sessionId=name, prompt=text("tool"))
        self.client.until(lambda: self.client.asked)
        self.client.write({"method": "session/cancel", "params": {"sessionId": name}})
        self.assertEqual(self.client.wait(sent)["result"], {"stopReason": "cancelled"})

    def test_other_endings_have_a_reason_the_user_can_read(self) -> None:
        name = self.new()
        self.assertEqual(
            self.prompt(name, "rounds")["result"]["stopReason"], "max_turn_requests"
        )
        self.assertIn("tool rounds", self.said()[-1])
        self.assertIn("server is off", self.prompt(name, "broken")["error"]["message"])
        self.assertIn("error", self.prompt(name, "boom"))
        self.assertIn("result", self.prompt(name, "hello"))

    def test_one_turn_at_a_time(self) -> None:
        name = self.new()
        first = self.client.send("session/prompt", sessionId=name, prompt=text("wait"))
        self.assertIn("wait for the reply", self.prompt(name, "hi")["error"]["message"])
        refused = self.client.call(
            "session/set_config_option",
            sessionId=name,
            configId="model",
            value="ollama:two",
        )
        self.assertIn("wait for the reply", refused["error"]["message"])
        self.client.write({"method": "session/cancel", "params": {"sessionId": name}})
        self.client.wait(first)

    def test_the_model_can_be_changed(self) -> None:
        name = self.new()

        def choose(value: object, option: str = "model") -> dict:
            return self.client.call(
                "session/set_config_option",
                sessionId=name,
                configId=option,
                value=value,
            )

        model, access = choose("ollama:two")["result"]["configOptions"]
        self.assertEqual(model["currentValue"], "ollama:two")
        self.assertEqual(access["options"][0]["name"], "Full access")
        for value, option in (
            ("ollama:three", "model"),
            (True, "model"),
            ("x", "rules"),
        ):
            self.assertEqual(choose(value, option)["error"]["code"], -32602)
        self.prompt(name, "hello")
        self.assertEqual(self.said(), ["hi"])  # the menu shows the change already

    def test_a_model_in_the_cloud_is_not_offered(self) -> None:
        """The client's menu cannot ask before the chat goes there."""
        made = self.client.call("session/new", cwd=str(self.folder), mcpServers=[])
        models = made["result"]["configOptions"][0]["options"]
        self.assertEqual([item["value"] for item in models], ["ollama:one", "ollama:two"])

    def test_a_chat_can_be_loaded(self) -> None:
        name = self.new()
        self.client.engines[0]._publish("message.user", text="hello")
        self.prompt(name, "hello")
        self.client.updates.clear()
        answer = self.client.call("session/load", cwd=str(self.folder), sessionId=name)
        self.assertEqual(len(answer["result"]["configOptions"]), 2)
        self.assertEqual(
            [update["content"]["text"] for update in self.client.updates],
            ["hello", "hi"],
        )
        self.client.updates.clear()
        self.prompt(name, "hello")
        self.assertEqual(self.said(), ["hi"])

    def test_one_process_works_in_one_project(self) -> None:
        with tempfile.TemporaryDirectory() as other:
            for cwd in ("relative", "", 7, None, str(self.folder / "gone"), "/\0"):
                answer = self.client.call("session/new", cwd=cwd)
                self.assertEqual(answer["error"]["code"], -32602, cwd)
            self.new()
            self.assertIn("error", self.client.call("session/new", cwd=other))
        self.new()
        self.assertEqual(self.client.opened, [self.folder])

    def test_notes_of_the_start_are_shown_once_also_after_a_change(self) -> None:
        name = self.new()
        self.client.engines[0]._publish("chat.note", text=UNTRUSTED_NOTE)
        self.choose(name, "ollama:two")
        self.prompt(name, "hello")
        self.prompt(name, "hello")
        self.assertIn("/rules trust", self.said()[0])
        self.assertEqual(self.said()[1:], ["hi", "hi"])

    def choose(self, name: str, value: str) -> dict:
        return self.client.call(
            "session/set_config_option", sessionId=name, configId="model", value=value
        )

    def reopen(self, name: str) -> None:
        """What the store does with an idle chat when there are too many."""
        store = self.client.server._store
        old = store._sessions[name]
        bus = EventBus(restored=old.bus.read_after(0)[0])
        store._sessions[name] = Session(
            name, "", "", bus, old.approvals, AcpEngine(bus, old.approvals)
        )
        self.client.engines.append(store._sessions[name].engine)

    def test_a_chat_that_opens_again_keeps_its_choices(self) -> None:
        name = self.new()
        self.choose(name, "ollama:two")
        self.reopen(name)
        self.assertIn("result", self.prompt(name, "hello"))
        self.assertEqual(self.client.engines[-1].model, "ollama:two")
        self.assertEqual(self.said(), ["hi"])

    def test_nothing_runs_when_a_choice_cannot_be_kept(self) -> None:
        name = self.new()
        self.choose(name, "ollama:two")
        with patch.object(AcpEngine, "change", side_effect=ChangeRefused("gone")):
            self.reopen(name)
            self.assertIn(
                "Check both menus", self.prompt(name, "hello")["error"]["message"]
            )
        self.assertEqual(self.client.engines[-1].remembered, [])
        self.assertEqual(
            self.client.updates[-1]["sessionUpdate"], "config_option_update"
        )
        self.assertIn("result", self.prompt(name, "hello"))

    def test_nothing_runs_with_other_menus_than_the_client_shows(self) -> None:
        """The project's rules can give an open or a reopened chat something else."""
        name = self.new()
        for reopen in (False, True):
            with self.subTest(reopen):
                self.assertIn("result", self.prompt(name, "hello"))
                if reopen:
                    self.reopen(name)
                engine = self.client.engines[-1]
                engine.model = "ollama:two"
                self.assertIn("error", self.prompt(name, "hello"))
                update = self.client.updates[-1]
                self.assertEqual(update["sessionUpdate"], "config_option_update")
                self.assertEqual(
                    update["configOptions"][0]["currentValue"], "ollama:two"
                )
                self.assertIn("result", self.prompt(name, "hello"))
                engine.model = "ollama:one"
                self.assertIn("error", self.prompt(name, "hello"))

    def test_an_error_while_a_chat_opens_again_is_not_forgotten(self) -> None:
        name = self.new()
        self.choose(name, "ollama:two")
        self.reopen(name)
        with patch.object(AcpEngine, "change", side_effect=RuntimeError("off")):
            self.assertIn("error", self.prompt(name, "hello"))
        self.assertIn("result", self.prompt(name, "hello"))
        self.assertEqual(self.client.engines[-1].model, "ollama:two")

    def test_an_error_after_a_note_is_an_error(self) -> None:
        name = self.new()
        self.client.engines[0]._publish("chat.note", text=UNTRUSTED_NOTE)
        self.choose(name, "ollama:two")
        self.assertIn("error", self.prompt(name, "boom"))

    def test_a_message_that_a_hook_refused_ends_the_turn(self) -> None:
        def refuse(engine: AcpEngine, _text: str) -> None:
            engine._publish("message.user", text="x")
            engine._publish("chat.note", text="blocked by hook")

        name = self.new()
        with patch.object(AcpEngine, "run_turn", refuse):
            self.assertEqual(
                self.prompt(name, "x")["result"], {"stopReason": "end_turn"}
            )
        self.assertEqual(self.said(), ["blocked by hook"])

    def test_a_program_that_wants_to_exit_does_not_end_the_worker(self) -> None:
        name = self.new()
        with patch.object(SessionStore, "get", side_effect=SystemExit(2)):
            self.assertIn("error", self.prompt(name, "x"))
        self.assertIn("result", self.prompt(name, "hello"))

    def test_files_in_a_message(self) -> None:
        name = self.new()
        blocks = [
            *text("look"),
            {"type": "resource_link", "name": "a", "uri": "file:///tmp/a%20b.py"},
            {
                "type": "resource",
                "resource": {"uri": "file:///tmp/c", "text": "c\ud800"},
            },
        ]
        self.client.call("session/prompt", sessionId=name, prompt=blocks)
        sent = self.client.engines[0].remembered[0]["content"]
        self.assertEqual(
            sent,
            "look\n\nFile: /tmp/a b.py\n\nFile: /tmp/c\n<file>\nc?\n</file>",
        )
        for wrong in (
            [],
            "x",
            [7],
            text(" "),
            [{"type": "image"}],
            text("x" * 200_001),
        ):
            answer = self.client.call("session/prompt", sessionId=name, prompt=wrong)
            self.assertEqual(answer["error"]["code"], -32602)

    def test_unknown_methods_and_chats(self) -> None:
        self.assertEqual(self.client.call("session/fork")["error"]["code"], -32601)
        self.assertEqual(self.prompt("ses_none", "x")["error"]["code"], -32002)
        self.new()
        self.assertEqual(self.prompt("../x", "x")["error"]["code"], -32002)

    def test_broken_input_never_ends_the_agent(self) -> None:
        name = self.new()
        chance = random.Random(7)
        good = json.dumps(
            {
                "jsonrpc": "2.0",
                "id": 1000,
                "method": "session/load",
                "params": {"sessionId": name, "cwd": str(self.folder)},
            }
        ).encode()
        parts = [
            b"null",
            b"[]",
            b"{}",
            b'"x"',
            b"-1",
            b"1e999",
            b"true",
            b'{"outcome":[]}',
        ]
        for _ in range(3000):
            line = bytearray(good)
            for _ in range(chance.randint(1, 4)):
                at = chance.randrange(len(line))
                if chance.random() < 0.5:
                    line[at] = chance.randrange(256)
                else:
                    line[at : at + chance.randint(0, 30)] = chance.choice(parts)
            self.client.raw(bytes(line).replace(b"\n", b" "))
        self.client.raw(b"[" * 100_000)
        self.client.raw(
            b'{"id":1.5,"method":"x"}\n{"id":"sophon-1","result":{}}\n{"id":[]}'
        )
        self.assertIn("result", self.prompt(name, "hello"))

    def test_the_end_of_the_input_stops_the_turn(self) -> None:
        client = Client()
        answer = client.call("session/new", cwd=str(self.folder))
        client.send(
            "session/prompt",
            sessionId=answer["result"]["sessionId"],
            prompt=text("wait"),
        )
        client.until(lambda: True)
        client.close()
        self.assertFalse(client.thread.is_alive())


if __name__ == "__main__":
    unittest.main()
