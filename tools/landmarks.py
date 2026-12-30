"""Landmarks for `tools/recipe.py`: points that any right part must have inside, or outside.

They come in pairs, on both sides of the surface, at places that follow from the meaning of a step. A loft and a sweep are worked out here
point by point, and not from the distances in `tools/profiles.py`. The whole part then says which places a later step has taken away.
See docs/recipe-checker.md."""

import itertools
import math
import random

import profiles
import shells
import solid
from solid import TURN, at, cross, dot, minus, unit

# How far the points are from the surface, as a share of the diagonal of the part. Where there is no room for that, it is halved so often.
AWAY, HALVES = 5e-4, 4
# A place this many times as far from an edge as its points are from the surface is clear of that edge. Where the side leans only a little
# the nearest one can still be too close to the next face.
CLEAR = 3.7, 9, 20
# Where on a line or an arc of an outline, on a circle, and between two sections or along one piece of a route. 0 and 1 are the ends.
PARTS, ROUND, BETWEEN = (0.1, 0.5, 0.9), 8, (0.0, 0.25, 0.5, 0.75, 1.0)
# Where else to look all along an edge or a turn when the few usual places do not show. Drawn, because equal steps can all meet the same part of
# a pattern, such as the gaps between the teeth of a gear. On the side of a loft each goes with one that is so many further on, across and along it.
TURNS = 7, 19, 31, 43
ELSEWHERE = tuple(map(random.Random(1).uniform, [0.0] * 60, [1.0] * 60))
# A step in a direction that is felt out.
TINY = 1e-6


def landmarks(body, closer=1):
    """`witnesses` are the points, each with whether it is inside. None is closer to the surface than `clearance`. `steps` says for each new
    step how many of its places show, how many later steps have taken away, how many have no room for two points, and how many are not
    decided. The points can be so many times closer to the surface than usual."""
    witnesses, near, counts = [], math.inf, {}
    wide = math.dist(*body.span) / closer
    for k, step in enumerate(body.recipe):
        if step["type"] not in PLACES:
            continue
        seen = counts[step["id"]] = dict(shown=0, gone=0, small=0, undecided=0)
        # A place is a function that takes a distance, and gives a point of the surface, the way across it, and if it is not the same as
        # that, how far to go on each side.
        places = PLACES[step["type"]](step, body, k)
        found = [shown(body, place, wide) for place in places]
        if step["type"] in ALONG and {why for _, why in found} & {"gone"} and not {why for _, why in found} & {"shown", "undecided"}:
            # The few usual places can all lie where a later step has cut something away.
            found += elsewhere(step, body, k, wide)
        for pair, why in found:
            seen[why] += 1
            if pair:
                witnesses += [[list(p), far > 0] for p, far in pair]
                near = min(near, *(abs(far) for _, far in pair))
        if not places:
            seen["undecided"] += 1
    return dict(witnesses=witnesses, clearance=near if witnesses else None, steps=counts)


def wrong(witnesses, body):
    """Those that a part has on the other side."""
    return [[p, inside] for p, inside in witnesses if body.side(tuple(p)) is not inside and body.inside(tuple(p)) is not None]


def shown(body, place, wide):
    """The two points of a place and how far each is inside, and whether they show, or why not."""
    why = "small"
    for k, clear in itertools.product(range(HALVES), CLEAR):
        away = AWAY * wide / 2**k
        if not (spot := place(away, clear * away)):
            continue
        q, way, *sides = spot
        points = [at(q, (far, way)) for far in sides or (away, -away)]
        pair = [(p, body.value(p)) for p in points]
        if all(abs(far) > away / 3 for _, far in pair):
            return (pair, "shown") if (pair[0][1] > 0) is not (pair[1][1] > 0) else (None, "gone")
        if any(zone.gap(p) <= away for zone in body.zones() for p in points):
            why = "undecided"
    return None, why


def elsewhere(step, body, k, wide):
    """What `shown` says of more places along each edge or wall of a step, until a few of them tell that the step is there: without it the part
    would be another one at one of their points. A place that shows and does not tell that is left out. It lies on a face of another step."""
    out, rest = [], body.now()
    rest.actions = [action for i, action in enumerate(body.actions) if i != k]
    for spots in ALONG[step["type"]](step, body, k):
        told = 0
        for places in spots:
            found = [shown(body, place, wide) for place in places]
            tells = any(rest.side(p) is (far <= 0) for pair, _ in found if pair for p, far in pair)
            out += [(pair, why) for pair, why in found if tells or not pair]
            told += tells
            if told == 2 * ENOUGH:
                break
    return out


# Outlines.


def shares(part):
    return [k / ROUND for k in range(ROUND)] if part[0] == "circle" else PARTS


