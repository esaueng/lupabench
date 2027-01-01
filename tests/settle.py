"""The designs in `designs/`, their answers, and the tool that settles them.

    python3 -B tests/settle.py [CLI TOY]

With the program and the toy adapter it settles a small design with two kernels that are both the toy."""

import copy
import json
import math
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import design
import design_jobs
import recipe
import settle
import steps

TOOLS = [Path(word).resolve() for word in sys.argv[1:]]
sys.argv = sys.argv[:1]
PATHS = sorted((ROOT / "designs").glob("*.json"))
DOCS = {path.stem: design.read(path.read_text(encoding="utf-8")) for path in PATHS}
POST = {
    "format": "lupabench.design/1", "id": "post", "family": "post", "purpose": "Holds a rope.", "covers": [],
    "dimensions": {"wide": {"value": 20, "min": 10, "max": 40}, "tall": {"value": 50, "min": 20, "max": 90}},
    "limits": ["wide < tall"],
    "steps": [{"id": "post", "type": "extrude", "operation": "new", "from": 0, "to": "tall",
               "sketch": {"frame": {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0]},
                          "regions": [{"outer": {"rectangle": {"from": [0, 0], "to": ["wide", 12]}}}]}}],
    "edits": [{"id": "taller", "change": {"tall": "tall + 6"}, "direct": [
        {"type": "move_faces", "faces": [{"type": "extreme", "direction": [0, 0, 1]}], "to": [0, 0, "tall"]}]}],
}


def peg_post():
    """The same with a peg on top and a hole in the peg, which needs the peg."""
    side = lambda size: dict(frame=dict(origin=[4, 6, 0], x=[1, 0, 0], y=[0, 1, 0]), regions=[dict(outer=dict(circle=dict(center=[0, 0], diameter=size)))])
    peg = dict(id="peg", type="extrude", operation="join", needs=["post"], sketch=side(6)) | {"from": "tall - 1", "to": "tall + 8"}
    hole = dict(id="hole", type="extrude", operation="cut", needs=["peg"], sketch=side(3)) | {"from": "tall + 2", "to": "tall + 9"}
    return POST | dict(steps=[*POST["steps"], peg, hole])


def lip_post(size):
    """The same with a low lip along half of one side."""
    corners = [0, 0], ["wide", 0], ["wide", 12], [9, 12], [9, "12 + lip"], [0, "12 + lip"]
    post = POST["steps"][0] | dict(sketch=POST["steps"][0]["sketch"] | dict(regions=[dict(outer=dict(path=[dict(to=corner) for corner in corners]))]))
    return POST | dict(dimensions=POST["dimensions"] | dict(lip=dict(value=size, min=size / 4, max=4 * size)), steps=[post], edits=[])


# A kernel with another name that passes everything on to the toy. `spoil` changes its answer.
STAND_IN = """
import json, subprocess, sys
asked = json.load(sys.stdin)
got = json.loads(subprocess.run([{toy!r}], input=json.dumps(asked), capture_output=True, text=True).stdout)
if got["status"] == "hello":
    got["kernel"] = {name!r}
if got["status"] == "ok":
    body = got["body"]
    {spoil}
print(json.dumps(got))
"""


class Designs(unittest.TestCase):
    def test_the_first_batch(self):
        """Twenty designs of twenty families, from small to large, with at least five edits each. Three of them can also be done by faces."""
        self.assertEqual(len(DOCS), 20)
        self.assertEqual(len({doc["family"] for doc in DOCS.values()}), 20)
        sizes = [len(doc["steps"]) for doc in DOCS.values()]
        self.assertEqual([sum(low <= n <= high for n in sizes) for low, high in ((5, 10), (11, 25), (26, 60), (61, 150))], [5, 8, 5, 2])
        for name, doc in DOCS.items():
            with self.subTest(name):
                self.assertEqual(doc["id"], name)
                self.assertGreaterEqual(len(doc["edits"]), 5)
                self.assertGreaterEqual(sum("direct" in edit for edit in doc["edits"]), 3)
                self.assertEqual(len(design.check(doc)), len(doc["edits"]) + 1)
                self.assertTrue(all(edit["covers"] for edit in doc["edits"]))

    def test_what_they_cover(self):
        """Every item that a design claims is in the list of test parts, and those of the first batch come from all its groups."""
        listed = {line.split("|")[1].strip() for line in (ROOT / "docs/test-parts.md").read_text().splitlines() if line.startswith("|")}
        covered = set()
        for doc in DOCS.values():
            for thing in (doc, *doc["steps"], *doc["edits"]):
                covered |= set(thing.get("covers", []))
        self.assertLessEqual(covered, listed)
        self.assertLessEqual(set("ABCDEFGIJ"), {item[0] for item in covered})

    def test_every_design_has_answers(self):
        self.assertEqual(sorted(path.name for path in (ROOT / "designs/answers").iterdir()), [path.name for path in PATHS])
        for path in PATHS:
            answers = json.loads(settle.kept(path).read_bytes())
            self.assertEqual([*answers["parts"]], [history["id"] for history, _ in settle.forms(*settle.read(path))])
            for name, answer in answers["parts"].items():
                with self.subTest(name):
                    self.assertEqual(answer["evidence"], "agreed")
                    # As the tool writes them.
                    self.assertGreater(answer["clearance"], 1e-6 * math.dist(*answer["bbox"].values()))
            self.assertEqual(settle.written(answers) + "\n", settle.kept(path).read_text())


