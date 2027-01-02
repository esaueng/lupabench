"""Fetch, build and test any kernel in kernels.toml. docs/kernels.md explains an entry."""

import argparse
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tomllib

ROOT = Path(__file__).resolve().parents[1]
# Requests that must be refused. Nothing compares kernels by them or times them.
ASKED = ("refusals", "live")
GENERATED = ("precision", "boundary", "features", *ASKED, "richer", "synthetic", "larger")
IMPORTS = ("arcade", "zero")
# Found files that only the comparison of kernels uses: the histories, and the files alone.
ABC = ("abc", "abc-files")
GROUPS = dict(generated=GENERATED, imports=IMPORTS)
# In the order in which they run. A slow kernel can need hours for the larger parts, so those come
# last and keep no other pool from running.
POOLS = (*GENERATED[:6], "deepcad", *IMPORTS, "synthetic", "larger")
# The quick check takes a fixed part of these.
QUICK = GENERATED[:6]
# The speed check never times these: found files and larger parts take long, and a request that
# has to be refused takes little. Larger parts have a report of their own (tools/growth.py).
UNTIMED = (*IMPORTS, *ASKED, "larger")
# A run takes a sample of these. The other pools run whole.
SAMPLE = dict(deepcad=1000, synthetic=1000)
CLI = "target/release/lupabench"
READER = "target/occt-reference"
# Open CASCADE as the machine has it installed (tools/occt/build.sh --probes). It can say what is
# right where no listed kernel is built.
INSTALLED = "target/occt-kernel"
# The parts of the speed check.
TIMED = 100
# No repository has it, so a job that is told to test it fails.
NO_COMMIT = "0" * 40


def pinned(pool):
    """The digest of the published pool. None for deepcad, which has files of its own."""
    for path in ROOT.glob("baselines/*-v*.sha256"):
        for line in path.read_text().splitlines():
            if line.endswith(f"  {pool}/manifest.json"):
                return line.split()[0]


def baseline(pool, path):
    """A baseline has to hold the cases that a whole run of the pool selects."""
    data = json.loads((ROOT / path).read_bytes())
    run, cases, count = data["run"], data["cases"], SAMPLE.get(pool)
    if (
        (run["split"], run["seed"], run["count"]) != ("dev", 1, count)
        # That of the quick check differs in nothing else.
        or (run.get("experiment") or {}).get("manifest") != pinned(pool)
        or not cases
        or count not in (None, len(cases))
    ):
        raise ValueError(f"{path} does not hold the scheduled cases of {pool}")


def check(name, entry):
    if not re.fullmatch("[a-z0-9][a-z0-9-]*", name):
        raise ValueError("use small letters, digits and dashes for the name")
    if {*entry} - {"speed", "wasm"} != {"source", "ref", "build", "adapter", "pools"}:
        raise ValueError("an entry has source, ref, build, adapter and pools, and may have speed and wasm")
    browser = entry.get("wasm", dict(build="-", adapter="-", translators="-"))
    if {*browser} != {"build", "adapter", "translators"}:
        raise ValueError("wasm has build, adapter and translators")
    words = [entry[key] for key in ("source", "ref", "build", "adapter")]
    words += browser.values() if "wasm" in entry else []
    if not all(isinstance(w, str) and w.strip() and w[0] != "-" for w in words):
        raise ValueError("source, ref, build and adapter are nonempty texts")
    for adapter in map(Path, (entry["adapter"], browser["adapter"], browser["translators"])):
        if adapter.is_absolute() or ".." in adapter.parts or len(str(adapter).split()) != 1:
            raise ValueError("adapter is a path inside the source, without spaces")
    # A branch would move along, and hide a build that gets slower step by step.
    if not re.fullmatch("[0-9a-f]{40}", entry.get("speed", NO_COMMIT)):
        raise ValueError("speed is a whole commit")
    if not entry["pools"]:
        raise ValueError("name at least one pool")
    for pool, held in entry["pools"].items():
        if pool not in POOLS:
            raise ValueError(f"unknown pool {pool}: use {', '.join(POOLS)}")
        if held == "report" or (held == "strict" and pool in GENERATED):
            continue
        # The rates on found files are only reported (docs/roadmap.md).
        if pool in IMPORTS:
            raise ValueError(f"{pool} can only be a report")
        if not re.fullmatch(r"baselines/[\w.-]+\.json", str(held)):
            raise ValueError(f"{pool} needs a baseline or report, not {held}")
        baseline(pool, held)


