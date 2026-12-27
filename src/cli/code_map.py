"""The numbers of a codebase, file by file: lines, how often it changes and how complex it is.

`sophon-cli map` shows them as a table, as JSON, or as a picture (cli.code_city). Files that are
large, complex and changed often are where bugs tend to hide.
"""

from __future__ import annotations

import ast
import json
import re
import warnings
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path

import click

from cli.review import CODE_SUFFIXES, plain
from integrations.git_diff import DiffError, checkout_top, git_names, read_regular

MAX_FILES = 20_000
_MAX_FILE_BYTES = 2_000_000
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


def read_map(folder: Path, since: str = _DEFAULT_SINCE) -> CodeMap:
    """The code files in folder that git knows or does not ignore. Raises DiffError."""
    top = checkout_top(folder)
    name = "/".join([top.name, *folder.resolve().relative_to(top.resolve()).parts])
    names, more_files = git_names(
        folder, "ls-files", "-z", "--cached", "--others", "--exclude-standard"
    )
    # A signature check or a diff program from the repo's settings must not run.
    changed, more_commits = git_names(
        folder, "log", f"--since={since}", "--no-show-signature", "--no-ext-diff", "--relative",
        "--name-only", "--format=", "-z", "--ignore-submodules=all",
    ) if _has_commits(folder) else ([], False)  # fmt: skip
    commits = Counter(changed)
    code = [
        name for name in dict.fromkeys(names) if name.lower().endswith(CODE_SUFFIXES)
    ]
    found = CodeMap(
        name, since, cut=more_files or more_commits or len(code) > MAX_FILES
    )
    for path in code[:MAX_FILES]:
        try:
            data = read_regular(folder / path, _MAX_FILE_BYTES + 1)
        except (OSError, ValueError):
            continue  # deleted but not committed yet, a link, or not readable
        if not data or b"\0" in data or len(data) > _MAX_FILE_BYTES:
            continue
        text = data.decode("utf-8", "replace")
        value, estimated = complexity(text, path)
        lines = text.count("\n") + (not text.endswith("\n"))
        found.files.append(FileFacts(path, lines, commits[path], value, estimated))
    return found


def _has_commits(folder: Path) -> bool:
    return bool(git_names(folder, "rev-list", "-z", "--max-count=1", "--all")[0])


def complexity(text: str, name: str) -> tuple[int, bool]:
    """1 + the decisions in the most complex function, and if that is an estimate."""
    if name.lower().endswith(".py"):
        try:
            with warnings.catch_warnings():
                warnings.simplefilter(
                    "ignore"
                )  # about the code that is read, not about Sophon
                tree = ast.parse(text)
            return _python_complexity(tree), False
        except (SyntaxError, ValueError, RecursionError, MemoryError):
            pass  # another Python version, or broken: count words instead
    return _estimate(text), True


def _python_complexity(tree: ast.Module) -> int:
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
        name = plain(file.path)
        name = name if len(name) <= 36 else "…" + name[-35:]
        mark = "~" if file.estimated else " "
        lines.append(
            f"{name:36} {_bar(file.commits, commits):10}{file.commits:>5} "
            f"{_bar(file.complexity, most):10}{mark}{file.complexity:>6} {file.lines:>8}"
        )
    if not any(file.commits for file in files):
        lines += ["", "(no commits since then)"]  # also what a mistyped date looks like
    if any(file.estimated for file in rows):
        lines += ["", "~ estimated from keywords; only Python is parsed"]
    if found.cut:
        lines += ["", "(there is more than this; name a folder, or a later --since)"]
    return lines


def _bar(value: int, most: int) -> str:
    return "█" * round(value / most * 10)


@click.command("map", context_settings={"help_option_names": ["-h", "--help"]})
@click.argument(
    "folder", type=click.Path(exists=True, file_okay=False, path_type=Path), default="."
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
def map_command(
    folder: Path, since: str, limit: int, as_json: bool, svg: Path | None
) -> None:
    """Show where the code in FOLDER is large, complex and changed often.

    With --svg every file is a block: its ground is the lines, its height the commits, and its
    color the complexity.
    """
    try:
        found = read_map(folder.resolve(), since)
    except DiffError as exc:
        raise click.ClickException(str(exc)) from exc
    if svg is not None:
        from cli.code_city import draw

        if not found.files:
            raise click.ClickException("no code files here")
        try:
            svg.write_text(draw(found), encoding="utf-8")
        except OSError as exc:
            raise click.ClickException(f"cannot write {svg}: {exc.strerror}") from exc
        click.echo(f"wrote {plain(str(svg))}", err=as_json)
    if as_json:
        click.echo(json.dumps(asdict(found)))
    elif svg is None:
        for line in table(found, limit):
            click.echo(line)
