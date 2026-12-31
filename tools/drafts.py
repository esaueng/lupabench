"""Drafts for `tools/solid.py`, with no kernel.

A tilted wall gets another surface, and so does everything that ended at it. Here that is done in the extrusions: a side of one that lies on
the surface of the wall leans from then on, and an end of one that lies there does too. Then the faces of the old and of the new part are
compared. Each has to have the same neighbours as before. If that is not so, a neighbour would have to be carried on in a way that this
does not work out, and nothing is said about what lies between the old and the new surface. See docs/recipe-checker.md."""

from collections import Counter
import itertools
import math
import random

import blends
import shells
import solid
from blends import SMOOTH, STRAIGHT, Impossible, Surface, cross2, dot2, go, normal
from profiles import around, inner, support
from solid import TURN, at, box, cross, dot, minus, region, somewhere, unit

# At so many heights a leaning outline is looked at, if its corners do not go straight up.
HEIGHTS = 33
# So many points are tried where the walls that lean and those that do not are told apart.
TRIES = 200


class Unsaid(Exception):
    """A reason why the draft is not decided."""


class Wall:
    """A surface that is tilted: the old one, the new one, and which of its faces are named."""

    def __init__(self, sheet, side, step):
        self.sheet, self.side, self.old = sheet, side, sheet.surface
        self.named, self.others = [], []
        plane, angle = step["plane"], step["angle"]
        s, up = self.old, unit(plane["normal"])
        if s.kind == "plane":
            out = tuple(-side * c for c in s.way)
            level = at(out, (-dot(out, up), up))
            if math.sqrt(dot(level, level)) < STRAIGHT:
                raise Impossible("a face to tilt is parallel to the plane of the draft")
            level = unit(level)
            # A point on both the surface and the plane.
            gap = dot(minus(s.origin, plane["origin"]), up)
            lean = dot(out, up)
            across = unit(at(up, (-lean, out)))
            self.home = at(s.origin, (-gap / dot(across, up), across))
            way = at((0, 0, 0), (math.cos(angle), level), (math.sin(angle), up))
            self.new = Surface("plane", self.home, way)
        elif s.kind == "turned" and s.shape[0] == "line" and abs(s.shape[2][0]) < STRAIGHT and math.sqrt(
                dot(*[cross(s.way, up)] * 2)) < STRAIGHT:
            # The inside is where the distance from the axis is below the radius, or above it for a hole.
            hole = -1 if side > 0 else 1
            self.home = at(s.origin, (dot(minus(plane["origin"], s.origin), up) / dot(s.way, up), s.way))
            self.new = Surface("turned", self.home, up, ("line", (s.shape[1][0], 0.0), (hole * math.sin(angle), math.cos(angle))))
        else:
            raise Impossible("a face to tilt is not flat, and no cylinder along the direction of the draft")

    def gap(self, p):
        """How far a point is from what lies between the old and the new surface, and below zero how deep in it."""
        old, new = self.old.far(p), self.new.far(p)
        if self.old.kind == "plane" and dot(self.old.way, self.new.way) < 0:
            old = -old
        far = min(abs(old), abs(new))
        return -far if (old > 0) is not (new > 0) else far

    def named_at(self, p):
        """Does a point go with a face that is named, or with another one on this surface? And how far is it from where that changes?"""
        if not self.others:
            return True, math.inf
        near = [min(self.away(face, p) for face in some) for some in (self.named, self.others)]
        return near[0] < near[1], abs(near[0] - near[1]) / 2

    def away(self, face, p):
        """How far it is from a face, seen straight from above."""
        if isinstance(face, shells.Band):
            t = shells.height(self.old, p)
            return max(face.low - t, t - face.high, 0.0)
        return max(0.0, -region((*face.outline, ()), *face.view.flat(p)))

    def new_foot(self, p):
        """The point of the new surface straight across from one of the old one."""
        s, way = self.new, normal(self.old, p)
        if s.kind == "plane":
            lean = dot(way, s.way)
            return at(p, (-s.far(p) / lean, way)) if abs(lean) > 1e-6 else None
        _, (r, _), (u, v) = s.shape
        gap = minus(p, s.origin)
        h = dot(gap, s.way)
        out = at(gap, (-h, s.way))
        wide = r + h * u / v
        return at(s.origin, (h, s.way), (wide / math.sqrt(dot(out, out)), out)) if wide > 0 else None


# Pieces with walls that lean.


