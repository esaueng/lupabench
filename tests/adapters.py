"""The adapters that live in this repository: each one replays the fixtures and all versions of
the history, says `unsupported` to what it does not know, and says who refused.

    python3 -B tests/adapters.py target/release/lupabench ADAPTER...
"""

import collections
import copy
import itertools
import json
import math
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import precision
import probes

CLI = Path(sys.argv[1]).resolve()
ADAPTERS = [Path(word).resolve() for word in sys.argv[2:]]
sys.argv = sys.argv[:1]

# A block of 20 x 14 x 10 mm around the vertical through the origin.
BLOCK = precision.prism("new", [0, 0, 0], 0, 10, 20, 14)
VOLUME = 2800
CORNER = [10, 7, 5]
UP = [0, 0, 1]
ALL = dict(type="all")


def blend(kind, size, *edges):
    name = dict(fillet="radius", chamfer="distance")[kind]
    return {"type": kind, "name": "b", name: size, "edges": list(edges)}


def at(kind, *point):
    return dict(type=kind, point=list(point))


def along(kind, *direction):
    return dict(type=kind, direction=list(direction))


def turned(operation, inner, outer, height, end=math.tau):
    """A ring about the vertical through the origin."""
    corners = [[inner, 0], [outer, 0], [outer, height], [inner, height]]
    sides = zip(corners, corners[1:] + corners[:1])
    segments = [dict(type="line", start=a, end=b) for a, b in sides]
    frame = dict(origin=[0, 0, 0], x=[1, 0, 0], y=UP, z=[0, -1, 0])
    profile = dict(outer=dict(segments=segments), holes=[])
    return {
        "type": "revolve",
        "name": "r",
        "operation": operation,
        "from": 0,
        "to": end,
        "axis": dict(origin=[0, 0, 0], direction=UP),
        "profiles": [dict(frame=frame, profile=profile)],
    }


def ball(radius):
    low, high = [0, -radius], [0, radius]
    arc = dict(type="arc", start=low, end=high, center=[0, 0], radius=radius, ccw=True)
    half = dict(outer=dict(segments=[arc, dict(type="line", start=high, end=low)]), holes=[])
    step = turned("new", 1, 2, 1)
    step["profiles"][0]["profile"] = half
    return step


def named(name, step):
    return dict(step, name=name)


def copies(kind, what, **how):
    """A pattern or a mirror. `what` lists the names of features, or is the body."""
    of = dict(type="body") if what == "body" else dict(type="features", names=what)
    return {"type": kind, "name": "copies", "of": of, **how}


def row(what, *along):
    return copies("linear_pattern", what, along=[dict(step=s, count=n) for s, n in along])


def shell(thickness, *open):
    return dict(type="shell", name="shell", thickness=thickness, open=list(open))


def edit(kind, *faces, **how):
    """An edit of the part by its faces."""
    return dict(type=kind, name="e", faces=list(faces), **how)


def sketch(origin, wide, deep=None, axes=precision.AXES):
    """A rectangle or a disc around a place."""
    return precision.prism("new", origin, 0, 1, wide, deep, axes)["profiles"]


def line(start, end):
    return dict(type="line", start=start, end=end)


def arc(start, end, center, normal):
    return dict(type="arc", start=start, end=end, center=center, normal=normal)


def swept(operation, profiles, *path):
    return dict(type="sweep", name="s", operation=operation, path=list(path), profiles=profiles)


def lofted(operation, *sections):
    """Each section is a sketch or a point."""
    return dict(type="loft", name="l", operation=operation, sections=[dict(point=x) if type(x[0]) is not dict else x[0] for x in sections])


def uneven(distance, faces, *edges, **size):
    return dict(type="unequal_chamfer", name="u", distance=distance, faces=list(faces), edges=list(edges), **size)


def draft(angle, height, *faces):
    return dict(type="draft", name="d", angle=angle, plane=dict(origin=[0, 0, height], normal=UP), faces=list(faces))


def upto(operation, start, face, profiles):
    return {"type": "extrude_to_face", "name": "x", "operation": operation, "from": start, "face": face, "profiles": profiles}


def replay(adapter, version, *steps, deflection=0.1):
    history = dict(format=f"lupabench.history/{version}", id="s", features=steps)
    options = dict(mesh=True, deflection=deflection)
    return probes.call(adapter, dict(op="replay", id="s", options=options, history=history))


class Session:
    """One process that keeps its part from request to request."""

    def __init__(self, adapter):
        self.process = subprocess.Popen([adapter], stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)

    def __enter__(self):
        return self

    def __exit__(self, *_):
        self.process.kill()
        self.process.wait()
        for pipe in (self.process.stdin, self.process.stdout):
            pipe.close()

    def send(self, op, **more):
        self.process.stdin.write(json.dumps(dict(more, protocol="lupabench/1", op=op)).encode() + b"\n")
        self.process.stdin.flush()

    def answer(self):
        return json.loads(self.process.stdout.readline())

    def ask(self, op, **more):
        self.send(op, **more)
        return self.answer()

    def open(self, *steps):
        return self.ask("open", id="s", history=part(*steps))

    def edit(self, *steps):
        return self.ask("edit", history=part(*steps))

    def look(self):
        """The volume and how many faces, edges and vertices there are."""
        reply = self.ask("measure", options=dict(mesh=True, deflection=0.1))
        body = reply.get("body") or reply
        return round(body["volume"], 6), body["faces"], body["edges"], body["vertices"]


def part(*steps):
    return dict(format="lupabench.history/3", id="s", features=list(steps))


