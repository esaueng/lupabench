"""Give the judge right work in other valid forms, and work close to each limit.

`run` copies generated cases and judges the copies. `answer` is the adapter in between.
It asks the kernel for the part in another form, or changes the body that comes back.
The judge is not told.

Another form of the right part has to be graded `right`. Work just inside a limit has to
get the better grade and work just outside it the worse one, because of that limit. The
part itself has to be graded `right` as well, or its other forms prove nothing."""

import argparse
import json
import math
import random
import struct
import sys
from collections import namedtuple
from pathlib import Path

from mistakes import (
    FORMULA,
    SETS,
    Planted,
    add_piece,
    cases,
    cross,
    crowded,
    distance,
    dot,
    minus,
    refused,
    relay,
    triangles,
)

FORMAT = "lupabench.right-work/1"

FORMS = {
    "split-faces": "Every face that a plane goes through in pieces",
    "moved-seams": "The seams of round faces somewhere else",
    "splines": "Every face and edge written as a spline",
    "finer-mesh": "A mesh four times as fine",
    "other-triangles": "The same mesh cut into other triangles",
    "bent-mesh": "A mesh as far off as the protocol allows",
    "single-precision": "A mesh in single precision",
    "last-digits": "Every number and every corner off by a billionth",
}

# A limit of the judge: what it is, the grade on either side, the check that has to be
# the cause, and the sets in which nothing else decides. The limits themselves are
# written here again on purpose. A judge with another limit has to fail.
Limit = namedtuple("Limit", "text at inside outside cause sets")
BOTH = tuple(s for s in SETS if s not in FORMULA)
# Small features in large parts need a mesh so fine that other checks decide first.
MOVABLE = tuple(s for s in SETS if s != "pairs")
LIMITS = {
    "volume-strict": Limit("Volume: a millionth", 1e-6, "right", "close", "volume", SETS),
    "volume-loose": Limit("Volume: a thousandth", 1e-3, "close", "wrong", "volume", SETS),
    "area-strict": Limit("Area: a millionth", 1e-6, "right", "close", "area", SETS),
    "area-loose": Limit("Area: a thousandth", 1e-3, "close", "wrong", "area", SETS),
    # The whole part is moved.
    "box-strict": Limit(
        "Box: a millionth of the diagonal", 1e-6, "right", "close", "bbox", SETS
    ),
    "box-loose": Limit(
        "Box: a thousandth of the diagonal", 1e-3, "close", "wrong", "bbox", MOVABLE
    ),
    # And a millionth of the diagonal.
    "surface-strict": Limit(
        "Surface: 2.5 deflections", 2.5, "right", "close", "surface", BOTH
    ),
    "stray-void": Limit(
        "Stray void: a millionth of the volume",
        1e-6,
        "right",
        "wrong",
        "closed surfaces",
        FORMULA,
    ),
    # Here less is worse.
    "test-point": Limit(
        "Test point: one deflection from a wall",
        1,
        "right",
        "wrong",
        "material witness",
        FORMULA,
    ),
}
# Blocks have no round faces.
ROUND = ("moved-seams", "finer-mesh")
# How close to a limit: 1% of it.
JUST = 0.01
SIDES = ("inside", "outside")

# Try more parts than needed. Not every one has room for a void or a dent, and Open
# CASCADE cannot write every thin wall as a spline.
SPARE = {"finer-mesh": 1.6, "splines": 1.6, "stray-void": 2.5, "test-point": 1.6, "surface-strict": 3}


# The most holes in a part that is written as splines.
SPLINED = 5


def needed(kind, parts):
    """How many parts have to show a form or one side of a limit. Another form can go
    wrong in one part and not in the next. A limit is the same number in all of them,
    so a quarter is enough."""
    return max(10, math.ceil(parts / 4)) if kind in LIMITS else parts


