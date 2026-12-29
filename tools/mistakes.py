"""Plant mistakes in a kernel's work and see whether the judge notices them.

`run` copies generated cases, plants one mistake in each copy and judges the copies.
`answer` is the adapter in between. It either gives the kernel another history to
replay or spoils the body that comes back. The judge is not told.

A mistake counts as caught when the part is graded `wrong`. Where only a number or only
the size is off, the report has to say which of the two it is. The same part without the
mistake has to be graded `right`, or the catch proves nothing. A part that the kernel itself
refuses, or on which it is only `close`, is left out."""

import argparse
import copy
import functools
import hashlib
import itertools
import json
import math
import random
import re
import signal
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PUBLISHED = ROOT / "baselines/planted-mistakes.json"
FORMAT = "lupabench.mistakes/1"
# How many different parts a published limit rests on, at least.
PARTS = 200

# Mistakes that have no size. Each must always be caught.
ALWAYS = {
    "step-left-out": "A step left out",
    "case-before": "The answer to another case",
    "before-the-edit": "The part from before the edit",
    "wrong-edit": "The edit done wrongly",
    "other-feature": "Done to another feature",
    "join-for-cut": "A join for a cut, or a cut for a join",
    "mirrored": "Mirrored",
    "turned-over": "Turned over",
    "mesh-gap": "A mesh with a triangle missing",
    "mesh-turned": "A mesh with a triangle turned",
    "mesh-face": "A mesh with a face missing",
    "copy-left-out": "A copy left out",
    "wrong-way": "Copied to the other side",
    "face-closed": "An open face left closed",
    "rounded-wall": "A wall rounded behind an inside corner",
    "wrong-sections": "A section left out, or its corners paired one place round",
    "wrong-route": "A bend left sharp, a corner rounded, or a route that ends too early",
    "wrong-lean": "A draft the other way, about another plane, or with a wall left out",
    "wrong-end": "Up to a face, with a flat end",
    "sides-swapped": "The two sides of an unequal chamfer swapped",
    "wrong-corner": "A corner rounded in another order, or with one of its edges left sharp",
}
# The others: the size that must be caught, and the sizes to try. These are fixed
# before a run, so that a poor judge cannot choose an easy size.
SIZED = {
    "moved": (0.25, (1, 0.5, 0.25, 0.1, 0.05, 0.02, 0.01)),
    "resized": (0.1, (0.5, 0.1, 0.05, 0.02, 0.01)),
    "wrong-depth": (0.1, (0.5, 0.1, 0.05, 0.02, 0.01)),
    # The judge takes a piece below a millionth for rounding. The last size is below it.
    "loose-piece": (0.001, (1e-2, 1e-3, 1e-4, 1e-5, 5e-7)),
    "bubble": (0.001, (1e-3, 1e-4, 1e-5, 5e-7)),
    "wrong-volume": (0.001, (0.01, 0.002, 0.001, 1e-4, 1e-5)),
    "wrong-area": (0.001, (0.01, 0.002, 0.001, 1e-4, 1e-5)),
    "wrong-size": (0.001, (0.01, 0.002, 0.001, 5e-4, 2e-4)),
    "hidden-moved": (0.25, (1, 0.25, 0.1, 0.05, 0.02)),
    "hidden-resized": (0.1, (0.5, 0.1, 0.05, 0.02)),
}
# What the report has to say is wrong. Such a small mistake need not be graded `wrong`.
FAULTS = {"wrong-volume": "number", "wrong-area": "number", "wrong-size": "shape"}
SIZED_TEXT = {
    "moved": "Moved, by a share of its width",
    "resized": "Too large or too small, by a share of its size",
    "wrong-depth": "Too deep or too shallow, by a share of its depth",
    "loose-piece": "A loose piece, by a share of the volume",
    "bubble": "A closed void, by a share of the volume",
    "wrong-volume": "The right part with a wrong volume",
    "wrong-area": "The right part with a wrong area",
    "wrong-size": "A wrong volume, with the numbers of the right part",
    "hidden-moved": "Moved, with the numbers of the right part",
    "hidden-resized": "Resized, with the numbers of the right part",
}
SETS = (
    "precision",
    "boundary",
    "features",
    "richer",
    # The parts of `richer` that are edited by their faces.
    "edits",
    # Those with drafts, sweeps, lofts, unequal chamfers and extrusions up to a face.
    "shapes",
    # Those whose fillets meet at corners, run into something or use up a face.
    "corners",
    "larger",
    "synthetic",
    # The same parts as they are judged in a comparison of kernels: by their formulas.
    "synthetic-formula",
    "pairs",
    "reference-only",
)
# Cases as they are scored where nobody knows the design, such as found files. A
# reference part is all there is, so nothing is required and the limits are published.
UNREQUIRED = ("reference-only",)
# Sets whose answer is a formula. The others have a reference part.
FORMULA = ("precision", "boundary", "features", "richer", "edits", "shapes", "corners", "larger", "synthetic-formula")
# Mistakes that cannot be made in the parts of a set. Any other one has to be planted.
EDITS = {"before-the-edit", "wrong-edit"}
# Those of patterns, mirrors and shells.
RICHER = {"copy-left-out", "wrong-way", "face-closed", "rounded-wall"}
# Those of drafts, sweeps, lofts, unequal chamfers and extrusions up to a face.
SHAPES = {"wrong-sections", "wrong-route", "wrong-lean", "wrong-end", "sides-swapped"}
# That of fillets.
CORNERS = {"wrong-corner"}
PLAIN = EDITS | RICHER | SHAPES | CORNERS
IMPOSSIBLE = {
    "precision": PLAIN,
    "boundary": PLAIN | {"wrong-depth"},
    "features": PLAIN | {"wrong-depth"},
    "richer": EDITS | SHAPES | CORNERS | {"wrong-depth"},
    "edits": RICHER | SHAPES | CORNERS | {"wrong-depth"},
    # No two of its steps are alike.
    "shapes": EDITS | CORNERS | {"wrong-depth", "face-closed", "rounded-wall", "other-feature"},
    # The same, and all of its cuts and joins lose or gain the edges that are rounded.
    "corners": EDITS | RICHER | SHAPES | {"wrong-depth", "other-feature", "join-for-cut"},
    # Its plates and shafts look the same from both sides, and every hole goes through.
    "larger": PLAIN | {"wrong-depth", "mirrored", "turned-over"},
    "synthetic": PLAIN,
    "synthetic-formula": PLAIN,
    "pairs": RICHER | SHAPES | CORNERS | {"mirrored", "turned-over", "wrong-depth"},
    "reference-only": PLAIN,
}

# Plant more than needed. A mistake may leave no part at all, a thin part has no room
# for a void, and the kernel may not be able to join a groove as a ring.
SPARE = {"bubble": 3, "join-for-cut": 4}
# The same in one set. What is moved there often runs past the face that it goes up to, or loses the wall that leans or the edge that is
# round.
MORE = dict.fromkeys(("shapes", "corners"), {"moved": 2.5, "hidden-moved": 2.5})
# From this share of its width on, moving a feature leaves no edge to round in nearly every part of a set.
TOO_FAR = {"corners": 1}

