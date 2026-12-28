"""Which function uses which, in the Python files of a project.

Some uses stay unseen: names put together at run time, and methods of objects whose class the text
does not show. A method that only one class has is taken to be meant wherever its name stands, and
marked as not sure.
"""

from __future__ import annotations

import math
import time
from collections import defaultdict
from collections.abc import Iterable
from pathlib import Path

from cli.code_scan import FileCode, Import

_MAX_HOPS = 6  # how often a name may be passed on from file to file
_MAX_VISITS = 200  # files that are asked for one name
_MAX_MEANINGS = 5  # of one imported name
_PLAIN = frozenset(
    {"object", "ABC", "Protocol", "Generic"}
)  # bases without methods of use
_MAX_SPECIAL = 5  # methods like __init__ of one class that list all its users
_MAX_OWNERS = 20  # classes with a method of the same name
# Methods that every string, list, file and so on has say nothing about whose they are.
_COMMON = frozenset(
    name
    for kind in (str, bytes, list, dict, set, int, float, Path, BaseException)
    for name in dir(kind)
) | {
    "close",
    "read",
    "write",
    "flush",
    "start",
    "run",
    "send",
    "wait",
    "submit",
    "result",
}

Symbol = tuple[
    str, str
]  # the file, and the function, "Class.method", class or constant in it


