"""Tests of whole jobs: a part that is opened, edited step by step and saved."""

import collections
from dataclasses import replace
import itertools
import json
import math
from pathlib import Path
import random
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import intelligence
import job_mistakes
import jobs
import suites
import ten_edits

CLI = Path(sys.argv[1]).resolve()
TOY = Path(sys.argv[2]).resolve()
KERNEL = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else None
sys.argv = sys.argv[:1]

GROUPS = 160
COS, SIN = math.cos, math.sin


def places(groups=GROUPS, kind="job", families=jobs.FAMILIES):
    """The first jobs of each family, one variant of each."""
    for i in range(groups):
        family = families[i % len(families)]
        yield f"{kind}-{family}-1-{i:08d}", family, i // len(families) % 4


def stories(short, long):
    """So many jobs of each of the two pools, and their steps."""
    for place in places(short):
        yield place, jobs.story(*place)[0]
    for place in places(long, ten_edits.KIND, ten_edits.FAMILIES):
        yield place, ten_edits.story(*place)[0]


def rounded(x, y, wide, deep, c):
    """Whether a point is in a rectangle around the origin with rounded corners."""
    u, v = abs(x) - wide / 2 + c, abs(y) - deep / 2 + c
    return max(u, v) <= c and (min(u, v) <= 0 or math.hypot(u, v) <= c)


def material(shape, p):
    """Whether a point is in the part, written without a look at how the part is drawn."""
    x, y, z = p
    top = shape.high
    for u, v, radius, high in filter(None, (shape.boss, shape.post)):
        if math.dist((x, y), (u, v)) <= radius:
            top = high
    if not 0 <= z <= top:
        return False
    if shape.disc:
        # On the upper face stands a hub, which is well inside the chamfer.
        away = math.hypot(x, y)
        if away > shape.disc or (z <= shape.high and away > shape.disc - shape.bevel + shape.high - z):
            return False
    elif not rounded(x - (shape.x0 + shape.x1) / 2, y, shape.x1 - shape.x0, shape.deep, shape.corner):
        return False
    if shape.pocket:
        u, v, wide, deep, floor, c = shape.pocket
        if z > floor and rounded(x - u, y - v, wide, deep, c):
            return False
    return all(math.dist((x, y), hole[:2]) > hole[2] for _, hole in shape.holes())


