"""Analytic parts that are finished first and then edited by their faces, in history version 3.

Each part is drawn twice by the same lines: with its old sizes for the steps before the edit, and with its
new sizes. The second gives the volume, the area, the box and the test points, by elementary geometry and with
no kernel. Its steps are kept as `rebuilt`: the same part without an edit. docs/protocol.md says what each edit
means."""

import math

from features import CHAMFER, CORNER, FILLET, P, frustum, polygon
from parts import Part
from suites import EDIT_FAMILIES, SIDES

TILT = math.sqrt(0.5)
UP = (0, 0, 1)
# Eight ways along the first two axes.
WAYS = [(math.cos(k * math.pi / 4), math.sin(k * math.pi / 4)) for k in range(8)]


def beyond(radius, off):
    """Area, arc and chord of the part of a disc behind a line that passes `off` its center."""
    half = math.acos(off / radius)
    chord = 2 * math.sqrt(radius**2 - off**2)
    return radius**2 * half - off * chord / 2, 2 * radius * half, chord


def lens(a, b, gap):
    """What two discs share: the area, and the arc of each inside the other."""
    reach = (gap**2 + a**2 - b**2) / (2 * gap)
    (one, first, _), (two, second, _) = beyond(a, reach), beyond(b, gap - reach)
    return one + two, first, second


def rolled(c):
    """What a round of radius `c` takes off an edge per length, and the same weighted twice with how far it reaches."""
    return c * c * CORNER, c**3 * (5 / 3 - P / 2)


def rimmed(area, around, corners, high, c):
    """Volume and area of a straight solid whose upper edge is rounded all along. When its outline moves in by t, it
    has area - around * t + corners * t^2 left inside: 4 for a rectangle and pi for one with rounded corners."""
    once, twice = rolled(c)
    skin = around * (high - c) + around * P * c / 2 - 2 * corners * c * c * (P / 2 - 1)
    return area * high - around * once + corners * twice, 2 * area - around * c + corners * c * c + skin


def partly(w, d, h, c, along, across):
    """The same for a block with rounds on `along` of the two upper edges along the second axis, and on `across` of the
    two along the first."""
    once, twice = rolled(c)
    arc = P * c / 2
    area = w * d + (w - along * c) * (d - across * c)
    # The walls below the rounds, and the ends of the rounds in the others.
    area += (2 - along) * (d * h - across * once) + (2 - across) * (w * h - along * once)
    area += (along * d + across * w) * (h - c + arc) - 2 * along * across * c * c * (P / 2 - 1)
    return w * d * h - (along * d + across * w) * once + along * across * twice, area


def ring(q, c):
    """Volume and area of the round at the foot of a boss, or at the mouth of a hole, of radius `q`."""
    volume = 2 * P * (c * c * (q + c / 2) - P * c * c / 4 * (q + c - 4 * c / (3 * P)))
    return volume, 2 * P * (q + c - 2 * c / P) * P * c / 2


def slope(q, c):
    """The same for a chamfer there."""
    volume, side = frustum(q, q + c, c)
    return volume - P * q * q * c, side


