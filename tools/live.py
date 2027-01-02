"""Impossible requests to a part that is there already, each beside a possible twin.

A kernel has to refuse, keep its part as it was, and then do what the twin asks for. These are the requests of
`tools/refusals.py`, and those of `docs/test-parts.md`, group N, that only a finished part can be asked for: shells,
drafts, moved faces, and rounds, chamfers and holes that get another size. Every answer follows from the dimensions."""

import argparse
import math
from collections import namedtuple
from pathlib import Path

import refusals
from features import frustum
from jobs import TILT, UP, Shape, draw, expected
from parts import Part
from precision import records
from suites import SIDES, write_suite

DOWN = (0, 0, -1)
# How much of the room a possible size takes, and how far an impossible one goes beyond it.
SHARES = (0.05, 0.2, 0.5, 0.8)
OVER = (1.01, 1.1, 1.5, 3)
LIDS = ((), ("top",), ("top", "bottom"))

# What a part is before and after its possible twin, which adds its last feature, and what else that feature has
# when nobody can do it. `rebuilt` has the steps that make the finished part without an edit by faces.
Scene = namedtuple("Scene", "base start after features wrong rebuilt")


# The part before the requests of tools/refusals.py.


def known(part, features):
    """What follows from the sizes of a block, a disc or an L, and of a boss that stands on it or a hole through it."""
    first, *rest = features
    part.steps, frame = list(features), first["profiles"][0]["frame"]
    axes = list(zip(*(frame[k] for k in ("origin", "x", "y", "z"))))
    part.at = lambda u, v, h: [o + u * x + v * y + h * z for o, x, y, z in axes]
    low, high = first["from"], first["to"]
    tall, level, points = high - low, (high + low) / 2, refusals.corners(first)
    if points:
        walls = list(zip(points, points[1:] + points[:1]))
        section = sum(a[0] * b[1] - a[1] * b[0] for a, b in walls) / 2
        around, step = sum(math.dist(a, b) for a, b in walls), 0.1 * min(tall, *(math.dist(a, b) for a, b in walls))
        for a, b in walls:
            out = [(b[1] - a[1]) / math.dist(a, b), (a[0] - b[0]) / math.dist(a, b)]
            part.beside(((a[0] + b[0]) / 2, (a[1] + b[1]) / 2, level), (*out, 0), step)
        # Close to the middle of the first side, where nothing else stands.
        a, b = walls[0]
        free = (a[0] + b[0]) / 2, (a[1] + b[1]) / 2 + step
        spans = [(min(c), max(c)) for c in zip(*points)]
    else:
        r = refusals.outer(first)["segments"][0]["radius"]
        section, around, step, free = math.pi * r * r, math.tau * r, 0.1 * min(r, tall), (0, 0.5 * r)
        part.walls(0, 0, level, r, 1)
        spans = [(-r, r)] * 2
    for z, outward in ((low, DOWN), (high, UP)):
        part.beside((*free, z), outward, step)
    part.volume, part.area, top = section * tall, 2 * section + around * tall, high
    for feature in rest:
        r = refusals.outer(feature)["segments"][0]["radius"]
        if feature["operation"] == "join":
            top, more = feature["to"], feature["to"] - high
            part.volume += math.pi * r * r * more
            part.area += math.tau * r * more
            part.walls(0, 0, (top + high) / 2, r, 1)
        else:
            part.volume -= math.pi * r * r * tall
            part.area += math.tau * r * (tall - r)
            part.walls(0, 0, level, r, -1)
    part.lo, part.hi = (spans[0][0], spans[1][0], low), (spans[0][1], spans[1][1], top)
    return part


def standing(plate, feature, answer):
    """The answer of a plate with a part on it, from that of the part."""
    if feature["type"] == "revolve":
        # The sketch has radii and heights.
        foot = [u for u, v in refusals.corners(feature) if v == 0]
        contact = math.pi * (max(foot) ** 2 - min(foot) ** 2)
    else:
        contact = answer["volume"] / (feature["to"] - feature["from"])
    both = expected(plate)
    boxes = both["bbox"], answer["bbox"]
    return dict(
        volume=plate.volume + answer["volume"],
        area=plate.area + answer["area"] - 2 * contact,
        bbox={k: [pick(pair) for pair in zip(*(box[k] for box in boxes))] for k, pick in (("min", min), ("max", max))},
        witnesses=both["witnesses"] + answer["witnesses"],
        clearance=min(both["clearance"], answer["clearance"]),
        shells=1,
    )


