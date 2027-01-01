"""Cutting a failing case down to the smallest part that still fails in the same way.

    python3 -B tests/cut_down.py CLI TOY [KERNEL [TEST...]]

The toy kernel makes one prism. KERNEL is the adapter of one that makes every step."""

import json
import math
import os
from pathlib import Path
import select
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import design
import intelligence
import minimize
import suites

# A helper process of the reducer reads this file again, without these words.
WORDS = sys.argv[1:4] if __name__ == "__main__" else []
CLI, TOY, *KERNELS = [Path(word).resolve() for word in WORDS] or [None, None]
sys.argv = [sys.argv[0], *sys.argv[4:]]

# A kernel that makes a mistake where a part is like `when`. `f` has the features of the part.
ADAPTER = """#!{python}
import json, os, subprocess, sys, time
asked = json.load(sys.stdin)
f = asked.get("history", dict(features=[])).get("features", [])
curves = sum(len(r["profile"]["outer"]["segments"]) for x in f for r in x.get("profiles", []))
judge = open(f"/proc/{{os.getppid()}}/comm").read().strip() == "lupabench"
types = [x["type"] for x in f]
does = {does!r} if f and ({when}) else ""
if does == "crash":
    sys.exit(3)
if does == "hang":
    # With a helper that would outlive it.
    subprocess.run(["sh", "-c", "sleep 300; echo " + sys.argv[0]])
if does == "refuse":
    reason = {reason!r} or f"face {{len(f)}} has no {{len(f) / 3}} room"
    print(json.dumps(dict(protocol="lupabench/1", status="refused", stage="boolean:cut", reason=reason, by="kernel")))
    sys.exit()
if does.startswith("without "):
    asked["history"]["features"] = [x for x in f if x["type"] != does.split()[1]]
env = dict(os.environ, LUPABENCH_TOY_SKEW="7" if does == "longer" else "-7" if does == "shorter" else "0")
got = json.loads(subprocess.run([{real!r}], input=json.dumps(asked).encode(), stdout=-1, env=env).stdout)
if does == "invalid":
    got["body"].update(valid=False, invalid_reason=f"edge {{len(f)}} crosses edge 8")
print(json.dumps(got))
"""
TOP = "max(f[-1]['from'], f[-1]['to'])"


def prism(*corners, top=12.5, frame=None):
    frame = frame or dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 1, 0], z=[0, 0, 1])
    segments = [minimize.line([*a], [*b]) for a, b in zip(corners, corners[1:] + corners[:1])]
    region = dict(profile=dict(outer=dict(segments=segments), holes=[]), frame=frame)
    return {"type": "extrude", "name": "block", "operation": "new", "profiles": [region], "from": 0, "to": top}


def history(*features, key="part"):
    return dict(format="lupabench.history/3", id=key, features=[*features])


