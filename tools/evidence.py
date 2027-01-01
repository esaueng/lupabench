"""What the answers of designs rest on, and why a kernel does not get them right.

    python3 -B tools/evidence.py run designs/*.json --cli target/release/lupabench --adapter ONE --adapter OTHER --adapter THIRD --output FILE
    python3 -B tools/evidence.py show FILE... --causes causes.toml

`run` lets every kernel make every part, by steps and by faces, and compares the parts of each two kernels that share no code. Then it leaves out one
kernel after the other, settles again with those that are left, and grades everybody again. Runs of different designs can be shown together.
`show` says what stays settled, and gives each result that is not right the cause that somebody has written down for it. It ends with 1 if one has none,
or if a grade changes. docs/evidence.md has the rules.
"""

import argparse
from collections import Counter
from itertools import combinations
import json
from pathlib import Path
import re
import sys
import tempfile
import tomllib

import recipe
import settle
from campaign import sha
from compare import OUTCOMES, outcome, table

FORMAT = "lupabench.evidence/1"
# Whose fault a result is that is not right. What nobody could settle has no answer, and nobody is graded on it.
CAUSES = {"kernel": "The kernel", "adapter": "Its adapter", "recipe": "The design"}
NUMBERS = "volume", "area", "bbox"


def maker(kernel):
    """The name of a kernel without its version. Two versions of a kernel are one."""
    return kernel.split()[0]


# Running.


def made(row):
    """What one kernel makes of one case, as far as it matters here."""
    got = dict(got=outcome(row))
    if got["got"] == "unusable":
        raise ValueError(f"{row['id']}: the judge cannot use this case: {row.get('reason') or row.get('cause')}")
    if got["got"] != "right":
        # The judge has one of the two, and for a refusal both: what was asked for, and what the kernel says. Of what a kernel lacks it says only that it does.
        words = row.get("cause"), row.get("reason") if got["got"] != "unsupported" else None
        got["why"] = ": ".join(dict.fromkeys(filter(None, words)))
        if row.get("refused_by"):
            got["by"] = row["refused_by"]
    got |= {name: row["result"][name] for name in NUMBERS if name in (row.get("result") or {})}
    return got


def two(kernels, same, out=None):
    """The first two kernels that make the same part and share no code, if `out` is left out. Their part is the answer."""
    there = [kernel for kernel in kernels if maker(kernel) != out]
    return next((pair for pair in combinations(there, 2) if [*pair] in same), None)


def split(rows, shown, out=None):
    """Whether its two forms may ask for different parts, as tools/settle.py sees it: some kernel makes another part by faces, and none makes the right one.
    If it was shown without a kernel that they ask for the same, it takes two that share no code."""
    got = {kernel: row["got"] for kernel, row in rows.items() if maker(kernel) != out}
    others = {maker(kernel) for kernel, some in got.items() if some in ("wrong", "close")}
    return "right" not in got.values() and len(others) > shown