class Stories(unittest.TestCase):
    """The jobs themselves, with no kernel."""

    def test_every_point_keeps_the_distance_that_it_states(self):
        ways = [w for w in itertools.product((-1, 0, 1), repeat=3) if any(w)]
        for place, steps in stories(GROUPS, 80):
            for step, part in steps:
                if step["type"] not in ("start", "edit"):
                    continue
                back = lambda p: [sum((a - o) * n for a, o, n in zip(p, part.at(0, 0, 0), axis)) for axis in part.axes]
                for point, solid in part.points:
                    spot = back(point)
                    # All around it, at almost the distance to the surface that the job claims.
                    around = [[c + 0.98 * part.clear * n / math.hypot(*way) for c, n in zip(spot, way)] for way in ways]
                    told = {material(part.shape, p) for p in (spot, *around)}
                    self.assertEqual(told, {solid}, (place, step.get("name"), spot, part.shape))

    def test_an_edit_names_faces_and_edges_that_are_there(self):
        """Close around the middle of a face one half is solid, and around an edge a quarter or three quarters are."""
        rng, checked = random.Random(5), collections.Counter()
        ways = [[w / math.hypot(*way) for w in way] for way in ([rng.gauss(0, 1) for _ in range(3)] for _ in range(24))]
        for place, steps in stories(1200, 400):
            for (_, before), (step, _) in itertools.pairwise(steps):
                # What a later feature of an edit names may be new.
                first = step["features"][0] if step["type"] == "edit" else {}
                for kind, (low, high) in dict(faces=(22, 24), edges=(6, 18)).items():
                    for selector in first.get(kind, []):
                        p = [a - o for a, o in zip(selector["point"], before.at(0, 0, 0))]
                        spot = [sum(a * n for a, n in zip(p, axis)) for axis in before.axes]
                        sides = [[c + way * 2e-4 * before.s * n for c, n in zip(spot, w)] for w in ways for way in (-1, 1)]
                        solid = [material(before.shape, side) for side in sides]
                        crossed = sum(a != b for a, b in zip(solid[::2], solid[1::2]))
                        self.assertTrue(low <= crossed <= high, (place, step["name"], spot, crossed, before.shape))
                        checked[step["name"], kind] += 1
        self.assertGreater(min(checked.values()), 20, checked)
        self.assertEqual(len(checked), 19, checked)

    def test_the_volume_and_the_area_are_those_of_the_shape(self):
        """By sections: the area of a level is the slope of the volume, so a wrong formula shows in the volume."""
        parts = [part for _, part in jobs.story("job-plate-1-00000000", "plate", 1)[0]]
        long = {place[1]: steps for place, steps in stories(0, 4)}
        # No disc, as the slope of a chamfer is no step.
        parts += [long[family][-1][1] for family in ("plate", "box", "block")]
        for part in parts:
            shape = part.shape
            count, (x0, y0, _), (x1, y1, top) = 200, part.lo, part.hi
            levels = sorted({0, shape.high, *(x[3] for x in (shape.boss, shape.post) if x), *(x[4] for x in [shape.pocket] if x)})
            total = 0
            for low, high in itertools.pairwise(levels):
                spots = itertools.product(range(count), repeat=2)
                cell = (x1 - x0) * (y1 - y0) / count**2
                spot = lambda i, j: (x0 + (i + 0.5) * (x1 - x0) / count, y0 + (j + 0.5) * (y1 - y0) / count)
                total += sum(material(shape, (*spot(i, j), (low + high) / 2)) for i, j in spots) * cell * (high - low)
            self.assertAlmostEqual(total / part.volume, 1, delta=2e-3)
            self.assertEqual(top, levels[-1])

    def test_a_job_has_every_kind_of_step(self):
        asked, edits = collections.Counter(), collections.Counter()
        for place in places():
            steps, file = jobs.story(*place)
            kinds = [step["type"] for step, _ in steps]
            self.assertEqual(sorted(kinds), sorted(["start", *["edit"] * 3, "refuse", "cancel", *["save"] * 2, "reopen"]))
            self.assertEqual(kinds[-1], "save")
            self.assertEqual(bool(file), place[1] == "file")
            for (step, before), (twin, _) in itertools.pairwise(steps):
                if step["type"] == "refuse":
                    asked[step["request"]] += 1
                    # One feature is another one, so it is that one that cannot be done.
                    pairs = list(zip(step["features"], twin["features"], strict=True))
                    self.assertEqual(sum(a != b for a, b in pairs), 1)
                    self.assertEqual(twin["type"], "edit")
            edits.update(step["name"] for step, _ in steps if step["type"] == "edit")
        self.assertEqual(set(asked), set(jobs.REQUESTS))
        self.assertGreater(min(asked.values()), 3)
        self.assertGreater(min(edits.values()), 2, edits)
        self.assertEqual(len(edits), 22)

    def test_a_long_job_has_ten_edits_and_no_two_are_the_same(self):
        edits, repeats = collections.Counter(), 0
        for place, steps in stories(0, 400):
            self.assertEqual([step["type"] for step, _ in steps], ["start", *["edit"] * 10, "save", "reopen"])
            names = [step["name"] for step, _ in steps[1:11]]
            self.assertTrue(all(a != b for a, b in itertools.pairwise(names)), names)
            self.assertLessEqual(max(collections.Counter(names).values()), ten_edits.TIMES)
            asked = {json.dumps(step["features"]) for step, _ in steps[1:11]}
            self.assertEqual(len(asked), 10, (place, names))
            for (_, before), (step, after) in itertools.pairwise(steps):
                self.assertEqual(before.shape == after.shape, step["type"] != "edit", (place, step.get("name")))
                self.assertTrue(ten_edits.fits(after.shape, after.s), (place, step.get("name"), after.shape))
            edits.update(names)
            repeats += len(set(names)) < 10
        # Here a chamfer that is taken away twice would be the same request.
        steps, _ = ten_edits.story("long-disc-1-00001197", "disc", 0)
        self.assertEqual(len({json.dumps(step["features"]) for step, _ in steps[1:11]}), 10)
        # All those of the short jobs, and three that put something back.
        self.assertEqual(len(edits), 25, edits)
        self.assertGreater(min(edits.values()), 20, edits)
        self.assertGreater(repeats, 200)

    def test_an_edit_that_leaves_too_little_room_is_not_asked_for(self):
        block = jobs.Shape(10, x0=-30, x1=30, deep=40, corner=4, hole=(15, 4, 3), boss=(-17, 3, 4, 16), pocket=(0, 0, 12, 16, 5, 2))
        disc = jobs.Shape(10, disc=30, hole=(0, 0, 4), boss=(0, 0, 9, 17), ring=(6, 20, 2), bevel=2)
        for shape, spoiled in (
            (block, dict(high=4.9)),
            (block, dict(corner=17.5)),
            (block, dict(hole=(15, 4, 0.9))),
            (block, dict(hole=(25, 4, 3))),
            (block, dict(hole=(9, 4, 3))),
            (block, dict(hole=(6, 4, 3))),
            (block, dict(other=(15, 11, 3))),
            (block, dict(x1=20)),
            (block, dict(boss=(-17, 3, 4, 11))),
            (block, dict(boss=(-10, 3, 4, 16))),
            (block, dict(post=(-20, 9, 2, 13))),
            (block, dict(pocket=(0, 0, 12, 16, 1, 2))),
            (block, dict(pocket=(0, 0, 12, 16, 9, 2))),
            (block, dict(pocket=(0, 0, 12, 16, 5, 5.5))),
            (block, dict(pocket=(0, 0, 12, 30, 5, 2))),
            (disc, dict(bevel=5.5)),
            (disc, dict(hole=(0, 0, 8))),
            (disc, dict(boss=(0, 0, 17, 17))),
            (disc, dict(ring=(6, 20, 7))),
            (disc, dict(ring=(18, 20, 3))),
        ):
            self.assertTrue(ten_edits.fits(shape, 1))
            self.assertFalse(ten_edits.fits(replace(shape, **spoiled), 1), spoiled)

    def test_the_file_of_a_part_is_closed(self):
        """Each edge is used by two faces, and they go along it in opposite ways. A kernel reads the rest."""
        kinds = collections.Counter()
        for place in places(120, ten_edits.KIND, ten_edits.FAMILIES):
            steps, file = ten_edits.story(*place)
            lines = dict(re.findall(r"^#(\d+)=(.*);$", file, re.M))
            listed = lambda text: re.findall(r"#(\d+)", text)
            (shell,) = [line for line in lines.values() if line.startswith("CLOSED_SHELL")]
            used, surfaces = collections.defaultdict(list), collections.Counter()
            for face in listed(shell):
                self.assertTrue(lines[face].startswith("ADVANCED_FACE"))
                *bounds, surface = listed(lines[face])
                surfaces[lines[surface].split("_")[0].split("(")[0]] += 1
                for bound in bounds:
                    (loop,) = listed(lines[bound])
                    for edge in listed(lines[loop]):
                        (curve,) = listed(lines[edge])
                        used[curve].append(lines[edge].endswith(".T.)") == lines[bound].endswith(".T.)"))
            self.assertEqual({tuple(sorted(ways)) for ways in used.values()}, {(False, True)}, place)
            # As many faces of each kind as the part has.
            names = dict(plane="PLANE", cylinder="CYLINDRICAL", cone="CONICAL")
            self.assertEqual(surfaces, {names[kind]: n for kind, n in steps[0][1].faces.items() if n}, place)
            kinds.update(surfaces)
        self.assertEqual(len(kinds), 3)

    def test_the_last_digit_of_a_cosine_changes_no_job(self):
        """It can be another one in the C library of another machine."""
        found = []
        for cos, sin in ((math.cos, math.sin), (lambda x: math.nextafter(COS(x), 2), lambda x: math.nextafter(SIN(x), 2))):
            jobs.direction.cache_clear()
            with patch.object(math, "cos", cos), patch.object(math, "sin", sin):
                pools = jobs.jobs(8, 1), jobs.jobs(8, 1, ten_edits.FAMILIES, ten_edits.story, ten_edits.KIND)
                found.append([list(pool) for pool in pools])
        self.assertEqual(*found)
        for k in range(1, 50):
            for ours, theirs in zip(jobs.direction(k / 8), (COS(k / 8), SIN(k / 8))):
                self.assertAlmostEqual(ours, theirs, delta=2 * math.ulp(theirs))

    def test_a_suite_is_the_same_each_time_and_has_its_files(self):
        with tempfile.TemporaryDirectory() as tmp:
            for name in ("a", "b"):
                suites.write_suite(Path(tmp) / name, "job", "test", "Apache-2.0", jobs.jobs(8, 3))
            long = jobs.jobs(4, 3, ten_edits.FAMILIES, ten_edits.story, ten_edits.KIND)
            self.assertEqual([(key.rsplit("-", 4)[0], bool(file)) for key, _, file in long][::4], [(f"long-{f}", True) for f in ten_edits.FAMILIES])
            found = [{p.name: p.read_bytes() for p in (Path(tmp) / name).rglob("*.*")} for name in ("a", "b")]
            self.assertEqual(*found)
            self.assertEqual(sum(name.endswith(".step") for name in found[0]), 8)
            self.assertEqual(sum(name.endswith(".json") for name in found[0]), 33)


