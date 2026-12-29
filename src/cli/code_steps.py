"""A change block by block, for a guided review: what can break most comes first.

`sophon-cli review --steps` and the Map view of the app share this module. A block is a function, or
what a class or a file has outside its functions. Other languages, tests and deleted files are one
block for each file. Every changed line that is not empty stands in exactly one block.
"""

from __future__ import annotations

import time
from collections import defaultdict
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any

from cli.change_impact import (
    Code,
    Impact,
    Sides,
    impact,
    is_python,
    is_test,
    python_part,
)
from cli.code_inside import REST, Part, parts_of
from cli.code_links import Symbol
from cli.host.event_log import redact_text
from cli.review import Review, masked, plain, rank_of
from cli.review import as_data as review_data
from integrations.git_diff import Diff

MAX_STEPS = 2000
_MAX_USERS = 20  # listed for one block
_MAX_SPECIAL = (
    500_000  # users in all, for methods like __init__ that list those of their class
)
_MAX_SECONDS = 55.0  # then the rest is shown as whole files; others wait for up to 60
_NOT_SPLIT = "Shown as a whole, because its functions could not be told apart."

Shown = dict[
    str, Any
]  # a file, a hunk or a line as the page gets it, with secrets masked
Use = tuple[str, str, str, bool, bool]  # file, who, what it uses, sure, removed


@dataclass
class Change:
    """A change as it is shown, and the Python part of it as it is, which can hold secrets."""

    source: str
    shown: Shown
    python: Diff
    places: list[int]  # where the files of the Python part stand in the shown ones


@dataclass
class Step:
    """One block. change: "new", "changed" or "removed"."""

    path: str
    name: str  # empty for the code outside functions and for a whole file
    kind: str  # "function", "class", "rest" or "file"
    change: str
    line: int = (
        0  # the first changed one, as it is after the change if it is still there
    )
    added: int = 0
    removed: int = 0
    complexity: int = 0  # 0: not known
    users: int = 0  # functions and files that use it, without the tests
    tests: int = 0  # the same in tests
    tested: bool | None = None  # if a test leads to it; None: that is not known
    note: str = ""
    used_by: list[Use] = field(default_factory=list)
    hunks: list[Shown] = field(default_factory=list)

    @property
    def breaks(self) -> bool:
        """If something that is removed is still used."""
        return any(use[4] for use in self.used_by)


@dataclass
class Steps:
    steps: list[Step] = field(default_factory=list)
    unplaced: list[str] = field(
        default_factory=list
    )  # files that were not followed fully
    cut: bool = False  # there is more than was read or is listed


_NONE = Step("", "", "", "")


@dataclass
class _Files:
    """The blocks by the path of their file, before and after the change."""

    was: dict[str, list[dict[str, Step]]] = field(
        default_factory=lambda: defaultdict(list)
    )
    now: dict[str, list[dict[str, Step]]] = field(
        default_factory=lambda: defaultdict(list)
    )


def take(review: Review) -> Change:
    """Masks the secrets of a review, and keeps what is needed to follow its code."""
    places = [at for at, file in enumerate(review.diff.files) if is_python(file)]
    python = python_part(review.diff)
    return Change(review.source, review_data(masked(review)), python, places)


def steps_of(root: Path, change: Change, code: Code | None = None) -> Steps:
    """The blocks of a change, in the order to look at them. Raises DiffError."""
    end = time.monotonic() + _MAX_SECONDS
    known = impact(root, change.python, code)
    late = False
    own = {
        place: file
        for place, file in zip(change.places, change.python.files, strict=True)
    }
    blocks: list[dict[str, Step]] = []
    files = _Files()
    late = False
    for place, shown in enumerate(change.shown["files"]):
        file = own.get(place)
        late = late or time.monotonic() > end
        sides = known.sides.get((file.path, file.status)) if file and not late else None
        blocks.append(_blocks(shown, sides, is_test(file.path) if file else False))
        if file and file.status != "added":
            files.was[file.old_path or file.path].append(blocks[-1])
        if file and file.status != "deleted":
            files.now[file.path].append(blocks[-1])
    uses = _uses(known, files)
    for found in blocks:
        for step in found.values():
            _tell_users(step, uses.get(id(step), {}))
    found = Steps(unplaced=known.unplaced, cut=known.cut or late)
    order = sorted(blocks, key=lambda some: (rank_of(next(iter(some.values())).path), min(map(_risk, some.values()))))  # fmt: skip
    found.steps = [step for some in order for step in sorted(some.values(), key=_risk)]
    found.cut |= len(found.steps) > MAX_STEPS
    del found.steps[MAX_STEPS:]
    return found


