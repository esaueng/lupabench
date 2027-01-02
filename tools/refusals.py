"""Requests that no part can answer, each beside a possible twin.

The twin is a design whose answer follows from its dimensions. One change to one of its
features makes the request impossible. A kernel has to refuse that and build the twin.
The requests are those of `docs/test-parts.md`, group N, that a history can express."""

import argparse
import copy
import math
from pathlib import Path

import features
import precision
from precision import prism, records, setting
from suites import SIDES, astride, write_suite


def plain(key, group, family, variant):
    """A block or a disc, and a block with a rectangular or a round hole through it."""
    raw, s, axes, at = setting(group, variant)
    base = at(0, 0, 0)
    # At most ten wide, so an arc over the long side can reach past the other one.
    w, d, h = 24 * s, (6 + raw[8] % 5) * s, (5 + raw[5] % 9) * s
    r = 10 * s

    def points(a, b, way):
        """Both sides of the four walls of the outline (1) or of the hole (-1)."""
        step = 0.1 * min(a, b)
        for u, v in SIDES:
            spot, outward = (u * a, v * b, h / 2), (way * u, way * v, 0)
            for point, solid in astride(spot, outward, step):
                yield at(*point), solid

    if family == "disc":
        fs = [prism("new", base, 0, h, 2 * r, axes=axes)]
        section, around, half = math.pi * r * r, math.tau * r, (r, r)
    else:
        fs = [prism("new", base, 0, h, w, d, axes)]
        section, around, half = w * d, 2 * (w + d), (w / 2, d / 2)
    witnesses, near = list(points(*half, 1)), min(half)
    if family == "window":
        a, b = w / 4, d / 4
        fs.append(prism("cut", base, -s, h + s, 2 * a, 2 * b, axes))
        section, around = section - 4 * a * b, around + 4 * (a + b)
    elif family == "drilled":
        a = b = d / 4
        fs.append(prism("cut", base, -s, h + s, 2 * a, axes=axes))
        section, around = section - math.pi * a * a, around + math.tau * a
    if len(fs) > 1:
        witnesses += points(a, b, -1)
        near = min(a, b)
    witnesses.append((at(*(0.9 * x for x in half[:1]), 0, h / 2), True))
    lo, hi = (-half[0], -half[1], 0), (*half, h)
    return dict(
        format="lupabench.case/1",
        history=dict(format="lupabench.history/1", id=key, features=fs),
        expected=dict(
            volume=section * h,
            area=2 * section + around * h,
            bbox=dict(min=at(*lo), max=at(*hi)),
            witnesses=witnesses,
            clearance=0.05 * near,
            shells=1,
        ),
    )


def outer(feature):
    return feature["profiles"][0]["profile"]["outer"]


def corners(feature):
    """Where its sides start. A circle has none."""
    return [s["start"] for s in outer(feature)["segments"] if "start" in s]


def joined(points):
    """Lines through points and back to the first."""
    return [
        dict(type="line", start=a, end=b) for a, b in zip(points, points[1:] + points[:1])
    ]


# Each change gets the feature to change, the whole twin, the place of a local point, the
# scale and two bytes of the design's hash to choose with.


def crossed(f, fs, at, s, pick):
    """Two corners in the wrong order, so that two sides cross."""
    a, b, c, d = corners(f)
    outer(f)["segments"] = joined([a, b, d, c])


def unclosed(f, fs, at, s, pick):
    """A side left out, or one that ends too early."""
    sides = outer(f)["segments"]
    share = (0, 0.5, 0.9, 0.99)[pick[0] % 4]
    if not share:
        sides.pop()
        return
    a, b = sides[-1]["start"], sides[-1]["end"]
    sides[-1]["end"] = [p + share * (q - p) for p, q in zip(a, b)]


def bulging(f, fs, at, s, pick):
    """A side bent so far inwards that it crosses the one opposite."""
    sides = outer(f)["segments"]
    a, b = sides[0]["start"], sides[0]["end"]
    half, depth = b[0], 1.1 * (corners(f)[2][1] - a[1])
    radius = (half * half + depth * depth) / (2 * depth)
    centre = [0, a[1] + depth - radius]
    arc = dict(type="arc", start=a, end=b, center=centre, radius=radius, ccw=False)
    sides[0] = arc


def flat(f, fs, at, s, pick):
    f["to"] = f["from"]


def sliver(f, fs, at, s, pick):
    outer(f)["segments"] = joined([[0, v] for _, v in corners(f)])


def dot(f, fs, at, s, pick):
    circle = outer(f)["segments"][0]
    circle["radius"] *= -(pick[0] % 2)


def sizeless(f, fs, at, s, pick):
    name = "radius" if f["type"] == "fillet" else "distance"
    f[name] *= -(pick[0] % 2)


def oversize(f, fs, at, s, pick):
    """More than the faces beside the edge have room for."""
    shape = corners(fs[0])
    if not shape:
        room = min(outer(fs[0])["segments"][0]["radius"], fs[0]["to"])
    elif len(fs) > 1 and fs[1].get("operation") == "join":
        room = fs[1]["to"]
    elif len(shape) == 6:
        room = shape[4][1] - shape[3][1]
    else:
        room = 2 * shape[2][1]
    size = room * (1.01, 1.1, 1.5, 3)[pick[0] % 4]
    f["radius" if f["type"] == "fillet" else "distance"] = size


def through(*point):
    return [dict(type="through", point=list(point))]


def beside_edges(f, fs, at, s, pick):
    """A point in the middle of a flat face."""
    u, v = corners(fs[0])[2]
    h = fs[0]["to"]
    f["edges"] = through(*at(*((0, v, h / 2), (u, 0, h / 2), (0, 0, h))[pick[0] % 3]))


