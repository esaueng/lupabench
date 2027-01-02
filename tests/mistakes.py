"""Tests of the planted mistakes. Only the last two need a kernel."""

from collections import Counter
import contextlib
import copy
import io
import itertools
import json
import math
from pathlib import Path
import resource
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import corners
import intelligence
import job_mistakes
import mistakes
import recipe
import steps
import suites

CLI = Path(sys.argv[1]).resolve()
TOY = Path(sys.argv[2]).resolve()
OCCT = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else None
sys.argv = sys.argv[:1]

CUBE = list(mistakes.itertools.product((0.0, 10.0), repeat=3))
SQUARES = ((0, 1, 3, 2), (4, 6, 7, 5), (0, 4, 5, 1), (2, 3, 7, 6), (0, 2, 6, 4), (1, 5, 7, 3))


def cube():
    order = [i for a, b, c, d in SQUARES for i in (a, b, c, a, c, d)]
    return dict(
        volume=1000.0,
        area=600.0,
        bbox=dict(min=[0.0] * 3, max=[10.0] * 3),
        faces=6,
        edges=12,
        vertices=8,
        face_kinds=dict(plane=6),
        mesh=dict(positions=[x for p in CUBE for x in p], indices=order),
    )


def volume(body):
    """What the mesh encloses. Negative when it is inside out."""
    points, corners = mistakes.triangles(body["mesh"])
    total = 0
    for corner in corners:
        a, b, c = (points[i] for i in corner)
        total += mistakes.dot(a, mistakes.cross(b, c)) / 6
    return total


def blocks():
    """Plain blocks. The toy adapter builds nothing else."""
    found = suites.generated("precision", 400, 1, "block")
    return [json.loads(data) for key, data in found if not intelligence.holdout(key)]


class Spoiling(unittest.TestCase):
    def test_the_distance_to_a_triangle(self):
        corners = ((0, 0, 0), (4, 0, 0), (0, 4, 0))
        for point, wanted in (
            ((1, 1, 3), 3),
            ((1, 1, -3), 3),
            ((2, -3, 4), 5),
            ((7, 0, 4), 5),
            ((4, 4, 0), math.sqrt(8)),
        ):
            self.assertAlmostEqual(mistakes.distance(point, *corners), wanted)
        # A triangle without area is a line.
        flat = ((0, 0, 0), (2, 0, 0), (4, 0, 0))
        self.assertAlmostEqual(mistakes.distance((1, 3, 4), *flat), 5)

    def test_material_is_told_from_a_void(self):
        body = cube()
        spots = [[0.5, 0.5, 0.5]]
        self.assertTrue(mistakes.add_piece(body, 0.001, spots, solid=False))
        points, corners = mistakes.triangles(body["mesh"])
        faces = [[points[i] for i in c] for c in corners]
        for point, wanted in (((2, 3, 4), 1), ((5, 5, 5.1), 0), ((12, 3, 4), 0)):
            self.assertAlmostEqual(mistakes.turns(point, faces), wanted)

    def test_a_piece_is_counted_in_every_number(self):
        for solid, spots in ((False, [[0.5, 0.5, 0.5]]), (True, [])):
            body = cube()
            self.assertTrue(mistakes.add_piece(body, 0.008, spots, solid))
            self.assertAlmostEqual(body["volume"], 1008 if solid else 992)
            self.assertAlmostEqual(body["volume"], volume(body))
            self.assertAlmostEqual(body["area"], 624)
            self.assertEqual((body["faces"], body["face_kinds"]["plane"]), (12, 12))
            self.assertAlmostEqual(body["bbox"]["max"][0], 15 if solid else 10)

    def test_a_void_needs_room_in_the_material(self):
        # Too near the wall, and outside.
        for spot in ([0.01, 0.5, 0.5], [1.5, 0.5, 0.5]):
            body = cube()
            self.assertFalse(mistakes.add_piece(body, 0.008, [spot], solid=False))
            self.assertEqual(body, cube())
        # A loose piece is never put in the material.
        body = cube()
        mistakes.add_piece(body, 0.008, [[0.5, 0.5, 0.5]], solid=True)
        self.assertGreater(body["bbox"]["max"][0], 10)

    def test_a_mirrored_part_is_not_inside_out(self):
        for axes in ([0], [2], [0, 2]):
            body = cube()
            mistakes.add_piece(body, 0.008, [[0.3, 0.4, 0.2]], solid=False)
            before = copy.deepcopy(body)
            mistakes.mirror(body, axes)
            self.assertAlmostEqual(volume(body), 992)
            self.assertNotEqual(body["mesh"], before.pop("mesh"))
            self.assertLessEqual(before.items(), body.items())

    def test_every_broken_mesh_is_broken(self):
        for how, left in (("gap", 11), ("turned", 12), ("face", 10)):
            for where in (0, 0.5, 0.99):
                body = cube()
                mistakes.break_mesh(body["mesh"], how, where)
                self.assertEqual(len(body["mesh"]["indices"]), 3 * left)
                edges = [
                    (c[i - 1], c[i])
                    for c in mistakes.triangles(body["mesh"])[1]
                    for i in range(3)
                ]
                open_edges = {(a, b) for a, b in edges if (b, a) not in edges}
                self.assertTrue(open_edges, (how, where))