def find(kernels, name):
    """A checked entry. A wrong one is no reason to refuse the others."""
    if name not in kernels:
        raise ValueError(f"no kernel {name} in kernels.toml, only {', '.join(kernels)}")
    try:
        check(name, kernels[name])
    except (AttributeError, KeyError, OSError, TypeError, ValueError) as error:
        raise ValueError(f"kernels.toml: {name}: {error}") from error
    return kernels[name]


def choose(entry, words):
    """The pools of an entry among the named ones, in order, and how each is held."""
    names = {pool for word in words for pool in GROUPS.get(word, (word,))}
    if unknown := names.difference(POOLS):
        known = ", ".join((*GROUPS, *POOLS))
        raise ValueError(f"unknown pool {', '.join(sorted(unknown))}: use {known}")
    return {p: entry["pools"][p] for p in POOLS if p in names and p in entry["pools"]}


def quick():
    return os.environ.get("QUICK") == "true"


def some(name, entry, words):
    pools = choose(entry, words)
    if quick():
        # `generated` stands for what the quick check has. Anything else is asked for by name.
        if wrong := choose(entry, {*words} - {"generated"}).keys() - QUICK:
            raise ValueError(f"the quick check has no part of {', '.join(sorted(wrong))}")
        pools = {pool: held for pool, held in pools.items() if pool in QUICK}
    if not pools:
        raise ValueError(f"{name} has none of these pools: {' '.join(words)}")
    return pools


def git(*args, **options):
    # Fail where a repository asks for a password, instead of waiting for one.
    env = dict(os.environ, GIT_TERMINAL_PROMPT="0")
    done = subprocess.run(["git", *args], env=env, stdout=-1, text=True, **options)
    return done.stdout.strip() if done.returncode == 0 else None


def resolve(source, ref):
    """The commit behind a branch or tag."""
    if re.fullmatch("[0-9a-f]{40}", ref):
        return ref
    # An annotated tag is an object of its own. The last form is its commit.
    names = (f"refs/tags/{ref}^{{}}", f"refs/tags/{ref}", f"refs/heads/{ref}", ref)
    lines = (git("ls-remote", "--", source, *names) or "").splitlines()
    found = {name: commit for commit, name in (line.split("\t") for line in lines)}
    for name in names:
        if name in found:
            return found[name]
    raise ValueError(f"cannot find {ref} in {source}")


def home(name, before=False):
    """Where a kernel is checked out. The build that it is compared with has a place of its
    own, so both can be run again. No kernel has a dot in its name."""
    return ROOT / ".lupabench" / (f"{name}.before" if before else name)


def place(name, entry, before=False):
    """Where the results of a build are. A second run goes on where the first one stopped,
    unless a program or the selection changed: campaign.py never mixes those."""
    folder = home(name, before)
    commit = git("-C", folder, "rev-parse", "HEAD", check=True)
    programs = hashlib.sha256()
    for path in (ROOT / CLI, folder / entry["adapter"], ROOT / READER):
        if path.exists():
            programs.update(path.read_bytes())
    part = "-quick" if quick() else "-full" if os.environ.get("FULL") == "true" else ""
    return f"results/{name}/{commit[:12]}-{programs.hexdigest()[:8]}{part}"


