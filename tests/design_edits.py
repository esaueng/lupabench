"""The plans of edits in `designs/edits`, the answers after each edit, and the jobs that come of them.

    python3 -B tests/design_edits.py [CLI TOY]

With the program and the toy adapter it settles a small plan with two kernels that are both the toy, and runs its jobs."""

import contextlib
import copy
import hashlib
import io
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import design
import design_edits
import design_jobs
import settle
import step_edges
import trial
from suites import write_suite

TOOLS = [Path(word).resolve() for word in sys.argv[1:]]
sys.argv = sys.argv[:1]
PATHS = sorted((ROOT / "designs/edits").glob("*.json"))
TOP = {"type": "extreme", "direction": [0, 0, 1]}
RAISED = lambda name, to: {"id": name, "change": {"tall": to}, "direct": [{"type": "move_faces", "faces": [TOP], "to": [0, 0, "tall"]}]}
SKETCH = lambda outer: {"frame": {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0]}, "regions": [{"outer": outer}]}
POST = {
    "format": "lupabench.design/1", "id": "post", "family": "post", "purpose": "Holds a rope.", "covers": [],
    "dimensions": {"wide": {"value": 20, "min": 10, "max": 40}, "tall": {"value": 50, "min": 20, "max": 90}},
    "limits": ["wide < tall"],
    "steps": [{"id": "post", "type": "extrude", "operation": "new", "from": 0, "to": "tall", "sketch": SKETCH({"rectangle": {"from": [0, 0], "to": ["wide", 12]}})}],
    "edits": [RAISED("taller", "tall + 6"), RAISED("lower", "tall - 9"), {"id": "wider", "change": {"wide": "wide + 4"}}],
}
PLAN = {
    "format": "lupabench.edit-plan/1", "design": "post", "alone": [{"edit": "taller", "share": 0.5}],
    "row": [{"edit": "taller"}, {"edit": "lower", "share": -0.5}, {"edit": "taller", "share": -1}],
}
# The same with two holes, one beside the other, that an edit takes away, and with a step that an edit adds.
HOLE = dict(id="hole", type="extrude", operation="cut", needs=["post"], sketch=SKETCH({"circle": {"center": [4, 6], "diameter": "wide / 5"}})) | {"from": -1, "to": "tall + 1"}
HOLES = dict(id="holes", type="linear_pattern", needs=["post"], of=["hole"], along=[dict(step=[8, 0, 0], count=2)])
KNOB = dict(id="knob", type="extrude", operation="join", needs=["post"], sketch=SKETCH({"circle": {"center": [15, 2], "diameter": 1}}), after="post") | {"from": "tall - 1", "to": "tall + 2"}
NO_HOLES = {"id": "no-holes", "remove": ["hole", "holes"], "direct": [{"type": "delete_faces", "faces": [{"type": "through", "point": [x, 6, 9]} for x in ("4 + wide / 10", "12 + wide / 10")]}]}
HOLED = POST | dict(steps=[*POST["steps"], HOLE, HOLES], edits=[*POST["edits"], NO_HOLES, dict(id="knob", add=[KNOB]), dict(id="third", add=[HOLES | dict(id="third", after="post", along=[dict(step=[0, 3, 0], count=2)])])])


