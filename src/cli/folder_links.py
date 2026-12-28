"""The uses between the folders of a project as a graph: its circles, and what a change adds."""

from __future__ import annotations

from collections import defaultdict, deque
from collections.abc import Collection, Iterable, Iterator

from cli.change_impact import is_test
from cli.code_links import Links

MAX_UNITS = 200  # of one folder; more are neither listed nor lined up with care
HERE = ""  # the name of the unit for the files that lie in the folder itself

Place = tuple[str, str, str, str]  # file, who in it, the file it uses, what in that
Pair = tuple[str, str]  # the unit that uses, the unit that is used
Way = tuple[str, Pair]  # a pair in the folder where both units lie
Arrows = dict[Pair, list[Place]]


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


def _uses(links: Links) -> Iterator[tuple[Place, bool, Way | None]]:
    """Every use outside tests: if it is sure, and between which units. None: in one folder."""
    known: dict[Pair, Way | None] = {}
    for (used, what), users in links.users.items():
        if is_test(used):
            continue
        for (user, who), sure in users.items():
            if user == used or is_test(user):
                continue
            if (user, used) not in known:
                known[user, used] = _parting(user, used)
            yield (user, who, used, what), sure, known[user, used]


def arrows_of(links: Links) -> dict[str, Arrows]:
    """Folder -> its arrows. Only uses that are sure: a guess must not blame anyone."""
    found: dict[str, Arrows] = defaultdict(lambda: defaultdict(list))
    for place, sure, way in _uses(links):
        if sure and way is not None:
            found[way[0]][way[1]].append(place)
    return found


class News:
    """What a change adds. fresh: the arrows that were not there. closing: the ones to name for
    circles that were not there; without them, no circle is left that the change brings.

    Code can move, so an arrow is the same as before also when it was there under other names."""

    def __init__(
        self,
        after: dict[str, Arrows] | None = None,
        files: Collection[str] = (),
        before: Links | None = None,
        origins: dict[str, list[str]] | None = None,
        links: Links | None = None,
    ) -> None:
        self.fresh: set[Way] = set()
        self.closing: set[Way] = set()
        if after is None or before is None or links is None:
            return
        self._origins = origins or {}
        # (user, who, what) -> the file that is used -> the arrow
        self._places: dict[tuple[str, str, str], dict[str, Way]] = defaultdict(dict)
        self._was: set[Way] = set()
        all_ways: dict[str, set[Pair]] = defaultdict(set)
        for place, sure, way in _uses(before):
            # A guess at the object of a method says little; it must not hide what is new.
            if way is None or not (sure or "." not in place[3]):
                continue
            user, who, used, what = place
            self._places[user, who, what][used] = way
            all_ways[way[0]].add(way[1])
            if sure:
                self._was.add(way)
        # What was not sure then can be sure now. That does not make it new.
        circular = _all_circular(all_ways)
        there, was_there = _parts(files), _parts(before.files)
        for folder, arrows in after.items():
            old: set[Pair] = set()  # in a circle already
            circles = _circles(all_ways.get(folder, ()))
            circle = {name: at for at, names in enumerate(circles) for name in names}
            fresh: set[Pair] = set()
            for pair, places in arrows.items():
                if links.late():
                    return
                way = (folder, pair)
                came = {at for place in places for at in self._came_from(place)}
                known = way in self._was
                # A file can take its circle along. For a folder that was there without it, or in
                # another one, that is new; a folder that is new itself only got the code.
                together = pair[0] in circle and circle[pair[0]] == circle.get(pair[1])
                both = all(_path_of(folder, name) in was_there for name in pair)
                past = {way} if known else came if together or not both else set()
                if not circular.isdisjoint(past):
                    old.add(pair)
                if not known and not any(
                    _is_renamed(at, way, there, was_there) for at in came
                ):
                    fresh.add(pair)
            self.fresh |= {(folder, pair) for pair in fresh}
            if links.late():
                return
            self.closing |= {(folder, pair) for pair in _closing(arrows, old, fresh, links)}  # fmt: skip

    def _came_from(self, place: Place) -> Iterator[Way]:
        """The arrows that this use belonged to before the change."""
        user, who, used, what = place
        origins = self._origins.get(used)
        for old_user in self._origins.get(user, (user,)):
            ways = self._places.get((old_user, who, what), {})
            for old_used in (used,) if origins is None else ways.keys() & origins:
                if old_used in ways:
                    yield ways[old_used]


def _parts(files: Iterable[str]) -> set[str]:
    """The folders with code, and for files that lie in one itself the folder with a slash."""
    found: set[str] = set()
    for file in files:
        if not is_test(file):
            folder = file.rpartition("/")[0]
            found.add(f"{folder}/")
            while folder and folder not in found:
                found.add(folder)
                folder = folder.rpartition("/")[0]
    return found


def _path_of(folder: str, unit: str) -> str:
    """A unit as _parts() writes it."""
    return f"{folder}/{unit}".lstrip("/") if unit else f"{folder}/"


def _is_renamed(old: Way, new: Way, there: set[str], was_there: set[str]) -> bool:
    """If both ends of an arrow are what they were, or only got another name or place."""
    for name, now in zip(old[1], new[1], strict=True):
        one, two = _path_of(old[0], name), _path_of(new[0], now)
        if one != two and (one in there or two in was_there):
            return False
    return True


