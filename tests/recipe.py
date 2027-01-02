"""The recipe checker: it finds the mistakes of a compiler, and it says so when it cannot tell.

    python3 -B tests/recipe.py"""

from collections import Counter
import copy
from decimal import Decimal, localcontext
from fractions import Fraction
import importlib.util
import itertools
import json
import math
from pathlib import Path
import random
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import blends
import corners
import crossings
import design
import features
import intelligence
import landmarks
import live
import meets
import mistakes
import precision
import profiles
import recipe
import shapes
import shells
import solid
import steps
import suites
from recipe import Body, compare

# The examples, the formulas for them and some short forms are in the tests of the compiler.
SPEC = importlib.util.spec_from_file_location("designs", ROOT / "tests/design.py")
designs = importlib.util.module_from_spec(SPEC)
# They take the words of the command line for adapters.
with patch.object(sys, "argv", sys.argv[:1]):
    SPEC.loader.exec_module(designs)
box, one, ring, step = designs.box, designs.one, designs.ring, designs.step

BLOCK = step("block", "new", box(0, 0, 20, 20))


def example(name):
    return json.loads((ROOT / f"fixtures/designs/{name}.json").read_text())


def variants():
    """Each example before and after each edit: its name, the edit, the steps, and the compiled history."""
    for name, doc in designs.EXAMPLES.items():
        for edit, history in designs.all_of(doc).items():
            yield name, edit, steps.design(example(name), [edit] if edit else []), history


VARIANTS = list(variants())


def status(asked, history):
    """0 if the checker lets this history pass, 1 if it shows a mistake, and 2 if it cannot tell."""
    try:
        found = compare(asked, steps.history(history))
    except ValueError:
        # It is not even a history.
        return 1
    return recipe.told(found, [step["id"] for step in asked])[1]


def both(doc):
    """What comes out for the history that the compiler makes now."""
    return compare(steps.design(doc), steps.history(design.history(doc)))


def edges(name, kind="fillet", size=2, *selectors):
    """A fillet or a chamfer of the block."""
    size = {"radius" if kind == "fillet" else "distance": size}
    return dict(id=name, type=kind, needs=["block"], edges=list(selectors or [dict(type="all")])) | size


def upright(u, v):
    return dict(type="through", point=[u, v, 5])


class Same(unittest.TestCase):
    def test_the_examples(self):
        for name, edit, asked, history in VARIANTS:
            with self.subTest(name, edit=edit):
                found = compare(asked, steps.history(history))
                self.assertEqual(found, dict(other=None, wrong=[], idle=[], hidden=[], open=[]))
                doc = example(name)
                size = (design.edited(doc, edit) if edit else doc)["dimensions"]
                with patch.object(recipe, "CELLS", 10_000 if edit is None else 4000 if name in ("feed-hopper", "coolant-pipe") else 1000):
                    low, high = recipe.volume(Body(asked))
                self.assertTrue(low < designs.expected(name, {k: v["value"] for k, v in size.items()}, edit) < high)
                # Thin walls have more surface.
                wide = dict([("sensor-housing", (1.08, 1.6)), ("coolant-pipe", (1.08, 1.4)), ("feed-hopper", (1.15, 1.7))]).get(name, (1.05, 1.4))
                self.assertLess(high / low, wide[edit is not None])

    def test_witnesses_and_volumes_of_generated_cases(self):
        with tempfile.TemporaryDirectory() as folder:
            for made, every in (precision, 40), (features, 25):
                command = [sys.executable, "-B", made.__file__, "--output", f"{folder}/{made.__name__}"]
                subprocess.run(command, check=True, capture_output=True)
                for path in sorted(Path(folder, made.__name__).rglob("cases/**/*.json"))[::every]:
                    case = json.loads(path.read_text())
                    with self.subTest(path.stem):
                        found = recipe.witnesses(path)
                        self.assertEqual(found, dict(right=len(case["expected"]["witnesses"])))
                        # A wide range is enough here.
                        with patch.object(recipe, "CELLS", 1000):
                            low, high = recipe.volume(Body(steps.history(case["history"])))
                        self.assertTrue(low < case["expected"]["volume"] < high, (low, case["expected"]["volume"], high))

    def test_a_live_part_is_checked_before_and_after_its_twin(self):
        key = "live-sunk-1-00000027"
        case = json.loads(json.dumps(live.case(key, key, "sunk", 0)))
        before, after = (x["expected"]["witnesses"] for x in (case["start"], case["possible"]))
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder, "case.json")
            path.write_text(json.dumps(case))
            self.assertEqual(recipe.witnesses(path), dict(right=len(before) + len(after)))
            # One wrong point of the part that is there first.
            before[0][1] = not before[0][1]
            path.write_text(json.dumps(case))
            self.assertEqual(recipe.witnesses(path), dict(right=len(before) + len(after) - 1, wrong=1))


# What a compiler could get wrong. Each changes one feature in place, or says that it has nothing to change.


def loops(feature):
    places = feature.get("profiles", []) + [s for s in feature.get("sections", []) if "profile" in s]
    return [loop for p in places for loop in (p["profile"]["outer"], *p["profile"]["holes"])]


def segments(feature, *kinds):
    return [s for loop in loops(feature) for s in loop["segments"] if s["type"] in kinds]


def other_operation(feature):
    if feature.get("operation") not in ("join", "cut"):
        return False
    feature["operation"] = {"join": "cut", "cut": "join"}[feature["operation"]]


def end(share):
    def moved(feature):
        """Not of a cut, which may end anywhere outside."""
        if feature.get("operation") not in ("new", "join") or "to" not in feature or feature["type"] == "revolve" and share > 0:
            return False
        feature["to"] += share * (feature["to"] - feature["from"])

    return moved


def origin(feature):
    """By a hundredth of a micrometre."""
    if "profiles" not in feature or feature["type"] == "revolve":
        return False
    frame = feature["profiles"][-1]["frame"]
    frame["origin"] = [o + 1e-5 * x for o, x in zip(frame["origin"], frame["x"])]


def radius(share):
    def scaled(feature):
        found = segments(feature, "circle")
        if not found:
            return False
        found[-1]["radius"] *= share

    return scaled


def arcs(feature):
    """Turned the other way."""
    found = segments(feature, "arc")
    if not found:
        return False
    found[0]["ccw"] = not found[0]["ccw"]


def no_hole(feature):
    found = [p["profile"] for p in feature.get("profiles", []) if p["profile"]["holes"]]
    if not found:
        return False
    found[0]["holes"].pop()


def no_region(feature):
    if len(feature.get("profiles", [])) < 2:
        return False
    feature["profiles"].pop()


def no_edge(feature):
    if len(feature.get("edges", [])) < 2:
        return False
    feature["edges"].pop()


def blend_size(share):
    def scaled(feature):
        for name in {"radius", "distance"} & {*feature}:
            feature[name] *= share
            return None
        return False

    return scaled


def other_blend(feature):
    if feature["type"] not in ("fillet", "chamfer"):
        return False
    old, new = ("radius", "distance") if feature["type"] == "fillet" else ("distance", "radius")
    feature["type"] = "chamfer" if feature["type"] == "fillet" else "fillet"
    feature[new] = feature.pop(old)


MISTAKES = dict(
    other_operation=other_operation,
    longer=end(1e-6),
    half_as_long=end(-0.5),
    moved=origin,
    diameter_as_radius=radius(2),
    slightly_smaller=radius(1 - 1e-6),
    arcs_turned_round=arcs,
    no_hole=no_hole,
    no_region=no_region,
    no_edge=no_edge,
    larger_blend=blend_size(1.001),
    other_blend=other_blend,
)


class Mistakes(unittest.TestCase):
    def test_a_compiler_that_drops_a_step(self):
        for name, edit, asked, history in VARIANTS:
            for k, feature in enumerate(history["features"]):
                with self.subTest(name, edit=edit, dropped=feature["name"]):
                    rest = [f for f in history["features"] if f is not feature]
                    self.assertEqual(status(asked, history | dict(features=rest)), 1)

    def test_one_that_does_a_step_in_another_way(self):
        for mistake, change in MISTAKES.items():
            tried = 0
            # The edits change little of what this could miss.
            for name, edit, asked, history in VARIANTS:
                for k in range(len(history["features"])):
                    wrong = copy.deepcopy(history)
                    if edit is None and change(wrong["features"][k]) is not False:
                        tried += 1
                        # The neck goes on into the hopper, which gets wider there. So a little more of it changes no part.
                        same = (mistake, name, k) == ("longer", "feed-hopper", 1)
                        with self.subTest(mistake, part=name, step=k):
                            self.assertEqual(status(asked, wrong), 2 if same else 1)
            self.assertGreater(tried, 0, mistake)

    def test_one_that_does_not_apply_an_edit(self):
        plain = {name: history for name, edit, _, history in VARIANTS if edit is None}
        for name, edit, asked, _ in VARIANTS:
            if edit:
                with self.subTest(name, edit=edit):
                    self.assertEqual(status(asked, plain[name]), 1)

    def test_one_that_changes_the_order(self):
        cut = step("cut", "cut", ring(10, 10, 4)) | {"from": -1, "to": 30}
        boss = step("boss", "join", ring(10, 10, 8)) | {"from": 5, "to": 20}
        first, second = (one(BLOCK, *rest) for rest in ([cut, boss], [boss, cut]))
        self.assertEqual(status(steps.design(first), design.history(first)), 0)
        self.assertEqual(status(steps.design(first), design.history(second)), 1)


def moved(doc, x):
    """The same design far from the origin."""
    doc = copy.deepcopy(doc)
    for made in doc["steps"]:
        if "sketch" in made:
            made["sketch"]["frame"] = designs.FRAME | dict(origin=[x, 0, 0])
    return doc


class Small(unittest.TestCase):
    """What is small beside the part, or beside how far it is from the origin."""

    def test_a_tiny_step_that_is_dropped_added_or_moved(self):
        block = step("block", "new", box(0, 0, 10, 10))
        corner = lambda x: step("corner", "cut", box(x, x, 20, 20)) | {"from": x, "to": 20}
        for x in (9.99, 9.9999):
            with self.subTest(x):
                plain, cut, other = (design.history(one(block, *more)) for more in ([], [corner(x)], [corner(x + 1e-7)]))
                self.assertEqual(status(steps.design(one(block, corner(x))), cut), 0)
                self.assertEqual(status(steps.design(one(block, corner(x))), plain), 1)
                self.assertEqual(status(steps.design(one(block)), cut), 1)
                self.assertEqual(status(steps.design(one(block, corner(x))), other), 1)

    def test_one_tiny_region_of_a_step(self):
        cut = step("cuts", "cut", box(9.99, 9.99, 20, 20)) | {"from": 9.99, "to": 20}
        cut["sketch"] = dict(frame=designs.FRAME, regions=[dict(outer=ring(5, 5, 2)), *cut["sketch"]["regions"]])
        doc = one(step("block", "new", box(0, 0, 10, 10)), cut)
        history = design.history(doc)
        self.assertEqual(status(steps.design(doc), history), 0)
        history["features"][1]["profiles"].pop()
        self.assertEqual(status(steps.design(doc), history), 1)

    def test_one_of_two_tiny_places(self):
        """The cut takes a corner off two blocks, and the history has it end between them."""
        far = step("far", "join", box(0, 0, 10, 10)) | {"from": 30, "to": 40}
        cut = step("cut", "cut", box(9.999, 9.999, 20, 20)) | {"from": -5, "to": 50}
        doc = one(step("block", "new", box(0, 0, 10, 10)), far, cut)
        history = design.history(doc)
        self.assertEqual(status(steps.design(doc), history), 0)
        history["features"][2]["to"] = 20.0
        self.assertEqual(status(steps.design(doc), history), 1)

    def test_a_number_that_no_point_can_show(self):
        """The least change of a number is never the same history."""
        asked, history = next((asked, history) for name, _, asked, history in VARIANTS if name == "pipe-flange")
        for change in ("to", "from"):
            wrong = copy.deepcopy(history)
            wrong["features"][0][change] = math.nextafter(wrong["features"][0][change], 1)
            self.assertEqual(status(asked, wrong), 2, change)

    def test_what_changes_no_part(self):
        """A history says some things twice, and a kernel can go by either. Its outlines go a certain way round."""

        def radius(profile, by):
            arc = next(s for s in profile["profile"]["outer"]["segments"] if s["type"] == "arc")
            arc["radius"] = by(arc["radius"])

        def across(profile, by):
            profile["frame"]["z"] = [by(c) for c in profile["frame"]["z"]]

        def outer(profile, _):
            profile["profile"]["outer"]["segments"] = design.back(profile["profile"]["outer"]["segments"])

        def hole(profile, _):
            profile["profile"]["holes"][0]["segments"] = design.back(profile["profile"]["holes"][0]["segments"])

        half = dict(path=[dict(to=[5, 0], center=[0, 0], turn="right"), dict(to=[-5, 0])])
        part = step("part", "new", half)
        part["sketch"]["regions"][0]["holes"] = [ring(0, 2, 1)]
        doc = one(part)
        asked, history = steps.design(doc), design.history(doc)
        self.assertEqual(status(asked, history), 0)
        little = lambda c: c + 5e-7, lambda c: math.nextafter(c, 9)
        for change, by in *itertools.product((radius, across), little), (outer, None), (hole, None):
            with self.subTest(change.__name__):
                wrong = copy.deepcopy(history)
                change(wrong["features"][0]["profiles"][0], by)
                self.assertEqual(status(asked, wrong), 2)

    def test_numbers_that_a_root_leaves(self):
        """Next to the middle between two numbers, or to a limit, one digit of a root decides. Both have the same."""
        r, e = "1.00000000000000011102230246251565404236316680908203125", "0.0000000000000000000000001"
        arc = dict(path=[dict(to=[r, e]), dict(to=[e, r], center=[0, 0], turn="left")])
        turned = step("part", "new", box(8, 0, 9, 2)) | dict(type="revolve", axis=dict(point=["sqrt(2) * 5", 0], direction=[0, 1]))
        turned["sketch"]["frame"] = dict(origin=[-5, -5, 0], x=[1, 1, 0], y=[-1, 1, 0])
        nothing = "3 * sqrt(2 / 9) - sqrt(2)"
        for made in (
            step("part", "new", arc),
            turned | {"to": 90},
            turned | {"from": -180, "to": f"180 - 0.000001 + {nothing}"},
            turned | {"from": -180, "to": f"180 - 0.000001 - ({nothing})"},
            BLOCK | {"to": f"{r} + 0.{'0' * 39}1 + {nothing}"},
            BLOCK | {"to": f"{r} + {nothing}"},
            # The sine is a half but for 60 digits, so its 50th decides, and here it is made large.
            BLOCK | {"to": f"2 + (sin(30.{'0' * 48}3307973372530650) - 0.5) * 1{'0' * 50}"},
            BLOCK | {"to": f"{r} - ({nothing})"},
        ):
            with self.subTest(to=made["to"]):
                asked, history = steps.design(one(made)), design.history(one(made))
                self.assertTrue(recipe.alike(asked[0], steps.history(history)[0]))

    def test_a_thin_part_far_from_the_origin(self):
        body = Body(steps.design(moved(one(step("thin", "new", box(0, 0, 10, 10)) | dict(to=0.000001)), 99980)))
        for ask in (body.side, body.inside):
            self.assertEqual([ask((99985, 5, h * 1e-6)) for h in (-0.1, 0.1, 0.5, 0.9, 1.1)], [False, True, True, True, False])
        low, high = recipe.volume(body)
        self.assertTrue(low <= 1e-4 * (1 + 1e-9) and high >= 1e-4 * (1 - 1e-9), (low, high))

    def test_too_close_to_tell(self):
        body = Body(steps.design(one(BLOCK, step("on_top", "join", box(0, 0, 20, 20)) | {"from": 10, "to": 15})))
        # Where two pieces touch, nothing is certain. A question about one point takes them for closed.
        self.assertIsNone(body.side((5, 5, 10)))
        self.assertIs(body.inside((5, 5, 10)), True)
        self.assertIsNone(body.inside((5, 5, 15)))

    def test_on_the_chord_of_an_arc(self):
        for turn in ("left", "right"):
            half = dict(to=[-1, 0], center=[0, 0], turn=turn)
            outline = dict(path=[half, dict(to=[-1, -2]), dict(to=[1, -2]), dict(to=[1, 0])])
            body = Body(steps.design(one(step("part", "new", outline))))
            # The arc is a roof over the square, or takes a bite out of it.
            for y in (0, 1e-9, -1e-9):
                self.assertIs(body.side((0, y, 1)), turn == "left")
            self.assertIs(body.side((0, -1.5, 1)), True)

    def test_almost_a_full_turn(self):
        turned = step("ring", "new", box(2, 0, 4, 2)) | dict(type="revolve", axis=dict(point=[0, 0], direction=[0, 1]), to=360)
        history = design.history(one(turned))
        wedge = copy.deepcopy(history)
        wedge["features"][0]["to"] -= 5e-10
        self.assertEqual(status(steps.history(wedge), wedge), 0)
        self.assertEqual(status(steps.history(wedge), history), 1)
        self.assertEqual(status(steps.history(history), wedge), 1)
        # The least that can be missing. Nobody can tell on which side of it a point is.
        for start, end in (0, math.nextafter(math.tau, 0)), (-math.pi, math.nextafter(math.pi, 0)):
            least = copy.deepcopy(history)
            least["features"][0].update({"from": start, "to": end})
            side = math.copysign(3, math.cos(start))
            self.assertIsNone(Body(steps.history(least)).side((side, 1, math.copysign(9e-16, side))))
        # Wherever a whole turn starts, nothing is missing.
        for k in range(-3600, 1):
            start, end = (float((k / Fraction(10) + turn) * steps.PI / 180) for turn in (0, 360))
            self.assertTrue(recipe.solid.whole(start, end))
        self.assertIs(Body(steps.history(history)).side((3, 1, 1.33e-15)), True)
        # And nobody can tell whether there are edges along it.
        for gap, clear in (0, True), (1e-15, False), (1e-10, False), (1e-7, True):
            edge = copy.deepcopy(history)
            edge["features"][0]["to"] -= gap
            edge["features"].append(dict(type="fillet", name="edges", radius=0.1, edges=[dict(type="all")]))
            body = Body(steps.history(edge))
            self.assertIs(body.side((3, 1.99, 1e-4)), (gap == 0) if clear else None, gap)
            self.assertIs(body.side((-3, 1.99, 0)), True)
        # In the middle of what is missing.
        middle = (3 * math.cos(-2.5e-10), 1, -3 * math.sin(-2.5e-10))
        self.assertIs(Body(steps.history(wedge)).side(middle), False)
        self.assertIs(Body(steps.history(history)).side(middle), True)

    def test_a_tiny_blend_far_from_the_origin(self):
        for x, size, clear in (0, 9e-6, True), (99980, 0.001, True), (99980, 9e-6, False):
            with self.subTest(x, size=size):
                doc = moved(one(BLOCK, edges("round", "fillet", size, upright(x, 0))), x)
                found = both(doc)
                self.assertEqual((found.get("problem"), found["idle"]), (None, []))
                self.assertEqual((found["hidden"], found["open"]), ([], []) if clear else (["round"], ["round"]))
                self.assertEqual(recipe.told(found, ["block", "round"])[1], 0 if clear else 2)

    def test_a_blend_does_not_reach_over_a_gap(self):
        """Two blends meet at the wall of a narrow slot. On its other side nothing changes."""
        slot = step("slot", "cut", box(9, -1, 11, 10)) | {"from": -1, "to": 21}
        for kind in "fillet", "chamfer":
            both = edges("both", kind, 1, dict(type="through", point=[5, 0, 10]), upright(9, 0))
            body = Body(steps.design(one(BLOCK, slot, both)))
            for spot in (8.5, 0.05, 9.95), (8.95, 0.05, 5):
                self.assertIs(body.side(spot), False)
            for spot in (11.05, 0.05, 9.95), (11.05, 0.05, 5):
                self.assertIs(body.side(spot), True)

    def test_a_thin_bore(self):
        """It cannot be told from rounding, so on the axis nothing is certain."""
        for least in (0, 1e-10):
            ring = step("ring", "new", box(least, 0, 4, 2)) | dict(type="revolve", axis=dict(point=[0, 0], direction=[0, 1]), to=360)
            body = Body(steps.design(moved(one(ring), 99980)))
            self.assertIsNone(body.side((99980, 1, 0)))
            self.assertIs(body.side((99980.001, 1, 0)), True)


class Steps(unittest.TestCase):
    """Does every step change the part, and can it be done?"""

    def idle(self, *more):
        found = both(one(BLOCK, *more))
        self.assertIsNone(found["other"])
        return found["idle"], found["hidden"]

    def test_a_step_that_does_nothing(self):
        cut = step("beside", "cut", box(30, 0, 40, 10))
        self.assertEqual(self.idle(cut), (["beside"], []))
        self.assertEqual(self.idle(step("within", "join", ring(10, 10, 5)) | {"from": 1, "to": 9}), (["within"], []))
        around = step("around", "intersect", box(-1, -1, 21, 21)) | {"from": -1, "to": 11}
        self.assertEqual(self.idle(around), (["around"], []))
        # Where it touches a face of the block, a search has no end.
        self.assertEqual(self.idle(step("touching", "cut", box(20, 0, 30, 20))), ([], ["touching"]))
        self.assertEqual(self.idle(step("within", "join", ring(10, 10, 5))), ([], ["within"]))
        # The next step takes all of it away again.
        self.assertEqual(self.idle(step("ear", "join", box(20, 5, 25, 15)), step("off", "cut", box(20, 0, 30, 20))), ([], ["ear"]))

    def test_a_step_that_does_little(self):
        # A large cylinder that takes a sliver off a corner, 0.01 mm deep.
        far = 20 + (50 - 0.01) / math.sqrt(2)
        self.assertEqual(self.idle(step("sliver", "cut", ring(far, far, 100)) | {"from": -40, "to": 40}), ([], []))
        self.assertEqual(self.idle(step("skin", "cut", box(-5, 0, 0.0001, 20))), ([], []))
        self.assertEqual(self.idle(step("inside", "intersect", box(0, 0, 19.999, 20))), ([], []))
        corner = designs.corners([-1, -1], [21, -1], [21, 18.999], [18.999, 21], [-1, 21])
        self.assertEqual(self.idle(step("corner", "intersect", corner) | {"from": -1, "to": 11}), ([], []))

    def test_a_blend_that_cannot_be(self):
        for wrong, words in [
            (edges("round", "fillet", 2, upright(10, 0)), "edge"),
            (edges("round", "fillet", 21, upright(0, 0)), ""),
            (edges("bevel", "chamfer", 21, upright(0, 0)), ""),
        ]:
            with self.subTest(wrong):
                found = both(one(BLOCK, wrong))
                self.assertIn("the recipe asks for the impossible", found["problem"])
                self.assertIn(words, found["problem"])
                self.assertEqual(recipe.told(found, [])[1], 1)

    def test_what_is_not_decided_does_not_pass(self):
        # A notch with a chamfer on all edges. No rule says what it is where convex and hollow edges meet.
        notch = step("notch", "cut", box(10, 10, 30, 30)) | {"from": 5, "to": 30}
        doc = one(BLOCK, notch, edges("round", "chamfer", 1))
        # It is the same part, whatever it is, and every step shows somewhere.
        found = both(doc)
        self.assertEqual(found, dict(other=None, wrong=[], idle=[], hidden=[], open=["round"]))
        self.assertIn("step round makes is not decided everywhere", recipe.told(found, ["block", "notch", "round"])[0])
        # Which of the two edges is meant is not clear, so nothing about this step is.
        vague = edges("last", "chamfer", 1, dict(type="extreme", direction=[1, 0, 0]))
        found = both(one(BLOCK, notch, edges("round", "chamfer", 1), vague))
        self.assertEqual((found["idle"], found["hidden"][-1]), ([], "last"))
        self.assertEqual(recipe.told(found, ["block", "notch", "round", "last"])[1], 2)
        body = Body(steps.design(doc))
        self.assertIsNone(body.inside((10.1, 10.1, 9.9)), body.value((10.1, 10.1, 9.9)))
        # Far from there all is clear.
        self.assertIs(body.inside((3, 3, 3)), True)
        self.assertIs(body.inside((0.1, 0.1, 5)), False)


class Blends(unittest.TestCase):
    """What the generated cases do not have. Three kernels agreed with these, and the formulas are short."""

    def body(self, *made):
        doc = one(*made)
        self.assertEqual(recipe.told(both(doc), [])[1], 0)
        return Body(steps.design(doc))

    def check(self, body, volume):
        low, high = recipe.volume(body)
        self.assertTrue(low < volume < high, (low, volume, high))
        self.assertLess(high / low, 1.05)

    def test_a_slanted_end(self):
        """The face that ends the edge ends the blend too."""
        wedge = step("wedge", "new", designs.corners([0, 0], [30, 0], [0, 30]))
        for kind in ("chamfer", "fillet"):
            blend = edges("blend", kind, 4, dict(type="through", point=[15, 0, 0])) | dict(needs=["wedge"])
            body = self.body(wedge, blend)
            self.assertEqual(body.zones(), [])
            # The slanted face is at x = 30 - y. Near it, the blend goes on right up to it.
            self.assertIs(body.inside((28.9, 0.5, 0.6)), False)
            self.assertIs(body.inside((28.9, 0.5, 4.1)), True)
            self.assertIs(body.inside((26.4, 3.5, 0.6)), True)
            if kind == "chamfer":
                # What it takes is as long as 30 - y at each y.
                self.check(body, 30 * 30 / 2 * 10 - (30 * 4 * 4 / 2 - 4**3 / 6))

    def test_a_tangent_outline_has_no_ends(self):
        slot = dict(path=[dict(to=[30, 0]), dict(to=[30, 20], center=[30, 10], turn="left"), dict(to=[0, 20]), dict(to=[0, 0])])
        body = self.body(
            step("slot", "new", slot),
            edges("blend", "fillet", 3, dict(type="through", point=[15, 0, 10])) | dict(needs=["slot"]),
        )
        self.assertEqual(body.zones(), [])
        # Along both lines and the half circle.
        self.assertIs(body.inside((39.7, 10, 9.7)), False)
        self.assertIs(body.inside((15, 19.7, 9.7)), False)
        self.assertIs(body.inside((0.3, 10, 9.7)), True)

    def test_two_blends_on_one_wall(self):
        """One rounds its upper edge and one fills its foot, so they are on different sides of it."""
        pocket = step("pocket", "cut", box(5, 5, 15, 15)) | {"from": 4, "to": 20}
        wall = [dict(type="through", point=[10, 5, h]) for h in (4, 10)]
        self.assertNotIn("problem", both(one(BLOCK, pocket, edges("low", "chamfer", 2.9, *wall))))
        found = both(one(BLOCK, pocket, edges("high", "chamfer", 3.1, *wall)))
        self.assertIn("two blends run into each other", found["problem"])

    def test_blends_that_meet_at_a_corner(self):
        """Each takes more than half of what the other one is on."""
        body = self.body(BLOCK, edges("both", "chamfer", 6, upright(0, 0), dict(type="through", point=[10, 0, 10])))
        self.assertEqual(body.zones(), [])
        for spot, inside in (((0.5, 5, 3), False), ((10, 3, 7.5), False), ((0.5, 6, 3), True), ((10, 3, 6.5), True)):
            self.assertIs(body.side(spot), inside)
        # One of them leaves next to nothing of the top edge, at its end.
        for wide, clear in (3, True), (2.000000001, None), (1.9, False):
            two = edges("two", "chamfer", 2, *(dict(type="through", point=p) for p in ([0, 0, 5], [wide / 2, 0, 10])))
            found = both(one(step("block", "new", box(0, 0, wide, 20)), two))
            with self.subTest(wide):
                self.assertEqual("problem" in found, clear is False, found)
        # Three of them, which leave 1 mm of an edge, almost nothing, nothing, or less than that. Only the last is impossible.
        for wide, clear in (5, True), (4.000000001, None), (4, None), (3.99999, False):
            top = edges("top", "chamfer", 2, *(dict(type="through", point=p) for p in ([0, 0, 5], [wide, 0, 5], [wide / 2, 0, 10])))
            found = both(one(step("block", "new", box(0, 0, wide, 20)), top))
            with self.subTest(wide):
                self.assertEqual("problem" in found, clear is False, found)
        with self.assertRaisesRegex(recipe.blends.Impossible, "run into each other"):
            Body(steps.design(one(BLOCK, edges("both", "chamfer", 6, *(dict(type="through", point=[10, 0, h]) for h in (0, 10))))))

    def test_blends_that_run_into_each_other_at_one_end(self):
        """The edges do not meet, and the face between them gets narrower."""
        wedge = step("wedge", "new", designs.corners([0, 0], [20, 0], [20, 3], [0, 20]))
        two = [dict(type="through", point=[10, y, 10]) for y in (0, 11.5)]
        for size, unclear in (1, []), (2, ["two"]):
            found = both(one(wedge, edges("two", "chamfer", size, *two) | dict(needs=["wedge"])))
            self.assertEqual((found.get("problem"), found.get("open")), (None, unclear))

    def test_an_arc_that_is_too_small(self):
        """The ball touches the earlier fillet from inside, so it is no larger. Kernels could leave the arc out, but that is refused."""
        top = dict(type="face", direction=[0, 0, 1])
        for size, clear in (1, True), (0.99, True), (1 + 1e-7, None), (1.001, False), (2, False):
            found = both(one(BLOCK, edges("upright", "fillet", 1, upright(0, 0)), edges("top", "fillet", size, top)))
            with self.subTest(size):
                self.assertEqual(found.get("problem", "too large" * (clear is False)).count("too large"), clear is False, found)
                self.assertEqual(found.get("open", []), ["top"] if clear is None else [])


def point(*spot):
    return dict(type="through", point=[*spot])


NOTCH = step("notch", "cut", box(10, 10, 30, 30)) | {"from": 5, "to": 30}
BOSS = step("boss", "join", box(5, 5, 12, 12)) | {"from": 10, "to": 16}


class Nearby(unittest.TestCase):
    """A blend is worked out from what is near it, and what one body worked out serves the next. Neither changes what comes out."""

    # A long bar. The blend starts from a box around one point of its edge, and has to find out that the edge goes on, over a slot, to a boss
    # that stands on it.
    BAR = [step("block", "new", box(0, 0, 200, 20)), step("slot", "cut", box(120, 5, 124, 15)) | {"from": 5, "to": 20},
           step("boss", "join", box(150, 0, 160, 20)) | {"from": 5, "to": 30}]

    def spots(self, body):
        draw = random.Random(3)
        return [p for piece in body.pieces() for p in draw.sample(recipe.close(piece, draw), 6)]

    def test_the_whole_body_gives_the_same(self):
        bar = one(*self.BAR, edges("round", "fillet", 1, point(20, 0, 10)))
        first = [design.read((ROOT / f"designs/{name}.json").read_text()) for name in ("clevis", "jar-lid", "welding-neck-flange", "pillow-block")]
        docs = [steps.design(doc) for doc in (bar, *first)] + [asked for _, edit, asked, _ in VARIANTS if edit is None]
        seen = 0
        for asked in docs:
            for k, step_ in enumerate(asked):
                if step_["type"] not in ("fillet", "chamfer"):
                    continue
                before = Body(asked[:k])
                near, boxes = blends.nearby(before, step_)
                if boxes is None:
                    continue
                seen += 1
                whole = blends.made(before, step_)
                with self.subTest(step_["id"]):
                    self.assertEqual(len(near.chosen), len(whole.chosen))
                    self.assertEqual(sorted(e.high - e.low for e in near.chosen), sorted(e.high - e.low for e in whole.chosen))
                    after = Body(asked[: k + 1])
                    for p in self.spots(after):
                        far = before.value(p)
                        a, b = near.apply(p, far), whole.apply(p, far)
                        self.assertEqual(a > 0, b > 0, p)
        self.assertGreater(seen, 8)

    def test_an_edge_that_goes_on(self):
        """The bar is rounded up to the boss, and not behind it."""
        body = Body(steps.design(one(*self.BAR, edges("round", "fillet", 1, point(20, 0, 10)))))
        for x, inside in (0.5, False), (20, False), (122, False), (149.9, False), (155, True), (160.1, True), (199, True):
            self.assertIs(body.side((x, 0.1, 9.9)), inside, x)

    def test_a_blend_that_is_smaller_than_what_a_point_names(self):
        """Two edges are so close together that one point names both. That is refused, also if the blend cannot reach the other one."""
        for apart, clear in (5e-7, False), (5e-6, True):
            block = step("block", "new", designs.corners([apart, 0], [20, 0], [20, 20], [0, 20], [0, apart]))
            asked = steps.design(one(block, edges("round", "fillet", 4e-8, point(apart, 0, 5))))
            with self.subTest(apart):
                if clear:
                    self.assertTrue(Body(asked).inside((10, 10, 5)))
                    continue
                for work in (lambda: Body(asked), lambda: blends.made(Body(asked[:1]), asked[1])):
                    with self.assertRaisesRegex(blends.Impossible, "several edges go through the point"):
                        work()

    def test_one_body_like_another(self):
        """The parts of each example before and after its edits, and what a compiler makes of them."""
        made = 0
        for name in designs.EXAMPLES:
            like = Body([])
            with patch.object(blends, "nearby", side_effect=blends.nearby) as nearby:
                for part, edit, asked, history in VARIANTS:
                    if part != name:
                        continue
                    mine = Body(asked, like)
                    before = nearby.call_count
                    # The same steps, written by someone else.
                    named = [step_ | dict(id=ours["id"]) for step_, ours in zip(steps.history(history), asked, strict=True)]
                    Body([dict(reversed(step_.items())) for step_ in named], like)
                    self.assertEqual(nearby.call_count, before)
                    fresh = Body(asked)
                    made += nearby.call_count - before
                    with self.subTest(name, edit=edit):
                        self.assertEqual(mine.size, fresh.size)
                        for p in self.spots(fresh):
                            self.assertEqual(mine.value(p), fresh.value(p))
                    nearby.reset_mock()
        self.assertGreater(made, 8)

    def test_what_a_body_takes_over(self):
        """A blend, unless what is near it has changed. A bore at the other end has not. The first part and the last one count."""
        bore = lambda x: step("bore", "cut", ring(x, 10, 2)) | {"from": -1, "to": 11}
        doc = lambda x, size=1: steps.design(one(*self.BAR[:1], bore(x), edges("round", "fillet", size, dict(type="through", point=[0, 0, 5]))))
        like = Body(doc(150))
        with patch.object(blends, "nearby", side_effect=blends.nearby) as nearby:
            for x, size, calls in (160, 1, 0), (150, 2, 1), (5, 1, 1), (5, 1, 0), (150, 1, 0), (6, 1, 1), (5, 1, 1), (150, 1, 0):
                nearby.reset_mock()
                body = Body(doc(x, size), like)
                self.assertEqual(nearby.call_count, calls, (x, size))
                fresh = Body(doc(x, size))
                for p in self.spots(fresh):
                    self.assertEqual(body.value(p), fresh.value(p))

    def test_an_edge_is_cut_only_by_faces(self):
        """The sides of a boss in the middle go on past it, but not as faces. Where it stands at the edge they end it."""
        block, *_ = self.BAR
        boss = lambda low: step("boss", "join", box(150, low, 160, 20)) | {"from": 5, "to": 30}
        for low, parts in (8, [(0, 200)]), (0, [(0, 150), (160, 200)]):
            found = blends.Edges(Body(steps.design(one(block, boss(low)))))
            mine = lambda curve: not curve.round and all(math.dist(curve.place(t)[1:], (0, 10)) < 1e-9 for t in (0, 1))
            place = lambda edge: tuple(sorted(round(edge.curve.place(t)[0], 6) for t in (edge.low, edge.high)))
            with self.subTest(low):
                self.assertEqual(sorted(place(edge) for edge in found.known if mine(edge.curve)), parts)
                self.assertEqual(sum(mine(curve) for curve, *_ in found.spans), 2 * len(parts) - 1)
        # On a disc the box of the round edge holds the boss.
        for low, parts in (-5, 1), (10, 2):
            disc = step("block", "new", ring(0, 0, 40))
            found = blends.Edges(Body(steps.design(one(disc, step("boss", "join", box(low, -5, low + 10, 5)) | {"from": 5, "to": 30}))))
            mine = lambda curve: curve.round and abs(curve.place(0)[2] - 10) < 1e-9 and abs(curve.spot[0] - 20) < 1e-9
            with self.subTest(low):
                self.assertEqual([edge.whole for edge in found.known if mine(edge.curve)], [parts == 1])
                self.assertLessEqual(sum(mine(curve) for curve, *_ in found.spans), 2 * parts)


