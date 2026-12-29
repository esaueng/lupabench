"""Analytic parts with extrusions up to a face, sweeps, lofts, drafts and unequal chamfers, in history version 3.

Every volume, area and box follows from the dimensions, with no kernel. What a sweep or a loft holds is a sum of
integrals along its outline. They are exact but for rounding. docs/protocol.md says what each step means."""

import math

from edits import UP
from features import P, polygon
from parts import Part
from suites import SHAPE_FAMILIES, SIDES

DOWN = (0, 0, -1)
X, Y = (1, 0, 0), (0, 1, 0)


def dot(a, b):
    # Not with `sum`, which adds numbers with a point in another way from Python 3.12 on.
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a, b):
    return (a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0])


def go(p, *ways):
    """From `p` along some vectors, each with how often."""
    for n, v in ways:
        p = tuple(a + n * b for a, b in zip(p, v))
    return p


def scaled(v, n):
    return tuple(n * x for x in v)


def gauss(n):
    """Places and weights between 0 and 1 that integrate a smooth function to the last digits."""
    found = []
    for i in range(n):
        x = math.cos(P * (i + 0.75) / (n + 0.5))
        for _ in range(9):
            low, high = 1.0, x
            for k in range(2, n + 1):
                low, high = high, ((2 * k - 1) * x * high - (k - 1) * low) / k
            slope = n * (x * high - low) / (x * x - 1)
            x -= high / slope
        found.append(((1 - x) / 2, 1 / ((1 - x * x) * slope * slope)))
    return found


PLACES = gauss(20)


# Outlines.


def rectangle(wide, deep, u=0, v=0, back=False):
    """Around (u, v). `back` goes the other way, for a hole."""
    a, b = wide / 2, deep / 2
    corners = [(u - a, v - b), (u + a, v - b), (u + a, v + b), (u - a, v + b)]
    return polygon(*(corners[::-1] if back else corners))["segments"]


def circle(radius, u=0, v=0, back=False):
    return [dict(type="circle", center=[u, v], radius=radius, ccw=not back)]


def rounded(wide, deep, radius):
    """A rectangle with round corners, from the lower side on."""
    a, b, r = wide / 2, deep / 2, radius
    # As the last arc reckons its end, so that the outline closes to the last digit.
    found, last = [], (r - a, r - b - r)
    for (u, v), (i, j) in (((a - r, r - b), X[:2]), ((a - r, b - r), Y[:2]), ((r - a, b - r), (-1, 0)), ((r - a, r - b), (0, -1))):
        start, end = (u + r * j, v - r * i), (u + r * i, v + r * j)
        found.append(dict(type="line", start=list(last), end=list(start)))
        found.append(dict(type="arc", start=list(start), end=list(end), center=[u, v], radius=r, ccw=True))
        last = end
    return found


def half_disc(radius):
    a, b = [radius, 0], [-radius, 0]
    arc = dict(type="arc", start=a, end=b, center=[0, 0], radius=radius, ccw=True)
    return [arc, dict(type="line", start=b, end=a)]


def pieces(segment):
    """Each piece as a function from 0 to 1, that gives a point and how fast it goes there."""
    if segment["type"] == "line":
        (a, b), (c, d) = segment["start"], segment["end"]
        return [lambda t: ((a + t * (c - a), b + t * (d - b)), (c - a, d - b))]
    (u, v), r, way = segment["center"], segment["radius"], 1 if segment["ccw"] else -1
    start, turn = 0.0, way * 2 * P
    if segment["type"] == "arc":
        start, end = (math.atan2(q[1] - v, q[0] - u) for q in (segment["start"], segment["end"]))
        turn = way * ((way * (end - start)) % (2 * P))
    count = math.ceil(abs(turn) / (P / 2) - 1e-9)

    def part(i):
        def at(t):
            angle, speed = start + (i + t) * turn / count, turn / count
            c, s = r * math.cos(angle), r * math.sin(angle)
            return (u + c, v + s), (-s * speed, c * speed)

        return at

    return [part(i) for i in range(count)]


def highest(loop, a, b):
    """The largest a u + b v on an outline."""
    best = -math.inf
    for segment in loop:
        # A circle has no corner, and its center is no farther out than the rest of it.
        u, v = segment.get("start") or segment["center"]
        best = max(best, a * u + b * v)
        if segment["type"] != "line" and (a or b):
            (u, v), r, top = segment["center"], segment["radius"], math.atan2(b, a)
            if segment["type"] == "arc":
                ends = segment["start"], segment["end"]
                start, end = (math.atan2(q[1] - v, q[0] - u) for q in (ends if segment["ccw"] else ends[::-1]))
                if (top - start) % (2 * P) > (end - start) % (2 * P):
                    continue
            best = max(best, a * u + b * v + r * math.hypot(a, b))
    return best


class Outline:
    """An outline with holes, and what is needed to integrate over it."""

    def __init__(self, outer, *holes):
        self.loops = [outer, *holes]
        self.area, self.first = 0.0, [0.0, 0.0]
        self.around, self.along = 0.0, [0.0, 0.0]
        for loop in self.loops:
            for piece in (p for segment in loop for p in pieces(segment)):
                for t, weight in PLACES:
                    (u, v), (du, dv) = piece(t)
                    speed = weight * math.hypot(du, dv)
                    self.area += weight * (u * dv - v * du) / 2
                    self.first[0] += weight * u * u * dv / 2
                    self.first[1] -= weight * v * v * du / 2
                    self.around += speed
                    self.along[0] += speed * u
                    self.along[1] += speed * v

    def over(self, base, u, v):
        """The integral of base + u x + v y over the inside, and over the outline."""
        inside = base * self.area + u * self.first[0] + v * self.first[1]
        return inside, base * self.around + u * self.along[0] + v * self.along[1]

    def profile(self):
        outer, *holes = (dict(segments=loop) for loop in self.loops)
        return dict(outer=outer, holes=holes)

    def middles(self):
        """The middle of each segment, and the way out of the material there."""
        for loop in self.loops:
            for segment in loop:
                parts = pieces(segment)
                for piece in parts if len(parts) > 1 else [parts[0]]:
                    p, (du, dv) = piece(0.5)
                    size = math.hypot(du, dv)
                    yield p, (dv / size, -du / size)


class Place:
    """Where an outline is: its origin and its two axes. They need not be square."""

    def __init__(self, origin, x, y):
        self.origin, self.x, self.y = origin, x, y

    def at(self, p):
        return go(self.origin, (p[0], self.x), (p[1], self.y))

    def way(self, p):
        return go((0, 0, 0), (p[0], self.x), (p[1], self.y))

    def moved(self, by):
        return Place(go(self.origin, (1, by)), self.x, self.y)

    def turned(self, centre, axis, angle):
        """About a line, right-handed."""
        c, s = math.cos(angle), math.sin(angle)

        def turn(v):
            return go(scaled(v, c), (s, cross(axis, v)), (dot(axis, v) * (1 - c), axis))

        return Place(go(centre, (1, turn(go(self.origin, (-1, centre))))), turn(self.x), turn(self.y))

    def onto(self, spot, along, normal):
        """Slid along a line until it is in a plane through `spot`."""

        def slide(v):
            return go(v, (-dot(v, normal) / dot(along, normal), along))

        return Place(go(spot, (1, slide(go(self.origin, (-1, spot))))), slide(self.x), slide(self.y))

    def box(self, loop):
        """Its lowest and its highest corner."""
        return tuple(
            tuple(way * highest(loop, way * self.x[k], way * self.y[k]) + self.origin[k] for k in range(3))
            for way in (-1, 1)
        )