class Leaning:
    """An extrusion of which some sides or ends lean. At each height its outline has the same parts as before, on lines that are moved to
    the side and on circles that are larger or smaller."""

    whole = False

    def __init__(self, base, sides, ends, limits):
        """`sides` has the new surface for some parts of the outline, by number, and `ends` that of the lower and the upper end. Outside of
        `limits`, two heights, the part has nothing."""
        self.base, self.origin, self.x, self.y, self.z = base, base.origin, base.x, base.y, base.z
        self.low, self.high, self.walls = base.low, base.high, list(base.walls)
        loops = [base.sketch[0], *base.sketch[1]]
        parts = [part for loop in loops for part in loop]
        reach = max(math.dist(q, (0, 0)) for part in base.sketch[0] for q in solid.ends(part))
        for k, surface in enumerate(ends):
            if surface:
                lean = dot(surface.way, self.z)
                if abs(lean) < 1e-3:
                    raise Unsaid("an end that leans almost along the extrusion")
                middle = dot(minus(surface.origin, self.origin), surface.way) / lean
                # Far enough to be cut off by the new end everywhere.
                more = 2 * (reach + abs(self.high - self.low)) * math.sqrt(max(0.0, 1 - lean * lean)) / abs(lean)
                inward = tuple((1 if (lean > 0) is (k == 0) else -1) * c for c in surface.way)
                self.walls.append((surface.origin, inward))
                if k == 0:
                    self.low = min(self.low, middle) - more
                else:
                    self.high = max(self.high, middle) + more
        self.low, self.high = max(self.low, min(limits)), min(self.high, max(limits))
        if self.low >= self.high:
            raise Unsaid("an end that leans leaves nothing")
        self.curves = [self.curve(part, sides.get(k)) for k, part in enumerate(parts)]
        self.surfaces, self.loops, k = dict(sides), [], 0
        for loop in loops:
            self.loops.append((loop, self.curves[k : k + len(loop)], [k + i for i in range(len(loop))]))
            k += len(loop)
        self.corners = [[self.corner(loop, curves, i) for i in range(len(loop))] if loop[0][0] != "circle" else [] for loop, curves, _ in self.loops]
        self.straight = all(kind != "bent" for corners in self.corners for kind, *_ in corners)
        self.shares = [(1.0, 0.0)] * len(parts)
        self.heights = [self.low, self.high] if self.straight else [
            self.low + (self.high - self.low) * k / (HEIGHTS - 1) for k in range(HEIGHTS)]
        self.sound()
        for k, surface in enumerate(ends):
            if surface:
                # The new end has to cut off all of it before it stops by itself.
                h, (spot, way) = (self.low, self.high)[k], self.walls[len(base.walls) + (k if ends[0] else 0)]
                outer = [part for part, _ in self.slice(h)[0]]
                if dot(minus(self.place((0, 0), h), spot), way) + support(outer, dot(self.x, way), dot(self.y, way)) > 0:
                    raise Unsaid("an end that leans farther than the part goes")
        self.shares = self.certain()
        spots = [at(self.origin, (q[0], self.x), (q[1], self.y), (h, self.z))
                 for h in self.heights for part, _ in self.slice(h)[0] for q in solid.ends(part)]
        self.box = solid.grown(box(spots), 0.0 if self.straight else 0.01 * math.dist(*box(spots)))

    def place(self, q, h):
        return at(self.origin, (q[0], self.x), (q[1], self.y), (h, self.z))

    def curve(self, part, surface):
        """A line as a direction across it, how far it is from the origin of the sketch and how much more that is for each mm of height.
        Or a circle as its center, its radius and how much more that is."""
        if part[0] != "line":
            center, r = (part[1], part[2]) if part[0] == "circle" else (part[3], math.dist(part[1], part[3]))
            if not surface:
                return "circle", center, r, 0.0
            _, (r, _), (u, v) = surface.shape
            more = u / v * (1 if dot(surface.way, self.z) > 0 else -1)
            home = dot(minus(surface.origin, self.origin), self.z)
            return "circle", center, r - more * home, more
        (ax, ay), (bx, by) = part[1:3]
        size = math.dist(part[1], part[2])
        n = (by - ay) / size, (ax - bx) / size
        if not surface:
            return "line", n, n[0] * ax + n[1] * ay, 0.0, 1.0
        across, up = (dot(surface.way, self.x), dot(surface.way, self.y)), dot(surface.way, self.z)
        size = math.hypot(*across)
        if size < 1e-3:
            raise Unsaid("a side that leans until it is almost square to the extrusion")
        size = size if dot2(across, n) > 0 else -size
        far = dot(minus(surface.origin, self.origin), surface.way)
        return "line", (across[0] / size, across[1] / size), far / size, -up / size, abs(size)

    def corner(self, loop, curves, i):
        """How to find where part i starts, at any height."""
        q, a, b = loop[i][1], curves[i - 1], curves[i]
        size = max(math.dist(part[1], part[2]) for part in loop)
        if a[0] == b[0] == "line":
            turn = cross2(a[1], b[1])
            if abs(turn) > 1e-9:
                return "lines", turn
            if abs(a[3] - b[3]) > 1e-12 or abs(a[2] - b[2]) > 1e-12 * size + 1e-9 * abs(a[2]):
                raise Unsaid("one of two sides in one line leans, and the other one does not")
            # One side in two parts. The place moves straight across it.
            along = -a[1][1], a[1][0]
            return "foot", a, dot2(q, along), along
        if a[0] == "line" or b[0] == "line":
            line, circle = (a, b) if a[0] == "line" else (b, a)
            off = [line[2] + h * line[3] - dot2(line[1], circle[1]) for h in (self.low, self.high)]
            wide = [circle[2] + h * circle[3] for h in (self.low, self.high)]
            old = loop[i - 1] if a[0] == "line" else loop[i]
            way, _ = blends.toward(old[1], old[2])
            if abs(dot2((q[0] - circle[1][0], q[1] - circle[1][1]), way)) <= 1e-7 * size:
                # They touch. When both lean they still do.
                if max(abs(abs(o) - r) for o, r in zip(off, wide)) > 1e-7 * size:
                    raise Unsaid("a wall that leans beside a round one that does not")
                return "touch", circle, tuple(math.copysign(1, off[0]) * c for c in line[1])
            along = -line[1][1], line[1][0]
            side = 1 if dot2((q[0] - circle[1][0], q[1] - circle[1][1]), along) > 0 else -1
            return "bent", line, circle, along, side
        (_, p, r, more), (_, o, s, other) = a, b
        gap = math.dist(p, o)
        if gap <= 1e-9 * size:
            raise Unsaid("two arcs around one center, one after the other")
        way, _ = blends.toward(p, o)
        side = cross2(way, (q[0] - p[0], q[1] - p[1]))
        if abs(side) <= 1e-7 * size:
            sizes = [(r + h * more, s + h * other) for h in (self.low, self.high)]
            if max(min(abs(gap - abs(u + v)), abs(gap - abs(u - v))) for u, v in sizes) > 1e-7 * size:
                raise Unsaid("a round wall that leans beside one that does not")
            return "touch", a, blends.toward(p, q)[0]
        return "bent", a, b, way, 1 if side > 0 else -1

    def spot(self, corner, h):
        """Where a corner is at a height. None if its two sides do not meet there."""
        kind, a, *rest = corner
        if kind == "foot":
            far, along = rest
            return go(go((0.0, 0.0), a[2] + h * a[3], a[1]), far, along)
        if kind == "touch":
            return go(a[1], a[2] + h * a[3], rest[0])
        b, way, side = rest
        r = b[2] + h * b[3]
        if a[0] == "line":
            off = a[2] + h * a[3] - dot2(a[1], b[1])
            return go(go(b[1], off, a[1]), side * math.sqrt(r * r - off * off), way) if r > abs(off) else None
        s, gap = a[2] + h * a[3], math.dist(a[1], b[1])
        off = (gap * gap + s * s - r * r) / (2 * gap)
        return go(go(a[1], off, way), side * math.sqrt(s * s - off * off), (-way[1], way[0])) if s > abs(off) and r > 0 else None

    def slice(self, h):
        """The outlines at a height, as `profiles.around` wants them."""
        out = []
        for (loop, curves, numbers), corners in zip(self.loops, self.corners):
            if loop[0][0] == "circle":
                _, center, r, more = curves[0]
                out.append([(("circle", center, r + h * more, loop[0][3]), self.shares[numbers[0]])])
                continue
            spots = []
            for i, corner in enumerate(corners):
                if corner[0] == "lines":
                    a, b = curves[i - 1], curves[i]
                    u, v = a[2] + h * a[3], b[2] + h * b[3]
                    spots.append(((u * b[1][1] - v * a[1][1]) / corner[1], (v * a[1][0] - u * b[1][0]) / corner[1]))
                else:
                    spots.append(self.spot(corner, h))
            if None in spots:
                raise Unsaid("a wall leans so far that it no longer meets its neighbour")
            parts = []
            for i, (part, start, end) in enumerate(zip(loop, spots, spots[1:] + spots[:1])):
                parts.append(((part[0], start, end, *part[3:5]), self.shares[numbers[i]]))
            out.append(parts)
        return out

    def sound(self):
        """Is every part still there at every height, and does it go the same way?"""
        for h in self.heights:
            for (loop, curves, _), parts in zip(self.loops, self.slice(h)):
                for old, curve, (new, _) in zip(loop, curves, parts):
                    if old[0] == "line":
                        # Along the new line, the way that the old one went.
                        way = -curve[1][1], curve[1][0]
                        fine = dot2(way, (new[2][0] - new[1][0], new[2][1] - new[1][1])) > 0
                    elif curve[2] + h * curve[3] <= 0:
                        fine = False
                    elif old[0] == "arc":
                        # Half a turn has no sign of its own. A flip from almost nothing to almost a whole turn has.
                        turns = [(part[4] * (math.atan2(part[2][1] - part[3][1], part[2][0] - part[3][0])
                                             - math.atan2(part[1][1] - part[3][1], part[1][0] - part[3][0]))) % TURN for part in (old, new)]
                        fine = abs(turns[0] - turns[1]) < math.pi / 2
                    else:
                        fine = True
                    if not fine:
                        self.vanished(h, loop, curves)
                        raise Unsaid("a wall leans so far that nothing is left of another one")

    def vanished(self, h, loop, curves):
        """At an end of this piece, does nothing at all remain of the outline? That is so when no point is on the inner side of all lines."""
        if loop is not self.loops[0][0] or any(c[0] != "line" for c in curves) or h not in (self.low, self.high):
            return
        if any(cross2(a[1], b[1]) < -1e-9 for a, b in zip(curves, curves[1:] + curves[:1])):
            return
        lines = [(c[1], c[2] + h * c[3]) for c in curves]
        for (n, u), (m, v) in itertools.combinations(lines, 2):
            turn = cross2(n, m)
            if abs(turn) > 1e-9:
                q = (u * m[1] - v * n[1]) / turn, (v * n[0] - u * m[0]) / turn
                if all(dot2(w, q) <= far + 1e-9 * (1 + abs(far)) for w, far in lines):
                    return
        self.gone = True

    gone = False

    def certain(self):
        """For each part, which share of a distance in the plane is certain: from how fast its two ends move, at most."""
        speeds, before = [0.0] * len(self.curves), None
        for h in self.heights:
            parts = [part for loop in self.slice(h) for part, _ in loop]
            now = [q for part in parts for q in (part[1:3] if part[0] != "circle" else ((part[2], 0.0),) * 2)]
            if before:
                step = h - last
                for k in range(len(speeds)):
                    speeds[k] = max(speeds[k], *(math.dist(before[2 * k + i], now[2 * k + i]) / step for i in (0, 1)))
            before, last = now, h
        # Between two heights a bent corner can be a little faster.
        more = 1.0 if self.straight else 1.5
        return [((1 - 1e-13) / math.hypot(1, more * speed), (1 - 1e-13) * curve[4] if curve[0] == "line" else 0.0)
                for speed, curve in zip(speeds, self.curves)]

    def flat(self, p):
        far = minus(p, self.origin)
        return dot(far, self.x), dot(far, self.y), dot(far, self.z)

    def value(self, p):
        x, y, h = self.flat(p)
        far = min(h - self.low, self.high - h)
        for k, parts in enumerate(self.slice(min(max(h, self.low), self.high))):
            here = around(parts, x, y)
            far = min(far, -here if k else here)
        return min([far] + [dot(minus(p, spot), way) for spot, way in self.walls])

    def faces(self):
        """In the same order as those of an extrusion."""
        out, old = [], blends.faces(self.base)
        rows = [[part for loop in self.slice(h) for part, _ in loop] for h in self.heights]
        for k, was in enumerate(old[:-2]):
            limits = box([self.place(q, h) for h, row in zip(self.heights, rows) for q in solid.ends(row[k])])
            limits = limits if self.straight else self.box
            s = self.surfaces.get(k, was)
            out.append(Surface(s.kind, s.origin, s.way, s.shape, limits))
        for spot, way in self.walls[len(self.base.walls):]:
            out.append(Surface("plane", spot, way, None, self.box))
        for h, was in zip((self.low, self.high), old[-2:]):
            if h in (self.base.low, self.base.high):
                out.append(Surface("plane", was.origin, was.way, None, self.box))
        return out

    def beside(self, draw, steps):
        for _ in steps:
            h = draw.uniform(self.low, self.high)
            for part, _ in (part for loop in self.slice(h) for part in loop):
                q, (u, v) = somewhere(part, draw.random())
                for step in steps:
                    yield from (self.place((q[0] + k * u, q[1] + k * v), h) for k in (step, -step))
        for h in (self.low, self.high):
            outer, *holes = ([part for part, _ in loop] for loop in self.slice(h))
            for step in steps:
                if q := inner((outer, holes, ()), draw, step):
                    yield from (self.place(q, h + k) for k in (step, -step))

    def highest(self, way):
        best = -math.inf
        for h in self.heights:
            outer = [part for part, _ in self.slice(h)[0]]
            best = max(best, dot(self.place((0, 0), h), way) + support(outer, dot(self.x, way), dot(self.y, way)))
        return best


