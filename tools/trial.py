"""The trial: what do the kernels do with the 20 designs, from the first save to the last, on the desktop and in a browser?

It has each design saved as a STEP file, by the kernels in turns, and gives all of them the same files. Then it runs the jobs of
tools/design_jobs.py, and notes what each request took. `tools/kernel.py trial` builds the kernels and calls this. See docs/trial.md."""

import argparse
from collections import Counter, namedtuple
from contextlib import nullcontext
from datetime import date
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys

import design
import design_jobs
import step_edges
import webassembly
from compare import duration, listed, quietly, table
from repeat import machine
from suites import encode, write_suite
from webassembly import DESKTOP, HOSTS, WASM, host_name, megabytes, served, size, used

FORMAT = "lupabench.trial/1"
WATCH = Path(__file__).resolve().parent / "watch.py"
SECONDS = 60
# How long it may take to write or read one file before anything is timed.
PATIENCE = 10 * SECONDS
# How far the numbers of a saved part may be off, as a share. The judge looks closer when a job starts.
CLOSE = 1e-4
TASKS = dict(
    zip(
        design_jobs.TASKS,
        (
            "Build, save, change an early size and build again",
            "The whole job",
            *("One edit",) * 3,
            "Refuse the impossible, then do the possible",
            "Give up a slow step",
        ),
        strict=True,
    )
)
# What a user waits for, and the steps of a job in which it happens.
WAITS = dict(
    build=("Build the design", ("start", "rebuild")),
    open=("Open a STEP file", ("start", "reopen")),
    edit=("Edit", ("edit",)),
    refuse=("Refuse an edit", ("refuse",)),
    save=("Save a STEP file", ("save",)),
    look=("Measure and mesh the part", ()),
    cancel=("Use the part again after a cancel", ("cancel",)),
)

# `called` is what the adapter says, and `name` what it goes by here.
Kernel = namedtuple("Kernel", "name adapter program source commit version jobs called")


def same(one, other):
    """Whether two kernels are one, such as two versions of it. Some adapters add a word to its name. The judge goes by the first one too."""
    return one.called.split()[0] == other.called.split()[0]


def reader(k, kernels):
    """Who reads what a kernel saves in a job: the next one in turn that is another kernel."""
    i = kernels.index(k)
    return next(one for one in kernels[i + 1 :] + kernels[:i] if not same(k, one))


# The files to start from.


def talk(adapter, *requests):
    """What an adapter answers to these requests in one process, or nothing if it takes too long or answers in no known way."""
    asked = b"".join(encode(dict(protocol="lupabench/1") | request) for request in requests)
    try:
        done = subprocess.run([adapter], input=asked, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=PATIENCE)
        said = [json.loads(line) for line in done.stdout.splitlines()]
    except (subprocess.TimeoutExpired, ValueError):
        return []
    return said if len(said) == len(requests) and all(isinstance(one, dict) for one in said) else []


def saved(k, doc, path):
    """Have a kernel build a design and write it to a file."""
    path.unlink(missing_ok=True)
    said = talk(k.adapter, dict(op="open", id=doc["id"], history=design.history(doc)), dict(op="export", file=str(path)))
    if [one.get("status") for one in said] != ["done", "done"] or not path.is_file():
        return False
    # The date is all that differs when the same kernel writes the same part again.
    path.write_bytes(re.sub(rb"'\d{4}-\d\d-\d\dT[\d:]+[^']*'", b"'2000-01-01T00:00:00'", path.read_bytes(), count=1))
    return True


def fits(k, path, answer):
    """Whether a kernel finds the design in the file, and in its place. Every job then holds the part to all test points of the design."""
    diagonal = math.dist(answer["bbox"]["min"], answer["bbox"]["max"])
    options = dict(deflection=diagonal / 1000, mesh=False)
    said = talk(k.adapter, dict(op="open", id=path.stem, files=[str(path)]), dict(op="measure", options=options))
    try:
        body = said[-1]["body"]
        corners = [(a, b) for end in ("min", "max") for a, b in zip(body["bbox"][end], answer["bbox"][end], strict=True)]
        same = [abs(body[key] - answer[key]) <= CLOSE * answer[key] for key in ("volume", "area")]
        return body["valid"] is True and all(same) and all(abs(a - b) <= CLOSE * diagonal for a, b in corners)
    except (ArithmeticError, LookupError, TypeError, ValueError):
        # It did not open the file, or its answer lacks something or has a number that is none.
        return False


