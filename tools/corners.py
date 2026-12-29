"""Analytic parts whose fillets meet at corners, run into something, use up a face, or follow an earlier fillet.

Every volume, area and box follows from the dimensions, with no kernel. Where a ball rolls along the crease between two
earlier fillets, they are an integral along the way of its middle, exact but for rounding. docs/protocol.md says what a
fillet does at each of these corners. The test points stand at the corners themselves."""

import itertools
import math

from features import CORNER, FILLET, P, outline, polygon
from parts import Part
from shapes import PLACES, Outline, Place, circle, cross, dot, go
from suites import CORNER_FAMILIES

UP, DOWN = (0, 0, 1), (0, 0, -1)
X, Y = (1, 0, 0), (0, 1, 0)
WAYS = ((1, 0), (-1, 0), (0, 1), (0, -1))
# For radius 1: how far the middle of the area that a fillet takes from a square corner is from its two sides, the area that it
# saves on each mm, and what two of them have in common where they meet at a square corner.
MIDDLE, SAVED, SHARED = (10 - 3 * P) / (12 - 3 * P), 2 - P / 2, 5 / 3 - P / 2
# How far a ball in a corner of three square faces leaves the sharp corner behind.
BALL = math.sqrt(3) - 1


def line(r, long):
    """Volume and area that a fillet takes along a straight edge between two square faces, without its ends."""
    return CORNER * r * r * long, SAVED * r * long


def ring(r, a, way):
    """The same around a quarter of a circle of radius `a`. The fillet is outside of that circle (1) or inside (-1)."""
    patch = (P / 2) ** 2 * r * (a + way * (1 - 2 / P) * r)
    flat = P / 4 * abs((a + way * r) ** 2 - a * a)
    return CORNER * r * r * (a + way * MIDDLE * r) * P / 2, flat + P / 2 * a * r - patch


def meet(r, way):
    """What two fillets take more than their lines (1), or less (-1), where they run on until they meet at a square corner."""
    return way * SHARED * r**3, way * (3 - P) * r * r


def crease(r, a, way):
    """The same where a ball follows the crease between two earlier fillets of radius `a` until it fades out. The crease is between
    two round faces that the ball touches from inside (1) or from outside (-1). Without the straight edge that leads to it."""
    k, volume, area = a - way * r, 2 * way * a * a * r, 2 * a * r
    for t, weight in PLACES:
        # The middle of the ball is on an ellipse. The ball touches the two faces at `half` to both sides.
        g = 1 + math.sin(P / 2 * t) ** 2
        half, bend = math.acos(math.sqrt(g / 2)), 2 * way / math.sqrt(2 * g)
        sine, speed, far = math.sin(half), P / 2 * weight * r * k * math.sqrt(g), k * bend
        turn = r * bend / (k * g)
        area -= speed * 2 * (half + turn * sine)
        volume -= speed * (2 * r * half + 2 * (far + r * turn) * sine + far * turn * (half + sine * math.cos(half)))
    return volume / 3, area


def flat(r):
    """The area at an end of a fillet."""
    return 0.0, CORNER * r * r


def side_view(*points):
    return Outline(polygon(*points)["segments"])


def add(*parts):
    """The sum of pairs, each with how often it counts."""
    volume = area = 0.0
    for n, (v, a) in parts:
        volume += n * v
        area += n * a
    return volume, area


def toward(x, y=0.0):
    """The level way to the side on which (x, y) is."""
    return ((x > 0) - (x < 0), (y > 0) - (y < 0), 0)


def unit(v):
    size = math.sqrt(dot(v, v))
    return tuple(x / size for x in v)


def minus(a, b):
    return tuple(x - y for x, y in zip(a, b))


