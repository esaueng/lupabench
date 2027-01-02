"""Whole jobs: a part is opened, edited step by step and saved, and its answer is known after every step.

A part is kept as its sizes. An edit is what a kernel is asked for and the sizes afterwards, from which the
volume, the area, the box and the test points follow by elementary geometry, with no kernel. Before one of the
edits the same is asked for with one change that makes it impossible, and once something slow is given up.
docs/jobs.md describes the format."""

import argparse
import copy
import hashlib
import math
from dataclasses import dataclass, replace
from decimal import Decimal, localcontext
from functools import cache
from pathlib import Path

import step_file
from features import CHAMFER, CORNER, FILLET, P, frustum
from parts import Part
from precision import records
from refusals import crossed, unclosed
from suites import SIDES, write_suite

FAMILIES = ("plate", "disc", "box", "file")
UP = (0, 0, 1)
TILT = math.sqrt(0.5)
# The slow request: so many holes along both ways, each cut on its own.
MANY = 40
# How far out the bolt holes of a disc are, as a part of its radius.
BOLTS = 0.66
# The impossible requests of docs/test-parts.md that edits of these parts can be.
REQUESTS = ("N3", "N4", "N5", "N1", "N2", "N7")
AFTER_MS = 100


@cache
def direction(angle):
    """Its cosine and its sine, rounded correctly. Those of `math` can end in another digit on another machine."""
    with localcontext(prec=50):
        x, term, parts = Decimal(angle), Decimal(1), [Decimal(0), Decimal(0)]
        for k in range(1, 80):
            parts[(k - 1) % 2] += term if (k - 1) % 4 < 2 else -term
            term *= x / k
        return tuple(map(float, parts))


@dataclass(frozen=True)
class Shape:
    """The sizes of a part. It stands on the plane z = 0."""

    high: float
    # A block goes from x0 to x1, and is `deep` along the second axis. Or it is a disc.
    x0: float = 0
    x1: float = 0
    deep: float = 0
    disc: float = 0
    # Rounds on the upright edges of the block, and a chamfer round the upper edge of the disc.
    corner: float = 0
    bevel: float = 0
    # A round hole is x, y and its radius. The second one is smaller.
    hole: tuple = None
    other: tuple = None
    # How many holes, how far from the middle, and their radius.
    ring: tuple = None
    # A round boss is x, y, its radius and the height of its top.
    boss: tuple = None
    post: tuple = None
    # From above: x, y, two sizes, the height of its floor, and the radius of its upright edges.
    pocket: tuple = None

    @property
    def free(self):
        """A place on the upper face where there is never anything else."""
        away, turn = (BOLTS * self.disc, 0.44) if self.disc else (0.4 * self.deep, P / 2)
        across, up = direction(turn)
        return away * across, away * up

    @property
    def top(self):
        return max([self.high] + [b[3] for b in (self.boss, self.post) if b])

    def above(self, x, y):
        """How high the part is there, holes apart."""
        for u, v, radius, top in filter(None, (self.boss, self.post)):
            if math.dist((x, y), (u, v)) < radius:
                return top
        if self.pocket:
            u, v, wide, deep, floor, _ = self.pocket
            if abs(x - u) < wide / 2 and abs(y - v) < deep / 2:
                return floor
        return self.high

    def rest(self, boss):
        """How far from its middle a place on the top of a boss is. There may be a hole through it."""
        x, y, radius, _ = boss
        inner = max([hole[2] for hole in (self.hole, self.other) if hole and hole[:2] == (x, y)], default=radius / 2)
        return (inner + radius) / 2

    def holes(self):
        """The name and the place of each round hole."""
        found = [(name, spot) for name in ("hole", "other") if (spot := getattr(self, name))]
        if self.ring:
            count, away, radius = self.ring
            turns = [direction(math.tau * k / count) for k in range(count)]
            found += [("ring", (away * x, away * y, radius)) for x, y in turns]
        return found


