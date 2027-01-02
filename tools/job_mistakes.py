"""Plant mistakes in jobs, whose parts a kernel edits live, and see whether the judge finds the step.

`run` copies generated jobs, plants one mistake at one step of each copy and judges the copies. `answer` is the
adapter in between. It has the kernel do something else than it was asked for, or changes what comes back. The
judge is not told. A mistake counts as caught when the job ends at that very step, with the part graded `wrong`,
and the report gives that step. The same job without the mistake has to be right to its end, or the catch proves
nothing. The set `jobs` has every kind of mistake, and `ten-edits` has one at each step of a long job.

tools/mistakes.py does the same with parts that are built in one go."""

import argparse
import copy
import itertools
import json
import math
import random
import re
import subprocess
import sys
from pathlib import Path

from mistakes import FAULTS, PARTS, PUBLISHED, SIZED, failures, publish, smallest, spoil

FORMAT = "lupabench.job-mistakes/1"
NAME = "jobs"
ALWAYS = {
    "edit-not-done": "An edit not done, but called done",
    "half-way": "An edit done by half, or the other way",
    "other-edit": "Another edit than the one asked for",
    "half-done": "Only the first of two features of an edit done",
    "refused-but-done": "A refused edit that changed the part",
    "refused-hidden": "The same, with the numbers from before",
    "impossible-done": "An impossible edit called done",
    "cancelled-but-done": "A cancelled edit that left a part of its work",
    "older-part": "After a refusal, a cancel or a file: the part from before the last edit",
    "wrong-file": "A saved file with another part",
    "changed-by-saving": "The right file, and a part that saving it has changed",
    "mirrored": "The part mirrored",
    "mesh-gap": "A mesh with a triangle missing",
    "mesh-turned": "A mesh with a triangle turned",
    "mesh-face": "A mesh with a face missing",
}
SIZES = {
    "moved": "Moved too far or not far enough, by a share of its width",
    "resized": "A new size that is too large or too small, by a share of it",
    "loose-piece": "A loose piece, by a share of the volume",
    "bubble": "A closed void, by a share of the volume",
    "wrong-volume": "The right part with a wrong volume",
    "wrong-area": "The right part with a wrong area",
}
# The other set has one mistake at each step of a job of ten edits. Which one depends on what the step is.
LONG = "ten-edits"
STEPS = {f"step-{k}": f"Edit {k}" for k in range(1, 11)} | {"step-11": "The file is saved", "step-12": "The file is read back"}
AT_STEP = dict(
    edit=("edit-not-done", "half-way", "other-edit", "half-done"), save=("wrong-file", "changed-by-saving"), reopen=("older-part",)
)
# Jobs to choose from. The same for every run, so that a short run plants a part of what a long one does.
GROUPS = 1000
# A thin part has no room for a void, and the kernel may refuse what is planted.
SPARE = {"bubble": 3}


