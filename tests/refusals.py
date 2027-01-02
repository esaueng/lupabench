"""Requests that must be refused, against kernels that answer them in every way."""

import copy
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import precision
import refusals
import report
import suites

from impossible import impossible

CLI = Path(sys.argv[1]).resolve()
TOY = Path(sys.argv[2]).resolve()
OCCT = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else None
sys.argv = sys.argv[:1]

# A kernel for blocks. It can tell an impossible outline or height from a possible one,
# and answers those as it is told to.
KERNEL = """import json, subprocess, sys
toy, way = sys.argv[1:]
q = json.load(sys.stdin)
if q["op"] != "hello":
    f = q["history"]["features"][0]
    sides = f["profiles"][0]["profile"]["outer"]["segments"]
    points = [s["start"] for s in sides if s["type"] == "line"]
    turns = [
        (b[0] - a[0]) * (c[1] - b[1]) - (b[1] - a[1]) * (c[0] - b[0])
        for a, b, c in zip(points, points[1:] + points[:1], points[2:] + points[:2])
    ]
    closed = all(a["end"] == b["start"] for a, b in zip(sides, sides[1:] + sides[:1]))
    possible = len(turns) == 4 and min(turns) > 0 and closed and f["to"] > f["from"]
    if way == "crash" and not possible:
        sys.exit(3)
    if way == "nothing" or way in ("kernel", "adapter", "unsaid", "short") and not possible:
        reply = dict(protocol="lupabench/1", status="refused", stage="extrude", reason="no")
        if way != "unsaid":
            reply["by"] = "adapter" if way == "adapter" else "kernel"
        print(json.dumps(reply))
        sys.exit()
    if not possible:
        x, y = 12.0, 4.0
        ring = [[-x, -y], [x, -y], [x, y], [-x, y]]
        f["profiles"][0]["profile"]["outer"]["segments"] = [
            dict(type="line", start=a, end=b) for a, b in zip(ring, ring[1:] + ring[:1])
        ]
        f["from"], f["to"] = 0, 5
done = subprocess.run([toy], input=json.dumps(q), capture_output=True, text=True)
reply = json.loads(done.stdout)
if q["op"] != "hello" and way == "invalid" and not possible:
    reply["body"].update(valid=False, invalid_reason="it crosses itself")
if q["op"] != "hello" and way == "short" and possible:
    # The numbers of the right part, and a mesh that is 0.2% too short.
    k = f["profiles"][0]["frame"]["z"].index(1)
    mesh = reply["body"]["mesh"]["positions"]
    mesh[k::3] = [0.998 * x for x in mesh[k::3]]
print(json.dumps(reply))
"""


def made(family, base, variant=1):
    """The first design of a kind that is made from a given twin."""
    for i in range(1000):
        group = f"refusal-{family}-1-{i:08d}"
        doc = refusals.case(group, group, family, variant)
        if doc["parameters"]["base"] == base:
            return group, doc
    raise AssertionError((family, base))


PAIRS = [(k, base) for k, (_, bases, _) in refusals.KINDS.items() for base in bases]