def run(options):
    kernels = {}
    for adapter in options.adapter:
        hello = settle.ask(adapter, dict(op="hello"))
        if hello["status"] != "hello":
            raise ValueError(f"{adapter} is not an adapter")
        if (name := f"{hello['kernel']} {hello['version']}") in kernels:
            raise ValueError(f"two adapters are called {name}")
        kernels[name] = adapter
    if len({*map(maker, kernels)}) < 2:
        raise ValueError("it takes two kernels that share no code")
    programs = {name: sha(Path(adapter)) for name, adapter in kernels.items()}
    parts, asked, none = {}, {}, {}
    for path in options.designs:
        doc, chains = settle.read(path)
        if not settle.kept(path).is_file():
            none[doc["id"]] = len(settle.names(doc, chains))
            continue
        answers = json.loads(settle.kept(path).read_bytes())
        for edits, (history, direct) in zip(settle.names(doc, chains), settle.forms(doc, chains)):
            name = history["id"]
            if name not in answers["parts"] or not settle.fresh(answers["parts"][name], history, direct):
                raise ValueError(f"{name}: this is not its answer. tools/settle.py --check says more")
            parts[name] = history, direct, answers["parts"][name]
            asked[name] = doc, edits
    if not parts:
        return dict(format=FORMAT, kernels=programs, none=none, parts={}, without={maker(kernel): dict(gone=[], changed={}) for kernel in kernels})

    like = recipe.Body([])

    def shown(answer):
        return answer["by_faces"].get("forms") == settle.SHOWN

    def graded(stage, some):
        """What every kernel makes of some parts, by steps and by faces. `some` has the answers."""
        records = []
        for name, answer in some.items():
            history, direct, _ = parts[name]
            records.append((name, settle.case(history, answer)))
            if direct:
                faces = settle.by_faces(name)
                records.append((faces, settle.case(direct | dict(id=faces), answer, history | dict(id=faces))))
        out = {case: {} for case, _ in records}
        for k, (kernel, adapter) in enumerate(kernels.items()):
            for case, row in settle.judged(options, folder, f"{stage}-{k}", "precision", records, adapter).items():
                out[case][kernel] = made(row)
            print(f"{kernel}: {dict(Counter(rows[kernel]['got'] for rows in out.values()))}", flush=True)
        return out

    with tempfile.TemporaryDirectory(dir=options.work) as folder:
        folder = Path(folder)
        rows = graded("all", {name: answer for name, (_, _, answer) in parts.items()})
        # Who has just left out an edit by faces? Only the test points of the part before it tell, because a hole that moves changes no volume.
        for k, (kernel, adapter) in enumerate(kernels.items()):
            records = []
            for name, (_, direct, _) in parts.items():
                before, faces = name.rpartition("--")[0], settle.by_faces(name)
                if direct and before in parts and rows[faces][kernel]["got"] == "wrong":
                    records.append((faces, settle.case(direct | dict(id=faces), parts[before][2], parts[before][0] | dict(id=faces))))
            for case, row in settle.judged(options, folder, f"before-{k}", "precision", records, adapter).items() if records else ():
                rows[case][kernel]["undone"] = outcome(row) in ("right", "close")
        same, few = {name: [] for name in parts}, {}
        for k, (one, other) in enumerate(combinations(kernels, 2)):
            if maker(one) == maker(other):
                continue
            # Both can make the same part while one of them is only close to the answer, so it is held to the part of the first one.
            trials = []
            for name, (history, _, answer) in parts.items():
                if {rows[name][one]["got"], rows[name][other]["got"]} <= {"right", "close"} and settle.close(rows[name][one], rows[name][other]):
                    few[name] = few.get(name) or settle.apart(recipe.Body(settle.asked_for(*asked[name]), like))
                    trials.append((name, history, answer | few[name] | {number: rows[name][one][number] for number in NUMBERS}))
            if not trials:
                continue
            differ = settle.unlike(options, folder, f"pair-{k}", trials, kernels[one], kernels[other])
            for name, _, _ in trials:
                if name not in differ:
                    same[name].append([one, other])
        without = {}
        for k, out in enumerate(dict.fromkeys(map(maker, kernels))):
            pairs, other = {name: two(kernels, same[name], out) for name in parts}, {}
            for name, pair in pairs.items():
                if pair and any(rows[name][pair[0]][number] != parts[name][2][number] for number in NUMBERS):
                    other[name] = parts[name][2] | {number: rows[name][pair[0]][number] for number in NUMBERS}
            # By the new numbers everybody can have another grade, and the answer may be turned down for that.
            now = rows | (graded(f"without-{k}", other) if other else {})
            gone = [name for name, (_, direct, answer) in parts.items() if not pairs[name] or any(now[name][kernel]["got"] != "right" for kernel in pairs[name])
                    or direct and split(now[settle.by_faces(name)], shown(answer), out)]
            changed = {}
            for case in (case for name in other if name not in gone for case in (name, settle.by_faces(name)) if case in now):
                if some := {kernel: [rows[case][kernel]["got"], row["got"]] for kernel, row in now[case].items() if row["got"] != rows[case][kernel]["got"]}:
                    changed[case] = some
            without[out] = dict(gone=gone, changed=changed)
    out = {}
    for name, (_, direct, answer) in parts.items():
        out[name] = dict(answer=answer["digest"], same=same[name], steps=rows[name])
        if direct:
            out[name] |= dict(faces=rows[settle.by_faces(name)], shown=shown(answer))
    return dict(format=FORMAT, kernels=programs, none=none, parts=out, without=without)


# Showing.


