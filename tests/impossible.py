"""Proves from the numbers of a history alone that nobody can build it.

It shares no code with `tools/refusals.py` and `tools/live.py`. It knows blocks, blocks with
a step, and discs, and such a part with a hole through it, with rounds on its upright edges
or with a chamfer around its upper edge. It says None about everything else and about every
close call. So a request that can be built after all is never called impossible."""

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


# Faces, and what can be asked for with them.


def beyond(x, low, high):
    """How far a number is outside a span."""
    return max(low - x, x - high, 0)


class Face(NamedTuple):
    """`way` is the direction that a flat face looks to, and `away` says how far a point of the
    solid's own axes is from the face. A blend may have taken a part of a flat face away."""

    kind: str
    way: list
    away: object


def flat_faces(body):
    """The ends and the walls of a solid, and the side of a disc."""
    z, found = body.frame["z"], []
    for level, way in ((body.low, [-c for c in z]), (body.high, z)):

        def end(u, v, h, level=level):
            if inside(body, u, v, 0):
                return abs(h - level)
            if not body.corners:
                return math.hypot(h - level, math.dist((u, v), body.centre) - body.radius)
            sides = [Edge([*a, 0], [*b, 0], [], 0, 0) for a, b in body.walls()]
            return math.hypot(h - level, min(side.away([u, v, 0]) for side in sides))

        found.append(Face("flat", way, end))
    for a, b in body.walls() if body.corners else ():
        x, y = (c / math.dist(a, b) for c in minus(b, a))

        def wall(u, v, h, a=a, x=x, y=y, length=math.dist(a, b)):
            along, off = (u - a[0]) * x + (v - a[1]) * y, (u - a[0]) * y - (v - a[1]) * x
            return math.hypot(off, beyond(along, 0, length), beyond(h, body.low, body.high))

        way = [y * p - x * q for p, q in zip(body.frame["x"], body.frame["y"])]
        found.append(Face("flat", way, wall))
    if not body.corners:
        found.append(Face("side", None, around(body, body.centre, body.radius)))
    return found


def around(body, centre, radius):
    """How far a point is from a cylinder that goes all the way through."""

    def away(u, v, h):
        return math.hypot(math.dist((u, v), centre) - radius, beyond(h, body.low, body.high))

    return away


def pierced(body, tool):
    """The faces with a round hole that goes all the way through and stays well inside."""
    if tool.corners or math.dist(body.frame["z"], tool.frame["z"]) > 1e-12 or not body.box:
        return None
    u, v, low = body.local(tool.world(*tool.centre, tool.low))
    low_enough, high_enough = low < body.low - SMALL, low + tool.height > body.high + SMALL
    if not low_enough or not high_enough or not inside(body, u, v, -1.01 * tool.radius):
        return None
    bottom, top, *rest = flat_faces(body)

    def with_mouth(face):
        def away(x, y, h):
            return math.hypot(face.away(x, y, h), max(0, tool.radius - math.dist((x, y), (u, v))))

        return face._replace(away=away)

    bore = Face("hole", None, around(body, (u, v), tool.radius))
    return [with_mouth(bottom), with_mouth(top), *rest, bore]


def blended(body, feature):
    """The faces with the blend, and what the blend is: its size, and the room for it."""
    chosen, found = [], edges(body)
    for selector in feature["edges"]:
        some = named(selector, found, [body])
        if not some or len(some) > 1:
            return None
        chosen += some
    faces = flat_faces(body)
    if feature["type"] == "fillet" and body.box:
        r, z = feature["radius"], body.frame["z"]
        upright = [e for e in found if e.b and math.hypot(*cross(minus(e.b, e.a), z)) < SAME]
        if len(chosen) != 4 or {id(e) for e in chosen} != {id(e) for e in upright}:
            return None
        pairs = [math.dist(a, b) for a, b in body.walls()]
        if 2 * r > 0.999 * min(pairs):
            return None
        for i, a in enumerate(body.corners):
            # Along the two walls that meet here. A block need not be parallel to the axes of its sketch.
            one, two = ([c / math.dist(a, b) for c in minus(b, a)] for b in (body.corners[i - 1], body.corners[(i + 1) % 4]))
            centre = [c + r * (p + q) for c, p, q in zip(a, one, two)]

            def away(u, v, h, centre=centre, one=one, two=two):
                x, y = (-dot(minus((u, v), centre), way) for way in (one, two))
                # Only the quarter that looks at the corner. Its ends are where the walls begin.
                out = abs(math.hypot(x, y) - r) if min(x, y) >= 0 else min(math.dist((x, y), e) for e in ((r, 0), (0, r)))
                return math.hypot(out, beyond(h, body.low, body.high))

            faces.append(Face("round", None, away))
        # Two rounds of one wall share its length.
        return faces, "radius", min(pairs) / 2
    if feature["type"] == "chamfer" and not body.corners:
        c, z = feature["distance"], body.frame["z"]
        if len(chosen) != 1 or math.dist(chosen[0].a, body.world(*body.centre, body.high)) > SAME:
            return None
        if c > 0.999 * min(body.radius, body.height):
            return None
        rim = Edge([body.radius, body.high - c, 0], [body.radius - c, body.high, 0], [], 0, 0)
        cone = Face("cone", None, lambda u, v, h: rim.away([math.dist((u, v), body.centre), h, 0]))
        return [*faces, cone], "distance", min(body.radius, body.height)
    return None


