"""The numbers of a codebase, file by file: lines, how often it changes and how complex it is.

`sophon-cli map` shows them as a table, as JSON, or as a picture (cli.code_city). Files that are
large, complex and changed often are where bugs tend to hide.
"""

from __future__ import annotations

import ast
import json
import os
import re
import time
import unicodedata
from collections import Counter
from collections.abc import Iterator
from dataclasses import asdict, dataclass, field
from pathlib import Path

import click

from cli.code_scan import parse
from cli.review import CODE_SUFFIXES, plain
from integrations.git_diff import (
    DiffError,
    checkout_top,
    commit_exists,
    git,
    git_names,
    read_regular,
)

MAX_FILES = 20_000
_MAX_FILE_BYTES = 2_000_000
_MAX_SECONDS = 60.0
_DEFAULT_SINCE = "12 months ago"
_BRANCHES = (
    ast.If, ast.For, ast.AsyncFor, ast.While, ast.ExceptHandler, ast.BoolOp, ast.IfExp,
    ast.comprehension, ast.match_case,
)  # fmt: skip
# Comments and strings. The closing quote is optional, so that no text is read twice.
_NOT_CODE = re.compile(
    r"""//[^\n]*|(?<!\S)#[^\n]*|"(?:[^"\\\n]|\\.)*"?|'(?:[^'\\\n]|\\.)*'?"""
)
_DECISIONS = re.compile(
    r"\b(?:if|elif|elsif|for|foreach|while|case|catch|when|guard|unless)\b|&&|\|\|"
)


@dataclass(frozen=True)
class FileFacts:
    path: str
    lines: int
    commits: int
    complexity: int  # decisions in the most complex function; at least 1
    estimated: bool = (
        False  # counted from words, because Sophon does not parse the language
    )

    @property
    def heat(self) -> float:
        """What puts a file high in the table: changed often and complex."""
        return self.commits * self.complexity**0.5


@dataclass
class CodeMap:
    name: str  # the project, and the folder in it
    since: str
    files: list[FileFacts] = field(default_factory=list)
    cut: bool = False  # there is more than was read
    folder: str = ""  # where the files' paths start, seen from the top of the checkout


def read_map(folder: Path, since: str = _DEFAULT_SINCE) -> CodeMap:
    """The code files in folder that git knows or does not ignore. Raises DiffError."""
    top = checkout_top(folder)
    # Asked from git, because a path can be typed in another case than the folder has on disk.
    inner = git(folder, "rev-parse", "--show-prefix").rstrip("\n").rstrip("/")
    names, more_files = git_names(
        folder, "ls-files", "-z", "--cached", "--others", "--exclude-standard"
    )
    changed: list[str] = []
    more_commits = False
    if commit_exists(folder, "HEAD"):
        # The repo's settings must not run a program (a signature check, a diff tool), nor change
        # what is counted. Without --no-renames a move counts differently in a subfolder.
        changed, more_commits = git_names(
            folder, "-c", "log.showRoot=true", "-c", "log.date=default", "log", f"--since={since}",
            "--no-show-signature", "--no-ext-diff", "--no-renames", "--relative", "--name-only",
            "--format=", "-z", "--ignore-submodules=all", "-O/dev/null",
        )  # fmt: skip
    commits = Counter(changed)
    code = [
        name for name in dict.fromkeys(names) if name.lower().endswith(CODE_SUFFIXES)
    ]
    name = f"{top.name}/{inner}" if inner else top.name
    found = CodeMap(
        name,
        since,
        cut=more_files or more_commits or len(code) > MAX_FILES,
        folder=inner,
    )
    end = time.monotonic() + _MAX_SECONDS
    for path, text in read_texts(folder, code[:MAX_FILES], end):
        if text is None:
            found.cut = True
            break
        value, estimated = complexity(text, path)
        lines = text.count("\n") + (not text.endswith("\n"))
        found.files.append(FileFacts(path, lines, commits[path], value, estimated))
    return found


