"""Sweeps, lofts and extrusions up to a face for `tools/solid.py`, with no kernel.

A sweep and a loft are one piece each, although they are made of several stretches. A point is inside if it is in one of them,
and its distance is that to the nearest side or end. So nothing is unclear where two stretches meet. See docs/recipe-checker.md."""

from fractions import Fraction
import heapq
import itertools
import math

import blends
import solid
from solid import TURN, at, box, cross, dot, minus, outside, region, somewhere, unit
from steps import root

# A side of a loft whose four corners are this close to a plane, as a share of the size of the loft, counts as flat.
FLAT = 1e-12
# So often an arc is halved before the answer is that the point is on it.
HALVES = 40


# What a sweep and a loft have in common.


class Chain:
    """Stretches one after the other. Each says of a point how far it is inside its sides (below zero outside), how far it is past
    its ends (below zero between them), and how far it is from the plane of each end."""

    whole, zones, loose = False, (), 0.0

    def join(self, stretches):
        self.stretches, self.box = stretches, solid.around(*(one.box for one in stretches))
        self.origin = stretches[0].place
        size = max(abs(c) for q in self.box for c in q)
        # Two stretches meet where a point is this close to both.
        self.slack = self.loose + 4e-15 * size

    def value(self, p):
        near, inside, last = math.inf, False, len(self.stretches) - 1
        for k, one in enumerate(self.stretches):
            gap = outside(one.box, p)
            if gap >= near:
                continue
            side, past, start, end = one.look(p)
            inside = inside or side > 0 and past <= self.slack
            near = min(near, max(abs(side), past))
            if not self.closed:
                if k == 0 and one.first:
                    near = min(near, max(start, one.off_end(p, 0, side)))
                if k == last and one.last:
                    near = min(near, max(end, one.off_end(p, 1, side)))
        near = max(0.0, near - self.loose)
        return near if inside else -near

    def faces(self):
        out = [s for one in self.stretches for s in one.sides()]
        if not self.closed:
            ends = self.stretches[0].cap(0), self.stretches[-1].cap(1)
            out += [blends.Surface("plane", spot, way, None, limits) for spot, way, limits in filter(None, ends)]
        return out

    def highest(self, way):
        return max(one.highest(way) for one in self.stretches)

    def beside(self, draw, steps):
        """Points on both sides of every face."""
        for one in self.stretches:
            for spot, way in one.spots(draw, len(steps)):
                for step in steps:
                    yield from (at(spot, (k * step, way)) for k in (1, -1))
        for one, k in () if self.closed else ((self.stretches[0], 0), (self.stretches[-1], 1)):
            if not (end := one.cap(k)):
                continue
            _, way, _ = end
            for step in steps:
                if spot := one.within(draw, k, step):
                    yield from (at(spot, (j * step, way)) for j in (1, -1))


def inner(sketch, draw, step):
    """A point of a sketch that is deeper than this. None if there is none, or it is hard to find."""
    (a, b), (c, d) = ([pick(q) for q in zip(*(q for part in sketch[0] for q in solid.ends(part)))] for pick in (min, max))
    tries = ((draw.uniform(a, c), draw.uniform(b, d)) for _ in range(50))
    return next((q for q in tries if region(sketch, *q) > step), None)


def support(outline, x, y):
    """The largest value of x * u + y * v on an outline."""
    size, best = math.hypot(x, y), -math.inf
    for part in outline:
        spots = list(part[1:3]) if part[0] != "circle" else [part[1]]
        if part[0] != "line" and size > 0:
            center = part[1] if part[0] == "circle" else part[3]
            r = part[2] if part[0] == "circle" else math.dist(part[1], center)
            w = x / size, y / size
            if part[0] == "circle" or solid.turned(*((q[0] - center[0], q[1] - center[1]) for q in part[1:3]), w, part[4]):
                spots.append((center[0] + r * w[0], center[1] + r * w[1]))
        best = max(best, *(q[0] * x + q[1] * y for q in spots))
    return best


# Sweeps.


class Straight:
    """A sketch that is moved along a line. Each end is a point and the way from there into the stretch. It is square to the line, or
    halves a corner."""

    first = last = True

    def __init__(self, sketch, length, ends):
        reach = max(math.dist(q, (0, 0)) for part in sketch["outer"] for q in solid.ends(part))
        z = cross(sketch["x"], sketch["y"])
        # How much longer than the line it can get at a corner.
        more = []
        for spot, way in ends:
            lean = abs(dot(z, way))
            more.append((reach + math.dist(spot, sketch["origin"])) * math.sqrt(max(0.0, 1 - lean * lean)) / lean if lean < 1 - 1e-15 else 0.0)
        self.piece = solid.Extrusion(sketch, -more[0], length + more[1])
        self.ends, self.box, self.place = ends, self.piece.box, sketch["origin"]

    def look(self, p):
        one = self.piece
        far = minus(p, one.origin)
        gaps = [dot(minus(p, spot), way) for spot, way in self.ends]
        return region(one.sketch, dot(far, one.x), dot(far, one.y)), -min(gaps), abs(gaps[0]), abs(gaps[1])

    def off_end(self, p, k, side):
        return -side

    def sides(self):
        return blends.faces(self.piece)[:-2]

    def cap(self, k):
        return *self.ends[k], self.box

    def spots(self, draw, count):
        one = self.piece
        for part in (part for loop in (one.sketch[0], *one.sketch[1]) for part in loop):
            for _ in range(count):
                q, (u, v) = somewhere(part, draw.random())
                home = one.place(q, 0.0)
                low, high = (dot(minus(spot, home), way) / dot(one.z, way) for spot, way in self.ends)
                yield at(home, (draw.uniform(low, high), one.z)), at((0, 0, 0), (u, one.x), (v, one.y))

    def within(self, draw, k, step):
        one = self.piece
        if q := inner(one.sketch, draw, step):
            home, (spot, way) = one.place(q, 0.0), self.ends[k]
            return at(home, (dot(minus(spot, home), way) / dot(one.z, way), one.z))

    def highest(self, way):
        """Highest is an end. There it is as if the sketch lay in the plane of that end."""
        one, best = self.piece, -math.inf
        for spot, out in self.ends:
            lean = dot(one.z, out)
            slope = [dot(w, way) - dot(w, out) / lean * dot(one.z, way) for w in (one.x, one.y)]
            home = at(one.origin, (dot(minus(spot, one.origin), out) / lean, one.z))
            best = max(best, dot(home, way) + support(one.sketch[0], *slope))
        return best


class Bend:
    """A sketch that is turned about an axis, from angle 0."""

    first = last = True

    def __init__(self, sketch, axis, angle):
        self.piece = solid.Revolution(sketch, axis, 0.0, angle)
        self.box, self.place = self.piece.box, sketch["origin"]

    def look(self, p):
        one = self.piece
        far = minus(p, one.origin)
        x, y = dot(far, one.out), dot(far, one.side)
        out, angle = math.hypot(x, y), math.atan2(y, x) % TURN
        gaps = []
        for gap in (angle, abs(angle - one.high)):
            gap = min(gap, TURN - gap)
            gaps.append(out * math.sin(gap) if gap < math.pi / 2 else out)
        return region(one.sketch, out, dot(far, one.along)), min(gaps) * (-1 if angle <= one.high else 1), *gaps

    def off_end(self, p, k, side):
        return -side

    def sides(self):
        return blends.faces(self.piece)[:-2]

    def cap(self, k):
        one, angle = self.piece, (0.0, self.piece.high)[k]
        c, s = math.cos(angle), math.sin(angle)
        return one.origin, at((0, 0, 0), (-s, one.out), (c, one.side)), self.box

    def spots(self, draw, count):
        one = self.piece
        for part in (part for loop in (one.sketch[0], *one.sketch[1]) for part in loop):
            for _ in range(count):
                (q, (u, v)), t = somewhere(part, draw.random()), draw.uniform(0.0, one.high)
                yield one.place(q, t), at((0, 0, 0), (u * math.cos(t), one.out), (u * math.sin(t), one.side), (v, one.along))

    def within(self, draw, k, step):
        q = inner(self.piece.sketch, draw, step)
        return q and self.piece.place(q, (0.0, self.piece.high)[k])

    def highest(self, way):
        """At an end, or where it is turned towards this way."""
        one = self.piece
        x, y, z = dot(one.out, way), dot(one.side, way), dot(one.along, way)
        top = math.atan2(y, x) % TURN
        turns = [0.0, one.high] + [top] * (top < one.high)
        return dot(one.origin, way) + max(support(one.sketch[0], x * math.cos(t) + y * math.sin(t), z) for t in turns)


