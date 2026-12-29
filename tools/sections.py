"""Aligned, mid-plane section evidence for one saved development replay."""

import argparse
from html import escape
import json
import math
from pathlib import Path
import re
import subprocess

from campaign import fingerprint, sha
from adjudicate import verify_inputs
from intelligence import read_dev
from probes import call
from suites import encode


def cut(mesh, axis, level):
    """Intersect triangles using half-open edges. Coplanar triangles are omitted."""
    p = mesh["positions"]
    ids = mesh["indices"]
    if len(p) % 3 or len(ids) % 3 or not all(math.isfinite(v) for v in p):
        raise ValueError("malformed mesh")
    axes = [i for i in range(3) if i != axis]
    result = []
    for start in range(0, len(ids), 3):
        tri = []
        for i in ids[start : start + 3]:
            if type(i) is not int or not 0 <= 3 * i < len(p):
                raise ValueError("index outside mesh")
            tri.append(p[3 * i : 3 * i + 3])
        hits = []
        for a, b in zip(tri, tri[1:] + tri[:1]):
            if (a[axis] <= level) == (b[axis] <= level):
                continue
            t = (level - a[axis]) / (b[axis] - a[axis])
            hits.append(tuple(a[i] + t * (b[i] - a[i]) for i in axes))
        if len(hits) == 2 and hits[0] != hits[1]:
            result.append(hits)
    return result


def distance(p, line):
    a, b = line
    x, y = b[0] - a[0], b[1] - a[1]
    sq = x * x + y * y
    if not sq:
        return math.dist(p, a)
    t = min(1, max(0, ((p[0] - a[0]) * x + (p[1] - a[1]) * y) / sq))
    return math.hypot(p[0] - a[0] - t * x, p[1] - a[1] - t * y)


def deviation(first, second):
    if not first or not second or len(first) * len(second) > 2_000_000:
        return None
    # A diagnostic lower bound. A peak can occur between sample points.
    return max(
        min(distance(p, seg) for seg in second)
        for a, b in first
        for p in (a, b, ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2))
    )


def panel(reference, candidate, axis, level):
    a, b = [cut(m, axis, level) for m in (reference, candidate)]
    label = "XYZ"[axis]
    record = dict(
        normal=label,
        position_mm=level,
        reference_segments=len(a),
        candidate_segments=len(b),
        reference_to_candidate_mm=deviation(a, b),
        candidate_to_reference_mm=deviation(b, a),
    )
    paths = []
    if a or b:
        x, y = zip(*(p for line in a + b for p in line))
        w = max(max(x) - min(x), max(y) - min(y), 1e-12)
        cx, cy = (min(x) + max(x)) / 2, (min(y) + max(y)) / 2

        def project(p):
            u = (p[0] - cx) / w
            v = (p[1] - cy) / w
            return f"{150 + 268 * u:.4f},{150 - 268 * v:.4f}"

        for kind, lines in (("reference", a), ("candidate", b)):
            data = "".join("M" + project(s) + "L" + project(e) for s, e in lines)
            paths.append(f'<path class="{kind}" d="{data}"/>')

    def fmt(d):
        return "unavailable" if d is None else f"{d:.4g} mm"

    view = f"""<section><h2>{label} = {level:.6g} mm</h2>
    <svg viewBox="0 0 300 300" role="img" aria-label="Section normal to {label}">{"".join(paths)}</svg>
    <p>Reference to replay <strong>{fmt(record["reference_to_candidate_mm"])}</strong></p>
    <p>Replay to reference <strong>{fmt(record["candidate_to_reference_mm"])}</strong></p></section>"""
    return record, view