class Corners(unittest.TestCase):
    """Where fillets meet, end, or use up a face, worked out by hand from the protocol."""

    def body(self, *made, zones=0):
        body = Body(steps.design(one(*made)))
        self.assertEqual(len(body.zones()), zones)
        return body

    def on(self, body, spot, out, near=1e-9):
        """The surface goes through a point, and `out` is the way out of the part there."""
        for k in (1, -1):
            place = solid.at(spot, (k * near, solid.unit(out)))
            self.assertIs(body.inside(place), k < 0, (spot, k, body.value(place)))

    def alike(self, short, long):
        """Every point near a fillet is decided in both, and alike."""
        draw = random.Random(1)
        spots = [p for piece in short.pieces() + long.pieces() for p in recipe.close(piece, draw)] + list(recipe.scattered(long, draw))
        for spot in spots:
            self.assertIs(short.side(spot), long.side(spot), spot)

    def fails(self, words, *made):
        with self.assertRaisesRegex(recipe.blends.Impossible, words):
            Body(steps.design(one(*made)))

    def test_a_ball_at_rest(self):
        """In a corner of three faces, and in one as large as the part."""
        c = math.sqrt(1 / 3)
        body = self.body(BLOCK, edges("all", "fillet", 2))
        for x, y, z in itertools.product((0, 1), repeat=3):
            out = (2 * x - 1, 2 * y - 1, 2 * z - 1)
            middle = (2 + 16 * x, 2 + 16 * y, 2 + 6 * z)
            self.on(body, solid.at(middle, (2 * c, out)), out)
        cube = step("block", "new", box(0, 0, 10, 10))
        ball = self.body(cube, edges("all", "fillet", 5))
        draw = random.Random(1)
        for _ in range(300):
            spot = tuple(draw.uniform(0, 10) for _ in range(3))
            self.assertIs(ball.inside(spot), math.dist(spot, (5, 5, 5)) < 5, spot)
        self.fails("no room", cube, edges("all", "fillet", 5.00001))
        # In a hollow the same ball is in the gap.
        pocket = step("pocket", "cut", box(5, 5, 15, 15)) | {"from": 4, "to": 20}
        floor = [point(10, 5, 4), point(10, 15, 4), point(5, 10, 4), point(15, 10, 4)]
        uprights = [point(x, y, 7) for x in (5, 15) for y in (5, 15)]
        body = self.body(BLOCK, pocket, edges("all", "fillet", 2, *floor, *uprights))
        self.on(body, (7 - 2 * c, 7 - 2 * c, 6 - 2 * c), (1, 1, 1))

    def tent(self, a, b, high):
        """A pyramid over a rectangle, twice as wide as `a` and `b`."""
        outline = [[-a, -b], [a, -b], [a, b], [-a, b]]
        frame = dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 1, 0])
        return dict(id="block", type="loft", operation="new", needs=[], sections=[
            dict(frame=frame, regions=[dict(outer=designs.corners(*outline))]), dict(point=[0, 0, high])])

    def test_a_corner_of_four_edges(self):
        """The two long sides are steeper, so a ball that touches both is lower. It rolls along them, from one short side to the other."""
        a, b, high, r = 20, 10, 12, 1.5
        body = self.body(self.tent(a, b, high), edges("all", "fillet", r))
        level = high - r * math.hypot(high, b) / b
        long = a * (high - r * math.hypot(high, a) / a - level) / high
        self.assertGreater(long, 0.5)
        for x in (0, 0.6 * long, -0.99 * long):
            self.on(body, (x, 0, level + r), UP)
        # Behind that it is a ball.
        for turn in (0.1, 0.4):
            self.on(body, (long + r * math.sin(turn), 0, level + r * math.cos(turn)), (math.sin(turn), 0, math.cos(turn)))
        # A ball that touches all four sides of a square one rests in one place.
        body, level = self.body(self.tent(b, b, high), edges("all", "fillet", r)), high - r * math.hypot(high, b) / b
        self.on(body, (r * 0.6, 0, level + r * 0.8), (0.6, 0, 0.8))
        # When some of the edges stay sharp, no rule says what the corner is.
        some = edges("some", "fillet", r, *(point(x / 2, y / 2, high / 2) for x, y in ((a, b), (-a, b))))
        self.assertTrue(Body(steps.design(one(self.tent(a, b, high), some))).zones())

    def test_the_odd_edges_come_first(self):
        """One step with convex and hollow edges, and the steps for which it counts."""
        uprights = [point(x, y, 13) for x in (5, 12) for y in (5, 12)]
        foot, top = ([point(8, y, z) for y in (5, 12)] + [point(x, 8, z) for x in (5, 12)] for z in (10, 16))
        for name, made, several in [
            ("boss", edges("all", "fillet", 1, *uprights, *foot, *top), [uprights, foot[:1], top[:1]]),
            ("foot", edges("all", "fillet", 1, uprights[0], *foot[::2]), [uprights[:1], foot[:1]]),
            # The foot names those that go on around the two uprights at its ends, and so reaches the other two.
            ("chain", edges("all", "fillet", 1, *uprights, foot[0]), [uprights, foot[:1]])]:
            with self.subTest(name):
                split = [edges(f"part{k}", "fillet", 1, *some) for k, some in enumerate(several)]
                self.alike(self.body(BLOCK, BOSS, made), self.body(BLOCK, BOSS, *split))
        # Each hollow edge of the notch is an odd one at one of its ends. Then only convex ones are left.
        inner = [point(10, 10, 7), point(15, 10, 5), point(10, 15, 5)]
        outer = [point(*q, z) for z in (0, 10) for q in ((10, 0), (0, 10))] + [point(20, 10, 0), point(10, 20, 0), point(0, 0, 5)]
        outer += [point(*q) for one in ((20, 0, 5), (20, 10, 7), (20, 5, 10), (20, 15, 5), (15, 10, 10)) for q in (one, (one[1], one[0], one[2]))]
        outer += [point(20, 20, 2)]
        self.alike(self.body(BLOCK, NOTCH, edges("all", "fillet", 1)),
                   self.body(BLOCK, NOTCH, edges("first", "fillet", 1, *inner), edges("last", "fillet", 1, *outer)))
        # Beside the arc that the first fillet leaves.
        body = self.body(BLOCK, BOSS, edges("all", "fillet", 1, *uprights, *foot, *top))
        c = math.sqrt(1 / 2)
        self.on(body, (6 - 2 * c + c * c, 6 - 2 * c + c * c, 11 - c), (-c, -c, 1))

    def test_edges_without_an_order(self):
        """This boss ends at a side of the block. What goes on around it would have to come before itself."""
        flush = step("boss", "join", box(0, 5, 12, 12)) | {"from": 10, "to": 16}
        first = edges("first", "fillet", 1, point(0, 8.5, 16), point(12, 8.5, 16))
        found = both(one(BLOCK, flush, first, edges("all", "fillet", 0.4)))
        self.assertEqual((found.get("problem"), found["open"]), (None, ["all"]))

    def test_two_that_meet_beside_a_sharp_edge(self):
        """At the mouth of a pocket and at the foot of a boss both run on to the plane between them."""
        body = self.body(BLOCK, BOSS, edges("foot", "fillet", 2, point(8, 5, 10), point(5, 8, 10)))
        self.assertIs(body.inside((4.5, 4.5, 10.5)), True)
        for k in (0.3, 1, 1.7):
            # Beside that plane, where the height is still that of the one.
            self.on(body, (5 - k + 0.01, 5 - k, 12 - math.sqrt(4 - (2 - k) ** 2)), UP, 1e-7)
        self.assertIs(body.inside((4.5, 13, 10.1)), False)
        pocket = step("pocket", "cut", box(5, 5, 15, 15)) | {"from": 4, "to": 20}
        body = self.body(BLOCK, pocket, edges("mouth", "fillet", 2, point(10, 5, 10), point(5, 10, 10)))
        for k in (0.3, 1, 1.7):
            self.on(body, (5 - k + 0.01, 5 - k, 8 + math.sqrt(4 - (2 - k) ** 2)), UP, 1e-7)

    def test_a_crease_between_two_fillets(self):
        """The middle of the ball is on an ellipse, 45° between the two."""
        two = edges("two", "fillet", 3, point(10, 0, 10), point(0, 10, 10))
        c = math.sqrt(1 / 2)
        body = self.body(BLOCK, two, edges("late", "fillet", 1, point(0, 0, 3)))
        for turn in (0.2, 0.7, 1.2):
            out, up = math.cos(turn), math.sin(turn)
            middle = (3 - 2 * out, 3 - 2 * out, 7 + 2 * up)
            self.on(body, solid.at(middle, (1, solid.unit((-out, -out, 2 * up)))), (-out, -out, 2 * up))
            # Where it touches one of the two. A section that is square to the crease would touch it elsewhere.
            self.on(body, solid.at(middle, (1, (-out, 0, up))), (-out, 0, up))
        # From outside of the two, at the mouth of a pocket.
        pocket = step("pocket", "cut", box(5, 5, 15, 15)) | {"from": 4, "to": 20}
        mouth = edges("mouth", "fillet", 2, *(point(*q, 10) for q in ((10, 5), (5, 10), (10, 15), (15, 10))))
        body = self.body(BLOCK, pocket, mouth, edges("late", "fillet", 1, point(5, 5, 6)))
        out, up = c, c
        middle = (3 + 3 * out, 3 + 3 * out, 8 + 3 * up)
        self.on(body, solid.at(middle, (1, solid.unit((-1, -1, -2)))), (1, 1, 2))
        # As large as the two, or almost, it is not decided, and larger is refused. Between faces that are not square
        # to each other it is not decided either.
        for size, open_ in (2.5, 0), (3, None), (3 + 1e-7, None):
            late = Body(steps.design(one(BLOCK, two, edges("late", "fillet", size, point(0, 0, 3)))))
            self.assertEqual(not late.zones(), open_ == 0, size)
        self.fails("too large", BLOCK, two, edges("late", "fillet", 3.01, point(0, 0, 3)))
        leaning = step("block", "new", designs.corners([0, 0], [20, 0], [20, 20], [5, 20]))
        two = edges("two", "fillet", 3, point(10, 0, 10), point(2.5, 10, 10))
        self.assertTrue(Body(steps.design(one(leaning, two, edges("late", "fillet", 1, point(0, 0, 3))))).zones())

    def test_a_flat_corner(self):
        """Three equal chamfers meet in a triangle. Its corners are where two of them cross on a face."""
        body = self.body(BLOCK, edges("all", "chamfer", 2))
        # From the tip x + y + z = 4. Beside it x + y = 2.
        for spot in (4 / 3, 4 / 3, 4 / 3), (0.1, 1.95, 1.95), (1.9, 1.9, 0.2):
            self.on(body, spot, (-1, -1, -1))
        self.on(body, (5, 1, 1), (0, -1, -1))
        self.on(body, (2.2, 1, 1), (0, -1, -1))
        self.on(body, (20 - 4 / 3, 20 - 4 / 3, 10 - 4 / 3), (1, 1, 1))
        # Along an edge half a square is gone. At a corner three of these have 3/4 of a cube in common, and the triangle takes 1/12 more.
        low, high = recipe.volume(body)
        self.assertTrue(low < 4000 - 200 * 2 + 8 * 8 * (3 / 4 - 1 / 12) < high, (low, high))
        # In a hollow it fills the same.
        pocket = step("pocket", "cut", box(5, 5, 15, 15)) | {"from": 4, "to": 20}
        three = [point(10, 5, 4), point(5, 10, 4), point(5, 5, 7)]
        body = self.body(BLOCK, pocket, edges("deep", "chamfer", 1.5, *three))
        self.on(body, (6, 6, 5), (1, 1, 1))
        # One after the other they cut, or fill, less.
        late = self.body(BLOCK, pocket, *(edges(f"deep{k}", "chamfer", 1.5, one) for k, one in enumerate(three)))
        self.assertIs(late.inside((5.95, 5.95, 4.95)), False)
        # Where only the top edges of a triangle are cut, each layer is a smaller triangle.
        wedge = step("block", "new", designs.corners([0, 0], [30, 0], [0, 40]))
        body = self.body(wedge, edges("top", "chamfer", 2, dict(type="extreme", direction=[0, 0, 1])))
        low, high = recipe.volume(body)
        # A line that is moved in by s leaves the share (1 - s / 10) of each side.
        self.assertTrue(low < 600 * (8 + 10 / 3 * (1 - 0.8**3)) < high, (low, high))
        # Between faces that are not square to each other the lines still run along the edges.
        lean = step("block", "new", designs.corners([0, 0], [20, 0], [20, 20], [10, 20]))
        body = self.body(lean, edges("three", "chamfer", 1, point(10, 0, 10), point(5, 10, 10), point(0, 0, 5)))
        c = math.sqrt(5)
        a, b, d = triangle = [((1 + c) / 2, 1, 10), (1, 0, 9), (1 / c, 2 / c, 9)]
        out = solid.cross(solid.minus(b, a), solid.minus(d, a))
        self.on(body, tuple(sum(v) / 3 for v in zip(*triangle)), tuple(math.copysign(1, out[2]) * v for v in out))

    def test_the_nearest_point_of_an_ellipse(self):
        """Also on its axes, and so close to them that the difference is lost in rounding."""
        draw = random.Random(1)
        for a, b in ((math.sqrt(2), 1.0), (3.0, 0.01), (2.0, 2.0)):
            spots = [(draw.uniform(0, 2 * a), draw.uniform(0, 2 * b)) for _ in range(30)]
            near = (0.0, 1e-300, 1e-17, 1e-9)
            for u, z in spots + [(x, z) for x, _ in spots[:9] for z in near] + [(x, z) for _, z in spots[:9] for x in near]:
                if not (u or z):
                    continue
                p, q = meets.from_ellipse(u, z, a, b)
                self.assertAlmostEqual((p / a) ** 2 + (q / b) ** 2, 1, delta=1e-12)
                far = min(math.hypot(u - a * math.cos(t), z - b * math.sin(t)) for t in (k * math.pi / 2000 for k in range(1001)))
                self.assertLessEqual(math.hypot(u - p, z - q), far + 1e-12, (a, b, u, z))

    def test_a_face_that_is_used_up(self):
        """All of it is possible. A little more may be meant as all of it, so that is not decided."""
        for name, size, block, *spots in [
            ("a whole side", 10, BLOCK, (10, 0, 10)),
            ("a side from both ends", 5, BLOCK, (10, 0, 10), (10, 0, 0)),
            ("the end of a rod", 5, step("block", "new", ring(0, 0, 10)), (5, 0, 10)),
            ("a rod from both ends", 5, step("block", "new", ring(0, 0, 20)), (10, 0, 10), (10, 0, 0)),
            ("the side of a step", 5, None, (10, 10, 5))]:
            made = [BLOCK, step("notch", "cut", box(-5, 10, 30, 30)) | {"from": 5, "to": 30}] if block is None else [block]
            for more, clear in (0, True), (-1e-3, True), (1e-7, None), (1e-5, False):
                found = both(one(*made, edges("all", "fillet", size + more, *(point(*q) for q in spots))))
                with self.subTest(name, more=more):
                    self.assertEqual("problem" in found, clear is False, found)
                    self.assertEqual(found.get("open", []), ["all"] if clear is None else [])
        body = self.body(step("block", "new", ring(0, 0, 10)), edges("end", "fillet", 5, point(5, 0, 10)))
        for turn in (0, 0.01, 0.7, 1.5):
            out = (math.sin(turn), 0, math.cos(turn))
            self.on(body, solid.at((0, 0, 5), (5, out)), out)

    def test_what_ends_an_edge(self):
        """A slot, a post and a hole. If the fillet is wider than what ends the edge, no rule says how it goes on."""
        slot = step("cut", "cut", box(8, -1, 12, 3)) | {"from": -1, "to": 30}
        post = step("cut", "join", ring(10, 0, 6)) | dict(to=16)
        hole = step("cut", "cut", ring(10, 0, 6)) | {"from": -1, "to": 30}
        shelf = step("cut", "join", box(8, 0, 12, 3)) | {"from": 10, "to": 16}
        for name, end, across in ("slot", slot, 2), ("post", post, 3), ("hole", hole, 3), ("shelf", shelf, 2):
            for size, clear in (2.9, True), (3.5, False):
                with self.subTest(name, size=size):
                    body = Body(steps.design(one(BLOCK, end, edges("one", "fillet", size, point(3, 0, 10)))))
                    self.assertEqual(not body.zones(), clear)
                    if not clear:
                        continue
                    # Close to the wall, half as deep as the fillet, and past the end of the edge.
                    deep = size * (1 - math.sqrt(1 / 2))
                    far = 10 - (math.sqrt(9 - deep * deep) if across == 3 else 2) - 1e-3
                    self.on(body, (far, deep, 10 - deep), (0, -1, 1))
        # The step beside a shorter wall: its end goes on as a plane.
        wall = step("cut", "join", box(4, 5, 12, 12)) | {"from": 10, "to": 16}
        body = self.body(BLOCK, wall, edges("one", "fillet", 2, point(8, 5, 10)))
        self.assertIs(body.side((4 + 1e-6, 4, 10.1)), True)
        self.assertIs(body.side((4 - 1e-6, 4, 10.1)), False)

    def test_never_more_than_the_distance(self):
        """From any point, as far as the checker says, there is no surface. For generated parts of every family."""
        draw = random.Random(1)
        for number, family in enumerate(suites.CORNER_FAMILIES * 4):
            group = f"precision-{family}-7-{number:08d}"
            made = corners.case(f"{group}-1-0", group, family, 1)
            body = Body(steps.history(made["history"]))
            self.assertEqual(body.zones(), [])
            pieces = [piece for what, made in body.actions if what == "fillet" for piece in made.pieces()]
            for _ in range(150):
                low, high = solid.grown(draw.choice(pieces).box, 0.02 * body.size)
                p = tuple(draw.uniform(a, b) for a, b in zip(low, high))
                far = body.value(p)
                for _ in range(4):
                    q = solid.at(p, (0.999999999 * abs(far), solid.unit(tuple(draw.gauss(0, 1) for _ in range(3)))))
                    self.assertFalse(abs(far) > 1e-9 * body.size and far * body.value(q) < 0 and abs(body.value(q)) > 1e-9 * body.size, (group, p, q))


def studs(count, *more, **size):
    """A plate with a row of studs, each with a hole down to 2 mm above the lower side."""
    plate = step("plate", "new", box(0, 0, 10 * count, 10)) | dict(to=3)
    stud = step("stud", "join", ring(5, 5, 6)) | {"from": 3, "to": 8} | size
    hole = step("hole", "cut", ring(5, 5, 3)) | {"from": 2, "to": 9}
    row = dict(id="row", type="linear_pattern", of=["stud", "hole"], along=[dict(step=[10, 0, 0], count=count)])
    return one(plate, stud, hole, row, *more)


class Repeats(unittest.TestCase):
    """Patterns and mirrors, by hand and against the same part written out."""

    def check(self, doc, inside, outside=()):
        body = Body(steps.design(doc))
        for spots, side in (inside, True), (outside, False):
            for spot in spots:
                with self.subTest(spot):
                    self.assertIs(body.side(spot), side, body.value(spot))
        return body

    def written_out(self, short, long):
        """Every point is decided in both, and alike."""
        short, long = Body(steps.design(short)), Body(steps.design(long))
        draw = random.Random(1)
        spots = [p for piece in long.pieces() for p in recipe.close(piece, draw)] + list(recipe.scattered(long, draw))
        for spot in spots:
            self.assertIs(short.side(spot), long.side(spot), spot)
        self.assertEqual((short.zones(), long.zones()), ([], []))

    def test_a_row_far_from_the_origin(self):
        near = 1e-9
        for x in (0, 90000):
            on = [(x + 10 * k + 5 + d, 5, z) for k in range(4) for d, z in ((2.999999, 7.999999), (1.500001, 5), (0, 1.999999))]
            off = [(x + 10 * k + 5 + d, 5, z) for k in range(4) for d, z in ((3.000001, 5), (1.499999, 5), (0, 2.000001), (2, 8.000001))]
            self.check(moved(studs(4), x), on, off)
        self.check(studs(4), [(38 - near, 5, 8 - near)], [(38 + near, 5, 5), (38 - near, 5, 8 + near)])

    def test_two_directions_and_a_ring(self):
        block, bar = step("block", "new", ring(0, 0, 40)), step("bar", "join", box(12, -1, 16, 1)) | {"from": 10, "to": 13}
        grid = dict(id="grid", type="linear_pattern", of=["bar"], along=[dict(step=[-9, 0, 0], count=3), dict(step=[1, 5, 0], count=2)])
        # Copy (i, j) begins at 12 - 9 i + j and is 5 j further up.
        starts = [(12 - 9 * i + j, 5 * j - 1) for i in range(3) for j in range(2)]
        inside = [(u + a, v + b, 12.9) for u, v in starts for a in (0.001, 3.999) for b in (0.001, 1.999)]
        outside = [(u + a, v + b, 12.9) for u, v in starts for a, b in ((-0.001, 1), (4.001, 1), (2, -0.001), (2, 2.001))]
        self.check(one(block, bar, grid), inside, outside)
        for turn, count in (72, 5), (-30, 4):
            pattern = dict(id="ring", type="circular_pattern", of=["bar"], angle=turn, count=count,
                           axis=dict(point=[0, 0, 7], direction=[0, 0, 9]))
            ways = [math.radians(turn * k) for k in range(count)]
            at = lambda u, v, w: (u * math.cos(w) - v * math.sin(w), u * math.sin(w) + v * math.cos(w), 11)
            inside = [at(u, v, w) for w in ways for u, v in ((12.001, 0.999), (15.999, -0.999))]
            outside = [at(u, v, w) for w in ways for u, v in ((12.001, 1.001), (15.999, -1.001), (11.999, 0), (16.001, 0))]
            # One copy more would be here.
            outside += [at(14, 0, math.radians(turn * k)) for k in (-1, count) if count * turn != 360]
            self.check(one(block, bar, pattern), inside, outside)

    def test_a_mirror_turns_everything_round(self):
        """An L with an arc, extruded, turned, and with a blend. The plane is slanted, and x and y change places in it."""
        hook = dict(path=[dict(to=[14, 1]), dict(to=[14, 3], center=[14, 2], turn="left"), dict(to=[9, 3]), dict(to=[9, 1])])
        turned = step("turned", "join", box(14, 4, 16, 6)) | {
            "type": "revolve", "axis": dict(point=[13, 0], direction=[0, 1]), "from": 0, "to": 90}
        blend = edges("blend", "chamfer", 0.5, dict(type="through", point=[11, 1, 14]))
        mirror = dict(id="mirror", type="mirror", of=["hook", "blend", "turned"], plane=dict(point=[3, 3, 0], normal=[-2, 2, 0]))
        block = step("block", "new", box(0, 0, 20, 20))
        hook = step("hook", "join", hook) | {"from": 10, "to": 14}
        # The hook ends at x = 15. The turned piece goes from z = 0 down to -3, about x = 13.
        inside = [(14.99, 2, 13), (13.01, 1.01, 13.4), (10, 1.3, 13.7), (14.5, 5, -0.5), (13.5, 5, -2.9)]
        outside = [(15.01, 2, 13), (13.01, 0.99, 13.4), (10, 1.1, 13.7), (14.5, 5, -2.9), (12.9, 5, -2), (14.5, 3.9, -0.5)]
        other = lambda spots: [(y, x, z) for x, y, z in spots]
        body = self.check(one(block, hook, blend, turned, mirror), inside + other(inside), outside + other(outside))
        self.assertEqual(body.zones(), [])

    def test_the_order_of_the_copies(self):
        """Copy after copy, and in each the boss before its hole. So the next boss fills half of a hole, and no hole cuts a later one."""
        block = step("block", "new", box(0, 0, 40, 10)) | dict(to=3)
        boss = step("boss", "join", box(2, 2, 10, 8)) | {"from": 3, "to": 8}
        hole = step("hole", "cut", box(5, 4, 9, 6)) | {"from": 3, "to": 9}
        for names in (["boss", "hole"], ["hole", "boss"]):
            row = dict(id="row", type="linear_pattern", of=names, along=[dict(step=[5, 0, 0], count=3)])
            # The holes begin at 5, 10 and 15. The boss at 7 fills the first from there on, and that at 12 the second.
            self.check(one(block, boss, hole, row), [(x, 5, 5) for x in (7.1, 8.9, 12.1, 13.9, 14.9, 19.1)],
                       [(x, 5, 5) for x in (5.1, 6.9, 10.1, 11.9, 15.1, 18.9, 20.1)])

    def test_repeats_of_repeats(self):
        """A pattern that is named repeats its copies and not what they were made from."""
        block = step("block", "new", box(0, 0, 100, 40)) | dict(to=3)
        peg = step("peg", "join", ring(5, 5, 4)) | {"from": 3, "to": 6}
        row = dict(id="row", type="linear_pattern", of=["peg"], along=[dict(step=[10, 0, 0], count=3)])
        for names, first in (["row"], False), (["row", "peg"], True):
            across = dict(id="across", type="mirror", of=names, plane=dict(point=[0, 20, 0], normal=[0, 1, 0]))
            far = dict(id="far", type="linear_pattern", of=["across"], along=[dict(step=[40, 0, 0], count=2)])
            pegs = [(x, 5) for x in (5, 15, 25)] + [(x, 35) for x in ((5, 15, 25, 45, 55, 65) if first else (15, 25, 55, 65))]
            every = itertools.product(range(5, 100, 10), (5, 15, 25, 35))
            self.check(one(block, peg, row, across, far), [(*q, 5) for q in pegs], [(*q, 5) for q in every if q not in pegs])

    def test_copies_of_the_body(self):
        half = [step("half", "new", box(0, 0, 20, 20)), step("hole", "cut", ring(0, 10, 8)) | {"from": -1, "to": 11}]
        mirror = dict(id="other", type="mirror", of="body", plane=dict(point=[0, 5, 5], normal=[1, 0, 0]))
        up = dict(id="up", type="linear_pattern", of="body", along=[dict(step=[0, 0, 15], count=3)])
        for z in (5, 20, 35):
            body = self.check(one(*half, mirror, up), [(x, 10, z) for x in (4.001, -4.001, 19.999, -19.999)],
                              [(x, 10, z) for x in (3.999, -3.999, 20.001, -20.001)] + [(10, 10, z + 7)])
        # In the middle of the part, where the two halves touch.
        self.assertIs(body.inside((0, 2, 5)), True)

    def test_blends_in_copies(self):
        """Studs with a rounded foot and a chamfered rim, and what they are when somebody writes them all down."""
        at = lambda x, y, z: dict(type="through", point=[x, y, z])
        block = step("block", "new", box(0, 0, 40, 40)) | dict(to=3)

        def stud(k, x, y):
            return [step(f"stud{k}", "join", ring(x, y, 5)) | {"from": 3, "to": 9},
                    edges(f"foot{k}", "fillet", 1, at(x + 2.5, y, 3)), edges(f"rim{k}", "chamfer", 0.5, at(x, y - 2.5, 9))]

        grid = dict(id="grid", type="linear_pattern", of=["rim0", "stud0", "foot0"],
                    along=[dict(step=[12, 0, 0], count=3), dict(step=[0, 14, 0], count=2)])
        places = [(8 + 12 * i, 10 + 14 * j) for j in range(2) for i in range(3)]
        self.written_out(one(block, *stud(0, 8, 10), grid), one(block, *(s for k, q in enumerate(places) for s in stud(k, *q))))
        # A blend in a copy that has nothing to blend there is refused.
        lost = dict(id="grid", type="linear_pattern", of=["foot0"], along=[dict(step=[12, 0, 0], count=2)])
        self.assertIn("no edge goes through the point", both(one(block, *stud(0, 8, 10), lost))["problem"])

    def test_mistakes(self):
        """What a compiler could get wrong. Each is found, with a point that shows it."""
        axis = dict(point=[20, 5, 0], direction=[0, 0, 1])
        slot = step("slot", "cut", box(18, 1, 19, 2)) | {"from": -1, "to": 4}
        ring_ = dict(id="ring", type="circular_pattern", of=["slot"], angle=90, count=3, axis=axis)
        twin = dict(id="twin", type="mirror", of=["row"], plane=dict(point=[0, 5, 1.5], normal=[0, 0, 1]))
        row, ring__, mirrored = (lambda h, k=k: h["features"][k] for k in (3, 5, 6))
        doc = studs(4, slot, ring_, twin)
        history = design.history(doc)
        self.assertEqual(status(steps.design(doc), history), 0)
        for change in [
                lambda h: h["features"].pop(3), lambda h: h["features"].pop(5), lambda h: h["features"].pop(6),
                lambda h: row(h)["of"]["names"].pop(0), lambda h: row(h)["of"]["names"].pop(1),
                lambda h: row(h)["along"][0].update(count=3), lambda h: row(h)["along"][0].update(count=5),
                lambda h: row(h)["along"][0].update(step=[10.0001, 0, 0]), lambda h: row(h)["along"][0].update(step=[-10, 0, 0]),
                lambda h: ring__(h).update(angle=-ring__(h)["angle"]), lambda h: ring__(h).update(angle=1.0001 * ring__(h)["angle"]),
                lambda h: ring__(h).update(count=2), lambda h: ring__(h)["axis"].update(origin=[20, 5.0001, 0]),
                lambda h: ring__(h).update(of=dict(type="body")), lambda h: mirrored(h)["of"].update(names=["stud"]),
                lambda h: mirrored(h)["plane"].update(origin=[0, 5, 1.5001]), lambda h: mirrored(h)["plane"].update(normal=[0, 1, 0])]:
            wrong = copy.deepcopy(history)
            change(wrong)
            with self.subTest(wrong["features"][3:]):
                self.assertEqual(status(steps.design(doc), wrong), 1)
        # The other side of the plane is the same mirror, but not the same number.
        other = copy.deepcopy(history)
        other["features"][6]["plane"]["normal"] = [0, 0, -1]
        self.assertEqual(status(steps.design(doc), other), 2)

    def test_a_repeat_that_does_nothing(self):
        up = dict(id="up", type="linear_pattern", of=["hole"], along=[dict(step=[0, 0, 20], count=2)])
        found = both(studs(2, up))
        self.assertEqual((found["idle"], found["hidden"]), (["up"], []))

    def test_a_thousand_studs(self):
        """A point sees only those that are close."""
        few, many = Body(steps.design(studs(2))), Body(steps.design(studs(1000)))
        took = []
        for body, count in (few, 2), (many, 1000), (few, 2), (many, 1000):
            draw, start = random.Random(1), time.process_time()
            for _ in range(2000):
                body.side((draw.uniform(0, 10 * count), draw.uniform(0, 10), draw.uniform(0, 9)))
            took.append(time.process_time() - start)
        self.assertLess(min(took[1::2]), 20 * min(took[::2]))
        # One that is left out is found among them, and so is a step that is off by a millionth.
        doc = studs(1000)
        for name, value in ("count", 999), ("step", [10.00001, 0, 0]):
            wrong = design.history(doc)
            wrong["features"][3]["along"][0][name] = value
            self.assertEqual(status(steps.design(doc), wrong), 1)


def hollow(size, *selectors, needs=("block",), name="hollow"):
    """A list is a direction, and a tuple a point."""
    opened = [dict(type="extreme", direction=s) if isinstance(s, list) else dict(type="through", point=[*s]) for s in selectors]
    return dict(id=name, type="shell", thickness=size, needs=[*needs], open=opened)


UP, DOWN = [0, 0, 1], [0, 0, -1]


