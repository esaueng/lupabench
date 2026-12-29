"""Analytic parts with patterns, mirrors, shells and edits by faces, in history version 3. The pool of that version has more kinds of parts.

Every volume, area, box and face count follows from the dimensions by elementary
geometry, with no kernel involved. docs/protocol.md says what each step means."""

import argparse
import itertools
import math
from pathlib import Path

import corners
import crossings
import edits
import shapes
from features import CHAMFER, CORNER, FILLET, SHARES, P, frustum, polygon
from parts import Part
from precision import records
from suites import CORNER_FAMILIES, CROSSING_FAMILIES, EDIT_FAMILIES, RICHER_FAMILIES, SHAPE_FAMILIES, SIDES, write_suite


def some(count, most):
    """The first, the last and a few in between."""
    return sorted({round(i * (count - 1) / (most - 1)) for i in range(most)}) if count > most else range(count)


def box(sizes, walls):
    """Volume, area and faces of a hollow box. `walls` has the thickness at the low and
    at the high end of each axis, and 0 where the box is open."""
    room = [size - a - b for size, (a, b) in zip(sizes, walls)]
    volume = math.prod(sizes) - math.prod(room)
    area = planes = 0
    for k in range(3):
        i, j = [x for x in range(3) if x != k]
        for wall in walls[k]:
            outside, inside = sizes[i] * sizes[j], room[i] * room[j]
            if wall:
                area, planes = area + outside + inside, planes + 2
            else:
                # The rim is in one piece, unless two opposite sides of it are open.
                split = any(walls[x] == (0, 0) for x in (i, j))
                area, planes = area + outside - inside, planes + 1 + split
    return volume, area, planes


