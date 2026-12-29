"""Where blends meet, for `tools/blends.py`, with no kernel.

Where all edges of a corner of flat faces are rounded in one step, the ball goes wherever there is room for it. Where the edge between
two earlier fillets is rounded, it follows the crease between them. In both the middle of the ball stays on a shape that is known
exactly, and the fillet takes, or fills, what is further from this shape than the radius. Three chamfers cut a corner flat. See
docs/protocol.md."""

import itertools
import math

import blends
import solid
from solid import at, cross, dot, minus, unit

# What three faces have in common is not worked out if they are almost across one plane.
SHALLOW = 1e-3


class Rest:
    """The corner of fillets on all edges between flat faces. The faces are given as directions out of the side that the ball is on, and the
    edges as directions away from the tip. It ends a little behind the places where the fillets along the edges begin."""

    def __init__(self, tip, normals, ways, r, fine):
        self.tip, self.normals, self.ways, self.r, self.fine = tip, normals, ways, r, fine
        # The middle of the ball stays inside of the faces moved in by its radius. Here are the corners of that shape, from the tip, with
        # the faces that the ball touches there.
        self.spots = []
        for three in itertools.combinations(range(len(normals)), 3):
            a, b, c = (normals[i] for i in three)
            size = dot(a, cross(b, c))
            if abs(size) < SHALLOW:
                raise blends.Impossible("shallow")
            spot = at((0, 0, 0), *((-r / size, way) for way in (cross(b, c), cross(c, a), cross(a, b))))
            if all(dot(n, spot) <= fine - r for n in normals):
                self.spots.append((spot, {i for i, n in enumerate(normals) if dot(n, spot) >= -r - fine}))
        # Between two of its corners it rolls along two faces. From some on, there is only the edge between two faces.
        self.rolls = []
        for i, j in itertools.combinations(range(len(normals)), 2):
            on = [spot for spot, faces in self.spots if {i, j} <= faces]
            if len(on) > 1:
                a, b = max(itertools.combinations(on, 2), key=lambda two: math.dist(*two))
                if math.dist(a, b) > fine:
                    self.rolls.append((a, b, (i, j)))
        self.starts = []
        for way in ways:
            pair = {i for i, n in enumerate(normals) if abs(dot(n, way)) <= 1e-9}
            self.starts.append(max((spot for spot, faces in self.spots if pair <= faces), key=lambda spot: dot(spot, way)))
        # At least so far along each edge it has to go.
        self.least = [max(dot(spot, way) for spot, _ in self.spots) for way in ways]
        self.far = 3 * max(math.sqrt(dot(spot, spot)) for spot, _ in self.spots) + 2 * max(self.least) + 2 * r

    def start(self, joint):
        """How far from the tip the fillet along an edge begins."""
        k = next(k for k, one in enumerate(self.joints) if one.edge is joint.edge)
        return dot(self.starts[k], self.ways[k])

    def finish(self, clear):
        """`clear` says how long all of the section is there along each edge. The corner goes a little into the fillets, so that nothing is
        left between them."""
        self.ends = [least + min(0.1 * self.r, max(0.0, end - least) / 2) for least, end in zip(self.least, clear)]
        self.lines = [(a, unit(minus(b, a)), math.dist(a, b)) for a, b, _ in self.rolls]
        self.lines += [(spot, way, math.inf) for spot, way in zip(self.starts, self.ways)]
        # No place in it is further from the middle of the nearest ball than one of these corners is from the tip.
        near = min((spot for spot, _ in self.spots), key=lambda spot: dot(spot, spot))
        middles = [spot for spot, _ in self.spots] + [at(a, (max(0.0, end - dot(a, w)), w)) for a, w, end in zip(self.starts, self.ways, self.ends)]
        self.box = solid.grown(solid.box([at(self.tip, (1, q), (-0.5, near)) for q in middles]), math.sqrt(dot(near, near)) / 2)

    def away(self, q):
        """How far a place, seen from the tip, is from where the middle of the ball can be."""
        gaps = [dot(n, q) + self.r for n in self.normals]
        far = max(gaps)
        if far <= 0:
            return far
        foot = at(q, (-far, self.normals[gaps.index(far)]))
        if all(dot(n, foot) + self.r <= self.fine for n in self.normals):
            return far
        best = math.inf
        for start, way, size in self.lines:
            gap = minus(q, start)
            best = min(best, math.dist(gap, at((0, 0, 0), (min(max(dot(gap, way), 0.0), size), way))))
        return best

    def value(self, p):
        q = minus(p, self.tip)
        inside = min(-max(dot(n, q) for n in self.normals), min(end - dot(way, q) for way, end in zip(self.ways, self.ends)))
        return min(inside, self.away(q) - self.r)

    def faces(self):
        out = []
        for spot, _ in self.spots:
            middle = at(self.tip, (1, spot))
            out.append(blends.Surface("ball", middle, None, self.r, solid.grown((middle, middle), self.r)))
        for a, b, _ in self.rolls:
            limits = solid.grown(solid.box([at(self.tip, (1, a)), at(self.tip, (1, b))]), self.r)
            out.append(blends.Surface("turned", at(self.tip, (1, a)), unit(minus(b, a)), ("line", (self.r, 0.0), (0.0, 1.0)), limits))
        return out

    def touches(self):
        """Where the ball touches the faces: lines, each with the direction of its face. Some are only points."""
        out = [(at(spot, (self.r, self.normals[i])),) * 2 + (i,) for spot, faces in self.spots for i in faces]
        out += [(at(a, (self.r, self.normals[i])), at(b, (self.r, self.normals[i])), i) for a, b, faces in self.rolls for i in faces]
        return [(at(self.tip, (1, a)), at(self.tip, (1, b)), self.normals[i]) for a, b, i in out]

    def beside(self, draw, steps):
        """Points on both sides of the ball, and of each face."""
        for spot, faces in self.spots:
            for step in steps:
                shares = [draw.random() for _ in faces]
                out = unit(at((0, 0, 0), *((share, self.normals[i]) for share, i in zip(shares, faces))))
                yield from (at(self.tip, (1, spot), (self.r + k * step, out)) for k in (1, -1))
        for a, b, faces in self.rolls:
            for step in steps:
                share, t = draw.random(), draw.random()
                out = unit(at((0, 0, 0), *((c, self.normals[i]) for c, i in zip((share, 1 - share), faces))))
                yield from (at(self.tip, (1 - t, a), (t, b), (self.r + k * step, out)) for k in (1, -1))
        deep = at((0, 0, 0), (0.1, self.spots[0][0]))
        for n in self.normals:
            for step in steps:
                yield from (at(self.tip, (1, deep), (k * step - dot(n, deep), n)) for k in (1, -1))

    def highest(self, way):
        return max(dot(way, q) for q in itertools.product(*zip(*self.box)))


