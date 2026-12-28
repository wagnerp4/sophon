"""Which function uses which, in the Python files of a project.

The code is only parsed, never run or imported, so some uses stay unseen: names put together at run
time, and methods of objects whose class the text does not show. A method that only one class has is
taken to be meant wherever its name stands, and marked as not sure.
"""

from __future__ import annotations

import ast
import warnings
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path

MAX_PARSED_CHARS = 300_000  # Python needs minutes and gigabytes for some larger files
_MAX_HOPS = 6  # how often a name may be passed on from file to file
_MAX_WORDS = 8  # of a.b.c...
_MAX_MEANINGS = 5  # of one imported name
_MAX_OWNERS = 20  # classes with a method of the same name
_FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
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


@dataclass(frozen=True)
class Definition:
    start: int
    end: int
    indent: int
    kind: str = "value"  # or "function" or "class"


@dataclass
class FileCode:
    """What one file defines, imports and uses. Knows nothing about other files."""

    definitions: dict[str, Definition] = field(default_factory=dict)
    # What a name in this file stands for: (dots before the module, module, name in it or "").
    imports: dict[str, set[tuple[int, str, str]]] = field(default_factory=dict)
    stars: list[tuple[int, str]] = field(default_factory=list)
    # (who uses it, the words of a.b.c). The first word is "" for an object nothing is known of.
    uses: set[tuple[str, tuple[str, ...]]] = field(default_factory=set)


def parse(text: str) -> ast.Module | None:
    """The tree of a Python file, or None when this Python version cannot read it."""
    if len(text) > MAX_PARSED_CHARS:
        return None
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")  # about the code that is read, not Sophon's
            return ast.parse(text)
    except (SyntaxError, ValueError, RecursionError, MemoryError):
        return None


def scan(text: str) -> FileCode | None:
    """What a file defines and uses. None: it cannot be parsed."""
    tree = parse(text)
    if tree is None:
        return None
    code = FileCode()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for name in node.names:
                word = name.asname or name.name.split(".")[0]
                module = name.name if name.asname else word
                code.imports.setdefault(word, set()).add((0, module, ""))
        elif isinstance(node, ast.ImportFrom):
            for name in node.names:
                if name.name == "*":
                    code.stars.append((node.level, node.module or ""))
                else:
                    found = (node.level, node.module or "", name.name)
                    code.imports.setdefault(name.asname or name.name, set()).add(found)
    for node in _statements(tree.body):
        _define(code, node)
    return code


def _statements(body: list[ast.stmt]) -> Iterator[ast.stmt]:
    """The statements of a file or class, also those under an if, try or with."""
    waiting = list(reversed(body))
    while waiting:
        node = waiting.pop()
        yield node
        if isinstance(node, (ast.If, ast.Try, ast.TryStar, ast.With)):
            inner = [
                *node.body,
                *getattr(node, "orelse", []),
                *getattr(node, "finalbody", []),
            ]
            for handler in getattr(node, "handlers", []):
                inner += handler.body
            waiting += reversed(inner)


def _define(code: FileCode, node: ast.stmt) -> None:
    if isinstance(node, _FUNCTIONS):
        code.definitions[node.name] = _place(node)
        _use(code, node.name, [node], node)
    elif isinstance(node, ast.ClassDef):
        code.definitions[node.name] = _place(node)
        _use(code, node.name, [*node.bases, *node.keywords, *node.decorator_list])
        for part in _statements(node.body):
            if isinstance(part, _FUNCTIONS):
                name = f"{node.name}.{part.name}"
                code.definitions[name] = _place(part)
                _use(code, name, [part], part, owner=node.name)
            else:
                _use(code, node.name, _heads(part))
    else:
        targets = (
            node.targets
            if isinstance(node, ast.Assign)
            else [getattr(node, "target", None)]
        )
        names = [target.id for target in targets if isinstance(target, ast.Name)]
        for name in names:
            code.definitions.setdefault(name, _place(node))
        _use(code, names[0] if names else "", _heads(node))


def _heads(node: ast.stmt) -> list[ast.AST]:
    """The statement without those inside it, which are looked at one by one."""
    if isinstance(node, ast.If):
        return [node.test]
    if isinstance(node, ast.With):
        return list(node.items)
    if isinstance(node, (ast.Try, ast.TryStar)):
        return [handler.type for handler in node.handlers if handler.type]
    return [node]


def _place(node: ast.stmt) -> Definition:
    first = min(
        [node.lineno, *(at.lineno for at in getattr(node, "decorator_list", []))]
    )
    kind = "class" if isinstance(node, ast.ClassDef) else "value"
    if isinstance(node, _FUNCTIONS):
        kind = "function"
    return Definition(first, node.end_lineno or node.lineno, node.col_offset, kind)


def _use(
    code: FileCode,
    who: str,
    nodes: Iterable[ast.AST],
    function: ast.FunctionDef | ast.AsyncFunctionDef | None = None,
    owner: str = "",
) -> None:
    local, me = _own_names(function, code) if function else (set(), "")
    for root in nodes:
        inner: set[int] = set()  # the a.b in a.b.c
        for node in ast.walk(root):
            if id(node) in inner:
                continue
            words: list[str] = []
            while isinstance(node, ast.Attribute):
                words.append(node.attr)
                node = node.value
                inner.add(id(node))
            if isinstance(node, ast.Name):
                words.append(node.id)
            elif words:
                words.append("")
            else:
                continue
            words = words[: -_MAX_WORDS - 1 : -1]
            if owner and words[0] == me and len(words) > 1:
                words[0:1] = [owner]
            elif words[0] in local:
                words[0] = ""
            if len(words) > 1 or words[0]:
                code.uses.add((who, tuple(words)))