class Partly:
    """A piece that leans only beside the faces that are named. `walls` are those with other faces, and `made` has the piece for each choice of
    those that lean."""

    whole, force = False, None

    def __init__(self, walls, made):
        self.walls, self.made = walls, made
        self.box, self.origin = solid.around(*(piece.box for piece in made.values())), next(iter(made.values())).origin

    def value(self, p):
        seen = [wall.named_at(p) for wall in self.walls]
        key = tuple(named for named, _ in seen)
        if self.force and self.force[0] in self.walls:
            k = self.walls.index(self.force[0])
            return self.made[key[:k] + (self.force[1],) + key[k + 1 :]].value(p)
        far = self.made[key].value(p)
        for other, piece in self.made.items():
            if other != key:
                gap = max(near for a, b, (_, near) in zip(key, other, seen) if a is not b)
                if gap < abs(far):
                    far = math.copysign(min(abs(far), max(gap, abs(piece.value(p)))), far)
        return far

    def faces(self):
        return [s for piece in self.made.values() for s in blends.faces(piece)]

    def beside(self, draw, steps):
        for piece in self.made.values():
            yield from solid.beside(piece, draw, steps)

    def highest(self, way):
        return max(solid.highest(piece, way) for piece in self.made.values())


class Region:
    """What lies between the old and the new surface of a wall, when it is not decided."""

    def __init__(self, wall, limits):
        self.wall, self.box = wall, limits

    def gap(self, p):
        return self.wall.gap(p)