class Ways(unittest.TestCase):
    """What the reducer tries, and what it calls the same failure. No kernel is asked."""

    def test_what_counts_as_the_same_failure(self):
        row = lambda verdict, cause="", reason="", **more: dict(verdict=verdict, cause=cause, reason=reason, **more)
        way = minimize.failure
        self.assertIsNone(way(row("match", grade="right")))
        self.assertIsNone(way(row("match-loose")))
        # Numbers are left out, and words are not.
        refused = way(row("refused", "boolean:cut", "face 12 has no 3.5e-4 room"))
        self.assertEqual(refused, way(row("refused", "boolean:cut", "face 7 has no -2 room")))
        self.assertNotEqual(refused, way(row("refused", "boolean:cut", "edge 7 has no 2 room")))
        self.assertNotEqual(refused, way(row("refused", "boolean:join", "face 7 has no 2 room")))
        self.assertNotEqual(refused, way(row("crash", "boolean:cut", "face 7 has no 2 room")))
        # Whichever measure tells it, a part with too much is not one with too little.
        wrong = lambda cause, volume: way(row("mismatch", cause, grade="wrong", result=dict(volume=volume)), 100)
        self.assertEqual(wrong("volume", 120), wrong("material witness: 3", 101))
        self.assertNotEqual(wrong("volume", 120), wrong("volume", 80))
        self.assertNotEqual(wrong("area", 100), wrong("volume", 80))
        self.assertNotEqual(wrong("volume", 120), way(row("mismatch", "volume", grade="close", result=dict(volume=120)), 100))
        # A wrong number of the kernel is not a wrong shape.
        faults = {fault: way(row("mismatch", "volume", grade="wrong", fault=fault, result=dict(volume=120)), 100) for fault in ("shape", "number", "mesh")}
        self.assertEqual(len({*faults.values()}), 3)
        # A right part with the grade of a wrong one fails all the same.
        self.assertTrue(way(row("match", "probes", grade="wrong")))

    def test_steps_go_with_all_that_needs_them(self):
        cut = dict(type="extrude", name="hole", operation="cut")
        row = dict(type="linear_pattern", name="row", of=dict(type="features", names=["hole", "slot"]))
        again = dict(type="mirror", name="again", of=dict(type="features", names=["row"]))
        features = [dict(type="extrude", name="base", operation="new"), dict(cut, name="slot"), cut, row, again]
        names = lambda found: found and [x["name"] for x in found]
        self.assertEqual(names(minimize.without(features, ["hole"])), ["base", "slot", "row", "again"])
        self.assertEqual(minimize.without(features, ["hole"])[2]["of"]["names"], ["slot"])
        self.assertEqual(names(minimize.without(features, ["hole", "slot"])), ["base"])
        # A part starts with material, and a step that adds some can start it.
        self.assertIsNone(minimize.without(features, ["base"]))
        more = [features[0], dict(type="extrude", name="pad", operation="join"), cut]
        self.assertEqual([x["operation"] for x in minimize.without(more, ["base"])], ["new", "cut"])

    def test_an_edit_by_faces_goes_as_a_whole(self):
        """A short move is hard to see. Without it in one of the two histories, the other would still have it."""
        low, high = prism([0, 0], [10, 0], [10, 10], [0, 10], top=10), prism([0, 0], [10, 0], [10, 10], [0, 10], top=10.0001)
        hole, slot = (dict(type="extrude", name=name, operation="cut") for name in ("hole", "slot"))
        move = dict(type="move_faces", name="move", by=[0, 0, 0.0001])
        part = (history(low, hole, slot, move), history(high, hole, slot))
        after, before, *others = minimize.fewer_steps(part)
        self.assertEqual((after, before), ((part[1],), (history(low, hole, slot),)))
        self.assertTrue(others)
        for direct, rebuilt in others:
            self.assertEqual((direct["features"][0], direct["features"][-1], rebuilt["features"][0]), (low, move, high))
            self.assertEqual(direct["features"][1:-1], rebuilt["features"][1:])
        # Whoever says what is right has to make the same part of both.
        kernel, high = minimize.Kernel("none", 1), 10.0001
        size = lambda top: dict(valid=True, volume=100 * top, area=200 + 40 * top, bbox=dict(min=[0, 0, 0], max=[10, 10, top]))
        for direct, same in ((high, True), (high + 1e-9, True), (10, False)):
            with patch.object(kernel, "make", lambda one: size(direct if one is part[0] else high)):
                self.assertEqual(kernel.both(part), size(direct) if same else None)

    def test_outlines_stay_sound(self):
        arc = dict(type="arc", start=[20, 0], end=[20, 20], center=[20, 10], radius=10, ccw=True)
        line = minimize.line
        outer = dict(segments=[line([0, 0], [20, 0]), arc, line([20, 20], [0, 20]), line([0, 20], [-5, 10]), line([-5, 10], [0, 0])])
        circle = lambda u: dict(segments=[dict(type="circle", center=[u, 10], radius=2, ccw=False)])
        region = dict(profile=dict(outer=outer, holes=[circle(4), circle(26)]))
        found = [x["profile"] for x in minimize.simpler_region(region)]
        self.assertIn([], [x["holes"] for x in found])
        for profile in found:
            outline, *holes = [[minimize.exact(s) for s in loop["segments"]] for loop in (profile["outer"], *profile["holes"])]
            said, *more = design.sound([outline, *holes])
            self.assertTrue(said and not any(more))
            # The second hole is in the round end. Without that, it would be outside.
            if circle(26) in profile["holes"]:
                self.assertTrue(any(s["type"] == "arc" for s in profile["outer"]["segments"]) or max(s["start"][0] for s in profile["outer"]["segments"]) > 28)

    def test_a_part_moves_as_a_whole(self):
        turned = dict(origin=[100, -50, 30], x=[0, 0.6, 0.8], y=[1, 0, 0], z=[0, 0.8, -0.6])
        block = prism([0, 0], [20, 0], [20, 14], [0, 14], frame=turned)
        hole = dict(type="fillet", name="round", edges=[dict(point=[107, -44, 38], direction=[0, 0.8, -0.6])], radius=2)
        part = (history(block, hole),)
        points = lambda some: [some[0]["features"][0]["profiles"][0]["frame"]["origin"], some[0]["features"][1]["edges"][0]["point"]]
        placed = [*minimize.at_the_origin(part)]
        frames = [some[0]["features"][0]["profiles"][0]["frame"] for some in placed]
        self.assertEqual(frames[0], dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 1, 0], z=[0, 0, 1]))
        self.assertEqual((frames[1]["origin"], frames[1]["x"]), ([0, 0, 0], turned["x"]))
        for some in placed:
            self.assertAlmostEqual(math.dist(*points(some)), math.dist(*points(part)), 9)
            edge, frame = some[0]["features"][1]["edges"][0], some[0]["features"][0]["profiles"][0]["frame"]
            for a, b in zip(edge["direction"], frame["z"]):
                self.assertAlmostEqual(a, b, 12)
            # What is in a sketch has two numbers, and turns with the sketch.
            self.assertEqual(some[0]["features"][0]["profiles"][0]["profile"], block["profiles"][0]["profile"])

    def test_numbers_are_rounded_wherever_they_are(self):
        block = prism([0, 0], [20.137, 0], [20.137, 14], [0, 14], top=33.34)
        block["profiles"][0]["profile"]["outer"]["segments"][1] = dict(type="arc", start=[20.137, 0], end=[20.137, 14], center=[20.137, 7], radius=7, ccw=True)
        turn = {"type": "revolve", "name": "ring", "operation": "join", "from": 0, "to": 123.456, "point": [-20.137, 0, 33.34]}
        found = [[history["features"] for history in part][0] for part in minimize.rounder((history(block, turn),))]
        self.assertTrue(found)
        for (first, second) in found:
            loop = first["profiles"][0]["profile"]["outer"]["segments"]
            # What was in one place still is.
            self.assertEqual(loop[0]["end"][0], -second["point"][0])
            self.assertEqual(first["to"], second["point"][2])
            # The radius of an arc follows from its ends, and no angle is a length.
            self.assertAlmostEqual(loop[1]["radius"], math.dist(loop[1]["start"], loop[1]["center"]), 12)
            self.assertEqual(second["to"], 123.456)
        self.assertIn((20, 33), [(first["profiles"][0]["profile"]["outer"]["segments"][0]["end"][0], first["to"]) for first, _ in found])

    def test_names(self):
        twice = history(*[dict(type="extrude", name=name) for name in ("cut", "base", "cut")])
        self.assertEqual([x["name"] for x in minimize.own_names(twice)["features"]], ["cut", "base", "cut (2)"])
        # A case of a dataset does not hand its name on, and no name is one that a run would take for held out.
        self.assertRegex(minimize.called("0012/part"), "^case-smaller")
        for k in range(60):
            self.assertFalse(intelligence.holdout(minimize.called(f"part-{k}")))


