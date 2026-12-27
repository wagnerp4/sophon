"""Changing the model, the sandbox and the trust in AGENTS.md from the page."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.approval_registry import ApprovalRegistry
from cli.rules_commands import read_trusted_roots
from cli.serve.bus import EventBus
from cli.serve.controls import ChangeRefused, Choices
from cli.serve.engine import chat_engine_factory
from cli.serve.sessions import SessionBusy, SessionStore
from cli.terminal import parse_chat_argv

MODELS = {"ollama": ["small:1b", "big:26b", "nomic-embed-text"], "lmstudio": []}
KEY = "sk-" + "a1B2c3D4" * 5


def _models(backend: str, *, refresh: bool = False) -> list[str]:
    if not MODELS[backend]:
        raise RuntimeError("unreachable")
    return MODELS[backend]


class ControlsTests(unittest.TestCase):
    def setUp(self) -> None:
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name).resolve()
        self.project = self.root / "project"
        (self.project / ".git").mkdir(parents=True)
        (self.project / "AGENTS.md").write_text(f"Use tabs. {KEY}\n", encoding="utf-8")
        env = {
            "HOME": str(self.root),
            "USERPROFILE": str(self.root),
            "SOPHON_EVENT_LOG": "0",
            "SOPHON_CHAT_BACKEND": "ollama",
        }
        for patch in (
            mock.patch.dict(os.environ, env),
            mock.patch("backend.chat_resolve.list_server_models", _models),
            mock.patch("cli.chat.list_server_models", _models),
        ):
            patch.start()
            self.addCleanup(patch.stop)
        previous = os.getcwd()
        self.addCleanup(os.chdir, previous)
        os.chdir(self.project)

    def engine(self, choices: Choices | None = None, *argv: str):
        self.bus = EventBus()
        factory = chat_engine_factory(
            parse_chat_argv(list(argv or ("--model", "small:1b"))), choices
        )
        engine = factory(self.bus, ApprovalRegistry(1.0))
        self.addCleanup(engine.close)
        return engine

    def notes(self) -> list[str]:
        records = self.bus.read_after(0)[0]
        return [r["data"]["text"] for r in records if r["type"] == "chat.note"]

    def test_the_offer_names_what_is_there(self) -> None:
        offer = self.engine().options()
        self.assertEqual(
            [(m["id"], m["current"]) for m in offer["models"]],
            [("ollama:small:1b", True), ("ollama:big:26b", False)],
        )
        profiles = {p["name"]: p["current"] for p in offer["access"]["profiles"]}
        self.assertEqual(
            profiles, {"full": True, "workspace-write": False, "read-only": False}
        )
        rules = offer["rules"]
        self.assertEqual((rules["found"], rules["trusted"]), (True, False))
        self.assertIn("Use tabs.", rules["files"][0]["text"])
        self.assertNotIn("a1B2", rules["files"][0]["text"])

    def test_another_model_goes_on_with_the_same_chat(self) -> None:
        engine = self.engine()
        engine.restore([{"role": "user", "content": "hi"}])
        engine.change("model", {"name": "ollama:big:26b"})
        self.assertEqual(engine.facts()["model"], "big:26b")
        self.assertEqual(engine.history(), [{"role": "user", "content": "hi"}])
        self.assertEqual(self.notes(), ["The model is now big:26b."])

    def test_only_what_is_on_offer_is_accepted(self) -> None:
        engine = self.engine()
        before = engine.facts()
        for kind, value in (
            ("model", {"name": "ollama:big"}),
            ("model", {"name": "openai:gpt"}),
            ("model", {"name": "/tmp/weights"}),
            ("model", {}),
            ("access", {"name": "vm"}),
            ("access", {"name": "FULL"}),
            ("access", {"name": ["full"]}),
            ("rules", {"root": "/", "trusted": True}),
            ("rules", {"root": str(self.project), "trusted": 1}),
            ("rules", {"trusted": True}),
        ):
            with self.subTest(kind=kind, value=value), self.assertRaises(ChangeRefused):
                engine.change(kind, value)
        self.assertEqual(engine.facts(), before)
        self.assertEqual((self.notes(), read_trusted_roots()), ([], set()))

    def test_the_sandbox_changes_for_the_chat_and_the_next_ones(self) -> None:
        choices = Choices(self.root / "settings.json")
        engine = self.engine(choices)
        engine.change("access", {"name": "read-only"})
        self.assertEqual(engine.facts()["sandbox_profile"], "read-only")
        self.assertEqual(self.engine(choices).facts()["sandbox_profile"], "read-only")
        again = Choices(self.root / "settings.json")
        self.assertIsNone(again.access, "it is not kept in a file")

    def test_a_locked_sandbox_stays(self) -> None:
        policy = self.project / ".sophon"
        policy.mkdir()
        (policy / "harness.yaml").write_text(
            "assign:\n  - {model: 'ollama:*', sandbox: read-only, lock: true}\n",
            encoding="utf-8",
        )
        engine = self.engine()
        self.assertTrue(engine.options()["access"]["locked"])
        with self.assertRaises(ChangeRefused):
            engine.change("access", {"name": "full"})
        self.assertEqual(engine.facts()["sandbox_profile"], "read-only")

    def test_the_chosen_model_is_kept_for_the_next_start(self) -> None:
        path = self.root / "settings.json"
        self.engine(Choices(path)).change("model", {"name": "ollama:big:26b"})
        with mock.patch("cli.chat._pick_default_server_model", lambda _b: "small:1b"):
            kept = self.engine(Choices(path), "--max-new-tokens", "64")
            self.assertEqual(kept.facts()["model"], "big:26b")
        named = self.engine(Choices(path), "--model", "small:1b")
        self.assertEqual(named.facts()["model"], "small:1b")

    def test_a_damaged_settings_file_counts_as_none(self) -> None:
        path = self.root / "settings.json"
        for text in ("", "{", "[]", '{"model": 3}', "[" * 9000, '{"model": "gone"}'):
            path.write_text(text, encoding="utf-8")
            with self.subTest(text[:20]):
                self.assertEqual(
                    self.engine(Choices(path)).facts()["model"], "small:1b"
                )
        path.write_bytes(b"\xff\xfe")
        self.assertIsNone(Choices(path).model)

    def test_trust_is_given_and_taken_back(self) -> None:
        engine = self.engine()
        root = engine.options()["rules"]["root"]
        engine.change("rules", {"root": root, "trusted": True})
        self.assertTrue(engine.facts()["rules"]["trusted"])
        self.assertEqual(len(read_trusted_roots()), 1)
        engine.change("rules", {"root": root, "trusted": False})
        self.assertFalse(engine.facts()["rules"]["trusted"])
        self.assertEqual(len(self.notes()), 2)

    def test_nothing_changes_while_a_turn_runs(self) -> None:
        store = SessionStore(
            lambda _bus, _approvals: self.engine(), approval_timeout_s=1.0
        )
        session = store.create()
        session.retire()
        with self.assertRaises(SessionBusy):
            session.change("access", {"name": "read-only"})
        self.assertEqual(session.engine.facts()["sandbox_profile"], "full")

    def test_the_facts_can_be_sent(self) -> None:
        engine = self.engine()
        json.dumps([engine.facts(), engine.options()])


if __name__ == "__main__":
    unittest.main()
