"""Which folders of a project use which, and which of those uses go against the others.

`sophon-cli map FOLDER --folders` shows one folder: what lies in it, and the uses between that. A
use belongs to the folder where the paths of its two files part. Most uses go one way, from what is
built on top to what it stands on. One against that way closes a circle, so that none of the
folders in it can be understood or changed alone. Only Python is followed, without the tests.
"""

from __future__ import annotations

import json
import time
from collections import Counter, defaultdict
from collections.abc import Collection, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import click

from cli.change_impact import Code, Impact, is_test, lay_over, sides_of
from cli.code_links import Links
from cli.code_map import cells, fit
from cli.code_scan import FileCode, scan
from cli.folder_links import HERE, MAX_UNITS, News, Pair, Place, arrows_of, order
from cli.host.event_log import redact_text
from cli.review import parse_source, plain, read
from integrations.git_diff import Diff, DiffError, checkout_top, git

_MAX_PLACES = 5  # listed for one arrow
_MAX_NEW = 200
_MAX_ALIKE = 20  # files that one can come from
_MAX_SECONDS = 50.0  # others wait for up to 60
_MOST = 0.8  # a folder with that much of the code is opened at once


@dataclass
class Unit:
    """A folder in the shown one, or the files that lie in that itself."""

    name: str
    files: int
    changed: int = 0  # files that the change touches
    layer: int = 0  # 0: on top. What it uses is further down.
    inner: bool = False  # there are folders in it


@dataclass
class Arrow:
    """One unit uses another one."""

    user: str
    used: str
    count: int  # how often: who uses what, each pair once
    against: bool = False  # it closes a circle, against the way of most uses
    new: bool = False  # the change brings it
    places: list[Place] = field(default_factory=list)
    folder: str = ""  # where the two units lie


@dataclass
class Folders:
    """new_against: the arrows of the whole project that a change adds and that close a circle."""

    path: str
    units: list[Unit] = field(default_factory=list)
    arrows: list[Arrow] = field(default_factory=list)
    new_against: list[Arrow] = field(default_factory=list)
    unplaced: list[str] = field(
        default_factory=list
    )  # files that were not followed fully
    compared: bool = False  # what is new was looked for, in all of the code
    cut: bool = False  # there is more than was read or is listed


def look_at_folders(root: Path, path: str | None, diff: Diff | None = None, code: Code | None = None) -> Folders:  # fmt: skip
    """What uses what in one folder, by its path from the top of the checkout. None: the first
    one with more than one large part. With a change, as it is after it. Raises DiffError."""
    end = time.monotonic() + _MAX_SECONDS
    has_change = diff is not None
    diff = diff or Diff([], False)
    changed = {name for file in diff.files for name in (file.path, file.old_path)}
    code = code or Code()
    files, texts, cut = code.read(checkout_top(root), end, changed)
    laid = Impact(cut=cut or diff.cut)
    before, texts_before = dict(files), dict(texts)
    changes = lay_over(diff, files, texts, laid, end)
    own = {name for name in files if not is_test(name)}
    path = _first(own) if path is None else path.strip("/")
    units = _units(own, path)
    if not units:
        raise DiffError("there is no Python code in this folder, apart from tests")
    links = Links(files, (), end)
    after = arrows_of(links)
    news = News()
    if diff.files and not laid.cut:
        laid.unplaced += _go_back(diff, changes, before, texts_before)
        links_before = Links(before, (), end)
        news = News(after, files, links_before, _origins(diff, before, files), links)
        laid.cut |= links_before.cut
    if (
        laid.cut or links.cut
    ):  # without all the code on both sides, nothing can be called new
        news = News()
    unplaced = list(dict.fromkeys([*laid.unplaced, *code.unread]))
    found = Folders(path, unplaced=unplaced, compared=has_change and not (laid.cut or links.cut))  # fmt: skip
    arrows = after.get(path, {})
    shortened = len(units) > MAX_UNITS
    if shortened:
        kept = sorted(units, key=lambda name: (-units[name], name))[:MAX_UNITS]
        units = {name: units[name] for name in kept}
        arrows = {pair: at for pair, at in arrows.items() if units.keys() >= set(pair)}
    fresh = {pair for pair in arrows if (path, pair) in news.fresh}
    against, layers = order(units, arrows, fresh)
    closes = {pair for folder, pair in news.closing if folder == path}
    start = f"{path}/" if path else ""
    deep = {name[len(start) :].split("/")[0] for name in own if name.startswith(start) and name.count("/", len(start)) > 1}  # fmt: skip
    touched = _units((change.new for change in changes if change.new in own), path)
    found.units = [
        Unit(name, count, touched.get(name, 0), layers[name], name in deep)
        for name, count in units.items()
    ]
    found.units.sort(key=lambda unit: (unit.layer, -unit.files, unit.name))
    found.arrows = [
        _arrow(path, pair, at, pair in against or pair in closes, pair in closes or pair in fresh - against)
        for pair, at in arrows.items()
    ]  # fmt: skip
    found.arrows.sort(key=lambda at: (not (at.new and at.against), not at.against, -at.count, at.user, at.used))  # fmt: skip
    found.new_against = [
        _arrow(folder, pair, after[folder][pair], True, True)
        for folder, pair in sorted(news.closing)[:_MAX_NEW]
    ]
    found.cut = laid.cut or links.cut or shortened or len(news.closing) > _MAX_NEW
    return found