def block(high):
    """A block as the toy adapter makes it, and what is known about it."""
    sides = [[-10, -7], [10, -7], [10, 7], [-10, 7]]
    lines = [dict(type="line", start=a, end=b) for a, b in zip(sides, sides[1:] + sides[:1])]
    frame = dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 1, 0], z=[0, 0, 1])
    placed = dict(frame=frame, profile=dict(outer=dict(segments=lines), holes=[]))
    step = {"type": "extrude", "name": "block", "operation": "new", "from": 0, "to": high, "profiles": [placed]}
    expected = dict(volume=280 * high, area=560 + 68 * high, bbox=dict(min=[-10, -7, 0], max=[10, 7, high]))
    points = [[[0, 0, high + way * 0.4], way < 0] for way in (-1, 1)]
    return [step], dict(expected, witnesses=points, clearance=0.4, shells=1)


def up(by, name="move"):
    return [dict(type="move_faces", name=name, by=[0, 0, by], faces=[dict(type="extreme", direction=[0, 0, 1])])]


class Answering(unittest.TestCase):
    """The adapter in between, around the toy adapter."""

    # The number of the request for each step of the job below. Before a cancel comes a request for a copy.
    SAVE, REOPEN, FIRST, REFUSE, SECOND, CANCEL, THIRD, LAST = 1, 2, 3, 4, 5, 7, 8, 9
    STEPS = [SAVE, REOPEN, FIRST, REFUSE, SECOND, CANCEL, THIRD, LAST]

    def run_with(self, **plan):
        """The last step that was run, how many there were, and the row."""
        features, start = block(10)
        steps = [
            dict(type="save"),
            dict(type="reopen"),
            dict(type="edit", name="first", features=up(3), expected=block(13)[1]),
            dict(type="refuse", name="gone", features=up(-40), request="N4"),
            dict(type="edit", name="second", features=up(-1), expected=block(12)[1]),
            dict(type="cancel", name="slow", features=up(5, "slow"), after_ms=50, expected=block(17)[1]),
            dict(type="edit", name="third", features=up(2), expected=block(14)[1]),
            dict(type="save"),
        ]
        key = next(f"toy-{n}" for n in itertools.count() if not intelligence.holdout(f"toy-{n}"))
        history = dict(format="lupabench.history/1", id=key, features=features)
        document = dict(format="lupabench.job/1", id=key, start=dict(history=history, expected=start), steps=steps)
        with tempfile.TemporaryDirectory(dir=CLI.parent) as tmp:
            suites.write_suite(f"{tmp}/suite", "job", "test", "Apache-2.0", [(key, suites.encode(document))])
            empty = dict(format="lupabench.history/3", id=key)
            plan = dict(plan, id=key, slow=self.CANCEL, history=empty)
            Path(tmp, f"{key}.json").write_bytes(suites.encode(plan))
            adapter = f"{sys.executable} -E {job_mistakes.__file__} answer {tmp} {TOY}"
            command = [CLI, "run", "--suite", f"{tmp}/suite", "--output", f"{tmp}/run", "--adapter", adapter]
            subprocess.run([*command, "--reference-adapter", TOY], check=True, capture_output=True)
            (row,) = json.loads(Path(tmp, "run/ledger.json").read_bytes())["rows"]
        return row

    def test_without_a_mistake_a_job_is_right(self):
        row = self.run_with()
        self.assertEqual((row["verdict"], len(row["steps"])), ("match", 9), row)
        self.assertTrue(job_mistakes.noticed("none", row, None, 9))

    def test_a_job_ends_at_the_step_with_the_mistake(self):
        mesh = dict(mesh="gap", where=0.5)
        for at, plan, cause in (
            (self.SAVE, dict(instead=up(1)), "saved file, "),
            (self.LAST, dict(older=True, keep=self.THIRD), "saved file, "),
            (self.FIRST, dict(instead=[], say="done"), "material witness"),
            (self.THIRD, dict(instead=up(2.2), say="done"), "bbox"),
            (self.REFUSE, dict(instead=up(1), say="refused"), "part changed by a refused edit"),
            (self.REFUSE, dict(instead=up(1), say="refused", hidden=True), "part changed by a refused edit"),
            (self.REFUSE, dict(instead=[], say="done"), "impossible edit, called valid"),
            (self.REFUSE, dict(older=True, keep=self.FIRST, instead=[], say="refused"), "part changed by a refused edit"),
            (self.CANCEL, dict(instead=up(0.001), say="cancelled"), "part changed by a cancelled edit"),
            (self.CANCEL, dict(older=True, keep=self.SECOND, instead=[], say="cancelled"), "part changed by a cancelled edit"),
            (self.REOPEN, dict(spoil=mesh), ""),
            (self.SECOND, dict(spoil=dict(mirror=[2], grown=0.1)), ""),
        ):
            with self.subTest(at=at, **plan):
                row = self.run_with(at=at, **plan)
                k = 1 + self.STEPS.index(at)
                self.assertEqual((row["verdict"], len(row["steps"])), ("mismatch", k + 1), row)
                self.assertIn(cause, row["cause"])
                self.assertTrue(row["cause"].startswith(f"step {k} "), row["cause"])
                self.assertTrue(job_mistakes.noticed("edit-not-done", row, k, 9))
                # At another step it would not be this mistake that was found.
                self.assertFalse(job_mistakes.noticed("edit-not-done", row, k - 1, 9))
                self.assertFalse(job_mistakes.noticed("none", row, None, 9))

    def test_the_report_names_the_step_of_ten_where_a_job_went_wrong(self):
        features, start = block(10)
        moves = [3, -1, 2, 4, -2.5, 1, -3, 5, 1.5, -2]
        heights = list(itertools.accumulate(moves, initial=10))
        names = [f"lift-{'abcdefghij'[k]}" for k in range(10)]
        steps = [dict(type="edit", name=name, features=up(by), expected=block(high)[1]) for name, by, high in zip(names, moves, heights[1:])]
        steps += [dict(type="save"), dict(type="reopen")]
        spoiled = {k: dict(at=k, instead=up(1.1 * by), say="done") for k, by in enumerate(moves, 1)}
        spoiled |= {11: dict(at=11, instead=up(1)), 12: dict(at=12, older=True, keep=10), None: {}}
        jobs_of, suite = {}, []
        with tempfile.TemporaryDirectory(dir=CLI.parent) as tmp:
            for k, plan in spoiled.items():
                key = next(key for n in itertools.count() if not intelligence.holdout(key := f"toy-at-{k or 'none'}-{n}"))
                jobs_of[k] = key
                history = dict(format="lupabench.history/1", id=key, features=features)
                document = dict(format="lupabench.job/1", id=key, start=dict(history=history, expected=start), steps=steps)
                suite.append((key, suites.encode(document)))
                plan = dict(plan, id=key, slow=None, history=dict(format="lupabench.history/3", id=key))
                Path(tmp, f"{key}.json").write_bytes(suites.encode(plan))
            suites.write_suite(f"{tmp}/suite", "job", "test", "Apache-2.0", suite)
            adapter = f"{sys.executable} -E {job_mistakes.__file__} answer {tmp} {TOY}"
            command = [CLI, "run", "--suite", f"{tmp}/suite", "--output", f"{tmp}/run", "--adapter", adapter]
            subprocess.run([*command, "--reference-adapter", TOY], check=True, capture_output=True)
            report = Path(tmp, "run/summary.md").read_text()
        self.assertIn("**Jobs completed: 7.7%** (1 of 13).", report)
        for k, key in jobs_of.items():
            told = [line for line in report.splitlines() if f"`{key}`" in line]
            if k is None:
                self.assertEqual(told, [])
                continue
            self.assertEqual(len(told), 1, (k, report))
            what = {11: "save | –", 12: "reopen | –"}.get(k) or f"edit | `{names[k - 1]}`"
            self.assertTrue(told[0].startswith(f"| `{key}` | {k} of 12, {what} | Wrong: "), told)
            # One job ends at each step, and all that are left reach it.
            kind = {11: "save", 12: "reopen"}.get(k, "edit")
            self.assertIn(f"| {k} {kind} | {14 - k} | {13 - k} | 1 |", report)

    def test_a_wrong_number_is_named_as_one(self):
        # So small that the part is still close. The job goes on, and its report names the first such step.
        row = self.run_with(at=self.SECOND, spoil=dict(volume=5e-4))
        self.assertEqual((row["verdict"], row["grade"], row["fault"], len(row["steps"])), ("match-loose", "close", "number", 9))
        self.assertTrue(row["cause"].startswith("step 5 edit, volume"), row["cause"])
        for k in range(1, 9):
            self.assertEqual(job_mistakes.noticed("wrong-volume", row, k, 9), k == 5)

    def test_what_the_kernel_does_not_do_is_no_mistake(self):
        row = self.run_with(at=self.FIRST, instead=up(-40), say="done")
        self.assertEqual(row["verdict"], "refused")
        self.assertIn("not planted", row["reason"])


