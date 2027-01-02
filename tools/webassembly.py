"""Do the WebAssembly builds of the kernels give the same answers as the desktop builds?

This runs the generated pools with the desktop build of each kernel, and with its WebAssembly
build in Node and in browsers. It lists every case whose verdict or grade differs, and measures
time, memory and file size. `tools/kernel.py wasm` builds the kernels and calls this. See
docs/webassembly.md."""

import argparse
from collections import Counter, namedtuple
from contextlib import contextmanager
import copy
from datetime import date
from functools import partial
from http.client import HTTPException
import json
from pathlib import Path
import re
import statistics
import subprocess
import sys
import tempfile

import speed
from campaign import fingerprint, sha
from compare import POOLS as POOLED
from compare import duration, hello, listed, named, run, table
from intelligence import read_dev
from repeat import machine
from suites import encode

sys.path.insert(0, str(Path(__file__).resolve().parent / "wasm"))
from ask import ask, call

FORMAT = "lupabench.webassembly/1"
WASM = Path(__file__).resolve().parent / "wasm"
POOLS = ("precision", "boundary", "features", "refusals", "live", "richer", "synthetic", "larger")
# Those with parts of an everyday size. The larger ones are run, and not timed one by one.
TIMED = ("precision", "boundary", "features", "synthetic")
DESKTOP = "desktop"
# How to open a page, without a window. {} is an empty folder for the profile.
BROWSERS = dict(
    chrome=("google-chrome", "--headless=new", "--user-data-dir={}", "--no-first-run", "--disable-extensions"),
    firefox=("firefox", "--headless", "--no-remote", "--profile", "{}"),
)
HOSTS = ("node", *BROWSERS)
# What runs a program there.
SCRIPTS = ("host.mjs", "session.mjs", "worker.mjs", "page.mjs", "serve.mjs", "ask.py")
# How long a host may take to start, and a healthy one to say hello, in seconds.
PATIENCE = 120
# Each of these parts may need more than a gigabyte.
AT_ONCE = dict(larger=3)
# As in a comparison of kernels, which leaves out the requests that must be refused.
SETTINGS = {pool: POOLED[pool].options if pool in POOLED else () for pool in POOLS}
SHOWN = 12

Kernel = namedtuple("Kernel", "name adapter program full source commit version")


# Running.


@contextmanager
def served(program, host, scratch):
    """The address at which a WebAssembly build answers, and what is known about its host."""
    with tempfile.TemporaryDirectory(dir=scratch, ignore_cleanup_errors=True) as profile:
        browser = [word.format(profile) for word in BROWSERS.get(host, ())]
        command = ["node", WASM / "serve.mjs", program, str(PATIENCE), *browser]
        # It ends when its standard input does, so also when this program is stopped.
        with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as server:
            address = server.stdout.readline().strip()
            if not address:
                raise ValueError(f"{host} did not start")
            yield address, json.loads(call(address, "about"))
            if server.poll() is not None:
                raise ValueError(f"{host} ended during the run")


def alive(address, host):
    """Stop unless the kernel still answers there. If the host has ended, its last cases crashed, and no
    kernel did that."""
    try:
        answer, did = ask(address, encode(speed.HELLO), PATIENCE)
        well = not did["code"] and json.loads(answer)["status"] == "hello"
    except (OSError, HTTPException, ValueError):
        well = False
    if not well:
        raise ValueError(f"{host} ended during the run")


def host_name(agent):
    """The name and version of a host, out of all that a browser says about itself."""
    return " ".join(re.search(r"(Node\.js|Chrome|Firefox)[ /]([\d.]+)", agent).groups())


def adapter(address):
    words = [sys.executable, "-S", "-E", str(WASM / "ask.py"), address]
    if any(len(w.split()) != 1 for w in words):
        raise ValueError("the path to LupaBench cannot have spaces")
    return " ".join(words)


def used(*paths):
    return fingerprint("+".join(sha(p) for p in paths))[:8]


