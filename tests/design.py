"""Designs: their expressions, sketches, steps and edits, and the histories that come out.

    python3 -B tests/design.py [ADAPTER...]

With adapters, the kernels build each example before and after its edits, and a formula says what
volume the part has to have."""

import copy
from fractions import Fraction
import hashlib
import json
import math
from pathlib import Path
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import design
import outlines
from design import DesignError, Expression
from suites import encode

ADAPTERS = [Path(word).resolve() for word in sys.argv[1:] if not word.startswith("-")]
sys.argv = sys.argv[:1]
EXAMPLES = {path.stem: design.read(path.read_text()) for path in sorted((ROOT / "fixtures/designs").glob("*.json"))}
FRAME = dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 1, 0])
UP = [0, 0, 1]


def ring(u, v, diameter):
    return dict(circle=dict(center=[u, v], diameter=diameter))


def box(a, b, c, d):
    return dict(rectangle={"from": [a, b], "to": [c, d]})


def corners(*points):
    return dict(path=[dict(to=list(p)) for p in points])


def step(name, operation, outer, *holes, **more):
    regions = [dict(outer=outer, holes=list(holes))]
    body = {"id": name, "type": "extrude", "operation": operation, "from": 0, "to": 10}
    return body | dict(sketch=dict(frame=FRAME, regions=regions)) | more


def one(*steps, dimensions=None, limits=(), edits=()):
    """A small design out of these steps."""
    sizes = {k: dict(value=v, min=v / 10, max=v * 10) for k, v in (dimensions or {}).items()}
    return dict(
        format=design.FORMAT,
        id="small",
        family="test",
        purpose="To be tested.",
        covers=[],
        dimensions=sizes,
        limits=list(limits),
        steps=list(steps),
        edits=list(edits),
    )


def turns_left(segments):
    """Of an outline in a history."""
    exact = {list: lambda x: [Fraction(y) for y in x], float: Fraction}
    return outlines.turns_left(outlines.shape([{k: exact.get(type(v), lambda x: x)(v) for k, v in s.items()} for s in segments]))


def all_of(doc):
    """The history of a design, and that after each of its edits."""
    found = design.check(doc)
    return dict(zip([None, *(e["id"] for e in doc["edits"])], found))


class Expressions(unittest.TestCase):
    def value(self, text, **names):
        return Expression(text, {k: Fraction(v) for k, v in names.items()}).value()

    def test_values_are_exact(self):
        for text, wanted in {
            "1 + 2 * 3": 7,
            "(1 + 2) * 3": 9,
            "10 - 4 - 3": 3,
            "24 / 4 / 2": 3,
            "-a * -2": 10,
            "2 - -a": 7,
            "0.1 + 0.2 - 0.3": 0,
            "a / 3 * 3": 5,
            "min(4, a, 9) + max(1, 2)": 6,
            "sqrt(2.25)": Fraction(3, 2),
            "sqrt(1 / 9)": Fraction(1, 3),
            "sin(30) + cos(60) + cos(180) + sin(-90)": -1,
            "cos(720) + sin(180)": 1,
        }.items():
            with self.subTest(text):
                self.assertEqual(self.value(text, a=5), wanted)

    def test_roots_and_angles_are_right_to_the_last_digit(self):
        self.assertEqual(str(float(self.value("sqrt(2)"))), "1.4142135623730951")
        self.assertLess(abs(self.value("sqrt(2) * sqrt(2)") - 2), design.SAME)
        # The format says after how many digits a root ends, also a small one. 2 / 9 is no square, and 4 / 9 is one.
        for text, x, digits in ("sqrt(2 / 9)", Fraction(2, 9), 100), ("sqrt(2 / 1000000000000000000000000)", Fraction(2, 10**24), 100):
            got = self.value(text)
            self.assertEqual((got * 10**digits).denominator, 1)
            self.assertTrue(got**2 < x < (got + Fraction(1, 10**digits)) ** 2)
        self.assertEqual(self.value("sqrt(4 / 9)"), Fraction(2, 3))
        self.assertEqual(self.value("sqrt(sqrt(2) * sqrt(2) - 2)"), 0)
        # Forty digits from a table.
        sine = Fraction("0.0174524064372835128194189785163161924722")
        self.assertLess(abs(self.value("sin(1)") - sine), Fraction(1, 10**39))
        for angle in (0.001, 7, 44.9, 89.999, 123.4, 271, 359, 3601, -17):
            for name in ("sin", "cos"):
                got = float(design.FUNCTIONS[name][1](design.number(angle)))
                self.assertAlmostEqual(got, getattr(math, name)(math.radians(angle)), delta=2e-15 * max(1, abs(angle)))
            whole = self.value(f"sin({angle}) * sin({angle}) + cos({angle}) * cos({angle})" if angle > 0 else "1")
            self.assertLess(abs(whole - 1), design.SAME)

    def test_nothing_else_is_an_expression(self):
        for text, why in {
            "": "lacks a value",
            "a +": "lacks a value",
            "(a": "lacks a '\\)'",
            "a b": "does not end",
            "a)": "does not end",
            "b": "'b', which is not a dimension",
            "sqrt": "which is not a dimension",
            "a ** 2": "lacks a value",
            "1e3": "does not end",
            ".5": "that no expression has",
            "a.real": "that no expression has",
            "__import__('os')": "that no expression has",
            "a / (a - 5)": "divides by zero",
            "sqrt(4 - a)": "negative number",
            "sqrt(1, 2)": "wrong number",
            "max(1)": "wrong number",
            "+" * 201: "more than 200 characters",
            "(" * 200: "lacks a value",
        }.items():
            with self.subTest(text[:20]), self.assertRaisesRegex(DesignError, why):
                self.value(text, a=5)

    def test_limits(self):
        values = design.Values(a=Fraction(3, 10), b=Fraction(2))
        for text, wanted in {
            "0.1 + 0.2 <= a": True,
            "0.1 + 0.2 < a": False,
            "b > a": True,
            "a >= b": False,
            "sqrt(b) * sqrt(b) >= b": True,
            "sqrt(b) * sqrt(b) <= b": True,
            "sqrt(b) * sqrt(b) < b": False,
        }.items():
            with self.subTest(text):
                self.assertEqual(design.holds(text, values), wanted)
        for text in ("a", "a == b", "a < b < 3", "a <"):
            with self.subTest(text), self.assertRaises(DesignError):
                design.holds(text, values)


