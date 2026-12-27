"""Reads the open pull requests of a project's GitHub repo, and their diffs. Nothing here writes."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import urllib.error
import urllib.request
from dataclasses import dataclass
from http.client import HTTPException
from pathlib import Path
from typing import Any

from integrations.git_diff import MAX_DIFF_BYTES, Diff, DiffError, git, parse_limited
from integrations.github.client import github_token

_API = "https://api.github.com"
_TIMEOUT_S = 20.0
_REMOTE = re.compile(
    r"(?:https://(?:[^/@]*@)?|ssh://git@|git@)github\.com[/:]([\w.-]+)/([\w.-]+?)(?:\.git)?/?"
)


@dataclass(frozen=True)
class Pull:
    number: int
    title: str
    author: str
    branch: str
    base: str
    draft: bool
    body: str = ""


class _SameHost(urllib.request.HTTPRedirectHandler):
    """GitHub moves a renamed repo with a redirect. The token must not follow one to another host."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # type: ignore[no-untyped-def]
        if not newurl.startswith(f"{_API}/"):
            raise urllib.error.HTTPError(
                req.full_url, code, "redirect refused", headers, fp
            )
        return super().redirect_request(req, fp, code, msg, headers, newurl)


def repo_of(root: Path) -> str:
    """owner/name of the project's repo on github.com. Raises DiffError when it is not there."""
    try:
        url = git(root, "remote", "get-url", "origin").strip()
    except DiffError:
        url = ""
    match = _REMOTE.fullmatch(url)
    if match is None or {match[1], match[2]} & {".", ".."}:
        raise DiffError("the origin of this project is not a repo on github.com")
    return f"{match[1]}/{match[2]}"


def open_pulls(root: Path) -> list[Pull]:
    """The open pull requests, the last changed ones first, at most 50."""
    found = _json(
        f"/repos/{repo_of(root)}/pulls?state=open&sort=updated&direction=desc&per_page=50"
    )
    pulls = [_pull(item) for item in (found if isinstance(found, list) else [])]
    return [pull for pull in pulls if pull is not None]


def pull(root: Path, number: int) -> tuple[Pull, Diff]:
    """One pull request and what it changes."""
    path = f"/repos/{repo_of(root)}/pulls/{int(number)}"
    found = _pull(_json(path))
    if found is None:
        raise DiffError("GitHub sent an answer that could not be read")
    return found, parse_limited(_get(path, "application/vnd.github.diff"))


def _pull(item: Any) -> Pull | None:
    if not isinstance(item, dict) or type(item.get("number")) is not int:
        return None

    def text(value: Any, key: str) -> str:
        found = value.get(key) if isinstance(value, dict) else None
        # JSON can hold half a character, which no reply could carry.
        return (
            found.encode("utf-8", "replace").decode() if isinstance(found, str) else ""
        )

    return Pull(
        item["number"], text(item, "title"), text(item.get("user"), "login"),
        text(item.get("head"), "ref"), text(item.get("base"), "ref"),
        item.get("draft") is True, text(item, "body"),
    )  # fmt: skip


def _json(path: str) -> Any:
    try:
        return json.loads(_get(path, "application/vnd.github+json"))
    except (ValueError, RecursionError) as exc:
        raise DiffError("GitHub sent an answer that could not be read") from exc


def _token() -> str:
    """The token from .env, else the one of the GitHub CLI when the user is signed in there."""
    token = github_token()
    if token:
        return token
    # An app that was opened with a double click does not have Homebrew's folders in its PATH.
    places = os.pathsep.join(
        [os.environ.get("PATH", ""), "/opt/homebrew/bin", "/usr/local/bin"]
    )
    program = shutil.which("gh", path=places)
    if program is None:
        return ""
    try:
        done = subprocess.run(
            [program, "auth", "token", "--hostname", "github.com"],
            capture_output=True, text=True, timeout=10, check=False,
        )  # fmt: skip
    except (OSError, subprocess.SubprocessError):
        return ""
    return done.stdout.strip() if done.returncode == 0 else ""


def _get(path: str, accept: str) -> str:
    headers = {
        "Accept": accept,
        "X-GitHub-Api-Version": "2022-11-28",
        "User-Agent": "Sophon/0.1",
    }
    token = _token()
    if token:
        headers["Authorization"] = f"Bearer {token}"
    opener = urllib.request.build_opener(_SameHost)
    try:
        with opener.open(
            urllib.request.Request(_API + path, headers=headers), timeout=_TIMEOUT_S
        ) as reply:
            return reply.read(MAX_DIFF_BYTES + 1).decode("utf-8", "replace")
    except urllib.error.HTTPError as exc:
        raise DiffError(_reason(exc.code, bool(token))) from exc
    except (OSError, HTTPException, ValueError) as exc:
        raise DiffError("GitHub could not be reached") from exc


def _reason(code: int, signed_in: bool) -> str:
    if code in (401, 403, 404) and not signed_in:
        return (
            "GitHub shows this only to people with access. Sign in with: gh auth login"
        )
    if code == 406:
        return "GitHub does not send a diff this large"
    if code == 404:
        return "GitHub has no such pull request, or your token may not see it"
    return f"GitHub refused the request ({code})"