def exact(a):
    return tuple(Fraction(c) for c in a)


def swing(origin, axis, start, end):
    """The turn about an axis that takes one direction to another. All of it is worked out exactly and rounded once."""
    size = root(dot(axis, axis))
    n = tuple(c / size for c in axis)
    cosine, turn = dot(start, end), dot(cross(start, end), n)
    whole = root(cosine**2 + turn**2)
    cosine, turn = cosine / whole, turn / whole
    hand = ((0, -n[2], n[1]), (n[2], 0, -n[0]), (-n[1], n[0], 0))
    rows = [[(i == j) * cosine + (1 - cosine) * n[i] * n[j] + turn * hand[i][j] for j in range(3)] for i in range(3)]
    return solid.Motion.about(origin, rows)


class Sweep(Chain):
    """A sketch that is carried along lines and arcs, and stays as it is beside them."""

    def __init__(self, sketch, path):
        self.closed = path[-1][2] == path[0][1]
        ways = []
        for form, start, end, *rest in path:
            if form == "line":
                way = minus(exact(end), exact(start))
                ways.append((way, way))
            else:
                center, normal = map(exact, rest)
                ways.append(tuple(cross(normal, minus(exact(q), center)) for q in (start, end)))
        # At each joint, the plane between the two stretches: a point on it, and the way in which the path goes through.
        middles, corners = [], []
        for k, (form, start, *_) in enumerate(path):
            before = ways[k - 1][1] if k or self.closed else None
            a, b = (unit(tuple(map(float, w))) for w in (before or ways[k][0], ways[k][0]))
            corner = before and path[k - 1][0] == form == "line" and math.sqrt(dot(*[cross(a, b)] * 2)) > 1e-9
            middles.append((start, unit(at(a, (1, b))) if corner else b))
            corners.append(corner)
        middles.append(middles[0] if self.closed else (path[-1][2], unit(tuple(map(float, ways[-1][1])))))

        motion, stretches, seen = solid.Motion.shifted([0, 0, 0]), [], []
        for k, (form, start, end, *rest) in enumerate(path):
            if k and corners[k]:
                motion = motion.then(swing(start, cross(ways[k - 1][1], ways[k][0]), ways[k - 1][1], ways[k][0]))
            here = placed(sketch, motion)
            seen.append(here)
            if form == "line":
                (p, a), (q, b) = middles[k : k + 2]
                stretches.append(Straight(here, math.dist(start, end), [(p, a), (q, tuple(-c for c in b))]))
                motion = motion.then(solid.Motion.shifted(minus(exact(end), exact(start))))
            else:
                center, normal = map(exact, rest)
                first, last = minus(exact(start), center), minus(exact(end), center)
                turn = swing(center, normal, first, last)
                angle = math.atan2(float(dot(cross(first, last), normal)), float(dot(first, last))) % TURN
                stretches.append(Bend(here, dict(origin=rest[0], direction=unit(rest[1])), angle))
                motion = motion.then(turn)
        self.join(stretches)
        self.loose = self.steps(seen, middles)
        self.slack += self.loose

    def steps(self, seen, middles):
        """How far two stretches are apart where they meet. The numbers of a path are rounded, so its lines and arcs do not go on quite
        smoothly. Closer than that to a side nothing is certain."""
        spots, most = [q for part in seen[0]["outer"] for q in solid.ends(part)], 0.0
        for k, one in enumerate(self.stretches):
            if k == len(self.stretches) - 1 and not self.closed:
                break
            following, (spot, way) = seen[(k + 1) % len(seen)], middles[k + 1]
            z = cross(following["x"], following["y"])
            for q in spots:
                p = at(following["origin"], (q[0], following["x"]), (q[1], following["y"]))
                p = at(p, (dot(minus(spot, p), way) / dot(z, way), z))
                if isinstance(one, Straight):
                    far = minus(p, one.piece.origin)
                    most = max(most, math.dist((dot(far, one.piece.x), dot(far, one.piece.y)), q))
                else:
                    home = at(seen[k]["origin"], (q[0], seen[k]["x"]), (q[1], seen[k]["y"]))
                    ways = one.piece.out, one.piece.side, one.piece.along
                    (a, b, c), (d, e, f) = ([dot(minus(r, one.piece.origin), w) for w in ways] for r in (home, p))
                    most = max(most, math.dist((math.hypot(a, b), c), (math.hypot(d, e), f)))
        # Where nothing but the last digit differs, `Body.sure` covers it.
        return 2 * most if most > 4e-15 * max(abs(c) for q in self.box for c in q) else 0.0


def placed(sketch, motion):
    return sketch | dict(origin=motion.point(sketch["origin"]), x=motion.way(sketch["x"]), y=motion.way(sketch["y"]))


# Lofts. First the sides that a straight line makes between two lines.


class Between:
    """The surface that joins two straight edges, from a to b and from c to d, by lines between points that match. The four corners span
    a wedge. In it, each point is a mix of the corners with four shares, and it is on the surface where a * d = b * c."""

    def __init__(self, a, b, c, d, size):
        self.corners, self.size = (a, b, c, d), size
        self.zero, self.bend = 0.0, 0.0
        # A narrow surface is long one way and short the other. Two long sides that are almost parallel would say little of its direction.
        n = cross(at(minus(b, a), (1, minus(d, c))), at(minus(c, a), (1, minus(d, b))))
        whole = math.sqrt(dot(n, n))
        self.normal = tuple(v / whole for v in n) if whole > 0 else (0.0, 0.0, 1.0)
        middle = tuple(sum(v) / 4 for v in zip(a, b, c, d))
        self.middle, self.thick = middle, max(abs(dot(minus(q, middle), self.normal)) for q in (a, b, c, d)) * 2
        self.flat = self.thick <= FLAT * size
        # Across each edge, how far out the four corners go.
        self.edges = []
        for p, q in ((a, b), (b, d), (d, c), (c, a)):
            way = minus(q, p)
            if dot(way, way) > (1e-14 * size) ** 2 and (way := cross(way, self.normal)) != (0, 0, 0):
                way = unit(way)
                self.edges.append((max(self.corners, key=lambda q: dot(q, way)), way))
        # Is `look` above zero on the side to which the normal goes?
        self.front = self.flat or dot(minus(at(a, (1, d)), at(b, (1, c))), self.normal) > 0
        if self.flat:
            return
        self.forms = []
        for k in range(4):
            others = [self.corners[i] for i in range(4) if i != k]
            one = min(others, key=lambda q: math.prod(math.dist(q, r) for r in others if r is not q))
            two, three = (q for q in others if q is not one)
            n = cross(minus(two, one), minus(three, one))
            high = dot(n, minus(self.corners[k], one))
            self.forms.append((one, tuple(v / high for v in n), abs(high) / math.sqrt(dot(n, n))))
        (_, na, _), (_, nb, _), (_, nc, _), (_, nd, _) = self.forms
        rows = [[na[i] * nd[j] + nd[i] * na[j] - nb[i] * nc[j] - nc[i] * nb[j] for j in range(3)] for i in range(3)]
        self.curved = math.sqrt(sum(v * v for row in rows for v in row))

    def look(self, p):
        """How far a point is from the surface, at least, with a sign for its side."""
        if self.flat:
            far = dot(minus(p, self.middle), self.normal)
            aside = max([dot(minus(p, q), way) for q, way in self.edges], default=0.0)
            near = max(0.0, (math.hypot(far, aside) if aside > 0 else abs(far)) - self.thick)
            return near if far > 0 else -near
        (qa, na, ha), (qb, nb, hb), (qc, nc, hc), (qd, nd, hd) = self.forms
        a, b, c, d = dot(minus(p, qa), na), dot(minus(p, qb), nb), dot(minus(p, qc), nc), dot(minus(p, qd), nd)
        off = max(-a * ha, -b * hb, -c * hc, -d * hd)
        aside = max([dot(minus(p, q), way) for q, way in self.edges], default=0.0)
        if aside > 0:
            off = max(off, math.hypot(aside, max(0.0, abs(dot(minus(p, self.middle), self.normal)) - self.thick)))
        return self.solved(a * d - b * c, at((0, 0, 0), (d, na), (a, nd), (-c, nb), (-b, nc)), off)

    def slope(self, p):
        """The direction in which `look` grows, and about how far the surface is, also where it would go on past its edges."""
        if self.flat:
            return self.normal, dot(minus(p, self.middle), self.normal)
        a, b, c, d = (dot(minus(p, q), n) for q, n, _ in self.forms)
        (_, na, _), (_, nb, _), (_, nc, _), (_, nd, _) = self.forms
        way = at((0, 0, 0), (d, na), (a, nd), (-c, nb), (-b, nc))
        steep = math.sqrt(dot(way, way))
        return (tuple(v / steep for v in way), (a * d - b * c) / steep) if steep > 0 else (self.normal, 0.0)

    def solved(self, f, slope, off=0.0):
        steep = math.sqrt(dot(slope, slope))
        near = 2 * abs(f) / (steep + math.sqrt(steep * steep + 2 * self.curved * abs(f))) if f else 0.0
        near = max(near * (1 - 1e-9), off * (1 - 1e-9))
        return near if f > 0 else -near

    def place(self, s, t):
        a, b, c, d = self.corners
        return at((0, 0, 0), ((1 - s) * (1 - t), a), (s * (1 - t), b), ((1 - s) * t, c), (s * t, d))

    def across(self, s, t):
        """The direction square to it at one of its points."""
        a, b, c, d = self.corners
        along = at((0, 0, 0), (t - 1, a), (1 - t, b), (-t, c), (t, d))
        up = at((0, 0, 0), (s - 1, a), (-s, b), (1 - s, c), (s, d))
        if dot(along, along) == 0:
            along = minus(b, a)
        return unit(cross(along, up))


