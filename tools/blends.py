"""Fillets and chamfers for `tools/solid.py`, with no kernel.

Along a straight edge between flat or parallel round faces, and along a circle around the axis of
both faces, a blend has the same cross-section everywhere. There it is a problem in the plane, and is worked
out exactly. Near every other edge that is selected, and at corners that need more, the answer is that it
cannot be decided. See docs/recipe-checker.md."""

from collections import namedtuple
import copy
import itertools
import math

import solid
from solid import TURN, at, cross, dot, from_axis, minus, unit

# Edges that turn by less than this are smooth, in radians. The protocol says so.
SMOOTH = 0.1
# How close a point has to be to the edge that it names, and how clearly one edge has to win, in mm.
NAMED, CLEARLY = 1e-6, 1e-4
STRAIGHT = 1e-9

# Nothing is told about a blend that is smaller than so many times the distance at which two faces count as one.
TINY = 1e4

# A blend that goes this far past the end of a face, in mm, counts as one that uses up all of it. The protocol says so.
OVER = 1e-6
# Where a line just touches a round wall, that place can be off by this much, in mm.
GRAZED = 1e-3
# A fillet of convex and hollow edges counts as at most so many steps in a row.
TURNS = 8
# Where the end of a blend is looked at, on each part of its outline.
SHARES = (0.02, 0.2, 0.4, 0.6, 0.8, 0.98)


class Impossible(ValueError):
    """The recipe asks for a blend that there cannot be."""


# In the plane. A profile is ("line", point, direction) or ("circle", center, radius).


def cross2(a, b):
    return a[0] * b[1] - a[1] * b[0]


def dot2(a, b):
    return a[0] * b[0] + a[1] * b[1]


def go(p, far, way):
    return p[0] + far * way[0], p[1] + far * way[1]


def toward(p, q):
    size = math.dist(p, q)
    return ((q[0] - p[0]) / size, (q[1] - p[1]) / size), size


def crossings(a, b, fine):
    """Where two profiles cross. Where they only touch there is no sharp edge."""
    if a[0] == "circle":
        a, b = b, a
    if a[0] == b[0] == "line":
        turn, gap = cross2(a[2], b[2]), (b[1][0] - a[1][0], b[1][1] - a[1][1])
        return [go(a[1], cross2(gap, b[2]) / turn, a[2])] if abs(turn) > STRAIGHT else []
    if a[0] == "line":
        _, center, r = b
        t = dot2((center[0] - a[1][0], center[1] - a[1][1]), a[2])
        foot, way = go(a[1], t, a[2]), a[2]
        off = math.dist(foot, center)
    else:
        (_, p, r), (_, q, s) = a, b
        gap = math.dist(p, q)
        if gap <= fine:
            return []
        straight, _ = toward(p, q)
        off = (gap * gap + r * r - s * s) / (2 * gap)
        foot, way = go(p, off, straight), (-straight[1], straight[0])
    if abs(off) >= r - fine:
        return []
    half = math.sqrt(r * r - off * off)
    return [go(foot, half, way), go(foot, -half, way)]


def tangent(profile, p):
    if profile[0] == "line":
        return profile[2]
    way, _ = toward(profile[1], p)
    return -way[1], way[0]


# Surfaces and the curves on which they meet.


class Surface:
    """A plane, a ball, or a profile that is turned about an axis: a line for a cylinder or a cone, and a
    circle for a ring. It keeps the boxes of all faces that lie on it. If some of these are farther apart than rounding explains, but too
    close to tell which one a point is on, it has `layers`: a surface for each place, with the boxes of the faces there. Each has them one by one too, as `parts`."""

    def __init__(self, kind, origin, way=None, shape=None, *boxes):
        self.kind, self.origin, self.way, self.shape, self.boxes, self.layers, self.parts = kind, origin, way, shape, list(boxes), [], []

    def far(self, p):
        """How far the point is from the surface, with a sign for its side."""
        gap = minus(p, self.origin)
        if self.kind == "plane":
            return dot(gap, self.way)
        if self.kind == "ball":
            return math.sqrt(dot(gap, gap)) - self.shape
        out, h = from_axis(gap, self.way)
        what, a, b = self.shape
        return cross2(b, (out - a[0], h - a[1])) if what == "line" else math.dist((out, h), a) - b

    def smooth(self, p):
        """Zero in the same places, but a polynomial of the point."""
        gap = minus(p, self.origin)
        if self.kind == "plane":
            return dot(gap, self.way)
        if self.kind == "ball":
            return dot(gap, gap) - self.shape**2
        out, h = from_axis(gap, self.way)
        out *= out
        what, a, b = self.shape
        if what == "line":
            return b[1] ** 2 * out - (b[0] * (h - a[1]) + b[1] * a[0]) ** 2
        return (out + (h - a[1]) ** 2 + a[0] ** 2 - b**2) ** 2 - 4 * a[0] ** 2 * out

    def moved(self, motion):
        out = Surface(self.kind, motion.point(self.origin), self.way and motion.way(self.way), self.shape, *map(motion.box, self.boxes))
        out.layers, out.parts = ([one.moved(motion) for one in some] for some in (self.layers, self.parts))
        return out

    @property
    def degree(self):
        return 1 if self.kind == "plane" else 4 if self.kind == "turned" and self.shape[0] == "circle" else 2

    def close(self, p):
        """At most the distance to the faces on it."""
        return max(abs(self.far(p)), min(solid.outside(b, p) for b in self.boxes))

    def spots(self):
        """Points that only this surface has all of."""
        if self.kind == "plane":
            side = unit(cross(self.way, (1, 0, 0) if abs(self.way[0]) < 0.7 else (0, 1, 0)))
            size = max(1.0, *(abs(c) for c in self.origin))
            return [self.origin, at(self.origin, (size, side)), at(self.origin, (size, cross(self.way, side)))]
        if self.kind == "ball":
            return [at(self.origin, (s * self.shape, w)) for w in ((1, 0, 0), (0, 1, 0), (0, 0, 1)) for s in (1, -1)]
        side = unit(cross(self.way, (1, 0, 0) if abs(self.way[0]) < 0.7 else (0, 1, 0)))
        what, a, b = self.shape
        if what == "line":
            # Away from the tip of a cone. There is nothing past it.
            size = math.copysign(max(a[0], 1.0), b[0])
            flat = [a, go(a, size, b)]
        else:
            flat = [go(a, b, w) for w in ((1, 0), (0, 1), (0, -1))]
        around = [side, cross(self.way, side)]
        return [at(self.origin, (q[0], w), (q[1], self.way)) for q in flat for w in (*around, tuple(-c for c in side))]


def faces(piece):
    """The surfaces of one extruded or turned sketch, or of another piece."""
    if isinstance(piece, solid.Moved):
        return [s.moved(piece.motion) for s in faces(piece.base)]
    if isinstance(piece, solid.Whole):
        if not hasattr(piece, "surfaces"):
            made = [s for one in piece.body.pieces() for s in faces(one)]
            piece.surfaces = merged(made, 10 * piece.body.sure)
        return piece.surfaces
    if hasattr(piece, "faces"):
        return piece.faces()
    outer, holes, skip = piece.sketch
    parts = [p for one in (outer, *holes) for p in one if p not in skip]
    out = []
    if isinstance(piece, solid.Extrusion):
        ends = [piece.low, piece.high]
        for part in parts:
            limits = solid.box([piece.place(q, h) for q in solid.ends(part) for h in ends])
            if part[0] == "line":
                way, _ = toward(part[1], part[2])
                normal = at((0, 0, 0), (way[1], piece.x), (-way[0], piece.y))
                out.append(Surface("plane", piece.place(part[1], 0), normal, None, limits))
            else:
                center, r = (part[1], part[2]) if part[0] == "circle" else (part[3], math.dist(part[1], part[3]))
                out.append(Surface("turned", piece.place(center, 0), piece.z, ("line", (r, 0.0), (0.0, 1.0)), limits))
        return out + [Surface("plane", piece.place((0, 0), h), piece.z, None, piece.box) for h in ends]
    for part in parts:
        if part[0] == "line":
            way, _ = toward(part[1], part[2])
            if abs(way[1]) < STRAIGHT:
                out.append(Surface("plane", piece.place((0, part[1][1]), 0), piece.along, None, piece.box))
            else:
                out.append(Surface("turned", piece.origin, piece.along, ("line", part[1], way), piece.box))
            continue
        center, r = (part[1], part[2]) if part[0] == "circle" else (part[3], math.dist(part[1], part[3]))
        if abs(center[0]) <= 10 * piece.least:
            out.append(Surface("ball", piece.place((0, center[1]), 0), None, r, piece.box))
        else:
            out.append(Surface("turned", piece.origin, piece.along, ("circle", center, r), piece.box))
    if not piece.whole:
        for angle in (piece.low, piece.high):
            limits = solid.box([piece.place(q, angle) for p in outer for q in solid.ends(p)])
            normal = at((0, 0, 0), (-math.sin(angle), piece.out), (math.cos(angle), piece.side))
            out.append(Surface("plane", piece.origin, normal, None, limits))
    return out


def slit(piece):
    """How wide the gap is that almost a whole turn leaves."""
    if isinstance(piece, solid.Moved):
        return slit(piece.base)
    if isinstance(piece, solid.Whole):
        return min(map(slit, piece.body.pieces()))
    if not hasattr(piece, "sketch"):
        return math.inf
    if piece.whole or isinstance(piece, solid.Extrusion):
        return math.inf
    return (TURN - (piece.high - piece.low)) * max(q[0] for part in piece.sketch[0] for q in solid.ends(part))


def merged(surfaces, fine):
    """Faces that lie on one surface count as one."""
    out = []
    for new in surfaces:
        kind, degree, spots = new.kind, new.degree, new.spots()
        for old in out:
            if old.kind == kind and old.degree == degree and all(abs(old.far(p)) <= fine for p in spots):
                layered(old, new, fine / 20)
                old.boxes += new.boxes
                break
        else:
            out.append(new)
    return out


def layered(old, new, most):
    """Keep faces apart that are to count as one, if they are farther from each other than rounding explains. That stays well below `most`, which
    is half of what a body calls `sure`. So any two in one layer are closer than that."""
    layers = old.layers or [alone(old)]
    for one in new.layers or [new]:
        # That of a loft knows its distance only close to it.
        spots = one.spots() if one.kind == "ruled" else [q for box in one.boxes for q in itertools.product(*zip(*box))]
        for layer in layers:
            if all(min(abs(layer.far(q) - one.far(q)), abs(layer.far(q) + one.far(q))) <= most for q in spots):
                layer.boxes += one.boxes
                layer.parts += alone(one).parts
                break
        else:
            layers.append(alone(one))
    old.layers = layers


