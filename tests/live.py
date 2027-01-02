"""Impossible requests to a part that is there already: the cases, their proof, and every way to answer them."""

import itertools
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from collections import Counter
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import intelligence
import live
import precision
import recipe
import report
import steps
import suites

from impossible import impossible

CLI = Path(sys.argv[1]).resolve()
TOY = Path(sys.argv[2]).resolve()
OCCT = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else None
sys.argv = sys.argv[:1]

GROUPS = 20 * len(live.KINDS)
REQUESTS = {"N1", "N2", "N3", "N4", "N5", "N7"}
# Those whose impossible size is a little more than what there is room for.
SIZED = ("overshelled", "overdrafted", "overgrown", "sunk", "squashed")


def one_of_each(families=live.KINDS):
    """One variant of every design."""
    for i in range(GROUPS):
        family, number = live.KINDS[i % len(live.KINDS)], i // len(live.KINDS)
        if family in families:
            group = f"live-{family}-1-{i:08d}"
            # As a kernel gets it.
            yield group, json.loads(suites.encode(live.case(group, group, family, number % 4)))


def start_of(doc):
    """The history of the part that is there before."""
    return dict(doc["history"], features=doc["history"]["features"][: doc["start"]["features"]])


def on_turned_sketches(history):
    """The same parts at the same place, drawn on axes that are turned by about 37 degrees."""

    def turned(loop):
        if isinstance(loop, list) and loop and all(isinstance(c, (int, float)) for c in loop):
            u, v = loop
            return [0.8 * u - 0.6 * v, 0.6 * u + 0.8 * v]
        if isinstance(loop, list):
            return [turned(x) for x in loop]
        return {k: turned(v) for k, v in loop.items()} if isinstance(loop, dict) else loop

    def drawn(sketch):
        frame = sketch["frame"]
        x = [0.8 * p - 0.6 * q for p, q in zip(frame["x"], frame["y"])]
        y = [0.6 * p + 0.8 * q for p, q in zip(frame["x"], frame["y"])]
        return dict(frame=dict(frame, x=x, y=y), profile=turned(sketch["profile"]))

    flat = lambda f: dict(f, profiles=[drawn(p) for p in f["profiles"]]) if f["type"] == "extrude" else f
    return dict(history, features=[flat(f) for f in history["features"]])


def body(history):
    return recipe.Body(steps.history(history))


class Cases(unittest.TestCase):
    def test_every_request_is_impossible_by_its_numbers(self):
        """The whole pool, by a proof that shares no code with the generator."""
        asked, bases, doubtful = Counter(), {}, []
        for key, data in precision.records(GROUPS, 1, live.KINDS, live.case, "live"):
            doc = json.loads(data)
            history, twin = doc["history"], doc["possible"]["history"]
            pairs = list(zip(history["features"], twin["features"], strict=True))
            changed = [i for i, (a, b) in enumerate(pairs) if a != b]
            found = impossible(history)
            if not found or found[:2] != (*changed, doc["request"]) or impossible(twin) or impossible(start_of(doc)):
                doubtful.append((key, found))
            # The part itself stays out of it.
            self.assertGreaterEqual(changed[0], doc["start"]["features"])
            asked[doc["request"]] += 1
            bases.setdefault(doc["parameters"]["family"], set()).add(doc["parameters"]["base"])
        self.assertEqual(doubtful, [])
        self.assertEqual(set(asked), REQUESTS)
        self.assertGreater(min(asked.values()), 200)
        self.assertEqual(set(bases), set(live.KINDS))
        for family, (_, wanted, _) in live.refusals.KINDS.items():
            self.assertEqual(bases[family], {*wanted} - {"torus"})

    def test_a_request_that_just_fits_is_not_called_impossible(self):
        with patch.object(live, "OVER", (0.99,) * 4):
            for key, doc in one_of_each(SIZED):
                with self.subTest(key):
                    self.assertIsNone(impossible(doc["history"]))
        # Nor is a close call, which the proof leaves open.
        with patch.object(live, "OVER", (1.001,) * 4):
            for key, doc in one_of_each(("overshelled", "overdrafted", "overgrown")):
                with self.subTest(key):
                    self.assertIsNone(impossible(doc["history"]))

    def test_the_axes_of_a_sketch_make_no_difference(self):
        for key, doc in one_of_each():
            history, twin = doc["history"], doc["possible"]["history"]
            with self.subTest(key):
                self.assertEqual(impossible(on_turned_sketches(history)), impossible(history))
                self.assertIsNone(impossible(on_turned_sketches(twin)))

    def test_every_point_keeps_the_distance_that_it_states(self):
        """Nothing of the surface is nearer, for the part before and for the one after."""
        ways = [[n / math.hypot(*w) for n in w] for w in itertools.product((-1, 0, 1), repeat=3) if any(w)]
        for key, doc in itertools.islice(one_of_each(), 0, None, 3):
            twin = doc["possible"]
            for history, known in ((start_of(doc), doc["start"]["expected"]), (twin.get("rebuilt", twin["history"]), twin["expected"])):
                # A few answers state none.
                part, reach = body(history), 0.98 * known.get("clearance", 0)
                for point, solid in known["witnesses"]:
                    around = [[c + reach * n for c, n in zip(point, way)] for way in ways]
                    told = {part.inside(tuple(p)) for p in (point, *around)}
                    self.assertLessEqual(told, {solid, None}, (key, point))
                    self.assertIs(part.inside(tuple(point)), solid, (key, point))

    def test_a_part_without_the_twin_is_another_one(self):
        """A kernel that says it did the twin, and did nothing, is caught at a point or by a number."""
        for key, doc in one_of_each():
            before, after = doc["start"]["expected"], doc["possible"]["expected"]
            moved = max(abs(before[name] / after[name] - 1) for name in ("volume", "area"))
            part = body(start_of(doc))
            missed = [p for p, solid in after["witnesses"] if part.inside(tuple(p)) is (not solid)]
            self.assertTrue(missed or moved > 0.01, (key, moved))


