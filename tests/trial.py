"""The jobs of the designs, and the trial with the toy kernel.

    python3 -B tests/trial.py [CLI TOY]

With the program and the toy adapter it runs a trial of one design with two kernels that are both the toy."""

import copy
import itertools
import json
import math
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import design
import design_jobs
import step_edges
import step_file
import suites
import trial
from jobs import Shape

TOOLS = [Path(word).resolve() for word in sys.argv[1:]]
sys.argv = sys.argv[:1]
PATHS = sorted((ROOT / "designs").glob("*.json"))
TOP = {"type": "extreme", "direction": [0, 0, 1]}
RAISED = lambda name, to: {"id": name, "change": {"tall": to}, "direct": [{"type": "move_faces", "faces": [TOP], "to": [0, 0, "tall"]}]}
POST = {
    "format": "lupabench.design/1", "id": "post", "family": "post", "purpose": "Holds a rope.", "covers": [],
    "dimensions": {"wide": {"value": 20, "min": 10, "max": 40}, "tall": {"value": 50, "min": 20, "max": 90}},
    "limits": ["wide < tall"],
    "steps": [{"id": "post", "type": "extrude", "operation": "new", "from": 0, "to": "tall",
               "sketch": {"frame": {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0]},
                          "regions": [{"outer": {"rectangle": {"from": [0, 0], "to": ["wide", 12]}}}]}}],
    "edits": [RAISED("taller", "tall + 6"), RAISED("lower", "tall - 9"), RAISED("higher", "tall + 1")],
}
PLAN = {
    "format": "lupabench.job-plan/1", "design": "post", "edits": ["taller", "lower", "higher"],
    "refuse": {"edit": "lower", "request": "N5", "why": "There is no such face", "set": {"faces": [{"type": "through", "point": ["9 * wide", 0, 0]}]}},
    "cancel": {"after": 1, "at": {"origin": [10, 6, 0], "x": [1, 0, 0], "y": [0, -1, 0]}, "size": 8, "deep": 0.4},
    "rebuild": {"id": "wider", "covers": ["K3"], "change": {"wide": "wide + 2"}, "keeps": None},
}


def block(wide, tall):
    """The answer for the post in this size."""
    box = dict(min=[0, 0, 0], max=[wide, 12, tall])
    points = [[[1, 1, tall - 0.5], True], [[1, 1, tall + 0.5], False], [[wide - 0.5, 6, 9], True], [[wide + 0.5, 6, 9], False]]
    return dict(volume=12 * wide * tall, area=2 * (12 * wide + 12 * tall + wide * tall), bbox=box, shells=1, clearance=0.5, points=dict(post=points))


ANSWERS = {
    "post": block(20, 50), "post--taller": block(20, 56), "post--lower": block(20, 41), "post--higher": block(20, 51), "post--wider": block(22, 50),
    "post--taller--lower": block(20, 47), "post--taller--lower--higher": block(20, 48),
}


