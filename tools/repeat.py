"""Does the benchmark give the same result twice, and what changes on another machine?

`run` runs a set and keeps every answer of the kernel and of the reader of references.
`compare` lists what changed between two such runs. With `--cli` it also finds the cause
of each change: it judges the kept answers again and swaps those of one run for those of
the other. So it says whether the kernel, the reader or the judge made the difference.

`keep` and `play` are the adapters in between. One saves each answer and the other gives
it back, so the judge can run again without a kernel."""

import gzip
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

# Also covers how the kept answers are named, so a run of another format is refused.
FORMAT = "lupabench.repeat/3"
ROLES = ("kernel", "reader")
# Two machines may ask for the same mesh in numbers that differ in the last digits.
ALIKE = 1e-6
NOT_KEPT = "no answer was kept for this request"


# The adapters in between. They start once for each request, so they import little.


def place(folder, query):
    """Where the answer to a request is kept. A curved part is asked for again with a
    finer mesh, and the size of an imported one is asked for without a mesh. A kernel
    that also reads its own references is asked to read a part and to build it."""
    if query["op"] == "hello":
        return folder / "hello.gz"
    key = query["id"].replace("/", "_")
    what = query["op"] if query["options"].get("mesh", True) else query["op"] + "-size"
    return folder / f"{key}@{what}@{query['options']['deflection']!r}.gz"


def keep(folder, adapter):
    data = sys.stdin.buffer.read()
    path = place(folder, json.loads(data))
    # Whole or not at all: the runner kills this program when the time is up.
    part = path.with_name(f"{path.name}.{os.getpid()}.part")
    with tempfile.TemporaryFile() as request, gzip.open(part, "wb", 1) as kept:
        request.write(data)
        request.seek(0)
        with subprocess.Popen(adapter, stdin=request, stdout=subprocess.PIPE) as child:
            # Pass it on as it comes. The runner stops an adapter that writes too much.
            while piece := child.stdout.read1(1 << 20):
                sys.stdout.buffer.write(piece)
                sys.stdout.buffer.flush()
                kept.write(piece)
    if child.returncode:
        part.unlink()
        return child.returncode if child.returncode > 0 else 128 - child.returncode
    part.replace(path)
    return 0


def play(folder):
    query = json.load(sys.stdin)
    path = place(folder, query)
    if not path.exists() and query["op"] != "hello":
        wanted = query["options"]["deflection"]
        stem = path.name.rpartition("@")[0]
        for other in folder.glob(stem.replace("[", "[[]") + "@*.gz"):
            found = float(other.name.removesuffix(".gz").rpartition("@")[2])
            if abs(found - wanted) <= ALIKE * wanted:
                path = other
    if not path.exists():
        print(NOT_KEPT, file=sys.stderr)
        return 3
    sys.stdout.buffer.write(gzip.decompress(path.read_bytes()))
    return 0


# Running a set.


def digests(command):
    """The digest of every file on a command line."""
    import hashlib

    files = [Path(word) for word in command if Path(word).is_file()]
    return [hashlib.sha256(path.read_bytes()).hexdigest() for path in files]


def machine():
    """What may make two machines differ. It does not name the machine."""
    import platform

    cpu, info = platform.processor(), Path("/proc/cpuinfo")
    if info.exists():
        lines = info.read_text().splitlines()
        names = [x.split(":", 1)[1].strip() for x in lines if x.startswith("model name")]
        cpu = names[0] if names else cpu
    system = " ".join(x for x in (platform.system(), *platform.libc_ver()) if x)
    return dict(system=system, architecture=platform.machine(), processor=cpu)


def between(command, *arguments):
    """This script as the adapter between LupaBench and another one."""
    words = [sys.executable, "-S", "-E", Path(__file__).resolve(), command, *arguments]
    words = [str(w) for w in words]
    if any(len(w.split()) != 1 for w in words):
        raise ValueError("a path to an adapter cannot have spaces")
    return " ".join(words)


def lupabench(cli, output, adapters, settings):
    """Run LupaBench with an adapter for each role, and return its rows."""
    command = [cli, "run", *settings, "--output", output]
    command += ["--adapter", adapters["kernel"]]
    if "reader" in adapters:
        command += ["--reference-adapter", adapters["reader"]]
    done = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
    if done.returncode:
        raise ValueError(done.stderr.decode(errors="replace")[-2000:])
    return load(output / "ledger.json")


