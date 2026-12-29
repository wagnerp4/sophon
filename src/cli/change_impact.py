"""What a change can break: which functions it touches, and what uses them.

The files on disk can be from before or after the change, so a pull request needs no checkout: each
changed file is put together as it was and as it will be, and the two are compared. Who uses what is
looked up in the code after the change. Only Python is followed. Finding nothing does not mean that nothing breaks.
"""

from __future__ import annotations

import builtins
import copy
import re
import time
from collections import defaultdict
from collections.abc import Collection
from dataclasses import dataclass, field, replace
from functools import cached_property
from pathlib import Path
from typing import Any, NamedTuple

from cli.code_links import Links, Symbol
from cli.code_scan import MAX_PARSED_CHARS, FileCode, Span, scan
from cli.host.event_log import redact_text
from integrations.git_diff import Diff, FileDiff, Hunk, checkout_top, git_names

MAX_USING_FILES = 500
_MAX_CALLS = 20  # for one file
_MAX_SPOTS = 200  # where a part of the change could belong
_MAX_FILES = 20_000
_MAX_SECONDS = 50.0  # others wait for up to 60
_QUOTED = re.compile(r"""(?<=['"])\w+(?=['"])""")
_TEST = re.compile(r"(^|[/_.-])(tests?|specs?)([/_.-]|$)", re.IGNORECASE)


class Sides(NamedTuple):
    """The lines of a file before and after the change."""

    before: list[str]
    after: list[str]
    fits: bool  # if every part of the change was found in the file here
    # Where each hunk that was found starts in the two, from 0 on.
    starts: dict[int, tuple[int, int]]


@dataclass
class Impact:
    """touched: symbol -> if the change removes it. uses: file -> (who, what, is it sure)."""

    touched: dict[Symbol, bool] = field(default_factory=dict)
    uses: dict[str, list[tuple[str, Symbol, bool]]] = field(default_factory=dict)
    far: list[str] = field(default_factory=list)  # files that use the using functions
    untested: list[Symbol] = field(default_factory=list)  # no test leads to them
    unplaced: list[str] = field(default_factory=list)  # the code here differs too much
    cut: bool = False  # there is more than was read or is listed
    # What was put together on the way: (path, status) of a changed file -> its lines, who uses
    # what after the change, and all that tests lead to (None: not all code was read).
    sides: dict[tuple[str, str], Sides] = field(default_factory=dict)
    links: Links | None = None
    reached: set[Symbol] | None = None


class Code:
    """The Python files of a project. Keeps what it parsed, because most files stay the same."""

    def __init__(self) -> None:
        self._parsed: dict[str, tuple[int, FileCode | None]] = {}
        self.unread: list[str] = []  # files of the last read() that cannot be parsed

    def read(self, top: Path, end: float, changed: Collection[str]) -> tuple[dict[str, FileCode], dict[str, str | None], bool]:  # fmt: skip
        """The code of each file, the text of the changed ones (None: too long), and if
        there is more."""
        from cli.code_map import read_texts

        names, cut = git_names(
            top, "ls-files", "-z", "--cached", "--others", "--exclude-standard"
        )
        python = [name for name in dict.fromkeys(names) if name.lower().endswith(".py")]
        parsed: dict[str, tuple[int, FileCode | None]] = {}
        texts: dict[str, str | None] = {}
        for path, text in read_texts(top, python[:_MAX_FILES], end):
            if text is None:
                cut = True
                break
            before = self._parsed.get(path)
            same = before is not None and before[0] == hash(text)
            parsed[path] = before if same else (hash(text), scan(text))
            if path in changed:
                texts[path] = text if len(text) <= MAX_PARSED_CHARS else None
        self._parsed = parsed
        self.unread = [path for path, (_, code) in parsed.items() if code is None]
        files = {path: code for path, (_, code) in parsed.items() if code is not None}
        return files, texts, cut or len(python) > _MAX_FILES

    def unread_tests(self) -> list[str]:
        """The tests that cannot be parsed. One of them could be what leads to a function."""
        return [path for path in self.unread if is_test_file(path)]


