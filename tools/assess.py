"""Compare one aggregate-only local model with a fixed rule on development labels."""

import argparse
from collections import Counter
from importlib.metadata import version
import json
from pathlib import Path
import re
import time

from adjudicate import evaluate
from campaign import sha
from intelligence import holdout
from suites import encode

PROMPT = """A CAD replay matched the outer box but missed the final STEP model on a dimensional property.
A second engine will reconstruct the same converted history. Predict whether it repeats the
same discrepancy, agrees with STEP, or whether to abstain. An unused final sketch
can suggest a missing operation but may be intentional. This is a hypothesis about
repeatability only. Respond with one choice for this aggregate group."""
CHOICES = ("repeated", "agreed-with-step", "abstain")


def groups(rows):
    buckets = Counter()
    if not rows:
        raise ValueError("no observations")
    for key, row in rows.items():
        if (
            not re.fullmatch("[0-9]{4}/[0-9]{8}", key)
            or holdout(key)
            or row["property"] not in ("volume", "area")
            or type(row["trailing_sketch"]) is not bool
            or row["label"] not in ("repeated", "agreed-with-step", "inconclusive")
        ):
            raise ValueError("invalid development evidence")
        buckets[(row["property"], row["trailing_sketch"])] += 1
    return buckets


def compare(rows, choose):
    calls = []
    votes = {}
    for (prop, unused), count in sorted(groups(rows).items()):
        evidence = dict(failed_check=prop, unused_last_sketch=unused, cases=count)
        vote = choose(evidence)
        if vote not in CHOICES:
            raise ValueError("unexpected prediction")
        calls.append(dict(input=evidence, choice=vote))
        votes[prop, unused] = vote
    predictions = {
        k: votes[r["property"], r["trailing_sketch"]] for k, r in rows.items()
    }
    rule = {
        k: "repeated" if r["trailing_sketch"] else "abstain" for k, r in rows.items()
    }
    return dict(
        calls=calls, rule=evaluate(rows, rule), model=evaluate(rows, predictions)
    )


def assess(args):
    doc = json.loads(args.labels.read_bytes())
    if doc["format"] != "lupabench.adjudication/1":
        raise ValueError("expected verified development labels")
    groups(doc["rows"])
    from llama_cpp import Llama

    started = time.monotonic()
    engine = Llama(
        model_path=str(args.model),
        seed=1,
        n_ctx=2048,
        n_threads=4,
        n_threads_batch=4,
        verbose=False,
    )

    def choose(evidence):
        response = engine.create_chat_completion(
            messages=[
                {"role": "user", "content": PROMPT + "\n" + json.dumps(evidence)}
            ],
            temperature=0,
            max_tokens=40,
            response_format={
                "type": "json_object",
                "schema": {
                    "type": "object",
                    "required": ["prediction"],
                    "properties": {"prediction": {"enum": list(CHOICES)}},
                    "additionalProperties": False,
                },
            },
        )
        return json.loads(response["choices"][0]["message"]["content"])["prediction"]

    report = compare(doc["rows"], choose)
    report.update(
        format="lupabench.assessment/1",
        labels_sha256=sha(args.labels),
        prompt=PROMPT,
        model_sha256=sha(args.model),
        library=version("llama-cpp-python"),
        seconds=time.monotonic() - started,
    )
    with args.output.open("xb") as output:
        output.write(encode(report))
    print(report["rule"], report["model"])


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ("model", "labels", "output"):
        p.add_argument("--" + flag, type=Path, required=True)
    assess(p.parse_args())
