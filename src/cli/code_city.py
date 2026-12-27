"""Draws a code map as a city in SVG: folders are districts, files are blocks. No library."""

from __future__ import annotations

import math
from dataclasses import dataclass, field
from xml.sax.saxutils import escape

from cli.code_map import CodeMap, FileFacts, cells, fit
from cli.review import plain

MAX_BLOCKS = 3000
_WIDTH, _HEIGHT = 1200, 700
_SIDE = 100.0  # the city's ground, before it is scaled to the picture
_MAX_DEPTH = 8  # folders below that are drawn as one
_YAW, _PITCH = 0.7, 0.62
_SIN, _COS = math.sin(_YAW), math.cos(_YAW)
_LOW, _HIGH = math.sin(_PITCH), math.cos(_PITCH)
_COLORS = ("#0e3d7e", "#1757ac", "#2370cd", "#338ced", "#6aabf1", "#9dc8f7", "#cce3fd")
_STEPS = (3, 6, 10, 16, 26, 50)  # complexity from which the next color starts
_GROUND = ("#141922", "#1b212c", "#222a37")
_FONT = "font-family='-apple-system,Segoe UI,Helvetica,Arial,sans-serif'"


@dataclass
class _Node:
    """A folder with children, or a file."""

    name: str
    file: FileFacts | None = None
    children: dict[str, _Node] = field(default_factory=dict)
    weight: float = 0.0


@dataclass(frozen=True)
class _Rect:
    x: float
    y: float
    w: float
    h: float


@dataclass(frozen=True)
class _Block:
    rect: _Rect
    height: float
    file: FileFacts


@dataclass(frozen=True)
class _Ground:
    rect: _Rect
    depth: int
    name: str


def draw(found: CodeMap) -> str:
    """The SVG text. The same files always give the same picture."""
    files = sorted(found.files, key=lambda file: (-file.lines, file.path))[:MAX_BLOCKS]
    tallest = max((file.commits for file in files), default=0) or 1
    shapes: list[_Block | _Ground] = []
    _place(_tree(files, found.name), _Rect(0, 0, _SIDE, _SIDE), 0, tallest, shapes)
    points = [point for shape in shapes for point in _corners(shape)]
    left, right = min(x for x, _ in points), max(x for x, _ in points)
    top, bottom = min(y for _, y in points), max(y for _, y in points)
    scale = min((_WIDTH - 60) / (right - left), (_HEIGHT - 120) / (bottom - top))
    move_x = (_WIDTH - (right - left) * scale) / 2 - left * scale
    move_y = 64 + (_HEIGHT - 120 - (bottom - top) * scale) / 2 - top * scale

    def at(x: float, y: float, z: float = 0) -> tuple[float, float]:
        px, py = _project(x, y, z)
        return px * scale + move_x, py * scale + move_y

    lines = sum(file.lines for file in found.files)
    title = f"{fit(plain(found.name), 60, keep_end=True)}: {len(found.files):,} files, {lines:,} lines"
    if len(files) < len(found.files):
        title += f" (the {len(files):,} largest are drawn)"
    if found.cut:
        title += " (not everything was read)"
    out = [
        f"<svg xmlns='http://www.w3.org/2000/svg' viewBox='0 0 {_WIDTH} {_HEIGHT}' role='img'>",
        f"<title>{_xml(title)}</title>",
        f"<rect width='{_WIDTH}' height='{_HEIGHT}' rx='14' fill='#0b0d11'/>",
        _text(28, 38, title, "#e8ebf1", weight=600, size=18),
        "<g stroke-linejoin='round' stroke-width='.6'>",
    ]
    for shape in shapes:
        out.append(
            _ground(shape, at) if isinstance(shape, _Ground) else _block(shape, at)
        )
    out.append("</g>")
    out += _labels(shapes, at)
    out += _legend(found.since)
    out.append("</svg>\n")
    return "\n".join(out)


def _tree(files: list[FileFacts], name: str) -> _Node:
    root = _Node(name)
    for file in files:
        *folders, last = file.path.split("/")
        if len(folders) > _MAX_DEPTH:
            folders, last = (
                folders[:_MAX_DEPTH],
                "/".join([*folders[_MAX_DEPTH:], last]),
            )
        size, node = max(file.lines, 25), root
        node.weight += size
        for folder in folders:
            # A trailing slash keeps a folder apart from a file that had its name before.
            node = node.children.setdefault(folder + "/", _Node(folder))
            node.weight += size
        node.children[last] = _Node(last, file, weight=size)
    return root


def _place(
    node: _Node, rect: _Rect, depth: int, tallest: int, out: list[_Block | _Ground]
) -> None:
    """Puts a node and what is in it on the ground, the farthest first, as it must be drawn."""
    gap = 0.12 if node.file else max(0.25, 0.8 - depth * 0.25)
    gap = min(gap, rect.w / 5, rect.h / 5)
    rect = _Rect(rect.x + gap, rect.y + gap, rect.w - 2 * gap, rect.h - 2 * gap)
    if node.file:
        out.append(_Block(rect, 0.5 + 30 * node.file.commits / tallest, node.file))
        return
    out.append(_Ground(rect, depth, node.name))
    children = sorted(
        node.children.values(), key=lambda child: (-child.weight, child.name)
    )
    _split(children, rect, depth + 1, tallest, out)