def slits(x0, y0, x1, y1, thin):
    """A slit of a block that is 26 high, alone and after a cut elsewhere that begins at the height where the slit ends."""
    slit = step("slit", "cut", box(x0, y0, x1, y1)) | {"from": 13, "to": 13 + thin}
    return [slit], [step("other", "cut", box(60, 30, 65, 35)) | {"from": 13 + thin, "to": 30}, slit]


class Shells(unittest.TestCase):
    """The walls and the hollows, worked out by hand from the protocol."""

    def body(self, *made, zones=0):
        body = Body(steps.design(one(*made)))
        self.assertEqual(len(body.zones()), zones)
        return body

    def check(self, body, *lines):
        """Each line goes along x, y or z through a point, with the places where the part begins and ends on it."""
        for way, spot, *marks in lines:
            for k, mark in enumerate(marks):
                for step, side in (-1e-6, k % 2 == 1), (1e-6, k % 2 == 0):
                    place = [*spot]
                    place["xyz".index(way)] = mark + step
                    with self.subTest(way, spot=spot, mark=mark):
                        self.assertIs(body.side(tuple(place)), side, body.value(tuple(place)))

    def test_a_box(self):
        """Closed, open above, open at two sides, small, and far away."""
        for scale, x in (1, 0), (0.001, 0), (1, 99000), (0.01, 90000):
            r = lambda *marks: [scale * m + x for m in marks]
            t = lambda *marks: [scale * m for m in marks]
            block = step("block", "new", box(0, 0, 20 * scale, 20 * scale)) | dict(to=10 * scale)
            inner, rim = (x + 9 * scale, 9 * scale, 5 * scale), (x + 9 * scale, 1.9 * scale, 9.9 * scale)
            for opened, lines in [
                    ([], [("x", inner, *r(0, 2, 18, 20)), ("z", inner, *t(0, 2, 8, 10))]),
                    ([UP], [("y", inner, *t(0, 2, 18, 20)), ("z", inner, *t(0, 2)), ("z", rim, *t(0, 10)), ("x", rim, *r(0, 20))]),
                    ([[-1, 0, 0], [0, 3, 0]], [("x", inner, *r(18, 20)), ("y", inner, *t(0, 2)), ("z", inner, *t(0, 2, 8, 10))])]:
                with self.subTest(scale=scale, x=x, opened=opened):
                    far = lambda doc: moved(doc, x) if x else doc
                    body = Body(steps.design(far(one(block, hollow(2 * scale, *opened)))))
                    self.assertEqual(body.zones(), [])
                    if scale == 1 and x == 0:
                        self.check(body, *lines)
                        continue
                    # Not closer than where rounding far from the origin still leaves a clear answer.
                    for way, spot, *marks in lines:
                        for k, mark in enumerate(marks):
                            for off, side in (-1e-8, k % 2 == 1), (1e-8, k % 2 == 0):
                                place = [*spot]
                                place["xyz".index(way)] = mark + off
                                self.assertIs(body.side(tuple(place)), side, (way, place))

    def test_corners_stay_sharp(self):
        """An L. Behind its inside corner the copies are carried on, so the wall is thicker there."""
        ell = step("block", "new", designs.corners([0, 0], [30, 0], [30, 10], [10, 10], [10, 30], [0, 30]))
        for opened in ([], [UP]):
            body = self.body(ell, hollow(3, *opened))
            for spot, side in [((7.01, 7.01, 5), True), ((6.99, 9, 5), False), ((9, 6.99, 5), False), ((6.99, 6.99, 5), False),
                               # A round corner would leave this in the hollow, 3.2 mm from the edge.
                               ((7.7, 7.7, 5), True), ((3.01, 3.01, 5), False), ((2.99, 3.01, 5), True)]:
                self.assertIs(body.side(spot), side, spot)
        # An open side whose surface runs on behind the corner ends the hollow there.
        body = self.body(ell, hollow(3, (20, 10, 5)))
        self.check(body, ("y", (20, 0, 5), 0, 3), ("y", (8, 0, 5), 0, 3, 10, 30), ("y", (5, 0, 5), 0, 3, 27, 30),
                   ("x", (0, 9.9, 5), 0, 3))
        self.assertIs(body.side((8, 9.9, 5)), False)

    def test_an_open_side_that_leans(self):
        """The wedge ends at x = 30 - 2 z. The copies of the floor and the roof run on to that side."""
        frame = dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 0, 1])
        wedge = step("block", "new", designs.corners([0, 0], [30, 0], [10, 10], [0, 10])) | {"from": -20, "to": 0}
        wedge["sketch"]["frame"] = frame
        body = self.body(wedge, hollow(2, (20, 10, 5)))
        self.check(body, ("z", (27, 10, 0), 0, 1.5), ("z", (13, 10, 0), 0, 2, 8, 8.5), ("x", (0, 10, 5), 0, 2),
                   ("y", (15, 0, 5), 0, 2, 18, 20))
        # Closed, the copy of that side meets the one of the floor at 30 - 2 √5 - 2 · 2.
        body = self.body(wedge, hollow(2))
        self.check(body, ("x", (0, 10, 2.000001), 0, 2, 26 - 2 * math.sqrt(5) - 0.000002, 26 - 0.000002))

    def test_holes_bosses_and_ribs(self):
        """The copy of a hole is larger and that of a boss smaller. What is no thicker than two walls stays solid."""
        block = step("block", "new", box(0, 0, 60, 20))
        hole = step("hole", "cut", ring(10, 10, 6)) | {"from": -1, "to": 30}
        for wide, solid in (5, False), (3.9, True):
            boss = step("boss", "join", ring(30, 10, wide)) | dict(to=18)
            rib = step("rib", "join", box(50, 0, 50 + wide, 20)) | dict(to=18)
            body = self.body(block, hole, boss, rib, hollow(2))
            half = wide / 2
            self.check(body, ("x", (0, 10, 5), 0, 2, 5, 7, 13, 15, 58, 60), ("z", (10, 14.9, 0), 0, 10), ("z", (20, 10, 0), 0, 2, 8, 10),
                       *([("x", (0, 10, 14), 30 - half, 30 + half, 50, 50 + wide), ("z", (30, 10, 0), 0, 2, 8, 18),
                          ("z", (51, 10, 0), 0, 2, 8, 18)] if solid else
                         [("x", (0, 10, 14), 30 - half, 30 - half + 2, 30 + half - 2, 30 + half, 50, 52, 53, 55),
                          ("z", (30, 10, 0), 0, 2, 16, 18), ("z", (52.5, 10, 0), 0, 2, 16, 18)]))
        # A pocket close to a side leaves a strip that stays solid too.
        pocket = step("pocket", "cut", box(2, 5, 20, 15)) | {"from": 5, "to": 11}
        body = self.body(step("block", "new", box(0, 0, 40, 20)), pocket, hollow(1.2))
        self.check(body, ("x", (0, 10, 7), 0, 2, 20, 21.2, 38.8, 40), ("z", (10, 10, 0), 0, 1.2, 3.8, 5),
                   ("z", (1.5, 10, 0), 0, 1.2, 3.8, 10))

    def test_round_faces(self):
        """A cylinder, a cone, a ball and a ring. Their copies have the same axis or center."""
        turned = lambda outline: step("block", "new", outline) | dict(
            type="revolve", axis=dict(point=[0, 0], direction=[0, 1]), to=360) | dict(sketch=dict(
                frame=dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 0, 1]), regions=[dict(outer=outline)]))
        self.check(self.body(step("block", "new", ring(0, 0, 20)), hollow(2, UP)), ("x", (0, 0, 9), -10, -8, 8, 10),
                   ("y", (6, 0, 3), -8, -math.sqrt(28), math.sqrt(28), 8))
        # The copy of a cone of 3, 4 and 5 mm is 5/4 of a wall further in along the floor, and 5/3 of one lower.
        cone = turned(designs.corners([0, 0], [15, 0], [0, 20]))
        for opened, floor in ([], [0, 1.5]), ([DOWN], []):
            self.check(self.body(cone, hollow(1.5, *opened)), ("z", (0.001, 0, 0), *floor, 17.5 - 0.004 / 3, 20 - 0.004 / 3),
                       ("x", (0, 0, 4), -12, -12 + 1.875, 12 - 1.875, 12))
        ball = turned(dict(path=[dict(to=[0, -9]), dict(to=[0, 9], center=[0, 0], turn="left")]))
        self.check(self.body(ball, hollow(2)), ("x", (0, 0, 0), -9, -7, 7, 9),
                   ("z", (4, 0, 0), -math.sqrt(65), -math.sqrt(33), math.sqrt(33), math.sqrt(65)))
        self.check(self.body(turned(ring(10, 0, 8)), hollow(1)), ("x", (0, 0, 0), -14, -13, -7, -6, 6, 7, 13, 14),
                   ("z", (10, 0, 0), -4, -3, 3, 4))

    def test_blends_before_the_shell(self):
        """A rounded edge keeps a round copy if its radius is above the thickness. Otherwise the hollow is sharp."""
        for radius in (1, 2, 5):
            round_ = edges("round", "fillet", radius, upright(0, 0))
            body = self.body(BLOCK, round_, hollow(2, UP))
            outer, inner = radius - radius / math.sqrt(2), 2 + max(radius - 2, 0) * (1 - 1 / math.sqrt(2))
            for k in range(3, 8):
                self.assertEqual([body.side((c, c, 5)) for c in (outer - 10**-k, outer + 10**-k, inner - 10**-k, inner + 10**-k)],
                                 [False, True, True, False], (radius, k))
        # The copy of a chamfer of 4 mm is as far from it. Its corners are not under those of the chamfer.
        body = self.body(BLOCK, edges("bevel", "chamfer", 4, upright(0, 0)), hollow(2, UP))
        self.check(body, ("x", (0, 2.5, 5), 1.5, 1.5 + 2 * math.sqrt(2), 18, 20), ("x", (0, 4.9, 5), 0, 2, 18, 20))
        # A hollow edge that is rounded gets a copy of a larger radius.
        ell = step("block", "new", designs.corners([0, 0], [30, 0], [30, 10], [10, 10], [10, 30], [0, 30]))
        body = self.body(ell, edges("round", "fillet", 4, upright(10, 10)), hollow(3))
        inner = 14 - 7 / math.sqrt(2)
        self.assertEqual([body.side((c, c, 5)) for c in (inner - 1e-6, inner + 1e-6)], [False, True])

    def test_a_rounding_that_goes_around_a_corner(self):
        """The rounded floor edge of a housing with round corners: along a side it is part of a cylinder, and around a corner part of a ring. How deep a point
        is follows from its distance to the outline."""
        def deep(d, z, small):
            return small - math.hypot(small - d, small - z) if d < small and z < small else min(d, z)

        def compare(body, spots, there, sizes):
            for p in spots:
                want, gap = there(*p)
                if gap > 1e-6:
                    with self.subTest(p=p, sizes=sizes):
                        self.assertIs(body.side(p), want)
                        # The same as far as it says that nothing changes.
                        self.assertIs(there(*solid.at(p, (abs(body.value(p)) - 1e-9, solid.unit(tuple(draw.gauss(0, 1) for _ in range(3))))))[0], want)

        draw = random.Random(1)
        # Two half circles and two lines, turned by an angle that no box is along.
        for turn, small, wall, r in (23, 1.6, 2.4, 14), (0, 3, 2, 9):
            c, s = math.cos(math.radians(turn)), math.sin(math.radians(turn))
            path = [dict(to=[15, -r]), dict(to=[15, r], center=[15, 0], turn="left"), dict(to=[-15, r]), dict(to=[-15, -r], center=[-15, 0], turn="left")]
            cup = step("block", "new", dict(path=path)) | dict(to=20)
            cup["sketch"] = cup["sketch"] | dict(frame=dict(origin=[0, 0, 0], x=[f"cos({turn})", f"sin({turn})", 0], y=[f"-sin({turn})", f"cos({turn})", 0]))
            body = self.body(cup, dict(id="floor", type="fillet", needs=["block"], radius=small, edges=[dict(type="extreme", direction=DOWN)]), hollow(wall, UP))

            def there(x, y, z):
                u, v = c * x + s * y, c * y - s * x
                d = deep(r - math.hypot(max(abs(u) - 15, 0), v), z, small)
                return 0 < d < wall and z < 20, min(abs(d), abs(d - wall), abs(z - 20))

            compare(body, [(draw.uniform(-30, 30), draw.uniform(-30, 30), draw.uniform(-1, 21 if k % 4 == 0 else 2 * small)) for k in range(500)], there, (turn, small, wall, r))
        # A box with four round corners, and a pocket like it in a block that is open below.
        def outline(x, y, big):
            u, v = abs(x - 20) - 20 + big, abs(y - 15) - 15 + big
            return big - math.hypot(max(u, 0), max(v, 0)) - min(max(u, v), 0)

        for pocket, big, small, wall in (False, 5, 2, 1.5), (False, 8, 1, 3), (True, 5, 2, 1.5):
            block = step("block", "new", box(-8, -8, 48, 38) if pocket else box(0, 0, 40, 30)) | {"from": -8 * pocket, "to": 20}
            made = [block, step("pocket", "cut", box(0, 0, 40, 30)) | {"from": 0, "to": 21}][: 1 + pocket]
            made += [edges("corners", "fillet", big, *(dict(type="through", point=[x, y, 9]) for x in (0, 40) for y in (0, 30))),
                     edges("floor", "fillet", small, dict(type="through", point=[20, 0, 0])), hollow(wall, DOWN if pocket else UP)]
            body = self.body(*made)

            def there(x, y, z):
                d = deep(outline(x, y, big), z, small)
                if not pocket:
                    return 0 < d < wall and z < 20, min(abs(d), abs(d - wall), abs(z - 20))
                away = -d if z < 20 else math.hypot(max(-outline(x, y, big), 0), z - 20)
                outer = min(x + 8, 48 - x, y + 8, 38 - y, 20 - z)
                return min(outer, away, z + 8) > 0 and min(outer, away) < wall, min(abs(outer), abs(outer - wall), abs(away), abs(away - wall), abs(z + 8))

            near = lambda: (draw.uniform(-wall, 2 * big), draw.uniform(-wall, 2 * big), draw.uniform(-wall, 2 * small + 1))
            anywhere = lambda: (draw.uniform(-9, 49), draw.uniform(-9, 39), draw.uniform(-9, 21))
            compare(body, [near() if k % 3 else anywhere() for k in range(500)], there, (pocket, big, small, wall))

    def test_trays_with_round_corners(self):
        """Ordinary sizes: with the same rounding on the upright edges and the floor, in one step or two, with a corner that is less than twice as large,
        and with corners that almost come together."""
        draw = random.Random(1)
        for wide, deep, high, big, small, wall, at_once in [
                (400, 260, 70, 10, 10, 3, True), (60, 45, 18, 3, 1.5, 1.5, False), (80, 60, 10, 8, 5, 1.2, False), (40, 40, 32, 10, 10, 4, True)]:
            sides, floor = dict(type="parallel", direction=UP), dict(type="extreme", direction=DOWN)
            made = [edges("round", "fillet", big, sides, dict(type="face", direction=DOWN))] if at_once else [
                edges("corners", "fillet", big, sides), edges("floor", "fillet", small, floor) | dict(needs=["corners"])]
            body = self.body(step("block", "new", box(0, 0, wide, deep)) | dict(to=high), *made, hollow(wall, UP))
            for k in range(600):
                x, y = (draw.choice((0, end)) + draw.uniform(-1.6, 1.6) * big if k % 3 else draw.uniform(0, end) for end in (wide, deep))
                z = draw.uniform(-0.2, 1.6) * small if k % 3 else draw.uniform(0, high)
                u, v = abs(x - wide / 2) - wide / 2 + big, abs(y - deep / 2) - deep / 2 + big
                d = big - math.hypot(max(u, 0), max(v, 0)) - min(max(u, v), 0)
                d = small - math.hypot(small - d, small - z) if d < small and z < small else min(d, z)
                if min(abs(d), abs(d - wall), abs(z - high)) > 1e-6:
                    with self.subTest(size=(wide, deep, high), p=(x, y, z)):
                        self.assertIs(body.side((x, y, z)), 0 < d < wall and z < high)

    def test_a_housing_that_leans(self):
        """Walls that lean inward, then a rounding on the edges between them, and a hollow that is open below. The rounding is a cylinder along the edge."""
        draw = random.Random(1)
        for wide, deep, high, angle, big, wall in (100, 60, 26, 1.5, 8, 2.5), (70, 70, 40, 4, 6, 2), (240, 90, 30, 0.5, 15, 3):
            sin, cos = math.sin(math.radians(angle)), math.cos(math.radians(angle))
            half = lambda size: size / 2 - high / 2 * sin / cos
            middles = [[wide / 2 + a * half(wide), deep / 2 + b * half(deep), high / 2] for a in (1, -1) for b in (1, -1)]
            walls = [extreme(*way) for way in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0))]
            block = step("block", "new", box(0, 0, wide, deep)) | dict(to=high)
            lean = drafted("lean", angle, (0, 0, 0), UP, *walls)
            made = edges("round", "fillet", big, *(dict(type="through", point=m) for m in middles)) | dict(needs=["lean"])
            body, same, left = Body(steps.design(one(block, lean, made, hollow(wall, DOWN)))), sin * sin, 0
            for k in range(600):
                x, y = (draw.choice((0, end)) + draw.uniform(-1, 1) * big if k % 3 else draw.uniform(0, end) for end in (wide, deep))
                z = draw.uniform(-0.1, 1.1) * high
                # How deep it is below two walls that meet, and how far from the axis of the rounding.
                a, b = (cos * (end / 2 - abs(c - end / 2)) - sin * z for c, end in ((x, wide), (y, deep)))
                d, u, v = min(a, b), big - a, big - b
                if u > same * v and v > same * u:
                    d = big - math.sqrt((u * u + v * v - 2 * same * u * v) / (1 - same * same))
                if min(abs(d), abs(d - wall), abs(z), abs(z - high), abs(z - high + wall)) > 1e-6:
                    with self.subTest(size=(wide, deep, high), p=(x, y, z)):
                        side = body.side((x, y, z))
                        self.assertIn(side, (None, d > 0 and 0 < z < high and not (d > wall and z < high - wall)))
                        left += side is None
            # It is open only right beside the ends of a rounding.
            self.assertEqual(left, 0)

    def test_a_slit_that_splits_a_rounding(self):
        """Then it is two faces, and only the lower one is open. A slit can be so thin that a way across it seems to stay on the face."""
        block, round_ = step("block", "new", box(0, 0, 100, 60)) | dict(to=26), edges("round", "fillet", 8, dict(type="parallel", direction=UP))
        # On the rounding, and half a millimetre inside it.
        on, deep = 8 - 8 * math.sqrt(0.5), 8 - 7.5 * math.sqrt(0.5)
        for x, thin in [(0, 1e-12), (0, 6e-12), (0, 6e-11), (0, 3e-9), (0, 5e-8), (0, 1e-6), (0, 1e-3)] + [(90000, thin) for thin in (1e-9, 5.4e-9, 5e-8, 2.7e-6, 1e-5, 1e-3)]:
            for cuts, opened in itertools.product(slits(-1, -1, 12, 12, thin), ((x + on, on, 6), [-2, -2, -1])):
                with self.subTest(x=x, thin=thin, cuts=len(cuts), opened=opened):
                    made = one(block, round_, *cuts, hollow(1, opened))
                    body = Body(steps.design(moved(made, x) if x else made))
                    self.assertIn(body.side((x + deep, deep, 6)), (None, False))
                    self.assertIn(body.side((x + deep, deep, 20)), (None, True))

    def test_a_slit_has_walls(self):
        """However thin it is, there is a wall above and below it. Where that cannot be told, nothing is decided."""
        near, far = [(1e-12, False), (6e-12, False), (6e-11, False), (3e-9, False), (1e-6, True)], [(1e-9, False), (5.4e-9, False), (1e-6, False), (1e-5, False), (1e-3, True)]
        for x, thin, sure in [(0, *one) for one in near] + [(90000, *one) for one in far]:
            for cuts in slits(-1, -1, 40, 102, thin):
                made = one(step("block", "new", box(0, 0, 100, 60)) | dict(to=26), *cuts, hollow(2))
                body = Body(steps.design(moved(made, x) if x else made))
                for z, inside in (12.5, True), (13.5, True), (7, False), (19, False):
                    with self.subTest(x=x, thin=thin, cuts=len(cuts), z=z):
                        self.assertIs(body.side((x + 20, 30, z)), inside if sure else None)

    def test_a_blend_beside_a_slit(self):
        """A slit ends the edge below it, however thin it is. So the edge above it stays sharp."""
        block = step("block", "new", box(0, 0, 100, 60)) | dict(to=26)
        for x, thin, sure in (0, 1e-12, False), (0, 6e-12, False), (0, 2e-9, True), (0, 1e-3, True), (90000, 1e-9, False), (90000, 5.4e-9, False), (90000, 1e-6, True):
            for cuts, kind in itertools.product(slits(-1, -1, 12, 12, thin), ("fillet", "chamfer")):
                with self.subTest(x=x, thin=thin, cuts=len(cuts), kind=kind):
                    made = one(block, *cuts, edges("blend", kind, 8, dict(type="through", point=[x, 0, 6])))
                    body = Body(steps.design(moved(made, x) if x else made))
                    self.assertEqual([body.side((x + 1, 1, z)) for z in (6, 20)], [False, True] if sure else [None, None])

    def test_random_cuts_at_almost_the_same_height(self):
        """In any order, and one of them is a slit through the edge. Nothing that is decided may be wrong."""
        draw, block, places = random.Random(1), step("block", "new", box(0, 0, 100, 60)) | dict(to=26), [(60, 30, 65, 35), (80, 10, 85, 15), (80, 45, 85, 50)]
        for turn in range(150):
            x = draw.choice((0, 90000))
            sure = 1e-14 * (x + 100)
            heights = [13 + k * sure * draw.choice((0.3, 1, 3, 100, 1e4, 1e7)) * draw.uniform(0.5, 1) for k in range(6)]
            low, high = sorted(draw.sample(heights, 2))
            if high - low < 1.05 * sure:
                continue
            cuts = [step(f"cut{k}", "cut", box(*place)) | {"from": draw.choice(heights), "to": 30} for k, place in enumerate(places[:draw.randint(0, 3)])]
            cuts.insert(draw.randint(0, len(cuts)), step("slit", "cut", box(-1, -1, 12, 12)) | {"from": low, "to": high})
            blend = edges("blend", draw.choice(("fillet", "chamfer")), 8, dict(type="through", point=[x, 0, 6]))
            made = one(block, *cuts, blend)
            body = Body(steps.design(moved(made, x) if x else made))
            with self.subTest(turn=turn, x=x, thin=high - low):
                self.assertIn(body.side((x + 1, 1, 6)), (None, False))
                self.assertIn(body.side((x + 1, 1, 20)), (None, True))

    def test_a_slit_in_a_housing_that_leans(self):
        """The same where the rounding has edges that are no simple curve."""
        block, lean = step("block", "new", box(0, 0, 100, 60)) | dict(to=26), math.tan(math.radians(1.5))
        walls = [extreme(*way) for way in ((1, 0, 0), (-1, 0, 0), (0, 1, 0), (0, -1, 0))]
        round_ = edges("round", "fillet", 8, dict(type="through", point=[13 * lean, 13 * lean, 13])) | dict(needs=["lean"])
        trims = [step("trimx", "cut", box(-1, -1, 1.5, 61)) | {"from": -1, "to": 27}, step("trimy", "cut", box(-1, -1, 101, 1.5)) | {"from": -1, "to": 27}]
        slit = step("slit", "cut", box(-1, -1, 12, 12)) | {"from": 13, "to": 13 + 5e-8}
        body = Body(steps.design(one(block, drafted("lean", 1.5, (0, 0, 0), UP, *walls), round_, *trims, slit, hollow(1, [-2, -2, -1]))))
        self.assertIn(body.side((2.853, 2.853, 6)), (None, False))
        self.assertIn(body.side((3.2195, 3.2195, 20)), (None, True))

    def test_two_cylinders_that_only_touch(self):
        """An upright one stands on a lying half one that is just as thick. If it goes down a little further, or is a little thicker, they have an edge
        in common, and then no wall may be in the wrong place."""
        draw, r = random.Random(1), 10
        for more, over, wall in [(0, 0, 1), (0, 0, 0.1), (1e-9, 0, 1), (-1e-9, 0, 1), (0, 1e-9, 1), (1e-6, 1e-7, 0.1), (-1e-6, 1e-7, 0.1), (0, 1e-7, 3)]:
            standing = step("block", "new", ring(0, 0, 2 * (r + more))) | {"from": 10 - over, "to": 40}
            lying = step("lying", "join", dict(path=[dict(to=[-r, 10]), dict(to=[r, 10], center=[0, 10], turn="left")])) | {"from": -30, "to": 30}
            lying["sketch"] = lying["sketch"] | dict(frame=dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 0, 1]))
            body = Body(steps.design(one(standing, lying, hollow(wall))))
            if not more and not over:
                self.assertEqual(body.zones(), [])

            def in_the_hollow(x, y, z, wall):
                """At an inside edge both walls go on until they meet. So under the upright one the hollow goes down as wide as it is."""
                lower = math.hypot(x, z - 10) < r - wall and abs(y) < 30 - wall and z < 10 - wall
                return lower or math.hypot(x, y) < r + more - wall and 10 - wall <= z < 40 - wall and (z >= 10 or math.hypot(x, z - 10) < r - wall)

            for _ in range(300):
                x = draw.choice((1, -1)) * (r - wall * draw.choice((0.5, 0.999, 1.001, draw.uniform(0, 2))))
                y, z = draw.uniform(-1, 1) * draw.choice((1e-5, 1e-3, 1, 9)), 10 + draw.uniform(-1, 1) * draw.choice((1e-7, 1e-4, 1e-2, 5))
                e = 3 * abs(more) + 3 * over + 1e-11
                sides = {in_the_hollow(x + a * e, y, z + b * e, wall + c * e) for a, b, c in itertools.product((1, -1), repeat=3)}
                if len(sides) == 1 and math.hypot(x, y) < r - 1e-5 and math.hypot(x, min(z - 10, 0)) < r - 1e-5:
                    with self.subTest(more=more, over=over, wall=wall, p=(x, y, z)):
                        self.assertIn(body.side((x, y, z)), (None, sides == {False}))

    def test_two_cylinders_that_cross(self):
        """At an inside edge both walls go on until they meet. So what is hollow in one of the two alone is hollow, and near the edge it can stay open."""
        draw = random.Random(1)
        for r, low, wall in (10, 5, 1), (10.01, 5, 1), (9.99, 5, 1), (10, 9, 0.2), (12, -5, 1), (4, 0, 0.5):
            standing = step("block", "new", ring(0, 0, 2 * r)) | {"from": low, "to": 40}
            lying = step("lying", "join", dict(path=[dict(to=[-10, 10]), dict(to=[10, 10], center=[0, 10], turn="left")])) | {"from": -30, "to": 30}
            lying["sketch"] = lying["sketch"] | dict(frame=dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 0, 1]))
            body, known = Body(steps.design(one(standing, lying, hollow(wall)))), 0
            for _ in range(500):
                x, y, z = draw.uniform(-r, r), draw.uniform(-r, r), draw.uniform(low - 1, 14)
                far = r - math.hypot(x, y), z - low, 40 - z, 10 - math.hypot(x, z - 10), 30 - abs(y), 10 - z
                deep = max(min(far[:3]), min(far[3:]))
                if deep > 1e-6 and abs(deep - wall) > 1e-6:
                    with self.subTest(size=(r, low, wall), p=(x, y, z)):
                        side = body.side((x, y, z))
                        self.assertIn(side, (None, deep < wall))
                        known += side is not None
            self.assertGreater(known, 0)

    def test_how_far_a_part_of_a_turn_goes(self):
        """At least as far as each of its points, also if it begins a little past a right angle, where the profile hardly counts, and not much farther."""
        draw, solid = random.Random(1), recipe.solid
        turns = [(90 + tiny, 120) for tiny in (5e-11, 5e-12, 1e-13, 0, -5e-11)] + [(0, 180), (0, 359.9999999), (-30, 200), (100, 460), (17, 18)]
        profiles = [("circle", (20.0, 0.0), 5.0)], [("arc", (20.0, 5.0), (20.0, -5.0), (20.0, 0.0), 1), ("line", (20.0, -5.0), (20.0, 5.0))]
        for (start, end), outer in itertools.product(turns, profiles):
            sketch = dict(origin=(0.0, 0.0, 0.0), x=(1.0, 0.0, 0.0), y=(0.0, 1.0, 0.0), outer=outer, holes=[])
            piece = solid.Revolution(sketch, dict(origin=(0.0, 0.0, 0.0), direction=(0.0, 1.0, 0.0)), math.radians(start), math.radians(end))
            ways = [tuple(k * c for c in way) for way in (piece.out, piece.side, piece.along) for k in (1, -1)]
            for way in ways + [solid.unit(tuple(draw.gauss(0, 1) for _ in range(3))) for _ in range(6)]:
                most = solid.highest(piece, way)
                spots = [solid.somewhere(part, k / 60)[0] for part in piece.sketch[0] for k in range(61)]
                found = max(solid.dot(piece.place(q, piece.low + (piece.high - piece.low) * k / 60), way) for q in spots for k in range(61))
                with self.subTest(turn=(start, end), outer=outer[0][0], way=way):
                    self.assertLessEqual(found, most + 1e-14)
                    self.assertLess(most, found + 0.1)

    def test_a_plane_that_almost_only_touches_a_ring(self):
        """If it cuts off a nanometre, the faces end much earlier than that. So it is not clear what is in the wall, however little it is."""
        def turned(high):
            out = step("block", "new", ring(20, high, 10)) | dict(type="revolve", axis=dict(point=[0, 0], direction=[0, 1]), to=360)
            return out | {"sketch": out["sketch"] | dict(frame=dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 0, 1]))}

        def beside(kind, high, start, low, leans=0):
            """A block from about x = 25 on, and from this y on."""
            out = step("flat", kind, box(low, high - 100, 50, high + 100)) | {"from": float(start), "to": 60}
            return out | {"sketch": out["sketch"] | dict(frame=dict(origin=[0, 0, 0], x=[0, 1, 0], y=[leans, 0, 1]))}

        # The first plane leans a little. The point is closer than the thickness to the face that is cut, straight across it.
        for high, start, leans, x in (1000, 25, "-1 / 1000000000000", 23.9999999995), (1_000_000, "24.99999995", 0, 23.999999975):
            body = Body(steps.design(one(turned(high), beside("cut", high, start, -50, leans), hollow(1))))
            self.assertIsNot(body.side((x, 0, high)), False, high)
        # A block that is joined goes on beyond the ring, and its hollow begins one thickness further in. Its face can end beside the ring.
        for high, start, low in (1_000_000, 24.999999997, -50), (0, 24.999999999999, -50), (0, 25, -50), (0, 24.999999999999, -1e-6), (0, 25, 0):
            body = Body(steps.design(one(turned(high), beside("join", high, start, low), hollow(0.001))))
            self.assertIsNot(body.side((25.0005, 1e-7, high)), False, (high, start, low))

    def test_a_plane_that_cuts_a_little_off_a_part_of_a_ring(self):
        """The ring is on one side of the point where they touch, and the plane has a tiny face there. How deep a point is inside what two forms have
        in common follows from both."""
        high, wall, draw = 1_000_000, 0.0001, random.Random(1)
        quarter = step("block", "new", ring(20, high, 10)) | dict(type="revolve", axis=dict(point=[0, 0], direction=[0, 1]), to=90)
        quarter["sketch"] = quarter["sketch"] | dict(frame=dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 0, 1]))
        for start in 24.99999992, 24.99999997, 24.999999997:
            flat = step("flat", "cut", box(-10, high - 10, 10, high + 10)) | {"from": start, "to": 40}
            flat["sketch"] = flat["sketch"] | dict(frame=dict(origin=[0, 0, 0], x=[0, 1, 0], y=[0, 0, 1]))
            body = Body(steps.design(one(quarter, flat, hollow(wall))))
            for _ in range(200):
                p = start - wall + draw.uniform(-2e-7, 2e-7), draw.uniform(1.5e-4, 3e-3), high
                out = math.hypot(p[0], p[1]) - 20
                self.assertIn(body.side(p), (None, min(5 - out, start - p[0]) < wall), (start, p))

    def test_an_open_rounding_that_goes_around_a_corner(self):
        """Nobody has said what is beside an open face that goes on smoothly, also where it does so in a ring."""
        path = [dict(to=[15, -9]), dict(to=[15, 9], center=[15, 0], turn="left"), dict(to=[-15, 9]), dict(to=[-15, -9], center=[-15, 0], turn="left")]
        cup = step("block", "new", dict(path=path)) | dict(to=20)
        off = 9 - 3 + 3 * math.sqrt(0.5)
        floor = dict(id="floor", type="fillet", needs=["block"], radius=3, edges=[dict(type="extreme", direction=DOWN)])
        body = Body(steps.design(one(cup, floor, hollow(1, (0, -off, 9 - off)))))
        self.assertEqual([body.side((x, -off + 0.4, 9 - off + 0.4)) for x in (14.8, 15.2)], [None, True])

    def test_steps_after_the_shell(self):
        """Posts in the hollow, cuts through a wall, blends of its edges, a mirror, and a second shell."""
        shell = hollow(2, UP)
        post = step("post", "join", ring(8, 10, 4)) | {"from": 2, "to": 9}
        self.check(self.body(BLOCK, shell, post), ("x", (0, 10, 5), 0, 2, 6, 10, 18, 20), ("z", (8, 10, 0), 0, 9))
        window = step("window", "cut", box(-1, 8, 3, 12)) | {"from": 4, "to": 6}
        self.check(self.body(BLOCK, shell, window), ("x", (0, 10, 5), 18, 20), ("x", (0, 10, 3.9), 0, 2, 18, 20))
        rim = dict(type="through", point=[10, 2, 10])
        body = self.body(BLOCK, shell, edges("round", "fillet", 3, upright(2, 2)), edges("bevel", "chamfer", 1, rim))
        self.check(body, ("x", (0, 5, 5), 0, 2, 18, 20), ("z", (10, 1.4, 0), 0, 9.6))
        inner = 5 - 3 / math.sqrt(2)
        self.assertEqual([body.side((c, c, 5)) for c in (inner - 1e-6, inner + 1e-6)], [True, False])
        twin = dict(id="twin", type="mirror", of="body", plane=dict(point=[20, 0, 0], normal=[1, 0, 0]))
        body = self.body(BLOCK, hollow(2, UP, [1, 0, 0]), twin)
        self.check(body, ("x", (0, 10, 5), 0, 2, 38, 40), ("z", (30, 10, 0), 0, 2))
        self.assertEqual([body.inside((20, 10, z)) for z in (1, 5)], [True, False])
        self.check(self.body(BLOCK, shell, hollow(0.5, name="again")), ("x", (0, 10, 5), 0, 0.5, 1.5, 2, 18, 18.5, 19.5, 20),
                   ("z", (10, 10, 0), 0, 0.5, 1.5, 2))

    def test_shells_of_repeats(self):
        """Three studs of 6 mm that are hollow from below, each with a wall around its hole."""
        row = [dict(id=f"{name}s", type="linear_pattern", of=[name], along=[dict(step=[20, 0, 0], count=3)])
               for name in ("stud", "hole")]
        block = step("block", "new", box(0, 0, 60, 20)) | dict(to=4)
        stud, hole = step("stud", "join", ring(10, 10, 12)) | dict(to=12), step("hole", "cut", ring(10, 10, 4)) | {"from": 8, "to": 13}
        body = self.body(block, stud, hole, *row, hollow(1, DOWN))
        walls = [m for x in (10, 30, 50) for m in (x - 6, x - 5, x - 3, x - 2, x + 2, x + 3, x + 5, x + 6)]
        self.check(body, ("x", (0, 10, 10), *walls), ("x", (0, 10, 2), 0, 1, 59, 60), *(("z", (x, 10, 0), 7, 8) for x in (10, 30, 50)))

    def test_which_faces_are_open(self):
        """Faces that a selector cannot tell apart are refused, and a point has to be on one face alone."""
        step_ = step("step", "cut", box(10, -1, 21, 21)) | {"from": 5, "to": 11}
        both_ = hollow(1, UP, (15, 10, 5))
        self.check(self.body(BLOCK, step_, both_), ("z", (5, 10, 0), 0, 1), ("z", (15, 10, 0), 0, 1), ("x", (0, 10, 7), 0, 1, 9, 10))
        for made, words in [
                (hollow(1, (0, 0, 5)), "several faces"), (hollow(1, (5, 5, 5)), "no face"), (hollow(1, (15, 10, 8)), "no face"),
                (hollow(1, *[[*way] for k in (1, -1) for way in ((k, 0, 0), (0, k, 0), (0, 0, k))]), "every face is open"),
                (hollow(5), "no room"), (hollow(12, UP), "no room"), (hollow(5.5, name="big"), "no room")]:
            with self.subTest(made):
                self.assertIn(words, both(one(BLOCK, made))["problem"])
        rod = step("block", "new", ring(0, 0, 10)) | dict(to=60)
        self.assertIn("no room", both(one(rod, hollow(5.5)))["problem"])
        # With just two walls it does not get to the end of its search. That is no pass.
        self.assertEqual(status(steps.design(one(rod, hollow(5))), design.history(one(rod, hollow(5)))), 2)
        # The two tops are 0.00005 mm apart, so none is named. At 0.0000005 mm both are, and at 0.001 mm only the higher one.
        for apart, words in (5e-5, "nearly as far"), (5e-7, None), (1e-3, None):
            low = step("low", "cut", box(10, -1, 21, 21)) | {"from": 10 - apart, "to": 11}
            if words:
                self.assertIn(words, both(one(BLOCK, low, hollow(1, UP)))["problem"])
            else:
                body = Body(steps.design(one(BLOCK, low, hollow(1, UP))))
                self.assertIs(body.side((15, 10, 9.5)), apart > 1e-6)
                self.assertIs(body.side((5, 10, 9.5)), False)

    def test_what_is_not_specified_is_not_decided(self):
        """And the rest is."""
        block, foot = step("block", "new", box(0, 0, 40, 20)), dict(type="through", point=[21, 10, 10])
        boss = step("boss", "join", ring(20, 10, 2)) | dict(to=18)
        body = Body(steps.design(one(block, boss, edges("foot", "fillet", 1, foot), hollow(2))))
        self.assertIsNone(body.side((20, 10, 8.1)))
        for spot, side in (((20, 10, 7.9), None), ((20, 10, 9.9), True), ((20, 10, 5), False), ((30, 10, 8.1), True),
                           ((30, 10, 7.9), False)):
            self.assertIs(body.side(spot), side, spot)
        # A bend of 0.05 rad.
        bent = step("block", "new", designs.corners([0, 0], [20, 0], [20, 10], [10, 10.5], [0, 10]))
        body = Body(steps.design(one(bent, hollow(1))))
        self.assertEqual([body.side(p) for p in ((10, 9.4, 5), (2, 9, 5), (2, 9.2, 5), (10, 5, 5))], [None, False, True, False])

    def test_mistakes(self):
        """A wall off by a thousandth, an open face left closed, another open face, a rounded corner, and a shell left out."""
        ell = step("block", "new", designs.corners([0, 0], [30, 0], [30, 10], [10, 10], [10, 30], [0, 30]))
        doc = one(ell, hollow(3, UP, (30, 5, 5)))
        asked, history = steps.design(doc), design.history(doc)
        self.assertEqual(status(asked, history), 0)
        rounded = one(*doc["steps"], edges("round", "fillet", 0.01, upright(7, 7)))
        self.assertEqual(status(asked, design.history(rounded)), 1)
        shell = lambda h: h["features"][1]
        for change in [
                lambda h: h["features"].pop(1), lambda h: shell(h).update(thickness=3.003),
                lambda h: shell(h).update(thickness=2.999999),
                lambda h: shell(h)["open"].pop(0), lambda h: shell(h)["open"].pop(1), lambda h: shell(h).update(open=[]),
                lambda h: shell(h)["open"][0].update(direction=[0, 0, -1]), lambda h: h["features"].insert(0, h["features"].pop(1))]:
            wrong = copy.deepcopy(history)
            change(wrong)
            with self.subTest(wrong["features"][1:]):
                self.assertEqual(status(asked, wrong), 1)

    def test_a_value_is_never_more_than_the_distance(self):
        """From a point inside to one outside it is at least as far as both values together."""
        for name, edit, asked, _ in VARIANTS:
            if name == "sensor-housing" and edit in (None, "open-end"):
                body, draw = Body(asked), random.Random(1)
                spots = [p for piece in body.pieces() for p in draw.sample(recipe.close(piece, draw), 12)]
                known = [(p, body.value(p)) for p in spots + list(recipe.scattered(body, draw))[::2]]
                inside, outside = [q for q in known if q[1] > body.sure], [q for q in known if q[1] < -body.sure]
                self.assertGreater(min(len(inside), len(outside)), 100)
                for (p, far), (q, other) in itertools.product(inside, outside):
                    self.assertLessEqual(far - other, math.dist(p, q) + 4 * body.sure, (p, q))

    def test_against_a_slow_way(self):
        """Random parts of boxes: a point is in the hollow if the cube around it, twice as wide as the wall, is all inside. All
        corners stay sharp, so that is the same."""
        for seed in range(60):
            draw = random.Random(seed)
            wall, blocks, made = draw.choice((0.5, 1, 1.3, 2)), [], []
            for k in range(draw.randint(1, 5)):
                low = [draw.randint(0, 14) * bool(k) for _ in range(3)]
                high = [a + draw.randint(2, 12) + 8 * (not k) for a in low]
                adds = not k or draw.random() < 0.55
                blocks.append((adds, low, high))
                what = "cut" if not adds else "join" if k else "new"
                made.append(step("abcde"[k], what, box(*low[:2], *high[:2])) | {"from": low[2], "to": high[2]})

            def solid(p):
                """By the last box that holds the point."""
                return next((adds for adds, low, high in blocks[::-1] if all(a < c < b for a, c, b in zip(low, p, high))), False)

            def cube(p):
                """Between the sides of the boxes nothing changes, so one point in each cell will do."""
                cells = []
                for i, c in enumerate(p):
                    marks = sorted({c - wall, c + wall, *(q[i] for _, *ends in blocks for q in ends if c - wall < q[i] < c + wall)})
                    cells.append([(a + b) / 2 for a, b in zip(marks, marks[1:])])
                return all(map(solid, itertools.product(*cells)))

            try:
                body = Body(steps.design(one(*made, hollow(wall, needs="a"))))
            except recipe.blends.Impossible:
                body = None
            for _ in range(60):
                spot = tuple(draw.uniform(-1, 27) for _ in range(3))
                hollow_ = solid(spot) and cube(spot)
                with self.subTest(seed=seed, spot=spot):
                    if body is None:
                        self.assertFalse(hollow_)
                    elif (side := body.side(spot)) is None:
                        self.assertTrue(any(zone.gap(spot) <= 0 for zone in body.zones()))
                    else:
                        self.assertIs(side, solid(spot) and not hollow_)