def angle(p, a, b, c):
    """The solid angle at which a triangle is seen from a point, with a sign for its side."""
    a, b, c = minus(a, p), minus(b, p), minus(c, p)
    x, y, z = math.sqrt(dot(a, a)), math.sqrt(dot(b, b)), math.sqrt(dot(c, c))
    return 2 * math.atan2(dot(a, cross(b, c)), x * y * z + dot(a, b) * z + dot(a, c) * y + dot(b, c) * x)


class Strip:
    """The side between two parts of outlines that match, for sections that are not parallel. An arc is halved until it is so close to its
    chord that the difference does not count."""

    def __init__(self, first, second, size, depth=0):
        # Each is a function from 0 to 1, and how far its chord is from it at most.
        self.first, self.second, self.size, self.depth = first, second, size, depth
        (a, off), (b, other) = first, second
        self.surface = Between(a(0), a(1), b(0), b(1), size)
        self.off = max(off, other)
        self.halves = None

    def split(self):
        if self.halves is None:
            self.halves = [Strip(half(self.first, k), half(self.second, k), self.size, self.depth + 1) for k in (0, 1)]
        return self.halves


def half(part, k):
    place, off = part
    # The chord of half an arc is a little more than four times as close. A quarter of an arc of a circle or less is at least 3.9 times as close.
    return lambda s: place((s + k) / 2), off / 3.8


def track(part, place):
    """A part of an outline in space, as it is needed for a strip. A circle comes in six parts."""
    if part[0] == "line":
        a, b = place(part[1]), place(part[2])
        return [((lambda s: a if s == 0 else b if s == 1 else at(a, (s, minus(b, a)))), 0.0)]
    if part[0] == "circle":
        center, r, start, turn, count = part[1], part[2], 0.0, TURN * part[3], 6
    else:
        center, r = part[3], math.dist(part[1], part[3])
        start, end = (math.atan2(q[1] - center[1], q[0] - center[0]) for q in part[1:3])
        turn = part[4] * ((part[4] * (end - start)) % TURN)
        count = math.ceil(abs(turn) / (TURN / 6))

    def spot(k, s):
        if part[0] == "arc" and (k + s) in (0, count):
            # The next part starts exactly here.
            return place(part[1 if k + s == 0 else 2])
        if part[0] == "circle" and k + s == count:
            k = s = 0
        t = start + turn * (k + s) / count
        return place((center[0] + r * math.cos(t), center[1] + r * math.sin(t)))

    off = r * (1 - math.cos(turn / count / 2)) * (1 + 1e-9)
    return [((lambda s, k=k: spot(k, s)), off) for k in range(count)]


class Slanted:
    """What is between two sections that are not parallel."""

    first = last = True

    def __init__(self, one, two):
        self.sections = one, two
        self.planes = [(s["origin"], unit(cross(s["x"], s["y"]))) for s in (one, two)]
        self.flat = [(s["outer"], s["holes"], ()) for s in (one, two)]
        self.place = one["origin"]
        spots = [q for s in (one, two) for part in s["outer"] for q in map(in_space(s), solid.ends(part))]
        self.box = box(spots)
        self.size = max(abs(c) for q in self.box for c in q)
        self.parts, self.strips, self.loops = [], [], []
        for a, b in zip([one["outer"], *one["holes"]], [two["outer"], *two["holes"]]):
            self.loops.append([])
            for part, other in zip(a, b):
                strips = [Strip(p, q, self.size) for p, q in zip(*(track(x, in_space(s)) for x, s in ((part, one), (other, two))))]
                self.parts.append((part, other, strips))
                self.strips += strips
                self.loops[-1].append(strips)
        self.wrong = self.crossing()

    def crossing(self):
        """Do the sides cross? Seen along the middle of the two directions, the outlines in between would."""
        see, loops = blends.Along(self.place, unit(at(self.planes[0][1], (1, self.planes[1][1])))), []
        for parts in self.loops:
            loop = []
            for strips in parts:
                for strip in strips:
                    count = 1 if strip.off == 0 else 4
                    for a, b in ((see.flat(strip.first[0](i / count)), see.flat(strip.second[0](i / count))) for i in range(count)):
                        loop.append((a, minus2(b, a)))
            loops.append(loop)
        return tangled(loops)

    def look(self, p):
        (o, z), (q, w) = self.planes
        start, end = dot(minus(p, o), z), dot(minus(q, p), w)
        past = max(-start, -end)
        near, seen, todo = math.inf, 0.0, list(self.strips)
        # In the plane of a section only its outline tells.
        close = min(start, end) <= 1e-13 * self.size
        feet = at(p, (-start, z)), at(p, (end, w))
        while todo:
            strip = todo.pop()
            far = strip.surface.look(p)
            if abs(far) < 3 * strip.off:
                if strip.depth >= HALVES:
                    near = 0.0
                    continue
                todo += strip.split()
                continue
            near = min(near, abs(far) - strip.off)
            if past > 0 or close:
                continue
            a, b, c, d = strip.surface.corners
            seen += angle(p, feet[0], b, a) + angle(p, feet[1], c, d)
            # The two triangles on that side of the surface where the point is not.
            if (far > 0) is not strip.surface.flat:
                seen += angle(p, a, b, c) + angle(p, b, d, c)
            else:
                seen += angle(p, a, b, d) + angle(p, a, d, c)
        if close:
            k = 0 if start < end else 1
            inside = region(self.flat[k], *self.on(k, p)) > 0
        else:
            inside = abs(seen) > TURN
        return near if inside else -near, past, abs(start), abs(end)

    def on(self, k, p):
        s = self.sections[k]
        far = minus(p, s["origin"])
        return dot(far, s["x"]), dot(far, s["y"])

    def off_end(self, p, k, side):
        return -region(self.flat[k], *self.on(k, p))

    def cap(self, k):
        return *self.planes[k], box([q for part in self.flat[k][0] for q in map(in_space(self.sections[k]), solid.ends(part))])

    def within(self, draw, k, step):
        q = inner(self.flat[k], draw, step)
        return q and in_space(self.sections[k])(q)

    def spots(self, draw, count):
        for _, _, strips in self.parts:
            for _ in range(count):
                strip, s, t = draw.choice(strips), draw.random(), draw.random()
                a, b = strip.first[0], strip.second[0]
                if strip.off:
                    # Close to this place the side is that of a very narrow strip.
                    s, wide = s * 0.999, 1e-3
                    strip = Between(a(s), a(s + wide), b(s), b(s + wide), self.size)
                    yield curved_spot(a, b, s, t), strip.across(0.0, t)
                else:
                    yield strip.surface.place(s, t), strip.surface.across(s, t)

    def sides(self):
        out = []
        for _, _, strips in self.parts:
            limits = box([strip.surface.corners[i] for strip in strips for i in range(4)])
            surface = strips[0].surface
            if len(strips) == 1 and not strips[0].off:
                out.append(blends.Surface("plane", surface.middle, surface.normal, None, limits) if surface.flat
                           else Ruled(surface.look, 2, surface_spots(surface.place), limits, curve=surface, slope=surface.slope))
            else:
                limits = solid.grown(limits, max(strip.off for strip in strips))
                far, slope = (lambda p, f=f, strips=strips: f(strips, p) for f in (strips_far, strips_slope))
                spots = [curved_spot(strip.first[0], strip.second[0], s, t) for strip in strips for s in (0, 0.5) for t in (0, 0.5, 1)]
                out.append(Ruled(far, None, spots, limits, slope=slope))
        return out

    def highest(self, way):
        return max(dot(s["origin"], way) + support(s["outer"], dot(s["x"], way), dot(s["y"], way)) for s in self.sections)


