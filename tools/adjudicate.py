"""Check if an independent construction reproduces a saved development discrepancy."""

import argparse
from collections import Counter
import hashlib
import json
from pathlib import Path
import re
import subprocess

from campaign import lone, pinned, sha, unchanged
from exchange import family, kernel_family
from intelligence import read_dev, trailing_sketch
from suites import encode


def selection(brep, box):
    part, boxrun = brep["run"], box["run"]
    if (
        part["reference"] != "brep"
        or boxrun["reference"] != "box"
        or part["kernel"] != boxrun["kernel"]
    ):
        raise ValueError("expected paired candidate runs")
    old = {row["id"]: row["verdict"] for row in box["rows"]}
    if old.keys() != {row["id"] for row in brep["rows"]}:
        raise ValueError("box and STEP samples differ")
    return {
        r["id"]: r
        for r in brep["rows"]
        if r["verdict"] == "mismatch"
        and r.get("reference") == "brep"
        and old[r["id"]] in ("match", "match-loose")
    }


def classify(original, independent):
    # Endpoint is the first failed geometric property, not a cause or blame.
    if independent["verdict"] in ("match", "match-loose"):
        return "agreed-with-step"
    prop = original.get("cause", "").split(":")[0]
    if (
        independent["verdict"] != "mismatch"
        or prop not in ("volume", "area")
        or independent.get("cause", "").split(":")[0] != prop
    ):
        return "inconclusive"
    a, b = original["result"], independent["result"]
    for field in ("volume", "area"):
        if abs(a[field] - b[field]) > 1e-6 * max(a[field], b[field]):
            return "inconclusive"
    return "repeated"


def evaluate(rows, predictions):
    counts = Counter()
    for key, row in rows.items():
        prediction = predictions[key]
        if row["label"] == "inconclusive":
            counts["unlabelled"] += 1
        elif prediction == "abstain":
            counts["abstained"] += 1
        elif prediction == row["label"]:
            counts["correct"] += 1
        else:
            counts["incorrect"] += 1
    return {
        key: counts[key] for key in ("correct", "incorrect", "abstained", "unlabelled")
    }


def verify_inputs(ledger, deepcad, abc):
    """Match the CLI's ordered ABC digest for the chunk/stem directory layout."""
    selected = []
    for key in sorted(r["id"] for r in ledger["rows"]):
        if not re.fullmatch("[0-9]{4}/[0-9]{8}", key):
            raise ValueError("expected DeepCAD ID")
        steps = sorted(
            p for p in (abc / key).iterdir() if p.suffix.lower() in (".step", ".stp")
        )
        selected.append((key, sha(deepcad / (key + ".json")), [sha(p) for p in steps]))
    actual = hashlib.sha256(encode(selected).rstrip(b"\n")).hexdigest()
    if actual != ledger["run"]["experiment"]["manifest"]:
        raise ValueError("original histories or STEP inputs changed")


def replay(args):
    lone([args.reader, args.replay])
    pins = pinned([args.cli, args.reader, args.replay])
    brep, stamp = read_dev(args.ledger)
    box, boxstamp = read_dev(args.box)
    pairs = selection(brep, box)
    if not pairs:
        raise ValueError("no paired discrepancies")
    verify_inputs(brep, args.deepcad, args.abc)
    out = args.output
    out.mkdir(parents=True, exist_ok=False)
    cases = out / "histories"
    rows = {}
    for key, row in pairs.items():
        if not re.fullmatch("[0-9]{4}/[0-9]{8}", key):
            raise ValueError("expected DeepCAD ID")
        path = args.ledger.parent / "repros" / key.replace("/", "_") / "case.json"
        doc = json.loads(path.read_bytes())
        if doc["history"]["id"] != key:
            raise ValueError("wrong saved history")
        origin = args.deepcad / (key + ".json")
        restored = json.loads(
            subprocess.check_output([args.cli, "convert", origin, "--id", key])
        )
        if restored["history"] != doc["history"]:
            raise ValueError("changed DeepCAD conversion")
        target = cases / (key + ".json")
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(encode(restored))
        rows[key] = dict(
            property=row["cause"].split(":")[0],
            trailing_sketch=trailing_sketch(args.deepcad, key),
        )
    subprocess.run(
        [
            args.cli,
            "run",
            "--corpus",
            cases,
            "--abc",
            args.abc,
            "--adapter",
            args.replay,
            "--reference-adapter",
            args.reader,
            "--jobs",
            "2",
            "--output",
            out / "independent",
        ],
        check=True,
        stdout=subprocess.DEVNULL,
    )
    checked, checkstamp = read_dev(out / "independent" / "ledger.json")
    orig = brep["run"]
    new = checked["run"]
    if kernel_family(orig["kernel"]) == family(args.replay):
        raise ValueError("expected another replay kernel")
    verify_inputs(brep, args.deepcad, args.abc)
    for field in ("reader", "reader_digest", "deflection", "timeout_ms", "judge"):
        if orig["experiment"][field] != new["experiment"][field]:
            raise ValueError("reference settings changed")
    if set(rows) != {row["id"] for row in checked["rows"]}:
        raise ValueError("incomplete independent run")
    for r in checked["rows"]:
        k = r["id"]
        rows[k]["label"] = classify(pairs[k], r)
    report = dict(
        format="lupabench.adjudication/1",
        ledger_sha256=stamp,
        box_sha256=boxstamp,
        replay_sha256=checkstamp,
        engine=pins[args.replay][0],
        rows=rows,
        counts=dict(Counter(r["label"] for r in rows.values())),
        rule=evaluate(
            rows,
            {
                k: "repeated" if r["trailing_sketch"] else "abstain"
                for k, r in rows.items()
            },
        ),
    )
    unchanged(pins)
    (out / "labels.json").write_bytes(encode(report))
    print(report["counts"], report["rule"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for flag in (
        "cli",
        "ledger",
        "box",
        "reader",
        "replay",
        "abc",
        "deepcad",
        "output",
    ):
        p.add_argument("--" + flag, type=lambda s: Path(s).absolute(), required=True)
    replay(p.parse_args())