class Solid:
    """A convex solid between planes, each with the way out of it and how far out it is."""

    def __init__(self, planes):
        self.planes, self.corners = planes, []
        size = max(abs(d) for _, d in planes)
        for one in itertools.combinations(planes, 3):
            (a, p), (b, q), (c, r) = one
            ways = cross(b, c), cross(c, a), cross(a, b)
            det = dot(a, ways[0])
            if abs(det) < 1e-9:
                continue
            spot = tuple((p * x + q * y + r * z) / det for x, y, z in zip(*ways))
            if all(dot(n, spot) <= d + 1e-9 * size for n, d in planes) and all(math.dist(spot, q) > 1e-9 * size for q in self.corners):
                self.corners.append(spot)
        self.volume = self.area = 0.0
        faces = []
        for n, d in planes:
            on = [q for q in self.corners if abs(dot(n, q) - d) <= 1e-8 * size]
            faces.append(on)
            if len(on) < 3:
                continue
            middle = [0.0, 0.0, 0.0]
            for q in on:
                middle = go(middle, (1 / len(on), q))
            u = unit(minus(on[0], middle))
            v = cross(n, u)
            on = sorted(on, key=lambda q: math.atan2(dot(minus(q, middle), v), dot(minus(q, middle), u)))
            for a, b in zip(on, on[1:] + on[:1]):
                part = dot(cross(minus(a, middle), minus(b, middle)), n) / 2
                self.area += part
                self.volume += part * d / 3
        # Its edges, each with the numbers of its faces and the angle between the ways out of them.
        self.edges = {}
        for i, j in itertools.combinations(range(len(planes)), 2):
            both = [q for q in faces[i] if q in faces[j]]
            if len(both) == 2:
                self.edges[i, j] = both, math.acos(dot(planes[i][0], planes[j][0]))

    def inner(self, r):
        return Solid([(n, d - r) for n, d in self.planes])

    def rounded(self, r):
        """Volume and area with every edge rounded: of all balls of radius `r` that fit inside. Their middles fill the inner solid, so
        this is Steiner's formula."""
        inner, bend = self.inner(r), 0.0
        for (a, b), angle in inner.edges.values():
            bend += math.dist(a, b) * angle
        return (inner.volume + inner.area * r + r * r / 2 * bend + 4 / 3 * P * r**3, inner.area + r * bend + 4 * P * r * r), inner

    def nearest(self, p):
        """Its point nearest to one beyond an edge or a corner."""
        spots = list(self.corners)
        for (a, b), _ in self.edges.values():
            along = minus(b, a)
            t = dot(minus(p, a), along) / dot(along, along)
            if 0 < t < 1:
                spots.append(go(a, (t, along)))
        return min(spots, key=lambda q: math.dist(p, q))

    def rests(self, faces):
        """The corners that only these faces have, and the middles of the edges between two of them. Each with the numbers of its faces."""
        size, faces = max(abs(d) for _, d in self.planes), set(faces)
        on = [(q, {i for i, (n, d) in enumerate(self.planes) if abs(dot(n, q) - d) <= 1e-8 * size}) for q in self.corners]
        yield from ((q, sorted(some)) for q, some in on if some <= faces)
        for pair, ((a, b), _) in self.edges.items():
            if all(some <= faces for q, some in on if q in (a, b)):
                yield tuple((x + y) / 2 for x, y in zip(a, b)), pair

    def room(self):
        """The largest radius that leaves something of each edge."""
        low, high = 0.0, max(abs(d) for _, d in self.planes)
        for _ in range(50):
            r = (low + high) / 2
            low, high = (r, high) if set(self.edges) <= set(self.inner(r).edges) else (low, r)
        return low


def pyramid(base, tip):
    """The solid between a level outline, counter-clockwise, and a point above it."""
    planes = [(DOWN, -base[0][2])]
    for a, b in zip(base, base[1:] + base[:1]):
        n = unit(cross(minus(b, a), minus(tip, a)))
        planes.append((n, dot(n, tip)))
    return Solid(planes)


def misled(steps, odd, swap):
    """The same part with a corner gone wrong: with one edge left sharp, with the `odd` edges of a step, which come before its others, after
    them, and with the first two fillets in the other order."""
    found, fillets = [], [i for i, step in enumerate(steps) if step["type"] == "fillet"]
    for i in fillets:
        step, edges = steps[i], steps[i]["edges"]
        if len(edges) > 1:
            # Once the odd ones are round, one of the others names all that go on around them.
            found.append(steps[:i] + [dict(step, edges=edges[1:] if odd else edges[:-1])] + steps[i + 1 :])
        if odd:
            late = [dict(step, edges=edges[odd:]), dict(step, name="late", edges=edges[:odd])]
            found.append(steps[:i] + late + steps[i + 1 :])
    if swap and steps[fillets[0]]["radius"] != steps[fillets[1]]["radius"]:
        i, j = fillets[:2]
        found.append(steps[:i] + [steps[j], steps[i]] + steps[j + 1 :])
    return found


