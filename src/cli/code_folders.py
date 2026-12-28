"""Which folders of a project use which, and which of those uses go against the others.

`sophon-cli map FOLDER --folders` shows one folder: what lies in it, and the uses between that. A
use belongs to the folder where the paths of its two files part. Most uses go one way, from what is
built on top to what it stands on. One against that way closes a circle, so that none of the
folders in it can be understood or changed alone. Only Python is followed, without the tests.
"""

from __future__ import annotations

import json
import time
from collections import defaultdict
from collections.abc import Collection, Iterable
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

import click

from cli.change_impact import Code, Impact, is_test, lay_over
from cli.code_links import Links
from cli.code_map import cells, fit
from cli.host.event_log import redact_text
from cli.review import parse_source, plain, read
from integrations.git_diff import Diff, DiffError, checkout_top, git

MAX_UNITS = 200  # of one folder
_MAX_PLACES = 5  # listed for one arrow
_MAX_NEW = 200
_MAX_SECONDS = 50.0  # others wait for up to 60
_MOST = 0.8  # a folder with that much of the code is opened at once
HERE = ""  # the name of the unit for the files that lie in the folder itself

Place = tuple[str, str, str, str]  # file, who in it, the file it uses, what in that
Pair = tuple[str, str]  # the unit that uses, the unit that is used
Arrows = dict[Pair, list[Place]]


@dataclass
class Unit:
    """A folder in the shown one, or the files that lie in that itself."""

    name: str
    files: int
    changed: int = 0  # files that the change touches
    layer: int = 0  # 0: on top. What it uses is further down.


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
    before = dict(files)
    changes = lay_over(diff, files, texts, laid, end)
    # The files here can be from before the change or after it, so both sides are put in.
    added = {file.path for file in diff.files if file.status == "added"}
    deleted = {file.path for file in diff.files if file.status == "deleted"}
    for change in changes:
        before.pop(change.new, None)
    for change in changes:
        if change.new not in added - deleted:
            before.setdefault(change.old, change.before)
    own = {name for name in files if not is_test(name)}
    path = _first(own) if path is None else path.strip("/")
    units = _units(own, path)
    if not units:
        raise DiffError("there is no Python code in this folder, apart from tests")
    links = Links(files, (), end)
    after = _arrows(links)
    found = Folders(path, unplaced=list(dict.fromkeys([*laid.unplaced, *code.unread])))
    was: dict[str, Arrows] = {}
    if changes:
        links_before = Links(before, (), end)
        was = _arrows(links_before, _moved(changes, before, files))
        laid.cut |= links_before.cut
    arrows = after.get(path, {})
    shortened = len(units) > MAX_UNITS
    if shortened:
        kept = sorted(units, key=lambda name: (-units[name], name))[:MAX_UNITS]
        units = {name: units[name] for name in kept}
        arrows = {pair: at for pair, at in arrows.items() if units.keys() >= set(pair)}
    against, layers = _order(units, arrows)
    touched = _units((change.new for change in changes if change.new in own), path)
    found.units = [
        Unit(name, count, touched.get(name, 0), layers[name])
        for name, count in units.items()
    ]
    found.units.sort(key=lambda unit: (unit.layer, -unit.files, unit.name))
    # Without all the code on both sides, nothing can be called new.
    fresh: dict[str, set[Pair]] = {}
    if has_change and not (laid.cut or links.cut):
        fresh = _fresh(after, was) if changes else {}
        closing = _closing(after, was, fresh, links)
        found.compared = not links.cut
    else:
        closing = []
    closes = {(arrow.user, arrow.used) for arrow in closing if arrow.folder == path}
    found.arrows = [
        _arrow(path, pair, at, pair in against or pair in closes, pair in fresh.get(path, ()))
        for pair, at in arrows.items()
    ]  # fmt: skip
    found.arrows.sort(key=lambda at: (not (at.new and at.against), not at.against, -at.count, at.user, at.used))  # fmt: skip
    found.new_against = closing[:_MAX_NEW]
    found.cut = laid.cut or links.cut or shortened or len(closing) > _MAX_NEW
    return found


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