def fetch(name, source, ref, before=False):
    folder = home(name, before)
    here = ("-C", folder)
    if not folder.exists():
        folder.mkdir(parents=True)
        git(*here, "init", "--quiet", check=True)
    # Without its own repository, git would use the one around it: this one.
    if not (folder / ".git").exists():
        raise ValueError(f"{folder} is not a git checkout: move it away")
    if git(*here, "status", "--porcelain", "--untracked-files=no", check=True):
        raise ValueError(f"{folder} has changes: commit them, and move it away")
    # Never cut the history of a full clone that somebody put here.
    fresh = git(*here, "rev-parse", "--verify", "--quiet", "HEAD") is None
    shallow = git(*here, "rev-parse", "--is-shallow-repository") == "true"
    depth = ("--depth", "1") if fresh or shallow else ()
    if git(*here, "fetch", "--quiet", "--no-tags", *depth, "--", source, ref) is None:
        raise ValueError(f"cannot fetch {ref}: name a branch, a tag or a whole commit")
    # Git would replace ignored files without a word.
    git(*here, "checkout", "--quiet", "--detach", "--no-overwrite-ignore", "FETCH_HEAD", check=True)
    print(name, git(*here, "rev-parse", "HEAD", check=True), flush=True)
    return folder


def build(name, entry, source, ref, before=False):
    make(entry, fetch(name, source or entry["source"], ref or entry["ref"], before))


def make(entry, folder):
    subprocess.run(["bash", "-euo", "pipefail", "-c", entry["build"]], cwd=folder, check=True)
    adapter = folder / entry["adapter"]
    # A browser runs a WebAssembly program, and the system does not.
    if not adapter.is_file() or not (adapter.suffix == ".wasm" or os.access(adapter, os.X_OK)):
        raise ValueError(f"the build left no program at {adapter}")


def missing(pools):
    """What the pools need and `run` does not build."""
    if {"synthetic", *IMPORTS, *ABC} & set(pools) and not (ROOT / READER).exists():
        yield f"synthetic and found files need the independent reader: sh tools/occt/build.sh /usr {READER}"
    if {*ABC} & set(pools) and not (ROOT / "cache/abc").exists() and not shutil.which("7z"):
        yield "abc needs the program 7z: sudo apt-get install 7zip"
    unread = [p for p in IMPORTS if p in pools and not (ROOT / "cache" / p).exists()]
    if unread and not (ROOT / "target/import-venv/bin/python").exists():
        yield (
            f"{' and '.join(unread)} need PyArrow: python3 -m venv target/import-venv && "
            "target/import-venv/bin/pip install --require-hashes --only-binary :all: "
            "-r tools/requirements-import.txt"
        )


def run(name, entry, args):
    if args.quick:
        os.environ["QUICK"] = "true"
    pools = some(name, entry, args.pools)
    if needs := list(missing(pools)):
        raise ValueError("\n".join([*needs, "Or choose other pools with --pools."]))
    if args.against:
        return hold(name, entry, args, pools)
    subprocess.run(["cargo", "build", "--release", "--locked", "--bins"], cwd=ROOT, check=True)
    build(name, entry, args.source, args.ref)
    return qualify(name, pools)


def qualify(name, pools, **settings):
    env = {**os.environ, **settings}
    return subprocess.run(["bash", "tools/qualify.sh", name, *pools], cwd=ROOT, env=env).returncode


def hold(name, entry, args, pools):
    """Run two builds, and hold the later one to the earlier one instead of its baselines."""
    source = args.source or entry["source"]
    # Fetch both first, so that a wrong name is found before the first long build.
    refs = ((True, args.against), (False, args.ref or entry["ref"]))
    folders = [fetch(name, source, ref, before) for before, ref in refs]
    commits = {git("-C", folder, "rev-parse", "HEAD", check=True) for folder in folders}
    if len(commits) == 1:
        raise ValueError(f"both builds are commit {commits.pop()}")
    subprocess.run(["cargo", "build", "--release", "--locked", "--bins"], cwd=ROOT, check=True)
    for folder in folders:
        make(entry, folder)
    if qualify(name, pools, BEFORE="true"):
        raise ValueError(f"not every pool finished with {args.against}, so there is nothing to compare with")
    before, after = place(name, entry, True), place(name, entry)
    status = qualify(name, pools, AGAINST=before)
    return max(status, speed(name, entry, pools, before, after))