class Refusals(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=CLI.parent)
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.stub = self.work / "kernel.py"
        self.stub.write_text(KERNEL)

    def run_on(self, docs, adapter, name="run"):
        suite, out = self.work / f"{name}-suite", self.work / name
        records = [(key, suites.encode(doc)) for key, doc in docs]
        suites.write_suite(suite, "refusal", "test", "Apache-2.0", records)
        command = [CLI, "run", "--suite", suite, "--adapter", adapter, "--output", out]
        subprocess.run([*command, "--split", "all"], check=True, capture_output=True)
        rows = json.loads((out / "ledger.json").read_bytes())["rows"]
        return rows, (out / "summary.md").read_text()

    def test_each_answer_is_told_apart(self):
        docs = [made(k, "block") for k in ("crossed", "unclosed", "flat", "sliver")]
        columns = [name for name in report.ANSWERS if name not in report.LIVE]
        for way, verdict, grade, answer, column in (
            ("kernel", "match", None, "refused-by-kernel", "refused-by-kernel"),
            ("adapter", "match-loose", None, "refused-by-adapter", "refused-by-adapter"),
            ("unsaid", "match-loose", None, "refused", "refused"),
            # It refuses the possible twin as well, so its refusal says nothing.
            ("nothing", "refused", None, "refused-by-kernel", "twin"),
            # Its twin passes by verdict, and its own mesh proves it wrong.
            ("short", "mismatch", "wrong", "refused-by-kernel", "twin"),
            ("valid", "mismatch", "wrong", "valid", "valid"),
            ("invalid", "mismatch", "invalid", "invalid", "invalid"),
            ("crash", "crash", None, "nothing", "nothing"),
        ):
            with self.subTest(way):
                adapter = f"{sys.executable} {self.stub} {TOY} {way}"
                rows, text = self.run_on(docs, adapter, way)
                self.assertEqual(len(rows), 4)
                for row in rows:
                    self.assertEqual(row["verdict"], verdict, row)
                    self.assertEqual(row.get("grade"), grade)
                    self.assertEqual(row["must_refuse"]["answer"], answer)
                counts = {"N1": {column: 2}, "N2": {column: 2}}
                self.assertEqual(report.refusals(rows), counts)
                # The runner's own report has the same table.
                cells = ["2" if c == column else "0" for c in columns]
                self.assertIn(f"| N1 | {' | '.join(cells)} |\n", text)
                self.assertIn(f"| N2 | {' | '.join(cells)} |\n", text)
                percent = 100 if verdict.startswith("match") else 0
                self.assertIn(f"**Impossible requests refused: {percent}.0%**", text)

    def test_a_pair_that_is_not_sound_is_never_asked(self):
        key, doc = made("flat", "window")

        def spoiled(change):
            other = copy.deepcopy(doc)
            change(other)
            return other

        def both(d):
            d["history"]["features"][0]["to"] += 1

        def same(d):
            d["history"] = copy.deepcopy(d["possible"]["history"])

        def longer(d):
            d["history"]["features"].append(d["history"]["features"][0])

        def answer(d):
            d["possible"]["expected"]["bbox"]["max"][0] *= 2

        changes = dict(
            both=both,
            same=same,
            longer=longer,
            answer=answer,
            name=lambda d: d["history"].update(id="other"),
            format=lambda d: d.update(format="lupabench.case/1"),
            request=lambda d: d.update(request=""),
            # A report prints it, so it must not name a case.
            text=lambda d: d.update(request=key),
        )
        adapter = f"{sys.executable} {self.stub} {TOY} nothing"
        for name, change in changes.items():
            with self.subTest(name):
                (row,), _ = self.run_on([(key, spoiled(change))], adapter, name)
                self.assertEqual(row["verdict"], "reference-invalid")
                self.assertNotIn("must_refuse", row)

    def test_every_request_is_impossible_by_its_numbers(self):
        """The whole pool, by a proof that shares no code with the generator."""
        used = set()
        for key, data in precision.records(
            440, 1, tuple(refusals.KINDS), refusals.case, "refusal"
        ):
            doc = json.loads(data)
            used.add((doc["parameters"]["family"], doc["parameters"]["base"]))
            history, twin = doc["history"], doc["possible"]["history"]
            pairs = zip(history["features"], twin["features"], strict=True)
            changed = [i for i, (a, b) in enumerate(pairs) if a != b]
            with self.subTest(key):
                self.assertEqual(impossible(history)[:2], (*changed, doc["request"]))
                self.assertIsNone(impossible(twin))
        # The pool has every kind, and every twin but one.
        self.assertEqual(set(PAIRS) - used, {("unnamed", "root")})

    def possible_after_all(self):
        """Requests of the pool with one more number changed, so that they can be built."""

        def changed(family, base, change):
            for variant in range(4):
                key, doc = made(family, base, variant)
                features = doc["history"]["features"]
                feature = next((f for f in features if "edges" in f), features[-1])
                change(feature, features)
                yield f"{family}-{variant}", key, doc

        def outwards(f, fs):
            refusals.outer(f)["segments"][0]["ccw"] = True

        def on_an_edge(f, fs):
            """Not halfway, and between any two places that a coarse check would try."""
            frame, (a, b) = fs[0]["profiles"][0]["frame"], refusals.corners(fs[0])[:2]
            u, v = (p + 0.3951 * (q - p) for p, q in zip(a, b))
            axes = zip(frame["origin"], frame["x"], frame["y"])
            f["edges"] = [dict(type="through", point=[o + u * x + v * y for o, x, y in axes])]
            f["distance"] = -0.1 * v

        def moved(f, fs):
            circle = refusals.outer(f)["segments"][0]
            circle["center"] = [circle["radius"], 0]

        def elsewhere(f, fs):
            """The corner of the plate has more room than the foot of the boss."""
            frame, (u, v) = fs[0]["profiles"][0]["frame"], refusals.corners(fs[0])[2]
            axes = zip(frame["origin"], frame["x"], frame["y"], frame["z"])
            h = fs[0]["from"] / 2
            point = [o + u * x + v * y + h * z for o, x, y, z in axes]
            f["edges"], f["radius"] = [dict(type="through", point=point)], 1.01 * fs[1]["to"]

        def by_hand(name, *features):
            fs = [dict(f, type="extrude", name="a") if "from" in f else f for f in features]
            history = dict(format="lupabench.history/2", id=name, features=fs)
            return name, name, dict(history=history)

        def ring(*points):
            pairs = zip(points, points[1:] + points[:1])
            return [dict(type="line", start=[*a], end=[*b]) for a, b in pairs]

        def extrusion(operation, low, high, segments):
            axes = zip(("origin", "x", "y", "z"), ([0, 0, 0], *precision.AXES))
            placed = dict(frame=dict(axes))
            placed["profile"] = dict(outer=dict(segments=segments), holes=[])
            return {"operation": operation, "from": low, "to": high, "profiles": [placed]}

        def rectangle(w, d):
            return ring((0, 0), (w, 0), (w, d), (0, d))

        def circle(r):
            return [dict(type="circle", center=[0, 0], radius=r, ccw=True)]

        # A corner just inside an arc, where a coarse polygon would cut it off.
        t = 100.5 * math.pi / 200
        near = [
            (r * math.cos(a), r * math.sin(a))
            for r, a in ((9.99, t + 0.001), (9.9998, t), (9.99, t - 0.001))
        ]
        arc = dict(type="arc", start=[10, 0], end=[-10, 0], center=[0, 0], radius=10)
        outline = [arc | dict(ccw=True), *ring((-10, 0), *near, (10, 0))[:-1]]
        yield by_hand("under-an-arc", extrusion("new", 0, 10, outline))
        # Two sides in one line are one edge.
        split = ring((0, 0), (5, 0), (10, 0), (10, 10), (0, 10))
        middle = [dict(type="through", point=[5, 0, 10])]
        chamfer = dict(type="chamfer", name="b", distance=0.5, edges=middle)
        yield by_hand("split-side", extrusion("new", 0, 10, split), chamfer)
        # Thin beside its length, and still there.
        for length, rest in ((1e6, 5e-4), (1e5, 5e-5)):
            both = [rectangle(length, 10), 10], [rectangle(length, 10), 10 - rest]
            slabs = [extrusion(op, 0, h, o) for op, (o, h) in zip(("new", "cut"), both)]
            yield by_hand(f"thin-rest-{length:g}", *slabs)
            discs = extrusion("new", 0, 10, circle(length))
            other = extrusion("intersect", 10 - rest, 20, circle(length))
            yield by_hand(f"thin-overlap-{length:g}", discs, other)
        yield by_hand("thin-strip", extrusion("new", 0, 10, rectangle(1e7, 5e-6)))
        yield from changed("bulging", "block", outwards)
        for family in ("outside", "beside", "corner"):
            yield from changed(family, "bevel", on_an_edge)
        yield from changed("swallowed", "drilled", moved)
        yield from changed("overfilleted", "root", elsewhere)

    def test_a_request_that_can_be_built_is_not_called_impossible(self):
        for name, _, doc in self.possible_after_all():
            with self.subTest(name):
                self.assertIsNone(impossible(doc["history"]))

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def test_open_cascade_refuses_all_and_builds_every_twin(self):
        rows, _ = self.run_on([made(*pair) for pair in PAIRS], OCCT)
        self.assertEqual(len(rows), len(PAIRS))
        for row in rows:
            self.assertIn(row["verdict"], ("match", "match-loose"), row)
        answers = report.refusals(rows)
        # It checks a size itself, and cannot know whether a fillet fits.
        self.assertEqual(set(answers["N3"]), {"refused-by-kernel"})
        self.assertEqual(set(answers["N7"]), {"refused-by-kernel"})
        self.assertIn("refused-by-adapter", answers["N2"])
        # No kernel has selectors like ours. The adapter works them out.
        self.assertEqual(set(answers["N5"]), {"refused-by-adapter"})

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def test_open_cascade_builds_what_is_possible_after_all(self):
        for name, key, doc in self.possible_after_all():
            request = dict(protocol="lupabench/1", op="replay", id=key)
            request |= dict(history=doc["history"], options=dict(deflection=1, mesh=False))
            done = subprocess.run(
                [OCCT], input=json.dumps(request), capture_output=True, text=True
            )
            reply = json.loads(done.stdout)
            with self.subTest(name):
                self.assertEqual(reply["status"], "ok", reply)
                self.assertTrue(reply["body"]["valid"])
                self.assertGreater(reply["body"]["volume"], 0)


if __name__ == "__main__":
    unittest.main()