# A sketch on the floor and two that do not lie along x, y and z. In the last one, the way from a corner through the middle of a cube goes along x.
FRAME = dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 1, 0])
TILTED = dict(origin=[-15.35, -9.71, 9.21], x=[1, 2, 2], y=[2, 1, -2])
ON_A_CORNER = dict(origin=[0, 0, 0], x=[1, math.sqrt(2), 0], y=[1, -math.sqrt(0.5), math.sqrt(1.5)])


def placed(frame, *made):
    """Steps with their sketches in another place, and where a point of the sketch at some height is then."""
    x, y = solid.unit(frame["x"]), solid.unit(frame["y"])
    ways = x, y, solid.cross(x, y)
    spot = lambda *p: solid.at(frame["origin"], *zip(p, ways))
    out = []
    for one_ in made:
        one_ = copy.deepcopy(one_)
        if "sketch" in one_:
            one_["sketch"]["frame"] = frame
        for selector in one_.get("edges", []) + one_.get("open", []):
            if selector["type"] == "through":
                selector["point"] = list(spot(*selector["point"]))
        out.append(one_)
    return out, spot


class Unknown(unittest.TestCase):
    """Random parts showed these mistakes. In most of them an edge or a face counted as absent that was only hard to see."""

    def body(self, *made):
        return Body(steps.design(one(*made)))

    def check(self, body, *spots):
        for spot, side in spots:
            self.assertIs(body.side(spot), side, spot)

    def test_the_faces_beside_a_sharp_edge(self):
        """The two faces at a tip of 29 degrees. Right beside the edge the way across one of them leads out of the other."""
        tip = step("block", "new", designs.corners([0, 0], [20, 0], [10, 40]))
        half = math.atan2(10, 40)
        for opened in ([], [UP]):
            shell = hollow(1.5, *opened)
            body = self.body(tip, shell)
            self.check(body, *(((10, 40 - 10**-k, z), True) for k in range(1, 9) for z in (0.7, 5, 8)))
            # The ball at the tip is this far from it at first, all the way up.
            body = self.body(tip, shell, edges("round", "fillet", 0.5, dict(type="through", point=[10, 40, 5])))
            gap = 0.5 / math.sin(half) - 0.5
            self.check(body, *(((10, 40 - gap + off, z), off < 0) for off in (-1e-6, 1e-6) for z in (0.7, 1.4, 1.6, 5, 8)))

    def test_what_is_not_decided_does_not_double(self):
        """Each blend may change what is close to such a place. It is still one place."""
        block, foot = step("block", "new", box(0, 0, 40, 20)), step("boss", "join", ring(20, 10, 2)) | dict(to=18)
        made, corners = [block, foot, edges("foot", "fillet", 1, point(21, 10, 10)), hollow(2)], [upright(x, y) for x in (0, 40) for y in (0, 20)]
        before = len(Body(steps.design(one(*made))).zones())
        body = Body(steps.design(one(*made, *(edges(f"corner {k}", "fillet", 0.5, corner) for k, corner in enumerate(corners)))))
        self.assertGreater(before, 0)
        self.assertLessEqual(len(body.zones()), 5 * before)
        # At most as far away as all sizes together, and none of it is lost.
        self.assertIsNone(body.side((20, 10, 7.9)))
        self.assertIs(body.side((30, 10, 7.9)), False)

    def test_a_face_with_edges_that_are_not_decided(self):
        """Two chamfers use up one side and a little more, so what becomes of it is not decided. The top is there all the same, and has a
        wall."""
        block = step("block", "new", designs.corners([0, 0], [34.38, 0], [25.89, 32.65])) | dict(to=6.5)
        body = self.body(block, edges("bevel", "chamfer", 3.25 + 1e-7, point(17, 0, 0), point(17, 0, 6.5)), hollow(0.48))
        self.assertTrue(body.zones())
        self.check(body, *(((x, y, z), side) for x, y in ((22, 14), (24, 20), (20, 16))
                           for z, side in ((6.47, True), (6.1, True), (5.9, False), (0.6, False), (0.4, True))))

    def test_a_corner_says_nothing_about_the_far_side(self):
        """One corner of a square boss is outside a round one. Around the rest of the foot the wall is as usual."""
        block, round_ = step("block", "new", box(0, 0, 40, 40)), step("round", "join", ring(20, 20, 8)) | dict(to=18)
        square = step("square", "join", box(18, 18, 23.2, 23.2)) | dict(to=15)
        body = self.body(block, round_, square, hollow(2))
        for k in range(24):
            turn = math.radians(110 + 10 * k)
            if turn > math.radians(340):
                break
            for r, z, side in (2.1, 8.1, True), (3.9, 9.9, True), (1.9, 8.1, False), (2.1, 7.9, False):
                self.check(body, ((20 + r * math.cos(turn), 20 + r * math.sin(turn), z), side))

    def test_an_open_face_that_carries_on_smoothly(self):
        """How far the walls beside it go on is not specified, in whatever way the numbers are rounded."""
        block = step("block", "new", dict(path=[dict(to=[0, 0]), dict(to=[37.49, 0]), dict(
            to=[37.49, 27.21], center=[37.49, 13.605], turn="left"), dict(to=[0, 27.21])]))
        for frame in FRAME, TILTED:
            made, spot = placed(frame, block, hollow(2.3, (37.49 + 13.605, 13.605, 5)))
            body = self.body(*made)
            self.check(body, *((spot(43, y, 5), None) for y in (1.4, 2.2, 25.1, 25.8)))
            self.check(body, (spot(20, 2.2, 5), True), (spot(20, 2.4, 5), False), (spot(20, 13, 5), False))

    def test_a_circle_is_searched_all_the_way_round(self):
        """It meets a plane at every 15 degrees, also where two parts of the search meet."""
        see = blends.Around((1.0, 2.0, 3.0), (0.0, 0.0, 1.0))
        circle = blends.Curve(see, (5.0, 0.0), 0.0, math.tau)
        for k in range(24):
            turn = k * math.pi / 12
            found = circle.through(blends.Surface("plane", see.origin, see.onward(turn)))
            for want in turn, (turn + math.pi) % math.tau:
                self.assertTrue(any(abs(math.remainder(t - want, math.tau)) < 1e-9 for t in found), (k, found))
        # A round face that it only touches, where numbers are large.
        see = blends.Around((332.5, 255.5, -299.0), solid.unit((1, 2, -2)))
        circle = blends.Curve(see, (0.41, 0.0), 0.0, math.tau)
        for k in range(24):
            turn = 0.1 + k * math.pi / 12
            out = solid.minus(see.place((1.0, 0.0), turn), see.origin)
            axis = solid.at(circle.place(turn), (1.26, see.way), (500, out))
            face = blends.Surface("turned", axis, solid.unit(out), ("line", (1.26, 0.0), (0.0, 1.0)))
            self.assertTrue(any(abs(math.remainder(t - turn, math.tau)) < 1e-4 for t in circle.through(face)), k)

    def test_a_very_narrow_hole(self):
        """Its two walls are almost one place. A fillet that would touch the top right there has no room, and one whose edge the hole cuts
        does not go through it. That may also stay open, but it is never a part with a whole fillet."""
        tube, disc = step("tube", "new", ring(0, 0, 40)), lambda x, y, d: step("bore", "cut", ring(x, y, d)) | {"from": -1, "to": 11}
        for name, block, spot, edge, inside in (
                ("in the way", BLOCK, (11.2345, 2), (3, 0, 10), (4, 0.1, 9.9)), ("across the edge", BLOCK, (11.2345, 0), (3, 0, 10), None),
                ("in the way of a round one", tube, (10.8, 14.4), (0, 20, 10), (0, 19.9, 9.9)),
                ("across a round edge", tube, (12, 16), (0, 20, 10), None)):
            for d in (1, 0.1, 1e-2, 1e-3, 1e-4, 1e-5, 1e-6):
                with self.subTest(name, d=d):
                    made = [block, disc(*spot, d), dict(id="round", type="fillet", needs=[block["id"]], radius=2, edges=[point(*edge)])]
                    try:
                        body = self.body(*made)
                    except blends.Impossible as error:
                        self.assertIn("a face ends before the blend touches it", str(error))
                        continue
                    self.assertTrue(body.zones())
                    self.assertTrue(d < 1e-5 or inside is None)
                    if inside:
                        self.assertIsNone(body.side(inside))
        # Far from the origin it can be too narrow to feel out what is in it. Then nothing is said about the fillet.
        for x, d in itertools.product((0, 1e3, 99_980, 750_000), (1, 1e-2, 1e-4, 1e-6, 1e-7, 1e-9)):
            for y in (2, 0):
                with self.subTest(x=x, y=y, d=d):
                    made = [step("block", "new", box(x, 0, x + 20, 20)), disc(x + 11.2345, y, d),
                            dict(id="round", type="fillet", needs=["block"], radius=2, edges=[point(x + 3, 0, 10)])]
                    # A gap this thin counts as closed.
                    closed = d <= 40e-14 * (x + 20)
                    try:
                        body = self.body(*made)
                    except blends.Impossible as error:
                        self.assertIn("a face ends before the blend touches it", str(error))
                        self.assertFalse(closed)
                        continue
                    self.assertTrue(body.zones() or closed)
        # One that only just reaches the line, from beyond it and from the edge's side. By about 1e-13 of the largest coordinate it may count as
        # touching, and nothing more is accepted.
        for x, d, over in itertools.product((0, 1e3, 99_980, 750_000), (1, 1e-2, 1e-4), (0, 1.4, 1.8, 3, 10, 100)):
            deep = over * 1e-13 * (x + 20)
            r = 18 + d / 2 - deep
            for block, spot, edge in ((step("block", "new", box(x, 0, x + 20, 14)), (x + 11.2345, 2 + d / 2 - deep), (x + 3, 0, 10)),
                                      (step("tube", "new", ring(x, 0, 40)), (x - 0.6 * r, 0.8 * r), (x, 20, 10))):
                with self.subTest(block["id"], x=x, d=d, over=over):
                    made = [block, disc(*spot, d), dict(id="round", type="fillet", needs=[block["id"]], radius=2, edges=[point(*edge)])]
                    try:
                        whole = not self.body(*made).zones()
                    except blends.Impossible as error:
                        self.assertIn("a face ends before the blend touches it", str(error))
                        whole = False
                    self.assertEqual(whole, over == 0)
        # Both places are found, however close they are, and none outside of the line.
        line = blends.Curve(blends.Along((0.0, 0.0, 0.0), (1.0, 0.0, 0.0)), (0.0, 0.0), -10.0, 10.0)
        for r in (10.0**-k for k in range(9)):
            wall = blends.Surface("turned", (1.2345, 0.0, 0.0), (0.0, 0.0, 1.0), ("line", (r, 0.0), (0.0, 1.0)))
            found = line.through(wall)
            for side in (-1, 1):
                self.assertLess(min(abs(t - 1.2345 - side * r) for t in found), 1e-4 * r, r)
        end = blends.Surface("turned", (-9.99995, 0.0, 0.0), (0.0, 0.0, 1.0), ("line", (0.00012, 0.0), (0.0, 1.0)))
        self.assertTrue(all(-10 <= t <= 10 for t in line.through(end)))

    def test_a_part_of_a_turn(self):
        """The outside of a ring that is 266 degrees round, with its walls, and a bevel of its top edges."""
        frame = dict(origin=[0, 0, 0], x=[2, -2, 1], y=[1, 2, 2])
        outline = designs.corners([6, 0], [17, 0], [17, 10], [11, 10], [11, 24], [6, 24])
        block = step("block", "new", outline) | dict(type="revolve", axis=dict(point=[0, 0], direction=[0, 1]), to=266)
        [block], spot = placed(frame, block)
        body = self.body(block, hollow(0.6))
        for turn in range(10, 260, 10):
            c, s = math.cos(math.radians(turn)), -math.sin(math.radians(turn))
            self.check(body, *((spot(r * c, 5, r * s), side) for r, side in ((16.9, True), (16.5, True), (16.3, False))))
        bevel = edges("bevel", "chamfer", 0.3, dict(type="extreme", direction=list(solid.unit(frame["y"]))))
        body = self.body(block, bevel)
        self.check(body, (spot(0, 23.99, -8), True), (spot(0, 23.95, -10.9), False), (spot(0, 23.65, -10.9), True))

    def test_a_search_for_an_edge_gives_up(self):
        """A bevel is almost parallel to the end of a part of a turn, right beside a place that is not decided."""
        outline = designs.corners([3.52, 0], [21.355, 0], [21.355, 4.68], [12.4375, 4.68], [12.4375, 10.92], [3.52, 10.92])
        block = step("block", "new", outline) | dict(type="revolve", axis=dict(point=[0, 0], direction=[0, 1]), to=273.8)
        frame = dict(origin=[-0.04, 6.13, 13.57], x=[2, -2, 1], y=[1, 2, 2])
        [block], spot = placed(frame, block)
        bevel = edges("bevel", "chamfer", 0.3, dict(type="extreme", direction=list(solid.unit(frame["y"]))))
        search, counts = shells.Skin.crossing, []

        def counted(skin, a, b):
            with patch.object(skin.body, "value", wraps=skin.body.value) as value:
                found = search(skin, a, b)
            counts.append(value.call_count)
            return found

        with patch.object(shells.Skin, "crossing", counted):
            body = self.body(block, bevel, hollow(0.5))
        self.assertLess(max(counts), 2 * shells.CELLS)
        self.check(body, (spot(0, 2, -21.3), True), (spot(0, 2, -15), False), (spot(0, 0.4, -15), True))

    def test_the_wall_behind_three_faces(self):
        """It goes further from the corner than beside an edge, in whatever direction the corner looks."""
        block = step("block", "new", box(0, 0, 40, 40)) | dict(to=20)
        pocket = step("pocket", "cut", box(10, 10, 30, 30)) | {"from": 10, "to": 30}
        for frame in FRAME, TILTED, ON_A_CORNER:
            made, spot = placed(frame, block, pocket, hollow(2))
            self.check(self.body(*made), *((spot(10 - a, 10 - b, 10 - c), max(a, b, c) < 2)
                                           for a, b, c in itertools.product((0.1, 1.1, 1.99, 2.01), repeat=3)))

    def test_a_corner_that_is_not_decided(self):
        """A bevel ends at a hole, so four pieces of the part meet there. What is under the bevel close by is no hollow."""
        block = step("block", "new", designs.corners([0, 0], [39.22, 0], [34.21, 29.56])) | dict(to=8.71)
        hole = step("hole", "cut", box(8.565, 12.595, 16.215, 23.14)) | {"from": -1, "to": 28}
        bevel = edges("bevel", "chamfer", 1.41, dict(type="through", point=[25, 25 * 29.56 / 34.21, 8.71]))
        body = self.body(block, hole, bevel, hollow(0.37))
        for x in (16.22, 16.25, 16.3):
            self.assertIsNot(body.side((x, 12.2249, 8.3401)), False, x)
        self.check(body, ((25, 10, 4), False), ((25, 10, 0.3), True))

    def test_an_open_side_of_a_boss(self):
        """It ends the wall of the floor that would go on under the boss, but not the one between the floor and another side."""
        block, boss = step("block", "new", box(0, 0, 30, 30)), step("boss", "join", box(10, 10, 20, 25)) | dict(to=16)
        body = self.body(block, boss, hollow(1, (20, 17, 13)))
        self.check(body, *(((x, y, 9.5), side) for x in (15, 19.1, 19.9) for y, side in ((24.1, True), (24.9, True), (23.9, x < 11), (17, False))),
                   *(((x, 24.5, z), z > 9) for x in (15, 19.1, 19.9) for z in (8.9, 9.1, 9.9, 12)), ((20.1, 17, 9.5), True))

    def test_an_open_side_inside_the_wall_of_another(self):
        """Of two round plates that nearly cover each other the right one is open at its side. Behind the left one its
        surface runs on inside the wall all the way round, and nothing says how far it ends that."""
        right, left = step("block", "new", ring(0, 0, 22)), step("left", "join", ring(-1.3, 0, 22))
        body = self.body(right, left, hollow(1.6, (11, 0, 5)))
        self.check(body, ((-12.2, 0, 5), True), ((-11.1, 0, 5), True), ((-10.95, 0, 5), None), ((-10.5, 0, 5), False))

    def test_selectors_that_name_one_face_twice(self):
        """One of two cubes is open at the top. The other top lies in the same plane and keeps its wall."""
        left, right = step("block", "new", box(0, 0, 10, 10)), step("right", "join", box(20, 0, 30, 10))
        tilted = [[k * math.sin(0.1), 0, math.cos(0.1)] for k in (-1, 1)]
        for opened in ([(5, 5, 10), (6, 5, 10)], [tilted[0], (6, 5, 10)], [tilted[0]] * 2):
            body = self.body(left, right, hollow(1, *opened))
            self.check(body, ((5, 5, 9.5), False), ((5, 5, 5), False), ((25, 5, 9.5), True), ((25, 5, 8.5), False))
        # With each of them named, by whatever, there is no wall left at the top.
        for opened in ([(5, 5, 10), (25, 5, 10), (6, 5, 10)], tilted, [UP, (6, 5, 10)]):
            body = self.body(left, right, hollow(1, *opened))
            self.check(body, ((5, 5, 9.5), False), ((25, 5, 9.5), False), ((25, 5, 0.5), True))

    def test_a_direction_where_there_is_none(self):
        """In the middle of a ball and of the tube of a ring."""
        for face in (blends.Surface("ball", (1, 2, 3), None, 4), blends.Surface("turned", (1, 2, 3), (0, 0, 1), ("line", (4, 0), (0, 1))),
                     blends.Surface("turned", (1, 2, 3), (0, 0, 1), ("circle", (4, 0), 1))):
            for p in (1, 2, 3), (5, 2, 3):
                self.assertAlmostEqual(math.hypot(*blends.normal(face, p)), 1)


def top(z):
    return [dict(type="through", point=[10, 10, z])]


def by_faces(kind, **more):
    """A feature of a history that edits the top of the block, or what goes through its middle."""
    size = dict(move_faces=dict(by=[0, 0, 5]), delete_faces={}, resize_chamfer=dict(distance=1.5)).get(kind, dict(radius=4.0))
    return dict(type=kind, name="Edit", faces=top(10)) | size | more


KINDS = "move_faces", "delete_faces", "resize_hole", "resize_fillet", "resize_chamfer"


class Direct(unittest.TestCase):
    """Edits by faces. The checker reads them and says whether they are the same, and not what they make."""

    def doc(self, *direct, **change):
        """A block with a hole, and an edit of it with a direct form."""
        hole = step("hole", "cut", ring(10, 10, "hole")) | {"from": -1, "to": 30, "needs": ["block"]}
        sizes = dict(high=dict(value=10, min=5, max=20), hole=dict(value=6, min=3, max=9))
        edit = dict(id="edit", change=change or dict(high="high + 0.1", hole="hole + 2"), direct=[*direct])
        return one(BLOCK | dict(to="high"), hole) | dict(dimensions=sizes, edits=[edit])

    def history(self, *more):
        doc = one(BLOCK)
        return design.history(doc) | dict(format="lupabench.history/3", features=[*design.history(doc)["features"], *more])

    def compiled(self, doc, *edits, direct=True):
        with tempfile.NamedTemporaryFile("w", suffix=".json") as file:
            file.write(json.dumps(doc))
            file.flush()
            return recipe.compiled(file.name, edits, direct)

    def test_the_examples(self):
        tried = 0
        for name in designs.EXAMPLES:
            doc = example(name)
            for edit in (edit["id"] for edit in doc["edits"] if "direct" in edit):
                with self.subTest(name, edit=edit):
                    asked, history = steps.direct(doc, [edit]), recipe.compiled(ROOT / f"fixtures/designs/{name}.json", [edit], True)
                    self.assertEqual(status(asked, history), 0)
                    for k in range(len(steps.design(doc)), len(asked)):
                        for change in self.changes(history["features"][k]):
                            wrong = copy.deepcopy(history)
                            change(wrong["features"][k])
                            tried += 1
                            self.assertEqual(status(asked, wrong), 2, wrong["features"][k])
                    self.assertEqual(status(asked, history | dict(features=history["features"][:-1])), 2)
                    # The other form is another way, and nobody here can tell where it leads.
                    self.assertEqual(status(asked, self.compiled(doc, edit, direct=False)), 2)
        self.assertGreater(tried, 30)

    def changes(self, feature):
        """The least change of each number, and of what is named."""
        def nudge(numbers, k):
            numbers[k] = math.nextafter(numbers[k], 1e6)

        for name in {"radius", "distance"} & {*feature}:
            yield lambda f, name=name: nudge(f, name)
        if "by" in feature:
            yield from (lambda f, k=k: nudge(f["by"], k) for k in range(3))
        for name in {"point", "direction"} & {*feature["faces"][0]}:
            yield from (lambda f, name=name, k=k: nudge(f["faces"][0][name], k) for k in range(3))
        yield lambda f: f["faces"].append(dict(type="through", point=[1, 2, 3]))

    def test_places_before_and_sizes_after(self):
        """The amount is worked out exactly, so 10.1 less 10 is a tenth, and rounded once."""
        doc = self.doc(
            dict(type="move_faces", to=[0, "hole / 4", "high"], faces=[dict(type="extreme", direction=[0, 0, "high"])]),
            dict(type="resize_hole", diameter="hole", faces=[dict(type="through", point=["10 + hole / 2", 10, "high / 2"])]),
            dict(type="resize_fillet", radius="hole / 5", faces=top("high")),
            dict(type="resize_chamfer", distance="high", faces=top("high")), dict(type="delete_faces", faces=top("high")))
        asked = steps.direct(doc, ["edit"])
        self.assertEqual(asked[:2], steps.design(doc))
        self.assertEqual(asked[2:], [
            dict(id="edit/1", type="move_faces", by=(0.0, 0.5, 0.1), faces=[dict(type="extreme", direction=(0.0, 0.0, 1.0))]),
            dict(id="edit/2", type="resize_hole", radius=4.0, faces=[dict(type="through", point=(13.0, 10.0, 5.0))]),
            dict(id="edit/3", type="resize_fillet", radius=1.6, faces=[dict(type="through", point=(10.0, 10.0, 10.0))]),
            dict(id="edit/4", type="resize_chamfer", distance=10.1, faces=[dict(type="through", point=(10.0, 10.0, 10.0))]),
            dict(id="edit/5", type="delete_faces", faces=[dict(type="through", point=(10.0, 10.0, 10.0))])])
        self.assertEqual(status(asked, self.compiled(doc, "edit")), 0)

    def test_only_the_last_edit_is_done_directly(self):
        doc = self.doc(dict(type="move_faces", to=[0, 0, "high"], faces=top("high")), high="high * 1.1")
        doc["edits"].insert(0, dict(id="first", change=dict(high=12)))
        asked = steps.direct(doc, ["first", "edit"])
        self.assertEqual(asked[:-1], steps.design(doc, ["first"]))
        self.assertEqual((asked[-1]["by"], asked[-1]["faces"][0]["point"]), ((0.0, 0.0, 1.2), (10.0, 10.0, 12.0)))
        self.assertEqual(status(asked, self.compiled(doc, "first", "edit")), 0)
        for edits, words in ([], "no edit to do"), (["edit", "first"], "no direct form"), (["none"], "no edit 'none'"):
            with self.assertRaisesRegex(ValueError, words):
                steps.direct(doc, edits)

    def test_wrong_direct_edits(self):
        move, bore = dict(type="move_faces", to=[0, 0, "high"], faces=top(10)), dict(type="resize_hole", diameter="hole", faces=top(10))
        less = lambda made, name: {k: v for k, v in made.items() if k != name}
        for made, words in [
                (less(move, "to"), "'to' is missing"), (less(move, "faces"), "'faces' is missing"), (less(move, "type"), "'type' is missing"),
                (less(move, "to") | dict(by=[0, 0, 1]), "'to' is missing"), (move | dict(by=[0, 0, 1]), "'by' is not known"),
                (move | dict(name="x"), "'name' is not known"), (move | dict(to=[0, 0]), "3 numbers"), (move | dict(to=[0, 0, "low"]), "not defined"),
                (move | dict(to=[0, 0, 10]), "moves less than"), (move | dict(to=["sqrt(2) - 2 / sqrt(2)", 0, 0]), "moves less than"),
                (move | dict(to=[0, 0, "high / 100000000"]), "moves less than"), (move | dict(to=[0, 0, "high + 100000"]), "further than 100000"),
                (move | dict(faces=[dict(type="through", point=[100001, 0, 0])]), "further than 100000"),
                (move | dict(faces=[]), "empty"), (move | dict(faces="all"), "a list"),
                (move | dict(faces=[dict(type="all")]), "one of through, extreme"), (move | dict(faces=[dict(type="through")]), "'point' is missing"),
                (move | dict(faces=[dict(type="extreme", direction=[0, 0, 0])]), "no length"),
                (less(bore, "diameter"), "'diameter' is missing"), (less(bore, "diameter") | dict(radius=4), "'diameter' is missing"),
                (bore | dict(diameter="hole - 8"), "a diameter is from"), (bore | dict(diameter=-1), "a diameter is from"),
                (dict(type="resize_fillet", radius=0, faces=top(10)), "a radius is from"),
                (dict(type="resize_chamfer", distance=0, faces=top(10)), "a distance is from"),
                (dict(type="resize_chamfer", radius=1, faces=top(10)), "'distance' is missing"),
                (dict(type="delete_faces", faces=top(10), radius=1), "'radius' is not known"),
                (dict(type="thicken", faces=top(10)), "one of move_faces"), (dict(type="fillet", faces=top(10)), "one of move_faces")]:
            with self.subTest(made), self.assertRaisesRegex(ValueError, f"edit 'edit': direct edit 2: .*{words}"):
                steps.direct(self.doc(move, made), ["edit"])
        for count in 0, 21:
            with self.assertRaisesRegex(ValueError, "1 to 20 edits"):
                steps.direct(self.doc(*[move] * count), ["edit"])
        # The design that the edit leaves has to be sound as well.
        with self.assertRaisesRegex(ValueError, "no dimension 'wide'"):
            steps.direct(self.doc(move, wide=3), ["edit"])

    def test_a_history(self):
        for kind in KINDS:
            made = by_faces(kind)
            read = steps.history(self.history(made))[1]
            want = {k: tuple(v) if k == "by" else v for k, v in made.items() if k not in ("name", "faces")}
            self.assertEqual(read, want | dict(id="2", faces=[dict(type="through", point=(10.0, 10.0, 10.0))]))
            wrong = [(made | dict(faces=[]), "empty"), (made | dict(faces=[dict(type="all")]), "one of through, extreme"),
                     (made | dict(faces=[dict(type="extreme", direction=[0, 0, 2])]), "length 1"),
                     (made | dict(needs=[]), "'needs' is not known"), (made | dict(name=1), "a text")]
            wrong += [({k: v for k, v in made.items() if k != name}, f"{name!r} is missing") for name in made]
            wrong += [(made | {name: value}, words) for name in {"radius", "distance"} & {*made}
                      for value, words in ((0, "not above zero"), (-1, "not above zero"), ("4", "not a number"))]
            if "by" in made:
                wrong += [(made | dict(by=[0, 0, 0]), "nowhere"), (made | dict(by=[1, 0]), "3 numbers")]
            for feature, words in wrong:
                with self.subTest(feature), self.assertRaisesRegex(ValueError, f"feature 2: .*{words}"):
                    steps.history(self.history(feature))
            with self.assertRaisesRegex(ValueError, "nothing before it"):
                steps.history(self.history() | dict(features=[made]))
            with self.assertRaisesRegex(ValueError, "one of extrude"):
                steps.history(self.history(made) | dict(format="lupabench.history/2"))
            plane = dict(origin=[0, 0, 0], normal=[1, 0, 0])
            for names in ["Edit"], ["block", "Edit"]:
                mirror = dict(type="mirror", name="Twin", of=dict(type="features", names=names), plane=plane)
                with self.assertRaisesRegex(ValueError, "an edit by faces cannot be copied"):
                    steps.history(self.history(made, mirror))
            # The whole body can be copied, with what was done to it.
            steps.history(self.history(made, dict(type="mirror", name="Twin", of=dict(type="body"), plane=plane)))
        with self.assertRaisesRegex(ValueError, "one of extrude"):
            steps.history(self.history(by_faces("delete_faces", type="thicken")))

    def test_what_it_cannot_tell_does_not_pass(self):
        for kind in KINDS:
            with self.assertRaisesRegex(recipe.Undecided, "step 2 is an edit by faces"):
                Body(steps.history(self.history(by_faces(kind))))
            self.assertEqual(status(steps.design(one(BLOCK)), self.history(by_faces(kind))), 2)
        with tempfile.TemporaryDirectory() as folder:
            case = Path(folder, "cases/two.json")
            case.parent.mkdir()
            edited, plain = self.history(by_faces("move_faces")), self.history()
            for more, want in ({}, 2), (dict(rebuilt=plain), 0):
                case.write_text(json.dumps(dict(history=edited, expected=dict(witnesses=[[[5, 5, 5], True]])) | more))
                code, text = Command.run_(self, "--cases", folder)
                self.assertEqual((code, "'not decided': 1" in text, "Traceback" in text), (want, want == 2, False), text)

    def test_the_command(self):
        block = ROOT / "fixtures/designs/bearing-block.json"
        name = "bearing-block--taller, done directly: "
        words = block, "--edit", "taller", "--direct"
        self.assertEqual(Command.run_(self, *words), (0, f"{name}the same steps, and what edits by faces make is not worked out\n"))
        code, text = Command.run_(self, *words, "--point", 0, 0, 1)
        self.assertEqual((code, text.startswith(f"{name}not decided: step taller/1 is an edit by faces")), (2, True), text)
        history = recipe.compiled(block, ["taller"], True)
        history["features"][-1]["by"][2] += 1
        with tempfile.NamedTemporaryFile("w", suffix=".json") as file:
            file.write(json.dumps(history))
            file.flush()
            code, text = Command.run_(self, *words, "--history", file.name)
            self.assertEqual((code, text.startswith(f"{name}NOT THE SAME STEPS: step taller/1")), (2, True), text)
            code, text = Command.run_(self, block, "--history", file.name)
            self.assertEqual((code, "NOT THE SAME STEPS" in text), (2, True), text)
        self.assertEqual(Command.run_(self, block, "--direct"), (1, "recipe: there is no edit to do directly\n"))