def alone(surface):
    """The same surface, with lists of its own for more boxes and parts."""
    out = copy.copy(surface)
    out.boxes, out.layers, out.parts = list(surface.boxes), [], list(surface.parts)
    if not out.parts:
        part = copy.copy(out)
        part.boxes, part.parts = list(out.boxes), []
        out.parts.append(part)
    return out


def blurred(a, b, fine):
    """Do two layers of a surface have faces beside each other, with a gap that is more than rounding? A flat face is only as exact as it is long, so what
    counts is how far they are from each other where both of them are."""
    for one, two in itertools.product(a.parts, b.parts):
        for x, y in itertools.product(one.boxes, two.boxes):
            if solid.meet(solid.grown(x, fine), y):
                both = zip(map(max, x[0], y[0]), map(min, x[1], y[1]))
                if one.kind != "plane" or any(min(abs(one.far(q) - two.far(q)), abs(one.far(q) + two.far(q))) > fine / 20 for q in itertools.product(*both)):
                    return True
    return False


class Along:
    """A way to see things that are the same all along a direction: from its end, as x and y."""

    def __init__(self, origin, way):
        self.origin, self.way = origin, way
        self.x = unit(cross(way, (1, 0, 0) if abs(way[0]) < 0.7 else (0, 1, 0)))
        self.y = cross(way, self.x)

    def profile(self, s):
        if s.kind == "ruled":
            return None
        q = self.flat(s.origin)
        if s.kind == "plane" and abs(dot(s.way, self.way)) < STRAIGHT:
            n = dot(s.way, self.x), dot(s.way, self.y)
            return "line", q, (-n[1], n[0])
        if s.kind == "turned" and s.shape[0] == "line" and abs(s.shape[2][0]) < STRAIGHT:
            if math.sqrt(dot(*[cross(s.way, self.way)] * 2)) < STRAIGHT:
                return "circle", q, s.shape[1][0]
        return None

    def flat(self, p):
        gap = minus(p, self.origin)
        return dot(gap, self.x), dot(gap, self.y)

    def turn(self, p):
        return dot(minus(p, self.origin), self.way)

    def place(self, q, t):
        return at(self.origin, (q[0], self.x), (q[1], self.y), (t, self.way))

    def onward(self, t):
        return self.way

    def piece(self, outer, low, high):
        sketch = dict(origin=self.origin, x=self.x, y=self.y, outer=outer, holes=[])
        return solid.Extrusion(sketch, low, high)


class Around:
    """The same for what is turned about an axis: as the distance from it, and the height."""

    def __init__(self, origin, way):
        self.origin, self.way = origin, way
        self.x = unit(cross(way, (1, 0, 0) if abs(way[0]) < 0.7 else (0, 1, 0)))
        self.y = cross(way, self.x)

    def profile(self, s):
        if s.kind == "ruled":
            return None
        gap = minus(s.origin, self.origin)
        h = dot(gap, self.way)
        if s.kind == "plane":
            if math.sqrt(dot(*[cross(s.way, self.way)] * 2)) < STRAIGHT:
                return "line", (0.0, dot(gap, s.way) / dot(self.way, s.way)), (1.0, 0.0)
            return None
        aside = math.sqrt(dot(*[at(gap, (-h, self.way))] * 2))
        size = max(abs(c) for c in (*s.origin, *self.origin, 1e-9))
        if aside > 1e-10 * size:
            return None
        if s.kind == "ball":
            return "circle", (0.0, h), s.shape
        if math.sqrt(dot(*[cross(s.way, self.way)] * 2)) >= STRAIGHT:
            return None
        way = 1 if dot(s.way, self.way) > 0 else -1
        what, a, b = s.shape
        a = a[0], h + way * a[1]
        return (what, a, (b[0], way * b[1])) if what == "line" else (what, a, b)

    def flat(self, p):
        gap = minus(p, self.origin)
        return math.hypot(dot(gap, self.x), dot(gap, self.y)), dot(gap, self.way)

    def turn(self, p):
        gap = minus(p, self.origin)
        return math.atan2(dot(gap, self.y), dot(gap, self.x)) % TURN

    def place(self, q, t):
        return at(self.origin, (q[0] * math.cos(t), self.x), (q[0] * math.sin(t), self.y), (q[1], self.way))

    def onward(self, t):
        return at((0, 0, 0), (-math.sin(t), self.x), (math.cos(t), self.y))

    def piece(self, outer, low, high):
        sketch = dict(origin=self.origin, x=self.x, y=self.way, outer=outer, holes=[])
        return solid.Revolution(sketch, dict(origin=self.origin, direction=self.way), low, high)


def view(a, b):
    """How to look at two surfaces so that both are profiles, or None."""
    if "ruled" in (a.kind, b.kind):
        return None
    if touching(a, b):
        return "never"
    flat = [s for s in (a, b) if s.kind == "plane"]
    axes = [s for s in (a, b) if s.kind == "turned"]
    balls = [s for s in (a, b) if s.kind == "ball"]
    ways = []
    if len(flat) == 2:
        way = cross(a.way, b.way)
        ways = [Along(a.origin, unit(way))] if dot(way, way) > STRAIGHT**2 else []
        return ways[0] if ways else "never"
    if axes:
        ways = [Around(axes[0].origin, axes[0].way), Along(axes[0].origin, axes[0].way)]
    elif len(balls) == 2:
        gap = minus(b.origin, a.origin)
        ways = [Around(a.origin, unit(gap))] if dot(gap, gap) > 0 else []
        return ways[0] if ways else "never"
    else:
        ways = [Around(balls[0].origin, flat[0].way)]
    return next((v for v in ways if v.profile(a) and v.profile(b)), None)


def leaning(s):
    """Is this a cone?"""
    return s.kind == "turned" and s.shape[0] == "line" and abs(s.shape[2][0]) > STRAIGHT and abs(s.shape[2][1]) > STRAIGHT


def touching(a, b):
    """Does a cone only touch a plane or another cone, along one of its lines? So it is where a tangent outline leans."""
    if not leaning(a):
        a, b = b, a
    if not leaning(a) or not (b.kind == "plane" or leaning(b)):
        return False
    _, (r, k), (u, v) = a.shape
    middle = at(a.origin, (k, a.way))
    size = max(abs(c) for q in (a.origin, b.origin, middle) for c in q) + r
    if b.kind == "plane":
        up = dot(a.way, b.way)
        flat = math.sqrt(max(0.0, 1 - up * up))
        return abs(abs(up) - abs(u)) <= 1e-11 and flat > STRAIGHT and abs(abs(b.far(middle)) / flat - r) <= 1e-10 * size
    along = dot(a.way, b.way)
    if abs(along) < 1 - 1e-12:
        return False
    _, (s, h), (w, x) = b.shape
    away, up = from_axis(minus(middle, b.origin), b.way)
    s += (up - h) * w / x
    grows, other = u / v, math.copysign(1, along) * w / x
    return away > 1e-9 * size and (abs(grows - other) <= 1e-11 and abs(away - abs(r - s)) <= 1e-10 * size
                                   or abs(grows + other) <= 1e-11 and abs(away - r - s) <= 1e-10 * size)


# Where a curve goes through other surfaces.


def zeros(c, exact=None, noise=0.0):
    """The zeros of a polynomial between -1 and 1, between those of its derivative. Lowest power first. `exact` gives its value at a place
    where it is almost zero, or 0 if that is no more than rounding. By `noise` of its largest coefficient the polynomial may be off."""
    top = max(map(abs, c))
    while len(c) > 1 and abs(c[-1]) <= 1e-14 * top:
        c = c[:-1]
    if len(c) < 2:
        return []

    def f(x):
        out = 0.0
        for k in reversed(c):
            out = out * x + k
        return out

    marks = [-1.0, *zeros([k * v for k, v in enumerate(c)][1:]), 1.0]
    # Where it only touches zero, rounding could make two zeros of it, a little to both sides, or none at all. A place too many
    # does no harm. But a small ring is almost touched by a long line everywhere near it, so where the sign is certain, that decides.
    clear = max(1e-12, 100 * noise) * top
    touches = [x for x in marks[1:-1] if abs(f(x)) <= 1e-6 * top and not (exact and abs(f(x)) > clear and abs(v := exact(x)) > clear and v * f(x) > 0)]
    out, reach = list(touches), dict.fromkeys(touches, 1e-5)
    for x in touches if exact else ():
        # Two real zeros can also be this close, as at a very narrow hole. The polynomial does not tell them apart, and its value does.
        value, bend = exact(x), sum(k * (k - 1) * v * x ** (k - 2) for k, v in enumerate(c) if k > 1)
        if value * bend < 0:
            gap = math.sqrt(-2 * value / bend)
            if gap <= 1.5e-5:
                out += [t for t in (x - gap, x + gap) if -1 <= t <= 1]
                reach[x] = 2e-5
    for a, b in zip(marks, marks[1:]):
        fa, fb = f(a), f(b)
        if fa * fb > 0:
            continue
        for _ in range(60):
            m = (a + b) / 2
            if f(m) * fa > 0:
                a = m
            else:
                b = m
        if all(abs(a - x) > far for x, far in reach.items()):
            out.append((a + b) / 2)
    return sorted(out)


def fitted(f, n):
    """The polynomial of a degree through as many points."""
    xs = [math.cos(math.pi * (k + 0.5) / (n + 1)) for k in range(n + 1)]
    d = [f(x) for x in xs]
    for j in range(1, n + 1):
        for i in range(n, j - 1, -1):
            d[i] = (d[i] - d[i - 1]) / (xs[i] - xs[i - j])
    c = [0.0]
    for x, v in zip(reversed(xs), reversed(d)):
        c = [a - x * b for a, b in zip([0.0, *c], [*c, 0.0])]
        c[0] += v
    return c