class Links:
    """Who uses what across files. users[symbol] = {who uses it: is that sure}.

    gone: what is no longer there. It is found only where nothing else has the name. After the
    time `end` the rest is left out, and cut is set."""

    def __init__(
        self,
        files: dict[str, FileCode],
        gone: Iterable[Symbol] = (),
        end: float = math.inf,
    ) -> None:
        self.cut = False
        self._end = end
        self._gone: dict[str, set[str]] = defaultdict(set)
        for path, name in gone:
            self._gone[path].add(name)
        self.files = {**{path: FileCode() for path in self._gone}, **files}
        self.users: dict[Symbol, dict[Symbol, bool]] = defaultdict(dict)
        # Where a module can be: first what is there, then what was.
        self._places = [
            (set(paths), {"/".join(path.split("/")[:at]) for path in paths for at in range(path.count("/") + 1)})
            for paths in (files, self._gone.keys() - files.keys())
        ]  # fmt: skip
        self._roots = self._find_roots()
        self._methods: dict[str, list[Symbol]] = defaultdict(list)
        for path, code in self.files.items():
            for name in {**code.definitions, **dict.fromkeys(self._gone.get(path, ()))}:
                if "." in name:
                    self._methods[name.split(".")[1]].append((path, name))
        self._modules: dict[tuple[str, int, str], str | None] = {}
        self._origins: dict[Symbol, list[Symbol]] = {}
        self._stars: dict[str, list[str]] = {}
        self._meant: dict[tuple[str, str, str], tuple[list[tuple[str, str]], bool]] = {}
        for path, code in files.items():
            known = self._classes_in_reach(path)
            for who, words in code.uses:
                if self.late():
                    return
                self._link((path, who), words, known)

    def late(self) -> bool:
        """If the time is up. What is asked for after that is not complete."""
        self.cut = self.cut or time.monotonic() > self._end
        return self.cut

    def _find_roots(self) -> list[str]:
        """The folders that imports can start from."""
        roots = {"", "src"}
        for folder in self._places[0][1] | self._places[1][1]:
            if f"{folder}/__init__.py" in self.files:
                above = folder.rpartition("/")[0]
                if f"{above}/__init__.py" not in self.files:
                    roots.add(above)
            elif folder.endswith("/src"):
                roots.add(folder)
        return sorted(roots, key=len)

    def _module(self, path: str, dots: int, name: str) -> str | None:
        """Where a module is, without its ending: "src/cli/review". None: not in this project."""
        key = (path.rpartition("/")[0], dots, name)
        if key not in self._modules:
            self._modules[key] = self._find_module(*key)
        return self._modules[key]

    def _find_module(self, folder: str, dots: int, name: str) -> str | None:
        inner = name.replace(".", "/")
        if dots:
            above = folder.split("/") if folder else []
            if dots - 1 > len(above):
                return None
            starts = ["/".join(above[: len(above) - dots + 1])]
        else:
            near = [root for root in self._roots if f"{folder}/".startswith(f"{root}/")]
            starts = [*reversed(near), *self._roots]
            if f"{folder}/__init__.py" not in self.files:
                starts.append(folder)  # a script finds what lies next to it
        for paths, folders in self._places:
            for start in starts:
                place = "/".join(part for part in (start, inner) if part)
                if place in folders or not paths.isdisjoint(_module_files(place)):
                    return place
        return None

    def _file(self, place: str) -> str | None:
        for paths, _ in self._places:
            for path in _module_files(place):
                if path in paths:
                    return path
        return None

    def _is_module(self, place: str) -> bool:
        return bool(self._file(place)) or any(place in at for _, at in self._places)

    def _classes_in_reach(self, path: str) -> set[Symbol]:
        """The classes that a file defines or imports."""
        code = self.files[path]
        found = {
            (path, name) for name in (*code.definitions, *self._gone.get(path, ()))
        }
        for names in (code.imports, *code.inner.values()):
            for targets in names.values():
                for target in targets:
                    if self.late():
                        return found
                    found.update(self._imported(path, target))
        return found

    def _imported(self, path: str, target: Import) -> list[Symbol]:
        """Where the name of an import is defined. Nothing for a whole module."""
        dots, module, name = target
        place = self._module(path, dots, module) if name else None
        file = self._file(place) if place is not None else None
        return self.origins((file, name)) if file else []

    def has(self, symbol: Symbol) -> bool:
        return symbol[1] in self.files[symbol[0]].definitions

    def _had(self, symbol: Symbol) -> bool:
        return self.has(symbol) or symbol[1] in self._gone.get(symbol[0], ())

    def origins(self, symbol: Symbol) -> list[Symbol]:
        """Where a name is defined that a file can only pass on. More than one, when it depends
        on what is installed. The last place that is known, when it is defined nowhere."""
        if symbol[0] not in self.files:
            return [symbol]
        if symbol not in self._origins:
            self._origins[symbol] = self._find_origins(symbol)
        return self._origins[symbol]

    def _find_origins(self, symbol: Symbol) -> list[Symbol]:
        found: list[Symbol] = []
        was: list[Symbol] = []
        last = symbol
        seen: set[Symbol] = set()
        # (what, over how many files, came through import *)
        waiting = [(symbol, 0, False)]
        while waiting and len(seen) < _MAX_VISITS and len(found) < _MAX_MEANINGS:
            if self.late():
                break
            at, hops, by_star = waiting.pop()
            if at in seen or (by_star and found):
                continue
            seen.add(at)
            path, name = at
            code = self.files[path]
            if self.has(at):
                found.append(at)
            elif self._had(at):
                was.append(at)
            if hops == _MAX_HOPS:
                continue
            named = [
                (file, inner)
                for dots, module, inner in sorted(code.imports.get(name, ()))
                if inner and (place := self._module(path, dots, module)) is not None
                if (file := self._file(place))
            ]
            if named and not by_star:
                last = named[0]
            if not self.has(at):
                stars = reversed(self._star_files(path))
                waiting += [((file, name), hops + 1, True) for file in stars]
            waiting += [(target, hops + 1, by_star) for target in reversed(named)]
        return found or was[:1] or [last]

    def _star_files(self, path: str) -> list[str]:
        """The files of the project whose names import * brings here."""
        if path not in self._stars:
            places = [self._module(path, *star) for star in self.files[path].stars]
            files = [self._file(place) for place in places if place is not None]
            self._stars[path] = list(dict.fromkeys(filter(None, files)))[:_MAX_VISITS]
        return self._stars[path]

    def _link(self, user: Symbol, words: tuple[str, ...], known: set[Symbol]) -> None:
        path, first, rest = user[0], words[0], words[1:]
        if not first:
            return self._guess(user, rest, known)
        places, count = self._meanings(user, first)
        near = first in self.files[path].inner.get(user[1], {})
        own = not near and self._had((path, first))
        for place, name in places:
            words = (name, *rest) if name else rest
            self._follow(user, place, words, known, count + own == 1)
        if own:
            self._reach(user, (path, first), rest, known, not count)
        elif not count:
            for origin in (origins := self.origins((path, first))):
                if origin != (path, first):
                    self._reach(user, origin, rest, known, len(origins) == 1)

    def _meanings(self, user: Symbol, first: str) -> tuple[list[tuple[str, str]], int]:
        """What the imports of a file say that a name stands for: (module, name in it). And how
        many things that can be, with those from other packages."""
        path, code = user[0], self.files[user[0]]
        near = code.inner.get(user[1], {}).get(first)
        key = (path, user[1] if near else "", first)
        if key not in self._meant:
            targets = sorted(near or code.imports.get(first, ()))[:_MAX_MEANINGS]
            places = [(self._module(path, dots, module), name) for dots, module, name in targets]  # fmt: skip
            here = dict.fromkeys((place, name) for place, name in places if place is not None)  # fmt: skip
            others = sum(place is None for place, _ in places)
            self._meant[key] = (list(here), len(here) + others)
        return self._meant[key]

    def _follow(self, user: Symbol, place: str, words: tuple[str, ...], known: set[Symbol], sure: bool) -> None:  # fmt: skip
        """Goes from a module to what the words name in it."""
        symbols, rest, was = self._walk(place, words)
        for symbol in symbols:
            self._reach(user, symbol, rest, known, sure and len(symbols) == 1)
        for symbol in was:
            self._add(user, symbol, sure)

    def _walk(
        self, place: str, words: tuple[str, ...]
    ) -> tuple[list[Symbol], tuple[str, ...], list[Symbol]]:
        """What the words name, seen from a module, and the words after that. Then the names on the
        way that are gone, where a file of a package has the same name."""
        was: list[Symbol] = []
        for at, word in enumerate(words):
            file = self._file(place)
            deeper = f"{place}/{word}" if place else word
            symbols = self.origins((file, word)) if file else []
            if not any(map(self.has, symbols)) and self._is_module(deeper):
                was += filter(self._had, symbols)
                place = deeper
                continue
            return symbols, words[at + 1 :], was
        return [], (), was

    def may_inherit(self, owner: Symbol, name: str, hops: int = 0) -> bool:
        """If a class can have this from the classes it is based on. True for one from elsewhere."""
        path, _ = owner
        for words in self.files[path].classes.get(owner[1], ()):
            if words and words[-1] in _PLAIN:
                continue
            if self.late():
                return True
            bases = [(path, words[0])] if words and self.has((path, words[0])) else []
            for place, inner in (
                self._meanings((path, ""), words[0])[0] if words else ()
            ):
                bases += self._walk(place, (inner, *words[1:]) if inner else words[1:])[
                    0
                ]
            if not bases or hops == _MAX_HOPS:
                return True
            for base in bases:
                code = self.files[base[0]]
                own = f"{base[1]}.{name}"
                if (
                    base[1] not in code.classes
                    or own in code.definitions
                    or own in code.fields
                    or f"{base[1]}.__getattr__" in code.definitions
                    or self.may_inherit(base, name, hops + 1)
                ):
                    return True
        return False

    def _reach(self, user: Symbol, symbol: Symbol, rest: tuple[str, ...], known: set[Symbol], sure: bool) -> None:  # fmt: skip
        # A method names its class with self all the time; that says nothing.
        if user[0] != symbol[0] or not user[1].startswith(f"{symbol[1]}."):
            self._add(user, symbol, sure)
        if rest:
            method = (symbol[0], f"{symbol[1]}.{rest[0]}")
            if self._had(method):
                self._add(user, method, sure)
                rest = rest[1:]
            elif method[1] in self.files[method[0]].fields:
                rest = rest[1:]  # its own value, and no method of another class
            self._guess(user, rest, known)

    def _guess(self, user: Symbol, names: tuple[str, ...], known: set[Symbol]) -> None:
        for name in names:
            owners = self._methods.get(name, ())
            if len(owners) > _MAX_OWNERS:
                continue
            near = [
                (path, method)
                for path, method in owners
                if (path, method.split(".")[0]) in known
            ]
            if not near and name not in _COMMON:
                there = list(filter(self.has, owners)) or list(owners)
                near = there if len(there) == 1 else []
            for symbol in near:
                self._add(user, symbol, False)

    def _add(self, user: Symbol, symbol: Symbol, sure: bool) -> None:
        if user != symbol:
            users = self.users[symbol]
            users[user] = users.get(user, False) or sure

    def importers_of(self, symbols: set[Symbol]) -> dict[Symbol, dict[Symbol, bool]]:
        """Who imports them, used or not: an import of something that is gone fails."""
        found: dict[Symbol, dict[Symbol, bool]] = defaultdict(dict)
        for path, code in self.files.items():
            for who, names in (("", code.imports), *code.inner.items()):
                for targets in names.values():
                    for target in targets if symbols else ():
                        if self.late():
                            return found
                        for symbol in self._imported(path, target):
                            if symbol in symbols:
                                found[symbol][path, who] = True
        return found

    def users_of(
        self, symbol: Symbol, told: dict[Symbol, int] | None = None
    ) -> dict[Symbol, bool]:
        """Who uses it. Python calls methods like __init__ itself, for whoever uses the class.
        told: for how many methods the users of a class were given already; a few are enough."""
        found = dict(self.users.get(symbol, {}))
        path, name = symbol
        owner = (path, name.split(".")[0])
        told = {} if told is None else told
        if _is_called_by_python(name) and told.get(owner, 0) < _MAX_SPECIAL:
            told[owner] = told.get(owner, 0) + 1
            for user, sure in self.users.get(owner, {}).items():
                if user != symbol:
                    found[user] = found.get(user, False) or sure
        return found

    def reached_from(self, start: Iterable[Symbol]) -> set[Symbol]:
        """Everything these use, and what that uses, and so on."""
        used: dict[Symbol, list[Symbol]] = defaultdict(list)
        for symbol, users in self.users.items():
            for user in users:
                used[user].append(symbol)
        for path, code in self.files.items():
            for name in code.definitions:
                if _is_called_by_python(name):
                    used[path, name.split(".")[0]].append((path, name))
        seen = set(start)
        waiting = list(seen)
        while waiting:
            for symbol in used.get(waiting.pop(), ()):
                if symbol not in seen:
                    seen.add(symbol)
                    waiting.append(symbol)
        return seen


def _module_files(place: str) -> tuple[str, str]:
    return f"{place}.py", f"{place}/__init__.py" if place else "__init__.py"


def _is_called_by_python(name: str) -> bool:
    method = name.partition(".")[2]
    return method.startswith("__") and method.endswith("__")