def _go_back(diff: Diff, changes: Collection[Any], before: dict[str, FileCode], texts: dict[str, str | None]) -> list[str]:  # fmt: skip
    """Puts the files into the state before the change: the ones here can be from before it or
    after it. Gives back the files of which too little is known for that."""
    added = {file.path for file in diff.files if file.status == "added"}
    deleted = {file.path for file in diff.files if file.status == "deleted"}
    for change in changes:
        before.pop(change.new, None)
    for change in changes:
        if change.new not in added - deleted and change.old.lower().endswith(".py"):
            before.setdefault(change.old, change.before)
    unknown: list[str] = []
    laid = {change.new for change in changes}
    for file in diff.files:
        if not file.path.lower().endswith(".py"):
            continue
        if file.status == "renamed" and not file.old_path.lower().endswith(".py"):
            if file.path not in texts:  # the text of the old one was not read
                unknown.append(file.path)
        elif file.path not in laid and file.status != "added":
            # It cannot be parsed after the change. Before it, maybe.
            sides = sides_of(file, texts)
            was = scan("\n".join(sides[0])) if sides else None
            if was is not None:
                before.pop(file.path, None)
                before[file.old_path if file.status == "renamed" else file.path] = was
    return unknown


def _origins(diff: Diff, before: dict[str, FileCode], after: dict[str, FileCode]) -> dict[str, list[str]]:  # fmt: skip
    """Where the code of a new file can come from: the old name, or a file that is gone and has the
    same name or mostly the same definitions. git does not always say that a file moved."""
    named = {file.path: file.old_path for file in diff.files if file.status == "renamed"}  # fmt: skip
    gone = [path for path in before if path not in after]
    by_word: dict[str, list[str]] = defaultdict(list)
    for path in gone:
        by_word[f"/{path.rpartition('/')[2]}"].append(path)
        for name in before[path].definitions:
            by_word[name].append(path)
    found: dict[str, list[str]] = {}
    for path, now in after.items():
        if path in before:
            continue
        same = by_word.get(f"/{path.rpartition('/')[2]}", [])
        close = [
            _same_end(path, old) for old in same
        ]  # how much of the two paths is the same
        same = [
            old for old, much in zip(same, close, strict=True) if much == max(close)
        ]
        if path in named:  # of files with the same text, git can pair the wrong ones
            found[path] = list(dict.fromkeys([named[path], *same]))
            continue
        names = now.definitions
        shared = Counter(old for name in names for old in by_word.get(name, ())[:_MAX_ALIKE])  # fmt: skip
        alike = [old for old, count in shared.items() if 2 * count > max(len(names), len(before[old].definitions))]  # fmt: skip
        found[path] = list(dict.fromkeys([*same, *alike]))
    return found


def _same_end(one: str, two: str) -> int:
    """How many names at the end of two paths are the same."""
    pairs = zip(reversed(one.split("/")), reversed(two.split("/")), strict=False)
    return next((at for at, (a, b) in enumerate(pairs) if a != b), min(one.count("/"), two.count("/")) + 1)  # fmt: skip


def _unit(folder: str, file: str) -> str | None:
    """What of the folder a file belongs to. None: it is not in there."""
    start = f"{folder}/" if folder else ""
    if not file.startswith(start):
        return None
    first, slash, _ = file[len(start) :].partition("/")
    return first if slash else HERE


def _units(files: Iterable[str], folder: str) -> dict[str, int]:
    units: dict[str, int] = defaultdict(int)
    for file in files:
        if (name := _unit(folder, file)) is not None:
            units[name] += 1
    return dict(units)


def _first(files: Collection[str]) -> str:
    """Goes down while nearly everything lies in one folder: "src" says little."""
    path = ""
    while units := _units(files, path):
        name = max(units, key=lambda unit: (units[unit], unit))
        if name == HERE or units[name] < _MOST * sum(units.values()):
            break
        inner = f"{path}/{name}".strip("/")
        if len(_units(files, inner)) < 2 and HERE in _units(files, inner):
            break  # only files in there, so nothing to compare
        path = inner
    return path


