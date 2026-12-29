"""Is the later of two builds slower, or does it need more memory?

Times from two separate runs say little: the same build took three to five times as long on a
busy machine. So this runs both builds in turns, one request at a time, on parts that both get
right. It fails when a group of parts is clearly slower or clearly needs more memory. See
docs/speed-and-memory.md."""

import argparse
from bisect import bisect_left
from concurrent.futures import ThreadPoolExecutor
import gzip
import hashlib
from itertools import zip_longest
import json
import math
import os
from pathlib import Path
import select
import signal
import statistics
import subprocess
import sys
import tempfile
import time
import traceback

from campaign import made_by
from intelligence import read_dev
from suites import encode

FORMAT = "lupabench.speed/2"
# A smaller change is not called one.
LIMIT = 0.10
# Parts are grouped by their number of faces: up to the first, up to the second, and so on.
FACES = (6, 20, 100)
ROUNDS = 9
# Every part was built within a minute before, or it would not be in the sample.
SECONDS = 60
MEASURES = ("wall", "cpu", "memory")
# What a group can fail for. More CPU time in less time is a kernel that uses more cores.
HELD = dict(wall="slower", memory="more memory")
HELLO = dict(protocol="lupabench/1", op="hello")
SHOWN = 5


class Slow(ValueError):
    """A request took longer than it may."""


def ends(pid, limit):
    """Whether a process ends by a time of the performance counter."""
    watch = os.pidfd_open(pid)
    try:
        # Readable as soon as the process has ended.
        waiting = select.poll()
        waiting.register(watch, select.POLLIN)
        left = limit - time.perf_counter()
        return left > 0 and bool(waiting.poll(left * 1000))
    finally:
        os.close(watch)


def usage(adapter, request, scratch, status="ok", seconds=None):
    """The wall and CPU time in seconds and the peak memory in KiB of one request, and the time
    in seconds that the kernel gives itself.

    GNU time starts the adapter. Started from here, the adapter would be charged for the
    memory of Python."""
    seconds = SECONDS if seconds is None else seconds
    peak, answer = scratch / "peak", scratch / "answer"
    command = ["/usr/bin/time", "-f", "%M", "-o", str(peak), str(adapter)]
    with open(request, "rb") as stdin, open(answer, "wb") as stdout:
        start = time.perf_counter()
        child = subprocess.Popen(
            command, stdin=stdin, stdout=stdout, stderr=subprocess.DEVNULL, start_new_session=True
        )
        done = False
        try:
            done = ends(child.pid, start + seconds)
        finally:
            if not done:
                # With all that it started, whatever went wrong.
                os.killpg(child.pid, signal.SIGKILL)
                child.wait()
        if not done:
            raise Slow(f"{adapter} took more than {seconds} s for a case that it got right before")
        _, ended, used = os.wait4(child.pid, 0)
        wall = time.perf_counter() - start
    child.returncode = os.waitstatus_to_exitcode(ended)
    said = {} if child.returncode else json.loads(answer.read_bytes())
    body = said.get("body") or {}
    # A volume that is no number is null.
    if said.get("status") != status or (status == "ok" and body.get("volume") is None):
        raise ValueError(f"{adapter} failed on a case that it got right before")
    own = body.get("ms")
    return dict(
        wall=wall,
        cpu=used.ru_utime + used.ru_stime,
        memory=int(peak.read_text().split()[-1]),
        own=own and own / 1000,
    )


def turns(lists):
    """One of each list, then the next of each."""
    return [x for row in zip_longest(*lists) for x in row if x is not None]


def right(path):
    """The number of faces of each part that a build got right."""
    return {
        r["id"]: r["result"]["fev"][0]
        for r in read_dev(path)[0]["rows"]
        if (r["grade"] == "right" if "grade" in r else r["verdict"] == "match") and "must_refuse" not in r
    }


