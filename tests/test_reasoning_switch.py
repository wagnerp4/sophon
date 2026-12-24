"""The per-route reasoning switch: its values, the request it adds to, and the default that adds none."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend import openai_compat
from backend.lmstudio import backend as lmstudio
from backend.reasoning_switch import reasoning_template_kwargs


class _EnvCase(unittest.TestCase):
    def setUp(self) -> None:
        self._saved = {k: v for k, v in os.environ.items() if k.startswith("SOPHON_")}
        for key in self._saved:
            del os.environ[key]

    def tearDown(self) -> None:
        for key in [k for k in os.environ if k.startswith("SOPHON_")]:
            del os.environ[key]
        os.environ.update(self._saved)


class SwitchValueTests(_EnvCase):
    def test_unset_is_the_default_and_adds_nothing(self) -> None:
        self.assertIsNone(reasoning_template_kwargs("lmstudio"))

    def test_on_and_off_set_enable_thinking(self) -> None:
        os.environ["SOPHON_LMSTUDIO_REASONING"] = "off"
        self.assertEqual(
            reasoning_template_kwargs("lmstudio"), {"enable_thinking": False}
        )
        os.environ["SOPHON_LMSTUDIO_REASONING"] = "ON"
        self.assertEqual(
            reasoning_template_kwargs("lmstudio"), {"enable_thinking": True}
        )

    def test_default_word_is_the_same_as_unset(self) -> None:
        os.environ["SOPHON_LMSTUDIO_REASONING"] = "default"
        self.assertIsNone(reasoning_template_kwargs("lmstudio"))

    def test_unknown_value_is_refused_not_guessed(self) -> None:
        os.environ["SOPHON_LMSTUDIO_REASONING"] = "low"
        with self.assertRaises(ValueError):
            reasoning_template_kwargs("lmstudio")

    def test_the_variable_is_per_route(self) -> None:
        os.environ["SOPHON_LMSTUDIO_REASONING"] = "off"
        self.assertIsNone(reasoning_template_kwargs("openai"))


class RequestTests(_EnvCase):
    """The body the OpenAI-compatible call sends, with the HTTP call replaced by a capture."""

    def _body(self, **kwargs: object) -> dict:
        reply = {"choices": [{"message": {"role": "assistant", "content": "ok"}}]}
        with mock.patch.object(openai_compat, "_http_json", return_value=reply) as http:
            openai_compat.chat_completions(
                "http://127.0.0.1:1234/v1",
                model="nemotron-4b",
                messages=[{"role": "user", "content": "hi"}],
                max_tokens=64,
                **kwargs,
            )
        return http.call_args.kwargs["body"]

    def test_default_request_has_no_template_arguments(self) -> None:
        self.assertNotIn("chat_template_kwargs", self._body())

    def test_switch_adds_the_template_arguments_to_the_request(self) -> None:
        body = self._body(chat_template_kwargs={"enable_thinking": False})
        self.assertEqual(body["chat_template_kwargs"], {"enable_thinking": False})
        self.assertEqual(body["max_tokens"], 64)

    def test_lmstudio_route_sends_what_its_variable_says(self) -> None:
        os.environ["SOPHON_LMSTUDIO_REASONING"] = "off"
        with mock.patch.object(lmstudio, "chat_completions") as chat:
            lmstudio.chat_complete(
                "nemotron-4b", [{"role": "user", "content": "hi"}], max_new_tokens=8
            )
        self.assertEqual(
            chat.call_args.kwargs["chat_template_kwargs"], {"enable_thinking": False}
        )

    def test_lmstudio_route_unset_passes_none(self) -> None:
        with mock.patch.object(lmstudio, "chat_completions") as chat:
            lmstudio.chat_complete(
                "nemotron-4b", [{"role": "user", "content": "hi"}], max_new_tokens=8
            )
        self.assertIsNone(chat.call_args.kwargs["chat_template_kwargs"])


if __name__ == "__main__":
    unittest.main()
