"""Shells for `tools/solid.py`, with no kernel.

A point of the part stays in three cases. It is closer than the thickness to a face that is kept. It lies between an edge that
goes inward and the place where the copies of its two faces meet, or the same at a corner. Or it is under a slanted open face,
where the copy of the face beside it is carried on. Every other point is in the hollow. The surface of the hollow lies on
copies and open faces and nowhere else, so between those the answer cannot change. See docs/recipe-checker.md."""

from collections import defaultdict, namedtuple
import copy
import heapq
import itertools
import math
import random

import blends
import solid
from blends import Along, Around, Curve, Impossible, crossings, cross2, dot2, go, normal, tangent, toward
from solid import TURN, at, cross, dot, from_axis, minus, unit

# A selector names what is this close to a point or to the farthest face, and nothing else may come nearly as close, in mm.
NAMED, CLEARLY = 1e-6, 1e-4
# How far from its edge a corner can be that is not decided, in thicknesses.
WIDE = 3
# So many points of a face give its center, and the real one is within this many times their spread.
POINTS, SPREAD = 400, 8
# The search for a hollow gives up after so many places.
SEARCH = 10_000
# So does the one for a curve on which two faces meet, and then it keeps no more than so many points of it.
CELLS, ROUGH = 20_000, 300
# Two curved sides of lofts take much longer to ask, and little depends on where they meet.
FEW_CELLS, VERY_ROUGH = 1_500, 40
# After so many ways that were tried on one surface it is not clear that its edges belong to one face.
WAYS = 300

# One of the two faces at an edge: its sheet, the side of it that is inside (1 where `Surface.far` is above zero, or -1), and
# in the cross-section the way into the face and its line or circle. That is None where the edge is a section of a ring.
Ray = namedtuple("Ray", "sheet side way profile")


class Sheet:
    """A surface with all the faces that lie on it."""

    def __init__(self, surface):
        self.surface, self.boxes = surface, list(surface.boxes)
        self.sides, self.seams, self.crosses, self.faces, self.linked = set(), [], [], {}, {}
        # Does it go through a place that the body does not decide? And boxes around edges there may be, but nobody can tell.
        self.dim, self.lost = False, []
        # The sides on which there may be a face, for all that is known.
        self.guessed = set()

    def gap(self, p):
        """At most how far it is to the faces."""
        return min(solid.outside(b, p) for b in self.boxes)

    def feet(self, p):
        """The nearest points on the surface. On its axis these are many, and some of them are enough."""
        s = self.surface
        if s.kind == "plane":
            return [at(p, (-s.far(p), s.way))]
        if s.kind == "ruled":
            return s.feet(p)
        gap = minus(p, s.origin)
        if s.kind == "ball":
            size = math.sqrt(dot(gap, gap))
            return [at(s.origin, (s.shape / size, gap))] if size > 1e-9 * s.shape else s.spots()
        h = dot(gap, s.way)
        out = at(gap, (-h, s.way))
        r = math.sqrt(dot(out, out))
        what, a, b = s.shape
        if what == "line":
            q = go((r, h), cross2(b, (r - a[0], h - a[1])), (b[1], -b[0]))
        elif math.dist((r, h), a) > 1e-9 * b:
            q = go(a, b, toward(a, (r, h))[0])
        else:
            q = a[0] + b, a[1]
        if q[0] < 0:
            return []
        if r > 1e-9 * (q[0] + abs(h)):
            return [at(s.origin, (q[0] / r, out), (q[1], s.way))]
        x = unit(cross(s.way, (1, 0, 0) if abs(s.way[0]) < 0.7 else (0, 1, 0)))
        ways = [at((0, 0, 0), (math.cos(k), x), (math.sin(k), cross(s.way, x))) for k in range(6)]
        return [at(s.origin, (q[0], w), (q[1], s.way)) for w in ways]


class Seam:
    """A part of a line or a circle along which two faces meet, sharp or smooth. `angle` is that of the material between."""

    def __init__(self, curve, low, high, rays, angle):
        self.curve, self.low, self.high, self.rays, self.angle, self.whole = curve, low, high, rays, angle, False

    def alike(self, other):
        """Is it between the same faces?"""
        return all(a.sheet is b.sheet and a.side == b.side for a, b in zip(self.rays, other.rays))

    def middle(self):
        return (self.low + self.high) / 2

    def ends(self):
        return [] if self.whole else [self.curve.place(self.low), self.curve.place(self.high)]

    def past(self, p):
        """Where along the curve is a point, and how far is that past an end, in mm? Below zero it is between them."""
        c = self.curve
        t = c.view.turn(p)
        if not c.round:
            return t, max(self.low - t, t - self.high)
        t = self.low + (t - self.low) % TURN
        if self.whole or t <= self.high:
            return t, -math.inf if self.whole else -min(t - self.low, self.high - t) * c.spot[0]
        return t, min(t - self.high, self.low + TURN - t) * c.spot[0]

    def outward(self):
        """Its ends, and the way along it from each."""
        c, marks = self.curve, () if self.whole else ((1, self.low), (-1, self.high))
        return [(c.place(t), tuple(k * w for w in c.view.onward(t))) for k, t in marks]

    def off(self, p):
        """How far a point is from it."""
        if self.past(p)[1] <= 0:
            return math.dist(self.curve.view.flat(p), self.curve.spot)
        return min(math.dist(p, q) for q in self.ends())

    def points(self):
        """Points whose box holds the seam, but for the bend of an arc."""
        if not self.curve.round:
            return self.ends()
        parts = 32
        return [self.curve.place(self.low + (self.high - self.low) * k / parts) for k in range(parts + 1)]

    def box(self):
        bend = self.curve.spot[0] * (1 - math.cos((self.high - self.low) / 64)) if self.curve.round else 0.0
        return solid.grown(solid.box(self.points()), bend)


def touches(a, b, fine):
    """Where two profiles touch, and do not cross."""
    if a[0] == "circle":
        a, b = b, a
    if a[0] == b[0] == "line":
        return []
    if a[0] == "line":
        _, center, r = b
        foot = go(a[1], dot2((center[0] - a[1][0], center[1] - a[1][1]), a[2]), a[2])
        return [foot] if abs(math.dist(foot, center) - r) <= 3 * fine and not crossings(a, b, fine) else []
    (_, p, r), (_, q, s) = a, b
    gap = math.dist(p, q)
    if gap <= fine or min(abs(gap - r - s), abs(gap - abs(r - s))) > 3 * fine or crossings(a, b, fine):
        return []
    way, _ = toward(p, q)
    return [go(p, r if gap > abs(r - s) + 3 * fine or r > s else -r, way)]


class Cross:
    """Two surfaces that meet along some other curve, and points on it."""

    def __init__(self, a, b, spots, wide):
        self.a, self.b, self.spots, self.wide = a, b, spots, wide
        self.box = solid.grown(solid.box(spots), 3 * wide)

    def near(self, p):
        spot = min(self.spots, key=lambda q: math.dist(p, q))
        return spot, math.dist(p, spot) - 3 * self.wide


class Face:
    """One face. `outline` has its outer outline and its holes in the plane of `view`, when it is flat. Without one it is all
    that its sheet has on this side. `center` is known exactly, or not at all."""

    def __init__(self, sheet, side, boxes, center=None, view=None, outline=None):
        self.sheet, self.side, self.boxes, self.center, self.view, self.outline = sheet, side, boxes, center, view, outline

    @property
    def every(self):
        """Does it stand for all that its sheet has on this side?"""
        return type(self) is Face and self.outline is None

    def has(self, p):
        if self.outline is None:
            return True
        return solid.region((*self.outline, ()), *self.view.flat(p)) > 0


class Band(Face):
    """A face between two heights of a turned surface, all the way round."""

    def __init__(self, sheet, side, boxes, center, low, high):
        super().__init__(sheet, side, boxes, center)
        self.low, self.high = low, high

    def has(self, p):
        return self.low <= height(self.sheet.surface, p) <= self.high


class OneOf(Face):
    """The one face around a point, among others on this side of its sheet that are not told apart."""

    def __init__(self, skin, sheet, side, point):
        super().__init__(sheet, side, sheet.boxes)
        self.skin, self.point = skin, point

    def has(self, p):
        """None if no way to there is found on the surface."""
        return True if self.skin.linked(self.sheet, self.side, self.point, p) else None


def section(curve, s):
    """The direction that a ring has at a circle around another axis, if that is a section of it: that of this axis, all the way round. None if
    not. A rounding that goes on around a corner begins and ends with such a circle."""
    if not curve.round or s.kind != "turned" or s.shape[0] != "circle":
        return None
    way, gap = curve.view.way, minus(curve.view.place((0.0, curve.spot[1]), 0.0), s.origin)
    return (0.0, 1.0) if abs(dot(way, s.way)) < blends.STRAIGHT and abs(dot(way, gap)) < blends.STRAIGHT * math.hypot(*gap) else None


def in_front(piece, origin, way, fine):
    """Is all of a piece on this side of a plane, for certain?"""
    if isinstance(piece, solid.Moved):
        return in_front(piece.base, piece.motion.back(origin), piece.motion.back_way(way), fine)
    if not isinstance(piece, (solid.Extrusion, solid.Revolution)):
        return False
    if -solid.highest(piece, tuple(-c for c in way)) >= dot(origin, way) - fine:
        return True
    if isinstance(piece, solid.Extrusion) or piece.whole or piece.high - piece.low > math.pi + 1e-12 or abs(dot(minus(origin, piece.origin), way)) > fine:
        return False
    # No more than half a turn that begins or ends at the plane.
    ends = (at((0, 0, 0), (-k * math.sin(t), piece.out), (k * math.cos(t), piece.side)) for t, k in ((piece.low, 1), (piece.high, -1)))
    return any(math.dist(end, way) * math.dist(*piece.box) <= fine for end in ends)


def within_reach(piece, p, r):
    """May a face of a piece be this close to a point?"""
    base = piece
    while isinstance(base, solid.Moved):
        base = base.base
    return not isinstance(base, (solid.Extrusion, solid.Revolution)) or piece.value(p) >= -r


def single(piece):
    """The same piece for each line, arc and circle of its sketch, with nothing else in it. None if it is not made of one sketch."""
    if isinstance(piece, solid.Moved):
        return [one and solid.Moved(one, piece.motion) for one in single(piece.base)]
    if not isinstance(piece, (solid.Extrusion, solid.Revolution)):
        return [None]
    (outer, holes, skip), out = piece.sketch, []
    for part in (part for some in (outer, *holes) for part in some if part not in skip):
        out.append(copy.copy(piece))
        out[-1].sketch = [part], [], ()
    return out


def height(surface, p):
    """The place along the line that is turned to a cylinder or a cone."""
    _, a, b = surface.shape
    out, h = from_axis(minus(p, surface.origin), surface.way)
    return dot2((out - a[0], h - a[1]), b)


