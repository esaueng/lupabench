"""Run several kernels on the same cases and put their results side by side.

The answers of the reader of found files are recorded once, before any kernel runs. Every kernel
is judged against that recording, so all of them are scored on the same files. Where two unrelated
kernels make the same part and the reference is another one, nobody knows who is right: the case
is disputed, and scored for no kernel. See docs/compare-kernels.md."""

import argparse
from collections import Counter, defaultdict, namedtuple
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from datetime import date
import fcntl
from functools import cache
from itertools import combinations
import json
import math
import os
from pathlib import Path
import re
import shutil
import statistics
import subprocess
import sys
import tempfile

import growth
import speed
from campaign import fingerprint, sha
from changes import Cases, families, size
from exchange import kernel_family
from intelligence import holdout, read_dev
from repeat import between, machine
from suites import encode

ROOT = Path(__file__).resolve().parents[1]
FORMAT = "lupabench.comparison/1"
FORMULA, PART = "formulas and test points", "a reference part"
# What the answers are, the planted mistakes that show what such answers catch, and the options.
Pool = namedtuple("Pool", "answer judge options")
SAMPLE = ("--count", "1000")
CHOICE = ("--split", "dev", "--seed", "1")
# Half an hour, also for a reader on a busy machine (docs/same-result.md).
LONG = ("--timeout-ms", "1800000")
FOUND = "reference-only"
POOLS = {
    "precision": Pool(FORMULA, "precision", ()),
    "boundary": Pool(FORMULA, "boundary", ()),
    "features": Pool(FORMULA, "features", ()),
    "richer": Pool(FORMULA, "richer", ()),
    "synthetic": Pool(FORMULA, "synthetic-formula", SAMPLE),
    "larger": Pool(FORMULA, "larger", LONG),
    "abc": Pool(PART, FOUND, SAMPLE),
    "abc-files": Pool(PART, FOUND, (*SAMPLE, *LONG)),
    "arcade": Pool(PART, FOUND, (*SAMPLE, *LONG)),
    "zero": Pool(PART, FOUND, (*SAMPLE, *LONG)),
}
# Those that every kernel gets as a history, so that they show the speed of its modelling.
TIMED = ("precision", "boundary", "features", "synthetic", "abc")
OUTCOMES = {
    "right": "Right",
    "close": "Close",
    "wrong": "Wrong, and called valid",
    "invalid": "Called invalid by the kernel",
    "refused": "Refused",
    "unsupported": "Not supported",
    "crash": "Crashed",
    "timeout": "Out of time",
}
# As far as two parts may differ and be the same one.
STRICT = 1e-6
# Above this share a set no longer tells the best kernels apart.
GUARD = 0.95
# Above this share of disputed files a set does not mean much (docs/answers.md).
UNSETTLED = 0.10
PATTERNS = 6
NAMES = 6
# The planted mistakes that say most about a set.
TELLING = {
    "moved": "a feature moved by {} of its width",
    "resized": "one resized by {}",
    "loose-piece": "a loose piece of {} of the volume",
    "wrong-volume": "a volume {} off",
}

Kernel = namedtuple("Kernel", "name adapter source commit version family build")


# Running.


def programs(*paths):
    return fingerprint("+".join(sha(path) for path in paths))[:8]


def source(pool, cases):
    if pool == "abc":
        return ["--corpus", cases / "abc/cases", "--abc", cases / "abc/steps"]
    return ["--suite", cases / pool]


@cache
def inputs(folder):
    """One digest for everything that a run reads, so a changed file is never taken for the old one.
    LupaBench follows links, and so does this. No run here reads a held-out case, and neither does this."""

    def stop(error):
        raise error

    def held_out(path):
        return path.parts[0] == "cases" and holdout(path.relative_to("cases").with_suffix("").as_posix())

    walk = os.walk(folder, onerror=stop, followlinks=True)
    files = sorted((Path(at) / name).relative_to(folder) for at, _, names in walk for name in names)
    return fingerprint("+".join(f"{p}:{sha(folder / p)}" for p in files if not held_out(p)))