def _parting(user: str, used: str) -> tuple[str, Pair] | None:
    """The folder where two paths part, and the units there. None: they lie in the same folder."""
    one, two = user.split("/")[:-1], used.split("/")[:-1]
    same = 0
    while same < min(len(one), len(two)) and one[same] == two[same]:
        same += 1
    if one == two:
        return None
    names = (one[same] if same < len(one) else HERE, two[same] if same < len(two) else HERE)  # fmt: skip
    return "/".join(one[:same]), names


def _moved(changes: Collection[Any], before: Collection[str], after: Collection[str]) -> dict[str, str]:  # fmt: skip
    """The folders that only got another name: the old path -> the new one."""
    found: dict[str, str] = {}
    for change in changes:
        old, new = change.old.split("/")[:-1], change.new.split("/")[:-1]
        while old and new and old[-1] == new[-1]:
            del old[-1], new[-1]
        if old and new:
            found["/".join(old) + "/"] = "/".join(new) + "/"
    return {
        old: new
        for old, new in found.items()
        if not any(path.startswith(old) for path in after)
        and not any(path.startswith(new) for path in before)
    }


def _arrows(links: Links, moved: dict[str, str] | None = None) -> dict[str, Arrows]:
    """Folder -> its arrows. Only uses that are sure: a guess must not blame anyone."""

    def now(path: str) -> str:
        old = next((at for at in moved or () if path.startswith(at)), None)
        return path if not moved or old is None else moved[old] + path[len(old) :]

    found: dict[str, Arrows] = defaultdict(lambda: defaultdict(list))
    known: dict[Pair, tuple[str, Pair] | None] = {}
    for (used, what), users in links.users.items():
        if is_test(used):
            continue
        for (user, who), sure in users.items():
            if not sure or user == used or is_test(user):
                continue
            if (user, used) not in known:
                known[user, used] = _parting(now(user), now(used))
            if (at := known[user, used]) is not None:
                found[at[0]][at[1]].append((user, who, used, what))
    return found


def _reached(start: str, uses: dict[str, set[str]]) -> set[str]:
    """What a unit uses, and what that uses, and so on."""
    seen: set[str] = set()
    waiting = [start]
    while waiting:
        for name in uses.get(waiting.pop(), ()):
            if name not in seen:
                seen.add(name)
                waiting.append(name)
    return seen


def _uses(arrows: Iterable[Pair]) -> dict[str, set[str]]:
    uses: dict[str, set[str]] = defaultdict(set)
    for user, used in arrows:
        uses[user].add(used)
    return uses


def _fresh(after: dict[str, Arrows], was: dict[str, Arrows]) -> dict[str, set[Pair]]:
    """Folder -> the arrows that were not there before."""
    found = {folder: arrows.keys() - was.get(folder, {}).keys() for folder, arrows in after.items()}  # fmt: skip
    return {folder: new for folder, new in found.items() if new}


def _closing(after: dict[str, Arrows], was: dict[str, Arrows], fresh: dict[str, set[Pair]], links: Links) -> list[Arrow]:  # fmt: skip
    """The new arrows that close a circle, in all folders."""
    found = []
    for folder, new in sorted(fresh.items()):
        arrows, known = after[folder], was.get(folder, {})
        old_uses, uses = _uses(known), _uses(arrows)
        against: set[Pair] | None = None
        for user, used in sorted(new):
            if links.late():
                return found
            if user not in _reached(used, uses):
                continue
            if user not in _reached(used, old_uses):
                # The change brings the whole circle, so the way of most uses decides.
                if against is None:
                    names = {name for pair in arrows for name in pair}
                    # With too many to line up, all that close the circle are named.
                    against = (
                        _order(names, arrows)[0]
                        if len(names) <= MAX_UNITS
                        else set(arrows)
                    )
                if (user, used) not in against:
                    continue
            found.append(_arrow(folder, (user, used), arrows[user, used], True, True))
    return found