class Skin:
    """The faces of a body, the seams between them and the corners where these end."""

    def __init__(self, body):
        self.body, self.edges, self.zones = body, blends.Edges(body), body.zones()
        self.fine = self.edges.fine
        # How far beside a face to look which side of it is inside.
        self.step = 1000 * self.fine
        # Between two surfaces that are closer to each other than this, such as those of a very thin slit, it cannot look. Then nothing is known.
        self.thin = self.edges.blurred or self.close(10 * self.step)
        self.sheets = [Sheet(s) for s in self.edges.surfaces]
        self.sheet = {id(sheet.surface): sheet for sheet in self.sheets}
        # Where more than two faces meet along a line.
        self.odd, self.seams, self.known = [], [], {}
        # The circles that are sections of a ring, with all surfaces on them, and which pieces have a surface.
        self.sections, self.owners, self.faced = [], {}, None
        for curve, spans in self.curves():
            self.join(curve, spans)
        self.crosses = [c for a, b in self.pairs() if (c := self.crossing(self.sheet[id(a)], self.sheet[id(b)]))]
        for seam in self.seams:
            for ray in seam.rays:
                ray.sheet.sides.add(ray.side)
                if not any(seam is s for s in ray.sheet.seams):
                    ray.sheet.seams.append(seam)
        for one in self.crosses:
            for sheet in (one.a, one.b):
                sheet.crosses.append(one)
        for sheet in self.sheets:
            self.fit(sheet)
        self.sheets = [sheet for sheet in self.sheets if sheet.sides]
        # What lies all in a place that the body does not decide says nothing more.
        self.odd = [seam for seam in self.odd if not all(map(self.dark, [seam.curve.place(seam.middle())] + seam.points()))]
        self.shown = [one for one in self.crosses if not all(map(self.dark, one.spots))]

    def close(self, room):
        """Are two surfaces of the same kind nearly the same, where both have faces?"""
        for a, b in itertools.combinations(self.edges.surfaces, 2):
            if a.kind == b.kind != "ruled" and a.degree == b.degree and abs(a.far(b.origin if b.kind == "plane" else b.spots()[0])) <= room:
                if all(abs(a.far(p)) <= room for p in b.spots()) and any(solid.meet(solid.grown(x, room), y) for x in a.boxes for y in b.boxes):
                    return True
        return False

    def dark(self, p, least=0.0):
        """Is a point this deep in a place that the body does not decide?"""
        return any(zone.gap(p) <= 10 * self.fine - least for zone in self.zones)

    def pairs(self):
        """Two surfaces each that may meet in a curve that is no line and no circle."""
        seen = set()
        for a, b in self.edges.others:
            if (key := frozenset((id(a), id(b)))) not in seen and blends.view(a, b) is None:
                seen.add(key)
                yield a, b

    # Seams.

    def curves(self):
        """Every line and circle on which surfaces meet or touch, cut where something may change."""
        spans = {}
        for curve, *rest in self.edges.spans:
            spans.setdefault(id(curve), (curve, []))[1].append(rest)
        yield from spans.values()
        done = []
        for see, a, b in self.edges.views:
            for curve in self.edges.curves(see, a, b, touches):
                if not any(curve.same(old, self.fine) and self.over(curve, old) for old in done):
                    done.append(curve)
                    # The same surfaces may touch along it again.
                    before = len(self.edges.spans)
                    self.edges.along(curve)
                    yield curve, [rest for _, *rest in self.edges.spans[before:]]

    def over(self, new, old):
        """Is a line within another that is the same?"""
        if new.round:
            return True
        marks = [old.view.turn(new.place(t)) for t in (new.low, new.high)]
        return min(marks) >= old.low - self.fine and max(marks) <= old.high + self.fine

    def join(self, curve, spans):
        found, short = [], 200 * self.fine / (curve.spot[0] if curve.round else 1)
        spans = self.with_rings(curve, spans)
        if spans and any(section(curve, s) for s in spans[0][2]):
            self.sections.append((curve, spans[0][2]))
        for low, high, on in spans:
            seen = self.meeting(curve, (low, high), on)
            if seen is None:
                continue
            seam = Seam(curve, low, high, *seen)
            if found and low - found[-1].high <= short and found[-1].alike(seam):
                found[-1].high = high
            else:
                found.append(seam)
        if curve.round and found and found[0].low <= short and found[-1].high >= TURN - short and found[0].alike(found[-1]):
            if len(found) == 1:
                found[0].low, found[0].high, found[0].whole = 0.0, TURN, True
            else:
                found[0].low = found.pop().low - TURN
        self.seams += found

    def with_rings(self, curve, spans):
        """The same parts of a circle, but also with a ring that has only some of it: one that is thicker than it is wide goes through its own axis, and
        past that it has none. So it is where a rounding goes on around a corner that is not twice as large."""
        for ring in self.edges.surfaces if curve.round else ():
            if not section(curve, ring) or ring.shape[1][0] >= ring.shape[2] or any(s is ring for _, _, on in spans for s in on):
                continue
            # The two places where the circle goes through the axis of the ring.
            see, r = curve.view, curve.spot[0]
            across = unit(cross(see.way, ring.way))
            off = dot(minus(see.place((0.0, curve.spot[1]), 0.0), ring.origin), across)
            if abs(off) >= r:
                continue
            start, turn = math.atan2(dot(across, see.y), dot(across, see.x)), math.acos(-off / r)
            marks, out = sorted((start + k * turn) % TURN for k in (1, -1)), []
            for low, high, on in spans:
                cuts = [low, *(t for t in marks if low < t < high), high]
                for a, b in zip(cuts, cuts[1:]):
                    out.append((a, b, on + [ring] if abs(ring.far(curve.place((a + b) / 2))) <= self.fine else on))
            spans = out
        return spans

    def meeting(self, curve, span, on):
        """The two faces that meet here, and the angle of the material between them. None if there are none."""
        t = sum(span) / 2
        ways, here = [], curve.place(t)
        for s in on:
            profile = curve.view.profile(s)
            if s.close(here) > self.fine:
                continue
            way = tangent(profile, curve.spot) if profile else section(curve, s)
            if way is None:
                return self.lose(curve, span, on)
            ways += [(math.atan2(k * way[1], k * way[0]) % TURN, s, profile, (k * way[0], k * way[1])) for k in (1, -1)]
        groups = []
        for one in sorted(ways, key=lambda w: w[0]):
            if groups and one[0] - groups[-1][0][0] < 1e-6:
                groups[-1].append(one)
            else:
                groups.append([one])
        if len(groups) > 1 and groups[0][0][0] + TURN - groups[-1][0][0] < 1e-6:
            groups[0] += groups.pop()
        if len(groups) < 2:
            return None
        inside, spots = [], []
        for one, two in zip(groups, groups[1:] + groups[:1]):
            m = one[0][0] + ((two[0][0] - one[0][0]) % TURN) / 2
            spots.append(curve.view.place(go(curve.spot, self.step, (math.cos(m), math.sin(m))), t))
            inside.append(self.body.inside(spots[-1]))
        real = [i for i in range(len(groups)) if inside[i] is not inside[i - 1]]
        if None in inside or len(real) > 2:
            return self.lose(curve, span, on)
        if not real:
            return None
        first, second = real if inside[real[0]] else real[::-1]
        rays = []
        for i, deep in (first, first), (second, second - 1):
            one = groups[i][0] if len(groups[i]) == 1 else self.which(curve, t, groups[i], spots[deep])
            if one is None:
                return self.lose(curve, span, on)
            _, s, profile, way = one
            rays.append(Ray(self.sheet[id(s)], 1 if s.far(spots[deep]) > 0 else -1, way, profile))
        if rays[0].sheet is rays[1].sheet and dot2(rays[0].way, rays[1].way) < 0:
            rays[0].sheet.sides.add(rays[0].side)
            return None
        angle = (groups[second][0][0] - groups[first][0][0]) % TURN
        if abs(angle - math.pi) > 1e-6 and any(ray.profile is None for ray in rays):
            # Only of a smooth edge the direction is enough.
            return self.lose(curve, span, on)
        return rays, angle

    def lose(self, curve, span, on):
        """It is not clear which faces meet here. They may still end here."""
        here = curve.place(sum(span) / 2)
        left = [s for s in on if any(within_reach(piece, here, self.fine) for piece in self.having(s))]
        if len(left) < len(on):
            # The box of a face that is turned goes on past it, and there it is no face. Without it that may be clear.
            return self.meeting(curve, span, left)
        seam = Seam(curve, *span, (), 0.0)
        self.odd.append(seam)
        for s in on:
            if s.close(curve.place(seam.middle())) <= self.fine:
                self.sheet[id(s)].lost.append(seam.box())

    def which(self, curve, t, group, deep):
        """Of surfaces that touch here, the one that has the face on this side."""
        size = min([profile[2] if profile else curve.spot[0] for _, _, profile, _ in group if not profile or profile[0] == "circle"], default=0.0)
        for share in (1e-4, 1e-3, 1e-2, 0.1, 0.3):
            found = []
            for one in group:
                _, s, profile, way = one
                what, a, b = profile or ("line", None, None)
                if what == "line":
                    q = go(curve.spot, share * size, way)
                else:
                    turn = math.copysign(share * size / b, cross2((curve.spot[0] - a[0], curve.spot[1] - a[1]), way))
                    c, v = math.cos(turn), math.sin(turn)
                    x, y = curve.spot[0] - a[0], curve.spot[1] - a[1]
                    q = a[0] + c * x - v * y, a[1] + v * x + c * y
                p = curve.view.place(q, t)
                if self.on(s, 1 if s.far(deep) > 0 else -1, p if profile else self.sheet[id(s)].feet(p)[0]):
                    found.append(one)
            if len(found) == 1:
                return found[0]
        return None

    def on(self, surface, side, p):
        """Is there a face at this point of a surface, with the inside on this side? None if that is not clear."""
        way, out = normal(surface, p), False
        deep, outer = (self.body.value(at(p, (k * side * self.step, way))) for k in (1, -1))
        if min(abs(deep), abs(outer)) >= self.step - self.fine:
            # All the way from both of them to this point is known, so a smaller step shows nothing else.
            return deep > 0 > outer
        if abs(self.body.value(p)) > self.fine:
            return False
        # Right beside a sharp edge a large step goes out through the other face, so smaller ones are tried too.
        for share in (1, 0.1, 0.01):
            one, two = (self.body.inside(at(p, (k * side * share * self.step, way))) for k in (1, -1))
            if one and two is False:
                return True
            if one is two is None:
                return None
            if None in (one, two):
                out = None
        return out

    # Other curves.

    def crossing(self, a, b):
        """Points along the curve on which two faces meet, or None if they do not."""
        cells = [cell for cell in blends.shared(a.surface, b.surface) if not self.only_joined(a.surface, b.surface, cell)]
        if not cells or self.only_touching(a.surface, b.surface) or self.only_touching(b.surface, a.surface) or self.separate(a.surface, b.surface):
            return None
        cells, wide, out, count = [solid.grown(cell, self.fine) for cell in cells], math.inf, [], 0
        most, rough = (FEW_CELLS, VERY_ROUGH) if a.surface.kind == b.surface.kind == "ruled" else (CELLS, ROUGH)
        parts = 20 if any(s.surface.kind == "ruled" and not s.surface.curve for s in (a, b)) else 40
        # The box of a face that is not flat can hold much more than the face, and there the surface may touch the other one.
        bent = [pieces for s in (a, b) if s.surface.kind in ("turned", "ball") and (pieces := self.having(s.surface))]
        # Once more from close by, if the curve is much smaller than that.
        while (size := math.dist(*solid.around(*cells)) / parts) < wide / 2:
            wide, out = size, []
            if wide <= 100 * self.fine:
                # They meet in a point.
                return None
            while cells and (count := count + 1) <= most:
                low, high = cells.pop()
                middle, half = tuple((x + y) / 2 for x, y in zip(low, high)), math.dist(low, high) / 2
                if max(abs(s.surface.far(middle)) for s in (a, b)) > half or abs(self.body.value(middle)) > half:
                    continue
                if not all(any(within_reach(piece, middle, half + self.fine) for piece in pieces) for pieces in bent):
                    continue
                if self.dark(middle, half):
                    a.dim = b.dim = True
                    for sheet in (a, b):
                        sheet.lost.append((low, high))
                    continue
                if half <= wide:
                    out.append(middle)
                    continue
                i = max(range(3), key=lambda i: high[i] - low[i])
                cells += [(low, tuple(middle[i] if i == j else c for j, c in enumerate(high))),
                          (tuple(middle[i] if i == j else c for j, c in enumerate(low)), high)]
            if count > most:
                # The two are almost parallel here.
                rest = [(tuple((x + y) / 2 for x, y in zip(*cell)), math.dist(*cell) / 2) for cell in cells]
                out, wide = out + [p for p, _ in rest], max([wide] + [half for _, half in rest])
                while len(out := list({tuple(round(c / wide) for c in p): p for p in out}.values())) > rough:
                    wide *= 2
                break
            if not out:
                return None
            cells = [solid.grown((p, p), wide) for p in out]
        spots = []
        for p in out:
            q = self.onto(a, b, p)
            if q is None or math.dist(p, q) > 4 * wide:
                # The curve is not here, unless the two are almost parallel.
                n, m = (normal(s.surface, p) for s in (a, b))
                if abs(dot(n, m)) > 0.99:
                    spots.append(p)
                continue
            if any(math.dist(q, spot) < wide / 2 for spot in spots):
                continue
            if self.edged(a, b, q) is not False and not self.touching(a, b, q, wide):
                spots.append(q)
        return Cross(a, b, spots, wide) if spots else None

    def only_joined(self, a, b, cell):
        """Have two faces no more in common in a box than a section of a ring? So it is if the pieces with one of them are on one side of it, and
        those with the other one on the other side. Without that it looks almost parallel all along it."""
        for curve, on in self.sections:
            if all(any(s is one for one in on) for s in (a, b)):
                pieces = [[piece for piece in self.having(s) if solid.meet(piece.box, solid.grown(cell, self.fine))] for s in (a, b)]
                spot, way = curve.place(0.0), curve.view.way
                if any(all(in_front(piece, spot, tuple(i * k * c for c in way), self.fine) for i, some in zip((1, -1), pieces) for piece in some)
                       for k in (1, -1)):
                    return True
        return False

    def only_touching(self, ring, flat):
        """Does a ring only touch a plane from inside, at one point, with its faces on one side of a line through it and those of the plane on
        the other side? So it is where the rounding of a floor goes on around a corner. With faces of both on one side it is not clear: a plane
        that is only a little further in cuts off much more than that, since the two are almost parallel there. If it does cut the faces on
        the other side, a wall is off by as much as it is further in, so that has to be less than what the body leaves open."""
        if ring.kind != "turned" or ring.shape[0] != "circle" or flat.kind != "plane" or abs(dot(ring.way, flat.way)) > 1e-12:
            return False
        _, (r, h), least = ring.shape
        # The ring can be far along its axis, and a plane that leans a little is elsewhere there.
        middle, size = at(ring.origin, (h, ring.way)), r + least
        far = flat.far(middle)
        if r <= 0 or abs(abs(far) - size) > self.body.sure / 2:
            return False
        spot, across = at(middle, (-far, flat.way)), unit(cross(ring.way, flat.way))
        # So far from there the two are clearly apart.
        near = math.sqrt(20 * size * self.step)
        if any(flat in (a, b) and ring not in (a, b) and (a if b is flat else b).close(spot) <= near for a, b in self.edges.others):
            return False
        seams = [seam for seam in self.seams if any(ray.sheet.surface is flat for ray in seam.rays)] + self.odd
        pieces = self.having(ring)
        for way in across, tuple(-c for c in across):
            if (pieces and all(in_front(piece, spot, way, self.fine) for piece in pieces)
                    and not any(self.reaches(seam, spot, near, way) for seam in seams)
                    and all(self.on(flat, side, at(spot, (0.75 * near * math.cos(t), way), (0.75 * near * math.sin(t), ring.way))) is False
                            for t in (-0.8, 0, 0.8) for side in (1, -1))):
                return True
        return False

    def separate(self, a, b):
        """Are the faces on two cylinders on different sides of a plane square to one of their axes? Then the two can only have in common what is in that
        plane, and there one is a circle and the other one an ellipse or two lines. So it is where a rounding ends at a corner that is round too, and where
        three equal ones meet. More than that they only have by rounding, so a wall is off by no more than that."""
        if any(s.kind != "turned" or s.shape[0] != "line" or abs(s.shape[2][0]) > 1e-12 for s in (a, b)) or abs(dot(a.way, b.way)) > 0.9:
            return False
        for way in (tuple(k * c for c in s.way) for s in (a, b) for k in (1, -1)):
            if self.most(a, way) + self.most(b, tuple(-c for c in way)) <= self.body.sure / 2:
                return True
        return False

    def most(self, surface, way):
        """How far the faces on a surface go in a direction, at most."""
        ones = [one for piece in self.having(surface) for one in single(piece)]
        if None in ones or not ones:
            return math.inf
        return max((solid.highest(one, way) for one in ones if any(self.same(surface, s) for s in blends.faces(one))), default=math.inf)

    def reaches(self, seam, spot, near, way):
        """May a seam that is close to a point go past it in this direction?"""
        if seam.off(spot) > near:
            return False
        if seam.curve.round:
            return True
        t = seam.curve.view.turn(spot)
        ends = (seam.curve.place(min(max(k, seam.low), seam.high)) for k in (t - near, t + near))
        return any(dot(minus(end, spot), way) > 10 * self.fine for end in ends)

    def having(self, surface):
        """The pieces with a face on a surface."""
        if self.faced is None:
            self.faced = [(piece, blends.faces(piece)) for piece in self.body.pieces()]
        if id(surface) not in self.owners:
            self.owners[id(surface)] = [piece for piece, some in self.faced if any(self.same(surface, s) for s in some)]
        return self.owners[id(surface)]

    def same(self, surface, s):
        return s.kind == surface.kind and s.degree == surface.degree and all(abs(surface.far(p)) <= self.fine for p in s.spots())

    def edged(self, a, b, p):
        """Is there an edge at a point where two surfaces meet? None if that is not clear."""
        table = self.table([a, b], p)
        return None if table is None else sum(table.values()) in (1, 3)

    def touching(self, a, b, p, wide):
        """Does the curve only touch the body at this point? Then it is clear that there is no edge a little before it and after it."""
        way = cross(*(normal(s.surface, p) for s in (a, b)))
        for step in (wide, -wide) if dot(way, way) > 1e-6 else ():
            q = self.onto(a, b, at(p, (step, unit(way))))
            if q is None or self.edged(a, b, q) is not False:
                return False
        return dot(way, way) > 1e-6

    def onto(self, a, b, p, depths=(0.0, 0.0)):
        """A point close to p where two surfaces meet, or where they do when moved so far."""
        for _ in range(30):
            (n, one), (m, two) = (
                s.surface.step(p) if s.surface.kind == "ruled" else (normal(s.surface, p), s.surface.far(p)) for s in (a, b))
            far = depths[0] - one, depths[1] - two
            if max(map(abs, far)) <= self.fine:
                # The side of a loft ends somewhere, but its steps go on past that.
                ends = [s for s in (a, b) if s.surface.kind == "ruled"]
                return p if not any(abs(s.surface.far(p)) > 100 * self.fine for s in ends) or any(depths) else None
            c = dot(n, m)
            if 1 - c * c < 1e-6:
                return None
            p = at(p, ((far[0] - c * far[1]) / (1 - c * c), n), ((far[1] - c * far[0]) / (1 - c * c), m))
        return None

    def table(self, sheets, p):
        """On which sides of two or three surfaces that meet at a point is the inside? The key has 1 or -1 for each."""
        ways = [normal(s.surface, p) for s in sheets]
        if len(ways) == 2:
            ways.append(cross(*ways))
            if dot(ways[2], ways[2]) < 1e-4:
                return None
        duals = []
        for i in range(len(sheets)):
            way = cross(ways[i - 2], ways[i - 1])
            size = dot(way, ways[i])
            if abs(size) < 1e-3:
                return None
            duals.append(tuple(c / size for c in way))
        out = {}
        for signs in itertools.product((1, -1), repeat=len(sheets)):
            out[signs] = self.body.inside(at(p, *((k * self.step, way) for k, way in zip(signs, duals))))
        return None if None in out.values() else out

    def corner(self, p):
        """The three surfaces that meet at a corner, the side of each that is inside, their table, and the seams that say what
        their faces are. None if it is another corner."""
        key = tuple(round(c / (1000 * self.fine)) for c in p)
        if key not in self.known:
            self.known[key] = self.met(p)
        return self.known[key]

    def met(self, p):
        found, near, places = {}, 100 * self.fine, {}
        for seam in self.seams:
            if seam.off(p) <= near:
                for k, ray in enumerate(seam.rays):
                    found.setdefault(id(ray.sheet), {})[ray.side] = ray.sheet
                    places.setdefault(id(ray.sheet), []).append((id(seam), k))
        for one in self.crosses:
            if one.near(p)[1] <= 0 and max(abs(s.surface.far(p)) for s in (one.a, one.b)) <= near:
                for sheet in (one.a, one.b):
                    found.setdefault(id(sheet), {})
        if len(found) != 3 or any(len(sides) != 1 for sides in found.values()):
            return None
        sheets, sides = zip(*((sheet, side) for sides in found.values() for side, sheet in sides.items()))
        table = self.table(sheets, p)
        return table and (sheets, sides, table, [places[id(sheet)] for sheet in sheets])

    # Faces.

    def fit(self, sheet):
        """The faces on a sheet, and boxes around no more than them."""
        surface = sheet.surface
        if not sheet.seams and not sheet.crosses and not sheet.lost:
            # A ball or a ring with no edge, or nothing.
            sheet.sides |= {side for side in (1, -1) if any(self.on(surface, side, p) for p in surface.spots())}
        elif surface.kind == "plane" or surface.kind == "turned" and surface.shape[0] == "line":
            boxes = [seam.box() for seam in sheet.seams] + sheet.lost
            boxes += [solid.grown((q, q), 4 * one.wide) for one in sheet.crosses for q in one.spots]
            if surface.kind == "turned" and min(map(abs, surface.shape[2])) > 1e-9:
                # Up to the tip of a cone there may be no edge.
                _, a, b = surface.shape
                tip = at(surface.origin, (a[1] - a[0] / b[0] * b[1], surface.way))
                boxes += [(tip, tip)] * (sheet.gap(tip) <= self.fine)
            sheet.boxes = [solid.grown(solid.around(*boxes), self.fine)]
        for one in sheet.crosses:
            for q in one.spots:
                table = self.table([one.a, one.b], q) if len(sheet.sides) < 2 else None
                for i, s in enumerate((one.a, one.b)):
                    if s is sheet and table:
                        for signs in table:
                            other = tuple(-k if i == j else k for j, k in enumerate(signs))
                            if table[signs] and not table[other]:
                                sheet.sides.add(signs[i])
        if sheet.crosses and not sheet.sides or sheet.lost:
            # It is not clear which side is inside. Then it may be both, if the part is not all on one side.
            sheet.guessed = {side for side in (1, -1) if side not in sheet.sides and not self.beyond(surface, -side)}
            sheet.sides |= sheet.guessed
        if len(sheet.sides) == 1 and (faces := self.parts(sheet, *sheet.sides)):
            sheet.boxes = [b for face in faces for b in face.boxes]

    def beyond(self, surface, side):
        """Is this a plane with nothing of the part on the other side of it?"""
        corners = (q for piece in self.body.built() for q in itertools.product(*zip(*piece.box)))
        return surface.kind == "plane" and all(side * surface.far(q) >= -self.fine for q in corners)

    def parts(self, sheet, side):
        """The faces on one side of a sheet, if their outlines or heights tell them apart."""
        surface, seams = sheet.surface, []
        if sheet.lost:
            return None
        for seam in sheet.seams:
            seams += [(seam, ray) for ray in seam.rays if ray.sheet is sheet and ray.side == side]
        if surface.kind == "plane" and not sheet.crosses and not sheet.dim and (found := self.flat(sheet, side, seams)):
            return found
        if surface.kind == "turned" and surface.shape[0] == "line" and not sheet.crosses and not sheet.dim and all(
                s.whole for s, _ in seams):
            return self.bands(sheet, side, seams)
        return None

    def faces(self, sheet, side):
        """All the faces on one side of a sheet, or None if they are not told apart."""
        if side not in sheet.faces:
            sheet.faces[side] = self.parts(sheet, side) or (
                [Face(sheet, side, sheet.boxes)] if self.single(sheet, side) and not sheet.dim else None)
        return sheet.faces[side]

    def flat(self, sheet, side, seams):
        """The faces in a plane, from their outlines."""
        see, parts = Along(sheet.surface.origin, sheet.surface.way), []
        for seam, ray in seams:
            curve, t = seam.curve, seam.middle()
            low, high = (see.flat(curve.place(k)) for k in (seam.low, seam.high))
            into = [see.flat(curve.view.place(go(curve.spot, k, ray.way), t)) for k in (0, 1)]
            into = into[1][0] - into[0][0], into[1][1] - into[0][1]
            onward = curve.view.onward(t)
            left = cross2((dot(onward, see.x), dot(onward, see.y)), into) > 0
            if not curve.round:
                parts.append(("line", low, high) if left else ("line", high, low))
                continue
            center = see.flat(curve.view.place((0.0, curve.spot[1]), 0.0))
            way = 1 if (dot(curve.view.way, see.way) > 0) is left else -1
            if seam.whole:
                parts.append(("circle", center, curve.spot[0], way))
            else:
                parts.append(("arc", *((low, high) if left else (high, low)), center, way))
        loops, near = [[p] for p in parts if p[0] == "circle"], 1000 * self.fine
        rest = [p for p in parts if p[0] != "circle"]
        while rest:
            loop = [rest.pop()]
            while math.dist(loop[-1][2], loop[0][1]) > near:
                after = [p for p in rest if math.dist(p[1], loop[-1][2]) <= near]
                if len(after) != 1:
                    return None
                rest.remove(after[0])
                loop.append(after[0])
            loops.append(loop)
        sizes = [(*measure(loop), loop) for loop in loops]
        outers, holes = [s for s in sizes if s[0] > 0], [s for s in sizes if s[0] <= 0]
        own = [[] for _ in outers]
        for hole in holes:
            spot = hole[2][0][1] if hole[2][0][0] != "circle" else go(hole[2][0][1], hole[2][0][2], (1, 0))
            around = [k for k, outer in enumerate(outers) if solid.loop(outer[2], *spot) > 0]
            if not around:
                return None
            own[min(around, key=lambda k: outers[k][0])].append(hole)
        out = []
        for outer, inner in zip(outers, own):
            size = sum(s[0] for s in (outer, *inner))
            center = [sum(s[1][i] for s in (outer, *inner)) / size for i in (0, 1)]
            corners = solid.box([q for part in outer[2] for q in solid.ends(part)])
            limits = solid.box([see.place((x, y), 0.0) for x, y in itertools.product(*zip(*corners))])
            limits = tuple(map(max, limits[0], sheet.boxes[0][0])), tuple(map(min, limits[1], sheet.boxes[0][1]))
            loops = outer[2], [hole[2] for hole in inner]
            out.append(Face(sheet, side, [solid.grown(limits, self.fine)], see.place(center, 0.0), see, loops))
        return out

    def bands(self, sheet, side, seams):
        surface = sheet.surface
        _, a, b = surface.shape
        marks = sorted((height(surface, seam.curve.place(0.0)), self.upward(seam, ray)) for seam, ray in seams)
        if marks and abs(b[0]) > 1e-9:
            # A cone can end at its tip.
            tip = -a[0] / b[0]
            marks = [(tip, True)] * (not marks[0][1]) + marks + [(tip, False)] * marks[-1][1]
        out = []
        for (low, up), (high, down) in zip(marks[::2], marks[1::2]):
            if not up or down:
                return None
            r, s = a[0] + low * b[0], a[0] + high * b[0]
            middle = (low * (2 * r + s) + high * (r + 2 * s)) / (3 * (r + s))
            ends = [at(surface.origin, (a[1] + w * b[1], surface.way)) for w in (low, high, middle)]
            boxes = [solid.grown((q, q), k) for q, k in zip(ends, (r, s))]
            limits = solid.around(*boxes)
            limits = tuple(map(max, limits[0], sheet.boxes[0][0])), tuple(map(min, limits[1], sheet.boxes[0][1]))
            out.append(Band(sheet, side, [solid.grown(limits, self.fine)], ends[2], low, high))
        return out if 2 * len(out) == len(marks) else None

    def upward(self, seam, ray):
        """Does the face go on from this seam in the direction of the line that is turned?"""
        p, q = (seam.curve.view.place(go(seam.curve.spot, k * seam.curve.spot[0] / 100, ray.way), 0.0) for k in (0, 1))
        return height(ray.sheet.surface, q) > height(ray.sheet.surface, p)

    def single(self, sheet, side):
        """Is there only one face, but for those that are all in a place that the body does not decide?"""
        if sheet.surface.kind == "ruled":
            # Nobody knows a way on it.
            return False
        if side not in sheet.linked:
            seams = [(seam, ray) for seam in sheet.seams for ray in seam.rays if ray.sheet is sheet and ray.side == side]
            sheet.linked[side] = self.all_linked(sheet, side, seams)
        return sheet.linked[side]

    def all_linked(self, sheet, side, seams):
        """Do ways on the surface lead from every edge to every other?"""
        groups = []
        for seam, ray in seams:
            c, near, ends = seam.curve, 100 * self.fine, seam.ends()
            size = (seam.high - seam.low) * (c.spot[0] if c.round else 1)
            spots = [c.view.place(go(c.spot, share * size, ray.way), seam.middle()) for share in (1e-3, 0.1, 0.3)]
            spots = [q for p in [seam.curve.place(seam.middle()), *spots] for q in sheet.feet(p)[:1]]
            start, tries = spots[0], [q for q in spots[1:] if self.on(sheet.surface, side, q)]
            spots = [start] + [q for q in tries if self.linked(sheet, side, start, q)]
            new = [ends, spots[1:]]
            for old in [g for g in groups if any(math.dist(p, q) <= near for p in g[0] for q in ends)]:
                groups = [g for g in groups if g is not old]
                new = [new[0] + old[0], new[1] + old[1]]
            groups.append(new)
        for one in sheet.crosses:
            for p in one.spots:
                if self.dark(p):
                    continue
                n, m = (normal(s.surface, p) for s in (one.a, one.b))
                way = cross(cross(n, m), normal(sheet.surface, p))
                if dot(way, way) < 1e-12:
                    # The two only touch here, so there is no way from one side to the other.
                    return False
                way = unit(way)
                # Right beside a corner of the face only a shorter step stays on it.
                for size in (3, 1, 0.3, 0.1):
                    tries = [q for k in (size, -size) for q in sheet.feet(at(p, (k * one.wide, way)))[:1]]
                    if beside := [q for q in tries if self.on(sheet.surface, side, q)]:
                        break
                else:
                    return False
                groups.append([[], beside])
        if not groups:
            return True
        here, rest, tried = groups[0][1], groups[1:], itertools.count()
        while rest:
            for group in rest:
                pairs = itertools.islice(itertools.product(here, group[1]), 60)
                if any(next(tried) < WAYS and self.linked(sheet, side, p, q) for p, q in pairs):
                    here = group[1] + here
                    rest = [g for g in rest if g is not group]
                    break
            else:
                return False
        return True

    def linked(self, sheet, side, p, q):
        """Does a way on the face lead from one point of a surface to another for certain? It goes straight, or round the axis and then
        along."""
        surface, same = sheet.surface, 10 * self.fine
        if math.dist(p, q) <= same:
            return True
        if surface.kind == "plane":
            way, size = minus(q, p), math.dist(p, q)
            return self.open_way(sheet, side, Curve(Along(p, unit(way)), (0.0, 0.0), 0.0, size))
        if surface.kind == "ball":
            return False
        see = Around(surface.origin, surface.way)
        (a, s), (b, t) = ((see.flat(k), see.turn(k)) for k in (p, q))
        for (first, second), turn in itertools.product(((a, b), (b, a)), (0, 1)):
            low, high = (s, s + (t - s) % TURN) if turn == 0 else (t, t + (s - t) % TURN)
            corner = see.place(first, t if first is a else s)
            goal = q if first is a else p
            if first[0] <= self.step or (high - low) * first[0] > same and not self.open_way(sheet, side, Curve(see, first, low, high)):
                continue
            if math.dist(corner, goal) <= same:
                return True
            if surface.shape[0] == "line":
                straight = Along(corner, unit(minus(goal, corner)))
                if self.open_way(sheet, side, Curve(straight, (0.0, 0.0), 0.0, math.dist(corner, goal))):
                    return True
                continue
            _, center, r = surface.shape
            turn = t if first is a else s
            ring = Around(see.place(center, turn), see.onward(turn))
            u, v = ring.turn(corner), ring.turn(goal)
            for low, high in (u, u + (v - u) % TURN), (v, v + (u - v) % TURN):
                if self.open_way(sheet, side, Curve(ring, (r, 0.0), low, high)):
                    return True
        return False

    def open_way(self, sheet, side, curve):
        """Is all of a line or an arc on the face? Not if it goes through two surfaces so close to each other that `on` looks past them."""
        size, spots = curve.spot[0] if curve.round else 1, self.halfway(curve, sheet)
        return all(wide * size > 10 * self.step and self.on(sheet.surface, side, curve.place(t)) for t, wide in spots)

    def halfway(self, curve, but=None):
        """Points of a line or an arc between the places where it goes through any surface, and how far these are apart."""
        marks, turns = [curve.low, curve.high], (-TURN, 0, TURN) if curve.round else (0,)
        limits = Seam(curve, curve.low, curve.high, (), 0).box()
        for s in self.sheets:
            if s is not but and any(solid.meet(b, solid.grown(limits, self.step)) for b in s.surface.boxes):
                spots = [curve.place(curve.low + k * (curve.high - curve.low)) for k in (0.13, 0.41, 0.77)]
                if any(abs(s.surface.far(q)) > self.fine for q in spots):
                    found = [t + turn for t in curve.through(s.surface) for turn in turns]
                    marks += [t for t in found if curve.low < t < curve.high]
        marks.sort()
        same = 10 * self.fine / (curve.spot[0] if curve.round else 1)
        return [((a + b) / 2, b - a) for a, b in zip(marks, marks[1:]) if b - a > same]

    def clear(self, p, q):
        """Is all of a straight way inside?"""
        size = math.dist(p, q)
        if size <= 10 * self.fine:
            return True
        curve = Curve(Along(p, unit(minus(q, p))), (0.0, 0.0), 0.0, size)
        seen = []
        for t, wide in self.halfway(curve):
            spot = curve.place(t)
            inside = self.body.inside(spot)
            if not inside and wide <= 10 * self.step:
                # An end on a curved side of a loft is not exact, and so the way can go on along its surface. In a slit it is outside.
                if abs(self.body.value(spot)) <= self.fine:
                    continue
                inside = None
            seen.append(inside)
        return False if False in seen else None if None in seen else True

    # Which faces does a shell name?

    def all_faces(self):
        """Every face. One of unknown number stands for all on its side of a sheet."""
        return [face for sheet in self.sheets for side in sorted(sheet.sides)
                for face in self.faces(sheet, side) or [Face(sheet, side, sheet.boxes)]]

    def through(self, p):
        """The faces that pass through a point, and whether that is all of them for certain."""
        found, sure = [], True
        for sheet in self.sheets:
            if abs(sheet.surface.far(p)) > NAMED or sheet.gap(p) > NAMED:
                continue
            [foot, *_] = sheet.feet(p) or [p]
            way = normal(sheet.surface, foot)
            x = unit(cross(way, (1, 0, 0) if abs(way[0]) < 0.7 else (0, 1, 0)))
            y = cross(way, x)
            spots = [foot] + [at(foot, (NAMED * math.cos(k), x), (NAMED * math.sin(k), y)) for k in range(6)]
            for side in sheet.sides:
                seen = [self.on(sheet.surface, side, q) for q in spots]
                if True not in seen:
                    # A face may still end here. If it does, there is one of its edges.
                    ours = [seam for seam in sheet.seams if any(r.sheet is sheet and r.side == side for r in seam.rays)]
                    if any(seam.off(p) <= NAMED for seam in ours):
                        found.append(OneOf(self, sheet, side, foot))
                    elif None in seen:
                        sure = False
                    continue
                faces = self.faces(sheet, side)
                here = [f for f in faces if any(on and f.has(q) for on, q in zip(seen, spots))] if faces else []
                found += here or [OneOf(self, sheet, side, spots[seen.index(True)])]
        return found, sure

    def spread(self, face, way, quick=False, enough=-math.inf):
        """Between which heights the center of a face is. Exactly, or from points all over it, or quickly from its box. It
        stops as soon as the center is certainly below `enough`."""
        if face.center:
            return (dot(face.center, way),) * 2
        surface, limits = face.sheet.surface, solid.around(*face.boxes)
        if surface.kind == "plane" and abs(dot(surface.way, way)) > 1 - 1e-12:
            return (dot(surface.origin, way),) * 2
        most = [sum(pick(w * u, w * v) for w, u, v in zip(way, *limits)) for pick in (min, max)]
        if quick or not self.single(face.sheet, face.side):
            return most
        draw, seen, dim, look = random.Random(1), [], 0, 50
        for tried in range(20 * POINTS):
            if tried == 5 * POINTS and len(seen) < POINTS / 10:
                # Too little of it shows.
                break
            p = scattered(surface, limits, draw)
            if p and solid.outside(limits, p) <= self.fine and (on := self.on(surface, face.side, p)) is not False:
                dim += on is None
                seen += [dot(p, way)] * bool(on)
                if (count := len(seen) + dim) == look:
                    look *= 2
                    # By Hoeffding's inequality it is higher than this only once in a thousand million times.
                    if (sum(seen) + dim * most[1]) / count + (most[1] - most[0]) * math.sqrt(20.8 / (2 * count)) < enough:
                        return [most[0], enough]
                if len(seen) == POINTS:
                    # What is not decided may belong to it or not.
                    out = []
                    for k, end in (-1, most[0]), (1, most[1]):
                        every = max(seen + [end] * dim, seen, key=lambda heights: k * sum(heights) / len(heights))
                        middle = sum(every) / len(every)
                        error = SPREAD * math.sqrt(sum((c - middle) ** 2 for c in every)) / len(every)
                        out.append((max if k < 0 else min)(end, middle + k * error))
                    return out
        return most

    def extreme(self, way):
        """The faces whose center is farthest. The second list has those of which that is not clear."""
        faces = self.all_faces()
        spans = [self.spread(face, way, quick=True) for face in faces]
        # Of a face that may not be there only the upper end counts.
        spans = [(-math.inf, high) if face.side in face.sheet.guessed else (low, high) for face, (low, high) in zip(faces, spans)]
        best = max(low for low, _ in spans)
        # Only those that may be the farthest need a closer look.
        enough = best - 3 * CLEARLY
        spans = [self.spread(face, way, enough=enough) if span[1] >= best - 2 * CLEARLY and span[0] > -math.inf else span
                 for face, span in zip(faces, spans)]
        best = max(low for low, _ in spans)
        exact = [(low, face) for (low, high), face in zip(spans, faces) if low == high]
        vague = [(high, face) for (low, high), face in zip(spans, faces) if low != high and high >= best - 2 * CLEARLY]
        if any(max(dot(q, way) for q in itertools.product(*zip(*zone.box))) >= best - 2 * CLEARLY for zone in self.zones):
            # There may be other faces.
            return [], faces
        if not vague:
            if any(NAMED < best - low < CLEARLY for low, _ in exact):
                raise Impossible("two faces are nearly as far, so none is named")
            return [face for low, face in exact if low >= best - NAMED], []
        others = [face for low, face in exact if low >= best - 2 * CLEARLY]
        if len(vague) == 1 and not others and self.faces(vague[0][1].sheet, vague[0][1].side):
            return [vague[0][1]], []
        return [], [face for _, face in vague] + others

    def named(self, selectors):
        """The faces that are open for certain, and those that may be."""
        if self.thin and selectors:
            return [], self.all_faces()
        sure, maybe = [], []
        for selector in selectors:
            if selector["type"] == "through":
                found, clear = self.through(selector["point"])
                if len(found) > 1:
                    raise Impossible("several faces go through the point")
                if not found and clear:
                    raise Impossible("no face goes through the point")
                sure += found if clear else []
                maybe += self.all_faces() if not clear else []
            else:
                found, others = self.extreme(selector["direction"])
                sure += found
                maybe += others
        return sure, sure + maybe