def _risk(step: Step) -> tuple[bool, int, int, int, int]:
    """What sorts first can break most: removed and still used, then most used, then complex. Of a
    whole file only the size is known; other blocks go on in the order of the file."""
    size = step.added + step.removed if step.kind == "file" else 0
    return not step.breaks, -step.users, -step.complexity, -size, step.line


def _blocks(shown: Shown, sides: Sides | None, test: bool) -> dict[str, Step]:
    """The blocks of one file by name. There is always one."""
    if sides is None or test or shown["status"] == "deleted":
        return {REST: _whole(shown)}
    before = _parts(sides.before)
    after = _parts(sides.after)
    if not sides.fits or before is None or after is None or len(sides.starts) != len(shown["hunks"]):  # fmt: skip
        whole = _whole(shown)
        whole.note = " ".join(filter(None, [whole.note, _NOT_SPLIT]))
        return {REST: whole}
    was, now = _owners(before, len(sides.before)), _owners(after, len(sides.after))
    found: dict[str, list[Shown]] = defaultdict(list)
    for number, hunk in enumerate(shown["hunks"]):
        old, new = sides.starts[number]
        last = None
        for line in hunk["lines"]:
            if line[0] == "-":
                name = was[old] if old < len(was) else REST
                if (owner := name.split(".")[0]) not in after and owner in before:
                    name = owner  # a removed class is one block
            else:
                name = now[new] if new < len(now) else REST
            old += line[0] != "+"
            new += line[0] != "-"
            if name != last:
                found[name].append({"header": "", "lines": []})
                last = name
            found[name][-1]["lines"].append(line)
    steps = {}
    for name, hunks in found.items():
        # Another block can stand in the middle of a hunk, so only pieces with a change count.
        hunks = [
            hunk for hunk in hunks if any(line[0] != " " for line in hunk["lines"])
        ]
        if not any(
            line[3].strip()
            for hunk in hunks
            for line in hunk["lines"]
            if line[0] != " "
        ):
            continue  # empty lines say nothing about the code
        part = (after.get(name) or before.get(name) or (Part(REST, "rest", 1, 0), []))[
            0
        ]
        change = (
            "new" if name not in before else "changed" if name in after else "removed"
        )
        if name == REST and shown["status"] != "added":
            change = "changed"
        steps[name] = _count(Step(shown["path"], redact_text(name), part.kind, change, complexity=part.complexity, note=shown["note"], hunks=hunks))  # fmt: skip
    return steps or {REST: _whole(shown)}


def _parts(lines: list[str]) -> dict[str, Any] | None:
    """Python ends a line at a single \\r too, a diff does not, and the numbers must be the same."""
    return (
        parts_of("\n".join(line.replace("\r", " ") for line in lines)) if lines else {}
    )


def _whole(shown: Shown) -> Step:
    change = {"added": "new", "deleted": "removed"}.get(shown["status"], "changed")
    return _count(
        Step(
            shown["path"], "", "file", change, note=shown["note"], hunks=shown["hunks"]
        )
    )


def _count(step: Step) -> Step:
    """Fills in how many lines changed, and where."""
    lines = [line for hunk in step.hunks for line in hunk["lines"] if line[0] != " "]
    step.added = sum(line[0] == "+" for line in lines)
    step.removed = len(lines) - step.added
    numbers = [line[2] for line in lines if line[0] == "+"] or [
        line[1] for line in lines
    ]
    step.line = next(filter(None, numbers), 0)
    return step


def _owners(parts: dict[str, Any], count: int) -> list[str]:
    """The name of the part that each line belongs to."""
    owners = [REST] * count
    # A method stands in its class, and the lines of the class leave it out.
    for name, (_, spans) in parts.items():
        for first, last in spans:
            for at in range(first - 1, min(last, count)):
                owners[at] = name
    return owners