# Share of the surface that is pressed in. Of 1,024 samples about 10 land in the dents,
# and hardly any of the material samples do.
DENTED = 0.01
# A change of the shape must not make the volume or the area wrong as well. The meshes
# show that from a quarter of a thousandth.
UNSEEN = 2e-4


# The adapter in between.


def rewritten(query, plan, ask):
    options, kind = dict(query["options"]), plan["kind"]
    allowed = options["deflection"]
    if "form" in plan:
        options["form"] = plan["form"]
    options["deflection"] *= plan.get("finer", 1)
    history = query["history"]
    if "features" in plan:
        history = dict(history, features=plan["features"])
    reply = ask(dict(query, history=history, options=options))
    if reply["status"] != "ok" or kind == "none":
        return reply
    body = reply["body"]
    volume = body["volume"]
    if not change(body, plan, allowed):
        return refused(query, "no room for it in this part")
    if kind in FORMS:
        plain = ask(query)
        if plain["status"] != "ok":
            # Some parts a kernel builds only in another form, for example with their seams somewhere else.
            return plain
        if not differs(kind, body, plain["body"]):
            return refused(query, "nothing changed")
        # By its own numbers. A kernel can go wrong on a part only because its seams are somewhere else.
        if "features" in plan and abs(volume / plain["body"]["volume"] - 1) > 1e-6:
            return refused(query, "the kernel makes another part of it")
    return reply


def differs(kind, body, plain):
    """Whether the body really is in another form."""
    if kind == "split-faces":
        return body["faces"] > plain["faces"]
    if kind == "splines":
        return set(body["face_kinds"]) == {"bspline"}
    return body["mesh"] != plain["mesh"]


def change(body, plan, allowed):
    """Change a body in place. `allowed` is the deflection that the judge asked for.
    False when there is no room for the change."""
    kind, mesh = plan["kind"], body["mesh"]
    rng = random.Random(plan["seed"])
    # With the numbers of the design only the form or the limit in question is left.
    body.update(plan.get("numbers", {}))
    if kind == "other-triangles":
        other_triangles(mesh, rng)
    elif kind == "bent-mesh":
        # The mesh itself takes up the other half.
        bend(body, 0.45 * allowed, rng)
    elif kind == "single-precision":
        single_precision(mesh)
    elif kind == "last-digits":
        last_digits(body, rng)
    if kind not in LIMITS:
        return True

    size, box = plan["size"], body["bbox"]
    diagonal = math.dist(box["min"], box["max"])
    what = kind.split("-")[0]
    if what in ("volume", "area"):
        body[what] *= 1 + rng.choice((-1, 1)) * size
    elif what == "box":
        k, by = rng.randrange(3), rng.choice((-1, 1)) * size * diagonal
        mesh["positions"][k::3] = [x + by for x in mesh["positions"][k::3]]
        for end in ("min", "max"):
            box[end] = [x + by * (i == k) for i, x in enumerate(box[end])]
    elif what == "surface":
        depth = size * allowed + size / LIMITS[kind].at * 1e-6 * diagonal
        points = [p for p, _ in plan["points"]]
        return dent(mesh, depth, points, 2 * allowed)
    elif kind == "stray-void":
        numbers = {k: v for k, v in body.items() if k != "mesh"}
        numbers = json.loads(json.dumps(numbers))
        spots = [[rng.random() for _ in range(3)] for _ in range(20)]
        fits = add_piece(body, size, spots, solid=False)
        body.update(numbers)
        return fits
    elif kind == "test-point":
        return spike(body, plan["points"], size * allowed, allowed)
    return True


def moved(mesh, to):
    """Move every vertex. Equal ones stay equal, so a closed mesh stays closed."""
    points = zip(*[iter(mesh["positions"])] * 3)
    mesh["positions"] = [x for p in points for x in to(p)]