def case(key, group, family, variant, wrong=False):
    """A case of these families. With `wrong` it also says how some mistakes at a corner would look."""
    # The dials go through all their settings, once in the 24 groups of a family.
    number = int(group.rsplit("-", 1)[1]) // len(CORNER_FAMILIES)
    pick, flag, dial = number % 4, number // 4 % 2, number // 8 % 3
    p = Part(group, variant)
    raw, s, other = p.raw, p.s, p.raw[9] % 2
    h, w, d = (5 + raw[5] % 9) * s, 24 * s, (10 + raw[8] % 9) * s
    through, form = p.through, "lupabench.history/2"
    face = dict(type="face", direction=p.way(*UP))
    # How many edges of a step come before its others, because they are the odd ones at their ends. And whether the part is another one if the
    # first two fillets change places.
    odd, swap = 0, False

    def more(*parts):
        """`parts` are volumes with the areas, each with how often it is added."""
        volume, area = add(*parts)
        p.volume += volume
        p.area += area

    def cut(*parts):
        """Fillets that take something away. Here the areas are what they save."""
        volume, saved = add(*parts)
        more((-1, (volume, saved)))

    def fill(*parts):
        volume, saved = add(*parts)
        more((1, (volume, -saved)))

    def solid(wide, deep, high):
        """The numbers of a block."""
        return wide * deep * high, 2 * (wide * deep + (wide + deep) * high)

    def fillet(r, *edges):
        p.blend("fillet", "fillet", r, *edges)

    def between(corner, ways, r, way=-1, far=FILLET):
        """Both sides of a fillet where faces that look along `ways` met in a sharp corner. It cuts the corner off (-1) or fills it (1).
        In its middle it is `far` radii from the sharp corner."""
        out = unit(go((0, 0, 0), *((1, v) for v in ways)))
        p.beside(go(corner, (way * far * r, out)), out, 0.1 * far * r)

    def turned(axis, a, ways, up, r, side, way):
        """The same in the middle of a fillet around a quarter of a circle. `axis` is a point on the axis in the plane of the face that looks
        along `up`. The quarter is between `ways`, and the round face there looks away from the axis (1) or towards it (-1)."""
        out = unit(go((0, 0, 0), *((1, v) for v in ways)))
        between(go(axis, (a, out)), (tuple(side * x for x in out), up), r, way)

    def close(spot, out, far):
        """Both sides of a round face, so close that it has to be the one that the ball leaves. A section straight across a crease is off by
        0.2% to 3% of the radius, and a patch over a corner by more. Both hardly change the volume."""
        p.beside(spot, out, 2 * far)

    def creased(corner, ways, r, a, way, fills=False):
        """Both sides of a fillet that follows the crease between two others of radius `a`, halfway to where it fades out, and close to it
        where a section straight across the crease would be off the most. From the point where the axes of the other two meet, `corner`
        is `a` away along each of the three `ways`, of which the last is the way of the crease. `way` is as in the function `crease`."""
        one, two, up = ways
        axes = go(corner, *((-a, v) for v in ways))
        k, c = a - way * r, math.sqrt(0.5)
        ball, out = go(axes, *((k * c, v) for v in ways)), unit(go((0, 0, 0), (1, one), (1, two), (2, up)))
        # How far the crease is from it shows how much there is to see.
        gone = math.inf
        for i in range(401):
            level, high = a * math.cos(P * i / 800), a * math.sin(P * i / 800)
            gone = min(gone, math.dist(ball, go(axes, (level, one), (level, two), (high, up))))
        side = -way if fills else way
        p.beside(go(ball, (way * r, out)), tuple(side * x for x in out), 0.1 * (gone - r))

        def at(turn):
            """The point in the middle of the round face, and the way across it, when the ball has gone so far around its ellipse."""
            level, high = math.cos(turn), math.sin(turn)
            out = unit(go((0, 0, 0), (level, one), (level, two), (2 * high, up)))
            return go(axes, (k * level, one), (k * level, two), (k * high, up), (way * r, out)), out

        low, high = 0.0, P / 2
        for _ in range(60):
            turn = (low + high) / 2
            low, high = (turn, high) if dot(minus(at(turn)[0], axes), up) < 0.4 * a else (low, turn)
        spot, out = at(low)
        close(spot, tuple(side * x for x in out), 0.0015 * r)

    lo, hi = (-w / 2, -d / 2, 0), (w / 2, d / 2, h)

    if family == "peak":
        # All edges of a solid that ends in a point, or of a closed hollow. At its tip meet three, four or five.
        form, n, start = "lupabench.history/3", 3 + dial, raw[10] / 40
        base = [(10 * s * math.cos(start + 2 * P * i / n), 10 * s * math.sin(start + 2 * P * i / n), 0.0) for i in range(n)]
        if pick == 2:
            # A long one. No ball touches more than three of the faces at its tip.
            base = [(1.6 * x, y, z) for x, y, z in base]
        tip = (3 * s, 1.5 * s, h + 3 * s) if pick in (1, 3) else (0.0, 0.0, h + 3 * s)
        body = pyramid(base, tip)
        r = (0.2, 0.7)[flag] * body.room()
        (volume, area), inner = body.rounded(r)
        way, edges = 1, [dict(type="all")]
        if pick == 3:
            wall, high = 2 * s, tip[2]
            lo, hi = (-12 * s, -12 * s, -wall), (12 * s, 12 * s, high + wall)
            p.extrude("block", "new", -wall, high + wall, 24 * s, 24 * s)
            more((1, solid(24 * s, 24 * s, high + 2 * wall)))
            p.shells, way = 2, -1
            edges = [through(*(sum(c) / 2 for c in zip(*ends))) for ends, _ in body.edges.values()]
        else:
            lo, hi = (tuple(f(q[k] for q in inner.corners) + side * r for k in range(3)) for f, side in ((min, -1), (max, 1)))
        p.loft("peak", "cut" if pick == 3 else "new", (Outline(polygon(*(q[:2] for q in base))["segments"]), Place((0, 0, 0), X, Y)), tip)
        fillet(r, *edges)
        more((way, (volume, way * area)))
        sharp = list(body.corners) + [tuple((a + b) / 2 for a, b in zip(*ends)) for ends, _ in body.edges.values()]
        for corner in sharp:
            q = inner.nearest(corner)
            far, out = math.dist(corner, q), unit(minus(corner, q))
            p.beside(go(q, (r, out)), tuple(way * x for x in out), 0.1 * (far - r))
        # Close to the face at the tip, wherever the ball comes to rest there, and halfway from one such place to the next.
        for spot, faces in inner.rests(range(1, n + 1)):
            out = unit(go((0, 0, 0), *((1, body.planes[i][0]) for i in faces)))
            close(go(spot, (r, out)), tuple(way * x for x in out), 0.004 * r)
        # The height, which the volume of a flatter one could hide.
        q = inner.nearest(tip)
        p.point(pick != 3, r / 2, *q)
    elif family == "bin":
        # A pocket: its floor, its mouth and its upright edges.
        x, y, q = 0.35 * w, 0.35 * d, 0.7 * h
        size = (0.4, 0.9)[flag] * min(0.12 * d, 0.4 * q)
        corners, sides = [(i * x, j * y) for i in (-1, 1) for j in (-1, 1)], [(x, 0), (-x, 0), (0, y), (0, -y)]
        p.extrude("block", "new", 0, h, w, d)
        p.extrude("pocket", "cut", h - q, h + s, 2 * x, 2 * y)
        more((1, solid(w, d, h)), (1, (-4 * x * y * q, 4 * (x + y) * q)))
        uprights = [through(*spot, h - q / 2) for spot in corners]
        floors, mouths = ([through(*spot, z) for spot in sides] for z in (h - q, h))
        low, high, up = size * (dial != 1), size * (dial > 0), size
        if pick == 0:
            # The upright edges stay sharp.
            up = 0
            fillet(size, *floors * (low > 0), *mouths * (high > 0))
        elif pick == 1:
            odd = 4 * (high > 0)
            fillet(size, *uprights, *floors * (low > 0), *mouths * (high > 0))
        elif pick == 2:
            # The upright edges first. The later fillets go on around them, so that one edge names them all.
            low, high = (0.3, 0.6, 1)[dial] * up, (1.2, 0.6, 0.3)[dial] * up
            for r, edges in (up, uprights), (low, floors[:1]), (high, mouths[1:2]):
                fillet(r, *edges)
        else:
            # The other way round.
            up *= (0.4, 0.9)[other]
            for r, edges in (low, floors), (high, mouths):
                if r:
                    fillet(r, *edges)
            fillet(up, *uprights)
        late = pick == 3
        bottom, top = h - q + low * late, h - high * late
        if up:
            # It ends at the top face, and at the floor, unless it fades out there.
            fill((4, line(up, top - bottom)), (4 * late * ((high > 0) - (low > 0)), flat(up)))
            for i, j in corners:
                between((i, j, (bottom + top) / 2), (toward(-i), toward(0, -j)), up, 1)
        for r, z, way in ((low, h - q, 1), (high, h, -1)):
            if not r:
                continue
            around = 4 * (x + y) - 8 * up * (not late)
            (fill if way > 0 else cut)((1, line(r, around)), (4, ring(r, up, -way) if up and not late else meet(r, -way)))
            if late:
                fill((4, crease(up, r, way)))
            for i, j in sides:
                between((i, j, z), (toward(-i, -j), UP), r, way)
            for i, j in corners if up else ():
                out = toward(i), toward(0, j)
                if late:
                    ways = (*out, DOWN) if way > 0 else (toward(-i), toward(0, -j), UP)
                    creased((i, j, z), ways, up, r, way, fills=True)
                else:
                    turned((i - out[0][0] * up, j - out[1][1] * up, z), up, out, UP, r, -1, way)
        p.point(False, min(q / 4, y / 2), 0, 0, h - q / 4)
    elif family == "nook":
        # A bracket shaped like an L: its inside corner, and the edges of its ends that run into it.
        x, y, long = -0.1 * w, -0.1 * d, 0.6 * (w + d)
        size, ends, whole = (0.4, 0.9)[flag] * min(0.18 * d, 0.4 * h), 1 + (dial == 1), dial == 2
        spots = [(-w / 2, -d / 2), (w / 2, -d / 2), (w / 2, y), (x, y), (x, d / 2), (-w / 2, d / 2)]
        p.sketch("ell", "new", 0, h, polygon(*spots))
        more((1, solid(w, d, h)), (-1, (0.36 * w * d * h, 0.72 * w * d)))
        inside, a, r = through(x, y, h / 2), size, size
        tops = [through(*spot, z) for z in (h, 0)[:ends] for spot in ((0.2 * w, y), (x, 0.2 * d))]
        named, everything = [face] if whole else tops, whole and pick == 1
        if pick == 0:
            odd = 1
            fillet(r, inside, *named)
        elif pick == 1:
            # One edge of each end names the other as well.
            fillet(r, *([dict(type="all")] if whole else [inside, *tops[::2]]))
        elif pick == 2:
            a, swap = a * (0.4, 1.1)[other], True
            fillet(a, inside)
            fillet(r, *(named if whole else tops[1::2]))
        else:
            a *= (0.4, 1.1)[other]
            fillet(r, *named)
            fillet(a, inside)
        late = pick == 3
        if everything:
            ends = 2
        bottom, top = r * late * (ends == 2), h - r * late
        fill((1, line(a, top - bottom)), (-(2 - ends * late), flat(a)))
        between((x, y, (bottom + top) / 2), (X, Y), a, 1)
        around = (2 * (w + d) if whole else long) - 2 * a * (not late) - 10 * r * everything
        cut((ends, line(r, around)), (ends, meet(r, 1) if late else ring(r, a, 1)))
        if everything:
            cut((5, line(r, h)), (10, flat(r)), (10, ring(r, r, -1)))
        elif whole:
            cut((5, meet(r, -1)))
        else:
            cut((2 * ends, flat(r)))
        for z, up in ((h, UP), (0, DOWN))[:ends]:
            if late:
                fill((1, crease(a, r, -1)))
                creased((x, y, z), (X, Y, up), a, r, -1, fills=True)
            else:
                turned((x + a, y + a, z), a, (toward(-1), toward(0, -1)), up, r, -1, -1)
            between((0.2 * w, y, z), (Y, up), r)
            between((x, 0.2 * d, z), (X, up), r)
            for k in (0, 1, 2, 4, 5) if everything else ():
                i, j = spots[k]
                between((i, j, z), (X if i > -w / 2 else toward(-1), Y if j > -d / 2 else toward(0, -1), up), r, far=BALL)
    elif family == "stand":
        # A square boss on a plate: its upright edges, its foot and its top.
        q, size, many = 5 * s, (0.4, 0.9)[flag] * min(3.5 * s, 0.4 * h), 4 if dial else 1
        p.extrude("plate", "new", -4 * s, 0, w, w)
        p.extrude("boss", "join", 0, h, 2 * q, 2 * q)
        more((1, solid(w, w, 4 * s)), (1, (4 * q * q * h, 8 * q * h)))
        lo, hi = (-w / 2, -w / 2, -4 * s), (w / 2, w / 2, h)
        corners, sides = [(-q, -q), (q, -q), (q, q), (-q, q)][:many], [(-q, 0), (0, -q), (q, 0), (0, q)][: 4 if dial else 2]
        uprights = [through(*spot, h / 2) for spot in corners]
        feet, tops = [through(*spot, 0) for spot in sides], [through(*spot, h) for spot in sides] * (dial == 2)
        a, r, t = size, size, size * (dial == 2)
        if pick == 0:
            odd = many
            fillet(size, *uprights, *feet, *tops)
        elif pick == 1:
            # One edge names all that go around.
            fillet(size, *uprights, feet[-1], *tops[:1])
        elif pick == 2:
            r, t, swap = (1.6, 0.5)[other] * a, 0.5 * t, True
            for size, edges in (a, uprights), (r, feet[:1]), (t, tops[-1:]):
                if size:
                    fillet(size, *edges)
        else:
            a *= (0.4, 0.8)[other] if t else (0.5, 1.4)[other]
            fillet(r, *feet, *tops)
            fillet(a, *uprights)
        late = pick == 3
        bottom, top = r * late, h - t * late
        cut((many, line(a, top - bottom)))
        if late and not t:
            cut((many, flat(a)))
        for i, j in corners:
            between((i, j, (bottom + top) / 2), (toward(i), toward(0, j)), a)
        for r, z, way in ((r, 0, 1), (t, h, -1)):
            if not r:
                continue
            around = 2 * q * len(sides) - 2 * a * many * (not late)
            (fill if way > 0 else cut)((1, line(r, around)), (many, meet(r, way) if late else ring(r, a, way)))
            if way > 0 and many == 1:
                # Its two ends show.
                fill((-2, flat(r)))
            for i, j in sides:
                between((i, j, z), (toward(i, j), UP), r, way)
            for i, j in corners:
                out = toward(i), toward(0, j)
                if late:
                    cut((1, crease(a, r, -way)))
                    creased((i, j, z), (toward(-i), toward(0, -j), DOWN) if way > 0 else (*out, UP), a, r, -way)
                else:
                    turned((i - out[0][0] * a, j - out[1][1] * a, z), a, out, UP, r, 1, way)
    elif family == "order":
        # One corner of a block, whose three edges are rounded one after the other.
        corner, small = (-w / 2, -d / 2, h), min(h, d)
        # The way along each edge into the block, and how long it is.
        edges = [(DOWN, h), (X, w), (Y, d)]
        (one, long), (two, wide), (three, deep) = edges[dial:] + edges[:dial]
        out = [tuple(-x for x in way) for way in (one, two, three)]
        first, second, third = (through(*go(corner, (size / 2, way))) for way, size in ((one, long), (two, wide), (three, deep)))
        a = (0.4, 0.9)[flag] * 0.5 * small
        r = a * (0.3, 0.7)[other] if pick in (0, 3) else a
        p.extrude("block", "new", 0, h, w, d)
        more((1, solid(w, d, h)))
        if pick < 2:
            if pick and other:
                fillet(a, first, second, third)
            else:
                fillet(a, first)
                fillet(r, second)
            cut((1, line(a, long)), (1, line(r, wide + deep - 2 * a)), (1, ring(r, a, -1)), (2, flat(a)), (2, flat(r)))
            turned(go(corner, (a, two), (a, three)), a, (out[1], out[2]), out[0], r, 1, -1)
        elif pick == 2:
            # Two of the three, which run on until they meet.
            fillet(a, first, second)
            cut((1, line(a, long + wide)), (1, meet(a, -1)), (2, flat(a)))
            # On the edge between them, a third of the way in.
            q, n = a / 3, math.sqrt(1 - 4 / 9)
            spot, slope = go(corner, (a * (1 - n), one), (a * (1 - n), two), (q, three)), unit(go((0, 0, 0), (1, out[0]), (1, out[1])))
            p.point(True, 0.1 * q, *go(spot, (-0.2 * q, slope)))
            p.point(False, 0.05 * q, *go(spot, (0.1 * q, slope)))
        else:
            fillet(a, second, third)
            fillet(r, first)
            cut((1, line(a, wide + deep)), (1, meet(a, -1)), (1, line(r, long - a)), (1, crease(r, a, 1)), (2, flat(a)), (1, flat(r)))
            creased(corner, (out[1], out[2], out[0]), r, a, 1)
        between(go(corner, ((long + a) / 2, one)), out[1:], a if pick < 3 else r)
        between(go(corner, ((wide + a) / 2, two)), (out[0], out[2]), r if pick < 3 else a)
        if pick != 2:
            between(go(corner, ((deep + a) / 2, three)), (out[0], out[1]), r if pick < 3 else a)
    elif family == "stop":
        # An edge that runs into something: a slanted end, a wall, a post, a hole, a slot or a boss.
        r, front, tall = (0.2, 0.4, 0.7)[dial] * 4 * s, -d / 2, 5 * s

        def across(f):
            """The sum of a function of how far in from the edge a place is, over the area that a fillet takes from the square corner."""
            total = 0.0
            for t, weight in PLACES:
                turn = P / 2 * t
                total += weight * P / 2 * r * math.cos(turn) * r * (1 - math.cos(turn)) * f(r * (1 - math.sin(turn)))
            return total

        def over(f):
            """The same over how far in it goes, and over the round face."""
            total = around = 0.0
            for t, weight in PLACES:
                total += weight * r * f(r * t)
                around += weight * P / 2 * r * f(r * (1 - math.sin(P / 2 * t)))
            return total, around

        if pick == 0:
            lean = (0.45, -0.45)[flag]
            r = (0.3, 0.6)[other] * min(h, 0.7 * d)
            if dial == 1:
                # The end leans with the height.
                end = w / 2 - max(0, lean * h)
                p.draw("block", "new", -d / 2, d / 2, side_view((-w / 2, 0), (end + lean * h, 0), (end, h), (-w / 2, h)), Place((0, 0, 0), X, UP))
                section, slant = (end + w / 2 + lean * h / 2) * h, math.hypot(1, lean) * h * d
                more((1, (section * d, 2 * section + (2 * end + w + lean * h + h) * d + slant)))
            else:
                end = w / 2 - (10 * s if dial else max(0, lean * d))
                far, slant = end + lean * d, math.hypot(1, lean) * d
                if dial:
                    # A wall that stands on it.
                    p.extrude("block", "new", 0, h, w, d)
                    more((1, solid(w, d, h)))
                    p.sketch("wall", "join", h, h + tall, polygon((end, front), (w / 2, front), (w / 2, d / 2), (far, d / 2)))
                    section = (w - end - far) / 2 * d
                    more((1, (section * tall, (w - end - far + d + slant) * tall)))
                    hi = (w / 2, d / 2, h + tall)
                else:
                    p.sketch("block", "new", 0, h, polygon((-w / 2, front), (end, front), (far, d / 2), (-w / 2, d / 2)))
                    section = (w + end + far) / 2 * d
                    more((1, (section * h, 2 * section + (w + end + far + d + slant) * h)))
            long, slope = end + w / 2, math.hypot(1, lean) * (-1 if dial == 2 else 1)
            fillet(r, through(end - long / 2, front, h))
            volume = CORNER * r * r * (long + lean * MIDDLE * r)
            cut((1, (volume, 2 * long * r + lean * r * r / 2 - P / 2 * r * (long + lean * (1 - 2 / P) * r))))
            cut((1 + slope, flat(r)))
            between((end - long / 2, front, h), (toward(0, -1), UP), r)
            # Close to its end, on both sides of the face that ends it, or of the fillet.
            q = 0.1 * r
            spot = (end + lean * q, front + q, h - q)
            if dial == 2:
                p.beside(spot, unit((-1, lean, 0)), 0.1 * r)
            else:
                between((end - 0.3 * r, front, h), (toward(0, -1), UP), r)
        elif pick < 3:
            # A round one, with its middle on the edge.
            middle, q, sign = 2 * s, 4 * s, 1 if pick == 1 else -1
            p.extrude("block", "new", 0, h, w, d)
            half = P * q * q / 2
            more((1, solid(w, d, h)), (1, (sign * half * h, (P - 2) * q * h + sign * 2 * half)))
            if pick == 1:
                p.extrude("post", "join", 0, h + tall, 2 * q, x=middle, y=front)
                more((1, (2 * half * tall, 2 * P * q * tall)))
                lo, hi = (-w / 2, front - q, 0), (w / 2, d / 2, h + tall)
            else:
                p.extrude("hole", "cut", -s, h + s, 2 * q, x=middle, y=front)

            def chord(v):
                return math.sqrt(q * q - v * v)

            sides, (top, bent) = (-1, 1)[: 1 + flag], over(chord)
            fillet(r, *(through(middle + i * (q + (w / 2 - i * middle - q) / 2), front, h) for i in sides))
            for i in sides:
                long = w / 2 - i * middle
                saved = 2 * long * r - top - q * r - (P / 2 * r * long - bent)
                cut((1, (CORNER * r * r * long - across(chord), saved)), (1, flat(r)))
                cut((-sign, (0, across(lambda v: q / chord(v)))))
                between((middle + i * (q + long) / 2, front, h), (toward(0, -1), UP), r)
                near = middle + i * (q + 0.3 * r)
                between((near, front, h), (toward(0, -1), UP), r)
                if pick == 1:
                    v = 0.1 * r
                    p.beside((middle + i * chord(v), front + v, h - v), (i * chord(v) / q, v / q, 0), 0.1 * r)
            for i, j in ((0, -1), (1, 0), (-1, 0)):
                high = h / 3 if j else h + tall / 2 if pick == 1 else h / 3
                if pick == 1 or not j:
                    p.beside((middle + i * q, front + j * q + 0.1 * s * (not j) * (pick == 2), high), (sign * i, sign * j, 0), 0.05 * s)
        else:
            # A square one. It is only a little deeper than the fillet is wide.
            half, deep, sign = 2 * s, 1.1 * r, 1 if flag else -1
            p.extrude("block", "new", 0, h, w, d)
            more((1, solid(w, d, h)))
            if flag:
                p.extrude("boss", "join", h, h + tall, 2 * half, deep, y=front + deep / 2)
                more((1, (2 * half * deep * tall, 2 * (2 * half + deep) * tall)))
                hi = (w / 2, d / 2, h + tall)
            else:
                p.extrude("slot", "cut", -s, h + s, 2 * half, 2 * deep, y=front)
                more((1, (-2 * half * deep * h, 2 * deep * h - 4 * half * deep)))
            sides = (-1, 1)[: 1 + other]
            fillet(r, *(through(i * (half + w / 2) / 2, front, h) for i in sides))
            for i in sides:
                cut((1, line(r, w / 2 - half)), (1 - sign, flat(r)))
                between((i * (half + w / 2) / 2, front, h), (toward(0, -1), UP), r)
                between((i * (half + 0.3 * r), front, h), (toward(0, -1), UP), r)
            for i in (-1, 1):
                p.beside((i * half, front + deep / 2, h + tall / 2 if flag else h / 3), (sign * i, 0, 0), 0.1 * min(half, deep))
    elif family == "brink":
        # A fillet that takes 90% of a face, or all of it. `dial` 1 has the same on a hollow edge.
        share = (0.9, 1.0)[flag]
        if pick < 2:
            t = min(h, 0.7 * d)
            if dial == 1 and pick == 0:
                # The wall of a step.
                p.extrude("block", "new", 0, h, w, d)
                p.extrude("step", "join", h, h + t, w, 0.3 * d, y=-0.35 * d)
                more((1, solid(w, d, h)), (1, (0.3 * w * d * t, 2 * (w + 0.3 * d) * t)))
                hi, r = (w / 2, d / 2, h + t), share * min(t, 0.7 * d)
                fillet(r, through(0, -0.2 * d, h))
                fill((1, line(r, w)), (-2, flat(r)))
                between((0, -0.2 * d, h), (Y, UP), r, 1)
            elif dial == 1:
                # A slot with a round bottom.
                half, q = 0.25 * d, 0.6 * h
                r = share * min(half, q)
                half = r / share
                p.extrude("block", "new", 0, h, w, d)
                p.extrude("slot", "cut", h - q, h + s, 2 * w, 2 * half)
                more((1, solid(w, d, h)), (1, (-2 * half * q * w, 2 * q * w - 4 * half * q)))
                fillet(r, *(through(0, j * half, h - q) for j in (-1, 1)))
                fill((2, line(r, w)), (-4, flat(r)))
                for j in (-1, 1):
                    between((0, j * half, h - q), (toward(0, -j), UP), r, 1)
                p.beside((0, 0, h - q), UP, 0.1 * r)
            else:
                # A plate, and with `dial` 2 a square bar.
                deep = t if dial else d
                p.extrude("bar", "new", 0, t, w, deep)
                more((1, solid(w, deep, t)))
                lo, hi = (-w / 2, -deep / 2, 0), (w / 2, deep / 2, t)
                r = share * t / (1 + pick)
                edges = [(-1, 1)] if pick == 0 else [(j, i) for i in (0, 1) for j in ((-1, 1) if dial else (-1,))]
                fillet(r, *(through(0, j * deep / 2, i * t) for j, i in edges))
                cut((len(edges), line(r, w)), (2 * len(edges), flat(r)))
                for j, i in edges:
                    between((0, j * deep / 2, i * t), (toward(0, j), (DOWN, UP)[i]), r)
                p.beside((0, -deep / 2, t / 2), (0, -1, 0), 0.1 * r) if pick else None
        else:
            around, t = 10 * s, h
            if dial == 1 and pick == 2:
                # The foot of a boss.
                q, t = 5 * s, min(h, 4.5 * s)
                p.extrude("disc", "new", 0, h, 2 * around)
                p.extrude("boss", "join", h, h + t, 2 * q)
                more((1, (P * around**2 * h, 2 * P * around * (around + h))), (1, (P * q * q * t, 2 * P * q * t)))
                lo, hi, r = (-around, -around, 0), (around, around, h + t), share * t
                fillet(r, through(q, 0, h))
                fill((4, ring(r, q, 1)))
                for i, j in WAYS:
                    between((i * q, j * q, h), (toward(i, j), UP), r, 1)
            elif dial == 1:
                # A groove with a round bottom, all the way around.
                half, q, middle = min(2.5 * s, 0.6 * h), 0.6 * h, 6 * s
                r = share * half
                p.extrude("disc", "new", 0, h, 2 * around)
                more((1, (P * around**2 * h, 2 * P * around * (around + h))))
                p.extrude("groove", "cut", h - q, h + s, 2 * (middle + half))
                p.steps[-1]["profiles"][0]["profile"]["holes"] = [dict(segments=circle(middle - half, back=True))]
                more((1, (-4 * P * middle * half * q, 4 * P * middle * q)))
                lo, hi = (-around, -around, 0), (around, around, h)
                fillet(r, *(through(middle + i * half, 0, h - q) for i in (-1, 1)))
                fill((4, ring(r, middle - half, 1)), (4, ring(r, middle + half, -1)))
                for i, j in WAYS:
                    for side in (-1, 1):
                        a = middle + side * half
                        between((i * a, j * a, h - q), (toward(-side * i, -side * j), UP), r, 1)
            else:
                # A disc, whose wall is used up, and with `dial` 2 a rod, whose ends are.
                q = 0.4 * h if dial else around
                p.extrude("disc", "new", 0, h, 2 * q)
                more((1, (P * q * q * h, 2 * P * q * (q + h))))
                lo, hi = (-q, -q, 0), (q, q, h)
                r = share * (q if dial else h / (pick - 1))
                fillet(r, *(through(q, 0, z) for z in (h, 0)[: pick - 1]))
                cut((4 * (pick - 1), ring(r, q, -1)))
                for i, j in WAYS:
                    for z, up in ((h, UP), (0, DOWN))[: pick - 1]:
                        between((i * q, j * q, z), (toward(i, j), up), r)
                p.beside((0, 0, h), UP, 0.1 * q)
    elif family == "again":
        # Beside an earlier fillet, in both orders, and on the edges that it made.
        share, first = (0.9, 1.0)[flag], (0.25, 0.4, 0.7)[dial]
        if pick == 0:
            # Two edges of one face.
            t = min(h, 0.7 * d)
            p.extrude("bar", "new", 0, t, w, d)
            more((1, solid(w, d, t)))
            hi = (w / 2, d / 2, t)
            for r, z, up in (first * share * t, t, UP), ((1 - first) * share * t, 0, DOWN):
                fillet(r, through(0, -d / 2, z))
                cut((1, line(r, w)), (2, flat(r)))
                between((0, -d / 2, z), (toward(0, -1), up), r)
        elif pick == 1:
            # The two edges at the bottom of a slot.
            half, q = min(0.25 * d, 0.4 * h), 0.7 * h
            p.extrude("block", "new", 0, h, w, d)
            p.extrude("slot", "cut", h - q, h + s, 2 * w, 2 * half)
            more((1, solid(w, d, h)), (1, (-2 * half * q * w, 2 * q * w - 4 * half * q)))
            for r, j in (first * share * 2 * half, -1), ((1 - first) * share * 2 * half, 1):
                fillet(r, through(0, j * half, h - q))
                fill((1, line(r, w)), (-2, flat(r)))
                between((0, j * half, h - q), (toward(0, -j), UP), r, 1)
        elif pick == 2:
            # The foot and the upper edge of a step.
            t = min(h, 0.5 * d)
            p.extrude("block", "new", 0, h, w, d)
            p.extrude("step", "join", h, h + t, w, d / 2, y=-d / 4)
            more((1, solid(w, d, h)), (1, (0.5 * w * d * t, 2 * (w + 0.5 * d) * t)))
            hi = (w / 2, d / 2, h + t)
            for r, foot in ((first * share * t, other), ((1 - first) * share * t, not other)):
                fillet(r, through(0, 0, h + t * (not foot)))
                (fill if foot else cut)((1, line(r, w)), (-2 if foot else 2, flat(r)))
                between((0, 0, h + t * (not foot)), (Y, UP), r, 1 if foot else -1)
        else:
            # Around the end of a bar whose two upper edges are rounded.
            a = (0.3, 0.45)[flag] * min(h, d)
            r = a * (0.3, 0.7, 1)[dial]
            p.extrude("bar", "new", 0, h, w, d)
            more((1, solid(w, d, h)))
            fillet(a, *(through(0, j * d / 2, h) for j in (-1, 1)))
            fillet(r, through(w / 2, 0, h))
            cut((2, line(a, w)), (4, flat(a)), (1, line(r, 2 * h + d - 4 * a)), (2, ring(r, a, -1)), (2, flat(r)))
            between((w / 2, 0, h), (X, UP), r)
            for j in (-1, 1):
                between((-r / 2, j * d / 2, h), (toward(0, j), UP), a)
                between((w / 2, j * d / 2, (h - a) / 2), (X, toward(0, j)), r)
                turned((w / 2, j * (d / 2 - a), h - a), a, (toward(0, j), UP), X, r, 1, -1)
    else:
        raise ValueError(family)
    # A cyclic permutation of the axes keeps the order of each pair of bounds.
    out = dict(
        format="lupabench.case/1",
        history=dict(format=form, id=key, features=p.steps),
        expected=dict(
            volume=p.volume,
            area=p.area,
            bbox=dict(min=p.at(*lo), max=p.at(*hi)),
            witnesses=p.points,
            clearance=p.clear,
            shells=p.shells,
        ),
        parameters=dict(group=group, family=family, variant=variant, scale=s, pick=pick, flag=flag, dial=dial),
    )
    if wrong:
        out["wrong"] = misled(p.steps, odd, swap)
    return out
