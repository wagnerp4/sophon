"""The advisor's real call and its chat hook: the energy ledger row, the no-key and one-budget
rules. The advisor model is replaced by a fake; no network."""

from __future__ import annotations

import json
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

from cli.advisor import AdvisorConfig
from cli.advisor_call import advisor_complete, make_advisor


class AdvisorCallTests(unittest.TestCase):
    def test_advisor_call_is_recorded_in_the_spend_ledger_as_advisor(self) -> None:
        reply = SimpleNamespace(
            text="Check the lexer first.",
            prompt_tokens=1200,
            completion_tokens=40,
            finish_reason="stop",
            tool_calls=[],
            cached_tokens=None,
            cache_write_tokens=None,
        )
        with tempfile.TemporaryDirectory() as tmp:
            state = SimpleNamespace(project_root=Path(tmp), memory_session="sess-1")
            config = AdvisorConfig(provider="anthropic", model="claude-opus-5-6")
            ledger_env = {"SOPHON_ENERGY_DIR": tmp}
            with (
                mock.patch.dict(os.environ, ledger_env),
                mock.patch(
                    "backend.chat_resolve.server_chat_complete", return_value=reply
                ) as fake_complete,
            ):
                text = advisor_complete(
                    state,
                    config,
                    [
                        {"role": "system", "content": "s"},
                        {"role": "user", "content": "u"},
                    ],
                )
            self.assertEqual(text, "Check the lexer first.")
            self.assertEqual(fake_complete.call_args.kwargs["tools"], None)
            rows = [
                json.loads(line)
                for line in (Path(tmp) / "spend.jsonl")
                .read_text(encoding="utf-8")
                .splitlines()
            ]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["purpose"], "advisor")
        self.assertEqual(rows[0]["provider"], "anthropic")
        self.assertEqual(rows[0]["model"], "claude-opus-5-6")
        self.assertGreater(rows[0]["usd"], 0)

    def test_make_advisor_is_off_without_a_key_and_says_why_once(self) -> None:
        env = {
            "SOPHON_ADVISOR": "on",
            "SOPHON_ADVISOR_MODEL": "anthropic:claude-opus-5-6",
        }
        said: list[str] = []
        state = SimpleNamespace()
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(make_advisor(state, say=said.append))
        self.assertEqual(said, [])
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch("cli.advisor_call.provider_api_key", return_value=None),
        ):
            self.assertIsNone(make_advisor(state, say=said.append))
            self.assertIsNone(make_advisor(state, say=said.append))
        self.assertEqual(len(said), 1)
        self.assertIn("no API key for anthropic", said[0])

    def test_make_advisor_builds_one_budget_per_session(self) -> None:
        env = {
            "SOPHON_ADVISOR": "on",
            "SOPHON_ADVISOR_MODEL": "anthropic:claude-opus-5-6",
            "SOPHON_ADVISOR_MAX_TURN": "1",
        }
        state = SimpleNamespace()
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch("cli.advisor_call.provider_api_key", return_value="k"),
        ):
            first = make_advisor(state)
            second = make_advisor(state)
        assert first is not None and second is not None
        self.assertIs(first.budget, second.budget)
        self.assertEqual(first.budget.max_turn, 1)


if __name__ == "__main__":
    unittest.main()