class Curve:
    """A straight line or a circle on which surfaces meet: a spot in a view, from `low` to `high`."""

    def __init__(self, view, spot, low, high):
        self.view, self.spot, self.low, self.high = view, spot, low, high
        self.round = isinstance(view, Around)

    def place(self, t):
        return self.view.place(self.spot, t)

    def length(self):
        return (self.high - self.low) * (self.spot[0] if self.round else 1)

    def around(self):
        """The middle of a ball that holds it, and how large that is."""
        if self.round:
            return self.view.place((0.0, self.spot[1]), 0.0), self.spot[0]
        return self.place((self.low + self.high) / 2), (self.high - self.low) / 2

    def same(self, other, fine):
        """Is it the same curve?"""
        if self.round != other.round:
            return False
        marks = (0, 2, 4) if self.round else (other.low, other.high)
        return all(math.dist(self.view.flat(other.place(t)), self.spot) <= fine for t in marks)

    def through(self, s):
        """At which places does it go through a surface?"""
        if s.degree is None:
            return self.felt(s)

        def exact(t):
            p = self.place(t)
            return 0.0 if abs(s.far(p)) <= 1e-13 * max(map(abs, (*p, *s.origin))) else s.smooth(p)

        # The places are rounded as much as their largest coordinate is.
        large = max(map(abs, (*self.place(self.low), *self.place(self.high), *s.origin)))
        noise = lambda size: 1e-16 * (1 + 2 * s.degree * large / size)
        if not self.round:
            middle, half = (self.low + self.high) / 2, (self.high - self.low) / 2
            found = zeros(fitted(lambda x: s.smooth(self.place(middle + half * x)), s.degree), lambda x: exact(middle + half * x), noise(half))
            return [middle + half * x for x in found]
        # Four quarters that overlap a little, so that nothing falls between two of them.
        out, tan = [], math.tan(math.pi / 8 * 1.001)
        for k in range(4):
            start = k * TURN / 4

            def f(x):
                x *= tan
                return s.smooth(self.place(start + 2 * math.atan(x))) * (1 + x * x) ** s.degree

            found = zeros(fitted(f, 2 * s.degree), lambda x: exact(start + 2 * math.atan(x * tan)) * (1 + (x * tan) ** 2) ** s.degree, noise(self.spot[0]))
            out += [(start + 2 * math.atan(x * tan)) % TURN for x in found]
        return out

    def felt(self, s, most=3000):
        """The same for a surface that is no polynomial. It goes on by as much as there is certainly nothing."""
        out, t = [], self.low
        wide, size = self.spot[0] if self.round else 1, self.length()
        for _ in range(most):
            far = abs(s.far(self.place(t)))
            if far <= 1e-9 * size:
                out.append(t)
            t += max(far, 1e-7 * size) / wide
            if t >= self.high:
                return out
        # It stays close to the surface, so something may change everywhere.
        return out + [t + k / 100 * (self.high - t) for k in range(100)]


def squeezed(ends, surfaces, fine):
    """Two marks on a line are too close to feel out what is between them. Is there something? Rounding also puts marks of one place side by
    side, and a line can just touch a round wall. Then all of it is on both surfaces, as near as the checker takes for on them."""
    spots = *ends, tuple((a + b) / 2 for a, b in zip(*ends))
    return any(s and abs(s.far(p)) > fine for s in surfaces for p in spots)


def reach(a, b, line, slack):
    """Between which places can a straight line be on faces of both surfaces?"""
    low, high = math.inf, -math.inf
    start, way = line.origin, line.way
    for one in a.boxes:
        for two in b.boxes:
            t0, t1 = -math.inf, math.inf
            for i in range(3):
                near, far = max(one[0][i], two[0][i]) - slack, min(one[1][i], two[1][i]) + slack
                if near > far:
                    t0, t1 = 1, 0
                    break
                if abs(way[i]) < 1e-12:
                    if not near <= start[i] <= far:
                        t0, t1 = 1, 0
                    continue
                u, v = sorted(((near - start[i]) / way[i], (far - start[i]) / way[i]))
                t0, t1 = max(t0, u), min(t1, v)
            if t0 < t1:
                low, high = min(low, t0), max(high, t1)
    return (low, high) if low < high else None


def overlap(a, b, slack):
    return any(
        all(max(p[0][i], q[0][i]) - slack <= min(p[1][i], q[1][i]) + slack for i in range(3)) for p in a.boxes for q in b.boxes
    )


# The sharp edges of a body.

Edge = namedtuple("Edge", "curve low high whole sides convex")
Side = namedtuple("Side", "surface profile way")


class Edges:
    """All sharp edges of a body that lie on lines and circles, and the pairs of surfaces that may meet in others. With `within` only
    what reaches into one of these boxes, and an edge can end where it leaves them."""

    def __init__(self, body, within=None):
        self.body, self.fine, self.within = body, 10 * body.sure, within
        self.surfaces = merged([s for piece in body.pieces() for s in faces(piece)], self.fine)
        # Is there a slit so thin that its two sides count as one? Then all of this is wrong beside it.
        self.blurred = any(blurred(a, b, self.fine) for s in self.surfaces for a, b in itertools.combinations(s.layers, 2))
        # `unclear` is those of `others` that may meet in a line all the same.
        self.known, self.others, self.unclear = [], [], []
        # The pairs that are seen in one view, and the parts of all curves between the places where something may change.
        self.views, self.spans = [], []
        curves, around = [], [solid.around(*s.boxes) for s in self.surfaces]
        for i, a in enumerate(self.surfaces):
            (x, y, z), (u, v, w) = (tuple(c + k * self.fine for c in q) for q, k in zip(around[i], (-2, 2)))
            for j, ((p, q, r), (d, e, f)) in enumerate(around[:i]):
                if p > u or d < x or q > v or e < y or r > w or f < z:
                    continue
                b = self.surfaces[j]
                if not overlap(a, b, self.fine):
                    continue
                if not self.counts((tuple(map(max, (x, y, z), (p, q, r))), tuple(map(min, (u, v, w), (d, e, f))))):
                    continue
                see = view(a, b)
                if see == "never":
                    continue
                if see is None:
                    self.others.append((a, b))
                    if any(s.kind == "ruled" or s.kind == "turned" and s.shape[0] == "line" and abs(s.shape[2][0]) > STRAIGHT
                           for s in (a, b)):
                        self.unclear.append((a, b))
                    continue
                self.views.append((see, a, b))
                for new in self.curves(see, a, b):
                    old = next((c for c in curves if c.same(new, self.fine)), None)
                    if old is None:
                        curves.append(new)
                    elif not old.round:
                        marks = [old.view.turn(new.place(t)) for t in (new.low, new.high)]
                        old.low, old.high = min(old.low, *marks), max(old.high, *marks)
        for curve in curves:
            self.known += self.along(curve)

    def curves(self, see, a, b, meet=crossings):
        for spot in meet(see.profile(a), see.profile(b), self.fine):
            if isinstance(see, Around):
                if spot[0] > self.fine:
                    yield Curve(see, spot, 0.0, TURN)
                continue
            line = Along(see.place(spot, 0.0), see.way)
            limits = reach(a, b, line, self.fine)
            if limits:
                yield Curve(line, (0.0, 0.0), *limits)

    def counts(self, limits):
        return self.within is None or any(solid.meet(limits, box) for box in self.within)

    def along(self, curve):
        """The edges on a curve. Between two other faces nothing changes, so its middle tells."""
        marks, (middle, size) = [(curve.low, None), (curve.high, None)], curve.around()
        on, size, short = [], size * (1 + 1e-9) + 100 * self.fine, 100 * self.fine
        limits = solid.grown(curve_box(curve, curve.low, curve.high), short)
        for s in self.surfaces:
            if abs(s.far(middle)) > size:
                continue
            if all(abs(s.far(curve.place(curve.low + k * (curve.high - curve.low)))) <= self.fine for k in (0.13, 0.41, 0.77)):
                on.append(s)
            elif any(solid.meet(limits, box) for box in s.boxes):
                # The surface goes on past its faces, and there it changes nothing.
                marks += [(t, s) for t in curve.through(s) if s.close(curve.place(t)) <= short]
        short /= curve.spot[0] if curve.round else 1
        out, kept, narrow = [], None, False
        marks.sort(key=lambda mark: mark[0])
        for (low, one), (high, two) in zip(marks, marks[1:]):
            if high - low <= short:
                narrow = narrow or squeezed([curve.place(t) for t in (low, high)], (one, two), self.fine)
                continue
            if not self.counts(curve_box(curve, low, high)):
                kept, narrow = None, False
                continue
            self.spans.append((curve, low, high, on))
            found = self.sides(curve, (low + high) / 2, on)
            if kept and found and low - kept.high <= short and alike(kept, found):
                if narrow:
                    self.leave(*(side.surface for side in kept.sides))
                kept, narrow = kept._replace(high=high), False
                out[-1] = kept
                continue
            narrow = False
            kept = Edge(curve, low, high, False, *found) if found else None
            if kept:
                out.append(kept)
        # What is no longer than the steps that feel it out is no edge. At the tip of a pyramid rounding makes some.
        out = [edge for edge in out if edge.high - edge.low > 20 * short]
        if curve.round and out:
            first, last = out[0], out[-1]
            if first.low <= short and last.high >= TURN - short and alike(first, last[4:]):
                if first is last:
                    return [first._replace(low=0.0, high=TURN, whole=True)]
                out = [first._replace(low=last.low - TURN), *out[1:-1]]
        return out

    def leave(self, a, b):
        """What these two surfaces have in common is not clear."""
        self.others.append((a, b))
        self.unclear.append((a, b))

    def sides(self, curve, t, on):
        """The two faces beside a sharp edge at this place, and whether the edge is convex. None if there is none."""
        ways = []
        for s in on:
            profile = curve.view.profile(s)
            if profile is None or s.close(curve.place(t)) > self.fine:
                if profile is None:
                    self.leave(s, next(x for x in on if x is not s))
                continue
            way = tangent(profile, curve.spot)
            ways += [(math.atan2(k * way[1], k * way[0]) % TURN, Side(s, profile, (k * way[0], k * way[1]))) for k in (1, -1)]
        ways.sort(key=lambda w: w[0])
        groups = []
        for angle, side in ways:
            if groups and angle - groups[-1][0] < 1e-6:
                groups[-1][1].append(side)
            else:
                groups.append((angle, [side]))
        if len(groups) > 1 and groups[0][0] + TURN - groups[-1][0] < 1e-6:
            groups[0][1].extend(groups.pop()[1])
        if len(groups) < 2:
            return None
        step, inside = 1000 * self.fine, []
        for (a, _), (b, _) in zip(groups, groups[1:] + groups[:1]):
            m = a + ((b - a) % TURN) / 2
            inside.append(self.body.inside(curve.view.place(go(curve.spot, step, (math.cos(m), math.sin(m))), t)))
        changes = [i for i in range(len(groups)) if inside[i] is not inside[i - 1]]
        if None in inside or len(changes) > 2:
            self.leave(on[0], on[1])
            return None
        if not changes:
            return None
        # From the first change on, going round, there is material, and it ends at the second.
        first, second = changes if inside[changes[0]] else changes[::-1]
        angle = (groups[second][0] - groups[first][0]) % TURN
        if abs(angle - math.pi) <= SMOOTH:
            return None
        if len(groups[first][1]) > 1 or len(groups[second][1]) > 1:
            self.leave(on[0], on[1])
            return None
        return (groups[first][1][0], groups[second][1][0]), angle < math.pi


