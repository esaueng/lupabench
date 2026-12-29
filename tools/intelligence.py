"""Read a finished dev ledger. Emit advisory evidence to a fresh directory only."""

import argparse
import hashlib
import json
import re
import statistics
import subprocess
import tempfile
import time
from collections import Counter, defaultdict
from html import escape
from pathlib import Path

from suites import (
    FAMILIES,
    FEATURE_FAMILIES,
    STRESS_FAMILIES,
    VERSION_3_FAMILIES,
    encode,
    generated,
    write_suite,
)

VERDICTS = (
    "match",
    "match-loose",
    "mismatch",
    "refused",
    "unsupported-feature",
    "crash",
    "timeout",
    "reference-invalid",
)
CHECKS = (
    "volume",
    "area",
    "surface",
    "probes",
    "material witness",
    "bbox",
    "open-mesh",
    "invalid-result",
    "topology counts differ",
    "self-inconsistent",
    "reference qualification",
    "no reference STEP",
    "reference unreadable",
    "history does not build the reference",
    "reference fails its checks",
    "malformed history",
    "history",
    "kernel",
    "boolean",
    "profile",
    "extrude",
    "import",
    "measure",
    "protocol error",
)
PROMPT = """You are a CAD benchmark analyst. These are aggregate development counts.
Give a testable hypothesis, uncertainty and a deterministic verification step.
Do not infer a confirmed kernel defect from a mismatch alone. You can abstain.
Return only JSON with string fields hypothesis and verify, and optionally a
proposal with family from the supplied list and numeric scale between 0.1 and 10."""


def holdout(key):
    # Mirrors corpus::is_holdout. Reject a mislabelled dev ledger too.
    h = 0xCBF29CE484222325
    for b in ("lupabench/holdout/v1/" + key).encode():
        h = ((h ^ b) * 0x100000001B3) & 0xFFFFFFFFFFFFFFFF
    return h % 10 == 0


def read_dev(path):
    raw = path.read_bytes()
    ledger = json.loads(raw)
    if ledger["format"] != "lupabench.ledger/1" or ledger["run"]["split"] != "dev":
        raise ValueError("only development ledgers can be analysed")
    ids = set()
    for row in ledger["rows"]:
        key = row["id"]
        if not key or holdout(key) or key in ids or row["verdict"] not in VERDICTS:
            raise ValueError("holdout, duplicate, empty id or unrecognised verdict")
        ids.add(key)
    if not ids:
        raise ValueError("empty ledger")
    return ledger, hashlib.sha256(raw).hexdigest()


def cluster(row):
    verdict = row["verdict"]
    cause = row.get("cause", "").split(":")[0]
    if verdict == "match":
        return verdict
    if cause not in CHECKS:
        cause = "other"
    if cause == "boolean" and ":" in row["cause"]:
        op = row["cause"].split(":")[1]
        if op in ("cut", "intersect", "fuse", "fuse-new", "fuse-profiles"):
            cause += "/" + op
    return verdict + "/" + cause


def family(row):
    words = row["id"].split("-")
    if (
        words[0] in ("synthetic", "precision")
        and len(words) > 1
        and words[1] in FAMILIES + STRESS_FAMILIES + FEATURE_FAMILIES + VERSION_3_FAMILIES
    ):
        return words[1]
    return "other"


def trailing_sketch(root, key):
    if not re.fullmatch(r"[0-9]{4}/[0-9]{8}", key):
        return False
    path = root / (key + ".json")
    data = json.loads(path.read_bytes())
    sequence = data.get("sequence", [])
    if not sequence or sequence[-1].get("type") != "Sketch":
        return False
    last = sequence[-1].get("entity")
    return bool(last) and not any(
        profile.get("sketch") == last
        for feature in data["entities"].values()
        if feature.get("type") == "ExtrudeFeature"
        for profile in feature.get("profiles", [])
        if isinstance(profile, dict)
    )


def analyse(ledger, deepcad=None):
    counts = Counter()
    by_family = defaultdict(Counter)
    timing = []
    issues = defaultdict(list)
    for row in ledger["rows"]:
        key = cluster(row)
        counts[key] += 1
        by_family[family(row)][row["verdict"]] += 1
        duration = row.get("result", {}).get("ms")
        if duration is not None:
            timing.append(duration)
        if key != "match":
            issues[key].append(row["id"])
    # No paths, free text, CAD data, per-case labels or IDs enter the prompt.
    aggregate = {"clusters": dict(counts.most_common()), "families": dict(by_family)}
    report = dict(
        aggregate,
        cases=dict(issues),
        kernel_time_samples=len(timing),
        kernel_median_ms=statistics.median(timing) if timing else None,
    )
    if deepcad is not None:
        flagged = [
            r["id"]
            for r in ledger["rows"]
            if r["verdict"] == "mismatch" and trailing_sketch(deepcad, r["id"])
        ]
        report["mismatches_with_unused_final_sketch"] = flagged
        aggregate["mismatches_with_unused_final_sketch"] = len(flagged)
    if "other" not in by_family:
        families = next(
            (
                pool
                for pool in (STRESS_FAMILIES, FEATURE_FAMILIES, VERSION_3_FAMILIES)
                if set(by_family) <= set(pool)
            ),
            FAMILIES,
        )
        report["unseen_families"] = sorted(set(families) - set(by_family))
    return report, {
        "instruction": PROMPT,
        "evidence": aggregate,
        "allowed_families": FAMILIES,
    }