class Compiling(unittest.TestCase):
    def fails(self, why, doc):
        with self.assertRaisesRegex(DesignError, why):
            design.check(doc)

    def test_a_step_in_words_becomes_a_feature(self):
        doc = one(step("body", "new", box("-w / 2", 0, "w / 2", "w")), dimensions=dict(w=0.3))
        corner = [[-0.15, 0.0], [0.15, 0.0], [0.15, 0.3], [-0.15, 0.3]]
        lines = [dict(type="line", start=a, end=b) for a, b in zip(corner, corner[1:] + corner[:1])]
        frame = dict(origin=[0.0] * 3, x=[1.0, 0.0, 0.0], y=[0.0, 1.0, 0.0], z=[0.0, 0.0, 1.0])
        profile = dict(outer=dict(segments=lines), holes=[])
        feature = {"type": "extrude", "name": "body", "operation": "new", "from": 0.0, "to": 10.0}
        feature["profiles"] = [dict(frame=frame, profile=profile)]
        self.assertEqual(design.history(doc), dict(format="lupabench.history/1", id="small", features=[feature]))

    def test_outlines_turn_the_way_a_history_wants(self):
        square = [(0, 0), (10, 0), (10, 10), (0, 10)]
        hole = [(2, 2), (4, 2), (4, 4), (2, 4)]
        made = [
            design.history(one(step("body", "new", corners(*a), corners(*b), ring(7, 7, 2))))["features"][0]["profiles"][0]["profile"]
            for a in (square, square[::-1])
            for b in (hole, hole[::-1])
        ]
        for profile in made:
            self.assertEqual([turns_left(x["segments"]) for x in (profile["outer"], *profile["holes"])], [True, False, False])
            for loop in (profile["outer"], *profile["holes"]):
                for a, b in zip(loop["segments"], loop["segments"][1:]):
                    self.assertEqual(a["end"], b["start"])

    def test_a_direction_may_have_any_length_and_is_at_a_right_angle(self):
        turned = dict(origin=[1, 2, 3], x=[3, 4, 0], y=[-8, 6, 0])
        doc = one(step("body", "new", ring(0, 0, 1)))
        doc["steps"][0]["sketch"]["frame"] = turned
        frame = design.history(doc)["features"][0]["profiles"][0]["frame"]
        self.assertEqual(frame, dict(origin=[1.0, 2.0, 3.0], x=[0.6, 0.8, 0.0], y=[-0.8, 0.6, 0.0], z=[0.0, 0.0, 1.0]))
        turned["y"] = [-8, 6.001, 0]
        self.fails("right angle", doc)
        turned["y"] = [0, 0, 0]
        self.fails("no length", doc)

    def test_an_axis_lies_in_the_sketch(self):
        turn = {"id": "body", "type": "revolve", "operation": "new", "from": 0, "to": 90}
        turn["axis"] = dict(point=[2, 0], direction=[0, 5])
        turn["sketch"] = dict(frame=dict(origin=[1, 0, 0], x=UP, y=[0, 1, 0]), regions=[dict(outer=box(2, 0, 4, 3))])
        made = design.history(one(turn))
        self.assertEqual(made["format"], "lupabench.history/2")
        [feature] = made["features"]
        self.assertEqual(feature["axis"], dict(origin=[1.0, 0.0, 2.0], direction=[0.0, 1.0, 0.0]))
        self.assertEqual((feature["from"], feature["to"]), (0.0, math.pi / 2))
        turn["axis"]["point"] = [2.5, 0]
        self.fails("both sides of the axis", one(turn))
        # A circle reaches further than the points that name it.
        turn["sketch"]["regions"] = [dict(outer=ring(3, 0, 2.2))]
        self.fails("both sides of the axis", one(turn))
        turn["axis"]["point"], turn["from"], turn["to"] = [1, 0], -1, 360
        self.fails("more than 360", one(turn))
        # A history could not tell this from a whole turn.
        turn["from"], turn["to"] = -180, "180 - 1 / 1000001"
        self.fails("less than 1e-06 degrees of a whole turn", one(turn))
        for whole in "180 - 1 / 1000000", "180 - 1 / 1000000 + 3 * sqrt(2 / 9) - sqrt(2)", "sqrt(2) * sqrt(2) * 90":
            turn["to"] = whole
            design.check(one(turn))
        # Nearly no part at all: no history can tell the two angles apart, or the sketch from the axis.
        turn["from"], turn["to"] = 100000000, "100000000 + 1 / 1000000000"
        self.fails("less than 1e-06", one(turn))
        turn["to"] = "100000000 + 90"
        self.fails("stay between -360 and 360", one(turn))
        turn["from"], turn["to"] = -360, 0
        design.check(one(turn))
        turn["axis"]["point"], turn["sketch"]["regions"] = [0, 0], [dict(outer=corners((0, 0), ("1 / 5000000", 5), (0, 10)))]
        self.fails("away from the axis", one(turn))
        # A disc of the least size beside an axis at any angle.
        for x, y, z in (3, 4, 5), (5, 12, 13), (7, 24, 25), (8, 15, 17), (9, 40, 41), (11, 60, 61), (12, 35, 37), (20, 21, 29):
            for u, v in ((x, y), (y, x), (-x, y), (-y, x)):
                disc = ring(f"{v} / {z} / 2000000", f"0 - {u} / {z} / 2000000", "1 / 1000000")
                turn["axis"], turn["sketch"]["regions"] = dict(point=[0, 0], direction=[u, v]), [dict(outer=disc)]
                with self.subTest((u, v)):
                    design.check(one(turn))
        # Within 1e-30 a sketch is on its bound, so it is large enough and does not cross the axis.
        hair, turn["axis"] = "/ 1000000000000000000000000000000", dict(point=[0, 0], direction=[0, 1])
        for part, x, problem in (
            (ring("1 / 2000000 - {}", 0, "1 / 1000000"), 0.9, None),
            (ring("1 / 2000000 - {}", 0, "1 / 1000000"), 1.1, "away from the axis"),
            (box(-2, 0, "2 / 1000000000 + {}", 1), 0.9, None),
            (box(-2, 0, "2 / 1000000000 + {}", 1), 1.1, "both sides of the axis"),
        ):
            turn["sketch"]["regions"] = json.loads(json.dumps([dict(outer=part)]).replace("{}", f"{x} {hair}", 1))
            with self.subTest(x, problem=problem):
                if problem:
                    self.fails(problem, one(turn))
                else:
                    design.check(one(turn))

    def test_bad_outlines(self):
        square = box(0, 0, 10, 10)
        half = dict(to=[-5, 0], center=[0, 0], turn="left")
        for why, loops in {
            "crosses or touches itself": [corners((0, 0), (10, 10), (10, 0), (0, 10))],
            "crosses or touches .tself": [corners((0, 0), (10, 0), (4, 0), (4, 5))],
            "crosses .r touches itself": [corners((0, 0), (4, 5))],
            "crosses or touches i.self": [dict(path=[dict(to=[5, 0], center=[0, 0], turn="right"), half])],
            "part 2 of an outline ends where": [corners((0, 0), (0, 0), (4, 5))],
            "part 3 of an outline ends where": [corners((0, 0), (4, 5), (4, "5 + 1 / 2000000"))],
            "part 2 of an outline starts 5": [dict(path=[dict(to=[5, 0]), half | dict(to=[-5.001, 0])])],
            "a list of 2 or more": [corners((0, 0))],
            "lower left": [box(0, 0, 10, 0)],
            "above zero": [ring(0, 0, 0)],
            "touches the outline": [square, box(0, 2, 3, 4)],
            "touches the outline or": [square, ring(3, 5, 6)],
            "touches the outline or another": [square, ring(3, 5, 4), ring(7, 5, 4)],
            "is outside": [square, ring(20, 5, 4)],
            "inside another": [square, ring(5, 5, 6), ring(5, 5, 2)],
            "inside another one": [square, ring(5, 5, 2), box(2, 2, 8, 8)],
        }.items():
            with self.subTest(why):
                self.fails(why, one(step("body", "new", *loops)))

    def test_tight_outlines_are_fine(self):
        square = box(0, 0, 10, 10)
        slot = [
            dict(to=[8, 4]),
            dict(to=[8, 6], center=[8, 5], turn="left"),
            dict(to=[2, 6]),
            dict(to=[2, 4], center=[2, 5], turn="left"),
        ]
        far = [dict(to=[x + 9000 if k == 0 else x for k, x in enumerate(p["to"])]) | (
            dict(center=[p["center"][0] + 9000, 5], turn="left") if "center" in p else {}) for p in slot]
        # Three quarters of a disc, whose arc is on the far side of its chord.
        bite = [dict(to=[0, 0]), dict(to=[3, 0]), dict(to=[0, -3], center=[0, 0], turn="left")]
        for loops in (
            [square, ring(5, 5, 9.999998)],
            [square, ring(3, 5, 3.999998), ring(7, 5, 4)],
            [dict(path=slot)],
            [dict(path=slot), ring(8.5, 5, 0.9)],
            [dict(path=far)],
            [dict(path=bite), ring(-1, 1, 1)],
            [square, dict(path=[dict(to=[5, 1]), dict(to=[5, 9], center=[5, 5], turn="right")])],
        ):
            with self.subTest(loops=loops):
                design.check(one(step("body", "new", *loops)))
        self.fails("is outside", one(step("body", "new", dict(path=bite), ring(1, -1, 0.5))))

    def test_neither_place_nor_size_changes_what_an_outline_is(self):
        def path(*parts):
            return dict(path=[dict(to=[u, v]) | (dict(center=c, turn=t) if c else {}) for u, v, c, t in parts])

        def halves(d):
            return path((f"{d} / 2", 0, [0, 0], "left"), (f"-{d} / 2", 0, [0, 0], "left"))

        # The arc goes back through the line before it, close to where they join.
        back = path((0.25, 0, 0, 0), (0, 0.25, 0, 0), (-0.5, 0.5, 0, 0), (-0.5, 0, 0, 0))
        back["path"][1] |= dict(center=[0, 0], turn="right")
        smooth = path((1, 0, 0, 0), (3, 0, 0, 0), (3, 1, [3, 0.5], "left"), (1, 1, 0, 0), (1, 0, [1, 0.5], "left"))
        del smooth["path"][0]
        sound = [box(0, 0, 1, 1)], [box(0, 0, 1, 1), box(0.25, 0.25, 0.5, 0.5)], [halves(20), ring(0, 0, 2)], [halves(2)], [smooth]
        bad = [back], [halves(20), ring(0, 0, 20)], [halves(20), halves(2), ring(0.5, 0, 1)], [halves(2), ring(0, 0, 20)]
        for size in ("1", "0.0001", "3 / 7", "1000"):
            for place in ("0", "90000", "-271 / 3"):

                def moved(thing):
                    if type(thing) is dict:
                        return {k: [f"({x}) * {size} + {place}" for x in v] if k in ("to", "from", "center") else
                                f"({v}) * {size}" if k == "diameter" else moved(v) for k, v in thing.items()}
                    return [moved(x) for x in thing] if type(thing) is list else thing

                for loops, fine in [(x, True) for x in sound] + [(x, False) for x in bad]:
                    with self.subTest(size=size, place=place, loops=loops):
                        doc = one(step("body", "new", *map(moved, loops)))
                        if not fine:
                            self.fails("touches|outside", doc)
                            continue
                        design.check(doc)
                        profile = design.history(doc)["features"][0]["profiles"][0]["profile"]
                        self.assertTrue(turns_left(profile["outer"]["segments"]))
                        self.assertFalse(any(turns_left(h["segments"]) for h in profile["holes"]))

    def test_outlines_are_still_apart_in_the_history(self):
        def gap(wide):
            hole = box(99991, 1, f"99999 - {wide} / 1000000000000", 2)
            doc = one(step("body", "new", box(99990, 0, "99999 + 5 / 1000000000000", 10), hole))
            profile = design.history(doc)["features"][0]["profiles"][0]["profile"]
            right = [max(Fraction(s["end"][0]) for s in x["segments"]) for x in (profile["outer"], *profile["holes"])]
            return right[0] - right[1]

        self.assertGreater(gap(1996), Fraction(1, 10**9))
        for wide in (996, 1994):
            with self.subTest(wide), self.assertRaisesRegex(DesignError, "touches the outline"):
                gap(wide)

    def test_the_least_gap_is_the_same_for_every_pair(self):
        tiny = "/ 1000000000"
        side = ("0", "0"), ("10", "0"), ("10", "10"), ("0", "10")
        for name, holes in {
            "circles": lambda gap: [ring(3, 3, 4), ring(f"5.4 + 0.6 * {gap} {tiny}", f"6.2 + 0.8 * {gap} {tiny}", 4)],
            "corners": lambda gap: [
                corners((2, 2), (4, 4), (2, 6)), corners((f"4 + {gap} {tiny}", 4), (6, 2), (6, 6))],
            "corner and circle": lambda gap: [corners((2, 2), (4, 4), (2, 6)), ring(f"5 + {gap} {tiny}", 4, 2)],
            "side and circle": lambda gap: [box(2, 2, 4, 6), ring(f"5 + {gap} {tiny}", 4, 2)],
            "ends of arcs": lambda gap: [
                dict(path=[dict(to=[4, 4]), dict(to=[2, 4], center=[3, 4], turn="left")]),
                dict(path=[dict(to=[f"6 + {gap} {tiny}", 4]), dict(to=[f"4 + {gap} {tiny}", 4], center=[f"5 + {gap} {tiny}", 4], turn="right")])],
        }.items():
            for gap in ("1.9", "2.1", "3.9"):
                with self.subTest(name, gap=gap):
                    doc = one(step("body", "new", corners(*side), *holes(gap)))
                    if gap == "1.9":
                        self.fails("touches the outline or another", doc)
                    else:
                        design.check(doc)

    def test_the_least_gap_itself_is_a_touch(self):
        def pairs(gap):
            # The centers are 13 apart. What the reviewers found, and the same with endless digits.
            yield "whole", ring(12, 12, f"20.8 - 2 * {gap}"), ring(17, 24, 5.2)
            for k in range(3, 30):
                size = f"(20 + 1 / {k})"
                yield k, ring(12, 12, size), ring(17, 24, f"26 - {size} - 2 * {gap}")
                x, y = f"12 + 5 / {k}", f"12 + 12 / {k}"
                yield -k, ring(12, 12, f"10 / {k}"), ring(x, y, f"16 / {k} - 2 * {gap}")

        square = corners((0, 0), (32, 0), (32, 34), (0, 34))
        hair = "/ 1000000000000000000000000000000"
        for more, touches in (("", True), (f" + 0.9 {hair}", True), (f" + 1.1 {hair}", False)):
            for name, *holes in pairs(f"(2 / 1000000000{more})"):
                with self.subTest(name, more=more):
                    doc = one(step("body", "new", square, *holes))
                    if touches:
                        self.fails("touches the outline or another", doc)
                    else:
                        design.check(doc)

    def test_a_corner_may_be_narrow(self):
        # Next to the joint the sides are closer than the least gap for 0.2 mm. No end may be.
        design.check(one(step("body", "new", corners((0, 0), (2, 0), (1, "1 / 100000000")))))
        self.fails("touches itself", one(step("body", "new", corners((0, 0), (2, 0), (1, "2 / 1000000000")))))

    def test_what_is_too_large_or_too_small(self):
        for why, outer, more in (
            ("a number of a corner is 100001, and no length is above 100000 mm", box(0, 0, 100001, 1), {}),
            ("a rectangle .* 1e-06 mm or more each way", box(0, 0, 1, "1 / 2000000"), {}),
            ("a diameter is 5e-07, and has to be 1e-06 mm or more", ring(0, 0, "1 / 2000000"), {}),
            ("goes from 0 to 5e-07, less than 1e-06", ring(0, 0, 1), dict(to="1 / 2000000")),
            ("goes from 0 to 100001, and has to stay between", ring(0, 0, 1), dict(to=100001)),
            ("a diameter is a number of more than 300 digits", ring(0, 0, "*".join("w" * 100)), {}),
        ):
            with self.subTest(why):
                self.fails(why, one(step("body", "new", outer, **more), dimensions=dict(w=1000000)))
        # A direction has no size, so a tiny one is as good.
        doc = one(step("body", "new", ring(0, 0, 1)))
        root = "sqrt(2) / 1000000000000"
        doc["steps"][0]["sketch"]["frame"] = dict(origin=[0, 0, 0], x=[1e-12, root, 0], y=[f"-{root}", 1e-12, 0])
        design.check(doc)

    def test_no_design_takes_long_to_check(self):
        rows = [[2 * x, 2 * y] for x in range(40) for y in range(25)]
        plate = one(step("body", "new", box(-5, -5, 90, 60), *(ring(u, v, 1) for u, v in rows[:996])))
        design.check(plate)
        self.fails("more than 1000 parts", one(step("body", "new", box(-5, -5, 90, 60), *(ring(u, v, 1) for u, v in rows))))
        body = step("body", "new", box(0, 0, 9, 9))
        more = [step(f"s{k}", "cut", ring(5, 5, 2)) for k in range(100)]
        self.fails("the steps are more than 100", one(body, *more))
        self.fails("the edits are more than 20", one(body, dimensions={}, edits=[{}] * 21))
        with self.assertRaisesRegex(DesignError, "nested too deeply"):
            design.read("[" * 300 + "]" * 300)

    def test_a_number_is_kept_or_refused(self):
        for text in ("0.1", "1e-12", "-3", "0", "0.30000000000000004", "1E3", "12.50", "-0.0", "0e9999999999999999999"):
            self.assertEqual(design.number(design.read(text)), Fraction(text.split("e9")[0]))
        for text in ("100000000.000000001", "0.1000000000000000055511151231257827", "1e999", "1e-999", "1e99999999999999999999", "9" * 5000):
            with self.subTest(text[:20]), self.assertRaisesRegex(DesignError, "more digits than a 64-bit number keeps"):
                design.read(text)
        # In an expression every digit counts.
        doc = one(step("body", "new", ring(0, 0, 1), to="1 + (100000000.000000001 - 100000000) * 1000000000"))
        self.assertEqual(design.history(doc)["features"][0]["to"], 2.0)

    def test_what_a_design_has_to_be(self):
        body, hole = step("body", "new", box(0, 0, "w", 10)), step("hole", "cut", ring(5, 5, 2), needs=["body"])
        good = one(body, hole, dimensions=dict(w=20), limits=["w > 5"])
        design.check(good)
        edge = {"id": "round", "type": "fillet", "needs": ["body"], "radius": 1, "edges": [dict(type="all")]}

        def but(*path, to):
            doc = copy.deepcopy(good)
            at = doc
            for k in path[:-1]:
                at = at[k]
            if to is None:
                del at[path[-1]]
            else:
                at[path[-1]] = to
            return doc

        for why, doc in {
            "format is not": but("format", to="lupabench.design/2"),
            "lacks limits": but("limits", to=None),
            "colour, which is not": but("colour", to="red"),
            "no purpose": but("purpose", to=" "),
            "an item of docs": but("covers", to=["Z9"]),
            "'Small' is not an ID": but("id", to="Small"),
            "result of an edit": but("id", to="a--b"),
            "outside its range": but("dimensions", "w", "value", to=201),
            "limit 'w > 5'": but("dimensions", "w", "value", to=5),
            "is not a number between": but("dimensions", "w", "max", to="200"),
            "True is not a number": but("dimensions", "w", "max", to=True),
            "like a function": but("dimensions", to=dict(sin=dict(value=1, min=1, max=1))),
            "nothing uses idle": but("dimensions", "idle", to=dict(value=1, min=1, max=1)),
            "body: 'w' uses 'w'": but("dimensions", to={}) | dict(limits=[]),
            "two steps are called": but("steps", 1, "id", to="body"),
            "no type, or one": but("steps", 1, "type", to="helix"),
            "no operation": but("steps", 1, "operation", to="add"),
            "something else than new": but("steps", 1, "operation", to="new"),
            "new, like every first": but("steps", 0, "operation", to="join"),
            "needs 'lid', and no earlier": but("steps", 1, "needs", to=["lid"]),
            "needs 'hole', and no earlier": but("steps", 0, "needs", to=["hole"]),
            "body: it lacks sketch": but("steps", 0, "sketch", to=None),
            "body: it goes from 0 to 0": but("steps", 0, "to", to=0),
            "body: an outline is one of": but("steps", 0, "sketch", "regions", 0, "outer", to={}),
            "nothing yet to change": but("steps", to=[edge | dict(needs=[])]),
            "round: needs has to name": but("steps", 1, to=edge | dict(needs=[])),
            "round: it lacks needs": but("steps", 1, to={k: v for k, v in edge.items() if k != "needs"}),
            "round: edges are selected": but("steps", 1, to=edge | dict(edges=[dict(type="longest")])),
            "round: the edges is not a list of 1": but("steps", 1, to=edge | dict(edges=[])),
            "round: the radius is -1": but("steps", 1, to=edge | dict(radius=-1)),
        }.items():
            with self.subTest(why):
                self.fails(why, doc)
        # Some releases of Python read this many brackets, and others give up.
        deep = "[" * 100000 + "]" * 100000
        for text, why in {'{"a": 1, "a": 2}': "twice", '{"a": NaN}': "not a number", deep: "nested"}.items():
            with self.subTest(why), self.assertRaisesRegex(DesignError, why):
                design.read(text)


