"""The jobs of the designs: what a CAD program does with a real part, from the first save to the last.

    python3 -B tools/design_jobs.py designs/*.json --check                         # does each plan fit its design? Without a kernel
    python3 -B tools/design_jobs.py designs/*.json --files FOLDER --output SUITE   # the jobs. FOLDER has a STEP file of each design

`designs/jobs/ID.json` is the plan of one design. It names three of its edits, an impossible request, a place for a slow step and an early
dimension that changes. The answers are settled, like those of the designs. docs/trial.md has the rules."""

import argparse
import copy
from concurrent.futures import ProcessPoolExecutor
import hashlib
import json
import math
from pathlib import Path

import design
import step_edges
from suites import encode, write_suite

FORMAT = "lupabench.job-plan/1"
# The slow step cuts so many small holes both ways, each on its own, and is given up after this time.
MANY, AFTER_MS = 40, 100
# How wide a hole is, as a part of the way to the next one. And how far out the test points in it are, as a part of its radius, and how many:
# they show a hole that is off by a twentieth of its width in any direction, like the other planted mistakes.
HOLE = 0.6
OUT, AROUND = 0.92, 8
# What a plan can ask for that no kernel can do, by its id in docs/test-parts.md, and the size that is too large, if that is the reason.
IMPOSSIBLE = ("N3", "N5", "N7")
# The jobs of one design.
TASKS = ("build", "whole", "edit-1", "edit-2", "edit-3", "refuse", "cancel")


# Plans.


def plan_of(path):
    return path.parent / "jobs" / path.name


def read(path):
    """A design and the plan of its job, or None. The early change is one more edit of the design then."""
    doc = design.read(path.read_text(encoding="utf-8"))
    if not plan_of(path).is_file():
        return doc, None
    plan = design.read(plan_of(path).read_text(encoding="utf-8"))
    design.fields(plan, "the plan", ("format", "design", "edits", "refuse", "cancel", "rebuild"))
    if plan["format"] != FORMAT or plan["design"] != doc["id"]:
        raise design.DesignError(f"{plan_of(path)} is not the plan of {doc['id']}")
    return doc | dict(edits=[*doc["edits"], {k: v for k, v in plan["rebuild"].items() if k != "keeps"}]), plan


def chains(plan):
    """The edits in a row of which the answers are needed besides those of each edit alone."""
    return ["--".join(plan["edits"][:k]) for k in range(2, len(plan["edits"]) + 1)] if plan else []


def stages(doc, plan):
    """The design as it is, and after each of the edits in a row."""
    return [doc, *(design.edited(doc, "--".join(plan["edits"][:k])) for k in range(1, len(plan["edits"]) + 1))]


# Steps of a job.


def expected(answer):
    """A settled answer as a case has it."""
    out = {name: answer[name] for name in ("bbox", "volume", "area", "shells", "clearance")}
    return out | dict(witnesses=[point for some in answer["points"].values() for point in some])


def direct(doc, name):
    """What an edit does to the finished part, without the steps that made it."""
    return design.direct(doc, name)["features"][len(doc["steps"]) :]


def impossible(doc, plan):
    """The features of an edit, with the one size or place that cannot be."""
    asked = plan["refuse"]
    design.fields(asked, "refuse", ("edit", "set", "request", "why"), ("feature", "room"))
    if asked["request"] not in IMPOSSIBLE:
        raise design.DesignError(f"it can only refuse {', '.join(IMPOSSIBLE)}")
    sizes = design.Sizes(design.sizes_of(design.edited(doc, asked["edit"])))
    features = copy.deepcopy(direct(doc, asked["edit"]))
    features[asked.get("feature", 1) - 1].update({name: design.plain(sizes.one(value)) if name != "faces" else
                                                  [design.selected(face, sizes, "faces", design.FACES) for face in value]
                                                  for name, value in asked["set"].items()})
    return features