class Planting(unittest.TestCase):
    def test_every_mistake_is_another_part_at_that_step(self):
        pool = list(itertools.islice(job_mistakes.pool(), 60))
        for mistake in (*job_mistakes.ALWAYS, *job_mistakes.SIZES):
            size, planted, kinds = 0.25, 0, collections.Counter()
            for place in pool:
                steps, _ = jobs.story(*place)
                found = job_mistakes.plant(steps, (place[0], place[2]), mistake, size, random.Random(f"{mistake} {place}"))
                if not found:
                    continue
                planted += 1
                k, plan = found
                step = steps[k][0]
                kinds[step["type"]] += 1
                self.assertEqual(plan["at"], job_mistakes.places(steps)[k])
                if "instead" in plan and step["type"] in ("edit", "refuse", "cancel"):
                    # An impossible edit may be called done as it is, or become the possible one.
                    self.assertNotEqual(plan["instead"], step["features"], (mistake, place))
                if plan.get("older"):
                    # It is the part from before an edit that has been done by now.
                    kept = job_mistakes.places(steps).index(plan["keep"])
                    self.assertLess(kept, k)
                    self.assertEqual(steps[kept][0]["type"], "edit")
            self.assertGreater(planted, 5, mistake)
            saving = mistake in ("wrong-file", "changed-by-saving")
            self.assertNotIn("edit" if saving else "save", kinds)

    def test_a_long_job_can_go_wrong_at_each_of_its_steps(self):
        kinds = collections.Counter()
        for place in itertools.islice(job_mistakes.pool(job_mistakes.LONG), 40):
            steps = ten_edits.story(*place)[0]
            self.assertTrue(place[0].startswith("long-"))
            for k, mistake in enumerate(job_mistakes.STEPS, 1):
                found = job_mistakes.plant(steps, (place[0], place[2]), mistake, 0, random.Random(f"{mistake} {place}"))
                # Without a step before it from the same pool nothing is left out.
                self.assertEqual((found[0], found[1]["at"]), (k, k), (mistake, place))
                if steps[k][0]["type"] == "edit":
                    self.assertNotEqual(found[1]["instead"], steps[k][0]["features"])
                kinds[mistake] += 1
        self.assertEqual(len(kinds), 12)

    def test_an_amount_is_off_by_a_share_of_what_it_changes(self):
        place = ("job-plate-1-00000000", "plate", 1)
        part = jobs.draw(jobs.Part(place[0], place[2]), jobs.begin("plate", jobs.Part(*place[::2]).s, jobs.Part(*place[::2]).raw))
        found = jobs.edits(place[0], place[2], part.shape)
        for name, (features, shape, _) in found.items():
            if name not in job_mistakes.MOVES + job_mistakes.RESIZES:
                continue
            after = jobs.draw(jobs.Part(*place[::2]), shape)
            (right,), (wrong,) = features, job_mistakes.amiss(dict(name=name, features=features), after, 0.1)
            (half,) = job_mistakes.half_way(dict(name=name, features=features), part, False)
            (back,) = job_mistakes.half_way(dict(name=name, features=features), part, True)
            if "by" in right:
                self.assertAlmostEqual(math.dist(right["by"], wrong["by"]), 0.1 * job_mistakes.size_of(name, shape))
                self.assertEqual([2 * x for x in half["by"]], right["by"])
                self.assertEqual([-x for x in back["by"]], right["by"])
                continue
            key = "radius" if "radius" in right else "distance"
            self.assertAlmostEqual(wrong[key], 1.1 * right[key])
            self.assertTrue(min(back[key], right[key]) < half[key] < max(back[key], right[key]))

    def test_a_job_counts_only_when_it_is_right_without_the_mistake(self):
        right, wrong = dict(verdict="match", grade="right"), dict(verdict="mismatch", grade="wrong", cause="step 1 edit, volume")
        rows = {
            "none-a": dict(right, steps=[right] * 3),
            "none-b": dict(wrong, steps=[right, wrong]),
            "none-c": dict(right, steps=[right] * 3),
            "a": dict(wrong, steps=[right, wrong]),
            "b": dict(wrong, steps=[right, wrong]),
            # Caught, but at the step before.
            "c": dict(wrong, cause="start, volume", steps=[wrong]),
            "d": dict(verdict="refused", reason="not planted: no", steps=[right, dict(verdict="refused")]),
            # The kernel never came back with the mistake, so there was nothing to judge.
            "e": dict(verdict="timeout", steps=[right, dict(verdict="timeout")]),
        }
        entries = {
            ("half-way", 0): [(key, (job, "plate", 0), 1, 3) for key, job in zip("abcde", "abcaa")],
            ("none", 0): [(f"none-{key}", (key, "plate", 0), None, 3) for key in "abc"],
        }
        counts = job_mistakes.tally(entries, rows, 2)
        self.assertEqual(counts["half-way"], [dict(size=0, planted=2, caught=1, missed=["plate: start, volume"])])
        self.assertEqual((counts["none"][0]["caught"], counts["none"][0]["planted"]), (2, 3))
        with self.assertRaisesRegex(ValueError, "half-way fits in only 2 jobs"):
            job_mistakes.tally(entries, rows, 3)
        # The report has to give the step as well.
        self.assertTrue(job_mistakes.noticed("half-way", rows["a"], 1, 3))
        self.assertFalse(job_mistakes.noticed("half-way", dict(rows["a"], cause="step 2 edit, volume"), 1, 3))
        # A part that is only close is not right, neither in the job itself nor before the mistake.
        close = dict(verdict="match-loose", grade="close")
        self.assertFalse(job_mistakes.noticed("none", dict(right, steps=[right, close, right]), None, 3))
        late = dict(wrong, cause="step 2 edit, volume")
        self.assertTrue(job_mistakes.noticed("half-way", dict(late, steps=[right, right, wrong]), 2, 3))
        self.assertFalse(job_mistakes.noticed("half-way", dict(late, steps=[right, close, wrong]), 2, 3))