def files(kernels, designs, folder):
    """A file for each design with its writer, if there is one, and the kernels that came before and could not. They take turns. The faces in
    the file have to fit together, and any other kernel has to find the design in it. Another version of the writer is no other kernel. One that
    does not find it is no reason to pass over a file: its jobs will show that."""
    folder.mkdir(exist_ok=True)
    out = {}
    for turn, (doc, _, answers) in enumerate(designs):
        path, out[doc["id"]] = folder / f"{doc['id']}.step", dict(file=None, data=None, by=None, passed={})
        found = out[doc["id"]]
        for i in range(len(kernels)):
            writer, *others = (kernels[(turn + i + j) % len(kernels)] for j in range(len(kernels)))
            if not saved(writer, doc, path):
                found["passed"][writer.name] = "could not save it"
            elif why := step_edges.fault(path.read_bytes()):
                found["passed"][writer.name] = f"saved a file in which {why}"
            elif not any(fits(reader, path, answers["parts"][doc["id"]]) for reader in others if not same(reader, writer)):
                found["passed"][writer.name] = "saved a file in which no other kernel finds the part"
            else:
                found |= dict(file=dict(kernel=writer.name, bytes=path.stat().st_size), data=path.read_bytes(), by=writer.called)
                break
    return out


# Running.


def diary(folder):
    """What each job asked for, as one list for every process that it had."""
    out = {}
    # The names begin with the time.
    for path in sorted(folder.iterdir()):
        lines = [json.loads(line) for line in path.read_text().splitlines()]
        if lines[0].get("id"):
            out.setdefault(lines[0]["id"], []).append(lines)
    return out


def timed(steps, pages):
    """What each step took, in milliseconds. A step that failed may have no time."""
    lines = (line for page in pages for line in page)
    find = lambda op: next((line for line in lines if line["op"] == op), {})
    for step in steps:
        kind, ended = step["step"], step.get("ended")
        if kind in ("start", "reopen", "rebuild"):
            yield find("open").get("ms")
        elif kind == "save":
            yield find("export").get("ms")
        elif kind != "cancel":
            yield find("edit").get("ms")
        else:
            # A copy, for the case that the process has to end.
            find("export")
            if ended == "kernel":
                yield find("edit").get("stopped")
                continue
            # The copy is opened by a program that starts again. If the edit was done after all, the wait began before that, as soon as it was given up.
            late = (find("edit").get("stopped") or 0) if ended == "finished" else 0
            again = find("open").get("since")
            yield None if again is None else late + again


def ran(options, k, host, suite, reader, folder):
    """The rows of one run of all jobs, each with its times and its memory."""
    if not (folder / "rows.json").exists():
        shutil.rmtree(folder, ignore_errors=True)
        pages = folder / "diary"
        pages.mkdir(parents=True)
        print(f"{k.name}, {host}", file=sys.stderr)
        with nullcontext((None, None)) if host == DESKTOP else served(k.program, host, options.output) as (address, _):
            adapter = webassembly.adapter(address) if address else f"{sys.executable} -S -E {WATCH} {k.adapter}"
            command = [options.cli, "run", "--suite", suite, "--split", "all", "--adapter", adapter, "--reference-adapter", reader.adapter]
            command += ["--jobs", str(options.jobs), "--timeout-ms", str(1000 * SECONDS), "--output", folder / "run"]
            os.environ["LUPABENCH_DIARY"] = str(pages)
            quietly(command, folder / "run.log")
            if address:
                webassembly.alive(address, host)
        rows, asked = json.loads((folder / "run/ledger.json").read_bytes())["rows"], diary(pages)
        for row in rows:
            some = asked.get(row["id"], [])
            for step, ms in zip(row.get("steps", []), timed(row.get("steps", []), some)):
                step["ms"] = ms
            row["looks"] = [line["ms"] for page in some for line in page if line["op"] == "measure"]
            row["memory"] = max((line["memory"] or 0 for page in some for line in page), default=0)
        (folder / "rows.json").write_bytes(encode(rows))
    return json.loads((folder / "rows.json").read_bytes())


def result(rounds):
    """One job in all rounds: the worst that came of it, and the middle of its times."""
    first = max(rounds, key=lambda row: (judged(row), not right(row), row["verdict"] != "match"))
    out = {key: first[key] for key in ("id", "verdict", "grade", "cause", "reason") if first.get(key)}
    steps = [{key: step[key] for key in ("step", "name", "verdict", "cause", "ended") if step.get(key)} for step in first.get("steps", [])]
    same = [row for row in rounds if said(row) == said(first)]
    for n, step in enumerate(steps):
        some = [row["steps"][n]["ms"] for row in same if row["steps"][n]["ms"] is not None]
        step["ms"] = round(statistics.median(some), 3) if some else None
    looks = [statistics.median(row["looks"]) for row in same if row["looks"]]
    out |= dict(steps=steps, look=round(statistics.median(looks), 3) if looks else None, memory=max(row["memory"] for row in rounds))
    # Every round should end in the same way.
    return out | (dict(also=sorted({json.dumps(said(row)) for row in rounds if row not in same})) if len(same) < len(rounds) else {})


