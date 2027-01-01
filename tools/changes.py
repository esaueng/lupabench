"""What changed between two builds of one kernel, or between a build and its baseline?

It lists the cases that got worse and better, groups the new failures by cause, says what
each group has in common, and cuts the smallest part of each down, with the command that runs
it again. `lupabench changes` decides what is worse. This only explains it. See
docs/change-report.md."""

import argparse
from collections import Counter, defaultdict
import json
from pathlib import Path
import shlex
import shutil
import subprocess
import time

from campaign import made_by
from intelligence import read_dev
from minimize import KINDS, curves, minimize
from report import vocabulary
from suites import encode

FORMAT = "lupabench.change-report/1"
GROUPS = 8
NAMES = 5
TRAITS = 4
# In a pool of four related cases for each design, the last one is far away.
FAR = 3
# What the parameters of a case say about its shape. The others only identify it.
WORDS = ("family", "base", "request")
NUMBERS = ("scale", "gap", "share")


class Cases:
    """The cases of a pool: a suite with a manifest, or the files of a dataset."""

    def __init__(self, folder, cli):
        self.folder, self.cli = folder, cli
        manifest = folder / "manifest.json"
        self.suite = json.loads(manifest.read_bytes())["suite"] if manifest.exists() else None
        self.found = {}

    def path(self, key):
        if self.suite is None:
            return self.folder / f"{key}.json"
        ending = "step" if self.suite == "external" else "json"
        return self.folder / "cases" / f"{key}.{ending}"

    def read(self, key):
        """The history and the parameters, or None for a file that has neither."""
        if key not in self.found:
            self.found[key] = self.load(key)
        return self.found[key]

    def load(self, key):
        if self.suite == "external":
            return None
        if self.suite is not None:
            doc = json.loads(self.path(key).read_bytes())
            asked = {k: doc[k] for k in ("request",) if k in doc}
            return doc["history"]["features"], doc["parameters"] | asked
        command = [self.cli, "convert", self.path(key), "--id", key]
        done = subprocess.run(command, capture_output=True)
        if done.returncode:
            return None
        return json.loads(done.stdout)["history"]["features"], {}


def traits(cases, key):
    """What one case is like, in words and in numbers."""
    found = cases.read(key)
    if found is None:
        return set(), {}
    features, parameters = found
    words = {f"uses: {word}" for word in vocabulary(features)}
    words |= {f"{name}: {parameters[name]}" for name in WORDS if name in parameters}
    if parameters.get("variant") == FAR:
        words.add("placed far from the origin")
    numbers = dict(steps=len(features), curves=curves(features))
    for name in NUMBERS:
        if parameters.get(name) is not None:
            numbers[name] = parameters[name]
    return words, numbers


def candidates(ours):
    """Everything that at least nine in ten of the failures share, as a text and a test."""
    held = Counter(word for words, _ in ours for word in words)
    # A family says the most, so it comes first where two traits fit equally well.
    order = sorted(held, key=lambda word: (not word.startswith("family: "), word))
    out = [(word, held[word], lambda case, w=word: w in case[0]) for word in order]
    # A range fits the cases it was made from, so it needs a few of them to mean anything.
    for name in ("steps", "curves", *NUMBERS) if len(ours) >= 5 else ():
        values = [numbers[name] for _, numbers in ours if name in numbers]
        if values:
            low, high = min(values), max(values)
            text = f"{low:.3g}" if low == high else f"{low:.3g} to {high:.3g}"
            inside = lambda case, n=name, a=low, b=high: a <= case[1].get(n, a - 1) <= b
            out.append((f"{name}: {text}", len(values), inside))
    return [found for found in out if found[1] >= 0.9 * len(ours)]


def common(cases, keys, working):
    """What the failures share and the working cases mostly do not. Each trait has to rule
    out at least half of the working cases that all traits before it left."""
    if len(keys) < 2:
        return []
    ours = [traits(cases, k) for k in keys]
    left = [traits(cases, k) for k in working]
    out, open_ = [], candidates(ours)
    while left and open_ and len(out) < TRAITS:
        fits = [sum(map(test, left)) for _, _, test in open_]
        best = fits.index(min(fits))
        if fits[best] > len(left) / 2:
            break
        text, held, test = open_.pop(best)
        left = [case for case in left if test(case)]
        out.append(dict(trait=text, failures=held, working=len(left)))
    return out


def families(cases, keys):
    for key in keys:
        found = cases.read(key)
        if found and "family" in found[1]:
            yield found[1]["family"]


