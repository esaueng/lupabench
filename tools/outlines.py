"""Do the outlines of a sketch cross or touch, and which way round do they go?

Everything is worked out with 100 digits, so neither the place of a sketch nor its size changes an
answer. `tools/design.py` asks. None of these numbers reaches a history."""

from decimal import Context, Decimal, localcontext
from functools import wraps
from itertools import pairwise

DIGITS = Context(prec=100)
PI = Decimal("3.14159265358979323846264338327950288419716939937510582097494459230781640628620")
# Two points this close are one, which was worked out in two ways.
ONE = Decimal("1e-30")
# Outlines that are no further apart than this touch each other, in mm. The tightest gaps on purpose
# are 1e-6. A history rounds each point by less than 1e-10, so there they are still 1e-9 apart. The last
# digits of a distance are rounded, which must not decide about a gap of just this size.
TOUCH = Decimal("2e-9") + ONE
# Two parts that meet this close to where they join do so because they join. Between them is far less
# than TOUCH, as no radius is below 5e-7.
JOIN = Decimal("1e-8")


def precisely(function):
    @wraps(function)
    def inner(*given):
        with localcontext(DIGITS):
            return function(*given)

    return inner


def decimal(x):
    return Decimal(x.numerator) / Decimal(x.denominator)


def minus(p, q):
    return p[0] - q[0], p[1] - q[1]


def along(p, t, way):
    return p[0] + t * way[0], p[1] + t * way[1]


def dot(u, v):
    return u[0] * v[0] + u[1] * v[1]


def cross(u, v):
    """Above zero if v is to the left of u."""
    return u[0] * v[1] - u[1] * v[0]


def distance(p, q):
    way = minus(p, q)
    return dot(way, way).sqrt()


def angle(c, s):
    """From 0 to a whole turn, by its cosine and sine or anything in proportion to them."""
    if s < 0:
        return 2 * PI - angle(c, -s)
    if c < 0:
        return PI - angle(-c, s)
    if s > c:
        return PI / 2 - angle(s, c)
    t, halves = s / c, 5
    for _ in range(halves):
        t /= 1 + (1 + t * t).sqrt()
    total, power, n = Decimal(0), t, 1
    while abs(power) > Decimal("1e-95"):
        total += power / n
        power, n = -power * t * t, n + 2
    return total * 2**halves


class Line:
    def __init__(self, start, end):
        self.ends = start, end
        self.start, self.way = start, minus(end, start)
        self.middle = along(start, Decimal("0.5"), self.way)
        self.box = box(self.ends)

    def away(self, p):
        """How far a point is from this."""
        t = dot(minus(p, self.start), self.way) / dot(self.way, self.way)
        return distance(p, along(self.start, min(max(t, 0), 1), self.way))

    def passes(self, p):
        """How often a ray from a point to the right passes this."""
        (a, b), (c, d) = self.ends
        return (b > p[1]) != (d > p[1]) and a + (p[1] - b) / (d - b) * (c - a) > p[0]

    def reach(self, way):
        """How far this goes one way."""
        return max(dot(p, way) for p in self.ends)

    def twice(self):
        """Twice the area between this and the origin."""
        return cross(*self.ends)


class Arc:
    """A part of a circle, or all of it."""

    def __init__(self, center, radius, start=None, end=None, left=True):
        self.center, self.radius, self.left = center, radius, left
        self.ends = () if start is None else (start, end)
        # It is the same arc when it is drawn to the left.
        self.first, self.last = (start, end) if left else (end, start)
        self.start = self.middle = along(center, radius, (1, 0))
        if self.ends:
            chord = minus(self.last, self.first)
            self.start = start
            self.middle = along(center, radius / dot(chord, chord).sqrt(), (chord[1], -chord[0]))
        ways = ((1, 0), (0, 1), (-1, 0), (0, -1))
        self.box = box([*self.ends, *(q for w in ways if self.has(q := along(center, radius, w)))])

    def has(self, p):
        """Is a point in the sector of this arc?"""
        if not self.ends:
            return True
        u, v, w = (minus(q, self.center) for q in (self.first, self.last, p))
        if cross(u, v) > 0:
            return cross(u, w) >= 0 and cross(w, v) >= 0
        return cross(u, w) >= 0 or cross(w, v) >= 0

    def away(self, p):
        if self.has(p):
            return abs(distance(p, self.center) - self.radius)
        return min(distance(p, q) for q in self.ends)

    def passes(self, p):
        top, bottom = (along(self.center, self.radius, (0, k)) for k in (1, -1))
        if self.ends:
            (x, y), (u, v) = self.first, self.center
            turns = (top, bottom) if x > u or (x == u and y < v) else (bottom, top)
            # Not the ends again.
            turns = [q for q in turns if self.has(q) and all(distance(q, e) > ONE for e in self.ends)]
            stops = [self.first, *turns, self.last]
        else:
            stops = [top, bottom, top]
        count = 0
        for (_, a), (_, b) in pairwise(stops):
            if (a > p[1]) != (b > p[1]):
                # To the left around the center is up on its right side, and down on its left one.
                half = max(self.radius**2 - (p[1] - self.center[1]) ** 2, Decimal(0)).sqrt()
                count += self.center[0] + (half if b > a else -half) > p[0]
        return count

    def reach(self, way):
        """`way` has the length 1."""
        far = along(self.center, self.radius, way)
        return max(dot(p, way) for p in [*self.ends, *([far] if self.has(far) else [])])

    def twice(self):
        if not self.ends:
            return 2 * PI * self.radius**2 * (1 if self.left else -1)
        u, v = (minus(q, self.center) for q in (self.first, self.last))
        part = self.radius**2 * angle(dot(u, v), cross(u, v)) - cross(u, v)
        return cross(*self.ends) + (part if self.left else -part)


