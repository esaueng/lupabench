"""Development-only STEP exchange and static conversion trials, with separate denominators."""

import argparse
import ast
import hashlib
import json
from pathlib import Path
import re
import subprocess
import tempfile
from collections import Counter

from campaign import fingerprint, lone, pinned, sha, unchanged
from intelligence import holdout, read_dev
from precision import prism
from suites import encode, write_suite


def literal(node):
    if not isinstance(node, ast.Constant) or type(node.value) not in (float, int):
        raise ValueError("nonliteral dimension")
    if not 0 < node.value <= 1e6:
        raise ValueError("dimension outside converter range")
    return float(node.value)


def convert(source, key):
    """Parse an entire CadQuery program. Never import it or evaluate an expression."""
    if len(source) > 65536:
        raise ValueError("oversize program")
    tree = ast.parse(source)
    if len(tree.body) != 2:
        raise ValueError("unsupported program")
    imp, stmt = tree.body
    if not isinstance(imp, ast.Import) or [(x.name, x.asname) for x in imp.names] != [
        ("cadquery", "cq")
    ]:
        raise ValueError("unsupported import")
    if (
        not isinstance(stmt, ast.Assign)
        or len(stmt.targets) != 1
        or not isinstance(stmt.targets[0], ast.Name)
        or stmt.targets[0].id != "result"
    ):
        raise ValueError("unsupported assignment")
    steps = []
    node = stmt.value
    while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        steps.append((node.func.attr, node.args, node.keywords))
        node = node.func.value
    if not isinstance(node, ast.Name) or node.id != "cq":
        raise ValueError("unsupported expression")

    def take(name, n, keywords=()):
        if not steps:
            raise ValueError("incomplete chain")
        op, params, kwargs = steps.pop()
        if op != name or len(params) != n or tuple(k.arg for k in kwargs) != keywords:
            raise ValueError("unsupported operation or argument")
        return [*params, *(k.value for k in kwargs)]

    def token(op, value):
        (arg,) = take(op, 1)
        if not isinstance(arg, ast.Constant) or arg.value != value:
            raise ValueError("unsupported plane")

    token("Workplane", "XY")
    box = steps and steps[-1][0] == "box"
    if box:
        a, b, h = map(literal, take("box", 3))
        z = -h / 2
    else:
        a, b = map(literal, take("rect", 2))
        (h,) = map(literal, take("extrude", 1))
        z = 0.0
    features = [prism("new", [0, 0, 0], z, z + h, a, b)]
    if steps:
        token("faces", ">Z")
        take("workplane", 0)
        if not steps or steps[-1][0] != "hole":
            raise ValueError("unsupported face operation")
        if steps[-1][2]:
            diameter, depth = map(literal, take("hole", 1, ("depth",)))
        else:
            (diameter,) = map(literal, take("hole", 1))
            depth = h
        if steps or diameter >= min(a, b) or depth > h:
            raise ValueError("unsupported terminal cut")
        start = z + h - depth if depth < h else z - h
        features.append(prism("cut", [0, 0, 0], start, z + 2 * h, diameter))
    return dict(
        format="lupabench.case/1",
        history=dict(format="lupabench.history/1", id=key, features=features),
    )


def selected(batch, column, wanted):
    """Rows whose column value is wanted. Other rows never become objects here."""
    rows = [i for i, v in enumerate(batch.column(column)) if wanted(v.as_py())]
    return batch.take(rows).to_pylist() if rows else []


def step_key(data):
    return "step-" + hashlib.sha256(data).hexdigest()


def programs(directory, keys, arcade=False):
    """Programs for the selected keys only.

    Dataset files mix both splits. Every STEP is hashed to place it, and Parquet
    decodes whole compressed pages, which can include neighbouring programs. An
    unselected program is never converted, returned, stored or shown."""
    import pyarrow.parquet as pq

    found = {}

    def add(key, data):
        if isinstance(data, str):
            data = data.encode()
        if key in found and found[key] != data:
            raise ValueError("ambiguous histories for a single STEP digest")
        found[key] = data

    if arcade:
        targets = {}
        ids = Counter()
        for path in sorted((directory / "geometry").glob("*.parquet")):
            for batch in pq.ParquetFile(path).iter_batches(
                batch_size=16, columns=["id", "step"]
            ):
                ids.update(batch.column("id").to_pylist())
                for row in selected(batch, "step", lambda s: step_key(s) in keys):
                    targets[row["id"]] = step_key(row["step"])
        # Count every row. An ID shared with an unselected part, which may be
        # held out, could otherwise bring in that part's program.
        if any(ids[key] != 1 for key in targets):
            raise ValueError("duplicate geometry join key")
        for path in sorted((directory / "code").glob("*.parquet")):
            for batch in pq.ParquetFile(path).iter_batches(
                batch_size=256, columns=["id", "code"]
            ):
                for row in selected(batch, "id", targets.__contains__):
                    add(targets[row["id"]], row["code"])
        return found
    for path in sorted(directory.rglob("*.parquet")):
        for batch in pq.ParquetFile(path).iter_batches(
            batch_size=16, columns=["step_file", "cadquery_file"]
        ):
            for row in selected(batch, "step_file", lambda s: step_key(s) in keys):
                add(step_key(row["step_file"]), row["cadquery_file"])
    return found