def along(part, share):
    """The point at a share of the way along a part of an outline."""
    if part[0] == "line":
        return tuple(a + share * (b - a) for a, b in zip(*part[1:3]))
    if part[0] == "circle":
        center, r, start, turn = part[1], part[2], 0.0, TURN
    else:
        center, r = part[3], math.dist(part[1], part[3])
        start, end = (math.atan2(q[1] - center[1], q[0] - center[0]) for q in part[1:3])
        turn = part[4] * ((part[4] * (end - start)) % TURN)
    return center[0] + r * math.cos(start + share * turn), center[1] + r * math.sin(start + share * turn)


def across(part, share):
    """The direction square to the outline there."""
    if part[0] != "line":
        (x, y), center = along(part, share), part[1] if part[0] == "circle" else part[3]
        x, y = x - center[0], y - center[1]
    else:
        x, y = part[2][1] - part[1][1], part[1][0] - part[2][0]
    return x / math.hypot(x, y), y / math.hypot(x, y)


def loops(sketch):
    return [sketch["outer"], *sketch["holes"]]


def rim(sketch):
    """Points all along the outlines of a sketch, each with the direction square to the outline."""
    return [(along(part, s), across(part, s)) for loop in loops(sketch) for part in loop for s in shares(part)]


def beside_rim(sketch, k, edge):
    """A point inside a sketch, close to point k of its outlines. None if there is no room."""
    q, way = rim(sketch)[k]
    for side in (1, -1):
        p = tuple(c + side * 1.3 * edge * w for c, w in zip(q, way))
        if solid.region((sketch["outer"], sketch["holes"], ()), *p) >= edge:
            return p
    return None


def raised(sketch, q, height=0.0):
    z = cross(sketch["x"], sketch["y"])
    return at(sketch["origin"], (q[0], sketch["x"]), (q[1], sketch["y"]), (height, z))


def on_end(sketch):
    """Places on an end that lies in the plane of a sketch, right beside its outline."""

    def place(k):
        return lambda away, edge: (q := beside_rim(sketch, k, edge)) and (raised(sketch, q), cross(sketch["x"], sketch["y"]))

    return [place(k) for k in range(len(rim(sketch)))]


def inset(share, size, edge):
    """The same share of a stretch, but clear of its ends."""
    least = edge / size if size > 0 else 1.0
    return None if least > 0.4 else min(max(share, least), 1 - least)


# Lofts: points that match are joined by straight lines.


def loft(step, body, k):
    out, sections = [], step["sections"]
    for one, two in zip(sections, sections[1:]):
        base = two if "point" in one else one
        for i, loop in enumerate(loops(base)):
            for j, part in enumerate(loop):
                ends = [joined(section, i, j) for section in (one, two)]
                out += [between(*ends, s, t) for s in shares(part) for t in BETWEEN]
    for section, other in (sections[0], sections[1]), (sections[-1], sections[-2]):
        out += [tip(section["point"], other)] if "point" in section else on_end(section)
    return out


def along_loft(step, body, k):
    """Anywhere on each side. A cut can be much longer and wider than what there is to cut, such as a gap between two teeth of a bevel gear."""
    for one, two in zip(step["sections"], step["sections"][1:]):
        for i, loop in enumerate(loops(two if "point" in one else one)):
            for j in range(len(loop)):
                ends = [joined(section, i, j) for section in (one, two)]
                yield ([between(*ends, ELSEWHERE[n], ELSEWHERE[(n + turn) % len(ELSEWHERE)])] for turn in TURNS for n in range(len(ELSEWHERE)))


def joined(section, i, j):
    """Part j of outline i of a section, as a function from 0 to 1. A point is all of its outline."""
    if "point" in section:
        return lambda share: section["point"]
    part = loops(section)[i][j]
    return lambda share: raised(section, along(part, share))


def between(one, two, s, t):
    def place(away, edge):
        a, b = one(s), two(s)
        if (here := inset(t, math.dist(a, b), edge)) is None:
            return None
        ahead, behind = (at(p, (here, minus(q, p))) for p, q in ((one(s + TINY), two(s + TINY)), (one(s - TINY), two(s - TINY))))
        way = cross(unit(minus(ahead, behind)), unit(minus(b, a)))
        return (at(a, (here, minus(b, a))), unit(way)) if dot(way, way) > 1e-6 else None

    return place


def tip(point, base):
    """Where a loft ends in a point. There the inside is narrow, so the point inside is farther away."""
    way = unit(minus(raised(base, solid_middle(base)), point))
    # Seen from the tip, the sides are at least this steep.
    steep = min(math.sqrt(max(0.0, 1 - dot(unit(minus(raised(base, q), point)), way) ** 2)) for q, _ in rim(base))
    return lambda away, edge: (point, way, away / max(steep, 0.05), -away)


def solid_middle(sketch):
    """The middle of the box around a sketch."""
    low, high = zip(*((min(c), max(c)) for c in zip(*(q for part in sketch["outer"] for q in solid.ends(part)))))
    return tuple((a + b) / 2 for a, b in zip(low, high))


# Sweeps: every point of the outline is carried along the route.