class Case(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "edits/post.json"
        self.path.parent.mkdir()

    def write(self, plan=PLAN, doc=POST):
        (self.folder / "post.json").write_text(json.dumps(doc))
        self.path.write_text(json.dumps(plan))
        return self.path


class Ours(unittest.TestCase):
    """The plans of the twenty designs."""

    def test_each_design_has_ten_edits_in_a_row(self):
        self.assertEqual([path.name for path in PATHS], sorted(path.name for path in (ROOT / "designs").glob("*.json")))
        for path in PATHS:
            with self.subTest(path.stem):
                doc, plan = design_edits.read(path)
                self.assertEqual((len(plan["row"]), plan["alone"]), (10, []))
                named = [design_edits.called(one) for one in plan["row"]]
                self.assertTrue(all(a != b for a, b in zip(named, named[1:])))
                # The edits alone are in the other plan of the design.
                self.assertEqual(len(design_jobs.read(ROOT / "designs" / path.name)[1]["edits"]), 3)

    def test_every_step_of_a_job_has_its_answer(self):
        """And no two of them are the same part."""
        for path in PATHS:
            with self.subTest(path.stem):
                doc, plan = design_edits.read(path)
                answers = json.loads(settle.kept(path).read_bytes())
                self.assertEqual([*answers["parts"]], [f"{doc['id']}--{state}" for state in design_edits.asked(plan)])
                self.assertEqual(settle.written(answers) + "\n", settle.kept(path).read_text())
                (key, job, data, why), = design_edits.documents(path, lambda name, answer: (b"a file", "a kernel"))
                self.assertEqual((key, data, why), (f"{doc['id']}--row", b"a file", None))
                job = json.loads(job)
                self.assertEqual(job["start"]["by"], "a kernel")
                self.assertEqual([step["type"] for step in job["steps"]], ["edit"] * 10 + ["save", "reopen"])
                self.assertEqual([step["expected"] for step in job["steps"][:10]], [design_jobs.expected(part) for part in answers["parts"].values()])
                known = [(part["volume"], part["area"], str(part["bbox"]), str(part["points"])) for part in answers["parts"].values()]
                self.assertEqual(len({*known}), 10)


class Plans(Case):
    def test_how_far_an_edit_goes(self):
        doc, plan = design_edits.read(self.write())
        self.assertEqual(design_edits.asked(plan), ["taller", "r1", "r1--r2", "r1--r2--r3"])
        tall = lambda state: design.sizes_of(design.edited(doc, state))["tall"]
        self.assertEqual([tall(state) for state in design_edits.asked(plan)], [53, 56, 60.5, 54.5])
        self.assertEqual(design_edits.live(doc, "taller")[0]["by"], [0, 0, 3])
        self.assertEqual(design_edits.live(design.edited(doc, "r1"), "r2")[0]["by"], [0, 0, 4.5])
        self.assertEqual(design_edits.checked(self.path), [])

    def test_what_was_taken_away_comes_back_last(self):
        """In the sizes of then, and under the names that it had."""
        row = [dict(edit="no-holes"), dict(edit="taller"), dict(edit="no-holes", back=True), dict(edit="knob"), dict(edit="no-holes")]
        doc, plan = design_edits.read(self.write(PLAN | dict(row=row), HOLED))
        self.assertEqual(design_edits.checked(self.path), [])
        states = [design.edited(doc, state) for state in design_edits.asked(plan)[1:]]
        self.assertEqual([[step["id"] for step in state["steps"]] for state in states],
                         [["post"], ["post"], ["post", "hole", "holes"], ["post", "hole", "holes", "knob"], ["post", "knob"]])
        hole, holes = design_edits.live(states[1], "r3")
        self.assertEqual((hole["type"], hole["operation"], holes["of"]), ("extrude", "cut", dict(type="features", names=["hole"])))
        self.assertEqual(hole["to"], 57)
        # In the design the knob comes right after the post. To a finished part it can only be added last.
        knob, = design_edits.live(states[2], "r4")
        self.assertEqual(knob["name"], "knob")
        self.assertEqual([one["type"] for one in design_edits.live(states[3], "r5")], ["delete_faces"])
        self.assertEqual([design_edits.called(one) for one in plan["row"]], ["no-holes", "taller", "no-holes-back", "knob", "no-holes"])

    def test_a_size_that_nothing_has_any_more_does_not_make_another_part(self):
        """The hole gets wider, and then it is taken away again. That is the part from before it came back."""
        bore = {"bore": {"value": 4, "min": 2, "max": 6}}
        hole = HOLE | dict(sketch=SKETCH({"circle": {"center": [4, 6], "diameter": "bore"}}))
        gone = {"id": "no-hole", "remove": ["hole"], "direct": [{"type": "delete_faces", "faces": [{"type": "through", "point": ["4 + bore / 2", 6, 9]}]}]}
        wider = {"id": "wider", "change": {"bore": "bore + 1"}, "direct": [{"type": "resize_hole", "faces": [{"type": "through", "point": ["4 + bore / 2", 6, 9]}], "diameter": "bore"}]}
        doc = POST | dict(dimensions=POST["dimensions"] | bore, steps=[*POST["steps"], hole], edits=[*POST["edits"][:1], gone, wider])
        row = [dict(edit="no-hole"), dict(edit="taller"), dict(edit="no-hole", back=True), dict(edit="wider")]
        self.assertEqual(design_edits.checked(self.write(dict(PLAN, alone=[], row=row), doc)), [])
        found = design_edits.checked(self.write(dict(PLAN, alone=[], row=[*row, dict(edit="no-hole")]), doc))
        self.assertEqual(found, ["post: after edit 5 the part is the same as after edit 2, so nothing tells them apart"])

    def test_another_size_has_the_edits_of_its_design(self):
        (self.folder / "versions").mkdir()
        larger = copy.deepcopy(POST) | dict(id="post-v4", edits=[])
        larger["dimensions"]["tall"]["value"] = 80
        (self.folder / "versions/post-v4.json").write_text(json.dumps(larger))
        self.write()
        path = self.path.with_name("post-v4.json")
        path.write_text(json.dumps(PLAN | dict(design="post-v4", edits_of="post", row=PLAN["row"][:1])))
        doc, plan = design_edits.read(path)
        self.assertEqual(design.sizes_of(design.edited(doc, "taller"))["tall"], 83)
        # Without the name of the other one it has no edits.
        path.write_text(json.dumps(PLAN | dict(design="post-v4")))
        self.assertIn("has no edit 'taller'", design_edits.checked(path)[0])
        larger["limits"] = []
        (self.folder / "versions/post-v4.json").write_text(json.dumps(larger))
        path.write_text(json.dumps(PLAN | dict(design="post-v4", edits_of="post")))
        self.assertIn("post-v4 is not post in another size", design_edits.checked(path)[0])

    def test_what_a_plan_must_not_have(self):
        for change, words in (
            (dict(format="lupabench.edit-plan/2"), "is not the plan of"),
            (dict(design="other"), "is not the plan of other"),
            (dict(alone=[dict(edit="tallest")]), "has no edit 'tallest'"),
            (dict(alone=[dict(edit="taller"), dict(edit="taller", share=0.5)]), "each edit alone is another one"),
            (dict(alone=[dict(edit="taller", back=True)]), "only what this edit alone has taken away"),
            (dict(alone=[dict(edit="wider")]), "nobody can do this to a finished part"),
            (dict(alone=[dict(edit="taller", share=0)]), "a share is at most 2 either way and not zero"),
            (dict(alone=[dict(edit="taller", share=2.5)]), "a share is at most 2"),
            (dict(alone=[dict(edit="taller", share=True)]), "a share is at most 2"),
            (dict(alone=[dict(edit="taller", back=False)]), "back is true or not there"),
            (dict(row=[dict(edit="no-holes"), dict(edit="taller"), dict(edit="no-holes", back="false")]), "back is true or not there, and has no share"),
            (dict(row=[dict(edit="no-holes"), dict(edit="taller"), dict(edit="no-holes", back=True, share=1)]), "back is true or not there, and has no share"),
            (dict(alone=[dict(edit="no-holes", share=0.5)]), "only an edit that changes nothing but sizes"),
            (dict(alone=[dict(edit="knob", share=0.5)]), "nobody can do this to a finished part"),
            (dict(alone=[dict(edit="third")]), "third copies hole, which a finished part does not know by its name"),
            (dict(row=[dict(edit="no-holes", back=True)]), "only what this edit alone has taken away"),
            (dict(row=[dict(edit="no-holes"), dict(edit="no-holes")]), "it removes 'hole', and there is no such step"),
            (dict(row=[dict(edit="lower")] * 4), "outside its range"),
            (dict(row=[dict(edit="taller"), dict(edit="lower"), dict(edit="lower", share=-1)]), "the same as after edit 1"),
            (dict(row=[dict(edit="taller"), dict(edit="taller", share=-1)]), "the same as the design itself"),
            (dict(row=[dict(edit="taller"), dict(edit="taller", share=0.5)]), "edit 2 is the one before it again"),
        ):
            with self.subTest(words):
                found = design_edits.checked(self.write(PLAN | change, HOLED))
                self.assertTrue(any(words in line for line in found), found)
        for name in "r2", "row":
            edits = [*POST["edits"], RAISED(name, "tall + 1")]
            self.assertIn(f"has an edit {name}, which is the name of a row or of a place in one", design_edits.checked(self.write(PLAN, POST | dict(edits=edits)))[0])

    def test_the_mistakes_of_an_edit(self):
        """It is not done, goes too far, or another one is done in its place. What the design itself is counts as well."""
        doc, plan = design_edits.read(self.write())
        asked = design_edits.asked(plan)
        found = {what: made["features"][0] for what, made in settle.mistakes(doc, 2, asked)}
        self.assertEqual([*found], ["the edit goes too far", "taller is done instead", "lower is done instead", "wider is done instead", "the part of post", "the part of post--taller",
                                    "the part of post--r1", "the part of post--r1--r2--r3"])
        # The one alone goes half as far as the design says, and so it does here.
        self.assertEqual({what: one["to"] for what, one in found.items()}, dict(zip(found, [60.95, 59, 47, 56, 50, 53, 56, 54.5])))
        # Where the limits allow no more, it does not go far enough. And if nothing shows a tenth, a half.
        low = doc | dict(dimensions=doc["dimensions"] | dict(tall=dict(value=50, min=20, max=60.5)))
        far = lambda *given: dict(settle.mistakes(*given))["the edit goes too far"]["features"][0]["to"]
        self.assertEqual((far(low, 2, asked), far(doc, 2, asked, {"the edit goes too far": 0.5})), (60.05, 58.25))
        # A design that is asked for with all its edits has none of these.
        self.assertEqual([what for what, _ in settle.mistakes(POST, 1)], ["the part of post", "the part of post--lower", "the part of post--wider"])

    def test_a_step_out_of_its_place_is_not_another_edit(self):
        """A knob that is added last, and not where the design has it, makes the same part."""
        doc, plan = design_edits.read(self.write(PLAN | dict(row=[dict(edit="knob")]), HOLED))
        found = [what for what, _ in settle.mistakes(doc, 1, design_edits.asked(plan))]
        self.assertEqual(found, ["without step knob", "taller is done instead", "lower is done instead", "wider is done instead", "no-holes is done instead", "the part of post",
                                 "the part of post--taller"])

    def test_another_step_in_its_place_is_another_edit(self):
        """Also in the place of one that comes back."""
        peg = dict(id="peg", add=[KNOB | dict(id="peg", sketch=SKETCH({"circle": {"center": [10, 2], "diameter": 1}}))])
        row = [dict(edit="knob"), dict(edit="no-holes"), dict(edit="taller"), dict(edit="no-holes", back=True)]
        doc, plan = design_edits.read(self.write(PLAN | dict(row=row), HOLED | dict(edits=[*HOLED["edits"], peg])))
        planted = lambda k: {what: made for what, made in settle.mistakes(doc, k, design_edits.asked(plan)) if what.endswith("is done instead")}
        self.assertEqual([*planted(1)], [f"{name} is done instead" for name in ("taller", "lower", "wider", "no-holes", "peg")])
        self.assertEqual({f["name"] for f in planted(1)["peg is done instead"]["features"]}, {"post", "hole", "holes", "peg"})
        # One that adds only some of the steps is another edit as well. One that adds the same is not.
        both = dict(id="both", add=[*HOLED["edits"][-2]["add"], *peg["add"]])
        doc, plan = design_edits.read(self.write(PLAN | dict(row=[dict(edit="both")]), HOLED | dict(edits=[*HOLED["edits"], peg, both, both | dict(id="again")])))
        self.assertEqual([*planted(1)], [f"{name} is done instead" for name in ("taller", "lower", "wider", "no-holes", "knob", "peg")])
        doc, plan = design_edits.read(self.write(PLAN | dict(row=row), HOLED | dict(edits=[*HOLED["edits"], peg])))
        # The knob is there by now, so it cannot come again.
        self.assertEqual([*planted(4)], [f"{name} is done instead" for name in ("taller", "lower", "wider", "peg")])


class Files(Case):
    """Which file a job gets, and what becomes of one that cannot be."""

    def setUp(self):
        super().setUp()
        self.start = design_edits.load(self.write().parent.parent / "post.json")
        self.answers = {"post--taller": 53, "post--r1": 56, "post--r1--r2": 60.5, "post--r1--r2--r3": 54.5}
        for path in self.folder / "answers/post.json", settle.kept(self.path):
            path.parent.mkdir()
        self.settle(self.start, [None], self.folder / "answers/post.json", {"post": 50})
        self.settle(*settle.read(self.path), settle.kept(self.path), self.answers)

    def settle(self, doc, asked, path, heights):
        """Write answers as if they were settled."""
        parts = {}
        for history, direct in settle.forms(doc, asked):
            if tall := heights.get(name := history["id"]):
                part = dict(history=settle.digest(history), volume=240 * tall, area=480 + 64 * tall, bbox=dict(min=[0, 0, 0], max=[20, 12, tall]), shells=1, clearance=0.5,
                            points=dict(post=[[[1, 1, tall - 0.5], True], [[1, 1, tall + 0.5], False]]))
                parts[name] = settle.signed(part | (dict(by_faces=dict(history=settle.digest(direct))) if direct else {}))
        path.write_text(json.dumps(dict(parts=parts)))

    def found(self, chosen=lambda name, answer: (b"a file", None)):
        return {key: (json.loads(job) if job else None, why) for key, job, _, why in design_edits.documents(self.path, chosen)}

    def test_the_jobs(self):
        found = self.found()
        self.assertEqual([*found], ["post--taller", "post--row"])
        alone, row = (job for job, _ in found.values())
        self.assertEqual(alone["start"], dict(file=hashlib.sha256(b"a file").hexdigest(), expected=alone["start"]["expected"]))
        self.assertEqual(alone["start"]["expected"]["bbox"]["max"][2], 50)
        self.assertEqual([(step["name"], step["expected"]["bbox"]["max"][2]) for step in alone["steps"]], [("taller", 53)])
        self.assertEqual([(step.get("name", step["type"]), step.get("expected", {}).get("volume")) for step in row["steps"]],
                         [("taller", 240 * 56), ("lower", 240 * 60.5), ("taller", 240 * 54.5), ("save", None), ("reopen", None)])
        self.assertEqual(row["parameters"], dict(design="post", edits_of="post", family="post", task="row", steps=1))

    def test_missing_jobs(self):
        """They are named, each with the reason. A row needs every answer on its way."""
        self.assertEqual({key: why for key, (_, why) in self.found(lambda *_: (None, None)).items()}, dict.fromkeys(["post--taller", "post--row"], "no file to start from"))
        self.settle(*settle.read(self.path), settle.kept(self.path), {name: tall for name, tall in self.answers.items() if name != "post--r1--r2"})
        self.assertEqual({key: why for key, (_, why) in self.found().items()}, {"post--taller": None, "post--row": "no settled answer"})
        settle.kept(self.path).unlink()
        self.assertEqual({why for _, why in self.found().values()}, {"no settled answer"})
        (self.folder / "answers/post.json").unlink()
        self.assertEqual({why for _, why in self.found().values()}, {"no settled answer"})

    def test_an_answer_to_something_else(self):
        """A plan asks for another amount than the one that was settled. Or the design has changed, or the answer itself."""
        old = "an answer was settled for something else"
        self.write(PLAN | dict(alone=[dict(edit="taller", share=0.25)]))
        self.assertEqual({key: why for key, (_, why) in self.found().items()}, {"post--taller": old, "post--row": None})
        self.write(PLAN | dict(row=[*PLAN["row"][:2], dict(edit="taller", share=-0.75)]))
        self.assertEqual({key: why for key, (_, why) in self.found().items()}, {"post--taller": None, "post--row": old})
        self.write(PLAN, POST | dict(dimensions=POST["dimensions"] | dict(tall=dict(value=51, min=20, max=90))))
        self.assertEqual({why for _, why in self.found().values()}, {old})
        self.write()
        saved = json.loads(settle.kept(self.path).read_bytes())
        saved["parts"]["post--taller"]["volume"] += 1
        settle.kept(self.path).write_text(json.dumps(saved))
        self.assertEqual({key: why for key, (_, why) in self.found().items()}, {"post--taller": old, "post--row": None})
        # Whatever is in the file, the other jobs come.
        for some in None, [], "right", {}, dict(volume=1):
            saved["parts"]["post--taller"] = some
            settle.kept(self.path).write_text(json.dumps(saved))
            self.assertEqual({key: why for key, (_, why) in self.found().items()}, {"post--taller": old, "post--row": None})

    def test_one_file_that_is_not_there(self):
        """The jobs of the other designs come all the same."""
        other = self.folder / "edits/pole.json"
        (self.folder / "pole.json").write_text(json.dumps(POST | dict(id="pole")))
        other.write_text(json.dumps(PLAN | dict(design="pole")))
        self.settle(POST | dict(id="pole"), [None], self.folder / "answers/pole.json", {"pole": 50})
        self.settle(*settle.read(other), settle.kept(other), {name.replace("post", "pole"): tall for name, tall in self.answers.items()})
        (self.folder / "pole.step").write_text("a file")
        out = io.StringIO()
        words = ["design_edits.py", self.path, other, "--files", self.folder, "--output", self.folder / "suite"]
        with patch.object(step_edges, "fault", lambda data: None), patch.object(sys, "argv", [*map(str, words)]), contextlib.redirect_stdout(out):
            self.assertEqual(design_edits.main(), 0)
        missing = f"{self.folder}/post.step is not there"
        self.assertEqual(out.getvalue().splitlines(), ["2 jobs written", "2 jobs are missing", f"post--taller: {missing}", f"post--row: {missing}"])

    def test_the_file_that_an_index_has_chosen(self):
        files, index = self.folder / "files", self.folder / "start-files.json"
        for name in "one", "two":
            (files / name).mkdir(parents=True)
            (files / name / "post.step").write_text(name)
        (files / "post.step").write_text("plain")
        part = dict(answer="50", start="two", files={name: dict(sha256=hashlib.sha256(name.encode()).hexdigest()) for name in ("one", "two")})
        kernels = [dict(name="one", called="ONE"), dict(name="two", called="TWO v2")]
        with patch.object(step_edges, "fault", lambda data: None):
            self.assertEqual(design_edits.files(files, None)("post", dict(digest="50")), (b"plain", None))
            for change, wanted in ((dict(), (b"two", "TWO v2")), (dict(start="one"), (b"one", "ONE")), (dict(start=None), (None, None))):
                index.write_text(json.dumps(dict(folder="1234", kernels=kernels, parts=dict(post=part | change))))
                self.assertEqual(design_edits.files(files, index)("post", dict(digest="50")), wanted)
                self.assertEqual(design_edits.files(files, index)("pole", dict(digest="50")), (None, None))
            # Without a folder it is the one beside the index.
            (self.folder / "1234").mkdir()
            files.rename(self.folder / "1234/files")
            index.write_text(json.dumps(dict(folder="1234", kernels=kernels, parts=dict(post=part))))
            self.assertEqual(design_edits.files(None, index)("post", dict(digest="50")), (b"two", "TWO v2"))
            files = self.folder / "1234/files"
            for change in dict(answer="51"), dict(files=part["files"] | dict(two=part["files"]["one"])):
                index.write_text(json.dumps(dict(kernels=kernels, parts=dict(post=part | change))))
                with self.assertRaisesRegex(ValueError, "is not the file that the index has for this design"):
                    design_edits.files(files, index)("post", dict(digest="50"))
        with self.assertRaisesRegex(design_edits.NoFile, "no job can start from .*post.step"):
            design_edits.files(files, None)("post", dict(digest="50"))
        with self.assertRaisesRegex(design_edits.NoFile, "pole.step is not there"):
            design_edits.files(files, None)("pole", dict(digest="50"))


# The toy under another name. Only the greeting has the name in it.
RENAMED = """#!{python}
import subprocess, sys
with subprocess.Popen([{toy!r}], stdout=-1) as child:
    for line in child.stdout:
        sys.stdout.buffer.write(line.replace(b'"kernel":"toy"', b'"kernel":"{name}"'))
        sys.stdout.flush()
"""


@unittest.skipUnless(len(TOOLS) == 2, "needs the program and the toy adapter")
class Whole(Case):
    def kernel(self, name):
        path = self.folder / name
        path.write_text(RENAMED.format(python=sys.executable, toy=str(TOOLS[1]), name=name))
        path.chmod(0o755)
        return path

    def settled(self, path):
        words = [path, "--write", "--check", "--cli", TOOLS[0], "--work", self.folder, "--adapter", self.kernel("one"), "--adapter", self.kernel("two")]
        return subprocess.run([sys.executable, "-B", ROOT / "tools/settle.py", *words], capture_output=True, text=True)

    def run_(self, records, name):
        """How far each job comes, with the toy as the kernel."""
        write_suite(self.folder / name, "job", "designs", "Apache-2.0", records)
        words = ["--suite", self.folder / name, "--adapter", TOOLS[1], "--reference-adapter", self.kernel("one"), "--split", "all", "--output", self.folder / f"{name}-out"]
        done = subprocess.run([TOOLS[0], "run", *words], capture_output=True, text=True)
        self.assertTrue((self.folder / f"{name}-out/ledger.json").is_file(), done.stderr)
        return {row["id"]: (row["verdict"], [step["step"] for step in row["job"]["steps"]] if "job" in row else None, row["start_file"]["own"])
                for row in json.loads((self.folder / f"{name}-out/ledger.json").read_bytes())["rows"]}

    def test_from_the_plan_to_the_finished_job(self):
        """Two kernels that are both the toy settle the answers. Then the toy does the jobs, from a file of its own."""
        self.write()
        for path in self.folder / "post.json", self.path:
            done = self.settled(path)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("the answers of 1 designs are settled", done.stdout)
        answers = json.loads(settle.kept(self.path).read_bytes())["parts"]
        self.assertEqual({name: round(part["volume"] / 240, 6) for name, part in answers.items()},
                         {"post--taller": 53, "post--r1": 56, "post--r1--r2": 60.5, "post--r1--r2--r3": 54.5})
        self.assertTrue(all("by_faces" in part for part in answers.values()))
        # A point of each answer is on the other side before the edit.
        doc, plan = design_edits.read(self.path)
        for state in design_edits.asked(plan):
            before = settle.recipe.Body(settle.asked_for(doc, state.rpartition("--")[0]))
            self.assertTrue(any(settle.shows(before, point) for some in answers[f"post--{state}"]["points"].values() for point in some), state)
        file = self.folder / "post.step"
        self.assertTrue(trial.saved(trial.Kernel("toy", TOOLS[1], None, "", "", "", True, "toy"), doc | dict(edits=[]), file))
        records = [(key, job, data) for key, job, data, why in design_edits.documents(self.path, lambda name, answer: (file.read_bytes(), "toy"))]
        self.assertEqual({key: (verdict, own) for key, (verdict, _, own) in self.run_(records, "jobs").items()}, {"post--taller": ("match", True), "post--row": ("match", True)})
        # The same, but what is asked for goes a little too far.
        broken = [(key, job.replace(b"4.5]", b"4.6]"), data) for key, job, data in records]
        self.assertNotEqual(broken, records)
        self.assertEqual({key: verdict for key, (verdict, *_) in self.run_(broken, "broken").items()}, {"post--taller": "match", "post--row": "mismatch"})

    def test_an_edit_that_no_point_shows(self):
        """A plan whose edit is too small to be seen is not settled, and no kernel has a say in that."""
        self.write(PLAN | dict(alone=[dict(edit="taller", share=1e-5)], row=[]))
        done = self.settled(self.path)
        self.assertEqual(done.returncode, 1)
        self.assertIn("post--taller: no test point shows that it is another part if the edit goes too far", done.stderr)
        self.assertFalse(settle.kept(self.path).exists())


if __name__ == "__main__":
    unittest.main()