def said(row):
    """What came of a job, and where it stopped."""
    return [row["verdict"], row.get("grade"), row.get("cause"), len(row.get("steps", []))]


def right(row):
    return row["verdict"] in ("match", "match-loose")


def judged(row):
    """Not if the kernel that reads the saved file failed, or if the case is no good. That says nothing about the kernel under test."""
    return row["verdict"] != "reference-invalid"


def share(rows, of=" of {}"):
    """How many of these jobs are right. Those that nobody could judge are counted on their own."""
    known = [*filter(judged, rows)]
    return f"{sum(map(right, known))}{of.format(len(known))}" + (f", {len(rows) - len(known)} not judged" if len(known) < len(rows) else "")


# Saying it.


def split(key):
    name, _, task = key.rpartition("--")
    return name, task


def tasks(report):
    names = [k["name"] for k in report["kernels"] if k["jobs"]]
    lines, rows = [], [["Task", "Jobs", *names]]
    of = {n: {task: [r for r in report["results"][n][DESKTOP] if TASKS[split(r["id"])[1]] == task] for task in TASKS.values()} for n in names}
    counts = Counter(TASKS[task] for task in design_jobs.TASKS for _ in report["designs"])
    first, *others = dict.fromkeys(TASKS.values())
    rows.append([first, counts[first], *(share(of[n][first], "") for n in names)])
    # The same start as in the other jobs from the file, so one of them will do.
    starts = {n: [r | next(iter(r["steps"]), {}) for r in of[n][TASKS["whole"]]] for n in names}
    rows.append(["Open the STEP file", len(report["designs"]), *(share(starts[n], "") for n in names)])
    others.sort(key=lambda task: task == TASKS["whole"])
    rows += [[task, counts[task], *(share(of[n][task], "") for n in names)] for task in others]
    lines += table(*rows, right=1 + len(names))
    if missing := sum(not d["file"] for d in report["designs"].values()):
        lines += [f"{missing} designs have no STEP file, so all their jobs but the first are missing.", ""]
    if passed := [f"- `{name}`: {n} {why}." for name, d in report["designs"].items() for n, why in d["passed"].items()]:
        lines += ["Files that were passed over:", "", *passed, ""]
    rows = [["Design", "Steps", "STEP file from", "Size", *(f"{n}: jobs right" for n in names), *(f"{n}: the whole job" for n in names)]]
    versions = {k["name"]: k["same"] for k in report["kernels"]}
    for name, d in report["designs"].items():
        own = lambda n: " ¹" if d["file"] and d["file"]["kernel"] in versions[n] else ""
        jobs = {n: {split(r["id"])[1]: r for r in report["results"][n][DESKTOP] if split(r["id"])[0] == name} for n in names}
        right_ones = [f"{share([*jobs[n].values()])}{own(n)}" for n in names]
        whole = [stopped(jobs[n]["whole"]) if "whole" in jobs[n] else "missing" for n in names]
        file = [d["file"]["kernel"], f"{d['file']['bytes'] / 1000:,.0f} kB"] if d["file"] else ["none", "–"]
        rows.append([name, d["steps"], *file, *right_ones, *whole])
    return [*lines, *table(*rows), "¹ It read a file that it wrote itself, or another version of it did.", ""]


def stopped(row):
    """How far a job came."""
    if right(row):
        return "done"
    if not row["steps"]:
        return "did not start"
    n, step = len(row["steps"]) - 1, row["steps"][-1]
    where = " ".join(filter(None, (step["step"], step.get("name") and f"`{step['name']}`")))
    return f"{'stops' if judged(row) else 'not judged'} at {f'step {n}, ' if n else 'the '}{where}"


def failures(report):
    grouped = {}
    for n, hosts in report["results"].items():
        for host, rows in hosts.items():
            for row in rows:
                if not right(row) or row["verdict"] != "match":
                    why = row.get("reason") or ""
                    key = (*split(row["id"]), n, stopped(row), row["verdict"], row.get("cause"), re.sub(r"[|`\s]+", " ", why)[:120])
                    grouped.setdefault(key, []).append(host)
    lines, rows = ["### What was not fully right, or not judged", ""], [["Design", "Job", "Kernel", "How far", "Verdict", "Why", "Where"]]
    for (name, task, n, where, verdict, cause, why), hosts in sorted(grouped.items()):
        everywhere = len(hosts) == len(report["results"][n])
        rows.append([name, task, n, where, verdict, ": ".join(filter(None, (cause, why))), "everywhere" if everywhere else listed(hosts)])
    return [*lines, *(table(*rows) if len(rows) > 1 else ["Nothing.", ""])]


