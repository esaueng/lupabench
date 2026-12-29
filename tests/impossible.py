"""Proves from the numbers of a history alone that nobody can build it.

It shares no code with `tools/refusals.py`. It knows blocks, blocks with a step, and
discs, and says None about everything else and about every close call. So a request that
can be built after all is never called impossible."""

import itertools
import math
from typing import NamedTuple

# What the protocol calls the same place, in millimetres.
SAME = 1e-6
# More than what is lost when numbers up to LARGE are rounded. No kernel sees it either.
ROUNDED = 1e-9
# Sizes that every kernel can handle. Smaller and larger ones are left alone.
SMALL, LARGE = 1e-3, 1e5


def dot(a, b):
    return sum(p * q for p, q in zip(a, b, strict=True))


def minus(a, b):
    return [p - q for p, q in zip(a, b, strict=True)]


def cross(a, b):
    return [a[i - 2] * b[i - 1] - a[i - 1] * b[i - 2] for i in range(3)]


def extent(points):
    return max(math.dist(points[0], p) for p in points)


# Outlines. A side is (start, end, arc), where an arc is (centre, radius, first angle,
# sweep) or None.


def sides(loop):
    """The sides of an outline, or None if it is a circle or not understood."""
    found = []
    for s in loop["segments"]:
        a, b, arc = s.get("start"), s.get("end"), None
        if s["type"] == "arc":
            c, r = s["center"], s["radius"]
            if r < SMALL or any(abs(math.dist(c, p) - r) > ROUNDED for p in (a, b)):
                return None
            first, last = (math.atan2(p[1] - c[1], p[0] - c[0]) for p in (a, b))
            turn = (last - first) % math.tau
            arc = (c, r, first, turn if s["ccw"] else turn - math.tau)
        elif s["type"] != "line":
            return None
        found.append((a, b, arc))
    return found


def well_inside(share):
    return 1e-3 < share < 1 - 1e-3


def crosses(one, other):
    """Whether two sides cross well inside both, and not at a small angle."""
    if one[2]:
        one, other = other, one
    (a, b, bent), (c, d, arc) = one, other
    if bent or math.dist(a, b) < SMALL or math.dist(c, d) < SMALL:
        return False
    u, w = minus(b, a), minus(c, a)
    length = math.hypot(*u)
    if not arc:
        v = minus(d, c)
        det = u[0] * v[1] - u[1] * v[0]
        if abs(det) <= 1e-3 * length * math.hypot(*v):
            return False
        shares = (w[0] * v[1] - w[1] * v[0], w[0] * u[1] - w[1] * u[0])
        return all(well_inside(x / det) for x in shares)
    centre, r, first, sweep = arc
    w = minus(centre, a)
    off = abs(u[0] * w[1] - u[1] * w[0]) / length
    if off > (1 - 1e-3) * r:
        return False
    foot, half = dot(u, w) / length, math.sqrt(r * r - off * off)
    for along in (foot - half, foot + half):
        share = along / length
        x, y = (p + share * q - z for p, q, z in zip(a, u, centre))
        turn = (math.atan2(y, x) - first) * math.copysign(1, sweep) % math.tau
        if well_inside(share) and well_inside(turn / abs(sweep)):
            return True
    return False


def outline_fault(loop):
    """What is wrong with an outline: its request and why."""
    segments = loop["segments"]
    if len(segments) == 1 and segments[0]["type"] == "circle":
        return ("N2", "a circle without size") if segments[0]["radius"] <= 0 else None
    found = sides(loop)
    if not found:
        return None
    size = extent([p for a, b, _ in found for p in (a, b)])
    ends = zip(found, found[1:] + found[:1])
    gaps = [math.dist(a[1], b[0]) for a, b in ends]
    if size < SMALL:
        return None
    if max(gaps) > max(1e-3 * size, 100 * SAME):
        return "N1", "an open outline"
    if max(gaps) > 0:
        return None
    if not any(arc for _, _, arc in found):
        a = found[0][0]
        far = max((b for b, _, _ in found), key=lambda p: math.dist(a, p))
        u = minus(far, a)
        if not any(u[0] * (p[1] - a[1]) - u[1] * (p[0] - a[0]) for p, _, _ in found):
            return "N2", "an outline without area"
    if any(crosses(*pair) for pair in itertools.combinations(found, 2)):
        return "N1", "an outline that crosses itself"
    return None


# Solids and their edges, in the world.


class Solid(NamedTuple):
    """A block, a block with a step, or a disc. The first two have corners, and the last
    a centre and a radius."""

    frame: dict
    low: float
    high: float
    corners: list
    centre: list
    radius: float

    def world(self, u, v, h):
        f = self.frame
        axes = zip(f["origin"], f["x"], f["y"], f["z"])
        return [o + u * x + v * y + h * z for o, x, y, z in axes]

    def local(self, point):
        away = minus(point, self.frame["origin"])
        return [dot(away, self.frame[k]) for k in "xyz"]

    @property
    def height(self):
        return self.high - self.low

    @property
    def box(self):
        return len(self.corners) == 4

    def walls(self):
        return list(zip(self.corners, self.corners[1:] + self.corners[:1]))