def measure(loop):
    """The area inside an outline, above zero if that is on its left, and the area times its center."""
    if loop[0][0] == "circle":
        _, (x, y), r, way = loop[0]
        size = way * math.pi * r * r
        return size, (size * x, size * y)
    # From a point close by, so that nothing is lost far from the origin.
    ox, oy = loop[0][1]
    size = mx = my = 0.0
    for part in loop:
        (ax, ay), (bx, by) = ((x - ox, y - oy) for x, y in part[1:3])
        piece = (ax * by - ay * bx) / 2
        size, mx, my = size + piece, mx + piece * (ax + bx) / 3, my + piece * (ay + by) / 3
        if part[0] == "arc":
            (cx, cy), way = (part[3][0] - ox, part[3][1] - oy), part[4]
            r = math.hypot(ax - cx, ay - cy)
            turn = (way * (math.atan2(by - cy, bx - cx) - math.atan2(ay - cy, ax - cx))) % TURN
            piece = way * r * r * (turn - math.sin(turn)) / 2
            start = math.atan2(ay - cy, ax - cx) + way * turn / 2
            # The center of what is between an arc and its chord.
            out = 4 * r * math.sin(turn / 2) ** 3 / (3 * (turn - math.sin(turn))) if turn > 1e-4 else r
            size, mx, my = size + piece, mx + piece * (cx + out * math.cos(start)), my + piece * (cy + out * math.sin(start))
    return size, (mx + size * ox, my + size * oy)