# Cases to choose from. The same for every run, so that a short run plants a part of
# what a long one does.
POOL = 8000
# Of the larger parts: plates with ten holes, and every shaft. Each hole has its own test points,
# so more of them show nothing new and take minutes for each part.
HOLES = 30
# The same for the studs of a version 3 part.
STUDS = 100

BLENDS = ("fillet", "chamfer")
# Steps that look for an edge or a face of the steps before them.
RESTING = (*BLENDS, "unequal_chamfer", "draft", "extrude_to_face")
PATTERNS = ("linear_pattern", "circular_pattern")
# The local axes along which each family is lopsided. A part is its own mirror image
# along every other axis.
LOPSIDED = {
    **dict.fromkeys(("pocket", "housing", "shaft", "rib", "shoulder"), (2,)),
    **dict.fromkeys(("cone", "dome", "rim", "crown", "root", "sink"), (2,)),
    **dict.fromkeys(("sector", "cove", "bevel"), (0, 1)),
    **dict.fromkeys(("grid", "pads", "posts", "tray", "sieve", "cells", "hive", "cup", "tub", "pan", "step", "bored"), (2,)),
    **dict.fromkeys(("halves", "pair"), (1,)),
    "hands": (1, 2),
    "ell": (0, 1),
    **dict.fromkeys(("leaning", "walls", "bevels"), (2,)),
    **dict.fromkeys(("lift", "shifted"), (0, 2)),
    "wander": (0,),
    **dict.fromkeys(("upto", "hopper", "funnel", "drafted", "drawn", "uneven", "copied"), (2,)),
    **dict.fromkeys(("peak", "bin", "stand"), (2,)),
    "nook": (0, 1),
    "order": (0, 1, 2),
    "stop": (1, 2),
}


# The adapter in between. It starts once for each request, so it imports little.

# A spoiled part may be one that nobody can build. A crash on it is a refusal then, and so is
# a body that the kernel itself calls invalid.
# Being killed for its memory is not in here, nor is an error of the adapter's own.
CRASHES = (signal.SIGSEGV, signal.SIGABRT, signal.SIGFPE, signal.SIGBUS, signal.SIGILL)


def relay(plans, adapter, work):
    """Pass one request on. `work(query, plan, ask)` makes the reply to a replay."""
    query = json.load(sys.stdin)

    def ask(query, spoiled=False):
        done = subprocess.run(
            adapter, input=json.dumps(query).encode(), stdout=subprocess.PIPE
        )
        if spoiled and -done.returncode in CRASHES:
            return refused(query, "the kernel crashed on the spoiled part")
        if done.returncode:
            sys.exit(done.returncode)
        return json.loads(done.stdout)

    if query["op"] != "replay":
        reply = ask(query)
        # Another name than the reference kernel's, which may be the same program.
        reply["kernel"] = "Planted mistakes"
    else:
        plan = json.loads((Path(plans) / f"{query['id']}.json").read_bytes())
        reply = work(query, plan, ask)
    json.dump(reply, sys.stdout)


def refused(query, reason):
    reply = dict(status="refused", stage="wrapper", reason=reason)
    return dict(reply, protocol=query["protocol"])


def mistaken(query, plan, ask):
    right, options = query["history"], query["options"]
    if "deflection" in plan:
        options = dict(options, deflection=plan["deflection"])
    # Some mistakes leave no part at all. Then the opposite one is planted.
    for features in plan.get("features", [right["features"]]):
        history = dict(right, features=features, format=plan["format"])
        reply = ask(dict(query, history=history, options=options), "features" in plan)
        if "features" in plan and reply["status"] == "ok" and not reply["body"]["valid"]:
            reply = refused(query, "the kernel calls the spoiled part invalid")
        if reply["status"] == "ok":
            break
    if reply["status"] == "ok":
        if plan.get("hidden"):
            known = ask(query)
            if known["status"] != "ok":
                return known
            known = known["body"]
            known["mesh"] = reply["body"]["mesh"]
            reply["body"] = known
        if not spoil(reply["body"], plan):
            return refused(query, "no room for the mistake")
    return reply


def spoil(body, plan):
    """Change a body in place. False when the mistake does not fit in it."""
    for name in ("volume", "area"):
        body[name] *= 1 + plan.get(name, 0)
    if "grown" in plan:
        grow(body, plan["grown"])
    if "mirror" in plan:
        mirror(body, plan["mirror"])
    if "mesh" in plan:
        break_mesh(body["mesh"], plan["mesh"], plan["where"])
    return "piece" not in plan or add_piece(body, **plan["piece"])


def grow(body, share):
    """Make the mesh larger or smaller by a share of its volume. No number changes."""
    mesh, box = body["mesh"], body["bbox"]
    factor = (1 + share) ** (1 / 3)
    for k in range(3):
        middle = (box["min"][k] + box["max"][k]) / 2
        mesh["positions"][k::3] = [
            middle + factor * (x - middle) for x in mesh["positions"][k::3]
        ]


def mirror(body, axes):
    """Reflect the mesh in the middle of its box along each world axis given. Two
    axes make half a turn. No number of the body changes."""
    mesh, box = body["mesh"], body["bbox"]
    for k in axes:
        ends = box["min"][k] + box["max"][k]
        mesh["positions"][k::3] = [ends - x for x in mesh["positions"][k::3]]
    if len(axes) % 2:
        order = mesh["indices"]
        order[1::3], order[2::3] = order[2::3], order[1::3]


def triangles(mesh):
    points = list(zip(*[iter(mesh["positions"])] * 3))
    corners = list(zip(*[iter(mesh["indices"])] * 3))
    return points, corners


def break_mesh(mesh, how, where):
    points, corners = triangles(mesh)
    chosen = int(where * len(corners))
    if how == "turned":
        corners[chosen] = corners[chosen][::-1]
    elif how == "gap":
        del corners[chosen]
    else:

        def plane(corner):
            a, b, c = (points[i] for i in corner)
            normal = cross(minus(b, a), minus(c, a))
            size = math.hypot(*normal)
            return normal and [x / size for x in normal] if size else None, a

        normal, spot = plane(corners[chosen])
        scale = max(map(abs, mesh["positions"]))

        def flat(corner):
            other, a = plane(corner)
            return (
                None not in (normal, other)
                and dot(normal, other) > 1 - 1e-9
                and abs(dot(normal, minus(a, spot))) < 1e-9 * scale
            )

        kept = [c for i, c in enumerate(corners) if i != chosen and not flat(c)]
        corners = kept or corners[1:]
    mesh["indices"] = [i for corner in corners for i in corner]


def minus(a, b):
    return [x - y for x, y in zip(a, b)]


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def cross(a, b):
    return [a[i - 2] * b[i - 1] - a[i - 1] * b[i - 2] for i in range(3)]