def nudged(made, i, along=False):
    """Step `i` moved by a tenth of its width, and a tenth too large or too small. The same for each section of a loft by itself. A
    slot can be moved along its way without changing the part, so an outline moves that way only with `along`."""
    out = [mistakes.scaled(made, i, factor) for factor in (0.9, 1.1)] if made[i]["type"] != "mirror" else []
    places = [made[i]] if i and mistakes.placed_in(made[i]) and made[i]["type"] != "revolve" else []
    for j, section in enumerate(made[i].get("sections", ())):
        places += [dict(type="loft", sections=[section], number=j)] if "frame" in section else []
    for place in places:
        # The corners of half a disc are in one line, and have a width in one direction only.
        wide = mistakes.extent(place)
        least = min(width for width in wide if width)
        ways = [(sign * least / 10, way) for way in (0, 1) if along or wide[way] < least * 1.000001 for sign in (-1, 1)]
        if place is made[i]:
            out += [mistakes.shifted(made, i, *way) for way in ways]
            continue
        for changed in [mistakes.shifted([place], 0, *way) for way in ways] + [mistakes.scaled([place], 0, factor) for factor in (0.9, 1.1)]:
            features = copy.deepcopy(made)
            features[i]["sections"][place["number"]] = changed[0]["sections"][0]
            out.append(features)
    return out


