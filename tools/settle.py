#!/usr/bin/env python3
"""Settle the answers of designs, and make cases of them.

    python3 -B tools/settle.py designs/*.json --check                 # are the answers those of the designs? Without a kernel
    python3 -B tools/settle.py designs/*.json --cases cache/designs   # a suite for `lupabench run`. Without a kernel
    python3 -B tools/settle.py designs/*.json --write --cli target/release/lupabench --adapter ONE --adapter OTHER

An answer is settled when two kernels that share no code make the same part, and the recipe checker supports it. It is for a design as it
is, and after each of its edits. Then mistakes are planted, and neither the test points nor the judge may take one for the right part.
The tool tells kernels apart by the names that their adapters give. Whoever settles has to know that none is a copy of another.
Answers are in `answers/ID.json` beside the designs. docs/designs.md has the rules. In place of a design it takes the plan of its edits as well.
"""

import argparse
import hashlib
import itertools
import json
import math
import shlex
import subprocess
import sys
import tempfile
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from pathlib import Path

import blends
import design
import design_edits
import design_jobs
import landmarks
import recipe
import steps
from suites import encode, write_suite

FORMAT = "lupabench.answers/1"
# What the answer for a part says. One that can be edited by faces also has `by_faces`.
KEYS = {"volume", "area", "bbox", "shells", "clearance", "history", "evidence", "kernels", "points", "digest"}
# There it also says so if whoever settled it had shown without a kernel that the two forms of the edit ask for the same part.
SHOWN = "shown without a kernel"
# Two parts are the same if their volumes and areas are, as a share, and their boxes, as a share of the diagonal. The judge compares the shapes.
STRICT = 1e-6
# Test points for each step, in pairs, and the digits after the point that they are rounded to.
PAIRS, DIGITS = 3, 5
# How many mistakes are looked at together. Those of a large design are shared out, and each share may add test points.
SHARE = 12
# How many times closer to the surface they may be, if none shows a mistake otherwise. And how close at the most, as a share of the diagonal:
# the judge asks for a mesh that is four times finer than the closest point.
CLOSER, LEAST = (1, 4, 16), 1e-5
# How fine the meshes are, as a share of what the judge calls the scale of a part. And how much finer they are made when two kernels are
# compared: one can miss what is asked for on one face, and not with other numbers. If the parts are the same with one of these, they are.
FINENESS, FINER = 0.001, (1.0, 0.7, 0.4)
# How a dimension is made wrong: by a tenth of a size, and by one where it counts something. The first of these that the limits allow.
WRONG = "* 1.1", "* 0.9", "+ 1", "- 1"
# A tenth of a small size can be too little for any test point, such as that of a slit of 0.1 mm in a part of 300 mm. Then the size is off by the first
# of these that a test point shows. Such a part still has a right answer, and is one of the hard ones.
FARTHER = "* 1.5", "* 0.5", "* 2"
# An edit of a plan is also done by a tenth too much, or too little if the limits do not allow that, as a share of it. If no point shows this, by a half.
TOO_FAR, MUCH_TOO_FAR = (1.1, 0.9), (1.5, 0.5)
# Gives a kernel a mistake to build in place of the part.
BUILD_MISTAKE = Path(__file__).resolve().with_name("build_mistake.py")
# What a kernel gets for one part, in seconds.
PATIENCE = 300


# The parts of a design.


def names(doc, asked=()):
    """The edits that lead to each part that is asked for: none, each alone, or several in turn, such as `wider--taller`. If nothing is said, no edit and
    each alone."""
    return [*asked] or [None, *(edit["id"] for edit in doc["edits"])]


def planned(asked):
    """Is this from the plan of edits? Then the answer of the design itself is somewhere else."""
    return bool(asked) and None not in asked


def one_of(doc, edits):
    return design.edited(doc, edits) if edits else doc


def forms(doc, asked=()):
    """The compiled history of every part that is asked for, and that of the same edit done by faces, or None. Of several edits, the last one."""
    direct = {edit["id"] for edit in doc["edits"] if "direct" in edit}
    for name in names(doc, asked):
        by_faces = name and name.rpartition("--")[2] in direct
        yield design.history(one_of(doc, name)), design.direct(doc, name) if by_faces else None


def digest(history):
    return hashlib.sha256(encode(history)).hexdigest()


def signed(answer):
    """With a digest of all that it says."""
    return answer | dict(digest=digest({name: some for name, some in answer.items() if name != "digest"}))