def draw(p, shape):
    """The steps of a part, and what is known about it."""
    s, high = p.s, shape.high
    p.shape = shape
    p.faces = dict.fromkeys(("plane", "cylinder", "cone"), 0)

    def more(volume, area, **faces):
        p.volume += volume
        p.area += area
        for kind, count in faces.items():
            p.faces[kind] += count

    def corners(x, y, wide, deep, low, high, c, way):
        """Rounds on the upright edges of a block (1) or of a pocket (-1)."""
        spots = [(i, j) for i in (-1, 1) for j in (-1, 1)]
        level = (low + high) / 2
        edges = [p.through(x + i * wide / 2, y + j * deep / 2, level) for i, j in spots]
        p.blend("round" if way > 0 else "corners", "fillet", c, *edges)
        lost, tall = 4 * CORNER * c * c, high - low
        # A pocket covers its floor again, so that the area above and below stays the same.
        more(-way * lost * tall, (2 * P - 8) * c * tall - 2 * lost * (way > 0), cylinder=4)
        off = FILLET * c * TILT
        for i, j in spots:
            spot = (x + i * (wide / 2 - off), y + j * (deep / 2 - off), level)
            p.beside(spot, (way * i, way * j, 0), 0.1 * FILLET * c)

    if shape.disc:
        r, c = shape.disc, shape.bevel
        p.extrude("disc", "new", 0, high, 2 * r)
        more(P * r * r * high, 2 * P * r * (r + high), plane=2, cylinder=1)
        p.lo, p.hi = (-r, -r, 0), (r, r, shape.top)
        p.walls(0, 0, (high - c) / 2, r, 1)
        if c:
            p.blend("bevel", "chamfer", c, p.through(0, r, high))
            volume, side = frustum(r, r - c, c)
            more(volume - P * r * r * c, side - 2 * P * r * c + P * ((r - c) ** 2 - r * r), cone=1)
            for i, j in SIDES:
                p.beside((i * (r - c / 2), j * (r - c / 2), high - c / 2), (i, j, 1), 0.1 * CHAMFER * c)
    else:
        wide, deep, x = shape.x1 - shape.x0, shape.deep, (shape.x0 + shape.x1) / 2
        p.extrude("block", "new", 0, high, wide, deep, x=x)
        more(wide * deep * high, 2 * (wide * deep + (wide + deep) * high), plane=6)
        p.lo, p.hi = (shape.x0, -deep / 2, 0), (shape.x1, deep / 2, shape.top)
        for i, j in SIDES:
            p.beside((x + i * wide / 2, j * deep / 2, high / 2), (i, j, 0), 0.1 * high)
        if shape.corner:
            corners(x, 0, wide, deep, 0, high, shape.corner, 1)
    p.beside((*shape.free, high), UP, 0.1 * s)
    if shape.pocket:
        x, y, wide, deep, floor, c = shape.pocket
        p.extrude("pocket", "cut", floor, high + s, wide, deep, x=x, y=y)
        tall = high - floor
        more(-wide * deep * tall, 2 * (wide + deep) * tall, plane=5)
        for i, j in SIDES:
            p.beside((x + i * wide / 2, y + j * deep / 2, high - tall / 2), (-i, -j, 0), 0.1 * s)
        p.beside((x, y, floor), UP, 0.1 * s)
        corners(x, y, wide, deep, floor, high, c, -1)
    for name in ("boss", "post"):
        if spot := getattr(shape, name):
            x, y, r, top = spot
            p.extrude(name, "join", high, top, 2 * r, x=x, y=y)
            more(P * r * r * (top - high), 2 * P * r * (top - high), plane=1, cylinder=1)
            p.walls(x, y, (high + top) / 2, r, 1)
            p.beside((x, y + shape.rest(spot), top), UP, 0.1 * min(r, top - high))
    for name, (x, y, r) in shape.holes():
        end = shape.above(x, y)
        if name != "ring" or not any(step["name"] == "ring" for step in p.steps):
            p.extrude(name, "cut", -s, shape.top + s, 2 * r, x=x, y=y)
        more(-P * r * r * end, 2 * P * r * (end - r), cylinder=1)
        p.walls(x, y, end / 2, r, -1)
    if shape.ring:
        p.ring("rings", ["ring"], math.tau / shape.ring[0], shape.ring[0])
    return p


