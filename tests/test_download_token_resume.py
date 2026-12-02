"""A download that fails for lack of an HF token opens the key prompt, then resumes."""

from __future__ import annotations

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

import httpx
from huggingface_hub.errors import (
    GatedRepoError,
    HfHubHTTPError,
    LocalTokenNotFoundError,
    RepositoryNotFoundError,
)

from cli import hub_errors, key_prompt
from utils.device import env_bootstrap

TOKEN = "hf_" + "a1B2" * 9
PRESET = "gemma4_12b_it"


def _http_error(cls: type, status: int) -> Exception:
    request = httpx.Request("GET", "https://huggingface.co/google/gemma-4-12B-it")
    return cls("hub says no", response=httpx.Response(status, request=request))


class DownloadTokenResumeTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dotenv = Path(tmp.name) / ".env"
        self.check = mock.Mock(
            return_value=(True, "Saved HF_TOKEN. Hugging Face accepted it.")
        )
        patches = (
            mock.patch.object(env_bootstrap, "DOTENV_LOAD_PATH", self.dotenv),
            mock.patch.dict(os.environ, {}, clear=False),
            mock.patch.object(key_prompt, "_check_huggingface", self.check),
        )
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        os.environ.pop("HF_TOKEN", None)
        self.state = SimpleNamespace(pending_secret_key="")

    def test_missing_token_opens_the_prompt_and_resumes(self) -> None:
        reply = hub_errors.download_failure_reply(
            self.state, LocalTokenNotFoundError("Token is required"), PRESET
        )
        self.assertIn("Paste it below and the download restarts", reply)
        self.assertIn("HF_TOKEN", reply)
        self.assertEqual(self.state.pending_secret_key, "huggingface")
        note, resume = hub_errors.take_secret_and_resume(self.state, TOKEN)
        self.assertIn("Saved HF_TOKEN", note)
        self.assertNotIn(TOKEN, note)
        self.assertEqual(resume, PRESET)
        self.assertEqual(os.environ["HF_TOKEN"], TOKEN)
        self.assertEqual(
            hub_errors.take_secret_and_resume(self.state, "hello"), (None, None)
        )

    def test_rejected_token_keeps_waiting(self) -> None:
        hub_errors.download_failure_reply(
            self.state, _http_error(HfHubHTTPError, 401), PRESET
        )
        self.check.return_value = (False, "Hugging Face rejected that token.")
        note, resume = hub_errors.take_secret_and_resume(self.state, TOKEN)
        self.assertEqual((note, resume), ("Hugging Face rejected that token.", None))
        self.assertEqual(self.state.pending_secret_key, "huggingface")
        self.assertFalse(self.dotenv.exists() and "HF_TOKEN" in self.dotenv.read_text())
        self.check.return_value = (True, "Saved HF_TOKEN.")
        self.assertEqual(
            hub_errors.take_secret_and_resume(self.state, TOKEN)[1], PRESET
        )

    def test_cancel_drops_the_retry(self) -> None:
        hub_errors.download_failure_reply(
            self.state, LocalTokenNotFoundError("x"), PRESET
        )
        self.assertEqual(
            hub_errors.take_secret_and_resume(self.state, "/key cancel"), (None, None)
        )
        self.state.pending_secret_key = ""  # what /key cancel does
        self.assertEqual(
            hub_errors.take_secret_and_resume(self.state, "hi"), (None, None)
        )
        key_prompt.begin_key_prompt(self.state, "huggingface")
        self.assertIsNone(hub_errors.take_secret_and_resume(self.state, TOKEN)[1])

    def test_private_or_missing_repo_says_so(self) -> None:
        reply = hub_errors.download_failure_reply(
            self.state, _http_error(RepositoryNotFoundError, 401), PRESET
        )
        self.assertIn("private, or the repo id is wrong", reply)
        self.assertEqual(self.state.pending_secret_key, "huggingface")
        gated = hub_errors.download_failure_reply(
            self.state, _http_error(GatedRepoError, 401), PRESET
        )
        self.assertIn(f"Downloading {PRESET} needs a Hugging Face token", gated)

    def test_editor_gets_the_restart_command(self) -> None:
        hub_errors.download_failure_reply(
            self.state, LocalTokenNotFoundError("x"), PRESET
        )
        note, resume = hub_errors.take_secret_and_resume(
            self.state, TOKEN, can_resume=False
        )
        self.assertIsNone(resume)
        self.assertIn(f"Restart the download with /model-download {PRESET}.", note)
        self.assertNotIn(TOKEN, note)

    def test_gated_repo_gives_the_retry_command_without_a_prompt(self) -> None:
        os.environ["HF_TOKEN"] = TOKEN
        reply = hub_errors.download_failure_reply(
            self.state, _http_error(GatedRepoError, 403), PRESET
        )
        self.assertIn("https://huggingface.co/google/gemma-4-12B-it", reply)
        self.assertIn(f"retry with /model-download {PRESET}", reply)
        self.assertEqual(self.state.pending_secret_key, "")

    def test_repl_downloads_again_after_the_token(self) -> None:
        from cli import chat

        hub_errors.download_failure_reply(
            self.state, LocalTokenNotFoundError("x"), PRESET
        )
        with (
            mock.patch.object(chat, "_cmd_model_download") as download,
            mock.patch.object(chat, "_emit") as emit,
        ):
            self.assertEqual(chat._dispatch_command(self.state, TOKEN), (True, False))
        download.assert_called_once_with(self.state, PRESET)
        self.assertNotIn(TOKEN, str(emit.call_args_list))


if __name__ == "__main__":
    unittest.main()
