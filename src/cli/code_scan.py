"""What one Python file defines, imports and uses. The code is only parsed, never run."""

from __future__ import annotations

import ast
import warnings
from collections.abc import Iterator
from dataclasses import dataclass, field

MAX_PARSED_CHARS = 300_000  # Python needs minutes and gigabytes for some larger files
_MAX_WORDS = 8  # of a.b.c...
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef)
Span = tuple[int, int]  # the first and the last line
Import = tuple[int, str, str]  # dots before the module, module, name in it or ""


@dataclass
class FileCode:
    """What one file defines, imports and uses. Knows nothing about other files."""

    # A name can be defined more than once: for each system, or as a property and its setter.
    definitions: dict[str, list[Span]] = field(default_factory=dict)
    # Name -> the words of each base class, () for one that is not a plain name.
    classes: dict[str, set[tuple[str, ...]]] = field(default_factory=dict)
    fields: set[str] = field(default_factory=set)  # "Class.name" for its values
    values: set[str] = field(default_factory=set)  # definitions that are only a value
    imports: dict[str, set[Import]] = field(default_factory=dict)
    # Imports inside a function or class count only there.
    inner: dict[str, dict[str, set[Import]]] = field(default_factory=dict)
    stars: dict[tuple[int, str], None] = field(default_factory=dict)
    # (who uses it, the words of a.b.c). The first word is "" for an object nothing is known of.
    uses: set[tuple[str, tuple[str, ...]]] = field(default_factory=set)


@dataclass(frozen=True)
class _Part:
    """A piece of a file whose uses belong to one name."""

    who: str
    nodes: list[ast.AST]
    own_scope: bool = False
    owner: str = ""  # the class of a method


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
    parts = [part for node in statements(tree.body) for part in _define(code, node)]
    code.values -= {part.who for part in parts if part.own_scope} | code.classes.keys()
    for part in parts:
        _import(code, part)
    for part in parts:
        _use(code, part)
    return code


def statements(body: list[ast.stmt]) -> Iterator[ast.stmt]:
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


def _define(code: FileCode, node: ast.stmt) -> Iterator[_Part]:
    if isinstance(node, FUNCTIONS):
        code.definitions.setdefault(node.name, []).append(span_of(node))
        yield _Part(node.name, [node], own_scope=True)
    elif isinstance(node, ast.ClassDef):
        code.definitions.setdefault(node.name, []).append(span_of(node))
        code.classes.setdefault(node.name, set()).update(map(_base, node.bases))
        if node.decorator_list:  # @dataclass and others can write it
            code.fields.add(f"{node.name}.__init__")
        yield _Part(node.name, [*node.bases, *node.keywords, *node.decorator_list])
        for part in statements(node.body):
            if isinstance(part, FUNCTIONS):
                name = f"{node.name}.{part.name}"
                code.definitions.setdefault(name, []).append(span_of(part))
                yield _Part(name, [part], own_scope=True, owner=node.name)
            else:
                code.fields.update(f"{node.name}.{name}" for name in _targets(part))
                yield _Part(node.name, _heads(part), own_scope=True)
    else:
        names = _targets(node)
        for name in names:
            code.definitions.setdefault(name, []).append(span_of(node))
        code.values.update(names)
        yield _Part(names[0] if names else "", _heads(node))


def _base(node: ast.AST) -> tuple[str, ...]:
    if isinstance(node, ast.Subscript):  # Base[int]
        node = node.value
    words: list[str] = []
    while isinstance(node, ast.Attribute):
        words.append(node.attr)
        node = node.value
    return (node.id, *reversed(words)) if isinstance(node, ast.Name) else ()


def _targets(node: ast.stmt) -> list[str]:
    """The names that a statement gives a value, also those in a, b = 1, 2."""
    waiting: list[ast.expr | None] = [getattr(node, "target", None)]
    if isinstance(node, ast.Assign):
        waiting = list(reversed(node.targets))
    elif isinstance(node, ast.With):
        waiting = [item.optional_vars for item in reversed(node.items)]
    names: dict[str, None] = {}
    while waiting:
        target = waiting.pop()
        if isinstance(target, ast.Name):
            names[target.id] = None
        elif isinstance(target, (ast.Tuple, ast.List)):
            waiting += reversed(target.elts)
        elif isinstance(target, ast.Starred):
            waiting.append(target.value)
    return list(names)


