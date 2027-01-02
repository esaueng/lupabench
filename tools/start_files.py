"""STEP files for jobs to start from: every kernel that builds a part saves it, and every other kernel reads the file.

    python3 -B tools/start_files.py designs/*.json --cli target/release/lupabench --kernel ONE ADAPTER --kernel OTHER ADAPTER --output FOLDER
    python3 -B tools/start_files.py designs/*.json --check INDEX [--files FOLDER]    # does an index still belong to the designs? Without a kernel

Only another kernel can show that a file holds the part. The one that wrote it may read its own mistake back as right, so what it finds
in its own file is marked and never counts. `tools/kernel.py files` builds the kernels and calls this. See docs/start-files.md."""

import argparse
from collections import Counter, namedtuple
from concurrent.futures import ThreadPoolExecutor
from datetime import date
import hashlib
import json
from pathlib import Path
import re
import shutil
import subprocess
import sys

import design
import design_jobs
import settle
import step_edges
from campaign import fingerprint, sha
from compare import listed, percent, quietly, table
from suites import encode, write_suite
from trial import same, saved, talk
from webassembly import used

FORMAT = "lupabench.start-files/1"
# What a kernel gets for one request, in seconds.
PATIENCE = 300
# So many files and parts are named in the report. The index has all.
NAMED = 40
RIGHT, UNSAVED = "right", "not saved"
# What the other kernels make of a file. A job can start from the first two.
STATES = dict(
    good="every other kernel finds the part in it",
    usable="some other kernel finds the part in it, and another one does not",
    disputed="no other kernel finds the part in it",
    broken="its faces do not fit together",
)
USABLE = ("good", "usable")
SOUND = (*USABLE, "disputed")

# What a kernel has to offer, of the requests of a job.
NEEDED = ("open", "edit", "measure", "export")

# `called` is what the adapter says, and `name` what it goes by here. `able` is whether it offers all of that.
Kernel = namedtuple("Kernel", "name adapter called version able")


# Running.


def finished(folder, manifest, patience):
    """Whether this folder has a whole run of these cases, with as much time for each request."""
    # The summary is the last thing that a run writes.
    if not (folder / "summary.md").exists():
        return False
    asked = json.loads((folder / "ledger.json").read_bytes())["run"]["experiment"]
    return (asked["manifest"], asked["timeout_ms"]) == (manifest, patience)


def ran(options, suite, kernel, reader, folder):
    """The rows of one run by case. A run is kept, unless it was of other cases: a file that was not there the last time makes another suite."""
    if not finished(folder, sha(suite / "manifest.json"), 1000 * options.patience):
        shutil.rmtree(folder, ignore_errors=True)
        folder.parent.mkdir(parents=True, exist_ok=True)
        print(f"{folder.parent.name}: {kernel.name}", file=sys.stderr)
        command = [options.cli, "run", "--suite", suite, "--split", "all", "--adapter", kernel.adapter, "--jobs", str(options.jobs)]
        command += ["--timeout-ms", str(1000 * options.patience), "--output", folder]
        quietly(command + (["--reference-adapter", reader.adapter] if reader else []), folder.with_suffix(".log"))
    return {row["id"]: row for row in json.loads((folder / "ledger.json").read_bytes())["rows"]}


def found(row):
    """What a kernel made of a part: right, or what it was instead."""
    if row["verdict"] in ("match", "match-loose"):
        return RIGHT if row.get("grade") in (None, RIGHT) else "only close"
    return ": ".join(filter(None, (row["verdict"], row.get("cause"))))


def key(part, writer):
    return f"{part}--by-{writer}"


def jobs(files, answers, kernels):
    """A job for each file, which has to be read and no more."""
    for (part, name), path in files.items():
        data, writer = path.read_bytes(), next(k for k in kernels if k.name == name)
        start = dict(file=hashlib.sha256(data).hexdigest(), by=writer.called, expected=design_jobs.expected(answers[part]))
        job = dict(format="lupabench.job/1", id=key(part, name), start=start, steps=[], parameters=dict(design=part, task="read", writer=name))
        yield job["id"], encode(job), data


# Sorting the files.


def state(fault, readers):
    """What a file is good for. `readers` has what each kernel of another kind found in it."""
    if fault:
        return "broken"
    right = [what == RIGHT for what in readers.values()]
    return "good" if all(right) else "usable" if any(right) else "disputed"


