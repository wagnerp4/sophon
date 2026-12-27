"""Reads what changed in a git checkout, and unified diffs, as data. Nothing here writes.

A diff can come from a stranger's pull request, so the parser takes any text: what it cannot read
it leaves out, and it never raises.
"""

from __future__ import annotations

import os
import re
import signal
import stat
import subprocess
import tempfile
import threading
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
    seen: set[tuple[str, str, bool]] = set()  # changed lines, and if a \r ends them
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
                line = Line(kind, raw[1:].removesuffix("\r"))
                if kind != " ":
                    ends = raw.endswith("\r")
                    if ("-" if kind == "+" else "+", line.text, not ends) in seen:
                        file.note = "Some line endings changed."
                    seen.add((kind, line.text, ends))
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
            seen.clear()
        elif file is None:
            continue
        elif match := _HUNK.fullmatch(raw):
            old, old_left, new, new_left = (
                min(int(match[at]) if match[at] else 1, _MAX_NUMBER)
                for at in range(1, 5)
            )
            hunk = Hunk(match[5])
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


def short(text: str) -> str:
    """A line short enough to show. Mask secrets first: half a key is hard to recognize."""
    return text if len(text) <= MAX_LINE_CHARS else text[:MAX_LINE_CHARS] + " …"


def git(root: Path, *args: str) -> str:
    """The output of a git command that only reads. Raises DiffError."""
    return _run(root, args)[1]


def git_names(root: Path, *args: str) -> tuple[list[str], bool]:
    """The names a git command with -z lists, and if there are more than were read."""
    _, text, cut = _run(root, args)
    return [name for name in text.split("\0")[:-1] if name], cut


def _run(
    root: Path,
    args: tuple[str, ...],
    settings: dict[str, str] | None = None,
    odd_bytes: str = "replace",
) -> tuple[int, str, bool]:
    """git's exit code, its output, and if that was cut at MAX_DIFF_BYTES. Exit code 1 without a
    message is an answer ("there is none"); anything else that failed raises DiffError."""
    env = {
        **os.environ,
        "GIT_OPTIONAL_LOCKS": "0",
        "GIT_TERMINAL_PROMPT": "0",
        # A partial clone would fetch what is missing, with a program that the repo's settings name.
        "GIT_NO_LAZY_FETCH": "1",
        "GIT_ALLOW_PROTOCOL": "",
    }
    given = env.get("GIT_CONFIG_COUNT", "")
    count = int(given) if given.isdecimal() else 0
    fixed = {"core.fsmonitor": "false", "core.quotePath": "false", **(settings or {})}
    for at, (key, value) in enumerate(fixed.items(), count):
        env[f"GIT_CONFIG_KEY_{at}"], env[f"GIT_CONFIG_VALUE_{at}"] = key, value
    env["GIT_CONFIG_COUNT"] = str(count + len(fixed))
    late = threading.Event()
    with tempfile.TemporaryFile() as errors:
        try:
            process = subprocess.Popen(
                ["git", "-C", str(root), *args],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=errors,
                env=env, start_new_session=os.name != "nt",
            )  # fmt: skip
        except (OSError, ValueError) as exc:
            raise DiffError("git could not start") from exc

        def stop() -> None:
            late.set()
            _kill(process)

        timer = threading.Timer(GIT_TIMEOUT_S, stop)
        timer.start()
        try:
            with process:
                try:
                    data = process.stdout.read(MAX_DIFF_BYTES + 1)
                except BaseException:
                    _kill(process)  # Ctrl+C does not reach git, which has its own group
                    raise
                if len(data) > MAX_DIFF_BYTES:  # more than anyone will look at
                    _kill(process)
        finally:
            timer.cancel()
        errors.seek(0)
        said = errors.read(10_000).decode("utf-8", "replace").strip().splitlines()
    cut = len(data) > MAX_DIFF_BYTES
    if late.is_set():
        raise DiffError("git took too long")
    if not cut and process.returncode != 0 and (process.returncode != 1 or said):
        raise DiffError(said[-1] if said else "git failed")
    return process.returncode, data[:MAX_DIFF_BYTES].decode("utf-8", odd_bytes), cut