def read_texts(
    folder: Path, paths: list[str], end: float
) -> Iterator[tuple[str, str | None]]:
    """The text files among the paths that lie in the folder. A last one without a text says that
    the time was over before all were read."""
    root = folder.resolve()
    inside: dict[Path, bool] = {}
    for path in paths:
        if time.monotonic() > end:
            yield path, None
            return
        try:
            parent = (root / path).parent
            if parent not in inside:
                # A folder can be a link, and a crafted index can name any path.
                inside[parent] = ".." not in Path(
                    path
                ).parts and parent.resolve().is_relative_to(root)
            data = (
                read_regular(root / path, _MAX_FILE_BYTES + 1)
                if inside[parent]
                else None
            )
        except (OSError, ValueError, RuntimeError):
            continue  # deleted but not committed yet, a link, or not readable
        if not data or b"\0" in data or len(data) > _MAX_FILE_BYTES:
            continue
        yield path, data.decode("utf-8", "replace").removeprefix("\ufeff")


def complexity(text: str, name: str) -> tuple[int, bool]:
    """1 + the decisions in the most complex function, and if that is an estimate."""
    tree = parse(text) if name.lower().endswith(".py") else None
    if tree is not None:
        return python_complexity(tree), False
    return _estimate(text), True


def python_complexity(tree: ast.AST) -> int:
    """A function inside another one counts for both."""
    most = 1
    # (node, decisions of each function around it); a list, because the nesting can be deep
    counts: list[int] = []
    stack: list[tuple[ast.AST, tuple[int, ...]]] = [(tree, ())]
    while stack:
        node, around = stack.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            around = (*around[-20:], len(counts))
            counts.append(1)
        elif isinstance(node, _BRANCHES):
            for at in around:
                counts[at] += 1
        stack.extend((child, around) for child in ast.iter_child_nodes(node))
    return max(most, *counts) if counts else most


def _estimate(text: str) -> int:
    """The decisions between two lines that start at the left edge with a word: about a function
    in most languages, and a whole class in some."""
    most = here = 0
    for line in _NOT_CODE.sub("", text).split("\n"):
        if line[:1].isalpha():
            here = 0
        here += len(_DECISIONS.findall(line))
        most = max(most, here)
    return 1 + most


def table(found: CodeMap, limit: int) -> list[str]:
    """The files to look at first, 80 columns wide."""
    files = found.files
    if not files:
        return ["no code files here"]
    rows = sorted(files, key=lambda file: (-file.heat, -file.complexity, file.path))[
        :limit
    ]
    commits = max(1, *(file.commits for file in rows))
    most = max(1, *(file.complexity for file in rows))
    total = sum(file.lines for file in files)
    lines = [
        f"{len(files):,} files, {total:,} lines; commits since: {plain(found.since)}",
        "",
        f"{'FILE':36} {'COMMITS':15} {'COMPLEXITY':17} {'LINES':>8}",
    ]
    for file in rows:
        name = fit(plain(file.path), 36, keep_end=True)
        mark = "~" if file.estimated else " "
        lines.append(
            f"{name}{' ' * (36 - cells(name))} {_bar(file.commits, commits):10}{file.commits:>5} "
            f"{_bar(file.complexity, most):10}{mark}{file.complexity:>6} {file.lines:>8}"
        )
    if not any(file.commits for file in files):
        lines += ["", "(no commits since then)"]  # also what a mistyped date looks like
    if any(file.estimated for file in rows):
        lines += ["", "~ estimated from keywords, not parsed"]
    if found.cut:
        lines += ["", "(there is more than this; name a folder, or a later --since)"]
    return lines


def cells(text: str) -> int:
    """The columns a text takes in a terminal: two for a wide character, none for an accent."""
    return sum(
        0
        if unicodedata.combining(letter)
        else 1 + (unicodedata.east_asian_width(letter) in "WF")
        for letter in text
    )


def fit(text: str, most: int, *, keep_end: bool = False) -> str:
    """The text in at most that many columns, with … where it was cut."""
    if cells(text) <= most:
        return text
    kept, room = [], most - 1
    for letter in reversed(text) if keep_end else text:
        room -= cells(letter)
        if room < 0:
            break
        kept.append(letter)
    return "…" + "".join(reversed(kept)) if keep_end else "".join(kept) + "…"