def choose(parts, kind):
    """Choose the file that the jobs of each part start from, before any of them runs. It is one of the kernel whose files were taken least often
    so far. Two versions of a kernel, which are of one `kind`, share its turns. Between equals the name of the part decides, as a coin would, so
    that no kernel gets the same version of every design. A file that one of the others cannot read is as good as any: that one has failed the
    job then."""
    taken, turns = Counter(), Counter()
    for part in sorted(parts):
        ready = [name for name, file in parts[part]["files"].items() if file["state"] in USABLE]
        first = min(ready, key=lambda name: (turns[kind[name]], taken[name], hashlib.sha256(f"{part} {name}".encode()).digest()), default=None)
        parts[part]["start"] = first
        if first:
            taken[first] += 1
            turns[kind[first]] += 1


# Saying it.


def count(parts, name, *states):
    return sum(part["files"].get(name, {}).get("state") in states for part in parts.values())


def readings(parts, reader, writer, *states):
    """What a kernel found in the files of another one that are in one of these states, or in its own."""
    files = [part["files"][writer] for part in parts.values() if writer in part["files"]]
    return [file["read"][reader] for file in files if file["state"] in states]


def confirmed(parts, reader, writer, own):
    """What a kernel found in the files of another one in which a third one finds the part. `own` has the names that are the same kernel as each."""
    files = [part["files"][writer] for part in parts.values() if writer in part["files"]]
    third = lambda file: any(what == RIGHT for name, what in file["read"].items() if name not in (*own[reader], *own[writer]))
    return [file["read"][reader] for file in files if file["state"] in USABLE and third(file)]


def written(report):
    names, parts = [k["name"] for k in report["kernels"]], report["parts"]
    rows = [["Files from", "Parts built right", "Saved", *(state.capitalize() for state in STATES), "Jobs start from"]]
    for name in names:
        # Those that it did not build right are under `none` with the reason.
        built = sum(name in part["files"] or part["none"][name] == UNSAVED for part in parts.values())
        rows.append([name, built, count(parts, name, *STATES), *(count(parts, name, state) for state in STATES), sum(part["start"] == name for part in parts.values())])
    # Two versions of a kernel are not two kernels here.
    kind = {k["name"]: k["same"][0] for k in report["kernels"]}
    ready = Counter(len({kind[name] for name, file in part["files"].items() if file["state"] in USABLE}) for part in parts.values())
    many = lambda n: f"{n} kernels" if n > 1 else "one kernel alone" if n else "no kernel"
    choice = [["A job could start from the files of", "Parts"], *([many(n), ready[n]] for n in sorted(ready, reverse=True))]
    return [*table(*rows, right=len(rows[0]) - 1), *(f"- **{state.capitalize()}:** {what}." for state, what in STATES.items()), "", *table(*choice, right=1)]


def read(report):
    """Who reads whose files. What a kernel finds in its own is marked, and is not in the last column. That one has only files that a third kernel
    finds the part in, so nobody is blamed for a file that may be at fault, or praised for one that nobody else can read."""
    kernels, parts, same = report["kernels"], report["parts"], {k["name"]: k["same"] for k in report["kernels"]}
    right = lambda some: sum(one == RIGHT for one in some)
    share = lambda some: f"{right(some):,} of {len(some):,}" if some else "–"
    rows = [["Read by", *(f"Files from {k['name']}" for k in kernels), "Of those of others that a third kernel reads"]]
    for reader in kernels:
        seen = lambda writer, *states: readings(parts, reader["name"], writer["name"], *states)
        own = {k["name"]: " ¹" for k in kernels if k["name"] in reader["same"]}
        cells = [(share(seen(k, *SOUND)), own.get(k["name"], "")) for k in kernels]
        others = [one for k in kernels if k["name"] not in own for one in confirmed(parts, reader["name"], k["name"], same)]
        total = f"{share(others)} ({percent(right(others) / len(others))})" if others else "–"
        rows.append([reader["name"], *(cell + (mark if cell != "–" else "") for cell, mark in cells), total])
    notes = ["¹ It reads files of its own. That proves nothing, so they are not in the last column."]
    if broken := sum(count(parts, k["name"], "broken") for k in kernels):
        notes.append(f"Broken files are not in this table: {broken}.")
    return [*table(*rows, right=len(kernels) + 1), " ".join(notes), ""]


def trouble(report):
    """The files that not every other kernel can read, and the parts without a file."""
    own = {k["name"]: k["same"] for k in report["kernels"]}
    lines, rows = [], [["Part", "File from", "It is", "Why"]]
    for name, part in report["parts"].items():
        for writer, file in part["files"].items():
            if file["state"] != "good":
                why = [f"{reader}: {what}" for reader, what in file["read"].items() if what != RIGHT and writer not in own[reader]]
                rows.append([name, writer, file["state"], re.sub(r"[|`\s]+", " ", file.get("fault") or "; ".join(why))[:160]])
    if len(rows) > 1:
        lines += ["### Files that are not good", "", *table(*rows[: NAMED + 1])]
        if len(rows) > NAMED + 1:
            lines += [f"The index names {len(rows) - 1 - NAMED} more.", ""]
    for some, what in (
        ([name for name, part in report["parts"].items() if not part["start"]], "Parts without a file that a job could start from. Their jobs are missing"),
        (report["unsettled"], "Parts without a settled answer. Nobody can say what a file of theirs should hold"),
    ):
        if some:
            more = f", and {len(some) - NAMED} more" if len(some) > NAMED else ""
            lines += [f"{what} ({len(some)}): {', '.join(f'`{name}`' for name in some[:NAMED])}{more}.", ""]
    return lines