def _own_names(
    function: ast.FunctionDef | ast.AsyncFunctionDef, code: FileCode
) -> tuple[set[str], str]:
    """The names that mean something else inside this function, and what it calls its object."""
    names: set[str] = set()
    shared: set[str] = set()
    for node in ast.walk(function):
        if isinstance(node, ast.arg):
            names.add(node.arg)
        elif isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            names.add(node.id)
        elif isinstance(node, ast.Global):
            shared.update(node.names)
    first = [*function.args.posonlyargs, *function.args.args][:1]
    me = first[0].arg if first and first[0].arg in ("self", "cls") else ""
    return names - shared - {name for name in names if name in code.imports}, me


class Links:
    """Who uses what across files. users[symbol] = {who uses it: is that sure}."""

    def __init__(self, files: dict[str, FileCode]) -> None:
        self.files = files
        self.users: dict[Symbol, dict[Symbol, bool]] = defaultdict(dict)
        self._folders = {"/".join(path.split("/")[:at]) for path in files for at in range(path.count("/") + 1)}  # fmt: skip
        self._roots = self._find_roots()
        self._methods: dict[str, list[Symbol]] = defaultdict(list)
        for path, code in files.items():
            for name in code.definitions:
                if "." in name:
                    self._methods[name.split(".")[1]].append((path, name))
        self._modules: dict[tuple[str, int, str], str | None] = {}
        for path, code in files.items():
            known = self._classes_in_reach(path)
            for who, words in code.uses:
                self._link((path, who), words, known)

    def _find_roots(self) -> list[str]:
        """The folders that imports can start from."""
        roots = {"", "src"}
        for folder in self._folders:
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
            starts = [*reversed(near), *self._roots, folder]
        for start in starts:
            place = "/".join(part for part in (start, inner) if part)
            if self._file(place) or place in self._folders:
                return place
        return None

    def _file(self, place: str) -> str | None:
        for path in (f"{place}.py", f"{place}/__init__.py" if place else "__init__.py"):
            if path in self.files:
                return path
        return None

    def _classes_in_reach(self, path: str) -> set[Symbol]:
        """The classes that a file defines or imports."""
        code = self.files[path]
        found = {(path, name) for name in code.definitions}
        for targets in code.imports.values():
            for dots, module, name in targets:
                place = self._module(path, dots, module)
                file = place is not None and self._file(place)
                if file and name:
                    found.add(self._origin((file, name)))
        return found

    def _origin(self, symbol: Symbol) -> Symbol:
        """Where a name is defined that a file only passes on."""
        for _ in range(_MAX_HOPS):
            path, name = symbol
            code = self.files[path]
            if name in code.definitions:
                break
            passed = [
                (file, inner)
                for dots, module, inner in sorted(code.imports.get(name, ()))
                if inner and (place := self._module(path, dots, module)) is not None
                if (file := self._file(place))
            ]
            passed += [
                (file, name)
                for dots, module in code.stars
                if (place := self._module(path, dots, module)) is not None
                if (file := self._file(place)) and name in self.files[file].definitions
            ]
            if not passed:
                break
            symbol = passed[0]
        return symbol

    def _link(self, user: Symbol, words: tuple[str, ...], known: set[Symbol]) -> None:
        path, code = user[0], self.files[user[0]]
        first, rest = words[0], words[1:]
        if first in code.imports:
            for dots, module, name in sorted(code.imports[first])[:_MAX_MEANINGS]:
                place = self._module(path, dots, module)
                if (
                    place is not None
                ):  # else another package, whose objects are not ours
                    self._follow(user, place, (name, *rest) if name else rest, known)
        elif first in code.definitions:
            self._reach(user, (path, first), rest, known)
        elif first:
            origin = self._origin((path, first))
            if origin != (path, first):
                self._reach(user, origin, rest, known)
        else:
            self._guess(user, rest, known)

    def _follow(
        self, user: Symbol, place: str, words: tuple[str, ...], known: set[Symbol]
    ) -> None:
        """Goes from a module to what the words name in it."""
        for at, word in enumerate(words):
            file = self._file(place)
            deeper = f"{place}/{word}" if place else word
            symbol = self._origin((file, word)) if file else None
            defined = symbol and symbol[1] in self.files[symbol[0]].definitions
            if not defined and (self._file(deeper) or deeper in self._folders):
                place = deeper
                continue
            if symbol:
                self._reach(user, symbol, words[at + 1 :], known)
            return

    def _reach(self, user: Symbol, symbol: Symbol, rest: tuple[str, ...], known: set[Symbol]) -> None:  # fmt: skip
        # A method names its class with self all the time; that says nothing.
        if user[0] != symbol[0] or not user[1].startswith(f"{symbol[1]}."):
            self._add(user, symbol, True)
        if rest:
            method = (symbol[0], f"{symbol[1]}.{rest[0]}")
            if method[1] in self.files[method[0]].definitions:
                self._add(user, method, True)
                rest = rest[1:]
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
            if not near and len(owners) == 1 and name not in _COMMON:
                near = list(owners)
            for symbol in near:
                self._add(user, symbol, False)

    def _add(self, user: Symbol, symbol: Symbol, sure: bool) -> None:
        if user != symbol:
            users = self.users[symbol]
            users[user] = users.get(user, False) or sure

    def users_of(self, symbol: Symbol) -> dict[Symbol, bool]:
        """Who uses it. Python calls methods like __init__ itself, for whoever uses the class."""
        found = dict(self.users.get(symbol, {}))
        path, name = symbol
        if _is_called_by_python(name):
            for user, sure in self.users.get((path, name.split(".")[0]), {}).items():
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


def _is_called_by_python(name: str) -> bool:
    method = name.partition(".")[2]
    return method.startswith("__") and method.endswith("__")