def _arrow(folder: str, pair: Pair, places: list[Place], against: bool, new: bool) -> Arrow:  # fmt: skip
    return Arrow(*pair, len(places), against, new, sorted(places)[:_MAX_PLACES], folder)


def _order(names: Collection[str], arrows: Arrows) -> tuple[set[Pair], dict[str, int]]:
    """The arrows against the way of most uses, and how far down each unit stands."""
    uses = _uses(arrows)
    reached = {name: _reached(name, uses) for name in names}
    circles: dict[str, list[str]] = {}
    for name in sorted(names):
        first = next((at for at in circles if at in reached[name] and name in reached[at]), name)  # fmt: skip
        circles.setdefault(first, []).append(name)
    against: set[Pair] = set()
    for circle in circles.values():
        if len(circle) > 1:
            place = {name: at for at, name in enumerate(_line_up(circle, arrows))}
            inner = {pair for pair in arrows if place.keys() >= set(pair)}
            against |= {(user, used) for user, used in inner if place[user] > place[used]}  # fmt: skip
    # What is left has no circle, so each unit can stand below all that use it.
    down = _uses(pair for pair in arrows if pair not in against)
    users: dict[str, int] = defaultdict(int)
    for used in down.values():
        for name in used:
            users[name] += 1
    layers = dict.fromkeys(names, 0)
    ready = [name for name in names if not users[name]]
    while ready:
        name = ready.pop()
        for used in down.get(name, ()):
            layers[used] = max(layers[used], layers[name] + 1)
            users[used] -= 1
            if not users[used]:
                ready.append(used)
    return against, layers


def _line_up(names: list[str], arrows: Arrows) -> list[str]:
    """An order in which few uses go backwards. The best one would take too long to find."""
    count = {pair: len(places) for pair, places in arrows.items()}
    left = sorted(names)

    def lead(name: str) -> int:
        return sum(count.get((name, at), 0) - count.get((at, name), 0) for at in left)

    line: list[str] = []
    while left:
        first = max(left, key=lead)
        line.append(first)
        left.remove(first)
    for _ in range(3):  # each one goes where it fits best, as long as that helps
        moved = False
        for name in sorted(line):
            at = line.index(name)
            rest = line[:at] + line[at + 1 :]
            # How many uses go backwards when it stands further right, against standing first.
            cost = own = best = best_at = 0
            for place, other in enumerate(rest, 1):
                cost += count.get((name, other), 0) - count.get((other, name), 0)
                if place == at:
                    own = cost
                if cost < best:
                    best, best_at = cost, place
            if best < own:
                line = [*rest[:best_at], name, *rest[best_at:]]
                moved = True
        if not moved:
            break
    return line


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
        out += ["", "the change adds no use against the way of the others"]
    if not found.new_against and not old:
        out += ["", "no use goes against the others"]
    if found.unplaced:
        names = plain(redact_text(", ".join(found.unplaced[:5])))
        out += ["", f"not followed fully, so uses can be missing: {names}"]
    out += [
        "",
        "Only Python is followed, without tests and without uses that are not sure.",
    ]
    if found.cut:
        out.append("(there is more than was read or is shown)")
    if has_change and not found.compared:
        out.append("(not all code could be read, so uses that are new are not named)")
    return out


def show(folder: Path, change: str | None, limit: int, as_json: bool) -> None:
    """`sophon-cli map FOLDER --folders`. Raises DiffError."""
    folder = folder.resolve()
    top = checkout_top(folder)
    path = git(folder, "rev-parse", "--show-prefix").strip("\n").rstrip("/")
    diff = None if change is None else read(folder, parse_source(change)).diff
    found = look_at_folders(top, path or None, diff)
    if as_json:
        click.echo(json.dumps(as_data(found)))
        return
    for line in as_lines(found, limit, diff is not None):
        click.echo(line)