def curved_spot(a, b, s, t):
    return at(a(s), (t, minus(b(s), a(s))))


def strips_near(strips, p):
    """The strip of a side with arcs that is nearest to a point, and how far that is, at least."""
    todo = []

    def add(some):
        for strip in some:
            far = abs(strip.surface.look(p))
            heapq.heappush(todo, (far - strip.off, next(count), far, strip))

    count = itertools.count()
    add(strips)
    while True:
        near, _, far, strip = heapq.heappop(todo)
        if far >= 30 * strip.off or strip.off <= 1e-15 * strip.size or strip.depth >= HALVES:
            return max(0.0, near), strip
        add(strip.split())


def strips_far(strips, p):
    """How far a point is from a side with arcs, at least, with a sign for its side."""
    near, strip = strips_near(strips, p)
    return near if beside(strip, p)[1] > 0 else -near


def strips_slope(strips, p):
    """The direction square to a side with arcs near a point, and about how far the side is, also past its ends."""
    strip = strips_near(strips, p)[1]
    while strip.off > 1e-15 * strip.size and strip.depth < HALVES:
        strip = min(strip.split(), key=lambda one: abs(one.surface.look(p)))
    return beside(strip, p)


def beside(strip, p):
    """The same for a strip that is narrow, or has no arc."""
    surface = strip.surface
    if not strip.off:
        way, far = surface.slope(p)
        return (way, far) if surface.front else (tuple(-v for v in way), -far)
    # Its middle is almost a line.
    a, _, c, _ = surface.corners
    up = minus(c, a)
    share = min(max(dot(minus(p, a), up) / dot(up, up), -1.0), 2.0)
    way = surface.across(0.5, share)
    return way, dot(minus(p, surface.place(0.5, share)), way)


def surface_spots(place):
    return [place(s, t) for s in (0, 0.5, 1) for t in (0, 0.5, 1)]


def in_space(sketch):
    return lambda q: at(sketch["origin"], (q[0], sketch["x"]), (q[1], sketch["y"]))


def tangled(loops, low=0.0, high=1.0):
    """Do the sides cross or touch? Each outline has corners that move in a plane, given as where they start and how far they go. Between
    the shares `low` and `high` of the way, no corner may come to a side that is not its own, and no two corners may meet."""
    size = max(abs(c) for loop in loops for a, v in loop for c in (*a, *v))
    now = lambda corner, t: (corner[0][0] + t * corner[1][0], corner[0][1] + t * corner[1][1])
    corners = [corner for loop in loops for corner in loop]
    edges = [(a, b) for loop in loops for a, b in zip(loop, loop[1:] + loop[:1])]
    for a, b in edges:
        (wx, wy), (dx, dy) = minus2(b[0], a[0]), minus2(b[1], a[1])
        speed = dx * dx + dy * dy
        nearest = min(max(-(wx * dx + wy * dy) / speed, low), high) if speed > 0 else low
        if math.dist(now(a, nearest), now(b, nearest)) <= FLAT * size:
            return True
        for c in corners:
            if c is a or c is b:
                continue
            (ux, uy), (ex, ey) = minus2(c[0], a[0]), minus2(c[1], a[1])
            # Twice the area of the triangle is zero when the corner is in line with the side.
            whole = wx * uy - wy * ux, wx * ey + dx * uy - wy * ex - dy * ux, dx * ey - dy * ex
            for t in {low, high, *(t for t in roots(*whole) if low <= t <= high)}:
                p, q, r = now(a, t), now(b, t), now(c, t)
                way, gap = minus2(q, p), minus2(r, p)
                length = way[0] ** 2 + way[1] ** 2
                share = (way[0] * gap[0] + way[1] * gap[1]) / length
                if -FLAT <= share <= 1 + FLAT and abs(blends.cross2(way, gap)) <= FLAT * size * math.sqrt(length):
                    return True
    return False


def roots(c, b, a):
    """Where c + b t + a t^2 is zero, or closest to it."""
    most = max(abs(a), abs(b), abs(c))
    if abs(a) <= 1e-15 * most:
        return [-c / b] if abs(b) > 1e-15 * most else []
    rest = b * b - 4 * a * c
    if rest <= 1e-14 * most * most:
        return [-b / (2 * a)] + ([] if rest < 0 else [(-b + k * math.sqrt(rest)) / (2 * a) for k in (1, -1)])
    half = -(b + math.copysign(math.sqrt(rest), b)) / 2
    return [half / a, c / half]