def turned(p, axis, angle):
    """A direction after a turn about an axis."""
    return at((0, 0, 0), (math.cos(angle), p), (math.sin(angle), cross(axis, p)), ((1 - math.cos(angle)) * dot(axis, p), axis))


def heading(piece):
    """The direction in which a piece of a route starts, and the one in which it ends."""
    if piece[0] == "line":
        return (unit(minus(piece[2], piece[1])),) * 2
    _, start, end, center, normal = piece
    return tuple(unit(cross(normal, minus(q, center))) for q in (start, end))


def sweep(step, body, k):
    out, path = [], step["path"]
    shares, ways = BETWEEN if len(path) <= 3 else (0.0, 0.5, 1.0), [heading(piece) for piece in path]
    for sketch in step["sketches"]:
        out += [place for q, way in rim(sketch) for place in carried_along(path, sketch, q, way, shares)]
        if path[-1][2] != path[0][1]:
            out += on_end(sketch) + far_end(sketch, path, ways)
    return out


def along_sweep(step, body, k):
    """Anywhere on what each part of the outline makes."""
    for sketch in step["sketches"]:
        for part in (part for loop in loops(sketch) for part in loop):
            yield ([place] for n, share in enumerate(ELSEWHERE) for place in carried_along(
                step["path"], sketch, along(part, share), across(part, share), [ELSEWHERE[(n + turn) % len(ELSEWHERE)] for turn in TURNS]))


def carried_along(path, sketch, q, way, shares):
    """The places at these shares of each piece of a route, for a point of the outline and the direction square to the outline there."""
    ways = [heading(piece) for piece in path]
    # At each joint a point and the direction square to the plane between the two pieces. That plane halves a corner.
    joints = [(path[0][1], ways[0][0])] + [(two[1], unit(at(a[1], (1, b[0])))) for two, a, b in zip(path[1:], ways, ways[1:])]
    joints.append((path[-1][2], ways[-1][1]))
    if path[-1][2] == path[0][1]:
        joints[0] = joints[-1] = path[0][1], unit(at(ways[-1][1], (1, ways[0][0])))
    out, (u, v) = [], way
    p, way = raised(sketch, q), at((0, 0, 0), (u, sketch["x"]), (v, sketch["y"]))
    for i, piece in enumerate(path):
        if piece[0] == "line":
            go = ways[i][0]
            start, end = (at(p, (dot(minus(spot, p), flat) / dot(go, flat), go)) for spot, flat in joints[i : i + 2])
            out += [on_line(start, end, way, t) for t in shares]
            p = at(p, (1.0, minus(piece[2], piece[1])))
        else:
            _, first, last, center, normal = piece
            a, b = minus(first, center), minus(last, center)
            angle = math.atan2(dot(cross(a, b), normal), dot(a, b)) % TURN
            out += [on_arc(p, way, center, normal, angle, t) for t in shares]
            p, way = at(center, (1.0, turned(minus(p, center), normal, angle))), turned(way, normal, angle)
        if i + 1 < len(path) and (axis := corner(ways[i][1], ways[i + 1][0])):
            axis, angle = axis
            p, way = at(piece[2], (1.0, turned(minus(p, piece[2]), axis, angle))), turned(way, axis, angle)
    return out


def corner(before, after):
    """The axis and the angle of the turn at a corner. None where the route goes on smoothly."""
    axis = cross(before, after)
    size = math.sqrt(dot(axis, axis))
    return (tuple(c / size for c in axis), math.atan2(size, dot(before, after))) if size > 1e-9 else None


def on_line(start, end, way, t):
    def place(away, edge):
        here = inset(t, math.dist(start, end), edge)
        return None if here is None else (at(start, (here, minus(end, start))), way)

    return place


def on_arc(p, way, center, normal, angle, t):
    gap = minus(p, center)
    r = math.sqrt(max(0.0, dot(gap, gap) - dot(gap, normal) ** 2))

    def place(away, edge):
        here = inset(t, r * angle, edge)
        return None if here is None else (at(center, (1.0, turned(gap, normal, here * angle))), turned(way, normal, here * angle))

    return place


def far_end(sketch, path, ways):
    """Places on the last end: the sketch after all the turns of the route."""
    origin, x, y = sketch["origin"], sketch["x"], sketch["y"]
    for i, piece in enumerate(path):
        turns = []
        if piece[0] == "line":
            origin = at(origin, (1.0, minus(piece[2], piece[1])))
        else:
            _, first, last, center, normal = piece
            a, b = minus(first, center), minus(last, center)
            turns.append((center, normal, math.atan2(dot(cross(a, b), normal), dot(a, b)) % TURN))
        if i + 1 < len(path) and (found := corner(ways[i][1], ways[i + 1][0])):
            turns.append((piece[2], *found))
        for center, axis, angle in turns:
            origin = at(center, (1.0, turned(minus(origin, center), axis, angle)))
            x, y = turned(x, axis, angle), turned(y, axis, angle)
    return on_end(sketch | dict(origin=origin, x=x, y=y))


# Extrusions up to a face.