def begin(family, s, raw):
    """The sizes that a job starts with."""
    dial = lambda k, low, high: s * (low + (high - low) * raw[k] / 255)
    high, side = dial(12, 8, 14), 1 if raw[13] % 2 else -1
    if family == "disc":
        r = dial(14, 26, 32)
        bore = (0, 0, dial(15, 3, 5))
        hub = (0, 0, dial(16, 8, 10), high + dial(17, 5, 10))
        ring = (4 + raw[18] % 4, BOLTS * r, dial(19, 1.5, 2.5))
        return Shape(high, disc=r, hole=bore, boss=hub, ring=ring, bevel=raw[20] % 2 * dial(21, 1, 2))
    block = dict(x0=-30 * s, x1=30 * s, deep=40 * s)
    if family == "box":
        high = dial(12, 16, 24)
        pocket = (0, 0, 44 * s, 26 * s, high * dial(14, 0.25, 0.35) / s, dial(15, 3, 6))
        drain = (dial(16, 11, 13), side * dial(17, 1, 4), dial(18, 2, 3))
        return Shape(high, **block, pocket=pocket, hole=drain, corner=raw[19] % 2 * dial(20, 3, 6))
    hole = (dial(14, 14, 17), side * dial(15, 2, 6), dial(16, 3, 4))
    if family == "file":
        other = (-dial(17, 14, 20), side * dial(18, 8, 12), dial(19, 1.5, 3))
        return Shape(high, **block, hole=hole, other=other if raw[20] % 4 else None)
    boss = (-dial(17, 16, 18), side * dial(18, 2, 5), dial(19, 4, 5), high + dial(20, 4, 8))
    pocket = (0, 0, 12 * s, 16 * s, 0.5 * high, dial(21, 1, 3))
    return Shape(high, **block, hole=hole, boss=boss, pocket=pocket, corner=dial(22, 2, 5))


def flat(f, s, raw):
    f["to"] = f["from"]


def crossing(f, s, raw):
    crossed(f, None, None, s, raw)


def gaping(f, s, raw):
    unclosed(f, None, None, s, raw)


def swallowing(f, s, raw):
    """A cut around the whole part."""
    f["profiles"][0]["profile"]["outer"]["segments"][0]["radius"] = 200 * s