def _kill(process: subprocess.Popen[bytes]) -> None:
    """End git and what it started, such as a filter that would keep the pipe open."""
    if process.returncode is not None:
        return
    try:
        if os.name == "nt":
            process.kill()
        else:
            os.killpg(process.pid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass  # everything in the group ended by itself in the meantime


def commit_exists(root: Path, commit: str) -> bool:
    """If the name stands for a commit; HEAD does not before the first one."""
    code, _, _ = _run(
        root, ("rev-parse", "--verify", "--quiet", f"{commit}^{{commit}}")
    )
    return code == 0


def _filters_off(root: Path) -> dict[str, str]:
    """Settings that turn off the filters which the repo itself names: git diff would run them.
    Those in the user's own settings, such as git-lfs, stay on."""
    # Not --get-regexp: on macOS its pattern misses names that are not valid UTF-8.
    _, listed, cut = _run(
        root,
        ("config", "--list", "--show-scope", "--includes", "--name-only", "-z"),
        odd_bytes="surrogateescape",  # a name must come back as it was, or its filter stays on
    )  # fmt: skip
    if cut:
        raise DiffError("this repo has too many settings")
    words = listed.split("\0")
    names = {
        key[len("filter.") :].rpartition(".")[0]
        for scope, key in zip(words[::2], words[1::2])
        if scope in ("local", "worktree") and key.startswith("filter.")
    }
    return {
        f"filter.{name}.{key}": value
        for name in names  # an empty name is a filter too
        for key, value in (("clean", ""), ("process", ""), ("required", "false"))
    }


def _diff(root: Path, revision: str) -> Diff:
    # A diff or text converter that the repo's settings name would run a program; so would a filter
    # in a submodule. A revision can be named like an option.
    _, text, cut = _run(
        root,
        (
            "diff", "--no-ext-diff", "--no-textconv", "--no-color", "--find-renames",
            "--submodule=short", "--ignore-submodules=dirty", "--src-prefix=a/", "--dst-prefix=b/",
            "-O/dev/null", "--end-of-options", revision, "--",
        ),
        _filters_off(root),
    )  # fmt: skip
    diff = parse_diff(text.rpartition("\n")[0] if cut else text)
    diff.cut = diff.cut or cut
    return diff


def parse_limited(text: str) -> Diff:
    """parse_diff for a text of any length."""
    if len(text) <= MAX_DIFF_BYTES:
        return parse_diff(text)
    diff = parse_diff(text[:MAX_DIFF_BYTES].rpartition("\n")[0])
    diff.cut = True
    return diff


def checkout_top(root: Path) -> Path:
    """The top folder of the checkout. The repo's settings can name any folder as that, and then
    another project would be shown, so it has to be the one that holds .git."""
    try:
        start = root.resolve(strict=True)
        holder = next(
            (at for at in (start, *start.parents) if (at / ".git").exists()), None
        )
    except (OSError, RuntimeError) as exc:  # gone, not allowed, or a link to itself
        raise DiffError("this folder cannot be read") from exc
    if holder is None:
        raise DiffError("this folder is not in a git checkout")
    top = Path(git(root, "rev-parse", "--show-toplevel").rstrip("\n"))
    if not top.is_dir() or not top.samefile(holder):
        raise DiffError("git names another folder as the top of this project")
    return top


def uncommitted(root: Path) -> Diff:
    """What differs from the last commit: staged, not staged, and files git does not know yet."""
    top = checkout_top(root)
    start = "HEAD"
    if not commit_exists(top, "HEAD"):  # there is no commit yet, so everything is new
        start = git(top, "hash-object", "-t", "tree", "--stdin").strip()
    diff = _diff(top, start)
    room = MAX_LINES - sum(
        len(hunk.lines) for file in diff.files for hunk in file.hunks
    )
    _, listed, cut = _run(top, ("ls-files", "--others", "--exclude-standard", "-z"))
    diff.cut = diff.cut or cut
    for name in listed.split("\0")[:-1]:
        if not name:
            continue
        if len(diff.files) >= MAX_FILES or room <= 0:
            diff.cut = True
            break
        file = _untracked(top, name, room)
        room -= file.added
        diff.files.append(file)
    return diff


def read_regular(path: Path, limit: int) -> bytes | None:
    """At most limit bytes of a file. None: it is a pipe or the like. A link raises OSError, also
    when the file was swapped for one a moment ago."""
    flags = getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with open(
        path, "rb", opener=lambda name, mode: os.open(name, mode | flags)
    ) as handle:
        if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
            return None
        return handle.read(limit)


def _untracked(top: Path, name: str, room: int) -> FileDiff:
    file = FileDiff(name, "added")
    path = top / name
    try:
        found = path.lstat()
        if not stat.S_ISREG(found.st_mode):
            file.note = "Not a regular file."
            return file
        data = read_regular(path, _MAX_UNTRACKED_BYTES + 1)
        if data is None:
            file.note = "Not a regular file."
            return file
        if len(data) > _MAX_UNTRACKED_BYTES:
            file.note = "Too large to show."
            return file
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
        Line("+", text.removesuffix("\r"), None, at)
        for at, text in enumerate(lines[:room], 1)
    ]
    if shown:
        file.hunks = [Hunk("", shown)]
    return file


def base_branch(root: Path) -> str:
    """The branch that this one will be merged into: the remote's default one, else main or master."""
    _, named, _ = _run(
        root, ("symbolic-ref", "--quiet", "--short", "refs/remotes/origin/HEAD")
    )
    names = ["origin/main", "origin/master", "main", "master"]
    if named.startswith("origin/"):
        names.insert(0, named.strip())
    for name in names:
        if commit_exists(root, name):
            return name
    raise DiffError("there is no main branch to compare with")


def branch(root: Path) -> tuple[str, Diff]:
    """The base branch, and what the commits of this branch change since it left that one."""
    root = checkout_top(root)
    base = base_branch(root)
    return base, _diff(root, f"{base}...HEAD")
