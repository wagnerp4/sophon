"""Changing the model, the sandbox and the trust in AGENTS.md from the page."""

from __future__ import annotations

import json
import os
import sys
import tempfile
import time
import unittest
from http.client import BadStatusLine
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.model_tuning import Tuning
from cli.approval_registry import ApprovalRegistry
from cli.rules_commands import read_trusted_roots
from cli.serve.bus import EventBus
from cli.serve.controls import ChangeRefused, Choices, start_with
from cli.serve.engine import chat_engine_factory
from cli.serve.saved_chats import settings_path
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
            # A developer's own .env is loaded with override and would replace the values above.
            "SOPHON_SKIP_DOTENV": "1",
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

    def test_the_page_learns_if_the_model_takes_images(self) -> None:
        for takes in (True, False):
            with mock.patch("backend.image_input.server_takes_images", return_value=takes) as ask:
                self.assertIs(self.engine().facts()["images"], takes)
            ask.assert_called_with("ollama", "small:1b")

    def test_context_and_thinking_are_chosen_and_kept(self) -> None:
        shown = {
            "model_info": {"x.context_length": 131_072},
            "thinking": {"values": [False, True], "default": True},
        }
        with mock.patch("backend.model_tuning._ollama_show", lambda _model: shown):
            engine = self.engine(Choices(settings_path()))
            facts = engine.facts()
            self.assertEqual(facts["reasoning"], {"offered": True, "name": "on"})
            self.assertEqual((facts["context"]["offered"], facts["context"]["tokens"]), (True, None))
            engine.change("context", {"name": "65536"})
            engine.change("reasoning", {"name": "off"})
            for kind, name in (("context", "1"), ("reasoning", "high"), ("context", 5)):
                with self.assertRaises(ChangeRefused):
                    engine.change(kind, {"name": name})
            context = engine.facts()["context"]
            self.assertEqual((context["tokens"], context["window"], context["window_known"]), (65_536, 65_536, True))
            engine.change("model", {"name": "ollama:big:26b"})
            self.assertIsNone(engine.facts()["context"]["tokens"])
            later = self.engine(Choices(settings_path()))
            self.assertEqual(later.facts()["reasoning"]["name"], "off")
            self.assertEqual(later.facts()["context"]["tokens"], 65_536)

    def test_the_window_is_what_the_server_loaded(self) -> None:
        from cli.context_tokens import section_lines

        engine = self.engine()
        loaded = "backend.ollama.context_size._loaded_context"
        for found, window, known in ((8192, 8192, True), (None, 32_768, False), (OSError(), 32_768, False)):
            with self.subTest(found=found), mock.patch(loaded, side_effect=[found]):
                context = engine.facts()["context"]
                self.assertEqual((context["window"], context["window_known"]), (window, known))
                self.assertIn(f"window {window}{'' if known else ' assumed'})", section_lines(engine._state, window, known)[0])

    def test_the_tokens_command_names_one_size(self) -> None:
        from cli import chat

        state = self.engine()._state
        state.stats.last_ctx_tokens = 4096
        for found, first in ((8192, "context: 4096 / 8192 tokens (50.0%)"), (None, "context: 4096 / about 32768 tokens from")):
            with (
                self.subTest(found=found),
                mock.patch("backend.ollama.context_size._loaded_context", return_value=found) as asked,
                mock.patch.object(chat, "_emit") as said,
            ):
                chat._cmd_tokens(state, "")
                lines = "\n".join(call.args[0] for call in said.call_args_list)
                self.assertIn(first, lines)
                self.assertIn(f"window {found or 32768}", lines)
                asked.assert_called_once()

    def test_a_server_that_settles_on_another_size_or_hangs(self) -> None:
        from backend.ollama import context_size
        from backend.ollama.backend import ollama_base_url
        from cli.context_window import context_window

        engine = self.engine()
        state = engine._state
        with mock.patch("backend.model_tuning._ollama_show", return_value={"model_info": {"x.context_length": 131_072}}):
            engine.facts()
            engine.change("context", {"name": "65536"})
        self.assertEqual(context_window(state), (65_536, True))
        key = (ollama_base_url(), "small:1b")
        with mock.patch.dict(context_size._settled, {key: (65_536, 8192, 1)}):
            self.assertEqual(context_window(state), (8192, True))
        state.tuning = {}
        with (
            mock.patch.object(context_size, "_SHOW_WAIT_S", 0.05),
            mock.patch.object(context_size, "_loaded_context", lambda *_args: time.sleep(1)),
        ):
            start = time.monotonic()
            self.assertEqual(context_window(state), (32_768, False))
            self.assertLess(time.monotonic() - start, 0.8)

    def test_only_a_local_ollama_is_asked_for_its_size(self) -> None:
        from cli.context_window import context_window

        state = self.engine()._state
        with mock.patch("backend.ollama.context_size._loaded_context", return_value=8192) as asked:
            state.stats.max_position_embeddings = 4096  # local weights say it themselves
            self.assertEqual(context_window(state), (4096, True))
            state.stats.max_position_embeddings = None
            state.backend_id = "lmstudio"
            self.assertEqual(context_window(state), (32_768, False))
            state.backend_id = "openai"
            self.assertEqual(context_window(state), (128_000, False))
            asked.assert_not_called()

    def test_a_cloud_model_needs_a_yes_and_stays_in_its_chat(self) -> None:
        listed = {**MODELS, "openai": ["gpt-5"]}
        patches = (
            mock.patch.dict(MODELS, listed),
            mock.patch.dict(os.environ, {"SOPHON_OPENAI_API_KEY": KEY}),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        choices = Choices(settings_path())
        engine = self.engine(choices)
        asks = {item["id"]: item["asks"] for item in engine.options()["models"]}
        self.assertEqual(asks["openai:gpt-5"], True)
        self.assertEqual(asks["ollama:small:1b"], False)
        engine.restore([{"role": "user", "content": "hello"}])
        for body in ({}, {"cloud": "yes"}, {"cloud": 1}):
            with self.assertRaises(ChangeRefused):
                engine.change("model", {"name": "openai:gpt-5", **body})
        self.assertEqual(engine.facts()["energy"]["regime"], "local")
        engine.change("model", {"name": "openai:gpt-5", "cloud": True})
        self.assertEqual(engine.facts()["model"], "gpt-5")
        self.assertEqual(engine.facts()["energy"]["regime"], "api")
        self.assertEqual(engine.history()[-1]["content"], "hello")
        self.assertEqual(self.engine(choices).facts()["backend"], "ollama")
        self.assertFalse(settings_path().exists())
        engine.change("model", {"name": "ollama:small:1b"})
        self.assertEqual(engine.facts()["energy"]["regime"], "local")
        self.assertEqual(engine.facts()["backend"], "ollama")

    def test_another_provider_needs_another_yes(self) -> None:
        keys = {"SOPHON_OPENAI_API_KEY": KEY, "SOPHON_ANTHROPIC_API_KEY": KEY}
        listed = {"openai": ["gpt-5"], "anthropic": ["claude-x"]}
        with mock.patch.dict(MODELS, listed), mock.patch.dict(os.environ, keys):
            engine = self.engine()
            engine.change("model", {"name": "openai:gpt-5", "cloud": True})
            with self.assertRaises(ChangeRefused):
                engine.change("model", {"name": "anthropic:claude-x"})
            self.assertEqual(engine.facts()["backend"], "openai")

    def test_what_was_chosen_reaches_the_server_and_a_cap_stops_the_cloud(self) -> None:
        """With and without tools: a project's sandbox can leave a model without any."""
        from backend.openai_compat import ChatCompletionResult

        reply = ChatCompletionResult(
            text="ok", finish_reason="stop", prompt_tokens=10**6, completion_tokens=10**6
        )
        for tools in (None, ([], "", "")):
            with (
                self.subTest(tools=tools is None),
                mock.patch.dict(MODELS, {"openai": ["gpt-5"]}),
                mock.patch.dict(os.environ, {"SOPHON_OPENAI_API_KEY": KEY}),
                mock.patch("backend.chat_resolve.server_chat_complete", return_value=reply) as call,
                mock.patch("cli.chat._session_tool_parts", return_value=tools)
                if tools
                else mock.patch.dict(os.environ),
                mock.patch("backend.energy.gate.append_spend") as spend,
                mock.patch("backend.energy.gate.sum_today", side_effect=[0, 0, 99, 99]),
                mock.patch("backend.energy.gate.sum_month", return_value=0),
                mock.patch("backend.energy.gate.requests_last_minute", return_value=0),
            ):
                engine = self.engine()
                engine._state.tuning = {"ollama:small:1b": Tuning(8192, "off")}
                engine.run_turn("hello")
                self.assertEqual(call.call_args.kwargs["context_tokens"], 8192)
                self.assertEqual(call.call_args.kwargs["reasoning"], "off")
                engine.change("model", {"name": "openai:gpt-5", "cloud": True})
                calls = call.call_count
                engine._state.energy.daily_usd = 50.0
                engine.run_turn("hello")
                self.assertEqual(call.call_count, calls + 1)
                self.assertEqual(spend.call_count, 1)
                with mock.patch("backend.energy.gate.sum_today", return_value=99):
                    engine.run_turn("again")
                self.assertEqual(call.call_count, calls + 1)

    def test_leaving_loaded_weights_for_the_cloud_frees_them(self) -> None:
        from cli.chat import _context_length_for

        with (
            mock.patch.dict(MODELS, {"openai": ["gpt-5"]}),
            mock.patch.dict(os.environ, {"SOPHON_OPENAI_API_KEY": KEY}),
        ):
            engine = self.engine()
            state = engine._state
            state.backend_id, state.server_model = "hf", None
            state.model, state.meta = object(), object()
            state.stats.max_position_embeddings = 8192
            engine.change("model", {"name": "openai:gpt-5", "cloud": True})
            self.assertEqual((state.model, state.meta), (None, None))
            self.assertEqual(_context_length_for(state), 128_000)

    def test_a_choice_leaves_the_rest_of_the_file_alone(self) -> None:
        path = settings_path()
        Choices(path).choose_model("ollama:big:26b")
        named, other = Choices(path), Choices(path)
        named.forget_kept()  # started with --model
        named.choose_tuning("ollama:small:1b", Tuning(8192))
        other.choose_tuning("ollama:big:26b", Tuning(None, "off"))
        kept = Choices(path)
        self.assertEqual(kept.model, "ollama:big:26b")
        self.assertEqual(
            kept.tuning,
            {"ollama:small:1b": Tuning(8192), "ollama:big:26b": Tuning(None, "off")},
        )
        kept.choose_tuning("\U0001f600" * 9000, Tuning(8192))
        self.assertEqual(len(Choices(path).tuning), 2)

    def test_a_server_that_was_off_is_asked_again(self) -> None:
        shown = {"model_info": {"x.context_length": 131_072}}
        engine = self.engine()
        with mock.patch("backend.model_tuning._ollama_show", side_effect=OSError):
            self.assertFalse(engine.facts()["context"]["offered"])
        with mock.patch("backend.model_tuning._ollama_show", lambda _model: shown):
            self.assertTrue(engine.facts()["context"]["offered"])

    def test_a_cap_that_is_no_number_can_be_sent(self) -> None:
        for value in ("inf", "nan"):
            with mock.patch.dict(os.environ, {"SOPHON_ENERGY_DAILY_USD": value}):
                self.assertEqual(self.engine().options()["daily_usd"], 0)

    def test_no_key_means_no_cloud_model(self) -> None:
        with mock.patch.dict(MODELS, {"openai": ["gpt-5"]}):
            names = [item["id"] for item in self.engine().options()["models"]]
            self.assertIn("openai", self.engine().options()["no_key"])
        self.assertNotIn("openai:gpt-5", names)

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

    def test_a_choice_can_stay_in_its_chat(self) -> None:
        kept = self.root / "settings.json"
        Choices(kept).choose_model("ollama:one")
        choices = Choices(kept, keep=False)
        choices.choose_model("ollama:two")
        choices.choose_access("full")
        self.assertEqual((choices.model, choices.access), ("ollama:one", None))
        self.assertEqual(Choices(kept).model, "ollama:one")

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

    def policy(self, text: str) -> None:
        folder = self.project / ".sophon"
        folder.mkdir(exist_ok=True)
        (folder / "harness.yaml").write_text(text, encoding="utf-8")

    def test_the_page_shows_the_sandbox_of_the_new_model(self) -> None:
        self.policy(
            "assign:\n  - {model: 'ollama:small*', sandbox: read-only, lock: true}\n"
        )
        engine = self.engine()
        self.assertEqual(engine.facts()["sandbox_profile"], "read-only")
        engine.change("model", {"name": "ollama:big:26b"})
        self.assertEqual(engine.facts()["sandbox_profile"], "full")
        engine.change("model", {"name": "ollama:small:1b"})
        self.assertEqual(engine.facts()["sandbox_profile"], "read-only")

    def test_a_stricter_choice_holds_when_a_lock_ends(self) -> None:
        self.policy(
            "assign:\n  - {model: 'ollama:small*', sandbox: workspace-write, lock: true}\n"
        )
        choices = Choices()
        choices.access = "read-only"
        engine = self.engine(choices)
        self.assertEqual(engine.facts()["sandbox_profile"], "workspace-write")
        engine.change("model", {"name": "ollama:big:26b"})
        self.assertEqual(engine.facts()["sandbox_profile"], "read-only")

    def test_a_chosen_sandbox_that_is_gone_does_not_become_full_access(self) -> None:
        choices = Choices()
        choices.access = "mine"
        engine = self.engine(choices)
        self.assertEqual(engine.facts()["sandbox_profile"], "read-only")
        self.assertIn("mine is gone", self.notes()[-1])

    def test_a_project_that_changes_a_built_in_name_cannot_widen_access(self) -> None:
        assign = "assign:\n  - {model: 'ollama:small*', sandbox: workspace-write, lock: true}\n"
        self.policy(assign)
        choices = Choices()
        choices.access = "read-only"
        engine = self.engine(choices)
        engine.change("model", {"name": "ollama:small:1b"})
        self.policy(assign + "sandboxes:\n  read-only: {mode: full}\n")
        for chat in (engine, self.engine(choices)):
            chat._state.harness.reload()
            chat.change("model", {"name": "ollama:big:26b"})
            facts = chat.facts()
            self.assertEqual(facts["model"], "big:26b")
            self.assertIsNone(facts["sandbox_profile"], "then no command runs")

    def test_a_model_that_turns_out_to_be_another_one_is_undone(self) -> None:
        self.policy(
            "assign:\n  - {model: 'ollama:small*', sandbox: read-only, lock: true}\n"
        )
        engine = self.engine()

        def switch(state, target: str) -> None:
            state.server_model = {"ollama:foo": "other"}.get(target, "small:1b")

        with (
            mock.patch.dict(MODELS, {"ollama": ["small:1b", "foo"]}),
            mock.patch("cli.chat.switch_session_model", switch),
            self.assertRaises(ChangeRefused),
        ):
            engine.change("model", {"name": "ollama:foo"})
        facts = engine.facts()
        self.assertEqual(
            (facts["model"], facts["sandbox_profile"]), ("small:1b", "read-only")
        )

    def test_a_choice_does_not_reach_older_chats(self) -> None:
        for sandbox, expected in (("read-only", "read-only"), ("missing", None)):
            self.policy(f"sandbox: {sandbox}\n")
            for choice in ("full", "gone"):
                choices = Choices()
                old = self.engine(choices)
                choices.access = choice
                old.change("model", {"name": "ollama:big:26b"})
                with self.subTest(sandbox=sandbox, choice=choice):
                    self.assertEqual(old.facts()["sandbox_profile"], expected)

    def test_names_that_differ_only_in_case_do_not_switch(self) -> None:
        engine = self.engine()
        with (
            mock.patch.dict(MODELS, {"ollama": ["small:1b", "Foo", "foo"]}),
            mock.patch("cli.chat.switch_session_model") as switch,
            self.assertRaises(ChangeRefused),
        ):
            engine.change("model", {"name": "ollama:foo"})
        switch.assert_not_called()

    def test_kept_tools_count_unless_commands_can_write_their_file(self) -> None:
        from cli.serve.app_settings import AppSettings, preferences_path

        AppSettings(preferences_path()).change("tool", "shell", True)
        for workspace, on in ((self.project, True), (self.root, False)):
            os.environ.pop("SOPHON_SHELL_TOOLS")
            params = parse_chat_argv(["--model", "small:1b"])
            factory = chat_engine_factory(params, None, AppSettings(preferences_path()))
            with mock.patch("harness.gate.Harness.workspace_path", return_value=workspace):
                engine = factory(EventBus(), ApprovalRegistry(1.0))
            self.addCleanup(engine.close)
            self.assertEqual("SOPHON_SHELL_TOOLS" in os.environ, on)
            os.environ["SOPHON_SHELL_TOOLS"] = ""

    def test_a_workspace_that_cannot_be_does_not_stop_a_chat(self) -> None:
        path = self.root / "settings.json"
        path.write_text('{"model": "ollama:big:26b"}', encoding="utf-8")
        for error in (RuntimeError, ValueError):
            with mock.patch(
                "harness.gate.Harness.workspace_path", side_effect=error("x")
            ):
                choices = Choices(path)
                self.assertIsNone(choices.model_for(self.project, None))
                start_with(self.engine()._state, choices)

    def test_a_named_model_that_is_missing_is_said(self) -> None:
        engine = self.engine(None, "--model", "nope")
        self.assertIn("The model nope is not available", self.notes()[-1])
        engine = self.engine(None, "--model", "ollama:big:26b")
        self.assertEqual(engine.facts()["model"], "big:26b")

    def test_a_settings_file_inside_the_project_chooses_no_model(self) -> None:
        for folder, expected in (
            (self.project, "small:1b"),
            (self.root, "big:26b"),
        ):
            path = folder / "settings.json"
            path.write_text('{"model": "ollama:big:26b"}', encoding="utf-8")
            engine = self.engine(Choices(path), "--max-new-tokens", "64")
            self.assertEqual(engine.facts()["model"], expected)
        with mock.patch("pathlib.Path.home", lambda: self.root):
            self.assertEqual(settings_path().parent, self.root / ".sophon")

    def test_the_model_that_the_command_line_names_is_used(self) -> None:
        engine = self.engine(None, "--model", "big:26b")
        self.assertEqual(engine.facts()["model"], "big:26b")

    def test_a_refused_model_keeps_the_history(self) -> None:
        engine = self.engine()
        engine.restore([{"role": "user", "content": "hi"}])

        def switch(state, _model) -> None:
            state.messages = []

        with (
            mock.patch("cli.chat.switch_session_model", switch),
            self.assertRaises(ChangeRefused),
        ):
            engine.change("model", {"name": "ollama:big:26b"})
        self.assertEqual(engine.history(), [{"role": "user", "content": "hi"}])

    def test_a_server_that_answers_nonsense_offers_nothing(self) -> None:
        for error in (AttributeError, TypeError, KeyError, BadStatusLine("x")):
            with mock.patch(
                "backend.chat_resolve.list_server_models", side_effect=error
            ):
                offer = self.engine(Choices()).options()
            self.assertEqual([m["id"] for m in offer["models"]], ["ollama:small:1b"])

    def test_models_in_the_cloud_are_not_offered(self) -> None:
        names = ["small:1b", "huge:120b-cloud", "other:cloud"]
        with mock.patch.dict(MODELS, {"ollama": names}):
            offer = self.engine().options()
        self.assertEqual([m["name"] for m in offer["models"]], ["small:1b"])

    def test_a_folder_name_that_the_trust_file_cannot_hold_is_refused(self) -> None:
        for name in ("repo ", "re\u2028po"):
            project = self.root / name
            (project / ".git").mkdir(parents=True)
            (project / "AGENTS.md").write_text("x", encoding="utf-8")
            os.chdir(project)
            engine = self.engine()
            root = engine.options()["rules"]["root"]
            with self.subTest(name), self.assertRaises(ChangeRefused):
                engine.change("rules", {"root": root, "trusted": True})
            self.assertEqual(read_trusted_roots(), set())

    def test_a_long_file_says_that_parts_are_left_out(self) -> None:
        self.assertIsNone(self.engine().options()["rules"]["limit"])
        (self.project / "AGENTS.md").write_text("rule\n" * 4000, encoding="utf-8")
        self.assertEqual(self.engine().options()["rules"]["limit"], 12_000)
        text = "\n".join(f"### Part {n}\n" + "x" * 1180 for n in range(10))
        self.assertLess(len(text), 12_000)
        (self.project / "AGENTS.md").write_text(text, encoding="utf-8")
        self.assertEqual(self.engine().options()["rules"]["limit"], 12_000)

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