class Edits(unittest.TestCase):
    def setUp(self):
        edge = {"id": "rim", "type": "fillet", "needs": ["boss"], "radius": "r", "edges": [dict(type="extreme", direction=UP)]}
        self.doc = one(
            step("body", "new", box(0, 0, 40, 40)),
            step("boss", "join", ring(20, 20, "d"), needs=["body"], to="10 + h"),
            edge,
            step("hole", "cut", ring(5, 5, "d / 4"), needs=["body"]),
            dimensions=dict(d=16, h=8, r=1),
            limits=["2 * r < d"],
        )

    def edit(self, **edit):
        self.doc["edits"] = [dict(id="it") | edit]
        return all_of(self.doc)["it"]

    def fails(self, why, **edit):
        with self.assertRaisesRegex(DesignError, why):
            self.edit(**edit)

    def test_dimensions_change_together(self):
        now = design.edited(self.doc | dict(edits=[dict(id="it", change=dict(d="h * 3", h="d / 4"))]), "it")
        self.assertEqual([now["dimensions"][k]["value"] for k in "dhr"], [24.0, 4.0, 1])
        self.assertEqual((now["id"], self.doc["dimensions"]["d"]["value"]), ("small--it", 16))
        self.fails("d is 200, outside its range", change=dict(d=200))
        self.fails("limit '2 \\* r < d'", change=dict(r=8))
        self.fails("'q', which is not a dimension", change=dict(q=8))
        self.fails("changes nothing", change=dict(d="h * 2"))
        # Rounded first, and then checked.
        self.doc["dimensions"]["tiny"] = dict(value=2e-12, min=1e-12, max=1)
        self.doc["steps"][3]["to"] = "tiny * 1000000000000"
        made = self.edit(change=dict(tiny="0.000000000001 - 1 / 1" + "0" * 30))
        self.assertEqual(made["features"][3]["to"], 1.0)
        self.fails("d would be 1e\\+199, which is not a number between", change=dict(d="9" * 199))

    def test_a_step_cannot_lose_what_it_needs(self):
        self.fails("removes boss, which rim needs. Say what happens to rim too", remove=["boss"])
        self.assertEqual([f["name"] for f in self.edit(remove=["boss", "rim"])["features"]], ["body", "hole"])
        self.assertEqual([f["name"] for f in self.edit(remove=["rim"])["features"]], ["body", "boss", "hole"])
        self.fails("removes body, which boss needs", remove=["body"])
        self.fails("removes body, which hole needs", remove=["body", "boss", "rim"])
        self.fails("removes 'lid', and there is no such step", remove=["lid"])
        # A step that says nothing about its needs still has to follow a first one.
        del self.doc["steps"][3]["needs"]
        self.fails("after edit it: hole has to be new", remove=["body", "boss", "rim"])

    def test_steps_are_added_and_replaced(self):
        more = step("slot", "cut", box(30, 5, 35, "d"), needs=["body"])
        self.assertEqual([f["name"] for f in self.edit(add=[more | dict(after="boss")])["features"]][1:4], ["boss", "slot", "rim"])
        # The same name again, so the rim stays on the new one.
        square = step("boss", "join", box(12, 12, 28, 28), needs=["body"], to=20)
        made = self.edit(remove=["boss"], add=[square | dict(after="body")])
        self.assertEqual([f["name"] for f in made["features"]], ["body", "boss", "rim", "hole"])
        self.assertEqual(made["features"][1]["to"], 20.0)
        # Behind the step that needs it, it comes too late.
        self.fails("rim needs 'boss', and no earlier step", remove=["boss"], add=[square | dict(after="hole")])
        self.fails("after None, and there is no such step", add=[more])
        # Also when another one follows, which has to find its place.
        nameless = {name: some for name, some in more.items() if name != "id"}
        for wrong in nameless | dict(after="boss"), dict(after="boss", step=more), "slot", None:
            for then in [], [more | dict(after="boss")], [more | dict(after="slot")]:
                with self.subTest(wrong=wrong, then=len(then)):
                    self.fails("it adds something without an id", add=[wrong, *then])
        self.fails("two steps are called boss", add=[square | dict(after="body")])
        self.fails("slot needs 'lid'", add=[more | dict(after="boss", needs=["lid"])])
        self.fails("nothing to change, remove or add", remove=[])
        self.fails("speed, which is not in the format", change=dict(d=9), speed=3)

    def test_edits_follow_each_other(self):
        self.doc["edits"] = [
            dict(id="wider", change=dict(d="d + 4")),
            dict(id="flat", remove=["boss", "rim"]),
            dict(id="sharp", remove=["rim"]),
        ]
        design.check(self.doc)
        now = self.doc
        for name in ("wider", "wider", "flat"):
            now = design.edited(now, name)
        self.assertEqual((now["id"], now["dimensions"]["d"]["value"]), ("small--wider--wider--flat", 24.0))
        hole = design.history(now)["features"][1]
        self.assertEqual((hole["name"], hole["profiles"][0]["profile"]["outer"]["segments"][0]["radius"]), ("hole", 3.0))
        with self.assertRaisesRegex(DesignError, "edit sharp: it removes 'rim', and there is no such step"):
            design.edited(now, "sharp")
        with self.assertRaisesRegex(DesignError, "no edits are called other"):
            design.edited(now, "other")
        # The same in one word.
        self.assertEqual(design.edited(self.doc, "wider--wider--flat"), now)
        for name, why in ("flat--sharp", "removes 'rim'"), ("wider--other", "called other"), ("wider--", "called "):
            with self.assertRaisesRegex(DesignError, why):
                design.edited(self.doc, name)

    def direct(self, *direct, **edit):
        plain = self.edit(**edit)
        self.assertEqual(self.edit(**edit, direct=list(direct)), plain)
        made, before = design.direct(self.doc, "it"), design.history(self.doc)["features"]
        self.assertEqual((made["format"], made["id"]), ("lupabench.history/3", plain["id"]))
        self.assertEqual(made["features"][: len(before)], before)
        return made["features"][len(before) :]

    def test_a_direct_edit_has_the_old_places_and_the_new_sizes(self):
        spot = [dict(type="through", point=["5 + d / 8", 5, 5])]
        found = dict(name="it/1", type="resize_hole", faces=[dict(type="through", point=[7.0, 5.0, 5.0])], radius=2.5)
        self.assertEqual(self.direct(dict(type="resize_hole", faces=spot, diameter="d / 4"), change=dict(d=20)), [found])
        top = [dict(type="extreme", direction=[0, 0, 3])]
        moved, gone, rim, slope = self.direct(
            dict(type="move_faces", faces=top, to=["d", 3, "10 + h"]),
            dict(type="delete_faces", faces=top),
            dict(type="resize_fillet", faces=top, radius="r"),
            dict(type="resize_chamfer", faces=top, distance="r * 2"),
            change=dict(h="h + 0.1", r="r + 0.2"),
        )
        faces = [dict(type="extreme", direction=[0.0, 0.0, 1.0])]
        # The difference is exact, and rounded once.
        self.assertEqual(moved, dict(name="it/1", type="move_faces", faces=faces, by=[0.0, 0.0, 0.1]))
        self.assertEqual(gone, dict(name="it/2", type="delete_faces", faces=faces))
        self.assertEqual(rim, dict(name="it/3", type="resize_fillet", faces=faces, radius=1.2))
        self.assertEqual(slope, dict(name="it/4", type="resize_chamfer", faces=faces, distance=2.4))

    def test_a_direct_edit_after_another_edit(self):
        """It starts from the part that the earlier edits have made, with its places."""
        spot = [dict(type="through", point=["5 + d / 8", 5, 5])]
        self.doc["edits"] = [dict(id="wider", change=dict(d=20)),
                             dict(id="wide", change=dict(d="d + 2"), direct=[dict(type="resize_hole", faces=spot, diameter="d / 4")])]
        made, before = design.direct(self.doc, "wider--wide"), design.history(design.edited(self.doc, "wider"))["features"]
        self.assertEqual((made["id"], made["features"][: len(before)]), ("small--wider--wide", before))
        found = dict(name="wide/1", type="resize_hole", faces=[dict(type="through", point=[7.5, 5.0, 5.0])], radius=2.75)
        self.assertEqual(made["features"][len(before) :], [found])

    def test_bad_direct_edits(self):
        top = [dict(type="extreme", direction=UP)]
        move = dict(type="move_faces", faces=top, to=[0, 0, "h"])
        for why, direct in (
            ("direct is not a list of 1 or more", []),
            ("direct is not a list of 1 or more", move),
            ("direct are more than 20", [move] * 21),
            ("it can only be one of move_faces, delete_faces", [dict(type="shell", faces=top)]),
            ("it can only be one of", ["move_faces"]),
            ("move_faces lacks to", [dict(type="move_faces", faces=top, by=[0, 0, 1])]),
            ("move_faces has name, which is not in the format", [move | dict(name="a")]),
            ("moves them nowhere", [move | dict(to=[0, 0, "r"])]),
            ("moves them nowhere", [move | dict(to=[0, 0, "h / 10000000"])]),
            ("a number of to is 100008, and no length is above", [move | dict(to=[0, 0, "h + 100000"])]),
            ("a number of a point is 100001", [move | dict(faces=[dict(type="through", point=[100001, 0, 0])])]),
            ("to needs 3 numbers", [move | dict(to=["h", 0])]),
            ("the faces is not a list of 1 or more", [move | dict(faces=[])]),
            ("faces are selected by through, extreme", [move | dict(faces=[dict(type="all")])]),
            ("delete_faces has radius", [dict(type="delete_faces", faces=top, radius=1)]),
            ("the diameter is 0, and has to be above zero", [dict(type="resize_hole", faces=top, diameter="d - 16")]),
            ("the distance is -1, and", [dict(type="resize_chamfer", faces=top, distance=-1)]),
            ("uses 'q', which is not a dimension", [dict(type="resize_fillet", faces=top, radius="q")]),
        ):
            with self.subTest(why):
                self.fails(why, change=dict(h=9), direct=direct)
        # An edit without this form is fine, until somebody asks for it.
        self.edit(change=dict(h=9))
        with self.assertRaisesRegex(DesignError, "edit it, done directly: direct is not a list"):
            design.direct(self.doc, "it")