def together(files):
    """Several runs as one."""
    out = None
    for path in files:
        data = json.loads(path.read_bytes())
        if data.get("format") != FORMAT:
            raise ValueError(f"{path} is not from tools/evidence.py run")
        if out is None:
            out = data
            continue
        if data["kernels"] != out["kernels"]:
            raise ValueError(f"{path} is of other kernels, or of another build of them")
        if twice := (data["parts"].keys() & out["parts"].keys()) | (data["none"].keys() & out["none"].keys()):
            raise ValueError(f"{min(twice)} is in two of the files")
        out["parts"] |= data["parts"]
        out["none"] |= data["none"]
        for name, some in data["without"].items():
            out["without"][name]["gone"] += some["gone"]
            out["without"][name]["changed"] |= some["changed"]
    return out


def fitted(entry):
    """A cause that somebody has written down, ready to be looked for."""
    needs = {"kernel", "cause", "says", "note"}
    if not needs <= {*entry} <= needs | {"cases"} or entry["cause"] not in CAUSES:
        raise ValueError(f"a cause needs kernel, says, note, and as cause one of {', '.join(CAUSES)}: {entry}")
    cases = entry.get("cases", [])
    if type(cases) is not list or not all(type(word) is str for word in [*cases, *(entry[key] for key in needs)]):
        raise ValueError(f"everything in a cause is text, and cases is a list of names: {entry}")
    return entry | dict(fits=re.compile(entry["says"]))


def strangers(data, designs):
    """What the runs have to do with these designs: every part has the answer that it had then, and none is missing, by faces neither."""
    now, none = {}, set()
    for path in designs:
        if settle.kept(path).is_file():
            now |= json.loads(settle.kept(path).read_bytes())["parts"]
        else:
            none.add(path.stem)
    then, out = data["parts"], []
    for name in sorted(now.keys() | then.keys()):
        if name not in now or name not in then or now[name]["digest"] != then[name]["answer"]:
            out.append(f"{name}: these runs had another answer, or none")
        elif ("by_faces" in now[name]) is not ("faces" in then[name]):
            out.append(f"{name}: it can be made by faces, and these runs did not do that, or the other way round")
    return out + [f"{name}: it has an answer now, or had one then" for name in sorted(none ^ data["none"].keys())]


def read_causes(path):
    return [fitted(entry) for entry in tomllib.loads(path.read_text(encoding="utf-8")).get("cause", [])] if path else []


def fits(entry, case, kernel, row):
    """Whether this is the cause of a result. Two wrong parts can be wrong for different reasons, so somebody has to have looked at each: it is named."""
    named = entry.get("cases") or ([] if row["got"] == "wrong" else [case])
    return entry["kernel"] == maker(kernel) and case in named and bool(entry["fits"].search(said(row)))


def said(row):
    return ": ".join(filter(None, (row["got"], row.get("by") if row.get("by") != "kernel" else None, row["why"], "the edit is not done" if row.get("undone") else None)))


def results(data):
    """Every case: its name, the form it is in, the part it belongs to, and what each kernel makes of it."""
    for name, part in data["parts"].items():
        yield name, "steps", name, part["steps"]
        if "faces" in part:
            yield settle.by_faces(name), "faces", name, part["faces"]


def disputed(data):
    """The cases of which two kernels that share no code make another part, both with the same volume, area and box. It may be the same one, and then the
    answer may be wrong. If they left out an edit by faces, they are just wrong, and so they are if its two forms are known to ask for the same part."""
    for case, form, name, rows in results(data):
        if form == "faces" and data["parts"][name]["shown"]:
            continue
        for one, other in combinations([kernel for kernel, row in rows.items() if row["got"] == "wrong" and not row.get("undone") and {*NUMBERS} <= {*row}], 2):
            if maker(one) != maker(other) and settle.close(rows[one], rows[other]):
                yield case, one, other


