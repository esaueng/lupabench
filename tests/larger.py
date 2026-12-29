"""The pool of larger parts and the report on how time and memory grow."""

import copy
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import growth
import larger
from intelligence import holdout
from suites import encode, write_suite

CLI = Path(sys.argv[1]).resolve()
TOY = Path(sys.argv[2]).resolve()
OCCT = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else None
sys.argv = sys.argv[:1]


def dot(a, b):
    return sum(p * q for p, q in zip(a, b))


class Tool:
    """A cylinder or a block of a history, and how far a point is inside of it, in mm. This reads
    the history alone, and knows nothing of the generator."""

    def __init__(self, step, placed):
        frame, segments = placed["frame"], placed["profile"]["outer"]["segments"]
        assert not placed["profile"]["holes"]
        self.origin, self.axes = frame["origin"], [frame[k] for k in "xyz"]
        self.low, self.high = step["from"], step["to"]
        self.radius = segments[0]["radius"] if segments[0]["type"] == "circle" else None
        if self.radius:
            assert segments[0]["center"] == [0, 0] and len(segments) == 1
        else:
            self.half = [max(abs(s["start"][k]) for s in segments) for k in (0, 1)]

    def local(self, point):
        away = [p - o for p, o in zip(point, self.origin)]
        return [dot(away, axis) for axis in self.axes]

    def depth(self, point):
        u, v, w = self.local(point)
        side = self.radius - math.hypot(u, v) if self.radius else min(self.half[0] - abs(u), self.half[1] - abs(v))
        return min(side, w - self.low, self.high - w)


def tools(history):
    """The first body, and one list of tools for each cut."""
    (first, *cuts) = [[Tool(s, p) for p in s["profiles"]] for s in history["features"]]
    assert [s["operation"] for s in history["features"]] == ["new"] + ["cut"] * len(cuts)
    (blank,) = first
    return blank, [t for cut in cuts for t in cut]


def depth(blank, cuts, point):
    """How far inside the part a point is, or how far outside if it is negative."""
    return min([blank.depth(point), *(-t.depth(point) for t in cuts)])


def simpson(f, a, b, n=2000):
    h = (b - a) / n
    return h / 3 * (f(a) + f(b) + sum((4 if i % 2 else 2) * f(a + i * h) for i in range(1, n)))