def expected(name, size, edit):
    """The volume of an example after an edit, from formulas."""
    disc = lambda d: math.pi / 4 * d * d
    if name == "bearing-block":
        w, h, d, b, s, r = (size[k] for k in ("width", "height", "depth", "bore", "screw", "round"))
        off = dict({"sharp-shoulders": 0, "cut-shoulders": r * r}).get(edit, 2 * (1 - math.pi / 4) * r * r)
        return (w * h - off - (0 if edit == "fill-shaft" else disc(b))) * d - 2 * disc(s) * h
    if name == "pipe-flange":
        rim, hub, pipe, plate, high = (size[k] for k in ("rim", "hub", "pipe", "plate", "height"))
        bolts = 0 if edit == "no-bolts" else 6 * disc(size["bolt"])
        c = 0 if edit == "sharp-edge" else size["bevel"]
        ring = c * c / 2 * math.tau * (rim / 2 - c / 3)
        return (disc(rim) - bolts) * plate + disc(hub) * (high - plate) - disc(pipe) * high - ring
    if name == "sensor-housing":
        long, wide, high, t = (size[k] for k in ("length", "width", "height", "wall"))
        posts = 0 if edit == "no-posts" else 4 * (disc(size["post"]) * size["stand"] - disc(size["screw"]) * size["depth"])
        slot, tall = size["slot"], size["tall"]
        vents = size["slots"] * (1 if edit == "one-vent-wall" else 2) * (disc(slot) + slot * (tall - slot)) * t
        room = (long - t * (1 if edit == "open-end" else 2)) * (wide - 2 * t) * (high - t)
        return long * wide * high - room + posts - vents - size["holes"] * disc(size["hole"]) * t
    # Of a body with straight sides between two rectangles, of which each is as long and as wide as is said here.
    between = lambda high, one, other: high / 6 * (one[0] * one[1] + (one[0] + other[0]) * (one[1] + other[1]) + other[0] * other[1])
    if name == "coolant-pipe":
        foot, plate, pipe = (size[k] for k in ("foot", "plate", "pipe"))
        # A bend saves some of the way around its corner. What is swept around the route is as much as along a straight one.
        long = size["rise"] + size["run"] + size["side"] - (0 if edit == "sharp-corners" else (4 - math.pi) * size["bend"])
        screws = 0 if edit == "no-screws" else 4 * disc(size["screw"])
        return (foot * foot - disc(pipe) - screws) * plate + (disc(pipe) - disc(size["bore"])) * long
    if name == "feed-hopper":
        wide, deep, out, high, neck, rim, lip, t = (size[k] for k in ("wide", "deep", "outlet", "height", "neck", "rim", "lip", "wall"))
        a, b = (0, 0) if edit == "no-lead" else (size["lead"], size["lead"] / 2)
        mouth, throat = (wide - 2 * t, deep - 2 * t), (out - 2 * t, out - 2 * t)
        lead = between(b, mouth, [x + 2 * a for x in mouth]) - b * math.prod(mouth)
        return (
            between(high, (out, out), (wide, deep)) - between(high, throat, mouth)
            + neck * (out * out - math.prod(throat)) + rim * ((wide + 2 * lip) * (deep + 2 * lip) - math.prod(mouth)) - lead
        )
    if name == "cast-stand":
        plate, wide, deep, tall, pin, beside = (size[k] for k in ("plate", "wide", "deep", "tall", "pin", "beside"))
        lean, slope, a = math.radians(size["lean"]), math.radians(size["slope"]), 0 if edit == "no-cap" else size["cap"]
        # The cap goes this far down the leaning wall, and this deep.
        deeper = a * math.sin(slope) / math.cos(slope + lean) * math.cos(lean)
        at = lambda z, by=0: [x - 2 * (z * math.tan(lean) + by) for x in (wide, deep)]
        tower = between(tall - deeper, at(0), at(tall - deeper)) + between(deeper, at(tall - deeper), at(tall, a))
        table = (wide / 2 + 20 + beside + pin / 2) * (deep + 20) * plate
        return table + tower + (0 if edit == "no-pin" else disc(pin) * tall)
    w, reach, plate, slot, side = (size[k] for k in ("width", "reach", "plate", "slot", "square"))
    boss = plate if edit == "no-boss" else size["boss"]
    arm = reach * w + disc(w) - size["travel"] * slot - disc(slot) - (disc(3) if edit == "oil-hole" else 0)
    return arm * plate + disc(w) * (boss - plate) - side * side * boss


