"""The reader of designs and histories for the recipe checker.

    python3 -B tests/steps.py

The values here were worked out by hand from the two documents and the three examples."""

import json
import sys
import unittest
from copy import deepcopy
from fractions import Fraction
from math import pi, sqrt
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
from steps import design, expression, history

DESIGNS = ROOT / "fixtures/designs"
SQUARE = [[0, 0], [40, 0], [40, 40], [0, 40]]


def example(name):
    return json.loads((DESIGNS / f"{name}.json").read_text(encoding="utf-8"))


def plate():
    """The short example of docs/design-format.md, with a fillet to have an edge."""
    ground = {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0]}
    outer = {"rectangle": {"from": [0, 0], "to": ["side", "side"]}}
    hole = {"circle": {"center": ["side / 2", "side / 2"], "diameter": "hole"}}
    return {
        "format": "lupabench.design/1", "id": "small-plate", "family": "plate", "purpose": "Closes a box.",
        "covers": ["C1", "D1"], "limits": ["hole + 10 <= side"],
        "dimensions": {"side": {"value": 40, "min": 20, "max": 80}, "hole": {"value": 6, "min": 3, "max": 12}},
        "steps": [
            {"id": "plate", "type": "extrude", "operation": "new", "from": 0, "to": 5,
             "sketch": {"frame": ground, "regions": [{"outer": outer}]}},
            {"id": "screw", "type": "extrude", "operation": "cut", "needs": ["plate"], "from": -1, "to": 6,
             "sketch": {"frame": ground, "regions": [{"outer": hole}]}},
            {"id": "corner", "type": "fillet", "needs": ["plate"], "radius": 2,
             "edges": [{"type": "through", "point": ["side", 0, 2.5]}]}],
        "edits": [{"id": "bigger-hole", "change": {"hole": "hole + 2"}},
                  {"id": "no-hole", "remove": ["screw"]}]}


def plate_history():
    """The same part, written as a history."""
    frame = {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1]}
    lines = [{"type": "line", "start": a, "end": b} for a, b in zip(SQUARE, SQUARE[1:] + SQUARE[:1])]
    hole = [{"type": "circle", "center": [20, 20], "radius": 3, "ccw": True}]

    def profiles(segments):
        return [{"frame": deepcopy(frame), "profile": {"outer": {"segments": segments}, "holes": []}}]

    return {"format": "lupabench.history/2", "id": "small-plate", "features": [
        {"type": "extrude", "name": "a", "operation": "new", "from": 0, "to": 5, "profiles": profiles(lines)},
        {"type": "extrude", "name": "b", "operation": "cut", "from": -1, "to": 6, "profiles": profiles(hole)},
        {"type": "fillet", "name": "c", "radius": 2, "edges": [{"type": "through", "point": [40, 0, 2.5]}]}]}


def change(doc, path, value=None):
    """Sets one place of a document, such as "steps 0 from", or takes it out if there is no value."""
    *way, last = [int(name) if name.isdigit() else name for name in path.split()]
    for name in way:
        doc = doc[name]
    if value is None:
        del doc[last]
    else:
        doc[last] = value