def answer(plans, adapter):
    """The adapter in between. It passes one job on, request by request."""
    kernel = subprocess.Popen(adapter, stdin=subprocess.PIPE, stdout=subprocess.PIPE)

    def ask(query):
        kernel.stdin.write(json.dumps(query).encode() + b"\n")
        kernel.stdin.flush()
        line = kernel.stdout.readline()
        if not line:
            sys.exit(kernel.wait() or 1)
        return json.loads(line)

    def say(reply):
        print(json.dumps(reply), flush=True)

    plan, count, known, planted = {}, -1, None, False
    for line in sys.stdin:
        query = json.loads(line)
        does, form = query["op"], {"protocol": query["protocol"]}
        if does in ("open", "edit", "export"):
            if count < 0 and does == "open":
                plan = json.loads((Path(plans) / f"{query['id']}.json").read_bytes())
            count += 1
            older = dict(form, op="open", id="older", files=[str(Path(plans) / f"{plan.get('id')}.older.step")])
            # A wrong number stays with the part until the job ends. Everything else happens once.
            lasting = plan.get("spoil", {}).keys() & {"volume", "area"}
            planted = count == plan.get("at") or bool(lasting) and count > plan["at"]
            if count == plan.get("keep"):
                kept = ask(dict(form, op="export", file=older["files"][0]))
                if kept["status"] != "done":
                    sys.exit(f"the part before was not saved: {kept}")
        if does == "measure":
            reply = ask(query)
            if reply["status"] == "ok" and planted:
                body = reply["body"]
                if plan.get("hidden"):
                    reply["body"] = dict(known, mesh=body["mesh"])
                elif not spoil(body, plan.get("spoil", {})):
                    reply = dict(form, status="refused", stage="wrapper", reason="no room for the mistake")
            elif reply["status"] == "ok":
                known = {k: v for k, v in reply["body"].items() if k != "mesh"}
        elif does == "edit":
            # What is slow is never done. Whether a kernel hears a cancel is not the question here.
            slow = count == plan["slow"]
            if slow:
                sys.stdin.readline()
            if planted and "instead" in plan:
                reply = dict(form, status="done", ms=0.0)
                if plan.get("older"):
                    reply = ask(older)
                if plan["instead"]:
                    reply = ask(dict(query, history=dict(query["history"], features=plan["instead"])))
                # When the kernel does not do that, there is no mistake to catch.
                if reply["status"] == "done":
                    reply = dict(form, status=plan["say"], ms=0.0, stage="wrapper", by="kernel", reason="planted")
                else:
                    reply = dict(form, status="refused", stage="wrapper", reason=f"not planted: {reply}")
            else:
                reply = dict(form, status="cancelled") if slow else ask(query)
        else:
            if planted and plan.get("older"):
                # Whether it opens a file or saves one, it takes the older part.
                reply = ask(older)
                if does == "export":
                    reply = ask(query)
            elif planted and plan.get("instead"):
                change = dict(form, op="edit", history=dict(plan["history"], features=plan["instead"]))
                # Another part in the file, or the right one there and another one here.
                first, second = (query, change) if plan.get("late") else (change, query)
                replies = {id(asked): ask(asked) for asked in (first, second)}
                reply = replies[id(query)]
                if replies[id(change)]["status"] != "done":
                    reply = dict(form, status="refused", stage="wrapper", reason=f"not planted: {replies[id(change)]}")
            else:
                reply = ask(query)
        if does == "hello":
            # Another name than the reader's, which may be the same program.
            reply["kernel"] = "Planted mistakes"
        say(reply)
    kernel.stdin.close()
    sys.exit(kernel.wait())


# Planting.


def places(steps):
    """The number of the request that carries out each step. Before a cancel the part is saved."""
    numbers, count = [], -1
    for step, _ in steps:
        count += 2 if step["type"] == "cancel" else 1
        numbers.append(count)
    return numbers


def size_of(name, shape):
    """What an edit of that name moves or gives another size, afterwards."""
    if name == "level":
        return shape.high
    if name == "stretch":
        return shape.x1 - shape.x0
    if name == "taller":
        return shape.boss[3] - shape.high
    if name == "deeper":
        return shape.high - shape.pocket[4]
    return 2 * (shape.hole if name == "aside" else shape.boss)[2]


def amiss(step, part, share):
    """The same edit with another amount, off by a share of the size of what it changes."""
    (feature,) = features = copy.deepcopy(step["features"])
    for key in ("radius", "distance"):
        if key in feature:
            feature[key] *= 1 + share
            return features
    by = feature["by"]
    off = share * size_of(step["name"], part.shape) / math.hypot(*by)
    feature["by"] = [(1 + off) * x for x in by]
    return features


def half_way(step, before, back):
    """The same edit by half, or the other way."""
    (feature,) = features = copy.deepcopy(step["features"])
    if "by" in feature:
        feature["by"] = [x * (-1 if back else 0.5) for x in feature["by"]]
        return features
    shape, name = before.shape, step["name"]
    old = dict(
        wider=shape.hole and shape.hole[2],
        bolts=shape.ring and shape.ring[2],
        stouter=shape.boss and shape.boss[2],
        rounder=shape.corner,
        rolling=shape.pocket and shape.pocket[5],
        rebevel=shape.bevel,
    )[name]
    key = "distance" if name == "rebevel" else "radius"
    feature[key] = old * old / feature[key] if back else (old + feature[key]) / 2
    return features


# Edits that have an amount: of what is moved sideways, and of what gets another size.
MOVES = ("aside", "shift")
RESIZES = ("wider", "bolts", "stouter", "rounder", "rolling", "rebevel", "level", "stretch", "taller", "deeper")