def ledger(results, pool):
    return f"{results}/{pool}/ledger.json" if pool == "deepcad" else f"{results}/{pool}/combined/ledger.json"


def corpus(pool, part):
    if pool == "deepcad":
        return Path(os.environ.get("LUPABENCH_CACHE") or Path.home() / ".cache/lupabench") / "deepcad/data/cad_json"
    return f"cache/{'quick/' if part else ''}{pool}"


def in_turns(before, after, output, pools, *options):
    """Time two builds in turns. It fails if the later one is clearly worse, or cannot be timed."""
    words = ["--cli", CLI, "--before", before, "--after", after, "--reference-adapter", READER]
    words += ["--output", output, *options]
    for pool in pools:
        words += ["--pool", *pool]
    with open(os.environ.get("GITHUB_STEP_SUMMARY") or "/dev/stdout", "a") as summary:
        command = [sys.executable, "-B", "tools/speed.py", *map(str, words)]
        status = subprocess.run(command, cwd=ROOT, stdout=summary).returncode
        if status not in (0, 1):
            print("**Speed and memory** could not be measured. The log says why.", file=summary)
    return status


def speed_report(text):
    with open(os.environ.get("GITHUB_STEP_SUMMARY") or "/dev/stdout", "a") as summary:
        print(f"**Speed and memory.** {text}\n", file=summary)
    return 0


def speed(name, entry, pools, before, after):
    timed = [p for p in pools if p not in UNTIMED]
    if not timed:
        return speed_report(f"Not measured: {' and '.join(pools)} never are, only the other pools.")
    timed = [p for p in timed if all((ROOT / ledger(x, p)).exists() for x in (before, after))]
    found = [(p, corpus(p, quick()), ledger(before, p), ledger(after, p)) for p in timed]
    adapters = (home(name, before) / entry["adapter"] for before in (True, False))
    # A pool that one build could not finish fails the run already.
    return in_turns(*adapters, f"{after}/speed", found) if found else 0


def keep(name, entry, source, commit):
    """The adapter of an older build. It is built once, and its file has to run in another folder."""
    parts = [entry["build"], entry["adapter"]]
    if "../../tools" in entry["build"]:
        # Then the adapter is in this repository, and may have changed.
        parts.append(git("ls-files", "--stage", "tools/*/*", cwd=ROOT, check=True))
    digest = hashlib.sha256("\n".join(parts).encode()).hexdigest()
    kept = ROOT / ".lupabench/.kept" / f"{name}-{commit[:12]}-{digest[:8]}"
    if not kept.exists():
        folder = fetch(name, source, commit, before=True)
        make(entry, folder)
        kept.parent.mkdir(exist_ok=True)
        # No half a file is left when this is stopped.
        shutil.copy2(folder / entry["adapter"], kept.with_suffix(".part"))
        kept.with_suffix(".part").rename(kept)
    return kept


def others(kernels, name, entry):
    """What is built and can say what is right where this build fails: other kernels first, and
    then older builds of this one, which may share its mistakes."""
    found, mine = [], home(name) / entry["adapter"]
    mine = mine.read_bytes() if mine.is_file() else None
    for other in (other for other in kernels if other != name):
        try:
            found.append(home(other) / find(kernels, other)["adapter"])
        except ValueError:
            pass  # A mistake in its entry is for its own run to tell.
    found += [ROOT / INSTALLED, home(name, True) / entry["adapter"]]
    found += sorted((ROOT / ".lupabench/.kept").glob(f"{name}-*[0-9a-f]"))
    return [path for path in found if path.is_file() and path.read_bytes() != mine]