def scattered(surface, limits, draw):
    """A random point of a surface, equally likely everywhere, or None."""
    if surface.kind == "ball":
        return at(surface.origin, (surface.shape, unit(tuple(draw.gauss(0, 1) for _ in range(3)))))
    if surface.kind == "plane":
        see = Along(surface.origin, surface.way)
        corners = solid.box([see.flat(q) for q in itertools.product(*zip(*limits))])
        return see.place(tuple(draw.uniform(a, b) for a, b in zip(*corners)), 0.0)
    see, (what, a, b) = Around(surface.origin, surface.way), surface.shape
    corners = list(itertools.product(*zip(*limits)))
    turns, center = (0.0, TURN), tuple((x + y) / 2 for x, y in zip(*limits))
    # Seen from an axis outside the box the corners are on one side.
    (r, _), middle = see.flat(center), see.turn(center)
    if r > math.dist(*limits) / 2:
        turns = solid.box([((see.turn(q) - middle + TURN / 2) % TURN - TURN / 2,) for q in corners])
        turns = middle + turns[0][0], middle + turns[1][0]
    if what == "circle":
        turn = draw.uniform(0, TURN)
        q, most = go(a, b, (math.cos(turn), math.sin(turn))), a[0] + b
    else:
        spots = [(see.flat(q)[1] - a[1]) / b[1] for q in corners]
        ends = min(spots), max(spots)
        q, most = go(a, draw.uniform(*ends), b), max(a[0] + w * b[0] for w in ends)
    if not 0 <= q[0] or draw.random() * most > q[0]:
        return None
    return see.place(q, draw.uniform(*turns))


