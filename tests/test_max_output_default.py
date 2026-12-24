"""The default output token limit is 2048 on every path that sets one, and the in-turn reserve
follows it. Flags still override the default. No model, Harbor or Docker needed."""

from __future__ import annotations

import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))
_PACKAGE_ROOT = Path(__file__).resolve().parents[1] / "integrations" / "terminal_bench"
if str(_PACKAGE_ROOT) not in sys.path:
    sys.path.insert(0, str(_PACKAGE_ROOT))

from sophon_tb.command import SophonRunSettings

from cli.headless_run import build_parser as headless_parser
from cli.turn_compact import turn_budget_for
from eval.agent.attempt import AttemptSpec
from eval.agent.cli import build_parser as eval_parser

DEFAULT_MAX_NEW_TOKENS = 2048


class DefaultMaxNewTokensTests(unittest.TestCase):
    def test_headless_run_defaults_to_2048_and_flag_overrides(self) -> None:
        base = ["--prompt", "x", "--model", "m"]
        self.assertEqual(
            headless_parser().parse_args(base).max_new_tokens, DEFAULT_MAX_NEW_TOKENS
        )
        self.assertEqual(
            headless_parser()
            .parse_args([*base, "--max-new-tokens", "1024"])
            .max_new_tokens,
            1024,
        )

    def test_eval_agent_defaults_to_2048_and_flag_overrides(self) -> None:
        self.assertEqual(
            eval_parser().parse_args([]).max_new_tokens, DEFAULT_MAX_NEW_TOKENS
        )
        self.assertEqual(
            eval_parser().parse_args(["--max-new-tokens", "1024"]).max_new_tokens, 1024
        )

    def test_eval_attempt_spec_defaults_to_2048(self) -> None:
        spec = AttemptSpec(backend_id="lmstudio", model="m")
        self.assertEqual(spec.max_new_tokens, DEFAULT_MAX_NEW_TOKENS)

    def test_terminal_bench_run_settings_default_to_2048(self) -> None:
        settings = SophonRunSettings(instruction="do it", backend="lmstudio", model="m")
        self.assertEqual(settings.max_new_tokens, DEFAULT_MAX_NEW_TOKENS)

    def test_in_turn_reserve_follows_the_default_limit(self) -> None:
        # The chat tool loop reserves params.max_new_tokens for the reply, so the reserve and the
        # reply budget move together when the default changes.
        default = (
            headless_parser()
            .parse_args(["--prompt", "x", "--model", "m"])
            .max_new_tokens
        )
        state = SimpleNamespace(params=SimpleNamespace(max_new_tokens=default))
        budget = turn_budget_for(
            state, context_length=8192, auto=False, say=lambda _line: None
        )
        self.assertEqual(budget.reserve, DEFAULT_MAX_NEW_TOKENS)
        self.assertEqual(budget.limit, 8192 - DEFAULT_MAX_NEW_TOKENS)


if __name__ == "__main__":
    unittest.main()