def _split(
    nodes: list[_Node],
    rect: _Rect,
    depth: int,
    tallest: int,
    out: list[_Block | _Ground],
) -> None:
    """Halves the ground by weight until every node has its own piece."""
    if len(nodes) == 1:
        return _place(nodes[0], rect, depth, tallest, out)
    total = sum(node.weight for node in nodes)
    count, first = 1, nodes[0].weight
    while count < len(nodes) - 1 and first + nodes[count].weight / 2 < total / 2:
        first += nodes[count].weight
        count += 1
    share = first / total
    if rect.w >= rect.h:
        one = _Rect(rect.x, rect.y, rect.w * share, rect.h)
        two = _Rect(rect.x + one.w, rect.y, rect.w - one.w, rect.h)
    else:
        one = _Rect(rect.x, rect.y, rect.w, rect.h * share)
        two = _Rect(rect.x, rect.y + one.h, rect.w, rect.h - one.h)
    # Seen from this corner, what has the smaller x or y is behind.
    _split(nodes[:count], one, depth, tallest, out)
    _split(nodes[count:], two, depth, tallest, out)


def _project(x: float, y: float, z: float) -> tuple[float, float]:
    return x * _COS - y * _SIN, (x * _SIN + y * _COS) * _LOW - z * _HIGH


def _corners(shape: _Block | _Ground) -> list[tuple[float, float]]:
    r, z = shape.rect, shape.height if isinstance(shape, _Block) else 0
    return [_project(x, y, z) for x in (r.x, r.x + r.w) for y in (r.y, r.y + r.h)]


def _ground(shape: _Ground, at) -> str:  # type: ignore[no-untyped-def]
    r = shape.rect
    corners = (
        at(r.x, r.y),
        at(r.x + r.w, r.y),
        at(r.x + r.w, r.y + r.h),
        at(r.x, r.y + r.h),
    )
    return f"<path d='{_path(corners)}' fill='{_GROUND[min(shape.depth, 2)]}' stroke='#2b3443'/>"


def _block(shape: _Block, at) -> str:  # type: ignore[no-untyped-def]
    r, z, file = shape.rect, shape.height, shape.file
    x, y = r.x + r.w, r.y + r.h
    color = _COLORS[sum(file.complexity >= step for step in _STEPS)]
    east = (at(x, r.y), at(x, y), at(x, y, z), at(x, r.y, z))
    south = (at(r.x, y), at(x, y), at(x, y, z), at(r.x, y, z))
    roof = (at(r.x, r.y, z), at(x, r.y, z), at(x, y, z), at(r.x, y, z))
    about = f"{plain(file.path)}: {file.lines:,} lines, {file.commits:,} commits, complexity {file.complexity}"
    return (
        f"<g><title>{_xml(about)}</title>"
        f"<path d='{_path(east)}' fill='{_shade(color, 0.62)}'/>"
        f"<path d='{_path(south)}' fill='{_shade(color, 0.8)}'/>"
        f"<path d='{_path(roof)}' fill='{color}' stroke='{_shade(color, 0.85)}'/></g>"
    )


def _labels(shapes: list[_Block | _Ground], at) -> list[str]:  # type: ignore[no-untyped-def]
    """The names of the files that stand out and of the large top folders, where there is room."""
    blocks = [
        shape for shape in shapes if isinstance(shape, _Block) and shape.file.commits
    ]
    hot = sorted(blocks, key=lambda block: (-block.file.heat, block.file.path))[:3]
    top = [shape for shape in shapes if isinstance(shape, _Ground) and shape.depth == 1]
    top = sorted(top, key=lambda ground: -ground.rect.w * ground.rect.h)[:14]
    names = [
        (
            block.file.path.rsplit("/", 1)[-1],
            at(*_middle(block.rect), block.height),
            "#f3c969",
        )
        for block in hot
    ]
    names += [
        (
            ground.name + "/",
            at(_middle(ground.rect)[0], ground.rect.y + ground.rect.h),
            "#e8ebf1",
        )
        for ground in top
    ]
    out: list[str] = []
    used: list[tuple[float, float, float]] = []
    for name, (x, y), color in names:
        name = fit(plain(name), 24)
        half = cells(name) * 4.2 + 8
        if any(
            abs(x - ox) < half + other and abs(y - oy) < 24 for ox, oy, other in used
        ):
            continue
        used.append((x, y, half))
        out.append(
            f"<rect x='{x - half:.1f}' y='{y - 11:.1f}' width='{2 * half:.1f}' height='22' rx='6' "
            "fill='#0b0d11' fill-opacity='.82'/>"
            + _text(x, y + 5, name, color, "middle", 600)
        )
    return out


def _middle(rect: _Rect) -> tuple[float, float]:
    return rect.x + rect.w / 2, rect.y + rect.h / 2


def _legend(since: str) -> list[str]:
    y = _HEIGHT - 21
    text = (
        f"Ground: lines · Height: commits since {plain(since)[:40]} · Color: complexity"
    )
    start = _WIDTH - 28 - 60 - len(_COLORS) * 26
    out = [_text(28, y, text), _text(start - 8, y, "simple", anchor="end")]
    out += [
        f"<rect x='{start + at * 26}' y='{y - 12}' width='24' height='14' rx='3' fill='{color}'/>"
        for at, color in enumerate(_COLORS)
    ]
    out.append(_text(_WIDTH - 28, y, "complex", anchor="end"))
    return out


def _text(
    x: float, y: float, text: str, color: str = "#b4bcc9", anchor: str = "start", weight: int = 400, size: int = 14
) -> str:  # fmt: skip
    return (
        f"<text x='{x:.1f}' y='{y:.1f}' {_FONT} font-size='{size}' font-weight='{weight}' "
        f"text-anchor='{anchor}' fill='{color}'>{_xml(text)}</text>"
    )


def _path(points: tuple[tuple[float, float], ...]) -> str:
    return "M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in points) + "Z"


def _shade(color: str, by: float) -> str:
    return "#" + "".join(
        f"{round(int(color[at : at + 2], 16) * by):02x}" for at in (1, 3, 5)
    )


def _xml(text: str) -> str:
    return escape(text, {"'": "&#39;", '"': "&quot;"})