class Plans(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "post.json"

    def write(self, plan=PLAN, doc=POST):
        for name, what in (("", doc), ("jobs", plan), ("answers", dict(parts=ANSWERS))):
            (self.folder / name).mkdir(exist_ok=True)
            (self.folder / name / "post.json").write_text(json.dumps(what))
        return self.path

    def test_every_design_has_a_plan(self):
        """Three edits by faces for each, an early change that a fillet has to follow wherever there is one, and all three kinds of impossible requests."""
        self.assertEqual(sorted(path.name for path in (ROOT / "designs/jobs").iterdir()), [path.name for path in PATHS])
        asked = set()
        for path in PATHS:
            with self.subTest(path.stem):
                doc, plan = design_jobs.read(path)
                self.assertEqual(plan, json.loads(design_jobs.plan_of(path).read_text()))
                self.assertEqual([*design_jobs.late(doc, plan)], [])
                asked.add(plan["refuse"]["request"])
                self.assertIn("K3", plan["rebuild"]["covers"])
                self.assertEqual("K4" in plan["rebuild"]["covers"], plan["rebuild"]["keeps"] is not None)
        self.assertEqual(asked, set(design_jobs.IMPOSSIBLE))

    def test_the_jobs_of_every_design(self):
        """Seven each. A kernel gets the same requests alone and in a row, and every answer is a settled one."""
        for path in PATHS:
            with self.subTest(path.stem):
                doc, plan = design_jobs.read(path)
                answers = json.loads((path.parent / "answers" / path.name).read_bytes())
                made = {key.rpartition("--")[2]: json.loads(data) for key, data, _ in design_jobs.documents(doc, plan, answers, b"a file", "a kernel")}
                self.assertEqual({task: job["start"].get("by") for task, job in made.items()}, dict.fromkeys(design_jobs.TASKS, "a kernel") | dict(build=None))
                self.assertEqual([*made], [*design_jobs.TASKS])
                whole = made["whole"]["steps"]
                self.assertEqual(sorted(step["type"] for step in whole), ["cancel", *["edit"] * 3, "refuse", "reopen", "save"])
                self.assertEqual([step["type"] for step in whole[-2:]], ["save", "reopen"])
                names = [step["name"] for step in whole if step["type"] == "edit"]
                self.assertEqual(names, plan["edits"])
                known = [design_jobs.expected(part) for part in answers["parts"].values()]
                for job in made.values():
                    for step in (job["start"], *job["steps"]):
                        if "expected" in step and step.get("type") != "cancel":
                            self.assertIn(json.loads(json.dumps(step["expected"])), known)
                # The impossible request comes right before its twin, in which one thing differs.
                for steps in whole, made["refuse"]["steps"]:
                    at = next(k for k, step in enumerate(steps) if step["type"] == "refuse")
                    self.assertEqual(steps[at]["name"], steps[at + 1]["name"])
                    self.assertEqual(sum(a != b for a, b in zip(steps[at]["features"], steps[at + 1]["features"], strict=True)), 1)
                # The holes that nobody waits for take away what they should.
                cancel = next(step for step in whole if step["type"] == "cancel")
                before = made["build"]["start"]["expected"] if whole[0] is cancel else whole[[*whole].index(cancel) - 1].get("expected")
                if before:
                    self.assertLess(cancel["expected"]["volume"], before["volume"])
                    self.assertGreater(cancel["expected"]["area"], before["area"])

    def test_the_small_holes_have_test_points(self):
        """A kernel that is done with them before anybody gives them up has to have them in their places."""
        for path in PATHS:
            with self.subTest(path.stem):
                doc, plan = design_jobs.read(path)
                (speck, _), _, _, points, near = design_jobs.slow(doc, plan)
                circle, turn = speck["profiles"][0]["profile"]["outer"]["segments"][0], design_jobs.placed(plan["cancel"]["at"])
                pitch, deep = plan["cancel"]["size"] / design_jobs.MANY, plan["cancel"]["deep"]
                origin = turn(0, 0, 0)
                ways = [[c - o for c, o in zip(turn(*one), origin)] for one in ((1, 0, 0), (0, 1, 0), (0, 0, 1))]

                def gap(p, shift=(0, 0)):
                    """How far a point is from the wall of the closest hole, and less than nothing inside one."""
                    u, v, w = (sum((c - o) * a for c, o, a in zip(p, origin, way)) for way in ways)
                    self.assertAlmostEqual(w, -deep / 2)
                    off = [a - s - pitch * min(max(round((a - s) / pitch - 0.5), -design_jobs.MANY // 2), design_jobs.MANY // 2 - 1) - pitch / 2 for a, s in zip((u, v), shift)]
                    return math.hypot(*off) - circle["radius"]

                self.assertEqual(len(points), 45)
                for p, inside in points:
                    self.assertEqual(gap(p) > 0, inside)
                    self.assertGreaterEqual(min(abs(gap(p)), deep / 2), near * (1 - 1e-9))
                # By a twentieth of the width of a hole, whichever way.
                for k in range(64):
                    shift = [circle["radius"] / 10 * f(k * math.pi / 32) for f in (math.cos, math.sin)]
                    self.assertTrue(any((gap(p, shift) > 0) != inside for p, inside in points))

    def test_a_design_without_a_file(self):
        self.write()
        doc, plan = design_jobs.read(self.path)
        self.assertEqual([key for key, *_ in design_jobs.documents(doc, plan, dict(parts=ANSWERS), None)], ["post--build"])

    def test_a_plan_that_fits(self):
        self.assertEqual(design_jobs.checked(self.write()), [])

    def test_what_a_plan_must_not_have(self):
        for change, words in (
            (lambda p: p.update(edits=["taller", "lower", "lower"]), "three different edits"),
            (lambda p: p["refuse"].update(set={"faces": [{"type": "through", "point": ["wide", 6, 9]}]}), "may be there"),
            (lambda p: p["refuse"].update(set={"faces": [TOP]}), "do not differ in one feature"),
            (lambda p: p["refuse"].update(set={"faces": [TOP | dict(direction=[1, 0, 0])]}), "by a place"),
            (lambda p: p["cancel"].update(size=18), "not all in one flat face"),
            (lambda p: p["cancel"]["at"].update(x=[2, 0, 0]), "not of length 1"),
            (lambda p: p["cancel"]["at"].update(origin=[10, 6, 50], y=[0, 1, 0]), "not all in one flat face"),
            (lambda p: p["cancel"].update(at=dict(origin=[20, 6, 9], x=[0, 1, 0], y=[0, 0, 1]), size=6), "a test point of post is among"),
            (lambda p: p["rebuild"].update(keeps="post"), "is no fillet"),
        ):
            plan = copy.deepcopy(PLAN)
            change(plan)
            with self.subTest(words):
                found = design_jobs.checked(self.write(plan))
                self.assertTrue(any(words in line for line in found), found)
        self.write(PLAN | dict(design="another"))
        with self.assertRaisesRegex(design.DesignError, "is not the plan of post"):
            design_jobs.read(self.path)

    def test_a_radius_that_fits(self):
        """What has to be refused must not be possible after all."""
        path = ROOT / "designs/clevis.json"
        doc, plan = design_jobs.read(path)
        parts = json.loads((path.parent / "answers" / path.name).read_bytes())["parts"]
        self.assertEqual([*design_jobs.unreasonable(doc, plan, parts)], [])
        smaller = copy.deepcopy(plan)
        smaller["refuse"]["set"]["radius"] = f"({plan['refuse']['room']}) / 2"
        self.assertIn("would fit into", " ".join(design_jobs.unreasonable(doc, smaller, parts)))

    def test_an_early_change_that_nothing_follows(self):
        doc, plan = design_jobs.read(ROOT / "designs/clevis.json")
        for change, words in ((dict(keeps=None), "could move"), (dict(change={"oil": "oil + 0.1"}), "does not reach an early step")):
            with self.subTest(words):
                other = plan | dict(rebuild=plan["rebuild"] | change)
                edits = [*doc["edits"][:-1], {k: v for k, v in other["rebuild"].items() if k != "keeps"}]
                self.assertIn(words, " ".join(design_jobs.late(doc | dict(edits=edits), other)))


class Times(unittest.TestCase):
    def test_every_step_gets_the_time_of_its_request(self):
        line = lambda op, ms, **more: dict(op=op, ms=ms, since=100 + ms, **more)
        look = line("measure", 0)
        first = [line("open", 1), look, line("edit", 2), look, look, line("export", 3), look]
        last = [line("open", 9), look, line("export", 10), look, line("open", 11), look]
        steps = lambda ended: [dict(step="start"), dict(step="edit"), dict(step="cancel", ended=ended), dict(step="save"), dict(step="reopen")]
        # It was ended while it worked, so that its page says nothing of the edit.
        self.assertEqual([*trial.timed(steps("restart"), [first, last])], [1, 2, 109, 10, 11])
        self.assertEqual([*trial.timed(steps("kernel"), [[*first, line("edit", 50, stopped=7), look, *last[2:]]])], [1, 2, 7, 10, 11])
        # It was done before anybody gave it up, or while the cancel was on its way. Then the copy has to be opened all the same.
        self.assertEqual([*trial.timed(steps("finished"), [[*first, line("edit", 50, stopped=None), look], last])], [1, 2, 109, 10, 11])
        self.assertEqual([*trial.timed(steps("finished"), [[*first, line("edit", 130, stopped=30), look], last])], [1, 2, 139, 10, 11])
        # It crashed in a step.
        self.assertEqual([*trial.timed(steps(None)[:2], [[line("open", 1), look]])], [1, None])

    def test_rounds(self):
        row = lambda ms, verdict="match": dict(id="post--edit-1", verdict=verdict, steps=[dict(step="start", verdict=verdict, ms=ms)], looks=[ms, ms, 9 * ms], memory=ms)
        found = trial.result([row(1), row(5), row(3)])
        self.assertEqual((found["steps"][0]["ms"], found["look"], found["memory"], "also" in found), (3, 3, 5, False))
        # One wrong round is enough, whichever it is. A kernel does not answer for the one that reads its files.
        for others, verdict in ((("match", "crash"), "crash"), (("mismatch", "match-loose"), "mismatch"), (("match", "match-loose"), "match-loose"),
                                (("match", "reference-invalid"), "match"), (("reference-invalid", "mismatch"), "mismatch")):
            for some in itertools.permutations(("match", *others) if "match" in others else others):
                found = trial.result([row(1, one) for one in some])
                self.assertEqual((found["verdict"], len(found["also"])), (verdict, len({*some}) - 1))
        self.assertEqual(trial.result([row(1, "reference-invalid")] * 3)["verdict"], "reference-invalid")

    def test_jobs_that_nobody_could_judge(self):
        rows = [dict(verdict=verdict) for verdict in ("match", "match-loose", "mismatch", "reference-invalid")]
        self.assertEqual([trial.share(rows[:3]), trial.share(rows), trial.share(rows, ""), trial.share(rows[3:])], ["2 of 3", "2 of 3, 1 not judged", "2, 1 not judged", "0 of 0, 1 not judged"])


# A block with two holes, and the same file with the wall of one hole the wrong way round.
SOUND = step_file.part(lambda *p: p, lambda *d: d, Shape(2, x0=-4.5, x1=4.5, deep=6, hole=(-2, 0, 1), other=(2, 0, 0.5)))
BENT = re.sub(r"(FACE_OUTER_BOUND\('',#\d+,)\.T\.(\);(?:\n#.*)?\n#\d+=ADVANCED_FACE\('',\(#\d+\),#\d+,\.F\.)", r"\1.F.\2", SOUND, count=1)


class Edges(unittest.TestCase):
    """Whether the faces of a file fit together."""

    def fault(self, text):
        return step_edges.fault(text.encode())

    def test_a_sound_file(self):
        self.assertIsNone(self.fault(SOUND))
        self.assertIsNone(self.fault(step_file.part(lambda x, y, z: (z, x, y), lambda x, y, z: (z, x, y), Shape(1, x0=-1.5, x1=1.5, deep=2))))
        self.assertIsNone(step_edges.fault((ROOT / "fixtures/files/block-with-hole.step").read_bytes()))

    def test_one_edge_the_wrong_way(self):
        """Whichever it is. 12 of the block and 3 of each hole. A rim ends where it starts, so its loop still closes."""
        spots = [(m.start(2), m[1]) for m in re.finditer(r"ORIENTED_EDGE\('',\*,\*,(#\d+),\.([TF])\.\)", SOUND)]
        self.assertEqual(len(spots), 36)
        said = []
        for k, edge in spots:
            rim = re.search(rf"\n{edge}=EDGE_CURVE\('',(#\d+),(#\d+),", SOUND)
            said.append(self.fault(SOUND[:k] + ("F" if SOUND[k] == "T" else "T") + SOUND[k + 1 :]))
            self.assertRegex(said[-1], "^two faces run the same way along 1 of 18 edges$" if rim[1] == rim[2] else r"\(the edges of #\d+ do not follow one another\)$")
        self.assertEqual(sum(one.startswith("two faces") for one in said), 8)

    def test_edges_out_of_order(self):
        """Every edge is still run both ways, but the loop jumps."""
        loop = re.search(r"EDGE_LOOP\('',\((#\d+),(#\d+),", SOUND)
        self.assertIn("do not follow one another", self.fault(SOUND.replace(loop[0], f"EDGE_LOOP('',({loop[2]},{loop[1]},")))

    def test_a_face_the_wrong_way(self):
        """The seam of a hole is run both ways by its own wall, so only the two rims are wrong."""
        self.assertNotEqual(BENT, SOUND)
        self.assertEqual(self.fault(BENT), "two faces run the same way along 2 of 18 edges")

    def test_a_face_that_is_not_there(self):
        # The edge between two sides that are both gone is in no loop any more.
        for less, alone, edges in ((1, 4, 18), (2, 6, 17)):
            text = re.sub(r"(CLOSED_SHELL\('',\()" + r"#\d+," * less, r"\1", SOUND)
            self.assertEqual(self.fault(text), f"{alone} of {edges} edges are not between two faces")

    def test_other_ways_to_write_the_same(self):
        face = re.search(r"CLOSED_SHELL\('',\((#\d+)", SOUND)[1]
        last = "\nENDSEC;\nEND-ISO"
        turned = SOUND.replace(f"CLOSED_SHELL('',({face},", "CLOSED_SHELL('',(#9000,").replace(last, f"\n#9000=ORIENTED_FACE('',*,{face},.F.);{last}")
        self.assertEqual(self.fault(turned), "two faces run the same way along 4 of 18 edges")
        self.assertIsNone(self.fault(turned.replace(f"{face},.F.);{last}", f"{face},.T.);{last}")))
        # Words in a string or a comment are none of the file's business, and neither is white space.
        for old, new in (("CLOSED_SHELL(''", "CLOSED_SHELL('it''s; (#1,'"), ("DATA;", "DATA; /* #1=CLOSED_SHELL('',()); */"), ("=", " =\n "), (",", " , ")):
            self.assertIsNone(self.fault(SOUND.replace(old, new)), new)
        # The tip of a cone is a loop without an edge.
        tip = SOUND.replace("ADVANCED_FACE('',(", "ADVANCED_FACE('',(#9001,", 1).replace(last, f"\n#9001=FACE_BOUND('',#9002,.T.);\n#9002=VERTEX_LOOP('',#9003);{last}")
        self.assertIsNone(self.fault(tip))
        # A reference may have zeros in front, on either side.
        shell = re.search(r"(#1=.*)#(\d+)\);", SOUND)
        self.assertIsNone(self.fault(SOUND.replace(shell[0], f"{shell[1]}#00{shell[2]});")))
        self.assertIsNone(self.fault(SOUND.replace(f"\n#{shell[2]}=", f"\n#00{shell[2]}=")))
        self.assertIsNone(self.fault(re.sub(r"\((#\d+),#(\d+),", r"(\1,#0\2,", SOUND)))
        self.assertIsNone(self.fault(re.sub(r"(ORIENTED_EDGE\('',\*,\*,)#(\d+)", r"\1#0\2", SOUND, count=5)))
        # A seam may say which of the two curves on its surface it follows.
        seams = {edge for wall in re.findall(r"EDGE_LOOP\('',\(#\d+,(#\d+),#\d+,(#\d+)\)", SOUND) for edge in wall if len(set(self.edges(wall))) == 1}
        self.assertEqual(len(seams), 4)
        text = SOUND
        for one in seams:
            text = re.sub(rf"\n{one}=ORIENTED_EDGE\((.*)\);", rf"\n{one}=SEAM_EDGE(\1,#9000);", text)
        self.assertEqual(text.count("SEAM_EDGE"), 4)
        self.assertIsNone(self.fault(text))
        # Flat faces between points, with no edge written down.
        for faces, says in ((((1, 3, 2), (1, 2, 4), (2, 3, 4), (3, 1, 4)), None), (((1, 2, 3), (1, 2, 4), (2, 3, 4), (3, 1, 4)), "two faces run the same way along 3 of 6 edges"),
                            (((1, 3, 2), (1, 2, 4), (2, 3, 4)), "3 of 6 edges are not between two faces")):
            lines = ["#50=CLOSED_SHELL('',(%s));" % ",".join(f"#{60 + k}" for k in range(len(faces)))]
            for k, points in enumerate(faces):
                lines += [f"#{60 + k}=FACE_SURFACE('',(#{70 + k}),#99,.T.);", f"#{70 + k}=FACE_OUTER_BOUND('',#{80 + k},.T.);", f"#{80 + k}=POLY_LOOP('',({','.join(f'#{p}' for p in points)}));"]
            lines += [f"#{p}=CARTESIAN_POINT('',({p}.,0.,0.));" for p in (1, 2, 3, 4)]
            text = "DATA;\n" + "\n".join(lines) + "\nENDSEC;"
            self.assertEqual(self.fault(text), says)
            if not says:
                self.assertIn("(#3 is missing)", self.fault(re.sub(r"\n#3=.*", "", text)))
                for point in "CYLINDRICAL_POINT('',*,3.,0.,0.)", "CYLPNT('',*,3.,0.,0.)", "(CARTESIAN_POINT((3.,0.,0.))POINT()REPRESENTATION_ITEM(''))":
                    self.assertIsNone(self.fault(re.sub(r"#3=.*", f"#3={point};", text)))
                # These go there and back, and so run along each of their edges both ways by themselves.
                for points in "#1,#2", "#1,#2,#3,#2":
                    flat = f"#64=FACE_SURFACE('',(#74),#99,.T.);\n#74=FACE_OUTER_BOUND('',#84,.T.);\n#84=POLY_LOOP('',({points}));\nENDSEC;"
                    self.assertIn("(#84 has less than three points, or one twice)", self.fault(text.replace("#63)", "#63,#64)").replace("ENDSEC;", flat)))

    def edges(self, names):
        return [re.search(rf"\n{one}=ORIENTED_EDGE\('',\*,\*,(#\d+)", SOUND)[1] for one in names]

    def test_what_it_cannot_follow_is_no_pass(self):
        for text in ("", "a file", SOUND.replace("CLOSED_SHELL", "OPEN_SHELL"), SOUND.replace("EDGE_LOOP", "PATH"), re.sub(r"\n#\d+=EDGE_LOOP.*", "", SOUND, count=1),
                     re.sub(r"\n#\d+=EDGE_CURVE.*", "", SOUND, count=1), re.sub(r"(EDGE_CURVE\('',)#\d+", r"\1$", SOUND, count=1),
                     SOUND.replace(".T.);\n", ".U.);\n"), re.sub(r"(CLOSED_SHELL\('',)\(.*\)\);", r"\1$);", SOUND)):
            self.assertIn("the faces cannot be followed (", self.fault(text))
        self.assertRegex(self.fault(re.sub(r"=(EDGE_CURVE\(.*\));", r"=(\1);", SOUND, count=1)), r"\(#\d+ is of several types, not EDGE_CURVE\)$")
        for kind, says in ("EDGE_CURVE", ", not EDGE_CURVE"), ("VERTEX_POINT", ""):
            self.assertRegex(self.fault(re.sub(rf"\n#\d+={kind}.*", "", SOUND, count=1)), rf"\(#\d+ is missing{says}\)$")

    def test_no_job_starts_from_a_bent_file(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            words = [sys.executable, "-B", ROOT / "tools/design_jobs.py", ROOT / "designs/clevis.json", "--files", folder, "--output", folder / "jobs"]
            for text, error in ((BENT, "clevis.step: two faces run the same way along 2 of 18 edges"), (SOUND, "")):
                (folder / "clevis.step").write_text(text)
                done = subprocess.run([*map(str, words)], capture_output=True, text=True)
                self.assertEqual((done.returncode == 0, (folder / "jobs").exists()), (not error, not error), done.stderr)
                self.assertIn(error, done.stderr)


class Files(unittest.TestCase):
    """The files to start from, with kernels that only say what they do."""

    def files(self, able, finds, bent="", called="ABC"):
        kernels = [trial.Kernel(name, name, None, "", "", "", True, said) for name, said in zip("abc", called)]
        body = dict(volume=9.0, area=9.0, bbox=dict(min=[0, 0, 0], max=[1, 1, 1]), valid=True)
        designs = [(dict(id=name), None, dict(parts={name: body})) for name in ("one", "two")]

        def saved(k, doc, path):
            path.write_text(f"/*{k.name}*/" + (BENT if k.name in bent else SOUND))
            return k.name in able

        def talk(adapter, *requests):
            return [dict(status="done"), dict(status="ok", body=finds(adapter, Path(requests[0]["files"][0]).read_text()[2], body))]

        with tempfile.TemporaryDirectory() as folder, patch.object(trial, "saved", saved), patch.object(trial, "talk", talk):
            made = trial.files(kernels, designs, Path(folder) / "files")
        # The judge marks who reads a file of its own, and knows a kernel by the name that its adapter gives.
        self.assertTrue(all(some["by"] == (some["file"] and dict(zip("abc", called))[some["file"]["kernel"]]) for some in made.values()))
        return {name: (some["file"] and some["file"]["kernel"], some["data"] and some["data"][2:3], some["passed"]) for name, some in made.items()}

    def test_they_take_turns(self):
        self.assertEqual(self.files("abc", lambda reader, writer, body: body), {"one": ("a", b"a", {}), "two": ("b", b"b", {})})
        self.assertEqual(self.files("bc", lambda reader, writer, body: body)["one"], ("b", b"b", dict(a="could not save it")))
        self.assertEqual(self.files("", None)["one"][:2], (None, None))

    def test_a_file_whose_faces_do_not_agree(self):
        """It is passed over, even if every other kernel takes it."""
        why = "saved a file in which two faces run the same way along 2 of 18 edges"
        found = self.files("abc", lambda reader, writer, body: body, bent="ab")
        self.assertEqual(found, {"one": ("c", b"c", dict(a=why, b=why)), "two": ("c", b"c", dict(b=why))})
        self.assertEqual(self.files("abc", lambda reader, writer, body: body, bent="abc")["one"], (None, None, dict.fromkeys("abc", why)))

    def test_another_kernel_has_to_find_the_part(self):
        """One is enough. The others have failed the job then."""
        nothing, why = {}, "saved a file in which no other kernel finds the part"
        self.assertEqual(self.files("abc", lambda reader, writer, body: body if reader == "c" else nothing)["one"][0], "a")
        self.assertEqual(self.files("abc", lambda reader, writer, body: body if reader == writer else nothing)["one"], (None, None, dict.fromkeys("abc", why)))
        for change in dict(volume=9.01), dict(area=8.99), dict(bbox=dict(min=[0, 0, 0.01], max=[1, 1, 1.01])), dict(valid=False), dict(area=None), dict(bbox={}), dict(volume=10**309), dict(area=math.nan):
            with self.subTest(change):
                found = self.files("abc", lambda reader, writer, body, change=change: body | change if writer == "a" else body)
                self.assertEqual(found["one"], ("b", b"b", dict(a=why)))
        # One reader that leaves something out, and another one that does not.
        for name in "volume", "area", "bbox", "valid":
            with self.subTest(name):
                less = lambda reader, writer, body, name=name: body if reader == "c" else {k: v for k, v in body.items() if k != name}
                self.assertEqual(self.files("abc", less)["one"], ("a", b"a", {}))
                less = lambda reader, writer, body, name=name: {k: v for k, v in body.items() if k != name}
                self.assertEqual(self.files("abc", less)["one"], (None, None, dict.fromkeys("abc", why)))

    def test_another_version_of_the_writer_is_no_other_kernel(self):
        """It may read the same mistake back as right."""
        why, called = "saved a file in which no other kernel finds the part", ("toy", "toy reader", "other")
        twins = lambda reader, writer, body: body if "c" not in (reader, writer) or reader == writer else {}
        self.assertEqual(self.files("abc", twins, called=called)["one"], (None, None, dict.fromkeys("abc", why)))
        self.assertEqual(self.files("abc", twins)["one"][0], "a")
        self.assertEqual(self.files("abc", lambda reader, writer, body: body, called=called)["one"][0], "a")
        one, two, three = kernels = [trial.Kernel(name, name, None, "", "", "", True, name) for name in called]
        self.assertEqual([trial.reader(k, kernels) for k in kernels], [three, three, one])

    def test_an_adapter_that_says_nothing(self):
        for text in ("exit 1", "echo '[1]'", "echo no", "sleep 9"):
            with self.subTest(text), tempfile.TemporaryDirectory() as folder, patch.object(trial, "PATIENCE", 0.3):
                path = Path(folder) / "adapter"
                path.write_text(f"#!/bin/sh\n{text}\n")
                path.chmod(0o755)
                self.assertEqual(trial.talk(path, dict(op="hello")), [])


@unittest.skipUnless(len(TOOLS) == 2, "needs the program and the toy adapter")
class Trial(unittest.TestCase):
    setUp, write = Plans.setUp, Plans.write

    def toy_as(self, name, called):
        """The toy under another name. Only the greeting has the name in it."""
        path = self.folder / name
        path.write_text(
            f"#!{sys.executable}\nimport subprocess, sys\nwith subprocess.Popen([{str(TOOLS[1])!r}], stdout=-1) as child:\n"
            "    for line in child.stdout:\n"
            f"        sys.stdout.buffer.write(line.replace(b'\"kernel\":\"toy\"', b'\"kernel\":\"{called}\"'))\n        sys.stdout.flush()\n"
        )
        path.chmod(0o755)
        return path

    def test_a_trial(self):
        """The toy can move the top of a block. It has no through points and no patterns, so it stops at those."""
        cli, toy = TOOLS
        other = self.toy_as("other", "other")
        idle = self.folder / "idle"
        idle.write_text(f"#!/bin/sh\nLUPABENCH_TOY_JOB=none exec {toy}\n")
        idle.chmod(0o755)
        # What the toy saves is no STEP file, so nobody looks at its faces here. Files does.
        run = f"import sys; sys.path.insert(0, {str(ROOT / 'tools')!r}); import trial; trial.step_edges.fault = lambda data: None; trial.main()"
        words = [sys.executable, "-B", "-c", run, self.write(), "--cli", cli, "--output", self.folder / "out", "--rounds", "2", "--hosts"]
        for name, path in (("toy", toy), ("other", other), ("idle", idle)):
            words += ["--kernel", name, path, "-", "https://example.org", "0" * 40]
        for _ in range(2):
            done = subprocess.run([*map(str, words)], capture_output=True, text=True)
            self.assertEqual(done.returncode, 0, done.stderr)
        # The second time nothing ran.
        self.assertEqual(done.stderr, "")
        report = json.loads((self.folder / "out/trial.json").read_bytes())
        self.assertEqual([(k["name"], k["jobs"], k["reader"]) for k in report["kernels"]], [("idle", False, None), ("other", True, "toy"), ("toy", True, "other")])
        self.assertEqual(report["designs"]["post"]["file"]["kernel"], "other")
        for name in "other", "toy":
            rows = {r["id"].removeprefix("post--"): r for r in report["results"][name]["desktop"]}
            self.assertEqual([*rows], sorted(design_jobs.TASKS))
            right = {"build", "edit-1", "edit-2", "edit-3"}
            self.assertEqual({key: r["verdict"] for key, r in rows.items()}, {key: "match" if key in right else "unsupported-feature" for key in rows})
            self.assertEqual([s["step"] for s in rows["build"]["steps"]], ["start", "save", "rebuild"])
            self.assertTrue(all(s["ms"] > 0 for key in right for s in rows[key]["steps"]))
            self.assertTrue(all(r["memory"] > 0 and r["look"] > 0 for r in rows.values()))
        for line in (
            "| One edit | 3 | 3 | 3 |",
            "| Open the STEP file | 1 | 1 | 1 |",
            "| The whole job | 1 | 0 | 0 |",
            "stops at step 2, cancel `specks`",
            "The adapter of idle takes no jobs",
            "Every job ends in the same way in all of them.",
        ):
            self.assertIn(line, done.stdout)

    def test_two_versions_of_a_kernel(self):
        """A file of either of them is their own for both, and another kernel reads what they save."""
        run = f"import sys; sys.path.insert(0, {str(ROOT / 'tools')!r}); import trial; trial.step_edges.fault = lambda data: None; trial.main()"
        words = [sys.executable, "-B", "-c", run, self.write(), "--cli", TOOLS[0], "--output", self.folder / "out", "--rounds", "1", "--hosts"]
        for name, path in (("new", TOOLS[1]), ("old", self.toy_as("old", "toy reader")), ("third", self.toy_as("third", "third"))):
            words += ["--kernel", name, path, "-", "https://example.org", "0" * 40]
        done = subprocess.run([*map(str, words)], capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        report = json.loads((self.folder / "out/trial.json").read_bytes())
        self.assertEqual({k["name"]: (k["reader"], k["same"]) for k in report["kernels"]}, dict(new=("third", ["new", "old"]), old=("third", ["new", "old"]), third=("new", ["third"])))
        self.assertRegex(done.stdout, r"\| post \| \d+ \| new \| [^|]+ \| 4 of 7 ¹ \| 4 of 7 ¹ \| 4 of 7 \|")

    def test_one_kernel_is_not_enough(self):
        words = [sys.executable, "-B", ROOT / "tools/trial.py", self.write(), "--cli", TOOLS[0], "--output", self.folder / "out"]
        done = subprocess.run([*map(str, words), "--kernel", "toy", str(TOOLS[1]), "-", "x", "0" * 40], capture_output=True, text=True)
        self.assertIn("another kernel has to read what one writes", done.stderr)
        two = [word for name, path in (("toy", TOOLS[1]), ("old", self.toy_as("old", "toy reader"))) for word in ("--kernel", name, str(path), "-", "x", "0" * 40)]
        self.assertIn("another kernel has to read what one writes", subprocess.run([*map(str, words), *two], capture_output=True, text=True).stderr)
        done = subprocess.run([*map(str, words), "--kernel", "none", "/bin/true", "-", "x", "0" * 40], capture_output=True, text=True)
        self.assertIn("does not say hello", done.stderr)
        self.assertEqual(done.returncode, 1)


if __name__ == "__main__":
    unittest.main()