def around(boxes):
    """The box around some boxes."""
    lows, highs = zip(*boxes)
    return tuple(map(min, zip(*lows))), tuple(map(max, zip(*highs)))


# Sweeps.


class Path:
    """Lines and arcs, one after the other. It starts at `spot` along `way`."""

    def __init__(self, spot, way):
        self.spot, self.way, self.steps = spot, way, []

    def line(self, long):
        end = go(self.spot, (long, self.way))
        self.steps.append(("line", self.spot, end, self.way))
        self.spot = end
        return self

    def corner(self, way):
        self.way = way
        return self

    def bend(self, radius, towards, angle=P / 2):
        """An arc that leaves the way towards another one, square to it."""
        centre, axis = go(self.spot, (radius, towards)), cross(self.way, towards)
        c, s = math.cos(angle), math.sin(angle)
        end = go(centre, (-radius * c, towards), (radius * s, self.way))
        self.steps.append(("arc", self.spot, end, centre, axis, angle))
        self.spot, self.way = end, go((0, 0, 0), (c, self.way), (s, towards))
        return self

    def closed(self):
        """The last step ends exactly where the first one starts."""
        kind, start, end, *rest = self.steps[-1]
        assert math.dist(end, self.steps[0][1]) < 1e-9 * math.dist(start, end)
        self.steps[-1] = (kind, start, self.steps[0][1], *rest)
        return self


def ways(step):
    """The way at its start and at its end."""
    if step[0] == "line":
        return step[3], step[3]
    _, start, end, centre, axis, _ = step
    ends = []
    for p in (start, end):
        out = go(p, (-1, centre))
        ends.append(scaled(cross(axis, out), 1 / math.sqrt(dot(out, out))))
    return ends


class Sweep:
    """What an outline goes through along a path: volume, area of the sides, and box."""

    def __init__(self, outline, place, path):
        self.outline, self.start, self.volume, self.sides, boxes = outline, place, 0.0, 0.0, []
        self.middles = []
        steps, loop = path.steps, outline.loops[0]
        shut = steps[-1][2] == steps[0][1]
        turns = [ways(step) for step in steps]
        for i, step in enumerate(steps):
            _, start, end, *_ = step
            way, on = turns[i]
            before = turns[i - 1][1] if i or shut else way
            after = turns[(i + 1) % len(steps)][0] if i + 1 < len(steps) or shut else on
            if math.dist(before, way) > 1e-9 and i:
                axis = cross(before, way)
                size = math.sqrt(dot(axis, axis))
                place = place.turned(start, scaled(axis, 1 / size), math.atan2(size, dot(before, way)))
            if step[0] == "line":
                first = place.onto(start, way, go(before, (1, way)))
                last = place.moved(go(end, (-1, start))).onto(end, way, go(way, (1, after)))
                # How long the line is, at each point of the outline.
                long = [dot(go(getattr(last, k), (-1, getattr(first, k))), way) for k in ("origin", "x", "y")]
                boxes += [first.box(loop), last.box(loop)]
                middle = Place(*(scaled(go(getattr(first, k), (1, getattr(last, k))), 0.5) for k in ("origin", "x", "y")))
                self.middles.append((middle, place, math.dist(start, end)))
                self.end = place = place.moved(go(end, (-1, start)))
            else:
                _, _, _, centre, axis, angle = step
                out = go(start, (-1, centre))
                out = scaled(out, 1 / math.sqrt(dot(out, out)))
                long = [dot(go(place.origin, (-1, centre)), out), dot(place.x, out), dot(place.y, out)]
                long = [angle * n for n in long]
                found = {0.0, angle}
                for k in range(3):
                    # Where it goes farthest along an axis.
                    top = math.atan2(cross(axis, out)[k], out[k])
                    found |= {t % (2 * P) for t in (top, top + P) if t % (2 * P) < angle}
                boxes += [place.turned(centre, axis, t).box(loop) for t in found]
                middle = place.turned(centre, axis, angle / 2)
                self.middles.append((middle, middle, angle * dot(go(start, (-1, centre)), out)))
                self.end = place = place.turned(centre, axis, angle)
            inside, sides = outline.over(*long)
            self.volume += inside
            self.sides += sides
        self.box, self.ends = around(boxes), 0 if shut else 2 * outline.area

    def test(self, part, step, share=1):
        """Points on both sides of each wall, in the middle of each piece of the path."""
        for middle, place, _ in self.middles:
            for p, out in self.outline.middles():
                part.beside(middle.at(p), place.way(out), step * share)


# Lofts.


class Loft:
    """Straight sides from section to section. Each is an outline with its place, or a point."""

    def __init__(self, *sections):
        self.sections, self.volume, self.sides, self.middles, boxes = sections, 0.0, 0.0, [], []
        ends = []
        for section in sections:
            if isinstance(section[0], Outline):
                outline, place = section
                boxes.append(place.box(outline.loops[0]))
                ends.append((outline.area, dot(place.origin, cross(place.x, place.y))))
            else:
                boxes.append((section, section))
                ends.append((0.0, 0.0))
        self.box = around(boxes)
        # What lies between the origin and a face, for all faces.
        (low, below), (high, above) = ends[0], ends[-1]
        self.ends = low + high
        self.volume += (high * above - low * below) / 3
        for one, other in zip(sections, sections[1:]):
            for a, b in self.pairs(one, other):
                for t, w in PLACES:
                    (p, dp), (q, dq) = a(t), b(t)
                    along = go(q, (-1, p))
                    for v, weight in PLACES:
                        normal = cross(go(scaled(dp, 1 - v), (v, dq)), along)
                        self.volume += w * weight * dot(p, normal) / 3
                        self.sides += w * weight * math.sqrt(dot(normal, normal))
                (p, dp), (q, dq) = a(0.5), b(0.5)
                self.middles.append((p, q, dp, dq))

    def pairs(self, one, other):
        """What matches, piece by piece, as functions of the share of the way along it."""

        def placed(section):
            if not isinstance(section[0], Outline):
                return None
            outline, place = section

            def lift(piece):
                def at(t):
                    p, speed = piece(t)
                    return place.at(p), place.way(speed)

                return at

            return [lift(piece) for loop in outline.loops for segment in loop for piece in pieces(segment)]

        a, b = placed(one), placed(other)
        if a is None:
            a = [lambda t: (one, (0, 0, 0))] * len(b)
        if b is None:
            b = [lambda t: (other, (0, 0, 0))] * len(a)
        return zip(a, b)

    def test(self, part, step, *shares):
        """Points on both sides of each side, at some shares of the way up."""
        for p, q, dp, dq in self.middles:
            for v in shares or (0.5,):
                spot = go(p, (v, go(q, (-1, p))))
                part.beside(spot, cross(go(scaled(dp, 1 - v), (v, dq)), go(q, (-1, p))), step)


def tilted(low, high, across):
    """The volume between two heights of what is `across(z)` there, a polynomial of the second degree."""
    return (high - low) / 6 * (across(low) + 4 * across((low + high) / 2) + across(high))


def facing(place):
    """The same place, seen from below: it looks down."""
    return Place(place.origin, place.x, scaled(place.y, -1))


