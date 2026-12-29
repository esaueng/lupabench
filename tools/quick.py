"""The quick check: a fixed part of each generated pool that covers what is in it.

`select` cuts a pool down. Within each family, every value of every parameter stays in at
least six cases, and a size that varies freely counts by its power of ten. The files are the
same, so the verdicts are too. `expect` takes what the whole pool is held to, for these cases
only. See docs/quick-check.md."""

import argparse
from collections import Counter
from decimal import Decimal
import hashlib
import json
from pathlib import Path

from intelligence import holdout, read_dev
from suites import encode, write_suite

TIMES = 6
# These identify a design and say nothing about it.
NAMES = ("family", "group", "index", "seed")
# A parameter with more values than this varies freely.
FEW = 30


def traits(parameters):
    """For each case, its family with each of its other parameters."""
    values = {}
    for case in parameters.values():
        for name, value in case.items():
            if name not in NAMES and value is not None:
                values.setdefault(name, set()).add(value)
    free = {name for name, found in values.items() if len(found) > FEW}

    def rounded(name, value):
        # Exact, because a logarithm can differ in its last digit on another machine.
        return Decimal(value).adjusted() if name in free else value

    return {
        key: [
            (case["family"], name, rounded(name, value))
            for name, value in case.items()
            if name in values and value is not None
        ]
        for key, case in parameters.items()
    }


def choose(parameters, times=TIMES):
    """Go through the cases in a fixed order, and keep each that adds something."""
    seen, kept = Counter(), []
    found = traits(parameters)
    for key in sorted(found, key=lambda k: hashlib.sha256(k.encode()).digest()):
        if any(seen[trait] < times for trait in found[key]):
            seen.update(found[key])
            kept.append(key)
    return kept


def read_suite(folder):
    manifest = json.loads((folder / "manifest.json").read_bytes())
    return manifest, dict(manifest["entries"])


def select(suite, output):
    manifest, entries = read_suite(suite)
    files, parameters = {}, {}
    for key, digest in entries.items():
        # A held-out case never runs here, so it is left out as well.
        if holdout(key):
            continue
        data = files[key] = (suite / "cases" / f"{key}.json").read_bytes()
        if hashlib.sha256(data).hexdigest() != digest:
            raise ValueError(f"case changed: {key}")
        doc = json.loads(data)
        parameters[key] = doc["parameters"] | {k: doc[k] for k in ("request",) if k in doc}
    records = [(key, files[key]) for key in sorted(choose(parameters))]
    source = f"quick/1 of {manifest['source']}"
    return write_suite(output, manifest["suite"], source, manifest["license"], records)


def once(pairs):
    """Python keeps the last of two equal keys. The gate refuses them, and has to see them."""
    if len(found := dict(pairs)) != len(pairs):
        raise ValueError("the baseline has a key twice")
    return found


def expect(baseline, whole, part, ledger):
    """The baseline of a whole pool, for the cases of its quick part. It gets the settings of
    the ledger that is held to it, once nothing but the selection differs."""
    held = json.loads(baseline.read_bytes(), object_pairs_hook=once)
    run = read_dev(ledger)[0]["run"]
    for name, side, suite in (("baseline", held["run"], whole), ("ledger", run, part)):
        digest = hashlib.sha256((suite / "manifest.json").read_bytes()).hexdigest()
        if side["experiment"]["manifest"] != digest:
            raise ValueError(f"the {name} is not of {suite}")

    def settings(side):
        rest = {k: v for k, v in side.items() if k in ("reference", "split", "seed", "count")}
        return rest | {k: v for k, v in side["experiment"].items() if k != "manifest"}

    if settings(held["run"]) != settings(run):
        raise ValueError("the baseline and the ledger have other settings")
    (_, every), (_, some) = read_suite(whole), read_suite(part)
    if any(every.get(key) != digest for key, digest in some.items()):
        raise ValueError(f"{part} is not a part of {whole}")
    # The kernel stays that of the baseline: the gate refuses to compare two.
    out = held | dict(run=run | dict(kernel=held["run"]["kernel"]))
    # A case that the baseline lacks fails here, and does not go unnoticed.
    out["cases"] = {key: held["cases"][key] for key in some}
    if held.get("grades") is not None:
        out["grades"] = {k: v for k, v in held["grades"].items() if k in some}
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    commands = p.add_subparsers(dest="command", required=True)
    c = commands.add_parser("select", help="cut a pool down to its quick part")
    c.add_argument("--suite", type=Path, required=True)
    c.add_argument("--output", type=Path, required=True)
    c = commands.add_parser("expect", help="cut the baseline of a pool down in the same way")
    for name in ("baseline", "whole", "part", "ledger", "output"):
        c.add_argument(f"--{name}", type=Path, required=True)
    args = p.parse_args()
    if args.command == "select":
        print(select(args.suite, args.output))
    else:
        found = expect(args.baseline, args.whole, args.part, args.ledger)
        args.output.write_bytes(encode(found))


if __name__ == "__main__":
    try:
        main()
    except (KeyError, OSError, ValueError) as error:
        raise SystemExit(f"quick: {error}") from error
