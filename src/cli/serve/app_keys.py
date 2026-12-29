"""The keys that the app saves for the user, in the .env that Sophon reads.

A key goes in and never out: the page learns only whether there is one. The file is read with the
parser that loads it at the start, and replaced in one step.
"""

from __future__ import annotations

import errno
import io
import os
import re
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from cli.serve.controls import ChangeRefused

_MAX_KEY_CHARS = 1000
_REFUSED = (401, 403)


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
    """The file that the next start reads, also when it is not there yet."""
    from utils.device import env_bootstrap

    named = os.environ.get("SOPHON_ENV_FILE", "").strip()
    if env_bootstrap.DOTENV_LOAD_PATH is None and named:
        return Path(named).expanduser()
    return (
        env_bootstrap.DOTENV_LOAD_PATH or env_bootstrap.sophon_project_root() / ".env"
    )


def _entries(text: str) -> list[tuple[str, str, str]]:
    """The file as (name, value, its text). The texts together are the whole file."""
    from dotenv.parser import parse_stream

    return [
        (entry.key or "", entry.value or "", entry.original.string)
        for entry in parse_stream(io.StringIO(text, newline=""))
    ]


def _text() -> str:
    """The key file, or "" when there is none."""
    path = key_file()
    if path.exists() and not path.is_file():  # reading a pipe would wait for ever
        raise OSError(errno.EINVAL, f"{path} is not a normal file")
    try:
        with path.open(encoding="utf-8-sig", newline="") as file:
            return file.read()
    except FileNotFoundError:
        return ""


def _held(kind: KeyKind) -> list[str]:
    return [name for name in kind.names if os.environ.get(name, "").strip()]


def _real(path: Path) -> Path:
    """Where a write goes when the path is a link. Raises OSError for a ring of links."""
    try:
        return path.resolve()
    except RuntimeError as exc:  # up to Python 3.12
        raise OSError(errno.ELOOP, os.strerror(errno.ELOOP)) from exc


def _would_be_shared(path: Path) -> bool:
    """If git would take the file along. A key must not end up in a commit."""
    path = _real(path)
    folder = next(above for above in path.parents if above.is_dir())
    try:
        done = subprocess.run(
            ["git", "-C", str(folder), "check-ignore", "-q", "--", str(path)],
            capture_output=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return any((above / ".git").exists() for above in path.parents)
    return done.returncode == 1  # 0: ignored, 128: not in a checkout


def _write(names: set[str], line: str = "") -> None:
    """Take every entry with one of these names out of the file. The line comes in place of the first
    one, because a later entry can refer to it, or else at the end."""
    kept: list[str] = []
    for name, _value, text in _entries(_text()):
        if name in names:
            # The empty lines above an entry belong to its text and stay.
            text = text[: len(text) - len(text.lstrip())] + line
            line = ""
        kept.append(text)
    text = "".join(kept)
    if line and text and not text.endswith("\n"):
        text += "\n"
    path = _real(key_file())  # a link stays a link
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = path.stat().st_mode & 0o777 if path.exists() else 0o600
    beside = path.with_name(f".env.{os.getpid()}.tmp")
    beside.unlink(missing_ok=True)
    try:
        handle = os.open(beside, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
        with open(handle, "w", encoding="utf-8", newline="") as file:
            file.write(text + line)
        beside.chmod(mode)
        os.replace(beside, path)
    finally:
        beside.unlink(missing_ok=True)


def check_key(key_id: str, value: str) -> str:
    """The key as it can be saved. Asks GitHub or Hugging Face, which can take half a minute."""
    from cli.key_prompt import _check_huggingface, normalize_secret
    from integrations.github.client import github_request

    kind = kind_of(key_id)
    value = normalize_secret(value)
    if not 12 <= len(value) <= _MAX_KEY_CHARS or not (value.isascii() and value.isprintable()) or " " in value or "${" in value:  # fmt: skip
        raise ChangeRefused("that does not look like a key; paste only the key")
    path = key_file()
    if _would_be_shared(path):
        raise ChangeRefused(
            f"git does not ignore {path}, so the key could end up in a commit"
        )
    accepted = True
    if key_id == "github":
        accepted = github_request("GET", "/user", token=value)[0] not in _REFUSED
    elif key_id == "huggingface":
        accepted = _check_huggingface(value)[0]
    if not accepted:
        raise ChangeRefused(f"{kind.name} did not accept that key; nothing was changed")
    return value


def save_key(key_id: str, value: str) -> None:
    """Keep a key that check_key gave back."""
    name = kind_of(key_id).names[0]
    _write(
        {name}, f"{name}={value}\n"
    )  # without a space or quotes at its ends it reads back as it is
    os.environ[name] = value


def remove_key(key_id: str) -> str:
    """Take a key out of the file and out of this run."""
    kind = kind_of(key_id)
    names = {name for name, _value, _text in _entries(_text())} & set(kind.names)
    if not names:
        raise ChangeRefused(f"{kind.name} has no key in {key_file()}")
    outside = [name for name in _held(kind) if name not in names]
    _write(names)
    for name in names:
        os.environ.pop(name, None)
    if outside:
        return f"Removed. {outside[0]} still holds one: it was set where Sophon was started."
    return "Removed."


def kind_of(key_id: str) -> KeyKind:
    for kind in key_kinds():
        if kind.id == key_id:
            return kind
    raise ChangeRefused("no such key")


def key_rows() -> list[dict[str, Any]]:
    """What the settings page shows of each key. Never raises; no key is in it."""
    try:
        in_file = {name for name, value, _text in _entries(_text()) if value}
    except (OSError, ValueError):
        in_file = set()
    rows = []
    for kind in key_kinds():
        held = _held(kind)
        rows.append(
            {
                "id": kind.id,
                "name": kind.name,
                "page": kind.page,
                "saved": bool(held),
                "removable": any(name in in_file for name in kind.names),
                "outside": next((name for name in held if name not in in_file), ""),
            }
        )
    return rows