class Flat:
    """The corner of three equal chamfers, through the points where two of them cross on a face. It is given like the other one."""

    def __init__(self, tip, normals, ways, size, fine):
        self.tip, self.normals, self.ways, self.fine = tip, normals, ways, fine
        self.crossings, self.least = [], [0.0] * 3
        for i, n in enumerate(normals):
            one, two = (k for k, way in enumerate(ways) if abs(dot(n, way)) <= 1e-9)
            turn = dot(ways[one], ways[two])
            far = size / math.sqrt(1 - turn * turn)
            self.crossings.append((at((0, 0, 0), (far, ways[one]), (far, ways[two])), i))
            for k in (one, two):
                self.least[k] = max(self.least[k], far * (1 + turn))
        a, b, c = (spot for spot, _ in self.crossings)
        way = unit(cross(minus(b, a), minus(c, a)))
        self.way = way if dot(way, a) > 0 else tuple(-c for c in way)
        self.level = dot(self.way, a)
        if min(dot(self.way, way) for way in ways) < SHALLOW:
            raise blends.Impossible("shallow")
        self.far = 2 * max(math.sqrt(dot(a, a)), *(self.level / dot(self.way, way) for way in ways))

    def finish(self, clear):
        self.ends = self.least
        spots = [at(self.tip, (self.level / dot(self.way, way), way)) for way in self.ways]
        self.box = solid.box([self.tip, *spots])

    def value(self, p):
        q = minus(p, self.tip)
        inside = min(-max(dot(n, q) for n in self.normals), min(end - dot(way, q) for way, end in zip(self.ways, self.ends)))
        return min(inside, self.level - dot(self.way, q))

    def faces(self):
        return [blends.Surface("plane", at(self.tip, (self.level, self.way)), self.way, None, self.box)]

    def touches(self):
        return [(at(self.tip, (1, spot)),) * 2 + (self.normals[i],) for spot, i in self.crossings]

    def beside(self, draw, steps):
        for step in steps:
            shares = [draw.random() for _ in range(3)]
            middle = at(self.tip, *((share / sum(shares), spot) for share, (spot, _) in zip(shares, self.crossings)))
            yield from (at(middle, (k * step, self.way)) for k in (1, -1))
        for n in self.normals:
            deep = at((0, 0, 0), (0.1 * self.level, self.way))
            for step in steps:
                yield from (at(self.tip, (1, deep), (k * step - dot(n, deep), n)) for k in (1, -1))

    def highest(self, way):
        return max(dot(way, q) for q in itertools.product(*zip(*self.box)))


def past(x, z):
    """How far a place is from an axis, on the round side. The surface goes on straight from there in both directions."""
    return math.hypot(x, z) if x > 0 and z > 0 else max(x, z)


def from_ellipse(u, z, a, b):
    """The point of an ellipse that is closest to a place in the first quarter, where also this point is."""
    # The larger zero of a function that falls and bends up, so from below no step goes too far.
    more = (a - b) * (a + b)
    t = max(b * z, a * u - more)
    # Close to the long axis, and closer to the middle than its ends are bent, it is zero but for rounding.
    while t > 1e-15 * b * b:
        one, two = a * u / (t + more), b * z / t
        new = t + (one * one + two * two - 1) / (2 * (one * one / (t + more) + two * two / t))
        if not new > t:
            return a * a * u / (t + more), b * b * z / t
        t = new
    x = min(1.0, a * u / more) if more > 0 else 1.0
    return a * x, b * math.sqrt(max(0.0, 1 - x * x))


