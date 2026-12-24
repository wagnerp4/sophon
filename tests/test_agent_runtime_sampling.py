from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from backend.openai_compat import ChatCompletionResult
from cli.agent_runtime import complete_chat_turn


def _state(**params: object) -> SimpleNamespace:
    settings = {"max_new_tokens": 64, "top_p": 1.0}
    settings.update(params)
    return SimpleNamespace(
        backend_id="lmstudio",
        server_model="nemotron-4b",
        params=SimpleNamespace(**settings),
    )


class SamplingPassedToBackendTest(unittest.TestCase):
    def _temperature_sent(self, state: SimpleNamespace) -> float:
        reply = ChatCompletionResult(text="ok", finish_reason="stop")
        with mock.patch(
            "backend.chat_resolve.server_chat_complete", return_value=reply
        ) as complete:
            complete_chat_turn(state, [{"role": "user", "content": "hi"}], None)
        return complete.call_args.kwargs["temperature"]

    def test_zero_temperature_is_kept_not_replaced_by_the_default(self) -> None:
        self.assertEqual(self._temperature_sent(_state(temperature=0.0)), 0.0)

    def test_explicit_temperature_is_passed_through(self) -> None:
        self.assertEqual(self._temperature_sent(_state(temperature=0.2)), 0.2)

    def test_missing_temperature_takes_the_default(self) -> None:
        self.assertEqual(self._temperature_sent(_state(temperature=None)), 0.7)


if __name__ == "__main__":
    unittest.main()
