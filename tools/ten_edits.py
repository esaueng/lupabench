"""Jobs of ten edits: a part is read from a STEP file, edited ten times, saved and read back.

The parts and most of the edits are those of `tools/jobs.py`, so the answer after every step follows from the sizes
again. An edit can come up to three times, but never the same twice, and what one edit takes away a later one can put
back. An edit that leaves too little room between two things is not asked for. docs/jobs.md has more."""

import argparse
import hashlib
import itertools
import math
from dataclasses import replace
from pathlib import Path

import step_file
from jobs import BOLTS, begin, draw, edits, jobs
from parts import Part
from suites import write_suite

FAMILIES = ("plate", "disc", "box", "block")
EDITS = 10
# What the ids begin with.
KIND = "long"
# How often the same edit can come.
TIMES = 3


def outside(x, y, wide, deep, c):
    """How far a place is from a rectangle around the origin with rounded corners. Inside of it this is below zero."""
    u, v = abs(x) - wide / 2 + c, abs(y) - deep / 2 + c
    return min(max(u, v), 0) + math.hypot(max(u, 0), max(v, 0)) - c


def fits(shape, s):
    """Whether everything is large enough, and has enough room around it."""
    high, holes, bosses = shape.high, [spot for _, spot in shape.holes()], [b for b in (shape.boss, shape.post) if b]
    if not 5 * s <= high <= 40 * s or any(r < s for _, _, r in holes):
        return False
    if any(r < 2 * s or not 1.5 * s <= top - high <= 30 * s for _, _, r, top in bosses):
        return False
    if shape.disc:
        if shape.bevel and not 0.4 * s <= shape.bevel <= min(5 * s, high / 2):
            return False
        edge = lambda x, y: math.hypot(x, y) - shape.disc + shape.bevel
    else:
        wide, deep, middle, c = shape.x1 - shape.x0, shape.deep, (shape.x0 + shape.x1) / 2, shape.corner
        if not 30 * s <= wide <= 100 * s or (c and not 0.8 * s <= c <= min(wide, deep) / 2 - 3 * s):
            return False
        edge = lambda x, y: outside(x - middle, y, wide, deep, c)
    # Halfway up a side are two test points, and one of them is a tenth of the height inside.
    wall = 0.2 * high + 0.5 * s
    if any(edge(x, y) > -r - wall for x, y, r in holes) or any(edge(x, y) > -r - 1.5 * s for x, y, r, _ in bosses):
        return False
    spots = [shape.free]
    if shape.pocket:
        x, y, *size, floor, rounds = shape.pocket
        if not 1.5 * s <= floor <= high - 1.5 * s or not 0.5 * s <= rounds <= min(size) / 2 - s:
            return False
        if any(edge(x + i * size[0] / 2, y + j * size[1] / 2) > -wall for i in (-1, 1) for j in (-1, 1)):
            return False
        apart = lambda u, v: outside(u - x, v - y, *size, rounds)
        if any(abs(apart(u, v)) < r + 1.5 * s for u, v, r in holes) or apart(*shape.free) < 1.5 * s:
            return False
        if any(apart(u, v) < r + 1.5 * s for u, v, r, _ in bosses):
            return False
        # Where its floor is looked at, and where an edit takes hold of it.
        spots += [(x, y), (x, y + 0.4 * size[1])]
    if any(math.dist(spot, (x, y)) < r + 1.5 * s for spot in spots for x, y, r, *_ in holes + bosses):
        return False
    for (x, y, r, *boss), (u, v, other, *second) in itertools.combinations(holes + bosses, 2):
        # A hole can go through the middle of a boss.
        around = bool(second) > bool(boss) and (x, y) == (u, v)
        if (other - r if around else math.dist((x, y), (u, v)) - r - other) < 1.5 * s:
            return False
    return True


def put_back(group, variant, shape, turn):
    """What can be put where an edit has taken something away: what to ask for, and the sizes after it."""
    raw, s = (start := Part(group, variant)).raw, start.s
    share = lambda k, *values: values[(raw[k] + turn) % len(values)] * s
    side, found = 1 if raw[13] % 2 else -1, {}

    def offer(name, do, **after):
        part = Part(group, variant)
        do(part)
        found[name] = part.steps, replace(shape, **after)

    if not shape.hole:
        x, y = (0, 0) if shape.disc else (share(14, 12, 15, 17), side * share(15, 3, 5))
        r = share(16, 3.5, 2.5, 3, 4)
        bore = lambda p: p.extrude("bore", "cut", -s, shape.top + s, 2 * r, x=x, y=y)
        offer("bored", bore, hole=(x, y, r))
    if shape.disc and not shape.ring:
        count, away, r = 4 + (raw[18] + 1 + turn) % 4, BOLTS * shape.disc, share(19, 2, 1.5, 2.5)

        def drill(p):
            p.extrude("bolt", "cut", -s, shape.top + s, 2 * r, x=away)
            p.ring("bolts", ["bolt"], math.tau / count, count)

        offer("rebolted", drill, ring=(count, away, r))
    if not shape.disc and not shape.boss:
        x, y, r, top = -share(17, 16, 18), side * share(18, 2, 5), share(19, 4, 5, 3), shape.high + share(20, 4, 8, 6)
        stand = lambda p: p.extrude("boss", "join", shape.high, top, 2 * r, x=x, y=y)
        offer("stood", stand, boss=(x, y, r, top))
    return found


def story(group, family, variant):
    """The steps of a job, each with the part after it, and the STEP file that it starts from."""
    start = Part(group, variant)
    s, shape = start.s, begin("file" if family == "block" else family, start.s, start.raw)
    part = lambda: draw(Part(group, variant), shape)
    file, steps, used = step_file.part(start.at, start.way, shape), [(dict(type="start"), part())], []
    for k in range(EDITS):
        found = {}
        for turn in range(TIMES):
            asked = {**edits(group, variant, shape, turn), **put_back(group, variant, shape, turn)}
            for name, edit in asked.items():
                # Not twice in a row.
                if used.count(name) == turn and name not in used[-1:] and fits(edit[1], s):
                    found[name] = edit
        names, first = sorted(found), hashlib.sha256(f"{group} {k}".encode()).digest()[0] % len(found)
        # What takes something away has no amount. It can come again only when it is about something else.
        asked = [step.get("features") for step, _ in steps]
        name = next(name for name in names[first:] + names[:first] if found[name][0] not in asked)
        features, shape, *_ = found[name]
        used.append(name)
        steps.append((dict(type="edit", name=name, features=features), part()))
    return [*steps, (dict(type="save"), part()), (dict(type="reopen"), part())], file


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    p.add_argument("--groups", type=int, default=80)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--output", type=Path, required=True)
    a = p.parse_args()
    found = jobs(a.groups, a.seed, FAMILIES, story, KIND)
    print(write_suite(a.output, "job", f"lupabench-ten-edits/1 seed={a.seed}", "Apache-2.0", found), "cases written")