def check_speed(name, entry, args):
    """Hold the speed and memory of a build to those of an older one, on a fixed sample."""
    source, against = args.source or entry["source"], args.against or entry.get("speed")
    if not against:
        return speed_report("Not compared: `kernels.toml` names no build of this kernel to compare with.")
    before, after = (resolve(source, ref) for ref in (against, args.ref or entry["ref"]))
    if before == after:
        return speed_report(f"Not compared: both builds are commit `{after}`.")
    pools = [p for p in (*QUICK, "deepcad") if p in entry["pools"] and p not in UNTIMED]
    if not pools:
        raise ValueError(f"{name} has no pool with parts to time")
    subprocess.run(["cargo", "build", "--release", "--locked", "--bins"], cwd=ROOT, check=True)
    adapters = keep(name, entry, source, before), home(name) / entry["adapter"]
    build(name, entry, source, after)
    output, found = ROOT / "results" / name / "speed", []
    shutil.rmtree(output, ignore_errors=True)
    for pool in pools:
        cases = corpus(pool, pool in QUICK)
        script = f". tools/pools.sh; suite=$1; prepare{' && part' if pool in QUICK else ''}"
        subprocess.run(["bash", "-uc", script, "-", pool], cwd=ROOT, check=True, stdout=sys.stderr)
        options = ["--corpus", cases, "--count", str(SAMPLE[pool]), "--seed", "1"] if pool in SAMPLE else ["--suite", cases]
        ledgers = []
        for side, adapter in zip(("before", "after"), adapters):
            words = [CLI, "run", *options, "--adapter", adapter, "--jobs", "4", "--output", output / side / pool]
            subprocess.run(words, cwd=ROOT, check=True, stdout=subprocess.DEVNULL)
            ledgers.append(output / side / pool / "ledger.json")
        found.append((pool, cases, *ledgers))
    speed_report(f"Kernel {name} at `{after}`, against `{before}`.")
    return in_turns(*adapters, output, found, "--count", TIMED, "--whole")


def compare(kernels, args):
    """Build the newest version of several kernels, and run them on the same cases."""
    # Synthetic needs no reader here: its formulas are the answer for every kernel.
    found = [p for p in args.pools if p in (*ABC, *IMPORTS)]
    if needs := [*missing(found)]:
        raise ValueError("\n".join([*needs, "Or choose other pools with --pools."]))
    chosen, words = newest({name: find(kernels, name) for name in named(kernels, args)}, args)
    words += prepared(args)
    words += ["--output", "results/compare", *(["--reader", READER] if found else [])]
    for name, entry, commit in chosen:
        words += ["--kernel", name, home(name) / entry["adapter"], entry["source"], commit]
    return subprocess.run([sys.executable, "-B", "tools/compare.py", *map(str, words)], cwd=ROOT).returncode


def named(kernels, args):
    return [word.partition("@")[0] for word in args.kernels or kernels]


def newest(entries, args):
    """Build the newest version of each kernel, or the one that was asked for. All versions are
    chosen on one day, before any case runs."""
    day, refs = date.today().isoformat(), [word.partition("@")[2] for word in args.kernels or entries]
    chosen = [(n, e, resolve(e["source"], ref or e["ref"])) for (n, e), ref in zip(entries.items(), refs, strict=True)]
    subprocess.run(["cargo", "build", "--release", "--locked", "--bins"], cwd=ROOT, check=True)
    for name, entry, commit in chosen:
        build(name, entry, None, commit)
    words = ["--cli", CLI, "--day", day, "--jobs", args.jobs]
    return chosen, [*words, "--commit", git("describe", "--always", "--dirty", "--abbrev=40", cwd=ROOT, check=True)]


def prepared(args):
    """Make or fetch the pools."""
    for pool in args.pools:
        subprocess.run(["bash", "-uc", ". tools/pools.sh; suite=$1; prepare", "-", pool], cwd=ROOT, check=True)
    return ["--cases", "cache", "--parts", args.parts, "--pools", *args.pools]


def there(hosts):
    """Is every host installed?"""
    if absent := [p for h in hosts if not shutil.which(p := {"node": "node", "chrome": "google-chrome"}.get(h, h))]:
        raise ValueError(f"install {' and '.join(absent)}, or choose other hosts with --hosts")


