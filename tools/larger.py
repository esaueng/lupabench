"""Plates and shafts with many holes, to show what a kernel does as a part grows.

A series is one design with more and more holes and nothing else changed. A plate is cut one hole
at a time, and once more with all of its holes in one step. Every value follows from the
dimensions, those of a cross-hole by elliptic integrals. See docs/larger-parts.md."""

import argparse
import math
from pathlib import Path

from intelligence import holdout
from precision import extrusion, prism, setting
from suites import SIDES, astride, encode, write_suite

# Rows and columns of holes, and the ways to cut them.
GRIDS = ((2, 5), (10, 10), (20, 20), (25, 40))
WAYS = ("each", "once")
CROSS_HOLES = (1, 3, 5, 10, 20, 30)
# Parts that are tiny, large or far away stop here. They test the place and the size, and those
# in round sizes how it goes on from there.
MOST = dict(drilled=100, crossed=10)
# The pattern, and the radius of a hole in tenths of the distance between two.
PLATES = (("square", 2.5), ("staggered", 4.5))
# The pattern, and the radius of a hole in tenths of that of the shaft.
SHAFTS = (("row", 2), ("seam", 2), ("cross", 5), ("spiral", 2))
FAMILIES = dict(drilled=PLATES, crossed=SHAFTS)
# Turns by 3-4-5 triangles, so that no machine rounds them in another way.
TURN = complex(0.8, 0.6)


def elliptic(k):
    """The complete elliptic integrals K and E for the modulus k, by the arithmetic-geometric
    mean. It needs square roots only, which every machine rounds alike."""
    a, b, c, total, weight = 1.0, math.sqrt(1 - k * k), k, k * k / 2, 1.0
    # Past this the two means can differ by a last digit for ever.
    while c > 1e-16:
        a, b, c = (a + b) / 2, math.sqrt(a * b), (a - b) / 2
        total += weight * c * c
        weight *= 2
    whole = math.pi / (2 * a)
    return whole, whole * (1 - total)


def cross_hole(shaft, hole):
    """What a hole through the middle of a shaft takes away: the volume, the area of the shaft's
    side, and the area of its own wall."""
    k = hole / shaft
    whole, part = elliptic(k)
    rest = (1 - k * k) * whole
    return (
        8 / 3 * shaft**3 * ((1 + k * k) * part - rest),
        8 * shaft**2 * (part - rest),
        8 * shaft * hole * part,
    )


def drilled(kind, grid, way, s, axes, at):
    pattern, r = kind[0], kind[1] * s
    rows, columns = grid
    pitch, t = 10 * s, 8 * s
    shift = pitch / 2 if pattern == "staggered" else 0.0
    down = 0.9 * pitch if shift else pitch
    a, b = (columns + 1) * pitch + shift, (rows + 1) * down
    spots = [
        ((j + 1) * pitch - a / 2 + (i % 2) * shift, (i + 1) * down - b / 2)
        for i in range(rows)
        for j in range(columns)
    ]
    n = len(spots)
    cuts = [prism("cut", at(x, y, 0), -s, t + s, 2 * r, axes=axes) for x, y in spots]
    if way == "once":
        cuts = [extrusion("cut", -s, t + s, [p for c in cuts for p in c["profiles"]])]
    flat = a * b - n * math.pi * r * r
    witnesses = [(at(x, y, t / 2), True) for x in (-0.49 * a, 0.49 * a) for y in (-0.49 * b, 0.49 * b)]
    for x, y in spots:
        # Close to both ends, so a hole that stops short is seen.
        witnesses += [(at(x, y, z), False) for z in (0.05 * t, 0.95 * t)]
        for u, v in SIDES:
            near = astride((x + u * r, y + v * r, t / 2), (-u, -v, 0), 0.1 * r)
            witnesses += [(at(*point), solid) for point, solid in near]
    return [prism("new", at(0, 0, 0), 0, t, a, b, axes=axes), *cuts], dict(
        volume=flat * t,
        area=2 * flat + 2 * (a + b) * t + n * 2 * math.pi * r * t,
        bbox=dict(min=at(-a / 2, -b / 2, 0), max=at(a / 2, b / 2, t)),
        witnesses=witnesses,
        clearance=min(0.05 * r, 0.01 * min(a, b), 0.05 * t),
        shells=1,
    ), dict(plane=6, cylinder=n)


