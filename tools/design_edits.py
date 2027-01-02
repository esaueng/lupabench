"""The edits of real parts, for a kernel that has only the finished part: some alone, and ten in a row.

    python3 -B tools/design_edits.py designs/edits/*.json --check                         # does each plan fit its design? Without a kernel
    python3 -B tools/design_edits.py designs/edits/*.json --files FOLDER --output SUITE   # the jobs. FOLDER has a STEP file of each design
    python3 -B tools/design_edits.py designs/edits/*.json --index INDEX --output SUITE    # with the files that tools/start_files.py made and chose

`designs/edits/ID.json` is a plan: which edits of a design are asked for, and by how much. The answer after each is that of the changed design.
`tools/settle.py` settles it, and takes a plan like a design. See docs/design-edits.md."""

import argparse
from concurrent.futures import ProcessPoolExecutor
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import re

import design
import design_jobs
import step_edges
from suites import encode, write_suite

FORMAT = "lupabench.edit-plan/1"
# An edit in a row goes by its place there, because the same one can come again: `clevis--r1--r2` is the clevis after the first two. The job with all of
# them is `clevis--row`.
PLACE = re.compile(r"r[0-9]+|row")
# How far an edit can go, as a share of what the design says. Below zero it goes the other way.
FARTHEST = 2
# The design with sizes of its own can be in this folder, beside the one that has the edits.
VERSIONS = "versions"


# Plans.


def is_plan(doc):
    return type(doc) is dict and doc.get("format") == FORMAT


def place_of(path, name):
    """Where the design of this name is that a plan asks for."""
    there = [folder / f"{name}.json" for folder in (path.parent.parent, path.parent.parent / VERSIONS)]
    found = next((one for one in there if one.is_file()), None)
    if not found:
        raise design.DesignError(f"{path}: there is no design {name}")
    return found


def load(path):
    return design.read(path.read_text(encoding="utf-8"))


def read(path):
    """The design that a plan starts from, and the plan. The design has all its edits, those that are asked for as far as the plan says, and then those
    in a row, which are called `r1`, `r2` and so on."""
    plan = load(path)
    design.fields(plan, "the plan", ("format", "design", "alone", "row"), ("edits_of",))
    if plan["format"] != FORMAT or path.stem != plan["design"]:
        raise design.DesignError(f"{path} is not the plan of {plan['design']}")
    doc = load(place_of(path, plan["design"]))
    source = load(place_of(path, plan.get("edits_of", plan["design"])))
    if alike(doc) != alike(source):
        raise design.DesignError(f"{doc['id']} is not {source['id']} in another size, so it cannot have its edits")
    edits = {edit["id"]: edit for edit in source["edits"]}
    if taken := [name for name in edits if PLACE.fullmatch(name)]:
        raise design.DesignError(f"{source['id']} has an edit {taken[0]}, which is the name of a row or of a place in one")
    for one in (*design.items(plan["alone"], "alone"), *design.items(plan["row"], "the row")):
        design.fields(one, "an edit of a plan", ("edit",), ("share", "back"))
        if one["edit"] not in edits:
            raise design.DesignError(f"{source['id']} has no edit {one['edit']!r}")
    alone = {one["edit"]: made(doc, edits, one) for one in plan["alone"]}
    if len(alone) < len(plan["alone"]) or any("back" in one for one in plan["alone"]):
        raise design.DesignError("each edit alone is another one, and puts nothing back")
    row, now = [], doc
    for k, one in enumerate(plan["row"], 1):
        row.append(made(now, edits, one, doc) | dict(id=f"r{k}"))
        now = design.edited(now | dict(edits=[row[-1]]), f"r{k}")
    return doc | dict(edits=[*(edits | alone).values(), *row]), plan


def alike(doc):
    """What a design has in common with the same one in another size."""
    bare = [{name: some for name, some in step.items() if name != "covers"} for step in doc["steps"]]
    return doc["family"], [*doc["dimensions"]], doc["limits"], bare


def made(now, edits, one, first=None):
    """An edit as a plan asks for it, of the design as it is now. `first` is the one that the row starts from."""
    edit, share = edits[one["edit"]], one.get("share", 1)
    if one.get("back") is True and "share" not in one:
        return put_back(now, edit, first or now)
    if "back" in one:
        raise design.DesignError(f"{edit['id']}: back is true or not there, and has no share")
    if type(share) not in (int, float) or not 0 < abs(share) <= FARTHEST:
        raise design.DesignError(f"{edit['id']}: a share is at most {FARTHEST} either way and not zero")
    if "direct" in edit:
        return scaled(edit, share)
    if edit.get("change") or edit.get("remove") or share != 1:
        raise design.DesignError(f"{edit['id']}: nobody can do this to a finished part as the design says it")
    return dict(id=edit["id"], add=last(now, edit["add"]))


