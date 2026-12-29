"""Analytic parts with revolutions, fillets and chamfers, in history version 2.

Every volume, area, box and face count follows from the dimensions by Pappus's
theorem or elementary geometry, with no kernel involved."""

import argparse
import math
from pathlib import Path

from precision import prism, records, setting
from suites import FEATURE_FAMILIES, SIDES, astride, write_suite

# A blend may take from 1% to almost all of the smallest face beside it.
SHARES = (0.01, 0.1, 0.3, 0.9)
P = math.pi
# How far a unit fillet, or a unit chamfer, leaves the sharp corner behind.
FILLET, CHAMFER = math.sqrt(2) - 1, math.sqrt(0.5)
# A square corner less its inscribed quarter disc, for unit radius.
CORNER = 1 - P / 4


def outline(*steps):
    """A closed loop through points. A step may name the centre its curve turns
    about, counter-clockwise, on the way to the next point."""
    segments = []
    for i, (start, centre) in enumerate(steps):
        end = steps[(i + 1) % len(steps)][0]
        if centre is None:
            segments.append(dict(type="line", start=start, end=end))
        else:
            radius = math.dist(start, centre)
            arc = dict(type="arc", start=start, end=end, center=centre, radius=radius)
            segments.append(dict(arc, ccw=True))
    return dict(segments=segments)


def polygon(*points):
    return outline(*((list(p), None) for p in points))


def disc(u, v, radius):
    return dict(segments=[dict(type="circle", center=[u, v], radius=radius, ccw=True)])


def frustum(a, b, h):
    """Volume and side area between two radii."""
    side = P * (a + b) * math.hypot(h, a - b)
    return P * h / 3 * (a * a + a * b + b * b), side


