"""Unscored protocol and analytic capability checks for explicitly selected adapters."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import math
from pathlib import Path
import subprocess

from campaign import pinned, unchanged
from precision import prism
from suites import encode

FORMAT = "lupabench.probe/1"


def fixtures(index=0):
    """Every operation once, with dimensions fixed by the index. Zero is nominal."""
    raw = hashlib.sha256(f"{FORMAT}/{index}".encode()).digest()

    def pick(position, nominal, *choices):
        return choices[raw[position] % len(choices)] if index else nominal

    s = pick(0, 1, 0.1, 1, 10, 100)
    h = s * pick(1, 12, 3, 9, 30)
    w, d = s * pick(2, 20, 8, 20, 45), s * pick(3, 14, 6, 14, 31)
    big = s * pick(4, 6, 5, 8, 19)
    small = big * pick(5, 0.5, 0.05, 0.5, 0.98)
    # Setbacks approach the far side of the smaller face without reaching it.
    size = min(w, d) * pick(6, 1 / 7, 0.01, 0.2, 0.6, 0.95)
    wall = min(w, d, h) * pick(7, 1 / 6, 0.01, 0.1, 0.3, 0.45)
    pull = h * pick(8, 1 / 6, 0.001, 0.2, 3)
    p = math.pi

    def op(kind, **fields):
        return dict(type=kind, fixture=FORMAT, height=h, **fields)

    def radial(r):
        return [[-r, -r, 0], [r, r, h]]

    yield (
        op("revolve", radius=big, inner_radius=small),
        p * (big**2 - small**2) * h,
        2 * p * (big + small) * (big - small + h),
        radial(big),
    )
    yield (
        op("sweep", radius=small),
        p * small**2 * h,
        2 * p * small * (small + h),
        radial(small),
    )
    yield (
        op("loft", radius=big, top_radius=small),
        p * h / 3 * (big**2 + big * small + small**2),
        p * (big**2 + small**2 + (big + small) * math.hypot(h, big - small)),
        radial(big),
    )
    block = dict(width=w, depth=d)
    edge = dict(start=[0, 0, 0], end=[0, 0, h])
    face = dict(centroid=[w / 2, d / 2, h], normal=[0, 0, 1])
    bounds = [[0, 0, 0], [w, d, h]]
    volume, area = w * d * h, 2 * (w * d + (w + d) * h)
    # Cross-section removed at one edge, and perimeter lost on that section.
    for kind, lost, shorter in (
        ("fillet", (1 - p / 4) * size**2, (2 - p / 2) * size),
        ("chamfer", size**2 / 2, (2 - math.sqrt(2)) * size),
    ):
        yield (
            op(kind, **block, selector=edge, size=size),
            volume - h * lost,
            area - 2 * lost - h * shorter,
            bounds,
        )
    x, y, z = w - 2 * wall, d - 2 * wall, h - wall
    yield (
        op("shell", **block, selector=face, thickness=wall),
        volume - x * y * z,
        area + 2 * (x + y) * z,
        bounds,
    )
    yield (
        op("pull_face", **block, selector=face, displacement=[0, 0, pull]),
        volume + w * d * pull,
        area + 2 * (w + d) * pull,
        [[0, 0, 0], [w, d, h + pull]],
    )
    yield (
        op("assembly", **block, translation=[1.5 * w, 0, 0]),
        2 * volume,
        2 * area,
        [[0, 0, 0], [2.5 * w, d, h]],
    )


def request(feature):
    key = "probe-" + feature["type"]
    # An absolute deflection would make the mesh of a large part needlessly fine.
    extent = max(feature[k] for k in ("height", "width", "radius") if k in feature)
    return dict(
        op="replay",
        id=key,
        history=dict(format="lupabench.history/1", id=key, features=[feature]),
        options=dict(mesh=True, deflection=extent / 1000),
    )


def call(adapter, q):
    result = subprocess.run(
        [adapter],
        input=encode(dict(q, protocol="lupabench/1")),
        capture_output=True,
        timeout=30,
        check=True,
    )
    reply = json.loads(result.stdout)
    if reply.get("protocol") != "lupabench/1":
        raise ValueError("wrong response protocol")
    return reply


def check(reply, volume, area, bounds):
    if reply["status"] != "ok":
        return reply["status"]
    b = reply["body"]
    actual = [b["volume"], b["area"], *b["bbox"]["min"], *b["bbox"]["max"]]
    expected = [volume, area, *bounds[0], *bounds[1]]
    if b.get("valid") is not True or not all(
        type(x) in (float, int)
        and math.isfinite(x)
        and math.isclose(x, y, abs_tol=1e-6, rel_tol=1e-7)
        for x, y in zip(actual, expected, strict=True)
    ):
        return "property-mismatch"
    return "properties-agree"


def attempt(adapter, feature, *expected):
    try:
        return check(call(adapter, request(feature)), *expected)
    except subprocess.TimeoutExpired:
        return "timeout"
    except (subprocess.CalledProcessError, ValueError, KeyError):
        return "crash"


def sample(adapter, index):
    """Every (check, outcome, feature) for one set of dimensions."""
    found = []
    for feature, *expected in fixtures(index):
        kind = feature["type"]
        found.append((kind, attempt(adapter, feature, *expected), feature))
        if kind == "fillet":
            edge = feature["selector"]
            reverse = dict(feature, selector=dict(start=edge["end"], end=edge["start"]))
            shifted = dict(edge, start=[feature["width"] / 2, 0, 0])
            missing = dict(feature, selector=shifted)
            for name, variant in (
                ("reversed-edge", reverse),
                ("missing-edge", missing),
            ):
                found.append((name, attempt(adapter, variant, *expected), variant))
    return found


def probe(adapter, samples=1, jobs=4):
    pins = pinned([adapter])
    greeting = call(adapter, dict(op="hello"))
    if greeting.get("status") != "hello":
        raise ValueError("missing hello")
    results = defaultdict(Counter)
    failures = []
    if FORMAT in greeting.get("capabilities", []):
        with ThreadPoolExecutor(jobs) as pool:
            found = list(pool.map(lambda i: sample(adapter, i), range(samples)))
        for index, checks in enumerate(found):
            for name, outcome, feature in checks:
                results[name][outcome] += 1
                wanted = "refused" if name == "missing-edge" else "properties-agree"
                if outcome != wanted:
                    failures.append(dict(index=index, outcome=outcome, feature=feature))
    else:
        for feature, *_ in fixtures():
            results[feature["type"]]["not-advertised"] = samples
    # Negative cases never enter the denominator of valid engineering parts.
    for name, top in (("zero-extent", 0), ("reversed-extent", -1)):
        invalid = prism("new", [0, 0, 0], 0, top, 10, 20)
        q = dict(request(dict(type=name, height=20)), id="probe-" + name)
        q["history"].update(features=[invalid])
        results[name][call(adapter, q)["status"]] += 1
    unchanged(pins)
    return dict(
        format=FORMAT,
        adapter=pins[adapter][0],
        kernel=greeting["kernel"],
        version=greeting["version"],
        samples=samples,
        results={k: dict(v) for k, v in results.items()},
        failures=failures,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--adapter", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--samples", type=int, default=1)
    args = parser.parse_args()
    if args.samples < 1:
        parser.error("expected at least one sample")
    data = probe(args.adapter.absolute(), args.samples)
    with args.output.open("xb") as f:
        f.write(encode(data))
    print(json.dumps(data["results"], indent=2))