class Adapters(unittest.TestCase):
    def each(self, check):
        for adapter in ADAPTERS:
            with self.subTest(adapter.name):
                check(adapter)

    def test_the_fixtures(self):
        def check(adapter):
            with tempfile.TemporaryDirectory(dir=CLI.parent) as work:
                command = [CLI, "run", "--split", "all", "--seed", "1", "--corpus"]
                command += [ROOT / "fixtures/deepcad/synthetic", "--adapter", adapter]
                subprocess.run([*command, "--output", f"{work}/run"], capture_output=True)
                rows = json.loads(Path(work, "run/ledger.json").read_bytes())["rows"]
            found = {row["id"]: row["verdict"] for row in rows}
            wanted = dict.fromkeys(found, "match")
            # A reference that is another part, and a step that no history can hold.
            wanted["history-misses-reference"] = "reference-invalid"
            wanted["unsupported-revolve"] = "unsupported-feature"
            self.assertEqual(len(found), 10)
            self.assertEqual(found, wanted)

        self.each(check)

    def check_volumes(self, cases):
        def check(adapter):
            for version, steps, volume in cases:
                with self.subTest(steps[-1]):
                    reply = replay(adapter, version, *steps)
                    self.assertEqual(reply["status"], "ok", reply)
                    self.assertTrue(reply["body"]["valid"])
                    self.assertAlmostEqual(reply["body"]["volume"] / volume, 1, delta=1e-6)

        self.each(check)

    def test_versions_1_and_2(self):
        ring, corner = math.pi * (64 - 25) * 6, (1 - math.pi / 4) * 1.5**2
        halves = [
            precision.prism(op, [x, 0, 0], 0, 10, 10, 14) for op, x in (("new", -5), ("join", 5))
        ]
        slant = math.sqrt(0.5)
        cases = [
            (1, [BLOCK, precision.prism("cut", [0, 0, 0], -1, 11, 6)], VOLUME - 90 * math.pi),
            (2, [turned("new", 5, 8, 6)], ring),
            (2, [turned("new", 5, 8, 6, math.pi / 2)], ring / 4),
            (2, [BLOCK, turned("cut", 2, 3, 10)], VOLUME - 50 * math.pi),
            (2, [BLOCK, blend("chamfer", 2, at("through", *CORNER))], VOLUME - 20),
            # Two joined halves are one block, whose long edge is not split in two.
            (2, [*halves, blend("chamfer", 2, at("nearest", 0, -8, -1))], VOLUME - 40),
        ]
        # Nor is one that the sketch draws in two pieces.
        split = copy.deepcopy(BLOCK)
        lower = split["profiles"][0]["profile"]["outer"]["segments"]
        lower.insert(0, dict(lower[0], end=[3, -7]))
        lower[1]["start"] = [3, -7]
        for point in (at("through", 3, -7, 10), at("nearest", 0, -7, 10)):
            cases.append((2, [split, blend("chamfer", 1, point)], VOLUME - 10))
        for selector, length in (
            (at("through", *CORNER), 10),
            (at("nearest", *CORNER), 10),
            (along("parallel", *UP), 40),
            (along("extreme", slant, slant, 0), 10),
        ):
            cases.append((2, [BLOCK, blend("fillet", 1.5, selector)], VOLUME - corner * length))
        # A frustum: the four edges of the top, chamfered by 1 mm.
        frustum = (280 + 18 * 12 + 4 * 19 * 13) / 6
        cases.append((2, [BLOCK, blend("chamfer", 1, along("face", *UP))], 9 * 280 + frustum))
        cube = precision.prism("new", [0, 0, 0], 0, 10, 10, 10)
        # What is left of a cube with all edges rounded: a cube, plates, quarter rods and a ball.
        rounded = 6**3 + 6 * 36 * 2 + 12 * 6 * math.pi + 4 / 3 * math.pi * 8
        cases.append((2, [cube, blend("fillet", 2, ALL)], rounded))
        self.check_volumes(cases)

    def test_fillets_on_edges_of_both_kinds(self):
        """The upright edges of a boss are the odd ones at its foot, and go first. The foot is not, so one step is the same as three."""
        boss = precision.prism("join", [0, 0, 0], 10, 14, 8, 6)
        uprights = [at("through", x, y, 12) for x in (-4, 4) for y in (-3, 3)]
        foot, top = ([at("through", *spot, z) for spot in ((4, 0), (-4, 0), (0, 3), (0, -3))] for z in (10, 14))
        # What a fillet leaves of a square corner, and how far the middle of that is from the sides.
        corner, middle = 1 - math.pi / 4, (10 - 3 * math.pi) / (12 - 3 * math.pi)
        volume = VOLUME + 8 * 6 * 4 - 4 * 4 * corner
        lower, upper = (corner * (20 + 2 * math.pi * (1 + way * middle)) for way in (1, -1))
        blends = [
            ([blend("fillet", 1, *uprights, *foot, *top)], volume + lower - upper),
            # Around the round corners one edge names the others.
            ([blend("fillet", 1, foot[0], *uprights, top[1])], volume + lower - upper),
            ([blend("fillet", 1, *some) for some in (uprights, foot[:1], top[:1])], volume + lower - upper),
            ([blend("fillet", 1, *foot, *uprights)], volume + lower),
        ]
        self.check_volumes([(2, [BLOCK, boss, *steps], v) for steps, v in blends])

        # This boss ends at a side of the block. What goes on around it would have to come before itself.
        block = precision.prism("new", [0, 0, 0], 0, 10, 20, 20)
        flush = precision.prism("join", [-4, -1.5, 0], 10, 16, 12, 7)
        ends = blend("fillet", 1, at("through", -10, -1.5, 16), at("through", 2, -1.5, 16))

        def check(adapter):
            reply = replay(adapter, 2, block, flush, ends, blend("fillet", 0.4, ALL))
            self.assertEqual((reply["status"], reply.get("by")), ("refused", "adapter"), reply)

        self.each(check)

    def test_patterns_and_mirrors(self):
        def hole(x, y):
            return named("hole", precision.prism("cut", [x, y, 0], -1, 11, 2))

        # What a hole takes away, and the area that two holes 1 mm apart share.
        drilled, lens = 10 * math.pi, 2 * math.pi / 3 - math.sqrt(3) / 2
        upright = dict(origin=[0, 0, 0], direction=UP)
        boss = named("boss", precision.prism("join", [-6, 0, 0], 9, 12, 3, 3))
        side = dict(origin=[0, 0, 0], normal=[1, 0, 0])
        first, again = named("first", row(["hole"], ([5, 0, 0], 3))), ["hole", "first"]
        across = dict(origin=[8, 0, 0], normal=[-1, 0, 0])
        steps = (
            ([hole(-6, -3), row(["hole"], ([6, 0, 0], 3), ([0, 6, 0], 2))], -6 * drilled),
            # Clockwise, and not all the way round.
            (
                [
                    hole(5, 0),
                    copies("circular_pattern", ["hole"], axis=upright, angle=-math.pi / 3, count=4),
                ],
                -4 * drilled,
            ),
            # A boss and its chamfered edge.
            (
                [
                    boss,
                    blend("chamfer", 1, at("through", -6, 1.5, 12)),
                    row(["boss", "b"], ([6, 0, 0], 3)),
                ],
                3 * (18 - 1.5),
            ),
            # Later copies cut into earlier ones.
            ([hole(0, 0), row(["hole"], ([1, 0, 0], 3))], 20 * lens - 3 * drilled),
            ([hole(6, 3), copies("mirror", ["hole"], plane=side)], -2 * drilled),
            # A pattern repeats the copies of another one, and the first hole when that is named.
            ([hole(-5, -3), first, row(again, ([0, 6, 0], 2))], -6 * drilled),
            ([hole(-5, -3), first, row(["first"], ([0, 6, 0], 2))], -5 * drilled),
            ([copies("mirror", "body", plane=across)], 16 * 140),
            ([row("body", ([30, 0, 0], 2), ([0, 14, 0], 2))], 3 * VOLUME),
        )
        self.check_volumes([(3, [BLOCK, *more], VOLUME + extra) for more, extra in steps])

    def test_shells(self):
        top, bottom = along("extreme", *UP), at("through", 1, 2, 0)
        post, corner = at("through", *CORNER), 1 - math.pi / 4
        notch = precision.prism("cut", [7, 4, 0], -1, 11, 6, 6)
        cases = (
            ([shell(1, top)], VOLUME - 18 * 12 * 9),
            ([shell(1)], VOLUME - 18 * 12 * 8),
            ([shell(1, top, bottom)], VOLUME - 18 * 12 * 10),
            # The hollow has a smaller round, or a sharp edge when the round is within the wall.
            (
                [blend("fillet", 3, post), shell(1, top)],
                VOLUME - 9 * corner * 10 - (18 * 12 - 4 * corner) * 9,
            ),
            ([blend("fillet", 0.5, post), shell(1, top)], VOLUME - 2.5 * corner - 18 * 12 * 9),
            # The wall of a hole is outside it, and that of an inside corner has a sharp edge.
            (
                [precision.prism("cut", [0, 0, 0], -1, 11, 6), shell(1, top)],
                VOLUME - 90 * math.pi - (18 * 12 - 16 * math.pi) * 9,
            ),
            ([notch, shell(1, top)], VOLUME - 360 - (18 * 12 - 36) * 9),
        )
        self.check_volumes([(3, [BLOCK, *steps], volume) for steps, volume in cases])

    def test_a_mesh_has_no_gaps(self):
        """Two posts on a plate that overlap by a ten-millionth of a millimetre. A kernel may give up on
        them, but an adapter must not fill what is missing with triangles that do not meet the others."""
        posts = [precision.prism("join", [x, 0, 0], 3, 5, 4) for x in (-2, 2 - 1e-7)]
        for adapter in ADAPTERS:
            with self.subTest(adapter=adapter.name):
                reply = replay(adapter, 3, precision.prism("new", [0, 0, 0], 0, 3, 20, 10), *posts)
                if reply["status"] == "refused":
                    self.assertEqual(reply["by"], "kernel")
                    continue
                self.assertEqual(reply["status"], "ok", reply)
                mesh, sides = reply["body"]["mesh"], collections.Counter()
                corners = [tuple(mesh["positions"][3 * i : 3 * i + 3]) for i in mesh["indices"]]
                for one in zip(*[iter(corners)] * 3):
                    sides.update(zip(one, one[1:] + one[:1]))
                self.assertEqual([side for side, n in sides.items() if sides[side[::-1]] != n], [])

    def test_triangles_are_close_to_a_cone(self):
        """A round post of 40 mm that leans by 0.05, and has a hole across one side. Between the hole and the ends the triangles are long."""
        lean, deflection = math.tan(0.05), 0.003
        hole = precision.prism("cut", [0, 0, 10], -21, 0, 5, axes=precision.AXES[1:] + precision.AXES[:1])
        steps = [precision.prism("new", [0, 0, 0], 0, 32, 40), draft(0.05, 0, at("through", 20, 0, 16)), hole]

        def off(x, y, z):
            """How far a point is from the cone."""
            return abs(math.hypot(x, y) - 20 + z * lean) * math.cos(0.05)

        for adapter in ADAPTERS:
            with self.subTest(adapter=adapter.name):
                reply = replay(adapter, 3, *steps, deflection=deflection)
                self.assertEqual(reply["status"], "ok", reply)
                mesh, middles = reply["body"]["mesh"], []
                corners = [mesh["positions"][3 * i : 3 * i + 3] for i in mesh["indices"]]
                for one in zip(*[iter(corners)] * 3):
                    # The ends of the post are flat, and touch the cone only at their edge.
                    if max(off(*p) for p in one) < 1e-6 and len({p[2] for p in one}) > 1:
                        middles.append([sum(c) / 3 for c in zip(*one)])
                self.assertGreater(len(middles), 100)
                self.assertLess(max(off(*p) for p in middles), 1.5 * deflection)

    def test_triangles_are_close_to_a_ring(self):
        """A quarter of a bend. A mesh can keep to its deflection along the bend and around it, and be too far off in between."""
        sizes = (30, 20, 0.1), (30, 20, 0.01), (30, 20, 0.003), (12, 10, 0.03), (12, 10, 0.003), (12, 11.8, 0.01), (12, 11.95, 0.006)
        # The adapter that plants mistakes splits a coarse mesh instead, and that one is as far off as it was before.
        for adapter, (wide, radius, deflection) in itertools.product([one for one in ADAPTERS if one.name != "occt-probes"], sizes):
            with self.subTest(adapter=adapter.name, wide=wide, radius=radius, deflection=deflection):
                bend = swept("new", sketch([0, 0, 0], 2 * radius), arc([0, 0, 0], [wide, 0, wide], [wide, 0, 0], [0, 1, 0]))
                reply = replay(adapter, 3, bend, deflection=deflection)
                self.assertEqual(reply["status"], "ok", reply)

                def off(x, y, z):
                    return abs(math.hypot(math.hypot(x - wide, z) - wide, y) - radius)

                mesh, middles, sides = reply["body"]["mesh"], [], collections.Counter()
                corners = [tuple(mesh["positions"][3 * i : 3 * i + 3]) for i in mesh["indices"]]
                for one in zip(*[iter(corners)] * 3):
                    sides.update(zip(one, one[1:] + one[:1]))
                    # The ends are flat, and touch the ring only at their edge.
                    if max(off(*p) for p in one) < 1e-6 and max(p[2] for p in one) > 1e-6 and min(p[0] for p in one) < wide - 1e-6:
                        middles.append([sum(c) / 3 for c in zip(*one)])
                self.assertGreater(len(middles), 100)
                # The adapter of Open CASCADE measures its mesh. Another one may hand on what its kernel makes, and the judge allows 2.5.
                limit = 1 if "occt" in adapter.name else 1.5
                self.assertLess(max(off(*p) for p in middles), limit * deflection)
                self.assertEqual([side for side, n in sides.items() if sides[side[::-1]] != n], [])

    def test_a_tiny_bend_has_a_mesh(self):
        """A bend of a thousandth of a millimetre, with a mesh close to the least deflection of a kernel. It cannot be much finer, and has to be there."""
        bend = swept("new", sketch([0, 0, 0], 0.002), arc([0, 0, 0], [0.0012, 0, 0.0012], [0.0012, 0, 0], [0, 1, 0]))
        for adapter in ADAPTERS:
            with self.subTest(adapter=adapter.name):
                reply = replay(adapter, 3, bend, deflection=2.3e-7)
                self.assertEqual(reply["status"], "ok", reply)
                self.assertGreater(len(reply["body"]["mesh"]["indices"]), 3000)

    def test_bends_that_cross_have_a_closed_mesh(self):
        """Both need a finer mesh, and each one another. Where they cross, both have to have the same corners."""
        for wide, radius, deflection in ((30, 20, 0.1), (30, 20, 0.03), (24, 20, 0.03)):
            one = swept("new", sketch([0, 0, 0], 2 * radius), arc([0, 0, 0], [wide, 0, wide], [wide, 0, 0], [0, 1, 0]))
            two = swept("join", sketch([0, 3, 0], 1.6 * radius), arc([0, 3, 0], [1.5 * wide, 3, 1.5 * wide], [1.5 * wide, 3, 0], [0, 1, 0]))
            for adapter in ADAPTERS:
                with self.subTest(adapter=adapter.name, wide=wide, deflection=deflection):
                    reply = replay(adapter, 3, one, two, deflection=deflection)
                    self.assertEqual(reply["status"], "ok", reply)
                    mesh, sides = reply["body"]["mesh"], collections.Counter()
                    corners = [tuple(mesh["positions"][3 * i : 3 * i + 3]) for i in mesh["indices"]]
                    for three in zip(*[iter(corners)] * 3):
                        sides.update(zip(three, three[1:] + three[:1]))
                    self.assertEqual([side for side, n in sides.items() if sides[side[::-1]] != n], [])

    def test_many_tight_bends_share_what_is_spent(self):
        """Seven bends that need a very fine mesh each. A request has a time limit, so all of them together get no more than one would."""
        bend = swept("new", sketch([0, 0, 0], 23.8), arc([0, 0, 0], [12, 0, 12], [12, 0, 0], [0, 1, 0]))
        for adapter in ADAPTERS:
            with self.subTest(adapter=adapter.name):
                reply = replay(adapter, 3, bend, row("body", ([60, 0, 0], 7)), deflection=0.01)
                self.assertEqual(reply["status"], "ok", reply)
                self.assertLess(len(reply["body"]["mesh"]["indices"]) / 3, 150000)

    def test_flat_faces_as_splines_take_no_longer(self):
        """OCCT can store the triangles and the surface of a face in two places. Compared as they are, a flat face is far off, and is made finer and finer."""
        steps = [precision.prism("new", [0, 0, 0], 0, 10, 210, 40)]
        steps += [precision.prism("join", [40 * k, 0, 0], 10, 20, 12) for k in range(-2, 3)]
        query = dict(op="replay", id="s", options=dict(mesh=True, deflection=0.003, form="splines"), history=dict(format="lupabench.history/3", id="s", features=steps))
        for adapter in [one for one in ADAPTERS if one.name == "occt-probes"]:
            began = time.monotonic()
            reply = probes.call(adapter, query)
            self.assertEqual(reply["status"], "ok", reply)
            # It takes a third of a second, and took more than twenty.
            self.assertLess(time.monotonic() - began, 8)

    def test_shells_without_room(self):
        # A piece that is no wider than two walls stays solid beside one that is hollow.
        bar = precision.prism("join", [40, 0, 0], 0, 10, 2, 14)
        rod = precision.prism("join", [40, 0, 0], 0, 10, 2)
        thin = precision.prism("join", [40, 0, 0], 0, 10, 1.2)
        disc = precision.prism("join", [40, 0, 0], 0, 2, 12)
        hollow = VOLUME - 18 * 12 * 8
        cases = [([bar, shell(1)], 280), ([bar, shell(1, at("through", 40, 0, 10))], 280)]
        cases += [([rod, shell(1)], 10 * math.pi), ([disc, shell(1)], 72 * math.pi)]
        cases += [([thin, shell(1)], 3.6 * math.pi)]
        cases += [([rod, shell(1, at("through", 40, 0, 10))], 10 * math.pi)]
        # Without its top the disc has room, since only one wall is left above the other.
        cases += [([disc, shell(1, at("through", 40, 0, 2))], (72 - 25) * math.pi)]
        # One wall fills a disc that is open on one side. Open on both sides it is a ring.
        foil, top = precision.prism("join", [40, 0, 0], 0, 0.5, 12), at("through", 40, 0, 0.5)
        cases += [([foil, shell(1, top)], 18 * math.pi)]
        cases += [([foil, shell(1, at("through", 40, 0, 0))], 18 * math.pi)]
        cases += [([foil, shell(1, top, at("through", 40, 0, 0))], 5.5 * math.pi)]
        self.check_volumes([(3, [BLOCK, *steps], hollow + volume) for steps, volume in cases])

        # Room for a cube of 0.002 mm in the middle is not too little.
        def check(adapter):
            cube = precision.prism("new", [0, 0, 0], 0, 10, 10, 10)
            reply = replay(adapter, 3, cube, shell(4.999))
            self.assertEqual(reply["status"], "ok", reply)
            self.assertAlmostEqual(1000 - reply["body"]["volume"], 8e-9, delta=1e-10)
            # In a plate that is no wider than two walls the hollow is flat or inside out.
            for size in ((6.5, 2, 0.5), (6.5, 0.5, 2), (4.5, 2, 2), (6.5, 4, 0.5)):
                with self.subTest(size):
                    plate = precision.prism("new", [0, 0, 0], 0, size[2], *size[:2])
                    reply = replay(adapter, 3, plate, shell(1))
                    said = (reply["status"], reply.get("by"))
                    self.assertEqual(said, ("refused", "kernel"), reply)
            # If no piece has room, the part is refused, whichever comes first.
            stick = precision.prism("join", [0, 0, 0], 0, 10, 1.2)
            for one, two in ((stick, foil), (foil, stick)):
                reply = replay(adapter, 3, dict(one, operation="new"), two, shell(1, top))
                said = (reply["status"], reply.get("by"))
                self.assertEqual(said, ("refused", "kernel"), reply)
            # A round hollow of 280 nm. Only releases under test are asked for it, and not the one of the reader.
            if probes.call(adapter, dict(op="hello"))["version"] != "7.6.3":
                reply = replay(adapter, 3, ball(1), shell(1 - 1.4e-7))
                self.assertEqual((reply["status"], reply["body"]["faces"]), ("ok", 2), reply)

        self.each(check)

    def test_sweeps(self):
        up, over, away = [0, 0, 20], [6, 0, 26], [16, 0, 26]
        bend = line([0, 0, 0], up), arc(up, over, [6, 0, 20], [0, 1, 0]), line(over, away)
        corner = line([0, 0, 0], up), line(up, [10, 0, 20])
        # A bar of 4 x 2 mm, 1 mm to the inside of the bend.
        bar = sketch([1, 0, 0], 4, 2)
        side = [0, 1, 0], [0, 0, 1], [1, 0, 0]
        corners = [[0, 0, 0], [15, 0, 0], [15, 30, 0], [-15, 30, 0], [-15, 0, 0]]
        frame = [line(a, b) for a, b in zip(corners, corners[1:] + corners[:1])]
        # Out of the plane of the first bend. What pointed into that bend points down after it.
        turned = [16, 6, 26], [16, 16, 26]
        twice = *bend[:2], line(over, [10, 0, 26]), arc([10, 0, 26], turned[0], [10, 6, 26], UP), line(*turned)
        self.check_volumes(
            (
                (3, [swept("new", sketch([0, 0, 0], 4), *bend)], 4 * math.pi * (30 + 3 * math.pi)),
                (3, [swept("new", bar, *bend)], 8 * (30 + 2.5 * math.pi)),
                (3, [swept("new", sketch([0, 1, 0], 4, 2), *twice)], 8 * (24 + 3 * math.pi + 2.5 * math.pi + 10)),
                # At a corner the inside is shorter.
                (3, [swept("new", bar, *corner)], 8 * (30 - 2)),
                # A closed frame. The bar lies 1 mm outside of the path.
                (3, [swept("new", sketch([0, -1, 0], 4, 2, side), *frame)], 8 * 4 * 32),
                (3, [BLOCK, swept("cut", sketch([0, 0, -1], 4), line([0, 0, -1], [0, 0, 5]), line([0, 0, 5], [11, 0, 5]))], VOLUME - 4 * math.pi * 15),
                (3, [BLOCK, swept("join", sketch([0, 0, 10], 4), *([line([0, 0, 10], [0, 0, 20]), line([0, 0, 20], [10, 0, 20])]))], VOLUME + 80 * math.pi),
            )
        )

    def test_lofts(self):
        flipped = [0, 1, 0], [-1, 0, 0], [0, 0, 1]
        low, high = sketch([0, 0, 0], 8, 8), sketch([1, 2, 6], 4, 4)
        ring = sketch([0, 0, 0], 8, 8)
        ring[0]["profile"]["holes"] = [dict(segments=[dict(type="circle", center=[0, 0], radius=2, ccw=False)])]
        above = sketch([0, 0, 6], 8, 8)
        above[0]["profile"]["holes"] = [dict(segments=[dict(type="circle", center=[1, 0], radius=1, ccw=False)])]
        self.check_volumes(
            (
                (3, [lofted("new", low, high)], 2 * (64 + 32 + 16)),
                (3, [lofted("new", low, high, sketch([0, 0, 9], 4, 4))], 2 * (64 + 32 + 16) + 48),
                (3, [lofted("new", low, [3, 0, 6])], 128),
                (3, [lofted("new", [0, 0, -3], low, [3, 0, 6])], 192),
                # Two equal squares, with each corner paired with the next one round.
                (3, [lofted("new", low, sketch([0, 0, 6], 8, 8, flipped))], 256),
                (3, [lofted("new", sketch([0, 0, 0], 8), sketch([0, 0, 6], 4))], 2 * math.pi * (16 + 8 + 4)),
                (3, [lofted("new", sketch([0, 0, 0], 8), sketch([0, 0, 6], 4, None, flipped))], 2 * math.pi * (16 + 4)),
                (3, [lofted("new", ring, above)], 6 * 64 - 2 * math.pi * (4 + 2 + 1)),
                (3, [BLOCK, lofted("cut", sketch([0, 0, 4], 4, 4), sketch([0, 0, 10], 8, 8))], VOLUME - 2 * (64 + 32 + 16)),
                (3, [BLOCK, lofted("join", sketch([0, 0, 10], 8, 8), sketch([0, 0, 16], 4, 4))], VOLUME + 2 * (64 + 32 + 16)),
            )
        )

    def test_unequal_chamfers(self):
        top, edge = at("through", 0, 0, 10), at("through", 0, 7, 10)
        side, step = at("through", 0, 7, 5), precision.prism("join", [0, 0, 10], 0, 5, 20, 6)
        foot, slant = at("through", 0, 3, 10), math.sqrt(0.5)
        self.check_volumes(
            (
                (3, [BLOCK, uneven(3, [top], edge, other=1)], VOLUME - 30),
                (3, [BLOCK, uneven(3, [side], edge, angle=0.2)], VOLUME - 90 * math.tan(0.2)),
                # The other side of a step is a corner that is filled.
                (3, [BLOCK, step, uneven(3, [at("through", 0, 5, 10)], foot, other=1)], VOLUME + 600 + 30),
                (3, [BLOCK, step, uneven(3, [at("through", 0, 3, 12)], foot, angle=0.2)], VOLUME + 600 + 90 * math.tan(0.2)),
                # A tangent outline, from one of its edges and any of its walls.
                *(
                    (
                        3,
                        [BLOCK, blend("fillet", 4, along("parallel", *UP)), uneven(1, [wall], edge, other=2)],
                        VOLUME - 160 * (4 - math.pi) - 36 - 2 * math.pi * (4 - 2 / 3),
                    )
                    for wall in (side, at("through", -10, 0, 5), at("through", 6 + 4 * slant, 3 + 4 * slant, 5))
                ),
            )
        )

    def test_drafts(self):
        t = math.tan(0.1)
        walls = [at("through", *p) for p in ((10, 0, 5), (-10, 0, 5), (0, 7, 5), (0, -7, 5))]

        def tower(low, high):
            """The block with walls that have moved in by this much at its foot and at its top."""
            a, b, c = ((20 - 2 * k) * (14 - 2 * k) for k in (low, (low + high) / 2, high))
            return 10 / 6 * (a + 4 * b + c)

        hole, wall = precision.prism("cut", [0, 0, 0], -1, 11, 6), at("through", 3, 0, 5)
        slot = precision.prism("cut", [10, 0, 0], -1, 11, 4, 2)
        self.check_volumes(
            (
                (3, [BLOCK, draft(0.1, 0, *walls)], tower(0, 10 * t)),
                (3, [BLOCK, draft(-0.1, 5, *walls)], tower(5 * t, -5 * t)),
                (3, [BLOCK, draft(0.1, 10, walls[0])], VOLUME + 700 * t),
                (3, [BLOCK, hole, draft(0.1, 0, wall)], VOLUME - 10 * math.pi / 3 * (9 + 3 * (3 + 10 * t) + (3 + 10 * t) ** 2)),
                # Of a wall on both sides of a slot, only the named piece turns.
                (3, [BLOCK, slot, draft(0.1, 0, at("through", 10, 4, 5))], VOLUME - 40 - 6 * 50 * t),
                # The rounded edges beside a named wall go with it, and so do the walls behind them.
                (
                    3,
                    [BLOCK, blend("fillet", 4, along("parallel", *UP)), draft(0.1, 0, walls[2])],
                    tower(0, 10 * t) - (4 - math.pi) * 10 / 3 * (16 + 4 * (4 - 10 * t) + (4 - 10 * t) ** 2),
                ),
            )
        )

    def test_extrusions_up_to_a_face(self):
        high = precision.prism("join", [20, 0, 0], 0, 16, 20, 14)
        rod = precision.prism("new", [0, 0, 20], -7, 7, 8, None, ([1, 0, 0], [0, 0, 1], [0, -1, 0]))
        square = sketch([0, 0, 10], 4, 4)
        below, near = 2 * math.sqrt(12) + 8 * math.pi / 3, at("through", 0, 0, 24)
        self.check_volumes(
            (
                (3, [BLOCK, high, upto("join", 0, along("extreme", *UP), square)], VOLUME + 280 * 16 + 96),
                # It ends beside the face, in its plane. From above it goes down to there.
                (3, [BLOCK, high, upto("cut", -1, at("through", 0, 0, 10), sketch([20, 0, 16], 4, 4, ([1, 0, 0], [0, -1, 0], [0, 0, -1])))], VOLUME + 280 * 16 - 96),
                # The far side of the rod is named, and the near side ends it.
                (3, [BLOCK, rod, upto("join", 0, near, square)], VOLUME + 16 * math.pi * 14 + 4 * (40 - below)),
                (3, [BLOCK, rod, upto("join", -3, near, square)], VOLUME + 16 * math.pi * 14 + 4 * (40 - below)),
            )
        )

    def test_a_leaning_side_of_a_loft_is_flat(self):
        """A tapered block has flat sides at every size, whatever surface the kernel gives them. A pin ends there, and the side can move."""
        cases = []
        for low, high, tall in (60, 28, 14), (46, 27, 24), (83, 27, 40), (70, 14, 43), (49, 10, 27), (73, 23, 59), (88, 10, 27), (40, 20, 30):
            block = lofted("new", sketch([0, 0, 0], low, low), sketch([0, 0, tall], high, high))
            volume, side = tall * (low * low + low * high + high * high) / 3, (low + high) / 4
            there = at("through", side, 0, tall / 2)
            pin = sketch([low, 0, tall / 2], 6, None, ([0, 1, 0], [0, 0, -1], [-1, 0, 0]))
            cases.append((3, [block, upto("join", 0, there, pin)], volume + 9 * math.pi * (low - side)))
            cases.append((3, [block, edit("move_faces", there, by=[1, 0, 0])], volume + tall * (low + high) / 2))
        self.check_volumes(cases)

    def test_shapes_that_cannot_be(self):
        top, edge, side = at("through", 0, 0, 10), at("through", 0, 7, 10), at("through", 0, 7, 5)
        square = sketch([0, 0, 10], 4, 4)
        twin = precision.prism("join", [30, 0, 0], 0, 10, 10, 10)
        rod = precision.prism("new", [0, 0, 20], -7, 7, 8, None, ([1, 0, 0], [0, 0, 1], [0, -1, 0]))
        walls = [at("through", *p) for p in ((10, 0, 5), (-10, 0, 5), (0, 7, 5), (0, -7, 5))]
        cases = (
            # No face, an edge between two, and two faces.
            ([upto("join", 0, at("through", 0, 0, 5), square)], "adapter"),
            ([upto("join", 0, edge, square)], "adapter"),
            ([twin, upto("join", 0, along("extreme", *UP), square)], "adapter"),
            # The sweep goes the other way, or beside the wall, or half of it goes past the rod.
            ([rod, upto("join", 20, at("through", 0, 0, 24), square)], None),
            ([upto("join", 0, side, square)], None),
            ([rod, upto("join", 0, at("through", 0, 0, 24), sketch([3, 0, 10], 4, 4))], None),
            # A named face that is not beside the edge, one on each side, and no room.
            ([uneven(3, [at("through", 0, -7, 5)], edge, other=1)], "adapter"),
            ([uneven(3, [top, side], edge, other=1)], "adapter"),
            ([uneven(15, [top], edge, other=1)], None),
            ([uneven(3, [top], at("through", 0, 0, 5), other=1)], "adapter"),
            # A top that is parallel to the plane, no face there, a face of another kind, and one that is gone.
            ([draft(0.1, 0, top)], None),
            ([draft(0.1, 0, at("through", 0, 0, 5))], "adapter"),
            ([precision.prism("join", [0, 0, 10], 0, 5, 8), blend("fillet", 1, at("through", 4, 0, 15)), draft(0.1, 10, at("through", 3 + math.sqrt(0.5), 0, 14 + math.sqrt(0.5)))], None),
            ([draft(0.7, 0, *walls)], None),
        )

        def check(adapter):
            for steps, by in cases:
                with self.subTest(steps):
                    reply = replay(adapter, 3, BLOCK, *steps)
                    self.assertEqual(reply["status"], "refused", reply)
                    self.assertIn(reply["by"], (by,) if by else ("adapter", "kernel"))

        self.each(check)

    def test_edits(self):
        top, side, corner = along("extreme", *UP), along("extreme", 1, 0, 0), 1 - math.pi / 4
        hole = precision.prism("cut", [0, 0, 0], -1, 11, 6)
        blind = precision.prism("cut", [0, 0, 0], 6, 11, 6)
        boss = precision.prism("join", [0, 0, 0], 10, 14, 6)
        wide, bevel = precision.prism("join", [0, 0, 0], 10, 14, 12), blend("chamfer", 1, at("through", 6, 0, 14))
        wall, high = at("through", 3, 0, 8), at("through", 3, 0, 12)
        post = at("through", 10 - 2 + math.sqrt(2), 7 - 2 + math.sqrt(2), 5)
        slope = at("through", 0, 6, 9)
        bevels = [at("through", x, y, 9.5) for x, y in ((9.5, 0), (-9.5, 0), (0, 6.5), (0, -6.5))]
        move = lambda *faces, by: edit("move_faces", *faces, by=by)
        disc = lambda r: math.pi * r * r
        high_top, ridge = at("through", 0, 0, 14), (280 + 4 * 247 + 18 * 12) / 6
        rims = blend("chamfer", 1, *(at("through", x, y, 10) for x, y in ((10, 0), (-10, 0), (0, 7), (0, -7))))
        left = precision.prism("cut", [-6, 0, 0], 6, 11, 4)
        low, broad = precision.prism("cut", [0, 0, 0], 9, 11, 4), blend("chamfer", 3, *(at("through", x, y, 10) for x, y in ((10, 0), (-10, 0), (0, 7), (0, -7))))
        slopes = [at("through", x, y, 8.5) for x, y in ((8.5, 0), (-8.5, 0), (0, 5.5), (0, -5.5))]
        mouth, lower = precision.prism("cut", [8.5, 0, 0], 7, 11, 0.8), [at("through", x, y, 9) for x, y in ((9, 5), (-9, 0), (0, 6), (0, -6))]
        notch, drill = precision.prism("cut", [0, 5, 0], 6, 11, 1.4, 1.4), precision.prism("cut", [0, -3, 0], -1, 11, 2)
        bore, other = precision.prism("cut", [0, 0, 0], 8, 15, 3), precision.prism("join", [6, 0, 0], 10, 13, 4)
        ring, bottom = at("through", 2.25, 0, 14), at("through", 0, 0, 8)
        across = ([1, 0, 0], [0, 0, 1], [0, -1, 0])
        tunnel, bored = precision.prism("cut", [0, 0, 4.5], -8, 8, 8, 3, across), VOLUME - 8 * 3 * 14
        small, pit = precision.prism("cut", [-2, 0, 0], 8, 11, 3), precision.prism("cut", [2.5, 0, 0], 1, 4, 2)
        pillar, around = precision.prism("join", [0, 0, 0], 3, 5, 2), at("through", 8, 0, 10)
        narrow, slit = precision.prism("cut", [0, 0, 0], -1, 11, 3), precision.prism("cut", [3.5, 0, 0], -1, 11, 1, 12)
        foot = 2 * math.pi * (3.5 - math.pi / 4 * (4 - 4 / (3 * math.pi)))
        cases = (
            # One face, two faces that go the same way, and one that slides within its plane.
            ([move(top, by=[0, 0, 5])], 20 * 14 * 15),
            ([move(top, side, by=[2, 3, 5])], 22 * 14 * 15),
            ([hole, move(side, by=[-3, 0, 0])], 17 * 140 - 10 * disc(3)),
            # A long way within the plane does not hide a short one out of it.
            ([move(top, by=[50000, 0, 0.004])], 280 * 10.004),
            ([move(top, by=[5e5, 0, 0.004])], 280 * 10.004),
            # A boss gets shorter and a hole deeper, until the face has reached their ends.
            ([boss, move(at("through", 8, 0, 10), by=[0, 0, 3])], 280 * 13 + disc(3)),
            ([boss, move(at("through", 8, 0, 10), by=[0, 0, 4])], 280 * 14),
            ([blind, move(top, by=[0, 0, 3])], 280 * 13 - 7 * disc(3)),
            ([blind, move(top, by=[0, 0, -4])], 280 * 6),
            # Unless the ends go along, in either order.
            ([blind, move(top, at("through", 0, 0, 6), by=[0, 0, -5])], 280 * 5 - 4 * disc(3)),
            ([blind, move(at("through", 0, 0, 6), top, by=[0, 0, -5])], 280 * 5 - 4 * disc(3)),
            ([boss, move(at("through", 8, 0, 10), high_top, by=[0, 0, 5])], 280 * 15 + 4 * disc(3)),
            ([left, move(top, at("through", -6, 0, 6), by=[-10, 0, 5])], 280 * 15 - 4 * disc(2)),
            ([left, move(at("through", -6, 0, 6), top, by=[-10, 0, 5])], 280 * 15 - 4 * disc(2)),
            # The top of a boss and the floor of the hole in it, with and without the face around it.
            ([boss, bore, move(around, ring, by=[0, 0, 3])], 280 * 13 + 4 * disc(3) - 9 * disc(1.5)),
            ([boss, bore, other, move(ring, bottom, by=[0, 0, 2.5])], VOLUME + 6.5 * disc(3) + 3 * disc(2) - 6 * disc(1.5)),
            # A floor that goes into a tunnel and out of it, over a hole in the floor there.
            ([tunnel, small, move(at("through", -2, 0, 8), by=[0, 0, -3])], bored - 4 * disc(1.5)),
            ([tunnel, small, move(at("through", -2, 0, 8), by=[0, 0, -6])], bored - 5 * disc(1.5)),
            ([tunnel, small, pit, move(at("through", -2, 0, 8), by=[0, 0, -6.5])], bored - 5.5 * disc(1.5) - 2 * disc(1)),
            ([tunnel, small, move(around, at("through", -2, 0, 8), by=[0, 0, -3])], bored - 280 * 3 - disc(1.5)),
            # So does the top of a boss in there, up through the ceiling.
            ([tunnel, pillar, move(at("through", 0, 0, 5), by=[0, 0, 7])], bored + 5 * disc(1)),
            # A whole hole, and one that breaks through.
            ([blind, move(wall, at("through", 0, 0, 6), by=[4, 2, -1])], VOLUME - 5 * disc(3)),
            ([blind, move(at("through", 0, 0, 6), by=[0, 0, -8])], VOLUME - 10 * disc(3)),
            ([hole, edit("delete_faces", wall)], VOLUME),
            ([boss, edit("delete_faces", high, top)], VOLUME),
            ([hole, edit("resize_hole", wall, radius=4)], VOLUME - 10 * disc(4)),
            ([boss, edit("resize_hole", high, radius=2)], VOLUME + 4 * disc(2)),
            # A hole that gets wider than a slit beside it is far away, on both sides.
            ([narrow, slit, edit("resize_hole", at("through", -1.5, 0, 5), radius=5)], VOLUME - 10 * (disc(5) + 12 - 25 * (math.asin(0.8) - math.asin(0.6)))),
            # A round goes along, also at the foot of a boss, and can be taken away or get another radius.
            ([blend("fillet", 2, at("through", *CORNER)), move(side, by=[4, 0, 0])], 3360 - 40 * corner),
            ([blend("fillet", 2, at("through", *CORNER)), edit("delete_faces", post)], VOLUME),
            ([blend("fillet", 2, at("through", *CORNER)), edit("resize_fillet", post, radius=5)], VOLUME - 250 * corner),
            ([boss, blend("fillet", 1, at("through", 3, 0, 10)), edit("resize_hole", high, radius=3)], VOLUME + 4 * disc(3) + foot),
            # A chamfer stays in its plane, unless it is resized or goes along.
            ([blend("chamfer", 2, at("through", 0, 7, 10)), move(top, by=[0, 0, 1])], 280 * 11 - 20 * 4.5),
            ([blend("chamfer", 2, at("through", 0, 7, 10)), move(top, slope, by=[0, 0, 1])], 280 * 11 - 40),
            ([blend("chamfer", 2, at("through", 0, 7, 10)), edit("resize_chamfer", slope, distance=3)], VOLUME - 90),
            # A face with all its chamfers, further than they are high, and the same at the top of a boss.
            ([blend("chamfer", 1, along("face", *UP)), move(top, *bevels, by=[0, 0, 2])], 280 * 11 + ridge),
            ([blend("chamfer", 1, along("face", *UP)), move(top, *bevels, by=[0, 0, -2])], 280 * 7 + ridge),
            ([boss, rims, move(at("through", 8, 0, 10), *bevels, high_top, by=[0, 0, 5])], 280 * 14 + ridge + 4 * disc(3)),
            ([low, broad, move(top, at("through", 0, 0, 9), *slopes, by=[0, 0, -4])], 280 * 3 + (280 + 4 * 187 + 14 * 8) / 2 - disc(2)),
            # A blind hole in a chamfer goes along with both.
            ([blend("chamfer", 2, along("face", *UP)), mouth, move(top, *lower, at("through", 8.5, 0, 7), by=[0, 0, 4])], 280 * 12 + (280 + 4 * 216 + 160) / 3 - 2.5 * disc(0.4)),
            # So does one across the edge of a chamfer, with a round hole beside it that goes through.
            ([blend("chamfer", 2, along("face", *UP)), notch, drill, move(top, *lower, at("through", 0, 5, 6), by=[0, 0, -1])], 280 * 7 + (280 + 4 * 216 + 160) / 3 - 1.4 * 0.7 * 7.65 - 9 * disc(1)),
            ([wide, bevel, move(at("through", 4, 0, 14), at("through", 5.5, 0, 13.5), by=[0, 0, 3])], VOLUME + 6 * disc(6) + disc(1) / 3 * 91),
            # Later steps know nothing of it.
            ([hole, move(top, by=[0, 0, -2]), row(["prism"], ([7, 0, 0], 2))], 280 * 8 - 16 * disc(3)),
            ([edit("move_faces", top, by=[0, 0, 5]), precision.prism("cut", [0, 0, 0], 10, 16, 6)], 280 * 15 - 5 * disc(3)),
        )
        plain = lambda step: dict(step, name="prism") if step["type"] == "extrude" else step
        self.check_volumes([(3, [BLOCK, *map(plain, steps)], volume) for steps, volume in cases])

    def test_some_of_several_blends_that_meet(self):
        """The blends round the top run on until they meet, since the upright edges stay sharp. Each is one of its own."""
        rim = lambda out, z: [at("through", *p, z) for p in ((10 - out, 0), (0, 7 - out), (out - 10, 0), (0, out - 7))]

        def volume(kind, sizes):
            """The block less what the four blends cut in, layer by layer."""
            deep, steps, cut = max(sizes), 4000, 0
            for i in range(steps):
                # Thin layers at the top, where a round begins flat.
                part = (i + 0.5) / steps
                z = deep * part * part
                a, b, c, d = (0 if z >= r else r - z if kind == "chamfer" else r - math.sqrt(z * (2 * r - z)) for r in sizes)
                cut += (280 - (20 - a - c) * (14 - b - d)) * 2 * deep * part / steps
            return VOLUME - cut

        cases = []
        for kind, size, out in (("fillet", "radius", 1 - math.sqrt(0.5)), ("chamfer", "distance", 0.5)):
            places = rim(out, 10 - out)
            # With blends on two sides only, an edit on the wrong side finds none.
            for count, named in ((2, [0]), (2, [1]), (2, [0, 1]), (4, [0]), (4, [0, 1]), (4, [0, 2]), (4, [0, 1, 2, 3])):
                before, faces = blend(kind, 1, *rim(0, 10)[:count]), [places[i] for i in named]
                sizes = lambda new: [new if i in named else int(i < count) for i in range(4)]
                for new in (0.5, 2):
                    cases.append(([before, edit("resize_" + kind, *faces, **{size: new})], volume(kind, sizes(new))))
                cases.append(([before, edit("delete_faces", *faces)], volume(kind, sizes(0)) if any(sizes(0)) else VOLUME))

        def check(adapter):
            for steps, wanted in cases:
                with self.subTest(steps):
                    reply = replay(adapter, 3, BLOCK, *steps)
                    # A kernel may say that it cannot do it.
                    if (reply["status"], reply.get("by")) != ("refused", "kernel"):
                        self.assertEqual(reply["status"], "ok", reply)
                        self.assertAlmostEqual(reply["body"]["volume"] / wanted, 1, delta=1e-6)
                        self.assertTrue(reply["body"]["valid"])

        self.each(check)

    def test_faces_in_pieces(self):
        """A hole or a groove cuts a face in pieces. They grow together where it closes, and a face can also fall into
        pieces on its way. Each part is drawn once more as it should be."""
        across = ([1, 0, 0], [0, 0, 1], [0, -1, 0])
        block = lambda high: precision.prism("new", [0, 0, 0], 0, high, 20, 14)
        round_ = lambda x, z, r: precision.prism("cut", [x, 0, z], -8, 8, 2 * r, None, across)
        hole = lambda r, low=-1, x=0: precision.prism("cut", [x, 0, 0], low, 20, 2 * r)
        tops = lambda *xs: [at("through", x, 0.3, 10) for x in xs]
        move = lambda *faces, by: edit("move_faces", *faces, by=by)
        wedge = round_(0, 0, 1)
        corners = [[-2, 7], [2, 7], [0, 12]]
        sides = [dict(type="line", start=a, end=b) for a, b in zip(corners, corners[1:] + corners[:1])]
        wedge["profiles"][0]["profile"]["outer"]["segments"] = sides
        wedge["profiles"][0]["frame"]["origin"] = [0, 0, 0]
        foot, post = precision.prism("join", [14, 0, 0], 0, 2, 16, 6), precision.prism("join", [20, 0, 0], 2, 10, 4, 4)
        # A hole that slants through a chamfer and its two edges.
        bevel, slope = lambda size: blend("chamfer", size, at("through", 0, 7, 10)), math.hypot(1, 0.5)
        lean = ([1, 0, 0], [0, 1 / slope, 0.5 / slope], [0, -0.5 / slope, 1 / slope])
        slant = precision.prism("cut", [0, 6.3, 8], -40, 40, 1.4, None, lean)
        halves = [at("through", x, 6, 9) for x in (-5, 5)]
        step = [hole(3, 5, 5.5), hole(1, -1, 5.5)]
        wall = at("through", 1, 0, 9)
        # A top with a chamfer on two sides, and tunnels under it that cut only those in pieces.
        ridge = lambda high: blend("chamfer", 1.2, at("through", 0, 7, high), at("through", 0, -7, high))
        roof = [*tops(-9), *(at("through", x, y, 9.4) for x in (-9, 9) for y in (-6.4, 6.4))]
        lower, upper = round_(0, 5.32, 2.06), round_(2.25, 7.31, 2.48)
        done = (
            ([round_(0, 10, 2), move(*tops(-6, 6), by=[0, 0, 3])], [block(13), round_(0, 10, 2)]),
            ([round_(-4, 10, 1), round_(4, 10, 1.5), move(*tops(-8, 0, 8), by=[3, 1, 3])], [block(13), round_(-4, 10, 1), round_(4, 10, 1.5)]),
            # What lies in the same plane and is not named stays there.
            ([foot, post, round_(0, 10, 2), move(*tops(-6, 6), by=[0, 0, 3])], [block(13), foot, post, round_(0, 10, 2)]),
            # The walls of the groove meet at 12 mm.
            ([wedge, move(*tops(-6, 6), by=[0, 0, 4])], [block(14), wedge]),
            ([bevel(2), slant, move(*halves, by=[0.9, 0.2, 0.6])], [BLOCK, bevel(1.2), slant]),
            ([bevel(2), slant, move(*halves, by=[0, 1, 1])], [BLOCK, slant]),
            # Down into a tunnel and to the floor of a hole beside it, and on.
            ([round_(-4, 5, 1.5), *step, move(*tops(-6), by=[0, 0, -6])], [block(4), round_(-4, 5, 1.5), *step]),
            ([round_(-4, 4, 2), *step, move(*tops(-6), by=[0, 0, -7])], [block(3), round_(-4, 4, 2), *step]),
            # The top and its chamfers go down together, further than either is wide.
            ([ridge(10), upper, move(*roof, by=[0, 0, -3])], [block(7), ridge(7), upper]),
            ([ridge(10), upper, move(*roof, by=[1, 0, -6])], [block(4), ridge(4), upper]),
            ([ridge(10), lower, upper, move(*roof, by=[0, 0, -4])], [block(6), ridge(6), lower, upper]),
            # A hole that ends in a tunnel gets wider than that, once without and once with its other half.
            ([round_(0, 5, 2), hole(1, 5), edit("resize_hole", wall, radius=3)], [BLOCK, round_(0, 5, 2), hole(3)]),
            ([round_(0, 5, 2), hole(1), edit("resize_hole", wall, at("through", 1, 0, 1), radius=3)], [BLOCK, round_(0, 5, 2), hole(3)]),
            ([round_(0, 7, 1), round_(0, 3, 2.6), hole(0.5, 7), edit("resize_hole", at("through", 0.5, 0, 9), radius=2)], [BLOCK, round_(0, 7, 1), round_(0, 3, 2.6), hole(2, 3)]),
        )
        # Nothing beside one half ends it where the groove is closed.
        refused = (
            [round_(0, 10, 2), move(*tops(-6), by=[0, 0, 3])],
            [round_(0, 9, 2), move(*tops(-6), by=[0, 0, -4])],
            [bevel(2), slant, move(halves[0], by=[0, 0.4, 0.4])],
        )
        named = lambda steps: [dict(s, name=f"s{i}") for i, s in enumerate(steps)]

        def check(adapter):
            for steps, plain in done:
                with self.subTest(steps):
                    wanted = replay(adapter, 3, *named(plain))["body"]
                    reply = replay(adapter, 3, *named([BLOCK, *steps]))
                    # A kernel may say that it cannot do it.
                    if (reply["status"], reply.get("by")) != ("refused", "kernel"):
                        self.assertEqual(reply["status"], "ok", reply)
                        self.assertAlmostEqual(reply["body"]["volume"] / wanted["volume"], 1, delta=1e-6)
                        self.assertTrue(reply["body"]["valid"])
            for steps in refused:
                with self.subTest(steps):
                    self.assertEqual(replay(adapter, 3, *named([BLOCK, *steps]))["status"], "refused")

        self.each(check)

    def test_holes_across_a_chamfer(self):
        """A hole or a slot that cuts a chamfer and its edges stays where it is, whatever becomes of the chamfer. Each part
        is drawn once more as it should be."""
        edge = lambda high: at("through", 9, 7, high)
        block = lambda high: precision.prism("new", [0, 0, 0], 0, high, 20, 14)
        bevel = lambda size, high=10: blend("chamfer", size, edge(high))
        hole = lambda y, r, low=-1, x=0: precision.prism("cut", [x, y, 0], low, 20, 2 * r)
        slot = lambda y, wide, deep, low=-1: precision.prism("cut", [0, y, 0], low, 20, wide, deep)
        slope = 1 / math.sqrt(2)
        square = precision.prism("cut", [0, 6, 9], -3, 9, 0.8, None, ([1, 0, 0], [0, slope, -slope], [0, slope, slope]))
        # Some cut the chamfer in pieces, and all of those are named.
        faces, top = [at("through", x, 6, 9) for x in (-8, -1.8, 8)], at("through", -5, 0, 10)
        resize = lambda size, *more: edit("resize_chamfer", *faces, *more, distance=size)
        raise_ = lambda high, *more: edit("move_faces", top, *more, by=[0, 0, high])
        cases = []
        # In the chamfer alone, across one of its edges, across both, and open at the side. One is blind, one leans.
        for cut in (
            hole(6, 0.4),
            hole(5, 0.5, 7),
            hole(6, 1.5),
            hole(6.5, 1),
            slot(6, 1, 1),
            slot(5, 2, 1, 7),
            slot(6, 2, 4),
            slot(6.5, 2, 3),
            square,
        ):
            cases += [([bevel(2), cut, resize(size)], [BLOCK, bevel(size), cut]) for size in (0.7, 1.3, 3, 4.5)]
            cases += [
                ([bevel(2), cut, raise_(1)], [block(11), bevel(3, 11), cut]),
                ([bevel(2), cut, raise_(-1)], [block(9), bevel(1, 9), cut]),
                ([bevel(2), cut, raise_(1, *faces)], [block(11), bevel(2, 11), cut]),
            ]
        both = [hole(6, 1.5, x=-4), slot(5, 1, 6)]
        # Slots that meet in a corner, of which each ends in the other, and slanted ones that cross in the chamfer.
        corner = [slot(5.5, 1.4, 5), precision.prism("cut", [1.4, 6.6, 0], -1, 20, 2.4, 1.6)]
        across = [
            precision.prism("cut", [x, 6, 9], -40, 40, wide, deep, ([z, 0, -y], [0, 1, 0], [y, 0, z]))
            for x, wide, deep, y, z in ((0.5, 1.4, 5, 0.6, 0.8), (-0.5, 1.2, 3, -0.6, 0.8))
        ]
        # The chamfer reaches these only when it grows, and leaves some when it shrinks.
        near = [hole(4.4, 0.4), hole(3.6, 0.3, 6, x=3), slot(3, 1, 1, 8)]
        for cuts in (both, corner, across, near):
            # The crossing ones leave a piece between them.
            more = [at("through", -0.05, 5.1, 9.9)] if cuts is across else []
            cases += [([bevel(2), *cuts, resize(size, *more)], [BLOCK, bevel(size), *cuts]) for size in (0.7, 1.3, 3, 4.5)]
            cases += [
                ([bevel(2), *cuts, raise_(1.5)], [block(11.5), bevel(3.5, 11.5), *cuts]),
                ([bevel(2), *cuts, raise_(-0.8)], [block(9.2), bevel(1.2, 9.2), *cuts]),
                ([bevel(2), *cuts, raise_(-0.8, *faces, *more)], [block(9.2), bevel(2, 9.2), *cuts]),
            ]
        self.same_as(cases)

    def test_a_piece_of_its_own_goes_along(self):
        across = ([1, 0, 0], [0, 0, 1], [0, -1, 0])
        block = lambda high: precision.prism("new", [0, 0, 0], 0, high, 20, 14)
        post = lambda high, x=20: precision.prism("join", [x, 0, 0], 0, high, 4, 4)
        groove = precision.prism("cut", [0, 0, 10], -8, 8, 4, None, across)
        hole = precision.prism("cut", [-4, 0, 0], -1, 20, 2)
        tops = [at("through", x, 0.3, 10) for x in (-7, 6, 20)]
        self.same_as(
            [
                ([*first, *cuts, edit("move_faces", *order, by=[0, 0, by])], [block(10 + by), post(10 + by), *cuts])
                for first in ([BLOCK, post(10)], [dict(post(10), type="extrude", operation="new"), dict(block(10), operation="join")])
                for cuts in ([], [hole], [groove], [groove, hole])
                for order in (tops, tops[::-1])
                for by in (3, -1)
            ]
        )

    def same_as(self, cases):
        """Every part has the volume of the other, also when its holes are cut once more. So they are in their places. A
        kernel may say that it cannot make a few of them."""
        named = lambda steps: [dict(s, name=f"s{i}") for i, s in enumerate(steps)]

        def check(adapter):
            refused = 0
            for steps, plain in cases:
                steps = steps if steps[0].get("operation") == "new" else [BLOCK, *steps]
                wanted = replay(adapter, 3, *named(plain))["body"]
                again = [s for s in plain if s.get("operation") == "cut"]
                for more in ([], again) if again else ([],):
                    with self.subTest(steps=steps, again=bool(more)):
                        reply = replay(adapter, 3, *named(steps + more))
                        if (reply["status"], reply.get("by")) == ("refused", "kernel"):
                            refused += 1
                            break
                        self.assertEqual(reply["status"], "ok", reply)
                        self.assertAlmostEqual(reply["body"]["volume"] / wanted["volume"], 1, delta=1e-6)
                        self.assertTrue(reply["body"]["valid"])
            self.assertLess(refused, len(cases) / 4)

        self.each(check)

    def test_edits_that_cannot_be_done(self):
        top, side = along("extreme", *UP), along("extreme", 1, 0, 0)
        hole, rim = precision.prism("cut", [0, 0, 0], -1, 11, 6), blend("fillet", 2, at("through", *CORNER))
        post = at("through", 10 - 2 + math.sqrt(2), 7 - 2 + math.sqrt(2), 5)
        # A bar beside the block, of which one face is in the plane of a chamfer.
        a = 1 / math.sqrt(2)
        bar = precision.prism("join", [35, 7.5, 7.5], -5, 0, 4, 3, ([1, 0, 0], [0, a, -a], [0, a, a]))
        bevel, drilled = blend("chamfer", 2, at("through", 0, 7, 10)), precision.prism("cut", [0, 6, 0], -1, 11, 1)
        both = edit("resize_chamfer", at("through", 9, 6, 9), at("through", 35, 7.5, 7.5), distance=3)
        # A pocket in a boss, whose floor is in that plane too. It opens into a slot across the chamfer.
        opened = [
            precision.prism("join", [0, 2, 0], 9, 15, 8, 3.5),
            precision.prism("cut", [-0.5, 2, 13], 0, 10, 2, 2, ([1, 0, 0], [0, a, -a], [0, a, a])),
            precision.prism("cut", [0.5, 4.75, 0], 8, 20, 1, 6.5),
        ]
        pieces = [at("through", x, 6, 9) for x in (-8, 8)]
        floor = edit("resize_chamfer", *pieces, at("through", -0.5, 2, 13), distance=0.7)
        cases = (
            # No face, no face there, an edge between two, and faces of another kind.
            ([edit("delete_faces")], "adapter"),
            ([edit("delete_faces", at("through", 0, 0, 5))], "adapter"),
            ([edit("move_faces", at("through", 10, 0, 10), by=[0, 0, 1])], "adapter"),
            ([edit("resize_hole", top, radius=2)], "adapter"),
            ([edit("resize_fillet", side, radius=2)], "adapter"),
            ([hole, edit("resize_fillet", at("through", 3, 0, 5), radius=2)], "adapter"),
            ([edit("resize_chamfer", side, distance=2)], "adapter"),
            ([rim, edit("resize_chamfer", post, distance=2)], "adapter"),
            ([bevel, bar, both], "adapter"),
            ([bevel, bar, drilled, both], "adapter"),
            ([bevel, *opened, floor], None),
            ([hole, edit("resize_hole", at("through", 3, 0, 5), radius=0)], "adapter"),
            ([edit("move_faces", top, by=[0, 0, 0])], "adapter"),
            # The four walls beside the top never meet. A round has no room, and then nothing is left.
            ([edit("delete_faces", top)], None),
            ([rim, edit("resize_fillet", post, radius=50)], None),
            ([edit("move_faces", top, by=[0, 0, -10])], None),
            ([edit("move_faces", top, by=[0, 0, -12])], None),
        )

        def check(adapter):
            for steps, by in cases:
                with self.subTest(steps):
                    reply = replay(adapter, 3, BLOCK, *steps)
                    self.assertEqual(reply["status"], "refused", reply)
                    self.assertIn(reply["by"], (by,) if by else ("adapter", "kernel"))

        self.each(check)

    def test_a_face_just_beside_a_chamfer_is_none(self):
        """The floor of a pocket that has almost no depth. A kernel may take the pocket for nothing."""
        a = 1 / math.sqrt(2)

        def at_(away, x, y, z):
            return at("through", x + away, y + away, z)

        def check(adapter):
            for depth, away in ((0.5, 0), (2e-6, 0), (8.5e-7, 0), (1.5e-7, 0), (0.5, 1.25e8), (1.5e-6, 1.25e8)):
                block = precision.prism("new", [away, away, 0], 0, 10, 20, 14)
                bevel, whole = blend("chamfer", 2, at_(away, 0, 7, 10)), at_(away, -8, 6, 9)
                axes = ([1, 0, 0], [0, a, -a], [0, a, a])
                pocket = precision.prism("cut", [away, 6 + away, 9], -depth, 5, 0.5, None, axes)
                floor = at_(away, 0, 6 - depth * a, 9 - depth * a)
                with self.subTest(depth=depth, away=away):
                    reply = replay(adapter, 3, block, bevel, pocket, edit("resize_chamfer", whole, floor, distance=0.7))
                    if depth > (2e-6 if away else 1e-6) or reply["status"] != "ok":
                        self.assertEqual((reply["status"], reply.get("by")), ("refused", "adapter"), reply)
                    else:
                        self.assertAlmostEqual(reply["body"]["volume"], 2800 - 10 * 0.7**2, delta=1e-3 if away else 1e-6)

        self.each(check)

    def test_a_chamfer_in_pieces_is_one_far_away_too(self):
        """The coordinates of a part far from the origin are only known to a few digits after the point."""
        cos, sin = math.cos(0.471), math.sin(0.471)
        far = ([1, 0, 0], [0, cos, -sin], [0, sin, cos])
        slot = precision.prism("cut", [0, 6, 0], -1, 20, 2, 4)
        steps = [BLOCK, blend("chamfer", 2, at("through", 9, 7, 10)), slot]
        steps.append(edit("resize_chamfer", *(at("through", x, 6, 9) for x in (-8, 8)), distance=0.7))

        def there(value, away, key=None):
            """The same step, turned and `away` along every axis."""
            if key in ("origin", "point", "x", "y", "z"):
                shift = away if key in ("origin", "point") else 0
                return [sum(a * b for a, b in zip(row, value)) + shift for row in far]
            if isinstance(value, dict):
                return {k: there(v, away, k) for k, v in value.items()}
            return [there(v, away) for v in value] if isinstance(value, list) else value

        def check(adapter):
            for away, delta in ((0, 1e-8), (1e4, 1e-6), (2e7, 1e-3)):
                with self.subTest(away):
                    reply = replay(adapter, 3, *there(steps, away))
                    self.assertEqual(reply["status"], "ok", reply)
                    self.assertAlmostEqual(reply["body"]["volume"], 2800 - 60 - 0.245 * 18, delta=delta)

        self.each(check)

    def test_a_long_way_hides_no_short_one(self):
        """A face slides far within its surface, and a little out of it. An adapter may refuse more than a kilometre."""
        a, b, c = (1 / math.sqrt(n) for n in (2, 6, 3))
        tilted = precision.prism("new", [0, 0, 0], 0, 10, 20, 14, ([a, 0, -a], [-b, 2 * b, -b], [c, c, c]))
        rod = precision.prism("new", [0, 0, 0], 0, 10, 6)
        top, up, wall = along("extreme", *UP), at("through", 10 * c, 10 * c, 10 * c), at("through", 3, 0, 5)
        raised, round_ = 280 * (10 + 2 * c), 90 * math.pi
        # A hole that goes through stays one, however far it slides along its axis.
        bored = precision.prism("cut", [0, 0, 0], -1, 11, 6)
        cases = (
            (tilted, up, [1e4, 2, -1e4], raised),
            (tilted, up, [7e5, 2, -7e5], raised),
            (rod, wall, [0.5, 0, 9e5], round_),
            ([BLOCK, bored], wall, [0, 2, 15], 2800 - round_),
            ([BLOCK, bored], wall, [10, 0, -9e5], 2800 - round_ / 2),
            (BLOCK, top, [5e11, 0, 0.004], 2801.12),
            (BLOCK, top, [5e12, 0, 0.004], 2801.12),
            (tilted, up, [5e16, 2, -5e16], raised),
            (rod, wall, [0.5, 0, 1e13], round_),
        )

        def check(adapter):
            for part, face, by, volume in cases:
                with self.subTest(by):
                    reply = replay(adapter, 3, *(part if isinstance(part, list) else [part]), edit("move_faces", face, by=by))
                    if math.hypot(*by) <= 1e6 or reply["status"] != "refused":
                        self.assertEqual(reply["status"], "ok", reply)
                        self.assertAlmostEqual(reply["body"]["volume"] / volume, 1, delta=1e-9)

        self.each(check)

    def test_a_hole_comes_out_of_the_same_face(self):
        """A hole that goes through also does at its new place, on whatever way its axis got there."""
        turned = ([0, 1, 0], [-0.6, 0, 0.8], [0.8, 0, 0.6])
        slant, upright = turned[2], [0, 0, 1]
        plate = precision.prism("new", [0, 0, 0], -1, 1, 40, 20)
        lengthwise = ([0, 1, 0], [0, 0, 1], [1, 0, 0])
        rod, inside = (precision.prism(op, [0, 0, 0], -30, 30, d, None, lengthwise) for op, d in (("new", 20), ("cut", 16)))
        bore = lambda x, y, low, axes: precision.prism("cut", [x, y, 0], low, 50, 2, None, axes)
        cases = (
            ([plate], turned, -50, 0, [16, 0]),
            ([plate], turned, -50, 0, [27, 0]),
            ([plate], None, -50, 0, [16, 3]),
            ([rod], turned, -50, 0, [16, 0]),
            ([rod], None, -50, 0, [0, -9]),
            # Only through one side of a pipe.
            ([rod, inside], None, 0, 9, [3, 4]),
        )

        def check(adapter):
            for part, axes, low, high, (x, y) in cases:
                axis = slant if axes else upright
                axes = axes or ([1, 0, 0], [0, 1, 0], upright)
                wanted = replay(adapter, 3, *part, bore(x - 8, y, low, axes))["body"]["volume"]
                wall = at("through", -8, 1, high)
                for far in (0, 4, -30):
                    by = [x + far * axis[0], y, far * axis[2]]
                    with self.subTest(by, parts=len(part)):
                        reply = replay(adapter, 3, *part, bore(-8, 0, low, axes), edit("move_faces", wall, by=by))
                        self.assertEqual(reply["status"], "ok", reply)
                        self.assertAlmostEqual(reply["body"]["volume"] / wanted, 1, delta=1e-8)

        self.each(check)

    def test_a_hole_goes_on_to_another_step(self):
        """A hole that goes through does not vanish where the part is lower. With two places to go to it is refused."""
        box = lambda op, x0, x1, z0, z1: precision.prism(op, [(x0 + x1) / 2, 0, 0], z0, z1, x1 - x0, 20)
        steps = [box("new", -20, -5, -1, 1), box("join", -6, -5, -11, 1), box("join", -6, 20, -11, -8)]
        shelves = [*steps, box("join", -6, -5, -1, 11), box("join", -6, 40, 8, 11)]
        slant = [0.8, 0, 0.6]
        axes = {"upright": ([1, 0, 0], [0, 1, 0], [0, 0, 1]), "slanted": ([0, 1, 0], [-0.6, 0, 0.8], slant)}

        def check(adapter):
            for name, way, area in (("upright", [0, 0, 1], 1), ("slanted", slant, 1 / 0.6)):
                bore = precision.prism("cut", [-12, 0, 0], -50, 50, 2, None, axes[name])
                for far in (0, -16, 9):
                    by = [(20 if name == "upright" else 24) + far * way[0], 0, far * way[2]]
                    move = edit("move_faces", at("through", -12, 1, 0), by=by)
                    with self.subTest(name, by=by):
                        reply = replay(adapter, 3, *steps, bore, move)
                        self.assertEqual(reply["status"], "ok", reply)
                        wanted = 15 * 20 * 2 + 1 * 20 * 7 + 26 * 20 * 3 - 3 * math.pi * area
                        self.assertAlmostEqual(reply["body"]["volume"] / wanted, 1, delta=1e-8)
                        self.assertEqual(replay(adapter, 3, *shelves, bore, move)["status"], "refused")

        self.each(check)

    def test_what_it_does_not_know_is_unsupported(self):
        fillet, huge = blend("fillet", 1, ALL), blend("fillet", 50, ALL)
        loft, helix, odd = dict(type="loft", name="l"), dict(type="helix", name="h"), dict(type="edge-7")
        pattern = row(["b"], ([1, 0, 0], 2))
        cases = (
            (4, [BLOCK], ""),
            (2, [BLOCK, pattern], "linear_pattern"),
            (2, [BLOCK, shell(1)], "shell"),
            (2, [BLOCK, edit("move_faces", ALL, by=[0, 0, 1])], "move_faces"),
            (3, [BLOCK, edit("delete_faces", odd)], "edge-7"),
            (3, [BLOCK, helix], "helix"),
            (3, [BLOCK, upto("join", 0, odd, sketch([0, 0, 0], 2))], "edge-7"),
            (3, [BLOCK, draft(0.1, 0, odd)], "edge-7"),
            (3, [BLOCK, uneven(1, [odd], ALL, other=2)], "edge-7"),
            (3, [BLOCK, uneven(1, [at("through", 0, 0, 10)], odd, other=2)], "edge-7"),
            (3, [BLOCK, dict(pattern, of=odd)], "edge-7"),
            (3, [BLOCK, shell(1, odd)], "edge-7"),
            (3, [BLOCK, shell(8), helix], "helix"),
            (2, [BLOCK, loft], "loft"),
            (1, [BLOCK, fillet], "fillet"),
            (2, [BLOCK, blend("fillet", 1, odd)], "edge-7"),
            # Neither a step that is refused nor a malformed one hides it.
            (2, [BLOCK, huge, loft], "loft"),
            (2, [BLOCK, huge, blend("fillet", 1, odd)], "edge-7"),
            (2, [BLOCK, blend("fillet", 1, at("through", 0, 0, 5), odd)], "edge-7"),
            (2, [BLOCK, dict(type="fillet", name="f", radius=1), loft], "loft"),
            (2, [BLOCK, dict(name="f"), loft], "loft"),
        )

        def check(adapter):
            for version, steps, named in cases:
                with self.subTest(named, version=version):
                    reply = replay(adapter, version, *steps)
                    self.assertEqual(reply["status"], "unsupported", reply)
                    self.assertIn(named, reply["feature"])
                    self.assertTrue(reply["reason"])
            # A later version need not even have a list of features.
            future = dict(format="lupabench.history/4", id="s", operations=[])
            options = dict(mesh=True, deflection=0.1)
            request = dict(op="replay", id="s", options=options, history=future)
            self.assertEqual(probes.call(adapter, request)["status"], "unsupported")
            self.assertEqual(probes.call(adapter, dict(op="fold"))["status"], "unsupported")
            # What is malformed is no newer feature. It gets an answer too, not a crash.
            for broken in (dict(name="f"), dict(fillet, edges=[{}])):
                with self.subTest(broken):
                    status = replay(adapter, 2, BLOCK, broken)["status"]
                    self.assertIn(status, ("refused", "error"))

        self.each(check)

    def test_requests(self):
        hello = dict(protocol="lupabench/1", op="hello")
        cases = (
            (json.dumps(hello), "hello"),
            # Readers ignore a field that they do not know, or that says nothing here.
            (json.dumps(dict(hello, colour="red", history=dict(format="future"))), "hello"),
            (json.dumps(dict(hello, protocol="lupabench/99")), "error"),
            (json.dumps(dict(op="hello")), "error"),
            ("[]", "error"),
            ("{", "error"),
        )

        def check(adapter):
            for text, status in cases:
                with self.subTest(text):
                    done = subprocess.run([adapter], input=text, capture_output=True, text=True)
                    reply = json.loads(done.stdout)
                    self.assertEqual((done.returncode, reply["status"]), (0, status), reply)
                    self.assertEqual(reply["protocol"], "lupabench/1")
                    self.assertTrue(reply["kernel" if status == "hello" else "reason"])

        self.each(check)

    def test_a_job(self):
        higher = dict(edit("move_faces", along("extreme", *UP), by=[0, 0, 3]), name="up")
        hole = named("hole", precision.prism("cut", [6, 0, 0], -1, 20, 2))
        whole = (VOLUME, 6, 12, 8)
        raised = (1.3 * VOLUME, 6, 12, 8)

        def check(adapter):
            with Session(adapter) as job, tempfile.TemporaryDirectory(dir=CLI.parent) as work:
                self.assertLessEqual({"open", "edit", "measure", "export", "cancel"}, set(job.ask("hello")["jobs"]))
                # There is no part to work on yet.
                file = f"{work}/part.step"
                for reply in (job.edit(higher), job.ask("measure", options=dict(mesh=True, deflection=1)), job.ask("export", file=file)):
                    self.assertEqual((reply["status"], reply["by"]), ("refused", "adapter"))
                self.assertEqual(job.open(BLOCK)["status"], "done")
                self.assertEqual(job.look(), whole)
                # All of an edit or nothing of it. The first step of these can be done.
                for wrong, status in (
                    (blend("fillet", 50, ALL), "refused"),
                    (dict(edit("resize_hole", at("through", 0, 0, 10)), radius=1), "refused"),
                    # What an earlier edit made is a part of the body, and has no name any more.
                    (row(["block"], ([30, 0, 0], 2)), "refused"),
                    (dict(type="helix", name="h"), "unsupported"),
                ):
                    with self.subTest(wrong["type"]):
                        self.assertEqual(job.edit(higher, wrong)["status"], status)
                        self.assertEqual(job.look(), whole)
                self.assertEqual(job.edit(higher)["status"], "done")
                self.assertEqual(job.look(), raised)
                self.assertEqual(job.ask("export", file=file)["status"], "done")
                # Another part, and then the file. One that cannot be read changes nothing.
                self.assertEqual(job.open(BLOCK, hole)["status"], "done")
                self.assertEqual(job.look()[1], 7)
                self.assertEqual(job.ask("open", id="s", files=[f"{work}/nothing.step"])["status"], "refused")
                self.assertEqual(job.look()[1], 7)
                self.assertEqual(job.ask("open", id="s", files=[file])["status"], "done")
                self.assertEqual(job.look(), raised)
                # Names count within an edit. A request without a part of its own leaves that of the job alone.
                self.assertEqual(job.edit(hole, row(["hole"], ([-4, 0, 0], 4)))["status"], "done")
                volume, faces, *_ = job.look()
                self.assertAlmostEqual(volume, 1.3 * VOLUME - 4 * math.pi * 13, 3)
                options = dict(mesh=False, deflection=1)
                self.assertEqual(job.ask("replay", id="s", options=options, history=part(BLOCK))["status"], "ok")
                self.assertEqual(job.look()[:2], (volume, faces))
                self.assertEqual(faces, 10)
                job.process.stdin.close()
                self.assertEqual(job.process.wait(10), 0)

        self.each(check)

    def test_a_cancelled_edit_leaves_the_part_alone(self):
        speck = named("speck", precision.prism("cut", [-9, -6, 0], -1, 1, 0.1))
        slow = speck, row(["speck"], ([0.45, 0, 0], 40), ([0, 0.3, 0], 40))

        def check(adapter):
            with Session(adapter) as job:
                job.open(BLOCK)
                before = job.look()
                # At once, and in the middle of its work.
                for wait in (0, 0.1, 0.3):
                    with self.subTest(wait=wait):
                        job.send("edit", history=part(*slow))
                        time.sleep(wait)
                        asked = time.monotonic()
                        job.send("cancel")
                        self.assertEqual(job.answer()["status"], "cancelled")
                        self.assertLess(time.monotonic() - asked, 1)
                        self.assertEqual(job.look(), before)
                # A cancel that comes after the answer has no answer of its own, and stops nothing later.
                self.assertEqual(job.edit(speck)["status"], "done")
                job.send("cancel")
                self.assertEqual(job.look()[1], 8)

        self.each(check)

    def test_a_hole_in_a_file_of_another_kernel(self):
        """A kernel wrote it: the block with a hole through it, of a radius of 2 mm."""
        file = str(ROOT / "fixtures/files/block-with-hole.step")

        def check(adapter):
            for radius in 3, 1.5:
                with self.subTest(radius=radius), Session(adapter) as job:
                    self.assertEqual(job.ask("open", id="s", files=[file])["status"], "done")
                    self.assertAlmostEqual(job.look()[0], VOLUME - 40 * math.pi, 3)
                    self.assertEqual(job.edit(edit("resize_hole", at("through", 2, 0, 5), radius=radius))["status"], "done")
                    self.assertAlmostEqual(job.look()[0], VOLUME - 10 * math.pi * radius**2, 3)

        self.each(check)

    def test_an_edit_of_a_part_from_a_file(self):
        """A boss on a plate, with a bore and a keyway through both, gets higher, also in the body from the kernel's own file.
        When a later step is refused, the body has to stay as it was."""
        steps = [
            precision.prism("new", [0, 0, 0], 0, 8, 60, 60),
            named("boss", precision.prism("join", [0, 0, 0], 0, 20, 32)),
            named("bore", precision.prism("cut", [0, 0, 0], -1, 30, 16)),
            named("key", precision.prism("cut", [0, 5, 0], -1, 30, 5, 10.6)),
        ]
        higher = edit("move_faces", at("through", 13, 0, 20), by=[0, 0, 6])

        def check(adapter):
            with Session(adapter) as job, tempfile.TemporaryDirectory(dir=CLI.parent) as work:
                file = f"{work}/part.step"
                if job.ask("hello")["version"].startswith("7."):
                    self.skipTest("only releases under test are asked for this, and not the one of the reader")
                self.assertEqual(job.open(*steps)["status"], "done")
                self.assertEqual(job.edit(higher)["status"], "done")
                raised = job.look()[0]
                self.assertEqual(job.open(*steps)["status"], "done")
                self.assertEqual(job.ask("export", file=file)["status"], "done")
                self.assertEqual(job.ask("open", id="s", files=[file])["status"], "done")
                before = job.look()
                self.assertEqual(job.edit(higher, blend("fillet", 50, ALL))["status"], "refused")
                self.assertEqual(job.look(), before)
                self.assertEqual(job.edit(higher)["status"], "done")
                self.assertAlmostEqual(job.look()[0], raised, 3)
                self.assertTrue(job.ask("measure", options=dict(mesh=False, deflection=1))["body"]["valid"])

        self.each(check)

    def test_who_refused(self):
        gone = [BLOCK, dict(BLOCK, operation="cut")]

        def check(adapter):
            for version in (1, 2):
                # Nothing is left, and what comes later does not bring it back.
                for steps in (gone, [*gone, BLOCK], [*gone, dict(BLOCK, operation="join")]):
                    with self.subTest(version=version, steps=len(steps)):
                        reply = replay(adapter, version, *steps)
                        said = (reply["status"], reply.get("by"))
                        self.assertEqual(said, ("refused", "kernel"), reply)
            for size, selector, by in (
                (50, ALL, "kernel"),
                # The middle of a face, two edges as near as each other, and a near tie.
                (1, at("through", 0, 7, 5), "adapter"),
                (1, at("nearest", 0, 7, 5), "adapter"),
                (1, at("nearest", 0.00001, 7, 5), "adapter"),
            ):
                with self.subTest(selector, size=size):
                    reply = replay(adapter, 2, BLOCK, blend("fillet", size, selector))
                    self.assertEqual((reply["status"], reply.get("by")), ("refused", by), reply)
            for step, by in (
                # Two walls that leave no hollow, an edge between two faces, and a point beside all.
                (shell(5), "kernel"),
                (shell(1, at("through", 10, 0, 10)), "adapter"),
                (shell(1, at("through", 0, 0, 5)), "adapter"),
                (row(["nothing"], ([1, 0, 0], 2)), "adapter"),
            ):
                with self.subTest(step):
                    reply = replay(adapter, 3, BLOCK, step)
                    self.assertEqual((reply["status"], reply.get("by")), ("refused", by), reply)

        self.each(check)


if __name__ == "__main__":
    unittest.main()
