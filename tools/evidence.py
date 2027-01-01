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

import settle
from campaign import sha
from compare import OUTCOMES, alike_in_numbers, outcome, table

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


def split(rows, answer, out=None):
    """Whether the two forms of an edit may ask for different parts: some kernel makes another part by faces, and none makes the right one."""
    got = {row["got"] for kernel, row in rows.items() if maker(kernel) != out}
    return answer["by_faces"].get("forms") != settle.SHOWN and bool(got & {"wrong", "close"}) and "right" not in got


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
    parts, none, cases = {}, {}, []
    for path in options.designs:
        doc, chains = settle.read(path)
        if not settle.kept(path).is_file():
            none[doc["id"]] = len(settle.names(doc, chains))
            continue
        answers = json.loads(settle.kept(path).read_bytes())
        for history, direct in settle.forms(doc, chains):
            name = history["id"]
            if name not in answers["parts"] or not settle.fresh(answers["parts"][name], history, direct):
                raise ValueError(f"{name}: this is not its answer. tools/settle.py --check says more")
            parts[name] = history, direct, answers["parts"][name]
    if not parts:
        return dict(format=FORMAT, kernels=programs, none=none, parts={}, without={maker(kernel): dict(gone=[], changed={}) for kernel in kernels})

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
        same = {name: [] for name in parts}
        for k, (one, other) in enumerate(combinations(kernels, 2)):
            trials = [(name, history, answer) for name, (history, _, answer) in parts.items() if rows[name][one]["got"] == rows[name][other]["got"] == "right"]
            if maker(one) == maker(other) or not trials:
                continue
            differ = settle.unlike(options, folder, f"pair-{k}", trials, kernels[one], kernels[other])
            for name, _, _ in trials:
                if name not in differ:
                    same[name].append([one, other])
        without = {}
        for k, out in enumerate(dict.fromkeys(map(maker, kernels))):
            gone, other = [], {}
            for name, (_, direct, answer) in parts.items():
                faces = settle.by_faces(name)
                pair = two(kernels, same[name], out)
                if not pair or direct and split(rows[faces], answer, out):
                    gone.append(name)
                elif any(rows[name][pair[0]][number] != answer[number] for number in NUMBERS):
                    other[name] = answer | {number: rows[name][pair[0]][number] for number in NUMBERS}
            again = graded(f"without-{k}", other) if other else {}
            changed = {case: {kernel: [rows[case][kernel]["got"], row["got"]] for kernel, row in some.items() if row["got"] != rows[case][kernel]["got"]}
                       for case, some in again.items()}
            without[out] = dict(gone=gone, changed={case: some for case, some in changed.items() if some})
    out = {}
    for name, (_, direct, answer) in parts.items():
        out[name] = dict(answer=answer["digest"], same=same[name], steps=rows[name])
        if direct:
            out[name] |= dict(faces=rows[settle.by_faces(name)], shown=answer["by_faces"].get("forms") == settle.SHOWN)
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
    return entry | dict(fits=re.compile(entry["says"]))


def strangers(data, designs):
    """What the runs have to do with these designs: every part has the answer that it had then, and none is missing."""
    now, none = {}, set()
    for path in designs:
        if settle.kept(path).is_file():
            now |= {name: answer["digest"] for name, answer in json.loads(settle.kept(path).read_bytes())["parts"].items()}
        else:
            none.add(path.stem)
    then = {name: part["answer"] for name, part in data["parts"].items()}
    return [f"{name}: these runs had another answer, or none" for name in sorted(now.keys() | then.keys()) if now.get(name) != then.get(name)] + [
        f"{name}: it has an answer now, or had one then" for name in sorted(none ^ data["none"].keys())]


def read_causes(path):
    return [fitted(entry) for entry in tomllib.loads(path.read_text(encoding="utf-8")).get("cause", [])] if path else []


def fits(entry, case, kernel, row):
    """Whether this is the cause of a result. Two wrong parts can be wrong for different reasons, so somebody has to have looked at each: it is named."""
    named = entry.get("cases") or ([] if row["got"] == "wrong" else [case])
    return entry["kernel"] == maker(kernel) and case in named and bool(entry["fits"].search(said(row)))


def said(row):
    return ": ".join(filter(None, (row["got"], row.get("by") if row.get("by") != "kernel" else None, row["why"])))


def results(data):
    """Every case: its name, the form it is in, the part it belongs to, and what each kernel makes of it."""
    for name, part in data["parts"].items():
        yield name, "steps", name, part["steps"]
        if "faces" in part:
            yield settle.by_faces(name), "faces", name, part["faces"]


def disputed(data):
    """The cases of which two kernels that share no code make the same part, and it is not the answer. If they left out an edit by faces, they are just wrong."""
    for case, form, name, rows in results(data):
        if form == "faces" and data["parts"][name]["shown"]:
            continue
        before = data["parts"].get(name.rpartition("--")[0], {}).get("steps", {}) if form == "faces" else {}
        for one, other in combinations([kernel for kernel, row in rows.items() if row["got"] == "wrong" and {*NUMBERS} <= {*row}], 2):
            if maker(one) != maker(other) and alike_in_numbers(rows[one], rows[other]) and not any(
                    row["got"] == "right" and alike_in_numbers(row, rows[one]) for row in before.values()):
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
        if "faces" in part and split(part["faces"], dict(by_faces=dict(forms=settle.SHOWN if part["shown"] else ""))):
            wrong.append(f"{name}: no kernel makes it by faces, and one makes another part. Its two forms may ask for different parts")
    wrong += [f"{case}: {one} and {other} make the same part, and it is not the answer. Somebody has to look" for case, one, other in disputed(data)]
    designs = {name.partition("--")[0] for name in parts}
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