def named(options, pool, *more, settings=None):
    """A name for what is asked: the cases, how they are run, and what else decides about the answers.
    How many run at once decides about those that run out of time."""
    settings = POOLS[pool].options if settings is None else settings
    # A test kernel makes the mistakes that these ask for.
    asked = sorted((k, v) for k, v in os.environ.items() if k.startswith("LUPABENCH_"))
    words = [inputs(options.cases / pool), settings, CHOICE, more, options.jobs, asked]
    return f"{pool}-{fingerprint(json.dumps(words))[:8]}"


def quietly(command, log):
    """Run LupaBench and show only the numbers that say how far it is. The rest may name a found file,
    and goes to a file beside the results."""
    with open(log, "w") as kept:
        with subprocess.Popen(command, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE, text=True) as child:
            for line in child.stderr:
                if re.fullmatch(r"lupabench: [0-9]+ / [0-9]+\n", line):
                    print(line, end="", file=sys.stderr, flush=True)
                else:
                    kept.write(line)
    if child.returncode:
        raise ValueError(f"LupaBench ended with status {child.returncode}: see {log}")
    # The first line says which cases and which kernel.
    if len(log.read_text().splitlines()) < 2:
        log.unlink()


@contextmanager
def alone(output):
    """Let no other run write the same results. It waits, and then finds them finished."""
    output.parent.mkdir(parents=True, exist_ok=True)
    with open(output.with_suffix(".lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            print(f"waiting for another run to finish {output.name}", file=sys.stderr)
            fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def run(options, pool, adapter, reader, folder, known="", settings=None, check=None):
    """The ledger of a finished run, made now if there is none. `known` is a digest of the reference
    parts, if any. The settings are those of the pool, unless others are given. `check` says whether
    a new run counts."""
    settings = POOLS[pool].options if settings is None else settings
    output = folder / named(options, pool, known, settings=settings)
    ledger = output / "ledger.json"
    with alone(output):
        if not ledger.exists():
            part = output.with_suffix(".part")
            shutil.rmtree(part, ignore_errors=True)
            command = [options.cli, "run", *source(pool, options.cases), *settings]
            command += [*CHOICE, "--jobs", str(options.jobs), "--adapter", adapter, "--output", part]
            if reader:
                command += ["--reference-adapter", reader]
            quietly(command, output.with_suffix(".log"))
            if check:
                check()
            # What has no ledger is not finished, so nobody reads it.
            shutil.rmtree(output, ignore_errors=True)
            part.rename(output)
    return ledger


def contents(folder):
    """One digest for all files of a folder."""
    return fingerprint("+".join(f"{p.name}:{sha(p)}" for p in sorted(folder.iterdir())))


def reference(options, pool):
    """Every answer of the reader, in a folder that gives them back, and the ledger of that run. The
    kernel in it is the toy one, which has no part in any comparison. The reader is asked before the
    kernel, so its answers do not depend on it."""
    folder = options.output / "references" / named(options, pool, programs(options.cli, options.reader))
    toy = options.cli.with_name("lupabench-toy-adapter")
    with alone(folder):
        if not (folder / "digest").exists():
            shutil.rmtree(folder, ignore_errors=True)
            (folder / "reader").mkdir(parents=True)
            print(f"{pool}: recording the reference parts", file=sys.stderr)
            run(options, pool, toy, between("keep", folder / "reader", options.reader), folder / "run")
            # What the reader had written when its time was up.
            for part in (folder / "reader").glob("*.part"):
                part.unlink()
            (folder / "digest").write_text(contents(folder / "reader") + "\n")
    if (folder / "digest").read_text().strip() != contents(folder / "reader"):
        raise ValueError(f"the recorded reference parts have changed: remove {folder}")
    return folder, run(options, pool, toy, None, folder / "run")


def hello(adapter):
    asked = encode(dict(protocol="lupabench/1", op="hello"))
    said = json.loads(subprocess.run(adapter, input=asked, stdout=-1, check=True).stdout)
    return said["kernel"], said["version"]


# Comparing.


def outcome(row):
    """What a case counts as. The benchmark itself cannot convert every found history: that is no
    fault of a kernel."""
    verdict, cause = row["verdict"], row.get("cause") or ""
    if verdict == "reference-invalid" or (
        verdict == "unsupported-feature" and cause.startswith("history:")
    ):
        return "unusable"
    if grade := row.get("grade"):
        return grade
    return "unsupported" if verdict == "unsupported-feature" else verdict


def shaped(row):
    """Whether a part that its own kernel calls invalid would be right otherwise. It changes no score."""
    return (row.get("comparison") or {}).get("uncertified") in ("match", "match-loose") and not row.get("fault")


def alike_in_numbers(a, b):
    """Whether two parts have the same volume, area and box. Then they may be the same part."""
    if any(abs(a[k] - b[k]) > STRICT * max(abs(a[k]), abs(b[k])) for k in ("volume", "area")):
        return False
    boxes = [x["bbox"]["min"] + x["bbox"]["max"] for x in (a, b)]
    return math.dist(*boxes) <= STRICT * math.dist(boxes[0][:3], boxes[0][3:])


def suspects(ledgers, family):
    """The cases in which two unrelated kernels may have made the same part, and both are wrong by the
    reference."""
    out = []
    rows = {name: {r["id"]: r for r in data["rows"]} for name, data in ledgers.items()}
    for a, b in combinations(rows, 2):
        for key in rows[a] if family[a] != family[b] else ():
            one, other = rows[a][key], rows[b][key]
            if outcome(one) == outcome(other) == "wrong" and alike_in_numbers(one["result"], other["result"]):
                out.append((key, a, b))
    return out


def agreed(options, pool, kernels, paths, reader):
    """The suspects that did make the same part. The judge says so, with the part of one kernel as the
    reference for that of the other. Numbers alone do not show where a hole is."""
    ledgers = {name: read_dev(path)[0] for name, path in paths.items()}
    pairs = suspects(ledgers, {k.name: k.family for k in kernels})
    kernels = {k.name: k for k in kernels}
    words = source(pool, options.cases)
    limits = LONG if {*LONG} <= {*POOLS[pool].options} else ()
    # The pairs are kept by name, so the names count too.
    about = [programs(options.cli, ROOT / "tools/stand_in.py"), str(STRICT)]
    for name, path in paths.items():
        k = kernels[name]
        about += [name, k.family, sha(k.adapter), path.parent.name, sha(path)]
    kept = options.output / "agreed" / f"{pool}-{fingerprint(json.dumps(about))[:8]}.json"
    with alone(kept):
        if not kept.exists():
            with tempfile.TemporaryDirectory(dir=options.output) as temp:
                scratch = Path(temp).resolve()
                keys = sorted({key for key, *_ in pairs})
                requests = {}
                if pool == "abc" and keys:
                    print(f"{pool}: holding the parts of two kernels to each other", file=sys.stderr)
                    asked = [(pool, [*words, "--reference-adapter", reader])]
                    toy = options.cli.with_name("lupabench-toy-adapter")
                    files = speed.requests(options.cli, toy, asked, [(pool, key, 0) for key in keys], scratch)
                    requests = dict(zip(keys, files))

                def judged(pair):
                    key, a, b = pair
                    other = [sys.executable, "-S", "-E", ROOT / "tools/stand_in.py", kernels[b].adapter]
                    other += [requests[key]] if key in requests else []
                    command = [options.cli, "case", *words, *limits, "--id", key, "--adapter", kernels[a].adapter]
                    command += ["--reference-adapter", " ".join(map(str, other))]
                    done = subprocess.run(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
                    if done.returncode:
                        raise ValueError("the judge could not hold one part to another")
                    return outcome(json.loads(done.stdout)) == "right"

                with ThreadPoolExecutor(options.jobs) as threads:
                    found = [pair for pair, yes in zip(pairs, threads.map(judged, pairs)) if yes]
                kept.write_bytes(encode(found))
    return [tuple(pair) for pair in json.loads(kept.read_bytes())]


def settle(ledgers, same, found):
    """The outcome of each case for each kernel, and the cases that are scored for none. `same` has the
    pairs of kernels that made the same part, where the reference is another one."""
    rows = {name: {r["id"]: r for r in data["rows"]} for name, data in ledgers.items()}
    scored, unusable, open_ = {}, [], []
    disputed = {key for key, a, b in same if a in ledgers and b in ledgers}
    for key in next(iter(rows.values())):
        case = {name: found_rows[key] for name, found_rows in rows.items()}
        said = {name: outcome(row) for name, row in case.items()}
        if "unusable" in said.values():
            if not found or len({*said.values()}) > 1:
                # Without its name, which may be that of a found file.
                raise ValueError("a case has no usable reference for some kernels only")
            unusable.append(key)
        elif key in disputed:
            open_.append(key)
        else:
            scored[key] = said
    return scored, unusable, open_


def alike(ledgers, first):
    """Refuse results of other cases, other limits or another reference."""

    def settings(run):
        return {k: v for k, v in run.items() if k not in ("kernel", "build")}

    datas = [*ledgers.values()]
    if any(settings(d["run"]) != settings(datas[0]["run"]) for d in datas):
        raise ValueError("the kernels have other settings or another reference")
    if any([r["id"] for r in d["rows"]] != [r["id"] for r in datas[0]["rows"]] for d in datas):
        raise ValueError("the kernels have other cases")
    if first:
        lost = [[r["id"] for r in d["rows"] if outcome(r) == "unusable"] for d in (first, *datas)]
        if any(x != lost[0] for x in lost):
            raise ValueError("a kernel was not scored on the list of files that was made before")


def compare(pool, kernels, paths, cases, first=None, reader=None, same=()):
    """One set: the totals of each kernel, and the cases in which the kernels differ."""
    read = {name: read_dev(path) for name, path in paths.items()}
    ledgers = {name: data for name, (data, _) in read.items()}
    alike(ledgers, first)
    family = {k.name: k.family for k in kernels}
    found = POOLS[pool].answer == PART
    scored, unusable, open_ = settle(ledgers, same, found)
    out = dict(
        pool=pool,
        answer=POOLS[pool].answer,
        cases=len(next(iter(ledgers.values()))["rows"]),
        scored=len(scored),
        unusable=unusable,
        disputed=open_,
        # Another release of the kernel that reads the reference parts.
        unranked=[name for name in ledgers if found and family[name] == reader],
        kernels={},
    )
    for name, (data, digest) in read.items():
        totals = Counter(said[name] for said in scored.values())
        doubted = [r for r in data["rows"] if scored.get(r["id"], {}).get(name) == "invalid"]
        out["kernels"][name] = dict(
            outcomes={k: totals[k] for k in OUTCOMES},
            invalid_but_right=sum(map(shaped, doubted)),
            ledger=dict(sha256=digest, verdicts=dict(Counter(r["verdict"] for r in data["rows"]))),
        )
    if found:
        # Who is left out has no say in what is disputed.
        others = {name: {k: v for k, v in ledgers.items() if k != name} for name in ledgers}
        out["without"] = {n: len(settle(x, same, True)[0]) - len(scored) for n, x in others.items() if x}
    groups = defaultdict(list)
    for key, said in scored.items():
        if len({*said.values()}) > 1:
            groups[tuple(said.values())].append(key)
    about = Cases(cases, None) if not found else None
    out["differ"] = [
        dict(
            outcomes=dict(zip(ledgers, said)),
            ids=sorted(keys, key=lambda k: size(about, k)) if about else keys,
            families=dict(Counter(families(about, keys)).most_common()) if about else {},
        )
        for said, keys in sorted(groups.items(), key=lambda g: (-len(g[1]), g[0]))
    ]
    ranked = [name for name in ledgers if name not in out["unranked"]]
    out["best"] = best([scored[k] for k in scored], ranked)
    if about:
        parts = defaultdict(list)
        for key, said in scored.items():
            parts[about.read(key)[1]["family"]].append(said)
        out["families"] = {k: best(v, ranked) | dict(cases=len(v)) for k, v in sorted(parts.items())}
    return out


def best(cases, names):
    """The largest share of right parts that a kernel has."""
    shares = {n: sum(said[n] == "right" for said in cases) / len(cases) for n in names} if cases else {}
    top = max(shares.values(), default=None)
    return dict(right=top, kernels=[n for n in names if shares.get(n) == top])


# Speed.


def timings(options, kernels, ledgers, played):
    """Time all kernels in turns on parts that all of them get right."""
    pools = []
    for pool in TIMED:
        if pool in ledgers:
            words = source(pool, options.cases)
            if pool in played:
                words += ["--reference-adapter", played[pool]]
            pools.append((pool, words, *ledgers[pool].values()))
    chosen = speed.sample(pools, options.parts)
    if not chosen:
        return None
    adapters, names = [k.adapter for k in kernels], [k.name for k in kernels]
    with tempfile.TemporaryDirectory(dir=options.output) as temp:
        scratch = Path(temp).resolve()
        files = speed.requests(options.cli, adapters[0], pools, chosen, scratch)
        greeting = scratch / "hello.json"
        greeting.write_bytes(encode(speed.HELLO))
        for adapter in adapters:
            speed.usage(adapter, greeting, scratch, "hello")  # The first one reads the program from disk.
        asked = [*((file, scratch) for file in files), (greeting, scratch, "hello")]
        *data, start = speed.measure(adapters, asked, options.rounds)
    groups = []
    for faces, parts in speed.grouped(chosen, data):
        found = {name: {} for name in names}
        for key in ("wall", "memory"):
            totals, each = zip(*(speed.of(parts, side, key) for side in range(len(names))))
            least = min(totals, key=statistics.median)
            for name, total, one in zip(names, totals, each):
                found[name][key] = dict(total=statistics.median(total), each=one, more=speed.change(least, total))
        groups.append(dict(faces=faces, parts=len(parts), kernels=found))
    return dict(
        rounds=options.rounds,
        parts=len(chosen),
        groups=groups,
        start={
            name: {key: statistics.median(run[key] for run in side) for key in ("wall", "memory")}
            for name, side in zip(names, start)
        },
        measurements=[
            dict(pool=pool, id=key, faces=faces, kernels=dict(zip(names, sides)))
            for (pool, key, faces), sides in zip(chosen, data)
        ],
    )


def grown(options, kernels, ledgers):
    """How the time and memory of each kernel grow with the part (tools/growth.py)."""
    out = {}
    for k in kernels:
        path = ledgers[k.name].parent / "growth.json"
        if not path.exists():
            print(f"{k.name}: measuring the larger parts alone", file=sys.stderr)
            command = [sys.executable, "-B", ROOT / "tools/growth.py", "--suite", options.cases / "larger"]
            command += ["--ledger", ledgers[k.name], "--adapter", k.adapter, "--output", path]
            subprocess.run(command, check=True, stdout=subprocess.DEVNULL)
        out[k.name] = json.loads(path.read_bytes())["lines"]
    return out


# Saying it.


def table(*rows, right=0):
    """The first columns hold text, and the others numbers."""
    head, *rest = rows
    marks = ["---"] * (len(head) - right) + ["---:"] * right
    return ["| " + " | ".join(map(str, row)) + " |" for row in (head, marks, *rest)] + [""]


def percent(part, digits=1):
    # Rounded down, so that one failure in thousands does not read as 100%.
    return f"{math.floor(round(part * 100 * 10**digits, 6)) / 10**digits:.{digits}f}%"


def share(n, of):
    return f"{n:,} ({percent(n / of)})" if of else "–"


def listed(names):
    *first, last = names
    return f"{', '.join(first)} and {last}" if first else last


def catches(judge):
    """The smallest planted mistakes of a few kinds that are always caught."""
    limits = json.loads((ROOT / "baselines/planted-mistakes.json").read_bytes())["sets"].get(judge)
    if not limits:
        return None
    return ", ".join(text.format(f"{limits[k]:.4%}".rstrip("0%").rstrip(".") + "%") for k, text in TELLING.items())


def overview(report):
    names = [k["name"] for k in report["kernels"]]
    rows = [["Right", "Judged by", "Cases scored", *names]]
    for p in report["pools"]:
        cells = []
        for name in names:
            if name not in p["kernels"]:
                cells.append("not ranked")
                continue
            mark = " ¹" if name in p["unranked"] else ""
            cells.append(share(p["kernels"][name]["outcomes"]["right"], p["scored"]) + mark)
        rows.append([p["pool"], p["answer"], f"{p['scored']:,} of {p['cases']:,}", *cells])
    lines = table(*rows, right=1 + len(names))
    if any(p["unranked"] or len(p["kernels"]) < len(names) for p in report["pools"]):
        lines += [
            f"¹ Not ranked, because another release of it, {report['reader']}, reads the reference parts of found files. For "
            "the same reason it is not run where reading the file is the whole task.",
            "",
        ]
    return lines


def pool_section(p, names):
    names = [n for n in names if n in p["kernels"]]
    found = p["answer"] == PART
    lines = [f"### {p['pool']}", ""]
    rows = [["", *names]]
    for key, text in OUTCOMES.items():
        counts = [p["kernels"][n]["outcomes"][key] for n in names]
        if any(counts) or key in ("right", "wrong"):
            rows.append([text, *(f"{n:,}" for n in counts)])
        if key == "invalid" and any(counts):
            rows.append(["– of these, right in shape", *(f"{p['kernels'][n]['invalid_but_right']:,}" for n in names)])
    lines += table(*rows, right=len(names))
    if found:
        back = ", ".join(f"without {n} {more:,}" for n, more in p["without"].items() if more)
        lines += [
            f"Of {p['cases']:,} files, {len(p['unusable']):,} have no usable reference and {len(p['disputed']):,} are disputed."
            + (f" So many of the disputed ones would be scored {back}." if back else ""),
            "",
        ]
        usable = p["cases"] - len(p["unusable"])
        if len(p["disputed"]) > UNSETTLED * usable:
            lines += [
                f"**That is over {UNSETTLED:.0%} of the usable files, so this set needs better evidence** before its scores mean much.",
                "",
            ]
    if can := catches(POOLS[p["pool"]].judge):
        lines += [f"The judge always notices {can}.", ""]
    if p["differ"]:
        total = sum(len(d["ids"]) for d in p["differ"])
        lines += [f"The kernels differ in {total:,} cases:", ""]
        rows = [["Cases", *names, *([] if found else ["Families", "The smallest"])]]
        for d in p["differ"][:PATTERNS]:
            row = [f"{len(d['ids']):,}", *(d["outcomes"][n] for n in names)]
            if not found:
                kinds = [f"{k} {n}" for k, n in d["families"].items()]
                more = [f"{len(kinds) - NAMES} more"] if len(kinds) > NAMES else []
                row += [", ".join(kinds[:NAMES] + more), f"`{d['ids'][0]}`"]
            rows.append(row)
        lines += table(*rows)
        if hidden := p["differ"][PATTERNS:]:
            lines += [f"{sum(len(d['ids']) for d in hidden):,} more cases differ in {len(hidden):,} other ways.", ""]
    else:
        lines += ["The kernels do not differ in any case.", ""]
    return lines + guard(p)


def guard(p):
    """Does the set still tell the best kernels apart?"""
    if p["best"]["right"] is None:
        return []
    who = p["best"]["kernels"]
    text = f"The best {'is' if len(who) == 1 else 'are'} {listed(who)}, with {percent(p['best']['right'])} right."
    if p["best"]["right"] <= GUARD:
        return [text, ""]
    hard = [f"{k} ({percent(v['right'], 0)} of {v['cases']})" for k, v in p.get("families", {}).items() if v["right"] <= GUARD]
    text += f" That is over {GUARD:.0%}, so the set is a guard: it shows what breaks, and not which kernel is best."
    return [text + (f" Still open are {', '.join(hard)}." if hard else ""), ""]


def duration(seconds):
    return f"{1000 * seconds:,.0f} ms" if seconds < 1 else f"{seconds:,.1f} s"


def times(more):
    low, middle, high = (1 + more[k] for k in ("low", "change", "high"))
    return "least" if low == high == 1 else f"{middle:.2f}× ({low:.2f} to {high:.2f})"


def speed_section(report):
    s, names = report["speed"], [k["name"] for k in report["kernels"]]
    lines = ["### Speed and memory", ""]
    if not s:
        return [*lines, "Not measured: there is no part that all kernels get right.", ""]
    lines += [
        f"{s['parts']} parts that all kernels get right, {s['rounds']} times each and in turns, one request at a time.",
        "",
    ]
    rows = [["Faces", "Parts", "Kernel", "Typical", "Slow (95th percentile)", "Slowest", "Time in all", "Memory in all", "Largest memory"]]
    for g in s["groups"]:
        for i, n in enumerate(names):
            wall, memory = (g["kernels"][n][key] for key in ("wall", "memory"))
            head = [g["faces"], g["parts"]] if i == 0 else ["", ""]
            cells = [*map(duration, wall["each"]), times(wall["more"]), times(memory["more"])]
            rows.append([*head, n, *cells, f"{memory['each'][2] / 1024:,.0f} MiB"])
    lines += table(*rows, right=6)
    lines += [
        "*In all* compares the totals of a row with those of the kernel that needs the least, with the 95% interval. "
        "Starting the adapter is part of every request:",
        "",
    ]
    rows = [["", *names]]
    rows.append(["Start", *(duration(s["start"][n]["wall"]) for n in names)])
    rows.append(["Memory at the start", *(f"{s['start'][n]['memory'] / 1024:,.0f} MiB" for n in names)])
    return lines + table(*rows, right=len(names))


def growth_section(report):
    lines, names = report["growth"], [k["name"] for k in report["kernels"]]
    rows = [["The largest part of each design", "Holes", *names]]
    for first in next(iter(lines.values())):
        key = tuple(first[k] for k in ("family", "pattern", "way"))
        same_design = {
            n: next(x["points"][-1] for x in lines[n] if tuple(x[k] for k in ("family", "pattern", "way")) == key)
            for n in names
        }
        what = f"Plate, {key[1]}, {growth.WAYS[key[2]]}" if key[0] == "drilled" else f"Shaft, {key[1]}"
        rows.append([what, f"{same_design[names[0]]['holes']:,}", *(growth.cell(same_design[n]) for n in names)])
    return ["### How it grows", "", *table(*rows, right=len(names))]


def markdown(report):
    names = [k["name"] for k in report["kernels"]]
    lines = [f"**Kernels compared**, in the versions of {report['day']}.", ""]
    rows = [["Kernel", "Version", "Commit", "Adapter", "With gzip"]]
    for k in report["kernels"]:
        rows.append([k["name"], k["version"], f"`{k['commit'][:12]}`", *(f"{k['file'][x] / 1e6:,.1f} MB" for x in ("bytes", "gzip"))])
    lines += table(*rows, right=2)
    lines += overview(report)
    if missing := [p for p in POOLS if p not in {x["pool"] for x in report["pools"]}]:
        lines += [f"Not run: {', '.join(missing)}.", ""]
    for p in report["pools"]:
        lines += pool_section(p, names)
    if "speed" in report:
        lines += speed_section(report)
    if "growth" in report:
        lines += growth_section(report)
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--cli", type=Path, required=True)
    p.add_argument("--reader", type=Path, help="the adapter that reads the reference parts of found files")
    p.add_argument("--cases", type=Path, required=True, help="the folder of the pools")
    p.add_argument(
        "--kernel", nargs=4, action="append", required=True, metavar=("NAME", "ADAPTER", "SOURCE", "COMMIT")
    )
    p.add_argument("--pools", nargs="+", choices=POOLS, default=[*POOLS])
    p.add_argument("--day", default=date.today().isoformat(), help="on which the versions were chosen")
    p.add_argument("--commit", default="unknown", help="of LupaBench")
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--parts", type=int, default=100, help="to time. With 0 nothing is timed")
    p.add_argument("--rounds", type=int, default=speed.ROUNDS)
    p.add_argument("--output", type=Path, required=True)
    options = p.parse_args()
    pools = [pool for pool in POOLS if pool in options.pools]
    if any(POOLS[pool].answer == PART for pool in pools) != bool(options.reader):
        raise ValueError("found files need a --reader, and the other sets take none")
    for name in ("cli", "reader", "cases", "output"):
        if getattr(options, name):
            setattr(options, name, getattr(options, name).resolve())
    kernels = []
    for name, adapter, where, commit in sorted(options.kernel):
        adapter = Path(adapter).resolve()
        said, version = hello(adapter)
        kernels.append(Kernel(name, adapter, where, commit, version, kernel_family(said), sha(adapter)))
    if len({k.name for k in kernels}) < len(kernels):
        raise ValueError("a kernel is named twice")
    said, version = hello(options.reader) if options.reader else (None, None)
    reader = said and kernel_family(said)
    # Before any kernel runs.
    recorded = {pool: reference(options, pool) for pool in pools if POOLS[pool].answer == PART}
    played = {pool: between("play", folder / "reader") for pool, (folder, _) in recorded.items()}
    digests = {pool: (folder / "digest").read_text().strip() for pool, (folder, _) in recorded.items()}
    homes = {k.name: options.output / f"{k.name}-{programs(options.cli, k.adapter)}" for k in kernels}
    ledgers, results = {}, []
    for pool in pools:
        ledgers[pool] = {}
        for k in kernels:
            if pool in recorded and pool != "abc" and k.family == reader:
                continue
            print(f"{k.name}: {pool}", file=sys.stderr)
            ledgers[pool][k.name] = run(
                options, pool, k.adapter, played.get(pool), homes[k.name], digests.get(pool, "")
            )
        if not ledgers[pool]:
            raise ValueError(f"no kernel can be ranked on {pool}")
        first, same = None, ()
        if pool in recorded:
            first = read_dev(recorded[pool][1])[0]
            same = agreed(options, pool, kernels, ledgers[pool], played[pool])
        results.append(compare(pool, kernels, ledgers[pool], options.cases / pool, first, reader, same))
    report = dict(
        format=FORMAT,
        day=options.day,
        lupabench=dict(commit=options.commit, program=sha(options.cli)),
        machine=machine(),
        reader=said and f"{said} {version}",
        references=digests,
        kernels=[
            dict(name=k.name, version=k.version, source=k.source, commit=k.commit, program=k.build, file=speed.size(k.adapter))
            for k in kernels
        ],
        pools=results,
    )
    if options.parts:
        report["speed"] = timings(options, kernels, ledgers, played)
        if "larger" in ledgers:
            report["growth"] = grown(options, kernels, ledgers["larger"])
    for k in kernels:
        if sha(k.adapter) != k.build:
            raise ValueError(f"the adapter of {k.name} changed during the run")
    used = [options.cli, *([options.reader] if options.reader else []), *(k.adapter for k in kernels)]
    where = options.output / f"{options.day}-{programs(*used)}"
    where.mkdir(exist_ok=True)
    (where / "comparison.json").write_bytes(encode(report))
    text = markdown(report)
    (where / "comparison.md").write_text(text)
    print(text)
    print(f"Every case is in {where / 'comparison.json'}. It names found files, so keep it private.", file=sys.stderr)


def shown(path):
    """A path as far as the folder of a set. What comes after it may name a found file."""
    parts = Path(path).parts
    for i, part in enumerate(parts):
        if any(re.fullmatch(rf"{pool}(-[0-9a-f]{{8}})?", part) for pool in POOLS):
            return Path(*parts[: i + 1])
    return path


if __name__ == "__main__":
    try:
        main()
    except subprocess.CalledProcessError as error:
        # Its command may name a found file.
        program = error.cmd[0] if isinstance(error.cmd, list) else error.cmd
        raise SystemExit(f"compare: {Path(program).name} ended with status {error.returncode}") from None
    except OSError as error:
        where = f": {shown(error.filename)}" if error.filename else ""
        raise SystemExit(f"compare: {error.strerror or type(error).__name__}{where}") from None
    except ValueError as error:
        raise SystemExit(f"compare: {error}") from error
