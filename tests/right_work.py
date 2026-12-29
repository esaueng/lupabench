"""Tests of the right work and the work close to a limit. Only the last ones need a
kernel."""

import collections
import copy
import itertools
import json
import math
from pathlib import Path
import random
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import intelligence
import mistakes
import right_work
import suites

CLI = Path(sys.argv[1]).resolve()
TOY = Path(sys.argv[2]).resolve()
OCCT = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else None
sys.argv = sys.argv[:1]

SQUARES = ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3))


def cube():
    """From the origin to (10, 10, 10)."""
    corners = itertools.product((0.0, 10.0), repeat=3)
    order = [i for a, b, c, d in SQUARES for i in (a, b, c, a, c, d)]
    return dict(
        volume=1000.0,
        area=600.0,
        bbox=dict(min=[0.0] * 3, max=[10.0] * 3),
        mesh=dict(positions=[x for p in corners for x in p], indices=order),
    )


def faces(mesh):
    points, corners = mistakes.triangles(mesh)
    return [[points[i] for i in corner] for corner in corners]


def volume(mesh):
    dot, cross = mistakes.dot, mistakes.cross
    return sum(dot(a, cross(b, c)) / 6 for a, b, c in faces(mesh))


def away(p, mesh):
    return min(mistakes.distance(p, *face) for face in faces(mesh))


def blocks(count=400):
    """Plain blocks. The toy adapter builds nothing else."""
    found = suites.generated("precision", count, 1, "block")
    return [json.loads(data) for key, data in found if not intelligence.holdout(key)]


