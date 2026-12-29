"""Analytic development stress tests with related variants assigned to one split."""

import argparse
import hashlib
import math
from pathlib import Path

from intelligence import holdout
from suites import SIDES, STRESS_FAMILIES, astride, encode, write_suite

AXES = ((1, 0, 0), (0, 1, 0), (0, 0, 1))


def obround(centre_distance, radius, ccw=True):
    """Two parallel lines joined by tangent half circles, at local (0,0)."""
    x, r = centre_distance / 2, radius
    a, b, c, d = [-x, -r], [x, -r], [x, r], [-x, r]
    path = [(a, b, None), (b, c, [x, 0]), (c, d, None), (d, a, [-x, 0])]
    if not ccw:
        path = [(end, start, centre) for start, end, centre in reversed(path)]
    return dict(
        segments=[
            dict(type="line", start=start, end=end)
            if centre is None
            else dict(
                type="arc", start=start, end=end, center=centre, radius=r, ccw=ccw
            )
            for start, end, centre in path
        ]
    )


def extrusion(op, bottom, top, placed):
    return {
        "type": "extrude",
        "name": op,
        "operation": op,
        "from": bottom,
        "to": top,
        "profiles": placed,
    }


def prism(op, origin, bottom, top, width, depth=None, axes=AXES):
    """Rectangle or circle at local (0,0). Width is the circle diameter."""
    if depth is None:
        segments = [dict(type="circle", center=[0, 0], radius=width / 2, ccw=True)]
    else:
        x, y = width / 2, depth / 2
        pts = [[-x, -y], [x, -y], [x, y], [-x, y]]
        segments = [
            dict(type="line", start=a, end=b) for a, b in zip(pts, pts[1:] + pts[:1])
        ]
    frame = dict(origin=origin, x=axes[0], y=axes[1], z=axes[2])
    placed = dict(frame=frame, profile=dict(outer=dict(segments=segments), holes=[]))
    return extrusion(op, bottom, top, [placed])


def setting(group, variant):
    """The scale, orientation and place of one variant, all from the group's hash."""
    raw = hashlib.sha256(group.encode()).digest()
    s = (1 + int.from_bytes(raw[:4], "big") / 2**32) * (0.05, 1.0, 50.0, 1.0)[variant]
    # Cyclic permutation is a proper rotation. Shift one sibling far from zero.
    offset = variant % 3
    axes = AXES[offset:] + AXES[:offset]
    centre = [s * x for x in ((10000, -12000, 8000) if variant == 3 else (0, 0, 0))]

    def at(x, y, z):
        return [
            o + sum(a * b[i] for a, b in zip((x, y, z), axes))
            for i, o in enumerate(centre)
        ]

    return raw, s, axes, at