class Crease:
    """A fillet that follows the crease between two others of radius `a`, whose axes meet at a right angle. From where they meet, `x` and `y` go
    across the two flat faces beside the edge, and `z` on from its end. The ball is inside of the two round faces (`way` is 1), or outside (-1)."""

    def __init__(self, middle, x, y, z, a, r, way, back):
        self.middle, self.x, self.y, self.z, self.a, self.r, self.way, self.back = middle, x, y, z, a, r, way, back
        # The middle of the ball is so far from both axes.
        self.k = a - way * r
        most = max(a, self.k)
        self.box = solid.box([self.place(*q) for q in itertools.product((0, most), (0, most), (-back, most))])

    def place(self, x, y, z):
        return at(self.middle, (x, self.x), (y, self.y), (z, self.z))

    def curved(self, x, y, z):
        """How far a place is from the line that the middle of the ball follows, and how far that is from both faces there."""
        u, v = max(0.0, (x + y) / math.sqrt(2)), (x - y) / math.sqrt(2)
        if self.k <= 0:
            return math.hypot(x, y, z), 0.0
        p, q = from_ellipse(u, abs(z), math.sqrt(2) * self.k, self.k)
        return math.hypot(v, u - p, abs(z) - q), p / math.sqrt(2)

    def away(self, x, y, z):
        """How far a place is from where the middle of the ball can be."""
        k, one, two = self.k, past(x, z), past(y, z)
        if self.way > 0:
            if z <= 0:
                far, level = math.hypot(x - k, y - k), k
            else:
                far, level = self.curved(x, y, z)
            return far if x >= level and y >= level else max(one, two) - k
        if min(one, two) >= k:
            return k - min(one, two)
        far = self.curved(x, y, z)[0]
        if z <= 0:
            far = min(far, math.hypot(x - k, y - k))
        for u, v, gone in (x, y, one), (y, x, two):
            # The nearest point of one round face, if the other one leaves it.
            level = z * k / gone if u > 0 and z > 0 else z if z <= 0 and u > z else k
            if past(v, level) >= k:
                far = min(far, k - gone)
        return far

    def value(self, p):
        gap = minus(p, self.middle)
        x, y, z = dot(gap, self.x), dot(gap, self.y), dot(gap, self.z)
        one, two = past(x, z), past(y, z)
        inside = min(self.a - one, self.a - two) if self.way > 0 else min(one, two) - self.a
        inside = min(inside, z + self.back)
        # What is outside of the faces needs no closer look.
        return inside if inside < -self.r else min(inside, self.away(x, y, z) - self.r)

    def far(self, p):
        gap = minus(p, self.middle)
        return self.away(dot(gap, self.x), dot(gap, self.y), dot(gap, self.z)) - self.r

    def spot(self, share):
        """The middle of the ball, and the directions to the points where it touches the two faces."""
        c, s = math.cos(share * math.pi / 2), math.sin(share * math.pi / 2)
        ways = [at((0, 0, 0), (self.way * c, side), (self.way * s, self.z)) for side in (self.x, self.y)]
        return self.place(self.k * c, self.k * c, self.k * s), ways

    def on_ball(self, share, part):
        """A point on the new face, and the direction square to it."""
        middle, (one, two) = self.spot(share)
        out = unit(at((0, 0, 0), (1 - part, one), (part, two)))
        return at(middle, (self.r, out)), out

    def faces(self):
        from profiles import Ruled
        marks = [self.on_ball(share, part)[0] for share in (0.1, 0.4, 0.7) for part in (0.2, 0.5, 0.8)]
        return [Ruled(self.far, None, marks, self.box)]

    def beside(self, draw, steps):
        for step in steps:
            spot, out = self.on_ball(draw.random(), draw.random())
            yield from (at(spot, (k * step, out)) for k in (1, -1))

    def highest(self, way):
        return max(dot(way, q) for q in itertools.product(*zip(*self.box)))


class Several:
    """A fillet that counts as several steps: first the edges that are the only convex or the only hollow one at a corner, and then the
    others, on what is left. `zones` are where the choice of the edges is not clear."""

    def __init__(self, parts, zones, last):
        self.parts, self.step, self.size, self.own = parts, last.step, last.size, zones
        self.chosen = [edge for part in parts for edge in part.chosen]
        self.sizes, self.ready = [two for part in parts for two in part.sizes], all(part.ready for part in parts)

    @property
    def zones(self):
        return self.own + [zone for part in self.parts for zone in part.zones]

    @property
    def box(self):
        return solid.around(*(part.box for part in self.parts), *(zone.box for zone in self.own))

    def pieces(self):
        return [piece for part in self.parts for piece in part.pieces()]

    def lacking(self, piece):
        return Several([part.lacking(piece) for part in self.parts], self.own, self)

    def apply(self, p, far):
        for part in self.parts:
            far = part.apply(p, far)
        return blends.dimmed(self.own, self.size, p, far)
