"""Is a point inside a part? Worked out from the steps of its recipe, with no kernel.

A body is a function that says how far a point is inside (above zero) or outside (below zero). It never
says more than the real distance to the surface, and about zero means that it cannot tell. Joining,
cutting and intersecting keep this true. `tools/steps.py` reads the steps, `tools/blends.py` adds
fillets and chamfers, `tools/shells.py` shells, and `tools/recipe.py` asks."""

from fractions import Fraction
import math

from steps import PI, root, sine

TURN = math.tau
# From this many pieces on, a tree of boxes finds those that count.
MANY = 12
# A point outside of a box by less than this share of its size is close to it.
BESIDE = 1e-3


# Vectors.


def dot(a, b):
    return a[0] * b[0] + a[1] * b[1] + a[2] * b[2]


def cross(a, b):
    return a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]


def minus(a, b):
    return a[0] - b[0], a[1] - b[1], a[2] - b[2]


def at(origin, *moves):
    """A point, and how far to go from it in some directions."""
    x, y, z = origin
    for far, way in moves:
        x, y, z = x + far * way[0], y + far * way[1], z + far * way[2]
    return x, y, z


def from_axis(gap, way):
    """How far something is from an axis, and how far along it. The difference of two squares would lose half of the digits far along it."""
    h = dot(gap, way)
    x, y, z = gap[0] - h * way[0], gap[1] - h * way[1], gap[2] - h * way[2]
    return math.sqrt(x * x + y * y + z * z), h


def unit(a):
    size = math.sqrt(dot(a, a))
    return a[0] / size, a[1] / size, a[2] / size


# Outlines in a plane.


def turned(u, v, w, way):
    """Going round from u in this way, does w come before v, or at the same time?"""
    if way < 0:
        u, v = v, u
    if u[0] * v[1] - u[1] * v[0] > 0:
        return u[0] * w[1] - u[1] * w[0] >= 0 and w[0] * v[1] - w[1] * v[0] >= 0
    return not (v[0] * w[1] - v[1] * w[0] > 0 and w[0] * u[1] - w[1] * u[0] > 0)


def loop(parts, x, y, skip=()):
    """How far a point is inside an outline. The parts in `skip` count for the inside, but are no wall.

    Going once around, the view from inside turns by a whole turn, and from outside by none."""
    seen, near = 0.0, math.inf
    for part in parts:
        if part[0] == "circle":
            (cx, cy), r = part[1:3]
            far = math.hypot(x - cx, y - cy)
            near = min(near, abs(far - r))
            seen += TURN if far < r else 0
            continue
        (ax, ay), (bx, by) = part[1], part[2]
        ax, ay, bx, by = ax - x, ay - y, bx - x, by - y
        turn = math.atan2(ax * by - ay * bx, ax * bx + ay * by)
        if part[0] == "line":
            # From far away both ends can be the same but for rounding.
            wx, wy = part[2][0] - part[1][0], part[2][1] - part[1][1]
            t = -(ax * wx + ay * wy) / (wx * wx + wy * wy)
            t = min(max(t, 0.0), 1.0)
            far = math.hypot(ax + t * wx, ay + t * wy)
        else:
            (cx, cy), way = part[3:5]
            cx, cy = cx - x, cy - y
            r, middle = math.hypot(ax - cx, ay - cy), math.hypot(cx, cy)
            # From inside its circle, the view turns the way the arc does, also between the arc and its chord, or on it.
            if middle < r and turn * way < 0:
                turn += way * TURN
            if turned((ax - cx, ay - cy), (bx - cx, by - cy), (-cx, -cy), way):
                far = abs(middle - r)
            else:
                far = min(math.hypot(ax, ay), math.hypot(bx, by))
        seen += turn
        if part not in skip:
            near = min(near, far)
    return near if abs(seen) > math.pi else -near


def region(sketch, x, y):
    """How far a point is inside the outer outline and outside of the holes."""
    outer, holes, skip = sketch
    far = loop(outer, x, y, skip)
    for hole in holes:
        far = min(far, -loop(hole, x, y, skip))
    return far


def ends(part):
    """Points whose box holds the part."""
    if part[0] == "line":
        return [part[1], part[2]]
    center = part[1] if part[0] == "circle" else part[3]
    r = part[2] if part[0] == "circle" else math.dist(part[1], center)
    return [(center[0] + i * r, center[1] + j * r) for i in (-1, 1) for j in (-1, 1)]