@dataclass
class _Change:
    """One file before and after the change, with the text of each definition."""

    old: str
    new: str
    before: FileCode
    after: FileCode
    was: dict[str, tuple[str, ...]]
    now: dict[str, tuple[str, ...]]

    def gone(self, modules: set[str]) -> set[Symbol]:
        """The names that others could use or import, and that are no longer there. modules: the
        files and folders of the project, without the ending."""
        before = {*self.before.definitions, *self.before.imports}
        if self.old == self.new:
            before -= {*self.after.definitions, *self.after.imports}
        # Of a class that is gone, the class is enough.
        return {
            (self.old, name)
            for name in before
            if "." not in name
            or (self.old == self.new and name.split(".")[0] in self.after.definitions)
            if name in self.before.definitions or not self._is_own_file(name, modules)
        }

    def _is_own_file(self, name: str, modules: set[str]) -> bool:
        """If a package only imported a file of its own, which others can still import from it."""
        folder, _, start = self.old.rpartition("/")
        words = folder.split("/") if folder else []
        if start != "__init__.py" or "/".join([*words, name]) not in modules:
            return False
        for dots, module, inner in self.before.imports[name]:
            inside = module.split(".") if module else []
            if dots:
                same = [*words[: len(words) - dots + 1], *inside] == words
            else:
                same = bool(inside) and words[-len(inside) :] == inside
            if inner != name or not same:
                return False
        return True

    @cached_property
    def quoted(self) -> frozenset[str]:
        """The words in quotes, when the file itself says what a missing name stands for."""
        texts = (
            {text for texts in self.now.values() for text in texts}
            if "__getattr__" in self.now
            else ()
        )
        return frozenset(word for text in texts for word in _QUOTED.findall(text))

    def written(self) -> set[Symbol]:
        return {(self.new, name) for name in self.after.definitions.keys() - self.before.definitions.keys()}  # fmt: skip


def impact(root: Path, diff: Diff, code: Code | None = None) -> Impact:
    """What the change touches in the project on disk, and what uses that. Raises DiffError."""
    end = time.monotonic() + _MAX_SECONDS
    changed = {name for file in diff.files for name in (file.path, file.old_path)}
    code = code or Code()
    files, texts, cut = code.read(checkout_top(root), end, changed)
    found = Impact(cut=cut or diff.cut)
    changes = lay_over(diff, files, texts, found, end)
    found.unplaced = [*dict.fromkeys([*found.unplaced, *code.unread_tests()])]
    modules = {path.removesuffix(".py") for path in files}
    modules |= {"/".join(path.split("/")[:at]) for path in files for at in range(1, path.count("/") + 1)}  # fmt: skip
    gone_from = [change.gone(modules) for change in changes]
    gone = set().union(*gone_from)
    links = found.links = Links(files, gone, end)
    importers = links.importers_of(gone)
    found.touched = _touched(changes, gone_from, links, {*links.users, *importers})
    # What the change itself writes is in the diff already, unless it uses what is gone.
    new_files = {file.path for file in diff.files if file.status == "added"}
    written = {symbol for change in changes for symbol in change.written()}
    written |= found.touched.keys()
    near: set[Symbol] = set()
    told: dict[Symbol, int] = {}
    uses: dict[str, list[tuple[str, Symbol, bool]]] = defaultdict(list)
    # The most telling first, because users of a class are given for a few of its methods only.
    for symbol, is_gone in sorted(found.touched.items(), key=lambda item: (not _makes_objects(item[0][1]), not item[1])):  # fmt: skip
        if links.late():
            break
        users = links.users_of(symbol, told)
        using = {path for path, _ in users}
        more = importers.get(symbol, {}).items() if is_gone else ()
        users.update({user: sure for user, sure in more if user[0] not in using})
        for (path, who), sure in users.items():
            if not is_gone and ((path, who) in written or path in new_files):
                continue
            uses[path].append((who, symbol, sure))
            if who and not is_test(path):
                near.add((path, who))
    for path in sorted(uses)[:MAX_USING_FILES]:
        found.uses[path] = sorted(
            uses[path],
            key=lambda use: (not found.touched[use[1]], not use[2], use[0], use[1]),
        )
    far: set[str] = set()
    told = {}
    for symbol in near:
        if links.late():
            break
        far.update(path for path, _ in links.users_of(symbol, told))
    far = {path for path in far if not is_test(path)}
    found.far = sorted(far - set(uses) - changed)[:MAX_USING_FILES]
    found.cut = found.cut or links.cut or len(uses) > MAX_USING_FILES
    # Else a test could be in what is missing.
    if not found.cut and not any(map(is_test_file, found.unplaced)):
        found.reached = reached_by_tests(files, links)
        found.untested = [
            symbol
            for symbol, gone in found.touched.items()
            if not (gone or symbol in found.reached or is_test(symbol[0]))
        ]
    return found