class Crease:
    """An edge beside which the wall can end elsewhere than at the thickness: one that goes inward, or one at an open face.

    `depths` has how far the copies of its two faces are moved, which is nothing for an open one."""

    def __init__(self, skin, seam, depths):
        self.seam, self.depths, self.inward = seam, depths, seam.angle > math.pi + 1e-6
        self.kept = [k for k, depth in enumerate(depths) if depth]
        # Points this little past the end of a face count as on it, since nobody can tell.
        self.slack = 2 * skin.step
        spot, see, lines = seam.curve.spot, seam.curve.view, []
        for ray, depth in zip(seam.rays, depths):
            what, a, b = ray.profile
            across = -ray.way[1], ray.way[0]
            if ray.sheet.surface.far(see.place(go(spot, skin.step, across), seam.middle())) * ray.side < 0:
                across = ray.way[1], -ray.way[0]
            if what == "line":
                lines.append((what, go(spot, depth, across), ray.way))
            else:
                hollow = dot2(across, (spot[0] - a[0], spot[1] - a[1])) > 0
                lines.append((what, a, b + depth if hollow else b - depth))
        there = all(what == "line" or r > skin.fine for what, _, r in lines)
        meet = min(crossings(*lines, skin.fine) if there else [], key=lambda q: math.dist(q, spot), default=None)
        # Where the two copies meet. An open face that goes on smoothly from the other one is not specified.
        self.lost = meet is None or len(self.kept) == 1 and abs(seam.angle - math.pi) <= blends.SMOOTH
        most = max(depths)
        self.reach = max(8 * most * self.lost, most, math.dist(meet, spot) if meet else 0) * (1 + 1e-9) + self.slack
        self.box = solid.grown(seam.box(), self.reach)
        self.ends = []

    def onward(self, k, q):
        """How far along one of the faces a point of the cross-section is, from the edge on."""
        spot, (_, _, way, (what, a, b)) = self.seam.curve.spot, self.seam.rays[k]
        if what == "line":
            return dot2((q[0] - spot[0], q[1] - spot[1]), way)
        x, y = (spot[0] - a[0], spot[1] - a[1]), (q[0] - a[0], q[1] - a[1])
        return b * math.atan2(cross2(x, y), dot2(x, y)) * (1 if cross2(x, way) > 0 else -1)

    def past(self, p):
        """How far a point is past the end of this edge. None if it is not close enough to it."""
        curve = self.seam.curve
        return self.seam.past(p)[1] if math.dist(curve.view.flat(p), curve.spot) <= self.reach else None

    def nearest(self, p):
        return min(self.ends, key=lambda end: math.dist(end.spot, p))

    def between(self, p):
        """Is a point between the edge and where the copies meet, wherever that is along the edge?"""
        q = self.seam.curve.view.flat(p)
        for k, (ray, depth) in enumerate(zip(self.seam.rays, self.depths)):
            far = ray.side * ray.sheet.surface.far(p)
            # The copy of the other face ends at the surface of an open one.
            if depth and (far >= depth or self.onward(k, q) > self.slack):
                return False
            if not depth and not self.lost and (far >= 0) is self.inward:
                return False
        return True

    def source(self, p):
        """The nearest place of the edge."""
        t, past = self.seam.past(p)
        return self.seam.curve.place(t) if past <= 0 else self.nearest(p).spot

    def claims(self, skin, p):
        """Is a point in the wall because of this edge? None if that is not decided."""
        past = self.past(p)
        if past is None or not self.between(p):
            return False
        if past > 0:
            end = self.nearest(p)
            if self.lost and end.kind != "smooth":
                return None if past <= self.reach else False
            return end.wall(p)
        if self.lost:
            return None
        spot = self.seam.curve.place(self.seam.past(p)[0])
        for end in self.ends:
            if end.holds(spot) and (found := end.hollow(p)) is not False:
                return False if found else None
        return True if skin.clear(p, spot) else None


