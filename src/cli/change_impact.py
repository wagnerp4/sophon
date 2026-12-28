"""What a change can break: which functions it touches, and what uses them.

The change is laid over the code on disk, which can be from before or after it, so a pull request
needs no checkout. Only Python is followed. Finding nothing does not mean that nothing breaks.
"""

from __future__ import annotations

import copy
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from cli.code_links import Definition, FileCode, Links, Symbol, scan
from cli.host.event_log import redact_text
from integrations.git_diff import Diff, FileDiff, Hunk, checkout_top, git_names

MAX_USING_FILES = 500
_MAX_CALLS = 20  # for one file
_MAX_SPOTS = 200  # where a part of the change could belong
_MAX_FILES = 20_000
_MAX_SECONDS = 60.0
_TEST = re.compile(r"(^|[/_.-])(tests?|specs?)([/_.-]|$)", re.IGNORECASE)
# A function, a class, or a constant at the left edge.
_DEFINES = re.compile(r"\s*(?:async\s+def|def|class)\s+(\w+)|(\w+)\s*(?::[^=]+)?=(?!=)")


@dataclass
class Impact:
    """touched: symbol -> if the change removes it. uses: file -> (who, what, is it sure)."""

    touched: dict[Symbol, bool] = field(default_factory=dict)
    uses: dict[str, list[tuple[str, Symbol, bool]]] = field(default_factory=dict)
    far: list[str] = field(default_factory=list)  # files that use the using functions
    untested: list[Symbol] = field(default_factory=list)  # no test leads to them
    unplaced: list[str] = field(default_factory=list)  # the code here differs too much
    cut: bool = False  # there is more than was read or is listed


class Code:
    """The Python files of a project. Keeps what it parsed, because most files stay the same."""

    def __init__(self) -> None:
        self._parsed: dict[str, tuple[int, FileCode | None]] = {}

    def read(self, top: Path) -> tuple[dict[str, FileCode], dict[str, list[str]], bool]:
        """The code and the lines of each file, and if there is more."""
        from cli.code_map import read_texts

        names, cut = git_names(
            top, "ls-files", "-z", "--cached", "--others", "--exclude-standard"
        )
        python = [name for name in dict.fromkeys(names) if name.lower().endswith(".py")]
        parsed: dict[str, tuple[int, FileCode | None]] = {}
        lines: dict[str, list[str]] = {}
        end = time.monotonic() + _MAX_SECONDS
        for path, text in read_texts(top, python[:_MAX_FILES], end):
            if text is None:
                cut = True
                break
            before = self._parsed.get(path)
            same = before is not None and before[0] == hash(text)
            parsed[path] = before if same else (hash(text), scan(text))
            lines[path] = [line.removesuffix("\r") for line in text.split("\n")]
        self._parsed = parsed
        files = {path: code for path, (_, code) in parsed.items() if code is not None}
        return files, lines, cut or len(python) > _MAX_FILES


def impact(root: Path, diff: Diff, code: Code | None = None) -> Impact:
    """What the change touches in the project on disk, and what uses that. Raises DiffError."""
    files, lines, cut = (code or Code()).read(checkout_top(root))
    found = Impact(cut=cut or diff.cut)
    for file in diff.files:
        _lay_over(file, files, lines, found)
    links = Links(files)
    tested = links.reached_from(
        (path, who)
        for path in files
        if is_test(path)
        for who in ("", *files[path].definitions)
    )
    found.untested = [
        symbol
        for symbol, gone in found.touched.items()
        if not (gone or symbol in tested or is_test(symbol[0]))
    ]
    near: set[Symbol] = set()
    uses: dict[str, list[tuple[str, Symbol, bool]]] = defaultdict(list)
    for symbol in found.touched:
        for (path, who), sure in links.users_of(symbol).items():
            if (path, who) not in found.touched:
                uses[path].append((who, symbol, sure))
                if who and not is_test(path):
                    near.add((path, who))
    for path in sorted(uses)[:MAX_USING_FILES]:
        found.uses[path] = sorted(
            uses[path], key=lambda use: (not use[2], use[0], use[1])
        )
    changed = {name for file in diff.files for name in (file.path, file.old_path)}
    far = {
        path
        for symbol in near
        for path, _ in links.users_of(symbol)
        if not is_test(path)
    }
    found.far = sorted(far - set(uses) - changed)[:MAX_USING_FILES]
    found.cut = found.cut or len(uses) > MAX_USING_FILES
    return found


def python_part(diff: Diff) -> Diff:
    """A copy of what impact() needs, because masking the secrets of a diff changes it."""
    return Diff(
        [copy.deepcopy(file) for file in diff.files if _is_python(file)], diff.cut
    )


def _is_python(file: FileDiff) -> bool:
    return any(name.lower().endswith(".py") for name in (file.path, file.old_path))


def is_test(path: str) -> bool:
    return bool(_TEST.search(path))