def markdown(report):
    versions = listed([f"{k['name']} ({k['called']} {k['version']})" for k in report["kernels"]])
    lines = [f"**STEP files** of {report['day']} from {versions}, for {len(report['parts'])} parts with a settled answer.", ""]
    if report["idle"]:
        lines += [f"The adapter of {listed(report['idle'])} takes no jobs or saves no files, so there is nothing else to report for it.", ""]
    return "\n".join([*lines, *written(report), *read(report), *trouble(report)])


# All of it.


def hello(name, adapter):
    adapter = Path(adapter).resolve()
    said = next(iter(talk(adapter, dict(op="hello"))), {})
    if said.get("status") != "hello" or not said["kernel"].split():
        # Better no files than some that lack a kernel that somebody asked for. Nothing has run yet.
        raise ValueError(f"{adapter} does not say hello, so it is no adapter")
    if not re.fullmatch(r"[a-z0-9]+(-[a-z0-9]+)*", name):
        raise ValueError(f"{name}: a name has small letters, digits and single hyphens")
    return Kernel(name, adapter, said["kernel"], said["version"], set(NEEDED) <= {*said.get("jobs", [])})


def settled(paths):
    """The designs, and the answers of those that have one."""
    designs, answers = {}, {}
    for path in paths:
        doc = design.read(path.read_text(encoding="utf-8"))
        if doc["id"] in designs:
            raise ValueError(f"{doc['id']} is there twice")
        designs[doc["id"]], beside = doc, path.parent / "answers" / path.name
        answer = json.loads(beside.read_bytes())["parts"].get(doc["id"]) if beside.is_file() else None
        if answer and not settle.intact(answer):
            raise ValueError(f"{beside} is not as it was settled")
        if answer and answer["history"] != settle.digest(design.history(doc)):
            raise ValueError(f"{beside} was settled for another version of the design")
        if answer:
            answers[doc["id"]] = answer
    return designs, answers


def kept(k, doc, path):
    """Have a kernel save a part, unless it has. A file gets its name last, so one that is there is whole."""
    fresh = path.with_suffix(".new")
    if not path.exists() and saved(k, doc, fresh):
        fresh.rename(path)
    return path.exists()


def write(options, kernels, designs, built, folder):
    """Have every kernel save the parts that it builds right. This gives the files by part and kernel, and why there is none for the others."""
    files, none = {}, {part: {} for part in designs}
    asked = [(k, part, found(row)) for k in kernels for part, row in built[k.name].items()]
    for k in kernels:
        (folder / k.name).mkdir(parents=True, exist_ok=True)
    save = lambda one: one[2] == RIGHT and kept(one[0], designs[one[1]], folder / one[0].name / f"{one[1]}.step")
    with ThreadPoolExecutor(max_workers=options.jobs) as pool:
        for (k, part, what), done in zip(asked, pool.map(save, asked), strict=True):
            if done:
                files[part, k.name] = folder / k.name / f"{part}.step"
            else:
                none[part][k.name] = UNSAVED if what == RIGHT else f"not built: {what}"
    return files, none


def made(options, kernels, designs, answers, work):
    """Build, save, read and sort. Everything that has run is kept in the folder."""
    # A suite of jobs asks for a kernel that reads what is saved. Nothing is saved in these, so any other one will do.
    other = {k.name: next(one for one in kernels if not same(k, one)) for k in kernels}
    shutil.rmtree(work / "parts", ignore_errors=True)
    shutil.rmtree(work / "read", ignore_errors=True)
    records = [(part, settle.case(design.history(designs[part]), answer)) for part, answer in answers.items()]
    write_suite(work / "parts", "precision", "designs", "Apache-2.0", records)
    built = {k.name: ran(options, work / "parts", k, None, work / "built" / k.name) for k in kernels}
    files, none = write(options, kernels, designs, built, work / "files")
    if not files:
        raise ValueError("no kernel has saved a part that it builds right")
    write_suite(work / "read", "job", "designs", "Apache-2.0", jobs(files, answers, kernels))
    rows = {k.name: ran(options, work / "read", k, other[k.name], work / "readings" / k.name) for k in kernels}
    parts = {part: dict(answer=answers[part]["digest"], files={}, none=none[part]) for part in sorted(answers)}
    for (part, name), path in files.items():
        writer, data = next(k for k in kernels if k.name == name), path.read_bytes()
        seen = {k.name: found(rows[k.name][key(part, name)]) for k in kernels}
        fault = step_edges.fault(data)
        about = dict(sha256=hashlib.sha256(data).hexdigest(), bytes=len(data), read=seen)
        about["state"] = state(fault, {k.name: seen[k.name] for k in kernels if not same(k, writer)})
        parts[part]["files"][name] = about | (dict(fault=fault) if fault else {})
    choose(parts, {k.name: k.called.split()[0] for k in kernels})
    return parts