def ran(options, k, host, folder, pools):
    """The ledger of every pool with one build of one kernel. Finished runs are used again."""
    asked = {pool: copy.copy(options) for pool in pools}
    if host != DESKTOP:
        for pool, one in asked.items():
            one.jobs = min(options.jobs, AT_ONCE.get(pool, options.jobs))
    paths = {
        pool: folder / named(one, pool, "", settings=SETTINGS[pool]) / "ledger.json" for pool, one in asked.items()
    }

    def go(command, check=None):
        for pool, one in asked.items():
            print(f"{k.name}, {host}: {pool}", file=sys.stderr)
            run(one, pool, command, None, folder, settings=SETTINGS[pool], check=check)

    if host == DESKTOP:
        go(k.adapter)
    elif not all(path.exists() for path in paths.values()):
        with served(k.program, host, options.output) as (address, _):
            go(adapter(address), partial(alive, address, host))
    return paths


# Comparing.


def said(row):
    """What a case counts as."""
    return row["verdict"] + (f", {row['grade']}" if row.get("grade") else "")


def far(a, b):
    """How far two parts are from each other, as a share of the volume or the area."""
    a, b = a.get("result"), b.get("result")
    if not a or not b:
        return None
    return max(abs(a[k] - b[k]) / max(abs(a[k]), abs(b[k]), 1e-300) for k in ("volume", "area"))


def differences(before, after):
    """Every case of a set whose verdict or grade is another one than on the desktop."""
    a, b = ({r["id"]: r for r in read_dev(path)[0]["rows"]} for path in (before, after))
    if [*a] != [*b]:
        raise ValueError(f"{after} has other cases than {before}")
    out, moved = [], []
    for key in a:
        if said(a[key]) != said(b[key]):
            out.append(dict(id=key, desktop=said(a[key]), here=said(b[key]), cause=b[key].get("cause")))
        elif (distance := far(a[key], b[key])) is not None:
            moved.append(distance)
    return dict(differ=out, compared=len(moved), exact=sum(x == 0 for x in moved), largest=max(moved, default=None))


# Measuring.


def timings(options, kernels, ledgers):
    """Time every build in turns, on parts that all of them get right."""
    pools = []
    for pool in TIMED:
        if pool in options.pools:
            builds = [ledgers[k.name, host][pool] for k in kernels for host in (DESKTOP, *options.hosts)]
            pools.append((pool, ["--suite", options.cases / pool], *builds))
    chosen = speed.sample(pools, options.parts)
    if not chosen:
        return None
    out = dict(rounds=options.rounds, parts=len(chosen), kernels={})
    for k in kernels:
        # One kernel at a time: an open browser takes memory, and some of the processor.
        print(f"{k.name}: measuring", file=sys.stderr)
        with tempfile.TemporaryDirectory(dir=options.output) as temp:
            scratch = Path(temp).resolve()
            files = speed.requests(options.cli, k.adapter, pools, chosen, scratch)
            out["kernels"][k.name] = turns(options, k, files, scratch)
    out["faces"] = [faces for *_, faces in chosen]
    return out


def turns(options, k, files, scratch):
    """For each host, one time and one memory for every part and round, and what starting takes."""
    hosts = [DESKTOP, *options.hosts]
    data = {host: [[] for _ in files] for host in hosts}
    about = {}

    def once(host, i, address):
        if host == DESKTOP:
            used = speed.usage(k.adapter, files[i], scratch)
            data[host][i].append(dict(wall=used["wall"], memory=used["memory"] * 1024))
            return
        try:
            answer, did = ask(address, files[i].read_bytes(), speed.SECONDS)
        except TimeoutError:
            raise speed.Slow(f"{k.name} took more than {speed.SECONDS} s in {host} for a case that it got right before")
        if did["code"] or json.loads(answer).get("status") != "ok":
            raise ValueError(f"{k.name} failed in {host} on a case that it got right before")
        data[host][i].append(dict(wall=did["ms"] / 1000, memory=did["bytes"]))

    def rounds(addresses, left):
        if left:
            host, *rest = left
            with served(k.program, host, options.output) as (address, what):
                about[host] = what
                rounds(addresses | {host: address}, rest)
            return
        for r in range(options.rounds):
            for i in range(len(files)):
                for at in range(len(hosts)):
                    host = hosts[(at + r + i) % len(hosts)]
                    once(host, i, addresses.get(host))

    rounds({}, options.hosts)
    greeting = scratch / "hello.json"
    greeting.write_bytes(encode(speed.HELLO))
    start = [speed.usage(k.adapter, greeting, scratch, "hello")["wall"] for _ in range(options.rounds)]
    return dict(
        data=data,
        start={DESKTOP: statistics.median(start), **{h: about[h]["compile"] / 1000 for h in options.hosts}},
    )