def slow(doc, plan):
    """The features of a grid of small holes in a flat face, one by one, the volume and the area that they take away and add, and test points
    that show whether they are where they should be, with the distance of the closest one from a wall."""
    spot = plan["cancel"]
    design.fields(spot, "cancel", ("after", "at", "size", "deep"))
    size, deep = (design.number(spot[name]) for name in ("size", "deep"))
    pitch, radius = size / MANY, HOLE * size / MANY / 2
    corner = design.plain((pitch - size) / 2)
    along = [dict(step=[design.plain(pitch * design.number(c)) for c in spot["at"][axis]], count=MANY) for axis in "xy"]
    sketch = dict(frame=spot["at"], regions=[dict(outer=dict(circle=dict(center=[corner, corner], diameter=design.plain(2 * radius))))])
    speck = {"id": "speck", "type": "extrude", "operation": "cut", "needs": [doc["steps"][0]["id"]], "from": design.plain(-deep), "to": design.plain(deep)}
    specks = dict(id="specks", type="linear_pattern", needs=["speck"], of=["speck"], along=along)
    made = design.history(doc | dict(steps=[*doc["steps"], speck | dict(sketch=sketch), specks]))["features"][-2:]
    at, first, pitch, radius, deep = placed(spot["at"]), float(corner), float(pitch), float(radius), float(deep)
    # In the holes at the corners and in the middle some points each, close to the wall, and one point between holes.
    points = []
    for i, j in ((0, 0), (0, MANY - 1), (MANY - 1, 0), (MANY - 1, MANY - 1), (MANY // 2, MANY // 2)):
        u, v = first + i * pitch, first + j * pitch
        turns = [math.tau * k / AROUND for k in range(AROUND)]
        points += [[[*at(u + OUT * radius * math.cos(turn), v + OUT * radius * math.sin(turn), -deep / 2)], False] for turn in turns]
        way = -pitch / 2 if i else pitch / 2, -pitch / 2 if j else pitch / 2
        points.append([[*at(u + way[0], v + way[1], -deep / 2)], True])
    return made, MANY**2 * math.pi * radius**2 * deep, MANY**2 * math.tau * radius * deep, points, min((1 - OUT) * radius, deep / 2)


def placed(frame):
    """From lengths along the axes of a frame, and away from it, to a point in space."""
    x, y, origin = ([float(c) for c in frame[name]] for name in ("x", "y", "origin"))
    z = [x[k - 2] * y[k - 1] - x[k - 1] * y[k - 2] for k in range(3)]
    return lambda u, v, w: tuple(o + u * a + v * b + w * c for o, a, b, c in zip(origin, x, y, z))


def after(answer, taken, more, points, near):
    """The answer with all these holes, for a kernel that is done before anybody gives them up."""
    return answer | dict(volume=answer["volume"] - taken, area=answer["area"] + more, witnesses=answer["witnesses"] + points, clearance=min(answer["clearance"], near))


# Jobs.


def jobs(doc, plan, answers, file, by=None):
    """The jobs of a design by task. All but the first start from its STEP file, of which `file` is the SHA-256. Without one they are missing.
    `by` is the kernel that wrote it, if that is known."""
    name, edits, parts = doc["id"], plan["edits"], answers["parts"]
    states = [name, *(f"{name}--{'--'.join(edits[:k])}" for k in range(1, len(edits) + 1))]
    answer = lambda state: expected(parts[state])
    given = stages(doc, plan)
    imported = dict(file=file, expected=answer(name)) | (dict(by=by) if by else {})
    change = plan["rebuild"]["id"]

    def edit(before, k, state):
        return dict(type="edit", name=edits[k], features=direct(before, edits[k]), expected=answer(state))

    def refuse(before):
        return dict(type="refuse", name=plan["refuse"]["edit"], features=impossible(before, plan), request=plan["refuse"]["request"])

    def cancel(before, state):
        features, *holes = slow(before, plan)
        return dict(type="cancel", name="specks", features=features, after_ms=AFTER_MS, expected=after(answer(state), *holes))

    whole, twin = [], edits.index(plan["refuse"]["edit"])
    for k in range(len(edits) + 1):
        if k == plan["cancel"]["after"]:
            whole.append(cancel(given[k], states[k]))
        if k == twin:
            whole.append(refuse(given[k]))
        if k < len(edits):
            whole.append(edit(given[k], k, states[k + 1]))
    again = dict(type="rebuild", name=change, history=design.history(design.edited(doc, change)), expected=answer(f"{name}--{change}"))
    yield "build", dict(history=design.history(doc), expected=answer(name)), [dict(type="save"), again]
    if not file:
        return
    yield "whole", imported, [*whole, dict(type="save"), dict(type="reopen")]
    for k in range(len(edits)):
        yield f"edit-{k + 1}", imported, [edit(doc, k, f"{name}--{edits[k]}")]
    yield "refuse", imported, [refuse(doc), edit(doc, twin, f"{name}--{edits[twin]}")]
    yield "cancel", imported, [cancel(doc, name)]


def documents(doc, plan, answers, file, by=None, more=None):
    """Each job with its id, as a file has it. `file` has the bytes of the STEP file of the design, if there is one, and `by` names its writer."""
    for task, start, steps in jobs(doc, plan, answers, file and hashlib.sha256(file).hexdigest(), by):
        key = f"{doc['id']}--{task}"
        parameters = dict(design=doc["id"], family=doc["family"], task=task, steps=len(doc["steps"])) | (more or {})
        # A history goes by the name of its job.
        start, *steps = (one | dict(history=one["history"] | dict(id=key)) if "history" in one else one for one in (start, *steps))
        yield key, encode(dict(format="lupabench.job/1", id=key, start=start, steps=steps, parameters=parameters)), None if "history" in start else file


# Does a plan make sense?


def checked(path):
    """What is wrong with a plan. It asks no kernel, but the recipe checker, and so does not take its word for any place."""
    doc, plan = read(path)
    if not plan:
        return [f"{doc['id']}: it has no plan"]
    wrong, answers = [], json.loads((path.parent / "answers" / path.name).read_bytes())["parts"]
    say = lambda why: wrong.append(f"{doc['id']}: {why}")
    kinds = [next(edit for edit in doc["edits"] if edit["id"] == name).get("direct") for name in plan["edits"]]
    if len(set(plan["edits"])) != 3 or not all(kinds):
        return [f"{doc['id']}: it takes three different edits that can be done by faces"]
    wrong += [f"{doc['id']}: {why}" for why in (*unreasonable(doc, plan, answers), *taken(doc, plan, answers), *late(doc, plan))]
    return wrong


def unreasonable(doc, plan, answers):
    """Is what it has to refuse really impossible? In every part that it is asked of."""
    asked, given = plan["refuse"], stages(doc, plan)
    for before in (doc, given[plan["edits"].index(asked["edit"])]):
        features, twin = impossible(before, plan), direct(before, asked["edit"])
        if len([1 for a, b in zip(features, twin, strict=True) if a != b]) != 1:
            yield "the impossible request and its twin do not differ in one feature"
        size, box = features[asked.get("feature", 1) - 1].get("radius"), answers[before["id"]]["bbox"]
        if asked["request"] == "N3":
            room = float(design.Sizes(design.sizes_of(before)).one(asked["room"]))
            if not size > room:
                yield f"a radius of {size} would fit into {room}"
        elif asked["request"] == "N7" and not size > math.dist(box["min"], box["max"]):
            # The axis of the hole is in the box, so then nothing of the part is left.
            yield f"a hole of radius {size} leaves something of the part"
        elif asked["request"] == "N5":
            yield from elsewhere(before, features[asked.get("feature", 1) - 1])


def elsewhere(doc, feature):
    """A face that is named by a place far from every surface is not there."""
    import recipe
    import steps
    body = recipe.Body(steps.design(doc))
    for face in feature["faces"]:
        if "point" not in face:
            yield "it has to name the face that is not there by a place"
        elif abs(body.value(tuple(face["point"]))) < 0.01 * math.dist(*body.span):
            yield "the face that should not be there may be there"


def taken(doc, plan, answers):
    """Is the place of the small holes free, in every part in which they are made?"""
    import recipe
    import steps
    spot, given = plan["cancel"], stages(doc, plan)
    size, deep, frame = float(spot["size"]), float(spot["deep"]), spot["at"]
    at, origin = placed(frame), [float(c) for c in frame["origin"]]
    ways = [[c - o for c, o in zip(at(*one), origin)] for one in ((1, 0, 0), (0, 1, 0), (0, 0, 1))]
    if not all(math.isclose(math.hypot(*way), 1) for way in ways):
        yield "the axes at the small holes are not at a right angle, or not of length 1"
    near = lambda p: [abs(sum((c - o) * a for c, o, a in zip(p, origin, way))) for way in ways]
    for state in (doc, given[spot["after"]]):
        body = recipe.Body(steps.design(state))
        spots = [size * (k / 20 - 0.5) for k in range(21)]
        if not all(body.side(at(u, v, w)) is inside for u in spots for v in spots for w, inside in ((-1.5 * deep, True), (-0.01 * deep, True), (0.01 * deep, False), (deep, False))):
            yield f"the small holes are not all in one flat face of {state['id']}"
        reach = answers[state["id"]]["clearance"]
        if any(u < size / 2 + reach and v < size / 2 + reach and w < deep + reach for p, _ in expected(answers[state["id"]])["witnesses"] for u, v, w in [near(p)]):
            yield f"a test point of {state['id']} is among the small holes"


def late(doc, plan):
    """Does the early change reach the first step, or the one that a later fillet stands on? And do the edges of that fillet move, so that it has
    to stay on them?"""
    asked, before = plan["rebuild"], {f["name"]: f for f in design.history(doc)["features"]}
    now, keeps = {f["name"]: f for f in design.history(design.edited(doc, asked["id"]))["features"]}, asked["keeps"]
    below = [doc["steps"][0]["id"], *next((step.get("needs", []) for step in doc["steps"] if step["id"] == keeps), [])]
    if [*before] != [*now]:
        yield "the early change adds or removes a step"
    elif not any(set(asked["change"]) & design.compiled(doc)[1][name] for name in below):
        yield "the early change does not reach an early step"
    if keeps is None:
        if any("edges" in f for f in before.values()):
            yield "there is a fillet or a chamfer that the early change could move"
    elif "edges" not in before.get(keeps, {}):
        yield f"{keeps} is no fillet and no chamfer"
    elif before[keeps]["edges"] == now[keeps]["edges"] or not any(before[keeps].get(k) == now[keeps].get(k) for k in ("radius", "distance") if k in before[keeps]):
        yield f"the early change does not move the edges of {keeps}, or changes its size"


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("designs", nargs="+", type=Path, metavar="DESIGN")
    p.add_argument("--check", action="store_true", help="say whether each plan fits its design")
    p.add_argument("--files", type=Path, help="a folder with a STEP file for each design")
    p.add_argument("--output", type=Path, help="where to write the jobs")
    p.add_argument("--jobs", type=int, default=4)
    options = p.parse_args()
    if options.check:
        with ProcessPoolExecutor(options.jobs) as pool:
            wrong = [line for lines in pool.map(checked, options.designs) for line in lines]
        print("\n".join(wrong) or f"the plans of {len(options.designs)} designs fit")
        if wrong:
            return 1
    if options.output:
        records = []
        for path in options.designs:
            answers = json.loads((path.parent / "answers" / path.name).read_bytes())
            file = options.files / f"{path.stem}.step"
            data = file.read_bytes()
            if why := step_edges.fault(data):
                raise ValueError(f"no job can start from {file}: {why}")
            records += documents(*read(path), answers, data)
        print(write_suite(options.output, "job", "designs", "Apache-2.0", records), "jobs written")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as error:
        raise SystemExit(f"design_jobs: {error}") from error
