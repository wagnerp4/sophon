"""Reads what changed in a git checkout, and unified diffs, as data. Nothing here writes.

A diff can come from a stranger's pull request, so the parser takes any text: what it cannot read
it leaves out, and it never raises.
"""

from __future__ import annotations

import os
import re
import stat
import subprocess
from dataclasses import dataclass, field
from pathlib import Path

GIT_TIMEOUT_S = 30.0
MAX_DIFF_BYTES = 5_000_000
MAX_FILES = 500
MAX_LINES = 30_000
MAX_LINE_CHARS = 2000
_MAX_UNTRACKED_BYTES = 500_000
_MAX_NUMBER = 10**9
_HUNK = re.compile(
    r"@@ -(\d{1,10})(?:,(\d{1,10}))? \+(\d{1,10})(?:,(\d{1,10}))? @@ ?(.*)", re.DOTALL
)
_ESCAPE = re.compile(rb"\\([0-7]{3}|.)", re.DOTALL)
_ESCAPES = {
    b"n": b"\n", b"t": b"\t", b"r": b"\r", b"a": b"\a", b"b": b"\b", b"f": b"\f", b"v": b"\v"
}  # fmt: skip


class DiffError(Exception):
    """The changes could not be read. The text says why, for the user."""


@dataclass
class Line:
    """One line of a hunk. kind: " ", "+" or "-". old and new are its numbers on each side."""

    kind: str
    text: str
    old: int | None = None
    new: int | None = None


@dataclass
class Hunk:
    header: str
    lines: list[Line] = field(default_factory=list)


@dataclass
class FileDiff:
    path: str
    status: str = "changed"  # changed, added, deleted or renamed
    old_path: str = ""
    note: str = ""  # why there are no lines, or not all of them
    hunks: list[Hunk] = field(default_factory=list)

    @property
    def added(self) -> int:
        return sum(line.kind == "+" for hunk in self.hunks for line in hunk.lines)

    @property
    def removed(self) -> int:
        return sum(line.kind == "-" for hunk in self.hunks for line in hunk.lines)


@dataclass
class Diff:
    files: list[FileDiff] = field(default_factory=list)
    cut: bool = False  # more changed than is shown


def parse_diff(text: str) -> Diff:
    """The files of a unified diff in git's format."""
    diff, file, hunk = Diff(), None, None
    old = new = old_left = new_left = total = 0
    for raw in text.split("\n"):
        if hunk is not None and (old_left > 0 or new_left > 0):
            kind = raw[:1] or " "
            if kind in " +-":
                total += 1
                if total > MAX_LINES:
                    diff.cut = True
                    file.note = "The rest of this file is not shown."
                    return diff
                line = Line(kind, _short(raw[1:]))
                if kind != "+":
                    line.old, old, old_left = old, old + 1, old_left - 1
                if kind != "-":
                    line.new, new, new_left = new, new + 1, new_left - 1
                hunk.lines.append(line)
                continue
            if kind == "\\":  # "\ No newline at end of file"
                continue
            hunk = None
        if raw.startswith("diff --git "):
            if len(diff.files) >= MAX_FILES:
                diff.cut = True
                return diff
            file, hunk = FileDiff(_path_of_header(raw[len("diff --git ") :])), None
            diff.files.append(file)
        elif file is None:
            continue
        elif match := _HUNK.fullmatch(raw):
            old, old_left, new, new_left = (
                min(int(match[at]) if match[at] else 1, _MAX_NUMBER)
                for at in range(1, 5)
            )
            hunk = Hunk(_short(match[5]))
            file.hunks.append(hunk)
        elif not file.hunks:
            _header_line(file, raw)
    return diff


def _header_line(file: FileDiff, raw: str) -> None:
    if raw.startswith("new file"):
        file.status = "added"
    elif raw.startswith("deleted file"):
        file.status = "deleted"
    elif raw.startswith("rename from "):
        file.status, file.old_path = "renamed", _unquoted(raw[len("rename from ") :])
    elif raw.startswith("rename to "):
        file.path = _unquoted(raw[len("rename to ") :])
    elif raw.startswith(("--- ", "+++ ")):
        name = _unquoted(raw[4:].split("\t")[0])
        if name != "/dev/null" and (raw[0] == "+" or file.status == "deleted"):
            file.path = name[2:] if name[:2] in ("a/", "b/") else name
    elif raw.startswith(("Binary files ", "GIT binary patch")):
        file.note = "Binary file."
    elif raw.startswith("new mode "):
        file.note = "Its permissions changed."