class Ruled(blends.Surface):
    """A side of a loft that is no plane, cylinder or cone. Nobody works out where it meets other faces, but it is known where it is."""

    def __init__(self, far, degree, spots, *boxes, curve=None, slope=None):
        super().__init__("ruled", spots[0], None, None, *boxes)
        self.look, self.power, self.marks, self.curve, self.slope = far, degree, spots, curve, slope

    def far(self, p):
        return self.look(p)

    def smooth(self, p):
        surface = self.curve
        a, b, c, d = (dot(minus(p, q), n) for q, n, _ in surface.forms)
        return a * d - b * c

    @property
    def degree(self):
        return self.power

    def spots(self):
        return self.marks

    def across(self, p):
        """The direction square to it, near a point."""
        if self.slope:
            return self.slope(p)[0]
        step = 1e-6 * max(math.dist(*b) for b in self.boxes)
        slope = [self.look(at(p, (step, way))) - self.look(at(p, (-step, way))) for way in ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
        return unit(slope) if dot(slope, slope) > 0 else (0.0, 0.0, 1.0)

    def step(self, p):
        """The direction square to it, and how far to go in the other one to come closer to it."""
        if self.slope:
            return self.slope(p)
        return self.across(p), self.look(p)

    def feet(self, p):
        """A point on it close to one that is close to it."""
        for _ in range(60):
            way, far = self.step(p)
            if abs(far) <= 1e-15 * max(map(abs, p)):
                break
            # What it says of the distance can be too little by a share, so here it goes on until nothing is left.
            p = at(p, (-far, way))
        return [p]

    def moved(self, motion):
        def slope(p):
            way, far = self.slope(motion.back(p))
            return motion.way(way), far

        out = Ruled(lambda p: self.look(motion.back(p)), None, [motion.point(q) for q in self.marks], *map(motion.box, self.boxes),
                    slope=self.slope and slope)
        out.layers, out.parts = ([one.moved(motion) for one in some] for some in (self.layers, self.parts))
        return out


class Layer:
    """What is between two outlines in parallel planes, when at each height an outline is made of lines and arcs again. The parts of the
    outlines go straight from one to the other."""

    first = last = True
    wrong = False

    def __init__(self, one, two):
        """Two sections, or one and a point."""
        base, tip = (one, two) if "x" in one else (two, one)
        self.place, self.x, self.y = base["origin"], base["x"], base["y"]
        self.z = unit(cross(self.x, self.y))
        self.first, self.last = "x" in one, "x" in two
        away = minus(tip["origin"] if "x" in tip else tip["point"], self.place)
        # The side of the base on which the other one is, from the first to the last.
        up = dot(away, self.z)
        self.high, self.up = abs(up), 1 if base is one else -1
        shift = dot(away, self.x), dot(away, self.y)
        # To a point everything shrinks.
        c, s = (dot(tip["x"], self.x), dot(tip["x"], self.y)) if "x" in tip else (0.0, 0.0)
        move = lambda q: (shift[0] + c * q[0] - s * q[1], shift[1] + s * q[0] + c * q[1])
        loops = []
        for k, a in enumerate([base["outer"], *base["holes"]]):
            b = [tip["outer"], *tip["holes"]][k] if "x" in tip else a
            parts = []
            for p, q in zip(a, b):
                if p[0] == "circle":
                    ends = [(p[1], move(q[1])), ((p[2], 0.0), (q[2] * c, q[2] * s))]
                else:
                    count = 3 if p[0] == "line" else 4
                    ends = [(e, move(f)) for e, f in zip(p[1:count], q[1:count])]
                parts.append(self.part(p[0], ends, p))
            loops.append(parts)
        self.finish(loops)
        self.sections = one, two
        # At a point everything meets.
        self.wrong = tangled([self.marks(loop) for loop in loops], 0.0, 1.0 if "x" in tip else 0.99)

    def finish(self, loops):
        self.loops = loops
        self.box = box([at(self.place, (q[0], self.x), (q[1], self.y), (t * self.high * self.up, self.z))
                        for t in (0.0, 1.0) for part in self.slice(t)[0] for q in solid.ends(part[0])])

    def part(self, form, ends, old):
        """The form, where its points begin and how far they go, its way round, and which share of a distance in the plane is certain. For a
        line of a flat side this is also said of the distance from the line, however long it is."""
        flat = 0.0
        moves = [(a, (b[0] - a[0], b[1] - a[1])) for a, b in ends]
        sizes = [math.hypot(*move) for _, move in moves]
        if form == "line":
            speed = max(sizes)
            ((ax, ay), (ux, uy)), ((bx, by), (vx, vy)) = moves
            for x, y in (bx - ax, by - ay), (bx + vx - ax - ux, by + vy - ay - uy):
                # How fast the line moves to its side at both of its ends. If that differs, it turns and the side is not flat.
                if (size := math.hypot(x, y)) > 1e-12 * self.high:
                    lean = [(x * m - y * k) / size for k, m in ((ux, uy), (vx, vy))]
                    if abs(lean[0] - lean[1]) <= 1e-14 * (size + max(sizes)):
                        flat = (1 - 1e-13) / math.hypot(1, lean[0] / self.high)
                        break
        elif form == "circle":
            speed = sum(sizes)
        else:
            (sx, sy), (cx, cy) = moves[0][1], moves[2][1]
            speed = sizes[2] + math.hypot(sx - cx, sy - cy)
        return form, moves, old[-1] if form == "circle" else old[4] if form == "arc" else 0, (1 / math.hypot(1, speed / self.high), flat)

    def slice(self, t):
        """The outlines at a share of the height, and for each part how much of a distance in the plane is certain."""
        out = []
        for loop in self.loops:
            parts = []
            for form, moves, way, share in loop:
                q = [(a[0] + t * v[0], a[1] + t * v[1]) for a, v in moves]
                if form == "circle":
                    parts.append((("circle", q[0], math.hypot(*q[1]), way), share))
                else:
                    parts.append(((form, *q, way) if form == "arc" else (form, *q), share))
            out.append(parts)
        return out

    def marks(self, loop):
        """Corners of an outline, each as where it starts and how far it goes, with some more along each arc."""
        out = []
        for form, moves, way, _ in loop:
            if form == "line":
                out.append(moves[0])
            elif form == "circle":
                middle, spoke = moves
                turns = [(math.cos(TURN * k / 24), math.sin(TURN * k / 24)) for k in range(24)]
                out += [tuple((m[0] + c * r[0] - s * r[1], m[1] + s * r[0] + c * r[1]) for m, r in zip(middle, spoke)) for c, s in turns]
            else:
                ends = [(form, *([a + t * v for a, v in zip(*move)] for move in moves), way) for t in (0, 1)]
                out += [(a, minus2(b, a)) for a, b in ([somewhere(end, k / 8)[0] for end in ends] for k in range(8))]
        return out

    def flat(self, p):
        far = minus(p, self.place)
        return dot(far, self.x), dot(far, self.y), dot(far, self.z) * self.up

    def look(self, p):
        x, y, h = self.flat(p)
        far = math.inf
        for k, parts in enumerate(self.slice(min(max(h / self.high, 0.0), 1.0))):
            here = around(parts, x, y)
            far = min(far, -here if k else here)
        gaps = abs(h), abs(h - self.high)
        return far, max(-h, h - self.high), *(gaps if self.up > 0 else gaps[::-1])

    def at_end(self, k):
        """The share of the height at the first or at the last section."""
        return float(k if self.up > 0 else 1 - k)

    def off_end(self, p, k, side):
        x, y, _ = self.flat(p)
        outer, *holes = ([part for part, _ in loop] for loop in self.slice(self.at_end(k)))
        return -region((outer, holes, ()), x, y)

    def cap(self, k):
        if not (self.first, self.last)[k]:
            return None
        height, outer = self.at_end(k), [part for part, _ in self.slice(self.at_end(k))[0]]
        spots = [at(self.place, (q[0], self.x), (q[1], self.y), (height * self.high * self.up, self.z)) for part in outer for q in solid.ends(part)]
        return at(self.place, (height * self.high * self.up, self.z)), self.z, box(spots)

    def within(self, draw, k, step):
        t = self.at_end(k)
        outer, *holes = ([part for part, _ in loop] for loop in self.slice(t))
        q = inner((outer, holes, ()), draw, step)
        return q and at(self.place, (q[0], self.x), (q[1], self.y), (t * self.high * self.up, self.z))

    def spot(self, k, i, s, t):
        """A point on the side that part i of outline k makes, and the direction square to the side there."""
        part = self.slice(t)[k][i][0]
        q, (u, v) = somewhere(part, s)
        # How fast the outline moves outwards there.
        lines = [somewhere(self.slice(t + d)[k][i][0], s)[0] for d in (-1e-4, 1e-4)]
        speed = sum((b - a) * n for a, b, n in zip(*lines, (u, v))) / (2e-4 * self.high)
        size = math.hypot(1, speed)
        return (at(self.place, (q[0], self.x), (q[1], self.y), (t * self.high * self.up, self.z)),
                at((0, 0, 0), (u / size, self.x), (v / size, self.y), (-speed * self.up / size, self.z)))

    def spots(self, draw, count):
        for k, loop in enumerate(self.loops):
            for i in range(len(loop)):
                for _ in range(count):
                    yield self.spot(k, i, draw.random(), draw.uniform(0.001, 0.999))

    def sides(self):
        out, size = [], max(abs(c) for q in self.box for c in q)
        ends = [self.slice(t) for t in (0.0, 1.0)]
        lift = [0.0, self.high * self.up]
        place = lambda q, k: at(self.place, (q[0], self.x), (q[1], self.y), (lift[k], self.z))
        for low, high, loop in zip(*ends, self.loops):
            for (a, _), (b, _), (form, moves, *_) in zip(low, high, loop):
                limits = box([place(q, k) for k, part in enumerate((a, b)) for q in solid.ends(part)])
                if form == "line":
                    surface = Between(place(a[1], 0), place(a[2], 0), place(b[1], 1), place(b[2], 1), size)
                    out.append(blends.Surface("plane", surface.middle, surface.normal, None, limits) if surface.flat
                               else Ruled(surface.look, 2, surface_spots(surface.place), limits, curve=surface, slope=surface.slope))
                    continue
                center, start = (moves[0], moves[1]) if form == "circle" else (moves[2], None)
                r, s = (part[2] if form == "circle" else math.dist(part[1], part[3]) for part in (a, b))
                turn = start or tuple((p - q for p, q in zip(m, n)) for m, n in zip(moves[0], moves[2]))
                turn = [tuple(v) for v in turn]
                twist = turn[0][0] * turn[1][1] - turn[0][1] * turn[1][0]
                if math.hypot(*center[1]) <= 1e-13 * size and abs(twist) <= 1e-13 * size * math.hypot(*turn[0]):
                    way = blends.toward((r, 0.0), (s, self.high))[0]
                    axis = tuple(self.up * c for c in self.z)
                    out.append(blends.Surface("turned", place(center[0], 0), axis, ("line", (r, 0.0), way), limits))
                else:
                    out.append(Ruled(Oblique(self, center, turn).look, None, [place_between(self, p, form, s, t)
                               for s in (0.0, 0.3, 0.6) for t in (0.0, 0.5, 1.0) for p in [(moves, a)]], limits))
        return out

    def highest(self, way):
        best = -math.inf
        for t in (0.0, 1.0):
            outer = [part for part, _ in self.slice(t)[0]]
            home = at(self.place, (t * self.high * self.up, self.z))
            best = max(best, dot(home, way) + support(outer, dot(self.x, way), dot(self.y, way)))
        return best


def place_between(layer, part, form, s, t):
    """A point of a round side: at an angle of its circle, at a share of the height."""
    moves, _ = part
    if form == "circle":
        (c, v), (r, w) = moves
        start = [(r[i] + t * w[i]) for i in (0, 1)]
    else:
        (a, u), _, (c, v) = moves
        start = [(a[i] + t * u[i] - c[i] - t * v[i]) for i in (0, 1)]
    x, y = math.cos(s), math.sin(s)
    q = c[0] + t * v[0] + x * start[0] - y * start[1], c[1] + t * v[1] + y * start[0] + x * start[1]
    return at(layer.place, (q[0], layer.x), (q[1], layer.y), (t * layer.high * layer.up, layer.z))


class Oblique:
    """A slanted or twisted cylinder or cone: at each height a circle, whose center moves and whose radius is that of a line that turns."""

    def __init__(self, layer, center, turn):
        self.layer, self.center, self.turn = layer, center, turn
        self.share = 1 / math.hypot(1, (math.hypot(*center[1]) + math.hypot(*turn[1])) / layer.high)

    def look(self, p):
        x, y, h = self.layer.flat(p)
        t = h / self.layer.high
        c, r = ([a + t * v for a, v in zip(*pair)] for pair in (self.center, self.turn))
        return (math.dist((x, y), c) - math.hypot(*r)) * self.share


def around(parts, x, y):
    """The same as `solid.loop`, but each part has its own share of a distance that is certain."""
    seen, near = 0.0, math.inf
    for part, (share, flat) in parts:
        if part[0] == "circle":
            (cx, cy), r = part[1:3]
            far = math.hypot(x - cx, y - cy)
            near = min(near, abs(far - r) * share)
            seen += TURN if far < r else 0
            continue
        (ax, ay), (bx, by) = part[1], part[2]
        ax, ay, bx, by = ax - x, ay - y, bx - x, by - y
        turn = math.atan2(ax * by - ay * bx, ax * bx + ay * by)
        if part[0] == "line":
            wx, wy = bx - ax, by - ay
            size = wx * wx + wy * wy
            t = min(max(-(ax * wx + ay * wy) / size, 0.0), 1.0) if size > 0 else 0.0
            far = math.hypot(ax + t * wx, ay + t * wy)
            if flat and size > 0:
                far = max(far, abs(ax * by - ay * bx) / math.sqrt(size) * flat / share)
        else:
            (cx, cy), way = part[3:5]
            cx, cy = cx - x, cy - y
            r, middle = math.hypot(ax - cx, ay - cy), math.hypot(cx, cy)
            if middle < r and turn * way < 0:
                turn += way * TURN
            if solid.turned((ax - cx, ay - cy), (bx - cx, by - cy), (-cx, -cy), way):
                far = abs(middle - r)
            else:
                far = min(math.hypot(ax, ay), math.hypot(bx, by))
        seen += turn
        near = min(near, far * share)
    return near if abs(seen) > math.pi else -near


class Loft(Chain):
    """Straight sides from section to section."""

    closed = False

    def __init__(self, sections):
        stretches = []
        for one, two in zip(sections, sections[1:]):
            stretches.append((Layer if parallel(one, two) else Slanted)(one, two))
        self.join(stretches)
        # Sides that cross have no meaning.
        self.wrong = any(one.wrong for one in stretches)
        if self.wrong:
            self.zones = [Unclear(self.box)]

    def value(self, p):
        return min(0.0, -outside(self.box, p)) if self.wrong else super().value(p)


def parallel(one, two):
    """Are two sections so parallel that rounding hides the rest? A point goes with everything."""
    if "point" in one or "point" in two:
        return True
    z, w = (cross(s["x"], s["y"]) for s in (one, two))
    turn = cross(z, w)
    return math.sqrt(dot(turn, turn)) <= 4e-16


class Unclear:
    """All of a box is not decided."""

    def __init__(self, limits):
        self.box = limits

    def gap(self, p):
        far = outside(self.box, p)
        return far if far > 0 else max(max(a - c, c - b) for a, b, c in zip(*self.box, p))


# Extrusions up to a face.

# Farther than any line goes, in mm. No point that is farther away than `BEYOND` is looked at.
ENDLESS, BEYOND = 1e100, 1e80


class Untold:
    """An extrusion of which nobody can tell where it ends. All of it is not decided. `span` is the space that it takes in the part."""

    whole = False

    def __init__(self, sketch, low, size, high=ENDLESS):
        self.span = solid.Extrusion(sketch, low, low + 4 * size).box
        self.piece = solid.Extrusion(sketch, low, high)
        self.origin, self.box, self.zones = self.piece.origin, self.piece.box, [self]

    def value(self, p):
        # Far away the numbers are less exact.
        side = self.piece.value(p)
        return side if side < -1e-14 * max(map(abs, p)) else 0.0

    def gap(self, p):
        return -self.piece.value(p)

    def faces(self):
        return blends.faces(self.piece)

    def beside(self, draw, steps):
        return solid.beside(self.piece, draw, steps)

    def highest(self, way):
        return solid.highest(self.piece, way)


def bulging(outline):
    """Does an outline go round without a turn to the right?"""
    spots = [somewhere(part, k / 24)[0] for part in outline for k in range(24)]
    turns = [blends.cross2(minus2(b, a), minus2(c, b)) for a, b, c in zip(spots, spots[1:] + spots[:1], spots[2:] + spots[:2])]
    return min(turns) >= -1e-9 * max(map(abs, turns))


def minus2(a, b):
    return a[0] - b[0], a[1] - b[1]


# Directions that differ by less may be the same but for rounding.
PARALLEL = 1e-14


def ahead(room, fast, near, bend):
    """How far something can go before it has come closer by `room`, if it comes closer this fast now, and that grows by no more than
    `bend(way)` on a way that is no longer than `near`."""
    best, way = 0.0, near
    while way > best:
        most = bend(way)
        root = math.sqrt(fast * fast + 2 * most * room)
        gone = 2 * room / (fast + root) if fast > 0 else (root - fast) / most if most else math.inf
        best = max(best, min(way, gone))
        # On a shorter way it may change less.
        way /= 10
    return best


class ToFace:
    """A sketch that is carried along its z until each line first meets a surface."""

    whole = False

    def __init__(self, sketch, low, surface, size):
        self.surface, self.low = surface, low
        self.origin, self.x, self.y = sketch["origin"], sketch["x"], sketch["y"]
        self.z = cross(self.x, self.y)
        self.figure = sketch["outer"], sketch["holes"], ()
        corners = [at(self.origin, (q[0], self.x), (q[1], self.y), (low, self.z)) for part in sketch["outer"] for q in solid.ends(part)]
        self.fine = 1e-14 * max(size, *(abs(c) for p in (self.origin, *corners) for c in p))
        # The part of a direction across the axis of a cylinder, or all of it for a ball. All of the near side is on this side of its middle.
        self.across = None
        if surface.kind == "ball":
            self.across = self.z
        elif surface.kind == "turned" and surface.shape[0] == "line" and abs(surface.shape[2][0]) < 1e-12:
            way = at(self.z, (-dot(self.z, surface.way), surface.way))
            self.across = unit(way) if dot(way, way) > 1e-20 else None
        tried, heights, starts = list(self.samples()), [], []
        for q in tried:
            h = self.meets(q)
            if h is None:
                raise blends.Impossible("a line of the extrusion does not meet the surface of the face")
            if math.isnan(h):
                starts.append(abs(surface.far(at(self.origin, (q[0], self.x), (q[1], self.y), (low, self.z)))) <= 10 * self.fine)
            else:
                heights.append(h)
        wide = self.fine + max(math.dist(tried[0], q) for q in tried)
        self.simple = self.across is not None or surface.kind == "plane" or not sketch["holes"] and bulging(sketch["outer"])
        # A line that starts on the surface has no meaning, and could go on to where it meets the surface again. One that only touches it, like
        # the side of a web that is as wide as the rod where it ends, says nothing about the lines beside it.
        far = self.farthest()
        self.short = any(starts) or not heights or min(heights) <= low + 1e3 * self.fine or far is None
        self.long = ENDLESS if far is None else low + (max(4 * size, far + wide) if self.short else far + wide)
        self.box = box([at(self.origin, (q[0], self.x), (q[1], self.y), (h, self.z))
                        for part in sketch["outer"] for q in solid.ends(part) for h in (low, self.long)])
        self.zones = [Untold(sketch, low, size, self.long)] if self.short else []
        self.span = self.zones[0].span if far is None else self.box

    def farthest(self):
        """No line of the sketch goes farther than this before it meets the surface. The lines that were tried do not show that: close to one
        that only touches, the way gets longer ever faster. None if it is not known."""
        s, outline = self.surface, self.figure[0]
        gap = minus(at(self.origin, (self.low, self.z)), s.origin)

        def most(more, way):
            """The largest value of something that grows evenly along `way`, at the starts of all lines."""
            return more + dot(gap, way) + support(outline, dot(self.x, way), dot(self.y, way))

        if s.kind == "plane":
            lean = dot(self.z, s.way)
            return most(0.0, at((0, 0, 0), (-1 / lean, s.way))) + self.fine / abs(lean)
        spots = [q for part in outline for q in solid.ends(part)]
        (a, b), (c, d) = ([pick(q) for q in zip(*spots)] for pick in (min, max))
        middle, half = at(self.origin, ((a + c) / 2, self.x), ((b + d) / 2, self.y), (self.low, self.z)), math.dist((a, b), (c, d)) / 2
        if s.kind == "ball":
            # A line that comes from outside meets it before it passes the middle.
            return -dot(gap, self.z) + (0.0 if s.far(middle) > half else s.shape)
        up = dot(self.z, s.way)
        side = at(self.z, (-up, s.way))
        ways = dot(side, side)
        part = math.sqrt(ways)
        if s.shape[0] == "circle":
            _, (wide, high), r = s.shape
            return high * up - dot(gap, self.z) + wide * part + r
        # A cylinder or a cone. Its width and `bend`, half of how fast the square of the distance from it begins to grow, change evenly over
        # the sketch. `lost` and `slip` are more than what rounding does to them and to the two speeds.
        _, (r, k), (u, v) = s.shape
        lean = u / v
        grows, tip = lean * up, r - k * lean
        slip = 4e-15 * (1 + abs(grows))
        lost = 4e-15 * (math.sqrt(dot(gap, gap)) + r + abs(k * lean) + 2 * half) * (1 + abs(lean)) ** 2
        wide = lost + most(tip, at((0, 0, 0), (lean, s.way)))
        slim = -lost - most(-tip, at((0, 0, 0), (-lean, s.way)))
        bend = lost + most(-grows * tip, at(side, (-grows * lean, s.way)))
        least = -lost - most(grows * tip, at((0, 0, 0), (-1.0, side), (grows * lean, s.way)))
        off, _ = solid.from_axis(minus(middle, s.origin), s.way)
        off += lost
        steep = part - abs(grows) - slip
        # Lines from inside, and lines from outside that go on to the middle at most.
        leave = enter = math.inf
        if steep > 0:
            enter = max(0.0, -least) / (steep * (part + abs(grows) - slip))
            leave = enter + wide / steep
        elif grows > 0 and ways - grows**2 <= 1e-15 * (ways + grows**2):
            # The cone gets wider at least as fast as they go away. So from inside, like in a hole of the sketch, no line has an end.
            leave = 0.0
        if least > 0:
            leave = min(leave, (wide**2 - max(0.0, off - half - 2 * lost) ** 2) / least)
        if grows - part > slip:
            enter = min(enter, (off + half - slim) / (grows - part - slip))
        if bend < 0:
            enter = min(enter, ((off + half) ** 2 - max(0.0, slim) ** 2) / -bend)
        if -grows > slip:
            # No line meets a cone behind its tip.
            leave, enter = (min(way, max(0.0, wide) / (-grows - slip)) for way in (leave, enter))
        out = math.copysign(1, -v)
        both = [leave] if out * s.far(middle) <= half + lost else []
        if max(out * s.far(at(self.origin, (q[0], self.x), (q[1], self.y), (self.low, self.z))) for q in spots) > -lost:
            both.append(enter)
        return max(both) if max(both) < math.inf else None

    def samples(self):
        """Lines all over the sketch."""
        parts = [part for loop in (self.figure[0], *self.figure[1]) for part in loop]
        for part in parts:
            yield from (somewhere(part, k / 24)[0] for k in range(24))
        spots = [q for part in self.figure[0] for q in solid.ends(part)]
        (a, b), (c, d) = ([pick(q) for q in zip(*spots)] for pick in (min, max))
        grid = ((a + (i + 0.5) / 12 * (c - a), b + (j + 0.5) / 12 * (d - b)) for i in range(12) for j in range(12))
        yield from (q for q in grid if region(self.figure, *q) > 0)

    def meets(self, q):
        """The height at which a line of the sweep first meets the surface, or None. If that is not certain, it is no number."""
        start, s = at(self.origin, (q[0], self.x), (q[1], self.y), (self.low, self.z)), self.surface
        if s.kind not in ("plane", "ball", "turned"):
            return None
        if abs(s.far(start)) <= 10 * self.fine:
            return math.nan
        if s.kind == "plane":
            lean, far = dot(self.z, s.way), -s.far(start)
            return self.low + far / lean if abs(lean) > PARALLEL and far / lean > 0 else None
        if s.kind == "turned" and s.shape[0] == "circle":
            return self.felt(start)
        found, _ = self.crossed(start)
        for i, gone in enumerate(found):
            # After a long way the last digits are lost, so it is worked out again from there.
            for _ in range(8):
                p = at(start, (gone, self.z))
                again, wide = self.crossed(p)
                if not again:
                    # From close by it is certain that it only comes near.
                    return None
                more = again[min(i, len(again) - 1)]
                gone += more
                if abs(more) <= 1e-15 * abs(gone):
                    break
            if gone <= 0:
                continue
            p = at(start, (gone, self.z))
            fine = max(self.fine, *(1e-14 * abs(c) for c in p))
            if abs(s.far(p)) <= fine / 2:
                return self.low + gone if self.through(start, gone, fine) else math.nan
            if wide >= 0:
                # Where it is closest it may still be on the side that it comes from.
                clear = len(set(again)) == 1 < len(again) and s.far(p) * s.far(start) > 0 and abs(s.far(p)) > 2 * fine
                return None if clear else math.nan
            # A cone goes on behind its tip, but the face does not.
        return None

    def crossed(self, start):
        """Where a line goes through a ball, a cylinder or a cone, before or after a point. And how wide that is there, less than nothing
        behind the tip of a cone."""
        s = self.surface
        gap = minus(start, s.origin)
        if s.kind == "ball":
            wide, grows, v = s.shape, 0.0, 1.0
            ways, sides, spots = 1.0, dot(gap, self.z), dot(gap, gap)
        else:
            # The distance from the axis grows in a straight line with the height along it.
            _, (r, k), (u, v) = s.shape
            lean, h, up = u / v, dot(gap, s.way), dot(self.z, s.way)
            out, side = at(gap, (-h, s.way)), at(self.z, (-up, s.way))
            wide, grows = r + (h - k) * lean, lean * up
            ways, sides, spots = dot(side, side), dot(out, side), dot(out, out)
            if max(ways, grows**2) <= PARALLEL**2:
                # Along a cylinder.
                return [], wide
        a, b, c = ways - grows**2, sides - wide * grows, spots - wide * wide
        rest = b * b - a * c
        if abs(a) <= 1e-15 * (ways + grows**2):
            return [-c / (2 * b)] if abs(b) > 0 else [], wide
        # If it misses by no more than rounding, it may touch there.
        slack = 1e-14 * ((abs(sides) + abs(wide * grows)) ** 2 + (ways + grows**2) * (spots + wide * wide))
        if rest < -slack - 4 * self.fine * abs((a * wide - b * grows) / v):
            return [], wide
        if rest <= 0:
            return [-b / a] * 2, wide
        half = -(b + math.copysign(math.sqrt(rest), b))
        return sorted((half / a, c / half)), wide

    def along(self, start, gone):
        """At a place on a line: how far the curved surface is, with a sign for its side, how fast that grows, a way for which it is known how
        that may change, and at most how fast it changes on a part of that way."""
        s = self.surface
        gap = minus(at(start, (gone, self.z)), s.origin)
        # For a line that passes a place at a distance d, how fast it leaves it grows by d² / distance³. It is at least 3/4 as far on `near`.
        if s.kind == "ball":
            middle, by = math.sqrt(dot(gap, gap)), cross(gap, self.z)
            if not middle:
                return -s.shape, 0.0, 0.0, None
            bend = dot(by, by) / middle**3 / 0.42
            return middle - s.shape, dot(gap, self.z) / middle, middle / 4, lambda way: bend
        h, up = dot(gap, s.way), dot(self.z, s.way)
        side, across = at(gap, (-h, s.way)), at(self.z, (-up, s.way))
        # The way across the axis may be a small part of the line. Only that changes the distance from it.
        off, part = math.sqrt(dot(side, side)), math.sqrt(dot(across, across))
        what, (wide, high), b = s.shape
        u, v = off - wide, h - high
        middle = math.hypot(u, v)
        if what == "circle" and not middle:
            return -b, 0.0, 0.0, None
        if off <= self.fine / 8:
            # From the axis it leaves at the same speed all the way.
            away, bend, near = part, 0.0, 1e9
        else:
            away, bend = dot(side, across) / off, dot(cross(side, across), s.way) ** 2 / off**3 / 0.42
            near = min(1e9, off / 4 / part) if part else 1e9
        if what == "line":
            return b[0] * v - b[1] * u, b[0] * up - b[1] * away, near, lambda way: abs(b[1]) * bend

        def turns(way):
            # The same for the distance from the middle of the circle, on a line that is itself bent by `bend`.
            wider = abs(u) + abs(away) * way + bend * way * way / 2
            return (abs(away * v - up * u) + bend * way * 1.25 * middle) ** 2 / middle**3 / 0.42 + wider * bend / middle / 0.75

        return middle - b, (u * away + v * up) / middle, min(near, middle / 4), turns

    def through(self, start, gone, fine, most=400):
        """From a place that is as good as on the surface: does the line go on through it? It may only touch it."""
        side = math.copysign(1, self.surface.far(start))
        for _ in range(most):
            far, fast, near, bend = self.along(start, gone)
            far, fast = side * far, -side * fast
            if far < -fine:
                return True
            if far > fine:
                return False
            way = near
            while way * fast > far + 2 * fine:
                on = min(way, fast / bend(way)) if bend(way) else way
                if on * (fast - bend(way) * on / 2) > far + 2 * fine:
                    return True
                way /= 10
            # Until there it comes no more than a quarter of `fine` closer, or goes that much away.
            gone += max(fine / 4, ahead(fine / 4, abs(fast), near, bend))
        return False

    def felt(self, start, most=2000):
        """The same for a ring: it goes on by as much as there is certainly nothing."""
        gone, s = 0.0, self.surface
        _, (wide, high), r = s.shape
        reach = 2 * (math.dist(start, s.origin) + abs(wide) + abs(high) + r)
        for _ in range(most):
            far, fast, near, bend = self.along(start, gone)
            far, fast = abs(far), -fast if far > 0 else fast
            if far <= 0.75 * self.fine:
                return self.low + gone if self.through(start, gone, self.fine) else math.nan
            # The numbers are not exact, so a little is left. Where the line almost touches the ring, `fast` spares it a thousand steps.
            room = far - self.fine / 2
            gone += max(room, ahead(room, fast, near, bend) * (1 - 1e-12))
            if gone > reach:
                return None
        return math.nan

    def value(self, p):
        far = minus(p, self.origin)
        q, h = (dot(far, self.x), dot(far, self.y)), dot(far, self.z)
        side = min(region(self.figure, *q), h - self.low)
        if side <= -(max(self.fine, *(1e-14 * abs(c) for c in p)) if self.short else self.fine):
            # Not beside the sweep, or before its start.
            return side
        if self.short:
            return 0.0
        end, off = self.meets(q), abs(self.surface.far(p))
        if end is None or math.isnan(end):
            return 0.0
        if h < end:
            return min(side, off)
        if self.across and self.entered(q):
            off = max(off, dot(minus(p, self.surface.origin), self.across))
        if not self.simple:
            # Around a corner of the sketch there may be a way back past the surface.
            off = min(off, region(self.figure, *q))
        return -off

    def entered(self, q):
        """Does it come from outside of the cylinder or the ball?"""
        return self.surface.smooth(at(self.origin, (q[0], self.x), (q[1], self.y), (self.low, self.z))) > 0

    def faces(self):
        s, straight = self.surface, solid.Extrusion(dict(origin=self.origin, x=self.x, y=self.y, outer=self.figure[0], holes=self.figure[1]),
                                                    self.low, self.long)
        end = blends.Surface(s.kind, s.origin, s.way, s.shape, self.box)
        return blends.faces(straight)[:-1] + [end]

    def beside(self, draw, steps):
        for part in (part for loop in (self.figure[0], *self.figure[1]) for part in loop):
            for step in steps:
                q, (u, v) = somewhere(part, draw.random())
                if (end := self.meets(q)) is not None and not math.isnan(end):
                    spot = at(self.origin, (q[0], self.x), (q[1], self.y), (draw.uniform(self.low, end), self.z))
                    yield from (at(spot, (k * u, self.x), (k * v, self.y)) for k in (step, -step))
        for step in steps:
            q = inner(self.figure, draw, step)
            end = q and self.meets(q)
            if q and end is not None and not math.isnan(end):
                spot = at(self.origin, (q[0], self.x), (q[1], self.y))
                yield from (at(spot, (h + k, self.z)) for h in (self.low, end) for k in (step, -step))

    def highest(self, way):
        """If it ends at a flat face, exactly, and otherwise at most."""
        slope = dot(self.x, way), dot(self.y, way)
        best = dot(at(self.origin, (self.low, self.z)), way) + support(self.figure[0], *slope)
        if self.surface.kind == "plane":
            n = self.surface.way
            lean, up = dot(self.z, n), dot(self.z, way)
            slope = [a - dot(w, n) / lean * up for a, w in zip(slope, (self.x, self.y))]
            home = at(self.origin, (dot(minus(self.surface.origin, self.origin), n) / lean, self.z))
            return max(best, dot(home, way) + support(self.figure[0], *slope))
        return max(best, sum(max(w * a, w * b) for w, a, b in zip(way, *self.box)))
