"""Sandbox refusals: the rule that refused a shell result, and the working alternative to name.

The sandbox layers (the read-only mount, bubblewrap, Landlock) answer a refused write with the
bare "Permission denied" or "Read-only file system" that bash prints. A model cannot tell that
from its own mistake, so the result gets one harness line naming the rule and what to do
instead. The rule is attributed from the sandbox mode and the path the command named: the
sandbox layers know which entries they refuse, and the error text only supplies the path.
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from integrations.shell.landlock import READONLY_NAMES

ROOT_CREATE = "root-create"
ROOT_TEMP = "root-temp"
READ_ONLY = "read-only"
PROTECTED = "protected"
OUTSIDE = "outside"
DENIED = "denied"

# Only these modes confine a command. The full mode runs on the host, and vm has its own disk.
CONFINED_MODES = ("read-only", "workspace-write")

_HINTS = {
    ROOT_CREATE: (
        "The sandbox does not allow creating new entries in the project root. Write into an "
        "existing folder, or overwrite an existing file in place with cat > NAME <<'EOF'."
    ),
    ROOT_TEMP: (
        "sed -i and perl -i need a temp file in the project root, which the sandbox does not "
        "allow. Overwrite the existing file in place with cat > NAME <<'EOF' instead."
    ),
    READ_ONLY: (
        "The sandbox is read-only for this run, so no project file can be created or changed. "
        "Give the result in your reply instead of writing it to a file."
    ),
    PROTECTED: (
        "The sandbox keeps tool folders such as .git read-only. Write to other paths in the "
        "project folder."
    ),
    OUTSIDE: (
        "The sandbox lets commands read and write only inside the project folder. Use a path "
        "under it."
    ),
    DENIED: (
        "The sandbox refused this access. Work on existing files inside the project folder."
    ),
}

_MARKS = (
    "Permission denied",
    "Read-only file system",
    "Cannot make temp name",
    "couldn't open temporary file",
    "not a directory the sandbox can enter",
)
# A path bash, sed, ls or the shell tools name just before the refusal text.
_NAMED = re.compile(
    r"'?([^\s:'\"]+)'?:?\s*(?:Permission denied|Read-only file system)"
    r"|not a directory the sandbox can enter: (\S+)"
)
_REDIRECT = re.compile(r"(?:^|[^<>0-9&])>>?\s*(['\"]?)([^\s;&|'\"<>]+)")
_TOUCH = re.compile(r"(?:^|[;&|]\s*)touch\s+(?:-\S+\s+)*(['\"]?)([^\s;&|'\"]+)")
_IN_PLACE = re.compile(r"\b(?:sed|perl)\b.*?\s(?:-\w*i\w*|--in-place)\b")


@dataclass(frozen=True)
class Refusal:
    """One sandbox refusal: its rule, the path it names ("" if none), and the hint for it."""

    rule: str
    target: str
    hint: str

    def line(self) -> str:
        """The one harness line the model sees after the refused result."""
        return f"harness: sandbox rule {self.rule}: {self.hint}"


def norm_target(name: str) -> str:
    """A path as the command wrote it, without quotes or a leading ./, so two spellings match."""
    text = name.strip().strip("'\"")
    while text.startswith("./"):
        text = text[2:]
    return text


def write_target(command: str) -> tuple[str, str]:
    """How a shell command writes a file: ("in-place" | "redirect" | "touch", path), or ("", "")."""
    if not command:
        return "", ""
    for segment in re.split(r"[;&|]+", command):
        if _IN_PLACE.search(segment):
            tokens = segment.split()
            return "in-place", norm_target(tokens[-1]) if tokens else ""
    if match := _REDIRECT.search(command):
        return "redirect", norm_target(match.group(2))
    if match := _TOUCH.search(command):
        return "touch", norm_target(match.group(2))
    return "", ""


def _resolve(cwd: Path, name: str) -> Path:
    path = Path(name)
    if not path.is_absolute():
        path = cwd / path
    return Path(os.path.normpath(path))


def _outside(path: Path, workspace: Path) -> bool:
    root = os.path.normpath(workspace)
    return not (str(path) == root or str(path).startswith(root + os.sep))


def _at_root(path: Path, workspace: Path) -> bool:
    return path.parent == Path(os.path.normpath(workspace))


def _named(output: str) -> list[str]:
    names: list[str] = []
    for match in _NAMED.finditer(output):
        name = norm_target(match.group(1) or match.group(2) or "")
        if name and not name.startswith("/dev/") and name not in names:
            names.append(name)
    return names


def classify(
    output: str,
    *,
    mode: str,
    workspace: Path,
    cwd: Path,
    command: str = "",
    root_create: bool = False,
) -> Refusal | None:
    """The refusal this result is, or None when it is not a sandbox refusal.

    root_create: the sandbox lets commands create plain entries at the root on this route, so a
    root refusal is not described as one. The strict hint is for a route that still refuses.
    """
    if mode not in CONFINED_MODES or not any(mark in output for mark in _MARKS):
        return None
    form, written = write_target(command)
    named = _named(output)
    if mode == "read-only" and "Read-only file system" in output:
        return _refusal(READ_ONLY, written or (named[0] if named else ""))
    # sed -i and perl -i create their temp file beside the file, so the root rule refuses them.
    temp_refused = "Permission denied" in output or "temp" in output
    if (
        not root_create
        and form == "in-place"
        and written
        and temp_refused
        and _at_root(_resolve(cwd, written), workspace)
    ):
        return _refusal(ROOT_TEMP, written)
    for name in ([written] if written else []) + named:
        path = _resolve(cwd, name)
        if _outside(path, workspace):
            return _refusal(OUTSIDE, name)
        if _at_root(path, workspace):
            if path.name in READONLY_NAMES:
                return _refusal(PROTECTED, name)
            if not root_create and not path.exists() and not path.is_symlink():
                return _refusal(ROOT_CREATE, name)
    if "not a directory the sandbox can enter" in output:
        return _refusal(DENIED, named[0] if named else written)
    if named:
        # Refused inside the project, away from the root: only the file's own permissions can do
        # that, and the sandbox does not decide it, so no rule is named.
        return None
    return _refusal(DENIED, written)


def _refusal(rule: str, target: str) -> Refusal:
    return Refusal(rule=rule, target=target, hint=_HINTS[rule])


def refusal_for(rule: str, target: str) -> Refusal:
    """The refusal for one of the rules, with the same hint the shell's refusal line gets."""
    return _refusal(rule, target)