def family(binary):
    req = encode(dict(protocol="lupabench/1", op="hello"))
    reply = json.loads(subprocess.check_output([binary], input=req, timeout=30))
    if reply.get("status") != "hello" or reply.get("protocol") != "lupabench/1":
        raise ValueError("invalid greeting")
    return kernel_family(reply["kernel"])


def kernel_family(name):
    words = re.findall("[a-z0-9]+", name.lower())
    if not words:
        raise ValueError("unnamed kernel")
    return "occt" if "".join(words).startswith(("occt", "opencascade")) else words[0]


def run(args, name, source, adapter):
    dest = args.output / name
    cmd = [
        args.cli,
        "run",
        *source,
        "--adapter",
        adapter,
        "--jobs",
        str(args.jobs),
        "--output",
        dest,
    ]
    cmd.extend(["--reference-adapter", args.reader])
    subprocess.run(cmd, check=True, stdout=subprocess.DEVNULL)
    ledger, _ = read_dev(dest / "ledger.json")
    # A stage run by a replaced executable must not be reported under the old one.
    # Corpus runs record no candidate build, so also hash the files themselves.
    unchanged(args.pins)
    data = ledger["run"]
    if data["experiment"]["reader_digest"] != fingerprint(
        args.pins[args.reader][0]
    ) or data.get("build", fingerprint(args.pins[adapter][0])) != fingerprint(
        args.pins[adapter][0]
    ):
        raise ValueError("an executable changed during the trial")
    return {r["id"]: r["verdict"] for r in ledger["rows"]}


def pair(root, key, case, step):
    histories = root / "histories"
    folder = root / "step" / key
    histories.mkdir(parents=True, exist_ok=True)
    folder.mkdir(parents=True)
    (histories / (key + ".json")).write_bytes(encode(case))
    (folder / "shape.step").write_bytes(step)


def paired(args, name, root, adapter):
    return run(
        args, name, ["--corpus", root / "histories", "--abc", root / "step"], adapter
    )


def export(executable, history):
    with tempfile.TemporaryFile() as target:
        try:
            r = subprocess.run(
                [executable],
                input=encode(history),
                stdout=target,
                stderr=subprocess.DEVNULL,
                timeout=60,
            )
        except subprocess.TimeoutExpired:
            return "timeout", None
        if r.returncode:
            return "export-failed", None
        target.seek(0)
        data = target.read(64 * 1024 * 1024 + 1)
    if (
        len(data) > 64 * 1024 * 1024
        or not data.lstrip().startswith(b"ISO-10303-21;")
        or not data.rstrip().endswith(b"END-ISO-10303-21;")
    ):
        return "invalid-step", None
    return "exported", data