class End:
    """The end of such an edge. The same edge can go on smoothly from there, or nothing has to be said past it. Or three surfaces meet, and then the
    inside of the corner says which of their copies count. Any other corner is not decided."""

    def __init__(self, core, crease, spot):
        self.spot, self.kind, self.sheets, self.edges = spot, "odd", (), []
        self.reach, near = WIDE * max(crease.reach, core.size), 100 * core.skin.fine
        # How far from the corner the wall goes. Where three copies meet, that is further than beside an edge.
        self.most = self.reach
        # The third surface at a corner, and the side of it on which the edge lies.
        self.third = None
        seam = crease.seam
        ways = [way for q, way in seam.outward() if math.dist(q, spot) <= near]
        for other in core.skin.seams:
            if other is not seam and abs(other.angle - seam.angle) < 1e-6:
                here = [way for q, way in other.outward() if math.dist(q, spot) <= near]
                if any(dot(way, w) < -1 + 1e-9 for way in here for w in ways):
                    self.kind = "smooth"
                    return
        if corner := core.skin.corner(spot):
            self.sheets, self.sides, self.table, places = corner
            self.depths = [core.shared_depth(*found) for found in zip(self.sheets, self.sides, places)]
            if None not in self.depths:
                self.kind = "corner"
                onward, ways = ways, [normal(sheet.surface, spot) for sheet in self.sheets]
                size = dot(cross(ways[0], ways[1]), ways[2])
                duals = [tuple(c / size for c in cross(ways[i - 2], ways[i - 1])) for i in range(3)]
                moves = itertools.product(*((0, side * depth) for side, depth in zip(self.sides, self.depths)))
                self.most = max(math.hypot(*at((0, 0, 0), *zip(move, duals))) for move in moves) + crease.slack
                self.reach = 2 * self.most + crease.reach
                [third] = [s for s in self.sheets if all(s is not ray.sheet for ray in seam.rays)] or [None]
                if third:
                    self.third = third.surface, 1 if dot(normal(third.surface, spot), onward[0]) > 0 else -1, near
                self.edges = [(one, way) for one in core.creases if one is not crease
                              for q, way in one.seam.outward() if math.dist(q, spot) <= near]
        if self.kind == "odd" and core.square(crease, spot, self.reach):
            self.kind = "smooth"

    def holds(self, spot):
        """Is this place of the edge on the side of the third surface from which it comes to the corner? If not, the edge has
        gone through where that surface would go on, and the corner says nothing there."""
        if not self.third:
            return True
        surface, side, near = self.third
        return side * surface.far(spot) >= -near

    def told(self, p, depths):
        """Is a point inside, if there is only this corner and its faces are this much further inside?"""
        fars = [side * sheet.surface.far(p) for sheet, side in zip(self.sheets, self.sides)]
        return self.table[tuple(side if far > depth else -side for side, far, depth in zip(self.sides, fars, depths))]

    def hollow(self, p):
        """Does this corner say that a point beside the edge is in the hollow all the same? None if that is not decided."""
        if self.kind == "smooth" or math.dist(p, self.spot) > self.reach:
            return False
        return self.told(p, self.depths) if self.kind == "corner" else None

    def wall(self, p):
        """Is a point past the edge in the wall because of this corner?"""
        if self.kind == "smooth" or math.dist(p, self.spot) > self.reach:
            return False
        if self.kind != "corner":
            return None
        # If the corner alone has it outside, it is in some other place of the part.
        if not self.told(p, (0, 0, 0)) or self.told(p, self.depths):
            return False
        # What is across a face or beside another edge is for them to say, since they may end before.
        for sheet, side, depth in zip(self.sheets, self.sides, self.depths):
            for foot in sheet.feet(p) if 0 < side * sheet.surface.far(p) < depth else ():
                inner, outer = (tuple(k if s is sheet else 1 if s.surface.far(foot) > 0 else -1 for s in self.sheets)
                                for k in (side, -side))
                if self.table[inner] and not self.table[outer]:
                    return False
        return not any(dot(minus(p, self.spot), way) > 0 and one.between(p) for one, way in self.edges)