def sample(pools, count):
    """The pool, name and faces of parts that all builds got right, spread evenly over the
    groups and in each over the pools. Always the same ones for the same results."""
    groups = [{} for _ in range(len(FACES) + 1)]
    for name, _, *ledgers in pools:
        builds = [right(path) for path in ledgers]
        for key in sorted(set.intersection(*map(set, builds)), key=lambda key: hashlib.sha256(key.encode()).digest()):
            # One kernel may cut a round face in two where another one does not.
            faces = min(build[key] for build in builds)
            groups[bisect_left(FACES, faces)].setdefault(name, []).append((name, key, faces))
    return turns(turns(group.values()) for group in groups)[:count]


def requests(cli, adapter, pools, chosen, scratch):
    """Ask LupaBench for the request of each part."""
    options = {name: words for name, words, *_ in pools}
    commands, files = [], []
    for name, key, _ in chosen:
        commands.append([cli, "case", *options[name], "--id", key, "--adapter", adapter, "--output", scratch / name])
        files.append(scratch / name / key.replace("/", "_") / "request.json")

    def ask(command):
        done = subprocess.run(command, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        # The command and what it says may name a found file.
        if done.returncode:
            raise ValueError(f"LupaBench could not repeat a case: status {done.returncode}")

    with ThreadPoolExecutor(4) as pool:
        list(pool.map(ask, commands))
    return files


def measure(adapters, requests, rounds):
    """For each request and each build, one measurement in every round."""
    data = [tuple([] for _ in adapters) for _ in requests]
    for r in range(rounds):
        for i, request in enumerate(requests):
            # The first one finds the machine in another state than the next, so they take turns.
            for side in range(len(adapters)):
                side = (side + r + i) % len(adapters)
                data[i][side].append(usage(adapters[side], *request))
    return data


def outside(rounds):
    """How many of the lowest and of the highest rounds to leave out, so that the range of the
    others holds the true middle in at least 95 of 100 tries, however the noise is spread. Each
    round is above or below the middle like a coin. With nine rounds it is one at each end."""
    out, chance = -1, 0.0
    while (chance := chance + 2 * math.comb(rounds, out + 1) / 2**rounds) <= 0.05:
        out += 1
    if out < 0:
        raise ValueError("measure at least six rounds")
    return out


def change(before, after):
    """How much more the later build needs, from one total for each round: the middle of all rounds
    and its 95% interval. A round is compared with itself, so a slow moment hits both builds."""
    # Rounded, because 110 / 100 - 1 is a little more than 0.1.
    ratios = sorted(round(b / a - 1, 9) for a, b in zip(before, after, strict=True))
    out = outside(len(ratios))
    return dict(change=statistics.median(ratios), low=ratios[out], high=ratios[-1 - out])


def say(low, high, more="slower", less="faster"):
    """What the interval allows to say about the limit."""
    if low > LIMIT:
        return f"**{more}**"
    if high > LIMIT:
        return "Cannot tell"
    if high < -LIMIT:
        return f"**{less}**"
    return "The same" if low >= -LIMIT else f"Not {more}"


def spread(values):
    """The typical, the slow and the worst of some parts."""
    values = sorted(values)
    return statistics.median(values), values[math.ceil(0.95 * len(values)) - 1], values[-1]


def grouped(chosen, data):
    """The measurements of all parts, and those of each group that has some."""
    yield "all", data
    names = [f"up to {FACES[0]}", *(f"{a + 1} to {b}" for a, b in zip(FACES, FACES[1:])), f"over {FACES[-1]}"]
    for i, name in enumerate(names):
        if parts := [x for x, (_, _, faces) in zip(data, chosen) if bisect_left(FACES, faces) == i]:
            yield name, parts


def of(parts, side, key):
    """One measure of one build: the total of each round, and what is typical, slow and worst for a part."""
    totals = [sum(run[key] for run in rounds) for rounds in zip(*(p[side] for p in parts))]
    return totals, spread([statistics.median(run[key] for run in p[side]) for p in parts])


def summary(chosen, data):
    """Each measure for all parts and for each group: totals of a round, their change, and what is
    typical, slow and worst for a part."""
    out = []
    for name, parts in grouped(chosen, data):
        found = dict(faces=name, cases=len(parts))
        for key in MEASURES:
            totals, each = zip(*(of(parts, side, key) for side in (0, 1)))
            found[key] = dict(
                before=statistics.median(totals[0]), after=statistics.median(totals[1]), **change(*totals), each=each
            )
        own = [[run["own"] for p in parts for run in p[side]] for side in (0, 1)]
        found["own"] = [statistics.median(x) if None not in x else None for x in own]
        out.append(found)
    return out


def slower(chosen, data):
    """Parts whose fastest run now is far above their slowest run before."""
    found = []
    for (_, key, _), sides in zip(chosen, data):
        old, new = (pick(run["wall"] for run in side) for pick, side in zip((max, min), sides))
        if new > 1.25 * old and new - old > 0.005:
            found.append(dict(id=key, before=old, after=new))
    return sorted(found, key=lambda x: x["before"] / x["after"])


def size(adapter):
    data = adapter.read_bytes()
    return dict(bytes=len(data), gzip=len(gzip.compress(data, mtime=0)))


def worse(report):
    """The groups that fail, and for what."""
    return [(g["faces"], text) for key, text in HELD.items() for g in report["groups"] if g[key]["low"] > LIMIT]


def markdown(r):
    if not r["cases"]:
        return "**Speed and memory.** Not measured: no part that both builds get right.\n"
    failed = worse(r)
    unsure = any(g[key]["low"] <= LIMIT < g[key]["high"] for g in r["groups"] for key in HELD)
    said = "; ".join(f"**{text}** with {faces} faces" if faces != "all" else f"**{text}** in all" for faces, text in failed)
    said = said or ("no group is clearly worse, and for some it cannot tell" if unsure else "no group is worse")
    lines = [
        f"**Speed and memory** of {r['cases']} parts that both builds get right, {r['rounds']} times each and in turns: {said}.",
        "",
        "| | Faces | Parts | Before | Now | Change | 95% interval | |",
        "|---|---|---:|---:|---:|---:|---:|---|",
    ]
    for key, text, words in (
        ("wall", "Time", ("slower", "faster")),
        ("memory", "Memory", ("more", "less")),
        ("cpu", "CPU time", ("more", "less")),
    ):
        for g in r["groups"] if key in HELD else r["groups"][:1]:
            x = g[key]
            before, after = (
                f"{x[side] / 1024 / g['cases']:,.1f} MiB" if key == "memory" else f"{x[side]:,.2f} s"
                for side in ("before", "after")
            )
            lines.append(
                f"| {text} | {g['faces']} | {g['cases']} | {before} | {after} | {x['change']:+.1%} | "
                f"{x['low']:+.1%} to {x['high']:+.1%} | {say(x['low'], x['high'], *words)} |"
            )
            text = ""
    lines += [
        "",
        f"Time is that of one round over all parts of a row, and memory the mean of their peaks. A group fails when the whole "
        f"interval is above {LIMIT:+.0%}. CPU time fails nothing.",
        "",
        "| Faces | Typical part | Slow (95th percentile) | Slowest | The kernel's own time, typical | Largest memory |",
        "|---|---:|---:|---:|---:|---:|",
    ]

    def pair(before, after, unit="ms", digits=1):
        return f"{before:,.{digits}f} → {after:,.{digits}f} {unit}"

    for g in r["groups"]:
        cells = [pair(*(1000 * x for x in both)) for both in zip(*g["wall"]["each"])]
        cells.append(pair(*(1000 * x for x in g["own"])) if None not in g["own"] else "not given")
        cells.append(pair(*(x[2] / 1024 for x in g["memory"]["each"]), "MiB", 0))
        lines.append(f"| {g['faces']} | {' | '.join(cells)} |")
    start = [{key: statistics.median(run[key] for run in side) for key in MEASURES} for side in r["start"]]
    program = [f"{x['bytes'] / 1e6:,.1f} MB ({x['gzip'] / 1e6:,.1f} MB with gzip)" for x in r["programs"]]
    lines += [
        "",
        f"Starting the adapter is part of every request: {pair(*(1000 * x['wall'] for x in start))} and "
        f"{pair(*(x['memory'] / 1024 for x in start), 'MiB')}. Its file has {program[0]} before and {program[1]} now.",
        "",
    ]
    if slow := r["slower"]:
        found = ", ".join(f"`{x['id']}` ({pair(1000 * x['before'], 1000 * x['after'], digits=0)})" for x in slow[:SHOWN])
        more = f" and {len(slow) - SHOWN} more" if len(slow) > SHOWN else ""
        lines += [f"Slower in every round: {found}{more}.", ""]
    return "\n".join(lines)


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--cli", type=Path, required=True)
    p.add_argument("--before", type=Path, required=True, help="the adapter of the first build")
    p.add_argument("--after", type=Path, required=True, help="the adapter of the later build")
    p.add_argument("--reference-adapter", type=Path)
    p.add_argument(
        "--pool",
        nargs=4,
        action="append",
        required=True,
        metavar=("NAME", "CASES", "BEFORE", "AFTER"),
        help="its suite or corpus, and the ledgers of both builds",
    )
    p.add_argument("--count", type=int, default=100, help="parts over all pools")
    p.add_argument("--rounds", type=int, default=ROUNDS)
    p.add_argument("--whole", action="store_true", help="fail when there are fewer parts than that")
    p.add_argument("--output", type=Path, required=True)
    options = p.parse_args()
    if options.count < 1:
        raise ValueError("measure at least one part")
    outside(options.rounds)
    pools = []
    for name, cases, *ledgers in options.pool:
        words = ["--suite" if Path(cases, "manifest.json").exists() else "--corpus", cases]
        ledgers = [*map(Path, ledgers)]
        if read_dev(ledgers[-1])[0]["run"]["reference"] == "brep":
            words += ["--reference-adapter", options.reference_adapter]
        pools.append((name, words, *ledgers))
    adapters = (options.before.resolve(), options.after.resolve())
    for name, _, *ledgers in pools:
        for adapter, ledger in zip(adapters, ledgers):
            if not made_by(adapter, read_dev(ledger)[0]["run"].get("build")):
                raise ValueError(f"{name}: {adapter} is not the one that made {ledger}")
    chosen = sample(pools, options.count)
    if options.whole and len(chosen) < options.count:
        raise ValueError(f"both builds get only {len(chosen)} parts right, and the sample has {options.count}")
    options.output.mkdir(parents=True, exist_ok=True)
    report = dict(format=FORMAT, cases=len(chosen), rounds=options.rounds, limit=LIMIT)
    if chosen:
        with tempfile.TemporaryDirectory(dir=options.output) as temp:
            scratch = Path(temp).resolve()
            files = requests(options.cli.resolve(), adapters[1], pools, chosen, scratch)
            hello = scratch / "hello.json"
            hello.write_bytes(encode(HELLO))
            for adapter in adapters:
                usage(adapter, hello, scratch, "hello")  # The first one reads the program from disk.
            asked = [*((file, scratch) for file in files), (hello, scratch, "hello")]
            *data, start = measure(adapters, asked, options.rounds)
        report |= dict(
            groups=summary(chosen, data),
            slower=slower(chosen, data),
            start=start,
            programs=[size(adapter) for adapter in adapters],
            measurements=[
                dict(pool=pool, id=key, faces=faces, before=sides[0], after=sides[1])
                for (pool, key, faces), sides in zip(chosen, data)
            ],
        )
    (options.output / "speed.json").write_bytes(encode(report))
    (options.output / "speed.md").write_text(markdown(report))
    print(markdown(report))
    # Without a part nobody knows whether the build is slower.
    return 2 if not chosen else 1 if worse(report) else 0


if __name__ == "__main__":
    try:
        sys.exit(main())
    except Exception as error:
        # Python itself would end with status 1, and that says that a build is worse.
        if not isinstance(error, (ValueError, subprocess.CalledProcessError)):
            traceback.print_exc()
        print(f"speed: {error}", file=sys.stderr)
        sys.exit(2)
