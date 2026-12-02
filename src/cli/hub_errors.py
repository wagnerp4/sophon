"""Say what to do when a Hugging Face download fails, instead of the raw library error.

A missing or rejected token never ends in a dead end: the failure opens the
/key huggingface prompt in chat and the download restarts once the token is saved.
"""

from __future__ import annotations

from cli.key_prompt import begin_key_prompt, redact_secrets, take_pending_secret

_RESUME_ATTR = "resume_download_after_key"


def _causes(exc: BaseException) -> list[BaseException]:
    seen: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in seen:
        seen.append(current)
        current = current.__cause__ or current.__context__
    return seen


def _token_problem(exc: BaseException) -> BaseException | None:
    """The cause when the download failed for lack of a working token (not a license)."""
    try:
        from huggingface_hub.errors import HfHubHTTPError, LocalTokenNotFoundError
    except ImportError:
        return None
    for cause in _causes(exc):
        if isinstance(cause, LocalTokenNotFoundError):
            return cause
        response = getattr(cause, "response", None)
        if (
            isinstance(cause, HfHubHTTPError)
            and getattr(response, "status_code", 0) == 401
        ):
            return cause
    return None


def download_failure_reply(state: object, exc: BaseException, preset_key: str) -> str:
    """What chat shows after a failed download; opens the token prompt when that is the fix."""
    from huggingface_hub.errors import GatedRepoError, RepositoryNotFoundError

    from backend.hf.registry import HF_MODEL_PRESETS

    repo_id = HF_MODEL_PRESETS[preset_key].repo_id
    cause = _token_problem(exc)
    if cause is None:
        return download_failure_text(
            exc, repo_id, retry=f"/model-download {preset_key}"
        )
    setattr(state, _RESUME_ATTR, preset_key)
    if isinstance(cause, RepositoryNotFoundError) and not isinstance(
        cause, GatedRepoError
    ):
        lead = (
            f"Hugging Face does not show {repo_id} without a token: it is private, "
            "or the repo id is wrong. Paste a token below and the download restarts by itself."
        )
    else:
        lead = (
            f"Downloading {preset_key} needs a Hugging Face token. "
            "Paste it below and the download restarts by itself."
        )
    return lead + "\n" + begin_key_prompt(state, "huggingface")


def take_secret_and_resume(
    state: object, line: str, *, can_resume: bool = True
) -> tuple[str | None, str | None]:
    """take_pending_secret, plus the preset to download again once an HF token was saved.

    A surface that cannot start the download (can_resume=False) gets the command instead.
    """
    pending = str(getattr(state, "pending_secret_key", "") or "")
    note = take_pending_secret(state, line)
    resume = getattr(state, _RESUME_ATTR, None)
    if not resume:
        return note, None
    if pending != "huggingface":  # the prompt was cancelled or replaced: drop the retry
        setattr(state, _RESUME_ATTR, None)
        return note, None
    if note is None or getattr(state, "pending_secret_key", ""):
        return note, None  # not a token message yet, or the token was rejected
    setattr(state, _RESUME_ATTR, None)
    if not can_resume:
        return f"{note} Restart the download with /model-download {resume}.", None
    return note, resume


def download_failure_text(exc: BaseException, repo_id: str, *, retry: str = "") -> str:
    """One line for the transcript. Never contains a token."""
    try:
        from huggingface_hub.errors import (
            GatedRepoError,
            HfHubHTTPError,
            LocalTokenNotFoundError,
        )
    except ImportError:
        return f"(download failed: {redact_secrets(str(exc))})"
    page = f"https://huggingface.co/{repo_id}"
    for cause in _causes(exc):
        if isinstance(cause, GatedRepoError):
            return (
                f"(download failed: {repo_id} is gated. Accept its license at {page} "
                f"with the account of your token, then retry{' with ' + retry if retry else ''}. "
                "Set the token with /key huggingface.)"
            )
        if isinstance(cause, LocalTokenNotFoundError):
            return (
                "(download failed: Hugging Face needs a token. Run /key huggingface, "
                f"accept the license at {page} if it asks, then retry.)"
            )
        response = getattr(cause, "response", None)
        if (
            isinstance(cause, HfHubHTTPError)
            and getattr(response, "status_code", 0) == 401
        ):
            return "(download failed: Hugging Face rejected the token. Set a new one with /key huggingface.)"
    return f"(download failed: {redact_secrets(str(exc))})"
