"""The quick check: which cases it takes, and what it holds them to."""

from collections import Counter
import hashlib
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import quick
from intelligence import holdout

CLI = Path(sys.argv[1]).resolve()
TOY = Path(sys.argv[2]).resolve()
sys.argv = sys.argv[:1]

POOLS = dict(
    precision=("suites.py", "precision", "--count", "2000"),
    boundary=("precision.py",),
    features=("features.py",),
    refusals=("refusals.py",),
    live=("live.py",),
    richer=("richer.py",),
)


class Quick(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent)
        cls.addClassCleanup(temp.cleanup)
        cls.root = Path(temp.name)
        running = []
        for name, (tool, *words) in POOLS.items():
            command = [sys.executable, "-B", ROOT / "tools" / tool, *words, "--output", cls.root / name]
            running.append(subprocess.Popen(command, stdout=subprocess.DEVNULL))
        if any(child.wait() for child in running):
            raise AssertionError("a pool could not be made")
        for name in POOLS:
            quick.select(cls.root / name, cls.root / "quick" / name)

    def parameters(self, folder):
        out = {}
        for path in (folder / "cases").iterdir():
            doc = json.loads(path.read_bytes())
            out[path.stem] = doc["parameters"] | {k: doc[k] for k in ("request",) if k in doc}
        return out

    def test_the_part_is_the_published_one(self):
        pins = dict(
            reversed(line.split("  ")) for line in (ROOT / "baselines/quick-v1.sha256").read_text().splitlines()
        )
        found = {
            f"quick/{name}/manifest.json": hashlib.sha256(
                (self.root / "quick" / name / "manifest.json").read_bytes()
            ).hexdigest()
            for name in POOLS
        }
        self.assertEqual(found, pins)

    def test_the_part_has_everything_that_the_pool_has(self):
        for name in POOLS:
            with self.subTest(pool=name):
                whole = {k: v for k, v in self.parameters(self.root / name).items() if not holdout(k)}
                part = self.parameters(self.root / "quick" / name)
                self.assertLess(len(part), 0.4 * len(whole))
                self.assertLess(part.keys(), whole.keys())
                found = quick.traits(whole)
                every = Counter(t for traits in found.values() for t in traits)
                some = Counter(t for key in part for t in found[key])
                for trait, count in every.items():
                    self.assertGreaterEqual(some[trait], min(count, quick.TIMES), trait)
                # The same files, so the same requests and the same answers.
                for key in part:
                    file = Path("cases") / f"{key}.json"
                    self.assertEqual(
                        (self.root / "quick" / name / file).read_bytes(), (self.root / name / file).read_bytes()
                    )

    def test_a_size_counts_by_its_power_of_ten(self):
        cases = {f"c{i}": dict(family="slot", gap=0.001 * 1.2**i, side=i % 2) for i in range(60)}
        kinds = {trait for traits in quick.traits(cases).values() for trait in traits}
        self.assertEqual({t[2] for t in kinds if t[1] == "gap"}, {-3, -2, -1, 0, 1})
        self.assertEqual({t[2] for t in kinds if t[1] == "side"}, {0, 1})
        # In whatever order the cases come, the choice is the same.
        kept = quick.choose(cases, 2)
        self.assertEqual(kept, quick.choose(dict(reversed(cases.items())), 2))
        self.assertLess(len(kept), 15)

    def test_a_changed_case_is_noticed(self):
        copy = self.root / "changed"
        (copy / "cases").mkdir(parents=True)
        entries = json.loads((self.root / "precision/manifest.json").read_bytes())
        entries["entries"] = [e for e in entries["entries"] if not holdout(e[0])][:1]
        (copy / "manifest.json").write_text(json.dumps(entries))
        (copy / "cases" / f"{entries['entries'][0][0]}.json").write_text("{}")
        with self.assertRaisesRegex(ValueError, "case changed"):
            quick.select(copy, self.root / "never")

    def test_a_baseline_is_cut_down_only_for_the_same_experiment(self):
        whole, part = self.root / "boundary", self.root / "quick/boundary"
        ledgers = {}
        for name, suite in (("whole", whole), ("part", part)):
            command = [CLI, "run", "--suite", suite, "--adapter", TOY, "--output", self.root / name]
            subprocess.run([*command, "--jobs", "4"], check=True, capture_output=True)
            ledgers[name] = self.root / name / "ledger.json"
        held = self.root / "held.json"
        subprocess.run([CLI, "baseline", "--ledger", ledgers["whole"], "--output", held], check=True)
        found = quick.expect(held, whole, part, ledgers["part"])
        # The part gives the results of the whole pool, all but the times.
        rows = [
            {r["id"]: {k: v for k, v in r.items() if k != "ms"} for r in json.loads(path.read_bytes())["rows"]}
            for path in ledgers.values()
        ]
        self.assertEqual(rows[1], {key: rows[0][key] for key in rows[1]})
        self.assertEqual(found["cases"], {key: row["verdict"] for key, row in rows[1].items()})
        wrong = {k: r["grade"] for k, r in rows[1].items() if r.get("grade", "right") != "right"}
        self.assertEqual(found["grades"], wrong)

        def expect(baseline=None, whole=whole, part=part, ledger=ledgers["part"]):
            path = held
            if baseline:
                path = self.root / "other.json"
                path.write_text(json.dumps(baseline))
            return quick.expect(path, whole, part, ledger)

        doc = json.loads(held.read_bytes())
        spec = doc["run"]["experiment"]
        key = min(found["cases"])
        for said, change in (
            ("the baseline is not of", dict(whole=self.root / "features")),
            ("the ledger is not of", dict(ledger=ledgers["whole"])),
            ("other settings", dict(baseline=doc | dict(run=doc["run"] | dict(experiment=spec | dict(judge="0"))))),
            ("other settings", dict(baseline=doc | dict(run=doc["run"] | dict(seed=2)))),
        ):
            with self.assertRaisesRegex(ValueError, said):
                expect(**change)
        with self.assertRaises(KeyError):
            expect(doc | dict(cases={k: v for k, v in doc["cases"].items() if k != key}))
        # The gate would refuse a case with two verdicts, so its second one may not win here.
        twice = held.read_text().replace(f'"{key}":', f'"{key}": "match", "{key}":', 1)
        (self.root / "twice.json").write_text(twice)
        with self.assertRaisesRegex(ValueError, "twice"):
            quick.expect(self.root / "twice.json", whole, part, ledgers["part"])
        # A baseline from before there were grades stays without them.
        self.assertNotIn("grades", expect({k: v for k, v in doc.items() if k != "grades"}))
        # The gate refuses to compare two kernels.
        other = expect(doc | dict(run=doc["run"] | dict(kernel="another 1.0")))
        path = self.root / "expected.json"
        path.write_text(json.dumps(other))
        command = [CLI, "gate", "--ledger", ledgers["part"], "--baseline", path]
        done = subprocess.run(command, capture_output=True, text=True)
        self.assertIn("results of two kernels", done.stderr)


if __name__ == "__main__":
    unittest.main()