def size(path):
    return speed.size(path) if path else None


# Saying it.


def megabytes(n):
    return f"{n / 1e6:,.1f} MB"


def sizes(report):
    rows = [["Kernel", "Version", "Desktop", "WebAssembly", "With gzip", "And file translators", "With gzip"]]
    for k in report["kernels"]:
        files = [k["files"][DESKTOP]["bytes"], *(k["files"][x][y] for x in ("wasm", "full") if k["files"][x] for y in ("bytes", "gzip"))]
        cells = [*map(megabytes, files), *(["–"] * (5 - len(files)))]
        rows.append([k["name"], f"{k['version']} (`{k['commit'][:12]}`)", *cells])
    return table(*rows, right=5)


def verdicts(report):
    names = [k["name"] for k in report["kernels"]]
    rows = [["Cases with another verdict or grade than on the desktop", "Cases", *(f"{n}, {h}" for n in names for h in report["hosts"])]]
    for p in report["pools"]:
        rows.append([p["pool"], f"{p['cases']:,}", *(f"{len(p['kernels'][n][h]['differ']):,}" for n in names for h in report["hosts"])])
    lines = table(*rows, right=len(rows[0]) - 1)
    found = [(n, h, p["pool"], d) for n in names for h in report["hosts"] for p in report["pools"] for d in p["kernels"][n][h]["differ"]]
    if found:
        # The same case usually differs in every host.
        grouped = {}
        for n, h, pool, d in found:
            grouped.setdefault((n, pool, d["id"], d["desktop"], d["here"], d["cause"]), []).append(h)
        rows = [["Kernel", "Case", "Desktop", "WebAssembly", "Where", "Why"]]
        for (n, pool, key, before, here, cause), hosts in grouped.items():
            rows.append([n, f"`{pool}` `{key}`", before, here, listed(hosts), (cause or "–").replace("|", "/")])
        lines += table(*rows[: SHOWN + 1])
        if len(rows) > SHOWN + 1:
            lines += [f"{len(rows) - 1 - SHOWN:,} more are in `webassembly.json`.", ""]
    else:
        lines += ["**No verdict and no grade differs.**", ""]
    largest = [d["largest"] for p in report["pools"] for n in names for d in p["kernels"][n].values() if d["largest"] is not None]
    if largest:
        compared, exact = (sum(d[x] for p in report["pools"] for n in names for d in p["kernels"][n].values()) for x in ("compared", "exact"))
        lines += [
            f"Of {compared:,} parts with the same verdict, {exact:,} have exactly the same volume and area as on the desktop. "
            f"The others are off by a share of {max(largest):.1g} at most.",
            "",
        ]
    return lines


def total(sides, key):
    """The middle of the totals of all rounds."""
    return statistics.median(sum(part[r][key] for part in sides) for r in range(len(sides[0])))


def speed_section(report):
    s = report["speed"]
    if not s:
        return ["Not timed: there is no part that every build gets right.", ""]
    lines = [f"{s['parts']} parts that every build gets right, {s['rounds']} times each and in turns, one request at a time.", ""]
    rows = [["Kernel", "Where", "Start", "Typical", "Slow (95th percentile)", "Slowest", "Time in all", "Typical memory", "Largest memory"]]
    for n, k in s["kernels"].items():
        for i, (host, sides) in enumerate(k["data"].items()):
            each = speed.spread([statistics.median(x["wall"] for x in part) for part in sides])
            memory = speed.spread([max(x["memory"] for x in part) for part in sides])
            totals = [[sum(part[r]["wall"] for part in side) for r in range(s["rounds"])] for side in (k["data"][DESKTOP], sides)]
            more = speed.change(*totals)
            ratio = "1" if host == DESKTOP else f"{1 + more['change']:.1f}× ({1 + more['low']:.1f} to {1 + more['high']:.1f})"
            cells = [duration(k["start"][host]), *map(duration, each), ratio, *(f"{memory[x] / 2**20:,.0f} MiB" for x in (0, 2))]
            rows.append([n if i == 0 else "", host, *cells])
    return lines + table(*rows, right=7)