def lay_over(
    diff: Diff,
    files: dict[str, FileCode],
    texts: dict[str, str | None],
    found: Impact,
    end: float,
) -> list[_Change]:
    """Puts files and texts into the state after the change. Found says what did not fit."""
    changes: list[_Change] = []
    # New files last: one can take the name of a file that moves.
    for file in sorted(diff.files, key=lambda file: file.status == "added"):
        if time.monotonic() > end:
            found.cut = True
            break
        if (change := _lay_over(file, files, texts, found)) is not None:
            changes.append(change)
    return changes


def reached_by_tests(files: dict[str, FileCode], links: Links) -> set[Symbol]:
    return links.reached_from(
        (path, who)
        for path in files
        if is_test(path)
        for who in ("", *files[path].definitions)
    )


def python_part(diff: Diff) -> Diff:
    """A copy of what impact() needs, because masking the secrets of a diff changes it."""
    return Diff(
        [copy.deepcopy(file) for file in diff.files if is_python(file)], diff.cut
    )


def is_python(file: FileDiff) -> bool:
    return any(name.lower().endswith(".py") for name in (file.path, file.old_path))


def is_test(path: str) -> bool:
    return bool(_TEST.search(path))


def is_test_file(path: str) -> bool:
    """If pytest collects it by its name. Broken files that tests only read are named otherwise."""
    name = path.rpartition("/")[2]
    return name.startswith("test_") or name.endswith("_test.py")


def _lay_over(file: FileDiff, files: dict[str, FileCode], texts: dict[str, str | None], found: Impact) -> _Change | None:  # fmt: skip
    """Puts one file as it is after the change into files, and tells it from the one before."""
    if not is_python(file):
        return None
    old = _old_name(file)
    if (sides := sides_of(file, texts)) is None:
        found.unplaced.append(file.path)
        return None
    found.sides[file.path, file.status] = sides
    before, after, fits, _ = sides
    was, now = scan("\n".join(before)), scan("\n".join(after))
    if not fits or was is None or now is None:
        found.unplaced.append(file.path)
    if was is None or now is None or (not fits and not {file.path, old} & texts.keys()):
        return None
    files.pop(old, None)
    texts.pop(old, None)
    if file.status != "deleted":
        files[file.path], texts[file.path] = now, "\n".join(after)
    return _Change(old, file.path, was, now, _texts(was, before), _texts(now, after))


def _old_name(file: FileDiff) -> str:
    return file.old_path if file.status == "renamed" else file.path


def sides_of(file: FileDiff, texts: dict[str, str | None]) -> Sides | None:
    """The lines of a file before and after the change. None: the file is too long."""
    old = _old_name(file)
    here = file.path if file.path in texts else old
    lines: list[str] | None = None
    if here in texts:
        if (text := texts[here]) is None:
            return None
        lines = lines_of(text)
    sides = _both(file, lines)
    if file.status == "added":
        # The file here can be another one, which the change moves away.
        if lines and sides.fits:
            return sides._replace(before=[], after=lines)
        return _both(file, None)._replace(before=[], fits=True)
    return sides._replace(after=[]) if file.status == "deleted" else sides


def lines_of(text: str) -> list[str]:
    return [line.removesuffix("\r") for line in text.split("\n")]