def case(key, group, family, variant):
    part = Part(group, variant)
    raw, s = part.raw, part.s
    share = SHARES[raw[6] % 4]
    pick = raw[6] % 4
    flag = raw[7] % 2
    h = (5 + raw[5] % 9) * s
    r = 10 * s
    w, d = 24 * s, (10 + raw[8] % 9) * s
    lo, hi = (-w / 2, -d / 2, 0), (w / 2, d / 2, h)
    round_lo, round_hi = (-r, -r, 0), (r, r, h)
    sign = 1 if flag else -1
    extrude, point, walls, beside = part.extrude, part.point, part.walls, part.beside

    def slab(wide, deep, high):
        return wide * deep * high, 2 * (wide * deep + (wide + deep) * high)

    def pierced(count, radius, depth, through=True):
        """What `count` holes take from the volume and add to the area."""
        return -count * P * radius**2 * depth, count * 2 * P * radius * (depth - (radius if through else 0))

    if family == "row":
        # A line of holes, from close together to far apart, either way.
        n, q = (2, 5, 12, 40)[pick], s
        pitch = 2 * q * (1.1, 1.5, 2, 4)[raw[9] % 4]
        long = (n - 1) * pitch + 6 * q
        extrude("plate", "new", 0, h, long, d)
        extrude("hole", "cut", -s, h + s, 2 * q, x=-sign * (n - 1) / 2 * pitch)
        part.row("holes", ["hole"], ((sign * pitch, 0, 0), n))
        v, a = map(sum, zip(slab(long, d, h), pierced(n, q, h)))
        for i in range(n):
            walls((i - (n - 1) / 2) * pitch, 0, h / 2, q, -1)
        lo, hi = (-long / 2, -d / 2, 0), (long / 2, d / 2, h)
        faces = {"plane": 6, "cylinder": n}
    elif family == "grid":
        # Studs in rows, and half of the time each row starts a little later.
        (n, m), q = ((2, 2), (3, 4), (10, 10), (25, 40))[pick], s
        pitch, high, thick = 3 * q, 2 * q, 2 * q
        lean = pitch / 2 if flag else 0
        long, deep = (n - 1) * pitch + (m - 1) * lean + 4 * q, (m - 1) * pitch + 4 * q
        x, y = 2 * q - long / 2, 2 * q - deep / 2
        extrude("plate", "new", -thick, 0, long, deep)
        extrude("stud", "join", 0, high, 2 * q, x=x, y=y)
        part.row("studs", ["stud"], ((pitch, 0, 0), n), ((lean, pitch, 0), m))
        v, a = slab(long, deep, thick)
        v, a = v + n * m * P * q * q * high, a + n * m * 2 * P * q * high
        near = set(itertools.product(some(n, 4), some(m, 4)))
        for i, j in itertools.product(range(n), range(m)):
            spot = (x + i * pitch + j * lean, y + j * pitch, high / 2)
            if (i, j) in near:
                walls(*spot, q, 1)
            else:
                point(True, q / 2, *spot)
        lo, hi = (-long / 2, -deep / 2, -thick), (long / 2, deep / 2, high)
        faces = {"plane": 6 + n * m, "cylinder": n * m}
    elif family == "bolts":
        # Holes on a circle, all the way round.
        n, circle = (3, 6, 12, 24)[pick], 0.6 * r
        q = min(0.3 * r, circle * math.sin(P / n) * (0.1, 0.5, 0.8, 0.9)[raw[9] % 4])
        extrude("disc", "new", 0, h, 2 * r)
        extrude("hole", "cut", -s, h + s, 2 * q, x=circle)
        part.ring("holes", ["hole"], sign * math.tau / n, n)
        v, a = pierced(n, q, h)
        v, a = v + P * r * r * h, a + 2 * P * r * (r + h)
        for i in range(n):
            angle = math.tau * i / n
            walls(circle * math.cos(angle), circle * math.sin(angle), h / 2, q, -1)
        lo, hi = round_lo, round_hi
        faces = {"plane": 2, "cylinder": n + 1}
    elif family == "fan":
        # Blades that start inside a hub and go only part of the way round.
        n, angle = ((2, 2.0), (3, 1.0), (5, 0.7), (9, 0.35))[pick]
        hub, tip = 4 * s, r
        half = hub * math.sin(angle / 2) * (0.2, 0.5, 0.8, 0.95)[raw[9] % 4]
        high = h if raw[10] % 2 else 0.6 * h
        extrude("hub", "new", 0, h, 2 * hub)
        extrude("blade", "join", 0, high, tip - hub / 2, 2 * half, x=(tip + hub / 2) / 2)
        part.ring("blades", ["blade"], sign * angle, n)
        # The part of a blade that sticks out of the hub.
        arc, root = math.asin(half / hub), math.sqrt(hub * hub - half * half)
        out = 2 * half * tip - half * root - hub * hub * arc
        v = P * hub * hub * h + n * out * high
        a = 2 * (P * hub * hub + n * out) + 2 * P * hub * h - 2 * n * hub * arc * high
        a += n * 2 * (tip - root + half) * high
        point(True, min(hub, h) / 4, 0, 0, h / 2)
        corners = [(-hub, 0), (hub, 0), (0, -hub), (0, hub)]
        for i in range(n):
            turn = sign * i * angle
            c, t = math.cos(turn), math.sin(turn)
            for u, side in ((0.85 * tip, -1), (0.85 * tip, 1)):
                spot = (c * u - t * side * half, t * u + c * side * half, high / 2)
                beside(spot, (-t * side, c * side, 0), 0.1 * half)
            beside((c * tip, t * tip, high / 2), (c, t, 0), 0.1 * min(half, tip - hub))
            corners += [(c * tip - t * side * half, t * tip + c * side * half) for side in (-1, 1)]
        # Half of the blades are lower than the hub.
        level = high / 2 if high == h else (high + h) / 2
        point(high == h, 0.1 * min(half, h - high or h), 0.85 * tip, 0, level)
        lo = (*(min(p[k] for p in corners) for k in (0, 1)), 0)
        hi = (*(max(p[k] for p in corners) for k in (0, 1)), h)
        flush = high == h
        faces = {"plane": 3 * n + (2 if flush else 2 + n), "cylinder": n if flush else 1}
    elif family == "pads":
        # Copies that overlap, that touch, and that are a hair apart.
        n, wide, deep, high = 2 + raw[9] % 5, 4 * s, d / 2, 2 * s
        pitch = wide * (0.6, 1, 1.001, 1.1)[pick]
        run = wide + (n - 1) * pitch
        long = run + 4 * s
        extrude("plate", "new", 0, h, long, d)
        extrude("pad", "join", h, h + high, wide, deep, x=-(n - 1) / 2 * pitch)
        part.row("pads", ["pad"], ((pitch, 0, 0), n))
        v, a = slab(long, d, h)
        single = pitch <= wide
        length, count = (run, 1) if single else (wide, n)
        v += count * length * deep * high
        a += count * 2 * (length + deep) * high
        for i in range(n):
            x, z = (i - (n - 1) / 2) * pitch, h + high / 2
            for y in (-1, 1):
                beside((x, y * deep / 2, z), (0, y, 0), 0.1 * deep)
            if i:
                gap = pitch - wide
                point(single, gap / 2 if gap > 0 else wide / 4, x - pitch / 2, 0, z)
        for side in (-1, 1):
            beside((side * run / 2, 0, h + high / 2), (side, 0, 0), 0.1 * wide)
        beside((0 if n % 2 else pitch / 2, 0, h + high), (0, 0, 1), 0.1 * high)
        lo, hi = (-long / 2, -d / 2, 0), (long / 2, d / 2, h + high)
        faces = {"plane": 6 + 5 * count}
    elif family == "posts":
        # A boss with its hole, its fillet and its chamfer, copied together.
        (n, m), boss, thick = ((2, 1), (5, 1), (2, 2), (3, 4))[pick], 3 * s, 2 * s
        c, bevel = 2 * s * (0.05, 0.3, 0.6, 0.9)[raw[9] % 4], 0.5 * s
        q, deep, pitch = 1.5 * s, 0.7 * h, 12 * s
        long, wide = n * pitch, m * pitch
        x, y = (1 - n) / 2 * pitch, (1 - m) / 2 * pitch
        extrude("plate", "new", -thick, 0, long, wide)
        extrude("boss", "join", 0, h, 2 * boss, x=x, y=y)
        extrude("hole", "cut", h - deep, h + s, 2 * q, x=x, y=y)
        lean = (math.cos(2), math.sin(2))
        part.blend("root", "fillet", c, part.through(x + boss * lean[0], y + boss * lean[1], 0))
        part.blend("tip", "chamfer", bevel, part.through(x + boss * lean[0], y + boss * lean[1], h))
        along = [((pitch, 0, 0), n)] + [((0, pitch, 0), m)] * (m > 1)
        part.row("posts", ["tip", "root", "boss", "hole"], *along)
        gained = c * c * (boss + c / 2) - P * c * c / 4 * (boss + c - 4 * c / (3 * P))
        cone, slope = frustum(boss, boss - bevel, bevel)
        each = P * boss**2 * (h - bevel) + cone + 2 * P * gained - P * q * q * deep
        skin = 2 * P * (boss + c - 2 * c / P) * P * c / 2 + 2 * P * boss * (h - bevel - c) + slope
        skin += P * (boss - bevel) ** 2 - P * (boss + c) ** 2 + 2 * P * q * deep
        v, a = slab(long, wide, thick)
        v, a = v + n * m * each, a + n * m * skin
        for i, j in itertools.product(range(n), range(m)):
            u, t = x + i * pitch, y + j * pitch
            walls(u, t, (c + h - bevel) / 2, boss, 1)
            walls(u, t, h - deep / 2, q, -1)
            for p, o in SIDES:
                tilt = math.sqrt(0.5)
                spot = (u + p * (boss + FILLET * c * tilt), t + o * (boss + FILLET * c * tilt), FILLET * c * tilt)
                beside(spot, (p, o, 1), 0.1 * FILLET * c)
                edge = boss - bevel / 2
                beside((u + p * edge, t + o * edge, h - bevel / 2), (p, o, 1), 0.1 * CHAMFER * bevel)
        lo, hi = (-long / 2, -wide / 2, -thick), (long / 2, wide / 2, h)
        faces = {"plane": 6 + 2 * n * m, "cylinder": 2 * n * m, "torus": n * m, "cone": n * m}
    elif family == "halves":
        # A lopsided half, mirrored across one of its own faces.
        c, q = 3 * s * share, 2 * s
        extrude("block", "new", 0, h, w, d, x=w / 2)
        extrude("hole", "cut", -s, h + s, 2 * q, x=w / 3, y=sign * d / 8)
        part.blend("bevel", "chamfer", c, part.through(w, d / 2, h / 3))
        part.mirror("half", None, (0, 0, 0), (sign, 0, 0))
        v, a = map(sum, zip(slab(2 * w, d, h), pierced(2, q, h)))
        v, a = v - c * c * h, a - 2 * c * c - 2 * (2 - math.sqrt(2)) * c * h
        for side in (-1, 1):
            walls(side * w / 3, sign * d / 8, h / 2, q, -1)
            beside((side * (w - c / 2), (d - c) / 2, h / 2), (side, 1, 0), 0.1 * CHAMFER * c)
            point(True, s, side * (w - 2 * s), 2 * s - d / 2, h / 2)
        point(True, s, 0, 0, h / 2)
        lo, hi = (-w, -d / 2, 0), (w, d / 2, h)
        faces = {"plane": 8, "cylinder": 2}
    elif family == "pair":
        # Mirrored across a gap, in a plane that leans half of the time.
        gap = (0.002, 0.01, 0.1, 0.5)[pick] * s
        lean = 0.7 if flag else 0.0
        normal = (math.cos(lean), math.sin(lean), 0)
        slot = 2 * s
        ell = [(0, 0), (w, 0), (w, d), (slot, d), (slot, d / 2), (0, d / 2)]
        part.sketch("half", "new", 0, h, polygon(*ell))
        # The corner nearest to the plane is the first one.
        part.mirror("other", None, [-gap / 2 * n for n in normal], normal)
        area = w * d - slot * d / 2
        v, a = 2 * area * h, 2 * (2 * area + 2 * (w + d) * h)

        def flip(x, y):
            off = 2 * (x * normal[0] + y * normal[1] + gap / 2)
            return x - off * normal[0], y - off * normal[1]

        every = [q for p in ell for q in (p, flip(*p))]
        for x, y, solid in ((w / 2, d / 4, True), (slot / 2, 0.75 * d, False), (w - s, d - s, True)):
            for p in ((x, y), flip(x, y)):
                point(solid, 0.5 * s, *p, h / 2)
        y = d / 4 if not lean else 0
        middle = [(p + q) / 2 for p, q in zip((0, y), flip(0, y))]
        if not lean:
            point(False, 0.49 * gap, *middle, h / 2)
        part.shells = 2
        lo = (*(min(p[k] for p in every) for k in (0, 1)), 0)
        hi = (*(max(p[k] for p in every) for k in (0, 1)), h)
        faces = {"plane": 16}
    elif family == "hands":
        # A pocket and a groove that differ from their mirror images.
        long, deep, k = 6 * s, 4 * s, h * (0.1, 0.3, 0.6, 0.9)[pick]
        size, out, inner, turn = 40 * s, 5 * s, 3 * s, 1.9
        extrude("block", "new", -h, 0, size, 20 * s)
        x, y = 4 * s, -8 * s
        part.sketch("pocket", "cut", -k, s, polygon((x, y), (x + long, y), (x, y + deep)))
        section = polygon((inner, -k), (out, -k), (out, s), (inner, s))
        part.turn("groove", "cut", section, 0.0, turn, x=13 * s)
        part.mirror("left", ["groove", "pocket"], (0, 0, 0), (1, 0, 0))
        ring = turn / 2 * (out**2 - inner**2)
        v, a = slab(size, 20 * s, h)
        v -= 2 * k * (long * deep / 2 + ring)
        a += 2 * k * (long + deep + math.hypot(long, deep) + turn * (out + inner) + 2 * (out - inner))
        steep = math.hypot(long, deep)
        for side in (-1, 1):
            # Across the three sides of the pocket, each with its way into the pocket. Then across both ends of the groove.
            for u, t, in_x, in_y in (
                (0.4, 0, 0, 1),
                (0, 0.4, 1, 0),
                (0.5, 0.5, -deep / steep, -long / steep),
            ):
                spot = (side * (x + u * long), y + t * deep, -k / 2)
                beside(spot, (side * in_x, in_y, 0), 0.1 * min(deep, 4 * k))
            for angle, solid in ((0.2, False), (turn - 0.2, False), (-0.2, True), (turn + 0.2, True)):
                u, t = 4 * s * math.cos(angle), 4 * s * math.sin(angle)
                point(solid, 0.1 * min(s, k), side * (13 * s + u), t, -k / 2)
        beside((x + 0.2 * long, y + 0.2 * deep, -k), (0, 0, 1), 0.1 * k)
        lo, hi = (-size / 2, -10 * s, -h), (size / 2, 10 * s, 0)
        faces = {"plane": 6 + 2 * 4 + 2 * 3, "cylinder": 4}
    elif family == "wheel":
        # A piece of a ring, copied all the way round. Half of the time the pieces close it.
        n, inner = (2, 3, 5, 12)[pick], 4 * s
        full = math.tau / n
        piece = full if flag else full * (0.5, 0.9, 0.99, 0.999)[raw[9] % 4]
        part.turn("piece", "new", polygon((inner, 0), (r, 0), (r, h), (inner, h)), 0.0, piece)
        part.ring("pieces", None, full, n)
        section = n * piece / 2 * (r * r - inner * inner)
        v, a = section * h, 2 * section + n * piece * (r + inner) * h
        middle = (r + inner) / 2
        ends = [(q * math.cos(b), q * math.sin(b)) for q in (r, inner) for i in range(n) for b in (i * full, i * full + piece)]
        for i in range(n):
            angle = i * full
            gap = 0.5 * middle * math.sin(min(full - piece, 1) / 2)
            for at, solid, clear in (
                (piece / 2, True, 0.2 * middle * math.sin(piece / 2)),
                *(() if flag else (((piece + full) / 2, False, gap),)),
            ):
                point(solid, min(clear, s, h / 3), middle * math.cos(angle + at), middle * math.sin(angle + at), h / 2)
            if flag:
                point(True, min(s, h / 3), middle * math.cos(angle), middle * math.sin(angle), h / 2)
        point(False, s, 0, 0, h / 2)
        if flag:
            lo, hi = round_lo, round_hi
            faces = {"plane": 2, "cylinder": 2}
        else:
            a += 2 * n * (r - inner) * h
            part.shells = n
            # Where a piece passes an axis, it reaches as far as its radius.
            for quarter in range(4):
                if (quarter * P / 2) % full <= piece:
                    ends.append((r * SIDES[(0, 2, 1, 3)[quarter]][0], r * SIDES[(0, 2, 1, 3)[quarter]][1]))
            lo = (*(min(p[k] for p in ends) for k in (0, 1)), 0)
            hi = (*(max(p[k] for p in ends) for k in (0, 1)), h)
            faces = {"plane": 4 * n, "cylinder": 2 * n}
    elif family == "ends":
        # Blind holes round one end of a shaft, and the same at the other end.
        n, circle, high = (3, 4, 6, 9)[pick], 0.65 * r, 3 * h
        q, deep = 1.5 * s, high * (0.1, 0.25, 0.4, 0.49)[raw[9] % 4]
        extrude("shaft", "new", 0, high, 2 * r)
        extrude("hole", "cut", high - deep, high + s, 2 * q, x=circle)
        part.ring("holes", ["hole"], sign * math.tau / n, n)
        # The mirror names the hole as well. The pattern stands for its copies only.
        part.mirror("far", ["hole", "holes"], (0, 0, high / 2), (0, 0, 1))
        v, a = pierced(2 * n, q, deep, through=False)
        v, a = v + P * r * r * high, a + 2 * P * r * (r + high)
        for i in range(n):
            angle = math.tau * i / n
            x, y = circle * math.cos(angle), circle * math.sin(angle)
            for z, way in ((high - deep, 1), (deep, -1)):
                walls(x, y, z + way * deep / 2, q, -1)
                beside((x, y, z), (0, 0, way), 0.1 * min(deep, high / 2 - deep))
        lo, hi = round_lo, (r, r, high)
        faces = {"plane": 2 + 2 * n, "cylinder": 1 + 2 * n}
    elif family in ("tray", "tank", "channel", "sieve", "cells", "hive"):
        # Hollow boxes, open on none to three sides.
        t = min(w, d, h) * (0.01, 0.1, 0.3, 0.45)[pick]
        ways = [(k, end) for k in range(3) for end in (0, 1)]
        top, right, left, back = (2, 1), (0, 1), (0, 0), (1, 1)
        away = {
            "tank": (),
            "channel": ((top, right), (right, left), (top, right, left), (top, right, back))[raw[9] % 4],
        }.get(family, (top,))
        if family == "sieve":
            t = min(t, 0.2 * h)
        if family == "cells":
            t = min(t, 0.05 * w)
        extrude("block", "new", 0, h, w, d)
        middles = {(k, end): [0, 0, h / 2] for k, end in ways}
        for (k, end), spot in middles.items():
            spot[k] = (lo, hi)[end][k]
        out = {(k, end): [(2 * end - 1) * (i == k) for i in range(3)] for k, end in ways}
        part.shell(t, *(part.through(*middles[k]) if flag else part.extreme(*out[k]) for k in away))
        skin = [tuple(0 if (k, end) in away else t for end in (0, 1)) for k in range(3)]
        sizes = (w, d, h)
        v, a, planes = box(sizes, skin)
        room = [size - sum(ends) for size, ends in zip(sizes, skin)]
        low = [x + ends[0] for x, ends in zip(lo, skin)]
        centre = [x + size / 2 for x, size in zip(low, room)]
        # Both sides of each wall, inside and outside, and the way out.
        for k, end in ways:
            spot, near = list(centre), 0.1 * min(t, *room)
            spot[k] = low[k] + end * room[k]
            if (k, end) in away:
                spot[k] = (lo, hi)[end][k]
                point(False, 0.4 * min(room), *(p - 0.1 * min(room) * n for p, n in zip(spot, out[k, end])))
                continue
            beside(spot, [-n for n in out[k, end]], near)
            spot[k] = (lo, hi)[end][k]
            beside(spot, out[k, end], near)
        part.shells = 1 if away else 2
        faces = {"plane": planes}
        if family == "sieve":
            # Holes in the floor of the hollow part.
            n = (2, 4, 6, 8)[raw[9] % 4]
            q = 0.9 * min(room[0] / (3 * n + 1), room[1] / 6)
            pitch = 3 * q
            x, y = (1 - n) / 2 * pitch, -pitch / 2
            extrude("hole", "cut", -s, t + 0.2 * (h - t), 2 * q, x=x, y=y)
            part.row("holes", ["hole"], ((pitch, 0, 0), n), ((0, pitch, 0), 2))
            v, a = v - 2 * n * P * q * q * t, a + 2 * n * 2 * P * q * (t - q)
            for i, j in itertools.product(range(n), (0, 1)):
                walls(x + i * pitch, y + j * pitch, t / 2, q, -1)
            faces["cylinder"] = 2 * n
        elif family == "cells":
            # Ribs across the hollow, from wall to wall.
            n, rib = (2, 3, 4, 6)[raw[9] % 4], t
            pitch = room[0] / (n + 1)
            level = raw[10] % 2
            high = h if level else (h + t) / 2
            extrude("rib", "join", t / 2, high, rib, d - t, x=low[0] + pitch)
            part.row("ribs", ["rib"], ((pitch, 0, 0), n))
            up = high - t
            v += n * rib * room[1] * up
            # Each rib hides its foot and both ends, and brings two sides and a top.
            a += n * (2 * room[1] * up - 2 * rib * up)
            # Each rib cuts the floor in two. At full height it does so to two walls as well, and its top joins the rim.
            planes += n * (5 if level else 4)
            part.points = []
            part.clear = math.inf
            for i in range(n):
                x = low[0] + (i + 1) * pitch
                for side in (-1, 1):
                    beside((x + side * rib / 2, 0, t + up / 2), (side, 0, 0), 0.1 * rib)
            for i in range(n + 1):
                point(False, 0.1 * min(pitch - rib, room[1], h - t), low[0] + (i + 0.5) * pitch, 0, (h + t) / 2)
            for k, end in ((1, 0), (1, 1), (0, 0), (0, 1)):
                spot = [low[0] + pitch / 2, 0, (h + t) / 2]
                spot[k] = (lo, hi)[end][k]
                beside(spot, out[k, end], 0.1 * t)
            beside((low[0] + pitch / 2, 0, t), (0, 0, 1), 0.1 * min(t, h - t))
            faces["plane"] = planes
        elif family == "hive":
            # The whole tray again, so that neighbours share a wall.
            n = (2, 3, 5, 8)[raw[9] % 4]
            pitch = w - t
            part.row("trays", None, ((sign * pitch, 0, 0), n))
            long = n * pitch + t
            v = long * d * h - n * math.prod(room)
            a = 2 * (long + d) * h + 2 * long * d + n * 2 * (room[0] + room[1]) * room[2]
            for i in range(1, n):
                x = sign * i * pitch
                point(False, 0.4 * min(room), x, 0, (t + h) / 2)
                for way in (-1, 1):
                    beside((x + way * room[0] / 2, 0, (t + h) / 2), (-way, 0, 0), 0.1 * min(t, room[0]))
            ends = sorted((-sign * w / 2, sign * (long - w / 2)))
            lo, hi = (ends[0], -d / 2, 0), (ends[1], d / 2, h)
            faces["plane"] = 6 + 5 * n
    elif family == "cup":
        # Round walls, straight or leaning, with one end open.
        small = r * (1 if flag else (0.5, 0.7, 0.9, 0.95)[raw[9] % 4])
        t = min(small, h) * (0.01, 0.1, 0.3, 0.45)[pick]
        loop = polygon((0, 0), (small, 0), (r, h), (0, h))
        part.turn("cup", "new", loop, 0.0, math.tau)
        part.shell(t, part.extreme(0, 0, 1))
        # How much smaller the copy of the wall is, at the same height.
        slope = math.hypot(h, r - small) / h
        inner = [small + (r - small) * t / h - t * slope, r - t * slope]
        whole, side = frustum(small, r, h)
        hollow, inside = frustum(*inner, h - t)
        v = whole - hollow
        a = side + P * small**2 + P * (r * r - inner[1] ** 2) + inside + P * inner[0] ** 2
        level = (h + t) / 2
        for radius, way in (((inner[0] + inner[1]) / 2, -1), (small + (r - small) * level / h, 1)):
            for i, j in SIDES:
                tilt = (small - r) / h
                beside((i * radius, j * radius, level), (way * i, way * j, way * tilt), 0.1 * t)
        beside((0, 0, t), (0, 0, 1), 0.1 * min(t, h - t))
        point(False, min(0.4 * inner[0], 0.2 * h), 0, 0, h - 0.1 * min(h - t, r))
        part.clear = min(part.clear, 0.05 * min(h - t, r))
        lo, hi = round_lo, round_hi
        faces = {"plane": 3, "cylinder" if flag else "cone": 2}
    elif family == "bowl":
        # A half ball, open at its flat side, or a hollow ball.
        t = r * (0.01, 0.1, 0.4, 0.8)[pick]
        q = r - t
        rounding = dict(type="arc", start=[r, 0], end=[0, r], center=[0, 0], radius=r, ccw=True)
        line = lambda a, b: dict(type="line", start=a, end=b)
        if flag:
            loop = [line([0, 0], [r, 0]), rounding, line([0, r], [0, 0])]
            v, a = 2 / 3 * P * (r**3 - q**3), 2 * P * (r * r + q * q) + P * (r * r - q * q)
            lo, hi = round_lo, (r, r, r)
            faces = {"plane": 1, "sphere": 2}
        else:
            loop = [dict(rounding, start=[0, -r]), line([0, r], [0, -r])]
            v, a = 4 / 3 * P * (r**3 - q**3), 4 * P * (r * r + q * q)
            lo, hi = (-r, -r, -r), (r, r, r)
            faces = {"sphere": 2}
            part.shells = 2
        part.turn("ball", "new", dict(segments=loop), 0.0, math.tau)
        part.shell(t, *([part.extreme(0, 0, -1)] if flag else []))
        lean = math.sqrt(1 / 3)
        for i, j in itertools.product((-1, 1), repeat=2):
            way = (i * lean, j * lean, lean)
            beside([q * n for n in way], [-n for n in way], 0.1 * min(t, q))
            beside([r * n for n in way], way, 0.1 * t)
        point(False, 0.05 * q, 0, 0, 0.1 * q)
        # Its walls are curved both ways, so a mesh cuts off up to twice its deflection.
        part.clear /= 2
    elif family == "tub":
        # Rounded corners, with a radius above, equal to and below the wall.
        c = d / 2 * (0.1, 0.3, 0.6, 0.9)[pick]
        t = min(c * (0.4, 1, 1.5, 0.9)[raw[9] % 4], 0.4 * d, 0.6 * h)
        extrude("block", "new", 0, h, w, d)
        part.blend("round", "fillet", c, dict(type="parallel", direction=part.axes[2]))
        part.shell(t, part.extreme(0, 0, 1))
        rest = max(c - t, 0) if abs(c - t) > 1e-9 * c else 0
        x, y = w - 2 * t, d - 2 * t
        outer, inner = w * d - 4 * CORNER * c * c, x * y - 4 * CORNER * rest * rest
        v = outer * h - inner * (h - t)
        a = 2 * outer + (2 * (w + d) - (8 - 2 * P) * c) * h
        a += (2 * (x + y) - (8 - 2 * P) * rest) * (h - t)
        level, lean = (h + t) / 2, math.sqrt(0.5)
        for i, j in itertools.product((-1, 1), repeat=2):
            # The middle of the rounded corner outside. Inside, the corner is less round, or sharp.
            spot = (i * (w / 2 - FILLET * c * lean), j * (d / 2 - FILLET * c * lean), level)
            beside(spot, (i, j, 0), 0.1 * min(FILLET * c, t))
            near = 0.1 * min(t, x, y)
            if rest:
                spot = (i * (x / 2 - FILLET * rest * lean), j * (y / 2 - FILLET * rest * lean), level)
                beside(spot, (-i, -j, 0), 0.1 * min(FILLET * rest, t))
            else:
                point(False, near, i * (x / 2 - near), j * (y / 2 - near), level)
        beside((0, 0, t), (0, 0, 1), 0.1 * min(t, h - t))
        beside((0, y / 2, level), (0, -1, 0), 0.1 * t)
        faces = {"plane": 11, "cylinder": 8 if rest else 4}
    elif family == "pan":
        # The same for the rounded edge round the bottom of a disc.
        c = min(r, h) * (0.1, 0.3, 0.5, 0.7)[pick]
        t = min(c * (0.4, 1, 1.5, 0.9)[raw[9] % 4], 0.6 * h, 0.6 * r)

        def rounded(radius, high, c):
            """Volume, side and bottom of a disc with a rounded lower edge."""
            lost = c * c * (radius - c / 2) - P * c * c / 4 * (radius - c + 4 * c / (3 * P))
            skin = 2 * P * radius * (high - c) + P * (radius - c) ** 2
            skin += 2 * P * (radius - c + 2 * c / P) * P * c / 2
            return P * radius**2 * high - 2 * P * lost, skin

        extrude("disc", "new", 0, h, 2 * r)
        part.blend("round", "fillet", c, dict(type="face", direction=part.way(0, 0, -1)))
        part.shell(t, part.extreme(0, 0, 1))
        rest = max(c - t, 0) if abs(c - t) > 1e-9 * c else 0
        q = r - t
        (outer, skin), (inner, inside) = rounded(r, h, c), rounded(q, h - t, rest)
        v, a = outer - inner, skin + inside + P * (r * r - q * q)
        lean = math.sqrt(0.5)
        for i, j in SIDES:
            level = (h + max(c, t)) / 2
            beside((i * r, j * r, level), (i, j, 0), 0.1 * t)
            beside((i * q, j * q, level), (-i, -j, 0), 0.1 * min(t, q))
            size = FILLET * c * lean
            beside((i * (r - size), j * (r - size), size), (i, j, -1), 0.1 * min(FILLET * c, t))
            if rest:
                size = FILLET * rest * lean
                beside((i * (q - size), j * (q - size), t + size), (-i, -j, 1), 0.1 * min(FILLET * rest, t))
            else:
                near = 0.1 * min(t, q, h - t)
                point(False, near, i * (q - near), j * (q - near), t + near)
        beside((0, 0, t), (0, 0, 1), 0.1 * min(t, h - t))
        part.clear /= 2
        lo, hi = round_lo, round_hi
        faces = {"plane": 3, "cylinder": 2, "torus": 2 if rest else 1}
    elif family == "step":
        # A boss that is hollow too, or too thin for that. Open from below.
        boss, high = 4 * s, 5 * s
        t = min(boss * (0.05, 0.5, 0.9, 1.2)[pick], 0.6 * h)
        extrude("disc", "new", 0, h, 2 * r)
        extrude("boss", "join", h, h + high, 2 * boss)
        part.shell(t, part.extreme(0, 0, -1))
        q, inner = r - t, max(boss - t, 0)
        v = P * (r * r * h + boss**2 * high - q * q * (h - t) - inner**2 * high)
        a = 2 * P * (r * r + r * h + boss * high + q * (h - t) + inner * high)
        for i, j in SIDES:
            beside((i * r, j * r, h / 2), (i, j, 0), 0.1 * t)
            beside((i * q, j * q, (h - t) / 2), (-i, -j, 0), 0.1 * min(t, h - t))
            level = h + (high - t) / 2 if high > t else h + high / 2
            beside((i * boss, j * boss, level), (i, j, 0), 0.1 * min(t, boss))
            if inner:
                beside((i * inner, j * inner, level), (-i, -j, 0), 0.1 * min(t, inner))
            # Just behind the inside corner, where a rounded wall would have a hollow.
            near = boss + 0.15 * t
            if inner:
                point(True, 0.1 * t, i * (inner + 0.15 * t), j * (inner + 0.15 * t), h - 0.85 * t)
        # Below the disc, between the hollow of the boss and the wall.
        beside(((inner + q) / 2, 0, h - t), (0, 0, -1), 0.1 * min(t, h - t))
        if not inner:
            point(True, 0.1 * t, 0, 0, h - 0.8 * t)
            point(False, 0.05 * (h - t), 0, 0, h - t - 0.1 * (h - t))
        lo, hi = round_lo, (r, r, h + high)
        faces = {"plane": 5 if inner else 4, "cylinder": 4 if inner else 3}
    elif family == "bored":
        # A hole through the whole part, which gets a wall as well.
        t = min(d, h) * (0.01, 0.05, 0.1, 0.15)[pick]
        q = (d / 2 - 2 * t) * (0.1, 0.4, 0.7, 0.9)[raw[9] % 4]
        extrude("block", "new", 0, h, w, d)
        extrude("hole", "cut", -s, h + s, 2 * q)
        part.shell(t, part.extreme(0, 0, 1))
        x, y, wide = w - 2 * t, d - 2 * t, q + t
        floor = x * y - P * wide**2
        v = (w * d - P * q * q) * h - floor * (h - t)
        a = 2 * (w * d - P * q * q) + 2 * (w + d + P * q) * h + 2 * (x + y + P * wide) * (h - t)
        level = (h + t) / 2
        for i, j in SIDES:
            beside((i * q, j * q, level), (-i, -j, 0), 0.1 * min(t, q))
            # Where the hole is wide, there is little room beside its wall.
            room = y / 2 - wide
            beside((i * wide, j * wide, level), (i, j, 0), 0.1 * min(t, wide, room))
        beside((x / 2, 0, level), (-1, 0, 0), 0.1 * t)
        beside(((x / 2 + wide) / 2, 0, t), (0, 0, 1), 0.1 * min(t, h - t))
        faces = {"plane": 12, "cylinder": 2}
    else:
        # An inside corner. The wall behind it is sharp, and not round.
        x, y = 0.4 * w, 0.4 * d
        t = min(x, y) * (0.01, 0.1, 0.3, 0.45)[pick]
        t = min(t, 0.45 * h)
        ell = [(0, 0), (w, 0), (w, y), (x, y), (x, d), (0, d)]
        part.sketch("ell", "new", 0, h, polygon(*ell))
        ends = [part.extreme(0, 0, 1)] + [part.extreme(0, 0, -1)] * flag
        part.shell(t, *ends)
        outer = w * y + x * (d - y)
        inner = (w - 2 * t) * (y - 2 * t) + (x - 2 * t) * (d - y)
        depth = h if flag else h - t
        v = outer * h - inner * depth
        a = 2 * (w + d) * h + 2 * (w + d - 4 * t) * depth + 2 * outer - (2 * inner if flag else 0)
        level = h - depth / 2
        near = 0.1 * min(t, x - 2 * t, y - 2 * t)
        for way, solid in ((1, True), (-1, False)):
            point(solid, near, x - t + way * near, y - t + way * near, level)
        beside((w / 2, t, level), (0, 1, 0), 0.1 * min(t, y - 2 * t))
        beside(((w + x) / 2, y - t, level), (0, -1, 0), 0.1 * min(t, y - 2 * t))
        beside((t, d / 2, level), (1, 0, 0), 0.1 * min(t, x - 2 * t))
        beside((x - t, (d + y) / 2, level), (-1, 0, 0), 0.1 * min(t, x - 2 * t))
        if not flag:
            beside((x / 2, y / 2, t), (0, 0, 1), 0.1 * min(t, h - t))
        lo, hi = (0, 0, 0), (w, d, h)
        faces = {"plane": 14 if flag else 15}
    # A cyclic permutation of the axes keeps the order of each pair of bounds.
    bounds = dict(min=part.at(*lo), max=part.at(*hi))
    return dict(
        format="lupabench.case/1",
        history=dict(format="lupabench.history/3", id=key, features=part.steps),
        expected=dict(
            volume=v,
            area=a,
            bbox=bounds,
            witnesses=part.points,
            clearance=part.clear,
            shells=part.shells,
        ),
        parameters=dict(group=group, family=family, variant=variant, scale=s, share=share),
        expected_face_kinds=faces,
    )


def pool(seed=1, each=24):
    """Each time that steps join version 3, their families follow as a round of their own. So the earlier cases stay as they are. The last
    round adds no steps: its fillets are those of version 2, at corners that no earlier case has."""
    rounds = (
        (RICHER_FAMILIES, case),
        (EDIT_FAMILIES, edits.case),
        (CROSSING_FAMILIES, crossings.case),
        (SHAPE_FAMILIES, shapes.case),
        (CORNER_FAMILIES, corners.case),
    )
    for families, build in rounds:
        yield from records(each * len(families), seed, families, build)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--each", type=int, default=24, help="groups of each family")
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    source = f"lupabench-richer/1 seed={a.seed}"
    print(write_suite(a.output, "precision", source, "Apache-2.0", pool(a.seed, a.each)), "cases written")