class Answers(unittest.TestCase):
    """What a wrong answer looks like without a kernel."""

    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "clevis.json"
        (self.path.parent / "answers").mkdir()
        self.doc, self.answers = DOCS["clevis"], json.loads(settle.kept(ROOT / "designs/clevis.json").read_bytes())
        # Its job needs answers of its own.
        (self.path.parent / "jobs").mkdir()
        shutil.copy(ROOT / "designs/jobs/clevis.json", self.path.parent / "jobs")

    def wrong(self, change=lambda answers: None, doc=None, signed=True):
        """What the check says after a change. With a new digest it looks as if the tool had settled it like that."""
        answers = copy.deepcopy(self.answers)
        change(answers)
        if signed:
            answers["parts"] = {name: settle.signed(part) for name, part in answers["parts"].items()}
        self.path.write_text(json.dumps(doc or self.doc))
        settle.kept(self.path).write_text(json.dumps(answers))
        return settle.checked(self.path)

    def test_as_they_are(self):
        self.assertEqual(self.wrong(), [])

    def test_a_design_that_changed(self):
        doc = copy.deepcopy(self.doc)
        doc["dimensions"]["oil"]["value"] += 0.001
        found = self.wrong(doc=doc)
        self.assertTrue(found and all("has changed since it was settled" in line for line in found))
        doc = copy.deepcopy(self.doc)
        direct = next(edit for edit in doc["edits"] if "direct" in edit)
        direct["direct"][0]["faces"].pop()
        self.assertTrue(direct["direct"][0]["faces"])
        self.assertIn("has changed", *self.wrong(doc=doc))
        # An edit less, once one that the job does not need, and once one that it does.
        needed = design_jobs.read(ROOT / "designs/clevis.json")[1]["edits"]
        for mine in False, True:
            left_out = next(edit for edit in self.doc["edits"] if (edit["id"] in needed) is mine)
            doc = self.doc | dict(edits=[edit for edit in self.doc["edits"] if edit is not left_out])
            if mine:
                with self.assertRaisesRegex(design.DesignError, f"no edits are called {left_out['id']}"):
                    self.wrong(doc=doc)
            else:
                self.assertIn("not the answers", *self.wrong(doc=doc))

    def test_a_compiler_that_drops_a_step(self):
        """If the answers were settled with it, they have the same mistake."""
        good = design.history

        def drops(doc):
            made = good(doc)
            return made | dict(features=made["features"][:-1])

        def settled(answers):
            for history, direct in settle.forms(*settle.read(ROOT / "designs/clevis.json")):
                answer = answers["parts"][history["id"]]
                answer["history"] = settle.digest(history)
                if direct:
                    answer["by_faces"]["history"] = settle.digest(direct)

        with patch.object(design, "history", side_effect=drops):
            found = self.wrong(settled)
        self.assertEqual(len(found), len(self.answers["parts"]))
        self.assertTrue(all("does not have the steps" in line for line in found))

    def test_numbers_and_points(self):
        part = lambda answers: answers["parts"]["clevis"]
        first = lambda answers: next(iter(part(answers)["points"].values()))
        for change, words in [
                (lambda a: part(a).update(volume=part(a)["volume"] * (1 + 1e-5)), "no two kernels agree"),
                (lambda a: part(a)["kernels"].update({kernel: "refused" for kernel in [*part(a)["kernels"]][1:]}), "no two kernels agree"),
                (lambda a: part(a)["bbox"]["max"].__setitem__(0, part(a)["bbox"]["max"][0] + 1e-3), "no two kernels agree"),
                # A box that is so large that its diagonal is not a number any more.
                (lambda a: part(a)["bbox"].update(min=[-1e308, *part(a)["bbox"]["min"][1:]], max=[1e308, *part(a)["bbox"]["max"][1:]]), "no two kernels agree"),
                (lambda a: part(a).update(evidence="checked"), "no two kernels agree"),
                (lambda a: part(a).update(shells=2), "one piece"),
                (lambda a: part(a)["points"].popitem(), "not every step has test points"),
                (lambda a: first(a).clear(), "not every step has test points"),
                (lambda a: first(a).append([first(a)[0][0], not first(a)[0][1]]), "on the other side"),
                (lambda a: part(a).update(clearance=2 * part(a)["clearance"]), "mm from the surface"),
                (lambda a: part(a).update(clearance=part(a)["clearance"] / 2), "mm from the surface"),
                (lambda a: a.update(outcomes={"third 1.0": "refused"}), "not the answers"),
                (lambda a: a.update(format="lupabench.answers/0"), "not the answers")]:
            with self.subTest(words):
                self.assertIn(words, *self.wrong(change))

    def test_an_answer_names_only_who_agreed(self):
        """What else a kernel did is no part of an answer. One that says so is refused, and settled again."""
        part = lambda answers: answers["parts"]["clevis--no-oil"]
        numbers = {name: part(self.answers)[name] for name in ("volume", "area", "bbox")}
        for name, change in dict(
                refused=lambda a: part(a)["kernels"].update({"third 1.0": "refused"}),
                third=lambda a: part(a)["kernels"].update({"third 1.0": numbers}),
                faces=lambda a: part(a)["by_faces"].update(kernels={"third 1.0": "unsupported-feature"}),
                forms=lambda a: part(a)["by_faces"].update(forms="third 1.0 is wrong"),
                time=lambda a: next(iter(part(a)["kernels"].values())).update(seconds=1.0),
                box=lambda a: next(iter(part(a)["kernels"].values()))["bbox"].update({"third 1.0": "refused"}),
                own_box=lambda a: part(a)["bbox"].update({"third 1.0": "refused"}),
                note=lambda a: part(a).update(note="third 1.0 refused")).items():
            with self.subTest(name):
                self.assertEqual(self.wrong(change), ["clevis--no-oil: it says more than which two kernels agree"])
                self.assertEqual({*self.answers["parts"]} - {*settle.settled(self.path, *settle.read(self.path))}, {"clevis--no-oil"})

    def test_only_an_edit_by_faces_has_two_forms(self):
        """What was shown of them stands with such an edit alone."""
        self.assertEqual(self.wrong(lambda a: a["parts"]["clevis--no-oil"]["by_faces"].update(forms="shown without a kernel")), [])
        for faces in dict(history=None, forms="shown without a kernel"), dict(forms="shown without a kernel"), dict(history=None), {}:
            with self.subTest(faces):
                self.assertEqual(self.wrong(lambda a: a["parts"]["clevis"].update(by_faces=faces)), ["clevis: it has changed since it was settled"])
        self.assertEqual(self.wrong(lambda a: a["parts"]["clevis--no-oil"].pop("by_faces")), ["clevis--no-oil: it has changed since it was settled"])

    def test_only_what_the_check_accepts_is_kept(self):
        """Anything else is settled again, and nothing is added to it."""
        kept, part = lambda: {*settle.settled(self.path, *settle.read(self.path))}, lambda a: a["parts"]["clevis--no-oil"]
        self.assertEqual((self.wrong(), kept()), ([], {*self.answers["parts"]}))
        for name, change in dict(shells=lambda a: part(a).update(shells=2), evidence=lambda a: part(a).update(evidence="exact"), clearance=lambda a: part(a).update(clearance=1.0),
                                 points=lambda a: part(a)["points"].pop(next(iter(part(a)["points"]))), missing=lambda a: part(a).pop("evidence")).items():
            with self.subTest(name):
                self.assertEqual(len(self.wrong(change)), 1)
                self.assertEqual({*self.answers["parts"]} - kept(), {"clevis--no-oil"})
        for name, change in dict(design=lambda a: a.update(design="jar-lid"), format=lambda a: a.update(format="lupabench.answers/2"), more=lambda a: a.update(note="more")).items():
            with self.subTest(name):
                self.assertEqual((self.wrong(change), kept()), (["clevis: these are not the answers of this design"], set()))

    def faults(self, name, answer, signed=True):
        """The same for the answer of one part, without all the others."""
        history, direct = {history["id"]: (history, direct) for history, direct in settle.forms(self.doc)}[name]
        asked = settle.asked_for(self.doc, name.partition("--")[2])
        return settle.faults(settle.signed(answer) if signed else answer, history, direct, asked, recipe.Body(asked, recipe.Body([])))

    def test_an_answer_that_is_none(self):
        """Something of it is missing or is something else. The check says so, and does not end."""
        name = "clevis--no-oil"
        whole = self.answers["parts"][name]
        some = next(iter(whole["points"]))
        self.assertEqual(self.faults(name, whole), [])
        for change in [*(lambda a, key=key: a.pop(key) for key in whole if key != "digest"), lambda a: a.update(kernels=None), lambda a: a.update(by_faces=[]),
                       lambda a: a["points"].update({some: 3}), lambda a: a["points"].update({some: [[[0, 0], True]]}), lambda a: a["bbox"].update(min=[0]),
                       lambda a: a.update(volume=10**400), lambda a: a.update(clearance="near")]:
            answer = copy.deepcopy(whole)
            change(answer)
            with self.subTest(answer):
                self.assertEqual(len(self.faults(name, answer)), 1)
        for answer in None, [], 1, {}, whole | dict(digest=None):
            with self.subTest(answer):
                self.assertEqual(len(self.faults(name, answer, signed=False)), 1)

    def test_one_complaint_does_not_hide_another(self):
        """A place that the recipe checker does not decide, and a test point on the other side."""
        answer = copy.deepcopy(self.answers["parts"]["clevis"])
        name, some = next(iter(answer["points"].items()))
        some[0][1] = not some[0][1]
        history, asked = next(iter(settle.forms(self.doc)))[0], settle.asked_for(self.doc, "")
        body = recipe.Body(asked, recipe.Body([]))
        with patch.object(body, "zones", return_value=[SimpleNamespace(gap=lambda p: math.inf)]):
            self.assertEqual(settle.faults(settle.signed(answer), history, None, asked, body),
                             ["the recipe checker does not decide it everywhere", f"a test point of step {name} is on the other side"])

    def test_two_versions_of_a_kernel_are_settled_again(self):
        numbers = {name: self.answers["parts"]["clevis"][name] for name in ("volume", "area", "bbox")}
        for one in "one 0", "", " ":
            with self.subTest(one):
                self.assertEqual(self.wrong(lambda a: a["parts"]["clevis"].update(kernels={one: numbers, "one 1": numbers})), ["clevis: no two kernels agree on it"])
                self.assertEqual({*self.answers["parts"]} - {*settle.settled(self.path, *settle.read(self.path))}, {"clevis"})

    def test_a_part_that_looks_like_another_one(self):
        """The points of an answer have to tell it from what every other edit makes."""
        plain, bigger = (recipe.Body(steps.design(self.doc, edits), recipe.Body([])) for edits in ([], ["bigger-pin"]))

        def fewer(answers):
            answer = answers["parts"]["clevis"]
            answer["points"] = {name: [point for point in some if not settle.shows(bigger, point)] for name, some in answer["points"].items()}
            answer["clearance"] = settle.clearance(plain, answer["points"])

        self.assertEqual(self.wrong(fewer), ["clevis: no test point shows that it is another part than clevis--bigger-pin"])

    def test_every_change_shows(self):
        """Whatever it is, also if everything else would still hold."""
        part = self.answers["parts"]["clevis--no-oil"]
        self.assertTrue(settle.intact(part))
        count = 0

        def change(value):
            """The value with one thing in it changed, for each thing."""
            if isinstance(value, dict):
                for name, some in value.items():
                    yield {other: one for other, one in value.items() if other != name}
                    yield from (value | {name: new} for new in change(some))
            elif isinstance(value, list):
                yield value[:-1]
                yield from (value[:k] + [new] + value[k + 1 :] for k, some in enumerate(value) for new in change(some))
            elif isinstance(value, bool):
                yield not value
            elif isinstance(value, (int, float)):
                yield from (value + 1, value * (1 + 1e-15) + 1e-15, 1e308, math.inf, math.nan)
            else:
                yield value + " "

        for new in change(part):
            count += 1
            self.assertFalse(settle.intact(new), new)
        self.assertGreater(count, 500)
        # A point that is as far from the surface as before, and on its side.
        point = lambda a: next(iter(a["parts"]["clevis"]["points"].values()))[0][0]
        for far in 1.0, 1e8, 1e308, math.nan:
            with self.subTest(far):
                self.assertEqual(self.wrong(lambda a: point(a).__setitem__(0, point(a)[0] - far), signed=False), ["clevis: the answer is not as it was settled"])

    def test_one_kernel_under_two_versions_is_one(self):
        numbers = {name: self.answers["parts"]["clevis"][name] for name in ("volume", "area", "bbox")}
        self.assertIn("no two kernels agree", *self.wrong(lambda a: a["parts"]["clevis"].update(kernels={"OCCT 8.0.2": numbers, "OCCT 7.6.3": numbers})))

    def test_a_point_far_from_the_part(self):
        """An edit takes away something long. The point that shows it lies where nothing is any more, and belongs to the answer."""
        doc = json.loads(json.dumps(POST))
        far = [dict(outer=dict(rectangle={"from": [0, 0], "to": [2, 2]}))]
        post = doc["steps"][0]
        doc["steps"].append(post | dict(id="rod", operation="join", to=1000, needs=["post"], sketch=post["sketch"] | dict(regions=far)))
        doc["edits"] = [dict(id="no-rod", remove=["rod"])]
        design.check(doc)
        path = self.path.parent / "post.json"
        path.write_text(json.dumps(doc))
        parts = {}
        for k, (history, _) in enumerate(settle.forms(doc)):
            found = settle.supported(path, k)
            self.assertEqual(found["missed"], [])
            numbers = dict(volume=1.0, area=1.0, bbox=dict(min=[0, 0, 0], max=[20, 12, 50 if k else 1000]))
            parts[history["id"]] = settle.signed(numbers | dict(shells=1, clearance=found["clearance"], history=settle.digest(history), evidence="agreed",
                                                                kernels=dict(one=numbers, two=numbers), points=found["points"]))
        self.assertGreater(max(p[2] for some in parts["post--no-rod"]["points"].values() for p, _ in some), 400)
        settle.kept(path).write_text(json.dumps(dict(format=settle.FORMAT, design="post", parts=parts)))
        self.assertEqual(settle.checked(path), [])

    def test_a_place_that_is_not_decided(self):
        """Two bevels leave next to nothing of an edge. A design must not have that."""
        spot = lambda *p: dict(type="through", point=[*p])
        for wide, words in (2.5, []), (2.000000001, ["the recipe checker does not decide it everywhere"]):
            bevel = dict(id="bevel", type="chamfer", needs=["post"], distance=2, edges=[spot(0, 0, 25), spot("wide / 2", 0, "tall")])
            doc = POST | dict(dimensions=POST["dimensions"] | dict(wide=dict(value=wide, min=1, max=40)), steps=[*POST["steps"], bevel], edits=[])
            history = design.history(doc)
            numbers, points = dict(volume=100.0, area=100.0, bbox=dict(min=[0, 0, 0], max=[wide, 12, 50])), [[[1.0, 9.0, 25.0], True]]
            part = settle.signed(numbers | dict(shells=1, clearance=1.0, history=settle.digest(history), evidence="agreed",
                                                kernels=dict(one=numbers, two=numbers), points=dict(post=points, bevel=points)))
            path = self.path.parent / "post.json"
            path.write_text(json.dumps(doc))
            settle.kept(path).write_text(json.dumps(dict(format=settle.FORMAT, design="post", parts=dict(post=part))))
            with self.subTest(wide):
                self.assertEqual([line.removeprefix("post: ") for line in settle.checked(path)], words)