def edits(group, variant, shape, turn=0):
    """What the part has room for. Each has the features to ask for, the sizes after it, and changes of one feature that
    make it impossible: the request's id in docs/test-parts.md, which feature, and new values for it or a function.
    With another `turn` the amounts are others."""
    raw, s = (start := Part(group, variant)).raw, Part(group, variant).s
    high, found = shape.high, {}
    share = lambda k, *values: values[(raw[k] + turn) % len(values)]
    side = 1 if raw[13] % 2 else -1

    def offer(name, do, wrong, **after):
        part = Part(group, variant)
        do(part)
        found[name] = part.steps, replace(shape, **after), wrong

    nothing = [start.through(100 * s, 0, high / 2)]
    # A side of the block, or the lower face of the disc. That is neither a hole nor a round, and no edge.
    plain = [start.through(*shape.free, 0) if shape.disc else start.through(shape.x0, 0, high / 2)]
    gone = [("N5", 0, dict(faces=nothing)), ("N5", 0, dict(faces=[]))]
    sizes = lambda key: [("N2", 0, {key: 0.0}), ("N2", 0, {key: -s})]
    # Only with nothing on it that stands on the moved face, or that could stay behind.
    through = lambda *by: [("N4", 0, dict(by=start.way(*by)))] if shape.top == high else []

    # The upper face. A chamfer stays in its plane, so it gets wider or narrower.
    by = share(0, 1.5, -1.5, 2, -1) * s
    if shape.bevel:
        by = share(0, 0.5, -0.4) * shape.bevel
    bevel = shape.bevel + by if shape.bevel else 0
    lift = lambda p: p.move((0, 0, by), p.through(*shape.free, high))
    offer("level", lift, through(0, 0, -1.2 * high) + gone, high=high + by, bevel=bevel)
    if not shape.disc:
        # A side, with the rounds beside it.
        out = share(1, 4, -3, 7, -2) * s
        pull = lambda p: p.move((out, 0, 0), p.through(shape.x1, 0, high / 2))
        far = through(1.2 * (shape.x0 - shape.x1), 0, 0)
        offer("stretch", pull, far + gone, x1=shape.x1 + out)
        spots = [(x, y) for x in (shape.x0, shape.x1) for y in (-shape.deep / 2, shape.deep / 2)]
        wide = [("N3", 0, dict(radius=share(2, 0.51, 0.6, 1) * shape.deep))]
        if c := shape.corner:
            new, slant = share(3, 0.6, 1.3, 0.8, 1.2) * c, c * (1 - TILT)
            inside = [(x + math.copysign(slant, -x), y + math.copysign(slant, -y)) for x, y in spots]
            again = lambda p: p.resize("fillet", new, *(p.through(*spot, high / 2) for spot in inside))
            offer("rounder", again, wide + sizes("radius") + [("N5", 0, dict(faces=plain))], corner=new)
            away = lambda p: p.delete(*(p.through(*spot, high / 2) for spot in inside))
            offer("sharp", away, gone, corner=0)
        else:
            new = share(3, 2, 3, 5) * s
            ease = lambda p: p.blend("round", "fillet", new, *(p.through(*spot, high / 2) for spot in spots))
            beside = [("N5", 0, dict(edges=plain))]
            offer("round", ease, wide + sizes("radius") + beside, corner=new)
    elif c := shape.bevel:
        new, on = share(3, 0.6, 1.3) * c, (0, shape.disc - c / 2, high - c / 2)
        deep = [("N3", 0, dict(distance=share(2, 1.01, 1.2, 2) * high))]
        cone = lambda p: p.resize("chamfer", new, p.through(*on))
        offer("rebevel", cone, deep + sizes("distance") + [("N5", 0, dict(faces=plain))], bevel=new)
        offer("sharp", lambda p: p.delete(p.through(*on)), gone, bevel=0)
    else:
        new = share(3, 1, 1.5, 2) * s
        deep = [("N3", 0, dict(distance=share(2, 1.01, 1.2, 2) * high))]
        cone = lambda p: p.blend("bevel", "chamfer", new, p.through(0, shape.disc, high))
        beside = [("N5", 0, dict(edges=plain))]
        offer("bevel", cone, deep + sizes("distance") + beside, bevel=new)
    if spot := shape.hole:
        x, y, r = spot
        wall = lambda p, x=x, y=y, r=r: p.through(x, y - r, shape.above(x, y) / 2)
        new = share(4, 0.7, 1.2, 0.85, 1.15) * r
        wider = lambda p: p.resize("hole", new, wall(p))
        offer("wider", wider, sizes("radius") + [("N5", 0, dict(faces=plain)), gone[0]], hole=(x, y, new))
        if not shape.disc:
            dx, dy = share(5, 0, 1, 2) * s, share(6, 3, -2, 2, -3) * s
            offer("aside", lambda p: p.move((dx, dy, 0), wall(p)), gone, hole=(x + dx, y + dy, r))
        offer("filled", lambda p: p.delete(wall(p)), gone, hole=None)
    if shape.other:
        x, y, r = shape.other
        offer("fewer", lambda p: p.delete(p.through(x, y - r, shape.above(x, y) / 2)), gone, other=None)
    elif not shape.disc:
        x, y, r = share(7, -13, -12) * s, side * 4 * s, share(8, 1.5, 2, 2.5) * s
        if shape.pocket and shape.boss:
            x, y = 17 * s, -side * 13 * s
        drill = lambda p: p.extrude("drill", "cut", -s, shape.top + s, 2 * r, x=x, y=y)
        offer("drill", drill, [("N7", 0, swallowing), ("N2", 0, flat)], other=(x, y, r))
    if shape.ring:
        count, away, r = shape.ring
        walls = lambda p: [p.through(x * (1 - r / away), y * (1 - r / away), high / 2) for _, (x, y, _) in rings]
        rings, new = [hole for hole in shape.holes() if hole[0] == "ring"], share(8, 0.7, 1.25) * r
        bolts = lambda p: p.resize("hole", new, *walls(p))
        offer("bolts", bolts, sizes("radius") + [("N5", 0, dict(faces=plain))], ring=(count, away, new))
        offer("unbolted", lambda p: p.delete(*walls(p)), gone, ring=None)
    if shape.boss:
        x, y, r, top = shape.boss
        level, end = (high + top) / 2, (x, y + shape.rest(shape.boss), top)
        up, new = share(9, 2, -1.5, 4) * s, share(10, 1.15, 0.85) * r
        taller = lambda p: p.move((0, 0, up), p.through(*end))
        offer("taller", taller, gone, boss=(x, y, r, top + up))
        offer("stouter", lambda p: p.resize("hole", new, p.through(x, y - r, level)), sizes("radius"), boss=(x, y, new, top))
        if not shape.disc:
            faces = lambda p: (p.through(x, y - r, level), p.through(*end))
            dx, dy = share(5, -2, 1, 2) * s, share(6, -1, 2, 1, -2) * s
            offer("shift", lambda p: p.move((dx, dy, 0), *faces(p)), gone, boss=(x + dx, y + dy, r, top))
            offer("bared", lambda p: p.delete(*faces(p)), gone, boss=None)
    if not shape.post and not shape.disc and not (shape.pocket and not shape.boss):
        x, y, r, top = -20 * s, -side * 13 * s, share(9, 2, 3) * s, high + share(10, 3, 5) * s
        stand = lambda p: p.extrude("post", "join", high, top, 2 * r, x=x, y=y)
        offer("post", stand, [("N2", 0, flat)], post=(x, y, r, top))
    if shape.pocket:
        x, y, wide, deep, floor, c = shape.pocket
        down, new = share(11, 0.8, 1.2, 0.9, 1.1) * floor, share(3, 0.6, 1.2, 1.4) * c
        bottom = lambda p: p.move((0, 0, down - floor), p.through(x, y + 0.4 * deep, floor))
        offer("deeper", bottom, gone, pocket=(x, y, wide, deep, down, c))
        level, slant = (high + floor) / 2, c * (1 - TILT)
        reach = [(x + i * (wide / 2 - slant), y + j * (deep / 2 - slant)) for i in (-1, 1) for j in (-1, 1)]
        rounds = lambda p: p.resize("fillet", new, *(p.through(*spot, level) for spot in reach))
        tight = [("N3", 0, dict(radius=share(2, 0.51, 0.7, 1) * min(wide, deep)))]
        wrong = tight + sizes("radius") + [("N5", 0, dict(faces=plain))]
        offer("rolling", rounds, wrong, pocket=(x, y, wide, deep, floor, new))
    elif not shape.disc:
        # Two features. In half of the impossible twins the first one can still be done.
        wide, deep, floor, c = 12 * s, 14 * s, share(11, 0.4, 0.5, 0.6) * high, share(3, 1, 2, 3) * s

        def dent(p):
            p.extrude("dent", "cut", floor, shape.top + s, wide, deep)
            spots = [(i * wide / 2, j * deep / 2) for i in (-1, 1) for j in (-1, 1)]
            p.blend("corners", "fillet", c, *(p.through(*spot, (high + floor) / 2) for spot in spots))

        tight = ("N3", 1, dict(radius=share(2, 0.51, 0.7, 1) * wide))
        wrong = [tight, ("N1", 0, crossing), ("N2", 1, dict(radius=0.0)), ("N1", 0, gaping)]
        offer("dent", dent, wrong, pocket=(0, 0, wide, deep, floor, c))
    return found