class Answering(unittest.TestCase):
    """The adapter in between, around the toy adapter."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.doc, self.other = blocks()[:2]

    def replay(self, *plan, adapter=TOY):
        key = self.doc["history"]["id"]
        options = dict(deflection=0.1, mesh=True)
        query = dict(protocol="lupabench/1", op="replay", id=key, options=options)
        query["history"] = self.doc["history"]
        command = [TOY]
        if plan:
            plan = dict(plan[0], format="lupabench.history/1")
            (self.root / f"{key}.json").write_text(json.dumps(plan))
            command = [sys.executable, mistakes.__file__, "answer", self.root, adapter]
        done = subprocess.run(
            command, input=json.dumps(query).encode(), capture_output=True, check=True
        )
        return json.loads(done.stdout)

    def test_without_a_mistake_nothing_changes(self):
        right = self.replay()
        self.assertEqual(right["status"], "ok")
        self.assertEqual(self.replay({}), right)

    def test_another_history_is_replayed(self):
        right, wanted = self.replay(), self.other["expected"]["volume"]
        theirs = self.other["history"]["features"]
        wrong = self.replay(dict(features=[theirs]))
        self.assertAlmostEqual(wrong["body"]["volume"] / wanted, 1)
        # The first one is more than the adapter can do.
        self.assertEqual(self.replay(dict(features=[theirs * 2, theirs])), wrong)
        # A wrong shape, with the numbers of the right one.
        hidden = self.replay(dict(features=[theirs], hidden=True))
        self.assertEqual(hidden["body"].pop("mesh"), wrong["body"]["mesh"])
        right["body"].pop("mesh")
        self.assertEqual(hidden, right)

    def test_a_mistake_that_does_not_fit_is_refused(self):
        piece = dict(share=0.001, spots=[[2, 2, 2]], solid=False)
        reply = self.replay(dict(piece=piece))
        self.assertEqual(reply["status"], "refused")
        self.assertEqual(reply["reason"], "no room for the mistake")

    def test_only_a_spoiled_part_may_crash_the_kernel(self):
        theirs = self.other["history"]["features"]
        for how, forgiven in (("SEGV", True), ("ABRT", True), ("KILL", False), ("", False)):
            dying = self.root / f"dying{how}"
            dying.write_text(f"#!/bin/sh\n{f'kill -{how} $$' if how else 'exit 3'}\n")
            dying.chmod(0o755)
            with self.subTest(how):
                if forgiven:
                    reply = self.replay(dict(features=[theirs]), adapter=dying)
                    self.assertEqual(reply["reason"], "the kernel crashed on the spoiled part")
                else:
                    with self.assertRaises(subprocess.CalledProcessError):
                        self.replay(dict(features=[theirs]), adapter=dying)
                # Nothing is wrong with the drawing here.
                with self.assertRaises(subprocess.CalledProcessError):
                    self.replay({}, adapter=dying)

    def test_a_spoiled_part_can_be_no_body(self):
        """A miss needs a part that the kernel itself takes for one."""
        theirs = self.other["history"]["features"]
        doubting = self.root / "doubting"
        changed = 's/"valid": *true/"valid":false/'
        doubting.write_text(f"#!/bin/sh\n'{TOY}' | sed '{changed}'\n")
        doubting.chmod(0o755)
        reply = self.replay(dict(features=[theirs]), adapter=doubting)
        self.assertEqual(reply["reason"], "the kernel calls the spoiled part invalid")
        # Of the part as it should be, that is an answer to judge.
        reply = self.replay({}, adapter=doubting)
        self.assertEqual((reply["status"], reply["body"]["valid"]), ("ok", False))


class Counting(unittest.TestCase):
    def entries(self, **caught):
        """Sizes as percent, and how many of 200 were caught."""
        return [
            dict(size=int(k[1:]) / 100, planted=200, caught=n, missed=["hole"])
            for k, n in caught.items()
        ]

    def test_the_smallest_size_has_no_miss_above_it(self):
        smallest = mistakes.smallest
        self.assertEqual(smallest(self.entries(_5=199, _25=200, _10=200)), 0.1)
        self.assertEqual(smallest(self.entries(_5=200, _10=199, _25=200)), 0.25)
        self.assertIsNone(smallest(self.entries(_10=200, _25=199)))
        self.assertEqual(smallest(self.entries(_0=200)), 0)

    def test_a_miss_counts_from_the_smaller_of_both_limits(self):
        counts = dict(precision=dict(moved=self.entries(_25=200, _10=199, _5=0)))
        self.assertEqual(mistakes.failures(counts, {}), [])
        held = dict(precision=dict(moved=0.1))
        (found,) = mistakes.failures(counts, held)
        self.assertIn("moved 0.1: caught 199 of 200, not in hole", found)
        # A published limit cannot weaken the one that every set must hold.
        counts = dict(precision=dict(moved=self.entries(_25=199)))
        held = dict(precision=dict(moved=0.5))
        self.assertEqual(len(mistakes.failures(counts, held)), 1)
        # A mistake without a size, one below the size that is required, and a set
        # that has only reference parts.
        for name, mistake, held, wanted in (
            ("precision", "mirrored", {}, 1),
            ("precision", "wrong-volume", {}, 0),
            ("reference-only", "mirrored", {}, 0),
            ("reference-only", "mirrored", {"reference-only": {"mirrored": 0}}, 1),
            ("reference-only", "none", {}, 1),
        ):
            counts = {name: {mistake: self.entries(_0=199)}}
            self.assertEqual(len(mistakes.failures(counts, held)), wanted, mistake)

    def test_a_part_counts_only_when_it_is_right_without_the_mistake(self):
        planted = {("mirrored", 0): [], ("none", 0): []}
        rows = {}
        clean = dict(a="right", b="close", c="right", d="wrong")
        for part, grade in clean.items():
            planted["none", 0].append((f"none-{part}", part, part))
            rows[f"none-{part}"] = dict(verdict="match", grade=grade)
            planted["mirrored", 0].append((f"mirrored-{part}", part, part))
            rows[f"mirrored-{part}"] = dict(grade="wrong")
        # Nor does one that the kernel cannot make even without a mistake.
        planted["none", 0].append(("none-e", "e", "e"))
        planted["mirrored", 0].append(("mirrored-e", "e", "e"))
        rows["none-e"] = dict(verdict="refused", reason="no")
        rows["mirrored-e"] = dict(verdict="match", grade="right")
        counts = mistakes.tally("precision", planted, rows, 3)
        (none,), (mirrored,) = counts["none"], counts["mirrored"]
        self.assertEqual((none["planted"], none["caught"]), (3, 2))
        self.assertEqual(none["missed"], ["d"])
        self.assertEqual((mirrored["planted"], mirrored["caught"]), (3, 3))
        self.assertEqual(len(mistakes.failures(dict(precision=counts), {})), 1)
        with self.assertRaisesRegex(ValueError, "fits in only 3 parts"):
            mistakes.tally("precision", planted, rows, 4)
        # When the kernel takes too long over a mistake, the next part takes its place. It has to make the parts themselves.
        rows["mirrored-d"] = dict(verdict="timeout", cause="timeout after 60000 ms")
        (mirrored,) = mistakes.tally("precision", planted, rows, 2)["mirrored"]
        self.assertEqual((mirrored["planted"], mirrored["caught"]), (2, 2))
        with self.assertRaisesRegex(ValueError, "fits in only 2 parts: .*timeout after 60000 ms"):
            mistakes.tally("precision", planted, rows, 3)
        rows["none-d"] = dict(rows["mirrored-d"], id="none-d")
        with self.assertRaisesRegex(ValueError, "none-d: timeout"):
            mistakes.tally("precision", planted, rows, 2)
        # A crash is never left out.
        rows["none-d"] = dict(verdict="match", grade="right")
        rows["mirrored-d"] = dict(id="mirrored-d", verdict="crash", cause="it died")
        with self.assertRaisesRegex(ValueError, "mirrored-d: crash, it died"):
            mistakes.tally("precision", planted, rows, 2)
        # Not even in a part that counts for nothing.
        rows["mirrored-d"] = dict(grade="wrong")
        rows["mirrored-e"] = dict(id="mirrored-e", verdict="crash", cause="it died")
        with self.assertRaisesRegex(ValueError, "mirrored-e: crash, it died"):
            mistakes.tally("precision", planted, rows, 2)

    def counted(self, clean=200, **mistakes):
        """The counts of one run on the Precision parts."""
        return dict(precision=dict(mistakes, none=self.entries(_0=clean)))

    def test_a_turned_outline_is_resized_about_its_middle(self):
        corners = [[3, -2], [5, -2], [5, 1], [3, 1]]
        sides = [dict(type="line", start=a, end=b) for a, b in zip(corners, corners[1:] + corners[:1])]
        turned = dict(type="revolve", profiles=[dict(profile=dict(outer=dict(segments=sides)))])
        (resized,) = mistakes.scaled([turned], 0, 2)
        found = resized["profiles"][0]["profile"]["outer"]["segments"]
        self.assertEqual([side["start"] for side in found], [[2, -3.5], [6, -3.5], [6, 2.5], [2, 2.5]])
        self.assertEqual([side["end"] for side in found], [[6, -3.5], [6, 2.5], [2, 2.5], [2, -3.5]])
        self.assertEqual(sides[0]["start"], [3, -2])

    def test_a_wrong_route_is_still_a_route(self):
        places = [0, 0, 0], [0, 0, 20], [6, 0, 26], [16, 0, 26], [16, 9, 26]
        path = [dict(type="line", start=a, end=b) for a, b in zip(places, places[1:])]
        path[1] |= dict(type="arc", center=[6, 0, 20], normal=[0, 1, 0])
        sharp, round_, short = [x["path"] for x in mistakes.rerouted(dict(path=path))]
        self.assertEqual(sharp[0]["end"], [0, 0, 26])
        self.assertEqual([x["type"] for x in round_], ["line", "arc", "line", "arc", "line"])
        self.assertEqual(short, path[:-1])
        for wrong in (sharp, round_, short):
            for one, two in zip(wrong, wrong[1:]):
                self.assertEqual(one["end"], two["start"])
        # The new bend leaves both lines smoothly, and turns the right way round.
        bend, minus = round_[3], mistakes.minus
        out = [minus(bend[k], bend["center"]) for k in ("start", "end")]
        for spoke, way in zip(out, ([1, 0, 0], [0, 1, 0])):
            self.assertAlmostEqual(math.dist(spoke, mistakes.cross(way, bend["normal"])), math.hypot(*out[0]) - 1)

    def test_wrong_sections_still_match(self):
        def outline(*kinds):
            return dict(profile=dict(outer=dict(segments=[dict(type=k, n=n) for n, k in enumerate(kinds)]), holes=[]))

        def wrong(*sections):
            found = [x["sections"] for x in mistakes.resectioned(dict(sections=[copy.deepcopy(x) for x in sections]))]
            return [[[y["n"] for y in x["profile"]["outer"]["segments"]] if "profile" in x else "tip" for x in one] for one in found]

        square, tip, disc = outline(*["line"] * 4), dict(point=[0, 0, 9]), outline("circle")
        self.assertEqual(wrong(square, square), [[[0, 1, 2, 3], [1, 2, 3, 0]]])
        self.assertEqual(wrong(square, square, tip), [[[0, 1, 2, 3], "tip"], [[0, 1, 2, 3], [1, 2, 3, 0], "tip"]])
        # A line never comes to an arc. And nothing shows when a disc or a point turns.
        slot = outline("line", "arc", "line", "arc")
        self.assertEqual(wrong(slot, slot), [[[0, 1, 2, 3], [2, 3, 0, 1]]])
        self.assertEqual(wrong(disc, disc) + wrong(square, tip), [])

    def test_a_wrong_draft_differs(self):
        faces = [dict(type="through", point=[x, 0, 4]) for x in (5, -5)]
        step = dict(angle=0.1, plane=dict(origin=[0, 0, 0], normal=[0, 0, 1]), faces=faces)
        back, higher, less = mistakes.relaid(step, False)
        self.assertEqual((back["angle"], higher["plane"]["origin"], less["faces"]), (-0.1, [0, 0, 4], faces[1:]))
        # The other walls of a tangent outline come along with one. And a plane through the point cannot move there.
        self.assertEqual(mistakes.relaid(step, True), [back, higher])
        self.assertEqual(len(mistakes.relaid(dict(step, plane=dict(origin=[0, 0, 4], normal=[0, 0, 1])), True)), 1)

    def test_a_wrong_corner_is_another_part(self):
        """The recipe checker finds a place where the two differ, without the test points of the case. Or nobody can make it, or its corner is
        not decided. It is never the same part."""
        families, seen = suites.CORNER_FAMILIES, Counter()
        for number, family in itertools.product((0, 1, 2, 3, 9, 10), families):
            key = f"{number * len(families) + families.index(family):08d}"
            doc = corners.case(key, f"precision-{family}-3-{key}", family, 1, wrong=True)
            right = steps.history(doc["history"])
            for features in doc["wrong"]:
                with self.subTest(family, parameters=doc["parameters"], features=features):
                    other = steps.history(dict(doc["history"], features=features))
                    found = recipe.compare(right, other)
                    proven = bool(found.get("wrong") or found.get("problem"))
                    self.assertTrue(proven or recipe.Body(other).zones())
                    seen[family, len(features) - len(doc["history"]["features"]), proven] += 1
        self.assertEqual({family for family, *_ in seen}, {*families})
        self.assertEqual({family for family, more, proven in seen if more and proven}, {"bin", "nook", "stand"})
        self.assertGreater(sum(n for (*_, proven), n in seen.items() if proven), 4 * sum(n for (*_, proven), n in seen.items() if not proven))

    def test_a_published_limit_never_rises(self):
        held = dict(precision=dict(moved=0.1, bubble=0.001))
        better = self.counted(moved=self.entries(_10=200, _5=200, _2=9))
        wanted = dict(precision=dict(moved=0.05, bubble=0.001, none=0))
        self.assertEqual(mistakes.publish(better, held), wanted)
        self.assertEqual(held["precision"]["moved"], 0.1)
        with self.assertRaisesRegex(ValueError, "was caught from 0.1"):
            worse = self.entries(_25=200, _10=199)
            mistakes.publish(self.counted(moved=worse), held)
        # Missed at the size that must be caught, or never tried there.
        for entries in (self.entries(_25=199), self.entries(_50=200)):
            with self.assertRaisesRegex(ValueError, "must be caught from 0.25"):
                mistakes.publish(self.counted(moved=entries), {})
        with self.assertRaisesRegex(ValueError, "needs 200 parts"):
            few = [dict(size=0.05, planted=50, caught=50, missed=[])]
            mistakes.publish(self.counted(moved=few), held)

    def test_every_published_run_stands_on_its_own_clean_parts(self):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent)
        self.addCleanup(temp.cleanup)
        root = Path(temp.name)
        moved = self.entries(_25=200)
        runs = dict(
            good=self.counted(bubble=[dict(self.entries(_0=200)[0], size=0.001)]),
            also=self.counted(moved=moved),
            wrong=self.counted(clean=199, moved=moved),
            unknown=dict(precision=dict(moved=moved)),
        )
        for name, sets in runs.items():
            (root / name).write_text(json.dumps(dict(sets=sets)))

        def publish(*names):
            limits = root / "limits.json"
            limits.unlink(missing_ok=True)
            files = [str(root / name) for name in names]
            with (
                patch.object(mistakes, "PUBLISHED", limits),
                patch.object(sys, "argv", ["mistakes.py", "publish", *files]),
                contextlib.redirect_stdout(io.StringIO()),
            ):
                try:
                    mistakes.main()
                finally:
                    self.written = limits.exists()
            return json.loads(limits.read_bytes())["sets"]["precision"]

        wanted = dict(bubble=0.001, moved=0.25, none=0)
        self.assertEqual(publish("good", "also"), wanted)
        for bad, why in (("wrong", "none must be caught"), ("unknown", "not judged")):
            for names in ((bad, "good"), ("good", bad), (bad,)):
                with self.assertRaisesRegex(ValueError, why):
                    publish(*names)
                self.assertFalse(self.written)

    def test_the_published_limits_are_strict_enough(self):
        doc = json.loads(mistakes.PUBLISHED.read_bytes())
        self.assertEqual(doc["format"], mistakes.FORMAT)
        wanted = {name: {*mistakes.ALWAYS, *mistakes.SIZED} - mistakes.IMPOSSIBLE[name] for name in mistakes.SETS}
        wanted[job_mistakes.NAME] = {*job_mistakes.ALWAYS, *job_mistakes.SIZES}
        wanted[job_mistakes.LONG] = {*job_mistakes.STEPS}
        self.assertEqual(set(doc["sets"]), set(wanted))
        for name, limits in doc["sets"].items():
            self.assertEqual(set(limits), {"none", *wanted[name]})
            for mistake, limit in limits.items():
                must = mistakes.required(name, mistake)
                self.assertIn(limit, mistakes.SIZED.get(mistake, (0, (0,)))[1])
                if must is not None:
                    self.assertLessEqual(limit, must, (name, mistake))


class Judging(unittest.TestCase):
    """The whole way, from the case to the count."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def count(self, docs, adapter, planted, published=None, parts=10):
        options = SimpleNamespace(
            cli=CLI,
            adapter=adapter,
            output=Path(tempfile.mkdtemp(dir=self.root)),
            mistakes=planted,
            parts=parts,
            every_size=False,
            jobs=2,
        )
        with patch.object(mistakes, "cases", return_value=docs):
            counts = mistakes.run("precision", options, published or {})
        return counts, mistakes.failures(dict(precision=counts), published or {})

    def test_mistakes_in_plain_blocks_are_caught(self):
        meshes = [m for m in mistakes.ALWAYS if m.startswith("mesh-")]
        planted = ["case-before", "loose-piece", "bubble", *meshes]
        counts, found = self.count(blocks(), TOY, planted)
        self.assertEqual(found, [])
        # Every part that was used is judged without a mistake too.
        (clean,) = counts.pop("none")
        self.assertGreaterEqual(clean["planted"], 30)
        self.assertEqual(clean["planted"], clean["caught"])
        self.assertEqual(counts.keys(), set(planted))
        for entry in sum(counts.values(), []):
            self.assertEqual((entry["planted"], entry["caught"]), (10, 10))

    def test_a_catch_needs_a_part_that_is_right_without_the_mistake(self):
        docs = blocks()
        for doc in docs:
            # A test point that is wrong itself.
            doc["expected"]["witnesses"].append([[1e6, 1e6, 1e6], True])
        counts, (found,) = self.count(docs, TOY, ["mesh-gap"])
        self.assertEqual(counts["mesh-gap"][0]["caught"], 10)
        self.assertIn("none 0: caught 0 of", found)

    def test_a_mistake_that_is_not_planted_fails(self):
        with patch.object(mistakes, "plant", return_value=None):
            with self.assertRaisesRegex(ValueError, "bubble was planted in 0 parts"):
                self.count(blocks(), TOY, ["bubble"])
        # Nothing changed, so nothing is caught.
        with patch.object(mistakes, "plant", side_effect=lambda *_: {}):
            (found,) = self.count(blocks(), TOY, ["bubble"])[1]
        self.assertIn("bubble 0.001: caught 0 of 10", found)

    def test_a_small_void_shows_only_in_the_number_of_surfaces(self):
        held = dict(precision=dict(bubble=1e-5))
        docs = blocks()
        self.assertEqual(self.count(docs, TOY, ["bubble"], held)[1], [])
        for doc in docs:
            del doc["expected"]["shells"]
        (found,) = self.count(docs, TOY, ["bubble"], held)[1]
        self.assertIn("bubble 1e-05: caught 0 of 10, not in block", found)

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def test_a_moved_feature_shows_only_at_its_test_points(self):
        docs = mistakes.cases("precision", 400)
        self.assertEqual(self.count(docs, OCCT, ["moved"])[1], [])
        for doc in docs:
            del doc["expected"]["witnesses"][1:]
        counts, found = self.count(docs, OCCT, ["moved"])
        self.assertEqual(len(found), 1)
        # A few holes run out of the side, which changes the volume.
        self.assertLess(counts["moved"][0]["caught"], 5)

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def fine(self, name, features, deflection, version=2):
        """What the stand-in for a kernel answers, with the points and triangles of its mesh.
        It gets two gigabytes of memory."""

        def limited():
            resource.setrlimit(resource.RLIMIT_AS, (2 << 30, 2 << 30))

        query = dict(protocol="lupabench/1", op="replay", id=name)
        query["history"] = dict(format=f"lupabench.history/{version}", id=name, features=features)
        query["options"] = dict(mesh=True, deflection=deflection)
        done = subprocess.run(
            [OCCT], input=json.dumps(query), capture_output=True, text=True, preexec_fn=limited
        )
        self.assertEqual(done.returncode, 0, done.stderr)
        answer = json.loads(done.stdout)
        self.assertEqual(answer["status"], "ok", answer)
        return answer["body"], *mistakes.triangles(answer["body"]["mesh"])

    def test_a_very_fine_mesh_is_as_fine_as_it_was_asked_to_be(self):
        """The stand-in for a kernel splits the triangles of a coarser mesh. That of a very small
        ring has to be fine enough across too. A face that meets itself has to stay in one
        piece, and nothing may fold over at a pole. The overlap of two cylinders that are
        almost the same has slivers where their edges meet. They must not stop the splitting,
        because a mesh made in one go can take gigabytes for that part."""
        flat = dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 1, 0], z=[0, 0, 1])
        upright = dict(flat, y=[0, 0, 1], z=[0, -1, 0])

        def step(name, kind, frame, *segments, **more):
            profile = dict(frame=frame, profile=dict(outer=dict(segments=segments), holes=[]))
            operation = "join" if name == "boss" else "new"
            more = dict({"from": 0}, profiles=[profile], **more)
            return dict(type=kind, name=name, operation=operation, **more)

        def line(a, b):
            return dict(type="line", start=a, end=b)

        ends = [0.6, -0.0006], [0.6, 0.0006]
        half = dict(type="arc", start=ends[0], end=ends[1], center=[0.6, 0], radius=0.0006)
        axis = dict(origin=[0, 0, 0], direction=[0, 0, 1])
        around = dict(to=math.tau, axis=axis)
        square = [[-30, -30], [30, -30], [30, 30], [-30, 30]]
        sides = [line(a, b) for a, b in zip(square, square[1:] + square[:1])]
        circle = dict(type="circle", center=[0, 0], radius=9, ccw=True)
        foot = dict(type="through", point=[9, 0, 6])
        ring = step(
            "ring", "revolve", upright, dict(half, ccw=True), line(*ends[::-1]), **around
        )
        foot = [
            step("plate", "extrude", flat, *sides, to=6),
            step("boss", "extrude", flat, circle, to=26),
            dict(type="fillet", name="foot", radius=2, edges=[foot]),
        ]
        round_side = dict(type="arc", start=[0, -1], end=[0, 1], center=[0, 0], radius=1)
        ball = step(
            "ball", "revolve", upright, dict(round_side, ccw=True), line([0, 1], [0, -1]), **around
        )
        wide = dict(circle, radius=0.7361084737349302)
        drum = [
            step("one", "extrude", flat, dict(wide, center=[0, -0.7360348628875567]), to=0.7),
            step("two", "extrude", flat, dict(wide, center=[0, -0.7361820845823036]), to=0.8),
        ]
        drum[1].update({"operation": "intersect", "from": -0.1})
        for name, features, deflection, version in (
            ("ring", [ring], 6e-6, 2),
            ("foot", foot, 1e-4, 2),
            ("ball", [ball], 3e-5, 2),
            ("drum", drum, 2.5e-7, 1),
        ):
            with self.subTest(name):
                body, points, corners = self.fine(name, features, deflection, version)
                self.assertGreater(len(corners), 64_000)
                # Far more than were asked for do not fit in an answer.
                self.assertLess(len(corners), 400_000)
                area = inward = 0
                for a, b, c in ([points[i] for i in t] for t in corners):
                    n = mistakes.cross(mistakes.minus(b, a), mistakes.minus(c, a))
                    area += math.sqrt(mistakes.dot(n, n)) / 2
                    inward += name == "ball" and mistakes.dot(n, a) <= 0
                self.assertEqual(inward, 0)
                # Each edge lies between just two triangles, so the mesh has no hole.
                sides = Counter(
                    (tuple(points[t[i]]), tuple(points[t[i - 1]])) for t in corners for i in range(3)
                )
                self.assertTrue(all(n == sides[b, a] == 1 for (a, b), n in sides.items()))
                # Triangles that fold over each other have more area than the face.
                self.assertLess(area, body["area"] * (1 + 1e-6))
                self.assertGreater(area, body["area"] * (1 - 1e-3))
                missing = abs(body["volume"] - volume(body))
                self.assertLess(missing, deflection * body["area"])

        # Where the angles alone made the coarser mesh, it must not be split. Else the
        # next finer mesh would be the same one again.
        found = [len(self.fine("ball", [ball], 4.0**-i)[2]) for i in range(3, 8)]
        for coarse, fine in zip(found, found[1:]):
            self.assertGreater(fine, 2 * coarse, found)


if __name__ == "__main__":
    unittest.main()
