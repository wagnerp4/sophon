"""One Python file from the inside: its functions, what uses them and what a change does to them.

`sophon-cli map FILE` and the Map view of the app share this module. The code is only parsed. With a
change, the file and the project are shown as they are after it; no checkout is needed.
"""

from __future__ import annotations

import ast
import json
import os
import time
from collections import defaultdict
from collections.abc import Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import click

from cli.change_impact import (
    Code,
    Impact,
    Sides,
    is_test,
    lay_over,
    lines_of,
    reached_by_tests,
    sides_of,
)
from cli.code_links import Links, Symbol
from cli.code_map import cells, fit, python_complexity
from cli.code_scan import FUNCTIONS, FileCode, Span, parse, scan, span_of, statements
from cli.host.event_log import redact_text
from cli.review import parse_source, plain, read
from integrations.git_diff import Diff, DiffError, checkout_top, git

MAX_PARTS = 1000
_MAX_LINKS = 5000
_MAX_USERS = 20  # listed for one part
_MAX_SPECIAL = 200  # methods like __init__ that each list all users of their class
_MAX_SECONDS = 50.0  # others wait for up to 60
REST = ""  # the name of the part for what stands outside functions and classes


@dataclass
class Part:
    """A function, or what a class or the file has outside its functions."""

    name: str
    kind: str  # "function", "class" or "rest"
    line: int  # the first one, from 1 on
    lines: int
    complexity: int = 1
    users: int = 0  # functions and files that use it, without the tests
    tests: int = 0  # the same in tests
    tested: bool | None = None  # if a test leads to it; None: not all code was read
    change: str = ""  # "new" or "changed"
    used_by: list[tuple[str, str, bool]] = field(
        default_factory=list
    )  # file, who, sure


@dataclass
class Inside:
    """links: which part uses which, as places in parts, and if that is sure."""

    path: str
    lines: int
    parts: list[Part] = field(default_factory=list)
    links: list[tuple[int, int, bool]] = field(default_factory=list)
    removed: list[str] = field(
        default_factory=list
    )  # functions that the change removes
    cut: bool = False  # there is more than was read or is listed
    fits: bool = True  # False: the code here differs too much from the change
    unplaced: list[str] = field(
        default_factory=list
    )  # other files for which that is so


def look_inside(root: Path, path: str, diff: Diff | None = None, code: Code | None = None) -> Inside:  # fmt: skip
    """The parts of a file that git knows or does not ignore. path starts at the top of the
    checkout, and can be the old name of a file that the change moves. Raises DiffError."""
    end = time.monotonic() + _MAX_SECONDS
    diff = diff or Diff([], False)
    moved = [at for at in diff.files if at.status == "renamed" and at.old_path == path]
    file = next(
        # A link that becomes a file counts as deleted and added.
        iter(sorted((at for at in diff.files if at.path == path), key=lambda at: at.status == "deleted")),
        *moved[:1] or [None],
    )  # fmt: skip
    if file is not None:
        path = file.path
    if not path.lower().endswith(".py"):
        raise DiffError("only Python files can be opened so far")
    changed = {name for at in diff.files for name in (at.path, at.old_path)} | {path}
    code = code or Code()
    files, texts, cut = code.read(checkout_top(root), end, changed)
    if file is not None:
        if file.status == "deleted":
            raise DiffError("the change deletes this file")
        sides = sides_of(file, texts)
        here = path in texts or (bool(moved) or file.status == "renamed") and file.old_path in texts  # fmt: skip
        if (
            sides is not None
            and not here
            and not (sides.fits and (file.hunks or file.status == "added"))
        ):
            if file.hunks:
                raise DiffError("this file is not here, so only a part of it is known")
            raise DiffError("this file is empty, too large, not text or not here")
        if file.status == "added" and not here and not file.hunks:
            raise DiffError("this file is empty, too large or not text")
    else:
        text = texts.get(path)
        sides = None if text is None else Sides(lines_of(text), lines_of(text), True, {})
    if sides is None:
        reason = "too long to look inside" if path in texts else "empty, not in this project, or it cannot be read"  # fmt: skip
        raise DiffError(f"this file is {reason}")
    before, after, fits, _ = sides
    text = "\n".join(after)
    after_parts, own = parts_of(text), scan(text)
    if after_parts is None or own is None:
        raise DiffError("this file cannot be parsed as Python")
    laid = Impact(cut=cut or diff.cut)
    lay_over(diff, files, texts, laid, end)
    files[path] = own  # also when the side before the change cannot be parsed
    found = Inside(path, len(after) - (after[-1:] == [""]), fits=fits)
    found.parts = [part for part, _ in after_parts.values()]
    if file is not None:
        before_parts = parts_of("\n".join(before))
        known = {line.rstrip() for line in before}
        for name, (part, spans) in after_parts.items():
            if before_parts is None:
                # It was not Python before, so its lines have to do.
                part.change = "" if known.issuperset(_text(after, spans)) else "changed"
            elif name not in before_parts:
                part.change = "new"
            elif _text(after, spans) != _text(before, before_parts[name][1]):
                part.change = "changed"
        found.removed = [name for name in before_parts or () if name and name not in after_parts]  # fmt: skip
    links = Links(files, (), end)
    _connect(found, files, links)
    found.cut |= laid.cut or links.cut
    unplaced = dict.fromkeys([*laid.unplaced, *code.unread_tests()])
    found.unplaced = [name for name in unplaced if name != path]
    if not found.cut and not found.unplaced:  # else a test could be in what is missing
        _find_tested(found, files, links)
    _shorten(found)
    return found