def plant(steps, place, mistake, size, rng, only=None):
    """What `answer` has to do for this mistake and the step where it shows, or None when a job has no such step.
    With `only` an edit is spoiled only at that step."""
    import jobs

    kinds = [step["type"] for step, _ in steps]
    if mistake in STEPS:
        k = int(mistake.removeprefix("step-"))
        ways = AT_STEP[kinds[k]]
        return next(filter(None, (plant(steps, place, way, size, rng, k) for way in rng.sample(ways, len(ways)))), None)
    names = [step.get("name") for step, _ in steps]
    at = places(steps)
    edited = [k for k, kind in enumerate(kinds) if kind == "edit" and (only is None or k == only or kinds[only] != "edit")]

    def one(found):
        found = list(found)
        return rng.choice(found) if found else None

    def others(k):
        """Other edits that the part has room for before step k, of the same kind if there are any."""
        before = steps[k - 1][1].shape
        found = jobs.edits(*place, before)
        found = {name: edit[0] for name, edit in found.items() if name != names[k]}
        alike = [f for f in found.values() if steps[k][0].get("features", [{}])[0].get("type") == f[0]["type"]]
        return alike or list(found.values())

    def plan(k, **more):
        return k, dict(more, at=at[k])

    if mistake == "edit-not-done":
        return plan(one(edited), instead=[], say="done")
    if mistake == "half-way":
        k = one(k for k in edited if names[k] in MOVES + RESIZES)
        return k and plan(k, instead=half_way(steps[k][0], steps[k - 1][1], rng.random() < 0.5), say="done")
    if mistake == "other-edit":
        k = one(edited)
        return plan(k, instead=rng.choice(others(k)), say="done")
    if mistake == "half-done":
        k = one(k for k in edited if len(steps[k][0]["features"]) > 1)
        return k and plan(k, instead=steps[k][0]["features"][:1], say="done")
    if mistake in ("refused-but-done", "refused-hidden", "impossible-done"):
        k = kinds.index("refuse")
        # The step after it has the possible twin.
        twin = steps[k + 1][0]["features"]
        if mistake == "impossible-done":
            return plan(k, instead=rng.choice(([], twin)), say="done")
        return plan(k, instead=twin[: rng.randint(1, len(twin))], say="refused", hidden=mistake == "refused-hidden")
    if mistake == "cancelled-but-done":
        k = kinds.index("cancel")
        speck, grid = copy.deepcopy(steps[k][0]["features"])
        for along, count in zip(grid["along"], rng.choice(((1, 1), (3, 1), (4, 4)))):
            along["count"] = count
        grid["along"] = [along for along in grid["along"] if along["count"] > 1]
        return plan(k, instead=[speck] + [grid] * bool(grid["along"]), say="cancelled")
    if mistake == "changed-by-saving":
        k = one(k for k, kind in enumerate(kinds) if kind == "save")
        return plan(k, instead=rng.choice(others(k)), late=True)
    if mistake in ("older-part", "wrong-file"):
        wanted = ("save",) if mistake == "wrong-file" else ("refuse", "cancel", "reopen")
        later = [k for k, kind in enumerate(kinds) if kind in wanted]
        # The part from before the last edit.
        older = one(k for k in later if any(e < k for e in edited))
        if mistake == "wrong-file" and rng.random() < 0.5:
            k = one(later)
            return plan(k, instead=rng.choice(others(k)))
        if older is None:
            return None
        last = max(e for e in edited if e < older)
        say = dict(refuse="refused", cancel="cancelled").get(kinds[older])
        said = dict(instead=[], say=say) if say else {}
        return plan(older, older=True, keep=at[last], **said)
    if mistake in ("moved", "resized"):
        k = one(k for k in edited if names[k] in (MOVES if mistake == "moved" else RESIZES))
        return k and plan(k, instead=amiss(steps[k][0], steps[k][1], rng.choice((-1, 1)) * size), say="done")
    # What is wrong with the answer about a part. Saved files are read by another program.
    k = one(k for k, kind in enumerate(kinds) if kind != "save")
    if mistake == "mirrored":
        # A disc is lopsided along its axis only, and a block with something on one side of it along the first.
        shape = steps[k][1].shape
        if not (shape.boss if shape.disc else shape.hole or shape.other or shape.boss or shape.post):
            return None
        # Variants of one design have their axes in another order.
        return plan(k, spoil=dict(mirror=[((2 if shape.disc else 0) + place[1] % 3) % 3]))
    if mistake in ("loose-piece", "bubble"):
        spots = [[rng.random() for _ in range(3)] for _ in range(20)]
        return plan(k, spoil=dict(piece=dict(share=size, spots=spots, solid=mistake == "loose-piece")))
    if mistake in FAULTS:
        # The judge then asks for very fine meshes. Large discs are left out, because the kernel has to make those without a fold.
        if place[1] == 2 and steps[k][1].shape.disc:
            return None
        return plan(k, spoil={mistake.removeprefix("wrong-"): rng.choice((-1, 1)) * size})
    return plan(k, spoil=dict(mesh=mistake.removeprefix("mesh-"), where=rng.random()))