def box(points):
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs), max(ys)


def spots(a, b):
    """Where two parts can meet or come closest: at an end, or where the whole lines or circles do.
    Two that share both ends and all between them meet in the middle."""
    yield from (*a.ends, *b.ends, a.middle, b.middle)
    if type(b) is Line:
        a, b = b, a
    if type(b) is Line:
        if turn := cross(a.way, b.way):
            yield along(a.start, cross(minus(b.start, a.start), b.way) / turn, a.way)
        return
    if type(a) is Line:
        foot = along(a.start, dot(minus(b.center, a.start), a.way) / dot(a.way, a.way), a.way)
        way = along((0, 0), 1 / dot(a.way, a.way).sqrt(), a.way)
        half = b.radius**2 - dot(minus(foot, b.center), minus(foot, b.center))
        yield foot
    else:
        gap = distance(a.center, b.center)
        if gap == 0:
            return
        between = along((0, 0), 1 / gap, minus(b.center, a.center))
        t = (gap**2 + a.radius**2 - b.radius**2) / (2 * gap)
        foot, way = along(a.center, t, between), (-between[1], between[0])
        half = a.radius**2 - t**2
        yield from (along(a.center, k * a.radius, between) for k in (1, -1))
    half = max(half, Decimal(0)).sqrt()
    yield from (along(foot, k * half, way) for k in (1, -1))


def meet(a, b, joints=()):
    """Do two parts meet anywhere but where they join? Where they come closest, one of the spots is on
    one of them. No spot between them says less than how far they are apart. Parts that join come
    closest there, however narrow the corner is, so for them it takes another such place."""
    return any(a.away(p) + b.away(p) <= TOUCH and all(distance(p, q) > JOIN for q in joints) for p in spots(a, b))


def close(parts):
    """The pairs whose boxes touch. The others need no closer look."""
    parts = sorted(parts, key=lambda x: x[-1].box[0])
    for k, one in enumerate(parts):
        _, low, right, high = one[-1].box
        for other in parts[k + 1 :]:
            left, bottom, _, top = other[-1].box
            if left > right + TOUCH:
                break
            if bottom <= high + TOUCH and top >= low - TOUCH:
                yield one, other


@precisely
def shape(segments):
    """An outline of a design, for the questions below."""
    out = []
    for s in segments:
        start, end, center = (tuple(map(decimal, s[k])) if k in s else None for k in ("start", "end", "center"))
        out.append(Arc(center, decimal(s["radius"]), start, end, s["ccw"]) if center else Line(start, end))
    return out


@precisely
def conflict(shapes):
    """Which two outlines cross or touch, by their numbers? Both are the same one if it does so itself."""
    for (i, k, a), (j, m, b) in close([(i, k, part) for i, x in enumerate(shapes) for k, part in enumerate(x)]):
        joints = []
        if i == j:
            n = len(shapes[i])
            joints = [a.ends[1]] * ((k + 1) % n == m) + [b.ends[1]] * ((m + 1) % n == k)
        if meet(a, b, joints):
            return i, j
    return None


@precisely
def inside(shape, p):
    return sum(part.passes(p) for part in shape) % 2 == 1


@precisely
def turns_left(shape):
    return sum(part.twice() for part in shape) > 0


@precisely
def sides(shape, point, way):
    """How far an outline goes to the left and to the right of a line. `way` has the length 1."""
    left = decimal(-way[1]), decimal(way[0])
    right = -left[0], -left[1]
    point = tuple(map(decimal, point))
    return tuple(max(part.reach(w) for part in shape) - dot(point, w) for w in (left, right))
