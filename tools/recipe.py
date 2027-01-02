"""Is a point inside the part? Answered from the recipe, with no kernel.

    python3 -B tools/recipe.py fixtures/designs/*.json           # is the compiled history the same part?
    python3 -B tools/recipe.py DESIGN --edit taller --history H  # the same for a history that is there already
    python3 -B tools/recipe.py DESIGN --edit taller --direct     # only the direct form of this edit
    python3 -B tools/recipe.py DESIGN --point 0 0 5              # is this point inside?
    python3 -B tools/recipe.py DESIGN --landmarks                # points that any right part must have, as JSON
    python3 -B tools/recipe.py --cases cache/precision           # the witnesses of generated cases

`tools/steps.py` reads the design and shares no code with the compiler `tools/design.py`, so a step that the compiler
drops or misreads shows. See docs/recipe-checker.md."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor
import copy
import heapq
import itertools
import json
import math
from pathlib import Path
import random
import subprocess
import sys

from intelligence import holdout
import blends
import drafts
import landmarks
import profiles
import shells
import solid
import steps

# Ways to look from a point, none of them along or across anything usual.
SEED = random.Random(1)
WAYS = [solid.unit(tuple(SEED.gauss(0, 1) for _ in range(3))) for _ in range(40)]
# How far the points are from a face, as shares of the size of its piece.
STEPS = (0.1, 0.03, 0.01, 1e-3, 1e-4, 1e-6, 1e-8)
# How far they are from the surface around a place where a piece shows, as shares of the size of the part.
CLOSE = (1e-12, 1e-10, 1e-8, 1e-5)
# From such a place it looks for the surface in so many directions.
RAYS = 16
# Points all over the part: this many each way.
GRID = 10
# The volume is worked out with this many cells or more along the surface.
CELLS = 10_000
# A range of the volume misses it by chance once in this many times, at most.
MISSES = 10_000
# Of a part with more pieces than this it looks at so many: first at those that the other part does not have.
SOME = 100
# A search for what a step changes gives up after this many cells. Then it looks in this many parts of the space each way,
# and gives up there after fewer.
SEARCH, PARTS, GLANCE = 2500, 4, 400


def applied(what, made, p, far):
    """How far a point is inside after an action, if it was so far inside before."""
    if what in ("new", "join"):
        return max(far, solid.furthest(made, p))
    if what == "cut":
        return min(far, -solid.furthest(made, p))
    if what == "intersect":
        return min(far, solid.furthest(made, p))
    return made.apply(p, far)


class Copies:
    """The copies that a pattern or a mirror makes, one after the other: extrusions, revolutions and blends."""

    def __init__(self, items=()):
        self.items, self.tree = list(items), None

    def __bool__(self):
        return bool(self.items)

    def add(self, what, made):
        self.items.append((what, made))
        self.tree = None

    @property
    def zones(self):
        return [zone for _, made in self.items for zone in getattr(made, "zones", ())]

    def pieces(self):
        return [piece for _, made in self.items for piece in (made if isinstance(made, list) else made.pieces())]

    def built(self):
        return [piece for what, made in self.items if what in ("new", "join") for piece in made]

    def near(self, boxes):
        return Copies((what, made) for what, made in self.items if meets(reach(made), boxes))

    def lacking(self, piece):
        items = ((what, [x for x in made if x is not piece] if isinstance(made, list) else made.lacking(piece))
                 for what, made in self.items)
        return Copies((what, made) for what, made in items if made and (isinstance(made, list) or made.pieces() or made.zones))

    def apply(self, p, far):
        """The same as one by one, but what is further than the surface changes nothing."""
        if self.tree is None and self.items:
            self.tree = solid.Tree([reach(made) for _, made in self.items])
        r = abs(far)
        while self.items:
            near, out = self.tree.near(p, r), far
            for k in near:
                what, made = self.items[k]
                if abs(out) > r and getattr(made, "zones", ()):
                    # Then what a blend does not decide would count from too deep.
                    break
                out = applied(what, made, p, out)
            else:
                if abs(out) <= r or len(near) == len(self.items):
                    return out
            r = max(2 * r, abs(out))
        return far


def reach(made):
    """A box around everything that these pieces or this blend may change."""
    return solid.around(*(piece.box for piece in made)) if isinstance(made, list) else made.box


def meets(limits, boxes):
    """Does a box reach into one of some others? None stands for all of space."""
    return boxes is None or any(solid.meet(limits, box) for box in boxes)


def same(a, b):
    """Is it certain that two bodies, or what two steps make, are the same? Then so is what a later step makes of them."""
    if a is b:
        return True
    if type(a) is not type(b):
        return False
    if isinstance(a, Body):
        return a.size == b.size and len(a.actions) == len(b.actions) and all(map(same_action, a.actions, b.actions))
    if isinstance(a, list):
        return len(a) == len(b) and len(a.zones) == len(b.zones) and all(map(same, a, b)) and all(map(same, a.zones, b.zones))
    if isinstance(a, Copies):
        return len(a.items) == len(b.items) and all(map(same_action, a.items, b.items))
    if isinstance(a, solid.Whole):
        return same(a.body, b.body)
    if isinstance(a, solid.Moved):
        return a.motion.rows == b.motion.rows and a.motion.shift == b.motion.shift and same(a.base, b.base)
    if isinstance(a, blends.Elsewhere):
        return a.motion.rows == b.motion.rows and a.motion.shift == b.motion.shift and same(a.zone, b.zone)
    return False


def same_action(a, b):
    return a[0] == b[0] and same(a[1], b[1])


def written(step):
    """The same for two steps that are, in whatever order their fields are."""
    return repr(sorted(step.items()))


class Undecided(Exception):
    """The checker does not work out what these steps make."""


class Body:
    """A part after some steps. One that is `like` another one takes over what that worked out, where nothing else is there."""

    def __init__(self, recipe, like=None):
        self.actions, self.size, self.known = [], 0.0, like.known if like else {}
        # The boxes in which it is complete, if that is not everywhere.
        self.within = None
        # The steps, and for each the extrusions, revolutions and blends that it carries out: the number of the step that
        # has it, and how it is moved.
        self.recipe, self.made = [], []
        # What each step made before a later one tilted its walls. That is what a pattern repeats.
        self.plain = []
        for step in recipe:
            self.add(step)

    def add(self, step):
        self.recipe.append(step)
        self.made.append([(len(self.made), None)])
        if step["type"] == "extrude_to_face":
            made = self.kept(step, self.up_to)
            self.grow(q for piece in made for q in (piece.origin, *piece.span))
            self.actions.append((step["operation"], made))
            self.plain.append(made)
            return
        if step["type"] == "draft":
            made = self.kept(step, lambda step: drafts.Draft(self.now(), step))
            self.actions = [*made.actions, ("draft", made)]
            self.grow(q for piece in self.pieces() for q in solid.span(piece))
            self.plain.append(made)
            return
        if step["type"] in steps.SOLIDS:
            made = self.known.get(key := written(step)) or self.known.setdefault(key, solid.pieces(step))
            self.grow(q for piece in made for q in (piece.origin, *piece.box))
            self.actions.append((step["operation"], made))
        elif step["type"] == "shell":
            self.actions.append(("shell", self.kept(step, lambda step: shells.Shell(self.now(), step))))
        elif step["type"] in steps.DIRECT:
            raise Undecided(f"step {step['id']} is an edit by faces, and the checker does not work out what that makes")
        elif "of" in step:
            self.copy(step)
        else:
            self.actions.append((step["type"], self.kept(step, self.blend, near=True)))
        self.plain.append(self.actions[-1][1])

    def kept(self, step, work, near=False):
        """What a step makes, from an earlier time if it saw the same then. With `near`, `work` also says which boxes it looked at."""
        # The first time and the last one, so that the parts after each edit share with that before them and with their own.
        times = self.known.setdefault(written(step), [])
        for boxes, seen, made in times:
            if same(self.near(boxes), seen):
                return made
        made, boxes = work(step) if near else (work(step), None)
        times[1:] = [(boxes, self.near(boxes), made)]
        return made

    def blend(self, step):
        return blends.nearby(self, step)

    def up_to(self, step, motion=None):
        """The pieces of an extrusion that ends at a face of the part as it is. A copy looks for the face at its own place, and is then
        worked out where the original is."""
        selector, body = step["face"], self.now()
        if motion:
            selector = dict(type="through", point=motion.point(selector["point"]))
        if selector["type"] == "through":
            near = self.near([solid.grown((selector["point"],) * 2, 0.01 * self.size)])
            body = near if near.pieces() else body
        sure, maybe = shells.Skin(body).named([selector]) if not body.lost() else ([], [])
        if len(sure) > 1:
            raise blends.Impossible("the extrusion ends at one face, and several are named")
        if len(maybe) != 1 or not sure or sure[0].sheet.surface.kind == "ruled":
            made = solid.Pieces(profiles.Untold(s, step["from"], self.size + abs(step["from"])) for s in step["sketches"])
        else:
            surface = sure[0].sheet.surface
            surface = surface.moved(motion.inverse()) if motion else surface
            made = solid.Pieces(profiles.ToFace(s, step["from"], surface, self.size) for s in step["sketches"])
        made.zones = [zone for piece in made for zone in piece.zones]
        return made

    def lost(self):
        """Is there one place that is not decided and holds the whole part? Then no later step has to look for faces or edges."""
        corners = list(itertools.product(*zip(*self.span))) if self.pieces() else []
        return any(isinstance(zone, blends.Ball) and all(zone.gap(q) < 0 for q in corners) for zone in self.zones())

    def grow(self, points):
        self.size = max(self.size, *(abs(c) for q in points for c in q))

    def now(self):
        """The part as it is, which stays like this."""
        out = copy.copy(self)
        out.actions, out.recipe, out.made, out.plain = list(self.actions), list(self.recipe), list(self.made), list(self.plain)
        return out

    def copy(self, step):
        """A pattern or a mirror."""
        motions = solid.motions(step)
        if step["of"] == "body":
            whole, zones = solid.Whole(self.now()), self.zones()
            made = solid.Pieces(solid.Moved(whole, motion) for motion in motions)
            made.zones = [blends.Elsewhere(zone, motion) for motion in motions for zone in zones]
            self.grow(q for piece in made for q in (piece.motion.t, *solid.span(piece)))
            self.actions.append(("join", made))
            self.made[-1] = []
            return
        self.made[-1] = todo = [
            (k, motion if first is None else first.then(motion))
            for motion in motions for name in step["of"] for k, first in self.made[name]
        ]
        copies = Copies()
        self.actions.append(("copies", copies))
        for k, motion in todo:
            origin = self.recipe[k]
            if "edges" in origin:
                moved = origin | {name: [one | dict(point=motion.point(one["point"])) for one in origin[name]]
                                  for name in ("edges", "faces") if name in origin}
                copies.add(origin["type"], self.kept(moved, self.blend, near=True))
                continue
            first = self.up_to(origin, motion) if origin["type"] == "extrude_to_face" else self.plain[k]
            made = solid.Pieces(solid.Moved(piece, motion) for piece in first)
            made.zones = [blends.Elsewhere(zone, motion) for zone in first.zones]
            self.grow(q for piece in made for q in (motion.t, *solid.span(piece)))
            copies.add(origin["operation"], made)
        if len(kinds := {"join" if what == "new" else what for what, _ in copies.items}) == 1 and kinds <= {"join", "cut"}:
            # Then their order does not count.
            made = solid.Pieces(piece for _, made in copies.items for piece in made)
            made.zones = copies.zones
            self.actions[-1] = (*kinds, made)

    def zones(self):
        """Where a blend or a shell is not decided."""
        return [zone for _, made in self.actions for zone in getattr(made, "zones", ())]

    @property
    def sure(self):
        """Closer than this to a surface it cannot tell the side, in mm. Rounding stays well below it."""
        return 1e-14 * self.size

    def pieces(self, k=None):
        """What each step adds or takes away, or only step k."""
        made = [made for _, made in (self.actions if k is None else self.actions[k : k + 1])]
        return [piece for one in made for piece in (one if isinstance(one, list) else one.pieces())]

    def built(self):
        """Those that add material, without what a fillet fills."""
        return [piece for what, made in self.actions if what in ("new", "join", "copies")
                for piece in (made.built() if what == "copies" else made)]

    def near(self, boxes):
        """Only the pieces that reach into one of some boxes. It stays like this, whatever comes later."""
        out = copy.copy(self)
        out.actions, out.within = [], boxes
        for what, made in self.actions:
            if what == "copies":
                made = made.near(boxes)
            elif isinstance(made, list):
                made, zones = solid.Pieces(piece for piece in made if meets(piece.box, boxes)), made.zones
                made.zones = [zone for zone in zones if meets(zone.box, boxes)]
            elif not meets(made.box, boxes):
                continue
            if made or getattr(made, "zones", None) or what in ("new", "intersect"):
                out.actions.append((what, made))
        return out

    def value(self, p):
        """How far a point is inside, or outside if below zero, at least."""
        far = -math.inf
        for what, made in self.actions:
            far = applied(what, made, p, far)
        return far

    def box(self):
        return solid.around(*(piece.box for piece in self.built()))

    @property
    def span(self):
        """The same, but of a step without a known end only as much as counts for the size of the part."""
        return solid.around(*map(solid.span, self.built()))

    def lacking(self, piece):
        """The same without one piece, to see where it shows. The blends stay as they are."""
        out = copy.copy(self)
        out.actions = []
        if isinstance(piece, drafts.Draft):
            # The walls from before it, and what came later.
            k = next(k for k, (_, made) in enumerate(self.actions) if made is piece)
            out.actions = [*piece.before, *self.actions[k + 1 :]]
            return out
        for what, made in self.actions:
            made = solid.Pieces(x for x in made if x is not piece) if isinstance(made, list) else made.lacking(piece)
            if made:
                out.actions.append((what, made))
        return out

    def side(self, p):
        """Is the point inside? None if it is too close to a surface to tell, or cannot be decided."""
        if max(map(abs, p)) > profiles.BEYOND:
            # Only a step without a known end can go on until there.
            return False if self.span == self.box() else None
        far = self.value(p)
        return far > 0 if abs(far) > self.sure else None

    def inside(self, p):
        """The same, but a place where two pieces touch counts as closed. So does a gap or a wall that is thinner than 40
        times `sure`. It is for points that were chosen without looking where the pieces are."""
        side = self.side(p)
        if side is not None or max(map(abs, p)) > profiles.BEYOND:
            return side
        if any(zone.gap(p) <= 0 for zone in self.zones()):
            return None
        # Two pieces may touch here, with the inside all around.
        seen = {self.side(solid.at(p, (32 * self.sure, way))) for way in WAYS} - {None}
        return seen.pop() if len(seen) == 1 else None


# Space in cells of one shape.


def halved(low, sides):
    """The two halves of a cell, across its longest side."""
    k = max(range(3), key=lambda i: sides[i])
    half = tuple(s / 2 if i == k else s for i, s in enumerate(sides))
    return half, (low, tuple(a + s if i == k else a for i, (a, s) in enumerate(zip(low, half))))


def middle(low, sides):
    return tuple(a + s / 2 for a, s in zip(low, sides))


def volume(body):
    """Two numbers with the volume between them, except for once in `MISSES` times.

    A cell further from the surface than its corners are from its middle is all inside or all outside. The others are
    halved until there are enough of them, and one random point in each says how many are inside. By Hoeffding's
    inequality this is off by more than `chance` only once in `MISSES` times. If a step has no known end, neither has the volume."""
    draw = random.Random(1)
    low, high = body.span
    sides, cells, sure = tuple(b - a for a, b in zip(low, high)), [low], 0.0
    while cells and len(cells) < CELLS:
        split = [halved(cell, sides) for cell in cells]
        sides, cells = split[0][0], [cell for _, two in split for cell in two]
        reach, found = math.hypot(*sides) / 2, [(cell, body.value(middle(cell, sides))) for cell in cells]
        sure += math.prod(sides) * sum(far > reach for _, far in found)
        cells = [cell for cell, far in found if abs(far) <= reach]
    seen = Counter(body.side(tuple(a + draw.random() * s for a, s in zip(cell, sides))) for cell in cells)
    chance = math.sqrt(len(cells) * math.log(2 * MISSES) / 2)
    least, most = max(0, seen[True] - chance), min(len(cells), seen[True] + seen[None] + chance)
    return sure + math.prod(sides) * least, sure + math.prod(sides) * most if body.span == body.box() else math.inf


def difference(one, other, limits, within, most=SEARCH):
    """A point that is inside only one of two bodies, from a search in this box. False if there is none, and None if the
    search gave up. `within` says how deep a point is where they may differ.

    It goes on where such a point can be deepest."""

    def far(p):
        a, b = one.value(p), other.value(p)
        return min(max(min(a, -b), min(-a, b)), within(p))

    zones = one.zones() + other.zones()
    low, high = limits
    # Equal ones in turn.
    count = itertools.count()
    heap, unclear = [(0.0, next(count), low, tuple(b - a for a, b in zip(low, high)))], False
    for _ in range(most):
        if not heap:
            return None if unclear else False
        _, _, cell, sides = heapq.heappop(heap)
        sides, two = halved(cell, sides)
        reach = math.hypot(*sides) / 2
        for cell in two:
            p = middle(cell, sides)
            depth = far(p)
            if depth > max(one.sure, other.sure):
                return p
            if depth == 0 and any(zone.gap(p) <= -reach for zone in zones):
                # Nothing shows in a cell where nothing is decided.
                unclear = True
            elif depth > -reach:
                heapq.heappush(heap, (-depth, next(count), cell, sides))
    return None


def thorough(one, other, limits, within):
    """The same, but it does not stay in one place, such as a face that both have, when this leads nowhere."""
    found = difference(one, other, limits, within)
    if found is None:
        low, high = limits
        sides = [(b - a) / PARTS for a, b in zip(low, high)]
        for cell in itertools.product(range(PARTS), repeat=3):
            start = tuple(a + k * s for a, k, s in zip(low, cell, sides))
            if point := difference(one, other, (start, solid.at(start, (1, sides))), within, GLANCE):
                return point
    return found


# Does every step change the part?


def close(piece, draw):
    """Points on both sides of every face of a piece."""
    size = math.dist(*solid.span(piece))
    return list(solid.beside(piece, draw, [draw.uniform(0.5, 1) * share * size for share in STEPS]))


def where(body, made, what):
    """Where a body can be another one for some pieces: a box, and how deep a point is in there. A step without a known end can go on
    outside of that box, and then it is not all."""
    if what == "intersect":
        return body.span, lambda p: -solid.furthest(made, p)
    made = solid.Pieces(made)
    return solid.around(*map(solid.span, made)), lambda p: solid.furthest(made, p)


def everywhere(body, made, what):
    """Is all of that inside of the box?"""
    return body.span == body.box() if what == "intersect" else all(solid.span(piece) == piece.box for piece in made)


def matters(recipe, k, body, before):
    """Is the part another one without step k? None if no point shows it, and it may still be. `before` is the part before that step."""
    if k == 0 or any(k in step.get("of", ()) for step in recipe if step.get("of") != "body"):
        return True
    rest = [step | dict(of=tuple(i - (i > k) for i in step["of"])) if step.get("of", "body") != "body" else step
            for step in recipe[k + 1 :]]
    try:
        without = before.now()
        for step in rest:
            without.add(step)
    except blends.Impossible:
        # A later step needs it.
        return True
    made, draw = body.pieces(k), random.Random(1)
    if any(apart(body.side(p), without.side(p)) for piece in made for p in close(piece, draw)):
        return True
    what = body.actions[k][0]
    found = thorough(body, without, *where(body, made, what)) if made else None
    if found:
        return True
    if not everywhere(body, made, what):
        return None
    # A blend between this step and a later one that hides it could still be another.
    return None if found is None or any("edges" in step for step in recipe[k:]) else False


# Is the history the part of the recipe? If it has the same steps with the same numbers, it is, whatever they make. If
# not, points show where the two differ.


def alike(a, b):
    """Are two steps the same? Both have numbers that were worked out exactly and rounded once, so they are equal.

    Everything has to be, but for the name of the step and the part with which an outline starts."""

    def started(loop):
        """From its least part on."""
        k = loop.index(min(loop))
        return loop[k:] + loop[:k]

    def plain(step):
        sketches = [
            sketch | dict(outer=started(sketch["outer"]), holes=[started(hole) for hole in sketch["holes"]])
            for sketch in step.get("sketches", [])
        ]
        return step | dict(id=None, sketches=sketches)

    return plain(a) == plain(b)


def beside(body, piece, draw):
    """Points close to every face of a piece, and to the surface around a place where the piece shows."""
    points, lacking = close(piece, draw), body.lacking(piece)
    start = next((p for p in points if apart(body.side(p), lacking.side(p))), None)
    if start is None:
        [k] = [k for k in range(len(body.actions)) if piece in body.pieces(k)]
        start = difference(body, lacking, *where(body, [piece], body.actions[k][0]), GLANCE)
    if start:
        points.append(start)
        for way in WAYS[:RAYS]:
            gone = reached(body, start, way)
            if gone is not None:
                points += [solid.at(start, (gone + k * share * body.size, way)) for share in CLOSE for k in (1, -1)]
    return points


def reached(body, p, way):
    """How far it is from a point to the surface in this direction. None if there is none."""
    gone, first = 0.0, body.value(p) > 0
    for _ in range(100):
        far = body.value(solid.at(p, (gone, way)))
        if abs(far) <= body.sure or (far > 0) is not first:
            return gone
        gone += abs(far)
        if gone > 4 * body.size:
            return None
    return gone


def scattered(body, draw):
    """One point in each cell of a grid around the part."""
    low, high = body.span
    sides = [(b - a) / GRID for a, b in zip(low, high)]
    for cell in itertools.product(range(GRID), repeat=3):
        yield tuple(a + (k + draw.random()) * s for a, k, s in zip(low, cell, sides))


def apart(a, b):
    """Is a point inside one part and outside the other? Not if one of the two is not decided."""
    return {a, b} == {True, False}


def parting(recipe, history):
    """The number of the first step that is not the same in both, or None."""
    pairs = itertools.zip_longest(recipe, history)
    return next((k for k, (a, b) in enumerate(pairs) if a is None or b is None or not alike(a, b)), None)


def compare(recipe, history, like=None):
    """Both are lists of steps, as `tools/steps.py` gives them.

    `other` is the number of the first step that is not the same, `wrong` has points where the parts differ, `idle` the
    steps that change nothing, `hidden` those for which that is not clear, and `open` those whose shape is not decided
    everywhere. With edits by faces there is only `other`, and `faces` says so. `like` is a body of a design with some of the same steps."""
    other = parting(recipe, history)
    if any(step["type"] in steps.DIRECT for step in recipe + history):
        return dict(other=other, wrong=[], idle=[], hidden=[], open=[], faces=True)
    try:
        ours = Body(recipe, like)
    except blends.Impossible as error:
        return dict(problem=f"the recipe asks for the impossible: {error}")
    out = dict(other=other, wrong=[], idle=[], hidden=[])
    out["open"] = [step["id"] for step, (_, made) in zip(recipe, ours.actions) if getattr(made, "zones", None)]
    if other is not None:
        try:
            out["wrong"] = differing(ours, Body(history), recipe, history, other)
        except blends.Impossible as error:
            return dict(problem=f"the history asks for the impossible, and the recipe does not: {error}")
    if not out["wrong"]:
        before = Body([], ours)
        for k, step in enumerate(recipe):
            if not (seen := matters(recipe, k, ours, before)):
                out["idle" if seen is False else "hidden"].append(step["id"])
            before.add(step)
    return out


def telling(body, other):
    """The pieces of a body to look at when it is compared with another one: all, if they are few."""
    pieces = body.pieces()
    if len(pieces) <= SOME:
        return pieces

    def place(piece):
        return tuple(round(c / (1e-9 * body.size)) for corner in piece.box for c in corner)

    known = {place(piece) for piece in other.pieces()}
    new, old = [x for x in pieces if place(x) not in known], [x for x in pieces if place(x) in known]
    return [x for some in (new, old) for x in some[:: len(some) // (SOME // 2) + 1]]


def differing(ours, theirs, recipe, history, k):
    """Points that are inside only one of two parts, and whether they are inside the first. One place with some is enough."""
    draw = random.Random(1)
    some = [(ours, telling(ours, theirs)), (theirs, telling(theirs, ours))]
    places = itertools.chain((beside(body, piece, draw) for body, pieces in some for piece in pieces), [scattered(ours, draw)])
    wrong = next(filter(None, ([p for p in points if apart(ours.side(p), theirs.side(p))] for points in places)), [])
    if not wrong and k < min(len(recipe), len(history)):
        # Where these two steps differ.
        mine, its = solid.Pieces(ours.pieces(k)), solid.Pieces(theirs.pieces(k))

        def within(p):
            a, b = solid.furthest(mine, p), solid.furthest(its, p)
            return max(min(a, -b), min(-a, b))

        if mine or its:
            found = thorough(ours, theirs, solid.around(*map(solid.span, mine + its)), within)
            wrong = [found] if found else []
    return [(p, ours.side(p)) for p in wrong]


# Asking.


def told(found, names):
    """What came out, in words, and the exit status for it."""
    if "problem" in found:
        return found["problem"], 1
    lines, status = ["the same steps, and what edits by faces make is not worked out" if "faces" in found else "the same part"], 0
    if found["other"] is not None:
        k = found["other"]
        step = f"step {names[k]} is not the same in the history" if k < len(names) else "the history has more steps"
        lines, status = [f"NOT THE SAME STEPS: {step}, but no point shows that the part is another one"], 2
        if found["wrong"]:
            p, inside = found["wrong"][0]
            spot = "({})".format(", ".join(f"{c:.10g}" for c in p))
            lines, status = [f"ANOTHER PART: {step}. {spot} is {'inside' if inside else 'outside'} only by the design"], 1
    if found["hidden"]:
        lines += [f"no point shows that step {name} changes anything" for name in found["hidden"]]
        status = status or 2
    if found["idle"]:
        lines += [f"STEP {name} CHANGES NOTHING" for name in found["idle"]]
        status = 1
    lines += [f"the shape that step {name} makes is not decided everywhere" for name in found["open"]]
    return ". ".join(lines), status


def marked(recipe, history=None):
    """The landmarks of a recipe, and the exit status for them. With a history, `wrong` has those that its part gets wrong."""
    try:
        found = landmarks.landmarks(Body(recipe))
        if history:
            found["wrong"] = landmarks.wrong(found["witnesses"], Body(history))
    except Undecided as error:
        return dict(witnesses=[], clearance=None, steps={}, problem=str(error)), 2
    if found.get("wrong"):
        return found, 1
    return found, 2 if any(step["undecided"] or not step["shown"] for step in found["steps"].values()) else 0


def compiled(path, edits, direct=False):
    """The history, made by the compiler in a process of its own."""
    command = [sys.executable, "-B", Path(__file__).with_name("design.py"), path]
    command += [word for edit in edits for word in ("--edit", edit)] + ["--direct"] * direct
    done = subprocess.run(command, capture_output=True, text=True)
    if done.returncode:
        raise ValueError(f"the compiler does not take it: {done.stderr.strip()}")
    return json.loads(done.stdout)


def witnesses(path):
    """How many witnesses of a case are right, wrong and not decided."""
    doc, found = json.loads(path.read_bytes()), Counter()
    # A request that must be refused comes with one close to it that can be done, and may have a part before both.
    start, doc = doc.get("start"), doc.get("possible", doc)
    parts = [(doc.get("rebuilt", doc["history"]), doc["expected"])] if "expected" in doc else []
    if start:
        parts.append((dict(doc["history"], features=doc["history"]["features"][: start["features"]]), start["expected"]))
    for history, expected in parts:
        # An edited part comes with the steps that make the finished part at once.
        try:
            body = Body(steps.history(history))
        except Undecided:
            found["not decided"] += len(expected["witnesses"]) or 1
            continue
        for p, want in expected["witnesses"]:
            got = body.inside(tuple(p))
            found["not decided" if got is None else "right" if got is want else "wrong"] += 1
    return found


def cases(folder, every, jobs):
    root = folder / "cases"
    found = [p for p in sorted(root.rglob("*.json")) if not holdout(p.relative_to(root).with_suffix("").as_posix())]
    total, paths = Counter(), found[::every]
    with ProcessPoolExecutor(jobs) as pool:
        for path, one in zip(paths, pool.map(witnesses, paths, chunksize=16)):
            total += one
            if one["wrong"] or one["not decided"]:
                print(f"{path.stem}: {dict(one)}")
    print(f"{folder.name}: {len(paths)} cases, witnesses: {dict(total)}")
    return 1 if total["wrong"] or not total.total() else 2 if total["not decided"] else 0


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("designs", nargs="*", type=Path, metavar="DESIGN")
    p.add_argument("--edit", action="append", default=[], help="only after this edit. More of them follow each other")
    p.add_argument("--direct", action="store_true", help="do the last of these edits directly, by faces")
    p.add_argument("--history", type=Path, help="compare with this one, and do not compile it now")
    p.add_argument("--point", nargs=3, type=float, metavar=("X", "Y", "Z"), help="only say if this point is inside")
    p.add_argument("--landmarks", action="store_true", help="only write points that show the new steps, as JSON. With --history also "
                   "those that this history gets wrong")
    p.add_argument("--cases", nargs="+", type=Path, default=[], help="folders of generated cases")
    p.add_argument("--every", type=int, default=1, help="only every so many of these cases")
    p.add_argument("--jobs", type=int, default=4)
    options = p.parse_args()
    statuses = [cases(folder, options.every, options.jobs) for folder in options.cases]
    for path in options.designs:
        doc = json.loads(path.read_bytes())
        todo, like = [(options.edit, options.direct)], Body([])
        if not (options.edit or options.direct or options.history or options.point or options.landmarks):
            todo = [([], False)]
            for edit in doc["edits"]:
                todo += [([edit["id"]], direct) for direct in ([False, True] if "direct" in edit else [False])]
        for edits, direct in todo:
            recipe = (steps.direct if direct else steps.design)(doc, edits)
            if options.landmarks:
                found, status = marked(recipe, steps.history(json.loads(options.history.read_bytes())) if options.history else None)
                print(json.dumps(found))
                statuses.append(status)
                continue
            if options.point:
                try:
                    side = Body(recipe).side(tuple(options.point))
                    text, status = {True: ("inside", 0), False: ("outside", 0), None: ("not decided", 2)}[side]
                except Undecided as error:
                    text, status = f"not decided: {error}", 2
            else:
                history = json.loads(options.history.read_bytes()) if options.history else compiled(path, edits, direct)
                text, status = told(compare(recipe, steps.history(history), like), [step["id"] for step in recipe])
                if status != 1 and not direct:
                    text += ". Volume {:.6g} to {:.6g} mm³".format(*volume(Body(recipe, like)))
            print("--".join([doc["id"], *edits]) + (", done directly: " if direct else ": ") + text)
            statuses.append(status)
    return 1 if 1 in statuses else max(statuses, default=0)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        raise SystemExit(f"recipe: {error}") from error
