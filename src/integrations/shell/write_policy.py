"""Where a task-mode write_file may write: the policy the harness applies itself.

A write_file call does not go through the shell, so no sandbox layer stands between the model and
the disk. This module applies to the write what the sandbox applies to the same write from the
shell, and never less: the path must resolve inside the project folder with every symlink
followed, protected names are refused anywhere in the path, and the profile's read-only and
root rules hold. Pure checks: nothing here writes to disk.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

from integrations.shell.landlock import READONLY_NAMES
from integrations.shell.refusal import (
    DENIED,
    OUTSIDE,
    PROTECTED,
    READ_ONLY,
    ROOT_CREATE,
    Refusal,
    refusal_for,
)
from integrations.shell.root_guard import is_protected_root_name

# The sandbox names that confine a command: only the local shell modes apply the root rules.
_CONFINED_WRITE = "workspace-write"


class WriteRefused(Exception):
    """The write is refused by a rule. The refusal carries the rule and the line the model sees."""

    def __init__(self, refusal: Refusal, reason: str) -> None:
        super().__init__(reason)
        self.refusal = refusal
        self.reason = reason


@dataclass(frozen=True)
class WritePlan:
    """A write the policy allows: the resolved file, and whether it does not exist yet."""

    target: Path
    workspace: Path
    created: bool


def is_env_name(name: str) -> bool:
    """A secret environment file: .env and every .env.* name."""
    return name == ".env" or name.startswith(".env.")


def is_protected_name(name: str) -> bool:
    """A name that no write_file path may contain, at any depth: harness state, tool folders, secrets."""
    return name in READONLY_NAMES or is_env_name(name)


def check_write(session: object, path: str) -> WritePlan:
    """The resolved write for path, or raise WriteRefused (a rule refuses it) or ValueError (the path is not usable)."""
    text = str(path or "")
    if not text.strip():
        raise ValueError("path is required")
    if "\x00" in text:
        raise ValueError("path has a NUL character")
    mode = str(getattr(session, "sandbox_mode", "full") or "full")
    if mode == "vm":
        raise ValueError(
            "write_file writes to the host folder, which a vm sandbox does not share"
        )
    if mode == "read-only":
        raise _refuse(READ_ONLY, text, "the sandbox is read-only for this run")
    # Both sides resolved, so a folder reached through a link still compares as inside the workspace.
    workspace = Path(
        os.path.realpath(getattr(session, "sandbox_workspace", None) or session.cwd)
    )
    lexical = Path(os.path.normpath(os.path.join(os.path.realpath(session.cwd), text)))
    if text.startswith("~") or not _inside(lexical, workspace):
        raise _refuse(OUTSIDE, text, "the path is outside the project folder")
    target = Path(os.path.realpath(lexical))
    if target == workspace:
        raise ValueError("path is the project folder itself")
    if not _inside(target, workspace):
        raise _refuse(
            OUTSIDE, text, "the path leads out of the project folder through a link"
        )
    lexical_parts = Path(os.path.relpath(lexical, workspace)).parts
    resolved_parts = target.relative_to(workspace).parts
    for name in (*lexical_parts, *resolved_parts):
        if is_protected_name(name):
            raise _refuse(PROTECTED, text, f"{name} is a protected name")
    if mode == _CONFINED_WRITE and (workspace / lexical_parts[0]).is_symlink():
        # The sandbox grants a link at the root read-only, so the shell cannot write through it.
        raise _refuse(
            DENIED,
            text,
            "the top-level entry is a link, which the sandbox does not write through",
        )
    top = resolved_parts[0]
    if not (workspace / top).exists() and not (workspace / top).is_symlink():
        if is_protected_root_name(top):
            raise _refuse(
                PROTECTED,
                text,
                f"{top} is a name a confined command may not create at the root",
            )
        if mode == _CONFINED_WRITE and not getattr(
            session, "sandbox_root_create", False
        ):
            raise _refuse(
                ROOT_CREATE, text, "a new entry in the project root is not allowed"
            )
    if target.is_dir():
        raise ValueError("path is a folder")
    return WritePlan(
        target=target, workspace=workspace, created=not os.path.lexists(target)
    )


def write_refusal(session: object, path: str) -> Refusal | None:
    """The rule that refuses this write now, or None when it is allowed or not a usable path."""
    try:
        check_write(session, path)
    except WriteRefused as exc:
        return exc.refusal
    except ValueError:
        return None
    return None


def _refuse(rule: str, path: str, reason: str) -> WriteRefused:
    return WriteRefused(refusal_for(rule, path), reason)


def _inside(path: Path, root: Path) -> bool:
    text = os.path.normpath(path)
    base = os.path.normpath(root)
    return text == base or text.startswith(base + os.sep)