def case(key, group, family, variant):
    """Gauge, axial dimension and lateral clearances are all expressed in mm."""
    raw, s, axes, at = setting(group, variant)

    def extrude(*args):
        return prism(*args, axes=axes)

    h = (5 + raw[5] % 9) * s
    gap = (0.002, 0.01, 0.1, 0.5)[raw[6] % 4] * s
    r = 10 * s
    p = math.pi
    base = at(0, 0, 0)

    def beside(spot, outward, step):
        return [(at(*point), solid) for point, solid in astride(spot, outward, step)]

    # Where it is stated, no witness is closer to the surface.
    clear = None
    if family == "sleeve":
        inner = r - gap
        fs = [
            extrude("new", base, 0, h, 2 * r),
            extrude("cut", base, -s, h + s, 2 * inner),
        ]
        v = p * gap * (r + inner) * h
        area = 2 * p * (r + inner) * (gap + h)
        w = [(at(r - gap / 2, 0, h / 2), True), (at(0, 0, h / 2), False)]
        # All around the wall, which is thinner than a tenth of the bore.
        middle, near = r - gap / 2, 0.95 * inner
        w += [(at(u * middle, v * middle, h / 2), True) for u, v in SIDES[1:]]
        w += [(at(u * near, v * near, h / 2), False) for u, v in SIDES]
        clear = gap / 2
        faces = {"plane": 2, "cylinder": 2}
        lo, hi = (-r, -r, 0), (r, r, h)
    elif family == "ligament":
        # Two disjoint through-holes approach tangency without touching.
        a, b, t = 40 * s, 20 * s, 5 * s
        x = t + gap / 2
        fs = [extrude("new", base, 0, h, a, b)]
        fs.extend(extrude("cut", at(i, 0, 0), -s, h + s, 2 * t) for i in (-x, x))
        v = (a * b - 2 * p * t * t) * h
        area = 2 * (a * b + (a + b) * h) + 4 * p * t * (h - t)
        w = [
            (at(15 * s, 0, h / 2), True),
            (at(x, 0, h / 2), False),
            (at(-x, 0, h / 2), False),
        ]
        for way in (-1, 1):
            for i, j in SIDES:
                spot = (way * (x + i * t), j * t, h / 2)
                near = beside(spot, (-way * i, -j, 0), 0.1 * t)
                # Between the holes there is no room for a point in the material.
                w += near[1:] if i < 0 else near
        clear = 0.05 * t
        faces = {"plane": 6, "cylinder": 2}
        lo, hi = (-a / 2, -b / 2, 0), (a / 2, b / 2, h)
    elif family == "shoulder":
        a = r - gap
        fs = [extrude("new", base, -h, 0, 2 * r), extrude("join", base, 0, h, 2 * a)]
        v = p * (r * r + a * a) * h
        area = 2 * p * (r * r + (r + a) * h)
        w = [
            (at(0, 0, -h / 2), True),
            (at(0, 0, h / 2), True),
            (at(r + s, 0, 0), False),
        ]
        # The ledge, on all sides. It shows which end is the narrow one.
        ledge = r - gap / 2
        w += [
            (at(u * ledge, v * ledge, z), z < 0)
            for u, v in SIDES
            for z in (-h / 2, h / 2)
        ]
        clear = gap / 2
        faces = {"plane": 3, "cylinder": 2}
        lo, hi = (-r, -r, -h), (r, r, h)
    elif family == "lens":
        # Two equal cylinders overlap by gap. Their intersection narrows to a
        # sliver whose walls meet at a shallow angle along two straight edges.
        # Offset across y keeps each circle's start, on local x, outside it.
        y = r - gap / 2
        half = math.sqrt(gap / 2 * (r + y))
        angle = 2 * math.asin(half / r)
        fs = [
            extrude("new", at(0, -y, 0), 0, h, 2 * r),
            extrude("intersect", at(0, y, 0), -s, h + s, 2 * r),
        ]
        section = r * r * (angle - math.sin(angle))
        v = section * h
        area = 2 * section + 2 * r * angle * h
        w = [
            (at(0, 0, h / 2), True),
            (at(0, gap, h / 2), False),
            (at(0, -gap, h / 2), False),
        ]
        faces = {"plane": 2, "cylinder": 2}
        lo, hi = (-half, -gap / 2, 0), (half, gap / 2, h)
    elif family == "obround":
        # A tangent-continuous outline and an offset inner loop in one sketch.
        # The wall is gap thick, with arcs in both directions of travel.
        c, inner = 15 * s, r - gap
        profile = dict(outer=obround(c, r), holes=[obround(c, inner, ccw=False)])
        frame = dict(origin=base, x=axes[0], y=axes[1], z=axes[2])
        fs = [extrusion("new", 0, h, [dict(frame=frame, profile=profile)])]
        section = gap * (p * (r + inner) + 2 * c)
        v = section * h
        area = 2 * section + (2 * p * (r + inner) + 4 * c) * h
        w = [
            (at(0, r - gap / 2, h / 2), True),
            (at(-c / 2 - r + gap / 2, 0, h / 2), True),
            (at(0, 0, h / 2), False),
        ]
        faces = {"plane": 6, "cylinder": 4}
        lo, hi = (-c / 2 - r, -r, 0), (c / 2 + r, r, h)
    elif family == "twins":
        # One feature with two disjoint profiles whose flat sides nearly touch.
        c, y = 15 * s, r + gap / 2
        fs = [
            extrusion(
                "new",
                0,
                h,
                [
                    dict(
                        frame=dict(origin=at(0, i, 0), x=axes[0], y=axes[1], z=axes[2]),
                        profile=dict(outer=obround(c, r), holes=[]),
                    )
                    for i in (-y, y)
                ],
            )
        ]
        section = r * (p * r + 2 * c)
        v = 2 * section * h
        area = 4 * section + 4 * (p * r + c) * h
        w = [
            (at(0, y, h / 2), True),
            (at(0, -y, h / 2), True),
            # The gap is finer than the mesh. Its open end is wide enough to
            # classify. Area and face counts reveal bodies fused along it.
            (at(c / 2 + r, 0, h / 2), False),
        ]
        faces = {"plane": 8, "cylinder": 4}
        lo, hi = (-c / 2 - r, -y - r, 0), (c / 2 + r, y + r, h)
    else:
        a, b = 30 * s, 12 * s
        fs = [
            extrude("new", base, 0, h, a, b),
            extrude("cut", base, -s, h + s, gap, b + 2 * s),
        ]
        v = (a - gap) * b * h
        area = 2 * ((a - gap) * b + (a - gap + 2 * b) * h)
        w = [(at(x, 0, h / 2), True) for x in (-a / 4, a / 4)]
        w.append((at(0, 0, h / 2), False))
        w += beside((gap / 2, 0, h / 2), (-1, 0, 0), 0.05 * gap)
        w += beside((-gap / 2, 0, h / 2), (1, 0, 0), 0.05 * gap)
        clear = 0.025 * gap
        faces = {"plane": 12}
        lo, hi = (-a / 2, -b / 2, 0), (a / 2, b / 2, h)
    expected = dict(
        volume=v, area=area, bbox=dict(min=at(*lo), max=at(*hi)), witnesses=w
    )
    expected["shells"] = 2 if family in ("islands", "twins") else 1
    if clear is not None:
        expected["clearance"] = clear
    return dict(
        format="lupabench.case/1",
        history=dict(format="lupabench.history/1", id=key, features=fs),
        expected=expected,
        parameters=dict(group=group, family=family, variant=variant, scale=s, gap=gap),
        expected_face_kinds=faces,
    )


def records(groups, seed, families=STRESS_FAMILIES, build=case, kind="precision"):
    if not 1 <= groups <= 250000 or seed < 0:
        raise ValueError("invalid group count or seed")
    for i in range(groups):
        family = families[i % len(families)]
        group = f"{kind}-{family}-{seed}-{i:08d}"
        for variant in range(4):
            # Keep the original split function and select a suffix with the
            # same membership as the parent. Never reassign an existing ID.
            for salt in range(10000):
                key = f"{group}-{variant}-{salt}"
                if holdout(key) == holdout(group):
                    break
            else:
                raise ValueError("no matching split")
            yield key, encode(build(key, group, family, variant))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--groups", type=int, default=700)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    print(
        write_suite(
            a.output,
            "precision",
            f"lupabench-stress/2 seed={a.seed}",
            "Apache-2.0",
            records(a.groups, a.seed),
        ),
        "cases written",
    )
