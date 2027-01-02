"""Audit a completed development campaign and report it."""

import argparse
from collections import Counter, defaultdict
import hashlib
import json
import math
from pathlib import Path
import re
import statistics
import subprocess

from campaign import fingerprint, selection, sha
from intelligence import read_dev
from suites import encode


def timing(values):
    if not values:
        return {"samples": 0}
    if any(not math.isfinite(v) or v < 0 for v in values):
        raise ValueError("invalid timing")
    return dict(
        samples=len(values),
        median_ms=statistics.median(values),
        p95_ms=sorted(values)[math.ceil(len(values) * 0.95) - 1],
    )


VOCABULARY = (
    "arc",
    "circle",
    "cut",
    "inner loop",
    "intersect",
    "join",
    "line",
    "new",
    "rotated frame",
    "several profiles",
)
# Listed only for a pool that has version 2 histories.
SELECTORS = {
    "all": "all edges",
    "through": "edge through a point",
    "nearest": "edge nearest a point",
    "parallel": "parallel edges",
    "extreme": "edges farthest along a direction",
    "face": "edges of the farthest face",
}
FEATURE_VOCABULARY = (
    "chamfer",
    "fillet",
    "part turn",
    "revolve",
    *SELECTORS.values(),
)
# Listed only for a pool that has version 3 histories.
FACES = {"through": "face through a point", "extreme": "faces farthest along a direction"}
COPIED = {"features": "copied features", "body": "copied body"}
RICHER_VOCABULARY = (
    "circular pattern",
    "linear pattern",
    "mirror",
    "shell",
    "closed shell",
    *FACES.values(),
    *COPIED.values(),
    "move faces",
    "delete faces",
    "resize hole",
    "resize fillet",
    "resize chamfer",
    "extrude to face",
    "sweep",
    "loft",
    "loft to a point",
    "unequal chamfer",
    "draft",
)
WORDS = {
    "lupabench.history/1": VOCABULARY,
    "lupabench.history/2": VOCABULARY + FEATURE_VOCABULARY,
    "lupabench.history/3": VOCABULARY + FEATURE_VOCABULARY + RICHER_VOCABULARY,
}


def vocabulary(features):
    """The history constructs one design uses. Coverage counts designs, not uses."""
    used = set()
    for feature in features:
        if feature["type"] != "extrude":
            used.add(feature["type"].replace("_", " "))
        if feature["type"] == "shell":
            used.update(FACES[s["type"]] for s in feature["open"])
            if not feature["open"]:
                used.add("closed shell")
            continue
        used.update(FACES[s["type"]] for s in (*feature.get("faces", ()), *([feature["face"]] if "face" in feature else ())))
        used.update(SELECTORS[s["type"]] for s in feature.get("edges", ()))
        if "of" in feature:
            used.add(COPIED[feature["of"]["type"]])
        if any("point" in section for section in feature.get("sections", ())):
            used.add("loft to a point")
        if "operation" not in feature:
            continue
        if "axis" in feature and feature["to"] - feature["from"] < math.tau - 1e-9:
            used.add("part turn")
        used.add(feature["operation"])
        if len(feature.get("profiles", ())) > 1:
            used.add("several profiles")
        for placed in feature.get("profiles") or [s for s in feature["sections"] if "frame" in s]:
            axes = [placed["frame"][k] for k in "xyz"]
            if [list(a) for a in axes] != [[1, 0, 0], [0, 1, 0], [0, 0, 1]]:
                used.add("rotated frame")
            holes = placed["profile"]["holes"]
            if holes:
                used.add("inner loop")
            for loop in (placed["profile"]["outer"], *holes):
                used.update(s["type"] for s in loop["segments"])
    if not used <= {*WORDS["lupabench.history/3"]}:
        raise ValueError("unknown history vocabulary")
    return used


SHAPES = {"match": "strict", "match-loose": "loose", "mismatch": "differs"}


def wrong_matches(rows):
    """Cases that match by verdict although a test point shows they are wrong."""
    matched = ("match", "match-loose")
    return [
        key
        for key, r in rows.items()
        if r.get("grade") == "wrong" and r["verdict"] in matched
    ]


