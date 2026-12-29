"""Analytic parts whose faces cross a hole, a slot or a chamfer while they are edited, in history version 3.

Each part is drawn twice, as in edits.py: with its old sizes for the steps before the edit, and with its new ones.
The second gives the volume, the area, the box and the test points, with no kernel. docs/protocol.md says what each
edit means."""

import math

from edits import UP, WAYS, beyond, lens
from features import P, polygon
from larger import cross_hole
from parts import Part
from suites import CROSSING_FAMILIES, SIDES

DOWN = (0, 0, -1)


def segment(radius, off):
    """Area, arc and chord of the part of a disc with x above `off`, which can also be none or all of it."""
    if off >= radius:
        return 0.0, 0.0, 0.0
    if off <= -radius:
        return P * radius**2, 2 * P * radius, 0.0
    return beyond(radius, off)


def ramp(radius, off):
    """The sum of x - off over that part of the disc, and over its arc."""
    area, arc, chord = segment(radius, off)
    return chord**3 / 12 - off * area, radius * chord - off * arc


def case(key, group, family, variant):
    # The dials go through all their settings, once in the 24 groups of a family.
    number = int(group.rsplit("-", 1)[1]) // len(CROSSING_FAMILIES)
    pick, flag, dial = number % 4, number // 4 % 2, number // 8 % 3
    before, after = Part(group, variant), Part(group, variant)
    raw, s = before.raw, before.s
    h, w, d = (5 + raw[5] % 9) * s, 24 * s, (10 + raw[8] % 9) * s
    other = raw[9] % 2

    def more(p, volume, area, **faces):
        p.volume += volume
        p.area += area
        for kind, count in faces.items():
            p.faces[kind] = p.faces.get(kind, 0) + count

    def block(p, high, deep=d):
        """All of the part, for now."""
        p.extrude("block", "new", 0, high, w, deep)
        p.volume, p.area, p.faces = w * deep * high, 2 * (w * deep + (w + deep) * high), dict(plane=6)
        p.lo, p.hi = (-w / 2, -deep / 2, 0), (w / 2, deep / 2, high)

    def step(p, x, low, high, deep=d):
        """Another block on it, from `x` to its end."""
        long, up = w / 2 - x, high - low
        p.extrude("upper", "join", low, high, long, deep, x=(x + w / 2) / 2)
        more(p, long * deep * up, 2 * (long + deep) * up, plane=2)
        p.hi = (*p.hi[:2], high)

    def across(p, name, outer, way=1):
        """A cut through all of the part along the first or the second axis. It is drawn over the other one and up."""
        a, b, c = p.axes
        p.sketch(name, "cut", -w, w, outer)
        frame = dict(x=c, y=a, z=b) if way else dict(x=b, y=c, z=a)
        p.steps[-1]["profiles"][0]["frame"].update(frame)

    def tunnel(p, radius, z, way=1, x=0, name="tunnel"):
        """A round one, along either axis."""
        circle = dict(type="circle", center=[z, x] if way else [x, z], radius=radius, ccw=True)
        across(p, name, dict(segments=[circle]), way)
        long = d if way else w
        more(p, -P * radius**2 * long, 2 * P * radius * (long - radius), cylinder=1)

    def slit(p, half, low, high):
        """A flat one along the second axis."""
        across(p, "slit", polygon((low, -half), (high, -half), (high, half), (low, half)))
        wide, up = 2 * half, high - low
        more(p, -wide * up * d, 2 * (wide + up) * d - 2 * wide * up, plane=4)

    def drill(p, radius, low, high, x=0, name="hole"):
        """A round hole from above, or through all of the part when `low` is below it."""
        depth = high - max(low, 0)
        p.extrude(name, "cut", low, high + s, 2 * radius, x=x)
        more(p, -P * radius**2 * depth, 2 * P * radius * (depth - (low < 0) * radius), cylinder=1, plane=int(low >= 0))

    def pocket(p, x0, x1, half, low, high):
        p.extrude("pocket", "cut", low, high + s, x1 - x0, 2 * half, x=(x0 + x1) / 2)
        wide, depth = x1 - x0, high - low
        more(p, -wide * 2 * half * depth, 2 * (wide + 2 * half) * depth, plane=5)

    def level(p, x, y, z, room):
        """Both sides of a level face."""
        p.beside((x, y, z), UP, 0.1 * room)

    def sides(p, radius, x, z, room, limit=math.inf):
        """Both sides of the wall of an upright hole, where it is there."""
        for i, j in WAYS:
            if x + i * radius < limit - 0.1 * radius:
                p.beside((x + i * radius, j * radius, z), (-i, -j, 0), 0.1 * min(radius, room))

    if family == "behind":
        # A floor goes down right through a tunnel or a slit, and on behind it.
        z, a = 0.4 * h, (0.05, 0.1, 0.12)[dial] * h
        q, x, y = 2 * s, 4 * s, 2.5 * s
        # Where the floor begins, where it ends, and how far the upper face goes along.
        old, new = z + a + 0.05 * h, z - a - 0.1 * h
        by = old - new if pick == 3 else 0
        square = pick == 1 or (pick == 3 and flag)
        slot = pick == 0 or (pick == 3 and not flag)
        if pick == 1 and flag:
            new = z + (0.5, 0, -0.5)[dial] * a
        elif pick in (0, 2) and flag:
            new = -0.1 * h

        def shape(p, low, high):
            block(p, high)
            slit(p, 3 * s, z - a, z + a) if slot else tunnel(p, a, z)
            pocket(p, -x, x, y, low, high) if square else drill(p, q, low, high)

        shape(before, old, h)
        shape(after, new, h - by)
        # What both have taken away counts once.
        if slot:
            more(after, P * q * q * 2 * a, -4 * P * q * a - 2 * P * q * q, cylinder=1)
        elif not square:
            shared, wall, side = cross_hole(q, a)
            more(after, shared, -wall - side, cylinder=1)
        else:
            shared, arc, chord = segment(a, new - z)
            split = new > z - a
            more(after, shared * 2 * y, -(arc + chord) * 2 * y - 2 * shared, plane=int(split), cylinder=int(not split))
        top, under = h - by, min(a, 0.1 * h)
        if new < 0:
            sides(after, q, 0, (z - a) / 2, z - a)
        elif new < z - a:
            level(after, 0, 0, new, min(s, 0.1 * h))
            level(after, 0.9 * (x if square else q), 0, new, 0.1 * min(s, 0.1 * h))
            if not square:
                sides(after, q, 0, (new + z - a) / 2, 0.1 * h)
        else:
            level(after, 0.7 * x, 0, new, min(s, under))
            after.beside((0, 0, z - a), UP, 0.1 * a)
        if square:
            for i in (-1, 1):
                after.beside((i * x, 0, (new + top) / 2), (-i, 0, 0), 0.1 * min(s, top - new))
                after.beside((0.7 * x, i * y, (new + top) / 2), (0, -i, 0), 0.1 * min(s, top - new))
        else:
            sides(after, q, 0, (z + a + top) / 2, top - z - a)
        for j in (-0.45 * d, 0.45 * d):
            for i, k in SIDES:
                at = (i * (3 * s if slot else a), j, z + k * a)
                after.beside(at, (-i, 0, -k), 0.1 * a)
        level(after, 0.4 * w, 0.4 * d, top, min(s, by or s))
        named = [before.through(0, 0, old)] + [before.through(0.4 * w, 0.4 * d, h)] * (pick == 3)
        before.move((0, 0, new - old), *named)
    elif family == "aside":
        r = (0.5, 1, 1.5)[dial] * s
        if pick == 0:
            # The wall of a pocket goes through a hole beside it, or stops halfway.
            x, x0, x1, y, floor = s, -8 * s, -3 * s, 3 * s, 0.5 * h
            low, new = 0.2 * h if flag else -s, x + (0.3 * r if other else r + 2 * s)

            def shape(p, wall):
                block(p, h)
                drill(p, r, low, h, x=x)
                pocket(p, x0, wall, y, floor, h)

            shape(before, x1)
            shape(after, new)
            # What is left of the hole beside the pocket, above its floor.
            left, arc, chord = segment(r, new - x)
            shared = P * r * r - left
            more(after, shared * (h - floor), -(2 * P * r - arc + chord) * (h - floor), plane=int(chord > 0))
            sides(after, r, x, (max(low, 0) + floor) / 2, 0.1 * h)
            level(after, (x0 + x - r) / 2, 0, floor, min(s, h))
            after.beside((new, (r + y) / 2, (floor + h) / 2), (-1, 0, 0), 0.1 * min(s, h))
            for i in (-1, 1):
                after.beside((x0 + s, i * y, (floor + h) / 2), (0, -i, 0), 0.1 * min(s, h))
            if left:
                after.beside((x + r, 0, (floor + h) / 2), (-1, 0, 0), 0.1 * r)
            before.move((new - x1, 0, 0), before.through(x1, 0, (floor + h) / 2))
        elif pick == 1:
            # A hole gets wider than a slot beside it is far away, or just reaches into it.
            near, far, y, low = 2.5 * s, 2.5 * s + r, 4 * s, 0.4 * h if flag else -s
            old, new = 1.5 * s, near + r / 2 if other else far + 0.5 * s

            def shape(p, radius):
                block(p, h)
                p.extrude("slot", "cut", -s, h + s, r, 2 * y, x=(near + far) / 2)
                more(p, -r * 2 * y * h, 2 * (r + 2 * y) * h - 4 * r * y, plane=4)
                drill(p, radius, low, h)

            shape(before, old)
            shape(after, new)
            (one, arc, chord), (two, rest, end) = segment(new, near), segment(new, far)
            depth, shared = h - max(low, 0), one - two
            more(after, shared * depth, -(arc - rest + chord + end) * depth + 2 * shared * (low < 0))
            # The hole comes out again behind the slot. Both walls of the slot fall in two if it goes through.
            behind = int(two > 0)
            more(after, 0, 0, cylinder=behind, plane=behind if flag else 1 + behind)
            for i, j in WAYS:
                if not near - 0.2 * r < i * new < far + 0.1 * r:
                    after.beside((i * new, j * new, h - depth / 2), (-i, -j, 0), 0.1 * min(s, depth))
            for i in (-1, 1):
                after.beside(((near + far) / 2, i * y, h / 2), (0, -i, 0), 0.1 * r)
                after.beside((far, i * 0.9 * y, h / 2), (-1, 0, 0), 0.1 * r)
            if flag:
                level(after, 0, 0, low, min(s, h))
                after.beside((near, 0, low / 2), (1, 0, 0), 0.1 * r)
                after.beside((far, 0, low / 2), (-1, 0, 0), 0.1 * r)
            before.resize("hole", new, before.through(0, old, 0.7 * h))
        elif pick == 2:
            # The roof of a flat tunnel goes up through a round one that crosses above it, or into it.
            x, low, z, a = 4 * s, 0.1 * h, 0.5 * h, (0.05, 0.1, 0.14)[dial] * h
            old, new = 0.25 * h, z + ((0.5, 0, -0.5)[dial] * a if flag else a + 0.1 * h)

            def shape(p, roof):
                block(p, h)
                tunnel(p, a, z, 0)
                slit(p, x, low, roof)

            shape(before, old)
            shape(after, new)
            shared, arc, chord = segment(a, z - new)
            more(after, shared * 2 * x, -(arc + chord) * 2 * x - 2 * shared, plane=flag, cylinder=1 - flag)
            for j in (-0.4 * d, 0.4 * d):
                after.beside((0, j, new), DOWN, 0.1 * min(s, 0.1 * h))
                after.beside((x, j, (low + new) / 2), (-1, 0, 0), 0.1 * min(s, 0.1 * h))
            for i in (-0.4 * w, 0.4 * w):
                for j, k in SIDES:
                    after.beside((i, j * a, z + k * a), (0, -j, -k), 0.1 * a)
            if flag:
                after.beside((0, 0, z + a), DOWN, 0.1 * a)
            before.move((0, 0, new - old), before.through(0, 0.4 * d, old))
        else:
            # The wall of a step goes through a hole in the upper one, or stops halfway.
            x, top, low = 4 * s, h + 4 * s, 0.4 * h if flag else h + s
            new = x + (0.3 * r if other else r + 2 * s)

            left, arc, chord = segment(r, new - x)
            shared, up = P * r * r - left, top - max(low, h)

            def shape(p, wall):
                block(p, h)
                step(p, wall, h, top)
                if flag or left or p is before:
                    drill(p, r, low, top, x=x)

            shape(before, 0)
            shape(after, new)
            if flag or left:
                more(after, shared * up, -(2 * P * r - arc + chord) * up)
            if left:
                more(after, 0, 0, plane=flag)
                after.beside((x + r, 0, top - up / 2), (-1, 0, 0), 0.1 * r)
                level(after, x + 0.65 * r, 0, low, 0.3 * r)
            if flag:
                sides(after, r, x, (low + h) / 2, 0.1 * h)
                level(after, x, 0, low, 0.1 * h)
            else:
                level(after, x - 0.5 * r, 0, h, r)
            level(after, s, 0.3 * d, h, s)
            after.beside((new, 0.3 * d, h + 2 * s), (-1, 0, 0), 0.1 * s)
            before.move((new, 0, 0), before.through(0, 0.3 * d, h + 2 * s))
    elif family == "notched":
        # A hole or a slot across a chamfer that goes along, stays, gets another size or is gone.
        c, high, floor = 3 * s, h + 2 * s, 0.1 * h
        q, x = ((1, 10.5), (1, 9), (1.5, 11.3))[dial]
        half, start = ((1, 10.5), (0.5, 5), (2, 5))[dial]
        q, x, half, start, end = q * s, x * s, half * s, start * s, w / 2

        def shape(p, high, c):
            block(p, high)
            if c:
                p.blend("bevel", "chamfer", c, p.through(end, 0, high))
                more(p, -c * c / 2 * d, (math.sqrt(2) - 2) * c * d - c * c, plane=1)
            height = lambda u: high - max(0, u - (end - c))
            if flag:
                long = end - start
                low, flat = min(long, c), max(0, long - c)
                side = long * (high - floor) - (c * c - (c - low) ** 2) / 2
                p.extrude("slot", "cut", floor, high + s, long + s, 2 * half, x=(start + end + s) / 2)
                lost = flat + math.sqrt(2) * low + height(end) - floor
                skin = 2 * side + 2 * half * (height(start) - floor + long - lost)
                more(p, -2 * half * side, skin, plane=4 + (0 < c <= long))
                near = 0.1 * min(half, s, floor)
                for spot in (start + 0.2 * long, start + 0.8 * long):
                    p.beside((spot, 0, floor), UP, near)
                    for j in (-1, 1):
                        for z in (floor + 2 * near, height(spot) - 2 * near):
                            p.beside((spot, j * half, z), (0, -j, 0), near)
                p.beside((start, 0, (floor + height(start)) / 2), (1, 0, 0), near)
            else:
                p.extrude("hole", "cut", -s, high + s, 2 * q, x=x)
                # The part of the hole over the chamfer, and the part that is beyond the side.
                (over, arc, _), (out, rest, chord) = segment(q, end - c - x), segment(q, end - x)
                (volume, skin), (gone, bare) = ramp(q, end - c - x), ramp(q, end - x)
                area, around = P * q * q - out, 2 * P * q - rest
                volume, skin = volume - gone - c * out, skin - bare - c * rest
                lost = area + area - (over - out) + math.sqrt(2) * (over - out) + chord * (high - c)
                split = out > 0
                planes = split + (split and c > 0 and end - c - x > -q)
                more(p, volume - high * area, high * around - skin - lost, cylinder=1, plane=planes)
                for i, j in WAYS:
                    spot = x + i * q
                    if spot < end - 0.1 * q:
                        near = 0.1 * min(q, s)
                        for z in (0.2 * high, height(spot) - 2 * near):
                            p.beside((spot, j * q, z), (-i, -j, 0), near)
            for j in (-0.4 * d, 0.4 * d):
                for part in (0.2, 0.8) if c else ():
                    p.beside((end - c * part, j, high - c * (1 - part)), (1, 0, 1), 0.02 * c)
                if not c:
                    near = 0.05 * s
                    p.point(True, near, end - near, j, high - near)
            level(p, -w / 4, 0, high, s)

        by = (1.3 if other else -1.2) * s
        new = c * (1.25 if other else 0.4)
        bevel = [before.through(end - c / 2, j * 0.4 * d, high - c / 2) for j in (-1, 1)]
        shape(before, high, c)
        upper = before.through(-w / 4, 0, high)
        if pick == 0:
            shape(after, high + by, c)
            before.move((0, 0, by), upper, *bevel)
        elif pick == 1:
            shape(after, high + by, c + by)
            before.move((0, 0, by), upper)
        elif pick == 2:
            shape(after, high, new)
            before.resize("chamfer", new, *bevel)
        elif dial == 1:
            # Down past the chamfer, which is gone then.
            shape(after, high - 4 * s, 0)
            before.move((0, 0, -4 * s), upper)
        else:
            shape(after, high, 0)
            before.delete(*bevel)
    elif family == "tilted":
        # A hole that leans, along the first axis or along the second.
        thick, d = (4 + raw[5] % 4) * s, 18 * s
        lean = (0.1, 0.5, 0.8)[raw[7] % 3]
        c, t = math.cos(lean), math.tan(lean)
        way = int(pick >= 2)
        out = (0, math.sin(lean), c) if way else (math.sin(lean), 0, c)
        aside = [(1, 0, 0), (0, c, -math.sin(lean))] if way else [(c, 0, -math.sin(lean)), (0, 1, 0)]

        def bore(p, name, radius, foot, low, high):
            """Along its own axis, which goes through `foot`."""
            p.extrude(name, "cut", low, high, 2 * radius)
            frame = dict(origin=p.at(*foot), x=p.way(*aside[0]), y=p.way(*aside[1]), z=p.way(*out))
            p.steps[-1]["profiles"][0]["frame"].update(frame)

        def round_it(p, radius, foot, z, room, hidden=lambda spot: False):
            """Both sides of its wall at the height `z` of its axis."""
            middle = [a + (z - foot[2]) / c * b for a, b in zip(foot, out)]
            for i, j in SIDES:
                normal = [i * a + j * b for a, b in zip(*aside)]
                spot = [a + radius * b for a, b in zip(middle, normal)]
                if not hidden(spot):
                    p.beside(spot, [-n for n in normal], 0.1 * min(radius, room))

        def through(p, radius, high):
            """Volume and area of a hole through a plate."""
            long, area = high / c, P * radius**2
            more(p, -area * long, 2 * P * radius * long - 2 * area / c, cylinder=1)

        q, half = (0.6, 1, 1.4)[dial] * s, thick / 2
        if pick == 0:
            # To another place in a plate, and also a long way along its own axis, which changes nothing.
            slide = 3 * thick * (1 if other else -1) * flag
            old, new = (-5 * s, -s, half), (4 * s, s, half)
            for p, foot in ((before, old), (after, new)):
                block(p, thick, d)
                bore(p, "hole", q, foot, -4 * thick, 4 * thick)
                through(p, q, thick)
                round_it(p, q, foot, half, half)
                for z in (0.05 * thick, 0.95 * thick):
                    p.point(False, 0.5 * q, *(a + (z - half) / c * n for a, n in zip(foot, out)))
            after.point(True, 0.5 * q, *old)
            by = [b - a + slide * n for a, b, n in zip(old, new, out)]
            before.move(by, before.through(-5 * s, q - s, half))
        elif pick == 1:
            # A blind one goes deeper or less deep, or elsewhere with its floor, or gets wider.
            q, slide = (0.5, 0.8, 1)[dial] * s, (0.2 if other else -0.2) * thick / c
            old = (-4 * s, -s, half)
            new = (4 * s, s, half) if flag else tuple(a + slide * n for a, n in zip(old, out))
            wide = 1.3 * q if flag and dial == 2 else q
            if wide > q:
                new = old
            for p, foot, radius in ((before, old, q), (after, new, wide)):
                block(p, thick, d)
                bore(p, "hole", radius, foot, 0, 4 * thick)
                long = (thick - foot[2]) / c
                more(p, -P * radius**2 * long, 2 * P * radius * long + P * radius**2 * (1 - 1 / c), cylinder=1, plane=1)
                room = min(s, long, foot[2] - radius * math.sin(lean))
                p.beside(foot, out, 0.1 * min(room, radius))
                across_it = [a + b for a, b in zip(foot, [long / 2 * n for n in out])]
                for i in (-1, 1):
                    spot = [a + i * radius * b for a, b in zip(across_it, aside[1])]
                    p.beside(spot, [-i * n for n in aside[1]], 0.1 * min(room, radius))
                    # On the lower side the wall is longer than on the upper one.
                    reach = (thick - foot[2] + i * radius * math.sin(lean)) / c
                    spot = [a + reach / 2 * n + i * radius * b for a, b, n in zip(foot, aside[0], out)]
                    p.beside(spot, [-i * n for n in aside[0]], 0.1 * min(room, radius, reach / 2))
            wall = (old[0] + t * thick / 4, old[1] + q, 0.75 * thick)
            if wide > q:
                before.resize("hole", wide, before.through(*wall))
            else:
                by = [b - a for a, b in zip(old, new)]
                before.move(by, before.through(*wall), before.through(*old))
        elif pick == 2:
            # To where the part is thicker, or thinner.
            top = thick + 2 * s
            ends = [(-6 * s, 0, half), (6 * s, 0, half)]
            for p, foot in ((before, ends[1 - flag]), (after, ends[flag])):
                block(p, thick, d)
                step(p, 0, thick, top, d)
                bore(p, "hole", q, foot, -4 * thick, 4 * thick)
                high = top if foot[0] > 0 else thick
                through(p, q, high)
                for z in (0.3 * high, 0.7 * high):
                    round_it(p, q, foot, z, 0.2 * high)
                p.beside((0, 0.4 * d, thick + s), (-1, 0, 0), 0.1 * s)
            after.point(True, 0.5 * q, *ends[1 - flag])
            before.move((12 * s * (1 if flag else -1), 0, 0), before.through(ends[1 - flag][0] + q, 0, half))
        else:
            # Over the edge of the plate, or into another one that leans as much.
            q, r = 1.5 * s, 1.2 * s
            x, gap = -6 * s, (0.5, 0.8, 0.95)[dial] * (q + r)
            new = -gap if flag else (1, 0.3, -0.5)[dial] * s - w / 2
            for p, spot in ((before, x), (after, new)):
                block(p, thick, d)
                holes = [("hole", q, spot)] + [("other", r, 0)] * flag
                for name, radius, u in holes:
                    bore(p, name, radius, (u, 0, half), -4 * thick, 4 * thick)
                    through(p, radius, thick)
            long, foot = thick / c, (new, 0, half)
            if flag:
                shared, first, second = lens(q, r, gap)
                more(after, shared * long, 2 * shared / c - (first + second) * long)
                round_it(after, q, foot, half, half, lambda spot: math.dist(spot, (0, 0, half)) < 1.1 * r)
                round_it(after, r, (0, 0, half), half, half, lambda spot: math.dist(spot, foot) < 1.1 * q)
            else:
                gone, arc, chord = segment(q, new + w / 2)
                more(after, gone * long, 2 * gone / c - (arc + chord) * long, plane=1)
                round_it(after, q, foot, half, half, lambda spot: spot[0] < 0.1 * q - w / 2)
                if dial == 2:
                    # Its middle is beyond the edge.
                    for j in (-0.8, 0.8):
                        normal = [0.6 * a + j * b for a, b in zip(*aside)]
                        spot = [a + q * n for a, n in zip(foot, normal)]
                        after.beside(spot, [-n for n in normal], 0.1 * s)
                after.beside((-w / 2, 0.45 * d, 0.1 * thick), (-1, 0, 0), 0.1 * s)
            after.point(True, 0.5 * s, x, 0, half)
            before.move((new - x, 0, 0), before.through(x + q, 0, half))
    # The last family, "rejoined", has a face that a groove or a hole cuts in pieces. They grow together as it moves.
    elif pick == 2:
        # The top of a ridge that is narrower than the hole in it gets wider than that, or the other way round.
        lean, q, foot = (0.4, 0.8, 1.5)[dial], 2.5 * s, 6 * s

        def shape(p, top):
            high, reach = (foot - top) / lean, math.hypot(1, lean)
            p.sketch("ridge", "new", -d / 2, d / 2, polygon((-foot, 0), (foot, 0), (top, high), (-top, high)))
            a, b, c = p.axes
            p.steps[-1]["profiles"][0]["frame"].update(x=a, y=c, z=[-n for n in b])
            front = (foot + top) * high
            p.volume, p.area = front * d, 2 * front + 2 * (foot + top + high * reach) * d
            p.faces = dict(plane=6)
            p.lo, p.hi = (-foot, -d / 2, 0), (foot, d / 2, high)
            p.extrude("hole", "cut", -s, high + s, 2 * q)
            over, _, _ = segment(q, top)
            volume, skin = ramp(q, top)
            area = P * q * q
            lost = 2 * area - 2 * over + 2 * over * reach / lean
            more(p, 2 * volume / lean - high * area, 2 * P * q * high - 2 * skin / lean - lost, cylinder=1)
            more(p, 0, 0, plane=int(over > 0))
            for i, j in WAYS:
                wall = min(high, (foot - abs(i) * q) / lean)
                for z in (0.2 * wall, 0.7 * wall):
                    p.beside((i * q, j * q, z), (-i, -j, 0), 0.1 * min(s, wall))
            for i in (-1, 1):
                level(p, 0, i * 0.4 * d, high, min(s, high))
                p.beside(((foot - lean * high / 2) * i, 0.4 * d, high / 2), (i, 0, lean), 0.1 * min(s, high))
                if top > q:
                    level(p, i * (q + top) / 2, 0, high, top - q)
            return high

        sizes = [1.5 * s, 3.2 * s]
        old, new = shape(before, sizes[flag]), shape(after, sizes[1 - flag])
        pieces = [before.through(0, j * 0.4 * d, old) for j in (-1, 1)]
        before.move((0, 0, new - old), *([before.extreme(*UP)] if other else pieces))
    else:
        if pick == 0:
            # A round channel closes to a tunnel.
            a, z = (0.1, 0.2, 0.25)[dial] * h, 0.5 * h
            old, new = z + (0.5 if other else -0.5) * a, z + 1.4 * a

            def shape(p, high):
                block(p, high)
                tunnel(p, a, z, 0)
                for x in (-0.4 * w, 0.4 * w):
                    for j, k in SIDES if high > z + a else ((0, -1),):
                        p.beside((x, j * a, z + k * a), (0, -j, -k), 0.1 * a)

        elif pick == 1:
            # A groove that is narrower above closes to a point, or gets narrower.
            half, low, up = 3 * s, 0.2 * h, (0.3, 0.4, 0.5)[dial] * h
            old, new = low + 0.6 * up, low + (0.9 * up if flag else up + 0.15 * h)

            def shape(p, high):
                block(p, high)
                across(p, "groove", polygon((-half, low), (half, low), (0, low + up)), 0)
                deep = min(high - low, up)
                top = half * (1 - deep / up)
                front, wall = (half + top) * deep, deep * math.hypot(1, half / up)
                more(p, -front * w, 2 * (half + wall - top) * w - 2 * front, plane=3 + (top > 0))
                for x in (-0.4 * w, 0.4 * w):
                    p.beside((x, 0, low), UP, 0.1 * min(s, deep))
                    for j in (-1, 1):
                        for part in (0.2, 0.8):
                            spot = (x, j * half * (1 - part * deep / up), low + part * deep)
                            p.beside(spot, (0, -j * up, -half), 0.1 * min(s, 0.2 * deep))

        elif not flag:
            # One of two channels closes, and the other one does not.
            a, z = (0.05, 0.1, 0.2)[dial] * h, 0.5 * h
            old, new = z - 0.3 * a, z + 0.5 * a

            def shape(p, high):
                block(p, high)
                for x, middle in ((-5 * s, z), (5 * s, z - a)):
                    tunnel(p, a, middle, 1, x, "channel")
                    for y in (-0.4 * d, 0.4 * d):
                        p.beside((x, y, middle - a), UP, 0.1 * a)
                        for i in (-1, 1):
                            p.beside((x + i * 0.8 * a, y, middle - 0.6 * a), (-0.8 * i, 0, 0.6), 0.1 * a)
                    if high > middle + a:
                        for y in (-0.4 * d, 0.4 * d):
                            for i, k in ((1, 0), (-1, 0), (0, 1)):
                                p.beside((x + i * a, y, middle + k * a), (-i, 0, -k), 0.1 * a)

        else:
            # And the other way: a face goes down through two tunnels that cross, or one of them, or into the second.
            a, z, r, under = 0.15 * h, (0.6, 0.7, 0.7)[dial] * h, 0.1 * h, (0.5, 0.4, 0.4)[dial] * h
            old, new = h, (0.25, 0.525, 0.45)[dial] * h

            def shape(p, high):
                block(p, high)
                if high > z - a:
                    tunnel(p, a, z, 0)
                if high > under - r:
                    tunnel(p, r, under, 1)
                    for y in (-0.4 * d, 0.4 * d):
                        p.beside((0, y, under - r), UP, 0.1 * r)
                        for i in (-1, 1):
                            p.beside((i * 0.8 * r, y, under - 0.6 * r), (-0.8 * i, 0, 0.6), 0.1 * r)

        def opened(p, radius, middle, high, long):
            """What is above the level of a tunnel's part that a face has cut away does not count."""
            gone, arc, chord = segment(radius, high - middle)
            if gone:
                more(p, gone * long, 2 * gone - (arc + chord) * long, plane=1)

        shape(before, old)
        shape(after, new)
        if pick == 3 and not flag:
            opened(after, a, z, new, d)
        elif pick == 3 and dial == 2:
            opened(after, r, under, new, d)
        level(after, 0.4 * w, 0.4 * d, new, 0.1 * h)
        if pick == 3:
            spots = [(x, 0.4 * d) for x in ((0,) if flag else (0, -0.45 * w, 0.45 * w))]
        else:
            spots = [(0, j * 0.45 * d) for j in (-1, 1)]
        named = [before.through(x, y, old) for x, y in spots]
        before.move((0, 0, new - old), *([before.extreme(*UP)] if other and pick != 3 else named))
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