def _find_tested(found: Inside, files: dict[str, FileCode], links: Links) -> None:
    reached = reached_by_tests(files, links)
    names = _names_of(found, files)
    tested = {
        part.name
        for at, part in enumerate(found.parts)
        if any((found.path, name) in reached for name in names[at])
    }
    # Whoever uses a method runs what its class says too, and all of it needs the rest of the file.
    # An import alone runs that as well, so for the rest only a yes is certain.
    tested |= {name.split(".")[0] for name in tested}
    for part in found.parts:
        part.tested = part.name in tested
        if part.kind == "rest":
            part.tested = bool(tested) or None


def parts_of(text: str) -> dict[str, tuple[Part, list[Span]]] | None:
    """The parts by name, each with its lines. None: the text cannot be parsed."""
    if (tree := parse(text)) is None:
        return None
    total = text.count("\n") + (not text.endswith("\n"))
    found: dict[str, tuple[Part, list[Span]]] = {}
    outer: list[Span] = []

    def add(name: str, kind: str, spans: list[Span], complexity: int = 1) -> None:
        lines = sum(last - first + 1 for first, last in spans)
        if not lines:
            return
        if (
            name in found
        ):  # defined twice: for each system, or a property and its setter
            part, known = found[name]
            part.lines += lines
            part.complexity = max(part.complexity, complexity)
            known += spans
        else:
            found[name] = Part(name, kind, spans[0][0], lines, complexity), spans

    def inner(nodes: Iterable[ast.stmt]) -> int:
        """The complexity of functions that have no part of their own, such as in an inner class."""
        single = [at for at in nodes if not isinstance(at, (*FUNCTIONS, ast.If, ast.Try, ast.TryStar, ast.With))]  # fmt: skip
        return max([python_complexity(at) for at in single], default=1)

    for node in statements(tree.body):
        if isinstance(node, FUNCTIONS):
            outer.append(span_of(node))
            add(node.name, "function", [span_of(node)], python_complexity(node))
        elif isinstance(node, ast.ClassDef):
            outer.append(span_of(node))
            methods = [at for at in statements(node.body) if isinstance(at, FUNCTIONS)]
            spans = _without(span_of(node), map(span_of, methods))
            add(node.name, "class", spans, inner(statements(node.body)))
            for method in methods:
                name = f"{node.name}.{method.name}"
                add(name, "function", [span_of(method)], python_complexity(method))
    rest = [at for at in statements(tree.body) if not isinstance(at, ast.ClassDef)]
    add(REST, "rest", _without((1, total), outer) if text else [], inner(rest))
    return found


def _without(span: Span, inner: Iterable[Span]) -> list[Span]:
    """What is left of the lines when the inner ones are taken out."""
    left, start = [], span[0]
    for first, last in sorted(inner):
        if first > start:
            left.append((start, first - 1))
        start = max(start, last + 1)
    return [*left, (start, span[1])] if start <= span[1] else left


def _text(lines: list[str], spans: list[Span]) -> list[str]:
    """Empty lines do not count: they say nothing about the code."""
    return [
        line.rstrip()
        for first, last in spans
        for line in lines[first - 1 : last]
        if line.strip()
    ]


def _names_of(found: Inside, files: dict[str, FileCode]) -> dict[int, list[str]]:
    """The names that belong to each part. A constant belongs to the rest of the file."""
    place = {part.name: at for at, part in enumerate(found.parts)}
    names: dict[int, list[str]] = defaultdict(list)
    for name in (REST, *files[found.path].definitions):
        at = place.get(name, place.get(REST))
        if at is not None:
            names[at].append(name)
    return names