def asked_again(key, group, family, variant, number):
    """A request of tools/refusals.py. What comes before the impossible feature is the part. Where nothing does, the
    feature is joined to a plate."""
    request, bases, _ = refusals.KINDS[family]
    # A ring lies half below the plane on which the plate ends.
    bases = [base for base in bases if base != "torus"]
    base, part = bases[number % len(bases)], Part(group, variant)
    pick = number // len(bases), part.raw[12]
    history, possible, made = refusals.pair(key, group, family, variant, base, pick)
    wrong, twin = history["features"], possible["history"]["features"]
    if made:
        return request, base, known(part, twin[:made]), (wrong, twin, possible["expected"]), None
    wide, thick = 40 * part.s, 4 * part.s
    part.extrude("plate", "new", -thick, 0, wide, wide)
    answer = standing(known(part, part.steps), twin[0], possible["expected"])
    wrong, twin = ([*part.steps, dict(fs[0], name="join", operation="join"), *fs[1:]] for fs in (wrong, twin))
    return request, base, part, (wrong, twin, answer), None


# Requests that only a finished part can be asked for.


class Place:
    """Where a part is, and how large it can be."""

    def __init__(self, group, variant, number):
        self.part = lambda: Part(group, variant)
        self.raw, self.s, self.number = self.part().raw, self.part().s, number
        dial = lambda k, low, high: self.s * (low + (high - low) * self.raw[k] / 255)
        self.wide, self.deep, self.high, self.radius = dial(12, 20, 28), dial(13, 10, 16), dial(14, 6, 12), dial(15, 8, 13)

    def share(self, k, *values):
        return values[self.raw[k] % len(values)]

    def turn(self, every, values):
        """Goes through the values with the number of the design, one step for each `every` designs."""
        return values[self.number // every % len(values)]

    def shape(self, base):
        block = Shape(self.high, x0=-self.wide / 2, x1=self.wide / 2, deep=self.deep)
        return dict(
            block=block,
            disc=Shape(self.high, disc=self.radius),
            drilled=Shape(**{**vars(block), "hole": (0.1 * self.wide, 0.1 * self.deep, 0.15 * self.deep)}),
            rounded=Shape(**{**vars(block), "corner": self.share(16, 0.1, 0.3, 0.6) * self.deep / 2}),
            # Well inside the free place on the upper face.
            bevelled=Shape(self.high, disc=self.radius, bevel=self.share(16, 0.05, 0.1, 0.2) * self.rim),
        )[base]

    @property
    def rim(self):
        """What a chamfer around the upper edge of the disc has room for."""
        return min(self.radius, self.high)

    def scene(self, base, do, after, wrong, rebuilt=True):
        """`after` is a shape or a part that is drawn already."""
        start = draw(self.part(), self.shape(base))
        part = self.part()
        part.steps = list(start.steps)
        do(part)
        if rebuilt:
            after = draw(self.part(), after)
        return Scene(base, start, after, part.steps, wrong, after.steps if rebuilt else None)


def places(shape):
    """A point on each face, and not on its middle, where it might be on a seam or in a hole."""
    high = shape.high
    found = dict(top=(*shape.free, high), bottom=(*shape.free, 0))
    if shape.disc:
        return found | dict(side=(shape.disc * math.cos(2), shape.disc * math.sin(2), high / 2))
    y = 0.1 * shape.deep
    found |= dict(right=(shape.x1, y, high / 2), left=(shape.x0, y, high / 2))
    return found | {name: (y, way * shape.deep / 2, high / 2) for name, way in (("front", -1), ("back", 1))}


def walls(shape):
    return ("side",) if shape.disc else ("front", "back", "right", "left")


def named(part, shape, names):
    return [part.through(*places(shape)[name]) for name in names]


def bore(shape, height=None):
    """On the wall of the hole."""
    x, y, r = shape.hole
    return x, y - r, shape.high / 2 if height is None else height


def rounds(shape):
    """The middle of each round of a block."""
    slant = shape.corner * (1 - TILT)
    return [(i * (shape.x1 - slant), j * (shape.deep / 2 - slant), shape.high / 2) for i in (-1, 1) for j in (-1, 1)]


def cone(shape):
    return 0, shape.disc - shape.bevel / 2, shape.high - shape.bevel / 2


def room(shape, lids):
    """A wall as thick as this leaves no hollow."""
    half = shape.disc or min(shape.x1 - shape.x0, shape.deep) / 2
    closed = 2 - len(lids)
    return min(half, shape.high / closed) if closed else half


def hollow(part, shape, thick, lids):
    """A block or a disc with walls of this thickness, open at the `lids`."""
    high, inner = shape.high, []
    bottom, top = ("bottom" not in lids) * thick, high - ("top" not in lids) * thick
    for less in (0, thick):
        if shape.disc:
            r = shape.disc - less
            inner.append((math.pi * r * r, math.tau * r, r, r))
        else:
            w, d = shape.x1 - shape.x0 - 2 * less, shape.deep - 2 * less
            inner.append((w * d, 2 * (w + d), w / 2, d / 2))
    (section, around, *half), (gap, within, *less) = inner
    part.volume = section * high - gap * (top - bottom)
    # Under a lid the hollow has an end, and an opening takes as much from the outside.
    part.area = 2 * section + around * high + within * (top - bottom) + (2 - 2 * len(lids)) * gap
    part.shells = 1 if lids else 2
    part.lo, part.hi = (-half[0], -half[1], 0), (*half, high)
    step, middle = min(thick, (room(shape, lids) - thick) / 2), (bottom + top) / 2
    for i, j in SIDES:
        part.beside((i * half[0], j * half[1], middle), (i, j, 0), step)
        part.beside((i * less[0], j * less[1], middle), (-i, -j, 0), step)
    for z, way in ((bottom, UP), (top, DOWN)):
        if 0 < z < high:
            part.beside((0, 0, z), way, step)
            part.beside((0, 0, 0 if way == UP else high), (0, 0, -way[2]), step)
    part.point(False, step / 2, 0, 0, middle)
    return part


def tilted(part, shape, slope, names, up):
    """A block or a disc whose named walls lean by this slope, and is narrower at the top, or at the bottom when `up` is -1."""
    high, less = shape.high, slope * shape.high
    lean = math.atan(slope)
    half = (shape.disc,) * 2 if shape.disc else (shape.x1, shape.deep / 2)
    small = [x - less * ("side" in names or name in names) for x, name in zip(half, ("right", "front"))]
    step = 0.2 * min(less, *small)
    if shape.disc:
        part.volume, side = frustum(*half[:1], *small[:1], high)
        part.area = side + math.pi * (half[0] ** 2 + small[0] ** 2)
    else:
        (w, d), (u, v) = half, small
        part.volume = high / 6 * 4 * (w * d + u * v + (w + u) * (d + v))
        part.area = 4 * (w * d + u * v) + 2 * (d + v) * math.hypot(high, w - u) + 2 * (w + u) * math.hypot(high, d - v)
    part.lo, part.hi = (-half[0], -half[1], 0), (*half, high)
    for i, j in SIDES:
        k = 0 if i else 1
        leans = half[k] > small[k]
        spot = [n * (half[k] + small[k]) / 2 for n in (i, j)]
        outward = (i * math.cos(lean), j * math.cos(lean), up * math.sin(lean)) if leans else (i, j, 0)
        part.beside((*spot, high / 2), outward, step)
    part.beside((0, 0, high), UP, step)
    part.beside((0, 0, 0), DOWN, step)
    return part


def shelled(place, base, share, lids, wrong):
    shape = place.shape(base)
    thick = share * room(shape, lids)
    do = lambda p: p.shell(thick, *named(p, shape, lids))
    return place.scene(base, do, hollow(place.part(), shape, thick, lids), wrong, rebuilt=False)


def drafted(place, base, share, names, up, wrong):
    """The plane is at the wide end. Nothing of the other end is left when the slope is `steepest`."""
    shape = place.shape(base)
    slope = share * steepest(shape)

    def do(p):
        p.draft(math.atan(slope), 0 if up > 0 else shape.high, *named(p, shape, names))
        p.steps[-1]["plane"]["normal"] = p.way(0, 0, up)

    return place.scene(base, do, tilted(place.part(), shape, slope, names, up), wrong, rebuilt=False)


def steepest(shape):
    return (shape.disc or shape.deep / 2) / shape.high


def moved(place, base, name, far, wrong):
    """The top, the right or the left face, by a share of the part's size along that way."""
    shape = place.shape(base)
    size = shape.high if name == "top" else shape.x1 - shape.x0
    way = dict(top=(0, 0, size), right=(size, 0, 0), left=(-size, 0, 0))[name]
    by = lambda share: tuple(share * x for x in way)
    key = dict(top="high", right="x1", left="x0")[name]
    after = Shape(**{**vars(shape), key: getattr(shape, key) + sum(by(far))})
    wrong = wrong if isinstance(wrong, dict) else dict(by=place.part().way(*by(-wrong)))
    return place.scene(base, lambda p: p.move(by(far), *named(p, shape, [name])), after, wrong)


def resized(place, what, wrong):
    """A hole, a fillet or a chamfer. `wrong` gets the room that it has."""
    base = dict(hole="drilled", fillet="rounded", chamfer="bevelled")[what]
    shape = place.shape(base)
    if what == "hole":
        (x, y, r), limit, spots = shape.hole, shape.deep / 2, [bore(shape)]
        size = place.share(17, 0.6, 1.3, 0.8) * r
        after = dict(hole=(x, y, size))
    elif what == "fillet":
        limit, spots = shape.deep / 2, rounds(shape)
        size = place.share(17, 0.2, 0.45, 0.8) * limit
        after = dict(corner=size)
    else:
        limit, spots = place.rim, [cone(shape)]
        size = place.share(17, 0.15, 0.25, 0.3) * limit
        after = dict(bevel=size)
    do = lambda p: p.resize(what, size, *(p.through(*spot) for spot in spots))
    return place.scene(base, do, Shape(**{**vars(shape), **after}), wrong(shape, limit))


def filled(place, wrong):
    """The hole is taken away."""
    shape = place.shape("drilled")
    do = lambda p: p.delete(p.through(*bore(shape)))
    return place.scene("drilled", do, Shape(**{**vars(shape), "hole": None}), wrong)


def size_of(what, size):
    return {"distance" if what == "chamfer" else "radius": size}


def overshelled(p):
    base, lids = p.turn(1, ("block", "disc")), p.turn(1, LIDS)
    thick = p.turn(2, OVER) * room(p.shape(base), lids)
    return shelled(p, base, p.share(16, *SHARES), lids, dict(thickness=thick))


def overopened(p):
    """Every face is open."""
    shape = p.shape(base := p.turn(1, ("block", "disc")))
    every = named(p.part(), shape, ("top", "bottom", *walls(shape)))
    return shelled(p, base, p.share(16, *SHARES), ("top",), dict(open=every))


def overdrafted(p):
    """So steep that the walls meet before the other end."""
    base, names = p.turn(1, (("block", ("front", "back", "right", "left")), ("disc", ("side",)), ("block", ("front", "back"))))
    up = p.share(17, 1, -1)
    steep = math.atan(p.turn(3, OVER) * steepest(p.shape(base)))
    return drafted(p, base, p.share(16, *SHARES), names, up, dict(angle=steep))


def overgrown(p):
    what, over = p.turn(1, ("fillet", "chamfer")), p.turn(2, OVER)
    return resized(p, what, lambda shape, limit: size_of(what, over * limit))


def sunk(p):
    """The top face goes right through the part, and out below it."""
    return moved(p, p.turn(1, ("block", "disc", "drilled")), "top", p.share(16, -0.3, 0.4, -0.6, 0.2), p.turn(3, OVER))


def squashed(p):
    """A side goes out on the opposite one."""
    return moved(p, p.turn(1, ("block", "drilled")), p.turn(2, ("right", "left")), p.share(16, -0.1, 0.3, 0.1), p.turn(4, OVER))


def vanished(p):
    """A face is moved exactly onto the opposite one."""
    base, name = p.turn(1, (("block", "top"), ("disc", "top"), ("drilled", "top"), ("block", "right"), ("drilled", "left")))
    return moved(p, base, name, p.share(16, -0.1, 0.3, 0.1), 1)


def unshelled(p):
    base, lids = p.turn(1, ("block", "disc")), p.turn(1, LIDS)
    return shelled(p, base, p.share(16, *SHARES), lids, dict(thickness=p.turn(2, (0.0, -0.2 * p.high))))


def unresized(p):
    what, way = p.turn(1, ("hole", "fillet", "chamfer")), p.turn(3, (0.0, -0.1))
    return resized(p, what, lambda shape, limit: size_of(what, way * limit))


def with_faces(p, asked, bad):
    """Something that is done with faces, and what it is asked to do it with instead of the last one."""
    if asked == "move":
        return moved(p, "drilled", "top", p.share(16, -0.3, 0.4, 0.2), dict(faces=bad))
    if asked == "delete":
        return filled(p, dict(faces=bad))
    if asked == "resize":
        return resized(p, "hole", lambda shape, limit: dict(faces=bad))
    if asked == "shell":
        return shelled(p, "block", p.share(16, *SHARES), ("top",), dict(open=bad))
    names, shape = walls(p.shape("block")), p.shape("block")
    bad = [*named(p.part(), shape, names[:-1]), *bad] if bad else bad
    return drafted(p, "block", p.share(16, *SHARES), names, p.share(17, 1, -1), dict(faces=bad))


def faceless(p):
    """A point beside the part, in the middle of it or in the mouth of its hole. Or no selection."""
    asked, part, shape = p.turn(1, ("move", "delete", "resize", "draft", "shell")), p.part(), p.shape("drilled")
    spots = [(3 * p.wide, 0, p.high / 2), (-0.25 * p.wide, 0.1 * p.deep, p.high / 2)]
    if asked in ("move", "delete", "resize"):
        spots.append((*shape.hole[:2], p.high))
    found = [[part.through(*spot)] for spot in spots]
    return with_faces(p, asked, p.turn(5, found if asked == "shell" else [*found, []]))


def between(p):
    """A point on an edge, or on a corner, where two or three faces meet."""
    asked, corner = p.turn(1, ("move", "delete", "resize", "draft", "shell")), p.turn(5, (False, True))
    x, y = p.wide / 2, p.deep / 2
    spot = (x, -y, p.high) if corner else (0.1 * p.wide, -y, p.high)
    if asked in ("delete", "resize") and not corner:
        spot = bore(p.shape("drilled"), p.high)
    return with_faces(p, asked, [p.part().through(*spot)])


def mistaken(p):
    """A flat face, where a hole, a round or a chamfer is asked for."""
    what, name = p.turn(1, ("hole", "fillet", "chamfer")), p.turn(3, ("top", "bottom"))
    return resized(p, what, lambda shape, limit: dict(faces=named(p.part(), shape, [name])))


def level(p):
    """A face that is parallel to the plane of the draft, alone or with the others."""
    shape = p.shape(base := p.turn(1, ("block", "disc")))
    names, up = walls(shape), p.share(17, 1, -1)
    flat = ("top",) if up > 0 else ("bottom",)
    bad = named(p.part(), shape, p.turn(2, (flat, (*names, *flat))))
    return drafted(p, base, p.share(16, *SHARES), names, up, dict(faces=bad))


# The request and what makes the scene.
FINISHED = dict(
    unshelled=("N2", unshelled),
    unresized=("N2", unresized),
    overshelled=("N3", overshelled),
    overopened=("N3", overopened),
    overdrafted=("N3", overdrafted),
    overgrown=("N3", overgrown),
    sunk=("N4", sunk),
    squashed=("N4", squashed),
    vanished=("N4", vanished),
    faceless=("N5", faceless),
    between=("N5", between),
    mistaken=("N5", mistaken),
    level=("N5", level),
)
KINDS = (*refusals.KINDS, *FINISHED)


def asked_of_finished(key, group, family, variant, number):
    request, make = FINISHED[family]
    scene = make(Place(group, variant, number))
    *before, last = scene.features
    # Only what the feature has already can be another one.
    assert set(scene.wrong) <= set(last), (key, scene.wrong)
    wrong = [*before, last | scene.wrong]
    return request, scene.base, scene.start, (wrong, scene.features, expected(scene.after)), scene.rebuilt


def case(key, group, family, variant):
    number = int(group.rsplit("-", 1)[1]) // len(KINDS)
    make = asked_again if family in refusals.KINDS else asked_of_finished
    request, base, start, (wrong, twin, answer), rebuilt = make(key, group, family, variant, number)
    history = lambda features: dict(format="lupabench.history/3", id=key, features=features)
    possible = dict(format="lupabench.case/1", history=history(twin), expected=answer)
    (changed,) = (a for a, b in zip(wrong, twin, strict=True) if a != b)
    return dict(
        format="lupabench.refusal/2",
        request=request,
        start=dict(features=len(start.steps), expected=expected(start)),
        history=history(wrong),
        possible=possible | (dict(rebuilt=history(rebuilt)) if rebuilt else {}),
        parameters=dict(group=group, family=family, base=base, asked=changed["type"], variant=variant, scale=start.s),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--groups", type=int, default=20 * len(KINDS))
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    source = f"lupabench-live/1 seed={a.seed}"
    print(write_suite(a.output, "refusal", source, "Apache-2.0", records(a.groups, a.seed, KINDS, case, "live")), "cases written")
