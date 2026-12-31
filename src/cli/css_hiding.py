"""Which elements an HTML page may hide: for sure by their own style, or by the page's style sheet
as far as plain selectors say so.

Text that is hidden can be meant for a machine that reads the page and not for the person who looks
at it. The style sheet is only a hint: another rule, a script or a wide window may show the element
after all. It needs only the standard library.
"""

from __future__ import annotations

import re
from collections.abc import Iterator

_STYLE = re.compile(
    r"<style\b([^<>]*)>(.*?)(?:</style\b|\Z)", re.IGNORECASE | re.DOTALL
)
_PRINT = re.compile(r"\bmedia\s*=\s*[\"']?\s*(?:only\s+)?print\b[^,]*$", re.IGNORECASE)
# Comments, texts, and marks around a style sheet for programs that are long gone.
_NOISE = re.compile(
    r"/\*.*?(?:\*/|\Z)|\"[^\"\n]*\"|'[^'\n]*'|<!--|-->|<!\[CDATA\[|\]\]>", re.DOTALL
)
_ESCAPE = re.compile(r"\\([0-9a-fA-F]{1,6})\s?")
_SIMPLE = re.compile(r"(\*|[a-z][\w-]*)?((?:[.#][\w-]+)*)", re.IGNORECASE)
_STEP = re.compile(r"[.#][\w-]+")
_SHOWS = re.compile(
    r"(?:^|[;\s])(display|visibility|content-visibility)\s*:\s*([\w-]+)\s*(!\s*important)?",
    re.IGNORECASE,
)
_BRACE = re.compile(r"[{}]")
_MAX_RULES = 5_000
_MAX_TRIES = 3_000_000  # comparisons for one page
_DISPLAYS = re.compile(
    r"none|block|inline|flex|grid|contents|flow|list-item|ruby|table|initial|unset|revert|inherit|-webkit-|-ms-"
)
_VISIBLE = frozenset(("visible", "auto", "initial", "unset", "revert", "inherit"))

Order = tuple[
    bool, tuple[int, int, int], int
]  # important, how exact, and which came last


class Hiding:
    def __init__(self, page: str) -> None:
        # what an element must have -> for each property: how strong, and if it hides
        self._rules: dict[str, list[tuple[frozenset[str], str, Order, bool]]] = {}
        self._tries = 0
        self.cut = False  # if the style sheet was too large to look at all of it
        count = 0
        for style in _STYLE.finditer(page):
            if _PRINT.search(style[1]):
                continue
            for selectors, body in _blocks(_clean(style[2])):
                found = list(_said(body))
                for selector in selectors.split(",") if found else ():
                    needs = _needs(selector.strip())
                    count += bool(needs)
                    self.cut |= count > _MAX_RULES
                    if not needs or self.cut:
                        continue
                    exact = tuple(
                        sum(one[0] == mark for one in needs) for mark in "#.<"
                    )
                    key = min(needs)  # any of them: it only makes the search short
                    for name, hides, important in found:
                        rule = needs, name, (important, exact, count), hides
                        self._rules.setdefault(key, []).append(rule)

    def hides(self, tag: str, attrs: dict[str, str]) -> bool:
        """If the element's own style hides it."""
        return any(_own_style(attrs).values())

    def may_hide(self, tag: str, attrs: dict[str, str]) -> bool:
        """If the page's style sheet hides the element, unless something shows it after all."""
        self.cut |= self._tries > _MAX_TRIES
        if not self._rules or tag in ("html", "body") or self._tries > _MAX_TRIES:
            return False  # the whole page is only hidden until its script runs
        has = {
            f"<{tag}",
            "<*",
            *(f".{name}" for name in attrs.get("class", "").split()),
        }
        if "id" in attrs:
            has.add(f"#{attrs['id']}")
        best: dict[str, tuple[Order, bool]] = {}
        for key in has:
            rules = self._rules.get(key, ())
            self._tries += len(rules)
            for needs, name, order, hides in rules:
                if needs <= has and (name not in best or order >= best[name][0]):
                    best[name] = order, hides
        own = _own_style(attrs)
        return any(
            hides
            for name, (order, hides) in best.items()
            if order[0] or name not in own
        )


def _own_style(attrs: dict[str, str]) -> dict[str, bool]:
    if "style" not in attrs:
        return {}
    return {name: hides for name, hides, _ in _said(_clean(attrs["style"]))}


def _clean(css: str) -> str:
    return _ESCAPE.sub(_letter, _NOISE.sub(" ", css))


def _letter(match: re.Match[str]) -> str:
    code = int(match[1], 16)
    return chr(code) if 0 < code < 0x110000 else " "


def _blocks(css: str) -> Iterator[tuple[str, str]]:
    """The rules that always hold. Those inside of @media and the like may be for a printer, and
    those inside of another rule are for selectors with several steps."""
    at = 0
    while (start := css.find("{", at)) >= 0:
        head = re.split("[;}]", css[at:start])[-1].strip()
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
        hides = value in ("none", "hidden", "collapse")
        known = (
            _DISPLAYS.match(value) if name == "display" else hides or value in _VISIBLE
        )
        if not known:
            continue  # a browser passes over it too
        yield name, hides, bool(found[3])


def _needs(selector: str) -> frozenset[str]:
    """What an element must have to be meant. Empty for a selector that is not a plain one."""
    found = _SIMPLE.fullmatch(selector)
    if not selector or not found:
        return frozenset()
    tag = [f"<{found[1].lower()}"] if found[1] else []
    return frozenset((*tag, *_STEP.findall(found[2])))