def hosts(report):
    """What is another result than on the desktop."""
    lines, count = ["### On the desktop and in a browser", ""], 0
    for n, found in report["results"].items():
        desktop = {r["id"]: said(r) for r in found[DESKTOP]}
        for host, rows in found.items():
            for row in rows:
                if said(row) != desktop[row["id"]]:
                    count += 1
                    lines.append(f"- {n}, {host}: `{row['id']}` {stopped(row)}, {said(row)[2] or row['verdict']}. On the desktop: {desktop[row['id']][2] or desktop[row['id']][0]}")
    also = [f"- {n}, {host}: `{row['id']}` ended in another way in one round" for n, found in report["results"].items() for host, rows in found.items() for row in rows if "also" in row]
    if not count:
        lines.append("Every job ends in the same way in all of them.")
    return [*lines, *also, ""]


def waited(kind, rows):
    """The time of every such step that went right."""
    name, steps = WAITS[kind]
    for row in rows:
        built = split(row["id"])[1] == "build"
        if kind == "look":
            if row["look"]:
                yield row["look"]
            continue
        for step in row["steps"]:
            if step["step"] in steps and step["verdict"] in ("match", "match-loose") and (kind not in ("build", "open") or built == (kind == "build")):
                yield step["ms"]


def times(report):
    lines = ["### Times and memory", "", f"The middle of {report['rounds']} rounds for every step, and of these the typical and the slowest one.", ""]
    names = [k["name"] for k in report["kernels"] if k["jobs"]]
    rows = [["What a user waits for", "Kernel", *report["hosts"]]]
    for kind, (what, _) in WAITS.items():
        for i, n in enumerate(names):
            cells = []
            for host in report["hosts"]:
                some = sorted(waited(kind, report["results"][n].get(host, [])))
                cells.append(f"{duration(statistics.median(some) / 1000)}, {duration(some[-1] / 1000)}" if some else "–")
            rows.append(["" if i else what, n, *cells])
    lines += table(*rows, right=len(report["hosts"]))
    ends = {n: {h: Counter(s["ended"] for r in rows for s in r["steps"] if s.get("ended")) for h, rows in report["results"][n].items()} for n in names}
    words = dict(kernel="stopped and kept the part", restart="was ended, and a saved copy opened", finished="was done before")
    for n, found in ends.items():
        said_ = [f"{host}: {', '.join(f'{count}× it {words[how]}' for how, count in c.items())}" for host, c in found.items() if c]
        lines.append(f"- After a cancel, {n}: {'; '.join(said_)}.")
    lines.append("")
    rows = [["Memory of a job", "Kernel", *report["hosts"]]]
    for i, n in enumerate(names):
        each = [[r["memory"] for r in report["results"][n].get(host, []) if r["memory"]] for host in report["hosts"]]
        rows.append(["" if i else "Typical, largest", n, *(f"{statistics.median(m) / 2**20:,.0f}, {max(m) / 2**20:,.0f} MiB" if m else "–" for m in each)])
    return lines + table(*rows, right=len(report["hosts"]))


def sizes(report):
    rows = [["Kernel", "Version", "Desktop program", "Download for a browser", "With gzip"]]
    for k in report["kernels"]:
        here, there = k["files"][DESKTOP], k["files"]["wasm"]
        rows.append([k["name"], f"{k['version']} (`{k['commit'][:12]}`)", megabytes(here["bytes"]), *(megabytes(there[x]) if there else "–" for x in ("bytes", "gzip"))])
    lines = table(*rows, right=3)
    if idle := [k["name"] for k in report["kernels"] if not k["jobs"]]:
        lines += [f"The adapter of {listed(idle)} takes no jobs, so there is nothing else to report for it.", ""]
    return lines