def scaled(edit, share):
    """The same edit, but each new size is only this share of the way from the old one, or beyond it, or on the other side."""
    if share == 1:
        return edit
    if edit.get("remove") or edit.get("add"):
        raise design.DesignError(f"{edit['id']}: only an edit that changes nothing but sizes can go less far or farther")
    # No expression has an exponent in it.
    share = f"{Decimal(repr(share)):f}"
    return edit | dict(change={name: f"{name} + ({share}) * (({asked}) - {name})" for name, asked in edit["change"].items()})


def last(now, steps):
    """Steps that come after all others, as they have to when there is only the finished part."""
    out, before = [], now["steps"][-1]["id"]
    for step in steps:
        out.append(step | dict(after=before))
        before = step["id"]
    return out


def put_back(now, edit, first):
    """An edit that makes again what this one has taken away, in the sizes that the part has by now."""
    gone = [step for step in first["steps"] if step["id"] in edit.get("remove", [])]
    if not gone or edit.get("change") or edit.get("add") or {step["id"] for step in gone} & {step["id"] for step in now["steps"]}:
        raise design.DesignError(f"{edit['id']}: only what this edit alone has taken away can be put back")
    return dict(id=edit["id"], add=last(now, gone))


def asked(plan):
    """The edits that lead to each part that needs an answer. That of the design itself is with the design."""
    places = [f"r{k}" for k in range(1, len(plan["row"]) + 1)]
    return [*(one["edit"] for one in plan["alone"]), *("--".join(places[:k]) for k in range(1, len(places) + 1))]


def called(one):
    """What a job calls an edit in a row."""
    return f"{one['edit']}-back" if one.get("back") else one["edit"]


# Jobs.


def live(now, name):
    """What an edit does to the finished part: to its faces, or with steps that come after all others."""
    edit, count = design.called(now, name), len(now["steps"])
    if "direct" in edit:
        return design.direct(now, name)["features"][count:]
    features = design.history(design.edited(now, name))["features"]
    new = {feature["name"] for feature in features[count:]}
    for feature in features[count:]:
        if lost := {*feature.get("of", {}).get("names", [])} - new:
            raise design.DesignError(f"edit {name}: {feature['name']} copies {min(lost)}, which a finished part does not know by its name")
    return features[count:]


def jobs(doc, plan, start, answers, file, by=None):
    """Each job of a plan by its id and task, with the STEP file of which `file` is the SHA-256. `start` is the answer of the design itself, and `by` the
    kernel that wrote the file, if that is known. A job without an answer for each step has None for its steps."""
    begin = dict(file=file, expected=design_jobs.expected(start)) | (dict(by=by) if by else {})
    answer = lambda state: design_jobs.expected(answers[f"{doc['id']}--{state}"])
    there = lambda *states: all(f"{doc['id']}--{state}" in answers for state in states)
    for one in plan["alone"]:
        name = one["edit"]
        steps = [dict(type="edit", name=name, features=live(doc, name), expected=answer(name))] if there(name) else None
        yield f"{doc['id']}--{name}", "edit", begin, steps
    if plan["row"]:
        steps, now, states = [], doc, asked(plan)[len(plan["alone"]) :]
        for one, state in zip(plan["row"], states) if there(*states) else ():
            name = state.rpartition("--")[2]
            steps.append(dict(type="edit", name=called(one), features=live(now, name), expected=answer(state)))
            now = design.edited(now, name)
        yield f"{doc['id']}--row", "row", begin, [*steps, dict(type="save"), dict(type="reopen")] if steps else None


def documents(path, chosen):
    """The jobs of a plan, each with its id, as a file has it, and its STEP file. And for those that cannot be, why not. `chosen` finds the file of a
    design, and gives its bytes and who wrote it."""
    doc, plan = read(path)
    (begins, old), (answers, older) = answered(place_of(path, doc["id"]), doc, [None]), answered(path, doc, asked(plan))
    start, old, data, by, why = begins.get(doc["id"]), old | older, None, None, "no file to start from"
    try:
        data, by = chosen(doc["id"], start) if start else (None, None)
    except NoFile as error:
        why = str(error)
    file = data and hashlib.sha256(data).hexdigest()
    made = {key: some for key, *some in jobs(doc, plan, start, answers, file, by)} if data else {}
    for key, parts in planned(doc, plan).items():
        task, begin, steps = made.get(key, (None, None, None))
        about = dict(design=doc["id"], edits_of=plan.get("edits_of", doc["id"]), family=doc["family"], task=task, steps=len(doc["steps"]))
        job = steps and encode(dict(format="lupabench.job/1", id=key, start=begin, steps=steps, parameters=about))
        lack = "an answer was settled for something else" if old & parts else "no settled answer" if parts - {*begins, *answers} else why
        yield key, job, data, None if steps else lack