class Answers(unittest.TestCase):
    """The toy adapter moves the top of a block, and refuses in every way."""

    def doc(self, key):
        corners = [[-10, -7], [10, -7], [10, 7], [-10, 7]]
        frame = dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 1, 0], z=[0, 0, 1])
        loop = dict(segments=[dict(type="line", start=a, end=b) for a, b in zip(corners, corners[1:] + corners[:1])])
        block = {"type": "extrude", "name": "block", "operation": "new", "from": 0, "to": 10}
        block["profiles"] = [dict(frame=frame, profile=dict(outer=loop, holes=[]))]

        def history(by):
            top = [dict(type="extreme", direction=[0, 0, 1])]
            move = dict(type="move_faces", name="move", by=[0, 0, by], faces=top)
            return dict(format="lupabench.history/3", id=key, features=[block, move])

        def answer(high):
            points = [[[0, 0, high - 0.4], True], [[0, 0, high + 0.4], False]]
            box = dict(min=[-10, -7, 0], max=[10, 7, high])
            return dict(volume=280 * high, area=560 + 68 * high, bbox=box, witnesses=points, clearance=0.4, shells=1)

        return dict(
            format="lupabench.refusal/2",
            request="N4",
            start=dict(features=1, expected=answer(10)),
            history=history(-40),
            possible=dict(format="lupabench.case/1", history=history(-2), expected=answer(8)),
        )

    def test_both_reports_tell_the_answers_apart(self):
        keys = [f"toy-{i}" for i in range(9) if not intelligence.holdout(f"toy-{i}")][:2]
        for habit, answer in (
            ("", "refused-by-kernel"),
            ("guarded", "refused-by-adapter"),
            ("silent", "refused"),
            ("no", "twin"),
            ("careless", "changed"),
            ("blind", "not-shown"),
            ("yes", "valid"),
            ("lost", "invalid"),
            ("crash", "nothing"),
        ):
            with self.subTest(habit), tempfile.TemporaryDirectory(dir=CLI.parent) as tmp:
                records = [(key, suites.encode(self.doc(key))) for key in keys]
                suites.write_suite(f"{tmp}/suite", "refusal", "test", "Apache-2.0", records)
                adapter = f"env LUPABENCH_TOY_JOB={habit} {TOY}"
                command = [CLI, "run", "--suite", f"{tmp}/suite", "--output", f"{tmp}/run", "--adapter", adapter]
                subprocess.run(command, check=True, capture_output=True)
                rows = json.loads(Path(tmp, "run/ledger.json").read_bytes())["rows"]
                self.assertEqual(report.refusals(rows), {"N4": {answer: 2}}, rows)
                text = Path(tmp, "run/summary.md").read_text()
                self.assertIn(f"| Request | {' | '.join(report.ANSWERS.values())} |\n", text)
                cells = ["2" if name == answer else "0" for name in report.ANSWERS]
                self.assertIn(f"| N4 | {' | '.join(cells)} |\n", text)


@unittest.skipUnless(OCCT, "needs a kernel that does jobs")
class WithAKernel(unittest.TestCase):
    def rows(self, docs):
        with tempfile.TemporaryDirectory(dir=CLI.parent) as tmp:
            suites.write_suite(f"{tmp}/suite", "refusal", "test", "Apache-2.0", [(key, suites.encode(doc)) for key, doc in docs])
            command = [CLI, "run", "--suite", f"{tmp}/suite", "--output", f"{tmp}/run", "--adapter", OCCT, "--split", "all"]
            subprocess.run(command, check=True, capture_output=True)
            return json.loads(Path(tmp, "run/ledger.json").read_bytes())["rows"]

    def test_it_agrees_with_every_part_before_and_after(self):
        """Its own parts show that the answers are right, whatever it says to the impossible requests."""
        rows = self.rows(one_of_each())
        self.assertEqual(len(rows), GROUPS)
        answers = report.refusals(rows)
        self.assertEqual(set(answers), REQUESTS)
        for request, counts in answers.items():
            self.assertFalse({"twin", "changed", "not-shown", "not-asked", "nothing"} & set(counts), (request, counts))
        # What nobody can do is for the kernel to find out.
        self.assertIn("refused-by-kernel", answers["N3"])
        self.assertEqual(set(answers["N4"]), {"refused-by-kernel"})
        self.assertEqual(set(answers["N7"]), {"refused-by-kernel"})

    def test_it_builds_what_just_fits(self):
        with patch.object(live, "OVER", (0.99,) * 4):
            docs = list(one_of_each(SIZED))
        for row in self.rows(docs):
            # It has done the first request, so the twin is never asked for. It calls some cones invalid that
            # are nearly pointed.
            if row["must_refuse"]["answer"] != "invalid" or "overdrafted" not in row["id"]:
                self.assertEqual(row["must_refuse"]["answer"], "valid", row)
                self.assertGreater(row["result"]["volume"], 0)


if __name__ == "__main__":
    unittest.main()
