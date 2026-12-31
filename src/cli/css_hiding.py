"""Which elements the style sheet inside an HTML page hides, as far as plain selectors say so.

Text that is hidden this way can be meant for a machine that reads the page and not for the person
who looks at it. What a style sheet of its own, a selector with several steps or a script hides is
not found. It uses only the standard library.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

_STYLE = re.compile(r"<style\b[^>]*>(.*?)(?:</style\b|\Z)", re.IGNORECASE | re.DOTALL)
_COMMENT = re.compile(r"/\*.*?(?:\*/|\Z)", re.DOTALL)
_ESCAPE = re.compile(r"\\([0-9a-fA-F]{1,6})\s?")
_SIMPLE = re.compile(r"(\*|[a-z][\w-]*)?((?:[.#][\w-]+)*)", re.IGNORECASE)
_STEP = re.compile(r"[.#][\w-]+")
_SHOWS = re.compile(
    r"(?:^|[;\s])(display|visibility|content-visibility)\s*:\s*([\w-]+)\s*(!\s*important)?",
    re.IGNORECASE,
)
_BRACE = re.compile(r"[{}]")
_MAX_RULES = 5_000

Order = tuple[
    bool, tuple[int, int, int], int
]  # important, how exact, and which came last


class Hiding:
    def __init__(self, page: str) -> None:
        # what an element must have -> for each property: how strong, and if it hides
        self._rules: dict[str, list[tuple[frozenset[str], str, Order, bool]]] = {}
        count = 0
        for style in _STYLE.finditer(page):
            for selectors, body in _blocks(_clean(style[1])):
                found = list(_said(body))
                for selector in selectors.split(",") if found else ():
                    needs = _needs(selector.strip())
                    count += bool(needs)
                    if not needs or count > _MAX_RULES:
                        continue
                    exact = tuple(
                        sum(one[0] == mark for one in needs) for mark in "#.<"
                    )
                    key = min(needs)  # any of them: it only makes the search short
                    for name, hides, important in found:
                        rule = needs, name, (important, exact, count), hides
                        self._rules.setdefault(key, []).append(rule)

    def hides(self, tag: str, attrs: dict[str, str]) -> bool:
        """If the element itself is hidden, by its own style or by the page's."""
        if not self._rules and "style" not in attrs:
            return False
        has = {
            f"<{tag}",
            "<*",
            *(f".{name}" for name in attrs.get("class", "").split()),
        }
        if "id" in attrs:
            has.add(f"#{attrs['id']}")
        best: dict[str, tuple[Order, bool]] = {}
        for key in has:
            for needs, name, order, hides in self._rules.get(key, ()):
                if needs <= has and (name not in best or order > best[name][0]):
                    best[name] = order, hides
        for name, hides, important in _said(_clean(attrs.get("style", ""))):
            if important or name not in best or not best[name][0][0]:
                best[name] = (important, (9, 9, 9), 0), hides
        return any(hides for _, hides in best.values())


def _clean(css: str) -> str:
    return _ESCAPE.sub(_letter, _COMMENT.sub(" ", css))


def _letter(match: re.Match[str]) -> str:
    code = int(match[1], 16)
    return chr(code) if 0 < code < 0x110000 else " "


def _blocks(css: str) -> Iterator[tuple[str, str]]:
    """The rules that always hold. Those inside of @media and the like may be for a printer, and
    those inside of another rule are for selectors with several steps."""
    at = 0
    while (start := css.find("{", at)) >= 0:
        head = css[at:start].rpartition(";")[2].strip()
        depth, end = 1, len(css)
        for brace in _BRACE.finditer(css, start + 1):
            depth += 1 if brace[0] == "{" else -1
            if not depth:
                end = brace.end()
                break
        if not head.startswith("@"):
            yield head, _own_part(css[start + 1 : end])
        at = end


def _own_part(body: str) -> str:
    """The body of a rule without the rules that are nested in it."""
    kept, depth = [], 0
    for piece in re.split(r"([{}])", body):
        if piece in ("{", "}"):
            depth += 1 if piece == "{" else -1
        elif depth <= 0:
            kept.append(piece)
    return ";".join(kept)


def _said(body: str) -> Iterator[tuple[str, bool, bool]]:
    """Each property that can hide: its name, if it does, and if it is marked as important."""
    for found in _SHOWS.finditer(body):
        name, value = found[1].lower(), found[2].lower()
        hides = (
            value == "none" if name == "display" else value in ("hidden", "collapse")
        )
        yield name, hides, bool(found[3])


def _needs(selector: str) -> frozenset[str]:
    """What an element must have to be meant. Empty for a selector that is not a plain one."""
    found = _SIMPLE.fullmatch(selector)
    if not selector or not found:
        return frozenset()
    tag = [f"<{found[1].lower()}"] if found[1] else []
    return frozenset((*tag, *_STEP.findall(found[2])))
