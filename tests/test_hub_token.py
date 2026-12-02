"""Public models download without a token; HF_TOKEN is used when set."""

from __future__ import annotations

import os
import sys
import unittest
from pathlib import Path
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

from utils.download.hf import hub_token_for_snapshot


class HubTokenTests(unittest.TestCase):
    def test_no_token_means_anonymous_or_saved_login(self) -> None:
        for value in ("", "   "):
            with mock.patch.dict(os.environ, {"HF_TOKEN": value}):
                self.assertIsNone(hub_token_for_snapshot())
        with mock.patch.dict(os.environ, {}, clear=True):
            self.assertIsNone(hub_token_for_snapshot())

    def test_token_is_passed_through(self) -> None:
        with mock.patch.dict(os.environ, {"HF_TOKEN": " hf_abc "}):
            self.assertEqual(hub_token_for_snapshot(), "hf_abc")


if __name__ == "__main__":
    unittest.main()
