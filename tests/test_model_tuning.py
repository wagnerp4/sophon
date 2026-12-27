"""The context size and the thinking of a model: what is offered, chosen, kept and sent."""

from __future__ import annotations

import json
import random
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend import model_tuning
from backend.chat_resolve import server_chat_complete
from backend.model_tuning import Abilities, Tuning, abilities, parse_tuning, tuning_of
from backend.ollama import context_size
from cli.serve.engine import serve_io
from cli.tuning_commands import (
    handle_context,
    handle_thinking,
    set_context,
    set_reasoning,
    tuning_options,
)

LEVELS = {
    "model_info": {"some.context_length": 100_000, "general.name": "x"},
    "thinking": {"values": [False, "none", "low", "high", "odd", 3], "default": "high"},
}
SWITCH = {
    "model_info": {"gemma4.context_length": 131_072},
    "thinking": {"values": [False, True], "default": True},
}


def _state(model: str = "a", backend: str = "ollama") -> SimpleNamespace:
    said: list[str] = []
    return SimpleNamespace(
        backend_id=backend,
        server_model=model,
        tuning={},
        said=said,
        io=serve_io(said.append),
    )


def _shows(shown: object):
    return mock.patch.object(model_tuning, "_ollama_show", lambda _model: shown)


class AbilitiesTests(unittest.TestCase):
    def test_the_model_says_what_it_offers(self) -> None:
        with _shows(LEVELS):
            offered = abilities("ollama", "a")
        self.assertEqual(offered.reasoning, ("off", "low", "high"))
        self.assertEqual(offered.default_reasoning, "high")
        self.assertEqual(offered.context_choices()[0], 4096)
        self.assertEqual(offered.context_choices()[-2:], (65_536, 100_000))
        with _shows(SWITCH):
            self.assertEqual(abilities("ollama", "a").reasoning, ("off", "on"))

    def test_an_older_server_still_says_that_a_model_thinks(self) -> None:
        with _shows({"capabilities": ["thinking"]}):
            self.assertEqual(
                abilities("ollama", "a"), Abilities(None, ("off", "on"), "on")
            )

    def test_only_reasoning_models_of_openai_have_levels(self) -> None:
        self.assertEqual(abilities("openai", "gpt-4o").reasoning, ())
        self.assertEqual(abilities("openai", "gpt-5").default_reasoning, "medium")
        self.assertEqual(abilities("lmstudio", "a"), Abilities())

    def test_nonsense_offers_nothing(self) -> None:
        odd = [
            None, [], 1, "x", {}, {"model_info": []}, {"thinking": {"values": [True]}},
            {"thinking": {"values": [[], {}, None]}, "model_info": {"a.context_length": True}},
            {"model_info": {"a.context_length": -4}}, {"thinking": {"values": 3}},
        ]  # fmt: skip
        for shown in odd:
            with self.subTest(shown=shown), _shows(shown):
                self.assertEqual(abilities("ollama", "a"), Abilities())
        with mock.patch.object(model_tuning, "_ollama_show", side_effect=OSError):
            self.assertEqual(abilities("ollama", "a"), Abilities())

    def test_random_values_in_the_settings_file_never_raise(self) -> None:
        rng = random.Random(7)
        parts = [None, True, -1, 4096, 1e999, "off", "x" * 50, [], {}, 2**70, "\ud800"]
        for _ in range(10_000):
            value = {
                rng.choice(["context_tokens", "reasoning", "z"]): rng.choice(parts)
                for _ in range(3)
            }
            read = parse_tuning(rng.choice([value, value, rng.choice(parts)]))
            self.assertIn(read.context_tokens, (None, 4096))
            self.assertIn(read.reasoning, ("", "off"))


class ChoiceTests(unittest.TestCase):
    def test_each_model_has_its_own_choice(self) -> None:
        state = _state()
        with _shows(SWITCH):
            self.assertIn("64k", set_context(state, "64k"))
            set_reasoning(state, "off")
            self.assertEqual(tuning_of(state), Tuning(65_536, "off"))
            state.server_model = "b"
            self.assertEqual(tuning_of(state), Tuning())
            state.server_model = "a"
            set_context(state, "default")
            self.assertEqual(tuning_of(state), Tuning(None, "off"))
            options = tuning_options(state)
        self.assertEqual(
            [item["name"] for item in options["reasoning"] if item["current"]], ["off"]
        )
        self.assertEqual(
            [item["name"] for item in options["context"] if item["current"]],
            ["default"],
        )

    def test_what_is_not_offered_changes_nothing(self) -> None:
        state = _state()
        with _shows(SWITCH):
            for change, text in (
                (set_context, "1"), (set_context, "999999999"), (set_context, "256k"),
                (set_context, "-4096"), (set_context, "٣٢k"), (set_context, ""),
                (set_reasoning, "high"), (set_reasoning, ""),
            ):  # fmt: skip
                with self.subTest(text=text), self.assertRaises(ValueError):
                    change(state, text)
        with _shows({}):
            for change in (set_context, set_reasoning):
                with self.assertRaises(ValueError):
                    change(state, "default")
        self.assertEqual(state.tuning, {})

    def test_the_commands_show_and_change(self) -> None:
        state = _state()
        with _shows(SWITCH):
            handle_thinking(state, "")
            handle_thinking(state, "off")
            handle_context(state, "nonsense")
            handle_context(state, "32k")
            handle_context(state, "")
        self.assertIn("default (on). Choices: default, off, on", state.said[0])
        self.assertEqual(state.said[1], "Thinking is now: off.")
        self.assertIn("number of tokens", state.said[2])
        self.assertIn("context: 32k. Choices: default, 4k", state.said[4])

    def test_the_budget_follows_the_chosen_context(self) -> None:
        from cli.chat import _context_length_for

        state = _state()
        state.stats, state.energy = SimpleNamespace(max_position_embeddings=None), None
        state.tuning = {"ollama:a": Tuning(8192)}
        self.assertEqual(_context_length_for(state), 8192)