def alike(a, b):
    sides, convex = b[0], b[1]
    return a.convex == convex and all(x.surface is y.surface for x, y in zip(a.sides, sides))


def middle(edge):
    """The center of an edge, by its length."""
    c = edge.curve
    t, half = (edge.low + edge.high) / 2, (edge.high - edge.low) / 2
    if not c.round:
        return c.place(t)
    return c.view.place((c.spot[0] * (0.0 if edge.whole else math.sin(half) / half), c.spot[1]), t)


def off(edge, p):
    """How far a point is from an edge."""
    c = edge.curve
    t = c.view.turn(p)
    if c.round:
        t = edge.low + (t - edge.low) % TURN
        if edge.whole or t <= edge.high:
            return math.dist(c.view.flat(p), c.spot)
    elif edge.low <= t <= edge.high:
        return math.dist(c.view.flat(p), c.spot)
    return min(math.dist(p, c.place(edge.low)), math.dist(p, c.place(edge.high)))


# Which edges does a step name?


def lowest(edges, others, score, bound):
    """The edges with the least score. No other edge may come close, wherever it is on its faces."""
    if not edges:
        return None
    best = min(map(score, edges))
    if any(NAMED < score(e) - best < CLEARLY for e in edges):
        raise Impossible("two edges are nearly as good, so none is named")
    if any(bound(a, b) < best + CLEARLY for a, b in others):
        return None
    return [e for e in edges if score(e) <= best + NAMED]


def shared(a, b):
    """Boxes that hold every point on faces of both surfaces."""
    for p in a.boxes:
        for q in b.boxes:
            low, high = tuple(map(max, p[0], q[0])), tuple(map(min, p[1], q[1]))
            if all(x <= y + NAMED for x, y in zip(low, high)):
                yield low, high


def named(edges, selector):
    """The edges, and the pairs of surfaces whose other edges may be named too. None if that is not clear."""
    kind = selector["type"]
    if kind == "all":
        return edges.known, edges.others
    if kind == "through":
        p = selector["point"]
        found = [e for e in edges.known if off(e, p) <= NAMED]
        near = [(a, b) for a, b in edges.others if a.close(p) <= NAMED and b.close(p) <= NAMED]
        if near:
            return ([], near) if not found else None
        if len(found) != 1:
            raise Impossible("no edge goes through the point" if not found else "several edges go through the point")
        return found, []
    if kind == "parallel":
        way = selector["direction"]
        found = [e for e in edges.known if not e.curve.round and math.sqrt(dot(*[cross(e.curve.view.way, way)] * 2)) <= 1e-6]
        if not found and not edges.unclear and not edges.body.zones():
            raise Impossible("no edge has this direction")
        return found, edges.unclear
    if edges.body.zones():
        return None
    if kind == "nearest":
        p = selector["point"]
        found = lowest(
            edges.known,
            edges.others,
            lambda e: math.dist(p, middle(e)),
            lambda a, b: min((solid.outside(x, p) for x in shared(a, b)), default=math.inf),
        )
        if found is not None and len(found) > 1:
            raise Impossible("several edges are the nearest")
        return found and (found, [])
    way = selector["direction"]
    if kind == "extreme":
        found = lowest(
            edges.known,
            edges.others,
            lambda e: -dot(way, middle(e)),
            lambda a, b: -max((sum(max(w * u, w * v) for w, u, v in zip(way, *x)) for x in shared(a, b)), default=-math.inf),
        )
        return found and (found, [])
    # A flat face across the direction at the very top wins. Whatever else is the farthest is not clear.
    top = max(solid.highest(piece, way) for piece in edges.body.built())
    flat = [s for s in edges.surfaces if s.kind == "plane" and abs(dot(s.way, way)) > 1 - STRAIGHT]
    flat = [s for s in flat if abs(dot(s.origin, way) - top) <= NAMED]
    if len(flat) != 1:
        return None
    found = [e for e in edges.known if any(side.surface is flat[0] for side in e.sides)]
    return (found, [pair for pair in edges.others if flat[0] in pair]) if found else None


# The blend itself.


def offset(side, spot, ball, r):
    """The line or circle on which the middle of the ball is, for one face."""
    what, a, b = side.profile
    if what == "line":
        return what, go(spot, r, ball), b
    inward = dot2(ball, (a[0] - spot[0], a[1] - spot[1])) > 0
    if inward and r >= b:
        raise Impossible("the ball is too large for the round face")
    return what, a, b - r if inward else b + r


def section(edge, step, fine, sizes=None):
    """The outline of what a blend takes away or adds, and where it touches the two faces. A chamfer has a distance for each face."""
    spot = edge.curve.spot
    ways = [side.way for side in edge.sides]
    if not edge.convex:
        ways = ways[::-1]
    # The ball, or the flat, lies between the two faces, in the angle below half a turn.
    balls = [(-ways[0][1], ways[0][0]), (ways[1][1], -ways[1][0])]
    sides = edge.sides if edge.convex else edge.sides[::-1]
    if step["type"] != "fillet":
        if any(side.profile[0] == "circle" for side in sides):
            return None
        ends = [go(spot, size, way) for size, way in zip(sizes if edge.convex else sizes[::-1], ways)]
        return [("line", spot, ends[0]), ("line", ends[0], ends[1]), ("line", ends[1], spot)], ends, balls, sides
    r = step["radius"]
    lines = [offset(side, spot, ball, r) for side, ball in zip(sides, balls)]
    found = []
    for center in crossings(*lines, fine):
        ends, parts, good = [], [], True
        for side, way in zip(sides, ways):
            what, a, b = side.profile
            if what == "line":
                t = dot2((center[0] - spot[0], center[1] - spot[1]), way)
                ends.append(go(spot, t, way))
                parts.append(("line", spot, ends[-1]))
                good = good and t > fine
            else:
                out, _ = toward(a, center)
                ends.append(go(a, b, out))
                turn = 1 if cross2((spot[0] - a[0], spot[1] - a[1]), way) > 0 else -1
                parts.append(("arc", spot, ends[-1], a, turn))
                swept = turn * (math.atan2(out[1], out[0]) - math.atan2(spot[1] - a[1], spot[0] - a[0])) % TURN
                good = good and swept < math.pi
        if good:
            found.append((math.dist(center, spot), center, ends, parts))
    if not found:
        raise Impossible("there is no room for the ball")
    _, center, ends, parts = min(found)
    seen = [(q[0] - center[0], q[1] - center[1]) for q in ends]
    turn = 1 if cross2(*seen) > 0 else -1
    last = parts[1]
    back = ("line", last[2], last[1]) if last[0] == "line" else ("arc", last[2], last[1], last[3], -last[4])
    return [parts[0], ("arc", ends[0], ends[1], center, turn), back], ends, balls, sides


class Ball:
    """Where a corner is not decided: everything within a distance."""

    def __init__(self, center, r):
        self.center, self.r = center, r
        self.box = solid.grown((center, center), r)

    def gap(self, p):
        return math.dist(p, self.center) - self.r


class Pair:
    """Where a blend may be on an edge of two surfaces that nobody looked for."""

    def __init__(self, a, b, r):
        self.a, self.b, self.r = a, b, r
        self.box = min((solid.grown(solid.around(*s.boxes), r) for s in (a, b)), key=lambda limits: math.dist(*limits))

    def gap(self, p):
        return max(self.a.close(p), self.b.close(p)) - self.r


class Grown:
    """Where an earlier blend is not decided, and close to that."""

    def __init__(self, zone, r):
        self.zone, self.r = zone, r
        self.box = solid.grown(zone.box, r)

    def gap(self, p):
        return self.zone.gap(p) - self.r


def grown(zones, r):
    """These zones and what is close to them. Of a zone that has grown before, only the largest one counts, or there would be twice as many after every blend."""
    most = {}
    for zone in zones:
        first, size = (zone.zone, zone.r) if isinstance(zone, Grown) else (zone, 0.0)
        if id(first) not in most or most[id(first)][1] < size:
            most[id(first)] = first, size
    return [Grown(first, size + r) for first, size in most.values()]


class Elsewhere:
    """The same in a copy of the body."""

    def __init__(self, zone, motion):
        self.zone, self.motion, self.box = zone, motion, motion.box(zone.box)

    def gap(self, p):
        return self.zone.gap(self.motion.back(p))


class Everywhere:
    """Near any two faces."""

    def __init__(self, surfaces, r):
        self.surfaces, self.r = surfaces, r
        self.box = solid.grown(solid.around(*(b for s in surfaces for b in s.boxes)), r)

    def gap(self, p):
        first = second = math.inf
        for s in self.surfaces:
            if abs(s.far(p)) < second:
                first, second = sorted((first, second, s.close(p)))[:2]
        return second - self.r


Joint = namedtuple("Joint", "edge spot onward others")


def dimmed(zones, size, p, far):
    """How far a point is inside, if some places are not decided. Nothing deeper than the size of the blend changes."""
    if not zones:
        return far
    deep, least = max(0.0, abs(far) - size), abs(far)
    for zone in zones if deep < 3 * size else ():
        least = min(least, zone.gap(p))
        if least <= deep:
            break
    return math.copysign(max(deep, least) if deep < 3 * size else deep, far)