def to_face(step, body, k):
    """The outline close to the start, halfway and close to the end, the end itself, and where the same lines next leave or meet the part."""
    out = []
    for sketch, piece in zip(step["sketches"], body.plain[k]):
        if isinstance(piece, profiles.Untold) or piece.zones:
            continue
        z = cross(sketch["x"], sketch["y"])
        for i, (q, (u, v)) in enumerate(rim(sketch)):
            end = piece.meets(q)
            if end is None or math.isnan(end):
                continue
            start = raised(sketch, q, step["from"])
            way = at((0, 0, 0), (u, sketch["x"]), (v, sketch["y"]))
            out += [on_line(start, raised(sketch, q, end), way, t) for t in (0.0, 0.5, 1.0)]
            out += [at_height(sketch, i, lambda q: step["from"], z), at_height(sketch, i, piece.meets, z)]
            out += beyond(body, sketch, i, piece, z)
    return out


def at_height(sketch, k, height, way):
    def place(away, edge):
        q = beside_rim(sketch, k, edge)
        h = q and height(q)
        return None if not q or h is None or math.isnan(h) else (raised(sketch, q, h), way)

    return place


def beyond(body, sketch, k, piece, z):
    """What the extrusion must not reach: behind its end the part goes on as if there were no extrusion."""
    out, edge = [], CLEAR[0] * AWAY * (wide := math.dist(*body.span))
    q = beside_rim(sketch, k, edge)
    end = q and piece.meets(q)
    if not q or end is None or math.isnan(end):
        return out
    p = raised(sketch, q, end + edge)
    for _ in range(2):
        gone = next_side(body, p, z, wide)
        if gone is None:
            break
        out.append(lambda away, edge, spot=at(p, (gone, z)): (spot, z))
        p = at(p, (gone + edge, z))
    return out


def next_side(body, p, way, most):
    """How far it is from a point to where the part begins or ends. None if that is not before `most`, or not clear."""
    gone, first = 0.0, body.value(p) > 0
    for _ in range(200):
        far = body.value(at(p, (gone, way)))
        if abs(far) <= 1e-9 * most or (far > 0) is not first:
            return gone
        gone += abs(far)
        if gone > most:
            break
    return None


# Fillets: the middle of the ball is as far from both faces as its radius. It is found by going there step by step, not from a section.


def fillet(step, body, k):
    """In the middle of each edge: the round face close to both of its ends and between them, and the two faces right beside it. The same
    on the crease between two earlier fillets. At a corner where a ball comes to rest, the place that is closest to the sharp corner, and
    places on the way from there to each face. Where an edge ends, the round face on both sides of the end, if it is there."""
    out, r = [], step["radius"]
    for blend in getattr(body.plain[k], "parts", [body.plain[k]]):
        for edge in blend.chosen:
            curve, count = edge.curve, 4 if edge.whole else 1
            for t in (edge.low + (edge.high - edge.low) * (i + 0.5) / count for i in range(count)):
                out += on_ball(ball_beside(edge, t, r), r, True)
            if not curve.round:
                more = [on_ball(ball_beside(edge, end + way * share * r, r), r) for end, way in ((edge.low, 1), (edge.high, -1))
                        for share in (-0.6, -0.15, 0.15, 0.6)]
                out += there(body, k, [place for places in more for place in places])
        for joint, rounds in blend.creases:
            out += on_crease(joint, rounds, r)
        for corner in blend.rests:
            out += around_tip(corner.tip, corner.normals, r)
    return out


def along_fillet(step, body, k):
    for blend in getattr(body.plain[k], "parts", [body.plain[k]]):
        for edge in blend.chosen:
            yield (on_ball(ball_beside(edge, t, step["radius"]), step["radius"], True) for t in all_along(edge))


def all_along(edge):
    return (edge.low + (edge.high - edge.low) * share for share in ELSEWHERE)


def there(body, k, places):
    """Those that show right after a step."""
    after, wide = body.now(), math.dist(*body.span)
    after.actions = after.actions[: k + 1]
    return [place for place in places if shown(after, place, wide)[0]]


def ball_beside(edge, t, r):
    """The middle of the ball that rolls along an edge, and the directions to where it touches the two faces."""
    view, spot = edge.curve.view, edge.curve.spot
    p = view.place(spot, t)
    ways = [minus(view.place(tuple(c + w for c, w in zip(spot, side.way)), t), p) for side in edge.sides]
    between = unit(at((0, 0, 0), *((1, way) for way in ways)))
    faces = [side.surface for side in edge.sides]
    signs = [math.copysign(1, s.far(at(p, (1e-3 * r, between)))) for s in faces]
    return (*touching(faces, signs, at(p, (r, between)), view.onward(t), r), faces, p)


