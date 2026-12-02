"""/key huggingface saves HF_TOKEN, and a failed download says what to do."""

from __future__ import annotations

import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

_SRC = Path(__file__).resolve().parents[1] / "src"
if str(_SRC) not in sys.path:
    sys.path.insert(0, str(_SRC))

import httpx
from huggingface_hub.errors import (
    GatedRepoError,
    HfHubHTTPError,
    LocalTokenNotFoundError,
)

from cli import key_prompt
from cli.hub_errors import download_failure_text
from utils.device import env_bootstrap

TOKEN = "hf_" + "a1B2" * 9
REPO = "google/gemma-4-12B-it"


def _http_error(cls: type, status: int) -> Exception:
    request = httpx.Request("GET", f"https://huggingface.co/{REPO}")
    return cls("hub says no", response=httpx.Response(status, request=request))


class DownloadFailureTests(unittest.TestCase):
    def test_gated_repo_points_to_the_license(self) -> None:
        text = download_failure_text(_http_error(GatedRepoError, 403), REPO)
        self.assertIn(f"https://huggingface.co/{REPO}", text)
        self.assertIn("/key huggingface", text)

    def test_missing_token_even_when_wrapped(self) -> None:
        try:
            try:
                raise LocalTokenNotFoundError("Token is required")
            except LocalTokenNotFoundError as inner:
                raise RuntimeError("snapshot failed") from inner
        except RuntimeError as exc:
            text = download_failure_text(exc, REPO)
        self.assertIn("needs a token", text)
        self.assertIn("/key huggingface", text)

    def test_rejected_token(self) -> None:
        text = download_failure_text(_http_error(HfHubHTTPError, 401), REPO)
        self.assertIn("rejected the token", text)
        other = download_failure_text(_http_error(HfHubHTTPError, 500), REPO)
        self.assertNotIn("rejected", other)

    def test_other_errors_never_show_a_token(self) -> None:
        text = download_failure_text(OSError(f"bad url ?token={TOKEN}"), REPO)
        self.assertIn("[redacted]", text)
        self.assertNotIn(TOKEN, text)


class HuggingfaceKeyTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dotenv = Path(tmp.name) / ".env"
        patches = (
            mock.patch.object(env_bootstrap, "DOTENV_LOAD_PATH", self.dotenv),
            mock.patch.dict(os.environ, {}, clear=False),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("HF_TOKEN", None)
        self.state = SimpleNamespace(pending_secret_key="")

    def _paste(self, whoami: object) -> str:
        self.assertIn(
            "HF_TOKEN", key_prompt.begin_key_prompt(self.state, "huggingface")
        )
        target = "huggingface_hub.HfApi.whoami"
        options = {"side_effect": whoami} if isinstance(whoami, Exception) else {}
        with mock.patch(target, return_value=whoami, **options) as call:
            note = key_prompt.take_pending_secret(self.state, f"  '{TOKEN}' ")
        call.assert_called_once_with(token=TOKEN)
        return note or ""

    def test_accepted_token_is_saved(self) -> None:
        note = self._paste({"name": "someone"})
        self.assertIn("accepted it as someone", note)
        self.assertNotIn(TOKEN, note)
        self.assertEqual(os.environ["HF_TOKEN"], TOKEN)
        self.assertIn(f"HF_TOKEN={TOKEN}", self.dotenv.read_text(encoding="utf-8"))
        self.assertEqual(self.state.pending_secret_key, "")

    def test_rejected_token_is_removed_and_asked_again(self) -> None:
        note = self._paste(_http_error(HfHubHTTPError, 401))
        self.assertIn("rejected", note)
        self.assertNotIn("HF_TOKEN", os.environ)
        self.assertFalse(self.dotenv.exists())
        self.assertEqual(self.state.pending_secret_key, "huggingface")

    def test_offline_keeps_the_token(self) -> None:
        request = httpx.Request("GET", "https://huggingface.co/api/whoami-v2")
        for error in (
            OSError("no network"),
            httpx.ConnectError("name resolution failed", request=request),
            httpx.ReadTimeout("timed out", request=request),
            _http_error(HfHubHTTPError, 503),
        ):
            os.environ.pop("HF_TOKEN", None)
            note = self._paste(error)
            self.assertIn("Could not check", note)
            self.assertNotIn(TOKEN, note)
            self.assertEqual(os.environ["HF_TOKEN"], TOKEN)
            self.assertEqual(self.state.pending_secret_key, "")

    def test_a_stalled_check_does_not_hang(self) -> None:
        def stall(*_args: object, **_kwargs: object) -> dict:
            time.sleep(2)
            return {"name": "late"}

        key_prompt.begin_key_prompt(self.state, "huggingface")
        with (
            mock.patch.object(key_prompt, "_HF_CHECK_TIMEOUT_S", 0.1),
            mock.patch("huggingface_hub.HfApi.whoami", side_effect=stall),
        ):
            started = time.monotonic()
            note = key_prompt.take_pending_secret(self.state, TOKEN) or ""
        self.assertLess(time.monotonic() - started, 1.5)
        self.assertIn("no answer", note)
        self.assertEqual(os.environ["HF_TOKEN"], TOKEN)

    def test_token_is_redacted(self) -> None:
        self.assertEqual(key_prompt.redact_secrets(f"x {TOKEN} y"), "x [redacted] y")
        self.assertTrue(key_prompt.contains_secret(TOKEN))


if __name__ == "__main__":
    unittest.main()