def _heads(node: ast.stmt) -> list[ast.AST]:
    """The statement without those inside it, which are looked at one by one."""
    if isinstance(node, ast.If):
        return [node.test]
    if isinstance(node, ast.With):
        return list(node.items)
    if isinstance(node, (ast.Try, ast.TryStar)):
        return [handler.type for handler in node.handlers if handler.type]
    return [node]


def span_of(node: ast.stmt) -> Span:
    above = [at.lineno for at in getattr(node, "decorator_list", [])]
    return min([node.lineno, *above]), node.end_lineno or node.lineno


def _import(code: FileCode, part: _Part) -> None:
    names = code.inner.setdefault(part.who, {}) if part.own_scope else code.imports
    for root in part.nodes:
        for node in ast.walk(root):
            if isinstance(node, ast.Import):
                for name in node.names:
                    word = name.asname or name.name.split(".")[0]
                    module = name.name if name.asname else word
                    names.setdefault(word, set()).add((0, module, ""))
            elif isinstance(node, ast.ImportFrom):
                for name in node.names:
                    if name.name == "*":
                        code.stars[node.level, node.module or ""] = None
                    else:
                        found = (node.level, node.module or "", name.name)
                        names.setdefault(name.asname or name.name, set()).add(found)


def _use(code: FileCode, part: _Part) -> None:
    me = ""
    if part.owner and isinstance(method := part.nodes[0], FUNCTIONS):
        first = [*method.args.posonlyargs, *method.args.args][:1]
        me = first[0].arg if first and first[0].arg in ("self", "cls") else ""
    # Each with the names that mean something else where it stands.
    waiting: list[tuple[ast.AST, frozenset[str]]]
    waiting = [(node, frozenset()) for node in part.nodes]
    while waiting:
        node, local = waiting.pop()
        if isinstance(node, (*FUNCTIONS, ast.Lambda)):
            inside = _inside(node, local)
            body = [node.body] if isinstance(node, ast.Lambda) else node.body
            waiting += [(child, inside) for child in body]
            waiting += [(child, local) for child in _around(node)]
            continue
        words: list[str] = []
        is_set = isinstance(getattr(node, "ctx", None), ast.Store)
        while isinstance(node, ast.Attribute):
            words.append(node.attr)
            node = node.value
        if isinstance(node, ast.Name):
            words.append(node.id)
        else:
            if words:
                words.append("")
                waiting.append((node, local))
            else:
                waiting += [(child, local) for child in ast.iter_child_nodes(node)]
                continue
        words = words[: -_MAX_WORDS - 1 : -1]
        if me and words[0] == me and len(words) > 1:
            words[0] = part.owner
            if is_set:
                code.fields.add(".".join(words))
        elif words[0] in local:
            words[0] = ""
        if len(words) > 1 or words[0]:
            code.uses.add((part.who, tuple(words)))


def _around(node: ast.AST) -> list[ast.AST]:
    """What belongs to a function but is worked out outside it: decorators, defaults, types."""
    args: ast.arguments = node.args  # type: ignore[attr-defined]
    return [
        *getattr(node, "decorator_list", []),
        *args.defaults,
        *(default for default in args.kw_defaults if default),
        *(arg.annotation for arg in _all_args(args) if arg.annotation),
        *([node.returns] if getattr(node, "returns", None) else []),  # type: ignore[attr-defined]
        *getattr(node, "type_params", []),
    ]


def _all_args(args: ast.arguments) -> list[ast.arg]:
    more = [arg for arg in (args.vararg, args.kwarg) if arg]
    return [*args.posonlyargs, *args.args, *args.kwonlyargs, *more]


def _inside(function: ast.AST, local: frozenset[str]) -> frozenset[str]:
    """The names that mean something else inside this function than in the file."""
    names = {arg.arg for arg in _all_args(function.args)}  # type: ignore[attr-defined]
    shared: set[str] = set()  # with the file, or imported here
    body = function.body  # type: ignore[attr-defined]
    waiting = list(body) if isinstance(body, list) else [body]
    while waiting:
        node = waiting.pop()
        if isinstance(node, (*FUNCTIONS, ast.ClassDef)):
            names.add(node.name)
            continue
        if isinstance(node, ast.Lambda):
            continue
        if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Load):
            names.add(node.id)
        elif isinstance(node, (ast.ExceptHandler, ast.MatchAs, ast.MatchStar)):
            names.add(node.name or "")
        elif isinstance(node, ast.MatchMapping):
            names.add(node.rest or "")
        elif isinstance(node, ast.Global):
            shared.update(node.names)
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            shared.update(at.asname or at.name.split(".")[0] for at in node.names)
        waiting += ast.iter_child_nodes(node)
    return (local | names) - shared