def crossed(kind, n, way, s, axes, at):
    pattern, share = kind
    shaft, r = 10 * s, share * s
    pitch = 2.5 * r
    length = (n + 1) * pitch
    x, y, z = axes
    features = [prism("new", at(0, 0, 0), 0, length, 2 * shaft, axes=axes)]
    witnesses = []
    turned = TURN if pattern != "seam" else complex(1, 0)
    for i in range(n):
        height = (i + 1) * pitch
        c, d = turned.real, turned.imag
        along = [c * p + d * q for p, q in zip(x, y)]
        # The third axis of the sketch is the way of the hole, and the shaft is its first.
        aside = [c * q - d * p for p, q in zip(x, y)]
        frame = (z, aside, [-p for p in along])
        reach = shaft + s
        features.append(prism("cut", at(0, 0, height), -reach, reach, 2 * r, axes=frame))

        def beside(depth, off, up):
            """A point at a depth along the hole, and off its middle to the side and up."""
            return at(c * depth - d * off, d * depth + c * off, height + up)

        witnesses += [(beside(depth * shaft, 0, 0), False) for depth in (-0.9, 0, 0.9)]
        for depth in (-0.5, 0.5):
            for u, v in SIDES:
                near = astride((depth * shaft, u * r, v * r), (0, -u, -v), 0.1 * r)
                witnesses += [(beside(*point), solid) for point, solid in near]
        if pattern == "cross":
            turned *= 1j
        elif pattern == "spiral":
            turned *= TURN
            turned /= math.sqrt(turned.real**2 + turned.imag**2)
    # Between the holes, and at both ends.
    witnesses += [(at(0, 0, (i + 0.5) * pitch), True) for i in range(n + 1)]
    volume, side, wall = cross_hole(shaft, r)
    disc = math.pi * shaft * shaft
    return features, dict(
        volume=disc * length - n * volume,
        area=2 * disc + 2 * math.pi * shaft * length + n * (wall - side),
        bbox=dict(min=at(-shaft, -shaft, 0), max=at(shaft, shaft, length)),
        witnesses=witnesses,
        clearance=0.05 * r,
        shells=1,
    ), dict(plane=2, cylinder=1 + n)


def series(count, seed):
    """Every kind of every family in the four settings of the boundary pool, `count` times."""
    for i in range(count):
        for family, kinds in FAMILIES.items():
            for kind in kinds:
                for variant in range(4):
                    yield f"larger-{family}-{kind[0]}-{seed}-{i:04d}-{variant}", family, kind, variant


def records(count, seed, most=math.inf):
    """Every part with no more than so many holes."""
    if not 1 <= count <= 1000 or seed < 0:
        raise ValueError("invalid count or seed")
    for group, family, kind, variant in series(count, seed):
        _, s, axes, at = setting(group, variant)
        round_sized = variant == 1
        if round_sized:
            # The shafts are 10 mm in radius, and most of their holes 2 mm.
            s = 1.0
        build, sizes, ways = (drilled, GRIDS, WAYS) if family == "drilled" else (crossed, CROSS_HOLES, WAYS[:1])
        for size in sizes:
            holes = math.prod(size) if family == "drilled" else size
            if holes > most or (holes > MOST[family] and not round_sized):
                continue
            for way in ways:
                # The parts of a series stay in one split.
                key = next(
                    k
                    for k in (f"{group}-{way}-{holes:04d}-{salt}" for salt in range(10000))
                    if holdout(k) == holdout(group)
                )
                features, expected, faces = build(kind, size, way, s, axes, at)
                yield key, encode(
                    dict(
                        format="lupabench.case/1",
                        history=dict(format="lupabench.history/1", id=key, features=features),
                        expected=expected,
                        parameters=dict(
                            group=group,
                            family=family,
                            pattern=kind[0],
                            variant=variant,
                            scale=s,
                            holes=holes,
                            way=way,
                        ),
                        expected_face_kinds=faces,
                    )
                )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--count", type=int, default=1)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    source = f"lupabench-larger/1 seed={a.seed}"
    print(write_suite(a.output, "precision", source, "Apache-2.0", records(a.count, a.seed)), "cases written")