def outside(f, fs, at, s, pick):
    f["edges"] = through(*at(*((30 * s, 0, 0), (0, 0, 40 * s))[pick[0] % 2]))


def corner(f, fs, at, s, pick):
    """Three edges meet there, and one is asked for."""
    i, j, k = (pick[0] >> n & 1 for n in range(3))
    u, v = corners(fs[0])[2]
    f["edges"] = through(*at(u * (2 * i - 1), v * (2 * j - 1), k * fs[0]["to"]))


def tied(f, fs, at, s, pick):
    """The middle of the block is equally far from opposite edges."""
    f["edges"] = [dict(type="nearest", point=at(0, 0, fs[0]["to"] / 2))]


def seam(f, fs, at, s, pick):
    """A point on the side of a cylinder, where many kernels keep a seam."""
    angle = math.pi / 2 * (pick[0] % 4) + (pick[1] % 2)
    r = outer(fs[0])["segments"][0]["radius"]
    spot = (r * math.cos(angle), r * math.sin(angle), fs[0]["to"] / 2)
    f["edges"] = through(*at(*spot))


def skewed(f, fs, at, s, pick):
    """A direction that no straight edge has."""
    way = [(2, 1, 2), (1, 2, -2), (-2, 2, 1)][pick[0] % 3]
    f["edges"] = [dict(type="parallel", direction=[x / 3 for x in way])]


def unnamed(f, fs, at, s, pick):
    f["edges"] = []


def swallowed(f, fs, at, s, pick):
    """A cut around the whole part."""
    if not corners(f):
        outer(f)["segments"][0]["radius"] = 20 * s
    else:
        outer(f)["segments"] = joined([[3 * x for x in p] for p in corners(f)])


def replaced(f, fs, at, s, pick):
    """A cut of exactly the part itself."""
    f["profiles"] = copy.deepcopy(fs[0]["profiles"])
    f["from"], f["to"] = fs[0]["from"], fs[0]["to"]


def apart(f, fs, at, s, pick):
    """An intersection with something beside the part."""
    f["profiles"][0]["frame"]["origin"] = at(0, 40 * s, 0)


def stacked(f, fs, at, s, pick):
    """An intersection with something that only touches the part."""
    f["from"], f["to"] = fs[0]["to"], fs[0]["to"] + 5 * s


BLOCKS = ("rounded", "bevel")
FILLETS = ("rounded", "pebble", "rim", "root", "cove")
CHAMFERS = ("bevel", "crown", "facets", "sink")
# The request, the designs that it is made from, and the change.
KINDS = {
    "crossed": ("N1", ("block", "window"), crossed),
    "unclosed": ("N1", ("block", "window"), unclosed),
    "bulging": ("N1", ("block", "window"), bulging),
    "flat": ("N2", ("block", "disc", "window", "drilled"), flat),
    "sliver": ("N2", ("block", "window"), sliver),
    "dot": ("N2", ("disc", "drilled"), dot),
    "unturned": ("N2", ("ring", "cone", "torus"), flat),
    "unrounded": ("N2", FILLETS, sizeless),
    "unbevelled": ("N2", CHAMFERS, sizeless),
    "overfilleted": ("N3", ("rounded", "rim", "root", "cove"), oversize),
    "overbevelled": ("N3", ("bevel", "crown"), oversize),
    "beside": ("N5", BLOCKS, beside_edges),
    "outside": ("N5", (*BLOCKS, "rim", "crown"), outside),
    "corner": ("N5", BLOCKS, corner),
    "tied": ("N5", BLOCKS, tied),
    "seam": ("N5", ("rim", "crown"), seam),
    "skewed": ("N5", (*BLOCKS, "rim", "crown"), skewed),
    "unnamed": ("N5", (*FILLETS, *CHAMFERS), unnamed),
    "swallowed": ("N7", ("window", "drilled"), swallowed),
    "replaced": ("N7", ("window", "drilled"), replaced),
    "apart": ("N7", ("lens",), apart),
    "stacked": ("N7", ("lens",), stacked),
}


def pair(key, group, family, variant, base, pick):
    """Both histories, the answer of the possible one, and which feature is another one."""
    raw, s, axes, at = setting(group, variant)
    if base in ("block", "disc", "window", "drilled"):
        build = plain
    else:
        build = precision.case if base == "lens" else features.case
    built = build(key, group, base, variant)
    possible = {k: built[k] for k in ("format", "history", "expected")}
    twin = possible["history"]["features"]
    history = copy.deepcopy(possible["history"])
    # The feature to change is the blend where there is one, and else the last.
    blends = [i for i, f in enumerate(twin) if "edges" in f]
    index = blends[0] if blends else len(twin) - 1
    KINDS[family][2](history["features"][index], twin, at, s, pick)
    return history, possible, index


def case(key, group, family, variant):
    request, bases, _ = KINDS[family]
    raw, s, *_ = setting(group, variant)
    base = bases[raw[10] % len(bases)]
    history, possible, _ = pair(key, group, family, variant, base, raw[11:13])
    return dict(
        format="lupabench.refusal/1",
        request=request,
        history=history,
        possible=possible,
        parameters=dict(group=group, family=family, base=base, variant=variant, scale=s),
    )


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--groups", type=int, default=440)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    print(
        write_suite(
            a.output,
            "refusal",
            f"lupabench-refusals/1 seed={a.seed}",
            "Apache-2.0",
            records(a.groups, a.seed, tuple(KINDS), case, "refusal"),
        ),
        "cases written",
    )
