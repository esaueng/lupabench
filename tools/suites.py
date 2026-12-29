"""Generate original designs or package pinned STEP files, with no network access."""

import argparse
import hashlib
import json
import math
import tempfile
from pathlib import Path

FAMILIES = (
    "block",
    "disc",
    "tube",
    "plate",
    "pocket",
    "shaft",
    "flange",
    "rib",
    "housing",
    "thin",
)
STRESS_FAMILIES = (
    "ligament",
    "sleeve",
    "shoulder",
    "islands",
    "lens",
    "obround",
    "twins",
)
# Version 2 histories. A separate pool, so the first pools keep their digests.
FEATURE_FAMILIES = (
    "ring",
    "sector",
    "cone",
    "dome",
    "ball",
    "torus",
    "groove",
    "rounded",
    "pebble",
    "rim",
    "root",
    "cove",
    "bevel",
    "crown",
    "facets",
    "sink",
)
# Version 3 histories: patterns and mirrors, then shells.
RICHER_FAMILIES = (
    "row",
    "grid",
    "bolts",
    "fan",
    "pads",
    "posts",
    "halves",
    "pair",
    "hands",
    "wheel",
    "ends",
    "tray",
    "tank",
    "channel",
    "sieve",
    "cells",
    "hive",
    "cup",
    "bowl",
    "tub",
    "pan",
    "step",
    "bored",
    "ell",
)
# And edits of a finished part by its faces.
EDIT_FAMILIES = (
    "lift",
    "crossed",
    "terrace",
    "leaning",
    "bevelled",
    "rims",
    "mouth",
    "wider",
    "depth",
    "walls",
    "wander",
    "shifted",
    "filled",
    "bared",
    "sharp",
    "rounder",
    "bevels",
    "later",
)
# Those whose faces cross a hole, a slot or a chamfer on the way.
CROSSING_FAMILIES = (
    "behind",
    "aside",
    "notched",
    "tilted",
    "rejoined",
)
# Extrusions up to a face, sweeps, lofts, drafts and unequal chamfers.
SHAPE_FAMILIES = (
    "upto",
    "piped",
    "framed",
    "hopper",
    "funnel",
    "drafted",
    "drawn",
    "uneven",
    "copied",
)
# Fillets where edges meet or end, where a face runs out, and after other fillets.
CORNER_FAMILIES = (
    "peak",
    "bin",
    "nook",
    "stand",
    "order",
    "stop",
    "brink",
    "again",
)
VERSION_3_FAMILIES = RICHER_FAMILIES + EDIT_FAMILIES + CROSSING_FAMILIES + SHAPE_FAMILIES + CORNER_FAMILIES
LICENSE = {"zero": "Apache-2.0", "arcade": "CC-BY-4.0"}


# The four ways along the first two axes.
SIDES = ((1, 0), (-1, 0), (0, 1), (0, -1))


def astride(spot, outward, step):
    """Points close to a wall: one in the material and one out of it. `step` is how
    far the wall moves when its feature is a tenth too large or too small. Each
    point is half as far from it, so either mistake puts one on the wrong side."""
    gap = step / 2 / math.hypot(*outward)
    return [
        ([p + way * gap * n for p, n in zip(spot, outward)], solid)
        for way, solid in ((-1, True), (1, False))
    ]


def encode(value):
    return (
        json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":")) + "\n"
    ).encode()


def write_suite(output, kind, source, license_id, records):
    """Publish the index only after every design has been written. A record is an ID and its data, and may have
    a STEP file that goes with it."""
    output = Path(output)
    if output.exists():
        raise ValueError(f"output already exists: {output}")
    output.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=output.parent) as tmp:
        root = Path(tmp) / "suite"
        cases = root / "cases"
        cases.mkdir(parents=True)
        entries = []
        suffix = ".step" if kind == "external" else ".json"
        for key, data, *file in records:
            if (
                not key.isascii()
                or not key.replace("-", "").isalnum()
                or len(key) > 128
            ):
                raise ValueError("invalid case ID")
            with (cases / (key + suffix)).open("xb") as handle:
                handle.write(data)
            for step in filter(None, file):
                (cases / f"{key}.step").write_bytes(step)
            entries.append([key, hashlib.sha256(data).hexdigest()])
        if not entries:
            raise ValueError("no input cases")
        manifest = {
            "format": "lupabench.suite/1",
            "suite": kind,
            "source": source,
            "license": license_id,
            "entries": sorted(entries),
        }
        (root / "manifest.json").write_bytes(encode(manifest))
        root.rename(output)
    return len(entries)