def markdown(report):
    lines = [f"**WebAssembly builds** of {report['day']}, in {listed([*report['hosts'].values()])}.", ""]
    lines += sizes(report) + verdicts(report)
    return "\n".join(lines + (speed_section(report) if "speed" in report else []))


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--cli", type=Path, required=True)
    p.add_argument("--cases", type=Path, required=True, help="the folder of the pools")
    p.add_argument(
        "--kernel",
        nargs=6,
        action="append",
        required=True,
        metavar=("NAME", "ADAPTER", "WASM", "WITH_TRANSLATORS", "SOURCE", "COMMIT"),
        help="the desktop build, the WebAssembly build, and one with file translators, or - for none",
    )
    p.add_argument("--pools", nargs="+", choices=POOLS, default=POOLS)
    p.add_argument("--hosts", nargs="+", choices=HOSTS, default=HOSTS)
    p.add_argument("--day", default=date.today().isoformat(), help="on which the versions were chosen")
    p.add_argument("--commit", default="unknown", help="of LupaBench")
    p.add_argument("--jobs", type=int, default=4)
    p.add_argument("--parts", type=int, default=100, help="to time. With 0 nothing is timed")
    p.add_argument("--rounds", type=int, default=speed.ROUNDS)
    p.add_argument("--output", type=Path, required=True)
    options = p.parse_args()
    speed.outside(options.rounds)
    options.pools = [x for x in POOLS if x in options.pools]
    options.hosts = [x for x in HOSTS if x in options.hosts]
    for name in ("cli", "cases", "output"):
        setattr(options, name, getattr(options, name).resolve())
    options.output.mkdir(parents=True, exist_ok=True)
    kernels = []
    for name, desktop, program, full, where, commit in sorted(options.kernel):
        desktop, program = Path(desktop).resolve(), Path(program).resolve()
        full = None if full == "-" else Path(full).resolve()
        kernels.append(Kernel(name, desktop, program, full, where, commit, hello(desktop)[1]))
    agents = {}
    for host in options.hosts:
        with served(kernels[0].program, host, options.output) as (_, about):
            agents[host] = host_name(about["agent"])
    scripts = [WASM / x for x in SCRIPTS]
    ledgers = {}
    for k in kernels:
        for host in (DESKTOP, *options.hosts):
            tag = used(options.cli, k.adapter) if host == DESKTOP else used(options.cli, k.program, *scripts)
            if host != DESKTOP:
                tag += "-" + fingerprint(agents[host])[:8]
            ledgers[k.name, host] = ran(options, k, host, options.output / f"{k.name}-{host}-{tag}", options.pools)
    pools = []
    for pool in options.pools:
        found = {
            k.name: {h: differences(ledgers[k.name, DESKTOP][pool], ledgers[k.name, h][pool]) for h in options.hosts}
            for k in kernels
        }
        rows = read_dev(ledgers[kernels[0].name, DESKTOP][pool])[0]["rows"]
        pools.append(dict(pool=pool, cases=len(rows), kernels=found))
    report = dict(
        format=FORMAT,
        day=options.day,
        lupabench=dict(commit=options.commit, program=sha(options.cli)),
        machine=machine(),
        hosts=agents,
        kernels=[
            dict(
                name=k.name,
                version=k.version,
                source=k.source,
                commit=k.commit,
                files={DESKTOP: size(k.adapter), "wasm": size(k.program), "full": size(k.full)},
                verdicts={
                    host: {
                        pool: dict(Counter(map(said, read_dev(path)[0]["rows"])))
                        for pool, path in ledgers[k.name, host].items()
                    }
                    for host in (DESKTOP, *options.hosts)
                },
            )
            for k in kernels
        ],
        pools=pools,
    )
    if options.parts:
        report["speed"] = timings(options, kernels, ledgers)
    where = options.output / f"{options.day}-{used(options.cli, *(p for k in kernels for p in (k.adapter, k.program)))}"
    where.mkdir(exist_ok=True)
    (where / "webassembly.json").write_bytes(encode(report))
    text = markdown(report)
    (where / "webassembly.md").write_text(text)
    print(text)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"webassembly: {error}") from error