def cut(a, b, corners):
    """A point on this side, the same from both ends: its middle, unless a flat triangle has a corner there."""
    middle = tuple((x + y) / 2 for x, y in zip(a, b))
    if middle not in corners:
        return middle
    return tuple(0.375 * x + 0.625 * y for x, y in zip(*sorted((a, b))))


def other_triangles(mesh, rng):
    """Four triangles for each one, in any order, that share no vertex. Some have no
    area, as at the pole of a sphere. A zero gets any sign, as it does when a kernel
    multiplies by a direction."""
    points, corners = triangles(mesh)
    taken, pieces = set(points), []
    for corner in corners:
        a, b, c = (points[i] for i in corner)
        ab, bc, ca = (cut(*side, taken) for side in ((a, b), (b, c), (c, a)))
        pieces += [(a, ab, ca), (ab, b, bc), (ca, bc, c), (ab, bc, ca)]
        if rng.random() < 0.1:
            pieces.append((a, a, ab))
    rng.shuffle(pieces)
    out = []
    for piece in pieces:
        first = rng.randrange(3)
        for p in piece[first:] + piece[:first]:
            out += [x or rng.choice((0.0, -0.0)) for x in p]
    mesh["positions"] = out
    mesh["indices"] = list(range(len(out) // 3))


def bend(body, by, rng):
    """Move no vertex by more than `by`: larger, smaller, or in long waves."""
    box = body["bbox"]
    middle = [(a + b) / 2 for a, b in zip(box["min"], box["max"])]
    diagonal = math.dist(box["min"], box["max"])
    how = rng.choice(("larger", "smaller", "waves"))
    if how == "waves":
        phases = [math.tau * rng.random() for _ in range(3)]
        high, long = by / math.sqrt(3), 3 * math.tau / diagonal

        def to(p):
            return [
                x + high * math.sin(long * (p[k - 1] - middle[k - 1]) + phases[k])
                for k, x in enumerate(p)
            ]

    else:
        factor = 1 + (1 if how == "larger" else -1) * 2 * by / diagonal

        def to(p):
            return [m + factor * (x - m) for m, x in zip(middle, p)]

    moved(body["mesh"], to)


def single_precision(mesh):
    """As graphics cards store it. Close corners may become one."""
    moved(mesh, lambda p: struct.unpack("3f", struct.pack("3f", *p)))


def last_digits(body, rng):
    """Every number is off by itself. So is every corner of every triangle, as when a
    kernel works out a shared corner once for each face."""
    off = 1e-9
    mesh, box = body["mesh"], body["bbox"]
    room = off * math.dist(box["min"], box["max"])
    for name in ("volume", "area"):
        body[name] *= 1 + off * rng.uniform(-1, 1)
    for end in ("min", "max"):
        box[end] = [x + room * rng.uniform(-1, 1) for x in box[end]]
    points, _ = triangles(mesh)
    # Two copies of one corner are less than a billionth of the diagonal apart.
    apart = 0.45 * room
    mesh["positions"] = [
        x + apart * rng.uniform(-1, 1) for i in mesh["indices"] for x in points[i]
    ]
    mesh["indices"] = list(range(len(mesh["indices"])))


def flat(face):
    """The unit normal of a triangle and its area."""
    a, b, c = face
    normal = cross(minus(b, a), minus(c, a))
    size = math.hypot(*normal)
    return [x / size for x in normal] if size else None, size / 2


def replace(mesh, points, corners, new):
    """Write a mesh whose triangle `n` became the triangles `new[n]`."""
    positions = [x for p in points for x in p]
    indices = [i for n, corner in enumerate(corners) if n not in new for i in corner]
    for piece in (p for pieces in new.values() for p in pieces):
        indices += range(len(positions) // 3, len(positions) // 3 + 3)
        positions += [x for p in piece for x in p]
    mesh.update(positions=positions, indices=indices)


def dent(mesh, depth, keep, clear):
    """Press flat dents into the largest triangles, until their floors are the share
    `DENTED` of the surface. The floors are exactly `depth` away from the old
    surface. No dent comes within `clear` of a point to keep."""
    points, corners = triangles(mesh)
    faces = [[points[i] for i in corner] for corner in corners]
    measured = [flat(face) for face in faces]
    surface = sum(area for _, area in measured)
    left, walls = DENTED * surface, 0
    new = {}
    for n in sorted(range(len(faces)), key=lambda n: -measured[n][1])[:60]:
        normal, area = measured[n]
        if normal is None:
            break
        size = min(0.8, math.sqrt(left / area))
        middle = [sum(x) / 3 for x in zip(*faces[n])]
        rim = [[m + size * (x - m) for m, x in zip(middle, p)] for p in faces[n]]
        floor = [[x - depth * y for x, y in zip(p, normal)] for p in rim]
        spots = [*floor, [sum(x) / 3 for x in zip(*floor)]]
        spots += [[(x + y) / 2 for x, y in zip(floor[i - 1], floor[i])] for i in range(3)]
        # Another wall that is nearer would hide the depth.
        if any(crowded(p, 0.999 * depth, faces) for p in spots):
            continue
        if any(hit(p, rim, normal, depth, clear) for p in keep):
            continue
        a, b, c = faces[n]
        pieces = [floor]
        for i, (p, q) in enumerate(((a, b), (b, c), (c, a))):
            r, s = rim[i], rim[(i + 1) % 3]
            t, u = floor[i], floor[(i + 1) % 3]
            pieces += [(p, q, s), (p, s, r), (r, s, u), (r, u, t)]
            walls += depth * math.dist(r, s)
        new[n] = pieces
        left -= size * size * area
        if left <= 1e-9 * area:
            replace(mesh, points, corners, new)
            return walls <= 1e-3 * surface
    return False


def hit(p, rim, normal, depth, clear):
    """Whether a point is in a dent or within `clear` of it."""
    deep = dot(minus(rim[0], p), normal)
    if not -clear < deep < depth + clear:
        return False
    above = [x + deep * y for x, y in zip(p, normal)]
    return distance(above, *rim) < clear


def spike(body, points, gap, allowed):
    """Pull a thin needle out of a wall towards one test point until it is `gap` away,
    and no nearer than 1.5 deflections to any other."""
    mesh, box = body["mesh"], body["bbox"]
    at, corners = triangles(mesh)
    faces = [[at[i] for i in corner] for corner in corners]
    # The mesh may stick out of the box by two deflections.
    low = [x - allowed for x in box["min"]]
    high = [x + allowed for x in box["max"]]
    for i, (p, _) in enumerate(points):
        away = [distance(p, *face) for face in faces]
        n = min(range(len(faces)), key=away.__getitem__)
        normal, area = flat(faces[n])
        if normal is None:
            continue
        side = dot(minus(p, faces[n][0]), normal)
        tip = [x - math.copysign(gap, side) * y for x, y in zip(p, normal)]
        if not all(a < x < b for a, x, b in zip(low, tip, high)):
            continue
        # The wall has to be right below the point. It may be an edge of the triangle.
        foot = [x - side * y for x, y in zip(p, normal)]
        face = a, b, c = faces[n]
        shares = [
            dot(cross(minus(v, u), minus(foot, u)), normal) / 2 / area
            for u, v in ((a, b), (b, c), (c, a))
        ]
        if min(shares) < -1e-9 or abs(side) < 1.5 * allowed:
            continue
        # So thin that neither the volume nor the area shows it, and with its base
        # inside the triangle.
        around = sum(math.dist(face[k - 1], face[k]) for k in range(3))
        size = min(
            0.5,
            UNSEEN * body["area"] / (abs(side) * around),
            math.sqrt(UNSEEN * body["volume"] / (abs(side) * area)),
        )
        middle = [0.99 * f + 0.01 * sum(x) / 3 for f, *x in zip(foot, a, b, c)]
        rim = [[m + size * (x - m) for m, x in zip(middle, q)] for q in face]
        pieces = []
        for k, (u, v) in enumerate(((a, b), (b, c), (c, a))):
            r, s = rim[k], rim[(k + 1) % 3]
            pieces += [(u, v, s), (u, s, r), (r, s, tip)]
        others = (q for j, (q, _) in enumerate(points) if j != i)
        if any(distance(q, *f) < 1.5 * allowed for q in others for f in pieces):
            continue
        if any(x < 1.5 * allowed for m, x in enumerate(away) if m != n):
            continue
        replace(mesh, at, corners, {n: pieces})
        return True
    return False


# Planning.


def deflection(expected):
    """What the judge asks for: the diagonal of the box, and the deflection of the
    mesh. The same rule as `Analytic::deflection`."""
    low, high = expected["bbox"]["min"], expected["bbox"]["max"]
    diagonal = math.dist(low, high)
    thinnest = min(b - a for a, b in zip(low, high))
    scale = min(diagonal, 10 * thinnest, 20 * expected["volume"] / expected["area"])
    least = 1e-3 * max(scale, 1e-4 * diagonal, 1e-6)
    return diagonal, min(least, expected.get("clearance", math.inf) / 4)


def turned(features, rng):
    """The same features with their seams elsewhere, or None without a seam. A sketch
    is turned about its normal, and a full revolution starts at another angle."""
    features = json.loads(json.dumps(features))
    found = False
    for feature in features:
        angle = rng.uniform(0.3, 6)
        if feature["type"] == "revolve":
            if feature["to"] - feature["from"] > math.tau - 1e-9:
                feature["from"] += angle
                feature["to"] = feature["from"] + math.tau
                found = True
        for placed in feature.get("profiles", ()) if feature["type"] == "extrude" else ():
            outer = placed["profile"]["outer"]["segments"]
            if outer[0]["type"] != "circle" or placed["profile"]["holes"]:
                continue
            frame, circle = placed["frame"], outer[0]
            cos, sin = math.cos(angle), math.sin(angle)
            x, y = frame["x"], frame["y"]
            frame["x"] = [cos * a + sin * b for a, b in zip(x, y)]
            frame["y"] = [cos * b - sin * a for a, b in zip(x, y)]
            u, v = circle["center"]
            circle["center"] = [cos * u + sin * v, cos * v - sin * u]
            found = True
    return features if found else None


def is_round(features):
    """Whether a mesh of the part can be finer. One of flat faces cannot."""
    return any(
        feature["type"] in ("revolve", "fillet")
        or any(
            segment["type"] != "line"
            for placed in (*feature.get("profiles", ()), *feature.get("sections", ()))
            if "profile" in placed
            for loop in (placed["profile"]["outer"], *placed["profile"]["holes"])
            for segment in loop["segments"]
        )
        for feature in features
    )


def plan(name, doc, kind, side):
    """What `answer` has to do, or None when this part cannot show it."""
    part, expected = doc["history"]["id"], doc["expected"]
    out = dict(kind=kind, seed=f"{kind} {side} {part}")
    if name in FORMULA:
        # Beside a reference part the kernel's own numbers are the right ones.
        out["numbers"] = {k: expected[k] for k in ("volume", "area", "bbox")}
    diagonal, allowed = deflection(expected)
    if kind in FORMS:
        if kind in ("split-faces", "splines"):
            # Each further hole of a larger part takes longer, and shows the same.
            if kind == "splines" and ((doc.get("parameters") or {}).get("holes") or 0) > SPLINED:
                return None
            # Leaning round walls are left out as splines: the kernel has to mesh them as finely as the judge asks.
            features = doc["history"]["features"]
            if kind == "splines" and is_round(features) and any(f["type"] in ("draft", "loft") for f in features):
                return None
            out["form"] = kind
        elif kind == "moved-seams":
            features = turned(doc["history"]["features"], random.Random(out["seed"]))
            if features is None:
                return None
            out["features"] = features
        elif kind == "finer-mesh":
            if not is_round(doc["history"]["features"]):
                return None
            out["finer"] = 1 / 4
        elif kind == "single-precision":
            # Far from the origin it has too few digits left for the deflection.
            box = expected["bbox"]
            if max(map(abs, box["min"] + box["max"])) * 2**-24 > allowed / 10:
                return None
        elif kind == "bent-mesh":
            out["finer"] = 1 / 2
        return out
    limit = LIMITS[kind]
    out["size"] = limit.at * (1 + (JUST if side == "outside" else -JUST))
    if kind == "test-point":
        out["size"] = limit.at * (1 + (-JUST if side == "outside" else JUST))
    if kind in ("test-point", "surface-strict"):
        out["points"] = expected["witnesses"]
    if kind == "box-loose":
        # A part this far off must not come near a test point, or that decides.
        room = expected.get("clearance", math.inf if name == "reference-only" else 0)
        if room < 1.01 * limit.at * diagonal + 2.1 * allowed:
            return None
        # Nor may a material sample tell the difference.
        if name not in FORMULA and limit.at * diagonal > 2.9 * allowed:
            return None
    return out


# Running and counting.


def wanted(kind, side):
    """The grade that has to come out, and the check that has to be the cause."""
    if kind in FORMS or kind == "none":
        return "right", None
    limit = LIMITS[kind]
    grade = limit.inside if side == "inside" else limit.outside
    return grade, None if grade == "right" else limit.cause


def run(name, options):
    docs = cases(name)
    planted, used = Planted(name, options), {}
    for kind in options.kinds:
        if name not in (LIMITS[kind].sets if kind in LIMITS else SETS):
            continue
        if name == "pairs" and kind in ROUND:
            continue
        for side in SIDES if kind in LIMITS else ("",):
            least = needed(kind, options.parts)
            enough = math.ceil(least * SPARE.get(kind, 1.25))
            count = 0
            for doc in docs:
                work = plan(name, doc, kind, side)
                if work is None:
                    continue
                used[doc["history"]["id"]] = doc
                count = planted.add(f"{kind}-{side}".strip("-"), 0, doc, work)
                if count == enough:
                    break
            if count < least:
                raise ValueError(f"{name}: only {count} parts can show {kind} {side}")
    for doc in used.values():
        planted.add("none", 0, doc, dict(kind="none"))
    rows = planted.judge(__file__)
    entries = {what: keys for (what, _), keys in planted.entries.items()}
    return tally(name, entries, rows, used, options.parts)


def mismeasured(row, expected):
    """Whether a wrong number of the kernel explains the grade: the one that the cause
    names, by as much as the grade takes. Then the part is not right work. For
    everything else the judge has to answer."""
    got, box = row["result"], expected["bbox"]
    ends = zip(got["bbox"]["min"] + got["bbox"]["max"], box["min"] + box["max"])
    off = {"bbox": max(abs(a - b) for a, b in ends) / math.dist(box["min"], box["max"])}
    for k in ("volume", "area"):
        off[k] = abs(got[k] - expected[k]) / max(got[k], expected[k])
    error = off.get(str(row.get("cause")).split(":")[0], 0)
    return error > 1e-6 and row["grade"] == ("close" if error <= 1e-3 else "wrong")


def tally(name, entries, rows, docs, parts):
    """How many parts of each kind got the grade that they had to get. A part that the
    kernel cannot make or measure is left out, and counted. Every other one counts, also
    when there are more than needed."""
    clean = {part: rows[key] for key, part, _ in entries["none"]}
    counts = {}

    def unusable(kind, row, part, fits):
        if "grade" not in row:
            return row.get("reason") or row["verdict"]
        # A form that is right proves nothing when the part itself is not. One that is
        # wrong still counts.
        if fits or kind == "none":
            if "grade" not in clean[part]:
                return "the kernel does not make the part itself"
            if mismeasured(clean[part], docs[part]["expected"]):
                return "the kernel mismeasures the part itself"
        return None

    for what, keys in entries.items():
        kind, side = what, ""
        if what not in FORMS and what != "none":
            kind, _, side = what.rpartition("-")
        grade, cause = wanted(kind, side)
        judged, odd, left_out = 0, {}, {}
        for key, part, family in keys:
            row = rows[key]
            if "grade" not in row and row["verdict"] not in ("refused", "timeout"):
                raise ValueError(f"{key}: {row['verdict']}, {row.get('cause')}")
            text = str(row.get("cause", ""))
            fits = row.get("grade") == grade and (not cause or text.startswith(cause))
            why = unusable(kind, row, part, fits)
            if why:
                left_out[why] = left_out.get(why, 0) + 1
                continue
            judged += 1
            if not fits:
                text = f"{family}: {row['grade']}, {text or 'no cause'}"
                odd[text] = odd.get(text, 0) + 1
        if judged < needed(kind, parts) and what != "none":
            raise ValueError(f"{name}: {what} has only {judged} parts: {left_out}")
        counts[what] = dict(
            kind=kind,
            side=side,
            grade=grade,
            judged=judged,
            as_expected=judged - sum(odd.values()),
            otherwise=odd,
            left_out=left_out,
        )
    return counts


def failures(counts):
    return [
        f"{name}: {what}: {e['as_expected']} of {e['judged']} {e['grade']}. "
        + "; ".join(f"{n} x {text}" for text, n in sorted(e["otherwise"].items())[:5])
        for name, found in counts.items()
        for what, e in found.items()
        if e["as_expected"] < e["judged"]
    ]


def markdown(counts):
    names = [n for n in SETS if n in counts]

    def cell(name, *whats):
        found = [counts[name][w] for w in whats if w in counts[name]]
        if not found:
            return "–"
        return ", ".join(
            f"{e['as_expected']} of {e['judged']} {e['side']}".strip()
            for e in found
            if e["as_expected"] < e["judged"]
        ) or "all"

    def table(*rows):
        rows = [*rows]
        rows.insert(1, ["---"] * len(rows[0]))
        return "\n".join("| " + " | ".join(row) + " |" for row in rows)

    forms = {"none": "The kernel returns it", **FORMS}
    return table(
        ["The right part, as", *names],
        *([text, *(cell(n, kind) for n in names)] for kind, text in forms.items()),
    ) + "\n\n" + table(
        ["Limit", "Just inside", "Just outside", *names],
        *(
            [limit.text, limit.inside.capitalize(), limit.outside.capitalize()]
            + [cell(n, *(f"{kind}-{side}" for side in SIDES)) for n in names]
            for kind, limit in LIMITS.items()
        ),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("run", help="change, judge and count")
    p.add_argument("--cli", type=Path, required=True)
    p.add_argument("--adapter", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--sets", nargs="+", choices=SETS, default=SETS)
    every = (*FORMS, *LIMITS)
    p.add_argument("--kinds", nargs="+", choices=every, default=every)
    p.add_argument("--parts", type=int, default=50, help="for each form")
    p.add_argument("--jobs", type=int, default=4)
    options = parser.parse_args()
    for name in ("cli", "adapter", "output"):
        setattr(options, name, getattr(options, name).resolve())
    counts = {name: run(name, options) for name in options.sets}
    result = json.dumps(dict(format=FORMAT, sets=counts), indent=1)
    (options.output / "counts.json").write_text(result + "\n")
    print(markdown(counts))
    found = failures(counts)
    for line in found:
        print("not as expected: " + line, file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["answer"]:
        relay(sys.argv[2], sys.argv[3:], rewritten)
    else:
        sys.exit(main())