def made(body, step, like=None, edges=None, most=math.inf, turns=TURNS):
    """A fillet or a chamfer. A fillet of convex and hollow edges that meet counts as several steps, and the odd edges come first.

    `most` and `turns` end this where edges would have to come before themselves."""
    blend = Blend(body, step, like, edges)
    if not blend.ready:
        return blend
    early = blend.early()
    if not early:
        blend.build(body)
        return blend
    if len(early) == len(blend.chosen) or len(blend.chosen) >= most or not turns:
        blend.zones.append(Everywhere(blend.edges.surfaces, 3 * blend.size))
        return blend
    from meets import Several
    first, after = made(body, step, early, blend.edges, len(blend.chosen), turns - 1), body.now()
    after.actions.append((step["type"], first))
    rest = [edge for edge in blend.chosen if not any(again(edge, one, blend.fine) for one in first.chosen)]
    second = made(after, step, rest, turns=turns - 1)
    return Several([part for one in (first, second) for part in getattr(one, "parts", [one])], blend.zones, blend)


def again(edge, old, fine):
    """Is this edge a part of one that there was before?"""
    if edge.convex is not old.convex or not edge.curve.same(old.curve, fine):
        return False
    t = old.curve.view.turn(edge.curve.place((edge.low + edge.high) / 2))
    if old.curve.round:
        t = old.low + (t - old.low) % TURN
    return old.low <= t <= old.high


def tips(edge):
    """The ends of an edge, each with the direction in which it goes from there."""
    for t, way in () if edge.whole else ((edge.low, 1), (edge.high, -1)):
        yield edge.curve.place(t), tuple(way * c for c in edge.curve.view.onward(t))


def overlap_on(face, p, edge, shape, limits, walls):
    """How far a point of a face is inside of the strip that a blend takes of it, in mm. Below zero it is outside."""
    view, spot, best = edge.curve.view, edge.curve.spot, -math.inf
    t = view.turn(p)
    if edge.curve.round:
        t = limits[0] + (t - limits[0]) % TURN
    if not limits[0] <= t <= limits[1] or any(k * wall.far(p) < 0 for wall, k in walls):
        return best
    q = view.flat(p)
    for end, side in zip(shape[1], shape[3]):
        if side.surface is not face:
            continue
        what, a, b = side.profile
        if what == "line":
            gone, whole = (dot2((c[0] - spot[0], c[1] - spot[1]), side.way) for c in (q, end))
        else:
            start = math.atan2(spot[1] - a[1], spot[0] - a[0])
            turn = 1 if cross2((spot[0] - a[0], spot[1] - a[1]), side.way) > 0 else -1
            gone, whole = (b * ((turn * (math.atan2(c[1] - a[1], c[0] - a[0]) - start) + 1) % TURN - 1) for c in (q, end))
        best = max(best, min(gone, whole - gone))
    return best


def meeting(wall, p, way, later=False):
    """How far it is from a place to a wall. A round one is met twice. None if the way only passes by."""
    if wall.kind == "plane":
        return -wall.far(p) / dot(wall.way, way)
    gap = minus(p, wall.origin)
    gap, way = (at(v, (-dot(v, wall.way), wall.way)) for v in (gap, way))
    r, a, b = wall.shape[1][0], dot(way, way), dot(gap, way)
    rest = b * b - a * (dot(gap, gap) - r * r)
    return (-b + (1 if later else -1) * math.sqrt(rest)) / a if rest > 1e-6 * a * r * r else None