class Points(unittest.TestCase):
    """No kernel is needed to see that a step that moved by a tenth of its width, or is a tenth too large or too small, has a test
    point on its wrong side."""

    def wrong(self, doc, history, features):
        body = Body(steps.history(history | dict(features=features)))
        return [p for p, inside in doc["expected"]["witnesses"] if body.inside(p) is (not inside)]

    def test_they_notice_a_step_that_is_off_by_a_tenth(self):
        """In the parts whose holes, slots and chamfers cross the way of an edit."""
        families, tried = suites.CROSSING_FAMILIES, 0
        records = [(k, v) for k, v in precision.records(24 * len(families), 1, families, crossings.case) if not intelligence.holdout(k)]
        for _, data in records[::3]:
            doc = json.loads(data)
            made = doc["rebuilt"]["features"]
            for i in range(1, len(made)):
                if "profiles" not in made[i]:
                    continue
                for features in [made, *nudged(made, i)]:
                    with self.subTest(doc["parameters"], step=made[i]["name"], right=features is made):
                        self.assertEqual(bool(self.wrong(doc, doc["rebuilt"], features)), features is not made)
                    tried += 1
        self.assertGreater(tried, 1000)

    def test_they_notice_it_in_sweeps_lofts_and_drafts(self):
        """Here a chamfer, a draft and each section of a loft can be off as well. Every setting of the dials is tried in one size and place."""
        families, tried, refused = suites.SHAPE_FAMILIES, 0, 0
        records = [(k, v) for k, v in precision.records(24 * len(families), 1, families, shapes.case) if not intelligence.holdout(k)]
        for number in range(0, len(records), 4):
            doc = json.loads(records[number + number // 4 % 4][1])
            made = doc["history"]["features"]
            self.assertEqual(self.wrong(doc, doc["history"], made), [])
            for i, step in enumerate(made):
                if not i and step["type"] not in ("sweep", "loft"):
                    continue
                for features in nudged(made, i, along=True):
                    with self.subTest(doc["parameters"], step=step["name"]):
                        try:
                            self.assertTrue(self.wrong(doc, doc["history"], features))
                        except (blends.Impossible, ValueError):
                            # It no longer meets the face that a later step needs. No kernel can build that.
                            refused += 1
                    tried += 1
        self.assertGreater(tried, 700)
        self.assertLess(refused, tried / 5)


# Sweeps, lofts, extrusions up to a face, unequal chamfers and drafts.


def sketch(outer, origin=(0, 0, 0), x=(1, 0, 0), y=(0, 1, 0), holes=()):
    region = dict(outer=outer) | (dict(holes=list(holes)) if holes else {})
    return dict(frame=dict(origin=list(origin), x=list(x), y=list(y)), regions=[region])


def path(*parts):
    """An outline of lines. A part with a center is an arc to the left."""
    return dict(path=[dict(to=list(p)) if len(p) == 2 else dict(to=list(p[:2]), center=list(p[2:]), turn="left") for p in parts])


def extruded(name, operation, outer, low, high, *frame, needs=(), **more):
    return dict(id=name, type="extrude", operation=operation, sketch=sketch(outer, *frame, **more), needs=list(needs)) | {"from": low, "to": high}


def swept(name, operation, outer, route, *frame, needs=(), closed=None, **more):
    route = [dict(at=list(stop[:3])) | (dict(bend=stop[3]) if len(stop) > 3 else {}) for stop in route]
    made = dict(id=name, type="sweep", operation=operation, sketch=sketch(outer, *frame, **more), route=route, needs=list(needs))
    return made | ({} if closed is None else dict(closed=closed))


def lofted(name, operation, *sections, needs=()):
    return dict(id=name, type="loft", operation=operation, sections=list(sections), needs=list(needs))


def up_to(name, face, outer, *frame, operation="join", needs=("block",)):
    return {"id": name, "type": "extrude_to_face", "operation": operation, "needs": list(needs), "face": face, "from": 0,
            "sketch": sketch(outer, *frame)}


def through(*point):
    return dict(type="through", point=list(point))


def extreme(*way):
    return dict(type="extreme", direction=list(way))


def uneven(name, edge_points, *faces, needs=("block",), **sizes):
    return dict(id=name, type="unequal_chamfer", needs=list(needs), faces=list(faces), edges=list(edge_points)) | sizes


def drafted(name, angle, origin, normal, *faces, needs=("block",)):
    return dict(id=name, type="draft", needs=list(needs), angle=angle, plane=dict(point=list(origin), normal=list(normal)), faces=list(faces))


class Place:
    """A part somewhere else: larger or smaller, turned in space, and moved. All of its steps are moved, and not what comes out."""

    def __init__(self, scale=1, move=(0, 0, 0), turned=True):
        # Both columns and rows are square to each other, and nothing is along an axis any more.
        self.rows = [[2 / 3, -1 / 3, 2 / 3], [2 / 3, 2 / 3, -1 / 3], [-1 / 3, 2 / 3, 2 / 3]] if turned else [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
        self.scale, self.move = scale, move

    def way(self, v):
        return tuple(sum(a * b for a, b in zip(row, v)) for row in self.rows)

    def point(self, v):
        return tuple(self.scale * c + d for c, d in zip(self.way(v), self.move))

    def back(self, p):
        gap = [(a - b) / self.scale for a, b in zip(p, self.move)]
        return tuple(sum(self.rows[i][j] * gap[i] for i in range(3)) for j in range(3))

    def part(self, part):
        flat = lambda q: tuple(self.scale * c for c in q)
        if part[0] == "circle":
            return "circle", flat(part[1]), self.scale * part[2], *part[3:]
        return part[0], flat(part[1]), flat(part[2]), *((flat(part[3]), *part[4:]) if part[0] == "arc" else ())

    def sketch(self, one):
        if "point" in one:
            return dict(point=self.point(one["point"]))
        loop = lambda parts: [self.part(part) for part in parts]
        return one | dict(origin=self.point(one["origin"]), outer=loop(one["outer"]), holes=[loop(hole) for hole in one["holes"]]) | {
            name: self.way(one[name]) for name in "xyz"}

    def step(self, step):
        out, spot = dict(step), {"point": self.point, "origin": self.point, "direction": self.way, "normal": self.way}
        for name, old in step.items():
            if name in ("sketches", "sections"):
                out[name] = [self.sketch(one) for one in old]
            elif name == "path":
                out[name] = [(form, self.point(a), self.point(b), *((self.point(rest[0]), self.way(rest[1])) if rest else ()))
                             for form, a, b, *rest in old]
            elif name in ("faces", "edges", "open"):
                out[name] = [{k: spot[k](v) if k in spot else v for k, v in one.items()} for one in old]
            elif name in ("plane", "axis", "face"):
                out[name] = {k: spot[k](v) if k in spot else v for k, v in old.items()}
            elif name in ("distance", "other", "radius", "thickness") or name in ("from", "to") and step["type"] != "revolve":
                out[name] = self.scale * old
            elif name == "along":
                out[name] = [way | dict(step=tuple(self.scale * c for c in self.way(way["step"]))) for way in old]
        return out


HOME = Place(turned=False)
AWAY = [Place(), Place(1, (3e4, -2e4, 1e4)), Place(1e-2, (0.1, 0, 0)), Place(300)]
FAR = Place(0.5, (16743, -20091, 13394), turned=False)
SOME_WAYS = recipe.WAYS[:8]


class Slow(unittest.TestCase):
    """Points of the new steps against a formula that says of a point if it is inside, and shares nothing with the checker."""

    turn = 0

    def same(self, name, inside, *made, dark=None, places=None):
        """`dark` says where the checker may leave a point undecided, and everywhere else it has to know."""
        if places is None:
            # Where the design has it, and one of the other places in turn.
            type(self).turn += 1
            places = [HOME, AWAY[self.turn % len(AWAY)]]
        asked = steps.design(one(*made))
        for place in places:
            with self.subTest(name, scale=place.scale, move=place.move):
                body, draw = Body([place.step(step) for step in asked]), random.Random(1)
                low, high = solid.grown(body.box(), 0.03 * math.dist(*body.box()))
                points = [tuple(draw.uniform(a, b) for a, b in zip(low, high)) for _ in range(700)]
                points += [p for piece in body.pieces() for p in recipe.close(piece, draw)]
                seen = Counter()
                for p in points:
                    far, home = body.value(p), place.back(p)
                    if abs(far) <= body.sure:
                        # Then it is right at a face, or not decided.
                        close = {bool(inside(*solid.at(home, (1e-6, way)))) for way in SOME_WAYS}
                        self.assertTrue(len(close) == 2 or dark and dark(*home), (home, "not decided"))
                        continue
                    if abs(far) > 1e-9 * body.size:
                        self.assertIs(far > 0, bool(inside(*home)), home)
                    # No value is more than the distance: just as far in any direction it is still the same side.
                    way = draw.choice(recipe.WAYS)
                    if abs(far) > 1e-6 * body.size:
                        q = place.back(solid.at(p, (0.9999 * abs(far), way)))
                        self.assertIs(far > 0, bool(inside(*q)), (home, q, "a value above the distance"))
                    seen[far > 0] += 1
                self.assertGreater(min(seen[True], seen[False]), 50)
        return body


def beyond(p, a, b):
    """On which side of the line from a to b is a point? Above zero on the left."""
    return (b[0] - a[0]) * (p[1] - a[1]) - (b[1] - a[1]) * (p[0] - a[0])


def near_line(p, a, b):
    """How far a point in space is from a straight piece."""
    way = [d - c for c, d in zip(a, b)]
    t = min(max(sum(w * (c - d) for w, c, d in zip(way, p, a)) / sum(w * w for w in way), 0), 1)
    return math.dist(p, [c + t * w for c, w in zip(a, way)])


TILT = math.tan(math.radians(5))
# The axes of a sketch that stands upright, and of one that looks down.
UPRIGHT, UPSIDE_DOWN = ((1, 0, 0), (0, 0, 1)), ((1, 0, 0), (0, -1, 0))


def bent(x, y, z, thinner=0.0):
    """A bar of 6 by 4 that goes up 20, turns by a quarter around a radius of 10, and goes on along x until 40."""
    u, v = 3 - thinner, 2 - thinner
    if not -v < y < v:
        return False
    if z <= 20:
        return z > 0 and -u < x < u
    return -u < z - 30 < u and x < 40 if x >= 10 else 10 - u < math.hypot(x - 10, z - 20) < 10 + u


BENT = swept("block", "new", box(-3, -2, 3, 2), [(0, 0, 0), (0, 0, 30, 10), (40, 0, 30)])


class Sweeps(Slow):
    def test_a_bend(self):
        self.same("bend", bent, BENT)
        # A quarter of a ring of 6 by 4 whose middle is 10 from the axis.
        low, high = recipe.volume(Body(steps.design(one(BENT))))
        self.assertTrue(low < 24 * (20 + 5 * math.pi + 30) < high < 1.05 * low)

    def test_a_sharp_corner(self):
        """The profile is not in the middle of the route, and has a hole."""
        route = [(0, 0, 0), (0, 0, 30), (40, 0, 30)]

        def frame(x, z, low, high):
            """Between two lines beside the route."""
            return low < x < 40 and 0 < z < 30 - low and (x < high or z > 30 - high)

        self.same("corner", lambda x, y, z: 0 < y < 6 and frame(x, z, 1, 9) and not (2 < y < 4 and frame(x, z, 3, 6)),
                  swept("block", "new", box(1, 0, 9, 6), route, holes=[box(3, 2, 6, 4)]))

    def test_an_obtuse_corner(self):
        half = math.tan(math.radians(22.5))

        def inside(x, y, z):
            # Up to the plane that halves the corner, and from there along a line that leans by 45 degrees.
            if z < 20 - half * x:
                return z > 0 and -3 < x < 3 and -2 < y < 2
            along, off = (x + z - 20) / math.sqrt(2), (x - z + 20) / math.sqrt(2)
            return along < 20 * math.sqrt(2) and -3 < off < 3 and -2 < y < 2

        self.same("obtuse", inside, swept("block", "new", box(-3, -2, 3, 2), [(0, 0, 0), (0, 0, 20), (20, 0, 40)]))

    def test_closed_routes(self):
        square = [(0, -15, 0), (20, -15, 0), (20, 15, 0), (-20, 15, 0), (-20, -15, 0)]
        across = ((0, -15, 0), (0, 1, 0), (0, 0, 1))
        frame = lambda x, y, out: max(abs(x) - 20, abs(y) - 15) < out
        self.same("frame", lambda x, y, z: -1 < z < 4 and frame(x, y, 3) and not frame(x, y, -2),
                  swept("block", "new", box(-3, -1, 2, 4), square, *across, closed=True))
        track = [(0, -10, 0), (20, -10, 0, 10), (20, 10, 0, 10), (-20, 10, 0, 10), (-20, -10, 0, 10)]
        self.same("track", lambda x, y, z: (math.hypot(max(abs(x) - 10, 0), y) - 10) ** 2 + z * z < 9,
                  swept("block", "new", ring(0, 0, 6), track, (0, -10, 0), (0, 1, 0), (0, 0, 1), closed=True))

    def test_a_route_that_leaves_its_plane(self):
        """A round bar is all that is close to its route."""
        stops = [(0, 0, 0), (0, 0, 20, 6), (30, 0, 20, 8), (30, 25, 20, 5), (30, 25, 45)]
        c = math.sqrt(0.5)

        def rounds(k):
            """The straight pieces, and points all along the arcs."""
            corner, r = stops[k][:3], stops[k][3]
            a, b = ([(d - e) / math.dist(stop[:3], corner) for d, e in zip(stop[:3], corner)] for stop in (stops[k - 1], stops[k + 1]))
            middle = [e + r * (u + v) for e, u, v in zip(corner, a, b)]
            return [r * u + e for e, u in zip(corner, a)], [r * v + e for e, v in zip(corner, b)], middle, r

        arcs = [rounds(k) for k in (1, 2, 3)]
        lines = list(zip([stops[0][:3], *(arc[1] for arc in arcs)], [*(arc[0] for arc in arcs), stops[-1][:3]]))

        def off(p):
            near = min(near_line(p, a, b) for a, b in lines)
            for start, end, middle, r in arcs:
                u, v = ([(d - e) / r for d, e in zip(q, middle)] for q in (start, end))
                x, y = (sum((d - e) * w for d, e, w in zip(p, middle, way)) for way in (u, v))
                if x >= 0 and y >= 0:
                    flat = math.hypot(x, y)
                    near = min(near, math.sqrt(max(0, math.dist(p, middle) ** 2 - flat * flat) + (flat - r) ** 2))
            return near

        self.assertAlmostEqual(off([22 + 8 * c, 8 - 8 * c, 20]), 0, delta=1e-9)
        self.same("round", lambda x, y, z: z > 0 and z < 45 and off((x, y, z)) < 2, swept("block", "new", ring(0, 0, 4), stops))

    def test_more_than_half_a_turn(self):
        """An arc is part of a history only. A route of a design has no bend of more than 170 degrees."""
        frame = dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 1, 0], z=[0, 0, 1])
        outer = dict(segments=[dict(type="circle", center=[0, 0], radius=2, ccw=True)])
        turn = math.radians(300)
        end = [10 - 10 * math.cos(turn), 0, 10 * math.sin(turn)]
        arc = dict(type="arc", start=[0, 0, 0], end=end, center=[10, 0, 0], normal=[0, 1, 0])
        history = dict(format="lupabench.history/3", id="arc", features=[dict(type="sweep", name="block", operation="new", path=[arc], profiles=[
            dict(frame=frame, profile=dict(outer=outer, holes=[]))])])
        body = Body(steps.history(history))
        self.assertLess(abs(sum(recipe.volume(body)) / 2 / (4 * math.pi * 10 * turn) - 1), 0.02)
        draw = random.Random(1)
        for _ in range(1000):
            x, y, z = p = tuple(draw.uniform(a, b) for a, b in zip(*body.box()))
            inside = (math.hypot(x - 10, z) - 10) ** 2 + y * y < 4 and math.atan2(z, 10 - x) % math.tau < turn
            self.assertIs(body.side(p), inside)

    def test_steps_after_it(self):
        shell = dict(id="hollow", type="shell", needs=["block"], thickness=0.5, open=[extreme(0, 0, -1), extreme(1, 0, 0)])
        self.same("shell", lambda *p: bent(*p) and not bent(*p, 0.5), BENT, shell)
        round_ = dict(id="round", type="fillet", needs=["block"], radius=1, edges=[through(40, 0, 33)])
        self.same("fillet", lambda x, y, z: bent(x, y, z) and not (x > 39 and z > 32 and math.hypot(x - 39, z - 32) > 1), BENT, round_)
        mirror = dict(id="twice", type="mirror", of="body", needs=["block"], plane=dict(point=[40, 0, 0], normal=[1, 0, 0]))
        self.same("mirror", lambda x, y, z: bent(x, y, z) or bent(80 - x, y, z), BENT, mirror)
        plate = extruded("plate", "new", box(-5, -5, 45, 30), -5, 0)
        row = dict(id="row", type="linear_pattern", of=["block"], needs=["block"], along=[dict(step=[0, 15, 0], count=2)])
        self.same("pattern", lambda x, y, z: -5 < x < 45 and -5 < y < 30 and -5 < z <= 0 or bent(x, y, z) or bent(x, y - 15, z),
                  plate, BENT | dict(operation="join"), row)


def frustum(x, y, z, thinner=0.0):
    """From a square of 20 to one of 10, 20 higher."""
    return 0 < z < 20 and max(abs(x), abs(y)) < 10 - z / 4 - thinner * math.hypot(1, 0.25)


SQUARE = [(10, -10), (10, 10), (-10, 10), (-10, -10)]
FRUSTUM = lofted("block", "new", sketch(box(-10, -10, 10, 10)), sketch(box(-5, -5, 5, 5), (0, 0, 20)))
# Two equal squares. Each corner goes to the next one round.
TWISTED = lofted("block", "new", sketch(path(*SQUARE)), sketch(path(*SQUARE[1:], SQUARE[0]), (0, 0, 20)))


def twisted(x, y, z):
    if not 0 < z < 20:
        return False
    s = z / 20
    now = [tuple(a + s * (b - a) for a, b in zip(p, q)) for p, q in zip(SQUARE, SQUARE[1:] + SQUARE[:1])]
    return all(beyond((x, y), a, b) > 0 for a, b in zip(now, now[1:] + now[:1]))


class Lofts(Slow):
    def test_flat_sides(self):
        self.same("frustum", frustum, FRUSTUM)
        self.same("pyramid", lambda x, y, z: 0 < z < 20 and max(abs(x), abs(y)) < 10 - z / 2,
                  lofted("block", "new", sketch(box(-10, -10, 10, 10)), dict(point=[0, 0, 20])))
        self.same("from a point", lambda x, y, z: 0 < z < 20 and max(abs(x), abs(y)) < z / 2,
                  lofted("block", "new", dict(point=[0, 0, 0]), sketch(box(-10, -10, 10, 10), (0, 0, 20))))
        self.same("a hole", lambda x, y, z: frustum(x, y, z) and not max(abs(x - 1), abs(y)) < 4 - z / 10, lofted(
            "block", "new", sketch(box(-10, -10, 10, 10), holes=[box(-3, -4, 5, 4)]),
            sketch(box(-5, -5, 5, 5), (0, 0, 20), holes=[box(-1, -2, 3, 2)])))

    def test_several_sections(self):
        def inside(x, y, z):
            return 0 < z < 25 and max(abs(x), abs(y)) < (10 - z / 2 if z < 10 else 5 + (z - 10) / 3)

        self.same("waist", inside, lofted("block", "new", *(
            sketch(box(-r, -r, r, r), (0, 0, z)) for r, z in ((10, 0), (5, 10), (10, 25)))))

    def test_round_sides(self):
        self.same("cone", lambda x, y, z: 0 < z < 20 and math.hypot(x, y) < 10 - z / 4, lofted(
            "block", "new", sketch(ring(0, 0, 20)), sketch(ring(0, 0, 10), (0, 0, 20))))
        self.same("aside", lambda x, y, z: 0 < z < 20 and math.hypot(x - z / 4, y) < 10 - z / 4, lofted(
            "block", "new", sketch(ring(0, 0, 20)), sketch(ring(5, 0, 10), (0, 0, 20))))
        self.same("a tip aside", lambda x, y, z: 0 < z < 20 and math.hypot(x - z / 4, y) < 10 - z / 2, lofted(
            "block", "new", sketch(ring(0, 0, 20)), dict(point=[5, 0, 20])))
        # Every point goes to one a quarter further round, so half way up it is much narrower.
        self.same("turned", lambda x, y, z: 0 < z < 20 and math.hypot(x, y) < 10 * math.hypot(1 - z / 20, z / 20), lofted(
            "block", "new", sketch(ring(0, 0, 20)), sketch(ring(0, 0, 20), (0, 0, 20), (0, 1, 0), (-1, 0, 0))))

        def slot(x, y, z):
            r = 10 - z / 4
            return 0 < z < 20 and math.hypot(max(abs(x) - 5 - z / 10, 0), y) < r

        sections = [sketch(path((a, -r), (a, r, a, 0), (-a, r), (-a, -r, -a, 0)), (0, 0, z)) for a, r, z in ((5, 10, 0), (7, 5, 20))]
        self.same("slot", slot, lofted("block", "new", *sections))

    def test_close_to_a_side_with_arcs(self):
        """The strips of such a side get very narrow close to a point, and must not say more than the numbers allow."""
        c, s = math.cos(0.3), math.sin(0.3)
        body = Body(steps.design(one(lofted("block", "new", sketch(ring(0, 0, 20)), sketch(ring(1, 0, 12), (0, 0, 20), (c, 0, s), (0, 1, 0))))))
        for k in range(300):
            a, t = 0.7 + 2.1 * k, (k + 0.5) / 300
            low, high = (10 * math.cos(a), 10 * math.sin(a), 0), (c * (1 + 6 * math.cos(a)), 6 * math.sin(a), 20 + s * (1 + 6 * math.cos(a)))
            p = tuple(u + t * (v - u) for u, v in zip(low, high))
            self.assertLess(abs(body.value(p)), 2e-14)
            for r, inside in (1 - 1e-9, True), (1 + 1e-9, False):
                self.assertIs(body.inside((p[0] * r, p[1] * r, p[2])), inside, p)
            [side] = [x for x in blends.Edges(body).surfaces if x.kind == "ruled"] if k == 0 else [side]
            # The two sides of the surface have different signs, and its feet are on it.
            far = [side.far((p[0] * r, p[1] * r, p[2])) for r in (0.99, 1.01)]
            self.assertLess(far[0] * far[1], 0)
            self.assertLess(max(math.dist(p, side.feet((p[0] * r, p[1] * r, p[2]))[0]) for r in (0.99, 1.01)), 0.2)

    def test_curved_sides(self):
        self.same("twisted", twisted, TWISTED)
        # The area is one of the second degree of the height: 400, half way 200, and 400 again.
        low, high = recipe.volume(Body(steps.design(one(TWISTED))))
        self.assertTrue(low < 20 / 6 * (400 + 4 * 200 + 400) < high < 1.05 * low)

    def test_two_faces_on_one_curved_side(self):
        """Two parts that are joined along one, by themselves and with a copy, before a step that looks at the faces."""
        halves = [([(-10, -10), (0, -10), (0, 10), (-10, 10)], [(-10, -10), (2, -10), (-2, 10), (-10, 10)]),
                  ([(0, -10), (10, -10), (10, 10), (0, 10)], [(2, -10), (10, -10), (10, 10), (-2, 10)])]
        for x in 0, 90000:
            low, high = ([path(*((x + a, b) for a, b in half[k])) for half in halves] for k in (0, 1))
            made = [lofted(name, operation, sketch(first), sketch(last, (0, 0, 20)), needs=needs)
                    for name, operation, first, last, needs in zip(("left", "right"), ("new", "join"), low, high, ((), ("left",)))]
            mirror = dict(id="other", type="mirror", of="body", plane=dict(point=[x + 10, 0, 0], normal=[1, 0, 0]))
            for copies in [], [mirror]:
                with self.subTest(x=x, copies=len(copies)):
                    body = Body(steps.design(one(*made, *copies, hollow(1) | dict(needs=["right"]))))
                    self.assertIsNone(body.side((x, 0, 10)))
                    round_ = edges("round", "fillet", 2, dict(type="through", point=[x - 10, 0, 20])) | dict(needs=["right"])
                    body = Body(steps.design(one(*made, *copies, round_)))
                    self.assertEqual([body.side((x + a, 0, z)) for a, z in ((-9.8, 19.8), (-9.8, 10))], [False, True])

    def test_a_slit_with_curved_sides(self):
        """It ends an edge too, however thin it is."""
        block = step("block", "new", box(-10, -10, 10, 10)) | dict(to=20)
        for thin in 2e-13, 2e-12, 1e-11, 1e-9:
            low, high = [(0, -11), (thin, -11), (thin, 11), (0, 11)], [(2, -11), (2 + thin, -11), (-2 + thin, 11), (-2, 11)]
            slit = lofted("slit", "cut", sketch(path(*low), (0, 0, -1)), sketch(path(*high), (0, 0, 21)), needs=["block"])
            with self.subTest(thin=thin):
                body = Body(steps.design(one(block, slit, edges("round", "fillet", 2, dict(type="through", point=[-5, -10, 20])))))
                self.assertIn(body.side((-5, -9.8, 19.8)), (None, False))
                self.assertIn(body.side((6, -9.8, 19.8)), (None, True))

    def test_sections_that_are_not_parallel(self):
        c, s = math.cos(0.3), math.sin(0.3)

        def cut(x, y, z):
            """A block under a plane that leans, whose outline is that of the block when it is seen from above."""
            return -10 < x < 10 and -8 < y < 8 and 0 < z < 20 + x * s / c

        top = sketch(box(-10 / c, -8, 10 / c, 8), (0, 0, 20), (c, 0, s), (0, 1, 0))
        block = lofted("block", "new", sketch(box(-10, -8, 10, 8)), top)
        self.same("cut", cut, block)
        shell = dict(id="hollow", type="shell", needs=["block"], thickness=1, open=[extreme(0, 0, 1)])
        self.same("cut and hollow", lambda x, y, z: cut(x, y, z) and not (-9 < x < 9 and -7 < y < 7 and z > 1), block, shell)
        mirror = dict(id="twice", type="mirror", of="body", needs=["block"], plane=dict(point=[0, 0, 0], normal=[0, 0, 1]))
        self.same("both ways", lambda x, y, z: cut(x, y, abs(z)) or z == 0 and cut(x, y, 1e-9), block, mirror)

    def test_against_rays(self):
        """Sides that nobody has a formula for, as many small triangles. A point is inside if a ray goes through an odd number."""
        c, s = math.cos(0.4), math.sin(0.4)
        leaning = (0, 2, 18), (c, 0, s), (0, 1, 0)
        rounded = path((8, -6), (8, 6), (-8, 6, 0, 6), (-8, -6))
        for name, one_, two in (
                ("twisted and leaning", sketch(path(*SQUARE)), sketch(path(*SQUARE[1:], SQUARE[0]), *leaning)),
                ("round and leaning", sketch(ring(0, 0, 20)), sketch(ring(1, 0, 12), *leaning)),
                ("round and not alike", sketch(rounded), sketch(path((5, -4), (5, 5), (-5, 5, 0, 5), (-5, -4)), *leaning))):
            with self.subTest(name):
                [asked] = steps.design(one(lofted("block", "new", one_, two)))
                body, triangles = Body([asked]), []
                rims = []
                for section in asked["sections"]:
                    rims.append([landmarks.raised(section, landmarks.along(part, k / 40)) for part in section["outer"] for k in range(40)])
                for (a, b), (c_, d) in ((pair, other) for pair, other in zip(*(list(zip(r, r[1:] + r[:1])) for r in rims))):
                    for k in range(8):
                        p, q, u, v = (solid.at(start, (t / 8, solid.minus(end, start)))
                                      for t in (k, k + 1) for start, end in ((a, c_), (b, d)))
                        triangles += [(p, q, u), (q, v, u)]
                for section, rim in zip(asked["sections"], rims):
                    middle = solid.at((0, 0, 0), *((1 / len(rim), q) for q in rim))
                    triangles += [(middle, a, b) for a, b in zip(rim, rim[1:] + rim[:1])]
                draw, seen = random.Random(1), Counter()
                for _ in range(120):
                    p = tuple(draw.uniform(a, b) for a, b in zip(*body.box()))
                    far = body.value(p)
                    if abs(far) < 0.05:
                        # The triangles are not that close to the sides.
                        continue
                    crossed = sum(hits(p, recipe.WAYS[0], *corners) for corners in triangles)
                    self.assertIs(far > 0, crossed % 2 == 1, p)
                    seen[far > 0] += 1
                    # And no triangle is nearer than the value.
                    near = min(math.dist(p, q) for corners in triangles for q in corners)
                    self.assertLessEqual(abs(far), near + 0.05)
                self.assertGreater(min(seen.values()), 15)

    def test_sides_that_cross_are_not_decided(self):
        half = lofted("block", "new", sketch(path(*SQUARE)), sketch(path(*SQUARE[2:], *SQUARE[:2]), (0, 0, 20)))
        body = Body(steps.design(one(half)))
        self.assertIsNone(body.side((0, 0, 10)))
        self.assertIs(body.side((30, 0, 10)), False)
        self.assertEqual(both(one(half))["open"], ["block"])

    def test_steps_after_it(self):
        k = math.hypot(1, 0.25)
        shell = lambda *faces: dict(id="hollow", type="shell", needs=["block"], thickness=1, open=list(faces))
        self.same("shell", lambda x, y, z: frustum(x, y, z) and not (z > 1 and frustum(x, y, z, 1)), FRUSTUM, shell(extreme(0, 0, 1)))
        slope = (4, 20), (5 + 0.25 / k, 20 - 1 / k)
        cut = dict(id="cut", type="chamfer", needs=["block"], distance=1, edges=[through(5, 0, 20)])
        self.same("chamfer", lambda x, y, z: frustum(x, y, z) and beyond((x, z), *slope) < 0, FRUSTUM, cut)
        bore = extruded("bore", "cut", ring(0, 0, 6), -1, 21, needs=["block"])
        edge = cut | dict(needs=["bore"], edges=[through(3, 0, 20)])
        self.same("twisted, a bore and its chamfer", lambda x, y, z: twisted(x, y, z) and math.hypot(x, y) > 3 + max(0, z - 19),
                  TWISTED, bore, edge)
        pin = up_to("pin", through(0, 0, 20), ring(0, 0, 4), (0, 0, 40), *UPSIDE_DOWN)
        self.same("twisted, up to its end", lambda x, y, z: twisted(x, y, z) or math.hypot(x, y) < 2 and 20 <= z < 40, TWISTED, pin)
        # Close to a curved side, a chamfer and a shell are not worked out. Nor is it known along which edges the chamfer goes on from there.
        self.same("twisted, chamfer", twisted, TWISTED, cut | dict(edges=[through(0, 10, 20)]), dark=lambda x, y, z: max(abs(x), abs(y)) > 4)
        body = Body(steps.design(one(TWISTED, shell(extreme(0, 0, 1)))))
        self.assertIsNone(body.side((0, 0, 10)))
        self.assertIs(body.side((0, 0, 30)), False)


def hits(p, way, a, b, c):
    """Does a ray go through a triangle?"""
    u, v, w = (solid.minus(q, a) for q in (b, c, p))
    n = solid.cross(way, v)
    size = solid.dot(u, n)
    if abs(size) < 1e-14:
        return False
    s, m = solid.dot(w, n) / size, solid.cross(w, u)
    t = solid.dot(way, m) / size
    return s >= 0 and t >= 0 and s + t <= 1 and solid.dot(v, m) / size > 0


def unit_beside(way):
    """Some direction that is square to this one."""
    return solid.unit(solid.cross(way, (1, 0, 0) if abs(way[0]) < 0.7 else (0, 1, 0)))


class UpToFace(Slow):
    """Pins that end at another face, each with the height at which its lines meet it."""

    def pin(self, name, block, others, face, outer, frame, region, end, start, along):
        """`along` says which way the pin goes: the number of the axis, and 1 or -1."""
        k, way = along

        def inside(x, y, z):
            if block(x, y, z):
                return True
            p = x, y, z
            q = tuple(c for i, c in enumerate(p) if i != k)
            return region(*q) and start < way * p[k] < way * end(*q)

        self.same(name, inside, *others, up_to("pin", face, outer, *frame, needs=[others[-1]["id"]]))

    def test_every_kind_of_face(self):
        wedge = extruded("block", "new", path((40, 0), (40, 30), (0, 10), (0, 0)), 0, 30, (0, 0, 0), *UPRIGHT)
        self.pin("a plane that leans", lambda x, y, z: 0 < x < 40 and -30 < y < 0 and 0 < z < 10 + x / 2, [wedge], through(5, -5, 12.5),
                 ring(0, 0, 4), ((5, -5, 40), *UPSIDE_DOWN), lambda x, y: math.hypot(x - 5, y + 5) < 2, lambda x, y: 10 + x / 2, -40, (2, -1))
        post = extruded("block", "new", ring(0, 0, 20), 0, 10)
        # The face is named on the far side, and the pin still ends at the near one.
        self.pin("a cylinder", lambda x, y, z: math.hypot(x, y) < 10 and 0 < z < 10, [post], through(-10, 0, 5),
                 box(-3, 3, 3, 7), ((30, 0, 0), (0, -1, 0), (0, 0, 1)), lambda y, z: abs(y) < 3 and 3 < z < 7,
                 lambda y, z: math.sqrt(100 - y * y), -30, (0, -1))
        # Its sides only touch the post.
        self.pin("as wide as the cylinder", lambda x, y, z: math.hypot(x, y) < 10 and 0 < z < 10, [post], through(-10, 0, 5),
                 box(-10, 3, 10, 7), ((30, 0, 0), (0, -1, 0), (0, 0, 1)), lambda y, z: abs(y) < 10 and 3 < z < 7,
                 lambda y, z: math.sqrt(100 - y * y), -30, (0, -1))
        # Above the post there is nothing, and its surface goes on.
        self.pin("beside the face", lambda x, y, z: math.hypot(x, y) < 10 and 0 < z < 10, [post], through(-10, 0, 5),
                 box(-3, 8, 3, 14), ((30, 0, 0), (0, -1, 0), (0, 0, 1)), lambda y, z: abs(y) < 3 and 8 < z < 14,
                 lambda y, z: math.sqrt(100 - y * y), -30, (0, -1))
        pipe, bore = extruded("block", "new", ring(0, 0, 40), 0, 10), extruded("bore", "cut", ring(0, 0, 20), -1, 11, needs=["block"])
        self.pin("a bore", lambda x, y, z: 10 < math.hypot(x, y) < 20 and 0 < z < 10, [pipe, bore], through(10, 0, 5),
                 box(-3, 3, 3, 7), ((0, 0, 0), (0, 1, 0), (0, 0, 1)), lambda y, z: abs(y) < 3 and 3 < z < 7,
                 lambda y, z: math.sqrt(100 - y * y), 0, (0, 1))
        half = path((0, 10, 0, 0), (0, -10))
        ball = dict(id="block", type="revolve", operation="new", axis=dict(point=[0, 0], direction=[0, 1]), sketch=sketch(
            half, (0, 0, 0), *UPRIGHT)) | {"from": 0, "to": 360}
        self.pin("a ball", lambda x, y, z: math.dist((x, y, z), (0, 0, 0)) < 10, [ball], through(0, 0, 10), ring(0, 0, 6),
                 ((0, 0, 30), *UPSIDE_DOWN), lambda x, y: math.hypot(x, y) < 3, lambda x, y: math.sqrt(100 - x * x - y * y), -30, (2, -1))
        torus = ball | dict(sketch=sketch(ring(20, 0, 10), (0, 0, 0), *UPRIGHT))
        self.pin("a ring", lambda x, y, z: (math.hypot(x, y) - 20) ** 2 + z * z < 25, [torus], through(20, 0, 5), ring(0, 0, 6),
                 ((20, 0, 30), *UPSIDE_DOWN), lambda x, y: math.hypot(x - 20, y) < 3,
                 lambda x, y: math.sqrt(25 - (math.hypot(x, y) - 20) ** 2), -30, (2, -1))
        cone = lofted("block", "new", sketch(ring(0, 0, 40)), dict(point=[0, 0, 20]))
        self.pin("a cone", lambda x, y, z: 0 < z < 20 - math.hypot(x, y), [cone], through(10, 0, 10), box(-3, 3, 3, 7),
                 ((30, 0, 0), (0, -1, 0), (0, 0, 1)), lambda y, z: abs(y) < 3 and 3 < z < 7,
                 lambda y, z: math.sqrt((20 - z) ** 2 - y * y), -30, (0, -1))

    def test_lines_that_almost_miss_a_ring(self):
        torus = dict(id="block", type="revolve", operation="new", axis=dict(point=[0, 0], direction=[0, 1]), sketch=sketch(
            ring(20, 0, 10), (0, 0, 0), *UPRIGHT)) | {"from": 0, "to": 360}
        for gap in (1e-2, 1e-4, 1e-5, 1e-7, 1e-9):
            # At the outer edge of the ring, from below. There the surface is almost as steep as the line.
            x = 25 - gap
            body = Body(steps.design(one(torus, up_to("pin", through(20, 0, 5), ring(0, 0, gap / 4), (x, 0, -10), needs=["block"]))))
            pin = body.pieces()[-1]
            end = -math.sqrt(gap * (10 - gap))
            self.assertAlmostEqual(pin.meets((0, 0)) - 10, end, delta=1e-12 / math.sqrt(gap))
            for z, inside in ((end * 1.01, True), (-9.9, True), (-10.1, False), (-end * 1.01, False)):
                with self.subTest(gap, z=z):
                    self.assertIs(body.side((x, 0, z)), inside)
        with patch.object(profiles.ToFace.felt, "__defaults__", (3,)):
            # One that gives up says so.
            made = steps.design(one(torus, up_to("pin", through(20, 0, 5), ring(0, 0, 1), (24, 0, -10), needs=["block"])))
            body = Body(made)
            self.assertIsNone(body.side((24, 0, -5)))

    def test_lines_that_touch_a_ring_and_go_on(self):
        torus = dict(id="block", type="revolve", operation="new", axis=dict(point=[0, 0], direction=[0, 1]), sketch=sketch(
            ring(20, 0, 10), (0, 0, 0), *UPRIGHT)) | {"from": 0, "to": 360}
        frame = (0, 1, 0), (0, 0, 1)
        for beside in (-1e-9, 0, 2**-46, 1e-9):
            # From inside the ring along its inner wall, which is round the other way. A line just inside of it goes on to the outer wall, and
            # one just behind it leaves for a little while.
            y = -15 + beside
            body = Body(steps.design(one(torus, up_to("slot", through(20, 0, 5), ring(0, 0, 1e-10), (-10, y, 0), *frame, operation="cut", needs=["block"]))))
            slot = body.pieces()[-1]
            with self.subTest(beside):
                if beside == -1e-9:
                    self.assertAlmostEqual(slot.meets((0, 0)) - 10, math.sqrt(625 - y * y), delta=1e-11)
                    self.assertIs(body.side((5, y, 0)), False)
                elif beside == 1e-9:
                    self.assertAlmostEqual(slot.meets((0, 0)) - 10, -math.sqrt(225 - y * y), delta=1e-6)
                    self.assertIs(body.side((5, y, 0)), True)
                else:
                    self.assertTrue(math.isnan(slot.meets((0, 0))))
                    self.assertIsNone(body.side((5, y, 0)))

    def test_landmarks_need_an_end(self):
        post = extruded("block", "new", ring(0, 0, 20), 0, 10)
        made = steps.design(one(post, up_to("pin", through(-10, 0, 5), ring(0, 5, 2), (30, 0, 0), (0, -1, 0), (0, 0, 1))))
        body = Body(made)
        self.assertTrue(landmarks.to_face(made[-1], body, 1))
        for nothing in (None, math.nan):
            with patch.object(profiles.ToFace, "meets", lambda *_: nothing):
                shown = [place(1.0, 1e-3) for place in landmarks.to_face(made[-1], body, 1)]
            # What is left shows its start.
            self.assertTrue(all(math.isfinite(c) for p in shown if p for c in p[0]))

    def line(self, surface, start, along, size):
        """How far along a line it first meets a surface."""
        x = unit_beside(along)
        sweep = dict(origin=start, x=x, y=solid.cross(along, x), outer=[("circle", (0, 0), 1e-9)], holes=[])
        with patch.object(profiles.ToFace, "samples", lambda self: [(0, 0)]):
            return profiles.ToFace(sweep, 0, surface, size).meets((0, 0))

    def test_lines_that_only_touch(self):
        up, x = (0.0, 0.0, 1.0), (1.0, 0.0, 0.0)
        spin = lambda *line: blends.Surface("turned", (0, 0, 0), up, line)
        # They miss by the last digit.
        for surface in (blends.Surface("ball", (0, 0, 1000), None, 5), spin("line", (5, 0), (0.0, 1.0)), spin("line", (5, 1000), (0.6, 0.8))):
            self.assertTrue(math.isnan(self.line(surface, (-20, 5 + 2**-46, 1000), x, 1000)))
            with self.assertRaises(blends.Impossible):
                self.line(surface, (-20, 5 + 1e-9, 1000), x, 1000)
            self.assertLess(self.line(surface, (-20, 5 - 1e-9, 1000), x, 1000), 20)
        # It goes through, but no deeper than the last digits of the place where it starts.
        self.assertTrue(math.isnan(self.line(blends.Surface("ball", (0, 0, 0), None, 1 + 2**-34), (-65536, 1 - 2**-34, 0), x, 65536)))
        # Nearly along a thin cylinder, from its axis.
        self.assertEqual(self.line(spin("line", (2**-9, 0), (0.0, 1.0)), (0, 0, 0), (2**-24, 0.0, math.sqrt(1 - 2**-48)), 1), 32768)
        # And closer still, to a cylinder and to a plane.
        for surface, first in (spin("line", (5, 0), (0.0, 1.0)), 5 - 2**-26), (blends.Surface("plane", (0, 0, 0), x), -(2**-26)):
            self.assertAlmostEqual(self.line(surface, (first, 0, 0), (2**-41, 0.0, 1.0), 5), 32768, delta=1)
            with self.assertRaises(blends.Impossible):
                self.line(surface, (first, 0, 0), up, 5)
        # Along the top of a ring, which is flat that way, and a little below it.
        with localcontext(prec=70):
            for deep in (1e-5, 1e-8, 1e-10):
                end = self.line(spin("circle", (20, 0), 5), (-10, 20, 5 - deep), x, 25)
                off = ((Decimal(end) - 10) ** 2 + 400).sqrt() - 20
                self.assertLess(abs((off**2 + Decimal(5 - deep) ** 2).sqrt() - 5), 2.5e-13)
                self.assertLess(end, 10)
        # Through a ring with next to no hole.
        for hole in (2**-30, 1e-12):
            with self.assertRaises(blends.Impossible):
                self.line(spin("circle", (1, 0), 1 - hole), (0, 0, -1), up, 2)
            self.assertLess(self.line(spin("circle", (1, 0), 1 - hole), (2 * hole, 0, -1), up, 2), 1)
        # Through the tip of a cone, from inside and from outside.
        for start, along, end in ((-10, 1, 10 + 20 / 3), (30, -1, 30 - 20 / 3)):
            self.assertAlmostEqual(self.line(spin("line", (5, 0), (-0.6, 0.8)), (0, 0, start), (0.0, 0.0, along), 30), end, delta=1e-12)

    def test_lines_against_seventy_digits(self):
        """Where lines that almost touch a ball, a cylinder or a cone first meet it, from close by and from far away."""
        d, draw, seen = Decimal, random.Random(3), Counter()
        dot = lambda a, b: sum(p * q for p, q in zip(a, b))

        def exact(name, start, along, lean):
            """The roots, and the closest or deepest distance between them. The axis is z."""
            p, w = [d(c) for c in start], [d(c) for c in along]
            wide, grows = d(5) + p[2] * lean, w[2] * lean
            if name == "ball":
                a, b, c, slope = dot(w, w), dot(p, w), dot(p, p) - 25, 1
            else:
                a, b, c = dot(w[:2], w[:2]) - grows**2, dot(p[:2], w[:2]) - wide * grows, dot(p[:2], p[:2]) - wide**2
                slope = 1 / (1 + lean**2).sqrt()
            rest = b * b - a * c
            roots = sorted((-b + k * rest.sqrt()) / a for k in (-1, 1)) if rest >= 0 else []
            middle = -b / a
            wider = d(5) if name == "ball" else abs(wide + middle * grows)
            return [t for t in roots if t > 0 and (name == "ball" or wide + t * grows > 0)], abs(float(rest / a / (2 * wider) * slope))

        with localcontext(prec=70):
            for number in range(1500):
                name = ("ball", "cylinder", "cone")[number % 3]
                b = (0.0, 1.0) if name != "cone" else (0.6, 0.8)
                surface = blends.Surface("turned", (0, 0, 0), (0.0, 0.0, 1.0), ("line", (5, 0), b))
                if name == "ball":
                    surface = blends.Surface("ball", (0, 0, 0), None, 5)
                turn, deep = draw.uniform(0, 7), draw.choice((-1, 1)) * 10 ** draw.uniform(-14, 0)
                out = (math.cos(turn), math.sin(turn), 0.0)
                normal = out if name != "cone" else (0.8 * out[0], 0.8 * out[1], -0.6)
                along = solid.unit(solid.cross(normal, [draw.gauss(0, 1) for _ in range(3)]))
                back = 10 ** draw.uniform(0, 4.9)
                start = solid.at((5 * out[0], 5 * out[1], 0.0), (deep, normal), (-back, along))
                size = max(5, *map(abs, start))
                roots, shallow = exact(name, start, along, d(b[0]) / d(b[1]))
                with self.subTest(name, number=number):
                    try:
                        end = self.line(surface, start, along, size)
                    except blends.Impossible:
                        end = None
                    if end is not None and math.isnan(end):
                        # Only where it goes no deeper, or comes no closer, than a few of the last digits.
                        self.assertLess(shallow, 4e-14 * size)
                        seen["touches"] += 1
                    elif end is None:
                        self.assertEqual(roots, [])
                        seen["misses"] += 1
                    else:
                        spots = [[d(o) + (d(end) + (roots[0] - d(end)) * k / 8) * d(w) for o, w in zip(start, along)] for k in range(9)]
                        for p in spots:
                            across = dot(p[:2], p[:2]).sqrt()
                            far = dot(p, p).sqrt() - 5 if name == "ball" else d(b[0]) * p[2] - d(b[1]) * (across - 5)
                            self.assertLess(abs(far), d(1e-14 * size))
                        seen["meets"] += 1
        self.assertGreater(min(seen[k] for k in ("touches", "misses", "meets")), 100)

    def test_a_ring_very_far_away(self):
        high = 2.0**27
        torus = dict(id="block", type="revolve", operation="new", axis=dict(point=[0, 0], direction=[0, 1]), sketch=sketch(
            ring(20, high, 10), (0, 0, 0), *UPRIGHT)) | {"from": 0, "to": 360}
        slot = up_to("slot", through(20, 0, high + 5), ring(0, 0, 0.0001), (17, 0, high - 10), operation="cut", needs=["block"])
        body = Body(steps.design(one(torus, slot)))
        # It ends where it meets the ring, and the material behind is still there.
        self.assertAlmostEqual(body.pieces()[-1].meets((0, 0)), 6, delta=1.5e-14 * high)
        self.assertIs(body.side((17, 0, high - 0.01)), True)
        self.assertIs(body.side((17, 0, high - 4.01)), False)

    def test_a_long_way_keeps_every_digit(self):
        # A design may go this far. The difference of two squares would lose half of the digits there.
        high, d = 99_900, Decimal
        way, spin = (0.0, 0.0, 1.0), lambda *line: blends.Surface("turned", (0, 0, 0), (0.0, 0.0, 1.0), line)
        kinds = {
            "ball": (blends.Surface("ball", (0, 0, high), None, 5), lambda out, h: (out**2 + h**2).sqrt() - 5),
            "cylinder": (spin("line", (5, high), (0.0, 1.0)), lambda out, h: 5 - out),
            "cone": (spin("line", (5, high), (0.6, 0.8)), lambda out, h: d(0.6) * h - d(0.8) * (out - 5)),
            "ring": (spin("circle", (20, high), 5), lambda out, h: ((out - 20) ** 2 + h**2).sqrt() - 5),
        }
        draw = random.Random(1)
        for name, (surface, far) in kinds.items():

            def off(p):
                x, y, z = p
                return float(far((x * x + y * y).sqrt(), z - high))

            for turn in range(40):
                u, v = math.cos(turn), math.sin(turn)
                spot = [draw.uniform(-30, 30), draw.uniform(-30, 30), high + draw.uniform(-3, 3)]
                self.assertAlmostEqual(surface.far(spot), off([d(c) for c in spot]), delta=1e-10)
                # From up to 90 m beside it, and along the axis.
                along, back = (way, 80_000 + turn) if turn % 2 and name != "cylinder" else ((u, v, 0.0), 90_000 + turn)
                x, y = ((1, 0, 0), (0, 1, 0)) if along is way else ((-v, u, 0.0), way)
                aim = draw.uniform(16, 24) if name == "ring" and along is way else draw.uniform(-3, 3)
                origin = solid.at((0, 0, high), (aim, x), (-back, along))
                pin = profiles.ToFace(dict(origin=origin, x=x, y=y, outer=[("circle", (0, 0), 0.001)], holes=[]), 0, surface, 1e5)
                end = pin.meets((0, 0))
                with self.subTest(name, turn=turn):
                    self.assertLessEqual(abs(off([d(o) + d(end) * d(w) for o, w in zip(origin, along)])), 1e-9)

    def test_the_space_of_a_pin(self):
        """A part looks at a piece only where its box has room. So each line has to end inside of the box, also between those that were tried."""
        # Almost along a post. One side of the pin only touches it, and close to that side the lines go on for longer and longer.
        z = 2**-10, 0.0, math.sqrt(1 - 2**-20)
        x, y = (0.0, 1.0, 0.0), solid.cross(z, (0.0, 1.0, 0.0))
        post = extruded("block", "new", ring(0, 0, 20), 0, 3000)
        body = Body(steps.design(one(post, up_to("pin", through(10, 0, 5), box(9.9, 0, 10, 0.01), (-2, 0, 0), x, y))))
        self.assertAlmostEqual(body.pieces()[-1].meets((9.9999, 0.005)), 2007.32544, delta=1e-5)
        for high in (1700, 1800, 1900, 2000):
            for wide, inside in ((9.9999, True), (10.0001, False)):
                self.assertIs(body.side(solid.at((-2, 0, 0), (wide, x), (0.005, y), (high, z))), inside)
        # The highest place of a steep plane is between two of the lines that are tried.
        lean, turn = math.radians(89.9), math.radians(7.5)
        plane = blends.Surface("plane", (0, 0, 50), (math.sin(lean) * math.cos(turn), math.sin(lean) * math.sin(turn), math.cos(lean)))
        disc = dict(origin=(0, 0, 0), x=(1, 0, 0), y=(0, 1, 0), outer=[("circle", (0, 0), 1)], holes=[])
        pin = profiles.ToFace(disc, -60 * math.tan(lean), plane, 100)
        self.assertGreater(pin.long, 50 + math.tan(lean))

    def test_no_line_ends_outside_of_its_box(self):
        draw, tried, most = random.Random(5), Counter(), 0
        some = lambda: solid.unit([draw.gauss(0, 1) for _ in range(3)])
        for turn in range(1500):
            kind, way, r = ("plane", "ball", "cylinder", "cone", "ring")[turn % 5], some(), draw.uniform(1, 30)
            lean = draw.choice((math.pi / 4, -math.pi / 4, draw.uniform(-1.4, 1.4), draw.uniform(1.8, 4.4)))
            shape = dict(plane=None, ball=r, cylinder=("line", (r, 0), (0.0, 1.0)), cone=("line", (r, 0), (math.sin(lean), math.cos(lean))),
                         ring=("circle", (r, 0), r * draw.uniform(0.05, 0.95)))[kind]
            surface = blends.Surface(kind if kind in ("plane", "ball") else "turned", (0, 0, 0), None if kind == "ball" else way, shape)
            # Some go almost along the axis, and some of the sketches have a side that touches a cylinder or a ball.
            z = solid.unit(solid.at((0, 0, 0), (draw.choice((-1, 1)), way), (10 ** draw.uniform(-9, 0), some()))) if draw.random() < 0.3 else some()
            x = solid.unit(solid.cross(way, z))
            y, wide = solid.cross(z, x), r * 10 ** draw.uniform(-2, 0.2)
            back = draw.choice((0, draw.uniform(0, 5))) * r
            corners = [(r - wide, 0), (r, 0), (r, wide), (r - wide, wide)]
            outer, holes = [("line", a, b) for a, b in zip(corners, corners[1:] + corners[:1])], []
            if draw.random() < 0.6:
                outer = [("circle", (draw.uniform(-r, r), draw.uniform(-r, r)), wide)]
                holes = [[("circle", outer[0][1], wide * draw.uniform(0.3, 0.98))]] if draw.random() < 0.5 else []
            try:
                pin = profiles.ToFace(dict(origin=solid.at((0, 0, 0), (-back, z)), x=x, y=y, outer=outer, holes=holes), 0, surface, r + back + wide)
            except blends.Impossible:
                continue
            for _ in range(12):
                on = solid.somewhere(draw.choice(outer), draw.random())[0]
                # Most of them very close to the outline.
                near = 1 - 10 ** draw.uniform(-9, -1)
                middle = outer[0][1] if len(outer) == 1 else (r - wide / 2, wide / 2)
                q = tuple(m + (c - m) * near for c, m in zip(on, middle))
                end = pin.meets(q) if profiles.region(pin.figure, *q) > 0 else None
                if end is not None and not math.isnan(end):
                    self.assertLessEqual(end, pin.long, (kind, turn))
                    tried[kind] += 1
                    most = max(most, end / pin.long)
        self.assertGreater(min(tried[kind] for kind in ("plane", "ball", "cylinder", "cone", "ring")), 300)
        self.assertGreater(most, 0.99)

    def test_a_pin_without_a_known_end(self):
        """All of its way is left open, however far, and nothing beside it. The rest of the part stays as exact as it was."""
        post = extruded("block", "new", ring(0, 0, 20), 0, 10)
        for name, first, face, start in (("no face that is known", TWISTED, through(5, 5, 10), (5, 30, 10)),
                                         ("no way that is known", post, through(10, 0, 5), (0, 30, 5))):
            pin = up_to("pin", face, ring(0, 0, 2), start, (1, 0, 0), (0, 0, 1), needs=["block"])
            with self.subTest(name), patch.object(profiles.ToFace, "farthest", lambda self: None):
                body, (x, y, z) = Body(steps.design(one(first, pin))), start
                for far in (1, 10, 100, 1e4, 1e9):
                    self.assertIsNone(body.side((x, y - far, z)))
                    self.assertIs(body.side((x, y - far, z + 20)), False)
                self.assertIs(body.side((x, y + 1, z)), False)
                self.assertLess(body.sure, 2e-12)

    def test_the_rest_of_a_part_with_such_a_pin(self):
        """Mistakes elsewhere are still found, and the landmarks of other steps too. Only the volume has no upper end."""
        base = lambda more=0: extruded("base", "new", box(-20, -20, 20, 20 + more), -10, 0)
        pin = up_to("pin", through(5, 5, 10), ring(0, 0, 2), (5, 30, 10), (1, 0, 0), (0, 0, 1), needs=["block"])
        steps_of = lambda *more, off=0: steps.design(one(base(off), TWISTED | dict(operation="join", needs=["base"]), pin, *more))
        mirror = dict(id="mirror", type="mirror", of=["pin"], plane=dict(point=[0, 0, 0], normal=[1, 0, 0]))
        whole = mirror | dict(of="body", plane=dict(point=[0, 0, -10], normal=[0, 0, 1]))
        copies = {"no copy": ([], []), "a copy": ([mirror], [(-5, 0, 10)]), "a copy of all": ([whole], [(5, 0, -30)])}
        for name, (more, spots) in copies.items():
            with self.subTest(name):
                body = Body(steps_of(*more))
                for x, y, z in [(5, 0, 10), *spots]:
                    self.assertEqual([body.side((x, y - far, z)) for far in (1e3, 1e9)], [None, None])
                    self.assertIs(body.side((x, -1e3, z + 1.5)), False)
                self.assertTrue(compare(steps_of(*more), steps_of(*more, off=0.5))["wrong"])
                least, most = recipe.volume(body)
                self.assertTrue(16_000 < least < 45_000 and most == math.inf)
                self.assertGreater(landmarks.landmarks(body)["steps"]["block"]["shown"], 60)
        # A step that only changes the way far from the part. It may be the one that ends it.
        trim = extruded("trim", "intersect", box(-1000, -1000, 1000, 1000), -1000, 1000, needs=["pin"])
        found = compare(steps_of(trim), steps_of(trim))
        self.assertEqual((found["idle"], found["hidden"]), ([], ["pin", "trim"]))
        # The same without the pin changes nothing for certain.
        plain = steps.design(one(base(), trim | dict(needs=["base"])))
        self.assertEqual(compare(plain, plain)["idle"], ["trim"])
        # Here only the way far from the part is left, and there may be room for a hollow in it.
        rest = extruded("trim", "intersect", box(-1000, -1000, 1000, -500), -1000, 1000, needs=["pin"])
        self.assertIsNone(Body(steps_of(rest, hollow(0.1, needs=["trim"]))).side((5, -600, 10)))

    def test_points_very_far_away(self):
        base, bent = extruded("base", "new", box(-20, -20, 20, 20), -10, 0), path((4, 0), (4, 4, 4, 2), (0, 4), (0, 0, 0, 2))
        known, loft = Body(steps.design(one(base))), TWISTED | dict(operation="join", needs=["base"])
        bodies = [Body(steps.design(one(base, loft, up_to("pin", through(5, 5, 10), outer, (5, 30, 10), (1, 0, 0), (0, 0, 1), needs=["block"]))))
                  for outer in (ring(0, 0, 2), box(-2, -2, 2, 2), bent)]
        for power in (3, 9, 15, 16, 17, 18, 30, 79, 81, 99, 100, 101, 155, 200, 300):
            far = 1.01 * 10.0**power
            for body in bodies:
                for ask in (body.side, body.inside):
                    self.assertIsNone(ask((5, -far, 10)))
                    # Beside its way and before its start. The largest numbers are not decided there either.
                    for p in (far, 0, 5), (5, far, 10), (5, -far, far), (5, far, -far / 10):
                        self.assertIs(ask(p), False if power < 80 else None)
            for p in (far, 0, -5), (0, -far, far), (5, 5, -far):
                self.assertEqual((known.side(p), known.inside(p)), (False, False))

    def test_lines_along_the_side_of_a_cone(self):
        """They end where the cone does, at its tip."""
        cone, x, y = lofted("block", "new", sketch(ring(0, 0, 40)), dict(point=[0, 0, 20])), (-0.5, math.sqrt(0.5), -0.5), (-0.5, -math.sqrt(0.5), -0.5)
        body = Body(steps.design(one(cone, up_to("pin", through(10, 0, 10), ring(0, 0, 1.2), (19, 0, 0), x, y, operation="cut"))))
        self.assertAlmostEqual(body.pieces()[-1].meets((0, 0)), 27.5771644663, delta=1e-9)
        for high in (1, 10, 20, 27):
            self.assertIs(body.side(solid.at((19, 0, 0), (high, body.pieces()[-1].z))), False)
        surface = blends.Surface("turned", (0, 0, 0), (0, 0, 1), ("line", (20, 0), (-math.sqrt(0.5), math.sqrt(0.5))))
        # A sketch that is larger than the part, and very far away.
        pin = profiles.ToFace(dict(origin=(9.5e17, 0, -1e18), x=x, y=y, outer=[("circle", (0, 0), 3e16)], holes=[]), 0, surface, 20)
        self.assertGreater(pin.long, 1.3788582233137674e18)
        self.assertIsNot(solid.within(pin, pin.box, solid.at(pin.origin, (5e17, pin.z))) < 0, True)

    def test_each_copy_finds_its_own_face(self):
        wedge = extruded("block", "new", path((40, 0), (40, 30), (0, 10), (0, 0)), 0, 30, (0, 0, 0), *UPRIGHT)
        pin = up_to("pin", through(5, -5, 12.5), ring(0, 0, 4), (5, -5, 40), *UPSIDE_DOWN)
        row = dict(id="row", type="linear_pattern", of=["pin"], needs=["pin"], along=[dict(step=[10, 0, 5], count=3)])

        def inside(x, y, z):
            top = 10 + x / 2
            return 0 < x < 40 and -30 < y < 0 and 0 < z < top or z >= top and any(
                math.hypot(x - 5 - 10 * k, y + 5) < 2 and z < 40 + 5 * k for k in range(3))

        self.same("row", inside, wedge, pin, row)
        # No face goes through the point of the second copy.
        with self.assertRaises(blends.Impossible):
            Body(steps.design(one(wedge, pin, row | dict(along=[dict(step=[10, 0, 0], count=2)]))))

    def test_what_is_refused_and_what_is_not_decided(self):
        pin = lambda face, x=30, outer=box(-3, 3, 3, 7): up_to("pin", face, outer, (x, 0, 0), (0, -1, 0), (0, 0, 1))
        post = extruded("block", "new", ring(0, 0, 20), 0, 10)
        for wrong in pin(through(0, 0, 5)), pin(through(10, 0, 5), outer=box(-3, 3, 11, 7)), pin(extreme(0, 0, 1)):
            with self.subTest(wrong["face"]), self.assertRaises(blends.Impossible):
                Body(steps.design(one(post, wrong)))
        # One that starts on the surface, and one up to a curved side.
        block = extruded("block", "new", box(0, -10, 20, 10), 0, 10)
        body = Body(steps.design(one(block, pin(through(20, 0, 5), 20) | dict(operation="cut"))))
        self.assertIsNone(body.side((10, 0, 5)))
        twist = up_to("pin", through(5, 5, 10), ring(0, 0, 2), (5, 30, 10), (1, 0, 0), (0, 0, 1))
        self.assertIsNone(Body(steps.design(one(TWISTED, twist))).side((5, 20, 10)))


class UnequalChamfers(Slow):
    def cube(self, x, y, z):
        return 0 < x < 20 and 0 < y < 20 and 0 < z < 10

    def test_the_two_sides(self):
        block, edge = extruded("block", "new", box(0, 0, 20, 20), 0, 10), [through(20, 10, 10)]
        flat = lambda *slope: lambda x, y, z: self.cube(x, y, z) and beyond((x, z), *slope) < 0
        third = math.tan(math.radians(30))
        self.same("on top", flat((17, 10), (20, 9)), block, uneven("cut", edge, extreme(0, 0, 1), distance=3, other=1))
        self.same("on the side", flat((19, 10), (20, 7)), block, uneven("cut", edge, through(20, 10, 5), distance=3, other=1))
        self.same("an angle", flat((17, 10), (20, 10 - 3 * third)), block, uneven("cut", edge, extreme(0, 0, 1), distance=3, angle=30))
        self.same("an angle at the side", flat((20 - 3 * third, 10), (20, 7)), block, uneven("cut", edge, through(20, 10, 5), distance=3, angle=30))
        for faces in [through(0, 10, 5)], [through(20, 10, 5), extreme(0, 0, 1)]:
            with self.subTest(len(faces)), self.assertRaises(blends.Impossible):
                Body(steps.design(one(block, uneven("cut", edge, *faces, distance=3, other=1))))

    def test_all_round(self):
        """Four that meet at corners, and an outline with arcs, of which one part is named."""
        block, top = extruded("block", "new", box(0, 0, 20, 20), 0, 10), [dict(type="face", direction=[0, 0, 1])]
        third = math.tan(math.radians(30))
        self.same("four", lambda x, y, z: self.cube(x, y, z) and 10 - z > third * (3 - min(x, y, 20 - x, 20 - y)),
                  block, uneven("cut", top, extreme(0, 0, 1), distance=3, angle=30))
        track = path((30, 0), (30, 20, 30, 10), (0, 20), (0, 0, 0, 10))
        deep = lambda x, y: 10 - math.hypot(max(abs(x - 15) - 15, 0), y - 10)
        self.same("a track", lambda x, y, z: 0 < z < 10 and deep(x, y) > 0 and z - 7 < 3 * deep(x, y),
                  extruded("block", "new", track, 0, 10), uneven("cut", [through(15, 0, 10)], through(15, 20, 5), distance=3, other=1))

    def test_a_steep_angle_beside_something_that_is_not_clear(self):
        """It reaches much farther on the other face than on the named one. So if it is not clear which edges or which faces are named, that says nothing about the
        whole part. Nothing that is decided may be wrong."""
        block, reach = extruded("block", "new", box(-30, -30, 30, 30), 0, 20), math.tan(math.radians(85))
        twist = lambda x, size: lofted("hole", "cut", *(sketch(path(*((x + size * a, size * b) for a, b in row)), (0, 0, z)) for row, z in (
            (((-1, -1), (1, -1), (1, 1), (-1, 1)), 0), (((1, -1), (1, 1), (-1, 1), (-1, -1)), 20))), needs=["block"])
        slit = step("slit", "cut", box(-31, -31, 0, 0)) | {"from": 13, "to": 13 + 1e-12}
        all_four, each = [dict(type="parallel", direction=UP)], [through(x, y, 5) for x in (30, -30) for y in (30, -30)]
        for name, cut, named in ("which edges", twist(0, 10), all_four), ("a thin slit", slit, each), ("which faces", twist(28, 8), each):
            with self.subTest(name):
                body, draw = Body(steps.design(one(block, cut, uneven("cut", named, extreme(1, 0, 0), extreme(-1, 0, 0), distance=1, angle=85)))), random.Random(name)
                for _ in range(400):
                    deep, along, z = draw.uniform(0, 1.5), draw.uniform(0, 14), draw.uniform(0.5, 19.5)
                    p = draw.choice((1, -1)) * (30 - along), draw.choice((1, -1)) * (30 - deep), z
                    self.assertIn(body.side(p), (None, deep + along / reach > 1), p)

    def test_corners_that_go_the_other_way(self):
        """At the mouth of a pocket and around the foot of a boss, two of them meet at the end of an edge that is hollow in the one case
        and sharp in the other."""
        block, pocket = extruded("block", "new", box(0, 0, 20, 20), 0, 10), extruded("pocket", "cut", box(5, 5, 15, 15), 4, 11, needs=["block"])
        wide = lambda x, y: max(abs(x - 10), abs(y - 10)) - 5
        mouth = [through(5, 10, 10), through(15, 10, 10), through(10, 5, 10), through(10, 15, 10)]
        self.same("mouth", lambda x, y, z: self.cube(x, y, z) and not (z > 4 and (wide(x, y) < 0 or wide(x, y) < 3 * (z - 9))),
                  block, pocket, uneven("cut", mouth, extreme(0, 0, 1), distance=3, other=1, needs=["pocket"]))
        boss, walls = extruded("boss", "join", box(5, 5, 15, 15), 10, 20, needs=["block"]), ((5, 10), (15, 10), (10, 5), (10, 15))
        self.same("foot", lambda x, y, z: self.cube(x, y, z) or 10 <= z < 20 and (wide(x, y) < 0 or wide(x, y) < 1 - (z - 10) / 3),
                  block, boss, uneven("cut", mouth, *(through(*p, 15) for p in walls), distance=3, other=1, needs=["boss"]))


def leaning(x, y, z):
    """A block of 20 by 20 by 10 whose wall at x = 20 leans by five degrees."""
    return 0 < x < 20 - TILT * z and 0 < y < 20 and 0 < z < 10


class Drafts(Slow):
    BLOCK = extruded("block", "new", box(0, 0, 20, 20), 0, 10)
    WALL = drafted("lean", 5, (0, 0, 0), UP, through(20, 10, 5))

    def test_flat_walls(self):
        self.same("one", leaning, self.BLOCK, self.WALL)
        self.same("outwards from the middle", lambda x, y, z: 0 < x < 20 + TILT * (z - 5) and 0 < y < 20 + TILT * (z - 5) and 0 < z < 10,
                  self.BLOCK, drafted("lean", -5, (0, 0, 5), UP, through(20, 10, 5), through(10, 20, 5)))
        self.same("all four", lambda x, y, z: TILT * z < min(x, y, 20 - x, 20 - y) and 0 < z < 10, self.BLOCK, drafted(
            "lean", 5, (0, 0, 0), UP, *(through(*p, 5) for p in ((0, 10), (20, 10), (10, 0), (10, 20)))))
        self.same("both ends of the extrusion", lambda x, y, z: 0 < x < 20 and 0 < y < 20 and TILT * x < z < 10 - TILT * x, self.BLOCK,
                  drafted("lean", 5, (0, 0, 0), (1, 0, 0), through(10, 10, 0), through(10, 10, 10)))
        c, s, r, steep = math.cos(math.radians(5)), math.sin(math.radians(5)), math.sqrt(5), math.tan(math.radians(10))
        self.same("a plane that leans", lambda x, y, z: x > 0 and 0 < y < 20 and 0 < z < 10 and c * (x - 20) + s * (y + 2 * z) / r < 0,
                  self.BLOCK, drafted("lean", 5, (20, 0, 0), (0, 1, 2), through(20, 4, 5)))
        self.same("twice", lambda x, y, z: 0 < x < 20 - TILT * z and 0 < y < 20 - steep * (z - 5) and 0 < z < 10, self.BLOCK, self.WALL,
                  drafted("more", 10, (0, 0, 5), UP, through(4, 20, 5), needs=["lean"]))

    def test_volumes(self):
        rise = 10 * TILT
        everywhere = drafted("lean", 5, (0, 0, 0), UP, *(through(*p, 5) for p in ((0, 10), (20, 10), (10, 0), (10, 20))))
        tops = 20, 20 - 2 * rise
        for made, volume in ((self.WALL, 4000 - 100 * rise), (everywhere, 10 / 3 * (tops[0] ** 2 + tops[0] * tops[1] + tops[1] ** 2))):
            low, high = recipe.volume(Body(steps.design(one(self.BLOCK, made))))
            self.assertTrue(low < volume < high < 1.05 * low)

    def test_cylinders(self):
        plate = extruded("block", "new", box(-20, -20, 20, 20), 0, 5)
        flat = lambda x, y, z: -20 < x < 20 and -20 < y < 20 and 0 < z < 5
        boss = extruded("boss", "join", ring(0, 0, 12), -10, 20, needs=["block"])
        bore = extruded("bore", "cut", ring(0, 0, 6), -11, 21, needs=["boss"])
        lean = lambda *faces: drafted("lean", 5, (0, 0, 5), UP, *faces, needs=["bore"])
        wide = lambda z: 6 - TILT * (z - 5)
        self.same("a boss through a plate, only above", lambda x, y, z: math.hypot(x, y) > 3 and (
            flat(x, y, z) or 5 <= z < 20 and math.hypot(x, y) < wide(z) or -10 < z <= 0 and math.hypot(x, y) < 6),
                  plate, boss, bore, lean(through(6, 0, 10)))
        self.same("both ends and the bore", lambda x, y, z: math.hypot(x, y) > 3 + TILT * (z - 5) and (
            flat(x, y, z) or -10 < z < 20 and math.hypot(x, y) < wide(z)), plate, boss, bore, lean(
                through(6, 0, 10), through(6, 0, -5), through(3, 0, 2)))

    def test_tangent_outlines(self):
        """One part of the outline is named, and all of it leans."""
        track = path((30, 0), (30, 20, 30, 10), (0, 20), (0, 0, 0, 10))
        inside = lambda x, y, r: math.hypot(max(abs(x - 15) - 15, 0), y - 10) < r
        plate = extruded("block", "new", box(-20, -20, 60, 60), 0, 5)
        flat = lambda x, y, z: -20 < x < 60 and -20 < y < 60 and 0 < z < 5
        self.same("a boss", lambda x, y, z: flat(x, y, z) or 5 <= z < 20 and inside(x, y, 10 - TILT * (z - 10)), plate,
                  extruded("boss", "join", track, 5, 20, needs=["block"]), drafted("lean", 5, (0, 0, 10), UP, through(15, 0, 15), needs=["boss"]))
        self.same("a pocket", lambda x, y, z: flat(x, y, z) and not (z > 1 and inside(x, y, 10 + TILT * (z - 1))), plate,
                  extruded("pocket", "cut", track, 1, 9, needs=["block"]), drafted("lean", 5, (0, 0, 1), UP, through(15, 0, 3), needs=["pocket"]))
        # Two of the round walls would meet below the bottom, and touch each other in one point of it. Far away it takes more to see that.
        square = path((10, -5), (15, 0, 10, 0), (15, 10), (10, 15, 10, 10), (0, 15), (-5, 10, 0, 10), (-5, 0), (0, -5, 0, 0))
        self.same("round corners that touch", lambda x, y, z: -20 < x < 60 and -20 < y < 60 and 0 < z < 10 and not (z > 4 and (
            math.hypot(max(abs(x - 5) - 5, 0), max(abs(y - 5) - 5, 0)) < 5 - TILT * (z - 4))),
            extruded("block", "new", box(-20, -20, 60, 60), 0, 10), extruded("pocket", "cut", square, 4, 11, needs=["block"]),
            drafted("lean", -5, (0, 0, 4), UP, through(5, -5, 7), needs=["pocket"]), places=[HOME, *AWAY, FAR])

    def test_neighbours(self):
        pocket = extruded("other", "cut", box(5, 6, 15, 14), 3, 12, needs=["block"])
        self.same("a pocket", lambda x, y, z: Drafts.cube(x, y, z) and not (
            z > 3 and 5 - TILT * (z - 3) < x < 15 + TILT * (z - 3) and 6 < y < 14 + TILT * (z - 3)), self.BLOCK, pocket,
                  drafted("lean", 5, (0, 0, 3), UP, through(5, 10, 5), through(15, 10, 5), through(10, 14, 5), needs=["other"]))
        slot = extruded("other", "cut", box(15, 8, 21, 12), -1, 11, needs=["block"])
        beside = lambda x, y: x > 15 and 8 < y < 12
        self.same("half of a wall", lambda x, y, z: (leaning(x, y, z) if y < 10 else Drafts.cube(x, y, z)) and not beside(x, y),
                  self.BLOCK, slot, drafted("lean", 5, (0, 0, 0), UP, through(20, 4, 5), needs=["other"]))
        self.same("both halves", lambda x, y, z: leaning(x, y, z) and not beside(x, y), self.BLOCK, slot,
                  drafted("lean", 5, (0, 0, 0), UP, through(20, 4, 5), through(20, 16, 5), needs=["other"]))
        across = (20, 10, 5), (0, 1, 0), (0, 0, 1)
        lean = self.WALL | dict(faces=[through(20, 4, 5)], needs=["other"])
        self.same("a hole through it", lambda x, y, z: leaning(x, y, z) and math.hypot(y - 10, z - 5) > 2, self.BLOCK,
                  extruded("other", "cut", ring(0, 0, 4), -30, 8, *across, needs=["block"]), lean)
        self.same("a pin on it", lambda x, y, z: leaning(x, y, z) or 10 < x < 28 and math.hypot(y - 10, z - 5) < 2, self.BLOCK,
                  extruded("other", "join", ring(0, 0, 4), 0, 8, *across, needs=["block"]), lean)
        self.same("a lower block beside it", lambda x, y, z: leaning(x, y, z) or 0 < z < 10 and 0 < y < 8 and 10 < x < 30, self.BLOCK,
                  extruded("other", "join", box(20, 0, 30, 8), 0, 10, needs=["block"]), lean | dict(faces=[through(20, 14, 5)]))
        plate = extruded("other", "join", box(-20, -20, 20, 20), -5, 0, needs=["block"])
        beside = drafted("lean", 5, (0, 0, -5), UP, through(20, 0, -2), needs=["other"])
        self.same("beside a twisted loft", lambda x, y, z: twisted(x, y, z) or -20 < x < 20 - TILT * (z + 5) and -20 < y < 20 and -5 < z <= 0,
                  TWISTED, plate, beside)

    @staticmethod
    def cube(x, y, z):
        return 0 < x < 20 and 0 < y < 20 and 0 < z < 10

    def test_steps_after_it(self):
        c, s = math.cos(math.radians(5)), math.sin(math.radians(5))
        edge = 20 - 10 * TILT, 10
        blend = lambda kind, **size: dict(id="blend", type=kind, needs=["lean"], edges=[through(edge[0], 10, 10)]) | size
        self.same("chamfer", lambda x, y, z: leaning(x, y, z) and beyond((x, z), (edge[0] - 2, 10), (edge[0] + 2 * s, 10 - 2 * c)) < 0,
                  self.BLOCK, self.WALL, blend("chamfer", distance=2))
        self.same("unequal", lambda x, y, z: leaning(x, y, z) and beyond((x, z), (edge[0] - 3, 10), (edge[0] + s, 10 - c)) < 0,
                  self.BLOCK, self.WALL, blend("unequal_chamfer", distance=3, other=1, faces=[extreme(0, 0, 1)]))
        middle = 20 - (2 + 8 * s) / c, 8

        def rounded(x, y, z):
            # Past the center of the ball towards both faces only what is in the ball is left.
            u = (x - middle[0]) / c
            v = z - middle[1] - u * s
            return leaning(x, y, z) and not (u > 0 and v > 0 and math.dist((x, z), middle) > 2)

        self.same("fillet", rounded, self.BLOCK, self.WALL, blend("fillet", radius=2))
        shell = dict(id="hollow", type="shell", needs=["lean"], thickness=1, open=[extreme(0, 0, 1)])
        self.same("shell", lambda x, y, z: leaning(x, y, z) and not (z > 1 and x > 1 and 1 < y < 19 and c * (x - 20) + s * z < -1),
                  self.BLOCK, self.WALL, shell)
        bridge = extruded("bridge", "join", box(15, 5, 35, 15), 0, 2, needs=["block"])
        mirror = dict(id="twice", type="mirror", of="body", needs=["lean"], plane=dict(point=[25, 0, 0], normal=[1, 0, 0]))
        self.same("mirror", lambda x, y, z: leaning(x, y, z) or leaning(50 - x, y, z) or 15 < x < 35 and 5 < y < 15 and 0 < z < 2,
                  self.BLOCK, self.WALL, mirror, bridge)

    def test_copies(self):
        """A pattern repeats a step and not the draft of its walls. A copy can lean, and the original not."""
        stud = extruded("stud", "join", box(2, 2, 6, 6), 10, 15, needs=["block"])
        row = dict(id="row", type="linear_pattern", of=["stud"], needs=["stud"], along=[dict(step=[8, 0, 0], count=2)])
        lean = lambda x, needs: drafted("lean", 5, (0, 0, 10), UP, through(x, 4, 12), needs=[needs])
        bump = lambda x, y, z, tilt=0.0: 2 < x < 6 - tilt * (z - 10) and 2 < y < 6 and 10 <= z < 15
        self.same("a copy leans", lambda x, y, z: Drafts.cube(x, y, z) or bump(x, y, z) or bump(x - 8, y, z, TILT), self.BLOCK, stud, row,
                  lean(14, "row"))
        self.same("a copy does not", lambda x, y, z: Drafts.cube(x, y, z) or bump(x, y, z, TILT) or bump(x - 8, y, z), self.BLOCK, stud,
                  lean(6, "stud"), row)

    def test_beside_blends_and_shells(self):
        fillet = dict(id="round", type="fillet", needs=["block"], radius=2, edges=[through(0, 10, 10)])
        self.same("a round far from it", lambda x, y, z: leaning(x, y, z) and not (x < 2 and z > 8 and math.dist((x, z), (2, 8)) > 2),
                  self.BLOCK, fillet, self.WALL)
        # A wall beside a round, one of a hollow part, and one that would have to grow in another way.
        shell = dict(id="round", type="shell", needs=["block"], thickness=1, open=[extreme(0, 0, 1)])
        for name, *made in (("round", fillet, drafted("lean", 5, (0, 0, 0), UP, through(0, 4, 5))), ("shell", shell, self.WALL),
                            ("no top left", drafted("lean", 65, (0, 0, 0), UP, through(0, 4, 5), through(20, 4, 5)))):
            with self.subTest(name):
                body = Body(steps.design(one(self.BLOCK, *made)))
                self.assertTrue(body.zones() and body.actions[-1][1].why)
                x = 0.05 if name == "round" else 19.95 if name == "shell" else 10
                self.assertIsNone(body.side((x, 5, 7)))
                self.assertIs(body.side((-500, 5, 5)), False)
                self.assertEqual(both(one(self.BLOCK, *made))["open"][-1:], ["lean"])

    def test_walls_that_come_after_a_shell(self):
        """The hollow stays as it is, so a boss, a post in the hollow or a hole through the wall can lean like any other. A wall that was there before cannot."""
        x, y, high, wall, slope = 40, 25, 20, 2, math.tan(math.radians(4))
        housing = extruded("block", "new", box(-x, -y, x, y), 0, high), dict(
            id="round", type="fillet", needs=["block"], radius=6, edges=[dict(type="parallel", direction=UP)]), dict(
            id="hollow", type="shell", needs=["block"], thickness=wall, open=[through(0, 0, 0)])

        def hollow(px, py, pz):
            a, b = abs(px) - x + 6, abs(py) - y + 6
            deep = 6 - math.hypot(max(a, 0), max(b, 0)) - min(max(a, b), 0)
            return deep > 0 and 0 < pz < high and not (deep > wall and pz < high - wall)

        boss = extruded("boss", "join", box(-20, -6, -4, 6), 19, 30, needs=["hollow"])
        sides = [through(-12 + 8 * a, 6 * b, 25) for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1))]
        on_top = lambda px, py, pz: 19 < pz < 30 and max(abs(px + 12) - 8, abs(py) - 6) < -slope * (pz - 20)
        self.same("a boss", lambda *p: hollow(*p) or on_top(*p), *housing, boss, drafted("lean", 4, (0, 0, 20), UP, *sides, needs=["boss"]))
        one_side = lambda px, py, pz: 19 < pz < 30 and -20 < px < -4 - slope * (pz - 30) and abs(py) < 6
        self.same("one side of it", lambda *p: hollow(*p) or one_side(*p), *housing, boss, drafted("lean", 4, (0, 0, 30), UP, sides[0], needs=["boss"]))
        # Below the wall it leans, and what goes on above the housing stays.
        post, hole = extruded("post", "join", ring(10, 0, 10), 5, 26, needs=["hollow"]), extruded("hole", "cut", box(-30, -15, -24, -9), 17, 21, needs=["hollow"])
        within = lambda px, py, pz: 5 < pz < 26 and math.hypot(px - 10, py) < 5 + slope * (pz - 18) * (pz < 18)
        opening = lambda px, py, pz: 17 < pz < 21 and max(abs(px + 27), abs(py + 12)) < 3 + slope * (pz - 18)
        self.same("a post and a hole", lambda *p: (hollow(*p) or within(*p)) and not opening(*p), *housing, post, hole,
                  drafted("lean", 4, (0, 0, 18), DOWN, through(15, 0, 10), needs=["post"]),
                  drafted("wider", 4, (0, 0, 18), UP, *(through(-27 + 3 * a, -12 + 3 * b, 19) for a, b in ((1, 0), (-1, 0), (0, 1), (0, -1))), needs=["hole"]))
        flush = extruded("flush", "join", box(-10, 15, 10, 25), 19, 30, needs=["hollow"])
        for name, more, spot in ("the outside", (), (0, 25, 10)), ("in the hollow", (), (0, 23, 10)), ("on the same surface", (flush,), (0, 25, 25)):
            with self.subTest(name):
                body = Body(steps.design(one(*housing, *more, drafted("lean", 4, (0, 0, 20), UP, through(*spot), needs=["hollow"]))))
                self.assertEqual(body.actions[-1][1].why, "a wall of a part that is hollow")
                self.assertTrue(any(zone.gap(spot) <= 0 for zone in body.zones()))

    def test_a_top_that_rises_above_the_rest(self):
        """The top of a boss leans, so on one side it is higher than anything was before. Nothing of it may be cut off, with a hollow below or without one."""
        block = extruded("block", "new", box(-40, -25, 40, 25), 0, 20)
        under = dict(solid=((), lambda x, y, z: abs(x) < 40 and abs(y) < 25 and 0 < z < 20),
                     hollow=((dict(id="hollow", type="shell", needs=["block"], thickness=2, open=[through(0, 0, 0)]),),
                             lambda x, y, z: abs(x) < 40 and abs(y) < 25 and 0 < z < 20 and not (abs(x) < 38 and abs(y) < 23 and z < 18)))
        round_, square = (extruded("boss", "join", form, 19, 30, needs=["block"]) for form in (ring(0, 0, 10), box(-5, -5, 5, 5)))
        slot = extruded("slot", "cut", box(-9, -1.5, 9, 1.5), 25, 60, needs=["boss"])
        for (name, (more, body)), angle in itertools.product(under.items(), (5, 20)):
            slope = math.tan(math.radians(angle))
            lean = lambda *faces: drafted("lean", angle, (0, 0, 0), (1, 0, 0), *faces, needs=["boss"])
            below = lambda x, y, z: 19 < z < 30 - slope * x
            self.same(f"{name}, round", lambda *p: body(*p) or below(*p) and math.hypot(*p[:2]) < 5, block, *more, round_, lean(through(0, 0, 30)))
            self.same(f"{name}, two sides too", lambda *p: body(*p) or below(*p) and abs(p[0]) < 5 and abs(p[1]) < 5 - slope * p[0],
                      block, *more, square, lean(through(0, 0, 30), through(0, 5, 25), through(0, -5, 25)))
            if angle == 5:
                # The slot goes far beyond the top, and gets wider towards one side.
                self.same(f"{name}, with a slot", lambda *p: body(*p) or below(*p) and max(map(abs, p[:2])) < 5 and not (
                    p[2] > 25 and abs(p[1]) < 1.5 + slope * p[0]), block, *more, square, slot, lean(through(0, 3, 30), through(0, -3, 30), through(0, 1.5, 27), through(0, -1.5, 27)))

    def test_what_is_refused(self):
        slanted = lofted("block", "new", sketch(ring(0, 0, 20)), sketch(ring(0, 0, 10), (0, 0, 20)))
        for name, *made in (("parallel", self.BLOCK, drafted("lean", 5, (0, 0, 0), UP, through(10, 10, 10))),
                            ("a cone", slanted, drafted("lean", 5, (0, 0, 0), UP, through(7.5, 0, 10))),
                            ("a cylinder across", extruded("block", "new", ring(0, 0, 20), 0, 10),
                             drafted("lean", 5, (0, 0, 0), (1, 0, 0), through(10, 0, 5))),
                            ("no face", self.BLOCK, drafted("lean", 5, (0, 0, 0), UP, through(10, 10, 5)))):
            with self.subTest(name), self.assertRaises(blends.Impossible):
                Body(steps.design(one(*made)))


