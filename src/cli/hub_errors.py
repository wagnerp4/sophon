"""Say what to do when a Hugging Face download fails, instead of the raw library error."""

from __future__ import annotations

from cli.key_prompt import redact_secrets


def _causes(exc: BaseException) -> list[BaseException]:
    seen: list[BaseException] = []
    current: BaseException | None = exc
    while current is not None and current not in seen:
        seen.append(current)
        current = current.__cause__ or current.__context__
    return seen


def download_failure_text(exc: BaseException, repo_id: str) -> str:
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
                "with the account of your token, then retry. Set the token with /key huggingface.)"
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