def faults(report, answers, folder=None):
    """What is wrong with an index, for these answers. And with the files, if they are in this folder as KERNEL/PART.step."""
    if report.get("format") != FORMAT:
        yield "it is no index of start files"
        return
    parts = report["parts"]
    if other := sorted(set(parts) ^ set(answers)):
        yield f"{listed(other[:NAMED])}: in only one of the index and the settled designs"
    for name in sorted(set(parts) & set(answers)):
        part = parts[name]
        if part["answer"] != answers[name]["digest"]:
            yield f"{name}: its answer is another one now"
        if part["start"] and part["files"].get(part["start"], {}).get("state") not in USABLE:
            yield f"{name}: no job can start from the file of {part['start']}"
        for writer, file in part["files"].items() if folder else ():
            path = folder / writer / f"{name}.step"
            if not path.is_file() or sha(path) != file["sha256"]:
                yield f"{path}: {'another file' if path.is_file() else 'missing'}"


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("designs", nargs="+", type=Path, metavar="DESIGN")
    p.add_argument("--check", type=Path, metavar="INDEX", help="only say whether this index still belongs to the designs")
    p.add_argument("--files", type=Path, metavar="FOLDER", help="with --check: whether the files in it are still those of the index")
    p.add_argument("--cli", type=Path)
    p.add_argument("--kernel", nargs=2, action="append", metavar=("NAME", "ADAPTER"))
    p.add_argument("--jobs", type=int, default=4, help="how many at once")
    p.add_argument("--patience", type=int, default=PATIENCE, help="seconds for each request")
    p.add_argument("--day", default=date.today().isoformat(), help="on which the versions were chosen")
    p.add_argument("--commit", default="unknown", help="of LupaBench")
    p.add_argument("--output", type=Path)
    options = p.parse_args()
    if options.check:
        report, (_, answers) = json.loads(options.check.read_bytes()), settled(options.designs)
        wrong = [*faults(report, answers, options.files)]
        print("\n".join(wrong) or f"the files of {len(answers)} parts belong to their designs")
        return bool(wrong)
    if not (options.cli and options.kernel and options.output):
        p.error("it takes --check, or --cli, --kernel and --output")
    options.cli, options.output = options.cli.resolve(), options.output.resolve()
    kernels = [hello(*words) for words in sorted(options.kernel)]
    if len({k.name for k in kernels}) < len(kernels):
        raise ValueError("two kernels have the same name")
    idle, kernels = [k.name for k in kernels if not k.able], [k for k in kernels if k.able]
    if all(same(k, kernels[0]) for k in kernels):
        raise ValueError("another kernel has to read what one writes, so two that are not the same are needed")
    designs, answers = settled(options.designs)
    if not answers:
        raise ValueError("none of these designs has a settled answer")
    # A run is kept as long as nothing of it has changed. The files and the runs go by the names of the kernels, so these count as well.
    beside = [path for path in (d.parent / "answers" / d.name for d in options.designs) if path.is_file()]
    needs = [*(k.name for k in kernels), used(options.cli, *(k.adapter for k in kernels), *options.designs, *beside)]
    work = options.output / fingerprint(" ".join(needs))[:8]
    work.mkdir(parents=True, exist_ok=True)
    report = dict(
        format=FORMAT,
        day=options.day,
        lupabench=dict(commit=options.commit, program=used(options.cli)),
        folder=work.name,
        kernels=[
            dict(name=k.name, called=k.called, version=k.version, program=sha(k.adapter), same=[one.name for one in kernels if same(k, one)])
            for k in kernels
        ],
        idle=idle,
        unsettled=sorted(set(designs) - set(answers)),
        parts=made(options, kernels, designs, answers, work),
    )
    # A file on each line.
    (options.output / "start-files.json").write_text(settle.written(report, 4) + "\n")
    text = markdown(report)
    (options.output / "start-files.md").write_text(text)
    print(text)
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit(f"start_files: {error}") from error