class Repeats(unittest.TestCase):
    """Patterns, mirrors and shells."""

    BLOCK = step("block", "new", box(0, 0, 30, 20))
    BOSS = step("boss", "join", ring(5, 5, 6), to=14)
    HOLE = step("hole", "cut", ring(5, 5, 3), to=15, needs=["boss"])
    TOP = dict(type="extreme", direction=UP)

    def row(self, of=("boss", "hole"), step=(10, 0, 0), count=3, **more):
        return dict(id="row", type="linear_pattern", of=of if type(of) is str else list(of), along=[dict(step=list(step), count=count)]) | more

    def turn(self, angle=90, count=4, **more):
        return dict(id="turn", type="circular_pattern", of=["hole"], axis=dict(point=[1, 2, 3], direction=[0, 0, -2]), angle=angle, count=count) | more

    def flip(self, of="body", normal=(3, 0, 4)):
        return dict(id="flip", type="mirror", of=of, plane=dict(point=[1, 2, 3], normal=list(normal)))

    def shell(self, *open, thickness=2, needs=("block",)):
        return dict(id="shell", type="shell", needs=list(needs), thickness=thickness, open=list(open))

    def made(self, *steps, **more):
        return design.history(one(self.BLOCK, self.BOSS, self.HOLE, *steps, **more))

    def fails(self, why, *steps, **more):
        with self.assertRaisesRegex(DesignError, why):
            self.made(*steps, **more)

    def test_they_become_features_of_version_3(self):
        found = self.made(
            self.row(count="n"), self.turn(), self.flip(), self.shell(self.TOP, dict(type="through", point=["n", 0, 1])), dimensions=dict(n=3)
        )
        self.assertEqual(found["format"], "lupabench.history/3")
        row, turn, flip, shell = found["features"][3:]
        self.assertEqual(
            row, dict(type="linear_pattern", name="row", of=dict(type="features", names=["boss", "hole"]), along=[dict(step=[10.0, 0.0, 0.0], count=3)])
        )
        self.assertIs(type(row["along"][0]["count"]), int)
        axis = dict(origin=[1.0, 2.0, 3.0], direction=[0.0, 0.0, -1.0])
        of = dict(type="features", names=["hole"])
        self.assertEqual(turn, dict(type="circular_pattern", name="turn", of=of, axis=axis, angle=math.pi / 2, count=4))
        self.assertEqual(flip, dict(type="mirror", name="flip", of=dict(type="body"), plane=dict(origin=[1.0, 2.0, 3.0], normal=[0.6, 0.0, 0.8])))
        self.assertEqual(shell, dict(type="shell", name="shell", thickness=2.0, open=[self.TOP, dict(type="through", point=[3.0, 0.0, 1.0])]))
        # Without them it stays the lowest version that will do.
        self.assertEqual(self.made()["format"], "lupabench.history/1")

    def test_sizes_have_bounds(self):
        across = [dict(step=[1, 0, 0], count=2), dict(step=[1, 0.00000101, 0], count=2)]
        self.made(self.row(along=across))
        for good in (
            self.row(count="sqrt(2) * sqrt(2)"),
            self.row(step=(50_000, 0, 0)),
            self.row(step=(0.000001, 0, 0)),
            self.turn("360 / 7", 7),
            self.turn(-359.999999, 2),
            self.turn(0.000001, 2),
        ):
            self.made(good)
        for why, bad in (
            ("a count is 2.5, and has to be a whole number", self.row(count=2.5)),
            ("a count is 1, and has to be 2 or more", self.row(count=1)),
            ("a step of the pattern is shorter", self.row(step=(0.0000009, 0, 0))),
            ("the last copy is moved by more than 100000 mm", self.row(step=(0, 0, -50_000.1))),
            ("parallel, or almost", self.row(along=[across[0], dict(step=[-1, 0.0000009, 0], count=2)])),
            ("along are more than 2", self.row(along=across + across)),
            ("along is not a list of 1 or more", self.row(along=[])),
            ("step row: the design makes more than 10000 copies", self.row(count=5002)),
            ("the angle is 0, and has to be", self.turn(0)),
            ("go around more than once", self.turn(-359.9999991, 2)),
            ("go around more than once", self.turn(90, 5)),
            ("has no length", self.flip(normal=(0, 0, 0))),
            ("the thickness is 0, and has to be above zero", self.shell(thickness=0)),
            ("faces are selected by through, extreme", self.shell(dict(type="nearest", point=[0, 0, 0]))),
            ("needs has to name the steps that it hollows", self.shell(needs=())),
        ):
            with self.subTest(why):
                self.fails(why, bad)

    def test_copies_are_counted_as_a_history_counts_them(self):
        def pair(name, of, count):
            return self.row(of=of, count=count) | dict(id=name)

        # Two features, then all copies of those, then those again.
        nested = pair("a", ["boss", "hole"], 51), pair("b", ["a"], 51), pair("c", ["b", "a"], 2)
        self.made(*nested[:2], pair("c", ["a"], 2))
        self.fails("step c: the design makes more than 10000 copies", *nested)
        # Three solids, 300 of them, and 33 times that. A blend is a copy of a feature, and no solid of the body.
        ends = dict(id="end", type="fillet", needs=["boss"], radius=1, edges=[dict(type="through", point=[8, 5, 14])])
        self.made(ends, pair("a", "body", 100), pair("b", "body", 33))
        self.fails("step b: the design makes more than 10000 copies", ends, pair("a", "body", 100), pair("b", "body", 34))
        self.fails("step b: the design makes more than", ends, pair("a", ["end"], 5000), pair("b", ["end"], 5003))

    def test_what_can_be_named(self):
        ends = dict(id="end", type="fillet", needs=["boss"], radius=1, edges=[dict(type="through", point=[8, 5, 14])])
        every = ends | dict(edges=[*ends["edges"], dict(type="all")])
        meet = step("meet", "intersect", box(0, 0, 40, 20))
        self.made(ends, self.row(of=["end", "boss", "block"]))
        self.made(self.row(), self.row(of=["row", "hole"]) | dict(id="again"))
        for of, before in (["end"], every), (["meet"], meet), (["shell"], self.shell()), (["row"], self.row(of="body")):
            with self.subTest(of):
                self.fails(f"of names {of[0]}, and only these", before, self.row(of=of) | dict(id="last"))
        for why, of in (
            ("row needs 'other', and no earlier step is called that", ["boss", "other"]),
            ("row needs 'row', and no earlier step", ["row"]),
            ("row needs 5, and no earlier step", [5]),
            ("of names a step twice", ["boss", "boss"]),
            ('of has to be "body", or a list of steps', []),
            ('of has to be "body", or a list of steps', "boss"),
        ):
            with self.subTest(why):
                self.fails(why, self.row(of=of))

    def test_an_edit_cannot_take_away_what_is_copied(self):
        doc = one(self.BLOCK, self.BOSS, self.HOLE, self.row(), edits=[dict(id="gone", remove=["hole"])])
        with self.assertRaisesRegex(DesignError, "edit gone: it removes hole, which row needs"):
            design.check(doc)
        add = [dict(after="boss", **self.row(of=["boss"]))]
        doc["edits"] = [dict(id="gone", remove=["hole", "row"], add=add)]
        self.assertEqual([len(h["features"]) for h in design.check(doc)], [4, 3])