def size(cases, key):
    """Smallest first: the fewest steps, then the fewest lines and arcs."""
    found = cases.read(key)
    if found is None:
        path = cases.path(key)
        return (path.stat().st_size if path.exists() else 0, 0, key)
    return (len(found[0]), curves(found[0]), key)


def shown(word):
    """One word of a shell command, without the name of the user in it."""
    word, home = str(word), f"{Path.home()}/"
    if shlex.quote(word) == word:
        return word.replace(home, "~/", 1) if word.startswith(home) else word
    # An adapter with arguments is one word too. No shell opens `~` inside quotes.
    return '"$HOME"/'.join(shlex.quote(part) if part else "" for part in word.split(home))


def self_read(spec):
    """Whether the kernel under test also read the reference files, as in older ABC runs."""
    return spec.get("reader", "").startswith("self-read ")


def again(run, cases, key, options):
    """The command that runs a case again as it ran before."""
    where = "--corpus" if cases.suite is None else "--suite"
    words = [shown(options.cli), "case", where, shown(cases.folder), "--id", key]
    words += ["--adapter", shown(options.adapter)]
    # Without it, the command would run whatever build is there by then.
    if run.get("build"):
        words += ["--build", run["build"][:12]]
    spec = run.get("experiment") or {}
    if cases.suite is None and run.get("reference") == "brep":
        words += ["--abc", shown(options.abc or "FOLDER_WITH_THE_STEP_FILES")]
    if spec.get("reader_digest") and not self_read(spec):
        words += ["--reference-adapter", shown(options.reference_adapter)]
        words += ["--reference-build", spec["reader_digest"][:12]]
    if spec.get("timeout_ms", 60_000) != 60_000:
        words += ["--timeout-ms", str(spec["timeout_ms"])]
    if float(spec.get("deflection", 1e-3)) != 1e-3:
        words += ["--deflection", spec["deflection"]]
    return " ".join(words)


def longer(cases, key, options):
    """The command that cuts a case down in its own time (tools/minimize.py)."""
    words = ["python3 -B tools/minimize.py --ledger", shown(options.after)]
    words += ["--corpus" if cases.suite is None else "--suite", shown(cases.folder), "--id", key]
    words += ["--cli", shown(options.cli), "--adapter", shown(options.adapter)]
    for other in options.other or ["ANOTHER_ADAPTER"]:
        words += ["--other", shown(other)]
    return " ".join([*words, "--output", f"target/smaller-{key}"])


def cut_down(run, groups, cases, options):
    """Cut the smallest part of each group down. The pool has one time limit, and what a group
    leaves of its share goes to the next ones. Without time, or without somebody who says what is
    right, a group only gets the command."""
    folder = options.output / "smaller"
    shutil.rmtree(folder, ignore_errors=True)
    if cases.suite not in (None, *KINDS):
        return
    # No reader of reference files has to do with a smaller part.
    run = run | dict(experiment={k: v for k, v in (run.get("experiment") or {}).items() if k != "reader_digest"})
    groups = [group for group in groups if group["now"] not in ("missing", "reference-invalid")]
    end = time.monotonic() + options.smaller
    for k, group in enumerate(groups):
        key, output = group["ids"][0], folder / str(k + 1)
        group["longer"] = longer(cases, key, options)
        left = end - time.monotonic()
        if left <= 0 or not options.other:
            continue
        words = dict(id=key, output=output, seconds=left / (len(groups) - k), jobs=4)
        words |= dict(suite=None, corpus=None) | {"corpus" if cases.suite is None else "suite": cases.folder}
        words |= dict(ledger=options.after, cli=options.cli, adapter=options.adapter, other=options.other)
        try:
            group["smaller"] = minimize(argparse.Namespace(**words))
        except Exception as error:
            # What is worse has to be said in any case.
            group["smaller"] = dict(error=f"{error}" if type(error) is ValueError else f"{type(error).__name__}: {error}")
            continue
        if name := group["smaller"]["smaller"]:
            group["smaller"]["again"] = again(run, Cases(output / "suite", options.cli), name, options)


def result(change, side):
    """A verdict, with its grade where that adds something."""
    verdict, grade = change[side], change[f"{side}_grade"]
    if verdict is None:
        return "missing"
    plain = dict(match="right", mismatch=None).get(verdict, grade)
    return verdict if grade in (None, plain) else f"{verdict} ({grade})"


def moves(changes):
    return Counter((result(c, "was"), result(c, "now")) for c in changes)