class Core:
    """The hollow when these faces are open."""

    def __init__(self, skin, size, opened):
        self.skin, self.size, self.open, self.odd = skin, size, {}, list(skin.odd)
        for face in opened:
            self.open.setdefault((id(face.sheet), face.side), []).append(face)
        # For each kept face the open ones that meet it in an edge that goes inward, and these edges.
        self.creases, self.lean, self.inward, self.deep = [], {}, defaultdict(list), {}
        self.reach = {id(sheet): size for sheet in skin.sheets}
        for seam in skin.seams:
            depths = []
            for k, ray in enumerate(seam.rays):
                spot = seam.curve.view.place(go(seam.curve.spot, 3 * skin.step, ray.way), seam.middle())
                depths.append(self.depth_at(ray.sheet, ray.side, (ray.sheet.feet(spot) or [spot])[0]))
                self.deep[id(seam), k] = depths[-1]
            if None in depths or 0 in depths and any(ray.profile is None for ray in seam.rays):
                self.odd.append(seam)
            elif all(depths) and 1e-6 < abs(seam.angle - math.pi) <= blends.SMOOTH:
                # Such a shallow kink is not specified.
                self.odd.append(seam)
            elif any(depths) and (seam.angle > math.pi + 1e-6 or 0 in depths):
                crease = Crease(skin, seam, depths)
                self.creases.append(crease)
                if crease.inward and 0 in depths:
                    self.leans(*seam.rays) if depths[1] == 0 else self.leans(*seam.rays[::-1])
                    self.inward[frozenset(id(ray.sheet) for ray in seam.rays)].append(crease)
                for ray in seam.rays:
                    self.further(ray.sheet, crease.reach)
        for crease in self.creases:
            crease.ends = [End(self, crease, q) for q in crease.seam.ends()]
            crease.box = solid.around(crease.box, *(solid.grown((end.spot, end.spot), end.most) for end in crease.ends))
            for end in crease.ends:
                for sheet in end.sheets:
                    self.further(sheet, end.reach)
        # The corners that are not decided.
        self.unknown = [end for crease in self.creases for end in crease.ends if end.kind == "odd"]
        for one in skin.shown:
            for sheet, other in (one.a, one.b), (one.b, one.a):
                self.further(sheet, 8 * size)
                for side in other.sides:
                    if (id(other), side) in self.open:
                        self.lean.setdefault(id(sheet), []).append((other, side))
        self.tips = [tip for sheet in skin.sheets for tip in self.tips_of(sheet)]
        for sheet, _, _, reach in self.tips:
            self.further(sheet, reach)
        # The surfaces on which the hollow can end: how deep below a face, and how far from it.
        self.ends, self.gone = [], set()
        for sheet in skin.sheets:
            for side in sorted(sheet.sides):
                here = self.open.get((id(sheet), side), [])
                # Two selectors may name one face, so counting them does not tell whether all are open.
                faces = skin.faces(sheet, side)
                kept = not any(face.every for face in here) and (not faces or any(face not in here for face in faces))
                self.ends += [(sheet, side, depth, self.reach[id(sheet)]) for depth in [0.0] * bool(here) + [size] * kept]
                # Where all faces are open.
                self.gone |= {(id(sheet), side)} if here and not kept else set()
        self.tree = solid.Tree([solid.grown(solid.around(*sheet.boxes), reach) for sheet, _, _, reach in self.ends])
        self.edges = solid.Tree([crease.box for crease in self.creases]) if self.creases else None
        self.feet = []
        self.feet = [tube for seam in skin.seams if abs(seam.angle - math.pi) <= 1e-6 for tube in self.solid_foot(seam)]

    def square(self, crease, spot, reach):
        """Is a kept face square to the open one here, where the edge between them ends, or does it lean over it? And do the faces along every curve that
        starts here? Then the way straight from the wall to its face never goes past the open one, so no copy is carried on and this end has nothing to say.
        So it is where a rounded corner between leaning walls comes to an opening."""
        def over(sheets, sides, p):
            """Within what nobody can tell beside the open face anyway."""
            ways = (tuple(side * c for c in normal(sheet.surface, p)) for sheet, side in zip(sheets, sides))
            return self.size * dot(*ways) <= self.skin.body.sure / 2

        rays = crease.seam.rays
        if crease.lost or crease.inward or not over([ray.sheet for ray in rays], [ray.side for ray in rays], spot):
            return False
        for one in self.skin.shown:
            both = one.a, one.b
            if one.near(spot)[1] > 0 or not any((id(s), side) in self.open for s in both for side in s.sides):
                continue
            for q in self.along(one, spot, reach):
                table = q and self.skin.table(both, q)
                if not table:
                    return False
                inside = [key for key, value in table.items() if value]
                # With none, all four, or the two on one side of a face, there is no edge.
                if len(inside) == 1 and not over(both, inside[0], q) or len(inside) == 3 or len(inside) == 2 and inside[0] == tuple(-k for k in inside[1]):
                    return False
        return True

    def along(self, one, spot, reach):
        """Points of a curve on which two faces meet, from one of its ends on: those that are known, and more of them close to the end, since the known ones
        can be farther from it than what counts here. They go both ways, also to where there is no edge. None if the curve is lost."""
        yield from (q for q in one.spots if math.dist(q, spot) <= reach)
        for step in (k * min(reach, 4 * one.wide) / 8 for k in (1, -1)):
            q = spot
            for _ in range(8):
                way = cross(*(normal(s.surface, q) for s in (one.a, one.b)))
                q = self.skin.onto(one.a, one.b, at(q, (step, unit(way)))) if dot(way, way) > 1e-6 else None
                yield q
                if q is None:
                    return

    def solid_foot(self, seam):
        """What is not specified: around the rounded foot of a rib or a boss that has no hollow."""
        see, spot, size, near = seam.curve.view, seam.curve.spot, self.size, 100 * self.skin.fine
        for ray in seam.rays if self.deep[id(seam), 0] and self.deep[id(seam), 1] else ():
            what, center, r = ray.profile or ("line", None, None)
            if what == "line":
                continue
            way, _ = toward(center, spot)
            if ray.sheet.surface.far(see.place(go(spot, self.skin.step, way), seam.middle())) * ray.side < 0:
                continue
            # The faces where the seam ends are no other side of a rib.
            ends = {id(x.sheet) for q in seam.ends() for other in self.skin.seams if other.off(q) <= near for x in other.rays}
            ends -= {id(x.sheet) for x in seam.rays}
            for share in (0.1, 0.5, 0.9):
                p = see.place(go(spot, 1.001 * size, way), seam.low + share * (seam.high - seam.low))
                if not self.skin.body.inside(p) or self.under(p, ends) is not False:
                    yield Tube(seam, r + 2 * size)
                    return

    def leans(self, kept, opened):
        self.lean.setdefault(id(kept.sheet), []).append((opened.sheet, opened.side))

    def further(self, sheet, reach):
        self.reach[id(sheet)] = max(self.reach[id(sheet)], reach)

    def depth_at(self, sheet, side, p):
        """How far the copy of a face is moved, for the face at this point. None if it is not clear which one that is."""
        opened, doubt = self.open.get((id(sheet), side), []), False
        for face in opened:
            if face.every or (found := face.has(p)):
                return 0.0
            doubt = doubt or found is None
        return None if doubt else self.size

    def shared_depth(self, sheet, side, places):
        """The same at a corner, from the edges that end there."""
        found = {self.deep[place] for place in places}
        return found.pop() if len(found) == 1 else None

    def tips_of(self, sheet):
        """The tip of a cone, and where a ring goes through its own axis. The last number is how far the wall reaches there."""
        s = sheet.surface
        if s.kind != "turned":
            return
        what, a, b = s.shape
        if what == "line" and min(map(abs, b)) > 1e-9:
            heights = [(a[1] - a[0] / b[0] * b[1], self.size / abs(b[0]))]
        elif what == "circle" and a[0] < b:
            heights = [(a[1] + k * math.sqrt(b * b - a[0] * a[0]), None) for k in (1, -1)]
        else:
            return
        for h, reach in heights:
            tip = at(s.origin, (h, s.way))
            if sheet.gap(tip) > self.skin.fine:
                continue
            x = unit(cross(s.way, (1, 0, 0) if abs(s.way[0]) < 0.7 else (0, 1, 0)))
            beside = [at(tip, (10 * k * self.skin.step, w)) for k in (1, -1) for w in (x, cross(s.way, x))]
            near = [q for p in beside for q in sheet.feet(p)]
            for side in sheet.sides:
                here = [q for q in near if self.skin.on(s, side, q)]
                if here and self.depth_at(sheet, side, here[0]) != 0:
                    yield sheet, side if reach else None, tip, reach or WIDE * self.size

    # Where is a point?

    def margin(self, p):
        """How far a point is at least from where the answer may change."""
        r = self.size
        while True:
            near, least = self.tree.near(p, r), math.inf
            for k in near:
                sheet, side, depth, reach = self.ends[k]
                least = min(least, max(abs(side * sheet.surface.far(p) - depth), sheet.gap(p) - reach))
            if least <= r or len(near) == len(self.ends):
                return least
            r *= 4

    def hollow(self, p):
        """Is a point of the part in the hollow? None if that is not decided. With it comes the nearest point of a face that is
        closer than the thickness, if there is one."""
        foot = self.under(p)
        if foot:
            odd = self.split(p, foot) and any(seam.off(p) <= WIDE * self.size for seam in self.odd)
            return (None, None) if odd else (False, foot)
        doubt = foot is None
        for found, sheets, spot in self.claims(p):
            found = found and self.reaches(p, sheets, spot)
            if found:
                return False, None
            doubt = doubt or found is None
        doubt = doubt or any(seam.off(p) <= WIDE * self.size for seam in self.odd)
        doubt = doubt or any(tube.gap(p) <= 0 for tube in self.feet)
        doubt = doubt or any(math.dist(p, end.spot) <= end.reach for end in self.unknown) and self.beneath(p)
        return None if doubt else True, None

    def beneath(self, p):
        """Is a point closer than the thickness to a kept surface, whether the face goes on there or not?"""
        near = (self.ends[k] for k in self.tree.near(p, 0.0))
        return any(0 < side * sheet.surface.far(p) < depth for sheet, side, depth, _ in near)

    def claims(self, p):
        """Is a point in the wall because of an edge or a corner? None if that is not decided. With it come the kept faces
        whose copies are carried on there, and a point where they start."""
        for k in self.edges.near(p, 0.0) if self.edges else ():
            crease = self.creases[k]
            if found := crease.claims(self.skin, p):
                yield True, [crease.seam.rays[k].sheet for k in crease.kept], crease.source(p)
            elif found is None:
                yield None, (), p
        for one in self.skin.shown:
            if solid.outside(one.box, p) <= WIDE * self.size:
                yield self.beside(one, p), (one.a, one.b), one.near(p)[0]
        for sheet, side, tip, reach in self.tips:
            if math.dist(p, tip) <= reach * (1 + 1e-9):
                yield None if side is None else side * sheet.surface.far(p) < self.size and not sheet.feet(p), (sheet,), tip

    def reaches(self, p, sheets, spot):
        """Do the walls of these faces, which start at this spot, reach a point? Not past the surface of an open face that
        cuts back their copies."""
        for sheet in sheets:
            for other, side in self.lean.get(id(sheet), ()):
                if side * other.surface.far(p) > 0 and not self.within(p, spot, other, side):
                    if (found := self.cut_back(p, sheet, other)) is not True:
                        return found
        return True

    def within(self, p, spot, other, side):
        """Is all of the way between two points on the inner side of a surface?"""
        ways = [tuple(a + k / 8 * (b - a) for a, b in zip(spot, p)) for k in range(8)]
        return all(side * other.surface.far(q) > self.skin.fine for q in ways)

    def under(self, p, but=()):
        """The nearest point of a kept face that is closer than the thickness, straight across the face. False if there is
        none, and None if that is not clear. Some surfaces can be left out."""
        skin, doubt = self.skin, False
        for k in self.tree.near(p, 0.0):
            sheet, side, depth, _ = self.ends[k]
            far = side * sheet.surface.far(p)
            if id(sheet) in but or not 0 < far < depth or sheet.gap(p) > far + skin.fine:
                continue
            for foot in sheet.feet(p):
                on = sheet.gap(foot) <= skin.fine and skin.on(sheet.surface, side, foot)
                if on is False:
                    continue
                found = on and self.depth_at(sheet, side, foot)
                if found is None or found and depth - far < 4 * skin.step and not self.certain(sheet, side, foot, depth - far):
                    doubt = True
                elif found:
                    seen = self.reaches(p, [sheet], foot)
                    seen = seen and self.seen(p, foot)
                    if seen:
                        return foot
                    doubt = doubt or seen is None
        return None if doubt else False

    def certain(self, sheet, side, foot, left):
        """Close to the inner side of a wall: does it start at this point of a face, and not at another face right beside it? With `left` still to go, it
        makes no difference if they are as good as one here and the walls of both are as thick."""
        skin, way = self.skin, normal(sheet.surface, foot)
        near = [s for s in skin.sheets if s is not sheet and s.gap(foot) <= 2 * skin.step and abs(s.surface.far(foot)) <= 2 * skin.step]
        if not near:
            return True
        # Whatever is between these two is less than half as far away as any face that is not looked at below.
        if [skin.body.inside(at(foot, (k * side * 50 * skin.fine, way))) for k in (1, -1)] != [True, False]:
            return False
        for other in near:
            if abs(other.surface.far(foot)) <= 100 * skin.fine:
                turn = dot(way, normal(other.surface, foot))
                if abs(turn) < math.cos(blends.SMOOTH) or left <= 100 * skin.fine:
                    return False
                if self.depth_at(other, side if turn > 0 else -side, foot) != self.size:
                    return False
        return True

    def seen(self, p, foot):
        """Is there no open face between a point and the nearest one on a face?"""
        for other in self.skin.sheets if self.open else ():
            for side in other.sides:
                if (id(other), side) not in self.open or other.gap(p) > self.reach[id(other)] + self.size:
                    continue
                first, last = (side * other.surface.far(q) for q in (p, foot))
                if (first < 0) is not (last < 0) or other.surface.kind != "plane":
                    clear = self.skin.clear(p, foot)
                    if not clear:
                        return clear
        return True

    def split(self, p, foot):
        """Does the surface of an open face lie between a point and the nearest one of a kept face? If the edge where the two
        meet is not decided, the wall may end there."""
        return any(side * sheet.surface.far(p) > 0 > side * sheet.surface.far(foot) + self.skin.fine
                   for sheet in self.skin.sheets if self.open for side in sheet.sides if (id(sheet), side) in self.open)

    def cut_back(self, p, sheet, other):
        """Does the wall of a face reach a point on the inner side of an open face? False if it ends at the surface of that
        one, because the two faces meet there in an edge that goes inward. None if they do so only further away: a curved
        surface can run on inside the wall, and nothing says how far."""
        inward = self.inward[frozenset((id(other), id(sheet)))]
        for crease in inward:
            past = crease.past(p)
            if past is None:
                continue
            if past <= 0:
                return None if crease.lost else False
            found = crease.nearest(p).hollow(p)
            if found is not False:
                return None if found is None else False
        for one in self.skin.shown:
            if {id(one.a), id(one.b)} == {id(other), id(sheet)}:
                spot, gap = one.near(p)
                table = gap <= WIDE * self.size and self.skin.table([one.a, one.b], spot)
                if table is None or table and sum(table.values()) != 1:
                    return None
        return None if inward else True

    def beside(self, one, p):
        """Is a point in the wall because of an edge of some other form?"""
        size, skin, both = self.size, self.skin, (one.a, one.b)
        shallow = [any(side * s.surface.far(p) < size for side in s.sides) for s in both]
        opened = [any((id(s), side) in self.open for side in s.sides) for s in both]
        # Every kept face has to be close enough.
        if not any(shallow) or not all(a or b for a, b in zip(shallow, opened)):
            return False
        for s, other in (both, both[::-1]):
            if self.straight(p, s, other):
                return False
        spot, gap = one.near(p)
        if gap > WIDE * size:
            return False
        for _ in range(20):
            # The nearest point of the curve.
            way = cross(*(normal(s.surface, spot) for s in both))
            new = dot(way, way) > 1e-4 and skin.onto(*both, at(spot, (dot(minus(p, spot), unit(way)), unit(way))))
            if not new:
                return None
            spot, moved = new, math.dist(spot, new)
            if moved <= 10 * skin.fine:
                break
        table, far = skin.table(both, spot), math.dist(p, spot)
        if table is None or dot(way, way) <= math.sin(blends.SMOOTH) ** 2:
            return None
        inside = [key for key, value in table.items() if value]
        if len(inside) in (0, 4) or len(inside) == 2 and inside[0] != tuple(-k for k in inside[1]):
            return False
        if len(inside) == 2:
            return None
        sides = inside[0] if len(inside) == 1 else next(tuple(-k for k in key) for key, value in table.items() if not value)
        depths = [self.depth_beside(s, side, spot, way) for s, side in zip(both, sides)]
        if None in depths:
            return None
        if not any(depths) or len(inside) == 1 and 0 not in depths:
            return False
        fars = [side * s.surface.far(p) for s, side in zip(both, sides)]
        if any(value >= depth if depth else (value >= 0) is (len(inside) == 3) for value, depth in zip(fars, depths)):
            return False
        if any(s not in both and s.gap(spot) <= far and abs(s.surface.far(spot)) <= far for s in skin.sheets):
            return None
        meet = skin.onto(*both, spot, [side * depth for side, depth in zip(sides, depths)])
        return True if meet and far <= math.dist(meet, spot) <= 8 * size else None

    def straight(self, p, sheet, other):
        """Is one of these surfaces kept and the other one an open plane, and does the way straight from a point to the kept one end before the open one? Then
        no copy that is carried on there makes it wall."""
        if len(other.sides) != 1 or other.surface.kind != "plane" or any((id(sheet), side) in self.open for side in sheet.sides):
            return False
        # Behind another face of the same plane that is kept there can be a wall.
        [side], feet = other.sides, sheet.feet(p)
        return (id(other), side) in self.gone and side * other.surface.far(p) > 0 and bool(feet) and all(side * other.surface.far(q) >= 0 for q in feet)

    def depth_beside(self, sheet, side, spot, along):
        """The same as `depth_at`, a little beside an edge that goes this way."""
        across = unit(cross(along, normal(sheet.surface, spot)))
        for k in (3, -3):
            for q in sheet.feet(at(spot, (k * self.skin.step, across)))[:1]:
                if self.skin.on(sheet.surface, side, q):
                    return self.depth_at(sheet, side, q)
        return None

    def sight(self, p, foot):
        """How far a point can move and still see a point of a face from closer than the thickness, whatever else is there."""
        far, rest = math.dist(p, foot), 1.0
        least = self.size - far
        while rest * far > 10 * self.skin.step and least > 0:
            inside = self.skin.body.value(at(foot, (rest, minus(p, foot))))
            least, rest = min(least, inside / rest, 2 * inside / rest - far), rest / 2
        return max(least, 0.0)

    def wall(self, p, opened):
        """How far around a point all of the part is wall for certain, since it is closer than the thickness to a face that is
        kept. On the way there may be other faces, but none of the open ones, which are this far. It is for a part without an
        open face behind an inside corner."""
        near = min((math.dist(p, q) for sheet, side, depth, _ in self.ends if 0 < side * sheet.surface.far(p) < depth
                    for q in sheet.feet(p) if sheet.gap(q) <= self.skin.fine and self.skin.on(sheet.surface, side, q)
                    and self.depth_at(sheet, side, q)), default=math.inf)
        return min(self.size - near, opened) if near < min(self.size, opened) else 0.0

    def depth(self, p):
        """How far a point of the part is inside the hollow, at least. Zero if that is not decided."""
        margin = self.margin(p)
        if margin <= 0:
            return 0.0
        clear = min((zone.gap(p) for zone in self.skin.dims), default=math.inf)
        hollow, foot = self.hollow(p)
        if clear <= 0:
            # The surface of an open face behind an inside corner ends what is seen.
            if not foot or self.split(p, foot):
                return 0.0
            return -min(self.sight(p, foot), margin if self.open else math.inf)
        margin = min(margin, clear)
        return 0.0 if hollow is None else margin if hollow else -margin