def part(before):
    """The solid that holds a whole part, the faces of the part, and its blend, if any."""
    body = solid(before[0])
    if not body or before[0]["operation"] != "new":
        return None
    if len(before) == 1:
        return body, flat_faces(body), None
    if len(before) != 2:
        return None
    if before[1].get("operation") == "cut" and (tool := solid(before[1])):
        faces = pierced(body, tool)
        return faces and (body, faces, None)
    if "edges" in before[1] and (found := blended(body, before[1])):
        faces, *blend = found
        return body, faces, blend
    return None


def chosen_faces(selectors, body, faces):
    """The faces that are named, or why that cannot be, or None if it is not clear."""
    size, found = extent([body.world(*p, h) for p in body.corners or [body.centre] for h in (body.low, body.high)]), []
    for selector in selectors:
        if selector["type"] != "through":
            return None
        away = [face.away(*body.local(selector["point"])) for face in faces]
        if any(SAME < x < 1e-3 * size for x in away):
            return None
        some = [face for x, face in zip(away, faces) if x <= SAME]
        if not some:
            return "the selector names no face"
        if len(some) > 1:
            return "the selector names more than one face"
        found += some
    return found


def spans(body):
    """The directions that flat faces look to, and how far the part reaches along each."""
    found = [(body.frame["z"], body.height)]
    if body.box:
        # In a block the way along one wall is the way that the next one looks to.
        for a, b in body.walls()[:2]:
            x, y = (c / math.dist(a, b) for c in minus(b, a))
            found.append(([x * p + y * q for p, q in zip(body.frame["x"], body.frame["y"])], math.dist(a, b)))
    return found


def along(one, other):
    """1 or -1 for the same or the opposite direction, and else 0."""
    d = dot(one, other)
    return math.copysign(1, d) if abs(abs(d) - 1) < 1e-12 else 0


def shell_fault(feature, body, faces, chosen):
    if feature["thickness"] <= 0:
        return "N2", "a shell without thickness"
    if len({id(f) for f in chosen}) == len(faces):
        return "N3", "every face is open"
    if len(faces) != (len(body.corners) or 1) + 2 or not (body.box or not body.corners):
        return None
    thick = feature["thickness"]
    for way, size in spans(body):
        closed = 2 - sum(1 for f in chosen if f.way and along(f.way, way))
        if closed * thick > 1.005 * size:
            return "N3", "two walls are thicker than the part"
    if not body.corners and not any(f.kind == "side" for f in chosen) and thick > 1.005 * body.radius:
        return "N3", "the wall is thicker than the radius"
    return None


def draft_fault(feature, body, faces, chosen):
    """Nothing is left of an end when the walls meet before it."""
    normal, z = feature["plane"]["normal"], body.frame["z"]
    if any(f.way and along(f.way, normal) for f in chosen):
        return "N5", "a face is parallel to the plane of the draft"
    sense = along(normal, z)
    if not sense or len(faces) != (len(body.corners) or 1) + 2:
        return None
    level = body.local(feature["plane"]["origin"])[2]
    for end in (body.low, body.high):
        less = math.tan(feature["angle"]) * sense * (end - level)
        if not body.corners:
            if chosen and less > 1.005 * body.radius:
                return "N3", "the side meets itself before the end"
            continue
        for way, size in spans(body)[1:] if body.box else ():
            leaning = len({id(f) for f in chosen if f.way and along(f.way, way)})
            if leaning * less > 1.005 * size:
                return "N3", "two walls meet before the end"
    return None


def face_fault(feature, before):
    """What is wrong with a shell, a draft or an edit by faces."""
    kind = feature["type"]
    selectors = feature["open" if kind == "shell" else "faces"]
    size = feature.get("radius", feature.get("distance"))
    if size is not None and size <= 0:
        return "N2", "a new size of zero or below"
    if not selectors and kind != "shell":
        return "N5", "no face is named"
    found = part(before)
    if not found:
        return None
    body, faces, blend = found
    chosen = chosen_faces(selectors, body, faces)
    if chosen is None:
        return None
    if isinstance(chosen, str):
        return "N5", chosen
    if kind == "shell":
        return shell_fault(feature, body, faces, chosen)
    if kind == "draft":
        return draft_fault(feature, body, faces, chosen)
    wanted = dict(resize_hole=("hole", "side"), resize_fillet=("round",), resize_chamfer=("cone",)).get(kind)
    if wanted:
        if any(f.kind not in wanted for f in chosen):
            return "N5", "a face is not what is asked for"
        # All rounds get the new size together, so each has half of the shorter wall.
        every = len({id(f) for f in chosen}) == sum(f.kind in wanted for f in faces)
        if blend and every and size > 1.005 * blend[1]:
            return "N3", "a blend wider than its room"
        return None
    if kind == "move_faces" and len(chosen) == 1 and chosen[0].way:
        by, way = feature["by"], chosen[0].way
        if math.hypot(*cross(by, way)) > ROUNDED:
            return None
        for other, reach in spans(body):
            # What was cut off or blended lies inside the solid, so the face has passed all of it.
            if along(way, other) and -dot(by, way) >= reach - ROUNDED:
                return "N4", "the face goes right through the part"
    return None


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
        elif "open" in f or "faces" in f:
            fault = face_fault(f, features[:i])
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