class Blend:
    """A fillet or a chamfer: what it cuts off, what it fills, and where it is not decided. `made` makes one."""

    def __init__(self, body, step, like=None, edges=None):
        """The edges are those that the step names, or that are `like` some of an earlier body. `edges` are all of this one, if they are known."""
        lengths = [step[name] for name in ("radius", "distance", "other") if name in step]
        self.step, self.size, self.chosen, self.sizes, self.uneven = step, max(lengths), [], [], step["type"] == "unequal_chamfer"
        self.cut, self.fill, self.zones = solid.Pieces(), solid.Pieces(), []
        # Pairs of surfaces that may meet in an edge that goes on from a chosen one, the corners where a ball comes to rest, and the
        # creases that it follows.
        self.near, self.rests, self.creases, self.ready = [], [], [], False
        if not min(lengths) > 0:
            raise Impossible("a blend has a size above zero")
        if body.lost():
            self.edges, self.zones = Edges(body, body.within), grown(body.zones(), self.unknown(body))
            return
        if self.uneven:
            # It names faces too, and shells know how to find those.
            from shells import Skin
            self.skin = Skin(body)
        self.unclear = []
        self.edges = edges = edges or (self.skin.edges if self.uneven else Edges(body, body.within))
        self.fine = edges.fine
        if edges.blurred or min(self.size, *map(slit, body.pieces())) < TINY * self.fine:
            # The steps with which the edges are felt out would be as large as the blend or the slit.
            self.give_up(body)
            return
        chosen, others = [], []
        if like is not None:
            found = [[edge for edge in edges.known if again(edge, old, self.fine)] for old in like]
            if not all(found):
                self.give_up(body)
                return
            chosen = [edge for edge in edges.known if any(edge is one for some in found for one in some)]
        elif not step["edges"]:
            raise Impossible("no edge is named")
        for selector in step["edges"] if like is None else ():
            found = named(edges, selector)
            if found is None:
                self.give_up(body)
                return
            chosen += [e for e in found[0] if not any(e is c for c in chosen)]
            others += found[1]
        chosen = self.carried_on(chosen)
        if others and self.goes_on(chosen, others):
            self.give_up(body)
            return
        self.chosen, self.unclear = chosen, others
        self.sizes = self.uneven_sizes() if self.uneven else [(self.size, self.size)] * len(self.chosen)
        self.size = max([self.size] + [max(two) for two in self.sizes if two])
        if others or body.zones() or None in self.sizes:
            most = self.unknown(body)
            self.zones += [Pair(a, b, most) for a, b in others] + grown(body.zones(), most)
        self.ready = True

    def unknown(self, body):
        """How far from both faces a blend can change anything along an edge that nobody has looked at. With an angle that is any distance, and from then on
        the size of the blend says so too."""
        if "angle" in self.step:
            self.size = max(self.size, math.dist(*body.box()))
        return 3 * self.size

    def give_up(self, body):
        """Nothing is known about which edges get the blend."""
        most = self.unknown(body)
        self.zones = [Everywhere(self.edges.surfaces, most)] + grown(body.zones(), most)

    def early(self):
        """The chosen edges that are the only convex or the only hollow one of three at one of their ends, where another chosen one meets them."""
        out = []
        for edge in self.chosen if self.step["type"] == "fillet" else ():
            for spot, _ in tips(edge):
                here = [e for e in self.edges.known if any(math.dist(spot, p) <= 100 * self.fine for p, _ in tips(e))]
                if len(here) == 3 and sum(e.convex is edge.convex for e in here) == 1:
                    if any(e is c for e in here if e is not edge for c in self.chosen):
                        out.append(edge)
                        break
        return out

    def uneven_sizes(self):
        """How far an unequal chamfer goes on the two sides of each edge. None where it is not clear which side is meant."""
        sure, maybe = self.skin.named(self.step["faces"])
        maybe = [face for face in maybe if not any(face is one for one in sure)]
        out, todo = [None] * len(self.chosen), set(range(len(self.chosen)))
        while todo:
            # All of an outline, and for each of its edges whether its first side is on the same side as that of the first edge.
            outline = {(first := min(todo)): True}
            for k in (order := [first]):
                for i in todo - set(outline):
                    same = self.alongside(self.chosen[k], self.chosen[i])
                    if same is not None:
                        outline[i] = same is outline[k]
                        order.append(i)
            todo -= set(outline)
            named, unclear = set(), False
            for i, same in outline.items():
                for side in (0, 1):
                    seen = [self.beside(face, self.chosen[i], side) for face in sure]
                    if True in seen:
                        named.add((side == 0) is same)
                    unclear = unclear or None in seen or any(self.beside(face, self.chosen[i], side) is not False for face in maybe)
            if unclear:
                continue
            if len(named) != 1:
                raise Impossible("both faces beside an edge are named" if named else "no face beside an edge is named")
            for i, same in outline.items():
                edge = self.chosen[i]
                sizes = self.step["distance"], self.other(edge)
                out[i] = sizes if (True in named) is same else sizes[::-1]
        return out

    def other(self, edge):
        """The distance on the other face, from the angle at the named one."""
        if "other" in self.step:
            return self.step["other"]
        (a, b), turn = (side.way for side in edge.sides), self.step["angle"]
        between = math.atan2(abs(cross2(a, b)), dot2(a, b))
        if turn + between >= math.pi - 1e-12:
            raise Impossible("a chamfer at this angle never reaches the other face")
        return self.step["distance"] * math.sin(turn) / math.sin(turn + between)

    def alongside(self, one, two):
        """If an edge carries on from another, is its first side on the same side of the outline? None if it does not."""
        for a in self.joints(one):
            for b in self.joints(two):
                if self.meet(a, b) and dot(a.onward, b.onward) < -math.cos(SMOOTH):
                    ways = []
                    for joint in (a, b):
                        curve = joint.edge.curve
                        home = curve.view.place(curve.spot, t := curve.view.turn(joint.spot))
                        size = 1e-3 * max(1.0, *map(abs, curve.spot))
                        ways += [minus(curve.view.place(go(curve.spot, size, side.way), t), home) for side in joint.edge.sides]
                    return dot(unit(ways[0]), unit(ways[2])) > dot(unit(ways[0]), unit(ways[3]))
        return None

    def beside(self, face, edge, k):
        """Is a named face the one on this side of an edge? None if that is not clear."""
        side, view, t = edge.sides[k], edge.curve.view, (edge.low + edge.high) / 2
        if face.sheet.surface is not side.surface:
            return False
        step, other = 1000 * self.fine, edge.sides[1 - k].way
        spot = go(edge.curve.spot, step, side.way)
        # Between the two faces is the material, or the gap at a hollow edge.
        deep = other if edge.convex else (-other[0], -other[1])
        if (side.surface.far(view.place(go(spot, step, deep), t)) > 0) is not (face.side > 0):
            return False
        [foot, *_] = face.sheet.feet(view.place(spot, t)) or [view.place(spot, t)]
        return face.has(foot)

    def joints(self, edge):
        for p, onward in tips(edge):
            sides = [side.surface for side in edge.sides]
            others = [s for s in self.edges.surfaces if s.close(p) <= 100 * self.fine and s not in sides]
            yield Joint(edge, p, onward, [s for s in others if len(others) == 1 or self.faced(s, p, sides + others)])

    def faced(self, s, p, surfaces):
        """Has a plane a face at a corner of these surfaces? The wall of a hollow can go exactly through a corner of the outside, and end before it. If that is
        not clear, it has one."""
        if any(o.kind != "plane" for o in surfaces):
            return True
        x = unit(cross(s.way, (1, 0, 0) if abs(s.way[0]) < 0.7 else (0, 1, 0)))
        y, turns, step = cross(s.way, x), [], 1000 * self.fine
        for o in surfaces:
            if o is not s:
                way = cross(s.way, o.way)
                turns += [math.atan2(k * dot(way, y), k * dot(way, x)) % TURN for k in (1, -1)]
        turns.sort()
        # In each of the sectors between the others the plane is a face everywhere or nowhere.
        for a, b in zip(turns, turns[1:] + [turns[0] + TURN]):
            q = at(p, (step * math.cos((a + b) / 2), x), (step * math.sin((a + b) / 2), y))
            if b - a < 1e-9:
                continue
            if any(abs(o.far(q)) < 30 * self.fine for o in surfaces if o is not s):
                return True
            seen = [self.edges.body.inside(at(q, (k * 10 * self.fine, s.way))) for k in (1, -1)]
            if None in seen or seen[0] is not seen[1]:
                return True
        return False

    def meet(self, a, b):
        return math.dist(a.spot, b.spot) <= 100 * self.fine

    def carried_on(self, chosen):
        """A blend goes on along every edge that goes on from a selected one."""
        chosen, k = list(chosen), 0
        while k < len(chosen):
            for joint in self.joints(chosen[k]):
                for edge in self.edges.known:
                    if any(edge is c for c in chosen):
                        continue
                    if any(math.dist(p, joint.spot) <= 100 * self.fine and dot(onward, joint.onward) < -math.cos(SMOOTH)
                           for p, onward in tips(edge)):
                        chosen.append(edge)
                self.near += [(joint, pair) for pair in self.edges.others if all(s.close(joint.spot) <= 100 * self.fine for s in pair)]
            k += 1
        return chosen

    def goes_on(self, chosen, pairs):
        """Can a blend get to yet another edge from these pairs of surfaces? Nobody knows where the edges of a pair end, so nobody knows which one."""
        return any(all(e is not c for c in chosen) for e in self.edges.known) or any(pair not in pairs for pair in self.edges.others)

    def outline(self, edge, sizes):
        """The section of the blend along an edge. None if that is not decided."""
        shape = section(edge, self.step, self.fine, sizes) if sizes else None
        least = min(q[0] for q in shape[1]) if shape and edge.curve.round else math.inf
        if least > self.fine:
            return shape
        if least >= -self.fine:
            # Around the axis the ball stays where it is. All that is on the axis but for rounding is put there.
            parts, ends, balls, sides = shape

            def put(q):
                return (0.0 if abs(q[0]) <= self.fine else q[0], q[1])

            return [(part[0], *(put(q) for q in part[1:-1]), part[-1]) if part[0] == "arc" else ("line", *map(put, part[1:]))
                    for part in parts], [put(q) for q in ends], balls, sides
        if self.step["type"] == "fillet" and least < -OVER:
            raise Impossible("the ball is too large for the round face")
        if edge.whole and least < -OVER:
            raise Impossible("the blend reaches the axis")
        return None

    def build(self, body):
        found = [self.outline(edge, sizes) for edge, sizes in zip(self.chosen, self.sizes)]
        joints = [list(self.joints(edge)) for edge in self.chosen]
        ends, made = [(j, shape) for js, shape in zip(joints, found) for j in js], []
        for edge, shape, mine in zip(self.chosen, found, joints):
            if shape is None:
                self.zones.append(Pair(edge.sides[0].surface, edge.sides[1].surface, 3 * self.size))
                continue
            limits, walls = [edge.low, edge.high], []
            for i, joint in enumerate(mine):
                far, more = self.beyond(body, joint, shape, ends)
                limits[i] += (-1, 1)[i] * far
                walls += more
            left = (limits[1] - limits[0]) * (edge.curve.spot[0] if edge.curve.round else 1)
            if left < -OVER:
                raise Impossible("the blends at both ends of an edge leave no room")
            if left <= 100 * self.fine:
                # They take all of it, or it is not clear if they do.
                if left < -100 * self.fine:
                    self.zones.append(Pair(edge.sides[0].surface, edge.sides[1].surface, 3 * self.size))
                continue
            piece = edge.curve.view.piece(shape[0], *limits)
            if walls:
                piece.walls = walls
            self.room(body, edge, shape, limits, walls, mine)
            (self.cut if edge.convex else self.fill).append(piece)
            made.append((edge, shape, limits, walls, mine, piece))
        left = [pair for joint, pair in self.near if not any(self.meet(joint, one) and all(s in rounds for s in pair) for one, rounds in self.creases)]
        if left:
            most = self.unknown(body)
            on = self.goes_on(self.chosen, left + self.unclear)
            self.zones += [Everywhere(self.edges.surfaces, most)] if on else [Pair(*pair, most) for pair in left]
        corners = [(None, None, None, None, rest.joints, rest) for rest in self.rests if self.settled(body, rest, made)]
        for one in made:
            self.apart(*one, made + corners)

    def beyond(self, body, joint, shape, ends):
        """How far the blend goes on past the end of its edge, and the surfaces that end it there. Below zero it ends before. Where that is
        not decided, there is a zone."""
        here = [(j, s) for j, s in ends if j.edge is not joint.edge and self.meet(j, joint)]
        known, fillet = all(s is not None for _, s in here), self.step["type"] == "fillet"
        if known and len(here) == 1 and dot(here[0][0].onward, joint.onward) < -1 + 1e-12:
            other = here[0][0].edge
            mine = [joint.edge.curve.view.place(q, joint.edge.curve.view.turn(joint.spot)) for q in shape[1]]
            its = [other.curve.view.place(q, other.curve.view.turn(joint.spot)) for q in here[0][1][1]]
            if all(min(math.dist(p, q) for q in its) <= 1000 * self.fine for p in mine):
                return 0.0, []
        if not here and (found := self.ended(body, joint, shape)):
            return found
        wide = max(math.dist(joint.edge.curve.spot, q) for q in shape[1])
        steep = min((abs(dot(normal(s, joint.spot), joint.onward)) for s in joint.others), default=0.0)
        planes = [side.surface for side in joint.edge.sides] + joint.others
        flat = len(planes) == 3 and all(s.kind == "plane" for s in planes)
        seen = self.octants(body, joint, planes) if known and flat and here else None
        alone = seen and sum(seen) == (1 if joint.edge.convex else 7)
        if seen and len(here) == 1:
            other, outline = here[0]
            if alone and (found := self.ended(body, joint, shape)):
                return found
            if self.turns_back(seen, joint, other, planes):
                if fillet:
                    way = self.mitre(joint, other)
                    p = joint.spot
                else:
                    # It goes on into the material, up to where the other chamfer has its face.
                    place, t = other.edge.curve.view.place, other.edge.curve.view.turn(joint.spot)
                    p, q = (place(end, t) for end in outline[1])
                    way = unit(cross(minus(q, p), other.onward))
                    way = way if dot(minus(joint.spot, p), way) > 0 else tuple(-c for c in way)
                if way:
                    return 3 * wide / steep, [(Surface("plane", p, way), 1)]
        if known and here and not self.uneven and (corner := self.corner(joint, [j for j, _ in here])):
            if fillet:
                return -corner.start(joint), []
            # A chamfer goes on up to the third face, and the corner takes the rest.
            if found := self.ended(body, joint, shape):
                return found
        if fillet and not here and self.creased(body, joint):
            return 0.0, []
        r = 3 * wide / max(steep, 0.05)
        self.zones.append(Ball(joint.spot, r))
        return 0.0, []

    def ended(self, body, joint, shape):
        """The same where the blend goes on up to one surface that ends the edge, a plane or a round wall. None if there is more than that:
        right behind it there has to be the same everywhere, the part or nothing."""
        view, wide = joint.edge.curve.view, max(math.dist(joint.edge.curve.spot, q) for q in shape[1])
        out, home, step = tuple(-c for c in joint.onward), view.turn(joint.spot), 1000 * self.fine
        across = [s for s in joint.others if s.kind == "plane" and abs(dot(s.way, out)) > 1 - STRAIGHT]
        wall = across[0] if across else joint.others[0] if joint.others else None
        if wall is None or len(across or joint.others) < len(joint.others) or joint.edge.curve.round and not across:
            return None
        steep = abs(dot(normal(wall, joint.spot), out))
        side = 1 if dot(normal(wall, joint.spot), joint.onward) > 0 else -1
        if across:
            found = 0.0, []
        elif steep < 1e-3:
            return None
        elif wall.kind == "plane":
            inside, found = False, (3 * wide / steep, [(wall, side)])
        elif wall.kind == "turned" and wall.shape[0] == "line" and abs(wall.shape[2][0]) < STRAIGHT:
            # Where a round wall begins on a line is a bent function, so what is between these three lines is between their places.
            marks = [[meeting(wall, view.place(q, home), out, later) for q in (joint.edge.curve.spot, *shape[1])] for later in (False, True)]
            if None in marks[0]:
                return None
            inside = side * wall.shape[2][1] > 0
            most = 2 * wall.shape[1][0] / math.sqrt(1 - dot(wall.way, out) ** 2)
            far = most + max(marks[1]) if inside else (max(marks[0]) + min(marks[1])) / 2
            if not inside and far <= max(marks[0]):
                return None
            found = max(0.0, far), [(wall, side)]
        else:
            return None
        seen = [set(), set(), set()]
        for k, part in enumerate(shape[0]):
            for share in SHARES:
                q, way = solid.somewhere(part, share)
                spots = sorted((go(q, i * 1e-5 * wide, way) for i in (1, -1)), key=lambda q: -solid.loop(shape[0], *q))
                # Across a face it has to be the same everywhere as well. If not, the wall ends before the blend does.
                for q, some in zip(spots, (seen[1], None if k == 1 else seen[k])):
                    if some is None:
                        continue
                    if joint.edge.curve.round:
                        back = 1 if dot(view.onward(home), out) > 0 else -1
                        p = view.place(q, home + back * step / max(q[0], step))
                    else:
                        p = view.place(q, home)
                        gone = 0.0 if across else meeting(wall, p, out, inside)
                        if gone is None:
                            return None
                        p = at(p, (gone + step / steep, out))
                    some.add(body.inside(p))
        return found if all(len(some) == 1 and None not in some for some in seen) else None

    def turns_back(self, seen, joint, other, planes):
        """Do two edges of one kind meet here at the end of an edge of the other kind? So it is at each corner of the mouth of a pocket. Then
        three of the eight parts are inside, or outside, and they are all on the same side of the face that both edges have."""
        shared = [k for k in (0, 1) if any(planes[k] is side.surface for side in other.edge.sides)]
        few = [k for k in range(8) if seen[k] is joint.edge.convex]
        return joint.edge.convex is other.edge.convex and len(shared) == 1 and len(few) == 3 and len({k >> shared[0] & 1 for k in few}) == 1

    def mitre(self, joint, other):
        """The plane in which two fillets meet, as the way across it. None if the faces beside them are not mirrored there."""
        way = unit(minus(joint.onward, other.onward))
        for side in joint.edge.sides:
            n = side.surface.way
            seen = at(n, (-2 * dot(n, way), way))
            if all(math.sqrt(dot(*[cross(seen, one.surface.way)] * 2)) > STRAIGHT for one in other.edge.sides):
                return None
        return way

    def octants(self, body, joint, planes):
        """Which of the eight parts that three planes make around a corner are inside? None if that is not clear."""
        ways = []
        for i in range(3):
            way = cross(planes[i - 1].way, planes[i - 2].way)
            size = dot(way, planes[i].way)
            if abs(size) < 1e-3:
                return None
            ways.append(tuple(c / size for c in way))
        step = 1000 * self.fine
        seen = []
        for k in range(8):
            q = at(joint.spot, *((step * (1 if k >> i & 1 else -1), way) for i, way in enumerate(ways)))
            seen.append(body.inside(q))
        return None if None in seen else seen

    def corner(self, joint, others):
        """The corner of blends on all edges between flat faces, all convex or all hollow. None if it is not one."""
        from meets import Flat, Rest
        for rest in self.rests:
            if self.meet(joint, rest.joints[0]):
                return rest
        joints, faces = [joint, *others], []
        here = [e for e in self.edges.known if any(math.dist(joint.spot, p) <= 100 * self.fine for p, _ in tips(e))]
        for one in joints:
            faces += [side.surface for side in one.edge.sides if side.surface not in faces]
        if len(here) != len(joints) or len(faces) != len(joints) or len(faces) != 2 + len(joint.others) or len(faces) < 3:
            return None
        if any(s.kind != "plane" for s in faces) or any(j.edge.convex is not joint.edge.convex for j in joints):
            return None
        normals = []
        for s in faces:
            beside = [any(s is side.surface for side in j.edge.sides) for j in joints]
            k = -1 if sum(dot(s.way, j.onward) for j in joints) > 0 else 1
            if sum(beside) != 2 or any(k * dot(s.way, j.onward) > (1e-9 if on else -1e-3) for on, j in zip(beside, joints)):
                return None
            normals.append(tuple(k * c for c in s.way))
        for j in joints:
            for side, other in zip(j.edge.sides, j.edge.sides[::-1]):
                if dot(normals[faces.index(other.surface)], self.along(j, side)) >= 0:
                    return None
        if self.step["type"] != "fillet" and len(joints) != 3:
            return None
        try:
            rest = (Rest if self.step["type"] == "fillet" else Flat)(joint.spot, normals, [j.onward for j in joints], self.size, self.fine)
        except Impossible:
            return None
        rest.joints = joints
        self.rests.append(rest)
        return rest

    def along(self, joint, side):
        """The way from the end of an edge into one of its faces, across the edge."""
        view, spot = joint.edge.curve.view, joint.edge.curve.spot
        t = view.turn(joint.spot)
        return minus(view.place(go(spot, 1, side.way), t), view.place(spot, t))

    def settled(self, body, rest, made):
        """Is there room for a corner? If so, this adds it."""
        ends, convex = [], rest.joints[0].edge.convex
        for joint, least in zip(rest.joints, rest.least):
            edge, clear = joint.edge, joint.edge.high - joint.edge.low
            for other, shape, _, walls, _, _ in made:
                if other is not edge:
                    continue
                for wall, _ in walls:
                    if abs(wall.far(rest.tip)) <= 100 * self.fine:
                        continue
                    # So far all of the section is there.
                    marks = [meeting(wall, edge.curve.view.place(q, edge.curve.view.turn(joint.spot)), joint.onward)
                             for q in (edge.curve.spot, *shape[1])] if wall.kind == "plane" else [least]
                    clear = min(clear, *marks)
            if least > clear + 100 * self.fine:
                break
            ends.append(clear)
        else:
            rest.finish(ends)
            if self.supported(body, rest, convex) and not any(
                    piece.value(p) > 100 * self.fine for *_, mine, piece in made if not any(self.meet(rest.joints[0], j) for j in mine)
                    for two in rest.touches() for p in two[:2]):
                (self.cut if convex else self.fill).append(rest)
                return True
        self.zones.append(Ball(rest.tip, rest.far))
        return False

    def supported(self, body, rest, convex):
        """Does the ball touch all faces around a corner, wherever it goes there?"""
        faces = [side.surface for joint in rest.joints for side in joint.edge.sides]
        for a, b, n in rest.touches():
            spots, size = [a], math.dist(a, b)
            if size > 1000 * self.fine:
                line = Curve(Along(a, unit(minus(b, a))), (0.0, 0.0), 0.0, size)
                marks = [t for t, _ in self.marks(line, self.edges.surfaces)]
                spots = [line.place((low + high) / 2) for low, high in zip(marks, marks[1:]) if high - low > 1000 * self.fine]
            for p in spots:
                back = minus(rest.tip, p)
                if not self.reaches(body, p, tuple(-c for c in n), unit(at(back, (-dot(back, n), n))), convex, faces):
                    return False
        return True

    def creased(self, body, joint):
        """Does the edge go on as the crease between two fillets of one radius, on faces that are square to each other? Then the ball follows it,
        until it has faded out."""
        from meets import Crease
        rounds = [s for s in joint.others if s.kind == "turned" and s.shape[0] == "line" and abs(s.shape[2][0]) < STRAIGHT]
        sides = [side.surface for side in joint.edge.sides]
        if len(rounds) != 2 or any(s.kind != "plane" for s in sides) or abs(dot(sides[0].way, sides[1].way)) > STRAIGHT:
            return False
        found = []
        for side in sides:
            for s in rounds:
                gap = minus(joint.spot, s.origin)
                gap, r = at(gap, (-dot(gap, s.way), s.way)), s.shape[1][0]
                if max(abs(dot(s.way, side.way)), abs(dot(s.way, joint.onward))) < STRAIGHT and abs(math.sqrt(dot(gap, gap)) - r) <= self.fine:
                    if math.sqrt(dot(*[cross(gap, side.way)] * 2)) <= 10 * self.fine:
                        found.append((tuple(math.copysign(1, dot(gap, side.way)) * c for c in side.way), r))
        if len(found) != 2 or abs(found[0][1] - found[1][1]) > self.fine:
            return False
        ((x, a), (y, _)), (one, two) = found, (self.along(joint, side) for side in joint.edge.sides)
        r, inside = self.step["radius"], [dot(one, y) < 0, dot(two, x) < 0]
        if inside[0] is not inside[1]:
            return False
        if inside[0] and r > a + OVER:
            raise Impossible("the ball is too large for the round face")
        if inside[0] and r > a - 100 * self.fine or r > 1.5 * a:
            return False
        way = 1 if inside[0] else -1
        crease = Crease(at(joint.spot, (-a, x), (-a, y)), x, y, tuple(-c for c in joint.onward), a, r, way,
                        min(0.1 * r, (joint.edge.high - joint.edge.low) / 2))
        # The lines on which the ball touches the two round faces, and the crease.
        lines = [lambda t, k=k: at((spot := crease.spot(t))[0], (r, spot[1][k])) for k in (0, 1)]
        ways = [lambda t, k=k: crease.spot(t)[1][k] for k in (0, 1)]
        lines.append(lambda t: crease.place(a * math.cos(t * math.pi / 2), a * math.cos(t * math.pi / 2), a * math.sin(t * math.pi / 2)))
        ways.append(lambda t: unit(at((0, 0, 0), *((1, w) for w in crease.spot(t)[1]))))
        nodes, step = [i / 32 for i in range(33)], 1000 * self.fine
        for line, out in zip(lines, ways):
            marks, spots = set(nodes), [line(t) for t in nodes]
            for s in self.edges.surfaces:
                if s in rounds:
                    continue
                far = [s.far(p) for p in spots]
                for k in range(32):
                    if (far[k] > 0) is not (far[k + 1] > 0):
                        low, high = nodes[k], nodes[k + 1]
                        for _ in range(40):
                            middle = (low + high) / 2
                            low, high = (middle, high) if (s.far(line(middle)) > 0) is (far[k] > 0) else (low, middle)
                        marks.add(low)
            for low, high in zip(sorted(marks), sorted(marks)[1:]):
                if high - low > 1e-6:
                    t = (low + high) / 2
                    seen = [body.inside(at(line(t), (k * step, out(t)))) for k in (-1, 1)]
                    if seen != [joint.edge.convex, not joint.edge.convex]:
                        return False
        self.creases.append((joint, rounds))
        (self.cut if joint.edge.convex else self.fill).append(crease)
        return True

    def reaches(self, body, p, ball, back, convex, sides):
        """Does the ball touch the face at this point? `ball` is the way to its middle, and `back` the way along the face to the edge. It may
        touch the far end of the face. None if it is not clear whether that is so."""
        step = 1000 * self.fine

        def rests(away):
            home = at(p, (away, back))
            seen = [body.inside(at(home, (k * step, ball))) for k in (1, -1)]
            return None if None in seen else seen == [convex, not convex]

        if rests(0.0):
            return True
        if rests(2 * step) and any(abs(s.far(p)) <= self.fine for s in self.edges.surfaces if s not in sides):
            return True
        return False if rests(OVER) is False else None

    def room(self, body, edge, shape, limits, walls, joints):
        """The ball or the cut has to touch both faces, all along the edge, up to the walls that end it."""
        (_, touch, balls, sides), curve = shape, edge.curve
        for q, ball, side in zip(touch, balls, sides):
            line, runs = Curve(curve.view, q, *limits), []
            back, _ = toward(q, curve.spot)
            if side.profile[0] == "circle":
                out, _ = toward(side.profile[1], q)
                back = max((-out[1], out[0]), (out[1], -out[0]), key=lambda way: dot2(way, back))
            turns = (0, -TURN) if curve.round else (0,)
            # On the axis it touches only one point.
            wide = max(q[0], self.fine) if curve.round else 1
            short = 1000 * self.fine / wide
            marks = self.marks(line, self.edges.surfaces + [wall for wall, _ in walls]) if wide > self.fine else [(t, None) for t in limits]
            for (a, one), (b, two) in zip(marks, marks[1:]):
                p = curve.view.place(q, (a + b) / 2)
                if any(k * wall.far(p) < 0 for wall, k in walls):
                    continue
                if b - a <= short and wide > self.fine:
                    if not squeezed([line.place(t) for t in (a, b)], (one, two), self.fine):
                        continue
                    touches = None
                else:
                    ways = (minus(curve.view.place(go(q, 1, way), (a + b) / 2), p) for way in (ball, back))
                    touches = self.reaches(body, p, *ways, edge.convex, [side.surface for side in sides])
                if touches is None and (b - a) * wide <= GRAZED and any(s and s.kind != "plane" and not squeezed(
                        [line.place(t) for t in (a, b)], (s,), self.fine) for s in (one, two)):
                    # The line just touches a round wall, and rounding moves that place far along it. All of this is on the wall too.
                    continue
                if touches is None:
                    self.zones.append(Pair(edge.sides[0].surface, edge.sides[1].surface, 3 * self.size))
                    return
                runs.append((touches, a, b))
            good = [k for k, (touches, _, _) in enumerate(runs) if touches]
            if len(good) == len(runs):
                continue
            if not good or not joints or len(good) <= good[-1] - good[0]:
                raise Impossible("a face ends before the blend touches it")
            for joint, end, until in zip(joints, (runs[0][1], runs[-1][2]), (runs[good[0]][1], runs[good[-1]][2])):
                there = [abs(t + turn - until) for s in joint.others for t in line.through(s) for turn in turns]
                if abs(until - end) > short and min(there, default=1) > short:
                    # Another face ends it. Kernels could do this in more than one way.
                    wide = max(math.dist(curve.spot, p) for p in touch)
                    self.zones.append(Ball(joint.spot, math.dist(joint.spot, line.place(until)) + 3 * wide))

    def marks(self, line, surfaces):
        """Both ends of a line, and between them where it goes through these surfaces, each with its surface."""
        low, high = line.low, line.high
        marks, turns, (middle, size) = [(low, None), (high, None)], (0, -TURN) if line.round else (0,), line.around()
        size = size * (1 + 1e-9) + 100 * self.fine
        for s in surfaces:
            if abs(s.far(middle)) > size:
                continue
            if any(abs(s.far(line.place(low + k * (high - low)))) > self.fine for k in (0.13, 0.41, 0.77)):
                marks += [(t + turn, s) for t in line.through(s) for turn in turns if low < t + turn < high]
        return sorted(marks, key=lambda mark: mark[0])

    def apart(self, edge, shape, limits, walls, joints, piece, made):
        """Two blends need a face each, or share one exactly. Around a corner that has more than one, they take a part of an edge from
        each other. If they take all of it, there is no room. A part anywhere else is not decided, nor is it
        whether nothing is left or very little."""
        others, foreign, corner, beside = [], [], [False, False], []
        for *strip, its, other in made:
            here = [any(self.meet(joint, x) for x in its) for joint in joints]
            if other is piece or not hasattr(other, "sketch") and any(here):
                continue
            if solid.meet(piece.box, other.box):
                others.append((strip, other))
                foreign += [(strip, other, its)] * (not any(here))
                beside += [(strip, its, here)] * (any(here) and strip[0] is not None)
                corner = [a or b for a, b in zip(corner, here)] or corner
        near = [s for _, other in others for s in faces(other)] + self.edges.surfaces
        low, high, view = max(edge.low, limits[0]), min(edge.high, limits[1]), edge.curve.view
        for q, ball, side in zip(*shape[1:]) if others else ():
            if edge.curve.round and q[0] <= self.fine:
                continue
            back, _ = toward(q, edge.curve.spot)

            def hit(t, away=0.0, some=others):
                # The other one may be on the other side of this face.
                spots = [view.place(go(go(q, away, back), k * 1000 * self.fine, ball), t) for k in (1, 0, -1)]
                known = [p for p in spots if all(z.gap(p) > 0 for z in self.zones)]
                if not known:
                    return None
                # Close to the end of its strip on this face a blend is so thin that its depth says nothing.
                return any(other.value(p) > 100 * self.fine for _, other, *_ in some for p in known) or any(
                    strip[0] and overlap_on(side.surface, spots[1], *strip) > self.fine for strip, *_ in some)

            def between(t, strip, its):
                """Does the blend on a short edge between this one and another one take the place where these two meet? All three have to share a flat face and
                be straight. Whether that blend has something left on both of its faces, `apart` finds out for itself."""
                if edge.curve.round or side.surface.kind != "plane" or not strip[0]:
                    return False
                return any(here[t > low] and not middle[0].curve.round and middle[0].convex is edge.convex is strip[0].convex
                           and all(any(x.surface is side.surface for x in e.sides) for e in (middle[0], strip[0]))
                           and any(self.meet(a, b) for a in ends for b in its)
                           and overlap_on(side.surface, view.place(q, t), *middle) > self.fine for middle, ends, here in beside)

            def before(t):
                """Is this place on the face, and not past a wall that ends the blend?"""
                return all(k * wall.far(view.place(q, t)) >= 0 for wall, k in walls)

            marks = [t for t, _ in self.marks(Curve(view, q, low, high), near + [wall for wall, _ in walls])]
            short = 1000 * self.fine / (q[0] if edge.curve.round else 1)
            middles = [t for a, b in zip(marks, marks[1:]) if b - a > short and before(t := (a + b) / 2)]
            taken = [hit(t) for t in middles]
            unclear = False
            if taken and all(taken) and all(hit(t) for t in marks if min(t - low, high - t) > short / 100 and before(t)):
                if all(hit(t, OVER) for t in middles):
                    raise Impossible("two blends run into each other")
                unclear = True
            free = [k for k, hit in enumerate(taken) if hit is False]
            first, last = (free[0], free[-1]) if free else (0, len(taken))
            parts = taken[:first], taken[first:last], taken[last:]
            unclear = unclear or any(True in part and not fine for part, fine in zip(parts, (corner[0], False, corner[1])))
            if foreign and walls:
                marks = [t for t, _ in self.marks(Curve(view, q, *limits), near + [wall for wall, _ in walls])]
                for t in ((a + b) / 2 for a, b in zip(marks, marks[1:]) if b - a > short):
                    if not low < t < high and before(t):
                        unclear = unclear or any(hit(t, 0.0, [one]) and not between(t, one[0], one[2]) for one in foreign)
            if unclear:
                self.zones.append(Pair(edge.sides[0].surface, edge.sides[1].surface, 3 * self.size))
                return

    @property
    def box(self):
        """What is outside of it does not change."""
        return solid.around(*(one.box for one in [*self.cut, *self.fill, *self.zones]))

    def pieces(self):
        return self.cut + self.fill

    def lacking(self, piece):
        """The same without one of its pieces."""
        out = copy.copy(self)
        out.cut, out.fill = (solid.Pieces(x for x in made if x is not piece) for made in (self.cut, self.fill))
        return out

    def apply(self, p, far):
        """How far a point is inside, after the blend."""
        if self.fill:
            far = max(far, solid.furthest(self.fill, p))
        if self.cut:
            far = min(far, -solid.furthest(self.cut, p))
        return dimmed(self.zones, self.size, p, far)