def _lay_over(file: FileDiff, files: dict[str, FileCode], lines: dict[str, list[str]], found: Impact) -> None:  # fmt: skip
    """Notes what one file of the change touches. What the change removes stays in files, so that
    those who still use it are found."""
    if file.status == "added":
        return  # nothing used it before
    path = file.path if file.path in lines else file.old_path
    if path in files and path in lines:
        touched, missed = _touched(file, files[path], lines[path])
        found.touched.update({(path, name): gone for name, gone in touched.items()})
        files[path] = _with_removed(files[path], touched)
        if missed:
            found.unplaced.append(path)
    elif path in lines:
        found.unplaced.append(path)
    gone: FileCode | None = None
    old = file.old_path or file.path
    if not old.lower().endswith(".py"):
        return
    if file.status == "renamed":
        gone = files.get(old) or files.get(file.path)
    elif file.status == "deleted" and path not in lines:
        removed = [
            line.text for hunk in file.hunks for line in hunk.lines if line.kind == "-"
        ]
        gone = scan("\n".join(removed))
    if gone is not None:
        names = [name for name in gone.definitions if "." not in name]
        files.setdefault(old, FileCode({name: Definition(0, 0, 0) for name in names}))
        found.touched.update({(old, name): True for name in names})


def _with_removed(code: FileCode, touched: dict[str, bool]) -> FileCode:
    """The code as if what was removed were still there, so that its users are found."""
    gone = {
        name: Definition(0, 0, 0) for name in touched if name not in code.definitions
    }
    if not gone:
        return code
    return FileCode({**code.definitions, **gone}, code.imports, code.stars, code.uses)


def _touched(
    file: FileDiff, code: FileCode, lines: list[str]
) -> tuple[dict[str, bool], bool]:
    """The definitions that a change touches (True: it removes them), and if a part of the change
    was not found in the file."""
    touched: dict[str, bool] = {}
    missed = False
    names: dict[str, set[str]] = {
        "+": set(),
        "-": set(),
    }  # defined in the lines of each side
    for hunk in file.hunks:
        for line in hunk.lines:
            if line.kind != " " and (match := _DEFINES.match(line.text)):
                names[line.kind].add(match[1] or match[2])
    written, lost = names["+"] - names["-"], names["-"] - names["+"]
    owners = _owners(code, len(lines))
    spots: dict[str, list[int]] = defaultdict(list)
    for at, text in enumerate(lines):
        spots[text].append(at)
    # (side, definition), when its def or class line is a changed one.
    heads: set[tuple[str, str]] = set()
    for hunk in file.hunks:
        placed = _place(hunk, lines, spots)
        if placed is None:
            missed = True
            continue
        own, shift = placed
        here = _start(hunk, own) + shift - 1  # the line of the file that was reached
        here = max(0, min(here, len(lines)))
        decorated = False  # the other side has a decorator here
        # The indent of a definition that only the other side has.
        skipping: int | None = None
        for line in hunk.lines:
            number = line.new if own == "+" else line.old
            if number is not None:
                here = max(0, min(number + shift, len(lines)))
                skipping = None
                name = owners[here]
                if decorated and name and code.definitions[name].start == here:
                    touched.setdefault(name, False)
                decorated = False
                if line.kind == own and line.text.strip() and name:
                    touched.setdefault(name, False)
                    if _DEFINES.match(line.text):
                        heads.add((own, name))
                continue
            if not line.text.strip():
                continue
            indent = len(line.text) - len(line.text.lstrip())
            if skipping is not None and indent > skipping:
                continue
            skipping = None
            above = here
            while above and not lines[above - 1].strip():
                above -= 1
            around = _around(code, owners[above], above, indent)
            in_function = bool(around) and code.definitions[around].kind != "class"
            if not in_function:
                match = _DEFINES.match(line.text)
                word = match and (match[1] or match[2])
                if word and own == "+" and word in lost:
                    name = f"{around}.{word}" if around else word
                    if name not in code.definitions and name not in code.imports:
                        touched[name] = True
                if match or line.text.lstrip().startswith("@"):
                    skipping, decorated = indent, not match
                    continue
            if around:
                touched.setdefault(around, False)
    for own, name in heads:
        last = name.rpartition(".")[2]
        if own == "+" and last in written:
            touched.pop(name, None)  # it is new, so nothing used it before
        elif own == "-" and last in lost:
            touched[name] = True
    return touched, missed


def _owners(code: FileCode, count: int) -> list[str]:
    """The innermost definition at each line, from line 1 on; "" for none."""
    owners = [""] * (count + 1)
    for name, place in sorted(code.definitions.items(), key=lambda item: (item[1].start, "." in item[0])):  # fmt: skip
        for at in range(max(place.start, 1), min(place.end, count) + 1):
            owners[at] = name
    return owners


def _around(code: FileCode, name: str, here: int, indent: int) -> str:
    """What a line with this indent would stand in, when it came after line here."""
    while name and here == (place := code.definitions[name]).end:
        if place.kind != "value" and indent > place.indent:
            break
        name = name.rpartition(".")[0]
    return name


def _start(hunk: Hunk, own: str) -> int:
    for line in hunk.lines:
        number = line.new if own == "+" else line.old
        if number is not None:
            return number
    return 1


def _place(
    hunk: Hunk, lines: list[str], spots: dict[str, list[int]]
) -> tuple[str, int] | None:
    """Which side of a hunk the file holds ("+" after the change, "-" before it), and by how many
    lines it moved. None: neither."""
    sides = {
        own: [line.text for line in hunk.lines if line.kind in (" ", own)]
        for own in "+-"
    }
    # The longer side first: it can hold the other one, never the other way round.
    order = sorted(sides.items(), key=lambda item: -len(item[1]))
    for own, side in order:
        at = _start(hunk, own) - 1
        if side and lines[at : at + len(side)] == side:
            return own, 0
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
            return own, min((at - first for at in found), key=abs)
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