def _closing(arrows: Arrows, old: set[Pair], fresh: set[Pair], links: Links) -> set[Pair]:  # fmt: skip
    """The arrows to name for the circles that are new. old: arrows whose code was in a circle
    before. fresh: arrows that were not there; one can be both, when a file moves elsewhere."""
    count = _weights(arrows, fresh)
    circles = _circles(arrows)
    back = {pair for circle in circles for pair in _backwards(circle, arrows, count)}
    # The way of most uses decides, and what was there outweighs what is new.
    named = (_inside(circles, arrows) & fresh & back) - old
    left = set(arrows) - named

    def rank(pair: Pair) -> tuple[bool, bool, bool, int, Pair]:
        return pair not in fresh, pair in old, pair not in back, count[pair], pair

    while new := _inside(_circles(left), left) - old:
        if links.late():
            break
        # One circle that is left. It cannot be all old, so there is an arrow to name in it.
        first = min(new, key=rank)
        circle = [first, *_path(first[1], first[0], left)]
        best = min(circle, key=rank)
        named.add(best)
        left.discard(best)
    return named


def _path(start: str, end: str, arrows: Iterable[Pair]) -> list[Pair]:
    """The arrows of a shortest way from one unit to another."""
    uses: dict[str, list[str]] = defaultdict(list)
    for user, used in sorted(arrows):
        uses[user].append(used)
    came = {start: start}
    waiting = deque([start])
    while waiting and end not in came:
        name = waiting.popleft()
        for used in uses.get(name, ()):
            if used not in came:
                came[used] = name
                waiting.append(used)
    found = []
    while end != start:
        found.append((came[end], end))
        end = came[end]
    return found


def _weights(arrows: Arrows, fresh: Collection[Pair]) -> dict[Pair, int]:
    """How much an arrow counts. One that was there outweighs all that are new."""
    most = sum(len(places) for places in arrows.values()) + 1
    return {pair: len(places) + (most if fresh and pair not in fresh else 0) for pair, places in arrows.items()}  # fmt: skip


def _circles(arrows: Iterable[Pair]) -> list[list[str]]:
    """The units that use each other, directly or through others. Each group in the order of names."""
    uses: dict[str, list[str]] = defaultdict(list)
    users: dict[str, list[str]] = defaultdict(list)
    for user, used in sorted(arrows):
        uses[user].append(used)
        users[used].append(user)
    line: list[str] = []  # each one after all that it uses, apart from circles
    seen: set[str] = set()
    for start in list(uses):
        if start in seen:
            continue
        seen.add(start)
        waiting = [(start, iter(uses[start]))]
        while waiting:
            name, rest = waiting[-1]
            following = next((at for at in rest if at not in seen), None)
            if following is None:
                line.append(name)
                waiting.pop()
            else:
                seen.add(following)
                waiting.append((following, iter(uses.get(following, ()))))
    found, done = [], set()
    for start in reversed(line):
        if start in done:
            continue
        done.add(start)
        circle, open_ones = [], [start]
        while open_ones:
            name = open_ones.pop()
            circle.append(name)
            for user in users.get(name, ()):
                if user not in done:
                    done.add(user)
                    open_ones.append(user)
        if len(circle) > 1:
            found.append(sorted(circle))
    return found


def _inside(circles: list[list[str]], arrows: Iterable[Pair]) -> set[Pair]:
    """The arrows that are part of a circle."""
    circle = {name: at for at, names in enumerate(circles) for name in names}
    return {pair for pair in arrows if pair[0] in circle and circle[pair[0]] == circle.get(pair[1])}  # fmt: skip


def _all_circular(ways: dict[str, set[Pair]]) -> set[Way]:
    return {(folder, pair) for folder, pairs in ways.items() for pair in _inside(_circles(pairs), pairs)}  # fmt: skip


def _backwards(circle: list[str], arrows: Iterable[Pair], count: dict[Pair, int]) -> set[Pair]:  # fmt: skip
    """The arrows in a circle that go against the way of most uses."""
    names = set(circle)
    inner = {pair: count[pair] for pair in arrows if names.issuperset(pair)}
    place = {name: at for at, name in enumerate(_line_up(circle, inner))}
    return {(user, used) for user, used in inner if place[user] > place[used]}


def order(names: Collection[str], arrows: Arrows, fresh: Collection[Pair] = ()) -> tuple[set[Pair], dict[str, int]]:  # fmt: skip
    """The arrows against the way of most uses, and how far down each unit stands."""
    count = _weights(arrows, fresh)
    against = {pair for circle in _circles(arrows) for pair in _backwards(circle, arrows, count)}  # fmt: skip
    # What is left has no circle, so each unit can stand below all that use it.
    down: dict[str, list[str]] = defaultdict(list)
    users: dict[str, int] = defaultdict(int)
    for user, used in arrows:
        if (user, used) not in against:
            down[user].append(used)
            users[used] += 1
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


def _line_up(names: list[str], count: dict[Pair, int]) -> list[str]:
    """An order in which few uses go backwards. The best one would take too long to find."""
    lead: dict[str, int] = dict.fromkeys(names, 0)
    for (user, used), uses in count.items():
        lead[user] += uses
        lead[used] -= uses
    if len(names) > MAX_UNITS:
        return sorted(names, key=lambda name: (-lead[name], name))
    left = sorted(names)
    line: list[str] = []
    while left:
        first = max(left, key=lead.__getitem__)
        line.append(first)
        left.remove(first)
        for name in left:
            lead[name] += count.get((first, name), 0) - count.get((name, first), 0)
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