def touching(faces, signs, start, across, r):
    """From a start, the place in the plane square to a direction that is as far from two faces as a radius."""
    middle = start
    for _ in range(50):
        off = [sign * s.far(middle) - r for s, sign in zip(faces, signs)]
        if max(map(abs, off)) < 1e-14 * max(r, *map(abs, middle)):
            break
        a, b = (tuple(sign * c for c in shells.normal(s, middle)) for s, sign in zip(faces, signs))
        a, b = (at(v, (-dot(v, across), across)) for v in (a, b))
        aa, ab, bb = dot(a, a), dot(a, b), dot(b, b)
        size = aa * bb - ab * ab
        middle = at(middle, ((ab * off[1] - bb * off[0]) / size, a), ((ab * off[0] - aa * off[1]) / size, b))
    return middle, [tuple(-sign * c for c in shells.normal(s, middle)) for s, sign in zip(faces, signs)]


def on_ball(found, r, beside=False):
    """Places on the ball, between the points where it touches the faces, and on the faces beside it."""
    middle, ways, faces, sharp = found
    turn = math.acos(max(-1.0, min(1.0, dot(*ways))))

    def round_(share):
        def place(away, edge):
            here = inset(share, r * turn, edge)
            if here is None:
                return None
            way = unit(at((0, 0, 0), (math.sin((1 - here) * turn), ways[0]), (math.sin(here * turn), ways[1])))
            return at(middle, (r, way)), way

        return place

    def past(way, face):
        def place(away, edge):
            touch = at(middle, (r, way))
            gone = minus(touch, sharp)
            q = at(touch, (edge, unit(at(gone, (-dot(gone, way), way)))))
            [q, *_] = shells.Sheet(face).feet(q) or [q]
            return q, shells.normal(face, q)

        return place

    return [round_(share) for share in PARTS] + ([past(way, face) for way, face in zip(ways, faces)] if beside else [])


def on_crease(joint, rounds, r):
    """At three heights, from the end of the edge to where the crease ends in one flat face."""
    out, edge, up = [], joint.edge, tuple(-c for c in joint.onward)
    middle, _, _, sharp = ball_beside(edge, edge.curve.view.turn(joint.spot), r)
    signs = [math.copysign(1, s.far(middle)) for s in rounds]
    # The ball is inside of both or outside, and at the end its middle is right above their axes.
    a, off = rounds[0].shape[1][0], off_axis(rounds[0], middle)
    high, done = a - r if dot(off, off) < a * a else a + r, 0.0
    for level in (0.35, 0.7, 0.9):
        # In small steps, so that each starts close to its end.
        for i in range(1, 9):
            now = done + (level - done) * i / 8
            goal = at(middle, (dot(minus(sharp, middle), up) + now * high, up))
            middle, ways = touching(rounds, signs, goal, up, r)
        done = level
        out += on_ball((middle, ways, rounds, sharp), r)
    return out


def off_axis(surface, p):
    gap = minus(p, surface.origin)
    return at(gap, (-dot(gap, surface.way), surface.way))


def around_tip(tip, normals, r):
    """The ball that is closest to the tip of a corner, and the closest ones that touch each of the other faces. `normals` go out of the
    side where the ball is."""
    out, first = [], closest(normals, r)
    ways = [unit(tuple(-c for c in first))]
    ways += [unit(at(ways[0], (1, n))) for n in normals if dot(n, first) > -r * (1 + 1e-9)]
    out += [resting(at(tip, (1, first)), way, r) for way in ways]
    for k, n in enumerate(normals):
        if dot(n, first) <= -r * (1 + 1e-9) and (other := closest(normals, r, k)):
            touched = [m for m in normals if dot(m, other) > -r * (1 + 1e-9)]
            out.append(resting(at(tip, (1, other)), unit(at((0, 0, 0), *((1, m) for m in touched))), r))
    return out


def resting(middle, way, r):
    return lambda away, edge: (at(middle, (r, way)), way)


def closest(normals, r, must=None):
    """The place closest to the tip where a ball has room, seen from the tip. With `must` it touches this face."""
    best = None
    for count in (1, 2, 3):
        for some in itertools.combinations(range(len(normals)), count):
            if must is not None and must not in some:
                continue
            spot = foot_of([normals[i] for i in some], -r)
            if spot and all(dot(n, spot) <= -r * (1 - 1e-12) for n in normals) and (best is None or dot(spot, spot) < dot(best, best)):
                best = spot
    return best


def foot_of(ways, level):
    """The point closest to the origin that all of these planes have in common. Each is as far from the origin as `level`."""
    # Square to each other, one after the other.
    spot, done = (0.0, 0.0, 0.0), []
    for way in ways:
        rest = at(way, *((-dot(way, w), w) for w in done))
        size = math.sqrt(dot(rest, rest))
        if size < 1e-6:
            return None
        rest = tuple(c / size for c in rest)
        spot = at(spot, ((level - dot(way, spot)) / dot(way, rest), rest))
        done.append(rest)
    return spot


# Chamfers.