def slow(group, variant, shape):
    """A grid of holes in the lower face, below everything else, and the part with them."""
    part, s = Part(group, variant), Part(group, variant).s
    # In a disc between the bore and the bolts, and else in the middle.
    size, away = (6 if shape.disc else 10) * s, 0.42 * shape.disc
    x, y = (away * part for part in direction(P / shape.ring[0] if shape.ring else 0))
    pitch, r, deep = size / MANY, 0.3 * size / MANY, 0.1 * shape.high
    first = (x - (size - pitch) / 2, y - (size - pitch) / 2)
    part.extrude("speck", "cut", -s, deep, 2 * r, x=first[0], y=first[1])
    part.row("specks", ["speck"], ((pitch, 0, 0), MANY), ((0, pitch, 0), MANY))
    after = draw(Part(group, variant), shape)
    after.volume -= MANY**2 * P * r * r * deep
    after.area += MANY**2 * 2 * P * r * deep
    after.faces["cylinder"] += MANY**2
    after.faces["plane"] += MANY**2
    return part.steps, after


def impossible(features, change, s, raw):
    """The same features, with one that cannot be done."""
    _, index, new = change
    features = copy.deepcopy(features)
    if callable(new):
        new(features[index], s, raw)
    else:
        features[index].update(new)
    return features