class RequestTests(unittest.TestCase):
    def _ollama_body(self, **chosen: object) -> dict:
        sent: list[dict] = []

        def reply(request: object, *, timeout_s: float) -> bytes:
            sent.append(json.loads(request.data))
            return json.dumps(
                {"message": {"role": "assistant", "content": "ok"}}
            ).encode()

        with (
            mock.patch("backend.ollama.backend.read_response", reply),
            mock.patch("backend.ollama.context_size.ensure_context") as ensure,
        ):
            server_chat_complete(
                "ollama", model="a", messages=[], max_new_tokens=9, **chosen
            )
        self.assertEqual(ensure.called, "context_tokens" in chosen)
        return sent[0]

    def test_nothing_is_sent_without_a_choice(self) -> None:
        body = self._ollama_body(**Tuning().request_args())
        self.assertEqual(body["options"], {"num_predict": 9})
        self.assertNotIn("think", body)

    def test_the_choice_is_sent(self) -> None:
        body = self._ollama_body(**Tuning(8192, "off").request_args())
        self.assertEqual(body["options"], {"num_predict": 9, "num_ctx": 8192})
        self.assertIs(body["think"], False)
        self.assertIs(self._ollama_body(reasoning="on")["think"], True)
        self.assertEqual(self._ollama_body(reasoning="low")["think"], "low")

    def test_openai_gets_the_level_and_others_do_not(self) -> None:
        answer = {"choices": [{"message": {"content": "ok"}}]}
        with (
            mock.patch.dict("os.environ", {"SOPHON_OPENAI_API_KEY": "k"}),
            mock.patch("backend.openai_compat._http_json", return_value=answer) as call,
        ):
            for backend in ("openai", "lmstudio"):
                server_chat_complete(
                    backend,
                    model="gpt-5",
                    messages=[],
                    max_new_tokens=9,
                    reasoning="low",
                )
        bodies = [item.kwargs["body"] for item in call.call_args_list]
        self.assertEqual(bodies[0]["reasoning_effort"], "low")
        self.assertNotIn("reasoning_effort", bodies[1])


class ContextSizeTests(unittest.TestCase):
    """The daemon keeps the size a model was loaded with, so another one needs a new load."""

    def setUp(self) -> None:
        context_size._unloaded_for.clear()
        self.loaded: object = {"models": [{"name": "a", "context_length": 32_768}]}
        self.unloads = 0
        patch = mock.patch.object(context_size, "_call", self._call)
        patch.start()
        self.addCleanup(patch.stop)

    def _call(self, url: str, body: object = None) -> object:
        if body is None:
            if isinstance(self.loaded, Exception):
                raise self.loaded
            return self.loaded
        self.assertEqual(body, {"model": "a", "keep_alive": 0})
        self.unloads += 1
        return {}

    def _ensure(self, tokens: int) -> int:
        context_size.ensure_context("http://x", "a", tokens)
        return self.unloads

    def test_another_size_unloads_once(self) -> None:
        self.assertEqual(self._ensure(32_768), 0)
        self.assertEqual(self._ensure(8192), 1)
        self.assertEqual(self._ensure(8192), 1)  # the server settled on its own size
        self.assertEqual(self._ensure(16_384), 2)
        self.loaded = {"models": [{"name": "a", "context_length": 16_384}]}
        self._ensure(16_384)
        self.loaded = {"models": [{"name": "a", "context_length": 32_768}]}
        self.assertEqual(self._ensure(16_384), 3)  # another program loaded it again

    def test_a_server_that_is_off_or_odd_changes_nothing(self) -> None:
        for loaded in (
            OSError(),
            ValueError(),
            None,
            [],
            {"models": 3},
            {"models": [1, {}]},
        ):
            self.loaded = loaded
            self.assertEqual(self._ensure(8192), 0)


if __name__ == "__main__":
    unittest.main()