def normal(s, p):
    if s.kind == "plane":
        return s.way
    if s.kind == "ruled":
        return s.across(p)
    gap = minus(p, s.origin)
    # In the middle of a ball, on an axis or in the middle of a ring every way out is as good.
    if s.kind == "ball":
        return unit(gap) if dot(gap, gap) > 0 else (1.0, 0.0, 0.0)
    h = dot(gap, s.way)
    out = at(gap, (-h, s.way))
    out = unit(out if dot(out, out) > 0 else cross(s.way, (1, 0, 0) if abs(s.way[0]) < 0.7 else (0, 1, 0)))
    what, a, b = s.shape
    if what == "line":
        return at((0, 0, 0), (-b[1], out), (b[0], s.way))
    spot = from_axis(gap, s.way)
    way, _ = toward(a, spot) if math.dist(a, spot) > 0 else ((1.0, 0.0), 0.0)
    return at((0, 0, 0), (way[0], out), (way[1], s.way))


def edge_box(edge):
    return curve_box(edge.curve, edge.low, edge.high)


def curve_box(curve, low, high):
    """Holds a line from one place to another, and all of a circle."""
    if not curve.round:
        return solid.box([curve.place(low), curve.place(high)])
    middle = curve.view.place((0.0, curve.spot[1]), 0.0)
    return solid.grown((middle, middle), curve.spot[0])