class Dim:
    """Where the walls are not decided because an earlier blend is not."""

    def __init__(self, zone, size):
        self.whole, self.motions = zone, []
        while isinstance(zone, blends.Elsewhere):
            self.motions.append(zone.motion)
            zone = zone.zone
        self.zone, self.r = zone, WIDE * size
        self.box = solid.grown(self.whole.box, self.r)

    def gap(self, p):
        for motion in self.motions:
            p = motion.back(p)
        return self.zone.gap(p) - self.r


class Tube:
    """Everything close to a seam."""

    def __init__(self, seam, r):
        self.seam, self.r, self.box = seam, r, solid.grown(seam.box(), r)

    def gap(self, p):
        return self.seam.off(p) - self.r


class Shell:
    """What a shell takes away."""

    def __init__(self, body, step):
        self.body, self.size = body, step["thickness"]
        if not self.size > 0:
            raise Impossible("a shell has a thickness above zero")
        self.box, self.span = body.box(), body.span
        if body.lost():
            self.cores, self.zones = [], [self.everywhere()]
            return
        self.skin = Skin(body)
        self.skin.dims = [Dim(zone, self.size) for zone in self.skin.zones]
        if self.skin.thin or not self.skin.sheets:
            # The body itself is not decided anywhere, or has walls or slits that are too thin.
            self.cores, self.zones = [], [self.everywhere()]
            return
        sure, maybe = self.skin.named(step["open"])
        if any(sheet.surface.kind == "ruled" for sheet in self.skin.sheets):
            # Nobody works out the wall under a curved side of a loft.
            self.cores, self.zones = [], [self.everywhere()]
            return
        named = {(id(face.sheet), face.side) for face in sure}
        if all((id(sheet), side) in named for sheet in self.skin.sheets for side in sheet.sides) and not any(
                depth for _, _, depth, _ in Core(self.skin, self.size, sure).ends):
            raise Impossible("every face is open")
        # When it is not clear which faces are open, only what is the same with all and none of them is decided.
        self.cores = [Core(self.skin, self.size, sure)]
        if len(maybe) > len(sure):
            self.cores.append(Core(self.skin, self.size, maybe))
        self.zones = [self.everywhere()] if len(self.cores) > 1 else self.unclear(*self.cores)
        if self.empty():
            raise Impossible("there is no room for a hollow")

    def everywhere(self):
        return blends.Ball(tuple((a + b) / 2 for a, b in zip(*self.box)), math.dist(*self.box))

    def unclear(self, core):
        size = self.size
        out = self.skin.dims + core.feet + [Tube(seam, WIDE * size) for seam in core.odd]
        for crease in core.creases:
            out += [Tube(crease.seam, crease.reach)] * crease.lost
            out += [blends.Ball(end.spot, end.reach) for end in crease.ends if end.kind == "odd"]
        out += [blends.Ball(tip, reach) for _, side, tip, reach in core.tips if side is None]
        for one in self.skin.shown:
            for spot in one.spots[:: len(one.spots) // 12 + 1]:
                # Close to the edge, where a wall that is carried on would be.
                n, m = (normal(s.surface, spot) for s in (one.a, one.b))
                tries = [at(spot, (i * 0.9 * size, n), (j * 0.9 * size, m)) for i in (1, -1) for j in (1, -1)]
                if any(self.body.inside(q) and core.hollow(q)[0] is None for q in tries):
                    out.append(blends.Ball(spot, WIDE * size + 12 * one.wide))
        return out

    def depth(self, p):
        """How far a point of the part is inside the hollow."""
        found = [core.depth(p) for core in self.cores] or [0.0]
        return min(found, key=abs) if min(found) > 0 or max(found) < 0 else 0.0

    def outer(self, p, far):
        """Is a point outside the part before the shell, or too close to its surface to tell?"""
        return far < -self.body.sure or far <= self.body.sure and not self.body.inside(p)

    def value(self, p):
        far = self.body.value(p)
        return min(far, 0.0) if self.outer(p, far) else self.depth(p)

    def apply(self, p, far):
        """How far a point is inside after the shell."""
        return far if self.outer(p, far) else min(far, -self.depth(p))

    def empty(self):
        """Is there no hollow at all? If that is not clear, nothing is decided."""
        low, high = self.span
        count, heap = itertools.count(1), [(0.0, 0, low, tuple(b - a for a, b in zip(low, high)))]
        simple = len(self.cores) == 1 and not self.cores[0].inward
        simple = simple and not (self.cores[0].open and (self.cores[0].odd or self.skin.dims))
        walls = [sheet.surface for sheet in self.skin.sheets if simple and self.outermost(sheet)]
        opened = [sheet for sheet in self.skin.sheets if any((id(sheet), side) in self.cores[0].open for side in sheet.sides)]
        for _ in range(SEARCH):
            if not heap:
                # Far from the part there may be one in a step without a known end.
                if self.span == self.box:
                    return True
                break
            _, _, low, sides = heapq.heappop(heap)
            middle, half = tuple(a + s / 2 for a, s in zip(low, sides)), math.hypot(*sides) / 2
            if any(abs(s.far(middle)) + dot(tuple(map(abs, s.way)), sides) / 2 <= self.size + self.body.sure for s in walls):
                continue
            far = self.body.value(middle)
            inside, far = far > self.body.sure, self.depth(middle) if far > self.body.sure else far
            if simple and -half < far <= 0:
                gap = min((sheet.gap(middle) for sheet in opened), default=math.inf)
                if inside:
                    far = min(far, -self.cores[0].wall(middle, gap))
                elif far < -self.body.sure:
                    # The way to a point outside goes through a face.
                    far = min(far, -min(self.size, gap))
            if far > self.body.sure:
                return False
            if far > -half:
                k = max(range(3), key=lambda i: sides[i])
                sides = tuple(s / 2 if i == k else s for i, s in enumerate(sides))
                for start in low, tuple(a + s if i == k else a for i, (a, s) in enumerate(zip(low, sides))):
                    heapq.heappush(heap, (-far, next(count), start, sides))
        self.zones = [self.everywhere()]
        return False

    def outermost(self, sheet):
        """Is this a plane with the whole part on one side, so that all that is closer to it than the thickness is wall? What
        is between its faces has other walls, unless an open face looks the same way."""
        s, sides = sheet.surface, sheet.sides
        if s.kind != "plane" or len(sides) > 1 or any((id(sheet), side) in self.cores[0].open for side in sides):
            return False
        [side] = sides
        opened = [(face.sheet.surface, face.side) for faces in self.cores[0].open.values() for face in faces]
        return self.skin.beyond(s, side) and all(
            o.kind == "plane" and k * side * dot(o.way, s.way) <= 1e-9 for o, k in opened)

    def pieces(self):
        return [self]

    def lacking(self, piece):
        """The hollow stays as it is when a piece from before it is left out."""
        return None if piece is self else self

    def faces(self):
        """The surfaces on which the new faces lie."""
        out = []
        for sheet, side, depth, reach in (end for core in self.cores[-1:] for end in core.ends):
            s, move = sheet.surface, side * depth
            limits = [solid.grown(b, reach) for b in sheet.boxes]
            if s.kind == "plane":
                out.append(blends.Surface(s.kind, at(s.origin, (move, s.way)), s.way, None, *limits))
            elif s.kind == "ball":
                out += [blends.Surface(s.kind, s.origin, None, s.shape + move, *limits)] * (s.shape + move > self.skin.fine)
            elif s.shape[0] == "line":
                _, a, b = s.shape
                a = go(a, move, (-b[1], b[0]))
                there = abs(b[0]) > 1e-9 or a[0] > self.skin.fine
                out += [blends.Surface(s.kind, s.origin, s.way, ("line", a, b), *limits)] * there
            else:
                _, a, r = s.shape
                there = r + move > self.skin.fine
                out += [blends.Surface(s.kind, s.origin, s.way, ("circle", a, r + move), *limits)] * there
        return out

    def beside(self, draw, steps):
        """Points on both sides of the faces of the hollow, and under the open ones."""
        for sheet, side, depth, _ in (end for core in self.cores[-1:] for end in core.ends):
            for seam in sheet.seams:
                curve = seam.curve
                size = (seam.high - seam.low) * (curve.spot[0] if curve.round else 1)
                for ray in seam.rays:
                    if ray.sheet is not sheet or ray.side != side:
                        continue
                    q = go(curve.spot, draw.uniform(0, 0.5) * size, ray.way)
                    for foot in sheet.feet(curve.view.place(q, draw.uniform(seam.low, seam.high)))[:1]:
                        way = normal(sheet.surface, foot)
                        depths = [depth + k * step for step in steps for k in (1, -1)] + [self.size / 2, 1.5 * self.size]
                        yield from (at(foot, (side * d, way)) for d in depths)
