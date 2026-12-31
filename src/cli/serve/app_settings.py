"""The app's own settings: which tools are on, the keys, the user's instructions, and which key
sends a message.

They count for every chat of the app. The page sends the name of a setting from the list here and
its new value; it never gets a key back, only whether there is one. Tools that are switched on or off
are kept in a file and win over what .env says.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cli.own_instructions import (
    MAX_CHARS,
    instructions_path,
    kept_instructions,
    replace_instructions,
)
from cli.serve.app_keys import check_key, key_file, key_rows, remove_key, save_key
from cli.serve.controls import ChangeRefused

SEND_KEYS = ("enter", "command")
_MAX_FILE_CHARS = 50_000
_OFF = frozenset({"0", "false", "no", "off"})


def preferences_path() -> Path:
    """Beside the file of the model choices, out of reach of commands that stay in a project."""
    return Path.home() / ".sophon" / "app-preferences.json"


@dataclass(frozen=True)
class ToolGroup:
    """Tools that are switched on together. needs() says what is missing before they work."""

    id: str
    setting: str
    name: str
    about: str
    default: Callable[[], bool] = lambda: True
    needs: Callable[[], str] = lambda: ""

    def is_on(self) -> bool:
        raw = os.environ.get(self.setting, "").strip().lower()
        return raw not in _OFF if raw else self.default()


def _no() -> bool:
    return False


def _github_needs() -> str:
    from integrations.github.client import github_token

    return "" if github_token() else "Needs a GitHub key, under Keys."


def _obsidian_needs() -> str:
    from integrations.obsidian.client import obsidian_api_key

    return "" if obsidian_api_key() else "Needs the key of Obsidian's Local REST API plugin, under Keys."  # fmt: skip


def _overleaf_needs() -> str:
    from integrations.overleaf.client import overleaf_available

    return "" if overleaf_available() else "Needs SOPHON_OVERLEAF_GIT_TOKEN and SOPHON_OVERLEAF_PROJECT_ID in .env."  # fmt: skip


def _google_accounts() -> bool:
    from integrations.google.oauth import list_accounts

    return bool(list_accounts())


def _google_needs() -> str:
    return (
        ""
        if _google_accounts()
        else "Needs an account: View, Google accounts in the terminal app."
    )


GROUPS = (
    ToolGroup("shell", "SOPHON_SHELL_TOOLS", "Commands", "Run commands in the project, inside the access level of the chat.", _no),
    ToolGroup("editor", "SOPHON_EDITOR_TOOLS", "Read and edit files", "Read files and documents, and propose edits that you allow."),
    ToolGroup("web", "SOPHON_WEB_SEARCH_TOOLS", "Web search", "Search the web and scientific sources. The words searched for leave this computer."),
    ToolGroup("arxiv", "SOPHON_ARXIV_TOOLS", "arXiv", "Find and read papers."),
    ToolGroup("github", "SOPHON_GITHUB_TOOLS", "GitHub", "List and look up repositories, and create one when you allow it.", needs=_github_needs),
    ToolGroup("google", "SOPHON_GOOGLE_TOOLS", "Gmail and Google Drive", "Read mails and files.", _google_accounts, _google_needs),
    ToolGroup("obsidian", "SOPHON_OBSIDIAN_TOOLS", "Obsidian", "Read and search your vault.", _no, _obsidian_needs),
    ToolGroup("zotero", "SOPHON_ZOTERO_TOOLS", "Zotero", "Search your library, while Zotero is open."),
    ToolGroup("overleaf", "SOPHON_OVERLEAF_TOOLS", "Overleaf", "Read your projects.", _no, _overleaf_needs),
    ToolGroup("memory", "SOPHON_MEMORY_TOOLS", "Memory", "Look up earlier chats and propose facts to remember."),
    ToolGroup("skills", "SOPHON_SKILL_TOOLS", "Skills", "Use the instructions in SKILL.md files."),
    ToolGroup("subagents", "SOPHON_SUBAGENT_TOOLS", "Subagents", "Give parts of a task to a second model run."),
    ToolGroup("speak", "SOPHON_TTS_TOOL", "Speak", "Read text aloud."),
    ToolGroup("transcribe", "SOPHON_SST_TOOL", "Transcribe", "Turn recordings into text."),
)  # fmt: skip


def _keep_instructions(value: dict[str, Any]) -> str:
    text, was = value.get("text"), value.get("was")
    if not isinstance(text, str) or not isinstance(was, str):
        raise ChangeRefused("no such setting")
    try:
        replace_instructions(text, was)
    except UnicodeError:
        raise
    except ValueError as exc:
        raise ChangeRefused(f"Not saved: {exc}") from exc
    return "Saved. They count from your next message." if text.strip() else "Removed."


class AppSettings:
    """What the user set in the app, kept in a file. One for each run of the app."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._started = False

    def _read(self) -> dict[str, Any]:
        """The kept settings that make sense. The file may be damaged; that never raises."""
        try:
            if not self._path.is_file():  # reading a pipe would wait for ever
                raise FileNotFoundError(self._path)
            with self._path.open(encoding="utf-8") as file:
                value = json.loads(file.read(_MAX_FILE_CHARS))
        except (
            OSError,
            RuntimeError,
            ValueError,
        ):  # Runtime: too deep, or a ring of links
            return {"tools": {}, "send": SEND_KEYS[0], "tell": True}
        value = value if isinstance(value, dict) else {}
        tools, send = value.get("tools"), value.get("send")
        tools = tools if isinstance(tools, dict) else {}
        known = {group.id for group in GROUPS}
        return {
            "tools": {
                k: v for k, v in tools.items() if k in known and isinstance(v, bool)
            },
            "send": send if send in SEND_KEYS else SEND_KEYS[0],
            "tell": value.get("tell") is not False,
        }

    def start(self, *writable: Path | None) -> None:
        """Switch the tools as they are kept, once, before the first message. A file in one of these
        folders, where commands can write, switches nothing on. None: such a folder is not known."""
        with self._lock:
            if self._started:
                return
            self._started = True
            reachable = self._is_in(writable)
            kept = self._read()["tools"]
            for group in GROUPS:
                on = kept.get(group.id)
                if on is False or (on and not reachable):
                    os.environ[group.setting] = "1" if on else "0"

    def _is_in(self, folders: tuple[Path | None, ...]) -> bool:
        try:
            path = self._path.resolve()
            return any(
                at is None or path.is_relative_to(at.resolve()) for at in folders
            )
        except (OSError, RuntimeError):
            return True

    def data(self) -> dict[str, Any]:
        """Everything the settings page shows. No key is in it."""
        from utils.device.env_bootstrap import sophon_version_string

        kept, instructions = self._read(), kept_instructions()
        return {
            "send": kept["send"],
            "tell": kept["tell"],
            "tools": [
                {
                    "id": group.id,
                    "name": group.name,
                    "about": group.about,
                    "on": group.is_on(),
                    "needs": group.needs(),
                }
                for group in GROUPS
            ],
            "instructions": instructions.text,
            "instructions_problem": instructions.problem,
            "instructions_file": str(instructions_path()),
            "instructions_limit": MAX_CHARS,
            "keys": key_rows(),
            "key_file": str(key_file()),
            "settings_file": str(self._path),
            "version": sophon_version_string(),
        }

    def change(self, kind: str, name: str, value: object) -> str:
        """Make one change. Raises ChangeRefused; returns what to tell the user, or ""."""
        try:
            if kind == "key" and isinstance(value, str):
                value = check_key(name, value)  # not under the lock: it can take long
            with self._lock:
                if kind == "tool":
                    return self._switch(name, value)
                if kind == "send" and value in SEND_KEYS:
                    self._keep(send=value)
                    return ""
                if kind == "tell" and isinstance(value, bool):
                    self._keep(tell=value)
                    return ""
                if kind == "instructions" and isinstance(value, dict):
                    return _keep_instructions(value)
                if kind == "key" and value is None:
                    return remove_key(name)
                if kind == "key" and isinstance(value, str):
                    save_key(name, value)  # its row says "Saved"
                    return ""
        except (OSError, UnicodeError) as exc:
            why = getattr(exc, "strerror", None) or "the file is not UTF-8 text"
            raise ChangeRefused(f"the setting could not be saved: {why}") from exc
        raise ChangeRefused("no such setting")

    def _switch(self, name: str, on: object) -> str:
        group = next((group for group in GROUPS if group.id == name), None)
        if group is None or not isinstance(on, bool):
            raise ChangeRefused("no such setting")
        self._keep(tools={**self._read()["tools"], name: on})
        os.environ[group.setting] = "1" if on else "0"
        return ""

    def _keep(self, **changed: object) -> None:
        """Replace the file in one step, with what a second Sophon has changed since."""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        beside = self._path.with_name(f".{self._path.name}.{os.getpid()}.tmp")
        beside.write_text(json.dumps({**self._read(), **changed}), encoding="utf-8")
        os.replace(beside, self._path)