def nearby(body, step):
    """A blend that names its edges with points, worked out from only as much of the body as it can depend on. So one of a thousand
    sees few pieces. Also the boxes that hold all of that, or None if it is the whole body."""
    size, named = max(step.get(name, 0) for name in ("radius", "distance", "other")), step["edges"] + step.get("faces", [])
    boxes, count = [], len(body.pieces())
    if step["edges"] and size > 0 and all(one["type"] == "through" for one in named):
        # What a point may name counts too, however small the blend is.
        boxes = [solid.grown((one["point"],) * 2, 4 * size + 2 * NAMED) for one in named]
    while boxes:
        part = body.near(boxes)
        if not part.pieces():
            break
        try:
            blend = made(part, step)
        except Impossible:
            # More of the body shows whether that is so.
            if len(part.pieces()) == count:
                break
            boxes = [solid.grown(box, math.dist(*box)) for box in boxes]
            continue
        if not blend.ready or blend.zones and "angle" in step:
            # What is not decided can be anywhere.
            break
        needed = [solid.grown(edge_box(edge), 10 * blend.size + 2 * NAMED) for edge in blend.chosen]
        more = [one for one in needed if not any(solid.around(box, one) == box for box in boxes)]
        if not more:
            return blend, boxes
        boxes += more
    return made(body, step), None