def show(data, causes, reasons):
    """The report, and what is wrong with it."""
    kernels, parts, wrong = data["kernels"], data["parts"], []
    cases = [*results(data)]
    lines = ["## What each kernel makes", ""]
    counts = {kernel: Counter(rows[kernel]["got"] for *_, rows in cases) for kernel in kernels}
    lines += table(["", *kernels], *([label, *(f"{counts[kernel][got]:,}" for kernel in kernels)] for got, label in OUTCOMES.items()
                                     if any(some[got] for some in counts.values())), right=len(kernels))
    lines += [f"{len(parts):,} parts with an answer, and {len(cases) - len(parts):,} of them also by faces.", "", "## Why", ""]
    found = Counter()
    first, left = {}, {}
    for case, _, _, rows in cases:
        for kernel, row in rows.items():
            if row["got"] == "right":
                continue
            if (k := next((k for k, entry in enumerate(causes) if fits(entry, case, kernel, row)), None)) is None:
                left.setdefault((kernel, re.sub(r"\d+(\.\d+)?(e[-+]?\d+)?", "#", said(row))), []).append(case)
                continue
            found[k] += 1
            first.setdefault(k, case)
            if causes[k]["cause"] == "recipe":
                wrong.append(f"{case}: the design is at fault, so it cannot keep its answer")
    wrong += [f"{len(some)} of {kernel} without a cause, such as {some[0]}: {why}" for (kernel, why), some in left.items()]
    wrong += [f"no result fits this cause any more: {entry['kernel']}, {entry['says']}" for k, entry in enumerate(causes) if not found[k]]
    order = sorted(found, key=lambda k: (causes[k]["kernel"], -found[k]))
    lines += table(["Kernel", "Results", "At fault", "What it is", "Such as"], *(
        [causes[k]["kernel"], f"{found[k]:,}", CAUSES[causes[k]["cause"]], causes[k]["note"], f"`{first[k]}`"] for k in order)) if order else ["Every result is right." if not left else "No cause is written down yet.", ""]
    lines += ["## Without each kernel", ""]
    lines += table(["Left out", "Still settled", "Not settled any more", "Results with another grade"], *(
        [name, f"{len(parts) - len(some['gone']):,}", f"{len(some['gone']):,}", f"{sum(map(len, some['changed'].values())):,}"] for name, some in data["without"].items()), right=3)
    for name, some in data["without"].items():
        wrong += [f"{case}: without {name}, {kernel} is {now} and not {was}" for case, change in some["changed"].items() for kernel, (was, now) in change.items()]
    for name, part in parts.items():
        if not two(kernels, part["same"]):
            wrong.append(f"{name}: no two kernels make the same part any more")
        if "faces" in part and split(part["faces"], part["shown"]):
            wrong.append(f"{name}: no kernel makes it by faces, and some make another part. Somebody has to look whether its two forms ask for the same one")
    wrong += [f"{case}: {one} and {other} make a part with the same volume, area and box, and it is not the answer. Somebody has to look" for case, one, other in disputed(data)]
    designs = {name.partition("--")[0] for name in parts}
    lines += ["Planted mistakes were not made again. They test the judge and the test points, and no answer comes from them.", ""]
    lines += ["## Without an answer", "", f"{len(data['none'])} of {len(designs) + len(data['none'])} designs, with {sum(data['none'].values())} parts.", ""]
    lines += [f"- `{name}`: {reasons.get(name, '')}" for name in sorted(data["none"])]
    wrong += [f"{name}: it has no answer, and nothing says why" for name in sorted(data["none"]) if name not in reasons]
    return "\n".join(lines).strip() + "\n", wrong


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    commands = p.add_subparsers(dest="command", required=True)
    c = commands.add_parser("run", help="let every kernel make every part")
    c.add_argument("designs", nargs="+", type=Path, metavar="DESIGN")
    c.add_argument("--adapter", action="append", default=[], help="of a kernel")
    c.add_argument("--cli", required=True, help="the lupabench program")
    c.add_argument("--output", type=Path, required=True)
    c.add_argument("--work", type=Path, help="where to put temporary files")
    c.add_argument("--jobs", type=int, default=4, help="how many cases run at once")
    c = commands.add_parser("show", help="what stays settled without each kernel, and the cause of every result that is not right")
    c.add_argument("files", nargs="+", type=Path, metavar="FILE")
    c.add_argument("--causes", type=Path, help="those that somebody has written down")
    c.add_argument("--designs", type=Path, nargs="+", default=[], help="say whether the runs are of these designs and of the answers that they have now")
    c.add_argument("--unsettled", type=Path, nargs="+", default=[], help="why designs have no answer")
    options = p.parse_args()
    if options.command == "run":
        if options.output.exists():
            raise ValueError(f"output already exists: {options.output}")
        data = run(options)
        options.output.write_text(json.dumps(data) + "\n", encoding="utf-8")
        return 0
    reasons = {name: why for path in options.unsettled for name, why in tomllib.loads(path.read_text(encoding="utf-8")).items()}
    data = together(options.files)
    text, wrong = show(data, read_causes(options.causes), reasons)
    wrong += strangers(data, options.designs) if options.designs else []
    print(text)
    print("\n".join(wrong), file=sys.stderr)
    return bool(wrong)


if __name__ == "__main__":
    try:
        sys.exit(main())
    except (OSError, ValueError) as error:
        raise SystemExit(f"evidence: {error}") from error