def wasm(kernels, args):
    """Hold the WebAssembly build of several kernels to their desktop builds."""
    entries = {name: find(kernels, name) for name in named(kernels, args)}
    if lacking := [name for name, entry in entries.items() if "wasm" not in entry]:
        raise ValueError(f"kernels.toml has no WebAssembly build for {', '.join(lacking)}")
    there(args.hosts)
    chosen, words = newest(entries, args)
    words += prepared(args)
    for name, entry, commit in chosen:
        make(entry["wasm"], home(name))
        files = (home(name) / path for path in (entry["adapter"], entry["wasm"]["adapter"], entry["wasm"]["translators"]))
        words += ["--kernel", name, *files, entry["source"], commit]
    words += ["--output", "results/wasm", "--hosts", *args.hosts]
    return subprocess.run([sys.executable, "-B", "tools/webassembly.py", *map(str, words)], cwd=ROOT).returncode


def trial(kernels, args):
    """Take the designs through the whole path with several kernels."""
    entries = {name: find(kernels, name) for name in named(kernels, args)}
    there(args.hosts)
    chosen, words = newest(entries, args)
    for name, entry, commit in chosen:
        program = "-"
        if args.hosts and "wasm" in entry:
            make(entry["wasm"], home(name))
            program = home(name) / entry["wasm"]["translators"]
        words += ["--kernel", name, home(name) / entry["adapter"], program, entry["source"], commit]
    words = [*sorted(ROOT.glob("designs/*.json")), *words, "--output", "results/trial", "--rounds", args.rounds, "--hosts", *args.hosts]
    return subprocess.run([sys.executable, "-B", "tools/trial.py", *map(str, words)], cwd=ROOT).returncode


def files(kernels, args):
    """Have several kernels save the designs as STEP files, and every other one read them."""
    chosen, words = newest({name: find(kernels, name) for name in named(kernels, args)}, args)
    for name, entry, _ in chosen:
        words += ["--kernel", name, home(name) / entry["adapter"]]
    words = [*(args.designs or sorted(ROOT.glob("designs/*.json"))), *words, "--output", "results/start-files"]
    return subprocess.run([sys.executable, "-B", "tools/start_files.py", *map(str, words)], cwd=ROOT).returncode