def equal_chamfer(step, body, k):
    """The same places as for an unequal one, and the middle of the flat corner where three of them meet."""
    size, out = step["distance"], chamfer(step, body, k)
    for corner in body.plain[k].rests:
        spots = []
        for one, two in itertools.combinations(corner.ways, 2):
            # There the lines cross that go along the edges in the face between them.
            far = size / math.sqrt(dot(*[cross(one, two)] * 2))
            spots.append(at(corner.tip, (far, one), (far, two)))
        a, b, c = spots
        middle, way = tuple(sum(v) / 3 for v in zip(*spots)), unit(cross(minus(b, a), minus(c, a)))
        out.append(lambda away, edge, middle=middle, way=way: (middle, way))
    return out


def chamfer(step, body, k):
    """In the middle of each edge: the slope close to both of its ends, and the two faces right beside it."""
    out, blend = [], body.plain[k]
    for edge, sizes in zip(blend.chosen, getattr(blend, "sizes", ())):
        count = 4 if edge.whole else 1
        for t in (edge.low + (edge.high - edge.low) * (i + 0.5) / count for i in range(count)):
            out += across_chamfer(edge, sizes, t)
    return out


def across_chamfer(edge, sizes, t):
    curve = edge.curve
    if not sizes:
        return [lambda away, edge: (curve.place(t), curve.view.x)]
    spots, out = [foot(curve, side, size) for side, size in zip(edge.sides, sizes)], []
    for one in (0, 1):
        out.append(on_slope(curve, spots[one], spots[1 - one], t))
        out.append(past_slope(curve, edge.sides[one], sizes[one], t))
    return out


def along_chamfer(step, body, k):
    blend = body.plain[k]
    for edge, sizes in zip(blend.chosen, getattr(blend, "sizes", ())):
        yield (across_chamfer(edge, sizes, t) for t in all_along(edge))


def foot(curve, side, size):
    """The point of a face at a distance straight from the edge, in the plane across the edge."""
    q, t = tuple(c + size * w for c, w in zip(curve.spot, side.way)), curve.low
    for _ in range(50):
        [p, *_] = shells.Sheet(side.surface).feet(curve.view.place(q, t)) or [curve.view.place(q, t)]
        q = curve.view.flat(p)
        r = math.dist(q, curve.spot)
        q = tuple(c + (d - c) * size / r for c, d in zip(curve.spot, q))
    return q


def on_slope(curve, a, b, t):
    def place(away, edge):
        size = math.dist(a, b)
        if edge > 0.4 * size:
            return None
        way = tuple((d - c) / size for c, d in zip(a, b))
        q = tuple(c + edge * w for c, w in zip(a, way))
        p = curve.view.place(q, t)
        aside = curve.view.place((q[0] - way[1], q[1] + way[0]), t)
        return p, unit(minus(aside, p))

    return place


def past_slope(curve, side, size, t):
    def place(away, edge):
        q = curve.view.place(foot(curve, side, size + edge), t)
        return q, shells.normal(side.surface, q)

    return place


# Drafts.


def draft(step, body, k):
    """On each wall that leans, close to the line about which it turns and far from it."""
    made, out, up = body.plain[k], [], unit(step["plane"]["normal"])
    for wall in made.walls:
        for face in wall.named:
            spots = [(dot(minus(q, step["plane"]["origin"]), up), q) for q in on_face(made.skin, wall.old, face)]
            if not spots:
                out.append(on_leaning(wall, wall.home))
                continue
            # A later step often takes away the end of a wall, so it is looked at in between as well.
            low, high = min(spots)[0], max(spots)[0]
            levels = [min(max(0.0, low), high)] + [low + share * (high - low) for share in BETWEEN]
            side, chosen = cross(up, shells.normal(wall.old, spots[0][1])), []
            for level in levels:
                height = min(spots, key=lambda spot: abs(spot[0] - level))[0]
                row = sorted((q for h, q in spots if abs(h - height) <= 0.02 * (high - low)), key=lambda q: dot(q, side))
                # Not at the very ends of the row, because the walls beside this one may lean as well. But two of them, so that a wall
                # that turned about another line shows.
                chosen += [row[round(share * (len(row) - 1))] for share in (0.2, 0.8)]
            out += [on_leaning(wall, q) for q in dict.fromkeys(chosen)]
    return out


def on_face(skin, surface, face):
    """Points all over a face."""
    if isinstance(face, shells.Band):
        s, (_, a, b) = surface, surface.shape
        see = shells.Around(s.origin, s.way)
        return [see.place(tuple(c + (face.low + t * (face.high - face.low)) * w for c, w in zip(a, b)), TURN * i / 6)
                for t in (0.05, 0.5, 0.95) for i in range(6)]
    if not face.outline:
        draw, limits = random.Random(1), solid.around(*face.boxes)
        tries = [shells.scattered(surface, limits, draw) for _ in range(300)]
        return [q for q in tries if q and solid.outside(limits, q) <= skin.fine and skin.on(surface, face.side, q)]
    corners = [q for part in face.outline[0] for q in solid.ends(part)]
    (a, c), (b, d) = ((min(v), max(v)) for v in zip(*corners))
    size = 0.02 * min(c - a, d - b)
    grid = [(a + (c - a) * i / 40, b + (d - b) * j / 40) for i in range(1, 40, 2) for j in range(1, 40, 2)]
    return [face.view.place(q, 0.0) for q in grid if solid.region((*face.outline, ()), *q) >= size]


