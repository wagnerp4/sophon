"""Where work on the code pays off: what is hard to change and changes often.

`sophon-cli map FOLDER --improve` and the Map view of the app share this module. It names functions
that are complicated, files that are large, and uses between folders that go against the others. All
of it is counted, no model is asked, and whether something needs work is for the reader to judge.
"""

from __future__ import annotations

import json
import time
from collections import Counter
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import click

from cli.change_impact import Code, is_test, lines_of
from cli.code_folders import Arrow, arrow_of, masked
from cli.code_inside import parts_of
from cli.code_links import Links
from cli.code_map import CodeMap, read_map, read_texts
from cli.folder_links import HERE, MAX_UNITS, arrows_of, order
from cli.host.event_log import redact_text
from cli.review import plain
from integrations.git_diff import checkout_top

COMPLEX = 16  # decisions in one function; people lose track of more
LARGE = 1000  # lines of one file
_PER_FILE = 3  # functions named of one file, so that it does not fill the list
_MOST = 200  # of each kind
_MAX_SECONDS = 50.0  # others wait for up to 60


@dataclass(frozen=True)
class Hard:
    """Code with many decisions, or a large file."""

    path: str  # from the top of the checkout
    name: str  # "" for a file and for what it holds outside functions
    kind: str  # "function", "class" or "rest" as in cli.code_inside, or "file"
    line: int
    lines: int
    complexity: int
    commits: int  # that changed the file
    more: int = 0  # other complicated functions of the file that are not named


@dataclass
class Advice:
    """What stands first in each list is worth a look first."""

    functions: list[Hard] = field(default_factory=list)
    files: list[Hard] = field(default_factory=list)
    uses: list[Arrow] = field(default_factory=list)  # against the way of the others
    unplaced: list[str] = field(default_factory=list)  # files that cannot be parsed
    cut: bool = False  # there is more than was read or is listed


def advise(folder: Path, since: str | None = None, code: Code | None = None) -> Advice:
    """What to improve in a folder, without its tests. Raises DiffError."""
    end = time.monotonic() + _MAX_SECONDS
    found = Advice()
    read = read_map(folder) if since is None else read_map(folder, since)
    found.cut = read.cut
    _look_at_files(found, folder, read, end)
    _look_at_uses(found, checkout_top(folder), read.folder, code or Code(), end)
    for listed in (found.functions, found.files, found.uses, found.unplaced):
        found.cut |= len(listed) > _MOST
        del listed[_MOST:]
    return found


def _look_at_files(found: Advice, folder: Path, read: CodeMap, end: float) -> None:
    start = f"{read.folder}/" if read.folder else ""
    own = {file.path: file for file in read.files if not is_test(start + file.path)}
    found.files = [
        Hard(
            start + file.path, "", "file", 1, file.lines, file.complexity, file.commits
        )
        for file in own.values()
        if file.lines >= LARGE
    ]
    found.files.sort(key=lambda at: (-at.commits * at.lines**0.5, -at.lines, at.path))
    # A function is never more complicated than what the map says about its file.
    python = [path for path, file in own.items() if path.lower().endswith(".py") and file.complexity >= COMPLEX]  # fmt: skip
    for path, text in read_texts(folder, python, end):
        if text is None:
            found.cut = True
            break
        parts = parts_of(
            "\n".join(lines_of(text))
        )  # the lines as look_inside() counts them
        if parts is None:
            found.unplaced.append(start + path)
            continue
        hard = [part for part, _ in parts.values() if part.complexity >= COMPLEX]  # fmt: skip
        hard.sort(key=lambda part: (-part.complexity, part.line))
        more = max(0, len(hard) - _PER_FILE)
        found.functions += [
            Hard(start + path, part.name, part.kind, part.line, part.lines, part.complexity, own[path].commits, more)
            for part in hard[:_PER_FILE]
        ]  # fmt: skip
    found.functions.sort(key=lambda at: (-at.commits * at.complexity**0.5, -at.complexity, at.path, at.line))  # fmt: skip