class Runs(unittest.TestCase):
    """Kernels that fail in a known way at parts of a known kind."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent)
        self.addCleanup(temp.cleanup)
        self.root, self.real = Path(temp.name), TOY

    def adapter(self, does, when="True", name="adapter", reason=""):
        path = self.root / name
        path.write_text(ADAPTER.format(python=sys.executable, does=does, when=when, reason=reason, real=str(self.real)))
        path.chmod(0o700)
        return path

    def suite(self, *parts):
        """A suite of these parts, each a history or two of them, with the answers of the real kernel."""
        records, kernel = [], minimize.Kernel(self.real, 60)
        for k, (first, *rebuilt) in enumerate(parts):
            key = next(name for n in range(99) if not intelligence.holdout(name := f"part-{k}-{n}"))
            found = [one | dict(id=key) for one in (first, *rebuilt)]
            body, points = kernel.make(found[0]), minimize.told(found[-1])
            self.assertIs(type(body), dict, body)
            expected = {name: body[name] for name in minimize.NUMBERS} | {name: points[name] for name in ("witnesses", "clearance")}
            records.append((key, minimize.case(found[0], expected, **(dict(rebuilt=found[1]) if rebuilt else {}))))
        suites.write_suite(self.root / "suite", "precision", "fixture", "Apache-2.0", records)
        return [key for key, _ in records]

    def ledger(self, adapter):
        """What `lupabench run` says about the suite with this adapter. It is asked once."""
        folder = self.root / f"{adapter.name}-run"
        if not folder.exists():
            command = [CLI, "run", "--suite", self.root / "suite", "--adapter", adapter, "--timeout-ms", "1000", "--output", folder]
            subprocess.run(command, check=True, capture_output=True)
        return folder / "ledger.json"

    def cut(self, key, adapter, *others, seconds=40, ledger=None, name="smaller"):
        command = [sys.executable, "-B", ROOT / "tools/minimize.py", "--ledger", ledger or self.ledger(adapter), "--suite", self.root / "suite"]
        command += ["--id", key, "--cli", CLI, "--adapter", adapter, "--output", self.root / name, "--seconds", str(seconds)]
        return subprocess.run([*command, *(word for other in others for word in ("--other", other))], capture_output=True, text=True)

    def found(self, *args, **more):
        """The reduction, and the smaller case. It fails with this adapter and is right with the real kernel."""
        done = self.cut(*args, **more)
        self.assertEqual(done.returncode, 0, done.stderr)
        folder = self.root / more.get("name", "smaller")
        report = json.loads((folder / "reduction.json").read_text())
        self.assertEqual(json.loads(done.stdout), report)
        self.assertEqual({x.name for x in folder.iterdir()}, {"reduction.json", "suite"} if report["smaller"] else {"reduction.json"})
        if not report["smaller"]:
            return report, None
        rows = []
        for adapter in (args[1], self.real):
            words = [CLI, "case", "--suite", folder / "suite", "--id", report["smaller"], "--adapter", adapter, "--timeout-ms", "1000"]
            rows.append(json.loads(subprocess.run(words, check=True, capture_output=True).stdout))
        self.assertTrue(minimize.failure(rows[0]))
        self.assertEqual((rows[1]["verdict"], rows[1]["grade"]), ("match", "right"))
        return report, json.loads((folder / "suite/cases" / f"{report['smaller']}.json").read_text())


class Toy(Runs):
    FRAME = dict(origin=[103.7, -51.3, 30.1], x=[0, 0.6, 0.8], y=[1, 0, 0], z=[0, 0.8, -0.6])
    FIVE = [0, 0], [20.137, 0], [24.5, 9.25], [20.137, 14.75], [0, 14.75]

    def setUp(self):
        super().setUp()
        [self.key] = self.suite([history(prism(*self.FIVE, top=33.34, frame=self.FRAME))])

    def test_a_refusal(self):
        report, smaller = self.found(self.key, self.adapter("refuse", f"{TOP} > 30"), TOY)
        self.assertEqual((report["before"], report["after"]), (dict(steps=1, curves=5), dict(steps=1, curves=3)))
        self.assertTrue(report["finished"] and report["sure"])
        self.assertEqual(report["by"][:20], "another build of toy")
        self.assertEqual(report["failure"], "refused: boolean:cut: face # has no # room")
        [feature] = smaller["history"]["features"]
        self.assertEqual(feature["profiles"][0]["frame"]["origin"], [0, 0, 0])
        # As low as it can be told in two digits, and no lower than where it starts to fail.
        self.assertEqual(feature["to"], 33)

    def test_a_wrong_part_stays_wrong_in_the_same_way(self):
        # It is too long from one size on, and too short below it. Only the first is the failure.
        adapter = self.adapter("longer", f"{TOP} > 30")
        text = adapter.read_text().replace('else ""\n', 'else "shorter" if f else ""\n', 1)
        adapter.write_text(text)
        report, smaller = self.found(self.key, adapter, TOY)
        self.assertEqual(report["failure"], "wrong: shape: too much")
        self.assertGreater(smaller["history"]["features"][0]["to"], 30)
        self.assertEqual(report["after"], dict(steps=1, curves=3))

    def test_crashes_hangs_and_parts_that_are_not_valid(self):
        for does, failure in dict(crash="crash", hang="timeout", invalid="invalid: invalid-result: edge # crosses edge #").items():
            with self.subTest(does):
                adapter = self.adapter(does, name=does)
                ledger = self.ledger(adapter)
                # Each part takes the kernel that hangs its whole limit.
                report, _ = self.found(self.key, adapter, TOY, ledger=ledger, name=f"smaller-{does}", seconds=10 if does == "hang" else 40)
                self.assertEqual(report["failure"].split(" (")[0][: len(failure)], failure)
                self.assertLess(report["after"]["curves"], 5)
                self.assertEqual(subprocess.run(["pgrep", "-f", str(self.root)], stdout=-1).stdout, b"")

    def test_another_kernel_that_hangs_does_not_take_all_the_time(self):
        adapter, hangs = self.adapter("refuse"), self.adapter("hang", name="hangs")
        report, _ = self.found(self.key, adapter, hangs, TOY, seconds=20)
        self.assertEqual(report["after"]["curves"], 3)
        self.assertLess(report["seconds"], 30)
        # One that does not even say who it is takes no part. Each part of the other one takes its whole limit, if that is the failure.
        mute = self.root / "mute"
        mute.write_text("#!/bin/sh\nsleep 300\n")
        mute.chmod(0o700)
        report, _ = self.found(self.key, adapter, mute, TOY, seconds=20, name="with-a-mute")
        self.assertEqual(report["after"]["curves"], 3)
        # However many there are, they take the time of one, also with a long time limit. The same goes for those that never finish a part.
        part = (history(prism(*self.FIVE)),)
        for others, known in ([mute] * 6 + [TOY], 1), ([hangs] * 6, 6):
            start = time.monotonic()
            options = SimpleNamespace(adapter=adapter, other=others, seconds=10)
            search = minimize.Search(options, part, dict(timeout=60_000), self.root, start + 10, None, None)
            self.assertEqual(len(search.others), known)
            if known == 6:
                search.end = search.kernel.until = start + 3
                for _, other in search.others:
                    other.until = start + 3
                self.assertEqual(search.answered(part), "right in no other kernel")
            self.assertLess(time.monotonic() - start, 8 if known == 1 else 18)
        slow = self.adapter("hang", name="slow")
        self.assertIn("needs --seconds 4 at least", self.cut(self.key, slow, TOY, seconds=3, name="slow-smaller").stderr)

    def test_it_says_why_it_cannot_cut_down(self):
        adapter = self.adapter("refuse")
        ledger = self.ledger(adapter)
        good = self.ledger(TOY)
        for args, more, why in (
            ((self.key, adapter), {}, "another kernel or an older build"),
            ((self.key, TOY, TOY), dict(ledger=ledger), "not the one that made the ledger"),
            ((self.key, TOY, TOY), dict(ledger=good), "does not fail in this ledger"),
            (("part", adapter, TOY), {}, "does not fail in this ledger"),
            ((self.key, adapter, "/bin/true"), {}, "/bin/true: not an adapter"),
        ):
            with self.subTest(why):
                done = self.cut(*args, **dict(ledger=ledger) | more)
                self.assertIn(why, done.stderr)
                self.assertNotIn("Traceback", done.stderr)
                self.assertNotEqual(done.returncode, 0)
        # A part that no other kernel makes is no answer.
        report, _ = self.found(self.key, adapter, self.adapter("crash", name="other"), ledger=ledger, name="none")
        self.assertEqual((report["smaller"], report["after"], report["finished"]), (None, report["before"], True))
        self.assertIn("right in no other kernel", report["tries"])
        # A kernel that fails only the first time. The ledger says one thing, and the same build another.
        once = self.root / "once"
        adapter = self.adapter("refuse", f"not os.path.exists({str(once)!r})", name="fickle")
        ledger = self.ledger(adapter)
        once.write_text("")
        self.assertIn("the failure did not come back", self.cut(self.key, adapter, TOY, ledger=ledger, name="fickle-smaller").stderr)

    def test_the_whole_part_has_to_fail_as_it_did(self):
        """A kernel that refuses it for another reason now has another failure, and that is not the one to look for."""
        once = self.root / "once"
        adapter = self.adapter("refuse", reason="invalid wire")
        adapter.write_text(adapter.read_text().replace("'invalid wire'", f"('invalid radius' if os.path.exists({str(once)!r}) else 'invalid wire')"))
        ledger = self.ledger(adapter)
        self.assertEqual(self.found(self.key, adapter, TOY, ledger=ledger, name="same")[0]["failure"], "refused: boolean:cut: invalid wire")
        once.write_text("")
        done = self.cut(self.key, adapter, TOY, ledger=ledger)
        self.assertIn("it was refused: boolean:cut: invalid wire, and now there is refused: boolean:cut: invalid radius", done.stderr)

    def test_the_judge_has_the_last_word(self):
        """It asks for a mesh of another fineness than the reducer. A kernel may refuse the one and make the other."""
        report, smaller = self.found(self.key, self.adapter("refuse", "curves == 5 or not judge"), TOY)
        self.assertEqual(report["before"]["curves"], 5)
        self.assertEqual(report["after"]["curves"], 5)
        # And the other way round: here only the judge sees the failure.
        report, smaller = self.found(self.key, self.adapter("refuse", "judge", name="judged"), TOY, name="judged-smaller")
        self.assertEqual(report["after"]["curves"], 3)

    def test_a_changed_case_and_a_held_out_one(self):
        adapter = self.adapter("refuse")
        ledger = self.ledger(adapter)
        path = self.root / "suite/cases" / f"{self.key}.json"
        path.write_bytes(path.read_bytes() + b" ")
        self.assertIn("the case has changed", self.cut(self.key, adapter, TOY, ledger=ledger).stderr)
        doc = json.loads(ledger.read_text())
        held = next(f"part-{k}" for k in range(99) if intelligence.holdout(f"part-{k}"))
        ledger.write_text(json.dumps(doc | dict(rows=[row | dict(id=held) for row in doc["rows"]])))
        done = self.cut(held, adapter, TOY, ledger=ledger)
        self.assertNotEqual(done.returncode, 0)
        self.assertFalse((self.root / "smaller").exists())

    def test_a_dataset(self):
        """Its cases have a box and nothing else, so another kernel says what is right."""
        corpus = ROOT / "fixtures/deepcad/synthetic"
        adapter = self.adapter("longer")
        command = [CLI, "run", "--corpus", corpus, "--adapter", adapter, "--output", self.root / "run"]
        subprocess.run(command, check=True, capture_output=True)
        ledger = self.root / "run/ledger.json"
        key = next(row["id"] for row in json.loads(ledger.read_text())["rows"] if row["verdict"] == "mismatch")
        command = [sys.executable, "-B", ROOT / "tools/minimize.py", "--ledger", ledger, "--corpus", corpus, "--id", key, "--cli", CLI]
        command += ["--adapter", adapter, "--other", TOY, "--output", self.root / "smaller", "--seconds", "30"]
        done = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        report = json.loads(done.stdout)
        self.assertEqual(report["failure"], "wrong: shape: too much")
        self.assertEqual(report["smaller"], f"{key}-smaller")
        # What is made from a dataset stays under its rules.
        manifest = json.loads((self.root / "smaller/suite/manifest.json").read_text())
        self.assertEqual((manifest["source"], manifest["license"]), ("cut down from a dataset", "that of the dataset"))

    def test_no_helper_keeps_the_input_of_an_adapter_open(self):
        """An adapter reads until its input ends. It waited forever when a helper process held the other end."""
        read, write = os.pipe()
        with minimize.helpers(1) as pool:
            self.assertEqual(pool.submit(math.sqrt, 4).result(), 2)
            os.close(write)
            self.assertTrue(select.select([read], [], [], 5)[0], "a helper holds the other end")
            self.assertEqual(os.read(read, 1), b"")
        os.close(read)


@unittest.skipUnless(KERNELS, "needs a kernel that makes every step")
class Kernel(Runs):
    """A plate with two bosses, a row of holes, rounded corners, a slot and a chamfer."""

    def setUp(self):
        super().setUp()
        self.real = KERNELS[0]
        frame = lambda z: dict(origin=[0, 0, z], x=[1, 0, 0], y=[0, 1, 0])
        box = lambda a, b, c, d: dict(rectangle={"from": [a, b], "to": [c, d]})
        ring = lambda u, v, size: dict(circle=dict(center=[u, v], diameter=size))

        def step(key, operation, outer, low, high, *needs, **more):
            sketch = dict(frame=frame(0), regions=[dict(outer=outer)])
            return {"id": key, "type": "extrude", "operation": operation, "from": low, "to": high, "sketch": sketch, "needs": [*needs]} | more

        self.design = dict(
            format=design.FORMAT, id="plate", family="test", purpose="To be tested.", covers=[], limits=[],
            dimensions=dict(high=dict(value=10.3, min=5, max=20)),
            steps=[
                step("plate", "new", box(-40.7, -25.2, 40.7, 25.2), 0, "high"),
                step("boss", "join", ring(-22, 0, 16.4), 4, 18.6, "plate"),
                step("pad", "join", box(15, -8, 31, 8), 4, 15.5, "plate"),
                step("hole", "cut", ring(-30, 18, 4.2), -1, 30, "plate"),
                dict(id="row", type="linear_pattern", of=["hole"], along=[dict(step=[15, 0, 0], count=5)]),
                step("slot", "cut", box(0, -18, 12.5, -12), -1, 30, "plate"),
                step("bore", "cut", ring(-22, 0, 7.3), -1, 30, "boss"),
            ],
            edits=[],
        )

    def part(self, *more):
        found = design.history(self.design)
        return found | dict(format="lupabench.history/3", features=[*found["features"], *more])

    def test_only_the_steps_that_it_takes_are_left(self):
        [key] = self.suite([self.part()])
        report, smaller = self.found(key, self.adapter("refuse", "'linear_pattern' in types and 'join' in [x.get('operation') for x in f]"), self.real)
        self.assertTrue(report["finished"])
        self.assertEqual(report["steps"], ["new extrude", "join extrude", "cut extrude", "linear_pattern"])
        self.assertEqual(smaller["history"]["features"][-1]["along"][0]["count"], 2)

    def test_an_edit_by_faces(self):
        """The top goes up by less than anybody sees. The edit stays as it is, or goes from both histories."""
        up = lambda size: self.design["dimensions"]["high"].update(value=size) or self.part()["features"]
        low, high = up(10.3), up(10.3001)
        move = dict(type="move_faces", name="move", by=[0, 0, 0.0001], faces=[dict(type="through", point=[-39, 24, 10.3])])
        [key] = self.suite([history(*low, move), history(*high)])
        report, smaller = self.found(key, self.adapter("refuse", "'move_faces' in types"), self.real, name="with")
        self.assertEqual(report["steps"][-1], "move_faces")
        self.assertEqual(len(smaller["rebuilt"]["features"]), report["after"]["steps"] - 1)
        made = [minimize.Kernel(self.real, 60).make(smaller[name]) for name in ("history", "rebuilt")]
        self.assertTrue(minimize.settle.close(*made))
        report, smaller = self.found(key, self.adapter("refuse", name="all"), self.real, name="without")
        self.assertEqual(report["after"]["steps"], 1)
        self.assertNotIn("rebuilt", smaller)

    def test_a_step_that_is_left_out_without_a_word(self):
        fillet = dict(type="fillet", name="round", radius=3.3, edges=[dict(type="through", point=[40.7, 25.2, 5])])
        part = self.part()
        part["features"].insert(3, fillet)
        [key] = self.suite([part])
        report, _ = self.found(key, self.adapter("without fillet", "'cut' in [x.get('operation') for x in f]"), self.real)
        self.assertEqual(report["failure"], "wrong: shape: too much")
        self.assertEqual(report["steps"][:2], ["new extrude", "fillet"])
        self.assertEqual(len(report["steps"]), 3)


if __name__ == "__main__":
    unittest.main()