# Mistakes in the new steps, and the landmarks that show each of them.

LOFTED = one(lofted("block", "new", sketch(box(-10, -10, 10, 10), holes=[ring(0, 0, 8)]),
                    sketch(box(-6, -6, 6, 6), (0, 0, 15), holes=[ring(0, 0, 4)]), sketch(box(-8, -8, 8, 8), (0, 0, 30), holes=[ring(0, 0, 6)])))
# Up, round a bend, a sharp corner to the side, and up again. The profile is no square, and not in the middle.
ROUTED = one(swept("block", "new", box(-1, -2, 5, 2), [(0, 0, 0), (0, 0, 30, 10), (40, 0, 30), (40, 30, 30)]))
CLIMBING = one(swept("block", "new", box(-3, -2, 3, 2), [(0, 0, 0), (0, 0, 20), (20, 0, 40)]))
FRAMED = one(swept("block", "new", box(-3, -1, 2, 4), [(0, -15, 0), (20, -15, 0), (20, 15, 0), (-20, 15, 0), (-20, -15, 0)],
                   (0, -15, 0), (0, 1, 0), (0, 0, 1), closed=True))
PIPE = [extruded("block", "new", ring(0, 0, 40), 0, 10), extruded("bore", "cut", ring(0, 0, 30), -1, 11, needs=["block"])]
SPOKE = one(*PIPE, up_to("pin", through(20, 0, 5), box(-3, 3, 3, 7), (40, 0, 0), (0, -1, 0), (0, 0, 1), needs=["bore"]))
WEB = one(*PIPE, up_to("pin", through(15, 0, 5), box(-3, 3, 3, 7), (0, 0, 0), (0, 1, 0), (0, 0, 1), needs=["bore"]))
LEDGE = [through(20, 10, 10), through(0, 10, 10)]
CHAMFERED = one(BLOCK, uneven("cut", LEDGE, extreme(0, 0, 1), distance=3, other=1))
ANGLED = one(BLOCK, uneven("cut", LEDGE, extreme(0, 0, 1), distance=3, angle=30))
DRAFTED = one(BLOCK, extruded("boss", "join", ring(10, 10, 10), 10, 20, needs=["block"]), drafted(
    "lean", 2, (0, 0, 10), UP, through(20, 10, 5), through(0, 10, 5), through(15, 10, 15), needs=["boss"]))


def rolled(section, count=1):
    """The outline starts at another corner."""
    segments = section["profile"]["outer"]["segments"]
    section["profile"]["outer"]["segments"] = segments[count:] + segments[:count]


def turned_frame(profile, *axes):
    """The same outline on other axes."""
    x, y = axes
    profile["frame"] = profile["frame"] | dict(x=list(x), y=list(y), z=list(solid.cross(x, y)))


def sharp(feature):
    """Two lines in place of the bend."""
    path = feature["path"]
    path[:3] = [path[0] | dict(end=[0, 0, 30]), path[2] | dict(start=[0, 0, 30])]


def rounded(feature):
    """A bend of 6 mm in place of the sharp corner."""
    path = feature["path"]
    path[2] = path[2] | dict(end=[34, 0, 30])
    path[3] = path[3] | dict(start=[40, 6, 30])
    path.insert(3, dict(type="arc", start=[34, 0, 30], end=[40, 6, 30], center=[34, 6, 30], normal=[0, 0, 1]))


def shorter(feature):
    feature["path"][-1]["end"] = [40, 29, 30]


def twisted_profile(history):
    """From the corner on the profile is turned about the route, so that it is upside down."""
    feature = history["features"][0]
    last = copy.deepcopy(feature) | dict(name="rest", operation="join", path=[feature["path"].pop()])
    last["profiles"][0]["frame"] = dict(origin=[40, 0, 30], x=[0, 0, 1], y=[1, 0, 0], z=[0, 1, 0])
    history["features"].append(last)


def unturned(history):
    """After the corner the profile is moved on as it lies, so that its sides lean."""
    feature = history["features"][0]
    [profile] = feature["profiles"]
    sections = [profile | dict(frame=profile["frame"] | dict(origin=spot)) for spot in ([0, 0, 20], [20, 0, 40])]
    feature["path"].pop()
    history["features"].append(dict(type="loft", name="rest", operation="join", sections=sections))


def far_side(history, start, end):
    """A plain extrusion, up to the wrong place."""
    pin = history["features"][-1]
    del pin["face"]
    pin |= {"type": "extrude", "from": start, "to": end}


def on(name, change):
    """A mistake in one feature."""

    def planted(history):
        change(next(feature for feature in history["features"] if feature["name"] == name))

    return planted


def put(name, **values):
    return on(name, lambda feature: feature.update(values))


def swap(feature):
    feature["distance"], feature["other"] = feature["other"], feature["distance"]


def one_by_one(name, *groups):
    """One step with several edges, as several steps. `groups` says how many of its edges are in each, or gives the edges."""

    def planted(history):
        features = history["features"]
        k = next(k for k, feature in enumerate(features) if feature["name"] == name)
        edges_ = iter(features[k]["edges"])
        parts = [[next(edges_) for _ in range(group)] if isinstance(group, int) else group for group in groups]
        features[k: k + 1] = [features[k] | dict(name=f"{name}{i}", edges=part) for i, part in enumerate(parts)]

    return planted


# The edges at three corners of the block, those of the boss, and two rounded edges with the one that ends where they meet.
TOP, SIDE = [point(10, 0, 10), point(0, 10, 10)], [point(0, 0, 5)]
FEET, STANDING = [point(8, 5, 10), point(5, 8, 10)], [point(5, 5, 13)]
ROUNDED = one(BLOCK, edges("round", "fillet", 2, *TOP, *SIDE))
BEVELLED = one(BLOCK, edges("round", "chamfer", 2, *TOP, *SIDE))
FOOTED = one(BLOCK, BOSS, edges("round", "fillet", 1.5, *STANDING, *FEET))
CREASED = one(BLOCK, edges("first", "fillet", 3, *TOP), edges("round", "fillet", 1.5, *SIDE))

PLANTED = {
    "a section dropped": (LOFTED, on("block", lambda f: f["sections"].pop(1))),
    "the last section dropped": (LOFTED, on("block", lambda f: f["sections"].pop())),
    "a section too low": (LOFTED, on("block", lambda f: f["sections"][1]["frame"].update(origin=[0, 0, 14]))),
    "corners paired one round": (LOFTED, on("block", lambda f: rolled(f["sections"][1]))),
    "corners of the last section paired one round": (LOFTED, on("block", lambda f: rolled(f["sections"][2]))),
    "two equal squares without their pairing": (one(TWISTED), on("block", lambda f: rolled(f["sections"][1], 3))),
    "two equal squares paired the other way round": (one(TWISTED), on("block", lambda f: rolled(f["sections"][1], 2))),
    "two equal circles without their turn": (one(lofted("block", "new", sketch(ring(0, 0, 20)), sketch(
        ring(0, 0, 20), (0, 0, 20), (0, 1, 0), (-1, 0, 0)))), on("block", lambda f: turned_frame(f["sections"][1], (1, 0, 0), (0, 1, 0)))),
    "no hole in a loft": (LOFTED, on("block", lambda f: [s["profile"]["holes"].clear() for s in f["sections"]])),
    "a loft to the wrong side": (one(FRUSTUM), on("block", lambda f: (
        f["sections"][1]["frame"].update(origin=[0, 0, -20]), f["sections"].reverse()))),
    "a loft in reverse": (one(FRUSTUM), on("block", lambda f: [s.update(profile=p) for s, p in zip(
        f["sections"], [s["profile"] for s in reversed(f["sections"])])])),
    "a bend left sharp": (ROUTED, on("block", sharp)),
    "a sharp corner rounded": (ROUTED, on("block", rounded)),
    "a route cut short": (ROUTED, on("block", lambda f: f["path"].pop())),
    "a route a little too short": (ROUTED, on("block", shorter)),
    "a profile that does not turn with the route": (CLIMBING, unturned),
    "a profile that turns about the route": (ROUTED, twisted_profile),
    "a profile on the wrong side of the route": (ROUTED, on("block", lambda f: turned_frame(f["profiles"][0], (-1, 0, 0), (0, -1, 0)))),
    "a route in the other direction": (ROUTED, on("block", lambda f: (f["path"].__setitem__(slice(None), [
        dict(type="line", start=[0, 0, 0], end=[0, 0, -30])]), turned_frame(f["profiles"][0], (1, 0, 0), (0, -1, 0))))),
    "a closed route left open": (FRAMED, on("block", lambda f: f["path"].pop())),
    "a pin to the far side of a cylinder": (SPOKE, lambda history: far_side(history, 0, 60)),
    "a pin through to the next face": (SPOKE, lambda history: far_side(history, 0, 40 - math.sqrt(216))),
    "a pin that stops short": (SPOKE, lambda history: far_side(history, 0, 19)),
    "a flat end": (WEB, lambda history: far_side(history, 0, math.sqrt(216))),
    "a web to the wrong side": (WEB, on("pin", lambda f: turned_frame(f["profiles"][0], (0, -1, 0), (0, 0, 1)))),
    "the two distances swapped": (CHAMFERED, on("cut", swap)),
    "the distances from the other face": (CHAMFERED, put("cut", faces=[through(20, 10, 5), through(0, 10, 5)])),
    "equal distances": (CHAMFERED, put("cut", other=3.0)),
    "an edge forgotten": (CHAMFERED, on("cut", lambda f: f["edges"].pop())),
    "the angle at the other side": (ANGLED, put("cut", angle=math.pi / 3)),
    "the angle from the other face": (ANGLED, put("cut", faces=[through(20, 10, 5), through(0, 10, 5)])),
    "the wrong sign": (DRAFTED, on("lean", lambda f: f.update(angle=-f["angle"]))),
    "the normal the wrong way": (DRAFTED, on("lean", lambda f: f["plane"].update(normal=[0, 0, -1]))),
    "another plane": (DRAFTED, on("lean", lambda f: f["plane"].update(origin=[0, 0, 0]))),
    "a wall forgotten": (DRAFTED, on("lean", lambda f: f["faces"].pop(0))),
    "the boss forgotten": (DRAFTED, on("lean", lambda f: f["faces"].pop())),
    "degrees of slope taken for a share": (DRAFTED, on("lean", lambda f: f.update(angle=0.02))),
    "a radius a little too large": (ROUNDED, put("round", radius=2.05)),
    "a radius a little too small": (ROUNDED, put("round", radius=1.95)),
    "a rounded edge forgotten": (ROUNDED, on("round", lambda f: f["edges"].pop())),
    "a flat face for a round one": (ROUNDED, on("round", lambda f: f.update(type="chamfer", distance=f.pop("radius")))),
    "a distance a little too large": (BEVELLED, put("round", distance=2.05)),
    "a round face for a flat one": (BEVELLED, on("round", lambda f: f.update(type="fillet", radius=f.pop("distance")))),
    "the edges of a corner cut one after the other": (BEVELLED, one_by_one("round", 1, 1, 1)),
    "the odd edge of a corner last": (FOOTED, one_by_one("round", FEET, STANDING)),
    "a larger ball on a crease": (CREASED, put("round", radius=1.6)),
    "a crease left sharp": (CREASED, lambda history: history["features"].pop()),
}