def on_leaning(wall, spot):
    def place(away, edge):
        p = wall.new_foot(spot)
        return p and (p, shells.normal(wall.new, p))

    return place


# Extrusions and revolutions: on their walls and ends, wherever the part shows them.

# Shares of a part of an outline, in the order in which they are tried, and how many that show are enough.
SHARES, ENOUGH = (0.5, 0.1, 0.9, 0.3, 0.7, 0.02, 0.98, 0.2, 0.8, 0.4, 0.6), 3
# The angles at which a revolution is looked at, as shares of its turn.
ANGLES = (0.06, 0.31, 0.56, 0.81, 0.19, 0.44, 0.69, 0.94)


def first(body, places, most):
    """The first few of these places that show. If none does, all of them, so that they are counted."""
    wide, out, places = math.dist(*body.span), [], list(places)
    for place in places:
        if shown(body, place, wide)[0]:
            out.append(place)
            if len(out) == most:
                break
    return out or places


def carried(place, motion):
    """A place on a copy."""
    if not motion:
        return place

    def there(away, edge):
        spot = place(away, edge)
        return spot and (motion.point(spot[0]), motion.way(spot[1]), *spot[2:])

    return there


def without(body, pieces):
    for piece in pieces:
        body = body.lacking(piece)
    return body


def stretches(body, start, end):
    """Where a line goes through a body and where it does not, as shares of its length. Only the first few."""
    out, size, t, low = [], math.dist(start, end), 0.0, 0.0
    way, side = unit(minus(end, start)), None
    while len(out) < 6:
        far = body.value(at(start, (min(t, size), way)))
        if t >= size or side is not None and (far > 0) is not side:
            out += [(low / size, min(t, size) / size)] * (t > low)
            low = t
        if t >= size:
            break
        side = far > 0
        t += max(abs(far), 2e-3 * size)
    return out


def wall(body, rest, start, end, way):
    """Places on a line of a wall that show: at both ends and in the middle of each stretch between two other faces."""
    out, wide = [], math.dist(*body.span)
    for a, b in stretches(rest, start, end):
        ends = [at(start, (t, minus(end, start))) for t in (a, b)]
        out += [place for t in (0.0, 0.5, 1.0) if shown(body, place := on_line(*ends, way, t), wide)[0]]
    return out


def extrude(step, body, k, motion=None, own=None, most=ENOUGH):
    """`own` are the pieces of a copy."""
    point, turn = (motion.point, motion.way) if motion else (lambda p: p,) * 2
    out, rest = [], without(body, own or body.plain[k])
    for sketch in step["sketches"]:
        ends = step["from"], step["to"]
        for part in (part for loop in loops(sketch) for part in loop):
            seen = 0
            for share in SHARES:
                q, (u, v) = along(part, share), across(part, share)
                low, high = (point(raised(sketch, q, h)) for h in ends)
                found = wall(body, rest, low, high, turn(at((0, 0, 0), (u, sketch["x"]), (v, sketch["y"]))))
                out, seen = out + found, seen + bool(found)
                if seen == most:
                    break
        for h in ends:
            out += first(body, (carried(place, motion) for place in on_flat(sketch, h)), 2 * most)
    return out


def on_flat(sketch, height):
    """Places on an end: beside its outline, and then anywhere on it."""
    low, high = solid.box([q for part in sketch["outer"] for q in solid.ends(part)])
    z, count, draw = cross(sketch["x"], sketch["y"]), len(rim(sketch)), random.Random(1)

    def inside(q):
        room = solid.region((sketch["outer"], sketch["holes"], ()), *q)
        return lambda away, edge: (raised(sketch, q, height), z) if room >= edge else None

    # Not one after the other, so that a few of them are not all in one corner.
    beside = [at_height(sketch, k, lambda q: height, z) for k in sorted(range(count), key=lambda k: k * 0.618 % 1)[:24]]
    return beside + [inside(tuple(draw.uniform(a, b) for a, b in zip(low, high))) for _ in range(60)]


def revolve(step, body, k, motion=None, own=None, most=ENOUGH):
    """On every wall at a few angles, and on both ends of what is no whole turn."""
    out = []
    for piece in body.plain[k]:
        outer, holes, skip = piece.sketch

        def on_end(flat, angle):
            way = at((0, 0, 0), (-math.sin(angle), piece.out), (math.cos(angle), piece.side))
            return lambda away, edge: (spot := flat(away, edge)) and (piece.place(spot[0][:2], angle), way)

        angles = [piece.low + share * (piece.high - piece.low) for share in ANGLES]
        for part in (part for loop in (outer, *holes) for part in loop if part not in skip):
            tries = [on_turned(piece, part, share, angle) for i, share in enumerate(SHARES) for angle in angles[i % 4 :: 4]]
            out += first(body, (carried(place, motion) for place in tries), 2 * most)
        if not piece.whole:
            plane = dict(origin=(0, 0, 0), x=(1, 0, 0), y=(0, 1, 0), outer=outer, holes=holes)
            for angle in (piece.low, piece.high):
                out += first(body, (carried(on_end(flat, angle), motion) for flat in on_flat(plane, 0)), 2 * most)
    return out