def design(family, seed, index, scale=1.0, holes=None):
    """Independent formulas for centred blanks, contained pockets and disjoint holes."""
    if family not in FAMILIES or not 0.01 <= scale <= 100:
        raise ValueError("unsupported family or scale")
    raw = hashlib.sha256(encode([family, seed, index])).digest()
    # Integral ratios leave clearance even at the parameter extremes.
    s = (1 + int.from_bytes(raw[:3], "big") / 2**24) * scale
    w, d, h = 60 * s, (30 + raw[3] % 16) * s, (6 + raw[4] % 15) * s
    if family == "thin":
        h = s * (0.4 + raw[5] / 500)
    radius = w / 2
    pi = math.pi
    origin = [float((raw[i] % 9 - 4) * 100) * scale for i in (6, 7, 8)]

    def world(x, y, z):
        return [a + b for a, b in zip(origin, (x, y, z))]

    features = []
    witnesses = []

    def witness(x, y, z, material):
        witnesses.append([world(x, y, z), material])

    def extrude(op, z0, z1, width, depth=None, x=0, y=0):
        frame = {
            "origin": world(x, y, 0),
            "x": [1, 0, 0],
            "y": [0, 1, 0],
            "z": [0, 0, 1],
        }
        if depth is None:
            segments = [
                {"type": "circle", "center": [0, 0], "radius": width / 2, "ccw": True}
            ]
        else:
            a, b = width / 2, depth / 2
            corners = [[-a, -b], [a, -b], [a, b], [-a, b]]
            segments = [
                {"type": "line", "start": u, "end": v}
                for u, v in zip(corners, corners[1:] + corners[:1])
            ]
        region = {"outer": {"segments": segments}, "holes": []}
        features.append(
            {
                "type": "extrude",
                "name": f"{op}-{len(features)}",
                "operation": op,
                "from": z0,
                "to": z1,
                "profiles": [{"frame": frame, "profile": region}],
            }
        )

    round_base = family in ("disc", "shaft", "flange", "tube")
    if round_base:
        d = w
        extrude("new", 0, h, w)
        volume, area = pi * radius**2 * h, 2 * pi * radius * (radius + h)
    else:
        extrude("new", 0, h, w, d)
        volume, area = w * d * h, 2 * (w * d + (w + d) * h)
    top = h
    witness(w * 0.46, 0, h / 2, True)
    # No witness is closer to the surface than this.
    clear = min(0.04 * w, h / 2)

    def walls(x, y, a, b, z, way):
        """Both sides of a feature's four walls. They face away from the middle of
        a boss and towards the middle of a hole."""
        step = 0.1 * min(a, b)
        for u, v in SIDES:
            spot, outward = (x + u * a, y + v * b, z), (way * u, way * v, 0)
            for point, solid in astride(spot, outward, step):
                witness(*point, solid)
        return step / 2

    def level(z, height):
        """Both sides of a flat end that is `height` from where its feature starts."""
        for point, solid in astride((0, 0, z), (0, 0, 1), 0.1 * height):
            witness(*point, solid)
        return 0.05 * height
    if family in ("tube", "plate", "flange"):
        tools = []
        if round_base:
            tools.append((0, 0, (6 + raw[9] % 6) * s))
        if family == "plate":
            tools.extend(
                (i * w * 0.33, j * d * 0.3, 2 * s) for i in (-1, 1) for j in (-1, 1)
            )
        if family == "flange":
            # Lower a circular pattern to portable v1 features.
            n = 3 + raw[10] % 6
            for i in range(n):
                angle = math.tau * i / n
                tools.append(
                    (20 * s * math.cos(angle), 20 * s * math.sin(angle), 2 * s)
                )
        if holes is not None:
            if not 0 <= holes <= len(tools):
                raise ValueError("invalid feature count")
            tools = tools[:holes]
        for x, y, r in tools:
            extrude("cut", -s, h + s, r * 2, x=x, y=y)
            volume -= pi * r * r * h
            area += 2 * pi * r * (h - r)
            witness(x, y, h / 2, False)
            clear = min(clear, walls(x, y, r, r, h / 2, -1))
    elif family in ("pocket", "housing"):
        a, b = (w / 2, d / 2) if family == "pocket" else (w - 8 * s, d - 8 * s)
        depth = h * 0.7
        extrude("cut", h - depth, h + s, a, b)
        volume -= a * b * depth
        area += 2 * (a + b) * depth
        witness(0, 0, h - depth / 2, False)
        witness(0, 0, (h - depth) / 2, True)
        # The first witness is between the walls of a housing.
        inner = 0.46 * w - a / 2
        clear = min(clear, inner, (h - depth) / 2, level(h - depth, depth))
        clear = min(clear, walls(0, 0, a / 2, b / 2, h - depth / 2, -1))
    elif family in ("shaft", "rib"):
        top += h
        if family == "shaft":
            a = b = radius
            r = radius / 2
            extrude("join", h, top, 2 * r)
            volume += pi * r * r * h
            area += 2 * pi * r * h
        else:
            a, b = w * 0.7, d * 0.2
            extrude("join", h, top, a, b)
            volume += a * b * h
            area += 2 * (a + b) * h
        witness(0, 0, h * 1.5, True)
        witness(w * 0.4, 0, h * 1.5, False)
        clear = min(clear, 0.4 * w - a / 2, level(top, h))
        clear = min(clear, walls(0, 0, a / 2, b / 2, h * 1.5, 1))
    box = {"min": world(-w / 2, -d / 2, 0), "max": world(w / 2, d / 2, top)}
    return features, {
        "bbox": box,
        "volume": volume,
        "area": area,
        "witnesses": witnesses,
        "clearance": clear,
        "shells": 1,
    }