def same_programs(run, options):
    """The commands in the report are for the programs that made the later ledger."""
    spec = run.get("experiment") or {}
    reader = options.adapter if self_read(spec) else options.reference_adapter or ""
    for name, program, digest in (
        ("adapter", options.adapter, run.get("build")),
        ("reference adapter", reader, spec.get("reader_digest")),
    ):
        if not made_by(program, digest):
            raise ValueError(f"the {name} is not the one that made {options.after}")


def explain(options):
    ledger, _ = read_dev(options.after)
    same_programs(ledger["run"], options)
    done = subprocess.run(
        [options.cli, "changes", "--before", options.before, "--after", options.after],
        capture_output=True,
        text=True,
    )
    if done.returncode:
        raise ValueError(done.stderr.strip())
    found = json.loads(done.stdout)
    ways = defaultdict(list)
    for change in found["changes"]:
        # The reference decides what a case is worth, so such a change also fails the gate.
        ways["worse" if change["way"] == "reference" else change["way"]].append(change)
    cases = Cases(options.cases, options.cli)
    changed = {c["id"] for c in ways["worse"]}
    working = [
        r["id"]
        for r in ledger["rows"]
        if r["verdict"] in ("match", "match-loose")
        and r.get("grade") != "wrong"
        and r["id"] not in changed
    ]
    groups = defaultdict(list)
    for change in ways["worse"]:
        groups[result(change, "now"), change["class"] or ""].append(change)
    report = dict(
        format=FORMAT,
        pool=options.name,
        dataset=cases.suite is None,
        cases=found["cases"],
        graded=found["graded"],
        before=options.before if options.before == "strict" else None,
        baseline="lupabench.baseline/1" in kind(options.before),
        still_working=len(working),
        groups=[],
        **{way: ways[way] for way in ("worse", "better", "even")},
    )
    for (now, cause), changes in sorted(groups.items(), key=lambda g: (-len(g[1]), g[0])):
        keys = sorted((c["id"] for c in changes), key=lambda k: size(cases, k))
        report["groups"].append(
            dict(
                now=now,
                cause=cause,
                was=dict(Counter(result(c, "was") for c in changes)),
                ids=keys,
                in_common=common(cases, keys, working),
                families=dict(Counter(families(cases, keys))),
                size=size(cases, keys[0])[:2] if cases.read(keys[0]) else None,
                again=again(ledger["run"], cases, keys[0], options),
            )
        )
    cut_down(ledger["run"], report["groups"][:GROUPS], cases, options)
    return report


def kind(path):
    return "" if path == "strict" else json.loads(Path(path).read_bytes())["format"]


def counted(n, word):
    return f"{n:,} {word}" + ("" if n == 1 else "s")


def table(changes):
    lines = ["| Before | Now | Cases |", "|---|---|---:|"]
    ordered = sorted(moves(changes).items(), key=lambda x: (-x[1], x[0]))
    return lines + [f"| {was} | {now} | {n:,} |" for (was, now), n in ordered] + [""]


def names(keys):
    more = f" and {len(keys) - NAMES:,} more" if len(keys) > NAMES else ""
    return ", ".join(f"`{k}`" for k in keys[:NAMES]) + more


def code(text):
    """A cause can hold any text of the kernel."""
    return "`" + " ".join(text.replace("`", "'").split()) + "`"


def markdown(r, counts_only=False):
    """`counts_only`: no case, no cause and no text of a kernel, for data that is not ours."""
    worse, better, even = (len(r[way]) for way in ("worse", "better", "even"))
    against = "a kernel that gets every case right" if r["before"] else "the baseline"
    if not r["before"] and not r["baseline"]:
        against = "the build before"
    if not worse + better + even:
        same = "Every case is right." if r["before"] else f"No case differs from {against}."
        return f"**Changes.** {same} {r['cases']:,} compared.\n"
    lines = [
        f"**Changes** against {against}: {worse:,} worse, {better:,} better, "
        f"{r['cases'] - worse - better - even:,} the same of {r['cases']:,}.",
        "",
    ]
    if even:
        lines[0] += f" {even:,} more failed before and fail in another way now."
    if r["baseline"] and not r["graded"] and not counts_only:
        lines += [
            "The baseline holds no grades. A part that was returned as invalid and is now wrong does not show.",
            "",
        ]
    if worse:
        lines += ["#### Worse", "", *table(r["worse"])]
    if not counts_only:
        for group in r["groups"][:GROUPS]:
            lines += described(group, r["still_working"], r["dataset"])
        if hidden := r["groups"][GROUPS:]:
            n = sum(len(g["ids"]) for g in hidden)
            lines += [f"{counted(n, 'more case')} in {counted(len(hidden), 'more group')}.", ""]
    if better:
        lines += ["#### Better", "", *table(r["better"])]
        if not counts_only:
            lines += [names([c["id"] for c in r["better"]]) + ".", ""]
        if r["baseline"]:
            lines += ["Refresh the baseline, or these cases can fall back unnoticed.", ""]
    return "\n".join(lines)