def _touched(
    changes: list[_Change],
    gone_from: list[set[Symbol]],
    links: Links,
    used: set[Symbol],
) -> dict[Symbol, bool]:
    """The definitions that the change touches (True: it removes them), and what a file only
    passed on, when that is used."""
    touched: dict[Symbol, bool] = {}
    now = {
        (change.new, name): text
        for change in changes
        for name, text in change.now.items()
    }
    for change, gone in zip(changes, gone_from, strict=True):
        for name, text in change.was.items():
            if now.get((change.new, name), text) != text:
                touched[change.new, name] = False
        for symbol in sorted(gone):
            if links.late():
                return touched
            if (symbol[1] in change.was and change.old == change.new) or symbol in used:
                touched[symbol] = not _still_there(change, symbol[1], links)
        for name in change.was.keys() - change.after.definitions.keys():
            # It moved, and is passed on under the old name.
            if change.old == change.new and name in change.after.imports:
                touched[change.new, name] = False  # users can end here: another package
            if links.late():
                return touched
            top, dot, method = name.partition(".")
            for path, new in links.origins((change.old, top)):
                symbol = (path, new + dot + method)
                if symbol == (change.old, name) or not links.has(symbol):
                    continue
                if now.get(symbol, change.was[name]) != change.was[name]:
                    touched[symbol] = False
                touched.pop((change.old, name), None)
    return touched


def _makes_objects(name: str) -> bool:
    return name.endswith((".__init__", ".__new__"))


def _still_there(change: _Change, name: str, links: Links) -> bool:
    """If a name can still be used, though the file does not define or import it any more."""
    owner, _, method = name.rpartition(".")
    if owner:
        return (
            name in change.after.fields
            or (method in dir(object) and not _makes_objects(name))
            or f"{owner}.__getattr__" in change.after.definitions
            or links.may_inherit((change.new, owner), method)
        )
    if name not in change.was and hasattr(builtins, name):
        return True
    return name in change.quoted


def _texts(code: FileCode, lines: list[str]) -> dict[str, tuple[str, ...]]:
    """The text of each definition without empty lines. A class is without its methods."""
    in_method = bytearray(len(lines) + 2)
    for name, spans in code.definitions.items():
        for start, end in spans if "." in name else ():
            in_method[start : end + 1] = b"\1" * len(in_method[start : end + 1])
    known: dict[tuple[Span, bool], str] = {}  # many names can share a statement

    def text(span: Span, is_class: bool) -> str:
        if (span, is_class) not in known:
            known[span, is_class] = "\n".join(
                lines[at - 1].rstrip()
                for at in range(span[0], min(span[1], len(lines)) + 1)
                if lines[at - 1].strip() and not (is_class and in_method[at])
            )
        return known[span, is_class]

    return {
        name: tuple(text(span, name in code.classes) for span in spans)
        for name, spans in code.definitions.items()
    }


def _both(file: FileDiff, lines: list[str] | None) -> Sides:
    """The file put together as it was and as it will be."""
    hunks = _without_mark(file.hunks)
    if lines is None:  # it is not here, so there is only what the change shows
        whole = [line for hunk in hunks for line in hunk.lines]
        starts, passed = {}, [0, 0]
        for number, hunk in enumerate(hunks):
            starts[number] = (passed[0], passed[1])
            for line in hunk.lines:
                if line.kind in "-+":
                    passed[line.kind == "+"] += 1
        sides = [[line.text for line in whole if line.kind == kind] for kind in "-+"]
        # An empty file counts as not here. The change then shows all of the other side.
        all_shown = not all(sides) and len(whole) == len(sides[0] + sides[1])
        return Sides(sides[0], sides[1], all_shown, starts)
    spots: dict[str, list[int]] = defaultdict(list)
    for at, text in enumerate(lines):
        spots[text].append(at)
    placed = [(_place(hunk, lines, spots), number) for number, hunk in enumerate(hunks)]
    fits = all(place is not None for place, _ in placed)
    before, after, done, starts = [], [], 0, {}
    for place, number in sorted(((place, number) for place, number in placed if place), key=lambda item: item[0]):  # fmt: skip
        (at, count), hunk = place, hunks[number]
        if at < done:
            fits = False
            continue
        before += lines[done:at]
        after += lines[done:at]
        starts[number] = (len(before), len(after))
        before += [line.text for line in hunk.lines if line.kind != "+"]
        after += [line.text for line in hunk.lines if line.kind != "-"]
        done = at + count
    return Sides(before + lines[done:], after + lines[done:], fits, starts)