class Pool(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.docs = {key: json.loads(data) for key, data in larger.records(1, 1)}

    def series(self):
        found = {}
        for key, doc in self.docs.items():
            about = doc["parameters"]
            found.setdefault((about["group"], about["way"]), {})[about["holes"]] = doc
        return found

    def test_the_elliptic_integrals_end(self):
        """For some ratios the last digit of the two means never settles."""
        roots = 0

        def root(value):
            nonlocal roots
            roots += 1
            self.assertLess(roots, 20, "it does not end")
            return math.sqrt(value)

        found = {}
        with patch.object(larger, "math", SimpleNamespace(pi=math.pi, sqrt=root)):
            for i in range(1, 2000):
                roots, k = 0, i / 2000
                found[k] = larger.elliptic(k)
        for k in (0.05, 0.3, 0.6, 0.8):
            (whole, part), (other, rest) = found[k], larger.elliptic(math.sqrt(1 - k * k))
            # The relation of Legendre.
            self.assertAlmostEqual(part * other + rest * whole - whole * other, math.pi / 2, delta=1e-14)

    def test_it_has_every_number_of_holes(self):
        for (group, way), parts in self.series().items():
            most = parts[max(parts)]["parameters"]
            plate, round_sized = most["family"] == "drilled", most["variant"] == 1
            wanted = [10, 100, 400, 1000] if plate else [1, 3, 5, 10, 20, 30]
            if not round_sized:
                wanted = [n for n in wanted if n <= (100 if plate else 10)]
            self.assertEqual(sorted(parts), wanted, group)
            for holes, doc in parts.items():
                steps = doc["history"]["features"][1:]
                self.assertEqual([len(s["profiles"]) for s in steps], [holes] if way == "once" else [1] * holes)
                self.assertEqual(doc["history"]["format"], "lupabench.history/1")
        # The growth report needs these, so they are no held-out ones.
        kept = {d["parameters"]["pattern"] for k, d in self.docs.items() if not holdout(k) and d["parameters"]["scale"] == 1}
        self.assertEqual(kept, {"square", "staggered", "row", "seam", "cross", "spiral"})

    def test_a_series_stays_on_one_side_of_the_split(self):
        for key, doc in self.docs.items():
            self.assertEqual(holdout(key), holdout(doc["parameters"]["group"]))

    def test_both_ways_of_cutting_have_one_answer(self):
        series, seen = self.series(), 0
        for (group, way), parts in series.items():
            if way == "once":
                for holes, doc in parts.items():
                    other = series[group, "each"][holes]
                    self.assertEqual(doc["expected"], other["expected"])
                    self.assertEqual(doc["expected_face_kinds"], other["expected_face_kinds"])
                    profiles = [p for s in other["history"]["features"][1:] for p in s["profiles"]]
                    self.assertEqual(doc["history"]["features"][1]["profiles"], profiles)
                    seen += 1
        self.assertEqual(seen, 20)

    def test_a_cross_hole_against_numerical_integration(self):
        # A shaft of 10 mm in radius, with a hole of 2 mm in radius.
        self.assertAlmostEqual(larger.cross_hole(10, 2)[0], 250.064412, 6)
        for shaft, hole in ((10, 2), (10, 5), (10, 0.5), (3, 2.9)):
            # Over the angle around the hole, in which nothing has a corner.
            wide = [lambda t: math.sqrt(shaft**2 - (hole * math.sin(t)) ** 2)]
            root = wide[0]
            volume = simpson(lambda t: 4 * (hole * math.cos(t)) ** 2 * root(t), -math.pi / 2, math.pi / 2)
            side = simpson(lambda t: 4 * shaft * (hole * math.cos(t)) ** 2 / root(t), -math.pi / 2, math.pi / 2)
            wall = simpson(lambda t: 4 * hole * root(t), -math.pi / 2, math.pi / 2)
            for found, wanted in zip(larger.cross_hole(shaft, hole), (volume, side, wall)):
                self.assertAlmostEqual(found / wanted, 1, 12)

    def test_the_numbers_follow_from_the_history(self):
        for key, doc in self.docs.items():
            blank, cuts = tools(doc["history"])
            expected, about = doc["expected"], doc["parameters"]
            height = blank.high - blank.low
            if about["family"] == "drilled":
                a, b = (2 * x for x in blank.half)
                discs = [math.pi * t.radius**2 for t in cuts]
                volume = (a * b - sum(discs)) * height
                area = 2 * (a * b - sum(discs)) + 2 * (a + b) * height
                area += sum(2 * math.pi * t.radius * height for t in cuts)
            else:
                R = blank.radius
                volume, area = math.pi * R**2 * height, 2 * math.pi * R * (R + height)
                for t in cuts:
                    lost, side, wall = larger.cross_hole(R, t.radius)
                    volume, area = volume - lost, area - side + wall
            self.assertAlmostEqual(expected["volume"] / volume, 1, 12, key)
            self.assertAlmostEqual(expected["area"] / area, 1, 12, key)
            self.assertEqual(doc["expected_face_kinds"]["cylinder"], len(cuts) + (about["family"] == "crossed"))

    def test_holes_go_through_and_never_touch(self):
        for key, doc in self.docs.items():
            blank, cuts = tools(doc["history"])
            for t in cuts:
                u, v, w = blank.local(t.origin)
                turned = [dot(t.axes[2], axis) for axis in blank.axes]
                if doc["parameters"]["family"] == "drilled":
                    self.assertEqual([round(abs(x), 12) for x in turned], [0, 0, 1], key)
                    self.assertTrue(t.low < blank.low and t.high > blank.high)
                    self.assertGreater(min(blank.half[0] - abs(u), blank.half[1] - abs(v)), 1.1 * t.radius)
                else:
                    # Straight through the middle of the shaft.
                    self.assertAlmostEqual(turned[2], 0, 12)
                    self.assertLess(math.hypot(u, v), 1e-9 * blank.radius)
                    self.assertTrue(t.low < -blank.radius and t.high > blank.radius)
                    self.assertGreater(min(w - blank.low, blank.high - w), 1.1 * t.radius)
            if doc["parameters"]["family"] == "drilled":
                spots = sorted(tuple(blank.local(t.origin)[:2]) for t in cuts)
                near = min(math.dist(a, b) for i, a in enumerate(spots) for b in spots[i + 1 : i + 90])
            else:
                spots = sorted(blank.local(t.origin)[2] for t in cuts)
                near = min((b - a for a, b in zip(spots, spots[1:])), default=math.inf)
            self.assertGreater(near, 2.05 * cuts[0].radius, key)

    def test_the_test_points_show_every_wrong_hole(self):
        """Each hole in turn is left out, moved or resized, and one of its points has to notice."""
        for key, doc in self.docs.items():
            if doc["parameters"]["holes"] > 100:
                # The same holes once more. They are only checked against the part.
                continue
            blank, cuts = tools(doc["history"])
            points, clear = doc["expected"]["witnesses"], doc["expected"]["clearance"]
            near = {}
            for point, solid in points:
                deep = depth(blank, cuts, point)
                self.assertEqual(deep > 0, solid, key)
                self.assertGreater(abs(deep), 0.999 * clear, key)
                for i, t in enumerate(cuts):
                    # An empty point belongs to the hole that it is in.
                    if t.depth(point) > (-t.radius if solid else 0):
                        near.setdefault(i, []).append((point, solid))
            for i, t in enumerate(cuts):
                around, (x, y, z), r = near[i], t.axes, t.radius
                origin, ends = t.origin, (t.low, t.high)

                def noticed():
                    return any((t.depth(p) > 0) == solid for p, solid in around)

                self.assertFalse(noticed())
                # By 5% of the width, straight and at an angle.
                turns = [(math.cos(k * math.pi / 4), math.sin(k * math.pi / 4)) for k in range(8)]
                for way in ([c * p + d * q for p, q in zip(x, y)] for c, d in turns):
                    t.origin = [o + 0.1 * r * c for o, c in zip(origin, way)]
                    self.assertTrue(noticed(), f"{key}: hole {i} moved")
                t.origin = origin
                for t.radius in (1e-9 * r, 0.9 * r, 1.1 * r):
                    self.assertTrue(noticed(), f"{key}: hole {i} resized")
                t.radius = r
                # Blind from either side.
                room = blank.radius or (blank.high - blank.low) / 2
                middle = 0 if blank.radius else (blank.high + blank.low) / 2
                for t.low, t.high in ((middle - 0.85 * room, ends[1]), (ends[0], middle + 0.85 * room)):
                    self.assertTrue(noticed(), f"{key}: hole {i} stops short")
                t.low, t.high = ends

    def test_the_points_of_the_largest_parts(self):
        for key, doc in self.docs.items():
            if doc["parameters"]["holes"] > 100 and doc["parameters"]["way"] == "each":
                blank, cuts = tools(doc["history"])
                centres = [blank.local(t.origin)[:2] for t in cuts]
                points = doc["expected"]["witnesses"]
                self.assertEqual(len(points), 4 + 10 * len(cuts))
                # The first four are at the corners. Ten follow for each hole.
                for i, t in enumerate(cuts):
                    for point, solid in points[4 + 10 * i : 14 + 10 * i]:
                        spot = blank.local(point)[:2]
                        deep = math.dist(spot, centres[i]) - t.radius
                        self.assertEqual(deep > 0, solid)
                        self.assertGreater(abs(deep), 0.999 * doc["expected"]["clearance"])

    def test_the_pool_is_the_pinned_one(self):
        with tempfile.TemporaryDirectory(dir=CLI.parent) as temp:
            command = [sys.executable, "-B", ROOT / "tools/larger.py", "--output", Path(temp) / "larger"]
            subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
            pins = ROOT / "baselines/generated-v1.sha256"
            wanted = [line for line in pins.read_text().splitlines() if line.endswith("  larger/manifest.json")]
            done = subprocess.run(["sha256sum", "--check"], input="\n".join(wanted), cwd=temp, text=True, capture_output=True)
            self.assertEqual(done.stdout, "larger/manifest.json: OK\n")

    @unittest.skipUnless(OCCT, "needs a kernel with booleans")
    def test_a_kernel_with_one_wrong_hole_is_caught(self):
        def left_out(steps, cut):
            steps.remove(cut)

        def moved(steps, cut):
            frame = cut["profiles"][0]["frame"]
            r = cut["profiles"][0]["profile"]["outer"]["segments"][0]["radius"]
            frame["origin"] = [o + 0.1 * r * c for o, c in zip(frame["origin"], frame["y"])]

        def resized(steps, cut):
            cut["profiles"][0]["profile"]["outer"]["segments"][0]["radius"] *= 0.95

        def blind(steps, cut):
            cut["to"] -= 0.2 * (cut["to"] - cut["from"])

        records, wrong = [], {}
        for family, holes in (("drilled", 100), ("crossed", 10)):
            key, right = next(
                (k, d) for k, d in self.docs.items()
                if (d["parameters"]["family"], d["parameters"]["holes"], d["parameters"]["variant"]) == (family, holes, 1)
                and d["parameters"]["way"] == "each"
            )
            for change in (None, left_out, moved, resized, blind):
                doc = copy.deepcopy(right)
                steps = doc["history"]["features"]
                if change:
                    change(steps, steps[holes // 2])
                name = change.__name__.replace("_", "-") if change else "right"
                new = next(k for salt in range(99) if not holdout(k := f"{family}-{name}-{salt}"))
                doc["history"]["id"] = new
                records.append((new, encode(doc)))
                wrong[new] = change is not None
        with tempfile.TemporaryDirectory(dir=CLI.parent) as temp:
            suite, out = Path(temp) / "suite", Path(temp) / "run"
            write_suite(suite, "precision", "fixture", "Apache-2.0", records)
            subprocess.run([CLI, "run", "--suite", suite, "--adapter", OCCT, "--output", out], check=True, capture_output=True)
            for row in json.loads((out / "ledger.json").read_bytes())["rows"]:
                with self.subTest(row["id"]):
                    self.assertEqual(row["grade"], "wrong" if wrong[row["id"]] else "right", row)


# Answers with the design's own numbers and no mesh. It takes time and memory for each hole.
ADAPTER = """#!{python}
import json, sys, time
asked = json.load(sys.stdin)
assert asked["options"] == dict(deflection=0.05, mesh=True), asked["options"]
holes = sum(len(s["profiles"]) for s in asked["history"]["features"][1:])
if holes == 1000 and len(asked["history"]["features"]) == 2:
    sys.exit(3)
kept = bytearray(b"x") * (holes << 16)
end = time.process_time() + holes / 4000
while time.process_time() < end:
    pass
print(json.dumps(dict(status="ok", body=dict(volume=1))))
"""


class Growth(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.adapter = self.root / "adapter"
        self.adapter.write_text(ADAPTER.format(python=sys.executable))
        self.adapter.chmod(0o700)

    @staticmethod
    def part(holes, way="each", pattern="square", verdict="match", grade="right", scale=1, volume=1.0, faces=9):
        family = "drilled" if pattern == "square" else "crossed"
        about = dict(group=f"{pattern}-{scale}", family=family, pattern=pattern, way=way, holes=holes, scale=scale)
        cuts = [dict(profiles=[0])] * holes if way == "each" else [dict(profiles=[0] * holes)]
        row = dict(id=f"{pattern}-{scale}-{way}-{holes}", verdict=verdict, ms=holes)
        if verdict.startswith("m"):
            row |= dict(grade=grade, comparison=dict(deflection=0.05), result=dict(volume=volume, fev=[faces, 1, 1]))
        return about, dict(features=[{}, *cuts]), row

    def test_it_shows_how_time_and_memory_grow(self):
        parts = [self.part(n, way) for n in (10, 100, 400) for way in ("each", "once")]
        parts += [self.part(3, pattern="row", grade="close"), self.part(30, pattern="row", verdict="mismatch", grade="wrong")]
        parts += [self.part(20, pattern="seam", verdict="refused"), self.part(100, scale=1.7)]
        # A part without a volume cannot be timed as a success.
        parts += [self.part(30, pattern="seam", verdict="mismatch", grade="wrong", volume=None)]
        report = dict(pairs=growth.pairs(parts), lines=growth.grow(self.adapter, parts, 60))
        lines = {(x["pattern"], x["way"]): x["points"] for x in report["lines"]}
        self.assertEqual(sorted(lines), [("row", "each"), ("seam", "each"), ("square", "each"), ("square", "once")])
        small, middle, large = lines["square", "each"]
        self.assertEqual([p["holes"] for p in (small, middle, large)], [10, 100, 400])
        self.assertGreater(large["wall"], 0.1)
        # 64 KiB for each hole, beside what Python itself needs.
        self.assertAlmostEqual((large["memory"] - middle["memory"]) / 1024, 300 / 16, delta=2)
        text = growth.markdown(report)
        self.assertIn("| Holes in a plate | square, one at a time | square, in one step |", text)
        self.assertIn("| Holes across a shaft | row | seam |", text)
        self.assertRegex(text, r"\n\| 3 \| [\d.]+ m?s, \d+ MiB, close \| – \|\n")
        self.assertRegex(text, r"\n\| 20 \| – \| refused \|\n\| 30 \| .* MiB, \*\*wrong\*\* \| mismatch \|\n")
        self.assertRegex(text, r"\| The last step \| 4\.0× holes: \d+\.\d× time, \d\.\d× memory \|")
        self.assertIn("Cut one at a time or in one step, 3 of 3 plates came out the same.\n", text)

    def test_a_slow_kernel_gets_a_table_in_time(self):
        """The first run says how long each part takes. The quick ones are measured, as far as they fit."""
        parts = [self.part(n, way) for n in (400, 100, 10) for way in ("each", "once")]
        with patch.object(growth, "measure", lambda *_: dict(wall=1.0, memory=2048)):
            lines = growth.grow(self.adapter, parts, 0.35)
        for line in lines:
            self.assertEqual([(p["holes"], "wall" in p) for p in line["points"]], [(10, True), (100, True), (400, False)])
        text = growth.markdown(dict(pairs=growth.pairs(parts), lines=lines))
        self.assertIn("\n| 400 | 400 ms in the run | 400 ms in the run |\n", text)
        self.assertIn("| The last step | 10.0× holes: 1.0× time, 1.0× memory |", text)
        # Time that was used is gone.
        with patch.object(growth, "measure") as measure:
            measure.side_effect = lambda *_: time.sleep(0.2) or {}
            growth.grow(self.adapter, [self.part(300), self.part(200)], 0.35)
            self.assertEqual(measure.call_count, 1)

    def test_a_part_that_is_slower_now_is_stopped_in_time(self):
        """It took 5 ms in the run and takes a minute now."""
        self.adapter.write_text(f"#!/bin/sh\necho >> {self.root}/started\nexec sleep 60\n")
        parts = [self.part(5, pattern="row"), self.part(6, pattern="row")]
        start = time.monotonic()
        lines = growth.grow(self.adapter, parts, 1)
        self.assertLess(time.monotonic() - start, 10)
        self.assertEqual((self.root / "started").read_text(), "\n")
        text = growth.markdown(dict(pairs=growth.pairs(parts), lines=lines))
        self.assertIn("\n| 5 | 5 ms in the run |\n| 6 | 6 ms in the run |\n", text)
        # The rounds that were done in time count.
        done = dict(wall=0.1, memory=2048)
        with patch.object(growth, "usage", side_effect=[done, growth.Slow("late")]):
            [line] = growth.grow(self.adapter, parts[:1], 1)
        self.assertEqual({key: line["points"][0][key] for key in done}, done)

    def test_a_build_that_fails_now_stops_the_report(self):
        with self.assertRaisesRegex(ValueError, "failed on a case"):
            growth.grow(self.adapter, [self.part(1000, "once")], 60)

    def test_a_plate_has_to_be_the_same_both_ways(self):
        for name, other, why in (
            ("the same", {}, None),
            ("as good as the same", dict(volume=1 + 1e-9), None),
            # Two wrong answers can still be one part.
            ("volume", dict(volume=1.0005), "volumes differ by 5.0e-04"),
            ("faces", dict(faces=8), "another number of faces"),
            ("refused", dict(verdict="refused"), "match and refused"),
            ("no volume", dict(volume=None), "only one has a volume"),
        ):
            with self.subTest(name):
                found = growth.pairs([self.part(10), self.part(10, "once", **other), self.part(5, pattern="row")])
                self.assertEqual((found["plates"], [x["why"] for x in found["differ"]]), (1, [why] if why else []))
                self.assertEqual((found["same"], found["neither"]), (0 if why else 1, 0))
        # Two refusals are no two equal parts, and neither are a refusal and a crash.
        for verdicts in (("refused", "refused"), ("refused", "crash")):
            both = [self.part(10, way, verdict=verdict) for way, verdict in zip(("each", "once"), verdicts)]
            found = growth.pairs([*both, self.part(20), self.part(20, "once")])
            self.assertEqual(found, dict(plates=2, same=1, neither=1, differ=[]))
            text = growth.markdown(dict(pairs=found, lines=[]))
            self.assertIn("1 of 2 plates came out the same. The kernel built 1 in neither way.", text)

    def test_the_command(self):
        """With a real ledger, of the toy kernel. It has no booleans, so it refuses every part."""
        suite, out = self.root / "suite", self.root / "run"
        subprocess.run([sys.executable, "-B", ROOT / "tools/larger.py", "--output", suite], check=True, stdout=subprocess.DEVNULL)
        subprocess.run([CLI, "run", "--suite", suite, "--adapter", TOY, "--output", out], check=True, capture_output=True)
        command = [sys.executable, "-B", ROOT / "tools/growth.py", "--suite", suite, "--ledger", out / "ledger.json"]
        command += ["--output", self.root / "growth.json", "--adapter"]
        done = subprocess.run([*command, TOY], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn("| 1,000 |", done.stdout)
        report = json.loads((self.root / "growth.json").read_bytes())
        self.assertEqual((len(report["lines"]), report["pairs"]), (8, dict(plates=18, same=0, neither=18, differ=[])))
        # Another build says nothing about this run.
        done = subprocess.run([*command, self.adapter], capture_output=True, text=True)
        self.assertIn("is not the build of", done.stderr)
        self.assertEqual(done.returncode, 1)


if __name__ == "__main__":
    unittest.main()