def run(options):
    commands = dict(kernel=options.adapter.split())
    if options.reference_adapter:
        commands["reader"] = options.reference_adapter.split()
    programs = {role: digests(command) for role, command in commands.items()}
    if not all(programs.values()):
        raise ValueError("give each adapter by its path")
    adapters = {}
    for role, command in commands.items():
        folder = (options.output / role).resolve()
        folder.mkdir(parents=True)
        words = [Path(w).resolve() if Path(w).exists() else w for w in command]
        adapters[role] = between("keep", folder, *words)
    before = options.output / "run"
    lupabench(options.cli, before, adapters, options.settings)
    # What an adapter had written when the runner stopped it.
    for part in options.output.glob("*/*.part"):
        part.unlink()
    if programs != {role: digests(command) for role, command in commands.items()}:
        raise ValueError("an adapter changed during the run")
    facts = dict(
        format=FORMAT,
        source=options.source,
        judge=digests([options.cli]),
        programs=programs,
        machine=machine(),
    )
    (options.output / "facts.json").write_text(json.dumps(facts, indent=1) + "\n")
    (before / "ledger.json").rename(options.output / "ledger.json")


# Comparing two runs.


def load(path):
    """The settings and the rows of a ledger. A baseline holds verdicts alone."""
    found = json.loads(Path(path).read_bytes())
    if found["format"] == "lupabench.baseline/1":
        rows = {key: dict(verdict=verdict) for key, verdict in found["cases"].items()}
    elif found["format"] == "lupabench.ledger/1":
        rows = {row["id"]: row for row in found["rows"]}
    else:
        raise ValueError(f"neither a ledger nor a baseline: {path}")
    return found["run"], rows


def opened(path):
    """The facts, the settings and the rows of a run, or of a ledger by itself."""
    if path.is_file():
        return None, *load(path)
    facts = json.loads((path / "facts.json").read_bytes())
    if facts["format"] != FORMAT:
        raise ValueError(f"kept by another version of this tool, so run it again: {path}")
    return facts, *load(path / "ledger.json")


def alike(first, second, same_machine):
    """Refuse to compare two runs of different experiments."""
    (facts, run, rows), (other_facts, other_run, other_rows) = first, second

    def settings(run):
        # The digests of the adapters between differ, because each names its folder.
        kept = {k: v for k, v in run.items() if k not in ("build", "experiment", "corpus")}
        known = run.get("experiment")
        return kept, known and {k: v for k, v in known.items() if k != "reader_digest"}

    if settings(run) != settings(other_run) or rows.keys() != other_rows.keys():
        raise ValueError("the two runs have different settings or cases")
    if facts and other_facts and facts["source"] != other_facts["source"]:
        raise ValueError("the two runs have kernels built from different sources")
    if same_machine:
        if not facts or not other_facts:
            raise ValueError("two runs on one machine need their facts.json")
        for name in ("programs", "judge", "machine"):
            if facts[name] != other_facts[name]:
                raise ValueError(f"not the same {name} in both runs")


def values(row):
    """Everything in a row that must not depend on how fast the machine was."""
    row = {k: v for k, v in row.items() if k != "ms"}
    if row.get("result"):
        row["result"] = {k: v for k, v in row["result"].items() if k != "ms"}
    return row


def outcome(row):
    return row["verdict"], row.get("grade")


def verdict(row):
    return (row["verdict"],)


def drift(row, other):
    """The largest relative difference in volume or area between two returned parts."""
    a, b = row.get("result"), other.get("result")
    if not a or not b:
        return 0.0
    pairs = [(a[k], b[k]) for k in ("volume", "area")]
    return max(abs(x - y) / max(abs(x), abs(y), 1e-300) for x, y in pairs)


def reader_failed(row):
    """How the reader of the reference failed, when it gave no answer."""
    cause, reason = row.get("cause"), row.get("reason") or ""
    if row["verdict"] != "reference-invalid":
        return None
    if cause == "reference reader failed":
        return reason
    if cause == "reference qualification" and reason.startswith("reader failed: "):
        return reason.removeprefix("reader failed: ")
    return None