class Changing(unittest.TestCase):
    def closed(self, mesh):
        """Every edge is used once each way, by triangles with an area."""
        solid = [f for f in faces(mesh) if len(set(f)) == 3]
        uses = collections.Counter((f[i - 1], f[i]) for f in solid for i in range(3))
        self.assertTrue(all(uses[a, b] == uses[b, a] == 1 for a, b in uses))

    def test_other_triangles_are_the_same_surface(self):
        mesh = cube()["mesh"]
        right_work.other_triangles(mesh, random.Random(1))
        self.closed(mesh)
        self.assertAlmostEqual(volume(mesh), 1000)
        self.assertEqual(len(mesh["indices"]), len(set(mesh["indices"])))
        self.assertGreater(len(mesh["indices"]) // 3, 48)
        signs = {math.copysign(1, x) for x in mesh["positions"] if x == 0}
        self.assertEqual(signs, {1, -1})

    def test_a_flat_triangle_is_cut_beside_its_corner(self):
        # Two triangles meet along a side. A third one without area has that side too, and a corner halfway along it.
        a, b, half, left, right = (0.0, 0.0, 0.0), (8.0, 0.0, 0.0), (4.0, 0.0, 0.0), (0.0, 8.0, 0.0), (0.0, 0.0, 8.0)
        corners = ((a, b, left), (b, a, half), (half, a, right), (b, half, right), (a, left, right), (left, b, right))
        mesh = dict(positions=[x for corner in corners for p in corner for x in p], indices=list(range(18)))
        right_work.other_triangles(mesh, random.Random(1))
        sides = collections.Counter()
        for face in faces(mesh):
            if len(set(face)) == 3:
                sides.update(zip(face, face[1:] + face[:1]))
        self.assertEqual(set(sides.values()), {1})
        self.assertEqual({side[::-1] for side in sides}, set(sides))

    def test_a_bent_mesh_stays_within_the_deflection(self):
        reached = {}
        for seed in range(12):
            body = cube()
            right_work.other_triangles(body["mesh"], random.Random(seed))
            before = mistakes.triangles(body["mesh"])[0]
            right_work.bend(body, 0.1, random.Random(seed))
            self.closed(body["mesh"])
            after = mistakes.triangles(body["mesh"])[0]
            off = max(map(math.dist, before, after))
            self.assertLessEqual(off, 0.1 + 1e-12)
            self.assertGreater(off, 0.05)
            reached[round(volume(body["mesh"]) - 1000)] = off
        # Larger, smaller and waves.
        self.assertGreater(max(reached), 20)
        self.assertLess(min(reached), -20)
        self.assertIn(0, reached)

    def test_the_digits_of_a_graphics_card(self):
        mesh = cube()["mesh"]
        mesh["positions"] = [x + 0.1 for x in mesh["positions"]]
        right_work.single_precision(mesh)
        self.closed(mesh)
        (low, high) = sorted(set(mesh["positions"]))
        for got, wanted in ((low, 0.1), (high, 10.1)):
            self.assertNotEqual(got, wanted)
            self.assertAlmostEqual(got / wanted, 1, delta=2**-24)

    def test_every_copy_of_a_corner_is_off_by_itself(self):
        body = cube()
        right_work.last_digits(body, random.Random(1))
        room = 1e-9 * math.dist((0, 0, 0), (10, 10, 10))
        points, _ = mistakes.triangles(body["mesh"])
        self.assertEqual(len(set(points)), 36)
        for p in points:
            nearest = [10 * round(x / 10) for x in p]
            self.assertLess(max(abs(x - y) for x, y in zip(p, nearest)), room / 2)
        for got, wanted in ((body["volume"], 1000), (body["area"], 600)):
            self.assertNotEqual(got, wanted)
            self.assertAlmostEqual(got / wanted, 1, delta=1e-9)

    def test_a_dent_has_the_depth_and_the_size_asked_for(self):
        mesh = cube()["mesh"]
        old = copy.deepcopy(mesh)
        self.assertTrue(right_work.dent(mesh, 0.04, [], 0.1))
        self.closed(mesh)
        lost = right_work.DENTED * 600 * 0.04
        self.assertAlmostEqual(volume(mesh), 1000 - lost)
        depths = [away(p, old) for p in mistakes.triangles(mesh)[0]]
        self.assertAlmostEqual(max(depths), 0.04)
        # The walls of a deeper one would make the area wrong as well.
        self.assertFalse(right_work.dent(cube()["mesh"], 0.5, [], 0.1))

    def test_a_dent_leaves_test_points_and_thin_walls_alone(self):
        # Under the middle of every triangle.
        keep = [
            [0.98 * sum(x) / 3 + 0.02 * 5 for x in zip(*face)] for face in faces(cube()["mesh"])
        ]
        mesh = cube()["mesh"]
        self.assertFalse(right_work.dent(mesh, 0.04, keep, 0.1))
        self.assertEqual(mesh, cube()["mesh"])
        self.assertTrue(right_work.dent(mesh, 0.04, keep[1:], 0.1))
        # A plate that is less than twice as thick as the dent is deep.
        thin = cube()["mesh"]
        thin["positions"][2::3] = [x / 130 for x in thin["positions"][2::3]]
        self.assertFalse(right_work.dent(thin, 0.04, [], 0.01))

    def test_a_spike_stops_at_the_distance_asked_for(self):
        # The last one is over the line between two triangles.
        for point in ((4, 5, 9.6), (4, 5, 0.4), (5, 5, 9.6)):
            body = cube()
            self.assertTrue(right_work.spike(body, [[point, True]], 0.101, 0.1))
            self.closed(body["mesh"])
            self.assertAlmostEqual(away(point, body["mesh"]), 0.101)
            self.assertAlmostEqual(volume(body["mesh"]) / 1000, 1, delta=2e-4)
            surface = sum(right_work.flat(face)[1] for face in faces(body["mesh"]))
            self.assertAlmostEqual(surface / 600, 1, delta=3e-4)
        # Outside the part a spike would stick out of its box. Next to another point
        # it would settle that one too.
        beside = [[(4, 5, 9.6), True], [(4, 5.05, 9.6), True]]
        for points in ([[(4, 5, 10.4), False]], beside):
            body = cube()
            self.assertFalse(right_work.spike(body, points, 0.101, 0.1))
            self.assertEqual(body, cube())


class Planning(unittest.TestCase):
    def test_a_turned_sketch_is_the_same_circle(self):
        docs = mistakes.cases("features", 800)
        seen = set()
        for doc in docs:
            before = doc["history"]["features"]
            after = right_work.turned(before, random.Random(1))
            if after is None:
                self.assertNotIn(doc["parameters"]["family"], ("ring", "groove", "rim"))
                continue
            seen.add(doc["parameters"]["family"])
            self.assertNotEqual(before, after)
            for old, new in zip(before, after):
                if old["type"] == "revolve":
                    self.assertAlmostEqual(new["to"] - new["from"], old["to"] - old["from"])
                for a, b in zip(old.get("profiles", ()), new.get("profiles", ())):
                    centres = []
                    for placed in (a, b):
                        frame = placed["frame"]
                        self.assertAlmostEqual(mistakes.dot(frame["x"], frame["y"]), 0)
                        out = mistakes.cross(frame["x"], frame["y"])
                        self.assertLess(math.dist(out, frame["z"]), 1e-12)
                        first = placed["profile"]["outer"]["segments"][0]
                        if first["type"] != "circle":
                            continue
                        u, v = first["center"]
                        rows = zip(frame["origin"], frame["x"], frame["y"])
                        centres.append([o + u * x + v * y for o, x, y in rows])
                    if centres:
                        scale = 1 + max(map(abs, centres[0]))
                        self.assertLess(math.dist(*centres), 1e-12 * scale)
        self.assertLessEqual({"ring", "groove", "rim"}, seen)
        self.assertNotIn("facets", seen)

    def test_a_limit_is_tried_from_both_sides(self):
        doc = blocks(20)[0]
        for kind, limit in right_work.LIMITS.items():
            sizes = [
                right_work.plan("synthetic", doc, kind, side)["size"] / limit.at
                for side in right_work.SIDES
            ]
            if kind == "test-point":
                sizes.reverse()
            self.assertLess(sizes[0], 1)
            self.assertGreater(sizes[1], 1)
            self.assertLess(sizes[1] - sizes[0], 0.021)
            self.assertNotEqual(limit.inside, limit.outside)

    def test_parts_that_cannot_show_it_are_not_used(self):
        doc = blocks(20)[0]
        plan = right_work.plan
        self.assertIsNone(plan("precision", doc, "moved-seams", ""))
        self.assertIsNone(plan("precision", doc, "finer-mesh", ""))
        self.assertIsNotNone(plan("precision", doc, "single-precision", ""))
        self.assertIsNotNone(plan("precision", doc, "box-loose", "inside"))
        # A thousand times its own size away from the origin.
        far = copy.deepcopy(doc)
        for end in far["expected"]["bbox"].values():
            end[0] += 1e6
        self.assertIsNone(plan("precision", far, "single-precision", ""))
        # Test points so close to a wall that the moved part would miss them.
        far["expected"]["clearance"] = 1e-6
        self.assertIsNone(plan("precision", far, "box-loose", "inside"))


class Counting(unittest.TestCase):
    EXPECTED = dict(volume=1000.0, area=600.0, bbox=cube()["bbox"])

    def tally(self, clean, *others, what="splines", parts=2):
        rows, entries = {}, {"none": [], what: []}
        for i, other in enumerate(others):
            for name, (grade, cause, factor, *area) in (("none", clean), (what, other)):
                key = f"{name}-{i}"
                entries[name].append((key, str(i), "block"))
                result = dict(self.EXPECTED, volume=1000 * factor)
                result["area"] *= area[0] if area else 1
                rows[key] = dict(verdict="match", grade=grade, cause=cause, result=result)
                if grade is None:
                    rows[key] = dict(verdict="refused", reason=cause)
        docs = {str(i): dict(expected=self.EXPECTED) for i in range(len(others))}
        return right_work.tally("precision", entries, rows, docs, parts)[what]

    def test_other_forms_have_to_be_right(self):
        right = ("right", None, 1)
        out = self.tally(right, right, right)
        self.assertEqual((out["judged"], out["as_expected"]), (2, 2))
        for grade in ("close", "wrong", "invalid"):
            out = self.tally(right, right, (grade, "surface: 1", 1))
            self.assertEqual((out["judged"], out["as_expected"]), (2, 1))
            self.assertEqual(out["otherwise"], {f"block: {grade}, surface: 1": 1})
            (found,) = right_work.failures(dict(precision=dict(splines=out)))
            self.assertIn("1 of 2 right. 1 x block", found)

    def test_what_the_kernel_gets_wrong_is_left_out_and_counted(self):
        right, refusal = ("right", None, 1), (None, "no split", 1)
        out = self.tally(right, refusal, right, right)
        self.assertEqual((out["judged"], out["as_expected"]), (2, 2))
        self.assertEqual(out["left_out"], {"no split": 1})
        with self.assertRaisesRegex(ValueError, "has only 1 parts"):
            self.tally(right, refusal, right)
        # A part that is not right itself proves nothing.
        for clean in (
            ("close", "volume: 2e-6", 1 + 2e-6),
            ("wrong", "volume: 2e-3", 1 + 2e-3),
            (None, "refused", 1),
        ):
            with self.assertRaisesRegex(ValueError, "has only 0 parts"):
                self.tally(clean, right, right)
            self.assertEqual(self.alone(*clean)["judged"], 0)

    def alone(self, grade, cause, factor, area=1):
        """The count for the part as the kernel returns it."""
        result = dict(self.EXPECTED, volume=1000 * factor, area=600 * area)
        row = dict(verdict="match", grade=grade, cause=cause, result=result)
        if grade is None:
            row = dict(verdict="refused", reason=cause)
        entries, docs = dict(none=[("a", "a", "block")]), dict(a=dict(expected=self.EXPECTED))
        return right_work.tally("precision", entries, dict(a=row), docs, 1)["none"]

    def test_no_mistake_of_the_judge_is_left_out(self):
        right, off = ("right", None, 1), 1 + 2e-6
        for odd in (
            ("wrong", "open-mesh: 3 defective edges", 1),
            # The number is a little off, but that is not the cause.
            ("wrong", "open-mesh: 3 defective edges", off),
            ("close", "area: 2e-6", off),
            # Or not enough for this grade, or too much.
            ("wrong", "volume: 2e-6", off),
            ("close", "volume: 2e-3", 1 + 2e-3),
            # Another number is, but the cause does not name it.
            ("wrong", "volume: 2e-6", off, 1 + 2e-3),
            # The mesh is wrong, whatever the number is.
            ("wrong", "self-inconsistent: mesh encloses -1e3, kernel reports 1e3", 1.002),
        ):
            # One more than needed.
            out = self.tally(right, right, right, odd)
            self.assertEqual((out["judged"], out["as_expected"]), (3, 2), odd)
            self.assertEqual(len(right_work.failures(dict(precision=dict(x=out)))), 1)
            # In the part itself.
            out = self.alone(*odd)
            self.assertEqual((out["judged"], out["as_expected"]), (1, 0), odd)
            # Nor behind a part that the kernel itself gets wrong.
            for clean in (("close", "volume: 2e-6", off), (None, "refused", 1)):
                out = self.tally(clean, odd, odd)
                self.assertEqual((out["judged"], out["as_expected"]), (2, 0), odd)

    def test_a_form_comes_with_the_numbers_of_the_design(self):
        # A kernel may measure its own splines badly. That is not what is tested.
        doc = blocks(1)[0]
        for kind in right_work.FORMS:
            work = right_work.plan("precision", doc, kind, "")
            if work is not None:
                self.assertEqual(work["numbers"]["volume"], doc["expected"]["volume"])
                body = dict(cube(), volume=1.0)
                right_work.change(body, work, 1e-3)
                self.assertAlmostEqual(body["volume"] / doc["expected"]["volume"], 1)
            # Beside a reference part they are compared with the kernel's own.
            self.assertNotIn("numbers", right_work.plan("synthetic", doc, kind, "") or {})

    def test_a_form_of_a_part_that_the_kernel_refuses(self):
        # Some parts it builds only in another form. There is nothing to compare them with.
        plan = right_work.plan("precision", blocks()[0], "split-faces", "")
        query = dict(id="x", history=dict(features=[]), options=dict(deflection=1e-3))
        asked = []

        def ask(query):
            asked.append(query["options"].get("form"))
            return dict(status="ok", body=cube()) if asked[-1] else dict(status="refused", reason="no")

        self.assertEqual(right_work.rewritten(query, plan, ask), dict(status="refused", reason="no"))
        self.assertEqual(asked, ["split-faces", None])

    def test_a_kernel_that_goes_wrong_with_its_seams_elsewhere(self):
        """Its own volumes say so, whatever the judge makes of it. The numbers of the design would hide it."""
        query = dict(protocol="lupabench/1", history=dict(features=["plain"]), options=dict(deflection=0.1))
        plan = dict(kind="moved-seams", seed="1", features=["turned"], numbers=dict(volume=1.0))
        for off, status in ((0, "ok"), (5e-7, "ok"), (2e-6, "refused")):

            def ask(query):
                turned = query["history"]["features"] == ["turned"]
                body = cube()
                body["volume"] *= 1 + off * turned
                if turned:
                    # Another mesh of the same cube.
                    right_work.other_triangles(body["mesh"], random.Random(1))
                return dict(status="ok", body=body)

            reply = right_work.rewritten(query, plan, ask)
            self.assertEqual(reply["status"], status, off)
        self.assertIn("another part", reply["reason"])

    def test_the_limit_in_question_has_to_decide(self):
        right = ("right", None, 1)
        volume = ("close", "volume: 1.010e-6", 1 + 1.01e-6)
        area = ("close", "area: 1.010e-6", 1)
        what = "volume-strict-outside"
        out = self.tally(right, *[volume] * 10, what=what, parts=20)
        self.assertEqual((out["judged"], out["as_expected"]), (10, 10))
        out = self.tally(right, *[volume] * 9, area, what=what, parts=20)
        self.assertEqual((out["judged"], out["as_expected"]), (10, 9))


class Judging(unittest.TestCase):
    """The whole way, from the case to the count."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def count(self, docs, adapter, kinds, name="precision", parts=10):
        options = SimpleNamespace(
            cli=CLI,
            adapter=adapter,
            output=Path(tempfile.mkdtemp(dir=self.root)),
            kinds=kinds,
            parts=parts,
            jobs=2,
        )
        with patch.object(right_work, "cases", return_value=docs):
            counts = right_work.run(name, options)
        self.output = options.output / name
        return counts, right_work.failures({name: counts})

    def test_plain_blocks_in_every_form_the_toy_adapter_has(self):
        kinds = ("other-triangles", "bent-mesh", "single-precision", "last-digits")
        limits = [k for k, v in right_work.LIMITS.items() if "precision" in v.sets]
        counts, found = self.count(blocks(), TOY, (*kinds, *limits))
        self.assertEqual(found, [])
        self.assertEqual(len(counts), 1 + len(kinds) + 2 * len(limits))
        self.assertTrue(all(e["judged"] >= 10 for e in counts.values()))
        # The plan rests on the same deflection as the judge.
        ledger = json.loads((self.output / "run/ledger.json").read_bytes())
        for row in ledger["rows"]:
            case = json.loads((self.output / f"suite/cases/{row['id']}.json").read_bytes())
            _, allowed = right_work.deflection(case["expected"])
            self.assertAlmostEqual(row["comparison"]["deflection"] / allowed, 1)

    def test_a_judge_with_another_limit_is_noticed(self):
        kinds = [k for k, v in right_work.LIMITS.items() if "precision" in v.sets]
        for factor in (0.97, 1.03):
            elsewhere = {
                k: v._replace(at=v.at * factor) for k, v in right_work.LIMITS.items()
            }
            with patch.object(right_work, "LIMITS", elsewhere):
                counts, found = self.count(blocks(), TOY, kinds)
            for kind in kinds:
                # One side fails in every part, and the other in none.
                sides = [counts[f"{kind}-{side}"] for side in right_work.SIDES]
                shares = sorted(e["as_expected"] / e["judged"] for e in sides)
                self.assertEqual(shares, [0, 1], (kind, factor))

    def test_a_form_that_changes_nothing_does_not_count(self):
        with patch.object(right_work, "is_round", return_value=True):
            with self.assertRaisesRegex(ValueError, "only 0 parts: {'nothing changed'"):
                self.count(blocks(), TOY, ["finer-mesh"])
        with self.assertRaisesRegex(ValueError, "only 0 parts can show moved-seams"):
            self.count(blocks(), TOY, ["moved-seams"])

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def test_a_kernel_can_write_a_part_in_other_ways(self):
        docs = mistakes.cases("features", 800)
        counts, found = self.count(docs, OCCT, ["split-faces", "splines", "moved-seams"])
        self.assertEqual(found, [])
        ledger = json.loads((self.output / "run/ledger.json").read_bytes())
        kinds = collections.defaultdict(collections.Counter)
        for row in ledger["rows"]:
            if "result" in row:
                kinds[row["id"].split("-0-")[0]].update(row["result"]["face_kinds"])
        self.assertEqual(set(kinds["splines"]), {"bspline"})
        self.assertNotIn("bspline", kinds["split-faces"])

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def test_the_surface_limit_beside_a_reference_part(self):
        docs = mistakes.cases("synthetic", 400)
        self.assertEqual(self.count(docs, OCCT, ["surface-strict"], "synthetic")[1], [])


if __name__ == "__main__":
    unittest.main()