def advice(command, prompt):
    # The adapter is explicitly selected, trusted local software. It may only
    # contribute a suggestion. Its stdout is never passed to the shell.
    with tempfile.TemporaryDirectory() as work:
        result = subprocess.run(
            command,
            input=encode(prompt),
            capture_output=True,
            cwd=work,
            timeout=60,
            check=True,
        )
    if len(result.stdout) > 65536:
        raise ValueError("oversized response")
    response = json.loads(result.stdout)
    if not isinstance(response, dict) or set(response) - {
        "model",
        "version",
        "hypothesis",
        "verify",
        "proposal",
    }:
        raise ValueError("unexpected response fields")
    for name in ("model", "version", "hypothesis", "verify"):
        value = response.get(name)
        if not isinstance(value, str) or not 0 < len(value.strip()) <= 2000:
            raise ValueError("invalid advisor field")
    if "proposal" in response:
        proposal = response["proposal"]
        if (
            not isinstance(proposal, dict)
            or set(proposal) != {"family", "scale"}
            or proposal["family"] not in FAMILIES
            or type(proposal["scale"]) not in (int, float)
            or not 0.1 <= proposal["scale"] <= 10
        ):
            raise ValueError("invalid proposal")
    return response


def dashboard(report):
    total = sum(report["clusters"].values())
    body = [
        "<!doctype html><meta charset=utf-8><meta name=viewport content='width=device-width, initial-scale=1'>",
        "<title>Development diagnostics</title><style>body{font:16px system-ui;max-width:54rem;margin:3em auto;padding:0 1em;color:#16303a}meter{width:100%;accent-color:#157e72}section{margin:1.5em 0}small{color:#43616a}</style>",
        "<h1>Development diagnostics</h1>",
        f"<small>{total} cases · advisory only</small>",
    ]
    for group, n in report["clusters"].items():
        body.append(
            f'<section>{escape(group)} · {n}<meter value="{n}" max="{total}"></meter></section>'
        )
    if "unseen_families" in report:
        body.append(
            "<p>Unrepresented families — "
            + (", ".join(report["unseen_families"]) or "none")
            + "</p>"
        )
    return "\n".join(body)


def propose(report, response, out, seed):
    # Development only. Sweeps use a fresh seed and never change the input corpus.
    ranked = sorted(
        (
            sum(
                n
                for k, n in v.items()
                if k not in ("match", "match-loose", "reference-invalid")
            ),
            f,
        )
        for f, v in report["families"].items()
        if f in FAMILIES
    )
    target = response.get("proposal", {})
    name = target.get("family") or (
        ranked[-1][1] if ranked and ranked[-1][0] else "flange"
    )
    factor = target.get("scale", 1)

    def variants():
        count = 0
        for i in range(128):
            key = f"synthetic-{name}-{seed}-{i:08d}"
            if holdout(key):
                continue
            scale = factor * (0.25, 0.5, 1, 2, 4)[count % 5]
            yield from generated("synthetic", 1, seed, name, i, scale)
            count += 1
            if count == 25:
                return

    write_suite(out, "synthetic", "development exploration/1", "Apache-2.0", variants())


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--ledger", type=Path, required=True)
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--deepcad", type=Path)
    p.add_argument("--explore-seed", type=int)
    p.add_argument(
        "--advisor",
        nargs=argparse.REMAINDER,
        help="trusted absolute adapter command, last argument",
    )
    args = p.parse_args()
    ledger, stamp = read_dev(args.ledger)
    report, prompt = analyse(ledger, args.deepcad)
    out = args.output
    out.mkdir(parents=True, exist_ok=False)
    report.update(format="lupabench.analysis/1", ledger_sha256=stamp)
    (out / "analysis.json").write_bytes(encode(report))
    (out / "index.html").write_text(dashboard(report), encoding="utf8")
    response = {}
    if args.advisor is not None:
        if not args.advisor or not Path(args.advisor[0]).is_absolute():
            p.error("provide an absolute advisor executable path")
        start = time.monotonic()
        audit = {"input": prompt, "ledger_sha256": stamp}
        try:
            response = advice(args.advisor, prompt)
            audit["response"] = response
            if (
                response["verify"].strip().casefold()
                == response["hypothesis"].strip().casefold()
            ):
                # A repeated claim supplies no independent verification step.
                # Keep the audit, but never use this response to propose designs.
                audit["error"] = "repeated hypothesis instead of verification"
                raise SystemExit("advisor supplied no verification step")
        except (OSError, subprocess.SubprocessError, ValueError, TypeError) as exc:
            audit["error"] = type(exc).__name__
            raise SystemExit("advisory response unavailable or invalid") from None
        finally:
            audit["analysis_seconds"] = time.monotonic() - start
            (out / "advisory.json").write_bytes(encode(audit))
    if args.explore_seed is not None:
        propose(report, response, out / "proposed", args.explore_seed)


if __name__ == "__main__":
    main()