# Boxes.


def box(points):
    return tuple(map(min, zip(*points))), tuple(map(max, zip(*points)))


def around(*boxes):
    return box([corner for one in boxes for corner in one])


def meet(a, b):
    """Do two boxes have a point in common?"""
    return all(max(p, q) <= min(r, s) for p, q, r, s in zip(a[0], b[0], a[1], b[1]))


def grown(limits, r):
    return tuple(c - r for c in limits[0]), tuple(c + r for c in limits[1])


def outside(limits, p):
    """How far a point is from a box, and 0 inside."""
    (a, b, c), (d, e, f) = limits
    x, y, z = p
    return math.hypot(max(a - x, 0.0, x - d), max(b - y, 0.0, y - e), max(c - z, 0.0, z - f))


# What one sketch makes.


class Extrusion:
    whole = False
    # Surfaces that cut off its ends, each with 1 if it stays in front of them, and -1 if behind.
    walls = ()

    def __init__(self, sketch, low, high):
        self.origin, self.x, self.y = sketch["origin"], sketch["x"], sketch["y"]
        self.z = cross(self.x, self.y)
        self.low, self.high = low, high
        self.sketch = sketch["outer"], sketch["holes"], ()
        self.box = box([self.place(q, h) for part in sketch["outer"] for q in ends(part) for h in (low, high)])

    def place(self, q, h):
        return at(self.origin, (q[0], self.x), (q[1], self.y), (h, self.z))

    def width(self, q):
        """How far a point of the sketch moves for each unit of the sweep."""
        return 1

    def value(self, p):
        far = minus(p, self.origin)
        h = dot(far, self.z)
        inside = min(h - self.low, self.high - h, region(self.sketch, dot(far, self.x), dot(far, self.y)))
        return min(inside, *(side * wall.far(p) for wall, side in self.walls)) if self.walls else inside


def whole(start, end):
    """Can these be the ends of a whole turn? No float is 2π, so each may be what is closest to the real one."""
    most, least = ((Fraction(a) + Fraction(math.nextafter(a, way))) / 2 for a, way in ((end, math.inf), (start, -math.inf)))
    return most - least >= 2 * PI


class Revolution:
    """Turned about an axis. In the sketch, x is now the distance from the axis, and y goes along it."""

    def __init__(self, sketch, axis, start, end):
        self.origin, self.along = axis["origin"], axis["direction"]
        self.low, self.high = start, end
        self.whole = whole(start, end)
        out = unit(cross(self.along, cross(sketch["x"], sketch["y"])))

        def seen(way):
            home = minus(sketch["origin"], self.origin)
            rows = [(dot(home, w), dot(sketch["x"], w), dot(sketch["y"], w)) for w in (way, self.along)]
            return lambda q: tuple(a + b * q[0] + c * q[1] for a, b, c in rows)

        # The sketch is on one side of the axis, and this side is at angle 0.
        spots = [q for part in sketch["outer"] for q in (part[1], somewhere(part, 0.5)[0])]
        if max((seen(out)(q)[0] for q in spots), key=abs) < 0:
            out = tuple(-c for c in out)
        self.out, self.side = out, cross(self.along, out)
        to = seen(out)
        mirrored = dot(cross(self.out, self.along), cross(sketch["x"], sketch["y"])) < 0

        def move(part):
            if part[0] == "line":
                return "line", to(part[1]), to(part[2])
            if part[0] == "circle":
                return "circle", to(part[1]), part[2]
            return "arc", to(part[1]), to(part[2]), to(part[3]), -part[4] if mirrored else part[4]

        outer, holes = [move(p) for p in sketch["outer"]], [[move(p) for p in hole] for hole in sketch["holes"]]
        size = max(abs(c) for q in [self.origin, sketch["origin"], *(q for p in outer for q in ends(p))] for c in q)
        # What lies on the axis, but for rounding, is no wall. On the axis itself nothing is certain then.
        self.least = 1e-14 * size
        skip = tuple(p for p in outer if p[0] == "line" and max(abs(p[1][0]), abs(p[2][0])) < self.least / 5)
        self.sketch = outer, holes, skip
        reach = max(q[0] for part in outer for q in ends(part))
        heights = [q[1] for part in outer for q in ends(part)]
        wide = [reach * math.sqrt(max(0.0, 1 - c * c)) for c in self.along]
        middles = [at(self.origin, (h, self.along)) for h in (min(heights), max(heights))]
        self.box = box([tuple(m + s * w for m, w in zip(q, wide)) for q in middles for s in (-1, 1)])

    def place(self, q, angle):
        c, s = math.cos(angle), math.sin(angle)
        return at(self.origin, (q[0] * c, self.out), (q[0] * s, self.side), (q[1], self.along))

    def width(self, q):
        return q[0]

    def value(self, p):
        far = minus(p, self.origin)
        x, y = dot(far, self.out), dot(far, self.side)
        out = math.hypot(x, y)
        if out < self.least and self.sketch[2]:
            return 0.0
        inside = region(self.sketch, out, dot(far, self.along))
        if self.whole:
            return inside
        angle, span = (math.atan2(y, x) - self.low) % TURN, self.high - self.low
        wall = math.inf
        for gap in (angle, abs(angle - span)):
            gap = min(gap, TURN - gap)
            wall = min(wall, out * math.sin(gap) if gap < math.pi / 2 else out)
        return min(inside, wall if angle <= span else -wall)