def case(key, group, family, variant, wrong=False):
    """A case of these families. With `wrong` it also says how a sweep up to a face would look with a flat end."""
    # The dials go through all their settings, once in the 24 groups of a family.
    number = int(group.rsplit("-", 1)[1]) // len(SHAPE_FAMILIES)
    pick, flag, dial = number % 4, number // 4 % 2, number // 8 % 3
    p = Part(group, variant)
    raw, s = p.raw, p.s
    h, w, d = (5 + raw[5] % 9) * s, 24 * s, (10 + raw[8] % 9) * s
    other, op = raw[9] % 2, ("join", "new")[raw[10] % 2]
    beside, through, extreme = p.beside, p.through, p.extreme
    # `short` is where a sweep up to a face would end if its end were flat: at its first line, or halfway.
    boxes, short = [], None

    def more(volume, area):
        p.volume += volume
        p.area += area

    def block(high, deep=d, wide=w):
        p.extrude("block", "new", 0, high, wide, deep)
        more(wide * deep * high, 2 * (wide * deep + (wide + deep) * high))
        boxes.append(((-wide / 2, -deep / 2, 0), (wide / 2, deep / 2, high)))

    def flat(x, y=0.0, z=0.0):
        return Place((x, y, z), X, Y)

    def outline(k, size):
        """Some that are not alike to every side."""
        a = size
        ell = [(-a, -a), (a, -a), (a, -a / 3), (-a / 3, -a / 3), (-a / 3, a), (-a, a)]
        if k == 0:
            return Outline(circle(a), circle(0.6 * a, back=True))
        if k == 1:
            return Outline(rectangle(2 * a, 1.2 * a, 0.4 * a, -0.2 * a))
        if k == 2:
            return Outline(polygon(*ell)["segments"])
        return Outline(rectangle(2 * a, 1.4 * a), circle(0.4 * a, 0.3 * a, 0, back=True))

    if family == "upto":
        if pick == 0:
            # Up to the level of a face beside it, or down to it.
            up = (0.4, 1, 2)[dial] * h
            block(h)
            p.extrude("upper", "join", h, h + up, w / 2, d, x=w / 4)
            more(w / 2 * d * up, 2 * (w / 2 + d) * up)
            boxes.append(((0, -d / 2, h), (w / 2, d / 2, h + up)))
            beside((w / 4 if not flag else 0.5 * s, 0, h + up), UP, 0.1 * min(s, up))
            # The volume, the area and the extent do not show where the upper block begins.
            for q, j in ((0, 0), (w / 4, 1), (w / 4, -1)):
                beside((q, j * d / 2, h + up / 2), (abs(j) - 1, j, 0), 0.1 * min(s, up))
            x, z = (w / 4, h) if flag else (-w / 4, h + up)
            shape = Outline(rectangle(6 * s, 5 * s)) if flag else outline(3 * other, 2 * s)
            if flag:
                p.upto("pocket", "cut", -s, through(-w / 4, 0, h), shape, facing(flat(x, 0, h + up)))
            else:
                p.upto("post", op, (0, -0.5 * h)[other], through(w / 4, 0, h + up), shape, flat(x, 0, h))
            way = -1 if flag else 1
            more(way * shape.area * up, shape.around * up)
            for (u, v), out in shape.middles():
                beside((x + u, v, h + up / 2), (way * out[0], way * out[1], 0), 0.05 * s)
                near = 0.05 * s
                beside((x + u - way * near * out[0], v - way * near * out[1], z), UP, near) if not flag else None
            if flag:
                beside((x, 0, z), UP, 0.1 * min(s, up))
        elif pick == 1:
            # Up to a leaning face beside it.
            lean, x, q = (0.2, 0.5, 1)[dial] * (-1 if flag else 1), -w / 4, 2 * s
            foot = h + 1.5 * s

            def level(x):
                return foot + (lean * (x + w / 4 + q) if lean > 0 else lean * (x - w / 2))

            block(h)
            ends = 2 * s, w / 2
            ridge = Outline(polygon((ends[0], h), (ends[1], h), (ends[1], level(ends[1])), (ends[0], level(ends[0])))["segments"])
            p.draw("ridge", "join", -d / 2, d / 2, ridge, Place((0, 0, 0), X, UP))
            more(ridge.area * d, 2 * ridge.area + (ridge.around - 2 * (ends[1] - ends[0])) * d)
            boxes.append(((ends[0], -d / 2, h), (ends[1], d / 2, max(map(level, ends)))))
            shape = outline(3, q) if other else Outline(rectangle(2 * q, 1.5 * q))
            middle = sum(ends) / 2
            p.upto("post", op, 0, through(middle, 0, level(middle)), shape, flat(x, 0, h))
            inside, side = shape.over(level(x) - h, lean, 0)
            more(inside, side + shape.area * (math.hypot(1, lean) - 1))
            short = inside / shape.area
            boxes.append(((x - q, -q, h), (x + q, q, max(level(x - q), level(x + q)))))
            beside((middle, 0, level(middle)), (-lean, 0, 1), 0.1 * s)
            for (u, v), out in shape.middles():
                beside((x + u, v, (h + level(x + u)) / 2), (*out, 0), 0.05 * s)
                u, v = u - 0.05 * s * out[0], v - 0.05 * s * out[1]
                beside((x + u, v, level(x + u)), (-lean, 0, 1), 0.04 * s)
        elif pick == 2 and not flag:
            # Up to the near side of a rod that is named by its far side.
            r, gap, long = (2 + raw[6] % 3) * s, 1.5 * s, d / 4
            q, z = (0.3, 0.6, 0.9)[dial] * r, h + gap + r
            block(h)
            p.draw("rod", "new", -d / 2, d / 2, Outline(circle(r)), Place((0, 0, z), X, UP))
            more(P * r * r * d, 2 * P * r * (r + d))
            boxes.append(((-r, -d / 2, z - r), (r, d / 2, z + r)))
            far = through(0, 0, z + r) if other else through(r * 0.6, 0, z + 0.8 * r)
            p.upto("web", op, 0, far, Outline(rectangle(2 * q, 2 * long)), flat(0, 0, h))
            low, wide = math.sqrt(r * r - q * q), math.asin(q / r)
            front = 2 * q * (z - h) - q * low - r * r * wide
            more(front * 2 * long, 2 * front + 4 * long * (z - h - low) - 4 * q * long - 4 * r * wide * long)
            short = gap
            for i in (-1, 1):
                # The first is where the web is longer than in its middle.
                beside((i * q, 0, h + gap + 0.7 * (r - low)), (i, 0, 0), min(0.1 * q, 0.25 * (r - low) * low / r))
                beside((i * q, 0, (h + z - low) / 2), (i, 0, 0), 0.1 * min(q, gap))
                beside((0, i * long, h + gap / 2), (0, i, 0), 0.1 * min(gap, long))
                beside((i * r, 0, z), (i, 0, 0), 0.1 * r)
            beside((0, 0, z + r), UP, 0.1 * r)
        elif pick == 2:
            # From inside a hole to its wall.
            r, long, up = 0.3 * d, h / 4, 0.4 * h
            q, start = (0.3, 0.5, 0.8)[dial] * r, -0.5 * r * other
            block(h)
            p.extrude("hole", "cut", -s, h + s, 2 * r)
            more(-P * r * r * h, 2 * P * r * (h - r))
            wall = through(-r, 0, up) if raw[7] % 2 else through(0, r, up)
            shape = Outline(rectangle(2 * q, 2 * long))
            p.upto("spoke", op, start, wall, shape, Place((0, 0, up), Y, UP))
            low, wide = math.sqrt(r * r - q * q), math.asin(q / r)
            front = q * low + r * r * wide - 2 * q * start
            more(front * 2 * long, 2 * front + 4 * long * (low - start) + 4 * q * long - 4 * r * wide * long)
            beside((start, 0, up), (-1, 0, 0), 0.1 * min(q, long))
            short = low
            for i in (-1, 1):
                # Where the spoke is longer than at its sides.
                beside(((low + r) / 2, 0, up + i * long), (0, 0, i), min(0.1 * long, 0.25 * (r - low)))
                beside(((start + low) / 2, i * q, up), (0, i, 0), 0.05 * q)
                beside((r / 2, 0, up + i * long), (0, 0, i), 0.1 * long)
                beside((0, i * r, up), (0, -i, 0), 0.05 * (r - q))
        else:
            # Down to a cone, a ball or a ring, all round.
            low = dial == 2 and flag
            if dial == 0:
                if flag:
                    # The wall of a hole that gets wider upwards.
                    foot, top, r, long = 3 * s, 8 * s, 10 * s, h
                    p.turn("body", "new", polygon((foot, 0), (r, 0), (r, h), (top, h)), 0, 2 * P)
                    slope = h / (top - foot)
                    more(P * r * r * h - P * h / 3 * (foot**2 + foot * top + top**2), 2 * P * r * h + P * (2 * r * r - foot**2 - top**2))
                    p.area += P * (foot + top) * math.hypot(h, top - foot)
                    ends, start = (4 * s, 6 * s), h + 1.5 * s

                    def level(r):
                        return slope * (r - foot)

                else:
                    foot, top, r, long = 8 * s, 3 * s, 8 * s, h
                    p.turn("body", "new", polygon((0, 0), (foot, 0), (top, h), (0, h)), 0, 2 * P)
                    slope = -h / (foot - top)
                    more(P * h / 3 * (foot**2 + foot * top + top**2), P * (foot**2 + top**2 + (foot + top) * math.hypot(h, foot - top)))
                    ends, start = (4 * s, 6.5 * s), h + 1.5 * s

                    def level(r):
                        return slope * (r - foot)

                a, b = ends
                gone = P * (b * b - a * a) * math.hypot(1, slope)
                volume = P * (b * b - a * a) * (start + slope * foot) - 2 * P / 3 * slope * (b**3 - a**3)
                named = through((foot + top) / 2, 0, h / 2)
                leaning = (-slope, 1)
            elif dial == 1:
                r = long = 5 * s
                long = 2 * r
                ball = dict(segments=[dict(type="arc", start=[0, 0], end=[0, 2 * r], center=[0, r], radius=r, ccw=True), dict(type="line", start=[0, 2 * r], end=[0, 0])])
                p.turn("body", "new", ball, 0, 2 * P)
                more(4 / 3 * P * r**3, 4 * P * r * r)
                a, b = ((0, 0.5 * r), (0.4 * r, 0.8 * r))[flag]
                start = 2 * r + 2 * s

                def level(x):
                    return r + math.sqrt(r * r - x * x)

                deep = [math.sqrt(r * r - x * x) for x in (a, b)]
                gone = 2 * P * r * (deep[0] - deep[1])
                volume = P * (b * b - a * a) * (start - r) - 2 * P / 3 * (deep[0] ** 3 - deep[1] ** 3)
                named = through(0, -0.6 * r, 0.2 * r) if other else through(0.6 * r, 0, 1.8 * r)
                middle = (a + b) / 2
                leaning = (middle, math.sqrt(r * r - middle**2))
            else:
                far, thick = 7 * s, 2.5 * s
                r, long = far + thick, 2 * thick
                p.turn("body", "new", dict(segments=circle(thick, far, thick)), 0, 2 * P)
                more(2 * P * P * far * thick**2, 4 * P * P * far * thick)
                q = 0.6 * thick
                a, b, start = far - q, far + q, long + 1.5 * s

                def level(x):
                    return thick + math.sqrt(thick**2 - (x - far) ** 2)

                wide = math.asin(q / thick)
                gone = 4 * P * thick * far * wide
                volume = 2 * P * far * (2 * q * (start - thick) - q * math.sqrt(thick**2 - q * q) - thick**2 * wide)
                named = through(r, 0, thick) if other else through(0, far, long if low else 0)
                leaning = (0, 1)
            holes = [circle(a, back=True)] if a else []
            place = flat(0, 0, long - start) if low else facing(flat(0, 0, start))
            p.upto("collar", op, 0, named, Outline(circle(b), *holes), place)
            short = start - max(level(x) for x in (a, b, far if dial == 2 else a))
            more(volume, P * (b * b - a * a) - gone + 2 * P * (b * (start - level(b)) + a * (start - level(a))))
            boxes += [((-r, -r, 0), (r, r, long)), ((-b, -b, long - start if low else 0), (b, b, long if low else start))]

            def seen(z):
                return long - z if low else z

            for i, j in SIDES:
                for x, way in ((a, -1), (b, 1)) if a else ((b, 1),):
                    at, room = (level(x) + start) / 2, min(b - a, start - level(x))
                    beside((i * x, j * x, seen(at)), (way * i, way * j, 0), 0.1 * room)
                # The end of it, seen from the middle.
                beside((i * (a + b) / 2, j * (a + b) / 2, seen(start)), (0, 0, -1 if low else 1), 0.1 * (b - a))
            if dial == 1:
                beside((0, 0, 0), DOWN, 0.1 * r)
                beside((r, 0, r), X, 0.1 * r)
            elif dial == 0:
                x = (b + max(foot, top)) / 2
                beside((x, 0, level(x)), (leaning[0], 0, 1), 0.05 * s)
            else:
                beside((r, 0, thick), X, 0.1 * thick)
                beside((far - thick, 0, thick), (-1, 0, 0), 0.1 * thick)
    elif family in ("piped", "framed"):
        spot, place, start = (0, 0, 0), flat(0), UP
        level = Place(spot, Y, UP)
        if family == "piped":
            size = 1.5 * s
            r = (1.3, 2, 5)[dial] * size
            shape = outline(pick, size)
            if pick == 0 and flag:
                shape = Outline(circle(size))
            if pick == 0:
                path = Path(spot, UP).line(h).bend(r, X).line(0.7 * h)
            elif pick == 1:
                # A bend, and back again.
                turn = (30, 60, 90)[dial] * P / 180
                r = (1.5, 4)[flag] * size
                back = (-math.cos(turn), 0, math.sin(turn))
                path = Path(spot, UP).line(h / 2).bend(r, X, turn).bend(r, back, turn).line(0.7 * h)
            elif pick == 2:
                # In no plane.
                path = Path(spot, UP).line(h).bend(r, X)
                path = (path if flag else path.line(h / 2)).bend(r, (0, 1 - 2 * other, 0)).line(0.7 * h)
            else:
                # Closed, from the middle of a side.
                shape = (Outline(circle(size)), outline(1, size), Outline(half_disc(size)))[dial]
                place, long, r = level, 6 * s, (1.5, 3)[other] * size
                path = Path(spot, X).line(long)
                if flag:
                    path.bend(r, Y, P).line(2 * long).bend(r, (0, -1, 0), P)
                else:
                    path.bend(r, Y).line(h).bend(r, (-1, 0, 0)).line(2 * long).bend(r, (0, -1, 0)).line(h).bend(r, X)
                path.line(long).closed()
        else:
            size = 1.2 * s
            shape = outline(1 + (raw[6] % 3 if pick != 1 else 1), size)
            if pick == 0:
                turn = (30, 90, 150)[dial] * P / 180
                path = Path(spot, UP).line(h + 6 * s)
                path.corner((math.sin(turn), 0, math.cos(turn)) if flag else (0, math.sin(turn), math.cos(turn)))
                path.line(9 * s)
            elif pick == 1:
                # The middle line has just enough room, or more.
                way = 1 - 2 * flag
                room = highest(shape.loops[0], 1, way)
                path = Path(spot, UP).line(h).corner(X).line((1.1, 1.5, 4)[dial] * room).corner((0, way, 0)).line(0.7 * h + size)
            elif pick == 2:
                # A frame, from a corner or from the middle of a side.
                count, long = (4, 3, 6)[dial], (12, 14, 8)[dial] * s
                angles = [2 * P * i / count for i in range(count)]
                around_ = [(math.cos(a), math.sin(a), 0) for a in angles]
                if count == 4:
                    around_ = [X, Y, (-1, 0, 0), (0, -1, 0)]
                place, path = level, Path(spot, X).line(long / 2 if flag else long)
                for way in around_[1:]:
                    path.corner(way).line(long)
                if flag:
                    path.corner(X).line(long / 2)
                path.closed()
            else:
                # Corners and bends.
                r, k = (1.5, 3, 5)[dial] * size, math.sqrt(0.5)
                path = Path(spot, UP).line(h)
                path.corner((k, 0, k) if flag else X).line(5 * s).bend(r, Y).line(0.6 * h)
                path.corner(UP if other else (0, k, k)).line(4 * s)
        found = Sweep(shape, place, path)
        thin = min(math.dist(a[0], b[0]) for i, a in enumerate(shape.middles()) for b in list(shape.middles())[:i])
        cut = family == "piped" and pick == 0 and flag
        if cut:
            # A channel from the top of a block to its side.
            end = found.end.origin
            low, high = 2 * s + size, h
            place = facing(flat(-w / 4, 0, low + r + high))
            top = place.origin[2]
            long = w / 2 - (-w / 4 + r)
            block(top)
            inner = Path(place.origin, DOWN).line(high).bend(r, X).line(long)
            path = Path((*place.origin[:2], top + s), DOWN).line(high + s).bend(r, X).line(long + s)
            found = Sweep(shape, place, inner)
            p.sweep("channel", "cut", shape, place.moved((0, 0, s)), path)
            more(-found.volume, found.sides - found.ends)
            for middle, there, _ in found.middles:
                for spot, out in shape.middles():
                    beside(middle.at(spot), scaled(there.way(out), -1), 0.1 * size)
        else:
            p.sweep("sweep", "new", shape, place, path)
            more(found.volume, found.sides + found.ends)
            boxes.append(found.box)
            found.test(p, 0.1 * min(thin, size))
            stands = found.ends and other and family == "piped"
            if not found.ends and len(shape.loops) > 1:
                # A hollow that goes all the way round has a surface of its own.
                p.shells += 1
            if found.ends:
                # Both ends, in the material beside the first wall. A flange hides the first.
                for there, way in ((found.start, -1), (found.end, 1))[int(stands) :]:
                    (u, v), out = next(shape.middles())
                    inside = there.at((u - 0.1 * thin * out[0], v - 0.1 * thin * out[1]))
                    beside(inside, scaled(cross(there.x, there.y), way), 0.1 * min(thin, s))
            if stands:
                # A flange that the pipe stands on.
                wide = 2 * highest(shape.loops[0], 1, 0) + size
                p.extrude("flange", "join", -s, 0, 2 * wide)
                more(P * wide**2 * s, 2 * P * wide * (wide + s) - 2 * shape.area)
                boxes.append(((-wide, -wide, -s), (wide, wide, 0)))
                for i, j in SIDES:
                    beside((i * wide, j * wide, -s / 2), (i, j, 0), 0.1 * s)
                beside((0, 0, -s), DOWN, 0.1 * s)
    elif family in ("hopper", "funnel"):
        a, b = (8 + raw[6] % 5) * s, (6 + raw[7] % 5) * s
        share = (0.3, 0.7, 1.4)[dial]
        x, y = (raw[11] % 5 - 2) * s, (raw[12] % 5 - 2) * s
        step = 0.1 * min(share, 1) * s
        sections, shares, cut = [], (0.2, 0.8), False
        if family == "hopper":
            if pick == 0:
                holes = [[rectangle(k * a / 2, k * b / 2, back=True)] if flag else [] for k in (1, share)]
                sections = [(Outline(rectangle(k * a, k * b), *hole), place) for k, hole, place in zip((1, share), holes, (flat(0), flat(x, y, h)))]
            elif pick == 1:
                # A waist, or a belly.
                k, z = (0.5, 1.5)[flag], (0.2, 0.5, 0.8)[dial] * h
                sections = [(Outline(rectangle(m * a, m * b)), place) for m, place in ((1, flat(0)), (k, flat(x / 2, y / 2, z)), (0.8, flat(x, y, h)))]
                step = 0.02 * s
            elif pick == 2:
                turn = (10, 30, 50)[dial] * P / 180
                k = 0.7
                up = max(k * a / 2 * math.sin(turn), a / 2 * math.tan(turn)) + 3 * s
                last = flat(0, 0, up + (b if flag else 0)).turned((0, 0, up + (b if flag else 0)), Y, turn)
                if flag:
                    last = last.turned(last.origin, X, 0.2)
                sections = [(Outline(rectangle(a, b)), flat(0)), (Outline(rectangle(k * a, k * b)), last)]
                step = 0.1 * s
            else:
                base = Outline(rectangle(a, b)) if other else Outline(polygon((-a / 2, -b / 2), (a / 2, -b / 3), (0, b / 2))["segments"])
                sections = [(base, flat(0)), (x, y, share * h)]
                if flag:
                    sections.insert(0, (-y, x, -0.6 * h))
                shares, step = (0.2, 0.6), 0.02 * s
        elif pick == 0:
            r = a / 2
            x = (0, 0.5, 1.5)[raw[11] % 3] * r
            holes = [[circle(k * 0.6 * r, back=True)] if flag else [] for k in (1, share)]
            sections = [(Outline(circle(k * r), *hole), place) for k, hole, place in zip((1, share), holes, (flat(0), flat(x, y, h)))]
        elif pick == 1:
            # Arcs of the same angle, of different radii.
            if flag:
                sections = [(Outline(half_disc(a / 2)), flat(0)), (Outline(half_disc(share * a / 2)), flat(x, y, h))]
            else:
                sections = [(Outline(rounded(a, b, 0.2 * b)), flat(0)), (Outline(rounded(a, b, share * 0.3 * min(a, b))), flat(x, y, h))]
        elif pick == 2:
            # Turned on the way, so that the sides are curved.
            turn, long = (15, 30, 45)[dial] * P / 180, (0.6, 1)[other] * a
            corners = [(a / 2, 0), (0, a / 2), (-a / 2, 0)] if flag else [(a / 2, 0), (0, a / 2), (-a / 2, 0), (0, -a / 2)]
            upper = polygon(*([long / a * u for u in q] for q in corners))
            sections = [(Outline(polygon(*corners)["segments"]), flat(0)), (Outline(upper["segments"]), flat(x / 2, y / 2, h).turned((x / 2, y / 2, 0), UP, turn))]
            step = 0.05 * s
        else:
            # Cut out of a block: a funnel, or down to a point.
            cut, depth, over = True, 0.7 * h, 0.2 * h
            block(h, d + 4 * s)
            low, high = h - depth, h + over
            small, large = (0, 0.4, 0.8)[dial] * 4 * s, 4 * s
            part = depth / (depth + over)

            def ring(r):
                return Outline(rectangle(2 * r, 1.4 * r) if flag else circle(r))

            tip = (x / 2, y / 2, low)
            first = (ring(small), flat(*tip)) if small else tip
            p.loft("funnel", "cut", first, (ring(large), flat(0, 0, high)))
            level = small + part * (large - small)
            spot = [(1 - part) * k for k in tip[:2]]
            sections = [first, (ring(level), flat(*spot, h))]
            shares, step = (0.4, 0.8), 0.04 * s
        found = Loft(*sections)
        if cut:
            more(-found.volume, found.sides - found.ends + 2 * (sections[0][0].area if small else 0))
            for a, b, da, db in found.middles:
                for v in shares:
                    normal = cross(go(scaled(da, 1 - v), (v, db)), go(b, (-1, a)))
                    beside(go(a, (v, go(b, (-1, a)))), scaled(normal, -1), step)
            if small:
                beside(tip, UP, 0.1 * min(small, depth))
        else:
            p.loft("loft", "new", *sections)
            more(found.volume, found.sides + found.ends)
            boxes.append(found.box)
            found.test(p, step, *shares)
            hollow = flag and pick == 0
            for section, way in ((sections[0], -1), (sections[-1], 1)):
                if isinstance(section[0], Outline):
                    shape, place = section
                    # In the middle, or beside a wall when there is a hole.
                    q = (0.8 * highest(shape.loops[0], 1, 0), 0) if hollow else (0, 0)
                    if family == "funnel" and flag and pick in (1, 2):
                        q = (0, 0.4 * highest(shape.loops[0], 1, 0))
                    beside(place.at(q), scaled(cross(place.x, place.y), way), step)
    elif family in ("drafted", "drawn"):
        sign = -1 if (flag if family == "drafted" or pick < 2 else other) else 1
        angle = sign * (2, 5, 15)[raw[6] % 3] * P / 180
        low, high = 0, h
        if family == "drawn" and pick == 1:
            low, high = h, h + 4 * s
        elif family == "drawn" and pick == 2:
            low = 0.4 * h
        stay = low + (0, 0.5, 1)[dial] * (high - low)
        most = max(high - stay, stay - low)
        # So much of the size of a hole or a boss may go.
        room = dict(drafted=(8 * s, 0.4 * d, 0.7 * 3.5 * s, 8 * s), drawn=(1.5 * s, 2.4 * s, s, 8 * s))[family][pick]
        angle = math.copysign(min(abs(angle), math.atan(room / most)), angle)
        t, slant = math.tan(angle), (high - low) / math.cos(angle)
        long = high - low

        def gone(z):
            """How far a wall has moved in at a height."""
            return t * (z - stay)

        def tilt(x, y, i, j, z, way=1):
            """Both sides of a tilted wall that passed through (x, y). A hole gets wider where the part gets narrower."""
            by = -way * gone(z)
            beside((x + i * by, y + j * by, z), (i, j, way * t), 0.05 * abs(gone(z)))

        spots = [z for z in (low + 0.1 * long, high - 0.1 * long) if abs(z - stay) > 0.2 * long]
        if family == "drafted" and pick == 0:
            p.extrude("block", "new", 0, h, w, d)
            p.draft(angle, stay, through(w / 2, 0, 0.3 * h))
            mean = w - gone(h / 2)
            more(d * h * mean, d * (2 * w - gone(0) - gone(h)) + 2 * h * mean + d * (h + slant))
            boxes.append(((-w / 2, -d / 2, 0), (w / 2 + max(-gone(0), -gone(h)), d / 2, h)))
            for z in spots:
                tilt(w / 2, 0, 1, 0, z)
            beside((-w / 2, 0, h / 2), (-1, 0, 0), 0.1 * s)
        elif family == "drafted" and pick in (1, 2):
            r = 3.5 * s if pick == 2 else 0
            wide = w if pick == 1 else 16 * s
            if r:
                p.draw("block", "new", 0, h, Outline(rounded(wide, d, r)), flat(0))
            else:
                p.extrude("block", "new", 0, h, wide, d)
            walls = [through(i * wide / 2, j * d / 2, 0.3 * h) for i, j in SIDES]
            # The walls that carry on smoothly are tilted with one of them.
            p.draft(angle, stay, *(walls[raw[7] % 4 :][:1] if r and other else walls))

            def across(z):
                k = gone(z)
                return (wide - 2 * k) * (d - 2 * k) - (4 - P) * (r - k if r else 0) ** 2

            k = gone(h / 2)
            length = 2 * (wide + d) - 8 * k - ((8 - 2 * P) * (r - k) if r else 0)
            more(tilted(0, h, across), across(0) + across(h) + length * slant)
            grown = max(-gone(0), -gone(h))
            boxes.append(((-wide / 2 - grown, -d / 2 - grown, 0), (wide / 2 + grown, d / 2 + grown, h)))
            for z in spots:
                for i, j in SIDES:
                    tilt(i * wide / 2, j * d / 2, i, j, z)
                    if r:
                        i, j = math.sqrt(0.5) * (i - j), math.sqrt(0.5) * (i + j)
                        x, y = (math.copysign(m / 2 - r, n) + n * r for m, n in ((wide, i), (d, j)))
                        tilt(x, y, i, j, z)
        elif family == "drafted":
            # A wall that leans already.
            lean = (0.3, -0.3)[other]
            shape = Outline(polygon((-w / 2, 0), (w / 2, 0), (w / 2 - lean * h, h), (-w / 2, h))["segments"])
            p.draw("block", "new", -d / 2, d / 2, shape, Place((0, 0, 0), X, UP))
            p.draft(angle, stay, through(w / 2 - 0.3 * lean * h, 0, 0.3 * h))
            foot = w / 2 - lean * stay
            mean = w / 2 + foot - gone(h / 2)
            more(d * h * mean, d * (w + 2 * foot - gone(0) - gone(h)) + 2 * h * mean + d * (h + slant))
            boxes.append(((-w / 2, -d / 2, 0), (foot + max(-gone(0), -gone(h)), d / 2, h)))
            for z in spots:
                tilt(foot, 0, 1, 0, z)
            beside((-w / 2, 0, h / 2), (-1, 0, 0), 0.1 * s)
        elif pick == 0:
            r = 2.5 * s
            block(h)
            p.extrude("hole", "cut", -s, h + s, 2 * r)
            p.draft(angle, stay, through(r, 0, 0.3 * h))
            ends = r + gone(0), r + gone(h)
            more(-tilted(0, h, lambda z: P * (r + gone(z)) ** 2), P * (sum(ends) * slant - ends[0] ** 2 - ends[1] ** 2))
            for z in spots:
                for i, j in SIDES:
                    tilt(i * r, j * r, -i, -j, z)
        elif pick == 1:
            r = 4 * s
            block(h)
            p.extrude("boss", "join", h, high, 2 * r)
            p.draft(angle, stay, through(0, r, low + 0.3 * long))
            ends = r - gone(low), r - gone(high)
            more(tilted(low, high, lambda z: P * (r - gone(z)) ** 2), P * (sum(ends) * slant - ends[0] ** 2 + ends[1] ** 2))
            grown = max(ends)
            boxes.append(((-grown, -grown, h), (grown, grown, high)))
            for z in spots:
                for i, j in SIDES:
                    tilt(i * r, j * r, i, j, z)
            beside((0, 0, high), UP, 0.1 * s)
        elif pick == 2:
            wide, deep, r = 9 * s, 6 * s, 1.5 * s if flag else 0
            block(h)
            shape = Outline(rounded(wide, deep, r) if r else rectangle(wide, deep))
            p.draw("pocket", "cut", low, h + s, shape, flat(0))
            walls = [through(i * wide / 2, j * deep / 2, low + 0.3 * long) for i, j in SIDES]
            p.draft(angle, stay, *(walls[raw[7] % 4 :][:1] if r and raw[13] % 2 else walls))

            def across(z):
                k = gone(z)
                return (wide + 2 * k) * (deep + 2 * k) - (4 - P) * (r + k if r else 0) ** 2

            k = gone((low + high) / 2)
            length = 2 * (wide + deep) + 8 * k - ((8 - 2 * P) * (r + k) if r else 0)
            more(-tilted(low, high, across), across(low) - across(high) + length * slant)
            for z in spots:
                for i, j in SIDES:
                    tilt(i * wide / 2, j * deep / 2, -i, -j, z)
            beside((0, 0, low), UP, 0.1 * s)
        else:
            # A hole goes through one or two walls that are tilted.
            q, z, count = 0.15 * h, (0.3, 0.5, 0.7)[raw[7] % 3] * h, 2 - flag
            p.extrude("block", "new", 0, h, w, d)
            p.draw("hole", "cut", -w, w, Outline(circle(q)), Place((0, 0, z), Y, UP))
            p.draft(angle, stay, *(through(i * w / 2, 0.4 * d, 0.5 * h) for i in (1, -1)[:count]))
            mean, hole = w - count * gone(h / 2), w - count * gone(z)
            more(d * h * mean - P * q * q * hole, d * (2 * w - count * (gone(0) + gone(h))) + 2 * h * mean + 2 * P * q * hole)
            p.area += (count * slant / h + 2 - count) * (d * h - P * q * q)
            grown = max(-gone(0), -gone(h))
            boxes.append(((-w / 2 - (grown if count == 2 else 0), -d / 2, 0), (w / 2 + grown, d / 2, h)))
            for up in spots:
                for i in (1, -1)[:count]:
                    tilt(i * w / 2, 0.4 * d, i, 0, up)
            for x in (-0.4 * w, 0.4 * w):
                for i, k in SIDES:
                    beside((x, i * q, z + k * q), (0, -i, -k), 0.1 * q)
    elif family == "uneven":
        first = (0.5, 1, 2)[dial] * s
        second = first * (0.4, 0.7, 1.7)[raw[6] % 3]

        def size(corner=P / 2):
            """The other distance, or the angle at the named face."""
            if other:
                return dict(angle=math.atan2(second * math.sin(corner), first - second * math.cos(corner)))
            return dict(other=second)

        if pick == 0:
            block(h)
            a, b, c = first, second, math.hypot(first, second)
            if flag:
                # Two that meet, while the upright edge stays sharp.
                p.uneven("uneven", a, [extreme(*UP)], [through(w / 2, 0, h), through(0, d / 2, h)], **size())
                more(a * a * b / 3 - a * b / 2 * (w + d), a * a - (a + b) * (w + d) - a * b + c * (w + d - a))
                beside((w / 2 - a / 2, 0, h - b / 2), (b, 0, a), 0.1 * min(a, b))
            else:
                p.uneven("uneven", a, [through(0, 0, h)], [through(0, d / 2, h)], **size())
                more(-a * b / 2 * w, (c - a - b) * w - a * b)
                beside((w / 2, 0, h / 2), X, 0.1 * s)
            for x in (-0.45 * w, 0.3 * w):
                for part in (0.2, 0.8):
                    beside((x, d / 2 - (1 - part) * a, h - part * b), (0, b, a), 0.05 * min(a, b))
        elif pick == 1:
            # Along an outline with round corners, by its flat top or by one of its sides.
            r, wide = 4 * s, 16 * s
            shape = Outline(rounded(wide, d, r))
            p.draw("block", "new", 0, h, shape, flat(0))
            a, b = (second, first) if flag else (first, second)
            c, straight = math.hypot(a, b), 2 * (wide + d) - 8 * r
            named = through(0, d / 2, h / 2) if flag else extreme(*UP)
            edges = [through(wide / 2, 0, h)] if raw[7] % 2 else [through(i * wide / 2, j * d / 2, h) for i, j in SIDES]
            p.uneven("uneven", first, [named], edges, **size())
            top = (wide - 2 * a) * (d - 2 * a) - (4 - P) * (r - a) ** 2
            volume = shape.area * h - a * b / 2 * (straight + 2 * P * (r - a / 3))
            more(volume, shape.area + top + shape.around * (h - b) + c * (straight + P * (2 * r - a)))
            boxes.append(((-wide / 2, -d / 2, 0), (wide / 2, d / 2, h)))
            for i, j in SIDES:
                k, m = math.sqrt(0.5) * (i - j), math.sqrt(0.5) * (i + j)
                for part in (0.2, 0.8):
                    by, z = (1 - part) * a, h - part * b
                    beside((i * (wide / 2 - by), j * (d / 2 - by), z), (i * b, j * b, a), 0.05 * min(a, b))
                    x, y = (math.copysign(n / 2 - r, q) + q * (r - by) for n, q in ((wide, k), (d, m)))
                    beside((x, y, z), (k * b, m * b, a), 0.05 * min(a, b))
        elif pick == 2:
            # Around the rim of a boss or of a hole, or around its foot.
            a, b = (second, first) if flag else (first, second)
            kind, r = raw[7] % 3, 3.5 * s
            c, z, deep, way = math.hypot(a, b), h, 16 * s, 1
            if kind == 0:
                p.extrude("boss", "new", 0, h, 2 * r)
                more(P * r * r * h, 2 * P * r * (r + h))
                boxes.append(((-r, -r, 0), (r, r, h)))
                more(-P * a * b * (r - a / 3), P * (r - a) ** 2 - P * r * r - 2 * P * r * b + P * (2 * r - a) * c)
                sides = [(r - by, h - up, b, a) for by, up in ((0.8 * a, 0.2 * b), (0.2 * a, 0.8 * b))]
            else:
                block(h, deep)
                wall = P * (2 * r + a) * c - P * ((r + a) ** 2 - r * r) - 2 * P * r * b
                more(-P * a * b * (r + a / 3) * (1 if kind == 1 else -1), wall)
                if kind == 1:
                    p.extrude("hole", "cut", -s, h + s, 2 * r)
                    more(-P * r * r * h, 2 * P * r * (h - r))
                    sides = [(r + by, h - up, -b, a) for by, up in ((0.8 * a, 0.2 * b), (0.2 * a, 0.8 * b))]
                else:
                    high = h + 5 * s
                    p.extrude("boss", "join", h, high, 2 * r)
                    more(P * r * r * (high - h), 2 * P * r * (high - h))
                    boxes.append(((-r, -r, h), (r, r, high)))
                    sides = [(r + by, h + up, b, a) for by, up in ((0.8 * a, 0.2 * b), (0.2 * a, 0.8 * b))]
            flat_ = through(0, 0, h) if kind == 0 else through(0.45 * w, 0, h)
            wall = through(0, -r, h / 2 if kind < 2 else h + 4.5 * s)
            p.uneven("uneven", first, [wall if flag else flat_], [through(r, 0, h)], **size())
            for i, j in SIDES:
                for x, z, out, up in sides:
                    beside((i * x, j * x, z), (i * out, j * out, up), 0.05 * min(a, b))
        else:
            # The two faces are not square to each other.
            lean = (0.5, -0.5)[flag]
            named = raw[7] % 2
            shape = Outline(polygon((-w / 2, 0), (w / 2, 0), (w / 2 - lean * h, h), (-w / 2, h))["segments"])
            p.draw("block", "new", -d / 2, d / 2, shape, Place((0, 0, 0), X, UP))
            x, long = w / 2 - lean * h, math.hypot(1, lean)
            corner = math.acos(-lean / long)
            a, b = (second, first) if named else (first, second)
            face = through(x + lean * h / 2, 0, h / 2) if named else through(0, 0, h)
            p.uneven("uneven", first, [face], [through(x, 0.2 * d, h)], **size(corner))
            c = math.sqrt(a * a + b * b - 2 * a * b * math.cos(corner))
            piece = a * b * math.sin(corner) / 2
            more((shape.area - piece) * d, 2 * (shape.area - piece) + (shape.around + c - a - b) * d)
            start, end = (x - a, h), (x + b * lean / long, h - b / long)
            boxes.append(((-w / 2, -d / 2, 0), (max(w / 2, start[0], end[0]), d / 2, h)))
            for part in (0.2, 0.8):
                spot = [m + part * (n - m) for m, n in zip(start, end)]
                for y in (-0.4 * d, 0.4 * d):
                    beside((spot[0], y, spot[1]), (start[1] - end[1], 0, end[0] - start[0]), 0.05 * min(a, b))
    else:
        # One of these steps, and copies of it.
        wide, far = 44 * s, 9 * s
        block(h, wide, wide)
        size = 1.5 * s
        volume = area = 0.0
        if pick == 0:
            shape, upper = outline(1 + flag, size), outline(1 + flag, 0.6 * size)
            sections = [(shape, flat(far, 0, h)), (upper, flat(far + s, 0.5 * s, h + 5 * s))]
            found = Loft(*sections)
            p.loft("one", "join", *sections)
            volume, area = found.volume, found.sides + upper.area - shape.area
            box, names = found.box, ["one"]
            seen = []
            for a, b, da, db in found.middles:
                along = go(b, (-1, a))
                seen += [(go(a, (v, along)), cross(go(scaled(da, 1 - v), (v, db)), along), 0.04 * size) for v in (0.2, 0.8)]
        elif pick == 1:
            shape = outline(1 + flag, size)
            path = Path((far, 0, h), UP).line(4 * s)
            path = path.corner(X).line(5 * s) if other else path.bend(2 * size, X).line(2 * s)
            found = Sweep(shape, flat(far, 0, h), path)
            p.sweep("one", "join", shape, flat(far, 0, h), path)
            volume, area = found.volume, found.sides
            box, names = found.box, ["one"]
            seen = [(m.at(q), there.way(out), 0.1 * size) for m, there, _ in found.middles for q, out in shape.middles()]
        elif pick == 2:
            # Each copy goes up to the face that it finds at its own place.
            shape, up = outline(1 + flag, size), 4 * s
            p.extrude("lid", "new", h + up, h + up + s, wide, wide)
            more(wide * wide * s, 2 * wide * (wide + 2 * s))
            boxes.append(((-wide / 2, -wide / 2, h + up), (wide / 2, wide / 2, h + up + s)))
            for i, j in SIDES:
                beside((i * wide / 2, j * wide / 2, h + up + s / 2), (i, j, 0), 0.1 * s)
            p.upto("one", "join", 0, through(far, 0, h + up), shape, flat(far, 0, h))
            volume, area = shape.area * up, shape.around * up - 2 * shape.area
            box, names = ((far, 0, h), (far, 0, h)), ["one"]
            seen = [((far + u, v, h + up / 2), (*out, 0), 0.1 * size) for (u, v), out in shape.middles()]
        else:
            r, y, up, a, b = 2.5 * s, 2 * s, 4 * s, (1.2, 0.5)[flag] * s, (0.5, 1.2)[flag] * s
            p.extrude("boss", "join", h, h + up, 2 * r, x=far, y=y)
            p.uneven("rim", a, [through(far, y, h + up)], [through(far + r, y, h + up)], other=b)
            volume = P * r * r * up - P * a * b * (r - a / 3)
            area = 2 * P * r * (up - b) + P * (2 * r - a) * math.hypot(a, b) + P * (r - a) ** 2 - P * r * r
            box, names = ((far - r, y - r, h), (far + r, y + r, h + up)), ["boss", "rim"]
            seen = []
            for i, j in SIDES:
                for part in (0.2, 0.8):
                    x = r - (1 - part) * a
                    seen.append(((far + i * x, y + j * x, h + up - part * b), (i * b, j * b, a), 0.05 * min(a, b)))
        if dial == 0:
            p.mirror("copy", names, (0, 0, 0), X)
            places = [((1, 0), (0, 1), (0, 0)), ((-1, 0), (0, 1), (0, 0))]
        elif dial == 1:
            p.row("copy", names, ((0, 9 * s, 0), 2), ((-9 * s, 0, 0), 2))
            places = [((1, 0), (0, 1), (i * -9 * s, j * 9 * s)) for i in (0, 1) for j in (0, 1)]
        else:
            p.ring("copy", names, P / 2, 4)
            places = [((c, -k), (k, c), (0, 0)) for c, k in SIDES]
        for one, two, (x, y) in places:

            def there(v, x=0, y=0):
                return one[0] * v[0] + one[1] * v[1] + x, two[0] * v[0] + two[1] * v[1] + y, v[2]

            more(volume, area)
            ends = [there(q, x, y) for q in box]
            boxes.append((tuple(map(min, *ends)), tuple(map(max, *ends))))
            for spot, out, step in seen:
                beside(there(spot, x, y), there(out), step)
    # A cyclic permutation of the axes keeps the order of each pair of bounds.
    low, high = around(boxes)
    out = dict(
        format="lupabench.case/1",
        history=dict(format="lupabench.history/3", id=key, features=p.steps),
        expected=dict(
            volume=p.volume,
            area=p.area,
            bbox=dict(min=p.at(*low), max=p.at(*high)),
            witnesses=p.points,
            clearance=p.clear,
            shells=p.shells,
        ),
        parameters=dict(group=group, family=family, variant=variant, scale=s, pick=pick, flag=flag, dial=dial),
    )
    if wrong and short is not None:
        flat_end = {"type": "extrude", "to": short}
        out["wrong"] = [{k: v for k, v in (f | flat_end).items() if k != "face"} if "face" in f else f for f in p.steps]
    return out