def expected(p):
    """What a kernel has to return."""
    # A cyclic permutation of the axes keeps the order of each pair of bounds.
    bounds = dict(min=p.at(*p.lo), max=p.at(*p.hi))
    return dict(
        volume=p.volume, area=p.area, bbox=bounds, witnesses=p.points, clearance=p.clear, shells=p.shells
    )


def story(group, family, variant):
    """The steps of a job, each with the part after it, and the STEP file that it starts from, if any."""
    start = Part(group, variant)
    raw, s, number = start.raw, start.s, int(group.rsplit("-", 1)[1]) // len(FAMILIES)
    shape, used, steps = begin(family, s, raw), set(), []
    file = None
    if family == "file":
        file = step_file.part(start.at, start.way, shape)
    steps.append((dict(type="start"), draw(Part(group, variant), shape)))

    def go(**step):
        steps.append((step, draw(Part(group, variant), shape)))

    # What is slow comes at the start, in the middle or at the end, and so does the first saving.
    order = ["edit", "twin", "edit"]
    order.insert(raw[23] % 4, "cancel")
    order.insert(1 + raw[24] % 3 if family == "file" else 0, "save")
    for k, kind in enumerate(order):
        if kind == "save":
            go(type="save")
            go(type="reopen")
            continue
        if kind == "cancel":
            features, after = slow(group, variant, shape)
            steps.append((dict(type="cancel", name="specks", features=features, after_ms=AFTER_MS), after))
            continue
        found = {name: edit for name, edit in edits(group, variant, shape).items() if name not in used}
        if kind == "twin":
            # The kinds of request take turns, as far as the part has room for them.
            changes = [(name, change) for name, edit in found.items() for change in edit[2]]
            asked = {change[0] for _, change in changes}
            turn = next(r for r in REQUESTS[number % len(REQUESTS) :] + REQUESTS if r in asked)
            changes = [(name, change) for name, change in changes if change[0] == turn]
            name, change = changes[raw[31] % len(changes)]
            go(type="refuse", name=name, features=impossible(found[name][0], change, s, raw[11:13]), request=turn)
        else:
            name = list(found)[raw[25 + k] % len(found)]
        used.add(name)
        features, shape, _ = found[name]
        go(type="edit", name=name, features=features)
    go(type="save")
    return steps, file


def case(key, group, family, variant, tell=story):
    """A job, and the STEP file that lies beside it, if any."""
    (_, start), *steps = (told := tell(group, family, variant))[0]
    file = told[1] and told[1].encode()
    if file:
        begin = dict(file=hashlib.sha256(file).hexdigest())
    else:
        begin = dict(history=dict(format="lupabench.history/3", id=key, features=start.steps))
    document = dict(
        format="lupabench.job/1",
        id=key,
        start=dict(begin, expected=expected(start)),
        steps=[
            dict(step, expected=expected(part)) if step["type"] in ("edit", "cancel") else step
            for step, part in steps
        ],
        parameters=dict(group=group, family=family, variant=variant, scale=start.s),
    )
    return document, file


def jobs(groups, seed, families=FAMILIES, tell=story, kind="job"):
    """Each job with its id, and the file beside it."""
    files = {}

    def build(key, group, family, variant):
        document, files[key] = case(key, group, family, variant, tell)
        return document

    for key, data in records(groups, seed, families, build, kind):
        yield key, data, files.pop(key)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--groups", type=int, default=80)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    source = f"lupabench-jobs/1 seed={a.seed}"
    print(write_suite(a.output, "job", source, "Apache-2.0", jobs(a.groups, a.seed)), "cases written")