class Points(unittest.TestCase):
    def body(self, history):
        return recipe.Body(settle.named(history))

    def test_they_show_every_mistake(self):
        """A step left out, a dimension off, and the part before the edit, for one small design. Its steps all have points."""
        doc = DOCS["clevis"]
        for k, (history, _) in enumerate(settle.forms(doc)):
            with self.subTest(history["id"]):
                body, planted = self.body(history), []
                for what, made in settle.mistakes(doc, k):
                    try:
                        planted.append((what, self.body(made)))
                    except ValueError:
                        continue
                found, missed, _ = settle.points(body, planted)
                self.assertGreater(len(planted), 20 if k == 0 else 4)
                self.assertEqual(missed, [])
                self.assertLessEqual({f["name"] for f in history["features"]}, set(found))
                self.assertGreater(settle.clearance(body, found), 0)
                for what, other in planted:
                    self.assertTrue(any(settle.shows(other, point) for some in found.values() for point in some), what)

    def test_two_kernels_are_compared_without_those_of_a_mistake(self):
        """A lip that is a tenth too tall takes a point very close to it. Two kernels are compared without that one, so their meshes need not be that fine."""
        doc = lip_post(0.1)
        body, planted = self.body(design.history(doc)), [(what, self.body(made)) for what, made in settle.mistakes(doc, 0)]
        found, few = settle.points(body, planted)[0], settle.apart(body)
        self.assertEqual({name: len(some) for name, some in few["points"].items()}, {name: 2 * settle.PAIRS for name in found})
        for name, some in few["points"].items():
            self.assertEqual(some, found[name][: len(some)])
        self.assertEqual(few["clearance"], settle.clearance(body, few["points"]))
        self.assertGreater(few["clearance"], 2 * settle.clearance(body, found))
        # A step can have fewer pairs at first. Then the next point is one of a mistake, and it stays out as well.
        real = settle.by_step
        with tempfile.TemporaryDirectory() as folder, patch.object(settle, "by_step", lambda body, closer=1: {
                name: some[:2] if closer == 1 else some for name, some in real(body, closer).items()}):
            path = Path(folder) / "post.json"
            path.write_text(json.dumps(doc))
            kept = settle.supported(path, 0)
        self.assertEqual({name: len(some) for name, some in kept["pairs"]["points"].items()}, {name: 4 for name in kept["points"]})
        self.assertGreater(len(kept["points"]["post"]), 4)
        self.assertGreater(kept["pairs"]["clearance"], 2 * kept["clearance"])

    def test_what_an_edit_takes_away(self):
        """The part has nothing there, so the points come from the step that is gone."""
        doc = DOCS["clevis"]
        k = next(k for k, edit in enumerate(doc["edits"], 1) if edit.get("remove") == ["oil"])
        history, before = list(settle.forms(doc))[k][0], design.history(doc)
        found, missed, _ = settle.points(self.body(history), [("before", self.body(before))])
        self.assertEqual(missed, [])
        self.assertTrue(all(inside for _, inside in found["oil"]))
        self.assertNotIn("oil", [f["name"] for f in history["features"]])

    def test_a_mistake_that_is_too_small(self):
        body, doc = self.body(design.history(DOCS["clevis"])), copy.deepcopy(DOCS["clevis"])
        doc["dimensions"]["oil"]["value"] += 1e-5
        self.assertEqual(settle.points(body, [("a hair", self.body(design.history(doc)))])[1], ["a hair"])

    def test_a_small_size_is_off_by_more(self):
        """A tenth of a lip of 0.01 mm is too little for any point in a part of 55 mm. Half of it more is enough, and the points show that."""
        doc = lip_post(0.01)
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "post.json"
            path.write_text(json.dumps(doc))
            found = settle.supported(path, 0)
            self.assertEqual((found["missed"], found["instead"]), ([], {"lip is off": "* 1.5"}))
            body = self.body(design.history(doc))
            wrong = dict(settle.mistakes(doc, 0, (), found["instead"]))
            self.assertEqual([*wrong], [what for what, _ in settle.mistakes(doc, 0)])
            for what, made in wrong.items():
                self.assertTrue(any(settle.shows(self.body(made), point) for some in found["points"].values() for point in some), what)
            self.assertEqual(wrong["lip is off"], design.history(lip_post(0.015) | dict(id="post--planted")))
            self.assertGreater(settle.clearance(body, found["points"]), 0)
            # What a tenth shows stays a tenth, and nothing helps a size that no part shows.
            path.write_text(json.dumps(lip_post(0.2)))
            self.assertEqual(settle.supported(path, 0)["instead"], {})
            path.write_text(json.dumps(lip_post(1e-5)))
            self.assertEqual(settle.supported(path, 0)["missed"], ["lip is off"])

    def test_the_first_larger_mistake_that_is_possible(self):
        """Where half as much again is beyond the limits, it is half as much."""
        doc = lip_post(0.01) | dict(limits=["wide < tall", "lip <= 0.012"])
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "post.json"
            path.write_text(json.dumps(doc))
            self.assertEqual(settle.supported(path, 0)["instead"], {"lip is off": "* 0.5"})

    def test_mistakes_that_are_shared_out(self):
        """Each share finds points for its own, and together they show what one alone would."""
        path = ROOT / "designs/shelf-bracket.json"
        doc, chains = settle.read(path)
        count = len(settle.mistakes(doc, 0, chains))
        whole = settle.together([settle.supported(path, 0, first) for first in range(0, count, settle.SHARE)])
        self.assertGreater(count, settle.SHARE)
        self.assertEqual(whole["planted"] + len(whole["impossible"]), count)
        self.assertEqual(whole["missed"], [])
        body = self.body(design.history(DOCS["shelf-bracket"]))
        self.assertEqual(settle.clearance(body, whole["points"]), whole["clearance"])
        self.assertTrue(all(len({(p, inside) for p, inside in some}) == len(some) for some in whole["points"].values()))

    def test_a_mesh_that_is_too_coarse(self):
        """Then two kernels are compared once more, with finer ones. Both what the judge is told and the distance of the points ask for that."""
        history = design.history(POST)
        answer = dict(bbox=dict(min=[0, 0, 0], max=[20, 12, 50]), volume=12000, area=3680, shells=1, clearance=0.02, points=dict(post=[[[1, 1, 1], True]]))
        asked = []

        def judged(options, folder, name, kind, records, adapter, other=None, fineness=None):
            if other:
                asked.append((round(fineness, 9), round(json.loads(records[0][1])["expected"]["clearance"], 9), len(records)))
            return {name: dict(verdict="match", grade="right" if name == "fine" or fineness <= enough else "close") for name, _ in records}

        with tempfile.TemporaryDirectory() as folder, patch.object(settle, "judged", side_effect=judged):
            trials = lambda: {("a", "b"): [("fine", history, answer), ("coarse", history, answer)]}
            enough = 0.0008
            settle.judge(None, Path(folder), {}, dict(a="a", b="b"), {}, {}, trials(), {})
            self.assertEqual(asked, [(0.001, 0.02, 2), (0.0007, 0.014, 1)])
            enough = 0
            (Path(folder) / "plans").rmdir()
            with self.assertRaisesRegex(ValueError, "coarse: a and b do not make the same part"):
                settle.judge(None, Path(folder), {}, dict(a="a", b="b"), {}, {}, trials(), {})
            self.assertEqual(asked[2:], [(0.001, 0.02, 2), (0.0007, 0.014, 1), (0.0004, 0.008, 1)])

    def judge(self, says, impossible=(), kernels="ab", same_forms=(), own=None, doc=POST):
        """Kernels of which the first two make the same shape, and what the judge says of the finished part, of the edit by faces, and of the
        mistakes: a grade for each kernel, for all of them or by name. It returns how many mistakes each kernel was asked for."""
        body = dict(volume=1, area=1, bbox=dict(min=[0, 0, 0], max=[1, 1, 1]))
        names, counts = ["post", "post--taller"], []
        self.smaller = {}

        def judged(options, folder, name, kind, records, adapter, other=None, fineness=None):
            kernel, about = adapter[-1], "pair" if other else name.rpartition("-")[0] if name.startswith(("mistakes", "smaller")) else None
            counts.append((name, len(records)))
            out = {}
            for case, _ in records:
                got = says.get(about or ("faces" if case.endswith("by-faces") else "steps"), "wrong" if about in ("mistakes", "smaller") else "right")
                got = got.get(case, "wrong") if type(got) is dict else got
                if about == "smaller":
                    self.smaller[case] = [f["name"] for f in json.loads((folder / f"plans/{case}.json").read_text())["features"]]
                got = got if type(got) is str else got[[name[-1] for name in kernels].index(kernel)]
                # A timeout has no grade.
                out[case] = dict(verdict=got) | (dict(grade=got, result=body) if got != "timeout" else {})
            return out

        parts = {name: body | dict(shells=1, clearance=1, points={}, kernels={}) for name in names}
        with tempfile.TemporaryDirectory() as folder, patch.object(settle, "judged", side_effect=judged):
            trials = {("a", "b"): [(name, design.history(doc), part) for name, part in parts.items()]}
            settle.judge(SimpleNamespace(same_forms=same_forms), Path(folder), {Path("post.json"): (doc, ())}, {name: name for name in kernels},
                         own or {name: name for name in kernels}, {Path("post.json"): dict(parts=parts)}, trials,
                         {name: dict(impossible=impossible, instead={}) for name in names})
        return [count for name, count in counts if name.startswith(("mistakes", "smaller"))]

    def test_every_test_point_counts(self):
        """Two kernels that agree on the first points and fail one of the others have no answer. Two others that have every point right do not help:
        their shapes were not compared."""
        self.judge(dict(steps=("right", "right")))
        for grades in ("wrong", "wrong"), ("right", "close"), ("timeout", "right"):
            with self.subTest(grades), self.assertRaisesRegex(ValueError, "post: a and b do not both get it right"):
                self.judge(dict(steps=grades))
        for grades in ("wrong", "wrong", "right", "right"), ("right", "wrong", "right", "right"):
            with self.subTest(grades), self.assertRaisesRegex(ValueError, "post: a and b do not both get it right"):
                self.judge(dict(steps=grades), kernels="abcd")
        self.judge(dict(steps=("right", "right", "wrong", "timeout")), kernels="abcd")

    def test_two_forms_that_differ(self):
        """A kernel that makes another part by faces can be wrong, or the design is. If another kernel is right, it is the kernel."""
        for grades, settled in (("wrong", "right"), True), (("refused", "refused"), True), (("wrong", "refused"), False), (("close", "wrong"), False):
            with self.subTest(grades):
                if settled:
                    self.judge(dict(faces=grades))
                else:
                    with self.assertRaisesRegex(ValueError, "post--taller: no kernel makes this part by faces"):
                        self.judge(dict(faces=grades))
        # If it was shown in another way that both ask for the same, it is the kernel. With two that make another part somebody has to look.
        for grades, kernels, settled in ((("wrong", "refused"), "ab", True), (("refused", "close"), "ab", True), (("wrong", "refused", "refused"), "abc", True),
                                         (("close", "wrong"), "ab", False), (("wrong", "refused", "wrong"), "abc", False), (("wrong", "right", "wrong"), "abc", True)):
            with self.subTest(grades, shown=True):
                asked = dict(says=dict(faces=grades) | ({} if len(kernels) == 2 else dict(steps=("right",) * 3)), kernels=kernels, same_forms=["post--taller"])
                if settled:
                    self.judge(**asked)
                else:
                    with self.assertRaisesRegex(ValueError, "post--taller: no kernel makes this part by faces, and two make another"):
                        self.judge(**asked)
        # Two versions of one kernel are one. Two kernels whose names begin alike are two.
        asked = dict(says=dict(steps=("right",) * 4, faces=("refused", "refused", "wrong", "wrong")), same_forms=["post--taller"])
        for kernels, whose, settled in ((["third c", "third d"], ["third", "third"], True), (["third exact c", "third exact 1 d"], ["third exact"] * 2, True),
                                        (["third exact c", "third surface d"], ["third exact", "third surface"], False), (["third exact c", "third exact d"], ["third", "third exact"], False)):
            own = dict(zip(["a", "b", *kernels], ["a", "b", *whose]))
            with self.subTest(own):
                if settled:
                    self.judge(**asked, kernels=[*own], own=own)
                else:
                    with self.assertRaisesRegex(ValueError, "and two make another"):
                        self.judge(**asked, kernels=[*own], own=own)
        # That of another edit is no reason.
        with self.assertRaisesRegex(ValueError, "--same-forms says so"):
            self.judge(dict(faces=("wrong", "refused")), same_forms=["post"])

    def test_a_mistake_that_the_judge_has_not_seen(self):
        """A timeout does not show that the judge can tell. The next kernel makes the part, unless it is one that cannot be made."""
        count = sum(len(settle.mistakes(POST, k)) for k in (0, 1))
        every = {what for k in (0, 1) for what, _ in settle.mistakes(POST, k)}
        self.assertEqual(self.judge({}), [count])
        for first in "timeout", "refused", "invalid":
            self.assertEqual(self.judge(dict(mistakes=(first, "wrong"))), [count, count])
            self.assertEqual(self.judge(dict(mistakes=(first, "timeout")), every), [count])
            with self.assertRaisesRegex(ValueError, "no kernel makes, so the judge has not seen them: post--0"):
                self.judge(dict(mistakes=(first, "timeout")))
        for grade in "right", "close":
            for kernels in (grade, "wrong"), ("refused", grade):
                with self.assertRaisesRegex(ValueError, "the judge takes for the part"):
                    self.judge(dict(mistakes=kernels))
        with self.assertRaisesRegex(ValueError, "the judge takes for the part"):
            self.judge(dict(mistakes=("right", "wrong")), every)

    def test_a_mistake_that_needs_more_left_out(self):
        """Without the peg no kernel can make the hole in it. So the judge gets the part without both. A step that nothing needs has to be made as it is."""
        doc, unmade = peg_post(), lambda *names: {name: "refused" for name in names}
        self.assertEqual([what for what, _ in settle.mistakes(doc, 0)][:2], ["without step peg", "without step hole"])
        count = sum(len(settle.mistakes(doc, k)) for k in (0, 1))
        self.assertEqual(self.judge(dict(mistakes=unmade("post--0")), doc=doc), [count, 1, 1])
        self.assertEqual(self.smaller, {"post--0": ["post"]})
        # The edit moves both, so its mistakes are the same two.
        self.assertEqual(self.judge(dict(mistakes=unmade("post--0", "post--taller--0"), smaller=("refused", "wrong")), doc=doc), [count, 2, 2, 2])
        self.assertEqual({*self.smaller}, {"post--0", "post--taller--0"})
        for grades in ("refused", "timeout"), ("invalid", "refused"):
            with self.subTest(grades), self.assertRaisesRegex(ValueError, r"has not seen them: post--0 \(without step peg\)$"):
                self.judge(dict(mistakes=unmade("post--0"), smaller=grades), doc=doc)
        for grade in "right", "close":
            with self.subTest(grade), self.assertRaisesRegex(ValueError, r"takes for the part: post--0 \(without step peg\)$"):
                self.judge(dict(mistakes=unmade("post--0"), smaller=grade), doc=doc)
        with self.assertRaisesRegex(ValueError, r"has not seen them: post--1 \(without step hole\)$"):
            self.judge(dict(mistakes=unmade("post--0", "post--1")), doc=doc)
        self.assertEqual({*self.smaller}, {"post--0"})

    def test_what_hangs_on_a_step(self):
        """Nothing is left that needs what is gone, also of an edited part, and no mistake is without such a part if something hangs on its step."""
        for name, doc in DOCS.items():
            for k in 0, len(doc["edits"]):
                now = design.edited(doc, doc["edits"][-1]["id"]) if k else doc
                history, needs = design.history(now), {step["id"]: {*design.needed(step)} for step in now["steps"]}
                fewer = settle.less(doc, k)
                for first in history["features"][1:]:
                    with self.subTest(name, k=k, step=first["name"]):
                        alone = {f["name"] for f in settle.without(history, first["name"])["features"]}
                        made = fewer.get(f"without step {first['name']}")
                        self.assertEqual(made is not None, any(not needs[one] <= alone for one in alone))
                        if made:
                            here = {f["name"] for f in made["features"]}
                            self.assertLess(here, alone)
                            self.assertTrue(all(needs[one] <= here for one in here))

    def test_a_pattern_that_loses_one_of_its_steps(self):
        """It copies two pegs, and a hole is in the copy of the first one. Without that peg the pattern goes, and the hole too. The second peg stays."""
        doc = peg_post()
        post, peg, hole = doc["steps"]
        beside = lambda step, x: step | dict(sketch=step["sketch"] | dict(frame=step["sketch"]["frame"] | dict(origin=[x, 6, 0])))
        pair = dict(id="pair", type="linear_pattern", of=["peg", "other"], along=[dict(step=[10, 0, 0], count=2)])
        doc = doc | dict(dimensions=doc["dimensions"] | dict(wide=dict(value=40, min=35, max=45)),
                         steps=[post, peg, beside(peg, 24) | dict(id="other"), pair, beside(hole, 14) | dict(needs=["pair"])])
        self.assertEqual({what: [f["name"] for f in made["features"]] for what, made in settle.less(doc, 0).items()},
                         {"without step peg": ["post", "other"], "without step other": ["post", "peg"], "without step pair": ["post", "peg", "other"]})

    def test_mistakes_change_the_part(self):
        for name, doc in DOCS.items():
            with self.subTest(name):
                right = design.history(doc)["features"]
                made = settle.mistakes(doc, 0)
                self.assertTrue(all(other["features"] != right for _, other in made))
                named = [what for what, _ in made]
                self.assertEqual(len(set(named)), len(named))
                # The limits allow a tenth more or less of nearly every size, or one more or less of a count.
                self.assertGreater(sum(what.endswith("is off") for what in named), 0.8 * len(doc["dimensions"]))

    def test_copies_of_a_step_that_is_left_out(self):
        """They go too, and a pattern of several steps keeps the others."""
        for name, doc in DOCS.items():
            history = design.history(doc)
            for feature in history["features"][1:]:
                rest = settle.without(history, feature["name"])
                here = {f["name"] for f in rest["features"]}
                self.assertNotIn(feature["name"], here, name)
                for one in rest["features"]:
                    if one.get("of", {}).get("type") == "features":
                        self.assertLessEqual(set(one["of"]["names"]), here)
                        self.assertTrue(one["of"]["names"])