class Edge(NamedTuple):
    """A line from a to b, or a circle around a with an axis and a radius. The narrower
    face beside it is at most `room` wide."""

    a: list
    b: list
    axis: list
    radius: float
    room: float

    def middle(self):
        return [(p + q) / 2 for p, q in zip(self.a, self.b)] if self.b else self.a

    def away(self, point):
        way = minus(point, self.a)
        if self.b:
            along = minus(self.b, self.a)
            share = min(1, max(0, dot(way, along) / dot(along, along)))
            return math.dist(way, [share * x for x in along])
        up = dot(way, self.axis)
        out = math.hypot(*minus(way, [up * x for x in self.axis]))
        return math.hypot(up, out - self.radius)


def solid(feature):
    """A feature as a solid, or None if it is anything but one of the three."""
    keys = {"type", "name", "operation", "from", "to", "profiles"}
    if feature["type"] != "extrude" or set(feature) != keys:
        return None
    if len(feature["profiles"]) != 1 or feature["to"] - feature["from"] < SMALL:
        return None
    ((frame, profile),) = ((p["frame"], p["profile"]) for p in feature["profiles"])
    x, y, z = (frame[k] for k in "xyz")
    square = max(abs(dot(a, b) - (a is b)) for a in (x, y, z) for b in (x, y, z))
    if square > 1e-12 or math.dist(cross(x, y), z) > 1e-12 or profile["holes"]:
        return None
    if outline_fault(profile["outer"]):
        return None
    span, first = (feature["from"], feature["to"]), profile["outer"]["segments"][0]
    if first["type"] == "circle":
        if first["radius"] < SMALL:
            return None
        return Solid(frame, *span, [], first["center"], first["radius"])
    found = sides(profile["outer"])
    if not found or len(found) not in (4, 6) or any(arc for _, _, arc in found):
        return None
    if min(math.dist(a, b) for a, b, _ in found) < SMALL:
        return None
    turns = []
    for (a, b, _), (c, d, _) in zip(found[-1:] + found[:-1], found):
        if b != c:
            return None
        u, v = minus(b, a), minus(d, c)
        turns.append((u[0] * v[1] - u[1] * v[0]) / math.dist(a, b) / math.dist(c, d))
    # Square corners only, to the left all around but for the inner one of a step.
    if min(map(abs, turns)) < 1 - 1e-12 or sum(t < 0 for t in turns) != len(found) // 6:
        return None
    return Solid(frame, *span, [a for a, _, _ in found], [], 0)


def edges(body):
    """The sharp edges of a solid."""
    z = body.frame["z"]
    if not body.corners:
        room = min(body.radius, body.height)
        ends = [body.world(*body.centre, h) for h in (body.low, body.high)]
        return [Edge(end, [], z, body.radius, room) for end in ends]
    walls, found = body.walls(), []
    for i, (a, b) in enumerate(walls):
        # Along the top and the bottom. What is known for sure is the wall below.
        room = min(body.height, math.dist(*walls[i - 1])) if body.box else body.height
        for h in (body.low, body.high):
            found.append(Edge(body.world(*a, h), body.world(*b, h), [], 0, room))
        # Up the corner where this wall starts.
        room = min(math.dist(a, b), math.dist(*walls[i - 1]))
        ends = [body.world(*a, h) for h in (body.low, body.high)]
        found.append(Edge(*ends, [], 0, room))
    return found


def standing(plate, boss):
    """The edges of a disc that stands on a plate, or None if it does not."""
    if boss.corners or not plate.box:
        return None
    if math.dist(plate.frame["z"], boss.frame["z"]) > 1e-12:
        return None
    u, v, h = plate.local(boss.world(*boss.centre, boss.low))
    if abs(h - plate.high) > ROUNDED or not inside(plate, u, v, -1.001 * boss.radius):
        return None
    foot, top = edges(boss)
    # Its own wall is beside the foot, and the plate, which has more room than that.
    return [*edges(plate), foot._replace(room=boss.height), top]


def inside(body, u, v, slack):
    """Whether a place is in a block or a disc, or at most `slack` beside it."""
    if not body.corners:
        return math.dist((u, v), body.centre) <= body.radius + slack
    for a, b in body.walls():
        x, y = minus(b, a)
        if (x * (v - a[1]) - y * (u - a[0])) / math.hypot(x, y) < -slack:
            return False
    return True


# Which edges a selector names.


def farthest(found, direction):
    """Everything whose place lies farthest along a direction, from (place, thing)."""
    along = [dot(place, direction) for place, _ in found]
    behind = [max(along) - x for x in along]
    if any(SAME < x < 100 * SAME for x in behind):
        return None
    return [thing for x, (_, thing) in zip(behind, found) if x <= SAME]