def intact(answer):
    """Is it as it was settled? A test point that shows a mistake no more can still be on its side, so nothing else would tell."""
    try:
        return signed(answer) == answer
    except ValueError:
        # Something is no number.
        return False


def kept(path):
    return path.parent / "answers" / path.name


def read(path):
    """A design, and the parts of it that are asked for: with each edit, and with those in a row that its job needs. Or those of a plan of edits."""
    if design_edits.is_plan(design_edits.load(path)):
        doc, plan = design_edits.read(path)
        return doc, design_edits.asked(plan)
    doc, plan = design_jobs.read(path)
    return doc, [*names(doc), *design_jobs.chains(plan)]


# Test points.


def spread(body, made):
    """A few points for each step, in pairs that are spread over what the step makes. `made` has all pairs of the recipe checker."""
    out = {}
    for name, some in made.items():
        sure = [min(abs(body.value(p)) for p, _ in pair) for pair in some]
        clear = [pair for pair, far in zip(some, sure) if far >= 0.9 * max(sure)]
        chosen = [clear[k * len(clear) // PAIRS] for k in range(min(PAIRS, len(clear)))]
        out[name] = [point for pair in chosen for point in pair]
    return out


def points(body, mistakes, farther=lambda what: ()):
    """A few points for each step, in pairs, one inside and one outside, and the mistakes that none of them shows. The pairs are spread over what
    the step makes, and single points are added where a mistake would get past them. If all do, there may be something in the wrong part that should not
    be there, such as a hole that an edit takes away. Then points come from its own steps. For a small mistake they are closer to the surface.
    `farther` gives larger ones for a mistake that nothing shows, each with its name. The last thing returned is which of them was shown instead."""
    missed, instead, near = [], {}, {1: by_step(body)}
    out = spread(body, near[1])

    def caught(other):
        """Does a point show this mistake? If none does so far, one is added."""
        if any(shows(other, point) for some in out.values() for point in some):
            return True
        for mine, closer in itertools.product((True, False), CLOSER):
            if mine:
                near[closer] = made = near.get(closer) or by_step(body, closer)
            else:
                made = {name: [[(p, not inside) for p, inside in pair] for pair in some] for name, some in by_step(other, closer).items()}
            tell = [(name, point) for name, some in made.items() for pair in some for point in pair]
            tell = [(name, point) for name, point in tell if shows(other, point) and body.side(point[0]) is point[1]]
            # The one that is sure for both.
            sure = [min(abs(part.value(point[0])) for part in (body, other)) for _, point in tell]
            if max(sure, default=0) >= LEAST * math.dist(*body.span):
                name, point = tell[sure.index(max(sure))]
                out.setdefault(name, []).append(point)
                return True
        return False

    for what, other in mistakes:
        if caught(other):
            continue
        if (larger := next((change for change, far in farther(what) if caught(far)), None)) is not None:
            instead[what] = larger
        else:
            missed.append(what)
    return out, missed, instead


def by_step(body, closer=1):
    """The test points of the recipe checker for each step, in pairs."""
    found = landmarks.landmarks(body, closer)
    if vague := [name for name, seen in found["steps"].items() if seen["undecided"] or not seen["shown"]]:
        raise ValueError(f"step {vague[0]} has no test points, or some that are not decided")
    flat = iter((tuple(round(c, DIGITS) + 0.0 for c in p), inside) for p, inside in found["witnesses"])
    return {name: [(next(flat), next(flat)) for _ in range(seen["shown"])] for name, seen in found["steps"].items()}


def shows(body, point):
    """Does a point tell that this is not the part?"""
    p, inside = point
    return body.side(p) is (not inside)


def clearance(body, given):
    """How far each point is from the surface, at least. They have to be on the right side."""
    near = math.inf
    for name, some in given.items():
        for p, inside in some:
            if body.side(tuple(p)) is not inside:
                raise ValueError(f"a test point of step {name} is on the other side")
            near = min(near, abs(body.value(tuple(p))))
    return near


def apart(body):
    """The test points for the comparison of two kernels, and how far they are from the surface. Those that were added for a mistake are not among them. They can
    be very close to a wall, and the meshes would have to be finer than a kernel can make them. The comparison says itself how fine they are."""
    pairs = spread(body, by_step(body))
    return dict(points=pairs, clearance=clearance(body, pairs))


# Mistakes.


def without(history, name):
    """A history that leaves out a step, and copies of it."""
    out, gone = [], {name}
    for feature in history["features"]:
        if feature.get("of", {}).get("type") == "features":
            feature = feature | dict(of=feature["of"] | dict(names=[one for one in feature["of"]["names"] if one not in gone]))
            if not feature["of"]["names"]:
                gone.add(feature["name"])
        if feature["name"] not in gone:
            out.append(feature)
    return history | dict(features=out)


def off(doc, name, changes=WRONG):
    """A design with a wrong dimension, or None if the limits allow no other."""
    for change in changes:
        planted = dict(id="planted", change={name: f"{name} {change}"})
        try:
            return design.history(design.edited(doc | dict(edits=[planted]), "planted"))
        except design.DesignError:
            continue
    return None


def mistakes(doc, k, asked=(), instead=None):
    """Histories that are not part k, by what is wrong with them: a step is left out, a dimension is off, an edit is not done, or another one
    is. `instead` has the larger change for a dimension of which a tenth is too little."""
    larger = {what: (change,) for what, change in (instead or {}).items()}
    parts, edits = [history for history, _ in forms(doc, asked)], names(doc, asked)
    here = [(f"without step {f['name']}", without(parts[k], f["name"])) for f in parts[k]["features"][1:]]
    others = [part for j, part in enumerate(parts) if j != k]
    if edits[k]:
        earlier, _, name = edits[k].rpartition("--")
        now = one_of(doc, earlier)
        before = design.history(now)
        # What the last edit does not touch has the same points as before it.
        here = [one for one, f in zip(here, parts[k]["features"][1:]) if f not in before["features"]]
        if planned(asked):
            here += astray(now, design.called(doc, name), parts[k], larger)
            # The design itself is none of the parts here.
            others = [design.history(doc), *others]
    else:
        here += [(what, made) for name in doc["dimensions"] if (made := off(doc, name, larger.get(what := f"{name} is off", WRONG)))]
    here += [(f"the part of {other['id']}", other) for other in others]
    return [(what, made) for what, made in here if made["features"] != parts[k]["features"]]


AMOUNT, ANOTHER = "the edit goes too far", "is done instead"


def astray(now, edit, part, larger=None):
    """An edit that does not go as far as asked, or farther, and each of the other edits in its place. Those are of the design as it is now, and `part` is what
    the right one makes."""
    if made := too_far(now, edit, (larger or {}).get(AMOUNT, TOO_FAR)):
        yield AMOUNT, made
    for other in now["edits"]:
        if other["id"] == edit["id"] or design_edits.PLACE.fullmatch(other["id"]):
            continue
        try:
            made = design.history(design.edited(now, other["id"]))
        except design.DesignError:
            # Not in this size, or what it takes away is gone.
            continue
        # The same step is added last here, and somewhere in between in the design. That is no other edit.
        if "add" in edit and "add" in other and len(made["features"]) == len(part["features"]) and all(f in part["features"] for f in made["features"]):
            continue
        yield f"{other['id']} {ANOTHER}", made


def too_far(now, edit, shares):
    """The design after an edit that goes only this share of its way, or beyond it. The first of these that the limits allow, or None."""
    for share in shares if "change" in edit and not {"remove", "add"} & {*edit} else ():
        try:
            return design.history(design.edited(now | dict(edits=[design_edits.scaled(edit, share)]), edit["id"]))
        except design.DesignError:
            continue
    return None


def less(doc, k, asked=()):
    """Part k without a step and also without all that needs it, by the name of the mistake that leaves out the step alone. Only where there is more to leave
    out."""
    doc = one_of(doc, names(doc, asked)[k])
    history, found = design.history(doc), {}
    for first in history["features"][1:]:
        rest, gone = without(history, first["name"]), {first["name"]}
        fewer = rest
        for step in doc["steps"]:
            # A pattern needs all that it copies, so it goes with the first of them.
            if gone & {*design.needed(step)}:
                gone.add(step["id"])
                fewer = without(fewer, step["id"])
        if fewer != rest:
            found[f"without step {first['name']}"] = fewer
    return found


# The recipe checker.


def named(history):
    return [step | dict(id=feature["name"]) for step, feature in zip(steps.history(history), history["features"], strict=True)]


def supported(path, k, first=0):
    """What the recipe checker has to say about one part of a design: its test points, and how many mistakes they show, from the `first` one on."""
    doc, asked = read(path)
    edits = name.split("--") if (name := names(doc, asked)[k]) else []
    history = design.history(one_of(doc, name))
    like = recipe.Body([])
    if not first:
        found = recipe.compare(steps.design(doc, edits), steps.history(history), like)
        said, status = recipe.told(found, [f["name"] for f in history["features"]])
        if status or found["open"]:
            raise ValueError(f"{history['id']}: the recipe checker does not support it: {said}")
    body, planted, impossible = recipe.Body(steps.design(doc, edits), like), [], []
    for what, made in mistakes(doc, k, asked)[first : first + SHARE]:
        try:
            planted.append((what, recipe.Body(named(made), like)))
        except (blends.Impossible, ValueError):
            impossible.append(what)

    def farther(what):
        """The same dimension or edit off by more, as long as such a part is possible."""
        more = [(change, off(doc, name, (change,))) for name in doc["dimensions"] if what == f"{name} is off" for change in FARTHER]
        if what == AMOUNT:
            before = one_of(doc, "--".join(edits[:-1]))
            more = [(share, too_far(before, design.called(doc, edits[-1]), (share,))) for share in MUCH_TOO_FAR]
        for change, made in more:
            if made:
                try:
                    yield change, recipe.Body(named(made), like)
                except (blends.Impossible, ValueError):
                    pass

    given, missed, instead = points(body, planted, farther)
    return dict(points=given, clearance=clearance(body, given), missed=missed, planted=len(planted), impossible=impossible, instead=instead,
                pairs=None if first else apart(body))


def told_by(name, share):
    """What came out, or why nothing did, with the name of the part."""
    try:
        return share.result()
    except ValueError as error:
        raise ValueError(str(error) if str(error).startswith(f"{name}: ") else f"{name}: {error}") from error


def together(shares):
    """What came out for all mistakes of a part."""
    points = {}
    for name, some in (item for share in shares for item in share["points"].items()):
        mine = points.setdefault(name, [])
        mine += [point for point in some if point not in mine]
    out = {name: sum((share[name] for share in shares[1:]), shares[0][name]) for name in ("missed", "planted", "impossible")}
    instead = {what: change for share in shares for what, change in share["instead"].items()}
    return out | dict(points=points, instead=instead, clearance=min(share["clearance"] for share in shares), pairs=shares[0]["pairs"])


# Kernels and the judge.


def ask(adapter, request):
    try:
        done = subprocess.run([adapter], input=json.dumps(dict(protocol="lupabench/1") | request), capture_output=True, text=True, timeout=PATIENCE)
        return json.loads(done.stdout)
    except (subprocess.TimeoutExpired, ValueError):
        return dict(status="error")


def judged(options, folder, name, kind, records, adapter, other=None, fineness=FINENESS):
    """The grade of every case, by its ID."""
    suite, out = folder / f"{name}-cases", folder / name
    write_suite(suite, kind, "designs", "Apache-2.0", records)
    command = [options.cli, "run", "--suite", suite, "--adapter", adapter, "--split", "all", "--output", out]
    command += ["--jobs", str(min(options.jobs, 6)), "--timeout-ms", str(1000 * PATIENCE), "--deflection", str(fineness)]
    command += (["--reference-adapter", other] if other else [])
    done = subprocess.run(command, capture_output=True, text=True)
    if not (out / "ledger.json").is_file():
        raise ValueError(f"lupabench run: {done.stderr.strip()}")
    rows = {row["id"]: row for row in json.loads((out / "ledger.json").read_bytes())["rows"]}
    if not other and (bad := [row for row in rows.values() if row["verdict"] == "reference-invalid"]):
        raise ValueError(f"{bad[0]['id']}: the judge cannot use this case: {bad[0].get('reason')}")
    return rows


def unlike(options, folder, name, trials, one, other):
    """The parts that two kernels do not make alike, and what the judge says of them. A trial has the name, the history and the numbers of a part."""
    for finer in FINER:
        # The distance of the test points sets how fine the meshes are too, where it asks for more.
        records = [(part, case(history, answer | dict(clearance=finer * answer["clearance"]))) for part, history, answer in trials]
        rows = judged(options, folder, f"{name}-{finer}", "synthetic", records, one, other, finer * FINENESS)
        trials = [trial for trial in trials if rows[trial[0]].get("grade") != "right"]
        if not trials:
            break
    return {part: rows[part] for part, _, _ in trials}


def case(history, answer, rebuilt=None):
    """A case with a settled answer. `rebuilt` makes the finished part without an edit by faces."""
    out = dict(format="lupabench.case/1", history=history, parameters=dict(design=history["id"]), expected=design_jobs.expected(answer))
    return encode(out | (dict(rebuilt=rebuilt) if rebuilt else {}))


def by_faces(name):
    return f"{name}--by-faces"


def cases(doc, answers, asked=()):
    for history, direct in forms(doc, asked):
        answer = answers["parts"].get(history["id"])
        if not answer:
            continue
        yield history["id"], case(history, answer)
        if direct:
            name = by_faces(history["id"])
            yield name, case(direct | dict(id=name), answer, history | dict(id=name))


def close(a, b):
    corners = [[c for end in ("min", "max") for c in body["bbox"][end]] for body in (a, b)]
    # By the smaller box, so that a box that is far too large does not make room for itself.
    room = STRICT * min(math.dist(body["bbox"]["min"], body["bbox"]["max"]) for body in (a, b))
    return all(math.isclose(a[name], b[name], rel_tol=STRICT) for name in ("volume", "area")) and (
        math.isfinite(room) and all(abs(c - d) <= room for c, d in zip(*corners, strict=True)))


def agreeing(answer):
    """The kernels that made the part as the answer has it."""
    return {kernel for kernel, got in answer["kernels"].items() if type(got) is dict and close(answer, got)}


def makers(kernels):
    """The names of some kernels, without their versions."""
    return {word for kernel in kernels for word in kernel.split()[:1]}


def bare(answer):
    """Does it name the two kernels that agreed, and say nothing of what else a kernel did?"""
    kernels, faces = answer["kernels"], answer.get("by_faces", dict(history=None))
    return (len(kernels) == 2 == len(makers(kernels)) and agreeing(answer) == {*kernels}
            and all({*got} == {"volume", "area", "bbox"} for got in kernels.values()) and all({*got["bbox"]} == {"min", "max"} for got in (answer, *kernels.values()))
            and {*faces} - {"forms"} == {"history"} and faces.get("forms", SHOWN) == SHOWN and {*answer} - {"by_faces"} == KEYS)


def fresh(answer, history, direct):
    """Is this still the answer to what is asked for?"""
    return answer["history"] == digest(history) and ("by_faces" in answer) is bool(direct) and (not direct or answer["by_faces"].get("history") == digest(direct))


def ours(answers, doc):
    """Is this a file with the answers of this design?"""
    return {*answers} == {"format", "design", "parts"} and answers["format"] == FORMAT and answers["design"] == doc["id"]


def settled(path, doc, asked):
    """The answers that a design has already, as far as the check finds nothing wrong with them, and they tell their part from all the others that the
    design has now."""
    saved = json.loads(kept(path).read_bytes()) if kept(path).is_file() else {}
    if not ours(saved, doc):
        return {}
    old, made = {}, {}
    if planned(asked):
        made[doc["id"]] = design.history(doc), recipe.Body(asked_for(doc, None))
    for edits, (history, direct), body in zip(names(doc, asked), forms(doc, asked), bodies(doc, asked)):
        name = history["id"]
        made[name] = history, body
        if name in saved["parts"] and not faults(saved["parts"][name], history, direct, asked_for(doc, edits), body):
            old[name] = saved["parts"][name]
    vague = {name for name, _ in alike(old, made)}
    return {name: answer for name, answer in old.items() if name not in vague}


def asked_for(doc, edits):
    """The steps of a design after some edits, such as `wider--taller`."""
    return steps.design(doc, edits.split("--") if edits else [])


def bodies(doc, asked):
    """Every part of a design that is asked for, for the recipe checker."""
    like = recipe.Body([])
    return [recipe.Body(asked_for(doc, name), like) for name in names(doc, asked)]


def alike(answers, made):
    """The answers without a test point that tells their part from another one, and which one. `made` has the history and the body of each."""
    for name, answer in answers.items():
        for other, (history, body) in made.items():
            if history["features"] != made[name][0]["features"] and not any(shows(body, point) for some in answer["points"].values() for point in some):
                yield name, other


def settle(options, paths):
    """The answers of some designs, by path. Those that are settled stay."""
    docs = {path: read(path) for path in paths}
    for path, (doc, asked) in docs.items():
        if not planned(asked):
            design.check(doc)
        elif wrong := design_edits.checked(path):
            raise ValueError("; ".join(wrong))
    if unknown := {*options.same_forms} - {history["id"] for known in docs.values() for history, direct in forms(*known) if direct}:
        raise ValueError(f"no edit by faces is called {', '.join(sorted(unknown))}")
    kernels, own = {}, {}
    for adapter in options.adapter:
        hello = ask(adapter, dict(op="hello"))
        if hello["status"] != "hello":
            raise ValueError(f"{adapter} is not an adapter")
        name = f"{hello['kernel']} {hello['version']}"
        if name in kernels:
            raise ValueError(f"two adapters are called {name}, and an answer could not tell them apart")
        kernels[name], own[name] = adapter, hello["kernel"]
    if len(makers(kernels)) < 2:
        raise ValueError("it takes two kernels that share no code")
    with ProcessPoolExecutor(options.jobs) as pool:
        old = dict(zip(docs, pool.map(settled, docs, *zip(*docs.values()))))
    # What is settled stays, and says it too.
    for there in old.values():
        there |= {name: signed(there[name] | dict(by_faces=there[name]["by_faces"] | dict(forms=SHOWN))) for name in options.same_forms if name in there}
    parts = [(path, k, history, direct) for path, known in docs.items() for k, (history, direct) in enumerate(forms(*known)) if history["id"] not in old[path]]
    if not parts:
        return {path: dict(format=FORMAT, design=doc["id"], parts=old[path]) for path, (doc, _) in docs.items()}
    with ProcessPoolExecutor(options.jobs) as pool, ThreadPoolExecutor(options.jobs) as threads:
        support = [[pool.submit(supported, path, k, first) for first in range(0, len(mistakes(docs[path][0], k, docs[path][1])) or 1, SHARE)]
                   for path, k, _, _ in parts]
        built = {(history["id"], name): threads.submit(ask, adapter, dict(op="replay", id=history["id"], history=history, options=dict(mesh=False, deflection=0.1)))
                 for _, _, history, _ in parts for name, adapter in kernels.items()}
        built = {key: got.result() for key, got in built.items()}
        support = [together([told_by(history["id"], share) for share in shares]) for (_, _, history, _), shares in zip(parts, support)]
    answers, trials = {path: dict(format=FORMAT, design=doc["id"], parts={}) for path, (doc, _) in docs.items()}, {}
    for (path, k, history, direct), found in zip(parts, support):
        name = history["id"]
        if found["missed"]:
            raise ValueError(f"{name}: no test point shows that it is another part if {', '.join(found['missed'])}")
        bodies = {kernel: got["body"] for kernel in kernels if (got := built[name, kernel])["status"] == "ok"}
        two = next(((a, b) for a in bodies for b in bodies if a.split()[0] != b.split()[0] and close(bodies[a], bodies[b])), None)
        if not two:
            raise ValueError(f"{name}: no two kernels make the same part: " + ", ".join(f"{kernel} {body['volume']:.9g}" for kernel, body in bodies.items()))
        # A design is one piece, without a closed hollow.
        numbers = {key: bodies[two[0]][key] for key in ("volume", "area", "bbox")} | dict(shells=1, clearance=found["clearance"])
        answers[path]["parts"][name] = numbers | dict(
            history=digest(history), evidence="agreed", kernels={}, points=found["points"])
        trials.setdefault(two, []).append((name, history, numbers | found["pairs"]))
    with tempfile.TemporaryDirectory(dir=options.work) as folder:
        judge(options, Path(folder), docs, kernels, own, answers, trials, {history["id"]: found for (_, _, history, _), found in zip(parts, support)})
    for (path, _, history, _), found in zip(parts, support):
        answers[path]["parts"][history["id"]] = signed(answers[path]["parts"][history["id"]])
        print(f"{history['id']}: {found['planted'] + len(found['impossible'])} mistakes planted, {len(found['impossible'])} make no part"
              + (f", and {len(found['instead'])} sizes are off by more than a tenth: {', '.join(found['instead'])}" if found["instead"] else ""))
    for path, known in docs.items():
        both = old[path] | answers[path]["parts"]
        answers[path]["parts"] = {name: both[name] for history, _ in forms(*known) if (name := history["id"])}
    return answers


def judge(options, folder, docs, kernels, own, answers, trials, support):
    """Each part against that of the other kernel, then what every kernel makes, by steps and by faces, and at last the mistakes. `support` is what the
    recipe checker says of each part, such as which mistakes ask for something that no kernel can make, and `own` the name of each kernel without its version."""
    pairs = {name: two for two, some in trials.items() for name, _, _ in some}
    for k, ((one, other), some) in enumerate(trials.items()):
        for name, row in unlike(options, folder, f"pair-{k}", some, kernels[one], kernels[other]).items():
            raise ValueError(f"{name}: {one} and {other} do not make the same part: {json.dumps(row)[:600]}")
    here = [(path, k, history, direct) for path, known in docs.items() for k, (history, direct) in enumerate(forms(*known)) if history["id"] in answers[path]["parts"]]
    records = [record for path, (doc, asked) in docs.items() for record in cases(doc, answers[path], asked)]
    # What each kernel makes of the edits by faces decides whether a part is settled, and is not kept.
    faces = {}
    for k, (kernel, adapter) in enumerate(kernels.items()):
        rows = judged(options, folder, f"kernel-{k}", "precision", records, adapter)
        for path, _, history, direct in here:
            answer = answers[path]["parts"][history["id"]]
            answer["kernels"][kernel] = told(rows[history["id"]])
            if direct:
                answer["by_faces"] = dict(history=digest(direct)) | (dict(forms=SHOWN) if history["id"] in options.same_forms else {})
                faces.setdefault(history["id"], {})[kernel] = told(rows[by_faces(history["id"])])
    for answer in answers.values():
        for name, part in answer["parts"].items():
            # Now with every test point. It has to be the two whose shapes were compared.
            if not {*pairs[name]} <= agreeing(part):
                raise ValueError(f"{name}: {' and '.join(pairs[name])} do not both get it right: {json.dumps(part['kernels'])[:600]}")
            # The answer rests on these two, so it names no other.
            part["kernels"] = {kernel: part["kernels"][kernel] for kernel in pairs[name]}
            made = faces.get(name, {})
            others = {kernel for kernel, got in made.items() if got in ("wrong", "close")}
            if others and not any(type(got) is dict for got in made.values()):
                if name not in options.same_forms:
                    raise ValueError(f"{name}: no kernel makes this part by faces, and one makes another. Its two forms may ask for different parts. If it was "
                                     "shown without a kernel that they ask for the same, --same-forms says so")
                if len({own[kernel] for kernel in others}) > 1:
                    raise ValueError(f"{name}: no kernel makes this part by faces, and two make another. Somebody has to look whether its two forms ask for the same part")
    plans, left, said, fewer = folder / "plans", [], {}, {}
    plans.mkdir()
    for path, k, history, _ in here:
        answer, (doc, asked) = answers[path]["parts"][history["id"]], docs[path]
        rest = less(doc, k, asked)
        for i, (what, made) in enumerate(mistakes(doc, k, asked, support[history["id"]]["instead"])):
            name = f"{history['id']}--{i}"
            said[name] = what, what in support[history["id"]]["impossible"]
            (plans / f"{name}.json").write_bytes(encode(made))
            left.append((name, case(history | dict(id=name), answer)))
            if what in rest:
                fewer[name] = rest[what]

    def unseen(left, stage, called):
        """Which of them the judge has not called wrong. One kernel makes them all. What it cannot make goes to the next one, unless it is impossible."""
        for k, adapter in enumerate(kernels.values()):
            if not left:
                break
            stand_in = shlex.join([sys.executable, "-B", str(BUILD_MISTAKE), str(plans.resolve()), adapter])
            rows = judged(options, folder, f"{stage}-{k}", "precision", left, stand_in)
            print(f"{len(rows)} {called} in a kernel: {dict(Counter(row.get('grade') or row['verdict'] for row in rows.values()))}")
            if passed := [f"{name} ({said[name][0]})" for name, row in rows.items() if row.get("grade") in ("right", "close")]:
                raise ValueError("mistakes that the judge takes for the part: " + ", ".join(passed[:20]))
            left = [(name, data) for name, data in left if rows[name].get("grade") != "wrong" and not said[name][1]]
        return left

    left = unseen(left, "mistakes", "mistakes")
    # Without a step, a later one that needs it can name another edge, or none, and then no kernel makes the part. So that one is left out as well.
    again = [(name, data) for name, data in left if name in fewer]
    for name, _ in again:
        (plans / f"{name}.json").write_bytes(encode(fewer[name]))
    seen = {name for name, _ in again} - {name for name, _ in unseen(again, "smaller", "mistakes without all that needs the step")}
    # Nobody has settled the part with another edit, or with more of the same, so it may ask for too much of a kernel. The test points show these as well.
    asks_more = lambda what: what == AMOUNT or what.endswith(ANOTHER)
    if left := [name for name, _ in left if name not in seen and not asks_more(said[name][0])]:
        raise ValueError("mistakes that no kernel makes, so the judge has not seen them: " + ", ".join(f"{name} ({said[name][0]})" for name in left[:20]))


def told(row):
    """The volume, the area and the box of a part that is right, or in a word what else came."""
    if row.get("grade") == "right":
        return {name: row["result"][name] for name in ("volume", "area", "bbox")}
    return row.get("grade") or row["verdict"]


# Files.


def written(value, depth=4, margin=""):
    """As JSON, with a line for each step's points and for each kernel."""
    if not depth or not isinstance(value, dict) or not value:
        return json.dumps(value)
    inner = ",\n".join(f"{margin} {json.dumps(name)}: {written(some, depth - 1, margin + ' ')}" for name, some in value.items())
    return f"{{\n{inner}\n{margin}}}"


def faults(answer, history, direct, asked, body):
    """What is wrong with the answer of a part, without a kernel. Whatever is in the file, it says so and does not end."""
    try:
        return amiss(answer, history, direct, asked, body)
    except Exception as error:
        return [f"it does not have the form of an answer: {type(error).__name__} {error}"]


def amiss(answer, history, direct, asked, body):
    """The same for an answer that has everything that belongs to one."""
    if not intact(answer):
        return ["the answer is not as it was settled"]
    if not fresh(answer, history, direct):
        return ["it has changed since it was settled"]
    if recipe.parting(asked, steps.history(history)) is not None:
        return ["the compiled history does not have the steps of the design"]
    if len(makers(agreeing(answer))) < 2 or answer["evidence"] != "agreed":
        return ["no two kernels agree on it"]
    if not bare(answer):
        return ["it says more than which two kernels agree"]
    if answer["shells"] != 1:
        return ["a design is one piece"]
    if not all(answer["points"].get(f["name"]) for f in history["features"]):
        return ["not every step has test points"]
    out = []
    try:
        if body.zones():
            out.append("the recipe checker does not decide it everywhere")
        near = clearance(body, answer["points"])
        if not math.isclose(near, answer["clearance"], rel_tol=1e-9):
            out.append(f"the closest test point is {near:.6g} mm from the surface")
    except ValueError as error:
        out.append(str(error))
    return out


def checked(path):
    """What is wrong with the answers of a design, without a kernel."""
    (doc, asked), answers, wrong = read(path), json.loads(kept(path).read_bytes()), []
    made, found, like = list(forms(doc, asked)), {}, recipe.Body([])
    if not ours(answers, doc) or list(answers["parts"]) != [history["id"] for history, _ in made]:
        return [f"{doc['id']}: these are not the answers of this design"]
    if planned(asked):
        found[doc["id"]] = design.history(doc), recipe.Body(asked_for(doc, None), like)
    for edits, (history, direct) in zip(names(doc, asked), made):
        name, steps_ = history["id"], asked_for(doc, edits)
        try:
            found[name] = history, recipe.Body(steps_, like)
        except ValueError as error:
            wrong.append(f"{name}: {error}")
            continue
        wrong += [f"{name}: {said}" for said in faults(answers["parts"][name], history, direct, steps_, found[name][1])]
    return wrong or [f"{name}: no test point shows that it is another part than {other}" for name, other in alike(answers["parts"], found)]


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("designs", nargs="+", type=Path, metavar="DESIGN")
    p.add_argument("--check", action="store_true", help="say whether the answers are those of the designs")
    p.add_argument("--cases", type=Path, help="write a suite with every design, before and after each edit, and each edit by faces")
    p.add_argument("--write", action="store_true", help="settle the answers and write them")
    p.add_argument("--adapter", action="append", default=[], help="of a kernel. The first one also builds the planted mistakes")
    p.add_argument("--same-forms", nargs="+", default=[], metavar="EDIT", help="such as clevis--no-oil: edits of which something else than a kernel has shown that both "
                   "forms ask for the same part. Name all of them, and not only those that a kernel gets wrong")
    p.add_argument("--cli", help="the lupabench program")
    p.add_argument("--work", type=Path, help="where to put temporary files")
    p.add_argument("--jobs", type=int, default=4)
    options = p.parse_args()
    if options.write:
        for path, answers in settle(options, options.designs).items():
            kept(path).parent.mkdir(exist_ok=True)
            kept(path).write_text(written(answers) + "\n", encoding="utf-8")
    if options.check:
        with ProcessPoolExecutor(options.jobs) as pool:
            wrong = [line for lines in pool.map(checked, options.designs) for line in lines]
        print("\n".join(wrong) or f"the answers of {len(options.designs)} designs are settled")
        if wrong:
            return 1
    if options.cases:
        found = [(*read(path), json.loads(kept(path).read_bytes())) for path in options.designs]
        records = [record for doc, asked, answers in found for record in cases(doc, answers, asked)]
        print(write_suite(options.cases, "precision", "designs", "Apache-2.0", records), "cases written")
    return 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        raise SystemExit(f"settle: {error}") from error