def generated(kind, count, seed, family=None, start=0, scale=None, holes=None):
    if not 0 < count <= 1_000_000 or start < 0:
        raise ValueError("invalid count or start")
    for i in range(start, start + count):
        name = family or FAMILIES[i % len(FAMILIES)]
        factor = (
            scale
            if scale is not None
            else (
                (0.1, 1.0, 10.0)[(i // len(FAMILIES)) % 3]
                if kind == "precision"
                else 1.0
            )
        )
        # Never reuse identical design draws across independent suite splits.
        stream = seed if kind == "precision" else ["synthetic", seed]
        features, expected = design(name, stream, i, factor, holes)
        key = f"{kind}-{name}-{seed}-{i:08d}"
        case = {
            "format": "lupabench.case/1",
            "expected": expected,
            "history": {
                "id": key,
                "format": "lupabench.history/1",
                "features": features,
            },
            "parameters": {
                "family": name,
                "seed": seed,
                "index": i,
                "scale": factor,
                "holes": holes,
            },
        }
        yield key, encode(case)


def external(directory, source, count):
    """Use only exported geometry. No supplied Python or object deserialization."""

    def files():
        for path in sorted(directory.rglob("*")):
            if not path.is_file():
                continue
            if path.suffix.lower() in (".stp", ".step"):
                yield path.read_bytes()
            elif path.suffix.lower() == ".parquet":
                import pyarrow.parquet as pq

                column = {"arcade": "step", "zero": "step_file"}[source]
                # Read only the geometry column. Never import CadQuery code.
                for batch in pq.ParquetFile(path).iter_batches(
                    batch_size=16, columns=[column]
                ):
                    yield from batch.column(0).to_pylist()

    seen = set()
    for data in files():
        if (
            not isinstance(data, bytes)
            or not data.lstrip().startswith(b"ISO-10303-21;")
            or b"END-ISO-10303-21;" not in data[-512:]
        ):
            raise ValueError("bad STEP framing")
        key = "step-" + hashlib.sha256(data).hexdigest()
        if key not in seen:
            seen.add(key)
            yield key, data
        if len(seen) == count:
            return
    raise ValueError("insufficient unique STEP inputs")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("kind", choices=("precision", "synthetic", "external"))
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--count", type=int, required=True)
    parser.add_argument("--seed", type=int, default=1)
    parser.add_argument("--family", choices=FAMILIES)
    parser.add_argument("--input", type=Path)
    parser.add_argument("--source", choices=LICENSE)
    parser.add_argument("--revision")
    args = parser.parse_args()
    if args.kind == "external":
        if not (args.input and args.source and args.revision and args.count > 0):
            parser.error("external needs --input, --source and --revision")
        source = args.source + "@" + args.revision
        license_id = LICENSE[args.source]
        rows = external(args.input, args.source, args.count)
    else:
        source = f"lupabench-generator/2 seed={args.seed}"
        license_id = "Apache-2.0"
        rows = generated(args.kind, args.count, args.seed, args.family)
    print(
        write_suite(args.output, args.kind, source, license_id, rows), "cases written"
    )


if __name__ == "__main__":
    main()