def named(selector, found, bodies):
    """The edges that a selector names, or None if that is not clear."""
    kind, size = selector["type"], extent([e.middle() for e in found])
    if kind == "through":
        away = [e.away(selector["point"]) for e in found]
        if any(SAME < x < 1e-3 * size for x in away):
            return None
        return [e for x, e in zip(away, found) if x <= SAME]
    if kind == "nearest":
        away = [math.dist(e.middle(), selector["point"]) for e in found]
        if any(SAME < x - min(away) < 1e-3 * size for x in away):
            return None
        return [e for x, e in zip(away, found) if x - min(away) <= SAME]
    direction = selector.get("direction")
    if not direction or abs(math.hypot(*direction) - 1) > 1e-12:
        return None
    if kind == "parallel":
        ways = [(minus(e.b, e.a), e) for e in found if e.b]
        off = [math.hypot(*cross(w, direction)) / math.hypot(*w) for w, _ in ways]
        if any(1e-6 < x < 1e-2 for x in off):
            return None
        return [e for x, (_, e) in zip(off, ways) if x <= 1e-6]
    if kind == "extreme":
        return farthest([(e.middle(), e) for e in found], direction)
    if kind == "face" and len(bodies) == 1 and not bodies[0].corners:
        # A disc has its two ends, and its side with the edges of both.
        low, high = found
        middle = [(p + q) / 2 for p, q in zip(low.a, high.a)]
        faces = [(low.a, [low]), (high.a, [high]), (middle, found)]
        best = farthest(faces, direction)
        return best and [e for e in found if any(e in face for face in best)]
    return None


def blend_fault(feature, before):
    size = feature["radius" if feature["type"] == "fillet" else "distance"]
    if size <= 0:
        return "N2", "a blend without size"
    if not feature["edges"]:
        return "N5", "no edge is named"
    bodies = [solid(f) for f in before]
    if None in bodies or before[0]["operation"] != "new" or len(feature["edges"]) != 1:
        return None
    if len(bodies) == 1:
        found = edges(bodies[0])
    elif len(bodies) == 2 and before[1]["operation"] == "join":
        found = standing(*bodies)
    else:
        found = None
    if not found:
        return None
    (selector,) = feature["edges"]
    chosen = named(selector, found, bodies)
    if chosen is None:
        return None
    if not chosen:
        return "N5", "the selector names no edge"
    if len(chosen) > 1 and selector["type"] in ("through", "nearest"):
        return "N5", "the selector names more than one edge"
    if any(size > 1.005 * e.room for e in chosen):
        return "N3", "a blend wider than a face beside it"
    return None


def nothing_left(feature, before):
    """Whether a cut or an intersection certainly leaves nothing."""
    bodies = [solid(f) for f in (*before, feature)]
    if None in bodies or len(bodies) != 2 or before[0]["operation"] != "new":
        return False
    base, tool = bodies
    if feature["operation"] == "cut":
        # A convex tool that holds every corner holds the whole part.
        if not base.corners or tool.corners and not tool.box:
            return False
        places = [base.world(*p, h) for p in base.corners for h in (base.low, base.high)]
        return all(
            tool.low - ROUNDED <= h <= tool.high + ROUNDED and inside(tool, u, v, ROUNDED)
            for u, v, h in map(tool.local, places)
        )
    if feature["operation"] != "intersect" or base.corners or tool.corners:
        return False
    if math.dist(base.frame["z"], tool.frame["z"]) > 1e-12:
        return False
    u, v, low = tool.local(base.world(*base.centre, base.low))
    shared = min(low + base.height, tool.high) - max(low, tool.low)
    apart = math.dist((u, v), tool.centre) - base.radius - tool.radius
    return shared <= ROUNDED or apart >= -ROUNDED


def largest(value):
    """The largest number anywhere in a document."""
    if isinstance(value, dict):
        value = list(value.values())
    if isinstance(value, list):
        return max(map(largest, value), default=0)
    return abs(value) if isinstance(value, (int, float)) else 0


def impossible(history):
    """The first feature that nobody can make, as (its place, the request, why)."""
    features = history["features"]
    if not largest(features) <= LARGE:
        return None
    for i, f in enumerate(features):
        if f["type"] in ("fillet", "chamfer"):
            fault = blend_fault(f, features[:i])
        else:
            loops = [p["profile"]["outer"] for p in f["profiles"]]
            fault = next(filter(None, map(outline_fault, loops)), None)
            if not fault and f["from"] == f["to"]:
                fault = "N2", "no height, or no turn"
            # A later feature could still add something.
            if not fault and f is features[-1] and nothing_left(f, features[:i]):
                fault = "N7", "nothing is left"
        if fault:
            return i, *fault
    return None