def described(group, working, dataset):
    ids = group["ids"]
    cause = code(group["cause"]) if group["cause"] else "no cause given"
    lines = [f"**{counted(len(ids), 'case')}, now {group['now']}: {cause}**", ""]
    if group["in_common"]:
        lines += [
            f"| In common | Of these {len(ids):,} | Of the {working:,} that work, with this and all above |",
            "|---|---:|---:|",
            *(
                f"| {t['trait']} | {t['failures']:,} | {t['working']:,} |"
                for t in group["in_common"]
            ),
            "",
        ]
    elif len(ids) > 1:
        lines += ["Nothing that LupaBench knows sets them apart from the cases that work.", ""]
    if len(group["families"]) > 1:
        ordered = sorted(group["families"].items(), key=lambda x: (-x[1], x[0]))
        lines += ["By family: " + ", ".join(f"{k} {n:,}" for k, n in ordered) + ".", ""]
    steps = ""
    if group["size"]:
        steps = f" with {size_of(dict(zip(('steps', 'curves'), group['size'])))}"
    word = "The smallest is" if len(ids) > 1 else "It is"
    lines += [f"{word} `{ids[0]}`{steps}. Run it again:", "", "```sh", group["again"], "```", ""]
    lines += cut(group, dataset)
    if len(ids) > 1:
        lines += [f"The others: {names(ids[1:])}.", ""]
    return lines


def size_of(part):
    return f"{counted(part['steps'], 'step')} and {counted(part['curves'], 'curve')}"


def cut(group, dataset):
    """What is left of the smallest part, and how to go on. The steps of a part from a dataset are
    its content, and an error can have some of it. Both stay in `changes.json`."""
    found, block = group.get("smaller"), lambda command: ["", "```sh", command, "```", ""]
    if "longer" not in group:
        return []
    if not found:
        return ["Cut it down to the steps that it takes, with another kernel or an older build to say what is right:", *block(group["longer"])]
    if "error" in found:
        return [f"It was not cut down{'' if dataset else ': ' + code(found['error'])}.", ""]
    more = ["The time ran out. With more of it, there may be a smaller one:", *block(group["longer"])]
    if not found["smaller"]:
        return more if not found["finished"] else ["No simpler part fails like that and is right in another kernel or an older build.", ""]
    steps = "" if dataset else f": {', '.join(found['steps'])}"
    text = f"**Cut down to {size_of(found['after'])}**, it still fails like that{steps}. It is right in {found['by']}."
    if not found["sure"]:
        text += " The recipe checker could not check every step of it."
    return [text, *block(found["again"]), *(more if not found["finished"] else [])]


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("--cli", type=Path, required=True)
    p.add_argument("--before", required=True, help="a ledger, a baseline, or the word strict")
    p.add_argument("--after", type=Path, required=True, help="a ledger")
    p.add_argument("--cases", type=Path, required=True, help="the suite or corpus of both")
    p.add_argument("--adapter", required=True, help="that of the later build")
    p.add_argument("--reference-adapter")
    p.add_argument("--abc", help="the folder with the STEP files of an ABC run")
    p.add_argument("--name", default="", help="of the pool")
    p.add_argument("--output", type=Path, required=True, help="a folder for the whole report")
    p.add_argument("--counts-only", action="store_true", help="print no case and no cause")
    p.add_argument("--smaller", type=float, default=0, metavar="SECONDS", help="how long to cut down the smallest part of each group, all together")
    p.add_argument("--other", action="append", default=[], help="another kernel or an older build, which says what is right then. More than one can be named")
    options = p.parse_args()
    report = explain(options)
    options.output.mkdir(parents=True, exist_ok=True)
    (options.output / "changes.json").write_bytes(encode(report))
    (options.output / "changes.md").write_text(markdown(report))
    print(markdown(report, options.counts_only))


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        raise SystemExit(f"changes: {error}") from error