def markdown(report):
    where = listed([f"{h} ({v})" if h != DESKTOP else h for h, v in report["hosts"].items()])
    lines = [f"**The trial** of {report['day']}: {len(report['designs'])} designs, on the {where}.", ""]
    return "\n".join([*lines, *sizes(report), *tasks(report), *failures(report), *hosts(report), *times(report)])


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("designs", nargs="+", type=Path, metavar="DESIGN")
    p.add_argument("--cli", type=Path, required=True)
    p.add_argument(
        "--kernel",
        nargs=5,
        action="append",
        required=True,
        metavar=("NAME", "ADAPTER", "WASM", "SOURCE", "COMMIT"),
        help="the desktop build, and the WebAssembly build with file translators, or - for none",
    )
    p.add_argument("--hosts", nargs="*", choices=HOSTS, default=HOSTS, help="besides the desktop")
    p.add_argument("--rounds", type=int, default=3)
    p.add_argument("--jobs", type=int, default=4, help="how many at once")
    p.add_argument("--day", default=date.today().isoformat(), help="on which the versions were chosen")
    p.add_argument("--commit", default="unknown", help="of LupaBench")
    p.add_argument("--output", type=Path, required=True)
    options = p.parse_args()
    options.cli, options.output = options.cli.resolve(), options.output.resolve()
    options.output.mkdir(parents=True, exist_ok=True)
    kernels = []
    for name, adapter, program, source, commit in sorted(options.kernel):
        adapter, program = Path(adapter).resolve(), None if program == "-" else Path(program).resolve()
        hello = next(iter(talk(adapter, dict(op="hello"))), {})
        if hello.get("status") != "hello" or not hello["kernel"].split():
            # Better no comparison than one that lacks a kernel that somebody asked for. Nothing has run yet.
            raise ValueError(f"{adapter} does not say hello, so it is no adapter")
        kernels.append(Kernel(name, adapter, program, source, commit, hello["version"], "export" in hello.get("jobs", []), hello["kernel"]))
    able = [k for k in kernels if k.jobs]
    if all(same(k, able[0]) for k in able):
        raise ValueError("another kernel has to read what one writes, so two that take jobs and are not the same are needed")
    designs = []
    for path in sorted(options.designs):
        doc, plan = design_jobs.read(path)
        designs.append((doc, plan, json.loads((path.parent / "answers" / path.name).read_bytes())))
    # A run is kept as long as nothing of it has changed.
    work = options.output / used(options.cli, *(k.adapter for k in able), *options.designs, *map(design_jobs.plan_of, options.designs))
    work.mkdir(exist_ok=True)
    starts, suite = files(able, designs, work / "files"), work / "jobs"
    shutil.rmtree(suite, ignore_errors=True)
    file = lambda doc: (starts[doc["id"]]["data"], starts[doc["id"]]["by"])
    records = [one for doc, plan, answers in designs for one in design_jobs.documents(doc, plan, answers, *file(doc))]
    write_suite(suite, "job", "designs", "Apache-2.0", records)
    about, rows = {DESKTOP: machine()["system"] if "system" in machine() else ""}, {}
    for host in options.hosts:
        with served(next(k.program for k in able if k.program), host, options.output) as (_, what):
            about[host] = host_name(what["agent"])
    scripts = [WATCH, *(WASM / name for name in webassembly.SCRIPTS)]
    turns = [(k, host) for k in able for host in about if host == DESKTOP or k.program]
    for r in range(options.rounds):
        for k, host in turns[r % len(turns) :] + turns[: r % len(turns)]:
            tag = used(suite / "manifest.json", k.adapter if host == DESKTOP else k.program, *scripts)
            folder = work / f"{k.name}-{host}-{tag}-{options.jobs}-{r + 1}"
            rows.setdefault((k.name, host), []).append(ran(options, k, host, suite, reader(k, able), folder))
    results = {k.name: {} for k in able}
    for (name, host), rounds in sorted(rows.items(), key=lambda x: [*about].index(x[0][1])):
        results[name][host] = [result(some) for some in zip(*rounds, strict=True)]
    report = dict(
        format=FORMAT,
        day=options.day,
        lupabench=dict(commit=options.commit, program=used(options.cli)),
        machine=machine(),
        hosts=about,
        rounds=options.rounds,
        at_once=options.jobs,
        kernels=[
            dict(
                name=k.name,
                version=k.version,
                source=k.source,
                commit=k.commit,
                jobs=k.jobs,
                same=[one.name for one in able if same(k, one)],
                reader=reader(k, able).name if k in able else None,
                files={DESKTOP: size(k.adapter), "wasm": size(k.program)},
            )
            for k in kernels
        ],
        designs={
            doc["id"]: dict(steps=len(doc["steps"]), file=starts[doc["id"]]["file"], passed=starts[doc["id"]]["passed"]) for doc, *_ in designs
        },
        results=results,
    )
    (options.output / "trial.json").write_bytes(encode(report))
    text = markdown(report)
    (options.output / "trial.md").write_text(text)
    print(text)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise SystemExit(f"trial: {error}") from error