class Housings(Slow):
    """What nearly every housing has: walls that lean, bevels or rounded corners, a hollow, and blends along its rims."""

    @staticmethod
    def gone(kind, r, u, v):
        """Does a blend take this away? `u` and `v` say how far it is inside of both faces."""
        return 0 < u < r and 0 < v < r and (u + v < r if kind == "chamfer" else math.hypot(r - u, r - v) > r)

    def rims(self, name, size, corner, wall, kind, places=None, **rims):
        """A box with round corners that is hollow and open at the top. Across the wall it looks the same everywhere, so two numbers tell everything."""
        length, width, high = size
        x, y = length / 2, width / 2
        spots = dict(out_top=(0, -y, high), in_top=(0, wall - y, high), out_low=(0, -y, 0), in_low=(0, wall - y, wall))

        def inside(px, py, z):
            a, b = abs(px) - x + corner, abs(py) - y + corner
            deep = corner - math.hypot(max(a, 0), max(b, 0)) - min(max(a, b), 0)
            gone = lambda rim, u, v: self.gone(kind, rims.get(rim, 0), u, v)
            if deep <= 0 or not 0 < z < high or gone("out_top", deep, high - z) or gone("out_low", deep, z):
                return False
            if deep > wall and z > wall:
                return gone("in_low", deep - wall, z - wall)
            return not gone("in_top", wall - deep, high - z)

        made = [extruded("block", "new", box(-x, -y, x, y), 0, high),
                dict(id="corners", type="fillet", needs=["block"], radius=corner, edges=[dict(type="parallel", direction=UP)]),
                dict(id="hollow", type="shell", needs=["block"], thickness=wall, open=[extreme(*UP)])]
        made += [dict(id=rim, type=kind, needs=["hollow"], edges=[through(*spots[rim])]) | {"distance" if kind == "chamfer" else "radius": r}
                 for rim, r in rims.items()]
        self.same(name, inside, *made, places=places)

    def test_one_rim(self):
        """All of it is rounded, also when it is hard to see beside the hollow which edges there are."""
        self.rims("inside", (76.9, 121.7, 22.6), 10, 2.8, "fillet", in_top=1.26)
        self.rims("foot of the hollow", (90, 60, 40), 8, 2, "chamfer", in_low=3)

    def test_several_rims(self):
        self.rims("two at the top", (204, 152.7, 31.4), 12.8, 2.7, "fillet", out_top=1.3, in_top=0.8)
        self.rims("the foot and both at the top", (86, 52.8, 128), 12.8, 3, "fillet", in_low=6.3, in_top=0.9, out_top=0.9)
        self.rims("both at the foot", (193.7, 74.2, 107), 21.9, 2, "fillet", out_low=5.3, in_low=12.9)
        self.rims("a small corner far away", (74.7, 84.3716, 57.9588), 4, 3, "fillet", places=[AWAY[1], FAR], in_low=0.35, in_top=1.31, out_top=1.35)
        # The planes at the ends of a small corner are less exact far along the wall, and that is no slit.
        self.rims("bevels", (90.3, 171.7, 109.9), 8.7, 3.5, "chamfer", places=[HOME, *AWAY], in_low=4, in_top=1.6)

    def test_bevels_around_the_corners_of_walls_that_lean(self):
        """The blends along two walls meet beyond the short edge of the bevel between them, and the one along that edge takes the place."""
        lean, high = math.radians(2), 30
        ways = (1, 0, 40), (0, 1, 25), (-1, 0, 40), (0, -1, 25)

        def bevel(one, two, size):
            (n, a), (m, b) = one, two
            k = solid.dot(n, m)
            s = math.sqrt(2 + 2 * k)
            return tuple((u + v) / s for u, v in zip(n, m)), (a + b - size * math.sqrt(1 - k * k)) / s

        floor, top = ((0, 0, -1), 0), ((0, 0, 1), high)
        slope = math.tan(lean) * high / 2
        hollow = dict(id="hollow", type="shell", needs=["lean"], thickness=2, open=[extreme(*UP)])
        for name, tilted, order, corner, foot in (
                ("solid", (0, 1, 2, 3), "cf", 2, 1.8), ("all of the same size", (0, 1, 2, 3), "cf", 2, 2), ("hollow between", (0, 1, 2, 3), "chf", 2.8, 2),
                ("hollow last", (0, 1, 2, 3), "cfh", 1.3, 1.1), ("bevels as wide as the wall is thick", (0, 1, 2, 3), "chf", 2, 1.5),
                ("the same with one wall that leans", (0,), "chf", 2, 1.5)):
            walls = [((x * math.cos(lean), y * math.cos(lean), math.sin(lean)), half * math.cos(lean)) if k in tilted else ((x, y, 0), half)
                     for k, (x, y, half) in enumerate(ways)]
            corners = [bevel(walls[k], walls[(k + 1) % 4], corner) for k in range(4)]
            feet = [bevel(wall, floor, foot) for wall in walls + corners]
            # How far out the walls are at half the height.
            out = [half - slope * (k in tilted) for k, (*_, half) in enumerate(ways)]
            block = [extruded("block", "new", box(-40, -25, 40, 25), 0, high), drafted("lean", 2, (0, 0, 0), UP, *(
                through(40 * ways[k][0], 25 * ways[k][1], high / 2) for k in tilted))]
            steps_ = dict(h=hollow, c=dict(id="corners", type="chamfer", needs=["lean"], distance=corner, edges=[
                through(x, y, high / 2) for x in (out[0], -out[2]) for y in (out[1], -out[3])]),
                f=dict(id="foot", type="chamfer", needs=["lean"], distance=foot, edges=[dict(type="face", direction=DOWN)]))
            # The faces that the hollow has a wall behind.
            kept = [floor, *walls, *(corners if "c" in order.split("h")[0] else ()), *(feet if "f" in order.split("h")[0] else ())]

            def inside(*p):
                within = lambda faces, deep: all(far - solid.dot(n, p) > deep for n, far in faces)
                return within([floor, top, *walls, *corners, *feet], 0) and not ("h" in order and within(kept, 2))

            # Far away it is not clear whether something is left of the foot between two bevels that end exactly where the wall of the hollow does.
            self.same(name, inside, *block, *(steps_[k] for k in order), places=[HOME, AWAY[0]] if corner == 2 and "h" in order else None)

    def test_round_corners_of_walls_that_lean(self):
        """At an opening the rounding meets the open face in a curve that is no circle, right where the straight edge of the wall ends. If the walls are square to
        the open face or lean over it, all of that is clear. If one leans away from it, its copy is carried on there, and beside the corner that is left open."""
        x, y, high = 40, 25, 30
        ends, sides = dict(low=((0, 0, -1), 0), top=((0, 0, 1), high)), ((1, 0, x), (0, 1, y), (-1, 0, x), (0, -1, y))

        def housing(leans, corner, wall, opened):
            """How many degrees each wall leans inward. A negative one leans outward."""
            slopes = [math.tan(math.radians(lean)) for lean in leans]
            # How far out the walls are at half the height, and there the edges between them.
            out = [half - high / 2 * slope for (_, _, half), slope in zip(sides, slopes)]
            middles = [(i * out[1 - i], j * out[2 - j], high / 2) for i in (1, -1) for j in (1, -1)]
            made = [extruded("block", "new", box(-x, -y, x, y), 0, high)]
            made += [drafted(f"lean-{k}", abs(lean), (0, 0, 0), UP if lean > 0 else DOWN, through(a * half, b * half, high / 2))
                     for k, ((a, b, half), lean) in enumerate(zip(sides, leans)) if lean]
            return [*made, dict(id="corners", type="fillet", needs=["block"], radius=corner, edges=[through(*q) for q in middles]),
                    dict(id="hollow", type="shell", needs=["block"], thickness=wall, open=[through(0, 0, ends[opened][1])])]

        def planes(leans):
            turns = [(a, b, half, math.radians(lean)) for (a, b, half), lean in zip(sides, leans)]
            return [((a * math.cos(lean), b * math.cos(lean), math.sin(lean)), half * math.cos(lean)) for a, b, half, lean in turns]

        def rule(leans, corner, wall, opened):
            """From how deep a point is below the walls, and from how far it is from the axis of the rounding between two of them."""
            walls, [closed] = planes(leans), [end for end in ends if end != opened]

            def inside(*p):
                below = [far - solid.dot(n, p) for n, far in walls]
                deep, flat = min(below), {end: far - solid.dot(n, p) for end, (n, far) in ends.items()}
                for k in range(4):
                    c, u, v = solid.dot(walls[k - 1][0], walls[k][0]), corner - below[k - 1], corner - below[k]
                    if u > c * v and v > c * u:
                        deep = min(deep, corner - math.sqrt((u * u + v * v - 2 * c * u * v) / (1 - c * c)))
                return min(deep, *flat.values()) > 0 and not (deep > wall and flat[closed] > wall)

            return inside

        for name, *made in (
                ("a cover", (3, 3, 3, 3), 8, 2, "low"), ("two walls that lean", (0, 4, 0, 4), 9, 2, "low"), ("one wall", (5, 0, 0, 0), 6, 1.5, "low"),
                ("each by another angle", (1, 2.5, 0.5, 6), 7, 2.2, "low"), ("a bin", (-3, -2, -3, -2), 8, 2, "top"),
                ("a rounding as large as the wall is thick", (2, 0, 2, 0), 2, 2, "low"), ("a smaller one", (0, -4, 0, -4), 1.2, 2, "top")):
            self.assertEqual(self.same(name, rule(*made), *housing(*made)).zones(), [], name)

        for name, leans, opened, corners in ("the other end of a cover", (3, 3, 3, 3), "top", (0, 1, 2, 3)), ("square beside one that leans away", (0, -4, 0, 0), "low", (1, 2)):
            z, made = ends[opened][1], (leans, 8, 2, opened)
            self.same(name, rule(*made), *housing(*made), dark=lambda px, py, pz: abs(pz - z) < 8 and abs(px) > x - 16 and abs(py) > y - 16)
            # Each end of an edge beside such a corner has to be named as open, however thin the wall is and however little it leans.
            for wall, share in (2, 1), (0.02, 1), (0.0002, 1), (0.0002, 1 / 250):
                small = [share * lean for lean in leans]
                walls, zones = planes(small), Body(steps.design(one(*housing(small, 8, wall, opened)))).zones()
                for k in corners:
                    for (n, a), (m, b) in itertools.permutations((walls[k - 1], walls[k])):
                        b -= 8 * (1 - solid.dot(n, m))
                        # Where the wall that looks along x is, and the one along y, at this height.
                        along = [(far - way[2] * z) * way[i] / (way[0] ** 2 + way[1] ** 2) for i in (0, 1) for way, far in ((n, a), (m, b))]
                        spot = along[0] + along[1], along[2] + along[3], z
                        self.assertLessEqual(min((zone.gap(spot) for zone in zones), default=1), 0, (name, wall, share, spot))

    def test_a_plane_of_which_only_one_face_is_open(self):
        """A slanted pin stands on the other one, beyond a groove. There the wall also goes around the foot of the pin."""
        lean = math.radians(20)
        way = math.sin(lean), 0, math.cos(lean)
        body = Body(steps.design(one(
            extruded("block", "new", box(-40, -20, 40, 20), 0, 20), extruded("groove", "cut", box(-2, -21, 2, 21), 14, 21, needs=["block"]),
            extruded("pin", "join", ring(0, 0, 16), -8, 15, (-20, 0, 20), (way[2], 0, -way[0]), (0, 1, 0), needs=["block"]),
            dict(id="hollow", type="shell", needs=["block"], thickness=2, open=[through(20, 0, 20)]))))
        draw, seen = random.Random(1), Counter()
        for _ in range(3000):
            turn, far = draw.uniform(0, 2 * math.pi), 8 + draw.uniform(-3.5, 3.5)
            p = far * math.cos(turn) / way[2] - 20, far * math.sin(turn), 20 - draw.uniform(-1, 4)
            off = p[0] + 20, p[1], p[2] - 20
            r = math.dist(off, [solid.dot(off, way) * c for c in way])
            side = body.side(p)
            self.assertIn(side, (None, (p[2] < 20 or r < 8) and not (p[2] < 18 or r < 6)), p)
            seen[side] += 1
        self.assertGreater(min(seen[True], seen[False]), 100)

    def test_an_edge_that_is_not_clear(self):
        """The blend goes on from there, or gets there from another one. Nobody knows how far, so none of the rim counts as sharp or as blended."""
        block = extruded("block", "new", box(0, 0, 400, 300), 0, 10), dict(
            id="corners", type="fillet", needs=["block"], radius=4, edges=[dict(type="parallel", direction=UP)])
        first, rim = Body(steps.design(one(*block))), dict(id="rim", type="fillet", radius=1, edges=[through(200, 0, 10)])
        for name, *spots in ("the named one", (200, 0, 10)), ("both that it gets to", (400, 150, 10), (0, 150, 10)):
            with self.subTest(name):
                edges = blends.Edges(first)
                for spot in spots:
                    lost = min(edges.known, key=lambda e: blends.off(e, spot))
                    edges.known.remove(lost)
                    edges.leave(*(side.surface for side in lost.sides))
                made = blends.Blend(first, rim, edges=edges)
                if made.ready:
                    made.build(first)
                rims = (200, 0.1, 9.9), (399.9, 150, 9.9), (200, 299.9, 9.9), (0.1, 150, 9.9)
                for p in rims:
                    self.assertTrue(any(zone.gap(p) <= 0 for zone in made.zones), p)
                # If the step names all edges, it goes on along no other one, and only this one is open.
                made = blends.Blend(first, rim | dict(edges=[dict(type="all")]), edges=edges)
                made.build(first)
                far = max(rims, key=lambda p: min(math.dist(p, spot) for spot in spots))
                self.assertTrue(made.zones and all(zone.gap(far) > 0 for zone in made.zones))


class Landmarks(unittest.TestCase):
    def test_each_mistake_is_found_twice(self):
        """By a point that proves it, when the design is compared with the history. And by the landmarks of the design alone."""
        for name, (doc, plant) in PLANTED.items():
            with self.subTest(name):
                asked, history = steps.design(doc), design.history(doc)
                body = Body(asked)
                found = landmarks.landmarks(body)
                self.assertEqual(status(asked, history), 0)
                self.assertEqual(landmarks.wrong(found["witnesses"], Body(steps.history(history))), [])
                plant(history)
                other = steps.history(history)
                seen = compare(asked, other)
                self.assertTrue(seen["wrong"])
                theirs = Body(other)
                for p, inside in seen["wrong"]:
                    self.assertIs(body.side(p), inside)
                    self.assertIs(theirs.side(p), not inside)
                self.assertTrue(landmarks.wrong(found["witnesses"], theirs))

    def test_where_a_ball_touches(self):
        """The middle of the ball that rounds a block stays in a smaller block. One that rounds the edge between two round faces stays as far
        from both axes. Every place on the ball is as far from there as its radius."""
        for made, r, away in (
                ([edges("round", "fillet", 2)], 2, lambda p: math.dist(p, tuple(min(max(x, 2), size - 2) for x, size in zip(p, (20, 20, 10))))),
                ([edges("first", "fillet", 3, *TOP), edges("round", "fillet", 1.5, *SIDE)], 1.5, lambda p: min(math.dist(p, (
                    3 - 1.5 * math.cos(t), 3 - 1.5 * math.cos(t), 7 + 1.5 * math.sin(t))) for t in (k * math.pi / 2e4 for k in range(10001))))):
            body = Body(steps.design(one(BLOCK, *made)))
            seen = 0
            for place in landmarks.fillet(body.recipe[-1], body, len(made)):
                p, way, *_ = place(1e-3, 0.05)
                flat = max(map(abs, way)) > 1 - 1e-9
                # Just above the end of the lower edge the crease has not left it far enough yet.
                if not flat and (len(made) == 1 or p[2] > 7.4):
                    seen += 1
                    self.assertAlmostEqual(away(p), r, delta=1e-6)
                    self.assertAlmostEqual(away(solid.at(p, (0.1, way))), r + 0.1, delta=1e-3 if len(made) > 1 else 1e-9)
            self.assertGreaterEqual(seen, 9)
        # On the ball in a corner is the place that is closest to the tip.
        body = Body(steps.design(one(BLOCK, edges("round", "fillet", 2))))
        spots = [place(1e-3, 0.05)[0] for place in landmarks.fillet(body.recipe[-1], body, 1)]
        self.assertLess(min(math.dist(p, (2 - 2 / math.sqrt(3),) * 3) for p in spots), 1e-9)
        # And on the flat corner its middle.
        body = Body(steps.design(one(BLOCK, edges("round", "chamfer", 2))))
        spots = [place(1e-3, 0.05)[0] for place in landmarks.equal_chamfer(body.recipe[-1], body, 1)]
        self.assertLess(min(math.dist(p, (4 / 3,) * 3) for p in spots), 1e-9)

    def test_the_example_mistakes(self):
        """The same for the examples: a step that is dropped, and one that has the sizes of another edit."""
        for name in designs.EXAMPLES:
            asked = {edit: steps_ for part, edit, steps_, _ in VARIANTS if part == name}
            histories = {edit: history for part, edit, _, history in VARIANTS if part == name}
            found = landmarks.landmarks(Body(asked[None]))
            new = [step["id"] for step in asked[None] if step["type"] in landmarks.PLACES]
            for step_ in new:
                with self.subTest(name, dropped=step_):
                    rest = histories[None] | dict(features=[f for f in histories[None]["features"] if f["name"] != step_])
                    try:
                        body = Body(steps.history(rest))
                    except ValueError:
                        # A later step cannot do without it.
                        continue
                    self.assertTrue(landmarks.wrong(found["witnesses"], body))
            for edit, history in histories.items():
                # A hole that an edit adds can be where no step has a place.
                if edit and edit != "oil-hole":
                    with self.subTest(name, edit=edit):
                        self.assertTrue(landmarks.wrong(found["witnesses"], Body(steps.history(history))))

    def test_what_they_are(self):
        """They come in pairs, each on both sides of the surface and as far from it as they say. Every new step has some."""
        for name, edit, asked, _ in VARIANTS:
            new = [step["id"] for step in asked if step["type"] in landmarks.PLACES]
            body = Body(asked)
            found = landmarks.landmarks(body)
            with self.subTest(name, edit=edit):
                self.assertEqual([*found["steps"]], new)
                self.assertEqual(sum(step["shown"] for step in found["steps"].values()) * 2, len(found["witnesses"]))
                if not new:
                    self.assertIsNone(found["clearance"])
                    continue
                # An edge has four places if it is chamfered.
                few = dict(fillet=8, chamfer=8, extrude=9, circular_pattern=15)
                least = {step["id"]: few.get(step["type"], 16) for step in asked}
                self.assertTrue(all(step["shown"] >= least[one] and not step["undecided"] for one, step in found["steps"].items()))
                wide = math.dist(*body.box())
                self.assertGreater(found["clearance"], 5e-5 * wide)
                for (p, inside), (q, other) in zip(found["witnesses"][::2], found["witnesses"][1::2]):
                    self.assertIsNot(inside, other)
                    self.assertLess(math.dist(p, q), 2e-2 * wide)
                    for spot, side in (p, inside), (q, other):
                        self.assertIs(body.side(tuple(spot)), side)
                        self.assertGreaterEqual(abs(body.value(tuple(spot))), found["clearance"])

    def test_nothing_is_lost_on_a_part_of_one_step(self):
        """Then no later step takes a place away, so all of them show."""
        for name, doc in dict(loft=one(FRUSTUM), twisted=one(TWISTED), sweep=one(BENT), corners=ROUTED, closed=FRAMED, chamfer=CHAMFERED,
                              draft=one(BLOCK, drafted("lean", 2, (0, 0, 5), UP, through(20, 10, 5)))).items():
            with self.subTest(name):
                [*_, last] = landmarks.landmarks(Body(steps.design(doc)))["steps"].values()
                self.assertEqual(last | dict(shown=0), dict(shown=0, gone=0, small=0, undecided=0))

    def test_places_that_a_later_step_takes_away(self):
        whole = landmarks.landmarks(Body(steps.design(one(FRUSTUM))))["steps"]["block"]
        cut = extruded("cut", "cut", box(-20, -20, 20, 20), 10, 30, needs=["block"])
        rest = landmarks.landmarks(Body(steps.design(one(FRUSTUM, cut))))
        seen = rest["steps"]["block"]
        self.assertGreater(seen["gone"], whole["shown"] / 4)
        self.assertEqual(seen["shown"] + seen["gone"] + seen["small"], whole["shown"])
        self.assertTrue(all(p[2] < 11 for p, _ in rest["witnesses"]))

    def test_a_rim_that_is_left_between_gaps(self):
        """A round blank gets its rim, and then gaps all around. Where the few usual places of the rim are, there is a gap each time."""
        blank, turn = extruded("block", "new", ring(0, 0, 40), 0, 6), dict(axis=dict(point=[0, 0], direction=[0, 1]), to=360)
        slope = step("rim", "cut", path((19, 6.5), (20.5, 5), (20.5, 6.5)), needs=["block"]) | turn | dict(type="revolve")
        slope["sketch"]["frame"] = dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 0, 1])
        gap = extruded("gap", "cut", box(15, -2.5, 25, 2.5), -1, 7, needs=["block"])
        for kind, rim in dict(fillet=edges("rim", "fillet", 1, extreme(0, 0, 1)), chamfer=edges("rim", "chamfer", 1, extreme(0, 0, 1)),
                              unequal=uneven("rim", [through(20, 0, 6)], extreme(0, 0, 1), distance=1, other=1.5), revolve=slope).items():
            around = dict(id="gaps", type="circular_pattern", of=["gap"], angle=22.5, count=16, axis=dict(point=[0, 0, 0], direction=[0, 0, 1]))
            asked = steps.design(one(blank, rim, gap, around))
            with self.subTest(kind):
                found = landmarks.landmarks(Body(asked))
                with patch.object(landmarks, "ALONG", {}):
                    self.assertEqual(landmarks.landmarks(Body(asked))["steps"]["rim"]["shown"], 0)
                self.assertGreaterEqual(found["steps"]["rim"]["shown"], 4)
                self.assertTrue(landmarks.wrong(found["witnesses"], Body(steps.design(one(blank, gap, around)))))
                # Nothing shows of a rim that is cut off, however many places there are. The face right beside it still shows, and does not count.
                above = extruded("above", "cut", ring(0, 0, 50), dict(unequal=4.45, revolve=5.45).get(kind, 4.95), 7, needs=["block"])
                gone = landmarks.landmarks(Body(steps.design(one(blank, rim, above, gap, around))))["steps"]["rim"]
                self.assertEqual((gone["shown"], gone["undecided"]), (0, 0))
                # The usual places are enough where one of them shows.
                plain = steps.design(one(blank, rim, gap))
                with patch.object(landmarks, "ELSEWHERE", None):
                    self.assertGreater(landmarks.landmarks(Body(plain))["steps"]["rim"]["shown"], 0)

    def test_a_long_cut_that_meets_the_part_in_one_place(self):
        """A gap that narrows to a point, as between the teeth of a bevel gear, and a channel along a route. Where their few usual places are there is
        nothing to cut. The same goes for their copies around the part."""
        rim = extruded("block", "new", ring(0, 0, 40), 0, 6, holes=[ring(0, 0, 34)])
        side = lambda x, half, way=1: dict(frame=dict(origin=[x, 0, 0], x=[0, way, 0], y=[0, 0, 1]), regions=[dict(outer=box(-half, -20, half, 20))])
        gaps = dict(to_a_point=lofted("gap", "cut", side(32, 3, -1), dict(point=[0, 0, 0]), needs=["block"]),
                    loft=lofted("gap", "cut", side(0, 1), side(32, 3), needs=["block"]),
                    sweep=swept("gap", "cut", box(-1.5, -20, 1.5, 20), [(0, 0, 0), (32, 0, 0)], [0, 0, 0], [0, 1, 0], [0, 0, 1], needs=["block"]))
        around = dict(id="gaps", type="circular_pattern", of=["gap"], angle=45, count=8, axis=dict(point=[0, 0, 0], direction=[0, 0, 1]))
        for kind, gap in gaps.items():
            with self.subTest(kind):
                asked = steps.design(one(rim, gap, around))
                with patch.object(landmarks, "ALONG", {}):
                    few = landmarks.landmarks(Body(asked))["steps"]
                self.assertEqual([few[name]["shown"] for name in ("gap", "gaps")], [0, 0])
                found = landmarks.landmarks(Body(asked))
                self.assertGreaterEqual(found["steps"]["gap"]["shown"], 2)
                # On each copy, but no more there than usual.
                self.assertIn(found["steps"]["gaps"]["shown"], range(7, 7 * 2 * landmarks.ENOUGH + 1))
                self.assertEqual(landmarks.wrong(found["witnesses"], Body(asked)), [])
                for rest in one(rim), one(rim, gap):
                    self.assertTrue(landmarks.wrong(found["witnesses"], Body(steps.design(rest))))
                # In each of the eight gaps there is a point that would be in the ring without it.
                free = [p for p, inside in found["witnesses"] if not inside and 17 < math.hypot(*p[:2]) < 20 and 0 < p[2] < 6]
                self.assertEqual({round(math.degrees(math.atan2(p[1], p[0])) / 45) % 8 for p in free}, {*range(8)})

    def test_a_ring_that_is_cut_off_again(self):
        """It stood on the top of a plate. That face is still there, and says nothing about the ring."""
        plate, turn = extruded("block", "new", ring(0, 0, 40), 0, 6), dict(axis=dict(point=[0, 0], direction=[0, 1]), to=360)
        collar = step("collar", "join", box(16, 6, 19, 9), needs=["block"]) | turn | dict(type="revolve")
        collar["sketch"]["frame"] = dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 0, 1])
        gap = extruded("gap", "cut", box(15, -2.5, 25, 2.5), -1, 12, needs=["block"])
        around = dict(id="gaps", type="circular_pattern", of=["gap"], angle=22.5, count=16, axis=dict(point=[0, 0, 0], direction=[0, 0, 1]))
        for low, shows in (6, False), (6.5, True):
            above = extruded("above", "cut", ring(0, 0, 50), low, 12, needs=["block"])
            seen = landmarks.landmarks(Body(steps.design(one(plate, collar, above, gap, around))))["steps"]["collar"]
            self.assertEqual((seen["shown"] > 0, seen["undecided"]), (shows, 0), low)

    def test_more_places_come_closer_too(self):
        """Close to the surface shows what has no room for points at the usual distance, in the second look as well."""
        blank, rim = extruded("block", "new", ring(0, 0, 40), 0, 6), edges("rim", "chamfer", 1, extreme(0, 0, 1))
        above = extruded("above", "cut", ring(0, 0, 50), 5.04, 7, needs=["block"])
        gap = extruded("gap", "cut", box(15, -2.5, 25, 2.5), -1, 7, needs=["block"])
        around = dict(id="gaps", type="circular_pattern", of=["gap"], angle=22.5, count=16, axis=dict(point=[0, 0, 0], direction=[0, 0, 1]))
        body = Body(steps.design(one(blank, rim, above, gap, around)))
        self.assertEqual([landmarks.landmarks(body, closer)["steps"]["rim"]["shown"] for closer in (1, 4)], [0, 12])

    def test_no_place_counts_twice(self):
        """The ends of an edge, its corners and the ends of a turn are only looked at once, also when nothing of the step is left."""
        half = step("part", "join", box(12, 6, 14, 9), needs=["block"]) | dict(type="revolve", axis=dict(point=[0, 0], direction=[0, 1]), to=180)
        half["sketch"]["frame"] = dict(origin=[10, 10, 0], x=[1, 0, 0], y=[0, 0, 1])
        cut = extruded("cut", "cut", box(-30, -30, 50, 50), 3, 20, needs=["block"])
        for name, made in dict(ends=edges("part", "fillet", 1, through(20, 10, 10)), corners=edges("part", "chamfer", 1, extreme(0, 0, 1)),
                               turn=half).items():
            with self.subTest(name):
                body = Body(steps.design(one(BLOCK, made, cut)))
                found = landmarks.landmarks(body)["steps"]["part"]
                usual = len(landmarks.PLACES[body.recipe[1]["type"]](body.recipe[1], body, 1))
                self.assertGreater(found["gone"], usual)
                with patch.object(landmarks, "ELSEWHERE", ()):
                    found = landmarks.landmarks(body)["steps"]["part"]
                self.assertEqual((found["shown"], found["gone"] + found["small"], found["undecided"]), (0, usual, 0))

    def test_places_that_are_not_decided(self):
        shell = dict(id="hollow", type="shell", needs=["block"], thickness=1, open=[extreme(0, 0, 1)])
        for name, made in dict(shell=(TWISTED, shell), draft=(Drafts.BLOCK, shell, Drafts.WALL)).items():
            with self.subTest(name):
                asked = steps.design(one(*made))
                self.assertGreater(sum(step["undecided"] for step in landmarks.landmarks(Body(asked))["steps"].values()), 0)
                self.assertEqual(recipe.marked(asked)[1], 2)


class Command(unittest.TestCase):
    def run_(self, *words):
        command = [sys.executable, "-B", ROOT / "tools/recipe.py", *map(str, words)]
        done = subprocess.run(command, capture_output=True, text=True)
        return done.returncode, done.stdout + done.stderr

    def test_the_command(self):
        lever = ROOT / "fixtures/designs/turned-lever.json"
        status, text = self.run_(lever)
        self.assertEqual((status, text.count("the same part. Volume ")), (0, 6), text)
        self.assertEqual(self.run_(lever, "--edit", "no-boss", "--point", 113, -40, 30), (0, "turned-lever--no-boss: outside\n"))
        self.assertEqual(self.run_(lever, "--point", 113, -40, 30), (0, "turned-lever: inside\n"))
        with tempfile.NamedTemporaryFile("w", suffix=".json") as file:
            history = design.history(example("turned-lever"))
            history["features"] = [f for f in history["features"] if f["name"] != "boss"]
            file.write(json.dumps(history))
            file.flush()
            status, text = self.run_(lever, "--history", file.name)
        self.assertEqual(status, 1)
        self.assertRegex(text, r"^turned-lever: ANOTHER PART: step boss is not the same in the history. \(.*\) is inside only")
    def test_landmarks_on_the_command_line(self):
        hopper = ROOT / "fixtures/designs/feed-hopper.json"
        status, text = self.run_(hopper, "--landmarks")
        found = json.loads(text)
        self.assertEqual((status, "wrong" in found), (0, False))
        self.assertGreater(found["clearance"], 0)
        body = Body(steps.design(example("feed-hopper")))
        self.assertTrue(all(body.inside(tuple(p)) is inside for p, inside in found["witnesses"]))
        with tempfile.NamedTemporaryFile("w", suffix=".json") as file:
            history = design.history(example("feed-hopper"))
            for broken in (False, True):
                if broken:
                    history["features"] = [f for f in history["features"] if f["type"] != "loft" or f["operation"] == "new"]
                file.seek(0)
                file.truncate()
                file.write(json.dumps(history))
                file.flush()
                status, text = self.run_(hopper, "--landmarks", "--history", file.name)
                self.assertEqual((status, bool(json.loads(text)["wrong"])), (int(broken), broken))
        edit = example("feed-hopper")["edits"][0]["id"]
        status, text = self.run_(hopper, "--landmarks", "--edit", edit)
        self.assertEqual(status, 0)
        self.assertNotEqual(json.loads(text)["witnesses"], found["witnesses"])

    def test_an_edit_that_is_not_there(self):
        lever = ROOT / "fixtures/designs/turned-lever.json"
        status, text = self.run_(lever, "--edit", "none")
        self.assertEqual((status, text), (1, "recipe: there is no edit 'none'\n"))


if __name__ == "__main__":
    unittest.main()