def out_of_time(row):
    return row["verdict"] == "timeout" or (reader_failed(row) or "").startswith("Timeout(")


def compare(first, second):
    """The changed cases, and counts of everything else."""
    _, run, rows = first
    others = second[2]
    # A baseline has no row with a time.
    complete = all("ms" in r for found in (rows, others) for r in found.values())
    seen = outcome if complete else verdict
    changed = [k for k in sorted(rows) if seen(rows[k]) != seen(others[k])]
    limit = (run.get("experiment") or {}).get("timeout_ms", 60_000)
    both = [r for found in (rows, others) for r in found.values()]
    report = dict(
        format=FORMAT,
        cases=len(rows),
        complete=complete,
        numbers=sum(values(rows[k]) != values(others[k]) for k in rows),
        drift=max((drift(rows[k], others[k]) for k in rows), default=0.0),
        # Such a case could run out of time on a busier machine.
        slow=sum(r.get("ms", 0) > limit / 2 for r in both),
        changes=[
            dict(
                id=k,
                verdicts=[rows[k]["verdict"], others[k]["verdict"]],
                grades=[rows[k].get("grade"), others[k].get("grade")],
                causes=[rows[k].get("cause"), others[k].get("cause")],
            )
            for k in changed
        ],
    )
    for change in report["changes"]:
        if any(out_of_time(found[change["id"]]) for found in (rows, others)):
            change["due_to"] = "time"
    return report


def trace(report, paths, runs, options):
    """Find the cause of each change by judging the kept answers again, here."""
    options.output.mkdir(parents=True)

    def judged(name, kernel, reader):
        folders = dict(kernel=kernel / "kernel", reader=reader / "reader")
        adapters = {
            role: between("play", folder.resolve())
            for role, folder in folders.items()
            if folder.exists()
        }
        output = options.output / name
        return lupabench(options.cli, output, adapters, options.settings)[1]

    # The same answers must get the same judgement wherever the judge runs, to the
    # last digit. An adapter that crashed or ran out of time left no answer.
    report["judge"] = []
    checked = 0
    for name, path, (_, _, rows) in zip(("first", "second"), paths, runs):
        again = judged(name, path, path)
        if again.keys() != rows.keys():
            raise ValueError("the settings given do not select the cases of the runs")
        for key, row in rows.items():
            if row["verdict"] in ("crash", "timeout") or reader_failed(row) is not None:
                continue
            checked += 1
            if values(again[key]) != values(row):
                report["judge"].append(key)
    report["judged_again"] = checked
    report["judge"] = sorted(set(report["judge"]))

    open_ = [c for c in report["changes"] if "due_to" not in c]
    if not open_:
        return
    crossed = {}
    if all((path / "reader").exists() for path in paths):
        crossed["kernel"] = judged("other-kernel", paths[1], paths[0])
        crossed["reader"] = judged("other-reader", paths[0], paths[1])
    for change in open_:
        key = change["id"]
        if key in report["judge"]:
            change["due_to"] = "judge"
            continue
        if not crossed:
            change["due_to"] = "kernel"
            continue
        change["due_to"] = blame(change, runs[1][2][key], crossed)


def blame(change, second, crossed):
    """The kernel, the reader or both. `crossed` has the rows with the answers of one
    of them, by its name, taken from the second run."""
    # Whose answers alone are enough to make the change?
    enough = {}
    for role in ROLES:
        row = crossed[role][change["id"]]
        # A kernel is not asked without a usable reference, and another reader may ask
        # it for another mesh. A reader left no answer only where it failed in the run
        # itself, and then it fails here too.
        lost = NOT_KEPT in (row.get("reason") or "") and reader_failed(row) is None
        enough[role] = None if lost else outcome(row) == outcome(second)
    found = [role for role in ROLES if enough[role]]
    if len(found) == 1:
        return found[0]
    if found:
        return "kernel or reader"
    # Where one alone is not enough, the other was needed.
    needed = [role for role, other in zip(ROLES, ROLES[::-1]) if enough[other] is False]
    if len(needed) == 1:
        return f"{needed[0]} at least"
    return "kernel and reader" if needed else "unknown"