def _path_of_header(names: str) -> str:
    """The path in 'a/X b/X'. A name can hold spaces; both sides are the same unless it is renamed,
    and then other lines name it."""
    half = names[: len(names) // 2]
    if names == f"{half} b/{half[2:]}" and half.startswith("a/"):
        return half[2:]
    name = _unquoted(names[len(names) // 2 + 1 :])
    return name.removeprefix("b/")


def _unquoted(name: str) -> str:
    """A name as git writes it: in quotes, with C escapes, when it holds odd characters."""
    if len(name) < 2 or name[0] != '"' or name[-1] != '"':
        return name

    def plain(match: re.Match[bytes]) -> bytes:
        code = match[1]
        return (
            bytes([int(code, 8) & 255]) if len(code) == 3 else _ESCAPES.get(code, code)
        )

    raw = name[1:-1].encode("utf-8", "surrogatepass")
    return _ESCAPE.sub(plain, raw).decode("utf-8", "replace")


def _short(text: str) -> str:
    text = text.removesuffix("\r")
    return text if len(text) <= MAX_LINE_CHARS else text[:MAX_LINE_CHARS] + " …"


def git(root: Path, *args: str) -> str:
    """The output of a git command that only reads. Raises DiffError."""
    command = [
        "git",
        "-c",
        "core.fsmonitor=false",
        "-c",
        "core.quotePath=false",
        "-C",
        str(root),
    ]
    env = {**os.environ, "GIT_OPTIONAL_LOCKS": "0", "GIT_TERMINAL_PROMPT": "0"}
    try:
        done = subprocess.run(
            [*command, *args],
            capture_output=True,
            timeout=GIT_TIMEOUT_S,
            check=False,
            env=env,
        )
    except subprocess.TimeoutExpired as exc:
        raise DiffError("git took too long") from exc
    except OSError as exc:
        raise DiffError(f"git could not start: {exc.strerror}") from exc
    if done.returncode != 0:
        said = done.stderr.decode("utf-8", "replace").strip().splitlines()
        raise DiffError(said[-1] if said else "git failed")
    return done.stdout.decode("utf-8", "replace")


def _diff(root: Path, *args: str) -> Diff:
    # A diff or text converter that the repo's settings name would run a program.
    text = git(
        root, "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--find-renames",
        "--submodule=short", "--src-prefix=a/", "--dst-prefix=b/", *args, "--",
    )  # fmt: skip
    return parse_limited(text)


def parse_limited(text: str) -> Diff:
    """parse_diff for a text of any length."""
    if len(text) <= MAX_DIFF_BYTES:
        return parse_diff(text)
    diff = parse_diff(text[:MAX_DIFF_BYTES].rpartition("\n")[0])
    diff.cut = True
    return diff


def uncommitted(root: Path) -> Diff:
    """What differs from the last commit: staged, not staged, and files git does not know yet."""
    top = Path(git(root, "rev-parse", "--show-toplevel").rstrip("\n"))
    try:
        git(top, "rev-parse", "--verify", "--quiet", "HEAD")
    except DiffError:
        diff = _diff(top, "--cached")  # there is no commit yet
    else:
        diff = _diff(top, "HEAD")
    room = MAX_LINES - sum(
        len(hunk.lines) for file in diff.files for hunk in file.hunks
    )
    for name in git(top, "ls-files", "--others", "--exclude-standard", "-z").split(
        "\0"
    ):
        if not name:
            continue
        if len(diff.files) >= MAX_FILES or room <= 0:
            diff.cut = True
            break
        file = _untracked(top, name, room)
        room -= file.added
        diff.files.append(file)
    return diff


def _untracked(top: Path, name: str, room: int) -> FileDiff:
    file = FileDiff(name, "added")
    path = top / name
    try:
        found = path.lstat()
        if not stat.S_ISREG(found.st_mode):
            file.note = "Not a regular file."
            return file
        if found.st_size > _MAX_UNTRACKED_BYTES:
            file.note = "Too large to show."
            return file
        data = path.read_bytes()
    except (OSError, ValueError):
        file.note = "Could not be read."
        return file
    if b"\0" in data:
        file.note = "Binary file."
        return file
    lines = data.decode("utf-8", "replace").split("\n")
    if lines[-1] == "":
        lines.pop()
    if len(lines) > room:
        file.note = "The rest of this file is not shown."
    shown = [
        Line("+", _short(text), None, at) for at, text in enumerate(lines[:room], 1)
    ]
    if shown:
        file.hunks = [Hunk("", shown)]
    return file


def base_branch(root: Path) -> str:
    """The branch that this one will be merged into: the remote's default one, else main or master."""
    try:
        return git(
            root, "symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD"
        ).strip()
    except DiffError:
        pass
    for name in ("origin/main", "origin/master", "main", "master"):
        try:
            git(root, "rev-parse", "--verify", "--quiet", f"{name}^{{commit}}")
        except DiffError:
            continue
        return name
    raise DiffError("there is no main branch to compare with")


def branch(root: Path) -> tuple[str, Diff]:
    """The base branch, and what the commits of this branch change since it left that one."""
    base = base_branch(root)
    return base, _diff(root, f"{base}...HEAD")