def own_numbers(rows):
    """How well the meshes of the parts give volume and area, and how many parts report
    a number that their own mesh contradicts."""
    compared = [r["comparison"] for r in rows if r.get("comparison")]
    own = [c["own"] for c in compared if "own" in c]
    missing = sum("unmeasured" in c and "own" not in c for c in compared)
    out = dict(measured=len(own), unmeasured=missing)
    out["contradicted"] = sum("contradicts" in o for o in own)
    for name in ("volume", "area"):
        shares = [o[name]["accuracy"] / abs(o[name]["value"]) for o in own if o[name]["value"]]
        shares.sort()
        if shares:
            out[name] = dict(median=shares[len(shares) // 2], worst=shares[-1])
    return out


def uncertified(rows):
    """Bodies the kernel returned and itself called invalid. All of them count as
    mismatches. This says how many had the shape of the reference anyway."""
    counts = dict.fromkeys((*SHAPES.values(), "unmeasured"), 0)
    for row in rows:
        shape = (row.get("comparison") or {}).get("uncertified")
        returned = (row.get("cause") or "").startswith("invalid-result:")
        if row["verdict"] != "mismatch" or not returned:
            if shape is not None:
                raise ValueError("a certified result has an uncertified shape")
            continue
        # Older ledgers and inverted boxes have no measurement.
        counts["unmeasured" if shape is None else SHAPES[shape]] += 1
    return counts


ANSWERS = {
    "refused-by-kernel": "Refused by the kernel",
    "refused-by-adapter": "By the adapter",
    "refused": "Not said by whom",
    "twin": "Twin not built either",
    "changed": "Refused, and the part changed",
    "not-shown": "Refused, and the part not shown again",
    "valid": "Part called valid",
    "invalid": "Part called invalid",
    "nothing": "No answer",
    "not-asked": "Not asked, as the part was not right",
}
# Only a part that was there before can show these.
LIVE = ("changed", "not-shown", "not-asked")


def refusals(rows):
    """How each kind of request that must be refused was answered."""
    counts = defaultdict(Counter)
    for row in rows:
        if asked := row.get("must_refuse"):
            answer = asked["answer"]
            built = row["verdict"] in ("match", "match-loose")
            # A kernel that refuses the possible twin too says nothing by refusing.
            if answer.startswith("refused") and not built:
                answer = "twin"
            counts[asked["request"]][answer] += 1
    return {k: dict(v) for k, v in sorted(counts.items())}


def audit(root, suite, cli):
    pin = root / "campaign.json"
    meta = json.loads(pin.read_bytes())
    ledger, digest = read_dev(root / "combined" / "ledger.json")
    run = ledger["run"]
    manifest = suite / "manifest.json"
    executables = meta["executables"]
    if (
        meta["format"] != "lupabench.campaign/1"
        or meta["split"] != "dev"
        or len(executables) != (2 if run["reference"] == "analytic" else 3)
        or sha(cli) != executables[0]
        or fingerprint(executables[1]) != run["build"]
        or (fingerprint(executables[2]) if len(executables) == 3 else None)
        != run["experiment"]["reader_digest"]
        or meta["seed"] != run["seed"]
        or meta["count"] != run["count"]
        or meta["timeout_ms"] != run["experiment"]["timeout_ms"]
        or run["experiment"]["shard"] is not None
        or sha(manifest) != meta["manifest"]
        or meta["manifest"] != run["experiment"]["manifest"]
    ):
        raise ValueError("campaign and ledger do not agree")
    settings = sha(pin)
    rows = {row["id"]: row for row in ledger["rows"]}
    ids = sorted(rows)
    wanted = subprocess.check_output(
        [cli, "list", *selection(suite, meta)], text=True
    ).splitlines()
    if wanted != ids:
        raise ValueError("wrong selection or missing results")
    if not 1 <= meta["shards"] <= len(rows):
        raise ValueError("invalid shard count")
    resources = []
    for i in range(meta["shards"]):
        part = root / f"part-{i:05d}"
        receipt = json.loads((part / "receipt.json").read_bytes())
        data, stamp = read_dev(part / "ledger.json")
        source = data["run"]
        shard = source["experiment"]["shard"]
        source["experiment"]["shard"] = None
        if (
            receipt["campaign"] != settings
            or receipt["index"] != i
            or receipt["ledger"] != stamp
            or source != run
            or shard != [i, meta["shards"]]
            or data["rows"] != [rows[k] for k in ids[i :: meta["shards"]]]
        ):
            raise ValueError("incompatible shard or modified result")
        resources.append(receipt)
    index = json.loads(manifest.read_bytes())
    expected = dict(index["entries"])
    external = index["suite"] == "external"
    families = defaultdict(Counter)
    operations = Counter()
    coverage = Counter()
    listed = ()
    distinct = set()
    groups = set()
    face_checks = 0
    failures = []
    for key, row in rows.items():
        if not re.fullmatch("[a-z][a-z0-9-]{0,127}", key):
            raise ValueError("invalid suite key")
        data = (
            suite / "cases" / (key + (".step" if external else ".json"))
        ).read_bytes()
        if hashlib.sha256(data).hexdigest() != expected[key]:
            raise ValueError("campaign input changed")
        family = "step"
        if not external:
            doc = json.loads(data)
            params = doc["parameters"]
            family = params["family"]
            groups.add(params.get("group", key))
            features = doc["history"]["features"]
            operations.update(f.get("operation", f["type"]) for f in features)
            # The words of the latest version that the pool has.
            listed = max(listed, WORDS[doc["history"]["format"]], key=len)
            coverage.update(vocabulary(features))
            distinct.add(hashlib.sha256(encode(features)).digest())
            if "expected_face_kinds" in doc:
                face_checks += 1
                if (
                    row.get("result", {}).get("face_kinds")
                    != doc["expected_face_kinds"]
                ):
                    failures.append(key)
        families[family][row["verdict"]] += 1
    counts = Counter(r["verdict"] for r in rows.values())
    # Older ledgers have no grades and no faults.
    grades = Counter(r["grade"] for r in rows.values() if "grade" in r)
    faults = Counter(r["fault"] for r in rows.values() if "fault" in r)
    report = dict(
        format="lupabench.report/1",
        ledger_sha256=digest,
        campaign_sha256=settings,
        selected=len(rows),
        verdicts=dict(counts),
        grades=dict(grades),
        faults=dict(faults),
        own_numbers=own_numbers(rows.values()),
        wrong_matches=wrong_matches(rows),
        uncertified=uncertified(rows.values()),
        refusals=refusals(rows.values()),
        live_refusals=any("must_refuse" in r and r.get("steps") for r in rows.values()),
        # Refusals of possible parts that the kernel never saw.
        adapter_refusals=sum(
            r["verdict"] == "refused" and r.get("refused_by") == "adapter"
            for r in rows.values()
        ),
        families=dict(families),
        operation_counts=dict(operations),
        # Fewest designs first, so untested constructs lead the list.
        vocabulary=None
        if external
        else sorted(((k, coverage[k]) for k in listed), key=lambda x: (x[1], x[0])),
        exact_feature_sequences=len(distinct),
        design_groups=len(groups),
        face_checks=face_checks,
        face_disagreements=failures,
        shard_seconds=sum(x["seconds"] for x in resources),
        cpu_seconds=sum(x["user_seconds"] + x["system_seconds"] for x in resources),
        largest_process_rss_kib=max(x["max_rss_kib"] for x in resources),
        case_wall=timing([r["ms"] for r in rows.values()]),
        kernel=timing(
            [
                r["result"]["ms"]
                for r in rows.values()
                if r.get("result", {}).get("ms") is not None
            ]
        ),
    )
    return report


def aggregate(r):
    """The report without case ids, which may leave the machine."""
    return {
        **r,
        "format": "lupabench.report-aggregate/1",
        "face_disagreements": len(r["face_disagreements"]),
        "wrong_matches": len(r["wrong_matches"]),
    }


def markdown(r):
    items = [
        f"## Development campaign · {r['selected']:,} selected",
        "",
        f"{r['shard_seconds']:.1f} s over sequential shards, {r['cpu_seconds']:.1f} CPU seconds, largest process {r['largest_process_rss_kib'] / 1024:.1f} MiB RSS.",
        "",
        "Verdicts: "
        + ", ".join(f"{k} {n:,}" for k, n in sorted(r["verdicts"].items()))
        + ".",
        "",
    ]
    if r["grades"]:
        order = ("right", "close", "wrong", "invalid")
        items.extend(
            [
                "Grades of the returned parts: "
                + ", ".join(f"{k} {r['grades'].get(k, 0):,}" for k in order)
                + ". They change no verdict.",
                "",
            ]
        )
    if hidden := len(r["wrong_matches"]):
        items.extend(
            [
                f"**{hidden:,} parts match by verdict and are wrong at a test point or in their own mesh.**",
                "",
            ]
        )
    if r["faults"]:
        texts = dict(
            shape="the shape",
            number="only a number that the kernel reports",
            mesh="the mesh",
            undecided="not clear",
        )
        items.extend(
            [
                "What is wrong with the parts that are not right: "
                + ", ".join(f"{text} {r['faults'].get(k, 0):,}" for k, text in texts.items())
                + ".",
                "",
            ]
        )
    if r["adapter_refusals"]:
        items.extend(
            [
                f"In {r['adapter_refusals']:,} of the refused cases the adapter refused, and the kernel was not asked.",
                "",
            ]
        )
    if r["refusals"]:
        columns = {k: name for k, name in ANSWERS.items() if r["live_refusals"] or k not in LIVE}
        unharmed = " and the part that was there before is unchanged" if r["live_refusals"] else ""
        items.extend(
            [
                f"These requests must be refused. A refusal counts when the possible twin is built{unharmed}, and strictly only when the kernel refused.",
                "",
                "| Request | " + " | ".join(columns.values()) + " |",
                "|---|" + "---:|" * len(columns),
            ]
        )
        for request, n in r["refusals"].items():
            cells = " | ".join(f"{n.get(k, 0):,}" for k in columns)
            items.append(f"| {request} | {cells} |")
        items.append("")
    own = r["own_numbers"]
    if own["measured"]:
        known = [
            f"the {name} to {own[name]['median']:.1g} in half of them and {own[name]['worst']:.1g} in the worst"
            for name in ("volume", "area")
            if name in own
        ]
        items.extend(
            [
                f"The meshes of {own['measured']:,} parts give "
                + ", and ".join(known)
                + f", as shares. {own['contradicted']:,} contradict a number that the kernel "
                f"reports. {own['unmeasured']:,} could not be measured.",
                "",
            ]
        )
    shapes = r["uncertified"]
    if returned := sum(shapes.values()):
        items.extend(
            [
                f"The kernel returned {returned:,} of the mismatches without certifying them. "
                f"Measured against the reference, {shapes['strict']:,} have the same shape, "
                f"{shapes['loose']:,} are close and {shapes['differs']:,} differ. "
                f"{shapes['unmeasured']:,} have no measurement. This changes no verdict.",
                "",
            ]
        )
    for field, name in (("case_wall", "Case wall"), ("kernel", "Kernel")):
        t = r[field]
        if t["samples"]:
            items.append(
                f"{name} time over {t['samples']:,} observations had median {t['median_ms']:.2f} ms and p95 {t['p95_ms']:.2f} ms."
            )
        else:
            items.append(f"{name} time was unavailable.")
    if r["face_checks"]:
        items.append(
            f"{len(r['face_disagreements'])} of {r['face_checks']} face-type checks disagreed."
        )
    items.extend(
        [
            "",
            "| Family | Selected | Strict | Loose | Other candidate outcomes | Excluded |",
            "|---|---:|---:|---:|---:|---:|",
        ]
    )
    for family, v in sorted(r["families"].items()):
        n = sum(v.values())
        strict, loose, excluded = [
            v.get(k, 0) for k in ("match", "match-loose", "reference-invalid")
        ]
        label = family if re.fullmatch("[a-z0-9-]+", family) else "other"
        items.append(
            f"| {label} | {n} | {strict} | {loose} | {n - strict - loose - excluded} | {excluded} |"
        )
    if r["vocabulary"] is not None:
        gaps = [name for name, n in r["vocabulary"] if not n]
        rare = [f"{name} ({n:,})" for name, n in r["vocabulary"] if n][:3]
        items.extend(
            [
                "",
                f"History constructs never exercised: {', '.join(gaps) or 'none'}. "
                f"Fewest designs: {', '.join(rare)}.",
            ]
        )
    return "\n".join(items) + "\n"


def strict(results):
    """What keeps a campaign from being right in every case, or an empty text."""
    lacks = {
        "no strict match": results["selected"] - results["verdicts"].get("match", 0),
        "another number of faces": len(results["face_disagreements"]),
        # A verdict can be a match while the part has material in the wrong place.
        "not graded right": sum(n for g, n in results["grades"].items() if g != "right"),
    }
    return ", ".join(f"{text} ({n:,})" for text, n in lacks.items() if n)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ("campaign", "suite", "cli", "output"):
        p.add_argument("--" + flag, type=Path, required=True)
    p.add_argument("--require-strict", action="store_true")
    args = p.parse_args()
    results = audit(args.campaign, args.suite, args.cli.absolute())
    args.output.mkdir(parents=True, exist_ok=False)
    (args.output / "report.json").write_bytes(encode(results))
    text = markdown(results)
    (args.output / "report.md").write_text(text)
    # Whole or not at all: an interrupted scheduled run still uploads it.
    part = args.output / "aggregate.part"
    part.write_bytes(encode(aggregate(results)))
    part.replace(args.output / "aggregate.json")
    print(text)
    if args.require_strict and (missing := strict(results)):
        raise SystemExit(f"not every result is strict: {missing}")
