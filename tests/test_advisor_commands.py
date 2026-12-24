"""/energy advisor: the session switch over SOPHON_ADVISOR, its status line, and what make_advisor
does with it. No model and no network: the key check is patched."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from cli.advisor_call import make_advisor
from cli.advisor_commands import advisor_command

ON_ENV = {"SOPHON_ADVISOR": "on", "SOPHON_ADVISOR_MODEL": "anthropic:claude-opus-5-6"}


class AdvisorCommandTests(unittest.TestCase):
    def _run(self, state: object, *args: str) -> list[str]:
        out: list[str] = []
        advisor_command(state, list(args), out.append)
        return out

    def test_status_is_off_by_default(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            lines = self._run(SimpleNamespace())
        self.assertEqual(lines, ["advisor: off (SOPHON_ADVISOR is not on)"])

    def test_on_overrides_an_unset_env_and_reports_the_route(self) -> None:
        state = SimpleNamespace()
        env = {"SOPHON_ADVISOR_MODEL": "anthropic:claude-opus-5-6"}
        with (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch("cli.advisor_call.provider_api_key", return_value="k"),
        ):
            lines = self._run(state, "on")
            self.assertIsNotNone(make_advisor(state))
        self.assertEqual(
            lines,
            ["advisor: on, anthropic:claude-opus-5-6, 0/8 session calls, 2 per turn"],
        )

    def test_on_without_a_model_says_what_is_missing(self) -> None:
        with mock.patch.dict(os.environ, {}, clear=True):
            lines = self._run(SimpleNamespace(), "on")
        self.assertIn("SOPHON_ADVISOR_MODEL must be provider:model", lines[0])

    def test_off_wins_over_the_env_and_auto_returns_to_it(self) -> None:
        state = SimpleNamespace()
        with (
            mock.patch.dict(os.environ, ON_ENV, clear=True),
            mock.patch("cli.advisor_call.provider_api_key", return_value="k"),
        ):
            self.assertIn("off", self._run(state, "off")[0])
            self.assertIsNone(make_advisor(state))
            self.assertIn("on, anthropic", self._run(state, "auto")[0])
            self.assertIsNotNone(make_advisor(state))

    def test_unknown_word_gives_usage_and_changes_nothing(self) -> None:
        state = SimpleNamespace()
        lines = self._run(state, "maybe")
        self.assertEqual(lines, ["usage: /energy advisor [status|on|off|auto]"])
        self.assertFalse(hasattr(state, "_advisor_switch"))


if __name__ == "__main__":
    unittest.main()