def trial(args):
    lone([args.reader, args.adapter])
    tools = [args.cli, args.reader, args.adapter]
    if args.training is None:
        tools.append(args.exporter)
    args.pins = pinned(tools)
    if (
        family(args.reader) == family(args.adapter)
        or args.pins[args.reader][0] == args.pins[args.adapter][0]
    ):
        raise ValueError("a separate reference kernel is required")
    manifest = args.suite / "manifest.json"
    m = json.loads(manifest.read_bytes())
    index = dict(m["entries"])
    converting = args.training is not None
    if converting:
        if m["suite"] != "external" or not m["source"].startswith(("zero@", "arcade@")):
            raise ValueError("expected pinned Zero-to-CAD or ARCADE STEP inputs")
    elif m["suite"] != "synthetic":
        raise ValueError("expected synthetic designs for export")
    cmd = [
        args.cli,
        "list",
        "--suite",
        args.suite,
        "--count",
        str(args.count),
        "--seed",
        str(args.seed),
    ]
    keys = subprocess.check_output(cmd, text=True).splitlines()
    if len(keys) != args.count or any(holdout(k) for k in keys):
        raise ValueError("unexpected selection")
    arcade = m["source"].startswith("arcade@")
    raw = programs(args.training, set(keys), arcade) if converting else {}
    out = args.output
    out.mkdir(parents=True, exist_ok=False)
    report = dict(
        format="lupabench.exchange/1",
        source=m["source"],
        manifest=sha(manifest),
        task="conversion" if converting else "roundtrip",
        seed=args.seed,
        selected=len(keys),
        reader=args.pins[args.reader][0],
        adapter=args.pins[args.adapter][0],
        cli=args.pins[args.cli][0],
        rows={k: {} for k in keys},
    )
    if converting:
        report["parquet_sha256"] = [
            sha(p) for p in sorted(args.training.rglob("*.parquet"))
        ]
    else:
        report["exporter"] = args.pins[args.exporter][0]
        # Require a match with the independently qualified original before export.
        initial = run(
            args,
            "construction",
            [
                "--suite",
                args.suite,
                "--count",
                str(args.count),
                "--seed",
                str(args.seed),
            ],
            args.adapter,
        )
    pairs = {}
    for key, record in report["rows"].items():
        suffix = ".step" if converting else ".json"
        path = args.suite / "cases" / (key + suffix)
        data = path.read_bytes()
        if hashlib.sha256(data).hexdigest() != index[key]:
            raise ValueError("changed suite input")
        if converting:
            if key != "step-" + index[key]:
                raise ValueError("history and STEP identity differ")
            if key not in raw or raw[key] is None:
                record["acquisition"] = "missing-history"
                continue
            record["acquisition"] = "found"
            record["history_sha256"] = hashlib.sha256(raw[key]).hexdigest()
            try:
                if arcade:
                    from canonical import convert_program

                    doc = convert_program(raw[key].decode("utf8"), key)
                else:
                    doc = convert(raw[key].decode("utf8"), key)
            except (ValueError, SyntaxError, RecursionError):
                record["conversion"] = "unsupported"
                continue
            record["conversion"] = "converted"
            step = data
        else:
            record["construction"] = initial[key]
            if initial[key] != "match":
                continue
            doc = json.loads(data)
            record["export"], step = export(args.exporter, doc["history"])
            if step is None:
                continue
            record["step_sha256"] = hashlib.sha256(step).hexdigest()
        pair(out / "pairs", key, doc, step)
        pairs[key] = (doc, step)
    if pairs:
        # Both the original history and the STEP must independently reconstruct
        # the same body, including interior and topology, before candidate replay.
        checks = paired(args, "qualification", out / "pairs", args.reader)
        if set(checks) != set(pairs):
            raise ValueError("incomplete reference results")
        qualified = {}
        for key, verdict in checks.items():
            report["rows"][key]["qualification"] = verdict
            if verdict == "match":
                qualified[key] = pairs[key]
        if qualified:
            if converting:
                for key, (doc, step) in qualified.items():
                    pair(out / "accepted", key, doc, step)
                results = paired(args, "replay", out / "accepted", args.adapter)
            else:
                write_suite(
                    out / "accepted",
                    "external",
                    "roundtrip/" + report["exporter"],
                    m["license"],
                    ((key, step) for key, (_, step) in qualified.items()),
                )
                results = run(
                    args, "reimport", ["--suite", out / "accepted"], args.adapter
                )
            if set(results) != set(qualified):
                raise ValueError("incomplete candidate results")
            for key, value in results.items():
                report["rows"][key]["replay" if converting else "reimport"] = value
    stages = (
        ("acquisition", "conversion", "qualification", "replay")
        if converting
        else ("construction", "export", "qualification", "reimport")
    )
    report["counts"] = {
        s: dict(Counter(r.get(s, "not-attempted") for r in report["rows"].values()))
        for s in stages
    }
    unchanged(args.pins)
    (out / "exchange.json").write_bytes(encode(report))
    print(json.dumps(report["counts"], indent=2))


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("cli", "adapter", "reader", "suite", "output"):
        p.add_argument("--" + name, type=lambda s: Path(s).absolute(), required=True)
    modes = p.add_mutually_exclusive_group(required=True)
    modes.add_argument("--training", type=Path)
    modes.add_argument("--exporter", type=lambda s: Path(s).absolute())
    p.add_argument("--count", type=int, default=100)
    p.add_argument("--seed", type=int, default=1)
    p.add_argument("--jobs", type=int, default=2)
    trial(p.parse_args())