def _arrow(folder: str, pair: Pair, places: list[Place], against: bool, new: bool) -> Arrow:  # fmt: skip
    return Arrow(*pair, len(places), against, new, sorted(places)[:_MAX_PLACES], folder)


def as_data(found: Folders) -> dict[str, Any]:
    """The folder as JSON, with secrets masked."""

    def masked(value: Any) -> Any:
        if isinstance(value, str):
            return redact_text(value)
        if isinstance(value, dict):
            return {key: masked(item) for key, item in value.items()}
        return (
            [masked(item) for item in value]
            if isinstance(value, (list, tuple))
            else value
        )

    return masked(asdict(found))


def as_lines(found: Folders, limit: int, has_change: bool = False) -> list[str]:
    """What stands on top first, 80 columns wide."""

    def shown(name: str) -> str:
        return plain(redact_text(name)) or "(files here)"

    def place(at: Place) -> str:
        user, who, used, what = (plain(redact_text(part)) for part in at)
        return f"    {user}: {who or 'the file'} uses {what} of {used}"

    uses: dict[str, int] = defaultdict(int)
    users: dict[str, int] = defaultdict(int)
    for arrow in found.arrows:
        uses[arrow.user] += 1
        users[arrow.used] += 1
    out = [
        f"{plain(redact_text(found.path)) or 'the whole project'}: what is built on top first",
        "",
        f"{'FOLDER':48} {'FILES':>7} {'USES':>7} {'USED BY':>8}",
    ]
    for unit in found.units[:limit]:
        name = fit(f"{'*' if unit.changed else ' '} {shown(unit.name)}", 48)
        out.append(
            f"{name}{' ' * (48 - cells(name))} {unit.files:>7} {uses[unit.name]:>7} {users[unit.name]:>8}"
        )
    if len(found.units) > limit:
        out.append(f"... and {len(found.units) - limit} more")
    if any(unit.changed for unit in found.units):
        out += ["", "* has changed files"]
    if found.new_against:
        out += ["", "NEW, and against the way of the other uses:"]
        for arrow in found.new_against[:limit]:
            where = f" (in {plain(redact_text(arrow.folder))})" if arrow.folder else ""
            out.append(
                f"  {shown(arrow.user)} -> {shown(arrow.used)}{where}, {arrow.count} use{'' if arrow.count == 1 else 's'}"
            )
            out += [place(at) for at in arrow.places[:3]]
        if len(found.new_against) > limit:
            out.append(f"  ... and {len(found.new_against) - limit} more")
    old = [arrow for arrow in found.arrows if arrow.against and not arrow.new]
    if old:
        out += ["", "against the way of the other uses:"]
        for arrow in old[:limit]:
            out.append(
                f"  {shown(arrow.user)} -> {shown(arrow.used)}, {arrow.count} use{'' if arrow.count == 1 else 's'}"
            )
            out += [place(at) for at in arrow.places[:1]]
        if len(old) > limit:
            out.append(f"  ... and {len(old) - limit} more")
    if found.compared and not found.new_against:
        out += [
            "",
            "the change adds no use against the way of the others"
            + (", in what could be followed" if found.unplaced else ""),
        ]
    if not found.new_against and not old:
        out += ["", "no use goes against the others"]
    if found.unplaced:
        names = plain(redact_text(", ".join(found.unplaced[:5])))
        out += ["", f"not followed fully, so uses can be missing: {names}"]
    out += [
        "",
        "Only Python is followed, without tests, uses that are not sure and imports that nothing uses.",
    ]
    if found.cut:
        out.append("(there is more than was read or is shown)")
    if has_change and not found.compared:
        out.append("(not all code could be read, so uses that are new are not named)")
    return out


def path_of(folder: Path) -> str | None:
    """A folder as look_at_folders() takes it. None for the top of the checkout."""
    return git(folder, "rev-parse", "--show-prefix").strip("\n").rstrip("/") or None


def show(folder: Path, change: str | None, limit: int, as_json: bool) -> None:
    """`sophon-cli map FOLDER --folders`. Raises DiffError."""
    folder = folder.resolve()
    top = checkout_top(folder)
    diff = None if change is None else read(folder, parse_source(change)).diff
    found = look_at_folders(top, path_of(folder), diff)
    if as_json:
        click.echo(json.dumps(as_data(found)))
        return
    for line in as_lines(found, limit, diff is not None):
        click.echo(line)