class Draft:
    """What a draft makes of the pieces from before it."""

    def __init__(self, body, step):
        self.before, self.zones, self.walls, self.why = body.actions, [], [], None
        self.actions, self.fine = body.actions, 10 * body.sure
        self.wide = solid.grown(body.box(), 4 * math.dist(*body.box()))
        self.box, self.span = body.box(), body.span
        found, self.skin = False, None
        try:
            if body.lost():
                raise Unsaid("nothing of the part is decided")
            self.skin = skin = shells.Skin(body)
            sure, maybe = skin.named(step["faces"])
            if len(maybe) > len(sure):
                raise Unsaid("it is not clear which faces are named")
            self.find(skin, sure, step)
            # From here on it is known which walls lean, and only what they pass over may change.
            found = True
            limits = [self.near(face) for wall in self.walls for face in wall.named]
            self.box = self.span = solid.around(*limits)
            self.tilt(body, skin)
        except Unsaid as error:
            self.why, self.actions = str(error), self.before
            self.zones = [Region(wall, self.wide) for wall in self.walls] if found else [blends.Ball(
                tuple((a + b) / 2 for a, b in zip(*self.wide)), math.dist(*self.wide))]
            self.box, self.span = self.wide, solid.grown(body.span, 4 * math.dist(*body.span))

    def near(self, face):
        limits = solid.around(*face.boxes)
        return solid.grown(limits, 0.1 * math.dist(*limits))

    # Which faces?

    def find(self, skin, sure, step):
        """The walls that are named, and those that carry on smoothly from them."""
        by_surface, found, todo = {}, [], []

        def add(sheet, side, face):
            key = id(sheet), side
            if key not in by_surface:
                wall = by_surface[key] = Wall(sheet, side, step)
                faces = skin.faces(sheet, side)
                if faces is None:
                    raise Unsaid("the faces on the surface of a wall are not told apart")
                wall.others = list(faces)
                self.walls.append(wall)
            wall = by_surface[key]
            if any(face is one for one in wall.named):
                return
            wall.named.append(face)
            wall.others = [one for one in wall.others if one is not face]
            todo.append((wall, face))

        def one_of(sheet, side, spot):
            faces = skin.faces(sheet, side)
            here = [face for face in faces or [] if face.has(spot)]
            if len(here) != 1:
                raise Unsaid("the faces beside a wall are not told apart")
            return here[0]

        for face in sure:
            # All that are no wall are refused, also when another one is not decided.
            Wall(face.sheet, face.side, step)
        for face in sure:
            spot = face.point if isinstance(face, shells.OneOf) else None
            add(face.sheet, face.side, face if spot is None else one_of(face.sheet, face.side, spot))
        while todo:
            wall, face = todo.pop()
            for seam in wall.sheet.seams:
                if abs(seam.angle - math.pi) > SMOOTH:
                    continue
                for a, b in itertools.permutations(seam.rays):
                    if a.sheet is not wall.sheet or a.side != wall.side or not face.has(self.into(seam, a, skin)):
                        continue
                    try:
                        Wall(b.sheet, b.side, step)
                    except Impossible:
                        raise Unsaid("a tilted wall carries on smoothly into a face that cannot be tilted") from None
                    add(b.sheet, b.side, one_of(b.sheet, b.side, self.into(seam, b, skin)))
        for wall in self.walls:
            # Faces that look the other way on the same surface do not lean either.
            wall.others += [face for side in wall.sheet.sides if side != wall.side for face in skin.faces(wall.sheet, side) or [None]]
            if None in wall.others:
                raise Unsaid("the faces on the surface of a wall are not told apart")
            told = (isinstance(face, shells.Band) or face.outline and wall.old.kind == "plane" for face in wall.named + wall.others)
            if wall.others and not all(told):
                raise Unsaid("the faces on a round wall are not told apart")

    def into(self, seam, ray, skin):
        """A point of a face right beside its edge."""
        size = min(1e-3 * (seam.high - seam.low) * (seam.curve.spot[0] if seam.curve.round else 1), 1e6 * self.fine)
        spot = seam.curve.view.place(go(seam.curve.spot, max(size, 100 * self.fine), ray.way), seam.middle())
        return (ray.sheet.feet(spot) or [spot])[0]

    # The new pieces.

    def tilt(self, body, skin):
        if any(what in ("fillet", "chamfer", "unequal_chamfer", "shell") for what, _ in self.before):
            self.blended(body, skin)
        self.actions = [(what, self.leaning(made, body)) for what, made in self.before]
        out = body.now()
        out.actions = self.actions
        out.size = max(body.size, *(abs(c) for piece in out.pieces() for q in solid.span(piece) for c in q))
        for what, made in self.actions:
            for piece in made if isinstance(made, list) else ():
                if getattr(piece, "gone", False):
                    raise Impossible("nothing is left of a face")
        new = shells.Skin(out)
        if new.thin:
            raise Unsaid("two surfaces are too close to each other")
        self.compare(skin, new)
        self.told_apart(out)

    def blended(self, body, skin):
        """A wall beside a round or a chamfer has no meaning, and a hollow has its own walls. What is added or cut after the shell can lean as if there
        was none."""
        hollows = [k for k, (what, _) in enumerate(self.before) if what == "shell"]
        for piece in (piece for k in range(max(hollows, default=-1) + 1) for piece in body.pieces(k)):
            for s in blends.faces(piece):
                if any(same(s, wall.old, self.fine) and any(solid.meet(solid.grown(b, self.fine), self.reach(wall)) for b in s.boxes) for wall in self.walls):
                    raise Unsaid("a wall of a part that is hollow")
        plain = [s for what, made in self.before if isinstance(made, list) for piece in made for s in blends.faces(piece)]
        for what, made in self.before:
            if what not in ("fillet", "chamfer", "unequal_chamfer"):
                continue
            # Its pieces also end at the faces beside it, which are no blend.
            theirs = [s for piece in made.pieces() for s in blends.faces(piece) if not any(same(s, one, self.fine) for one in plain)]
            for wall in self.walls:
                for seam in wall.sheet.seams:
                    for ray in seam.rays:
                        s = ray.sheet.surface
                        if ray.sheet is not wall.sheet and any(same(s, one, self.fine) for one in theirs) and not any(
                                ray.sheet is other.sheet for other in self.walls):
                            raise Unsaid("a wall beside a blend")

    def leaning(self, made, body):
        if not isinstance(made, list):
            if hasattr(made, "items"):
                copies = type(made)((what, self.leaning(one, body)) for what, one in made.items)
                return copies
            return made
        out = solid.Pieces(self.one(piece, body) for piece in made)
        if all(a is b for a, b in zip(out, made)):
            return made
        out.zones = made.zones
        return out

    def one(self, piece, body):
        """The same piece, with the sides that lean."""
        base, motion = (piece.base, piece.motion) if isinstance(piece, solid.Moved) else (piece, None)
        found = {}
        for k, s in enumerate(blends.faces(piece)):
            for wall in self.walls:
                if same(s, wall.old, self.fine) and solid.meet(solid.grown(s.boxes[0], self.fine), self.reach(wall)):
                    found[k] = wall
        if not found:
            return piece
        if type(base) not in (solid.Extrusion, Leaning):
            raise Unsaid("a wall that no extrusion makes")
        back = motion.inverse() if motion else None
        count, split, before = len(blends.faces(base)) - 2, [], {}
        if type(base) is Leaning:
            # Other sides of it lean already. This works for sides, and not for an end that leans.
            base, before = base.base, base.surfaces
            count = len(blends.faces(base)) - 2
            if len(blends.faces(piece)) != count + 2 or max(found) >= count:
                raise Unsaid("an end of a part that leans already")
        for wall in found.values():
            if wall.others and wall not in split:
                split.append(wall)
        if len(split) > 6:
            raise Unsaid("too many walls of which only some faces lean")
        low, high = body.box()
        tops = [dot(minus(q, (piece.motion.point(base.origin) if motion else base.origin)), motion.way(base.z) if motion else base.z)
                for q in itertools.product(*zip(low, high))]
        more = 0.01 * (max(tops) - min(tops)) + max(map(self.rise, self.walls))
        made = {}
        for key in itertools.product((True, False), repeat=len(split)):
            lean = {k: wall for k, wall in found.items() if wall not in split or key[split.index(wall)]}
            if not lean and not before:
                made[key] = base
                continue
            new = {k: wall.new.moved(back) if back else wall.new for k, wall in lean.items()}
            made[key] = Leaning(base, before | {k: s for k, s in new.items() if k < count}, [new.get(count), new.get(count + 1)],
                                (min(tops) - more, max(tops) + more))
        if split:
            out = {key: solid.Moved(one, motion) if motion else one for key, one in made.items()}
            return Partly(split, out)
        [one] = made.values()
        return solid.Moved(one, motion) if motion else one

    def rise(self, wall):
        """How far the new surface can come out of the part as it was, straight across the old one."""
        turn = abs(dot(wall.new.way, wall.old.way)) if wall.old.kind == "plane" else wall.new.shape[2][1]
        spots = (q for face in wall.named for b in face.boxes for q in itertools.product(*zip(*b)))
        return max(abs(wall.new.far(q)) for q in spots) / max(turn, 1e-3)

    def reach(self, wall):
        """What is far from every face of a wall need not lean."""
        limits = solid.around(*(b for face in wall.named for b in face.boxes))
        return solid.grown(limits, 1e-6 * math.dist(*limits) + 2 * self.fine)

    # Is it right?

    def compare(self, old, new):
        """Every edge of the old part has to be there in the new one, between the same two faces, and no other."""

        def label(skin, sheet, side, spot, fresh):
            s = sheet.surface
            for k, wall in enumerate(self.walls):
                if fresh and same(s, wall.new, 10 * self.fine):
                    return "leans", k, 1 if (s.far(at(wall.home, (1.0, wall.new.way))) > 0) is (side > 0) else -1
                if not fresh and sheet is wall.sheet and wall.named_at(spot)[0]:
                    way = wall.new.way if s.kind == "plane" else None
                    return "leans", k, 1 if way and (s.far(at(wall.home, (1.0, way))) > 0) is (side > 0) else -1
            for k, one in enumerate(self.known):
                if same(s, one, 10 * self.fine):
                    return "stays", k, side * (1 if s.kind != "plane" or dot(s.way, one.way) > 0 else -1)
            self.known.append(s)
            return "stays", len(self.known) - 1, side

        def told(skin, fresh):
            edges, bent = Counter(), set()
            for seam in skin.seams:
                spots = [self.into(seam, ray, skin) for ray in seam.rays]
                ends = [label(skin, ray.sheet, ray.side, spot, fresh) for ray, spot in zip(seam.rays, spots)]
                if abs(seam.angle - math.pi) <= SMOOTH and all(name[0] == "leans" for name in ends) and len({
                        self.walls[name[1]].old.kind for name in ends} | {"plane"}) == 2:
                    # A flat and a round wall that touch still do, and nobody looks for that edge again.
                    continue
                edges[frozenset(name[:2] if self.round(name) else name for name in ends), seam.angle < math.pi] += 1
            for one in skin.crosses:
                pair = []
                for sheet in (one.a, one.b):
                    pair.append(label(skin, sheet, 1, one.spots[0], fresh)[:2])
                bent.add(frozenset(pair))
            return edges, bent

        self.known = []
        if old.odd or new.odd:
            for skin, fresh in (old, False), (new, True):
                for seam in skin.odd:
                    spot = seam.curve.place(seam.middle())
                    if any(wall.gap(spot) <= 100 * self.fine for wall in self.walls):
                        raise Unsaid("an edge beside a wall is not decided")
        (edges, bent), (after, other) = told(old, False), told(new, True)
        loose = {pair for pair in bent | other}
        plain = lambda found: Counter({key: n for key, n in found.items() if frozenset(name[:2] for name in key[0]) not in loose})
        curved = lambda found, more: {pair for pair in loose if pair in more or any(frozenset(name[:2] for name in key[0]) == pair for key in found)}
        if plain(edges) != plain(after) or curved(edges, bent) != curved(after, other):
            raise Unsaid("a neighbour of a wall would have to be carried on in another way")

    def round(self, name):
        return name[0] == "leans" and self.walls[name[1]].old.kind != "plane"

    def told_apart(self, body):
        """Between the faces of a surface that lean and those that do not, nothing may change where one goes over into the other."""
        draw = random.Random(1)
        pieces = [piece for piece in body.pieces() if isinstance(piece, Partly)]
        for wall in self.walls:
            if not wall.others:
                continue
            for _ in range(TRIES):
                spots = [self.somewhere(draw, draw.choice(faces)) for faces in (wall.named, wall.others)]
                if None in spots:
                    continue
                a, b = spots
                for _ in range(50):
                    m = tuple((c + d) / 2 for c, d in zip(a, b))
                    a, b = (m, b) if wall.named_at(m)[0] else (a, m)
                # Anywhere between the old and the new surface.
                foot = (wall.new_foot(a) or a)
                p = at(a, (draw.random(), minus(foot, a)))
                seen = []
                for lean in (True, False):
                    for piece in pieces:
                        piece.force = wall, lean
                    seen.append(body.inside(p))
                for piece in pieces:
                    piece.force = None
                if seen[0] is not seen[1]:
                    raise Unsaid("a face that leans goes over into one that does not")

    def somewhere(self, draw, face):
        """A point of a face."""
        s = face.sheet.surface
        if isinstance(face, shells.Band):
            t, turn = draw.uniform(face.low, face.high), draw.uniform(0, TURN)
            see = blends.Around(s.origin, s.way)
            _, a, b = s.shape
            return see.place(go(a, t, b), turn)
        q = inner((*face.outline, ()), draw, 0.0)
        return q and face.view.place(q, 0.0)

    # What a body asks of a step.

    def pieces(self):
        return [self]

    def lacking(self, piece):
        return None if piece is self else self

    def faces(self):
        """The pieces that lean have them."""
        return []

    def value(self, p):
        """How deep a point is where the draft may change something."""
        return max((-wall.gap(p) for wall in self.walls), default=0.0)

    def apply(self, p, far):
        if not self.zones:
            return far
        near = min(zone.gap(p) for zone in self.zones)
        return math.copysign(max(0.0, min(near, abs(far))), far)

    def beside(self, draw, steps):
        """Points on both sides of the new faces and of the old ones."""
        for wall in self.walls:
            for face in wall.named:
                for step in steps:
                    if (spot := self.somewhere(draw, face) if face.outline or isinstance(face, shells.Band) else None) is None:
                        continue
                    for foot, s in (spot, wall.old), (wall.new_foot(spot), wall.new):
                        if foot:
                            way = normal(s, foot)
                            yield from (at(foot, (k * step, way)) for k in (1, -1))


def same(a, b, fine):
    """Do two faces lie on one surface?"""
    if a.kind != b.kind:
        return False
    if a.kind == "ruled":
        return a.marks == b.marks
    return a.degree == b.degree and all(abs(b.far(p)) <= fine for p in a.spots())