class Steps(unittest.TestCase):
    def test_a_design_and_a_history_of_one_part_read_alike(self):
        ground = {"origin": (0.0, 0.0, 0.0), "x": (1.0, 0.0, 0.0), "y": (0.0, 1.0, 0.0), "z": (0.0, 0.0, 1.0), "holes": []}
        corners = [(0.0, 0.0), (40.0, 0.0), (40.0, 40.0), (0.0, 40.0)]
        square = [("line", corners[n], corners[(n + 1) % 4]) for n in range(4)]
        wanted = [
            {"id": "plate", "type": "extrude", "operation": "new", "from": 0.0, "to": 5.0,
             "sketches": [ground | {"outer": square}]},
            {"id": "screw", "type": "extrude", "operation": "cut", "from": -1.0, "to": 6.0,
             "sketches": [ground | {"outer": [("circle", (20.0, 20.0), 3.0, 1.0)]}]},
            {"id": "corner", "type": "fillet", "radius": 2.0,
             "edges": [{"type": "through", "point": (40.0, 0.0, 2.5)}]}]
        self.assertEqual(design(plate()), wanted)
        self.assertEqual(history(plate_history()), [step | {"id": str(n)} for n, step in enumerate(wanted, 1)])
        self.assertIsInstance(design(plate())[0]["to"], float)

    def test_expressions_are_exact(self):
        for source, wanted in {
                "0.1 + 0.2": 0.3, "1 / 3 * 3": 1, "2 + 3 * 4": 14, "(2 + 3) * 4": 20, "10 - 4 - 3": 3, "16 / 4 / 2": 2,
                "-a * -3": 21, "2 - -3": 5, "1.5e1": 15, "min(a, 5, 9)": 5, "max(a, 5)": 7, "sqrt(2.25)": 1.5,
                "sqrt(1 / 9) * 3": 1, "cos(60)": 0.5, "cos(90)": 0, "sin(-30)": -0.5, "sin(570)": -0.5, "cos(180)": -1,
        }.items():
            with self.subTest(source):
                self.assertEqual(str(float(expression(source, {"a": 7}))), str(float(wanted)))
        self.assertAlmostEqual(float(expression("sin(45) * sqrt(2)", {})), 1, 15)
        self.assertAlmostEqual(float(expression("cos(30) * 2", {})), sqrt(3), 15)

    def test_a_root_has_as_many_digits_as_the_format_says(self):
        for source, square in ("sqrt(2 / 9)", Fraction(2, 9)), ("sqrt(2) / 1", Fraction(2)), ("sqrt(2e-24)", Fraction(2, 10**24)):
            value, step = expression(source, {}), Fraction(1, 10**100)
            self.assertEqual((value / step).denominator, 1)
            self.assertTrue(value**2 < square < (value + step) ** 2)
        self.assertEqual(expression("sqrt(4 / 9)", {}), Fraction(2, 3))
        self.assertEqual(expression("sqrt(sqrt(2) * sqrt(2) - 2)", {}), 0)

    def test_what_is_no_expression(self):
        for source in ["", "1 +", "1 2", "2 a", "(1", "1)", "b", "a(1)", "sqrt", "sqrt()", "sqrt(1, 2)", "sqrt(-1)",
                       "(1, 2)", "1 / 0", "1 / (sqrt(2) * sqrt(2) - 2)", "2 ** 3", "7 // 2", "a.b", ".5", "٣",
                       "1e9999", "(" * 9999]:
            with self.subTest(source[:30]), self.assertRaises(ValueError):
                expression(source, {"a": 7})

    def test_bearing_block(self):
        doc = example("bearing-block")
        body, shaft, screws, shoulders = design(doc)
        self.assertEqual((body["from"], body["to"]), (-15.0, 15.0))
        self.assertIn(("line", (-40.0, 0.0), (40.0, 0.0)), body["sketches"][0]["outer"])
        self.assertEqual((shaft["from"], shaft["to"]), (-16.0, 16.0))
        self.assertEqual(shaft["sketches"][0]["origin"], (0.0, 0.0, 26.0))
        self.assertEqual([sketch["outer"] for sketch in screws["sketches"]],
                         [[("circle", (-28.0, 0.0), 4.25, 1.0)], [("circle", (28.0, 0.0), 4.25, 1.0)]])
        self.assertEqual([edge["point"] for edge in shoulders["edges"]], [(-40.0, 0.0, 50.0), (40.0, 0.0, 50.0)])
        self.assertEqual(design(doc, ["bigger-bore"])[1]["sketches"][0]["outer"], [("circle", (0.0, 0.0), 12.0, 1.0)])
        self.assertEqual(design(doc, ["taller", "taller"])[2]["to"], 73.0)  # 50 * 1.2 * 1.2 + 1
        cut = design(doc, ["fill-shaft", "cut-shoulders"])
        self.assertEqual([(step["id"], step["type"]) for step in cut],
                         [("body", "extrude"), ("screws", "extrude"), ("shoulders", "chamfer")])
        self.assertEqual(cut[2]["distance"], 5.0)

    def test_pipe_flange(self):
        body, bolts, edge = design(example("pipe-flange"), ["thicker"])
        self.assertEqual((body["from"], body["to"]), (0.0, 2 * pi))
        self.assertEqual(body["axis"], {"origin": (0.0, 0.0, 0.0), "direction": (0.0, 0.0, 1.0)})
        points = [(21.2, 35.0), (21.2, 0.0), (60.0, 0.0), (60.0, 15.0), (30.0, 15.0), (30.0, 35.0), (21.2, 35.0)]
        self.assertEqual(body["sketches"][0]["outer"], [("line", a, b) for a, b in zip(points, points[1:])])
        [(_, center, radius, _)] = bolts["sketches"][0]["outer"]
        self.assertAlmostEqual(center[0], 22.5 * sqrt(3), 12)
        self.assertEqual((center[1], radius), (22.5, 5.5))
        self.assertEqual(bolts["sketches"][4]["outer"], [("circle", (0.0, -45.0), 5.5, 1.0)])
        self.assertEqual(edge["edges"], [{"type": "through", "point": (60.0, 0.0, 15.0)}])

    def test_turned_lever(self):
        doc = example("turned-lever")
        arm = design(doc)[0]["sketches"][0]
        self.assertEqual(arm["outer"], [
            ("line", (0.0, -14.0), (90.0, -14.0)), ("arc", (90.0, -14.0), (90.0, 14.0), (90.0, 0.0), 1.0, 14.0),
            ("line", (90.0, 14.0), (0.0, 14.0)), ("arc", (0.0, 14.0), (0.0, -14.0), (0.0, 0.0), 1.0, 14.0)])
        self.assertEqual(arm["holes"][0][1], ("arc", (90.0, 4.5), (90.0, -4.5), (90.0, 0.0), -1.0, 4.5))
        self.assertEqual([step["id"] for step in design(doc, ["oil-hole"])], ["arm", "boss", "oil", "square"])
        self.assertEqual([step["id"] for step in design(doc, ["no-boss"])], ["arm", "square"])
        self.assertEqual(design(doc, ["lower-boss"])[1]["to"], 12.0)  # 8 + (20 - 8) / 3
        change(doc, "dimensions lean value", 45)
        self.assertEqual(design(doc)[2]["sketches"][0]["x"], (0.0, 1.0, 0.0))

    def test_a_direction_in_a_design_has_any_length(self):
        doc = plate()
        change(doc, "steps 1 sketch frame", {"origin": [1, 2, 3], "x": [0, 2, 0], "y": [0, 0, 0.1]})
        axis = {"point": [4, 5], "direction": [3, 4]}
        doc["steps"][1].update({"type": "revolve", "axis": axis, "from": -90, "to": 60})
        change(doc, "steps 2 edges 0", {"type": "parallel", "direction": [0, 0, "side"]})
        _, turned, corner = design(doc)
        self.assertEqual(turned["axis"], {"origin": (1.0, 6.0, 8.0), "direction": (0.0, 0.6, 0.8)})
        self.assertEqual((turned["from"], turned["to"]), (-pi / 2, 1.047197551196597746154))
        self.assertEqual(corner["edges"], [{"type": "parallel", "direction": (0.0, 0.0, 1.0)}])
        change(doc, "steps 1 to", 270)
        self.assertEqual(design(doc)[1]["to"], 3 * pi / 2)
        change(doc, "steps 1 to", "270 - 1 / 10000000")
        self.assertRaisesRegex(ValueError, "almost a whole turn", design, doc)

    def test_edits_follow_each_other(self):
        doc = plate()
        change(doc, "edits 0 change", {"hole": "side / 5", "side": "side + hole"})  # From the sizes before: 8, 46.
        self.assertEqual(design(doc, ["bigger-hole"])[1]["sketches"][0]["outer"], [("circle", (23.0, 23.0), 4.0, 1.0)])
        extra = [doc["steps"][1] | {"id": name, "after": "plate"} for name in ("one", "two")]
        doc["edits"].append({"id": "more", "add": extra})
        self.assertEqual([step["id"] for step in design(doc, ["no-hole", "more"])], ["plate", "two", "one", "corner"])

    def test_history_with_arcs_and_a_revolve(self):
        doc = plate_history()
        arcs = [{"type": "arc", "start": a, "end": b, "center": [20, 20], "radius": 5, "ccw": False}
                for a, b in [([25, 20], [15, 20]), ([15, 20], [25, 20])]]
        change(doc, "features 1 profiles 0 profile holes", [{"segments": arcs}])
        doc["features"][1].update({"type": "revolve", "to": 1.5, "axis": {"origin": [0, 1, 0], "direction": [1, 0, 0]}})
        step = history(doc)[1]
        self.assertEqual((step["from"], step["to"]), (-1.0, 1.5))
        self.assertEqual(step["axis"], {"origin": (0.0, 1.0, 0.0), "direction": (1.0, 0.0, 0.0)})
        self.assertEqual(step["sketches"][0]["holes"], [[("arc", (25.0, 20.0), (15.0, 20.0), (20.0, 20.0), -1.0, 5.0),
                                                         ("arc", (15.0, 20.0), (25.0, 20.0), (20.0, 20.0), -1.0, 5.0)]])
        change(doc, "features 1 profiles 0 profile holes 0 segments 0 radius", 6)
        self.assertRaisesRegex(ValueError, "radius", history, doc)

    def test_a_history_keeps_what_it_says_twice(self):
        doc = plate_history()
        frame, outer = (doc["features"][1]["profiles"][0][name] for name in ("frame", "profile"))
        frame["z"] = [0, 1e-7, 1]
        outer["outer"]["segments"][0]["ccw"] = False
        arc = {"type": "arc", "start": [25, 20], "end": [15, 20], "center": [20, 20], "radius": 5.0000001, "ccw": True}
        outer["holes"] = [{"segments": [arc, {"type": "line", "start": [15, 20], "end": [25, 20]}]}]
        [sketch] = history(doc)[1]["sketches"]
        self.assertEqual(sketch["z"], (0.0, 1e-7, 1.0))
        self.assertEqual(sketch["outer"], [("circle", (20.0, 20.0), 3.0, -1.0)])
        self.assertEqual(sketch["holes"][0][0][4:], (1.0, 5.0000001))

    def test_an_outline_goes_the_way_a_history_wants(self):
        def path(*parts):
            return {"path": [{"to": list(to)} | ({"center": list(more[0]), "turn": more[1]} if more else {})
                             for to, *more in parts]}

        # Each is drawn to the right. The second is less than half a circle, the third two flat arcs 0.0001 mm apart, and
        # the last lies under an arc, so that the lines between its ends alone go to the left.
        for shape in [path(((0, 0),), ((0, 9),), ((9, 9),)), path(((0, 0),), ((8, 0),), ((0, 0), (4, 3), "right")),
                      path(((0, 0), (5, -100000), "left"), ((10, 0), (5, -50000), "right")),
                      path(((0, 0),), ((8, 0), (4, 3), "right"), ((4, 1),))]:
            with self.subTest(shape):
                doc = plate()
                change(doc, "steps 1 sketch regions 0", {"outer": shape, "holes": [shape]})
                [sketch] = design(doc)[1]["sketches"]
                [hole] = sketch["holes"]
                ends = [tuple(map(float, part["to"])) for part in shape["path"]]
                centers = [tuple(map(float, part["center"])) for part in shape["path"] if "center" in part]
                self.assertEqual([part[2] for part in hole], ends)
                self.assertEqual([part[3] for part in hole if part[0] == "arc"], centers)
                self.assertEqual(sketch["outer"], [("line", b, a) if form == "line" else ("arc", b, a, more[0], -more[1], more[2])
                                                   for form, a, b, *more in hole[::-1]])
        circle = {"circle": {"center": [0, 0], "diameter": 6}}
        change(doc, "steps 1 sketch regions 0", {"outer": circle, "holes": [circle]})
        [sketch] = design(doc)[1]["sketches"]
        self.assertEqual((sketch["outer"], sketch["holes"]),
                         ([("circle", (0.0, 0.0), 3.0, 1.0)], [[("circle", (0.0, 0.0), 3.0, -1.0)]]))

    def test_errors_in_a_design(self):
        curve = {"path": [{"to": [0, 0]}, {"to": [9, 0], "center": [4, 0], "turn": "left"}]}
        for path, value, message in [
                ("purpose", None, "'purpose' is missing"), ("format", "lupabench.design/2", "one of"),
                ("steps 0 colour", "red", "step 'plate': the field 'colour' is not known"),
                ("steps 0 type", "twist", "one of"),
                ("steps 2 needs", None, "'needs' is missing"), ("steps 2 needs", ["hole"], "no such step before it"),
                ("steps 0 to", "wide", "'wide' is not defined"), ("steps 0 to", True, "not a number"),
                ("steps 0 to", float("nan"), "not a number"), ("steps 0 operation", "cut", "has to be 'new'"),
                ("steps 1 operation", "new", "has to be 'new'"), ("steps 1 id", "plate", "two steps"),
                ("steps 0 sketch regions", [], "empty"), ("steps 0 sketch regions 0 outer", curve, "equally far"),
                ("steps 0 sketch regions 0 outer", {"path": [{"to": [0, 0], "turn": "left"}]}, "'center' is missing"),
                ("steps 0 sketch frame y", [1, 1, 0], "right angle"),
                ("steps 0 sketch frame x", [0, 0, 0], "no length"),
                ("steps 2 edges 0", {"type": "all", "point": [0, 0, 0]}, "'point' is not known"),
                ("dimensions side value", "40", "not a number"), ("limits 0", "side", "compare two"),
                ("limits 0", "hole < width", "'width' is not defined"), ("edits 0 change", None, "does not change"),
                ("edits 0 colour", 1, "not known"), ("edits 1 id", "bigger-hole", "two edits")]:
            with self.subTest(path=path, value=value):
                doc = plate()
                change(doc, path, value)
                self.assertRaisesRegex(ValueError, message, design, doc)

    def test_errors_in_an_edit(self):
        step = plate()["steps"][1] | {"after": "plate"}
        self.assertRaisesRegex(ValueError, "no edit 'taller'", design, plate(), ["taller"])
        self.assertRaisesRegex(ValueError, "edit 'no-hole': there is no step", design, plate(), ["no-hole", "no-hole"])
        lost = step | {"id": "new", "needs": ["screw"]}
        for edit, message in [
                ({"remove": ["plate"]}, "step 'screw': it needs 'plate'"),
                ({"remove": ["screw"], "add": [lost]}, "step 'new': it needs 'screw'"),
                ({"remove": ["plate"], "add": [step]}, "no step 'plate'"), ({"add": [step]}, "two steps"),
                ({"add": [plate()["steps"][1]]}, "'after'"), ({"change": {"width": 3}}, "no dimension 'width'")]:
            with self.subTest(edit=edit):
                self.assertRaisesRegex(ValueError, message, design, plate() | {"edits": [{"id": "e"} | edit]}, ["e"])

    def test_errors_in_a_history(self):
        for path, value, message in [
                ("format", "lupabench.history/1", "feature 3: it should be one of extrude"),
                ("features 0 name", None, "'name' is missing"), ("features 0 to", "5", "not a number"),
                ("features 0 to", 10**400, "not a number"), ("features 0 profiles 0 frame x", [2, 0, 0], "length 1"),
                ("features 0 profiles 0 frame z", [0, 0, -1], "x × y"),
                ("features 0 profiles 0 profile outer segments 1 start", [40, 1], "starts elsewhere"),
                ("features 1 profiles 0 profile outer segments 0 ccw", 1, "true or false"),
                ("features 0", {"type": "chamfer", "name": "x", "distance": 1, "edges": []}, "nothing before it")]:
            with self.subTest(path=path, value=value):
                doc = plate_history()
                change(doc, path, value)
                self.assertRaisesRegex(ValueError, message, history, doc)

    def test_repeats_and_shells_read_alike(self):
        doc, twin = plate(), plate_history()
        doc["steps"] += [
            {"id": "row", "type": "linear_pattern", "of": ["corner", "screw"],
             "along": [{"step": ["side / 4", 0, 0], "count": "hole / 2"}, {"step": [0, 0.1, 0], "count": 2}]},
            {"id": "ring", "type": "circular_pattern", "of": ["row", "screw"], "count": 4, "angle": -90,
             "axis": {"point": ["side", 0, 1], "direction": [0, 0, -5]}},
            {"id": "twin", "type": "mirror", "of": "body", "plane": {"point": [0, "side", 0], "normal": [3, 4, 0]}},
            {"id": "hollow", "type": "shell", "needs": ["plate"], "thickness": "hole / 4",
             "open": [{"type": "extreme", "direction": [0, 0, 2]}, {"type": "through", "point": [20, 0, 1]}]}]
        twin["format"] = "lupabench.history/3"
        names = lambda *names: {"type": "features", "names": [*names]}
        twin["features"] += [
            {"type": "linear_pattern", "name": "d", "of": names("b", "c"),
             "along": [{"step": [10, 0, 0], "count": 3}, {"step": [0, 0.1, 0], "count": 2}]},
            {"type": "circular_pattern", "name": "e", "of": names("d", "b"), "count": 4, "angle": -pi / 2,
             "axis": {"origin": [40, 0, 1], "direction": [0, 0, -1]}},
            {"type": "mirror", "name": "f", "of": {"type": "body"}, "plane": {"origin": [0, 40, 0], "normal": [0.6, 0.8, 0]}},
            {"type": "shell", "name": "g", "thickness": 1.5,
             "open": [{"type": "extreme", "direction": [0, 0, 1]}, {"type": "through", "point": [20, 0, 1]}]}]
        wanted = [
            {"id": "row", "type": "linear_pattern", "of": (1, 2),
             "along": [{"step": (10.0, 0.0, 0.0), "count": 3}, {"step": (0.0, 0.1, 0.0), "count": 2}]},
            {"id": "ring", "type": "circular_pattern", "of": (1, 3),
             "axis": {"origin": (40.0, 0.0, 1.0), "direction": (0.0, 0.0, -1.0)}, "angle": -pi / 2, "count": 4},
            {"id": "twin", "type": "mirror", "of": "body", "plane": {"origin": (0.0, 40.0, 0.0), "normal": (0.6, 0.8, 0.0)}},
            {"id": "hollow", "type": "shell", "thickness": 1.5,
             "open": [{"type": "extreme", "direction": (0.0, 0.0, 1.0)}, {"type": "through", "point": (20.0, 0.0, 1.0)}]}]
        self.assertEqual(design(doc)[3:], wanted)
        self.assertEqual(history(twin)[3:], [step | {"id": str(n)} for n, step in enumerate(wanted, 4)])
        # An edit takes away what a pattern copies, whether its `needs` name it or not.
        self.assertRaisesRegex(ValueError, "step 'row': it copies 'screw'", design, doc, ["no-hole"])
        self.assertEqual(design(doc, ["bigger-hole"])[3]["along"][0]["count"], 4)
        twin["format"] = "lupabench.history/2"
        self.assertRaisesRegex(ValueError, "feature 4: it should be one of", history, twin)

    def test_errors_in_repeats_and_shells(self):
        row = {"id": "row", "type": "linear_pattern", "of": ["screw"], "along": [{"step": [10, 0, 0], "count": 3}]}
        ring = {"id": "ring", "type": "circular_pattern", "of": "body", "angle": 90, "count": 4,
                "axis": {"point": [0, 0, 0], "direction": [0, 0, 1]}}
        twin = {"id": "twin", "type": "mirror", "of": "body", "plane": {"point": [0, 0, 0], "normal": [1, 0, 0]}}
        hollow = {"id": "hollow", "type": "shell", "needs": ["plate"], "thickness": 1, "open": []}
        whole = "359.999999 / 3"
        for step, path, value, message in [
                (row, "of", [], "empty"), (row, "of", "screw", "'of' is"), (row, "of", ["row"], "no such step"),
                (row, "of", ["screw", "screw"], "twice"), (row, "of 0", "within", "intersects"), (row, "of 0", "edges", "with a point"),
                (row, "of 0", "all", "whole body"), (row, "of 0", "skin", "shell"),
                (row, "along", [], "one or two"), (row, "along", row["along"] * 3, "one or two"),
                (row, "along 0 count", 1, "2 or more"), (row, "along 0 count", 2.5, "whole number"),
                (row, "along 0 count", 10001, ""), (row, "along 0", {"step": [9, 0, 0], "count": 10002}, "more than 10000 copies"),
                (row, "along 0 step", [1e-6, 0, 0], ""), (row, "along 0 step", [9.9e-7, 0, 0], "too short"),
                (row, "along 0 step", [0, 0, 0], "no length"), (row, "along 0 step", [50000, 0, 0], ""),
                (row, "along 0 step", [0, -50000.1, 0], "further than"),
                (row, "along", [{"step": [1, 0, 0], "count": 2}, {"step": [-2, 0, 0], "count": 2}], "parallel"),
                (row, "along", [{"step": [1, 0, 0], "count": 2}, {"step": [1, 1.1e-6, 0], "count": 2}], ""),
                (row, "along", [{"step": [1, 0, 0], "count": 2}, {"step": [1, 9e-7, 0], "count": 2}], "almost parallel"),
                (ring, "angle", 0, "too small"), (ring, "angle", -120, "whole turn"), (ring, "angle", whole, ""),
                (ring, "count", 5, "whole turn"), (ring, "axis direction", [0, 0, 0], "no length"),
                (twin, "plane normal", [0, 0, 0], "no length"), (twin, "plane point", [0, 0, 100001], "further than"),
                (twin, "plane", None, "'plane' is missing"),
                (hollow, "needs", None, "'needs' is missing"), (hollow, "open", None, "'open' is missing"),
                (hollow, "thickness", 0, "a thickness"), (hollow, "thickness", 9e-7, "a thickness"), (hollow, "thickness", 1e-6, ""),
                (hollow, "open", [{"type": "all"}], "one of")]:
            with self.subTest(step["id"], path=path, value=value):
                doc, step = plate(), deepcopy(step)
                change(step, path, value)
                more = [doc["steps"][1] | {"id": "within", "operation": "intersect"},
                        doc["steps"][2] | {"id": "edges", "edges": [{"type": "all"}]}, twin | {"id": "all"}, hollow | {"id": "skin"}]
                doc["steps"] += [one for one in more if one["id"] in step.get("of", [])] + [step]
                if message:
                    self.assertRaisesRegex(ValueError, message, design, doc)
                else:
                    self.assertEqual(design(doc)[-1]["id"], step["id"])

    def test_errors_in_a_history_of_repeats(self):
        row = {"type": "linear_pattern", "name": "d", "of": {"type": "features", "names": ["b"]},
               "along": [{"step": [10, 0, 0], "count": 3}]}
        ring = {"type": "circular_pattern", "name": "d", "of": {"type": "body"}, "angle": 1, "count": 6,
                "axis": {"origin": [0, 0, 0], "direction": [0, 0, 1]}}
        for feature, path, value, message in [
                (row, "of names", ["z"], "no such step"), (row, "of names", ["b", "b"], "twice"), (row, "of names", [], "empty"),
                (row, "of type", "body", "'names' is not known"), (row, "along 0 count", 1, "2 or more"),
                (row, "along 0 step", [0, 0, 0], "no length"), (ring, "count", 7, ""), (ring, "count", 8, "whole turn"),
                (row, "along 0 count", 10001, ""), (row, "along 0 count", 10002, "more than 10000 copies"),
                # The same bounds as in the harness, with a test on both sides there too.
                (row, "along", [{"step": [1, 0, 0], "count": 2}, {"step": [2, 4e-9, 0], "count": 2}], ""),
                (row, "along", [{"step": [1, 0, 0], "count": 2}, {"step": [2, 1e-9, 0], "count": 2}], "parallel"),
                (ring, "angle", (2 * pi - 2e-9) / 5, ""),
                (ring, "angle", (2 * pi - 5e-10) / 5, "whole turn"),
                (ring, "angle", 0, "angle is zero"), (ring, "axis direction", [0, 0, 2], "length 1")]:
            with self.subTest(feature["type"], path=path, value=value):
                doc, feature = plate_history() | {"format": "lupabench.history/3"}, deepcopy(feature)
                change(feature, path, value)
                doc["features"].append(feature)
                if message:
                    self.assertRaisesRegex(ValueError, message, history, doc)
                else:
                    self.assertEqual(len(history(doc)), 4)
        # A name that two features share is no use to a pattern, and does no harm otherwise.
        doc = plate_history() | {"format": "lupabench.history/3"}
        doc["features"][0]["name"] = "b"
        self.assertEqual(len(history(doc)), 3)
        doc["features"].append(row)
        self.assertRaisesRegex(ValueError, "more than one step", history, doc)

    def test_how_copies_are_counted(self):
        """Each of the body counts once for every extrusion in it, with those that were copied before."""
        doc = plate()
        whole = {"type": "linear_pattern", "of": "body", "along": [{"step": [0, 0, 100], "count": 26}]}
        # The row makes 2 cuts. Then there are 4 extrusions, and 25 copies of them. Then there are 104, and 95 copies are 9880.
        row = {"id": "row", "type": "linear_pattern", "of": ["screw", "corner"], "along": [{"step": [0, 9, 0], "count": 3}]}
        doc["steps"] += [row, whole | {"id": "all"}, whole | {"id": "more", "along": [{"step": [100, 0, 0], "count": 96}]}]
        self.assertEqual(len(design(doc)), 6)
        doc["steps"][-1]["along"][0]["count"] = 97
        self.assertRaisesRegex(ValueError, "step 'more': it makes more than 10000 copies", design, doc)

    def test_the_new_steps_read_alike(self):
        """Sweeps, lofts, extrusions up to a face, unequal chamfers and drafts. All numbers were worked out by hand."""
        doc, twin = plate(), plate_history()
        ground = doc["steps"][0]["sketch"]["frame"]
        square = lambda low, high: {"rectangle": {"from": [low, low], "to": [high, high]}}
        up = lambda z, outer, *holes: {"frame": ground | {"origin": [0, 0, z]}, "regions": [{"outer": outer, "holes": [*holes]}]}
        faces = [{"type": "extreme", "direction": [0, 0, 3]}]
        doc["steps"] += [
            {"id": "pipe", "type": "sweep", "operation": "join", "route": [
                {"at": [0, 0, 0]}, {"at": [0, 0, "side + 20"], "bend": "side / 2"}, {"at": [50, 0, 60]}, {"at": [50, 30, 60]}],
             "sketch": up(0, {"circle": {"center": [1, 0], "diameter": "hole"}})},
            {"id": "cup", "type": "loft", "operation": "cut", "sections": [
                up(0, square(-10, 10), square(-1, 1)), up(5, square(-6, "hole"), square(-2, 2))]},
            {"id": "tip", "type": "loft", "operation": "join", "sections": [{"point": [0, 0, "-side"]}, up(0, square(-1, 1))]},
            {"id": "pin", "type": "extrude_to_face", "operation": "join", "needs": ["plate"], "from": "hole / 4", "face": faces[0],
             "sketch": up(-20, square(0, 2))},
            {"id": "lead", "type": "unequal_chamfer", "needs": ["plate"], "distance": 3, "other": 1.5, "faces": faces, "edges": [{"type": "all"}]},
            {"id": "seat", "type": "unequal_chamfer", "needs": ["plate"], "distance": 3, "angle": 30, "faces": faces, "edges": [{"type": "all"}]},
            {"id": "lean", "type": "draft", "needs": ["plate"], "angle": "0 - hole / 2",
             "plane": {"point": [0, 0, 5], "normal": [0, 3, 4]}, "faces": [{"type": "through", "point": ["side", 1, 2.5]}]}]

        def frame(z):
            return {"origin": [0, 0, z], "x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1]}

        def loop(low, high, hole=False):
            spots = [[low, low], [high, low], [high, high], [low, high]]
            if hole:
                spots = [spots[0], *spots[:0:-1]]
            return {"segments": [{"type": "line", "start": a, "end": b} for a, b in zip(spots, spots[1:] + spots[:1])]}

        def profile(z, outer, *holes):
            return {"frame": frame(z), "profile": {"outer": outer, "holes": [*holes]}}

        round_ = {"segments": [{"type": "circle", "center": [1, 0], "radius": 3, "ccw": True}]}
        top = [{"type": "extreme", "direction": [0, 0, 1]}]
        twin["format"] = "lupabench.history/3"
        twin["features"] += [
            {"type": "sweep", "name": "d", "operation": "join", "profiles": [profile(0, round_)], "path": [
                {"type": "line", "start": [0, 0, 0], "end": [0, 0, 40]},
                {"type": "arc", "start": [0, 0, 40], "end": [20, 0, 60], "center": [20, 0, 40], "normal": [0, 1, 0]},
                {"type": "line", "start": [20, 0, 60], "end": [50, 0, 60]}, {"type": "line", "start": [50, 0, 60], "end": [50, 30, 60]}]},
            {"type": "loft", "name": "e", "operation": "cut", "sections": [
                profile(0, loop(-10, 10), loop(-1, 1, True)), profile(5, loop(-6, 6), loop(-2, 2, True))]},
            {"type": "loft", "name": "f", "operation": "join", "sections": [{"point": [0, 0, -40]}, profile(0, loop(-1, 1))]},
            {"type": "extrude_to_face", "name": "g", "operation": "join", "from": 1.5, "face": top[0], "profiles": [profile(-20, loop(0, 2))]},
            {"type": "unequal_chamfer", "name": "h", "distance": 3, "other": 1.5, "faces": top, "edges": [{"type": "all"}]},
            {"type": "unequal_chamfer", "name": "i", "distance": 3, "angle": 0.5235987755982989, "faces": top, "edges": [{"type": "all"}]},
            {"type": "draft", "name": "j", "angle": -0.05235987755982989, "plane": {"origin": [0, 0, 5], "normal": [0, 0.6, 0.8]},
             "faces": [{"type": "through", "point": [40, 1, 2.5]}]}]
        ours, theirs = design(doc)[3:], history(twin)[3:]
        self.assertEqual([step | {"id": str(n)} for n, step in enumerate(ours, 4)], theirs)

        sweep, cup, tip, pin, lead, seat, lean = ours
        self.assertEqual(sweep["path"], [
            ("line", (0.0, 0.0, 0.0), (0.0, 0.0, 40.0)), ("arc", (0.0, 0.0, 40.0), (20.0, 0.0, 60.0), (20.0, 0.0, 40.0), (0.0, 1.0, 0.0)),
            ("line", (20.0, 0.0, 60.0), (50.0, 0.0, 60.0)), ("line", (50.0, 0.0, 60.0), (50.0, 30.0, 60.0))])
        self.assertEqual(sweep["sketches"][0]["outer"], [("circle", (1.0, 0.0), 3.0, 1.0)])
        self.assertEqual([one["origin"] for one in cup["sections"]], [(0.0, 0.0, 0.0), (0.0, 0.0, 5.0)])
        self.assertEqual([len(one["holes"]) for one in cup["sections"]], [1, 1])
        self.assertEqual(tip["sections"][0], {"point": (0.0, 0.0, -40.0)})
        self.assertEqual((pin["from"], pin["face"]), (1.5, {"type": "extreme", "direction": (0.0, 0.0, 1.0)}))
        self.assertEqual((lead["distance"], lead["other"]), (3.0, 1.5))
        self.assertEqual((seat["distance"], seat["angle"]), (3.0, 0.5235987755982989))
        self.assertEqual((lean["angle"], lean["plane"]), (-0.05235987755982989, {"origin": (0.0, 0.0, 5.0), "normal": (0.0, 0.6, 0.8)}))
        # Older formats do not know them.
        twin["format"] = "lupabench.history/2"
        self.assertRaisesRegex(ValueError, "feature 4: it should be one of", history, twin)

    def test_an_arc_that_does_not_end_at_round_numbers(self):
        """A bend of 10 where a route turns by 60 degrees takes 10 tan 30 from both lines."""
        doc = plate()
        doc["steps"].append(self.sweep([[0, 0, 0], [0, 0, 20, 10], ["30 * cos(30)", 0, 35]]))
        [_, arc, _] = design(doc)[-1]["path"]
        cut = 10 / sqrt(3)
        for p, q in zip(arc[1:], [(0, 0, 20 - cut), (5, 0, 20 + cut / 2), (10, 0, 20 - cut), (0, 1, 0)]):
            for a, b in zip(p, q):
                self.assertAlmostEqual(a, b, delta=1e-14)

    @staticmethod
    def sweep(stops, outer=None, **more):
        route = [{"at": stop[:3]} | ({"bend": stop[3]} if len(stop) > 3 else {}) for stop in stops]
        sketch = {"frame": {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0]},
                  "regions": [{"outer": outer or {"circle": {"center": [0, 0], "diameter": 4}}}]}
        return {"id": "pipe", "type": "sweep", "operation": "join", "route": route, "sketch": sketch} | more

    def test_where_an_outline_starts(self):
        """In a loft the parts match from the first on, so the reader keeps which one it is, also when an outline was drawn the other way."""
        corners = [[5, -5], [5, 5], [-5, 5], [-5, -5]]
        ends = lambda spots: {"path": [{"to": spot} for spot in spots]}

        def read(outer):
            doc = plate()
            frame = doc["steps"][0]["sketch"]["frame"]
            doc["steps"].append({"id": "loft", "type": "loft", "operation": "join", "sections": [
                {"frame": frame | {"origin": [0, 0, z]}, "regions": [{"outer": one}]}
                for z, one in ((0, {"rectangle": {"from": [-5, -5], "to": [5, 5]}}), (9, outer))]})
            return [part[1] for part in design(doc)[-1]["sections"][1]["outer"]]

        plain = [(-5.0, -5.0), (5.0, -5.0), (5.0, 5.0), (-5.0, 5.0)]
        self.assertEqual(read(ends(corners)), plain)
        self.assertEqual(read(ends(corners[1:] + corners[:1])), plain[1:] + plain[:1])
        # It starts where the last part ends, whichever way it goes round.
        self.assertEqual(read(ends([[-5, 5], [5, 5], [5, -5], [-5, -5]])), plain)

    def test_errors_in_sweeps(self):
        square = [[0, 0, 0], [0, 0, 40], [40, 0, 40], [40, 0, 0]]
        for stops, more, message in [
                ([[0, 0, 0], [0, 0, 9]], {}, ""), ([[0, 0, 0]], {}, "2 to 100 points"), ([[0, 0, k] for k in range(101)], {}, "2 to 100"),
                ([[0, 0, 0, 5], [0, 0, 9]], {}, "no 'bend'"), ([[0, 0, 0], [0, 0, 9, 5]], {}, "no 'bend'"),
                ([[0, 0, 0], [0, 0, 40, 3], [40, 0, 40]], {}, ""), ([[0, 0, 0], [0, 0, 40, 0.09], [40, 0, 40]], {}, "from 0.1"),
                # The pipe has a radius of 2, so a bend of 2 leaves nothing on the inside.
                ([[0, 0, 0], [0, 0, 40, 2], [40, 0, 40]], {}, "axis of an arc"), ([[0, 0, 0], [0, 0, 40, 2.00001], [40, 0, 40]], {}, ""),
                ([[0, 0, 0], [0, 0, 0], [0, 0, 9]], {}, "too close"), ([[0, 0, 0], [0, 0, 100001]], {}, "further than"),
                ([[0, 0, 0], [0, 0, 40, 41], [40, 0, 40]], {}, "too little is left of line 1"),
                # Two bends that take all of the line between them, and a bend that leaves nothing for a sharp corner.
                ([[0, 0, 0], [0, 0, 40, 20], [40, 0, 40, 20], [40, 0, 80]], {}, ""),
                ([[0, 0, 0], [0, 0, 40, 20], [40, 0, 40, 19.95], [40, 0, 80]], {}, "too little is left of line 2"),
                ([[0, 0, 0], [0, 0, 40, 20], [40, 0, 40, 19.9], [40, 0, 80]], {}, ""),
                ([[0, 0, 0], [0, 0, 60, 40], [40, 0, 60], [40, 0, 90]], {}, "too little is left of line 2"),
                # A sharp corner cuts 2 from each line at a right angle, and nothing where the route goes straight on.
                ([[0, 0, 0], [0, 0, 2], [40, 0, 2]], {}, "too short for its corners"), ([[0, 0, 0], [0, 0, 2.1], [40, 0, 2.1]], {}, ""),
                ([[0, 0, 0], [0, 0, 1], [0, 0, 2]], {}, ""), ([[0, 0, 0], [0, 0, 40], [0, 5, 0]], {}, "more than 170"),
                ([[0, 0, 0], [0, 0, 40], [0, 1e-9, 80]], {}, "almost nothing"),
                ([[1, 0, 1], [1, 0, 9]], {}, "plane of the sketch"), ([[1, 0, 0], [1, 0, 9]], {}, ""),
                ([[0, 0, 0], [0, 0, -9]], {}, "along the first line"), ([[0, 0, 0], [0, 1, 9]], {}, "along the first line"),
                (square, {"closed": True}, ""), ([*square, [20, 1, 0]], {"closed": True}, "one plane"),
                ([*square[:3], [40, 0, 0, 5]], {"closed": True}, ""), (square, {"closed": 1}, "true or false")]:
            with self.subTest(stops=stops[:5], more=more):
                doc = plate()
                doc["steps"].append(self.sweep(stops, **more))
                if message:
                    self.assertRaisesRegex(ValueError, message, design, doc)
                else:
                    self.assertGreater(len(design(doc)[-1]["path"]), 0)

    def test_errors_in_the_other_new_steps(self):
        frame = {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0]}
        square = {"rectangle": {"from": [-5, -5], "to": [5, 5]}}
        flat = lambda z, outer=square, **more: {"frame": frame | {"origin": [0, 0, z]}, "regions": [{"outer": outer} | more]}
        loft = {"id": "x", "type": "loft", "operation": "join", "sections": [flat(0), flat(9)]}
        top = {"type": "extreme", "direction": [0, 0, 1]}
        pin = {"id": "x", "type": "extrude_to_face", "operation": "join", "needs": ["plate"], "from": 0, "face": top, "sketch": flat(0)}
        cut = {"id": "x", "type": "unequal_chamfer", "needs": ["plate"], "distance": 1, "other": 2, "faces": [top], "edges": [{"type": "all"}]}
        slope = {name: value for name, value in cut.items() if name != "other"} | {"angle": 30}
        lean = {"id": "x", "type": "draft", "needs": ["plate"], "angle": 3, "plane": {"point": [0, 0, 0], "normal": [0, 0, 1]},
                "faces": [{"type": "through", "point": [0, 1, 1]}]}
        circle, point = {"circle": {"center": [0, 0], "diameter": 4}}, {"point": [0, 0, 9]}
        bow = lambda *spot: {"path": [{"to": [-3, 0]}, {"to": [3, 0], "center": [0, *spot], "turn": "left"}]}
        for step, path, value, message in [
                (loft, "sections", [flat(0)], "2 to 100"), (loft, "sections 1", point, ""), (loft, "sections 0", {"point": [0, 0, -1]}, ""),
                (loft, "sections", [flat(0), point, flat(12)], "first or the last"), (loft, "sections", [{"point": [0, 0, 0]}, point], "no point"),
                (loft, "sections 1", flat(0), "in front"), (loft, "sections 1", flat(-1), "in front"), (loft, "sections 1", flat(1e-6), ""),
                (loft, "sections 1", flat(9e-7), "in front"), (loft, "sections 1", flat(9, circle), "a line matches|different numbers"),
                (loft, "sections 1", flat(9, {"path": [{"to": [1, 0]}, {"to": [0, 1]}, {"to": [0, 0]}]}), "different numbers of parts"),
                (loft, "sections 1", flat(9, holes=[circle]), "different numbers of holes"),
                (loft, "sections", [flat(0, holes=[circle]), point], "has holes"),
                (loft, "sections", [flat(0, bow(0)), flat(9, bow(0))], ""), (loft, "sections", [flat(0, bow(0)), flat(9, bow(4))], "another angle"),
                # The second leans until its plane goes through the first. That is at 9 mm for 5, so at a slope of 1.8.
                (loft, "sections 1 frame x", [1, 0, 1.7], ""), (loft, "sections 1 frame x", [1, 0, 1.9], "in front"),
                (loft, "sections 1 frame x", [0, 0, 1], "in front"),
                (loft, "sections 1 regions", [flat(0)["regions"][0]] * 2, "one region"),
                (pin, "needs", [], "whose face"), (pin, "from", 100001, "further than"), (pin, "face", {"type": "all"}, "should be one of"),
                (pin, "to", 5, "not known"), (cut, "needs", [], "whose edges"), (cut, "other", 0, "from 0.000001"), (cut, "other", 1e-6, ""),
                (cut, "distance", 100001, "from 0.000001"), (cut, "angle", 30, "either 'other' or 'angle'"), (cut, "other", None, "either"),
                (cut, "faces", [], "empty"), (slope, "angle", 0, "half a turn"), (slope, "angle", 180, "half a turn"),
                (slope, "angle", 1e-6, ""), (slope, "angle", "180 - 0.000001", ""), (slope, "angle", "180 - 0.0000009", "half a turn"),
                (lean, "needs", [], "whose walls"), (lean, "angle", 0, "above zero"), (lean, "angle", 90, "below 90"), (lean, "angle", -89, ""),
                (lean, "angle", "0.000001 - 90", ""), (lean, "faces", [], "empty"), (lean, "plane normal", [0, 0, 0], "no length")]:
            with self.subTest(step["type"], path=path, value=value):
                doc, step = plate(), deepcopy(step)
                change(step, path, value)
                doc["steps"].append(step)
                if message:
                    self.assertRaisesRegex(ValueError, message, design, doc)
                else:
                    self.assertEqual(len(design(doc)), 4)

    def test_errors_in_a_history_of_the_new_steps(self):
        frame = lambda z: {"origin": [0, 0, z], "x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1]}
        round_ = lambda z: {"frame": frame(z), "profile": {"holes": [], "outer": {"segments": [
            {"type": "circle", "center": [0, 0], "radius": 2, "ccw": True}]}}}
        sweep = {"type": "sweep", "name": "d", "operation": "join", "profiles": [round_(0)], "path": [
            {"type": "line", "start": [0, 0, 0], "end": [0, 0, 40]},
            {"type": "arc", "start": [0, 0, 40], "end": [20, 0, 60], "center": [20, 0, 40], "normal": [0, 1, 0]},
            {"type": "line", "start": [20, 0, 60], "end": [50, 0, 60]}]}
        loft = {"type": "loft", "name": "d", "operation": "join", "sections": [round_(0), round_(5)]}
        top = {"type": "extreme", "direction": [0, 0, 1]}
        cut = {"type": "unequal_chamfer", "name": "d", "distance": 1, "other": 2, "faces": [top], "edges": [{"type": "all"}]}
        lean = {"type": "draft", "name": "d", "angle": 0.1, "plane": {"origin": [0, 0, 0], "normal": [0, 0, 1]}, "faces": [top]}
        pin = {"type": "extrude_to_face", "name": "d", "operation": "join", "from": 0, "face": top, "profiles": [round_(0)]}
        for feature, path, value, message in [
                (sweep, "path", [], "empty"), (sweep, "path 2 start", [20, 0, 61], "starts elsewhere"),
                (sweep, "path 1 normal", [0, 2, 0], "length 1"), (sweep, "path 1 normal", [0, -1, 0], "smoothly"),
                (sweep, "path 1 center", [21, 0, 40], "equally far"), (sweep, "path 1 center", [20, 1, 40], "not in its plane"),
                (sweep, "path 2 end", [20, 0, 60], "no length"), (sweep, "path 2 end", [20, 0, 90], "smoothly"),
                (sweep, "path 0 start", [0, 0, 1], "plane of the sketch"),
                (sweep, "profiles 0 profile outer segments 0 radius", 20.1, "axis of an arc"),
                (sweep, "profiles 0 profile outer segments 0 radius", 20, ""),
                (sweep, "path", [{"type": "line", "start": [0, 0, 0], "end": [0, 9, 0]}], "along its z"),
                (sweep, "closed", True, "not known"), (loft, "sections", [round_(0)], "two sections"),
                (loft, "sections 1", round_(-5), "in front"), (loft, "sections 1", {"point": [0, 0, 5]}, ""),
                (cut, "angle", 1, "either"), (cut, "other", None, "either"), (lean, "angle", 0, "not zero"),
                (lean, "angle", pi / 2, "quarter turn"),
                (lean, "angle", -1.57, ""), (lean, "plane normal", [0, 0, 2], "length 1"), (lean, "faces", [], "empty"),
                (pin, "from", None, "'from' is missing"), (pin, "to", 4, "not known"), (pin, "from", 3, "")]:
            with self.subTest(feature["type"], path=path, value=value):
                doc, feature = plate_history() | {"format": "lupabench.history/3"}, deepcopy(feature)
                change(feature, path, value)
                doc["features"].append(feature)
                if message:
                    self.assertRaisesRegex(ValueError, message, history, doc)
                else:
                    self.assertEqual(len(history(doc)), 4)

    def test_copies_of_the_new_steps(self):
        """An extrusion up to a face and an unequal chamfer need places that move along. A draft cannot be repeated."""
        top, spot = {"type": "extreme", "direction": [0, 0, 1]}, {"type": "through", "point": [40, 20, 5]}
        frame = {"origin": [9, 9, 30], "x": [1, 0, 0], "y": [0, -1, 0]}
        pin = {"id": "x", "type": "extrude_to_face", "operation": "join", "needs": ["plate"], "from": 0, "face": spot,
               "sketch": {"frame": frame, "regions": [{"outer": {"circle": {"center": [0, 0], "diameter": 2}}}]}}
        cut = {"id": "x", "type": "unequal_chamfer", "needs": ["plate"], "distance": 1, "other": 2, "faces": [spot], "edges": [spot]}
        lean = {"id": "x", "type": "draft", "needs": ["plate"], "angle": 3, "plane": {"point": [0, 0, 0], "normal": [0, 0, 1]}, "faces": [spot]}
        for step, right in ((pin, True), (pin | {"face": top}, False), (cut, True), (cut | {"faces": [top]}, False), (lean, False),
                            (self.sweep([[0, 0, 0], [0, 0, 9]], id="x"), True)):
            with self.subTest(step["type"], right=right):
                doc = plate()
                doc["steps"] += [step, {"id": "row", "type": "linear_pattern", "of": ["x"], "along": [{"step": [1, 0, 0], "count": 2}]}]
                if right:
                    self.assertEqual(design(doc)[-1]["of"], (3,))
                else:
                    self.assertRaisesRegex(ValueError, "step 'row'", design, doc)


if __name__ == "__main__":
    unittest.main()