def _connect(found: Inside, files: dict[str, FileCode], links: Links) -> None:
    """Who uses each part, in this file and in others."""
    names = _names_of(found, files)
    part_of = {name: at for at, own in names.items() for name in own}
    special = 0
    inner: dict[tuple[int, int], bool] = {}
    for at, part in enumerate(found.parts):
        users: dict[Symbol, bool] = {}
        for name in names[at]:
            if links.late():
                return
            if "." in name and name.endswith("__"):
                special += 1
                if special > _MAX_SPECIAL:
                    found.cut = True
                    continue
            for (path, who), sure in links.users_of((found.path, name)).items():
                # What gives a value a name runs with the file, so that is one user.
                user = path, "" if who in files[path].values else who
                users[user] = users.get(user, False) or sure
        for (path, who), sure in users.items():
            if path == found.path:
                start = part_of.get(who)
                if start is None or start == at:
                    continue
                inner[start, at] = inner.get((start, at), False) or sure
            if is_test(path):
                part.tests += 1
            else:
                part.users += 1
            part.used_by.append((path, who, sure))
        part.used_by.sort(key=lambda use: (is_test(use[0]), not use[2], use[0] != found.path, use))  # fmt: skip
        del part.used_by[_MAX_USERS:]
    found.links = [(start, to, sure) for (start, to), sure in sorted(inner.items())]


def _shorten(found: Inside) -> None:
    """Keeps the largest parts and those that changed, in the order of the file."""
    order = sorted(range(len(found.parts)), key=lambda at: (not found.parts[at].change, -found.parts[at].lines))  # fmt: skip
    kept = sorted(order[:MAX_PARTS], key=lambda at: (found.parts[at].line, at))
    new = {at: place for place, at in enumerate(kept)}
    links = [(new[start], new[to], sure) for start, to, sure in found.links if start in new and to in new]  # fmt: skip
    found.cut |= len(kept) < len(found.parts) or len(links) > _MAX_LINKS
    found.cut |= max(len(found.removed), len(found.unplaced)) > MAX_PARTS
    found.parts = [found.parts[at] for at in kept]
    found.links = links[:_MAX_LINKS]
    del found.removed[MAX_PARTS:], found.unplaced[MAX_PARTS:]


def as_data(found: Inside) -> dict[str, Any]:
    """The file as JSON, with secrets masked."""
    data = asdict(found)
    data["path"] = redact_text(found.path)
    for key in ("removed", "unplaced"):
        data[key] = [redact_text(name) for name in data[key]]
    for part in data["parts"]:
        part["name"] = redact_text(part["name"])
        part["used_by"] = [
            [redact_text(path), redact_text(who), sure]
            for path, who, sure in part["used_by"]
        ]
    return data


def as_lines(found: Inside, limit: int) -> list[str]:
    """The parts that most depends on first, 80 columns wide."""
    rows = sorted(found.parts, key=lambda part: (not part.change, -part.users, -part.complexity, part.line))  # fmt: skip
    count = len(found.parts)
    out = [
        f"{plain(redact_text(found.path))}: {found.lines:,} line{'' if found.lines == 1 else 's'}, {count:,} part{'' if count == 1 else 's'}",
        "",
        f"{'FUNCTION':38} {'LINE':>6} {'LINES':>6} {'COMPLEX':>8} {'USERS':>6} {'TESTS':>6}",
    ]
    for part in rows[:limit]:
        name = plain(redact_text(part.name)) or "(outside functions)"
        name = f"{name} (class)" if part.kind == "class" else name
        name = fit(f"{'*' if part.change else ' '} {name}", 38)
        tests = "none" if part.tested is False else f"{part.tests}"
        out.append(
            f"{name}{' ' * (38 - cells(name))} {part.line:>6} {part.lines:>6} "
            f"{part.complexity:>8} {part.users:>6} {tests:>6}"
        )
    if count > limit:
        out.append(f"... and {count - limit} more")
    if any(part.change for part in found.parts):
        out += ["", "* new or changed"]
    if found.removed:
        out += ["", "removed: " + plain(redact_text(", ".join(found.removed[:limit])))]
    if any(part.tested is False for part in found.parts):
        out += ["", "none: no test leads to it, as far as the code shows"]
    if not found.fits:
        out += [
            "",
            "(the code here differs too much from the change to show all of it)",
        ]
    if found.unplaced:
        names = plain(redact_text(", ".join(found.unplaced[:5])))
        out += ["", f"not followed fully, so uses can be missing: {names}"]
    if found.cut:
        out += ["", "(there is more than was read)"]
    return out


def show(path: Path, change: str | None, limit: int, as_json: bool) -> None:
    """`sophon-cli map FILE`. Raises DiffError, OSError and RuntimeError."""
    if change is None and not os.path.lexists(path):
        raise DiffError(f"{plain(str(path))} does not exist")
    path = path.parent.resolve() / path.name
    folder = next(at for at in path.parents if os.path.isdir(at))
    checkout_top(folder)
    name = path.relative_to(folder).as_posix()
    # A path can be typed in another case than it has on disk. git knows the case of the folder.
    if os.path.lexists(path) and name not in (here := os.listdir(folder)):
        name = next((at for at in here if at.casefold() == name.casefold()), name)
    name = git(folder, "rev-parse", "--show-prefix").rstrip("\n") + name
    diff = None if change is None else read(folder, parse_source(change)).diff
    found = look_inside(folder, name, diff)
    if as_json:
        click.echo(json.dumps(as_data(found)))
        return
    for line in as_lines(found, limit):
        click.echo(line)