def render(key, reference, candidate, d):
    records = []
    views = []
    for axis in (2, 1, 0):
        bbox = reference["bbox"]
        level = (bbox["min"][axis] + bbox["max"][axis]) / 2
        rec, view = panel(reference["mesh"], candidate["mesh"], axis, level)
        records.append(rec)
        views.append(view)
    page = f"""<!doctype html><html lang="en"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width,initial-scale=1">
    <title>Section comparison · {escape(key)}</title>
    <style>
    body{{font:15px/1.5 system-ui,sans-serif;color:#1d333d;background:#f1f5f4;margin:0 auto;padding:4vw;max-width:1120px}}
    h1{{font-size:clamp(22px,3.5vw,36px);letter-spacing:-.04em;margin:.3em 0}}
    header{{color:#4c666e;font-size:12px;font-weight:650;letter-spacing:.11em}}
    main{{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,270px),1fr));gap:14px;margin:24px 0}}
    section{{background:white;border:1px solid #d4e1e3;border-radius:12px;padding:16px}}
    section p{{font-size:13px;display:flex;justify-content:space-between;margin:4px 0;gap:4px}}
    h2{{font-size:16px;margin:0}}svg{{width:100%;margin:12px auto;display:block;fill:none}}
    .reference{{stroke:#00766e;stroke-width:4}}.candidate{{stroke:#ae3a02;stroke-width:1.8;stroke-dasharray:4 2}}
    label{{display:inline-block;margin:6px 22px 0 0;font-weight:650}}
    #ref:not(:checked)~main .reference,#cand:not(:checked)~main .candidate{{display:none}}
    footer{{color:#415a61;max-width:82ch}}strong{{font-variant-numeric:tabular-nums}}
    </style></head><body><header>DEVELOPMENT DIAGNOSTIC · {escape(key)}</header>
    <h1>Reference and replay sections</h1>
    <p>Both meshes use model coordinates in millimetres. Toggle each outline to isolate a difference.</p>
    <input type="checkbox" checked id="ref"><label for="ref" style="color:#00766e">STEP reference · solid</label>
    <input type="checkbox" checked id="cand"><label for="cand" style="color:#ae3a02">Replay · dashed</label>
    <main>{"".join(views)}</main>
    <footer>Each view cuts both meshes through the centre of the reference box. Values are the largest in-plane distances sampled at segment ends and midpoints. They can miss peaks or features outside the cut. Requested mesh deflection was {d:.5g} mm. Empty or overly dense comparisons are unavailable. These measurements do not affect verdicts.</footer>
    </body></html>"""
    return records, page


def sections(args):
    ledger, digest = read_dev(args.ledger)
    verify_inputs(ledger, args.deepcad, args.abc)
    key = args.id
    row = next((r for r in ledger["rows"] if r["id"] == key), None)
    if (
        not row
        or not re.fullmatch("[0-9]{4}/[0-9]{8}", key)
        or row["verdict"] != "mismatch"
        or row.get("reference") != "brep"
        or fingerprint(sha(args.reader)) != ledger["run"]["experiment"]["reader_digest"]
        or (
            ledger["run"].get("build")
            and fingerprint(sha(args.adapter)) != ledger["run"]["build"]
        )
    ):
        raise ValueError("expected an independently read ABC development mismatch")
    folder = args.ledger.parent / "repros" / key.replace("/", "_")
    request = json.loads((folder / "request.json").read_bytes())
    history = json.loads(
        subprocess.check_output(
            [args.cli, "convert", args.deepcad / (key + ".json"), "--id", key]
        )
    )["history"]
    d = request["options"]["deflection"]
    if (
        request["op"] != "replay"
        or request["id"] != key
        or d != row["comparison"]["deflection"]
        or request.get("history") != history
        or request.get("protocol") != "lupabench/1"
    ):
        raise ValueError("repro does not match ledger")
    root = args.abc / key
    files = sorted(
        p.resolve() for p in root.iterdir() if p.suffix.lower() in (".step", ".stp")
    )
    if not files:
        raise ValueError("no STEP in ABC chunk directory")
    candidate = call(args.adapter, request)["body"]
    ref = call(
        args.reader,
        dict(
            op="reference",
            id=key,
            files=list(map(str, files)),
            options=request["options"],
        ),
    )["body"]
    for field in ("volume", "area"):
        a, b = candidate[field], ref[field]
        if not (
            a > 0
            and b > 0
            and math.isclose(a, row["result"][field], rel_tol=1e-8)
            and math.isclose(
                abs(a - b) / max(a, b), row["comparison"][field], abs_tol=1e-8
            )
        ):
            raise ValueError(f"replay or reference {field} changed")
    records, page = render(key, ref, candidate, d)
    report = dict(
        id=key,
        ledger_sha256=digest,
        request_sha256=sha(folder / "request.json"),
        step=[sha(p) for p in files],
        reader=sha(args.reader),
        adapter=sha(args.adapter),
        deflection_mm=d,
        reference_volume=ref["volume"],
        replay_volume=candidate["volume"],
        sections=records,
    )
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "index.html").write_text(page)
    (args.output / "sections.json").write_bytes(encode(report))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ("ledger", "adapter", "reader", "abc", "deepcad", "output", "cli"):
        p.add_argument("--" + flag, type=lambda s: Path(s).absolute(), required=True)
    p.add_argument("--id", required=True)
    sections(p.parse_args())