def case(key, group, family, variant):
    # The dials go through all their settings, once in the 24 groups of a family.
    number = int(group.rsplit("-", 1)[1]) // len(EDIT_FAMILIES)
    pick, flag, dial = number % 4, number // 4 % 2, number // 8 % 3
    before, after = Part(group, variant), Part(group, variant)
    raw, s = before.raw, before.s
    h, w, d = (5 + raw[5] % 9) * s, 24 * s, (10 + raw[8] % 9) * s
    sign = 1 if flag else -1

    def block(p, high, wide=w, deep=d, x=0, y=0, op="new", low=0, name="block"):
        """The first one is all of the part, for now."""
        p.extrude(name, op, low, high, wide, deep, x=x, y=y)
        if op == "new":
            p.volume, p.area = wide * deep * high, 2 * (wide * deep + (wide + deep) * high)
            p.lo, p.hi = (x - wide / 2, y - deep / 2, 0), (x + wide / 2, y + deep / 2, high)
            p.faces = dict(plane=6)

    def disc(p, high, radius):
        p.extrude("disc", "new", 0, high, 2 * radius)
        p.volume, p.area = P * radius**2 * high, 2 * P * radius * (radius + high)
        p.lo, p.hi = (-radius, -radius, 0), (radius, radius, high)
        p.faces = dict(plane=2, cylinder=1)

    def more(p, volume, area, **faces):
        p.volume += volume
        p.area += area
        for kind, count in faces.items():
            p.faces[kind] = p.faces.get(kind, 0) + count

    def taller(p, high):
        p.hi = (*p.hi[:2], max(p.hi[2], high))

    def boss(p, radius, low, high, x=0, y=0, top=0):
        """`top` is how far from its middle a point on its top is."""
        p.extrude("boss", "join", low, high, 2 * radius, x=x, y=y)
        more(p, P * radius**2 * (high - low), 2 * P * radius * (high - low), plane=1, cylinder=1)
        taller(p, high)
        p.walls(x, y, (low + high) / 2, radius, 1)
        p.beside((x, y + top, high), UP, 0.1 * min(radius, high - low))

    def sunk(p, circles, low, high, through=False, side=None):
        """Round holes from above, down to `low` or through all of the part. Two of them may overlap, and one may cut
        the side of the part at the low end of the first axis, `side`."""
        depth = high if through else high - low
        area, arc = sum(P * r * r for _, _, r in circles), sum(2 * P * r for _, _, r in circles)
        chord, floors, split = 0, len(circles), 0
        if side is not None:
            ((x, _, r),) = circles
            gone, curve, chord = beyond(r, x - side)
            area, arc, split = area - gone, arc - curve, 1
        if len(circles) == 2:
            (x, y, r), (u, v, q) = circles
            if math.dist((x, y), (u, v)) < r + q:
                shared, first, second = lens(r, q, math.dist((x, y), (u, v)))
                area, arc, floors = area - shared, arc - first - second, 1
        for k, (x, y, r) in enumerate(circles):
            name = "hole" if not k else "other"
            p.extrude(name, "cut", -s if through else low, high + s, 2 * r, x=x, y=y)
            for i, j in WAYS:
                spot = (x + i * r, y + j * r)
                others = [abs(math.dist(spot, c[:2]) - c[2]) for c in circles if c != (x, y, r)]
                hidden = any(math.dist(spot, c[:2]) < c[2] for c in circles if c != (x, y, r))
                if side is not None:
                    others.append(abs(spot[0] - side))
                    hidden = hidden or spot[0] < side
                # What is close to where walls meet says little.
                if not hidden and min(others, default=r) > 0.1 * r:
                    p.beside((*spot, high - depth / 2), (-i, -j, 0), 0.1 * min(r, depth))
            if not through:
                spot = max(x, side + r / 4) if side is not None else x
                room = min([r - abs(spot - x)] + ([spot - side] if side is not None else []))
                p.beside((spot, y, low), UP, 0.1 * min(room, depth))
        more(p, -area * depth, (arc - chord) * depth - (2 * area if through else 0), cylinder=len(circles))
        more(p, 0, 0, plane=split if through else floors)

    def hole(p, radius, low, high, x=0, y=0, through=False):
        sunk(p, [(x, y, radius)], low, high, through)

    def pocket(p, x0, x1, y0, y1, low, high, c=0, thin=math.inf):
        """With straight walls, and with upright corners that are rounded when `c` is not zero. `thin` is how thick the
        part is around it, where that is little."""
        wide, deep, depth = x1 - x0, y1 - y0, high - low
        x, y = (x0 + x1) / 2, (y0 + y1) / 2
        p.extrude("pocket", "cut", low, high + s, wide, deep, x=x, y=y)
        slot = y0 < -d / 2
        if slot:
            # It leaves the part at both ends, and cuts its upper face in two.
            more(p, -wide * d * depth, 2 * d * depth - 2 * wide * depth, plane=4)
            deep = d
        else:
            floor, around = wide * deep - 4 * CORNER * c * c, 2 * (wide + deep) - 8 * CORNER * c
            more(p, -floor * depth, around * depth, plane=5)
        z = (low + high) / 2
        near = 0.1 * min(wide, deep, depth, thin)
        p.beside((x0, y, z), (1, 0, 0), near)
        p.beside((x1, y, z), (-1, 0, 0), near)
        if not slot:
            p.beside((x, y0, z), (0, 1, 0), near)
            p.beside((x, y1, z), (0, -1, 0), near)
        p.beside((x, y, low), UP, near)
        if c:
            corners = [(i, j) for i in (x0, x1) for j in (y0, y1)]
            p.blend("corners", "fillet", c, *(p.through(i, j, z) for i, j in corners))
            more(p, 0, 0, cylinder=4)
            for i, j in corners:
                u, v = (1 if i == x0 else -1), (1 if j == y0 else -1)
                off = FILLET * c * TILT
                p.beside((i + u * off, j + v * off, z), (u, v, 0), 0.1 * FILLET * c)

    def upright(p, corners, c, x0=-w / 2, x1=w / 2):
        """Rounds on some of the upright edges of the block."""
        high = p.hi[2]
        p.blend("round", "fillet", c, *(p.through(i, j, high / 2) for i, j in corners))
        n = len(corners)
        lost, skin = CORNER * c * c, (P / 2 - 2) * c * high
        more(p, -n * lost * high, n * (skin - 2 * lost), cylinder=n)
        for i, j in corners:
            u, v = (1 if i > 0 else -1), (1 if j > 0 else -1)
            off = FILLET * c * TILT
            p.beside((i - u * off, j - v * off, high / 2), (u, v, 0), 0.1 * FILLET * c)

    def footed(p, q, level, c, x=0, y=0):
        """A round foot of a boss."""
        p.blend("foot", "fillet", c, p.through(x, y - q, level))
        volume, skin = ring(q, c)
        more(p, volume, skin - 2 * P * q * c - P * ((q + c) ** 2 - q * q), torus=1)
        off, near = FILLET * c * TILT, 0.1 * FILLET * c
        for i, j in SIDES:
            p.beside((x + i * (q + off), y + j * (q + off), level + off), (i, j, 1), near)
        p.clear /= 2

    def capped(p, q, low, high, c, x=0, y=0):
        """A round rim of a boss or of a disc."""
        p.blend("rim", "fillet", c, p.through(x, y - q, high))
        volume, area = rimmed(P * q * q, 2 * P * q, P, high - low, c)
        more(p, volume - P * q * q * (high - low), area - 2 * P * q * (q + high - low), torus=1)
        off, near = FILLET * c * TILT, 0.1 * FILLET * c
        for i, j in SIDES:
            p.beside((x + i * (q - off), y + j * (q - off), high - off), (i, j, 1), near)
        p.clear /= 2

    def mouthed(p, q, high, c, both=False):
        """A round mouth of a hole through the part, or both of them."""
        p.blend("mouth", "fillet", c, *(p.through(0, q, z) for z in (high, 0)[: 1 + both]))
        volume, skin = ring(q, c)
        hidden = 2 * P * q * c + P * ((q + c) ** 2 - q * q)
        more(p, -volume * (1 + both), (skin - hidden) * (1 + both), torus=1 + both)
        off, near = FILLET * c * TILT, 0.1 * FILLET * c
        for i, j in SIDES:
            for level, up in ((high, 1), (0, -1))[: 1 + both]:
                p.beside((i * (q + off), j * (q + off), level - up * off), (-i, -j, up), near)
        p.clear /= 2

    def eased(p, high, c):
        """Rounds on all twelve edges of the block. Each corner is an eighth of a ball."""
        p.blend("round", "fillet", c, dict(type="all"))
        x, y, z = w - 2 * c, d - 2 * c, high - 2 * c
        p.volume = x * y * z + 2 * c * (x * y + y * z + z * x) + P * c * c * (x + y + z) + 4 / 3 * P * c**3
        p.area = 2 * (x * y + y * z + z * x) + 2 * P * c * (x + y + z) + 4 * P * c * c
        p.faces.update(cylinder=12, sphere=8)
        for spot, outward in edges(high, (1 - TILT) * c, FILLET * c * TILT):
            p.beside(spot[1], outward, 0.1 * FILLET * c)
        p.clear /= 2

    def edges(high, *offs):
        """For each edge of the block: points that lie inwards of its middle by `offs`, and the way out there."""
        ends = [(i * w / 2, j * d / 2, k * high) for i in (-1, 0, 1) for j in (-1, 0, 1) for k in (0, 0.5, 1)]
        for x, y, z in ends:
            out = ((x > 0) - (x < 0), (y > 0) - (y < 0), (z > high / 2) - (z < high / 2))
            if sum(map(abs, out)) == 2:
                yield [tuple(p - n * off for p, n in zip((x, y, z), out)) for off in offs], out

    def bevelled(p, c, high, wide=w, deep=d):
        """Chamfers on the four upper edges of the block."""
        p.blend("bevel", "chamfer", c, dict(type="face", direction=p.way(*UP)))
        lost = (wide + deep) * c * c - 4 / 3 * c**3
        slopes = 2 * math.sqrt(2) * c * (wide + deep - 2 * c)
        top = (wide - 2 * c) * (deep - 2 * c) - wide * deep
        more(p, -lost, slopes - 2 * (wide + deep) * c + top, plane=4)
        for i, j in SIDES:
            p.beside((i * (wide - c) / 2, j * (deep - c) / 2, high - c / 2), (i, j, 1), 0.1 * CHAMFER * c)

    def coned(p, r, c, high):
        """A chamfer round the upper edge of a disc."""
        p.blend("bevel", "chamfer", c, p.through(0, r, high))
        volume, side = frustum(r, r - c, c)
        more(p, volume - P * r * r * c, side - 2 * P * r * c + P * ((r - c) ** 2 - r * r), cone=1)
        for i, j in SIDES:
            p.beside((i * (r - c / 2), j * (r - c / 2), high - c / 2), (i, j, 1), 0.1 * CHAMFER * c)

    def crossing(p, radius, z, high):
        """A hole along the first axis, through all of the part, or what is left of it below `high`."""
        a, b, c = p.axes
        frame = dict(origin=p.at(0, 0, z), x=b, y=c, z=a)
        circle = dict(type="circle", center=[0, 0], radius=radius, ccw=True)
        placed = dict(frame=frame, profile=dict(outer=dict(segments=[circle]), holes=[]))
        cut = {"type": "extrude", "operation": "cut", "from": -w, "to": w, "profiles": [placed]}
        p.add("crossing", cut)
        if high >= z + radius:
            more(p, -w * P * radius**2, 2 * P * radius * (w - radius), cylinder=1)
            return
        gone, arc, chord = beyond(radius, high - z)
        area = P * radius**2 - gone
        more(p, -w * area, w * (2 * P * radius - arc - chord) - 2 * area, cylinder=1, plane=1)

    if family == "lift":
        # The face under a boss and around a blind hole, up to their ends and past them.
        thick, high, deep = 3 * s, (1, 4, 8)[dial] * s, (0.2, 0.5, 0.6)[dial] * h
        q, share = 2 * s, (0.3, 0.9, 1, 1.4)[pick]
        by = share * high if flag else -share * deep

        def shape(p, top, stands=True, sinks=True):
            block(p, top)
            if stands:
                boss(p, thick, top, h + high, x=-6 * s)
            if sinks:
                hole(p, q, h - deep, top, x=6 * s)
            p.beside((0, 0, top), UP, 0.1 * min(abs(by), s))

        shape(before, h)
        shape(after, h + by, share < 1 or not flag, share < 1 or bool(flag))
        if share >= 1:
            # Where the boss stood, or the hole was, there is only the face now.
            x, room = (-6 * s, share * high) if flag else (6 * s, h + by)
            after.point(True, 0.1 * min(room, s), x, 0, h + by - 0.1 * min(room, s))
        before.move((0, 0, by), before.through(0, 0, h))
    elif family == "crossed":
        # The upper face goes down to a hole that runs across its way, into it and past it.
        q, z = (0.1, 0.2, 0.25)[dial] * h, 0.55 * h
        top = z + q * (1.4, 0.5, -0.5, -1.4)[pick]

        def shape(p, high):
            block(p, high)
            if high > z - q:
                crossing(p, q, z, high)
                p.beside((w / 5, 0, z - q), UP, 0.1 * q)
                for way in (-1, 1):
                    level = z if high > z + q / 4 else (high + z - q) / 2
                    reach = math.sqrt(q * q - (level - z) ** 2)
                    out = (0, -way * reach / q, (z - level) / q)
                    p.beside((w / 5, way * reach, level), out, 0.1 * q)
            p.beside((w / 4, 0.4 * d, high), UP, 0.1 * min(h - high or h, high))

        shape(before, h)
        shape(after, top)
        # Half of the time it is pushed aside as well, which changes nothing about a flat face.
        before.move((flag * 2 * s, 0, top - h), before.through(0, 0.4 * d, h))
    elif family == "terrace":
        # The lower or the upper one of two steps, up to the level of the other.
        rise, share = (1, 4, 8)[dial] * s, (0.3, 0.9, 0.999, 1)[pick]

        def shape(p, low, high):
            block(p, low)
            if high > low * (1 + 1e-12):
                block(p, high, w / 2, d, x=w / 4, op="join", low=low, name="upper")
                up = high - low
                more(p, w / 2 * d * up, (w + 2 * d) * up, plane=2)
                taller(p, high)
                p.beside((0, 0, (low + high) / 2), (-1, 0, 0), 0.1 * min(up, s))
            for x, level in ((-w / 4, low), (w / 4, high)):
                p.beside((x, 0, level), UP, 0.1 * min(rise, s))

        shape(before, h, h + rise)
        level = lambda a, b: a + share * (b - a) if share < 1 else b
        if flag:
            shape(after, level(h, h + rise), h + rise)
            before.move((0, 0, share * rise), before.through(-w / 4, 0, h))
        else:
            shape(after, h, level(h + rise, h))
            before.move((0, 0, -share * rise), before.extreme(*UP))
    elif family == "leaning":
        # A face between leaning ones gets smaller or larger as it moves.
        lean, share = (0.05, 0.2, 0.4, -0.3)[pick], (1.5, 0.5, 1.02)[dial]
        r = 10 * s

        def shape(p, high):
            reach = math.hypot(1, lean)
            if flag:
                a, b, c = p.axes
                top = w / 2 - lean * high
                outer = polygon((-w / 2, 0), (w / 2, 0), (top, high), (-top, high))
                p.sketch("wedge", "new", -d / 2, d / 2, outer)
                p.steps[-1]["profiles"][0]["frame"].update(x=a, y=c, z=[-n for n in b])
                front = (w / 2 + top) * high
                p.volume, p.area = front * d, 2 * front + (w + 2 * top + 2 * high * reach) * d
                p.faces, side = dict(plane=6), w / 2
                p.lo, p.hi = (-max(side, top), -d / 2, 0), (max(side, top), d / 2, high)
                ways = SIDES[:2]
            else:
                top = r - lean * high
                p.turn("cone", "new", polygon((0, 0), (r, 0), (top, high), (0, high)), 0.0, math.tau)
                p.volume, wall = frustum(r, top, high)
                p.area, side = wall + P * (r * r + top * top), r
                p.faces = dict(plane=2, cone=1)
                p.lo, p.hi = [(way * max(r, top), way * max(r, top), z) for way, z in ((-1, 0), (1, high))]
                ways = SIDES
            # Near enough to the wall to notice one that leans the other way, even a little.
            near = min(0.1 * min(top, high), 0.3 * abs(lean) * high)
            for level in (0.2 * high, 0.9 * high):
                at = side - lean * level
                for i, j in ways:
                    p.beside((i * at, j * at, level), (i, j, lean), near)
            p.beside((0, 0, high), UP, 0.1 * min(top, high, abs(share - 1) * h))

        shape(before, h)
        shape(after, share * h)
        before.move((0, 0, (share - 1) * h), before.extreme(*UP))
    elif family == "bevelled":
        # A chamfer stays in its plane, so it gets wider or narrower, unless it is named as well.
        c, r = (0.3, 1, 2)[dial] * s, 5 * s
        by = c * (0.5, -0.5, -1.5 if dial == 2 else -1, 2)[pick]

        def shape(p, high, c):
            block(p, high) if flag else disc(p, high, r)
            if c:
                bevelled(p, c, high) if flag else coned(p, r, c, high)
            for i, j in SIDES if not c else ():
                x, y = (i * w / 2, j * d / 2) if flag else (i * r, j * r)
                near = 0.1 * abs(by)
                p.point(True, near, x - i * near, y - j * near, high - near)
            p.beside((0, 0, high), UP, 0.1 * abs(by))

        shape(before, h, c)
        kept = 0 if pick == 2 else c if pick == 3 else c + by
        shape(after, h + by, kept)
        named = [before.extreme(*UP)]
        if pick == 3:
            if flag:
                named += [before.through(i * (w - c) / 2, j * (d - c) / 2, h - c / 2) for i, j in SIDES]
            else:
                named.append(before.through(r - c / 2, 0, h - c / 2))
        before.move((0, 0, by), *named)
    elif family == "rims":
        # Rounds beside a moved face go with it and keep their radius.
        factor = (0.6, 1.5, 0.9, 3)[raw[9] % 4]
        side = flag and pick != 3
        wide, top = (factor * w, h) if side else (w, factor * h)
        r = 10 * s
        c = (0.1, 0.5, 0.9)[dial] * min(w, wide, d, h, top) / 2

        def shape(p, wide, high):
            x = (wide - w) / 2
            x0, x1 = -w / 2, wide - w / 2
            if pick == 3:
                disc(p, high, r)
            else:
                block(p, high, wide, x=x)
            corners = [(i, j) for i in (x0, x1) for j in (-d / 2, d / 2)]
            outward = lambda i, j: (1 if i == x1 else -1, 1 if j > 0 else -1)
            off, near = FILLET * c * TILT, 0.1 * FILLET * c
            level = high - off
            if pick == 0:
                # All twelve edges. Each corner is an eighth of a ball.
                p.blend("round", "fillet", c, dict(type="all"))
                a, b, e = wide - 2 * c, d - 2 * c, high - 2 * c
                p.volume = a * b * e + 2 * c * (a * b + b * e + e * a) + P * c * c * (a + b + e) + 4 / 3 * P * c**3
                p.area = 2 * (a * b + b * e + e * a) + 2 * P * c * (a + b + e) + 4 * P * c * c
                p.faces.update(cylinder=12, sphere=8)
                for i, j in corners:
                    u, v = outward(i, j)
                    p.beside((i - u * off, j - v * off, high / 2), (u, v, 0), near)
            elif pick == 1:
                p.blend("round", "fillet", c, *(p.through(i, j, high / 2) for i, j in corners))
                more(p, -4 * CORNER * c * c * high, 4 * ((P / 2 - 2) * c * high - 2 * CORNER * c * c), cylinder=4)
                for i, j in corners:
                    u, v = outward(i, j)
                    p.beside((i - u * off, j - v * off, high / 2), (u, v, 0), near)
            else:
                p.blend("round", "fillet", c, dict(type="face", direction=p.way(*UP)))
                if pick == 2:
                    p.volume, p.area = rimmed(wide * d, 2 * (wide + d), 4, high, c)
                    p.faces.update(cylinder=4)
                else:
                    p.volume, p.area = rimmed(P * r * r, 2 * P * r, P, high, c)
                    p.faces.update(torus=1)
            if pick != 1:
                spots = [(i * r, j * r, i, j) for i, j in SIDES]
                if pick != 3:
                    spots = [(x1, 0, 1, 0), (x0, 0, -1, 0), (x, d / 2, 0, 1), (x, -d / 2, 0, -1)]
                for a, b, i, j in spots:
                    p.beside((a - i * off, b - j * off, level), (i, j, 1), near)
            p.beside((x, 0, high), UP, 0.1 * min(high, d))
            if pick != 3:
                p.beside((x1, 0, high / 2), (1, 0, 0), 0.1 * min(wide, high))
            else:
                p.clear /= 2
                p.beside((r, 0, (high - c) / 2), (1, 0, 0), 0.1 * min(high - c, r))

        shape(before, w, h)
        shape(after, wide, top)
        if side:
            before.move((wide - w, 0, 0), before.extreme(1, 0, 0))
        else:
            before.move((0, 0, top - h), before.extreme(*UP))
    elif family == "mouth":
        # A round at the mouth of a hole, or at the foot of a boss, goes with the wall.
        q, new = 2 * s, 2 * s * (0.5, 0.9, 1.3, 1.7)[pick]
        c, high, both = (0.1, 0.5, 0.9)[dial] * 1.2 * s, 4 * s, raw[9] % 2

        def shape(p, q):
            block(p, h)
            if flag:
                hole(p, q, 0, h, through=True)
                mouthed(p, q, h, c, both)
            else:
                boss(p, q, h, h + high)
                footed(p, q, h, c)

        shape(before, q)
        shape(after, new)
        before.resize("hole", new, before.through(0, q, h / 2 if flag else h + 0.6 * high))
    elif family == "wider":
        # A hole gets wider or narrower, until it cuts a side of the part or another hole. Or a boss does.
        q, x, gap = 2 * s, 0, 5.5 * s
        sizes = ((3, 0.4, 2.2), (3.5, 4, 3.05), (3.6, 4, 4.4), (4.5, 1, 3.3))
        new = sizes[pick][dial] * s
        if pick == 1:
            x = 3 * s - w / 2
        level, old = 0.4 * h, 3 * s if pick == 3 else q

        def shape(p, radius):
            block(p, h)
            if pick == 3:
                return boss(p, radius, h, h + 4 * s)
            circles = [(x, 0, radius)] + [(gap, 0, q)] * (pick == 2)
            sunk(p, circles, level, h, bool(flag), -w / 2 if x and radius > 3 * s else None)

        shape(before, old)
        shape(after, new)
        before.resize("hole", new, before.through(x, old, h + 2 * s if pick == 3 else 0.7 * h))
    elif family == "depth":
        # A floor or the top of a boss moves until it is flush, or breaks through.
        if dial == 2:
            high = 4 * s
            new = (0.3, 0, 1.5, 3)[pick] * high

            def shape(p, up):
                block(p, h)
                if up:
                    if flag:
                        boss(p, 3 * s, h, h + up)
                    else:
                        block(p, h + up, 6 * s, 4 * s, op="join", low=h, name="boss")
                        more(p, 24 * s * s * up, 20 * s * up, plane=5)
                        taller(p, h + up)
                        p.beside((3 * s, 0, h + up / 2), (1, 0, 0), 0.1 * min(s, up))
                        p.beside((0, 2 * s, h + up / 2), (0, 1, 0), 0.1 * min(s, up))
                        p.beside((0, 0, h + up), UP, 0.1 * min(s, up))
                else:
                    p.beside((0, 0, h), UP, 0.1 * s)

            shape(before, high)
            shape(after, new)
            before.move((0, 0, new - high), before.extreme(*UP))
        else:
            deep, new = 0.5 * h, (0.2, 0, 0.9, (1, 1.2)[dial])[pick] * h
            x, y = 4 * s, 2.5 * s

            def shape(p, deep):
                block(p, h)
                if deep >= h:
                    if flag:
                        hole(p, 2 * s, 0, h, through=True)
                    else:
                        p.extrude("pocket", "cut", -s, h + s, 2 * x, 2 * y)
                        more(p, -4 * x * y * h, 4 * (x + y) * h - 8 * x * y, plane=4)
                        for a, b, i, j in ((x, 0, -1, 0), (-x, 0, 1, 0), (0, y, 0, -1), (0, -y, 0, 1)):
                            p.beside((a, b, h / 2), (i, j, 0), 0.1 * min(y, h))
                    p.point(False, 0.1 * min(s, h), 0, 0, 0.1 * h)
                elif deep:
                    hole(p, 2 * s, h - deep, h) if flag else pocket(p, -x, x, -y, y, h - deep, h)
                else:
                    p.beside((0, 0, h), UP, 0.1 * s)

            shape(before, deep)
            shape(after, new)
            before.move((0, 0, deep - new), before.through(0, 0, h - deep))
    elif family == "walls":
        # Walls of a pocket or of a slot, alone, with its floor, or all of it.
        c, by, low = (0, 0.5, 0.9)[dial] * 2 * s, 3 * s if flag else -2 * s, 0.5 * h
        down = 0.2 * h * (pick in (0, 3))
        x0, x1, y = -4 * s, 4 * s, d if not dial else 2.5 * s
        aside = s if pick == 3 and dial else 0

        def shape(p, x0, x1, off, low):
            block(p, h)
            pocket(p, x0, x1, off - y, off + y, low, h, c)

        shape(before, x0, x1, 0, low)
        shape(after, x0 + by * (pick >= 2), x1 + by, aside, low - down)
        level = (low + h) / 2
        named = [before.through(x1, 0, level)]
        if pick in (0, 3):
            named.append(before.through(0, 0, low))
        if pick >= 2:
            named.append(before.through(x0, 0, level))
        if pick == 3 and dial:
            named += [before.through(0, way * y, level) for way in (-1, 1)]
        before.move((by, aside, -down), *named)
    elif family == "wander":
        # A hole goes to another place: beside, to where the part is thicker, over the edge, and into another hole.
        q, up, floor = (1, 2, 1.5)[dial] * s, 4 * s, 0.4 * h
        x, other = -6 * s, (-1.9 * s, 0, 1.5 * s)
        if pick == 2:
            q = 2 * s
        by = (
            (2 * s, s),
            (12 * s, -s),
            ((1, 0.3, -0.5)[dial] * s - w / 2 - x, 0),
            (other[0] - x - 0.8 * (q + other[2]), 0),
        )[pick]

        def shape(p, x, y):
            block(p, h)
            block(p, h + up, w / 2, d, x=w / 4, op="join", low=h, name="upper")
            more(p, w / 2 * d * up, (w + 2 * d) * up, plane=2)
            taller(p, h + up)
            for wall, way in ((0, -1), (w / 2, 1)):
                p.beside((wall, 0, h + up / 2), (way, 0, 0), 0.02 * w)
            circles = [(x, y, q)] + [other] * (pick == 3)
            sunk(p, circles, floor, h + up if x > 0 else h, bool(flag), -w / 2 if x - q < -w / 2 else None)

        shape(before, x, 0)
        shape(after, x + by[0], by[1])
        if math.hypot(*by) > 1.5 * q and pick != 2:
            after.point(True, 0.1 * min(q, h), x, 0, 0.7 * h)
        # The floor of a hole goes along, and stays at its height.
        named = [before.through(x, q, 0.7 * h)] + [before.through(x, 0, floor)] * (not flag)
        before.move((*by, 0), *named)
    elif family == "shifted":
        # A whole boss, with its rounded foot, its rounded rim and the hole in it.
        q, bore, high, deep, c = 3 * s, 1.2 * s, 4 * s, 2 * s, (0.1, 0.5, 0.9)[dial] * s
        x, up = -6 * s, (2 * s if dial else -s) * flag

        def shape(p, x, y, high):
            block(p, h)
            boss(p, q, h, h + high, x=x, y=y, top=1.6 * s if pick >= 2 else 0)
            if pick >= 2:
                hole(p, bore, h + high - deep, h + high, x=x, y=y)
            footed(p, q, h, c, x=x, y=y)
            if pick % 2:
                capped(p, q, h, h + high, c, x=x, y=y)

        shape(before, x, 0, high)
        shape(after, x + 11 * s, s, high + up)
        after.point(False, 0.5 * s, x, 0, h + s)
        level = h + high
        named = [before.through(x, q, h + high / 2), before.through(x, 1.6 * s, level)]
        if pick >= 2:
            named += [before.through(x, bore, level - deep / 2), before.through(x, 0, level - deep)]
        before.move((11 * s, s, up), *named)
    elif family == "filled":
        # A hole, a pocket or a slot is taken away, also one that crosses another hole.
        q, c, deep = 2 * s, (0, 0.5, 0.9)[dial] * 1.2 * s, 0.6 * h
        small, z = (0.05, 0.1, 0.14)[dial] * h, h / 2
        for p in (before, after):
            block(p, h)
        if pick == 0:
            hole(before, q, h - deep, h, through=bool(flag))
            if c:
                mouthed(before, q, h, c)
            before.delete(before.through(0, q, h - deep / 2), *[before.through(0, 0, h - deep)] * (not flag))
        elif pick < 3:
            x, y = 4 * s, d if pick == 2 else 2.5 * s
            c *= pick == 1
            pocket(before, -x, x, -y, y, h - deep, h, c)
            named = [before.through(way * x, 0, h - deep / 2) for way in (-1, 1)] + [before.through(0, 0, h - deep)]
            if pick == 1:
                named += [before.through(0, way * y, h - deep / 2) for way in (-1, 1)]
            before.delete(*named)
        else:
            hole(before, q, 0, h, through=True)
            crossing(before, small, z, h)
            if flag:
                crossing(after, small, z, h)
                before.delete(before.through(0, q, z))
                for i in (-6 * s, 0, 6 * s):
                    for j, k in SIDES:
                        after.beside((i, j * small, z + k * small), (0, -j, -k), 0.1 * small)
            else:
                hole(after, q, 0, h, through=True)
                before.delete(*(before.through(way * 6 * s, 0, z + small) for way in (-1, 1)))
                for way in (-1, 1):
                    after.point(True, 0.5 * small, way * 6 * s, 0, z)
        if pick < 3:
            for i, j in ((0, 0), (0.9 * q, 0), (0, 0.9 * q)):
                after.point(True, 0.1 * h, i, j, h - 0.1 * h)
        else:
            after.point(True, 0.1 * h, 0.4 * w, 0.4 * d, z)
        after.beside((0, 0.45 * d, h), UP, 0.1 * s)
    elif family == "bared":
        # A boss with its foot, a rib between a wall and a floor, or a step is taken away.
        c, high, thick = (0.1, 0.5, 0.9)[dial] * s, 4 * s, 3 * s
        for p in (before, after):
            block(p, h)
            if pick == 2:
                # The wall behind the rib.
                block(p, h + 10 * s, thick, d, x=(thick - w) / 2, op="join", low=h, name="wall")
                more(p, thick * d * 10 * s, 20 * s * (thick + d), plane=2)
                taller(p, h + 10 * s)
                p.beside((thick - w / 2, 0.3 * d, h + 5 * s), (1, 0, 0), 0.1 * thick)
        if pick == 0:
            boss(before, thick, h, h + high)
            footed(before, thick, h, c)
            if flag:
                capped(before, thick, h, h + high, c)
            before.delete(before.through(0, thick, h + high / 2), before.extreme(*UP))
        elif pick == 1:
            block(before, h + high, 6 * s, 4 * s, op="join", low=h, name="boss")
            ways = [(3 * s, 0), (-3 * s, 0), (0, 2 * s), (0, -2 * s)]
            before.delete(before.extreme(*UP), *(before.through(i, j, h + high / 2) for i, j in ways))
        elif pick == 2:
            long, up, root = (4, 8, 12)[dial] * s, 6 * s, thick - w / 2
            corners = [(root - s, h - s / 4), (root + long, h - s / 4), (root + long, h), (root, h + up), (root - s, h + up)]
            if flag:
                corners[3:4] = [(root + long, h + up)]
            a, b, e = before.axes
            before.sketch("rib", "join", -s, s, polygon(*corners))
            before.steps[-1]["profiles"][0]["frame"].update(x=a, y=e, z=[-n for n in b])
            named = [before.through(root + long / 4, way * s, h + up / 4) for way in (-1, 1)]
            if flag:
                named += [before.through(root + long, 0, h + up / 2), before.through(root + long / 2, 0, h + up)]
            else:
                named.append(before.through(root + long / 2, 0, h + up / 2))
            before.delete(*named)
            after.point(False, 0.2 * s, root + long / 4, 0, h + up / 4)
        else:
            rise = (1, 4, 8)[dial] * s
            block(before, h + rise, w / 2, d, x=sign * w / 4, op="join", low=h, name="upper")
            before.delete(before.extreme(*UP), before.through(0, 0, h + rise / 2))
            after.point(False, 0.1 * min(rise, s), sign * w / 4, 0, h + 0.1 * min(rise, s))
        after.beside((0, 0, h), UP, 0.1 * s)
        after.beside((w / 4, 0.3 * d, h), UP, 0.1 * s)
    elif family == "sharp":
        # Rounds and chamfers are taken away: one of several, and all.
        c, r = (0.1, 0.5, 0.9)[dial] * 2 * s, 4.5 * s
        corners = [(i * w / 2, j * d / 2) for i in (-1, 1) for j in (-1, 1)]
        for p in (before, after):
            disc(p, h, 5 * s) if (pick, flag) == (2, 0) or (pick, flag, dial) == (3, 0, 1) else block(p, h)
        near = FILLET * c * TILT / 2
        if pick == 0:
            upright(before, corners, c)
            upright(after, corners[:3], c)
            before.delete(before.through(w / 2 - (1 - TILT) * c, d / 2 - (1 - TILT) * c, h / 2))
            after.point(True, near, w / 2 - near, d / 2 - near, h / 2)
        elif pick == 1:
            edges = [(-w / 2, 0), (0, d / 2), (0, -d / 2), (w / 2, 0)]
            for p, count in ((before, 4), (after, 3)):
                p.blend("round", "fillet", c, *(p.through(i, j, h) for i, j in edges[:count]))
            after.volume, after.area = partly(w, d, h, c, 1, 2)
            more(after, 0, 0, cylinder=3)
            for i, j in edges[:3]:
                u, v = (i > 0) - (i < 0), (j > 0) - (j < 0)
                off = FILLET * c * TILT
                after.beside((i - u * off, j - v * off, h - off), (u, v, 1), 0.1 * FILLET * c)
            before.delete(before.through(w / 2 - (1 - TILT) * c, 0, h - (1 - TILT) * c))
            after.point(True, near, w / 2 - near, 0, h - near)
        elif pick == 2:
            # One face of an outline that runs on smoothly names all of it.
            if flag:
                upright(before, corners, r)
                upright(after, corners, r)
                before.blend("rim", "fillet", c, before.through(w / 2, 0, h))
                spot = (0, d / 2)
            else:
                capped(before, 5 * s, 0, h, c)
                spot = (0, 5 * s)
            before.delete(before.through(0, spot[1] - (1 - TILT) * c, h - (1 - TILT) * c))
            for way in (-1, 1):
                after.point(True, near, 0, way * (spot[1] - near), h - near)
        elif flag:
            eased(before, h, c)
            before.delete(*(before.through(*spot) for (spot,), _ in edges(h, (1 - TILT) * c)))
            for i, j in corners:
                u, v = (i > 0) - (i < 0), (j > 0) - (j < 0)
                for level in (near, h / 2, h - near):
                    after.point(True, near, i - u * near, j - v * near, level)
        else:
            if dial == 0:
                bevelled(before, c, h)
                named = [(i * (w - c) / 2, j * (d - c) / 2) for i, j in SIDES]
            elif dial == 1:
                coned(before, 5 * s, c, h)
                named = [(0, 5 * s - c / 2)]
            else:
                before.blend("bevel", "chamfer", c, before.through(w / 2, 0, h))
                named = [((w - c) / 2, 0)]
            before.delete(*(before.through(i, j, h - c / 2) for i, j in named))
            i, j = named[0]
            out = c / 2 - near
            after.point(True, near, i + out * (i > 0), j + out * (j > 0) * (i == 0), h - near)
        after.beside((0, 0, h), UP, 0.1 * s)
    elif family == "rounder":
        # Rounds get another radius: one, an outline that runs on smoothly, and all twelve of a block.
        c, r = 1.2 * s, 4 * s
        new = (0.25, 1.5, 1.2)[dial] * c
        corners = [(i * w / 2, j * d / 2) for i in (-1, 1) for j in (-1, 1)]
        slant = (1 - TILT) * c

        def shape(p, c):
            if pick == 0:
                block(p, h)
                upright(p, corners[:3], 1.2 * s)
                upright(p, corners[3:], c)
            elif pick == 1:
                block(p, h)
                upright(p, corners, r)
                area, around = w * d - 4 * CORNER * r * r, 2 * (w + d) - 8 * CORNER * r
                p.blend("rim", "fillet", c, p.through(w / 2, 0, h))
                p.volume, p.area = rimmed(area, around, P, h, c)
                more(p, 0, 0, cylinder=4, torus=4)
                # The rounds of the upright edges end below it.
                p.points, p.clear = [], math.inf
                off = FILLET * c * TILT
                for x, y, i, j in ((w / 2, 0, 1, 0), (-w / 2, 0, -1, 0), (0, d / 2, 0, 1), (0, -d / 2, 0, -1)):
                    p.beside((x - i * off, y - j * off, h - off), (i, j, 1), 0.1 * FILLET * c)
                for x, y in corners:
                    i, j = (1 if x > 0 else -1), (1 if y > 0 else -1)
                    reach = (r - off) * TILT - r
                    p.beside((x + i * reach, y + j * reach, h - off), (i * TILT, j * TILT, 1), 0.1 * FILLET * c)
                p.clear /= 2
            elif pick == 2 and flag:
                disc(p, h, 5 * s)
                capped(p, 5 * s, 0, h, c)
            elif pick == 2:
                block(p, h)
                boss(p, 2 * s, h, h + 4 * s)
                footed(p, 2 * s, h, c)
            else:
                block(p, h)
                eased(p, h, c)

        shape(before, c)
        shape(after, new)
        if pick == 0:
            named = [before.through(w / 2 - slant, d / 2 - slant, h / 2)]
        elif pick == 1:
            reach = (r - slant) * TILT - r
            spot = (w / 2 + reach, d / 2 + reach) if flag else (w / 2 - slant, 0)
            named = [before.through(*spot, h - slant)]
        elif pick == 2:
            named = [before.through(0, 5 * s - slant, h - slant) if flag else before.through(0, 2 * s + slant, h + slant)]
        else:
            named = [before.through(*spot) for (spot,), _ in edges(h, slant)]
        before.resize("fillet", new, *named)
    elif family == "bevels":
        # Chamfers get another size: on a straight edge, round a disc or a hole, on four edges, and at a foot.
        c = 1.2 * s
        new = (0.25, 1.5, 1.2)[dial] * c

        def shape(p, c):
            if pick == 1 and flag:
                disc(p, h, 5 * s)
                return coned(p, 5 * s, c, h)
            block(p, h)
            if pick == 0:
                p.blend("bevel", "chamfer", c, p.through(sign * w / 2, 0, h))
                more(p, -c * c / 2 * d, (math.sqrt(2) - 2) * c * d - c * c, plane=1)
                for y in (-0.4 * d, 0, 0.4 * d):
                    p.beside((sign * (w - c) / 2, y, h - c / 2), (sign, 0, 1), 0.1 * CHAMFER * c)
            elif pick == 2:
                bevelled(p, c, h)
            else:
                q = 2 * s
                if pick == 1:
                    hole(p, q, 0, h, through=True)
                else:
                    boss(p, q, h, h + 4 * s)
                p.blend("bevel", "chamfer", c, p.through(0, q, h))
                volume, side = slope(q, c)
                way = -1 if pick == 1 else 1
                more(p, way * volume, side - 2 * P * q * c - P * ((q + c) ** 2 - q * q), cone=1)
                for i, j in SIDES:
                    spot = (i * (q + c / 2), j * (q + c / 2), h + way * c / 2)
                    p.beside(spot, (way * i, way * j, 1), 0.1 * CHAMFER * c)

        shape(before, c)
        shape(after, new)
        if pick == 0:
            spots = [(sign * (w - c) / 2, 0, h - c / 2)]
        elif pick == 2:
            spots = [(i * (w - c) / 2, j * (d - c) / 2, h - c / 2) for i, j in SIDES]
        elif pick == 3:
            spots = [(0, 2 * s + c / 2, h + c / 2)]
        else:
            spots = [(0, 5 * s - c / 2 if flag else 2 * s + c / 2, h - c / 2)]
        before.resize("chamfer", new, *(before.through(*spot) for spot in spots))
    # The last family, "later", has a kind of part for each pick.
    elif pick == 0:
        # A step after the edit: more of an earlier hole, or the other half of the part.
        q, x, by = 1.5 * s, 3 * s - w / 2, (0.4, -0.3, -0.5)[dial] * (h if flag else s)
        block(before, h)
        hole(before, q, 0, h, x=x, through=True)
        before.move((0, 0, by), before.extreme(*UP))
        if flag:
            before.mirror("half", [], (w / 2, 0, 0), (1, 0, 0))
            block(after, h + by, 2 * w, x=w / 2)
            spots = (x, w - x)
        else:
            before.row("holes", ["hole"], ((6 * s, 0, 0), 4))
            block(after, h + by)
            spots = [x + 6 * s * i for i in range(4)]
        for i in spots:
            after.extrude("hole", "cut", -s, h + abs(by) + s, 2 * q, x=i)
            more(after, -P * q * q * (h + by), 2 * P * q * (h + by - q), cylinder=1)
            after.walls(i, 0, (h + by) / 2, q, -1)
        after.beside((0, 0.4 * d, h + by), UP, 0.1 * min(abs(by), s))
    elif pick == 1:
        # One of several equal holes or bosses goes, which leaves the others alone.
        q, count, gone = 1.5 * s, 4, (0, 2, 3)[dial]
        x, way = 3 * s - w / 2, 1 if flag else -1
        block(before, h)
        block(after, h)
        spots = [x + 6 * s * i for i in range(count)]
        if flag:
            boss(before, q, h, h + 2 * s, x=x)
        else:
            hole(before, q, 0, h, x=x, through=True)
        before.row("more", ["boss" if flag else "hole"], ((6 * s, 0, 0), count))
        for i in spots:
            if i == spots[gone]:
                after.point(not flag, 0.5 * s, i, 0, h + way * s)
                continue
            if flag:
                boss(after, q, h, h + 2 * s, x=i)
            else:
                hole(after, q, 0, h, x=i, through=True)
        spot = spots[gone]
        before.delete(before.through(spot, q, h + way * s), *[before.through(spot, 0, h + 2 * s)] * flag)
    elif pick == 2:
        # A tray gets a higher rim or a thicker floor.
        t, by = (0.05, 0.2, 0.4)[dial] * h, (0.5 * h if flag else h / 4)
        block(before, h)
        before.shell(t, before.extreme(*UP))
        low = 0 if flag else -by
        block(after, h - low + by * flag)
        after.steps[-1].update({"from": low, "to": h + by * flag})
        after.lo, after.hi = (*after.lo[:2], low), (*after.hi[:2], h + by * flag)
        pocket(after, t - w / 2, w / 2 - t, t - d / 2, d / 2 - t, t, h + by * flag, thin=t)
        after.beside((0, 0, low), (0, 0, -1), 0.1 * t)
        after.beside(((t - w) / 2, 0, h + by * flag), UP, 0.1 * t)
        before.move((0, 0, by if flag else -by), before.extreme(0, 0, sign))
    else:
        # Edits that follow each other.
        q, by, x = 2 * s, (0.3, 1, 3)[dial] * s, 5 * s

        def shape(p, high, radius, x):
            block(p, high)
            hole(p, radius, 0, high, x=x, through=True)
            p.beside((0, 0.4 * d, high), UP, 0.1 * min(by, s))

        shape(before, h, q, -x)
        if flag:
            # There and back.
            shape(after, h, q, -x)
            before.move((0, 0, by), before.extreme(*UP))
            before.move((0, 0, -by), before.extreme(*UP))
        else:
            shape(after, h + by, 1.4 * q, x)
            before.resize("hole", 1.4 * q, before.through(-x, q, h / 2))
            before.move((0, 0, by), before.extreme(*UP))
            before.move((2 * x, 0, 0), before.through(-x, 1.4 * q, h / 2))
    # A cyclic permutation of the axes keeps the order of each pair of bounds.
    bounds = dict(min=after.at(*after.lo), max=after.at(*after.hi))
    form = "lupabench.history/3"
    return dict(
        format="lupabench.case/1",
        history=dict(format=form, id=key, features=before.steps),
        expected=dict(
            volume=after.volume,
            area=after.area,
            bbox=bounds,
            witnesses=after.points,
            clearance=after.clear,
            shells=after.shells,
        ),
        parameters=dict(group=group, family=family, variant=variant, scale=s, pick=pick, flag=flag, dial=dial),
        expected_face_kinds={kind: count for kind, count in after.faces.items() if count},
        rebuilt=dict(format=form, id=key, features=after.steps),
    )