def matrix(kernels, args):
    """For each list of pools the kernels that have one, as outputs of a workflow step. Every
    job of a run has to test the same commit, so each branch is looked up once."""
    if args.ref and not args.kernel:
        raise ValueError("name the kernel that the ref belongs to")
    lists = {key: pools.split(",") for key, _, pools in (x.partition("=") for x in args.lists)}
    rows = {key: [] for key in lists}
    for pools in lists.values():
        choose(dict(pools={}), pools)  # A wrong name is a mistake of the caller.
    for name in [args.kernel] if args.kernel else kernels:
        wanted = lists
        try:
            entry = find(kernels, name)
            wanted = [key for key, pools in lists.items() if choose(entry, pools)]
            commit = resolve(entry["source"], args.ref or entry["ref"]) if wanted else None
        except ValueError as error:
            if args.kernel:
                raise
            # The jobs of this kernel fail, and the others go on. A branch name in place of
            # the commit could mean another one in each job.
            print(f"::error::{error}", file=sys.stderr)
            commit = NO_COMMIT
        for key in wanted:
            rows[key].append(dict(name=name, commit=commit))
    for key, found in rows.items():
        print(f"{key}={json.dumps(found, separators=(',', ':'))}")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    commands = p.add_subparsers(dest="command", required=True)
    for name, text in (
        ("run", "fetch and build a kernel, run its pools and report"),
        ("compare", "run several kernels on the same cases, and put the results side by side"),
        ("wasm", "compare the WebAssembly builds of several kernels with their desktop builds"),
        ("trial", "take the designs through the whole path with several kernels, on the desktop and in a browser"),
        ("files", "save the designs as STEP files with several kernels, and have every other one read them"),
        ("speed", "compare speed and memory with those of an older build"),
        ("fetch", "fetch a kernel into .lupabench"),
        ("build", "fetch a kernel and build its adapter"),
        ("pools", "print the chosen pools of a kernel and how each is held"),
        ("adapter", "print the path of its adapter"),
        ("others", "print the adapters of all other kernels and older builds that are here"),
        ("place", "print where the results of the last build are"),
        ("matrix", "print which kernels have one of the pools, for a workflow"),
    ):
        c = commands.add_parser(name, help=text, description=text)
        if name == "matrix":
            c.add_argument("--kernel", help="only this one")
            c.add_argument("lists", nargs="+", metavar="OUTPUT=POOL,POOL")
        elif name in ("compare", "wasm", "trial", "files"):
            c.add_argument("kernels", nargs="*", metavar="KERNEL[@REF]", help="all of them if none is named")
            c.add_argument("--jobs", type=int, default=4, help="how many cases run at once")
            if name == "trial":
                c.add_argument("--rounds", type=int, default=3, help="how often everything runs, for the times")
            elif name == "files":
                c.add_argument("--designs", nargs="+", type=lambda path: Path(path).resolve(), metavar="DESIGN", help="in place of those in designs/")
            else:
                compared = GENERATED if name == "wasm" else (*(p for p in GENERATED if p not in ASKED), *ABC, *IMPORTS)
                c.add_argument("--pools", nargs="+", default=compared, choices=compared, metavar="POOL")
                c.add_argument("--parts", type=int, default=100, help="how many to time. With 0 nothing is timed")
            if name in ("wasm", "trial"):
                hosts = ("node", "chrome", "firefox")
                few = "*" if name == "trial" else "+"
                c.add_argument("--hosts", nargs=few, default=hosts, choices=hosts, metavar="HOST", help="node, chrome, firefox")
        else:
            c.add_argument("kernel")
        if name in ("run", "speed", "fetch", "build", "matrix"):
            c.add_argument("--ref", help="a branch, a tag or a whole commit")
        if name in ("run", "speed", "fetch", "build"):
            c.add_argument("--source", help="another copy, such as your own checkout")
        if name == "run":
            c.add_argument("--pools", nargs="+", default=["generated"], metavar="POOL")
            c.add_argument(
                "--quick", action="store_true", help="run only a fixed part of the generated pools"
            )
            c.add_argument(
                "--against",
                metavar="REF",
                help="compare with this branch, tag or commit instead of the baselines",
            )
        if name == "speed":
            c.add_argument("--against", metavar="REF", help="instead of the build that kernels.toml names")
        if name in ("adapter", "place"):
            c.add_argument("--before", action="store_true", help="of the build compared with")
        if name == "pools":
            c.add_argument("pools", nargs="*", default=["generated"])
    args = p.parse_args()
    # Git would look for it from the folder that it fetches into.
    if getattr(args, "source", None) and Path(args.source).is_dir():
        args.source = str(Path(args.source).resolve())
    try:
        kernels = tomllib.loads((ROOT / "kernels.toml").read_text())
        if args.command == "matrix":
            matrix(kernels, args)
            return
        if args.command == "compare":
            sys.exit(compare(kernels, args))
        if args.command == "wasm":
            sys.exit(wasm(kernels, args))
        if args.command == "trial":
            sys.exit(trial(kernels, args))
        if args.command == "files":
            sys.exit(files(kernels, args))
        entry = find(kernels, args.kernel)
        if args.command == "run":
            sys.exit(run(args.kernel, entry, args))
        elif args.command == "speed":
            sys.exit(check_speed(args.kernel, entry, args))
        elif args.command == "fetch":
            fetch(args.kernel, args.source or entry["source"], args.ref or entry["ref"])
        elif args.command == "build":
            build(args.kernel, entry, args.source, args.ref)
        elif args.command == "adapter":
            print((home(args.kernel, args.before) / entry["adapter"]).relative_to(ROOT))
        elif args.command == "others":
            for path in others(kernels, args.kernel, entry):
                print(path.relative_to(ROOT))
        elif args.command == "place":
            print(place(args.kernel, entry, args.before))
        else:
            for pool, held in some(args.kernel, entry, args.pools).items():
                print(pool, held)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
