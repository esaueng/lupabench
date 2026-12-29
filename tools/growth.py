"""How the time and the memory of a kernel grow with the number of holes in a part.

It builds each round-sized part of the larger pool again, alone and without the judge, and takes
the time and the highest memory use of the whole request. It also compares the plates that were
cut hole by hole with the same plates cut in one step. See docs/larger-parts.md."""

import argparse
import json
from pathlib import Path
import statistics
import tempfile
import time

from campaign import made_by
from intelligence import read_dev
from speed import Slow, usage
from suites import encode

FORMAT = "lupabench.growth/1"
# A part is built until this much time is spent on it, and three times at most.
ROUNDS, ENOUGH = 3, 5.0
# As far as two correct volumes of one part may differ.
STRICT = 1e-6
WAYS = dict(each="one at a time", once="in one step")


def read(suite, ledger):
    """The parameters, the history and the result of each part of a run."""
    data, _ = read_dev(ledger)
    parts = []
    for row in data["rows"]:
        doc = json.loads((suite / "cases" / f"{row['id']}.json").read_bytes())
        parts.append((doc["parameters"], doc["history"], row))
    return data["run"], sorted(parts, key=lambda p: (p[0]["group"], p[0]["holes"], p[0]["way"]))


def body(row):
    """What the kernel says about its part, if it made one. A volume that is no number is null."""
    found = row.get("result")
    return found if found and found.get("volume") is not None else None


def pairs(parts):
    """Plates cut in both ways. The kernel has to give the same part twice, right or wrong. Where it
    gives none at all there is nothing to compare."""
    found = {}
    for about, _, row in parts:
        found.setdefault((about["group"], about["holes"]), {})[about["way"]] = row
    both = [ways for ways in found.values() if len(ways) == 2]
    differ, neither = [], 0
    for ways in both:
        one, other = (ways[way] for way in WAYS)
        a, b = body(one), body(other)
        if not a and not b:
            neither += 1
            continue
        if one["verdict"] != other["verdict"]:
            why = f"{one['verdict']} and {other['verdict']}"
        elif not a or not b:
            why = "only one has a volume"
        elif a["fev"][0] != b["fev"][0]:
            why = "another number of faces"
        else:
            off = abs(a["volume"] - b["volume"]) / (max(abs(a["volume"]), abs(b["volume"])) or 1)
            why = f"volumes differ by {off:.1e}" if off > STRICT else None
        if why:
            differ.append(dict(ids=[one["id"], other["id"]], why=why))
    return dict(plates=len(both), same=len(both) - neither - len(differ), neither=neither, differ=differ)


def measure(adapter, history, row, scratch, end):
    """Nothing, if it is not built once by the end."""
    request = scratch / "request.json"
    options = dict(deflection=row["comparison"]["deflection"], mesh=True)
    asked = dict(protocol="lupabench/1", op="replay", id=row["id"], history=history, options=options)
    request.write_bytes(encode(asked))
    runs = []
    while len(runs) < ROUNDS and sum(run["wall"] for run in runs) < ENOUGH:
        if (left := end - time.monotonic()) <= 0:
            break
        try:
            runs.append(usage(adapter, request, scratch, seconds=left))
        except Slow:
            break
    return {key: statistics.median(run[key] for run in runs) for key in ("wall", "memory") if runs}


def grow(adapter, parts, seconds):
    """One line for each design, with a point for each number of holes. What does not fit into the
    seconds has the time of the run instead."""
    lines, end = {}, time.monotonic() + seconds
    with tempfile.TemporaryDirectory() as scratch:
        # The quick ones first, so that a slow kernel still has a line for each design.
        for about, history, row in sorted(parts, key=lambda p: p[2]["ms"]):
            # The other sizes are there for the verdicts. A size does not change the work.
            if about["scale"] != 1:
                continue
            point = dict(id=row["id"], holes=about["holes"], verdict=row["verdict"], grade=row.get("grade"))
            if body(row) and row.get("comparison"):
                point["run"] = row["ms"] / 1000
                if point["run"] <= end - time.monotonic():
                    point |= measure(adapter, history, row, Path(scratch), end)
            lines.setdefault((about["family"], about["pattern"], about["way"]), []).append(point)
    for points in lines.values():
        points.sort(key=lambda p: p["holes"])
    return [dict(family=f, pattern=p, way=w, points=points) for (f, p, w), points in sorted(lines.items())]


def duration(seconds):
    return f"{seconds * 1000:,.0f} ms" if seconds < 1 else f"{seconds:,.1f} s"


def cell(point):
    if not point:
        return "–"
    if "run" not in point:
        return point["verdict"]
    text = f"{duration(point['run'])} in the run"
    if "wall" in point:
        text = f"{duration(point['wall'])}, {point['memory'] / 1024:,.0f} MiB"
    wrong = point["verdict"] not in ("match", "match-loose") or point["grade"] == "wrong"
    return f"{text}, **wrong**" if wrong else text if point["grade"] == "right" else f"{text}, close"


def times(points):
    """What more holes cost, between the last two points that were measured."""
    found = [p for p in points if "wall" in p][-2:]
    if len(found) < 2:
        return "–"
    a, b = found
    more = (b[key] / a[key] for key in ("holes", "wall", "memory"))
    return "{:.1f}× holes: {:.1f}× time, {:.1f}× memory".format(*more)


def table(title, lines):
    names = [f"{x['pattern']}, {WAYS[x['way']]}" if x["family"] == "drilled" else x["pattern"] for x in lines]
    out = [f"| {title} | {' | '.join(names)} |", "|---:|" + "---|" * len(lines)]
    for holes in sorted({p["holes"] for x in lines for p in x["points"]}):
        found = [next((p for p in x["points"] if p["holes"] == holes), None) for x in lines]
        out.append(f"| {holes:,} | {' | '.join(map(cell, found))} |")
    out.append(f"| The last step | {' | '.join(times(x['points']) for x in lines)} |")
    return out


def markdown(report):
    same = report["pairs"]
    out = ["**How it grows.** Time and highest memory use of a whole request, one part at a time.", ""]
    for family, title in (("drilled", "Holes in a plate"), ("crossed", "Holes across a shaft")):
        if lines := [x for x in report["lines"] if x["family"] == family]:
            out += [*table(title, lines), ""]
    said = f"Cut one at a time or in one step, {same['same']} of {same['plates']} plates came out the same."
    out.append(f"{said} The kernel built {same['neither']} in neither way." if same["neither"] else said)
    out += [f"- `{x['ids'][0]}` and `{x['ids'][1]}`: {x['why']}" for x in same["differ"]]
    return "\n".join(out) + "\n"


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    for name in ("suite", "ledger", "adapter", "output"):
        p.add_argument(f"--{name}", type=Path, required=True)
    p.add_argument("--seconds", type=int, default=1800, help="the limit for all parts together")
    args = p.parse_args()
    adapter = args.adapter.resolve()
    run, parts = read(args.suite, args.ledger)
    if not made_by(adapter, run["build"]):
        raise ValueError(f"{adapter} is not the build of {args.ledger}")
    report = dict(
        format=FORMAT,
        kernel=run["kernel"],
        build=run["build"],
        pairs=pairs(parts),
        lines=grow(adapter, parts, args.seconds),
    )
    args.output.write_bytes(encode(report))
    print(markdown(report))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError) as error:
        raise SystemExit(f"growth: {error}") from error
