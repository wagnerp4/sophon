"""The app's own settings: which tools are on, the keys, and which key sends a message.

They count for every chat of the app. The page sends the name of a setting from the list here and
its new value; it never gets a key back, only whether there is one. Tools that are switched on or off
are kept in a file and win over what .env says. Keys go to the .env that Sophon reads.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import threading
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from cli.serve.controls import ChangeRefused

SEND_KEYS = ("enter", "command")
_MAX_FILE_CHARS = 50_000
_MAX_KEY_CHARS = 1000
_OFF = frozenset({"", "0", "false", "no", "off"})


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
        raw = os.environ.get(self.setting)
        return self.default() if raw is None else raw.strip().lower() not in _OFF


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


@dataclass(frozen=True)
class KeyKind:
    """A key that can be saved. names: every variable that can hold it, the one to save first."""

    id: str
    name: str
    names: tuple[str, ...]
    page: str = ""  # where the user gets one


def key_kinds() -> tuple[KeyKind, ...]:
    from backend.providers import provider_spec
    from cli.key_prompt import KEY_PROMPTS

    also = {
        "github": ("GH_TOKEN", "GITHUB_TOKEN"),
        "huggingface": ("HUGGING_FACE_HUB_TOKEN",),
    }
    kinds = []
    for key_id, prompt in KEY_PROMPTS.items():
        spec = provider_spec(key_id)
        names = spec.env_keys if spec is not None else also.get(key_id, ())
        page = re.search(r"https://\S+", " ".join(prompt.steps))
        kinds.append(
            KeyKind(
                key_id,
                prompt.title,
                tuple(dict.fromkeys((prompt.env_key, *names))),
                page.group() if page else "",
            )
        )
    obsidian = ("SOPHON_OBSIDIAN_API_KEY", "OBSIDIAN_API_KEY", "OBSIDIAN_API_TOKEN")
    return (*kinds, KeyKind("obsidian", "Obsidian", obsidian))


def key_file() -> Path:
    from utils.device import env_bootstrap

    return (
        env_bootstrap.DOTENV_LOAD_PATH or env_bootstrap.sophon_project_root() / ".env"
    )


def _in_file(names: tuple[str, ...]) -> set[str]:
    from utils.device.env_bootstrap import parse_dotenv_assignments

    try:
        found = parse_dotenv_assignments(key_file().read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return set()
    return {name for name in names if found.get(name, "").strip("\"' ")}


def _held(kind: KeyKind) -> list[str]:
    return [name for name in kind.names if os.environ.get(name, "").strip()]


def _would_be_shared(path: Path) -> bool:
    """If git would take the file along. A key must not end up in a commit."""
    try:
        done = subprocess.run(
            ["git", "-C", str(path.parent), "check-ignore", "-q", "--", path.name],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return any((above / ".git").exists() for above in path.parents)
    return done.returncode == 1  # 0: ignored, 128: not in a checkout


def save_key(key_id: str, value: str) -> str:
    """Keep a key in the .env that Sophon reads. Returns what to tell the user, never the key."""
    from cli.key_prompt import normalize_secret, take_pending_secret
    from utils.device.env_bootstrap import upsert_dotenv_key

    kind = _kind(key_id)
    value = normalize_secret(value)
    if not 12 <= len(value) <= _MAX_KEY_CHARS or not (value.isascii() and value.isprintable()) or " " in value:  # fmt: skip
        raise ChangeRefused("that does not look like a key; paste only the key")
    path = key_file()
    if _would_be_shared(path):
        raise ChangeRefused(
            f"git would take {path} along; add .env to .gitignore first"
        )
    name = kind.names[0]
    before = path.read_bytes() if path.is_file() else None
    held = os.environ.get(name)
    if before is None:
        path.parent.mkdir(parents=True, exist_ok=True)
        os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
    if key_id == "obsidian":
        upsert_dotenv_key(name, value, path)
        return "Saved."
    asking = SimpleNamespace(pending_secret_key=key_id)
    said = take_pending_secret(asking, value) or ""
    if not asking.pending_secret_key:
        return said
    # GitHub is asked after the key is saved, so a refused one is in the file already.
    if before is None:
        path.unlink(missing_ok=True)
    else:
        path.write_bytes(before)
    if held is not None:
        os.environ[name] = held
    raise ChangeRefused(
        f"{kind.name} did not accept that key, or did not answer; nothing was changed"
    )


def remove_key(key_id: str) -> str:
    """Take a key out of .env and out of this run."""
    kind = _kind(key_id)
    names = _in_file(kind.names)
    outside = [name for name in _held(kind) if name not in names]
    if not names:
        raise ChangeRefused(f"{kind.name} has no key in {key_file()}")
    path = key_file()
    lines = path.read_text(encoding="utf-8-sig").splitlines(keepends=True)
    kept = [line for line in lines if _assigned(line) not in names]
    path.write_text("".join(kept), encoding="utf-8")
    for name in names:
        os.environ.pop(name, None)
    if outside:
        return f"Removed. {outside[0]} still holds one: it was set where Sophon was started."
    return "Removed."


def _assigned(line: str) -> str:
    name = line.strip().partition("=")[0].strip()
    return name[7:].strip() if name.lower().startswith("export ") else name


def _kind(key_id: str) -> KeyKind:
    for kind in key_kinds():
        if kind.id == key_id:
            return kind
    raise ChangeRefused("no such key")


class AppSettings:
    """What the user set in the app, kept in a file. One for each run of the app."""

    def __init__(self, path: Path) -> None:
        self._path = path
        self._lock = threading.Lock()
        self._started = False

    def _read(self) -> dict[str, Any]:
        """The kept settings that make sense. The file may be damaged; that never raises."""
        try:
            with self._path.open(encoding="utf-8") as file:
                value = json.loads(file.read(_MAX_FILE_CHARS))
        except (OSError, ValueError, RecursionError):
            return {"tools": {}, "send": SEND_KEYS[0]}
        value = value if isinstance(value, dict) else {}
        tools, send = value.get("tools"), value.get("send")
        tools = tools if isinstance(tools, dict) else {}
        known = {group.id for group in GROUPS}
        return {
            "tools": {
                k: v for k, v in tools.items() if k in known and isinstance(v, bool)
            },
            "send": send if send in SEND_KEYS else SEND_KEYS[0],
        }

    def start(self, project: Path) -> None:
        """Switch the tools as they are kept, once, before the first chat. A file that commands in
        the project could write switches nothing on."""
        with self._lock:
            if self._started:
                return
            self._started = True
            reachable = self._path.resolve().is_relative_to(project.resolve())
            kept = self._read()["tools"]
            for group in GROUPS:
                on = kept.get(group.id)
                if on is False or (on and not reachable):
                    os.environ[group.setting] = "1" if on else "0"

    def data(self) -> dict[str, Any]:
        """Everything the settings page shows. No key is in it."""
        from utils.device.env_bootstrap import sophon_version_string

        kept = self._read()
        return {
            "send": kept["send"],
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
            "keys": [_key_row(kind) for kind in key_kinds()],
            "key_file": str(key_file()),
            "settings_file": str(self._path),
            "version": sophon_version_string(),
        }

    def change(self, kind: str, name: str, value: object) -> str:
        """Make one change. Raises ChangeRefused; returns what to tell the user, or ""."""
        try:
            with self._lock:
                if kind == "tool":
                    return self._switch(name, value)
                if kind == "send" and value in SEND_KEYS:
                    self._keep(send=value)
                    return ""
                if kind == "key" and value is None:
                    return remove_key(name)
                if kind == "key" and isinstance(value, str):
                    return save_key(name, value)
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


def _key_row(kind: KeyKind) -> dict[str, Any]:
    held = _held(kind)
    in_file = _in_file(kind.names)
    return {
        "id": kind.id,
        "name": kind.name,
        "page": kind.page,
        "saved": bool(held),
        "removable": bool(in_file),
        "outside": next((name for name in held if name not in in_file), ""),
    }