def on_turned(piece, part, share, angle):
    """A place on the wall that a part of the outline makes."""
    (x, y), (u, v) = along(part, share), across(part, share)
    ray = at((0, 0, 0), (math.cos(angle), piece.out), (math.sin(angle), piece.side))
    spot = piece.place((x, y), angle), at((0, 0, 0), (u, ray), (v, piece.along))
    return lambda away, edge: spot if x >= edge else None


def along_turn(step, body, k):
    for piece in body.plain[k]:
        outer, holes, skip = piece.sketch
        angles = [piece.low + share * (piece.high - piece.low) for share in ELSEWHERE]
        for part in (part for loop in (outer, *holes) for part in loop if part not in skip):
            yield ([on_turned(piece, part, share, angle)] for i, share in enumerate(SHARES) for angle in angles[i % 4 :: 4])


# Shells: the inner side of every wall, and the openings.


def shell(step, body, k):
    """Straight under each face that stays, as deep as the wall is thick. And under each open one, on the walls around the opening and closer
    to it than a wall would be."""
    made, out, wide = body.plain[k], [], math.dist(*body.span)
    if not made.cores:
        return out
    size, skin, after = made.size, made.skin, body.now()
    after.actions = after.actions[: k + 1]
    for face in skin.all_faces():
        surface = face.sheet.surface
        opened = any(face.side == one.side and face.center == one.center for one in made.cores[0].open.get((id(face.sheet), face.side), ()))
        spots, tries = on_face(skin, surface, face), []
        random.Random(1).shuffle(spots)
        for q in spots[:40]:
            way = tuple(face.side * c for c in shells.normal(surface, q))
            if not opened:
                tries.append(lambda away, edge, spot=(at(q, (size, way)), way): spot)
                continue
            p, one = at(q, (size / 2, way)), unit(cross(way, min(((1, 0, 0), (0, 1, 0), (0, 0, 1)), key=lambda a: abs(dot(a, way)))))
            for to in (one, cross(way, one)) if after.value(p) < 0 else ():
                if gone := next_side(after, p, to, wide):
                    tries.append(lambda away, edge, spot=(at(p, (gone, to)), to): spot)
        out += first(body, tries, 2 * ENOUGH)
    return out


# Patterns and mirrors: a few places on every copy.


def copies(step, body, k):
    out, known, made, whole = [], {}, body.plain[k], step["of"] == "body"
    if whole:
        todo = [(j, motion, [piece]) for piece, motion in zip(made, solid.motions(step)) for j in range(k)]
    elif hasattr(made, "items"):
        todo = [(j, motion, own) for (j, motion), (_, own) in zip(body.made[k], made.items)]
    else:
        pieces = iter(made)
        todo = [(j, motion, [next(pieces) for _ in body.plain[j]]) for j, motion in body.made[k]]
    for i, (j, motion, own) in enumerate(todo):
        origin = body.recipe[j]
        if whole and "of" in origin:
            continue
        if origin["type"] in ("extrude", "revolve"):
            places = PLACES[origin["type"]](origin, body, j, motion, own, 1)
        else:
            known[j] = known.get(j) or PLACES[origin["type"]](origin, body, j)
            places = [carried(place, motion) for place in known[j]]
        # On each copy they start at another one.
        start = 7 * i % max(1, len(places))
        out += first(body, places[start:] + places[:start], 2 * ENOUGH)
    return out


def along_copies(step, body, k):
    """For each copy the edges or walls of its step in turn, so that a few places are enough for all of them."""
    known = {}
    for j, motion in body.made[k] if step["of"] != "body" else ():
        origin = body.recipe[j]
        if origin["type"] in ALONG:
            if j not in known:
                known[j] = [places for some in zip(*map(list, ALONG[origin["type"]](origin, body, j))) for places in some]
            yield ([carried(place, motion) for place in places] for places in known[j])


PLACES = dict(extrude=extrude, revolve=revolve, shell=shell, linear_pattern=copies, circular_pattern=copies, mirror=copies,
              extrude_to_face=to_face, sweep=sweep, loft=loft, fillet=fillet, chamfer=equal_chamfer, unequal_chamfer=chamfer, draft=draft)
# Where else to look for a step: for each of its edges or walls, one spot after the other, with a few places each.
ALONG = dict(fillet=along_fillet, chamfer=along_chamfer, unequal_chamfer=along_chamfer, revolve=along_turn, loft=along_loft, sweep=along_sweep,
             linear_pattern=along_copies, circular_pattern=along_copies, mirror=along_copies)