def _without_mark(hunks: list[Hunk]) -> list[Hunk]:
    """A file can start with a byte order mark. The text that is read from it has none."""
    return [
        replace(hunk, lines=[replace(line, text=line.text.removeprefix("\ufeff")) for line in hunk.lines])
        if any(line.text.startswith("\ufeff") for line in hunk.lines[:2])
        else hunk
        for hunk in hunks
    ]  # fmt: skip


def _start(hunk: Hunk, own: str) -> int:
    for line in hunk.lines:
        number = line.new if own == "+" else line.old
        if number is not None:
            return number
    return 1


def _place(
    hunk: Hunk, lines: list[str], spots: dict[str, list[int]]
) -> tuple[int, int] | None:
    """Where the file holds a hunk, as it is after the change or before it: the first line, from 0
    on, and how many. None: neither."""
    sides = {
        own: [line.text for line in hunk.lines if line.kind in (" ", own)]
        for own in "+-"
    }
    # The longer side first: it can hold the other one, never the other way round.
    order = sorted(sides.items(), key=lambda item: -len(item[1]))
    for own, side in order:
        at = max(0, _start(hunk, own) - 1)
        if side and lines[at : at + len(side)] == side:
            return at, len(side)
    for own, side in order:
        if len(side) < 3:
            continue  # so few lines stand in many places
        rare = min(range(len(side)), key=lambda at: len(spots.get(side[at], ())))
        found = [
            at - rare
            for at in spots.get(side[rare], ())[:_MAX_SPOTS]
            if at >= rare and lines[at - rare : at - rare + len(side)] == side
        ]
        if found and side[rare].strip():
            first = _start(hunk, own) - 1
            return min(found, key=lambda at: abs(at - first)), len(side)
    return None


def as_lines(found: Impact, listed: int = 40) -> list[str]:
    """The impact for the terminal."""
    out = [f"changed definitions that can have users: {len(found.touched)}"]
    for title, tests in (("uses what changed", False), ("tests that use it", True)):
        paths = [path for path in found.uses if is_test(path) == tests]
        out += ["", f"{title}: {len(paths)} file{'' if len(paths) == 1 else 's'}"]
        for path in paths[:listed]:
            who, symbol, sure = found.uses[path][0]
            more = (
                f" (+{len(found.uses[path]) - 1})" if len(found.uses[path]) > 1 else ""
            )
            gone = ", which is removed" if found.touched[symbol] else ""
            verb = "uses" if sure else "may use"
            out.append(f"  {path}: {who or 'the file'} {verb} {symbol[1]}{gone}{more}")
        if len(paths) > listed:
            out.append(f"  ... and {len(paths) - listed} more")
    if found.untested:
        out += ["", "changed, and no test leads to it, as far as the code shows:"]
        out += [f"  {path}: {name}" for path, name in found.untested[:listed]]
        if len(found.untested) > listed:
            out.append(f"  ... and {len(found.untested) - listed} more")
    if found.unplaced:
        out += [
            "",
            "not followed fully, because the code here differs or cannot be parsed:",
        ]
        out += [f"  {path}" for path in found.unplaced[:listed]]
    out += ["", "Only Python is followed, and some calls through objects are missed."]
    if found.cut:
        out.append("(there is more than was read)")
    return [redact_text(line) for line in out]


def as_data(found: Impact) -> dict[str, Any]:
    """The impact as JSON for the page. A call is [who, what, its file, sure, removed]."""
    return {
        "touched": len(found.touched),
        "uses": [
            {
                "path": redact_text(path),
                "test": is_test(path),
                "total": len(calls),
                "calls": [
                    [
                        redact_text(who),
                        redact_text(name),
                        redact_text(at),
                        sure,
                        found.touched[at, name],
                    ]
                    for who, (at, name), sure in calls[:_MAX_CALLS]
                ],
            }
            for path, calls in found.uses.items()
        ],
        "far": [redact_text(path) for path in found.far],
        "untested": [
            [redact_text(path), redact_text(name)] for path, name in found.untested
        ],
        "unplaced": [redact_text(path) for path in found.unplaced],
        "cut": found.cut,
    }
