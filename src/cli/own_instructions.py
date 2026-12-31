"""The user's own instructions for every chat: one text file that goes with each message, in the
terminal and in the app. /instructions and the app's settings change it.
"""

from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from harness.policy_guard import user_write

MAX_CHARS = 8_000
_MAX_BYTES = (
    40_000  # 8,000 characters have at most 32,000, and there is some white space
)
_OFF = frozenset({"0", "false", "no", "off"})
_HEADER = "The user's own instructions for every chat. Follow them unless the user says otherwise here:"
_USAGE = "usage: /instructions [set TEXT | clear | on | off]"


def instructions_path() -> Path:
    """Beside the app's settings, out of reach of commands that stay in a project."""
    return Path.home() / ".sophon" / "instructions.md"


def enabled_from_env() -> bool:
    """SOPHON_INSTRUCTIONS, on unless it says off."""
    return os.environ.get("SOPHON_INSTRUCTIONS", "").strip().lower() not in _OFF


@dataclass(frozen=True)
class Kept:
    """What the file says. problem: why text is not all of it, or ""."""

    text: str
    problem: str = ""


def kept_instructions(path: Path | None = None) -> Kept:
    """What the file says now. Never raises."""
    try:
        path = path or instructions_path()
        if path.is_symlink():  # what a command writes through it could not be undone
            return Kept("", "it is a link, which is not followed")
        if not path.exists():
            return Kept("")
        if not path.is_file():  # reading a pipe would wait for ever
            return Kept("", "it is not a file")
        with path.open("rb") as file:
            data = file.read(_MAX_BYTES + 1)
        text = data[:_MAX_BYTES].decode(
            "utf-8-sig", "strict" if len(data) <= _MAX_BYTES else "ignore"
        )
    except UnicodeDecodeError:
        return Kept("", "it is not UTF-8 text")
    except (
        OSError,
        RuntimeError,
    ) as exc:  # Runtime: no home folder, or a ring of links
        return Kept("", f"it cannot be read ({type(exc).__name__})")
    text = text.replace("\r\n", "\n").replace("\0", "").strip()
    if len(text) > MAX_CHARS or len(data) > _MAX_BYTES:
        return Kept(text[:MAX_CHARS], f"only its first {MAX_CHARS} characters are used")
    return Kept(text)


def read_instructions(path: Path | None = None) -> str:
    """The text that is used, "" when there is none."""
    return kept_instructions(path).text


def replace_instructions(text: str, was: str) -> None:
    """Save what the user made of the text was. Raises ValueError when the file says more than that
    or something else by now, so that nothing is lost, and what save_instructions raises."""
    kept = kept_instructions()
    if kept.problem:
        raise ValueError(f"{kept.problem}. Change {instructions_path()} in an editor.")
    if kept.text != was:
        raise ValueError(
            "they were changed elsewhere meanwhile. Copy your text and open this again."
        )
    save_instructions(text)


def save_instructions(text: str, path: Path | None = None) -> None:
    """Replace the file in one step; an empty text removes it. Raises ValueError and OSError."""
    text = text.replace("\r\n", "\n").strip()
    if len(text) > MAX_CHARS:
        raise ValueError(f"the instructions are longer than {MAX_CHARS} characters")
    # Half a character raises here, before the file is touched.
    data = text.encode("utf-8") + b"\n" if text else None
    path = path or instructions_path()
    with user_write(path, data):
        _write(path, data)


def _write(path: Path, data: bytes | None) -> None:
    if data is None:
        path.unlink(missing_ok=True)
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, beside = tempfile.mkstemp(
        dir=path.parent, prefix=".instructions.", suffix=".tmp"
    )
    try:
        with os.fdopen(handle, "wb") as file:
            file.write(data)
        os.replace(beside, path)
    except OSError:
        Path(beside).unlink(missing_ok=True)
        raise


def _commands_can_write(state: Any) -> bool:
    """Whether the file lies where the chat's commands may write, so that a model could change
    what every later chat is told."""
    from cli.serve.controls import command_folders

    try:
        path = instructions_path().resolve()
        return any(
            at is None or path.is_relative_to(at.resolve())
            for at in command_folders(state)
        )
    except (OSError, RuntimeError):
        return True


def instructions_block(state: Any) -> str | None:
    """The text that goes with this turn, or None: switched off, none written, or not safe."""
    if not getattr(state, "instructions_on", False):
        return None
    text = read_instructions()
    if not text:
        return None
    if _commands_can_write(state):
        if not getattr(state, "instructions_noted", False):
            state.instructions_noted = True
            _emit(
                "Your own instructions are not used in this project, because commands can write"
                " in the folder where they are kept."
            )
        return None
    return f"{_HEADER}\n\n{text}"


def handle_instructions(state: Any, arg: str) -> bool:
    """/instructions [set TEXT | clear | on | off]."""
    from cli.key_prompt import redact_secrets

    word, rest = [*(arg or "").split(maxsplit=1), "", ""][:2]
    word = word.lower()
    if word in ("on", "off") and not rest:
        state.instructions_on = word == "on"
        _emit(f"instructions: {word} for this chat")
    elif (word == "set" and rest.strip()) or (word == "clear" and not rest):
        try:
            if word == "set":
                replace_instructions(rest, read_instructions())
            else:
                save_instructions("")
        except (OSError, ValueError, RuntimeError) as exc:
            why = getattr(exc, "strerror", None) or exc
            _emit(f"instructions: could not be saved: {why}")
            return False
        _emit(
            "instructions: saved, for every chat"
            if word == "set"
            else "instructions: removed"
        )
    elif word:
        _emit(_USAGE)
    else:
        kept = kept_instructions()
        _emit(
            f"instructions: {'on' if state.instructions_on else 'off'}  file: {instructions_path()}"
        )
        if kept.problem:
            _emit(f"instructions: {kept.problem}")
        _emit(redact_secrets(kept.text) if kept.text else f"none yet. {_USAGE}")
    return False


def _emit(text: str) -> None:
    from cli.chat import _emit as emit  # looked up at call time so tests can patch it

    emit(text)