def case(key, group, family, variant):
    raw, s, axes, at = setting(group, variant)
    x, y, z = (list(map(float, a)) for a in axes)
    base = at(0, 0, 0)
    share = SHARES[raw[6] % 4]
    flag = raw[7] % 2
    h = (5 + raw[5] % 9) * s
    r = 10 * s
    w, d = 24 * s, (10 + raw[8] % 9) * s

    def extrude(*args):
        return prism(*args, axes=(x, y, z))

    def revolve(op, loop, start=0.0, end=math.tau):
        """Turn a sketch of (radius, height) about the local z axis."""
        frame = dict(origin=base, x=x, y=z, z=[-c for c in y])
        placed = dict(frame=frame, profile=dict(outer=loop, holes=[]))
        turn = {"type": "revolve", "name": op, "operation": op, "profiles": [placed]}
        axis = dict(origin=base, direction=z)
        return {**turn, "axis": axis, "from": start, "to": end}

    def fillet(radius, *edges):
        return dict(type="fillet", name="fillet", radius=radius, edges=list(edges))

    def chamfer(distance, *edges):
        return dict(
            type="chamfer", name="chamfer", distance=distance, edges=list(edges)
        )

    def through(*p):
        return dict(type="through", point=at(*p))

    def nearest(*p):
        return dict(type="nearest", point=at(*p))

    block = w * d * h
    skin = 2 * (w * d + (w + d) * h)
    half = [w / 2, d / 2]
    lo, hi = (-w / 2, -d / 2, 0), (w / 2, d / 2, h)
    round_lo, round_hi = (-r, -r, 0), (r, r, h)
    # A sharp corner that a blend removes, or fills, is on the surface of a part
    # that is blended anywhere else, so it makes the best witness.
    middle = [(at(0, 0, h / 2), True)]
    # No witness is closer to the surface. Most are much farther away than this.
    clear = 2 * s

    def beside(spot, outward, step):
        return [(at(*point), solid) for point, solid in astride(spot, outward, step)]

    def walls(radius, height, way):
        """Both sides of a boss (1) or of a hole (-1), all around. They show where
        it stands and how wide it is."""
        points = []
        for u, v in SIDES:
            spot, outward = (u * radius, v * radius, height), (way * u, way * v, 0)
            points += beside(spot, outward, 0.1 * radius)
        return points

    def blend(corner, a, b, way=-1, share=FILLET):
        """Both sides of the middle of a blend of size `c`, where two faces that look
        along `a` and `b` met in a sharp corner. It cuts the corner off (-1) or
        fills it (1)."""
        outward = [(p + q) * math.sqrt(0.5) for p, q in zip(a, b)]
        spot = [p + way * share * c * n for p, n in zip(corner, outward)]
        return beside(spot, outward, 0.1 * share * c)

    def edges(share):
        """The same for all twelve edges of the block."""
        points = []
        for i, j in ((0, 1), (1, 2), (2, 0)):
            for p in (-1, 1):
                for q in (-1, 1):
                    corner, a, b = [0, 0, h / 2], [0, 0, 0], [0, 0, 0]
                    a[i], b[j] = p, q
                    for axis, way in ((i, p), (j, q)):
                        corner[axis] = [way * w / 2, way * d / 2, h * (way > 0)][axis]
                    points += blend(corner, a, b, share=share)
        return points

    def rims(radius, height, inward, way=-1, share=FILLET):
        """The same on four sides of a round edge that looks along z and either
        away from the axis or, with `inward`, towards it."""
        points = []
        for u, v in SIDES:
            side = (-u, -v, 0) if inward else (u, v, 0)
            corner = (u * radius, v * radius, height)
            points += blend(corner, side, (0, 0, 1), way, share)
        return points

    if family == "ring":
        # Either a fine bore or a thin wall.
        inner = r * (share if flag else 1 - share)
        fs = [revolve("new", polygon((inner, 0), (r, 0), (r, h), (inner, h)))]
        section = P * (r * r - inner * inner)
        v, area = section * h, 2 * section + 2 * P * (r + inner) * h
        lo, hi = round_lo, round_hi
        witnesses = [
            (at((r + inner) / 2, 0, h / 2), True),
            (at(0, 0, h / 2), False),
        ]
        clear = min(inner, (r - inner) / 2, clear)
        faces = {"plane": 2, "cylinder": 2}
    elif family == "sector":
        # A part turn, forwards or backwards from the sketch plane. Half of them
        # have an edge on the axis. The four angles end in the four quadrants.
        turn = (0.05, 2.5, 4.0, 6.0)[raw[6] % 4]
        inner = 0.0 if raw[9] % 2 else 3 * s
        sign = 1 if flag else -1
        loop = polygon((inner, 0), (r, 0), (r, h), (inner, h))
        fs = [revolve("new", loop, *sorted((0.0, sign * turn)))]
        section = turn / 2 * (r * r - inner * inner)
        v = section * h
        area = 2 * section + (turn * (r + inner) + 2 * (r - inner)) * h
        c, t = math.cos(turn), math.sin(turn)
        left = -r if turn >= P else min(r * c, inner * c)
        far = r if turn >= P / 2 else r * t
        near = -r if turn >= 1.5 * P else min(0.0, r * t)
        ys = sorted((sign * near, sign * far))
        lo, hi = (left, ys[0], 0), (r, ys[1], h)
        # Points on both sides of both ends of the turn.
        step = min(turn, math.tau - turn, 0.3) / 2
        witnesses = []
        for angle, part, solid in (
            (-step, 0.8, False),
            (step, 0.8, True),
            (turn - step, 0.3, True),
            (turn + step, 0.3, False),
        ):
            out, angle = inner + part * (r - inner), sign * angle
            point = at(out * math.cos(angle), out * math.sin(angle), h / 2)
            witnesses.append((point, solid))
        clear = (inner + 0.3 * (r - inner)) * math.sin(step)
        faces = {"plane": 4, "cylinder": 2 if inner else 1}
    elif family == "cone":
        # Pointed, or cut off at any share of its base.
        top = 0.0 if flag else r * share
        points = [(0, 0), (r, 0), (top, h), (0, h)]
        fs = [revolve("new", polygon(*(points[:2] + points[3:] if flag else points)))]
        v, side = frustum(r, top, h)
        area = side + P * (r * r + top * top)
        lo, hi = round_lo, round_hi
        mean = (r + top) / 2
        witnesses = [(at(mean, 0, 0.2 * h), True), (at(mean, 0, 0.8 * h), False)]
        clear = min(0.3 * (r - top) * h / math.hypot(h, r - top), 0.2 * h)
        faces = {"plane": 1 if flag else 2, "cone": 1}
    elif family == "dome":
        steps = (([0, 0], None), ([r, 0], [0, 0]), ([0, r], None))
        fs = [revolve("new", outline(*steps))]
        v, area = 2 / 3 * P * r**3, 3 * P * r * r
        lo, hi = round_lo, (r, r, r)
        far = 0.8 * r
        witnesses = [(at(far, 0, 0.2 * r), True), (at(far, 0, far), False)]
        clear = 0.1 * r
        faces = {"plane": 1, "sphere": 1}
    elif family == "ball":
        # One face, and no edge that a selector could name.
        fs = [revolve("new", outline(([0, -r], [0, 0]), ([0, r], None)))]
        v, area = 4 / 3 * P * r**3, 4 * P * r * r
        lo, hi = (-r, -r, -r), (r, r, r)
        witnesses = [(base, True), (at(0.7 * r, 0.7 * r, 0.7 * r), False)]
        faces = {"sphere": 1}
    elif family == "torus":
        # A whole tube, or its outer half on a cylindrical bore.
        tube = r * share
        out = r + tube
        lo, hi = (-out, -out, -tube), (out, out, tube)
        if flag:
            loop = outline(([r, -tube], [r, 0]), ([r, tube], None))
            v = 2 * P * (r + 4 * tube / (3 * P)) * P * tube**2 / 2
            area = 2 * P * (r + 2 * tube / P) * P * tube + 4 * P * r * tube
            faces = {"cylinder": 1, "torus": 1}
        else:
            loop = disc(r, 0, tube)
            v, area = 2 * P * P * r * tube**2, 4 * P * P * r * tube
            faces = {"torus": 1}
        fs = [revolve("new", loop)]
        witnesses = [(at(0, r + tube / 2, 0), True), (base, False)]
        clear = min(tube / 2, r - tube)
    elif family == "groove":
        # A half-round groove turned out of a shaft's side.
        g = h / 2 * share
        fs = [extrude("new", base, 0, h, 2 * r), revolve("cut", disc(r, h / 2, g))]
        v = P * r * r * h - 2 * P * (r - 4 * g / (3 * P)) * P * g * g / 2
        area = 2 * P * r * (r + h - 2 * g) + 2 * P * (r - 2 * g / P) * P * g
        lo, hi = round_lo, round_hi
        # The groove's own centre, and the material close to both sides of it. Moved
        # by a quarter of its radius, the groove takes one of those.
        clear = min(g / 5, (h / 2 - g) / 2)
        witnesses = [(at(r, 0, h / 2), False)]
        witnesses += [
            (at(r - clear, 0, h / 2 + side * (g + clear)), True) for side in (-1, 1)
        ]
        # Its wall, at the deepest place and halfway up both sides.
        for i, j in SIDES:
            witnesses += beside((i * (r - g), j * (r - g), h / 2), (i, j, 0), 0.1 * g)
        lean = math.sqrt(0.5)
        for way in (-1, 1):
            spot = (r - lean * g, 0, h / 2 + way * lean * g)
            witnesses += beside(spot, (1, 0, -way), 0.1 * g)
        clear = min(clear, 0.05 * g)
        faces = {"plane": 2, "cylinder": 2, "torus": 1}
    elif family == "rounded":
        # Fillets along one direction. Half are then drilled, so the history
        # goes on from a blended body.
        c = d / 2 * share
        fs = [
            extrude("new", base, 0, h, w, d),
            fillet(c, dict(type="parallel", direction=z)),
        ]
        section = w * d - 4 * CORNER * c * c
        v = section * h
        area = 2 * section + (2 * (w + d) - (8 - 2 * P) * c) * h
        witnesses = [(at(w / 4, 0, h / 2), True), (at(*half, h / 2), False)]
        for i in (-1, 1):
            for j in (-1, 1):
                corner = (i * w / 2, j * d / 2, h / 2)
                witnesses += blend(corner, (i, 0, 0), (0, j, 0))
        clear = min(0.05 * FILLET * c, clear)
        faces = {"plane": 6, "cylinder": 4}
        if flag:
            hole = 3 * s
            fs.append(extrude("cut", base, -s, h + s, 2 * hole))
            v -= P * hole * hole * h
            area += 2 * P * hole * (h - hole)
            witnesses.append((at(0, 0, h / 2), False))
            witnesses += walls(hole, h / 2, -1)
            clear = min(0.05 * hole, clear)
            faces["cylinder"] = 5
    elif family == "pebble":
        # Every edge at one radius: quarter cylinders, and an eighth of a ball
        # at each corner.
        c = min(d, h) / 2 * share
        fs = [extrude("new", base, 0, h, w, d), fillet(c, dict(type="all"))]
        i, j, k = (size - 2 * c for size in (w, d, h))
        flats, lengths = i * j + j * k + k * i, i + j + k
        v = i * j * k + 2 * c * flats + P * c * c * lengths + 4 / 3 * P * c**3
        area = 2 * flats + 2 * P * c * lengths + 4 * P * c * c
        witnesses = middle + edges(FILLET)
        clear = min(0.05 * FILLET * c, clear)
        faces = {"plane": 6, "cylinder": 12, "sphere": 8}
    elif family == "rim":
        c = min(r, h) * share
        fs = [
            extrude("new", base, 0, h, 2 * r),
            fillet(c, dict(type="face", direction=z)),
        ]
        lost = c * c * (r - c / 2) - P * c * c / 4 * (r - c + 4 * c / (3 * P))
        v = P * r * r * h - 2 * P * lost
        area = P * (r * r + (r - c) ** 2) + 2 * P * r * (h - c)
        area += 2 * P * (r - c + 2 * c / P) * P * c / 2
        lo, hi = round_lo, round_hi
        witnesses = middle + [(at(r, 0, h), False)] + rims(r, h, False)
        # Half as far as they are. The rim is curved both ways, so a mesh cuts off
        # up to twice its deflection.
        clear = min(0.025 * FILLET * c, clear)
        faces = {"plane": 2, "cylinder": 1, "torus": 1}
    elif family == "root":
        # A concave fillet where a boss meets its plate.
        a, t, boss = 40 * s, 4 * s, 6 * s
        c = h * share
        fs = [
            extrude("new", base, -t, 0, a, a),
            extrude("join", base, 0, h, 2 * boss),
            fillet(c, through(boss * math.cos(2), boss * math.sin(2), 0)),
        ]
        gained = c * c * (boss + c / 2) - P * c * c / 4 * (boss + c - 4 * c / (3 * P))
        v = a * a * t + P * boss * boss * h + 2 * P * gained
        area = 2 * a * a + 4 * a * t + P * (boss**2 - (boss + c) ** 2)
        area += 2 * P * boss * (h - c) + 2 * P * (boss + c - 2 * c / P) * P * c / 2
        lo, hi = (-a / 2, -a / 2, -t), (a / 2, a / 2, h)
        witnesses = middle + [
            (at(boss, 0, 0), True),
            (at(0.45 * a, 0, -t / 2), True),
            (at(0.45 * a, 0, h / 2), False),
        ]
        witnesses += walls(boss, (c + h) / 2, 1) + rims(boss, 0, False, 1)
        clear = min(0.05 * FILLET * c, 0.05 * boss, (h - c) / 2)
        faces = {"plane": 7, "cylinder": 1, "torus": 1}
    elif family == "cove":
        # A concave fillet along a straight edge.
        t = 4 * s
        c = (d - t) * share
        ell = [(0, 0), (w, 0), (w, t), (t, t), (t, d), (0, d)]
        frame = dict(origin=base, x=x, y=y, z=z)
        blank = extrude("new", base, 0, h, w, d)
        blank["profiles"] = [
            dict(frame=frame, profile=dict(outer=polygon(*ell), holes=[]))
        ]
        fs = [blank, fillet(c, through(t, t, h / 3))]
        section = w * d - (w - t) * (d - t) + CORNER * c * c
        v = section * h
        area = 2 * section + (2 * (w + d) - (2 - P / 2) * c) * h
        lo, hi = (0, 0, 0), (w, d, h)
        witnesses = [
            (at(t / 2, t / 2, h / 2), True),
            (at(t, t, h / 2), True),
            (at(w / 2, t / 2, h / 2), True),
            (at(0.95 * w, 0.95 * d, h / 2), False),
        ]
        witnesses += blend((t, t, h / 2), (1, 0, 0), (0, 1, 0), 1)
        clear = min(0.05 * FILLET * c, clear)
        faces = {"plane": 8, "cylinder": 1}
    elif family == "bevel":
        # One edge of a block, named from a point off the part.
        c = d * share
        corner = [half[0] + s, half[1] + s, h / 2]
        fs = [extrude("new", base, 0, h, w, d), chamfer(c, nearest(*corner))]
        v = block - c * c / 2 * h
        area = skin - c * c - (2 - math.sqrt(2)) * c * h
        # Both ends of the edge. A deep chamfer on another edge can reach one.
        witnesses = [(at(-w / 4, 0, h / 2), True)]
        witnesses += [(at(*half, height), False) for height in (0, h)]
        witnesses += blend((*half, h / 2), (1, 0, 0), (0, 1, 0), share=CHAMFER)
        clear = min(0.05 * CHAMFER * c, clear)
        faces = {"plane": 7}
    elif family == "crown":
        c = min(r, h) * share
        fs = [
            extrude("new", base, 0, h, 2 * r),
            chamfer(c, dict(type="extreme", direction=z)),
        ]
        tip, side = frustum(r, r - c, c)
        v = P * r * r * (h - c) + tip
        area = P * (r * r + (r - c) ** 2) + 2 * P * r * (h - c) + side
        lo, hi = round_lo, round_hi
        witnesses = middle + [(at(r, 0, h), False)] + rims(r, h, False, share=CHAMFER)
        clear = min(0.05 * CHAMFER * c, clear)
        faces = {"plane": 2, "cylinder": 1, "cone": 1}
    elif family == "facets":
        # Every edge, with the flat corner that three chamfers leave.
        c = min(d, h) / 2 * share
        fs = [extrude("new", base, 0, h, w, d), chamfer(c, dict(type="all"))]
        i, j, k = (size - 2 * c for size in (w, d, h))
        v = block - 2 * c * c * (i + j + k) - 20 / 3 * c**3
        area = 2 * (i * j + j * k + k * i) + 4 * math.sqrt(2) * c * (i + j + k)
        area += 4 * math.sqrt(3) * c * c
        witnesses = middle + edges(CHAMFER)
        clear = min(0.05 * CHAMFER * c, clear)
        faces = {"plane": 26}
    else:
        # A countersunk hole. Its rim is the nearest edge to a point above it.
        hole = 3 * s
        c = min(h, d / 2 - hole) * share
        fs = [
            extrude("new", base, 0, h, w, d),
            extrude("cut", base, -s, h + s, 2 * hole),
            chamfer(c, nearest(0, 0, h + s)),
        ]
        seat, side = frustum(hole, hole + c, c)
        v = block - P * hole * hole * (h - c) - seat
        area = skin - P * (hole**2 + (hole + c) ** 2) + 2 * P * hole * (h - c) + side
        witnesses = [
            (at(0.4 * w, 0, h / 2), True),
            (at(0, 0, h / 2), False),
            (at(hole, 0, h), False),
        ]
        witnesses += walls(hole, (h - c) / 2, -1) + rims(hole, h, True, share=CHAMFER)
        clear = min(0.05 * CHAMFER * c, 0.05 * hole, (h - c) / 2)
        faces = {"plane": 6, "cylinder": 1, "cone": 1}
    # A cyclic permutation of the axes keeps the order of each pair of bounds.
    box = dict(min=at(*lo), max=at(*hi))
    return dict(
        format="lupabench.case/1",
        history=dict(format="lupabench.history/2", id=key, features=fs),
        expected=dict(
            volume=v,
            area=area,
            bbox=box,
            witnesses=witnesses,
            clearance=clear,
            shells=1,
        ),
        parameters=dict(
            group=group, family=family, variant=variant, scale=s, share=share
        ),
        expected_face_kinds=faces,
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--groups", type=int, default=640)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    print(
        write_suite(
            a.output,
            "precision",
            f"lupabench-features/2 seed={a.seed}",
            "Apache-2.0",
            records(a.groups, a.seed, FEATURE_FAMILIES, case),
        ),
        "cases written",
    )