def distance(p, a, b, c):
    """From a point to a triangle."""
    normal = cross(minus(b, a), minus(c, a))
    size = math.hypot(*normal)
    inside = size > 0 and all(
        dot(cross(minus(v, u), minus(p, u)), normal) >= 0
        for u, v in ((a, b), (b, c), (c, a))
    )
    if inside:
        return abs(dot(minus(p, a), normal)) / size
    best = math.inf
    for u, v in ((a, b), (b, c), (c, a)):
        along, out = minus(v, u), minus(p, u)
        length = dot(along, along)
        t = max(0, min(1, dot(out, along) / length)) if length else 0
        best = min(best, math.dist(out, [t * x for x in along]))
    return best


def crowded(p, room, faces):
    """Whether a triangle comes within `room` of a point."""
    (x0, x1), (y0, y1), (z0, z1) = ((t - room, t + room) for t in p)
    for a, b, c in faces:
        # Most are far off on one side.
        if (
            (a[0] > x1 and b[0] > x1 and c[0] > x1)
            or (a[0] < x0 and b[0] < x0 and c[0] < x0)
            or (a[1] > y1 and b[1] > y1 and c[1] > y1)
            or (a[1] < y0 and b[1] < y0 and c[1] < y0)
            or (a[2] > z1 and b[2] > z1 and c[2] > z1)
            or (a[2] < z0 and b[2] < z0 and c[2] < z0)
        ):
            continue
        if distance(p, a, b, c) <= room:
            return True
    return False


def turns(p, faces):
    """How often a closed mesh goes around a point: once in the material. Counts the
    triangles through which a ray along x leaves, less those through which it enters."""
    x, y, z = p
    total = 0
    for face in faces:
        a, b, c = face
        if (a[1] > y) == (b[1] > y) == (c[1] > y):
            continue
        # Does the triangle, seen along x, go around the point?
        around = 0
        for u, v in ((a, b), (b, c), (c, a)):
            if (u[1] > y) != (v[1] > y):
                if u[2] + (y - u[1]) * (v[2] - u[2]) / (v[1] - u[1]) > z:
                    around += 1 if u[1] > v[1] else -1
        if around:
            normal = cross(minus(b, a), minus(c, a))
            if dot(normal, minus(a, p)) * normal[0] > 0:
                total += 1 if normal[0] > 0 else -1
    return total


def add_piece(body, share, spots, solid):
    """A cube that touches nothing: loose material in a void, or a void in the
    material. The kernel counts it in every number. `spots` are places to try, as
    shares of the box."""
    mesh, box = body["mesh"], body["bbox"]
    points, corners = triangles(mesh)
    faces = [[points[i] for i in corner] for corner in corners]
    side = (share * body["volume"]) ** (1 / 3)
    room = 0.55 * math.sqrt(3) * side
    for shares in spots:
        spot = [a + t * (b - a) for t, a, b in zip(shares, box["min"], box["max"])]
        if (turns(spot, faces) > 0) != solid and not crowded(spot, room, faces):
            break
    else:
        if not solid:
            return False
        # Beside the part there is always room.
        spot = [box["max"][0] + 2 * side, *box["max"][1:]]
    first = len(points)
    cube = [
        [x + side * way for x, way in zip(spot, ways)]
        for ways in itertools.product((-0.5, 0.5), repeat=3)
    ]
    mesh["positions"] += [x for corner in cube for x in corner]
    for a, b, c, d in (
        (0, 1, 3, 2),
        (4, 6, 7, 5),
        (0, 4, 5, 1),
        (2, 3, 7, 6),
        (0, 2, 6, 4),
        (1, 5, 7, 3),
    ):
        for corner in ((a, b, c), (a, c, d)):
            mesh["indices"] += [first + i for i in corner[:: 1 if solid else -1]]
    body["volume"] += (1 if solid else -1) * side**3
    body["area"] += 6 * side * side
    for name, more in (("faces", 6), ("edges", 12), ("vertices", 8)):
        body[name] += more
    kinds = body.setdefault("face_kinds", {})
    kinds["plane"] = kinds.get("plane", 0) + 6
    box["min"] = [min(x, *(p[k] for p in cube)) for k, x in enumerate(box["min"])]
    box["max"] = [max(x, *(p[k] for p in cube)) for k, x in enumerate(box["max"])]
    return True


# Parts made of blocks, for the edits written by hand in `fixtures/pairs.json`.


def measured(blocks):
    """Volume, area and box of a part made of blocks: an operation and two corners."""
    cuts = [sorted({p[k] for _, *ends in blocks for p in ends}) for k in range(3)]
    cells = [list(zip(c, c[1:])) for c in cuts]
    solid = set()
    for cell in itertools.product(*(range(len(c)) for c in cells)):
        middle = [sum(cells[k][i]) / 2 for k, i in enumerate(cell)]
        for operation, low, high in blocks:
            if all(a < m < b for a, m, b in zip(low, middle, high)):
                (solid.discard if operation == "cut" else solid.add)(cell)
    volume = area = 0
    for cell in solid:
        size = [b - a for a, b in (cells[k][i] for k, i in enumerate(cell))]
        volume += math.prod(size)
        for k in range(3):
            for step in (-1, 1):
                beside = tuple(i + step * (j == k) for j, i in enumerate(cell))
                if beside not in solid:
                    area += math.prod(size[:k] + size[k + 1 :])
    ends = [[cells[k][c[k]] for c in solid] for k in range(3)]
    low, high = ([pick(e[i] for e in x) for x in ends] for i, pick in ((0, min), (1, max)))
    return dict(volume=volume, area=area, bbox=dict(min=low, max=high))


def built(blocks, scale=1, axes=None, at=lambda *p: list(p)):
    """The same part as history features, `scale` times as large."""
    import precision

    return [
        precision.prism(
            operation,
            at(scale * (low[0] + high[0]) / 2, scale * (low[1] + high[1]) / 2, 0),
            scale * low[2],
            scale * high[2],
            scale * (high[0] - low[0]),
            scale * (high[1] - low[1]),
            axes or precision.AXES,
        )
        for operation, low, high in blocks
    ]