def _uses(known: Impact, files: _Files) -> dict[int, dict[Symbol, Use]]:
    """Who uses each block, by the id of the block. What is removed counts most."""
    uses: dict[int, dict[Symbol, Use]] = defaultdict(dict)
    links = known.links
    assert links is not None

    def add(symbol: Symbol, user: Symbol, sure: bool, gone: bool) -> None:
        # A file can move while another one takes its old name.
        some = files.was.get(symbol[0]) if gone else files.now.get(symbol[0])
        name, step = _step_of(
            symbol[1], some or files.now.get(symbol[0]) or files.was[symbol[0]]
        )
        path, who = user
        if path in links.files and who in links.files[path].values:
            who = REST  # what gives a value a name runs with the file, so that is one user
        if not gone and path == symbol[0] and (step.kind == "file" or who == name):
            return
        before = uses[id(step)].get((path, who))
        if before is None or (gone, sure) > (before[4], before[3]):
            uses[id(step)][path, who] = (path, who, symbol[1], sure, gone)

    # A file that is deleted and added again still has what it had.
    gone_now = {
        symbol
        for symbol, gone in known.touched.items()
        if gone and not links.has(symbol)
    }
    for path, calls in known.uses.items():
        for who, symbol, sure in calls:
            if symbol in gone_now and (
                symbol[0] in files.was or symbol[0] in files.now
            ):
                add(symbol, (path, who), sure, True)
    # What is still there has its users asked for, because those above leave out changed ones, and
    # code that only moved. A function without a block did not change, whatever its text says.
    there = {
        (path, name): None
        for path, name in known.touched
        if (path, name) not in gone_now and path in files.now
        if any(
            name in some or some.get(REST, _NONE).kind == "file"
            for some in files.now[path]
        )
        or name in links.files[path].values
        or not links.has((path, name))
    }
    # Whoever uses a method runs what its class says too.
    tested = {
        (path, at)
        for path, name in known.reached or ()
        for at in (name, name.split(".")[0])
    }
    for path, some in files.now.items():
        for name, step in [item for blocks in some for item in blocks.items()]:
            if step.kind not in ("function", "class") or step.change == "removed":
                continue
            there[path, name] = None
            if (path, name) in tested:
                step.tested = True
            elif known.reached is not None and not set(known.unplaced) - {path}:
                step.tested = (
                    False  # else a test could lead through what was not followed
                )
    special = 0
    for symbol in there:
        if links.late():
            known.cut = True
            break
        if "." in symbol[1] and symbol[1].endswith("__"):
            owner = symbol[0], symbol[1].split(".")[0]
            special += len(links.users.get(owner, ()))
            if special > _MAX_SPECIAL:
                known.cut = True
                continue
        for user, sure in links.users_of(symbol).items():
            add(symbol, user, sure, False)
    return uses


def _step_of(name: str, files: list[dict[str, Step]]) -> tuple[str, Step]:
    """Where to tell of the users of a name. A constant belongs to what is outside functions."""
    for wanted in (name, name.split(".")[0], REST):
        for blocks in files:
            if wanted in blocks:
                return wanted, blocks[wanted]
    return next(iter(files[0].items()))


def _tell_users(step: Step, uses: dict[Symbol, Use]) -> None:
    found = sorted(
        uses.values(), key=lambda use: (not use[4], is_test(use[0]), not use[3], use)
    )
    step.tests = sum(is_test(use[0]) for use in found)
    step.users = len(found) - step.tests
    step.used_by = found[:_MAX_USERS]


def as_data(found: Steps, change: Change) -> dict[str, Any]:
    """The blocks as JSON for the page, with secrets masked."""
    steps = []
    for step in found.steps:
        data = asdict(step)
        data["used_by"] = [
            [*map(redact_text, use[:3]), *use[3:]] for use in step.used_by
        ]
        steps.append(data)
    return {
        "source": change.source,
        "title": change.shown["title"],
        "steps": steps,
        "unplaced": [redact_text(path) for path in found.unplaced],
        "cut": found.cut,
    }


def as_lines(found: Steps, patch: bool = False) -> list[str]:
    """The blocks for the terminal. patch: with their changed lines."""
    steps = found.steps
    out = [f"{len(steps)} block{'' if len(steps) == 1 else 's'} to look at, what can break most first:"]  # fmt: skip
    path = ""
    for number, step in enumerate(steps, 1):
        if step.path != path:
            path = step.path
            out += ["", path]
        out.append(f"{number:>4}. {_facts(step)}")
        for file, who, what, sure, gone in step.used_by[:3] if step.breaks else ():
            if gone:
                verb = "uses" if sure else "may use"
                out.append(
                    f"      {file}: {who or 'the file'} {verb} {what}, which is removed"
                )
        for hunk in step.hunks if patch else ():
            out += [f"{line[2] or '':>8} {line[0]}{line[3]}" for line in hunk["lines"]]
            out.append("")
    if found.unplaced:
        out += ["", "not followed fully, so uses can be missing:"]
        out += [f"  {path}" for path in found.unplaced]
    out += ["", "Only Python is split into functions and followed; some calls through objects are missed."]  # fmt: skip
    if found.cut:
        out.append("(there is more than was read or is listed)")
    return [plain(redact_text(line)) for line in out]


def _facts(step: Step) -> str:
    name = step.name or (
        "(whole file)" if step.kind == "file" else "(outside functions)"
    )
    kind = " (class)" if step.kind == "class" else ""
    where = f", line {step.line}" if step.line else ""
    users = f", {step.users} user{'' if step.users == 1 else 's'}" if step.users else ""
    untested = ", no test leads to it" if step.tested is False else ""
    note = f". {step.note}" if step.note else ""
    return f"{name}{kind}: {step.change}{where}, +{step.added} -{step.removed}{users}{untested}{note}"