# A path refused this many times in one turn stops the variants the sandbox would refuse again.
REFUSAL_LIMIT = 3


class RefusalGuard:
    """Counts sandbox refusals per target path within one turn, and stops a write that would be refused again."""

    def __init__(self, limit: int = REFUSAL_LIMIT) -> None:
        self.limit = limit
        self._counts: dict[str, int] = {}
        self._last: dict[str, Refusal] = {}

    def record(self, refusal: Refusal) -> None:
        """Count one refused result against its path."""
        key = norm_target(refusal.target)
        if not key:
            return
        self._counts[key] = self._counts.get(key, 0) + 1
        self._last[key] = refusal

    def blocked_write(self, path: str, refusal: Refusal | None) -> tuple[Refusal, int] | None:
        """The last refusal on this write path and its count, when the policy still refuses the write.

        refusal is the policy's answer for the path now (write_policy.write_refusal). A write that
        is allowed now is never stopped, whatever was refused before.
        """
        key = norm_target(path)
        if refusal is None or not key or self._counts.get(key, 0) < self.limit:
            return None
        return self._last[key], self._counts[key]

    def blocked(self, command: str, session: object) -> tuple[Refusal, int] | None:
        """The last refusal on this command's path and its count, when the command would be refused again."""
        form, target = write_target(command)
        if not target or self._counts.get(target, 0) < self.limit:
            return None
        mode, workspace, cwd, root_create = _sandbox_of(session)
        if not _refused_again(
            form,
            target,
            mode=mode,
            workspace=workspace,
            cwd=cwd,
            root_create=root_create,
        ):
            return None
        return self._last[target], self._counts[target]


def refused_message(name: str, refusal: Refusal, count: int) -> str:
    """The result a stopped write gets instead of running: the count and the working alternative."""
    return (
        f"error: {name} was refused by the sandbox {count} times on {refusal.target}, so it was "
        f"not run again. {refusal.hint}"
    )


def take_refusal(session: object) -> Refusal | None:
    """The refusal the session's last shell tool call left, cleared so it is read once."""
    refusal = getattr(session, "last_refusal", None)
    if session is not None and hasattr(session, "last_refusal"):
        session.last_refusal = None
    return refusal


def _sandbox_of(session: object) -> tuple[str, Path, Path, bool]:
    cwd = Path(getattr(session, "cwd", None) or ".")
    workspace = Path(getattr(session, "sandbox_workspace", None) or cwd)
    mode = str(getattr(session, "sandbox_mode", "full") or "full")
    return mode, workspace, cwd, bool(getattr(session, "root_create_in_effect", False))


def _refused_again(
    form: str,
    target: str,
    *,
    mode: str,
    workspace: Path,
    cwd: Path,
    root_create: bool = False,
) -> bool:
    """Whether the sandbox would refuse this write again: a path outside, a new root entry, or an in-place edit at the root."""
    if mode == "read-only":
        return True
    path = _resolve(cwd, target)
    if _outside(path, workspace):
        return True
    if not _at_root(path, workspace):
        return False
    if root_create:
        return False  # the root takes new and in-place writes on this route
    if form == "in-place":
        return True
    # An existing root file is overwritten in place, which the sandbox allows.
    return not (path.exists() or path.is_symlink())