def pairs(count):
    """Every pair in many sizes, turns and places."""
    import precision

    written = json.loads((ROOT / "fixtures/pairs.json").read_bytes())["pairs"]
    for i in range(count):
        pair = written[i % len(written)]
        key = f"pairs-{pair['name']}-{i:05d}"
        _, s, axes, at = precision.setting(key, i // len(written) % 4)
        place = dict(scale=s, axes=axes, at=at)
        design = measured(pair["after"])
        box = {k: at(*(s * x for x in p)) for k, p in design["bbox"].items()}
        expected = dict(
            volume=design["volume"] * s**3,
            area=design["area"] * s**2,
            bbox=box,
            witnesses=[(at(*(s * x for x in p)), solid) for p, solid in pair["points"]],
            clearance=s * pair["clearance"],
            shells=pair["shells"],
        )
        features = built(pair["after"], **place)
        history = dict(format="lupabench.history/1", id=key, features=features)
        yield dict(
            format="lupabench.case/1",
            history=history,
            expected=expected,
            parameters=dict(family=pair["name"]),
            before=built(pair["before"], **place),
            wrong=[built(blocks, **place) for blocks in pair["wrong"].values()],
        )


# Planting.


def copies(doc):
    """The most that one pattern in rows makes, with the original."""
    rows = [f["along"] for f in doc["history"]["features"] if f["type"] == "linear_pattern"]
    return max((math.prod(stride["count"] for stride in along) for along in rows), default=1)


def left_out(doc):
    """Whether this part of version 3 is left out. The kernel that makes the parts here has to make each one right, and mesh it as
    finely as the judge asks, before a mistake in it proves anything. This list belongs to the kernel and version that CI uses."""
    parameters, faces = doc["parameters"], doc.get("expected_face_kinds")
    family = parameters["family"]
    radii = [f["radius"] for f in doc["history"]["features"] if f["type"] == "fillet"]
    return (
        (family == "step" and faces["plane"] == 4)
        or (family == "cup" and "cone" in faces)
        or (family == "bowl" and parameters["variant"] == 0 and parameters["share"] < 0.9)
        or (family == "tilted" and [parameters[k] for k in ("pick", "dial", "variant")] == [3, 0, 2])
        or (family == "upto" and [parameters[k] for k in ("pick", "dial")] == [3, 2])
        or (family == "peak" and parameters["dial"] > 0)
        or (family in ("bin", "nook", "stand", "order") and parameters["pick"] == 3)
        or (family == "stand" and parameters["pick"] == 2 and radii[0] < radii[1])
        or (family == "stop" and [parameters[k] for k in ("pick", "dial")] == [2, 1])
        or (family == "stop" and [parameters[k] for k in ("pick", "flag")] == [1, 1])
        or (family == "brink" and parameters["flag"])
        or (family == "again" and parameters["flag"] and parameters["pick"] < 3)
        or (family == "funnel" and [parameters[k] for k in ("pick", "flag", "dial")] == [3, 0, 2])
    )


def cases(name, count=POOL):
    """Development cases of a set, in an order that mixes its families."""
    import corners
    import crossings
    import edits
    import features
    import larger
    import precision
    import richer
    import shapes
    import suites
    from intelligence import holdout

    groups = count // 4
    if name == "pairs":
        docs = list(pairs(count))
    else:
        if name == "larger":
            found = larger.records(count // 400, 1, HOLES)
        elif name in ("precision", "synthetic", "synthetic-formula", "reference-only"):
            kind = "precision" if name == "precision" else "synthetic"
            found = suites.generated(kind, count, 1)
        elif name == "boundary":
            found = precision.records(groups, 1)
        elif name == "richer":
            found = precision.records(groups, 1, suites.RICHER_FAMILIES, richer.case)
        elif name == "shapes":
            found = precision.records(groups, 1, suites.SHAPE_FAMILIES, functools.partial(shapes.case, wrong=True))
        elif name == "corners":
            found = precision.records(groups, 1, suites.CORNER_FAMILIES, functools.partial(corners.case, wrong=True))
        elif name == "edits":
            both = ((suites.EDIT_FAMILIES, edits.case), (suites.CROSSING_FAMILIES, crossings.case))
            every = sum(len(families) for families, _ in both)
            found = itertools.chain(
                *(precision.records(groups * len(families) // every, 1, families, build) for families, build in both)
            )
        else:
            found = precision.records(groups, 1, suites.FEATURE_FAMILIES, features.case)
        docs = [json.loads(data) for key, data in found if not holdout(key)]
    if name == "edits":
        docs = [redone(doc) for doc in docs if not left_out(doc)]
    if name in ("shapes", "corners"):
        docs = [doc for doc in docs if not left_out(doc)]
    if name == "richer":
        # A mesh of a thousand studs takes half a minute and over a gigabyte, and shows nothing new.
        docs = [d for d in docs if copies(d) <= STUDS and not left_out(d)]
    if name == "reference-only":
        # One point is the least a case may have.
        for doc in docs:
            doc["expected"]["witnesses"] = doc["expected"]["witnesses"][:1]
            del doc["expected"]["clearance"], doc["expected"]["shells"]
    docs.sort(key=lambda d: hashlib.sha256(d["history"]["id"].encode()).digest())
    return docs


def redone(doc):
    """An edited part as the steps that make it at once, so that a mistake does not rest on how the kernel edits. With it
    go the part before its edits, and one of them with half or one and a half times its amount."""
    features = doc["history"]["features"]
    amounts = [(i, k) for i, f in enumerate(features) if "faces" in f for k in ("by", "radius", "distance") if k in f]
    # A floor that breaks through the part does so as well when it goes further.
    family, pick, flag, dial = (doc["parameters"][k] for k in ("family", "pick", "flag", "dial"))
    through = family == "depth" and pick == 3 and dial < 2 or family == "behind" and pick in (0, 2) and flag
    wrong = []
    for (i, key), factor in itertools.product(amounts, (0.5,) if through else (0.5, 1.5)):
        found = copy.deepcopy(features)
        amount = found[i][key]
        found[i][key] = [factor * x for x in amount] if key == "by" else factor * amount
        wrong.append(found)
    # There and back again is the part from before.
    moves = [f["by"] for f in features if "by" in f]
    same = len(moves) > 1 and not any(map(sum, zip(*moves)))
    before = None if same else [f for f in features if "faces" not in f]
    return dict(doc, history=doc["rebuilt"], before=before, wrong=wrong)


def before(docs, i):
    """The case before this one. Two cases can be all but the same part, so it is
    the last one with another volume."""
    volume = docs[i]["expected"]["volume"]
    others = (docs[i - n] for n in range(1, len(docs)))
    return next(d for d in others if abs(d["expected"]["volume"] / volume - 1) > 0.01)


def circles(feature):
    return [
        segment
        for placed in feature["profiles"]
        for segment in placed["profile"]["outer"]["segments"]
        if segment["type"] == "circle"
    ]


def placed_in(feature):
    """Every sketch of a step, each with its frame. A section that is a point has none."""
    return feature.get("profiles") or [x for x in feature.get("sections", ()) if "frame" in x]


def extent(feature):
    """Width of an outline along both of its axes. A pattern has many alike, and a loft counts with its last section."""
    placed = feature["profiles"][0] if "profiles" in feature else placed_in(feature)[-1]
    segments = placed["profile"]["outer"]["segments"]
    if segments[0]["type"] == "circle":
        return [2 * segments[0]["radius"]] * 2
    corners = [[s["start"][k] for s in segments] for k in (0, 1)]
    return [max(x) - min(x) for x in corners]


def shifted(features, i, by, way):
    """Move a feature along an axis of its sketch, and with it whatever later
    blends name their edges by."""
    features = copy.deepcopy(features)
    if features[i]["type"] == "revolve":
        # A groove, along its shaft.
        for circle in circles(features[i]):
            circle["center"][1] += by
        return features
    frame = placed_in(features[i])[0]["frame"]
    step = [by * x for x in frame["xy"[way]]]
    spots = [(placed["frame"], "origin") for placed in placed_in(features[i])]
    spots += [(x, "point") for x in features[i].get("sections", ()) if "point" in x]
    spots += [(x, k) for x in features[i].get("path", ()) for k in ("start", "end", "center") if k in x]
    for place, key in spots:
        place[key] = [o + x for o, x in zip(place[key], step)]
    for later in features[i + 1 :]:
        for edge in (*later.get("edges", []), *later.get("faces", [])):
            if "point" in edge and on(features[i], frame, edge["point"], step):
                edge["point"] = [o + x for o, x in zip(edge["point"], step)]
    return features


def on(feature, frame, point, step):
    """Whether a point lies on the side of a circular feature, before it moved by `step`. For any other outline
    the answer is yes."""
    if placed_in(feature)[0]["profile"]["outer"]["segments"][0]["type"] != "circle" or "profiles" not in feature:
        return True
    off = [p - (o - x) for p, o, x in zip(point, frame["origin"], step)]
    radius = circles(feature)[0]["radius"]
    return abs(math.hypot(*(dot(off, frame[k]) for k in "xy")) - radius) < 1e-3 * radius


def scaled(features, i, factor):
    features = copy.deepcopy(features)
    feature = features[i]
    if feature["type"] == "shell":
        feature["thickness"] *= factor
    elif feature["type"] == "circular_pattern":
        feature["angle"] *= factor
    elif feature["type"] == "linear_pattern":
        for stride in feature["along"]:
            stride["step"] = [factor * x for x in stride["step"]]
    elif feature["type"] in (*BLENDS, "unequal_chamfer", "draft"):
        for key in ("radius", "distance", "other") if feature["type"] != "draft" else ("angle",):
            if key in feature:
                feature[key] *= factor
    elif feature["type"] == "revolve":
        for circle in circles(feature):
            circle["radius"] *= factor
        for placed in [] if circles(feature) else feature["profiles"]:
            # A turned outline with corners, about the middle of it.
            segments = placed["profile"]["outer"]["segments"]
            middle = [sum(segment["start"][k] for segment in segments) / len(segments) for k in (0, 1)]
            for segment, key in itertools.product(segments, ("start", "end")):
                segment[key] = [m + factor * (x - m) for m, x in zip(middle, segment[key])]
    else:
        for placed in placed_in(feature):
            for segment in placed["profile"]["outer"]["segments"]:
                for key in ("center", "start", "end"):
                    if key in segment:
                        segment[key] = [factor * x for x in segment[key]]
                if "radius" in segment:
                    segment["radius"] *= factor
    return features


def elsewhere(features):
    """The same blend on the opposite edge."""
    features = copy.deepcopy(features)
    blend = next(f for f in features if f["type"] in BLENDS)
    (edge,) = blend["edges"]
    frame = features[0]["profiles"][0]["frame"]
    up, height = frame["z"], features[0]["to"]
    if edge["type"] == "parallel":
        edge["direction"] = up[1:] + up[:1]
    elif edge["type"] == "nearest":
        edge["point"] = [
            2 * o + height * z - p for o, z, p in zip(frame["origin"], up, edge["point"])
        ]
    else:
        edge["direction"] = [-x for x in edge["direction"]]
    return features


def reopened(features, box):
    """The same shell with the opposite faces open, or None when those are the same ones."""
    features = copy.deepcopy(features)
    shell = next((f for f in features if f["type"] == "shell"), None)
    if not shell:
        return None
    size = math.dist(box["min"], box["max"])
    old = [f.get("point", f.get("direction")) for f in shell["open"]]
    new = [
        [a + b - p for a, b, p in zip(box["min"], box["max"], face["point"])]
        if "point" in face
        else [-x for x in face["direction"]]
        for face in shell["open"]
    ]
    if all(any(math.dist(p, q) < 1e-9 * size for q in old) for p in new):
        return None
    for face, spot in zip(shell["open"], new):
        face["point" if "point" in face else "direction"] = spot
    return features


def fewer(features, i):
    """The history with one copy less in pattern `i`, or None when it has only one and another step names it."""
    features = copy.deepcopy(features)
    pattern = features[i]
    if pattern["type"] == "circular_pattern":
        strides = [pattern]
    else:
        strides = pattern["along"]
    most = max(strides, key=lambda s: s["count"])
    if most["count"] > 2:
        most["count"] -= 1
    elif len(strides) > 1:
        strides.remove(most)
    elif named(features, i):
        return None
    else:
        del features[i]
    return features


def named(features, i):
    """Whether a later step copies this one by its name."""
    name = features[i]["name"]
    return any(name in f.get("of", {}).get("names", ()) for f in features[i + 1 :])


def astray(features, i):
    """The copies of step `i` on the other side: a pattern that runs the other way, and half a turn for a mirror. None where that
    can make the same part, such as with holes all the way round."""
    features = copy.deepcopy(features)
    step = features[i]
    if step["type"] == "linear_pattern":
        for stride in step["along"]:
            stride["step"] = [-x for x in stride["step"]]
    elif step["type"] == "circular_pattern":
        if abs(step["angle"] * step["count"]) > math.tau - 1e-9:
            return None
        step["angle"] *= -1
    else:
        plane, up = step["plane"], features[0]["profiles"][0]["frame"]["z"]
        if abs(dot(plane["normal"], up)) > 1e-9:
            return None
        axis = dict(origin=plane["origin"], direction=up)
        turn = dict(type="circular_pattern", axis=axis, angle=math.pi, count=2)
        features[i] = dict(turn, name=step["name"], of=step["of"])
    return features


def rounded(features):
    """The wall behind an inside corner made round, as if every point of it were equally far from the outside."""
    *parts, shell = features
    thickness = shell.get("thickness")
    if thickness is None:
        return None
    frame, high = parts[0]["profiles"][0]["frame"], parts[0]["to"]
    if len(parts) == 2 and parts[1].get("operation") == "join":
        # A round boss. Its hollow meets that of the disc below.
        radius = circles(parts[1])[0]["radius"] - thickness
        spot = [radius, 0, high - thickness] if radius > 0 else None
    else:
        sides = [
            [b - a for a, b in zip(s["start"], s["end"])]
            for s in parts[0]["profiles"][0]["profile"]["outer"]["segments"]
            if s["type"] == "line"
        ]
        corners = [s["start"] for s in parts[0]["profiles"][0]["profile"]["outer"]["segments"]]
        spot = None
        for k, (a, b) in enumerate(zip(sides[-1:] + sides, sides)):
            if a[0] * b[1] - a[1] * b[0] < 0:
                # Into the material, across both sides of the corner.
                a, b = ([x / math.hypot(*v) for x in v] for v in (a, b))
                spot = [corners[k][0] - thickness * (a[1] + b[1]), corners[k][1] + thickness * (a[0] + b[0]), 0.7 * high]
    if spot is None:
        return None
    point = [o + sum(x * frame[k][n] for x, k in zip(spot, "xyz")) for n, o in enumerate(frame["origin"])]
    edge = dict(type="through", point=point)
    return [*features, dict(type="fillet", name="rounded", radius=thickness, edges=[edge])]


def resectioned(step):
    """A loft without one of its middle sections, and with the corners of its last outline paired one place round. Outlines with
    arcs go round until like parts match again."""
    found, last = [], len(step["sections"]) - 1
    outlines = sum("profile" in x for x in step["sections"])
    if last > 1 and outlines > ("profile" in step["sections"][1]):
        found.append(dict(step, sections=[x for k, x in enumerate(step["sections"]) if k != 1]))
    wrong = copy.deepcopy(step)
    outline = next((x["profile"]["outer"] for x in reversed(wrong["sections"][1:]) if "profile" in x), None)
    parts = outline["segments"] if outline else []
    kinds = [x["type"] for x in parts]
    if len(parts) > 2 and outlines > 1:
        by = next(k for k in range(1, len(parts) + 1) if kinds[k:] + kinds[:k] == kinds)
        if by < len(parts):
            outline["segments"] = parts[by:] + parts[:by]
            found.append(wrong)
    return found


def rerouted(step):
    """A sweep with a bend left sharp, with a sharp corner rounded, and with the last piece of its route left out."""
    path, found = step["path"], []
    shut = path[-1]["end"] == path[0]["start"]
    unit = lambda v: [x / math.hypot(*v) for x in v]
    for k in range(1, len(path) - 1 + (path[-1]["type"] == "line")):
        one, two = path[k - 1], path[k]
        after = path[k + 1] if k + 1 < len(path) else None
        if after and [x["type"] for x in (one, two, after)] == ["line", "arc", "line"]:
            into, out = (unit(minus(x["end"], x["start"])) for x in (one, after))
            turn = dot(into, out)
            if turn < -0.9:
                continue
            # The two lines go on until they meet.
            radius = math.dist(two["start"], two["center"])
            corner = [a + radius * math.sqrt((1 - turn) / (1 + turn)) * b for a, b in zip(two["start"], into)]
            found.append(path[: k - 1] + [dict(one, end=corner), dict(after, start=corner)] + path[k + 2 :])
        elif one["type"] == two["type"] == "line":
            into, out = (unit(minus(x["end"], x["start"])) for x in (one, two))
            turn, across = dot(into, out), cross(into, out)
            if turn > 1 - 1e-9 or turn < -0.9:
                continue
            taken = 0.45 * min(math.dist(x["start"], x["end"]) for x in (one, two))
            radius = taken * math.sqrt((1 + turn) / (1 - turn))
            start = [a - taken * b for a, b in zip(one["end"], into)]
            end = [a + taken * b for a, b in zip(two["start"], out)]
            inward = unit([b - turn * a for a, b in zip(into, out)])
            bend = dict(type="arc", start=start, end=end, center=[a + radius * b for a, b in zip(start, inward)], normal=unit(across))
            found.append(path[: k - 1] + [dict(one, end=start), bend, dict(two, start=end)] + path[k + 1 :])
    if not shut and len(path) > 1:
        found.append(path[:-1])
    return [dict(step, path=x) for x in found]


def relaid(step, round):
    """A draft the other way, one about a plane further along, and one with a wall less. In a `round` outline the others take that
    wall along."""
    found = [dict(step, angle=-step["angle"])]
    spots = [face["point"] for face in step["faces"]]
    normal, origin = step["plane"]["normal"], step["plane"]["origin"]
    off = dot(minus(spots[0], origin), normal)
    if abs(off) > 1e-6 * math.dist(spots[0], origin):
        found.append(dict(step, plane=dict(origin=[o + off * x for o, x in zip(origin, normal)], normal=normal)))
    if len(step["faces"]) > 1 and not round:
        found.append(dict(step, faces=step["faces"][1:]))
    return found


def plant(doc, mistake, size, rng, other):
    """What `answer` has to do for this mistake, or None when it cannot be made here.
    Where a mistake has two directions, `features` holds both."""
    features = doc["history"]["features"]
    family = doc["parameters"]["family"]
    later = range(1, len(features))
    blended = [i for i in later if features[i]["type"] in RESTING]
    # A feature that a later blend rests on is not resized. Its edge would be lost.
    free = [i for i in later if not blended or i >= blended[-1]]
    ways = rng.sample((-1, 1), 2)

    if mistake.startswith("hidden-"):
        plan = plant(doc, mistake.removeprefix("hidden-"), size, rng, other)
        return plan and dict(plan, hidden=True)
    if mistake == "before-the-edit":
        return doc.get("before") and dict(features=[doc["before"]])
    if mistake == "wrong-edit":
        return dict(features=[rng.choice(doc["wrong"])]) if doc.get("wrong") else None
    if mistake == "case-before":
        box = other["expected"]["bbox"]
        history = other["history"]
        return dict(
            features=[history["features"]],
            format=history["format"],
            deflection=1e-3 * math.dist(box["min"], box["max"]),
        )
    if mistake == "step-left-out":
        alone = [i for i in free if not named(features, i)]
        left = rng.choice(alone) if alone else None
        return left and dict(features=[features[:left] + features[left + 1 :]])
    if mistake == "moved":
        # A sketch that is turned about an axis stays with it, unless it is a groove.
        found = [i for i in later if placed_in(features[i]) and (features[i]["type"] != "revolve" or circles(features[i]))]
        if not found:
            return None
        i = rng.choice(found)
        if features[i]["type"] == "revolve":
            width, way = 2 * circles(features[i])[0]["radius"], 1
        else:
            widths = extent(features[i])
            way = widths.index(min(widths))
            if widths[0] == widths[1]:
                # A countersunk hole has room on one axis only. Two cylinders that
                # hardly overlap are moved along that overlap.
                way = {"sink": 0, "lens": 1}.get(family, rng.randrange(2))
            width = widths[way]
        return dict(
            features=[shifted(features, i, sign * size * width, way) for sign in ways]
        )
    if mistake == "other-feature":
        if family in ("rounded", "rim", "bevel", "crown", "sink"):
            return dict(features=[elsewhere(features)])
        if family in LOPSIDED and (other_faces := reopened(features, doc["expected"]["bbox"])):
            return dict(features=[other_faces])
        cuts = [i for i in later if not blended and features[i]["type"] == "extrude"]
        place = lambda i: features[i]["profiles"][0]["frame"]["origin"]
        # Two that cross can have one place.
        alike = [
            (i, j)
            for i, j in itertools.permutations(cuts, 2)
            if features[i]["operation"] == features[j]["operation"] and math.dist(place(i), place(j)) > 1e-6
        ]
        if not alike:
            return None
        i, j = rng.choice(alike)
        moved = copy.deepcopy(features)
        for a, b in zip(moved[i]["profiles"], features[j]["profiles"]):
            a["frame"]["origin"] = b["frame"]["origin"]
        return dict(features=[moved])
    if mistake == "resized":
        sized = [i for i in free if features[i]["type"] != "mirror"]
        if not sized:
            return None
        i = rng.choice(sized)
        return dict(features=[scaled(features, i, 1 + way * size) for way in ways])
    if mistake == "wrong-depth":
        if family not in ("pocket", "housing"):
            return None
        floor = features[1]["from"]
        off = size * (features[0]["to"] - floor)
        return dict(
            features=[
                [features[0], {**features[1], "from": floor + way * off}] for way in ways
            ]
        )
    if mistake == "join-for-cut":
        swap = {"cut": "join", "join": "cut"}
        found = [i for i in free if features[i].get("operation") in swap]
        if not found:
            return None
        i = rng.choice(found)
        swapped = {**features[i], "operation": swap[features[i]["operation"]]}
        return dict(features=[features[:i] + [swapped] + features[i + 1 :]])
    if mistake in ("copy-left-out", "wrong-way"):
        kinds = PATTERNS if mistake == "copy-left-out" else (*PATTERNS, "mirror")
        change = fewer if mistake == "copy-left-out" else astray
        found = [change(features, i) for i in later if features[i]["type"] in kinds]
        found = [f for f in found if f]
        return found and dict(features=[rng.choice(found)]) or None
    if mistake == "face-closed":
        wrong = copy.deepcopy(features)
        shell = next((f for f in wrong if f["type"] == "shell" and f["open"]), None)
        if not shell:
            return None
        shell["open"].pop(rng.randrange(len(shell["open"])))
        return dict(features=[wrong])
    if mistake == "rounded-wall":
        wrong = rounded(features) if family in ("ell", "step") else None
        return wrong and dict(features=[wrong])
    if mistake in ("wrong-sections", "wrong-route", "wrong-lean"):
        kind, change = {"wrong-sections": ("loft", resectioned), "wrong-route": ("sweep", rerouted), "wrong-lean": ("draft", relaid)}[mistake]
        i = next((i for i, f in enumerate(features) if f["type"] == kind), None)
        if i is not None and kind == "draft":
            arcs = any(s["type"] == "arc" for f in features[:i] for x in placed_in(f) for s in x["profile"]["outer"]["segments"])
            change = functools.partial(relaid, round=arcs)
        found = change(features[i]) if i is not None else []
        rng.shuffle(found)
        return found and dict(features=[features[:i] + [one] + features[i + 1 :] for one in found]) or None
    if mistake == "wrong-end":
        return doc.get("wrong") and dict(features=[doc["wrong"]])
    if mistake == "wrong-corner":
        return doc.get("wrong") and dict(features=rng.sample(doc["wrong"], len(doc["wrong"]))) or None
    if mistake == "sides-swapped":
        i = next((i for i, f in enumerate(features) if "other" in f), None)
        if i is None:
            return None
        step = features[i]
        return dict(features=[features[:i] + [dict(step, distance=step["other"], other=step["distance"])] + features[i + 1 :]])
    if mistake in ("mirrored", "turned-over"):
        lopsided = LOPSIDED.get(family, ())
        # A bore and an odd number of holes around it, the first of them on x.
        if family == "flange" and len(features) % 2:
            lopsided = (0,)
        if not lopsided:
            return None
        local = [rng.choice(lopsided)]
        if mistake == "turned-over":
            local.append(0 if local[0] == 2 else 2)
        # Variants of one design have their axes in another order.
        turn = doc["parameters"].get("variant", 0) % 3
        return dict(mirror=[(k + turn) % 3 for k in local])
    if mistake in ("loose-piece", "bubble"):
        solid = mistake == "loose-piece"
        spots = [[rng.random() for _ in range(3)] for _ in range(20)]
        return dict(piece=dict(share=size, spots=spots, solid=solid))
    if mistake in FAULTS:
        what = dict(zip(FAULTS, ("volume", "area", "grown")))[mistake]
        return {what: ways[0] * size}
    if mistake.startswith("mesh-"):
        return dict(mesh=mistake.removeprefix("mesh-"), where=rng.random())
    raise ValueError(f"unknown mistake {mistake}")


def required(name, mistake):
    """The size from which a mistake must be caught in a set, or None."""
    if mistake == "none":
        return 0
    if name in UNREQUIRED:
        return None
    return SIZED[mistake][0] if mistake in SIZED else 0


def sizes(name, mistake, every, published):
    """The sizes to plant: all of them, or those that a change must not lose."""
    if mistake not in SIZED:
        return (0,)
    if every:
        far = TOO_FAR.get(name, math.inf) if mistake in ("moved", "hidden-moved") else math.inf
        return tuple(size for size in SIZED[mistake][1] if size < far)
    kept = {required(name, mistake), published.get(name, {}).get(mistake)}
    return sorted(kept - {None}, reverse=True)


class Planted:
    """Copies of the cases of one set, each with a plan for the adapter in between."""

    def __init__(self, name, options):
        self.name, self.options = name, options
        self.root = options.output / name
        self.plans = self.root / "plans"
        self.plans.mkdir(parents=True)
        self.records = []
        # By what was planted and its size: the copy, the part and its family.
        self.entries = {}

    def add(self, what, size, doc, plan):
        """How many copies have this by now."""
        import suites
        from intelligence import holdout

        part = doc["history"]["id"]
        stem = f"{what}-{size:g}-{part}".replace(".", "p")
        tries = (f"{stem}-{n}" for n in itertools.count())
        key = next(k for k in tries if not holdout(k))
        case = {k: doc[k] for k in ("format", "expected", "parameters")}
        case["history"] = dict(doc["history"], id=key)
        plan.setdefault("format", doc["history"]["format"])
        (self.plans / f"{key}.json").write_bytes(suites.encode(plan))
        self.records.append((key, suites.encode(case)))
        entry = (key, part, doc["parameters"]["family"])
        self.entries.setdefault((what, size), []).append(entry)
        return len(self.entries[what, size])

    def judge(self, script):
        """Run every copy through the `answer` command of a script. Returns the rows
        of the ledger by the name of the copy."""
        import suites

        options, root = self.options, self.root
        kind = "precision" if self.name in FORMULA else "synthetic"
        suites.write_suite(root / "suite", kind, FORMAT, "Apache-2.0", self.records)
        adapter = [sys.executable, "-S", "-E", script, "answer", self.plans]
        adapter = [str(a) for a in (*adapter, options.adapter)]
        if any(len(a.split()) != 1 for a in adapter):
            raise ValueError("a path to an adapter cannot have spaces")
        command = [options.cli, "run", "--suite", root / "suite"]
        command += ["--output", root / "run", "--adapter", " ".join(adapter)]
        command += ["--jobs", str(options.jobs)]
        if kind == "synthetic":
            command += ["--reference-adapter", options.adapter]
        subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
        ledger = json.loads((root / "run/ledger.json").read_bytes())
        return {row["id"]: row for row in ledger["rows"]}


def run(name, options, published):
    """Counts for every mistake and size: planted, caught, and families that hid it.
    `none` is the parts themselves, without a mistake."""
    parts = options.parts
    docs = cases(name)
    planted, used = Planted(name, options), {}
    for mistake in options.mistakes:
        if mistake in IMPOSSIBLE[name]:
            continue
        for size in sizes(name, mistake, options.every_size, published):
            wanted = math.ceil(parts * MORE.get(name, {}).get(mistake, SPARE.get(mistake, 1.25)))
            count = 0
            for i, doc in enumerate(docs):
                part = doc["history"]["id"]
                rng = random.Random(f"{mistake} {size} {part}")
                plan = plant(doc, mistake, size, rng, before(docs, i))
                if plan is None:
                    continue
                used[part] = doc
                count = planted.add(mistake, size, doc, plan)
                if count == wanted:
                    break
            if count < parts:
                raise ValueError(f"{name}: {mistake} was planted in {count} parts")
    for doc in used.values():
        planted.add("none", 0, doc, {})
    return tally(name, planted.entries, planted.judge(__file__), parts)


def noticed(mistake, row):
    """Whether the row says what it has to say."""
    if mistake in FAULTS:
        return row.get("fault") == FAULTS[mistake]
    return row["grade"] == ("right" if mistake == "none" else "wrong")


def tally(name, planted, rows, parts):
    clean = {part: rows[key] for key, part, _ in planted["none", 0]}
    left = {p for p, r in clean.items() if r.get("grade") == "close" or r["verdict"] == "refused"}
    counts = {}
    for (mistake, size), keys in planted.items():
        # A spoiled part can take the kernel forever. A part as it should be must not.
        unmade = ("refused",) if mistake == "none" else ("refused", "timeout")
        found = [rows[key] for key, _, _ in keys]
        odd = [r for r in found if "grade" not in r and r["verdict"] not in unmade]
        if odd:
            raise ValueError(f"{odd[0]['id']}: {odd[0]['verdict']}, {odd[0].get('cause')}")
        got = [(rows[key], family) for key, part, family in keys if part not in left]
        why = sorted({f"{f}: {r.get('reason') or r.get('cause')}" for r, f in got if "grade" not in r})
        needed = len(got) if mistake == "none" else parts
        got = [(r, family) for r, family in got if "grade" in r][:needed]
        if len(got) < needed:
            raise ValueError(f"{name}: {mistake} fits in only {len(got)} parts: {why}")
        missed = [family for row, family in got if not noticed(mistake, row)]
        entry = dict(size=size, planted=len(got), caught=len(got) - len(missed))
        entry["missed"] = sorted(set(missed))
        counts.setdefault(mistake, []).append(entry)
    return counts


# Reading the counts.


def smallest(entries):
    """The smallest size from which on every mistake is caught, or None."""
    best = None
    for entry in sorted(entries, key=lambda e: -e["size"]):
        if entry["caught"] < entry["planted"]:
            break
        best = entry["size"]
    return best


def failures(counts, published):
    """Every mistake that had to be caught and was not."""
    found = []
    for name, mistakes in counts.items():
        for mistake, entries in mistakes.items():
            limits = [required(name, mistake), published.get(name, {}).get(mistake)]
            limits = [x for x in limits if x is not None]
            for entry in entries:
                if limits and entry["size"] >= min(limits):
                    if entry["caught"] < entry["planted"]:
                        found.append(
                            f"{name}: {mistake} {entry['size']:g}: caught "
                            f"{entry['caught']} of {entry['planted']}, not in "
                            + ", ".join(entry["missed"])
                        )
    return found


def markdown(counts):
    """One row for each mistake, one column for each set."""
    names = [n for n in SETS if n in counts]
    lines = [
        "| Mistake | Must be caught | " + " | ".join(names) + " |",
        "|---|---|" + "---|" * len(names),
    ]
    for mistake, text in {**ALWAYS, **SIZED_TEXT}.items():
        must = SIZED[mistake][0] if mistake in SIZED else 0
        wanted = f"{must:.5%}" if must else "Always"
        cells = []
        for name in names:
            entries = counts[name].get(mistake)
            if not entries:
                cells.append("–")
                continue
            best = smallest(entries)
            if best:
                cells.append(f"{best:.5%}")
            elif best == 0:
                cells.append("all")
            else:
                worst = max(entries, key=lambda e: e["size"])
                cells.append(f"{worst['caught']} of {worst['planted']}")
        lines.append(f"| {text} | {wanted} | " + " | ".join(cells) + " |")
    # 0.10000% reads better as 0.1%.
    return re.sub(r"\.?0+%", "%", "\n".join(lines))


def publish(counts, old):
    """The limits to hold from now on. One may fall. None ever rises or goes away."""
    limits = copy.deepcopy(old)
    for name, mistakes in counts.items():
        if "none" not in mistakes:
            raise ValueError(f"{name}: the parts were not judged without a mistake")
        for mistake, entries in mistakes.items():
            if min(e["planted"] for e in entries) < PARTS:
                raise ValueError(f"{name}: {mistake} needs {PARTS} parts")
            best = smallest(entries)
            must = required(name, mistake)
            before = old.get(name, {}).get(mistake)
            for limit, text in ((must, "must be"), (before, "was")):
                if limit is not None and (best is None or best > limit):
                    raise ValueError(f"{name}: {mistake} {text} caught from {limit:g}")
            if best is not None:
                limits.setdefault(name, {})[mistake] = best
    return limits


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("run", help="plant, judge and count")
    p.add_argument("--cli", type=Path, required=True)
    p.add_argument("--adapter", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--sets", nargs="+", choices=SETS, default=SETS)
    every = (*ALWAYS, *SIZED)
    p.add_argument("--mistakes", nargs="+", choices=every, default=every)
    p.add_argument("--parts", type=int, default=50, help="for each mistake and size")
    p.add_argument("--every-size", action="store_true")
    p.add_argument("--jobs", type=int, default=4)
    p = commands.add_parser("publish", help="turn full counts into the limits to hold")
    p.add_argument("counts", type=Path, nargs="+")
    options = parser.parse_args()

    held = json.loads(PUBLISHED.read_bytes())["sets"] if PUBLISHED.exists() else {}
    if options.command == "publish":
        counts = {}
        for path in options.counts:
            found = json.loads(path.read_bytes())["sets"]
            # One run at a time: its catches rest on its own clean parts.
            held = publish(found, held)
            for name, mistakes in found.items():
                counts.setdefault(name, {}).update(mistakes)
        limits = dict(format=FORMAT, sets=held)
        PUBLISHED.write_text(json.dumps(limits, indent=2, sort_keys=True) + "\n")
        print(markdown(counts))
        return 0
    options.output = options.output.resolve()
    for name in ("cli", "adapter"):
        setattr(options, name, getattr(options, name).resolve())
    counts = {name: run(name, options, held) for name in options.sets}
    result = json.dumps(dict(format=FORMAT, sets=counts), indent=1)
    (options.output / "counts.json").write_text(result + "\n")
    print(markdown(counts))
    found = failures(counts, held)
    for line in found:
        print("missed: " + line, file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["answer"]:
        relay(sys.argv[2], sys.argv[3:], mistaken)
    else:
        sys.exit(main())