DUE_TO = {
    "kernel": "the kernel's answer",
    "reader": "the reference reader's answer",
    "kernel and reader": "the kernel's and the reader's answers together",
    "kernel or reader": "the kernel's answer or the reader's, each by itself",
    "kernel at least": "the kernel's answer, perhaps together with the reader's",
    "reader at least": "the reader's answer, perhaps together with the kernel's",
    "unknown": "the kernel's answer or the reader's, which cannot be told apart",
    "judge": "**the judge**",
    "time": "the time limit",
    None: "not traced",
}


def markdown(name, report, private=False):
    """`private`: counts, case ids and verdicts only, for data that is not ours."""

    def shown(verdict, grade):
        return verdict if private or not grade else f"{verdict} ({grade})"

    lines = [f"### {name}", ""]
    counts = f"{report['cases']:,} cases. The verdict{{}} changed in {len(report['changes']):,}."
    if report["complete"]:
        lines.append(
            counts.format(" or grade")
            + f" Some other value changed in {report['numbers'] - len(report['changes']):,}."
        )
        if not private:
            drift = f"{report['drift']:.1e}"
            lines[-1] += f" Volume and area changed by {drift} of their value at most."
    else:
        lines.append(counts.format("") + " Nothing else was compared.")
    if "judge" in report:
        lines.append(
            f"The judge ran again on {report['judged_again']:,} kept answers. "
            f"It judged {len(report['judge']):,} of them differently."
        )
    if report["slow"]:
        lines.append(f"{report['slow']:,} results took over half of the time allowed.")
    if report["changes"]:
        lines += ["", "| Case | First run | Second run | Due to |", "|---|---|---|---|"]
    for c in report["changes"]:
        first, second = (shown(*pair) for pair in zip(c["verdicts"], c["grades"]))
        cause = DUE_TO[c.get("due_to")]
        lines.append(f"| `{c['id']}` | {first} | {second} | {cause} |")
    return "\n".join(lines) + "\n"


def main():
    import argparse

    words, settings = sys.argv[1:], []
    if "--" in words:
        cut = words.index("--")
        words, settings = words[:cut], words[cut + 1 :]
    parser = argparse.ArgumentParser(
        description=__doc__.split("\n\n")[0],
        epilog="Put the options that select the cases after `--`, as for lupabench run.",
    )
    commands = parser.add_subparsers(dest="command", required=True)
    p = commands.add_parser("run", help="run a set and keep every answer")
    p.add_argument("--cli", type=Path, required=True)
    p.add_argument("--adapter", required=True)
    p.add_argument("--reference-adapter")
    p.add_argument("--source", required=True, help="kernel and commit it was built from")
    p.add_argument("--output", type=Path, required=True)
    p = commands.add_parser("compare", help="list what changed between two runs")
    p.add_argument("first", type=Path)
    p.add_argument("second", type=Path)
    p.add_argument("--same-machine", action="store_true", help="fail on any change")
    p.add_argument("--cli", type=Path, help="find the cause of each change")
    p.add_argument("--name", default="Two runs")
    p.add_argument("--private", action="store_true", help="print no measurement or grade")
    p.add_argument("--output", type=Path, required=True)
    options = parser.parse_args(words)
    options.settings = settings
    if options.cli:
        options.cli = options.cli.resolve()
    if options.output.exists():
        raise ValueError(f"output already exists: {options.output}")
    if options.command == "run":
        run(options)
        return 0

    paths = (options.first, options.second)
    runs = [opened(path) for path in paths]
    alike(*runs, options.same_machine)
    report = compare(*runs)
    if options.cli:
        trace(report, paths, runs, options)
    options.output.mkdir(parents=True, exist_ok=True)
    (options.output / "report.json").write_text(json.dumps(report, indent=1) + "\n")
    print(markdown(options.name, report, options.private))
    failed = report.get("judge") or (options.same_machine and report["changes"])
    return 1 if failed else 0


if __name__ == "__main__":
    if sys.argv[1:2] == ["keep"]:
        sys.exit(keep(Path(sys.argv[2]), sys.argv[3:]))
    if sys.argv[1:2] == ["play"]:
        sys.exit(play(Path(sys.argv[2])))
    try:
        sys.exit(main())
    except ValueError as error:
        sys.exit(f"repeat: {error}")