@unittest.skipUnless(len(TOOLS) == 2, "needs the program and the toy adapter")
class Settling(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "post.json"
        self.path.write_text(json.dumps(POST))

    def kernel(self, name, spoil="pass"):
        path = self.folder / name
        path.write_text(f"#!{sys.executable}\n" + STAND_IN.format(toy=str(TOOLS[1]), name=name, spoil=spoil))
        path.chmod(0o755)
        return path

    def run_(self, *words):
        done = subprocess.run([sys.executable, "-B", ROOT / "tools/settle.py", self.path, *words], capture_output=True, text=True)
        return done.returncode, done.stdout + done.stderr

    def settled(self, *kernels, same_forms=()):
        return self.run_("--write", "--check", "--cli", TOOLS[0], "--work", self.folder, *(word for path in kernels for word in ("--adapter", path)),
                         *(["--same-forms", *same_forms] if same_forms else []))

    def test_two_kernels_that_agree(self):
        status, text = self.settled(self.kernel("one"), self.kernel("two"))
        self.assertEqual(status, 0, text)
        self.assertIn("the answers of 1 designs are settled", text)
        answers = json.loads(settle.kept(self.path).read_bytes())["parts"]
        self.assertEqual([*answers], ["post", "post--taller"])
        self.assertTrue(math.isclose(answers["post"]["volume"], 20 * 12 * 50))
        self.assertTrue(math.isclose(answers["post--taller"]["volume"], 20 * 12 * 56))
        self.assertEqual({kernel.split()[0] for kernel in answers["post"]["kernels"]}, {"one", "two"})
        # The toy cannot edit by faces, but it was asked to. The answer says nothing about that.
        self.assertEqual([*answers["post--taller"]["by_faces"]], ["history"])
        # If it was shown without a kernel that both forms ask for the same part, it says so, whatever a kernel made of them.
        # An answer that is there already says it as well, and nothing else of it changes.
        for again in False, True:
            with self.subTest(again=again):
                if again:
                    settle.kept(self.path).unlink()
                status, text = self.settled(self.kernel("one"), self.kernel("two"), same_forms=["post--taller"])
                self.assertEqual(status, 0, text)
                shown = json.loads(settle.kept(self.path).read_bytes())["parts"]
                self.assertEqual(shown["post--taller"], settle.signed(
                    answers["post--taller"] | dict(by_faces=answers["post--taller"]["by_faces"] | dict(forms="shown without a kernel"))))
                self.assertEqual(shown["post"], answers["post"])
        status, text = self.settled(self.kernel("one"), self.kernel("two"), same_forms=["post--taller", "post--wider"])
        self.assertEqual(status, 1, text)
        self.assertIn("no edit by faces is called post--wider", text)
        # And the cases that come of it.
        status, text = self.run_("--cases", self.folder / "cases")
        self.assertEqual((status, text), (0, "3 cases written\n"))
        done = subprocess.run([TOOLS[0], "run", "--suite", self.folder / "cases", "--adapter", TOOLS[1], "--split", "all", "--output", self.folder / "out"])
        self.assertEqual(done.returncode, 0)
        rows = json.loads((self.folder / "out/ledger.json").read_bytes())["rows"]
        self.assertEqual({row["id"]: row.get("grade") or row["verdict"] for row in rows},
                         {"post": "right", "post--taller": "right", "post--taller--by-faces": "unsupported-feature"})

    def test_only_what_is_new_is_settled(self):
        """The old answers stay, unless their points do not tell them from a new part."""
        first = self.kernel("one"), self.kernel("two")
        self.assertEqual(self.settled(*first)[0], 0)
        before = settle.kept(self.path).read_text()
        status, text = self.settled(self.kernel("three"), self.kernel("four"))
        self.assertEqual((status, text, settle.kept(self.path).read_text()), (0, "the answers of 1 designs are settled\n", before))
        # One edit that every point shows on the part before it, and one that only a point next to the end can show.
        for name, change, again in [("wider", "wide + 9", ["post--wider"]), ("bit", "tall + 0.01", ["post", "post--bit"])]:
            old = json.loads(settle.kept(self.path).read_bytes())["parts"]
            doc = json.loads(self.path.read_text())
            doc["edits"].append(dict(id=name, change={change.split()[0]: change}))
            self.path.write_text(json.dumps(doc))
            status, text = self.settled(self.kernel(f"three{name}"), self.kernel(f"four{name}"))
            self.assertEqual(status, 0, text)
            new = json.loads(settle.kept(self.path).read_bytes())["parts"]
            self.assertEqual([part for part in new if new[part] != old.get(part)], again)
            self.assertEqual({kernel.split()[0] for part in again for kernel in new[part]["kernels"]}, {f"three{name}", f"four{name}"})

    def test_no_agreement(self):
        one = self.kernel("one")
        for others, words in [
                ([], "two kernels that share no code"), ([one], "two adapters are called one "),
                ([self.kernel("off", "body['volume'] *= 1 + 1e-5")], "no two kernels make the same part"),
                ([self.kernel("shut", "got = dict(protocol='lupabench/1', status='refused', reason='no')")], "no two kernels make the same part"),
                # The right numbers, and another shape.
                ([self.kernel("bent", "body.get('mesh', dict(positions=[0]))['positions'][0] -= 3")], "do not make the same part")]:
            with self.subTest(words):
                status, text = self.settled(one, *others)
                self.assertEqual(status, 1, text)
                self.assertIn(words, text)
                self.assertFalse(settle.kept(self.path).exists())

    def test_a_dimension_that_changes_nothing(self):
        """The bore goes on in the air above, so no part shows how far."""
        bore = dict(id="bore", type="extrude", operation="cut", needs=["post"]) | {"from": -1, "to": "tall + far"}
        bore["sketch"] = POST["steps"][0]["sketch"] | dict(regions=[dict(outer=dict(circle=dict(center=["wide / 2", 6], diameter=4)))])
        far = dict(far=dict(value=3, min=1, max=9))
        self.path.write_text(json.dumps(POST | dict(dimensions=POST["dimensions"] | far, steps=[*POST["steps"], bore])))
        status, text = self.settled(self.kernel("one"), self.kernel("two"))
        self.assertEqual(status, 1, text)
        self.assertIn("no test point shows that it is another part if far is off", text)

    def test_a_lip_that_is_too_low_for_a_tenth(self):
        """The judge sees the larger mistake, and calls it another part."""
        self.path.write_text(json.dumps(lip_post(0.01)))
        status, text = self.settled(self.kernel("one"), self.kernel("two"))
        self.assertEqual(status, 0, text)
        self.assertIn("1 sizes are off by more than a tenth: lip is off", text)
        self.assertEqual(settle.checked(self.path), [])

    def test_two_kernels_with_the_same_mistake(self):
        """They agree, and the points of the recipe checker do not."""
        spoil = "p = body.get('mesh', {'positions': []})['positions']; p[2::3] = [z * 1.1 for z in p[2::3]]; body['volume'] *= 1.1; body['bbox']['max'][2] *= 1.1; " \
                "body['area'] += 2 * (20 + 12) * 0.1 * body['bbox']['max'][2] / 1.1"
        status, text = self.settled(self.kernel("one", spoil), self.kernel("two", spoil))
        self.assertEqual(status, 1, text)
        self.assertFalse(settle.kept(self.path).exists())


if __name__ == "__main__":
    unittest.main()