class Shapes(unittest.TestCase):
    """Extrusions up to a face, sweeps, lofts, unequal chamfers and drafts."""

    BLOCK = step("block", "new", box(0, 0, 30, 20))
    TOP = dict(type="extreme", direction=UP)
    SIDE = dict(type="through", point=[30, 10, 5])
    PLACE = dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 1, 0])

    def pipe(self, *route, outer=ring(0, 0, 12), frame=PLACE, **more):
        return dict(id="pipe", type="sweep", operation="new", route=list(route), sketch=dict(frame=frame, regions=[dict(outer=outer)])) | more

    def at(self, *where, **bend):
        return dict(at=list(where)) | bend

    def section(self, height, outer, *holes, **frame):
        return dict(frame=self.PLACE | dict(origin=[0, 0, height]) | frame, regions=[dict(outer=outer, holes=list(holes))])

    def loft(self, *sections, **more):
        return dict(id="loft", type="loft", operation="new", sections=list(sections)) | more

    def only(self, *steps):
        """The last feature."""
        found = design.history(one(*steps))
        self.assertEqual(found["format"], "lupabench.history/3")
        return found["features"][-1]

    def fails(self, why, *steps):
        with self.assertRaisesRegex(DesignError, why):
            design.history(one(*steps))

    def test_a_route_becomes_lines_and_arcs(self):
        guide = (ROOT / "docs/design-format.md").read_text().split("### Routes")[1]
        made = self.only(design.read(guide.partition("```json\n")[2].partition("```")[0]))
        line = lambda a, b: dict(type="line", start=a, end=b)
        arc = lambda a, b, center, normal: dict(type="arc", start=a, end=b, center=center, normal=normal)
        bend = arc([0, 0, 40], [20, 0, 60], [20, 0, 40], [0, 1, 0])
        self.assertEqual(made["path"], [line([0, 0, 0], [0, 0, 40]), bend, line([20, 0, 60], [50, 0, 60])])
        # Two bends that take all of the line between them, and a point where the route goes straight on.
        back = self.at(20, 0, 60, bend=10), self.at(20, 0, 20), self.at(20, 0, 0)
        made = self.only(self.pipe(self.at(0, 0, 0), self.at(0, 0, 60, bend=10), *back))
        turns = arc([0, 0, 50], [10, 0, 60], [10, 0, 50], [0, 1, 0]), arc([10, 0, 60], [20, 0, 50], [10, 0, 50], [0, 1, 0])
        self.assertEqual(made["path"], [line([0, 0, 0], [0, 0, 50]), *turns, line([20, 0, 50], [20, 0, 20]), line([20, 0, 20], [20, 0, 0])])
        # A closed one comes back, here with sharp corners at the start and opposite to it.
        frame = dict(origin=[0, 0, 0], x=[0, 1, 0], y=[0, 0, 1])
        around = self.at(0, 0, 0), self.at(50, 0, 0, bend=8), self.at(50, 50, 0), self.at(0, 50, 0, bend=8)
        made = self.only(self.pipe(*around, frame=frame, closed=True))
        self.assertEqual([p["type"] for p in made["path"]], ["line", "arc", "line", "line", "arc", "line"])
        self.assertEqual((made["path"][0]["start"], made["path"][-1]["end"]), ([0, 0, 0], [0, 0, 0]))
        self.assertEqual(made["path"][-2], arc([8, 50, 0], [0, 42, 0], [8, 42, 0], [0, 0, 1]))

    def test_a_bend_at_any_angle(self):
        # Each arc is where it has to be, though neither its angle nor its lines have round numbers.
        points = [0, 0, 0], [3, 1, 40], [20, -30, 45], [70, -31, 90]
        way = [b - a for a, b in zip(*points[:2])]
        frame = dict(origin=[0, 0, 0], x=[0, way[2], -way[1]], y=design.cross(way, [0, way[2], -way[1]]))
        route = self.at(*points[0]), self.at(*points[1], bend=11), self.at(*points[2], bend=9.5), self.at(*points[3])
        path = self.only(self.pipe(*route, frame=frame, outer=box(-3, -4, 5, 2)))["path"]
        self.assertEqual([p["type"] for p in path], ["line", "arc", "line", "arc", "line"])
        minus = lambda a, b: [x - y for x, y in zip(a, b)]
        unit = lambda v: [x / math.hypot(*v) for x in v]
        for before, arc, after, bend in (*path[:3], 11), (*path[2:], 9.5):
            self.assertEqual((before["end"], arc["end"]), (arc["start"], after["start"]))
            for line, end in (before, "start"), (after, "end"):
                out = minus(arc[end], arc["center"])
                self.assertAlmostEqual(math.hypot(*out), bend, 12)
                ahead = design.cross(arc["normal"], unit(out))
                self.assertLess(math.dist(ahead, unit(minus(line["end"], line["start"]))), 1e-13)

    def test_what_a_route_cannot_be(self):
        start, up, over = self.at(0, 0, 0), self.at(0, 0, 60, bend=20), self.at(50, 0, 60)
        self.only(self.pipe(start, up, over))
        flat = dict(origin=[0, 0, 0], x=[0, 1, 0], y=[0, 0, 1])
        for why, bad in (
            ("the points of the route is not a list of 2 or more", self.pipe(start)),
            ("the points of the route is not a list of 3 or more", self.pipe(start, up, closed=True)),
            ("closed is true or false", self.pipe(start, up, over, closed=1)),
            ("a route has no bend at its first point", self.pipe(start | dict(bend=5), up, over)),
            ("a route has no bend at its first point", self.pipe(start, up)),
            ("a bend is 0.09, and has to be 0.1 mm or more", self.pipe(start, up | dict(bend=0.09), over)),
            ("point 1 of the route is 0.05 mm from the next", self.pipe(start, self.at(0, 0, 0.05), over)),
            ("has a bend, and the route goes straight on there", self.pipe(start, up, self.at(0, 0, 90))),
            ("turns by less than 1e-06 degrees at point 2", self.pipe(start, self.at(0, 0, 60), self.at("0.0000009", 0, 120))),
            ("turns by more than 170 degrees at point 2", self.pipe(start, self.at(0, 0, 60), self.at(1, 0, 50))),
            ("turns by more than 179 degrees at point 2", self.pipe(start, up, self.at(0, 0, 50))),
            ("from point 2 of the route need 2 mm more than it has", self.pipe(start, up, self.at(38, 0, 60, bend=20), self.at(38, 0, 0))),
            ("the bends leave 0.05 mm of the line from point 2", self.pipe(start, up, self.at(40.05, 0, 60, bend=20), self.at(40.05, 0, 0))),
            ("leave nothing of the line from point 2 of the route, and it ends at a sharp corner", self.pipe(start, up, self.at(20, 0, 60), self.at(20, 0, 0))),
            ("the route comes back to its first point", self.pipe(start, self.at(0, 0, 60), self.at(50, 0, 60), self.at(50, 0, 0), start)),
            ("a closed route has to lie in one plane", self.pipe(self.at(0, 0, 0), self.at(50, 0, 0), self.at(50, 50, 0), self.at(0, 50, 1), frame=flat, closed=True)),
            ("not in the plane of the sketch", self.pipe(self.at(0, 0, 1), up, over)),
            ("does not leave the sketch at a right angle", self.pipe(start, up, over, frame=self.PLACE | dict(y=[0, -1, 0]))),
            ("does not leave the sketch at a right angle", self.pipe(start, self.at(1, 0, 60), over)),
            ("reaches 1 mm over the axis of the bend at point 2", self.pipe(start, up, over, outer=ring(15, 0, 12))),
            ("the line from point 2 of the route is too short for the sketch", self.pipe(start, self.at(0, 0, 60), self.at(6, 0, 60), self.at(6, 0, 0))),
        ):
            with self.subTest(why):
                self.fails(why, bad)
        # On the outside of the bend, and beside a corner that turns the other way, there is room.
        self.only(self.pipe(start, up, over, outer=ring(-15, 0, 12)))
        self.only(self.pipe(start, self.at(0, 0, 60), self.at(6, 0, 60), self.at(6, 0, 120)))
        # The sketch turns with the route. After the first bend, what looked along x looks down.
        down = self.at(50, 0, 60, bend=20), self.at(50, 0, 0)
        self.only(self.pipe(start, up, *down, outer=ring(-15, 0, 12)))
        self.only(self.pipe(start, up, *down, outer=ring(13, 0, 12)))
        rise = self.at(50, 0, 60, bend=20), self.at(50, 0, 120)
        self.fails("reaches 1 mm over the axis of the bend at point 3", self.pipe(start, up, *rise, outer=ring(-15, 0, 12)))
        side = self.at(50, 0, 60, bend=20), self.at(50, 60, 60)
        self.fails("reaches 1 mm over the axis of the bend at point 3", self.pipe(start, up, *side, outer=ring(0, 15, 12)))
        self.only(self.pipe(start, up, *side, outer=ring(0, -15, 12)))

    def test_what_matches_follows_from_where_an_outline_starts(self):
        guide = (ROOT / "docs/design-format.md").read_text().split("### Sections")[1]
        made = self.only(design.read(guide.partition("```json\n")[2].partition("```")[0]))
        self.assertEqual([s["start"] for s in made["sections"][0]["profile"]["outer"]["segments"]], [[-10, -10], [10, -10], [10, 10], [-10, 10]])
        self.assertEqual(made["sections"][1], dict(point=[0, 0, 30]))
        # The same corners the other way round, from the same start.
        tilted = corners([5, 5], [5, -5], [-5, -5], [-5, 5])
        made = self.only(self.loft(self.section(0, box(-10, -10, 10, 10)), self.section(20, tilted)))
        self.assertEqual([s["start"] for s in made["sections"][1]["profile"]["outer"]["segments"]], [[-5, 5], [-5, -5], [5, -5], [5, 5]])

    def test_what_a_loft_cannot_be(self):
        square, small = box(-10, -10, 10, 10), box(-5, -5, 5, 5)
        low, high, tip = self.section(0, square), self.section(20, small), dict(point=[0, 0, 40])
        slot = lambda turn, k=1: dict(path=[dict(to=[5 * k, -k]), dict(to=[5 * k, k], center=[5 * k, 0], turn=turn), dict(to=[-5 * k, k]), dict(to=[-5 * k, -k])])
        quarter = dict(path=[dict(to=[5, -1]), dict(to=[6, 0], center=[5, 0], turn="left"), dict(to=[-5, 1]), dict(to=[-5, -1])])
        self.only(self.loft(low, high, tip))
        self.only(self.loft(self.section(0, slot("left")), self.section(9, slot("left", 1.5))))
        for why, bad in (
            ("the sections is not a list of 2 or more", self.loft(low)),
            ("only the first or the last section can be a point", self.loft(low, dict(point=[0, 0, 10]), high)),
            ("from a point to a point is nothing", self.loft(tip, dict(point=[0, 0, 50]))),
            ("section 1 has 2 regions, and has to have one", self.loft(low | dict(regions=low["regions"] * 2), high)),
            ("sections 1 and 2 have 1 and 0 holes", self.loft(self.section(0, square, small), high)),
            ("sections 1 and 2 do not match: one is a point, and the other has a hole", self.loft(self.section(0, square, small), tip)),
            ("have outlines of 4 and 3 parts", self.loft(low, self.section(20, corners([0, 0], [5, 0], [0, 5])))),
            ("have outlines of 4 and 1 parts", self.loft(low, self.section(20, ring(0, 0, 5)))),
            ("do not match at part 2: a line goes to a line", self.loft(low, self.section(20, slot("left")))),
            ("do not match at part 2: a line goes to a line", self.loft(self.section(0, slot("left")), self.section(20, slot("right")))),
            ("do not match at part 2: a line goes to a line", self.loft(self.section(0, slot("left")), self.section(20, quarter))),
            ("section 2 is not wholly in front of section 1", self.loft(high, low)),
            ("section 2 is not wholly in front of section 1", self.loft(low, self.section(4, small, x=[4, 0, 3]))),
            ("section 3 is not wholly in front of section 2", self.loft(low, high, dict(point=[0, 0, 20]))),
        ):
            with self.subTest(why):
                self.fails(why, bad)
        # It leans, and still all of it is in front.
        self.only(self.loft(low, self.section(12, small, x=[4, 0, -3])))

    def test_steps_on_faces(self):
        rib = dict(id="rib", type="extrude_to_face", operation="join", needs=["block"], face=self.SIDE) | {"from": "0 - 1"}
        rib["sketch"] = dict(frame=dict(origin=[60, 0, 0], x=[0, 1, 0], y=[0, 0, 1]), regions=[dict(outer=box(1, 1, 5, 5))])
        made = self.only(self.BLOCK, rib)
        self.assertEqual({k: made[k] for k in ("type", "name", "operation", "from", "face")}, {"type": "extrude_to_face", "name": "rib", "operation": "join", "from": -1.0, "face": self.SIDE})
        edge = dict(type="through", point=[30, 10, 10])
        lead = dict(id="lead", type="unequal_chamfer", needs=["block"], distance=3, faces=[self.TOP], edges=[edge])
        self.assertEqual(self.only(self.BLOCK, lead | dict(other=1)), dict(type="unequal_chamfer", name="lead", distance=3.0, other=1.0, faces=[self.TOP], edges=[edge]))
        self.assertEqual(self.only(self.BLOCK, lead | dict(angle=30))["angle"], float(design.PI / 6))
        lean = dict(id="lean", type="draft", needs=["block"], angle=-3, plane=dict(point=[0, 0, 5], normal=[0, 0, 2]), faces=[self.SIDE])
        plane = dict(origin=[0.0, 0.0, 5.0], normal=[0.0, 0.0, 1.0])
        self.assertEqual(self.only(self.BLOCK, lean), dict(type="draft", name="lean", angle=float(-design.PI / 60), plane=plane, faces=[self.SIDE]))
        for why, bad in (
            ("rib comes first, and there is nothing yet to change", [rib | dict(operation="new", needs=[])]),
            ("step rib: needs has to name the steps that make its face", [self.BLOCK, rib | dict(needs=[])]),
            ("step rib: faces are selected by through, extreme", [self.BLOCK, rib | dict(face=dict(type="nearest", point=[0, 0, 0]))]),
            ("step lead: it lacks other", [self.BLOCK, lead]),
            ("step lead: it has other, which is not in the format", [self.BLOCK, lead | dict(other=1, angle=30)]),
            ("step lead: the other distance is 0", [self.BLOCK, lead | dict(other=0)]),
            ("step lead: the angle is 180, and has to be between", [self.BLOCK, lead | dict(angle=180)]),
            ("step lead: the angle has to be above zero", [self.BLOCK, lead | dict(angle=-30)]),
            ("step lead: the faces is not a list of 1", [self.BLOCK, lead | dict(other=1, faces=[])]),
            ("step lean: the angle is 0, and has to be between", [self.BLOCK, lean | dict(angle=0)]),
            ("step lean: the angle is -90, and has to be between", [self.BLOCK, lean | dict(angle=-90)]),
            ("step lean: the faces is not a list of 1", [self.BLOCK, lean | dict(faces=[])]),
            ("step lean: needs has to name the steps that make its faces", [self.BLOCK, lean | dict(needs=[])]),
        ):
            with self.subTest(why):
                self.fails(why, *bad)
        # What a pattern can name.
        row = lambda *of: dict(id="row", type="linear_pattern", of=list(of), along=[dict(step=[0, 6, 0], count=2)])
        self.only(self.BLOCK, rib, row("rib"))
        self.only(self.loft(self.section(0, box(0, 0, 9, 9)), self.section(9, box(1, 1, 8, 8))), row("loft"))
        for name, bad in ("rib", rib | dict(face=self.TOP)), ("rib", rib | dict(operation="intersect")), ("lead", lead | dict(other=1)), ("lean", lean):
            with self.subTest(name):
                self.fails(f"of names {name}, and only these", self.BLOCK, bad, row(name))