def source(name):
    """How the ids of the jobs of a set begin, their families, and what tells their steps."""
    import jobs
    import ten_edits

    return (ten_edits.KIND, ten_edits.FAMILIES, ten_edits.story) if name == LONG else ("job", jobs.FAMILIES, jobs.story)


def pool(name=NAME):
    """Development jobs in an order that mixes their families: the group, the family and the variant."""
    from intelligence import holdout

    kind, families, _ = source(name)
    # Variants of a group are alike, so the first ones of all groups come first.
    for variant in range(4):
        for i in range(GROUPS):
            family = families[i % len(families)]
            group = f"{kind}-{family}-1-{i:08d}"
            if not holdout(group):
                yield group, family, (variant + i // len(families)) % 4


def run(options, published, name=NAME):
    """Counts for every mistake and size: planted, caught, and families that hid it. `none` is the jobs themselves."""
    import jobs
    import suites
    from intelligence import holdout

    folder, tell = options.output / name, source(name)[2]
    plans = folder / "plans"
    plans.mkdir(parents=True)
    records, entries, used = [], {}, {}

    def add(what, size, job, plan, k):
        group, family, variant = job
        stem = f"{what}-{size:g}-{group}-{variant}".replace(".", "p")
        key = next(key for n in itertools.count() if not holdout(key := f"{stem}-{n}"))
        document, file = jobs.case(key, group, family, variant, tell)
        steps = tell(group, family, variant)[0]
        slow = next((n for n, (step, _) in zip(places(steps), steps) if step["type"] == "cancel"), None)
        history = dict(format="lupabench.history/3", id=key)
        plan = dict(plan, id=key, slow=slow, history=history)
        (plans / f"{key}.json").write_bytes(suites.encode(plan))
        records.append((key, suites.encode(document), file))
        entries.setdefault((what, size), []).append((key, job, k, len(steps)))

    for mistake in (m for m in options.mistakes if (m in STEPS) == (name == LONG)):
        sizes = (0,)
        if mistake in SIZED:
            kept = {SIZED[mistake][0], published.get(name, {}).get(mistake)} - {None}
            sizes = SIZED[mistake][1] if options.every_size else sorted(kept, reverse=True)
        for size in sizes:
            wanted = math.ceil(options.parts * SPARE.get(mistake, 1.25))
            for job in pool(name):
                group, family, variant = job
                steps = tell(*job)[0]
                rng = random.Random(f"{mistake} {size} {group} {variant}")
                found = plant(steps, (group, variant), mistake, size, rng)
                if found:
                    used[job] = True
                    add(mistake, size, job, found[1], found[0])
                    if len(entries[mistake, size]) == wanted:
                        break
            else:
                raise ValueError(f"{mistake} was planted in {len(entries.get((mistake, size), []))} jobs")
    for job in used:
        add("none", 0, job, {}, None)

    suites.write_suite(folder / "suite", "job", FORMAT, "Apache-2.0", records)
    adapter = [str(a) for a in (sys.executable, "-E", __file__, "answer", plans, options.adapter)]
    if any(len(a.split()) != 1 for a in adapter):
        raise ValueError("a path to an adapter cannot have spaces")
    command = [options.cli, "run", "--suite", folder / "suite", "--output", folder / "run"]
    command += ["--adapter", " ".join(adapter), "--reference-adapter", options.adapter, "--jobs", str(options.jobs)]
    subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
    ledger = json.loads((folder / "run/ledger.json").read_bytes())
    return tally(entries, {row["id"]: row for row in ledger["rows"]}, options.parts)


def noticed(mistake, row, k, steps):
    """Whether a job without a mistake is right to its end, and another one wrong at its step for the right reason."""
    ran = row["steps"]
    right = [step["verdict"] in ("match", "match-loose") and step.get("grade") == "right" for step in ran]
    if mistake == "none":
        return len(ran) == steps and all(right)
    # A part that was only close before tells that the job went wrong somewhere else.
    if not all(right[:k]):
        return False
    if mistake in FAULTS:
        # So small a mistake need not be graded `wrong` at once. The job goes on then, and the number stays wrong.
        now = ran[k : k + 1]
        return row.get("fault") == FAULTS[mistake] and bool(now) and now[0]["grade"] != "right"
    told = (row.get("cause") or "").startswith(f"step {k} " if k else "start, ")
    return told and len(ran) == k + 1 and ran[k]["verdict"] == "mismatch" and row.get("grade") == "wrong"


def tally(entries, rows, parts):
    clean = {job for key, job, k, steps in entries["none", 0] if noticed("none", rows[key], k, steps)}
    counts = {}

    def happened(key, job, k, steps):
        """What the kernel does not do is not planted. The adapter in between says so, or the kernel never comes back."""
        row = rows[key]
        said, ended = row.get("reason") or "", [step["verdict"] for step in row["steps"][k : k + 1]]
        return "not planted" not in said and "no room" not in said and ended not in (["timeout"], ["crash"])

    for (mistake, size), planted in entries.items():
        made = planted if mistake == "none" else [e for e in planted if happened(*e)]
        if mistake != "none":
            made = [e for e in made if e[1] in clean][:parts]
            if len(made) < parts:
                raise ValueError(f"{mistake} fits in only {len(made)} jobs")
        missed = [e for e in made if not noticed(mistake, rows[e[0]], *e[2:])]
        entry = dict(size=size, planted=len(made), caught=len(made) - len(missed))
        entry["missed"] = sorted({f"{e[1][1]}: {rows[e[0]].get('cause') or rows[e[0]]['verdict']}" for e in missed})
        counts.setdefault(mistake, []).append(entry)
    return counts


def markdown(counts):
    lines = ["| Mistake | Must be caught | Caught |", "|---|---|---|"]
    for mistake, text in {**ALWAYS, **SIZES}.items():
        if entries := counts.get(mistake):
            best = smallest(entries)
            worst = max(entries, key=lambda e: e["size"])
            must = f"from {SIZED[mistake][0]:.5%}" if mistake in SIZED else "always"
            got = f"{worst['caught']} of {worst['planted']}" if best is None else f"from {best:.5%}" if best else "all"
            lines.append(f"| {text} | {must} | {got} |")
    return re.sub(r"\.?0+%", "%", "\n".join(lines))


def markdown_by_step(counts):
    lines = ["| One mistake in a job of ten edits, when | Jobs | The report gives that step |", "|---|---:|---:|"]
    lines += [f"| {text} | {n['planted']} | {n['caught']} |" for step, text in STEPS.items() for n in counts.get(step, [])]
    return "\n".join(lines)


def tables(counts):
    return "\n\n".join(markdown_by_step(n) if name == LONG else markdown(n) for name, n in counts.items())


def main():
    p = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    every = (*ALWAYS, *SIZES, *STEPS)
    commands = p.add_subparsers(dest="command", required=True)
    r = commands.add_parser("run", help="plant, judge and count")
    r.add_argument("--cli", type=Path, required=True)
    r.add_argument("--adapter", type=Path, required=True, help="a kernel that does jobs right. It reads the files as well")
    r.add_argument("--output", type=Path, required=True)
    r.add_argument("--sets", nargs="+", choices=[NAME, LONG], default=[NAME, LONG])
    r.add_argument("--mistakes", nargs="+", choices=every, default=every)
    r.add_argument("--parts", type=int, default=50, help="jobs for each mistake and size")
    r.add_argument("--every-size", action="store_true")
    r.add_argument("--jobs", type=int, default=4)
    r = commands.add_parser("publish", help="turn full counts into the limits to hold")
    r.add_argument("counts", type=Path)
    options = p.parse_args()

    limits = json.loads(PUBLISHED.read_bytes())
    if options.command == "publish":
        counts = json.loads(options.counts.read_bytes())["sets"]
        limits["sets"] = publish(counts, limits["sets"])
        PUBLISHED.write_text(json.dumps(limits, indent=2, sort_keys=True) + "\n")
        print(tables(counts))
        return 0
    for name in ("cli", "adapter", "output"):
        setattr(options, name, getattr(options, name).resolve())
    wanted = [name for name in options.sets if any((m in STEPS) == (name == LONG) for m in options.mistakes)]
    counts = {name: run(options, limits["sets"], name) for name in wanted}
    (options.output / "counts.json").write_text(json.dumps(dict(format=FORMAT, sets=counts), indent=1) + "\n")
    print(tables(counts))
    # A job that the kernel itself gets wrong is left out, but such jobs have to stay rare.
    found = [line for line in failures(counts, limits["sets"]) if ": none " not in line]
    for name, entries in counts.items():
        if entries["none"][0]["caught"] < 0.95 * entries["none"][0]["planted"]:
            found.append(f"{name}: too few jobs were right without a mistake. counts.json has their names")
    for line in found:
        print("missed: " + line, file=sys.stderr)
    return 1 if found else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["answer"]:
        answer(sys.argv[2], sys.argv[3:])
    else:
        sys.exit(main())