@unittest.skipUnless(KERNEL, "needs a kernel that does jobs")
class WithAKernel(unittest.TestCase):
    def ledger(self, cases):
        with tempfile.TemporaryDirectory(dir=CLI.parent) as tmp:
            suites.write_suite(f"{tmp}/suite", "job", "test", "Apache-2.0", cases)
            # Under another name, so that it can also read the files that it saves.
            named = Path(tmp, "named")
            named.write_text(f"#!/bin/sh\n'{KERNEL}' | sed -u 's/\"kernel\":\"[^\"]*\"/\"kernel\":\"Tested\"/'\n")
            named.chmod(0o755)
            command = [CLI, "run", "--suite", f"{tmp}/suite", "--output", f"{tmp}/run", "--adapter", named]
            subprocess.run([*command, "--reference-adapter", KERNEL], check=True, capture_output=True)
            return json.loads(Path(tmp, "run/ledger.json").read_bytes())["rows"]

    def test_its_jobs_are_right_after_every_step(self):
        rows = self.ledger(jobs.jobs(12, 1))
        self.assertGreaterEqual(len(rows), 40)
        for row in rows:
            self.assertTrue(job_mistakes.noticed("none", row, None, 9), row)
            stopped = next(step for step in row["steps"] if step["step"] == "cancel")
            self.assertEqual(stopped["ended"], "kernel")

    def test_it_completes_jobs_of_ten_edits(self):
        rows = self.ledger(jobs.jobs(12, 1, ten_edits.FAMILIES, ten_edits.story, ten_edits.KIND))
        self.assertGreaterEqual(len(rows), 40)
        for row in rows:
            self.assertEqual((row["verdict"], row["grade"], row["planned"], len(row["steps"])), ("match", "right", 12, 13), row)
            self.assertTrue(all(step["asks"] for step in row["steps"][1:11]))


if __name__ == "__main__":
    unittest.main()