def answered(path, doc, asked):
    """The answers that are beside a design or a plan, by the name of the part. And the names of those that were settled for something else than what is
    asked for now."""
    import settle
    file = path.parent / "answers" / path.name
    saved = json.loads(file.read_bytes())["parts"] if file.is_file() else {}
    there = {name: (saved[name], history, direct) for history, direct in settle.forms(doc, asked) if (name := history["id"]) in saved}
    good = {name: answer for name, (answer, history, direct) in there.items() if type(answer) is dict and settle.intact(answer) and settle.fresh(answer, history, direct)}
    return good, {*there} - {*good}


def planned(doc, plan):
    """The jobs of a plan, each with the names of the parts that need an answer."""
    alone, row = asked(plan)[: len(plan["alone"])], asked(plan)[len(plan["alone"]) :]
    name = lambda state: f"{doc['id']}--{state}"
    return {name(state): {doc["id"], name(state)} for state in alone} | ({name("row"): {doc["id"], *map(name, row)}} if row else {})


class NoFile(ValueError):
    """There is none for this design, or none that a job can start from. Then its jobs are missing, and the others are not."""


def files(folder, index):
    """Finds the file of a design in a folder: `ID.step`, or the one that an index of tools/start_files.py has chosen, as `KERNEL/ID.step`. Without a folder it
    is that beside the index."""
    report = json.loads(index.read_bytes()) if index else None
    folder = folder or index.parent / report["folder"] / "files"
    called = {k["name"]: k["called"] for k in report["kernels"]} if index else {}

    def chosen(name, answer):
        part = report["parts"].get(name) if index else None
        writer = part and part["start"]
        if index and not writer:
            return None, None
        path = folder / writer / f"{name}.step" if index else folder / f"{name}.step"
        if not path.is_file():
            raise NoFile(f"{path} is not there")
        data = path.read_bytes()
        if index and (part["answer"] != answer["digest"] or part["files"][writer]["sha256"] != hashlib.sha256(data).hexdigest()):
            raise ValueError(f"{path} is not the file that the index has for this design")
        if why := step_edges.fault(data):
            raise NoFile(f"no job can start from {path}: {why}")
        return data, called.get(writer)

    return chosen


# Does a plan make sense?


def checked(path):
    """What is wrong with a plan. It asks no kernel. Whether both forms of an edit make the same part, kernels show when the answers are settled."""
    try:
        doc, plan = read(path)
        wrong = []
        for one in plan["alone"]:
            live(doc, one["edit"])
        seen, now = {state(doc): "the design itself"}, doc
        for k, one in enumerate(plan["row"], 1):
            live(now, f"r{k}")
            now = design.edited(now, f"r{k}")
            if (key := state(now)) in seen:
                wrong.append(f"{doc['id']}: after edit {k} the part is the same as {seen[key]}, so nothing tells them apart")
            seen[key] = f"after edit {k}"
            if k > 1 and called(one) == called(plan["row"][k - 2]):
                wrong.append(f"{doc['id']}: edit {k} is the one before it again")
        return wrong
    except (ValueError, OSError) as error:
        return [f"{path.stem}: {error}"]


def state(doc):
    """What tells one size of a design from another: what its steps do, in any order. A dimension that no step has any more changes nothing."""
    return frozenset(json.dumps(rounded(feature), sort_keys=True) for feature in design.history(doc)["features"])


def rounded(some):
    """The same with each number to a millionth, so that two ways to the same size give the same one."""
    if type(some) is dict:
        return {name: rounded(one) for name, one in some.items()}
    if type(some) in (list, tuple):
        return [rounded(one) for one in some]
    return round(some, 6) + 0.0 if type(some) in (int, float) else some


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("plans", nargs="+", type=Path, metavar="PLAN")
    p.add_argument("--check", action="store_true", help="say whether each plan fits its design")
    p.add_argument("--files", type=Path, help="a folder with a STEP file for each design, or with one for each kernel if there is an index")
    p.add_argument("--index", type=Path, help="the start-files.json of tools/start_files.py. It says which kernel's file to take, and where they are")
    p.add_argument("--output", type=Path, help="where to write the jobs")
    p.add_argument("--jobs", type=int, default=4)
    options = p.parse_args()
    if options.check:
        with ProcessPoolExecutor(options.jobs) as pool:
            wrong = [line for lines in pool.map(checked, options.plans) for line in lines]
        print("\n".join(wrong) or f"the plans of {len(options.plans)} designs fit")
        if wrong:
            return 1
    if options.output:
        if not (options.files or options.index):
            p.error("--output takes --files or --index")
        found = [one for path in options.plans for one in documents(path, files(options.files, options.index))]
        missing = [(key, why) for key, _, _, why in found if why]
        print(write_suite(options.output, "job", "designs", "Apache-2.0", [(key, job, data) for key, job, data, why in found if not why]), "jobs written")
        # They are not failed, but they count.
        print("\n".join([f"{len(missing)} jobs are missing", *(f"{key}: {why}" for key, why in missing)]))
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError) as error:
        raise SystemExit(f"design_edits: {error}") from error