class Examples(unittest.TestCase):
    # Of every history, before and after each edit. Another machine or another Python gives the same.
    BYTES = {
        "bearing-block": "b81987a530cb580063b85c729e2d700cbaeccae81aa3b31897194d366da3fd9b",
        "cast-stand": "c45d76fef67b0bbce2c56109650d2127bcbad90bd2840c1421cb268bd9741f3b",
        "coolant-pipe": "a07d1fd4616ac6440a1294a0beb0ac868d6116697e958b96128eb297ad1d81d8",
        "feed-hopper": "7cf399ff7732be4e61b68f9a31e1014f23969dfe241db9789e2e3c8fafbd1a5e",
        "pipe-flange": "fa2f06ff6fe5b50852a2c2468669caef5f59c30c82e2b9eaed51a1d9a8560b35",
        "sensor-housing": "1b8b848277003230097f39926fd57c40d02acdb81cd340c5068751376394a793",
        "turned-lever": "83b8d4e3a4cda02dc8ddccc78b3ccfe2e84e063c405a7667b286d48457b44981",
    }

    def test_the_same_design_gives_the_same_bytes(self):
        for name, doc in EXAMPLES.items():
            with self.subTest(name):
                straight = [e["id"] for e in doc["edits"] if "direct" in e]
                made = lambda doc: b"".join(encode(h) for h in [*design.check(doc), *(design.direct(doc, e) for e in straight)])
                found = made(doc)
                self.assertEqual(hashlib.sha256(found).hexdigest(), self.BYTES[name])
                # Neither the order of the names nor another way of writing a number matters.
                other = json.loads(json.dumps(doc, sort_keys=True).replace('"value": 80,', '"value": 80.0,'))
                self.assertEqual(made(other), found)

    def test_the_example_in_the_guide(self):
        guide = (ROOT / "docs/design-format.md").read_text()
        found = design.check(design.read(guide.partition("```json\n")[2].partition("```")[0]))
        self.assertEqual([len(h["features"]) for h in found], [2, 2, 1])

    def test_the_command(self):
        def run(*words):
            command = [sys.executable, "-B", ROOT / "tools/design.py", ROOT / "fixtures/designs/bearing-block.json", *words]
            return subprocess.run(command, capture_output=True, text=True)

        self.assertEqual(run("--check").stdout, "bearing-block: 4 steps and 6 edits are sound\n")
        made = json.loads(run("--edit", "bigger-bore", "--edit", "fill-shaft").stdout)
        self.assertEqual((made["id"], len(made["features"])), ("bearing-block--bigger-bore--fill-shaft", 3))
        made = json.loads(run("--edit", "bigger-bore", "--edit", "taller", "--direct").stdout)
        self.assertEqual((made["id"], len(made["features"])), ("bearing-block--bigger-bore--taller", 5))
        self.assertEqual((made["features"][4]["by"], made["features"][1]["profiles"][0]["profile"]["outer"]["segments"][0]["radius"]), ([0, 0, 10], 12))
        self.assertEqual(run("--direct").stderr, "design: --direct needs an edit\n")
        bad = run("--edit", "fill-shaft", "--edit", "fill-shaft")
        self.assertEqual((bad.returncode, bad.stdout), (1, ""))
        self.assertEqual(bad.stderr, "design: edit fill-shaft: it removes 'shaft', and there is no such step\n")

    @unittest.skipUnless(ADAPTERS, "needs an adapter")
    def test_kernels_build_the_examples(self):
        for adapter in ADAPTERS:
            for name, doc in EXAMPLES.items():
                straight = {e["id"]: design.direct(doc, e["id"]) for e in doc["edits"] if "direct" in e}
                for edit, history in all_of(doc).items():
                    size = (design.edited(doc, edit) if edit else doc)["dimensions"]
                    wanted = expected(name, {k: v["value"] for k, v in size.items()}, edit)
                    # Done to the design and done to the finished part, it is the same. Faces on one surface are one from
                    # version 2 on, so both are asked for in the same version.
                    if edit in straight:
                        history = history | dict(format=straight[edit]["format"])
                    kinds = []
                    for made in filter(None, (history, straight.get(edit))):
                        asked = dict(protocol="lupabench/1", op="replay", id=made["id"], history=made, options=dict(mesh=False, deflection=0.1))
                        with self.subTest(adapter=adapter.name, part=made["id"], direct=made is not history):
                            done = subprocess.run([adapter], input=json.dumps(asked).encode(), capture_output=True, check=True)
                            answer = json.loads(done.stdout)
                            self.assertEqual(answer["status"], "ok", answer)
                            self.assertTrue(answer["body"]["valid"], answer["body"])
                            self.assertLess(abs(answer["body"]["volume"] / wanted - 1), 1e-9)
                            kinds.append(answer["body"]["face_kinds"])
                            self.assertEqual(kinds[0], kinds[-1])


if __name__ == "__main__":
    unittest.main()