# Copies.


class Motion:
    """A shift, a turn, a mirror, or several in a row. Its numbers are fractions of 200 bits, and are rounded once, so many in
    a row are no worse than one."""

    ONE = 1 << 200

    def __init__(self, rows, shift):
        self.rows, self.shift = rows, shift
        self.r = [[n / self.ONE for n in row] for row in rows]
        self.t = tuple(n / self.ONE for n in shift)
        self.q = [*zip(*self.r)]

    @classmethod
    def of(cls, rows, shift):
        return cls([[round(n * cls.ONE) for n in row] for row in rows], [round(n * cls.ONE) for n in shift])

    @classmethod
    def shifted(cls, step):
        return cls.of([[int(i == j) for j in range(3)] for i in range(3)], step)

    @classmethod
    def about(cls, origin, rows):
        """What leaves this point where it is."""
        o = [Fraction(c) for c in origin]
        return cls.of(rows, [c - sum(n * k for n, k in zip(row, o)) for c, row in zip(o, rows)])

    @classmethod
    def turned(cls, axis, angle):
        """Right-handed about the direction of an axis, by a fraction in radians."""
        x, y, z = d = [Fraction(c) for c in axis["direction"]]
        whole = x * x + y * y + z * z
        s, c = (sine(angle * 180 / PI + quarter) for quarter in (0, 90))
        s, hand = s / root(whole), ((0, -z, y), (z, 0, -x), (-y, x, 0))
        rows = [[(i == j) * c + (1 - c) * d[i] * d[j] / whole + s * hand[i][j] for j in range(3)] for i in range(3)]
        return cls.about(axis["origin"], rows)

    @classmethod
    def mirrored(cls, plane):
        n = [Fraction(c) for c in plane["normal"]]
        whole = sum(c * c for c in n)
        return cls.about(plane["origin"], [[(i == j) - 2 * n[i] * n[j] / whole for j in range(3)] for i in range(3)])

    def then(self, other):
        """This one first, and then the other."""
        half = self.ONE >> 1

        def total(row, column):
            return (sum(a * b for a, b in zip(row, column)) + half) // self.ONE

        columns = [*zip(*self.rows)]
        rows = [[total(row, column) for column in columns] for row in other.rows]
        return Motion(rows, [total(row, self.shift) + s for row, s in zip(other.rows, other.shift)])

    def inverse(self):
        half, columns = self.ONE >> 1, [*zip(*self.rows)]
        return Motion(columns, [-((sum(a * b for a, b in zip(row, self.shift)) + half) // self.ONE) for row in columns])

    def way(self, d):
        a, b, c = self.r
        return dot(a, d), dot(b, d), dot(c, d)

    def point(self, p):
        (a, b, c), (x, y, z) = self.r, self.t
        return dot(a, p) + x, dot(b, p) + y, dot(c, p) + z

    def back_way(self, d):
        a, b, c = self.q
        return dot(a, d), dot(b, d), dot(c, d)

    def back(self, p):
        x, y, z = self.t
        return self.back_way((p[0] - x, p[1] - y, p[2] - z))

    def box(self, limits):
        return box([self.point((x, y, z)) for x in (limits[0][0], limits[1][0]) for y in (limits[0][1], limits[1][1])
                    for z in (limits[0][2], limits[1][2])])


def span(piece):
    """The space of a piece. If nobody can tell where it ends, its box has room for every end, and this is what it takes in the part."""
    return getattr(piece, "span", piece.box)


class Moved:
    """A copy of a piece."""

    def __init__(self, base, motion):
        self.base, self.motion = base, motion
        self.box, self.span = motion.box(base.box), motion.box(span(base))

    def value(self, p):
        return self.base.value(self.motion.back(p))


class Whole:
    """All of a body as one piece, for copies of it."""

    def __init__(self, body):
        self.body, self.box, self.span, self.value = body, body.box(), body.span, body.value


class Tree:
    """Finds the boxes near a point."""

    def __init__(self, boxes):
        self.boxes = boxes
        self.root = self.split(list(range(len(boxes))))

    def split(self, places):
        limits = around(*(self.boxes[k] for k in places))
        if len(places) <= 3:
            return limits, places, None, None
        i = max(range(3), key=lambda i: limits[1][i] - limits[0][i])
        places.sort(key=lambda k: self.boxes[k][0][i] + self.boxes[k][1][i])
        half = len(places) // 2
        return limits, None, self.split(places[:half]), self.split(places[half:])

    def near(self, p, r):
        """Those within a distance, in their order."""
        out, todo = [], [self.root]
        while todo:
            limits, places, one, two = todo.pop()
            if outside(limits, p) > r:
                continue
            if places is None:
                todo += (one, two)
            else:
                out += [k for k in places if outside(self.boxes[k], p) <= r]
        out.sort()
        return out

    def furthest(self, pieces, p):
        best, todo = -math.inf, [(outside(self.root[0], p), self.root)]
        while todo:
            gap, (_, places, one, two) = todo.pop()
            if -gap < best:
                continue
            if places is not None:
                for k in places:
                    if -outside(self.boxes[k], p) >= best:
                        best = max(best, within(pieces[k], self.boxes[k], p))
                continue
            # The nearer one is looked at first.
            todo += sorted(((outside(node[0], p), node) for node in (one, two)), key=lambda n: -n[0])
        return best


class Pieces(list):
    """Pieces that all do the same. If there are many, a tree finds the ones that count."""

    tree, zones = None, ()

    def furthest(self, p):
        if self.tree is None:
            self.tree = Tree([piece.box for piece in self])
        return self.tree.furthest(self, p)


# What a step makes.


def pieces(step):
    """What a step adds or takes away, one piece for each sketch."""
    if step["type"] == "extrude":
        return Pieces(Extrusion(s, step["from"], step["to"]) for s in step["sketches"])
    if step["type"] in ("sweep", "loft"):
        # They build on this file.
        from profiles import Loft, Sweep
        made = Pieces([Loft(step["sections"])] if step["type"] == "loft" else [Sweep(s, step["path"]) for s in step["sketches"]])
        made.zones = [zone for piece in made for zone in piece.zones]
        return made
    return Pieces(Revolution(s, step["axis"], step["from"], step["to"]) for s in step["sketches"])


def motions(step):
    """How the copies of a pattern or a mirror are moved, in their order."""
    if step["type"] == "mirror":
        return [Motion.mirrored(step["plane"])]
    if step["type"] == "circular_pattern":
        angle = Fraction(step["angle"])
        return [Motion.turned(step["axis"], k * angle) for k in range(1, step["count"])]
    ways = [(way["count"], [Fraction(c) for c in way["step"]]) for way in step["along"]]
    first, second = ways if len(ways) == 2 else (*ways, (1, [0, 0, 0]))
    return [
        Motion.shifted([i * a + j * b for a, b in zip(first[1], second[1])])
        for j in range(second[0]) for i in range(first[0]) if i or j
    ]


def beside(piece, draw, steps):
    """Points on both sides of every face of a piece, this far from it. `draw` picks the places."""
    if isinstance(piece, Moved):
        yield from map(piece.motion.point, beside(piece.base, draw, steps))
        return
    if isinstance(piece, Whole):
        for one in piece.body.pieces():
            yield from beside(one, draw, steps)
        return
    if hasattr(piece, "beside"):
        yield from piece.beside(draw, steps)
        return
    outer, holes, skip = piece.sketch
    for part in (part for one in (outer, *holes) for part in one if part not in skip):
        for step in steps:
            q, normal = somewhere(part, draw.random())
            t = draw.uniform(piece.low, piece.high)
            for way in (step, -step):
                yield piece.place((q[0] + way * normal[0], q[1] + way * normal[1]), t)
    if piece.whole:
        return
    spots = [q for part in outer for q in ends(part)]
    (a, b), (c, d) = [min(q) for q in zip(*spots)], [max(q) for q in zip(*spots)]
    for step in steps:
        tries = ((draw.uniform(a, c), draw.uniform(b, d)) for _ in range(50))
        q = next((q for q in tries if region(piece.sketch, *q) > step), None)
        for end in (piece.low, piece.high) if q else ():
            for way in (step, -step):
                yield piece.place(q, end + way / piece.width(q))


def somewhere(part, share):
    """A point on a part of an outline, and the direction across it."""
    if part[0] == "line":
        (ax, ay), (bx, by) = part[1], part[2]
        size = math.dist(part[1], part[2])
        return (ax + share * (bx - ax), ay + share * (by - ay)), ((by - ay) / size, (ax - bx) / size)
    if part[0] == "circle":
        (x, y), r = part[1], part[2]
        angle = share * TURN
    else:
        a, b, (x, y), way = part[1:5]
        r, start = math.dist(a, (x, y)), math.atan2(a[1] - y, a[0] - x)
        angle = start + way * share * ((way * (math.atan2(b[1] - y, b[0] - x) - start)) % TURN)
    c, s = math.cos(angle), math.sin(angle)
    return (x + r * c, y + r * s), (c, s)


def highest(piece, way):
    """How far a piece goes in a direction. If it is cut off, at most."""
    if isinstance(piece, Moved):
        return highest(piece.base, piece.motion.back_way(way)) + dot(way, piece.motion.t)
    if isinstance(piece, Whole):
        return max(highest(one, way) for one in piece.body.built())
    if hasattr(piece, "highest"):
        return piece.highest(way)
    if isinstance(piece, Extrusion):
        x, y = dot(way, piece.x), dot(way, piece.y)
        start = dot(way, piece.origin) + max(h * dot(way, piece.z) for h in (piece.low, piece.high))
    else:
        # Of all the ways out from the axis, the one that goes farthest.
        y, start, ways = dot(way, piece.along), dot(way, piece.origin), (dot(way, piece.out), dot(way, piece.side))
        x = max(ways[0] * math.cos(t) + ways[1] * math.sin(t) for t in (piece.low, piece.high))
        if piece.whole or (math.atan2(ways[1], ways[0]) - piece.low) % TURN <= piece.high - piece.low:
            x = math.hypot(*ways)
    size, best = math.hypot(x, y), -math.inf
    for part in piece.sketch[0]:
        spots = list(part[1:3]) if part[0] != "circle" else []
        if part[0] != "line" and size > 1e-12:
            center = part[1] if part[0] == "circle" else part[3]
            r = part[2] if part[0] == "circle" else math.dist(part[1], center)
            w = x / size, y / size
            if part[0] == "circle" or turned(*((q[0] - center[0], q[1] - center[1]) for q in part[1:3]), w, part[4]):
                spots.append((center[0] + r * w[0], center[1] + r * w[1]))
        elif part[0] == "circle":
            spots.append(part[1])
        best = max(best, *(q[0] * x + q[1] * y for q in spots))
    return start + best


def furthest(pieces, p):
    """How far a point is inside one of the pieces. A box is enough to be far from one."""
    if len(pieces) >= MANY and isinstance(pieces, Pieces):
        return pieces.furthest(p)
    best = -math.inf
    for piece in pieces:
        best = max(best, within(piece, piece.box, p))
    return best


def within(piece, limits, p):
    """How far a point is inside a piece. Close to its box the piece itself knows better how far that is."""
    far = outside(limits, p)
    if far > BESIDE * (limits[1][0] - limits[0][0] + limits[1][1] - limits[0][1] + limits[1][2] - limits[0][2]):
        return -far
    return min(-far, piece.value(p)) if far > 0 else piece.value(p)