def _bar(value: int, most: int) -> str:
    return "█" * round(value / most * 10)


@click.command("map", context_settings={"help_option_names": ["-h", "--help"]})
@click.argument(
    "folder", type=click.Path(path_type=Path), default=".", metavar="[PATH]"
)
@click.option(
    "--since",
    default=_DEFAULT_SINCE,
    show_default=True,
    help="Count commits from this date on.",
)
@click.option(
    "--limit",
    type=click.IntRange(1, 1000),
    default=20,
    show_default=True,
    help="Rows in the table.",
)
@click.option(
    "--json", "as_json", is_flag=True, help="Print every file as JSON instead."
)
@click.option(
    "--svg",
    type=click.Path(dir_okay=False, writable=True, path_type=Path),
    help="Draw the code as a city into this file.",
)
@click.option(
    "--change",
    help="With a file or --folders: mark what changed (changes, branch, or pr:NUMBER).",
)
@click.option(
    "--folders",
    is_flag=True,
    help="Show which folders use which, and what goes against the others.",
)
@click.option(
    "--improve",
    is_flag=True,
    help="Show what is hard to change: functions, files, and uses between folders.",
)
def map_command(
    folder: Path,
    since: str,
    limit: int,
    as_json: bool,
    svg: Path | None,
    change: str | None,
    folders: bool,
    improve: bool,
) -> None:
    """Show where the code in a folder is large, complex and changed often.

    For a Python file: its functions, and how many places in the project use each one.
    With --folders: which folders use which. With --change too: which of those uses are new.
    With --improve: complicated functions, large files, and uses that go against the others.

    With --svg every file is a block: its ground is the lines, its height the commits, and its
    color the complexity.
    """
    if improve and (folders or svg is not None or change is not None):
        raise click.ClickException("--improve goes with --since, --limit and --json only")
    if not os.path.isdir(folder):  # unlike Path.is_dir it never raises
        from cli.code_inside import show

        if improve:
            raise click.ClickException("--improve needs a folder")
        if folders:
            raise click.ClickException("--folders needs a folder")
        if svg is not None:
            raise click.ClickException("--svg draws a folder, not a file")
        try:
            return show(folder, change, limit, as_json)
        except DiffError as exc:
            raise click.ClickException(str(exc)) from exc
        except (OSError, RuntimeError) as exc:  # a long name, no access, a link to itself
            raise click.ClickException(f"cannot read this path: {getattr(exc, 'strerror', None) or exc}") from exc  # fmt: skip
    if improve:
        from cli.code_advice import show as show_advice

        try:
            return show_advice(folder, since, limit, as_json)
        except DiffError as exc:
            raise click.ClickException(str(exc)) from exc
    if folders:
        from cli.code_folders import show as show_folders

        if svg is not None:
            raise click.ClickException("--svg draws files, not --folders")
        given = click.get_current_context().get_parameter_source("since")
        if given is not None and given.name != "DEFAULT":
            raise click.ClickException("--since counts commits, which --folders does not")
        try:
            return show_folders(folder, change, limit, as_json)
        except DiffError as exc:
            raise click.ClickException(str(exc)) from exc
    if change is not None:
        raise click.ClickException("--change needs a file or --folders")
    try:
        found = read_map(folder.resolve(), since)
    except DiffError as exc:
        raise click.ClickException(str(exc)) from exc
    if svg is not None:
        from cli.code_city import draw

        if not found.files:
            raise click.ClickException("no code files here")
        if svg.is_symlink():
            raise click.ClickException(f"{plain(str(svg))} is a link; name a file")
        try:
            svg.write_text(draw(found), encoding="utf-8")
        except OSError as exc:
            raise click.ClickException(
                f"cannot write {plain(str(svg))}: {exc.strerror}"
            ) from exc
        click.echo(f"wrote {plain(str(svg))}", err=as_json)
    if as_json:
        click.echo(json.dumps(asdict(found)))
    elif svg is None:
        for line in table(found, limit):
            click.echo(line)