def _look_at_uses(found: Advice, top: Path, inner: str, code: Code, end: float) -> None:
    """The uses against the others, everywhere in the folder. One with few places is the easiest to
    turn around, so it comes first. Files beside the folders they use and serve are left out: a
    package often holds its shared types and what puts its parts together."""
    files, _, cut = code.read(top, end, ())
    links = Links(files, (), end)
    start = f"{inner}/" if inner else ""
    for folder, arrows in arrows_of(links).items():
        if not f"{folder}/".startswith(start):
            continue
        names = sorted({name for pair in arrows for name in pair})
        if len(names) > MAX_UNITS:
            found.cut = True
            continue
        against, _ = order(names, arrows)
        found.uses += [arrow_of(folder, pair, arrows[pair], True, False) for pair in against if HERE not in pair]  # fmt: skip
    found.uses.sort(key=lambda at: (at.count, at.folder, at.user, at.used))
    found.cut |= cut or links.cut
    unread = [
        path for path in code.unread if path.startswith(start) and not is_test(path)
    ]
    found.unplaced = list(dict.fromkeys([*found.unplaced, *unread]))


def as_data(found: Advice) -> dict[str, Any]:
    """The findings as JSON, with secrets masked."""
    return masked(asdict(found))


def _count(value: int, word: str) -> str:
    return f"{value:,} {word}{'' if value == 1 else 's'}"


def as_lines(found: Advice, limit: int) -> list[str]:
    """The findings with their reasons."""

    def shown(text: str) -> str:
        return plain(redact_text(text))

    out: list[str] = []

    def section(title: str, rows: list[list[str]]) -> None:
        if not rows:
            return
        out.extend([*([""] if out else []), title])
        for row in rows[:limit]:
            out.extend(row)
        if len(rows) > limit:
            out.append(f"  ... and {len(rows) - limit} more")

    hidden = Counter({at.path: at.more for at in found.functions})
    last = {at.path: at for at in found.functions}
    section("COMPLICATED FUNCTIONS, in files that change often first:", [
        [
            f"  {shown(at.name) or '(outside functions)'}{' (class)' if at.kind == 'class' else ''}: complexity {at.complexity}, {_count(at.lines, 'line')}, {_count(at.commits, 'commit')} to its file",
            f"    {shown(at.path)}:{at.line}"
            + (f", and {hidden[at.path]} more like it in this file" if hidden[at.path] and last[at.path] is at else ""),
        ]
        for at in found.functions
    ])  # fmt: skip
    section("LARGE FILES, those that change often first:", [
        [f"  {shown(at.path)}: {_count(at.lines, 'line')}, {_count(at.commits, 'commit')}"] for at in found.files
    ])  # fmt: skip
    section("USES AGAINST THE WAY OF THE OTHERS, those with few places first:", [_use(at, shown) for at in found.uses])  # fmt: skip
    if not out:
        out.append("nothing stands out here")
    hard = [*found.functions, *found.files]
    if hard and not any(at.commits for at in hard):
        out += [
            "",
            "(no commits to these files since then)",
        ]  # also what a mistyped date looks like
    if found.unplaced:
        names = ", ".join(map(shown, found.unplaced[:5])) + (
            f" and {len(found.unplaced) - 5} more" if len(found.unplaced) > 5 else ""
        )
        out += ["", f"not parsed, so something can be missing: {names}"]
    out += ["", "These are counts, not mistakes. Tests are left out; functions and uses are Python only."]  # fmt: skip
    if found.cut:
        out.append("(there is more than was read or is shown)")
    return out


def _use(arrow: Arrow, shown: Any) -> list[str]:
    where = f" in {shown(arrow.folder)}" if arrow.folder else ""
    user, who, used, what = map(shown, arrow.places[0])
    return [
        f"  {shown(arrow.user)} -> {shown(arrow.used)}{where}, {_count(arrow.count, 'use')}",
        f"    {user}: {who or 'the file'} uses {what} of {used}",
    ]


def show(folder: Path, since: str, limit: int, as_json: bool) -> None:
    """`sophon-cli map FOLDER --improve`. Raises DiffError."""
    found = advise(folder.resolve(), since)
    if as_json:
        click.echo(json.dumps(as_data(found)))
        return
    for line in as_lines(found, limit):
        click.echo(line)
