"""End-to-end tests against original designs. No network or model required."""

import json
import math
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import intelligence as intel
import local_advisor
import suites
from minimize import failure_key, minimize
from mistakes import built, measured

CLI = Path(sys.argv[1]).resolve()
TOY = Path(sys.argv[2]).resolve()
OCCT = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else None
sys.argv = sys.argv[:1]


def invoke(*args, ok=True):
    r = subprocess.run(args, text=True, capture_output=True)
    if ok != (r.returncode == 0):
        raise AssertionError((str(args)[:220], r.stderr[-500:], r.stdout[-250:]))
    return r


def load(p):
    return json.loads(p.read_bytes())


class Case(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=CLI.parent)
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)

    def run_suite(self, name, *extra, suite=None, adapter=TOY, ok=True):
        out = self.work / name
        invoke(
            CLI,
            "run",
            "--suite",
            suite or self.suite,
            "--adapter",
            adapter,
            "--output",
            out,
            *extra,
            ok=ok,
        )
        return out / "ledger.json"


class Campaign(Case):
    def setUp(self):
        super().setUp()
        self.suite = self.work / "precision"
        self.advice = [sys.executable, "-B", ROOT / "tools/intelligence.py"]
        suites.write_suite(
            self.suite,
            "precision",
            "test",
            "Apache-2.0",
            suites.generated("precision", 32, 7, "block"),
        )

    def test_shards_and_gate(self):
        a = self.run_suite("a", "--shard", "0/2")
        b = self.run_suite("b", "--shard", "1/2")
        whole = self.run_suite("whole")
        self.assertTrue(all(r["verdict"] == "match" for r in load(whole)["rows"]))
        self.assertEqual(
            [r["id"] for r in load(whole)["rows"]],
            [
                key
                for key, _ in load(self.suite / "manifest.json")["entries"]
                if not intel.holdout(key)
            ],
        )
        for items in ([a], [a, a]):
            invoke(
                CLI,
                "merge",
                "--suite",
                self.suite,
                "--output",
                self.work / "bad",
                *items,
                ok=False,
            )
        invoke(
            CLI, "merge", "--suite", self.suite, "--output", self.work / "merged", b, a
        )
        merged = self.work / "merged" / "ledger.json"
        baseline = self.work / "baseline.json"
        invoke(CLI, "baseline", "--ledger", whole, "--output", baseline)
        invoke(CLI, "gate", "--ledger", merged, "--baseline", baseline)
        altered = self.run_suite("changed", "--deflection", "0.002")
        invoke(CLI, "gate", "--ledger", altered, "--baseline", baseline, ok=False)
        for field, value in [
            ("reader", "unknown"),
            ("suite", "external/import"),
            ("manifest", "other"),
        ]:
            doc = load(merged)
            doc["run"]["experiment"][field] = value
            altered.write_bytes(suites.encode(doc))
            invoke(CLI, "gate", "--ledger", altered, "--baseline", baseline, ok=False)

    def test_input_integrity(self):
        manifest = self.suite / "manifest.json"
        data = load(manifest)
        name = next(k for k, _ in data["entries"] if not intel.holdout(k))
        path = self.suite / "cases" / (name + ".json")
        path.write_bytes(b"{}")
        self.run_suite("bad", ok=False)
        path.unlink()
        self.run_suite("missing", ok=False)
        data["entries"].append(data["entries"][0])
        manifest.write_bytes(suites.encode(data))
        invoke(CLI, "list", "--suite", self.suite, ok=False)

    def test_legacy_v1_empty_version(self):
        corpus = self.work / "histories"
        corpus.mkdir()
        doc = json.loads(next(suites.generated("precision", 1, 7, "block"))[1])
        doc["reference_box"] = doc["expected"]["bbox"]
        (corpus / "block.json").write_bytes(suites.encode(doc))
        stub = self.work / "legacy.py"
        stub.write_text("""import json,subprocess,sys
q=sys.stdin.buffer.read()
if json.loads(q)['op']=='hello':
    print(json.dumps(dict(protocol='lupabench/1',status='hello',kernel='Example',version='')))
else:
    sys.stdout.buffer.write(subprocess.check_output([sys.argv[1]],input=q))
""")
        cmd = f"{sys.executable} {stub} {TOY}"
        self.assertEqual(invoke(CLI, "hello", "--adapter", cmd).stdout, "Example \n")
        out = self.work / "control"
        invoke(
            CLI,
            "run",
            "--corpus",
            corpus,
            "--split",
            "all",
            "--adapter",
            cmd,
            "--output",
            out,
        )
        ledger = load(out / "ledger.json")
        self.assertEqual(ledger["run"]["kernel"], "Example ")
        self.assertEqual(ledger["rows"][0]["verdict"], "match")

    def test_legacy_abc_gate_pins_input_bytes(self):
        corpus = self.work / "histories"
        corpus.mkdir()
        abc = self.work / "abc"
        abc.mkdir()
        step = abc / "block.step"
        step.write_bytes(b"first")
        history = corpus / "block.json"
        history.write_bytes(next(suites.generated("precision", 1, 7, "block"))[1])
        # This fixture always returns a valid block, even when STEP bytes
        # change. Only input provenance can distinguish the two runs.
        reader = self.work / "reader.py"
        reader.write_text(
            f"""import json,subprocess,sys
q=json.load(sys.stdin)
if q['op']=='reference':
    q.pop('files')
    q.update(op='replay',history={load(history)["history"]!r})
sys.stdout.buffer.write(subprocess.check_output([sys.argv[1]],input=json.dumps(q).encode()))
"""
        )

        def run(name):
            out = self.work / name
            invoke(
                CLI,
                "run",
                "--corpus",
                corpus,
                "--split",
                "all",
                "--abc",
                abc,
                "--adapter",
                TOY,
                "--reference-adapter",
                f"{sys.executable} {reader} {TOY}",
                "--output",
                out,
            )
            return out / "ledger.json"

        first = run("one")
        self.assertEqual(len(load(first)["rows"]), 1)
        self.assertEqual(load(first)["rows"][0]["verdict"], "match")
        base = self.work / "baseline.json"
        invoke(CLI, "baseline", "--ledger", first, "--output", base)
        invoke(CLI, "gate", "--ledger", run("same"), "--baseline", base)
        step.write_bytes(b"other")
        invoke(CLI, "gate", "--ledger", run("step"), "--baseline", base, ok=False)
        step.write_bytes(b"first")
        history.write_bytes(history.read_bytes() + b" ")
        invoke(CLI, "gate", "--ledger", run("changed"), "--baseline", base, ok=False)

    @unittest.skipUnless(os.name == "posix", "Unix PATH permissions")
    def test_same_nonexecutable_path_shadow_cannot_mask_mixed_builds(self):
        shadow = self.work / "shadow"
        shadow.mkdir()
        (shadow / "adapter").write_text("not executable")
        adapter = self.work / "adapter"
        paths = os.pathsep.join([str(shadow), str(self.work), os.environ["PATH"]])
        shards = []
        with patch.dict(os.environ, PATH=paths):
            for i in range(2):
                adapter.write_text(f'#!/bin/sh\n# build {i}\nexec "{TOY}"\n')
                adapter.chmod(0o700)
                shards.append(
                    self.run_suite(f"part{i}", "--shard", f"{i}/2", adapter="adapter")
                )
        self.assertNotEqual(*(load(p)["run"]["build"] for p in shards))
        invoke(
            CLI,
            "merge",
            "--suite",
            self.suite,
            "--output",
            self.work / "mixed",
            *shards,
            ok=False,
        )

    def test_kernel_aliases_cannot_qualify_each_other(self):
        suite = self.work / "external"
        suites.write_suite(
            suite, "external", "test", "Apache-2.0", [("fixture-block", b"fixture")]
        )
        stub = self.work / "alias.py"
        stub.write_text("""import json,sys
q=json.load(sys.stdin)
print(json.dumps(dict(protocol='lupabench/1',status='hello',kernel=sys.argv[1].replace('_', ' '),version='1 preview')))
""")
        for name in ("OCCT", "Open_CASCADE", "occt-import"):
            r = invoke(
                CLI,
                "run",
                "--suite",
                suite,
                "--adapter",
                f"{sys.executable} {stub} {name}",
                "--reference-adapter",
                f"{sys.executable} {stub} OCCT_reference",
                "--output",
                self.work / "bad",
                ok=False,
            )
            self.assertIn("different kernel", r.stderr)

    def test_reduction_distinguishes_witnesses(self):
        def key(index):
            return failure_key(
                dict(verdict="mismatch", cause=f"material witness: {index}")
            )

        self.assertNotEqual(key(1), key(0))
        self.assertNotEqual(key(2), key(1))
        self.assertEqual(key(2), key(2))

    def test_witness_and_independent_dimensions(self):
        def altered():
            for k, b in suites.generated("precision", 20, 14, "block"):
                doc = json.loads(b)
                doc["expected"]["witnesses"].append(
                    [doc["expected"]["witnesses"][0][0], False]
                )
                yield k, suites.encode(doc)

        suite = self.work / "wrong"
        suites.write_suite(suite, "precision", "test", "Apache-2.0", altered())
        ledger = self.run_suite("failed", suite=suite)
        for r in load(ledger)["rows"]:
            self.assertEqual(r["verdict"], "mismatch")
            self.assertEqual(r["cause"], "material witness: 1")
        suite = self.work / "volume"

        def wrong_volume():
            for k, b in suites.generated("precision", 10, 33, "block"):
                doc = json.loads(b)
                doc["expected"]["volume"] *= 2
                yield k, suites.encode(doc)

        suites.write_suite(suite, "precision", "test", "Apache-2.0", wrong_volume())
        self.assertTrue(
            all(
                r["cause"].startswith("volume:")
                for r in load(self.run_suite("volumes", suite=suite))["rows"]
            )
        )

    def test_local_advisor_constrains_generation(self):
        schema = local_advisor.response_schema(["plate", "flange"])
        self.assertEqual(set(schema["required"]), {"hypothesis", "verify"})
        self.assertFalse(schema["additionalProperties"])
        self.assertNotIn("family", schema["properties"])
        proposal = schema["properties"]["proposal"]
        self.assertEqual(set(proposal["required"]), {"family", "scale"})
        self.assertEqual(proposal["properties"]["family"]["enum"], ["plate", "flange"])
        self.assertTrue(
            all(0.1 <= x <= 10 for x in proposal["properties"]["scale"]["enum"])
        )

    def test_advisor_is_optional_and_redacted(self):
        ledger = self.run_suite("run")
        original = ledger.read_bytes()
        out = self.work / "analysis"
        stub = self.work / "advisor.py"
        stub.write_text("""import json,sys
p=json.load(sys.stdin)
assert 'precision-' not in str(p) and 'features' not in str(p)
print(json.dumps(dict(model='fixture',version='1',hypothesis='check variation',verify='test',proposal=dict(family='tube',scale=1))))
""")
        invoke(
            *self.advice,
            "--ledger",
            ledger,
            "--output",
            out,
            "--explore-seed",
            "25",
            "--advisor",
            sys.executable,
            stub,
        )
        self.assertEqual(load(out / "advisory.json")["response"]["model"], "fixture")
        rows = load(out / "proposed" / "manifest.json")["entries"]
        self.assertEqual(len(rows), 25)
        self.assertTrue(all(not intel.holdout(k) and "-tube-" in k for k, _ in rows))
        repeat = self.work / "repeat"
        stub.write_text(
            stub.read_text().replace("verify='test'", "verify='CHECK VARIATION '")
        )
        invoke(
            *self.advice,
            "--ledger",
            ledger,
            "--output",
            repeat,
            "--explore-seed",
            "25",
            "--advisor",
            sys.executable,
            stub,
            ok=False,
        )
        self.assertIn("repeated hypothesis", load(repeat / "advisory.json")["error"])
        self.assertFalse((repeat / "proposed").exists())
        stub.write_text('print(\'{"verdict":"match"}\')')
        invoke(
            *self.advice,
            "--ledger",
            ledger,
            "--output",
            self.work / "reject",
            "--advisor",
            sys.executable,
            stub,
            ok=False,
        )
        self.assertEqual(ledger.read_bytes(), original)
        self.assertTrue((self.work / "reject" / "analysis.json").exists())
        forged = load(ledger)
        forged["rows"][0]["id"] = next(
            k
            for k, _ in load(self.suite / "manifest.json")["entries"]
            if intel.holdout(k)
        )
        bad = self.work / "bad.json"
        bad.write_bytes(suites.encode(forged))
        invoke(
            *self.advice, "--ledger", bad, "--output", self.work / "private", ok=False
        )
        self.assertFalse((self.work / "private").exists())
        forged["run"]["split"] = "all"
        bad.write_bytes(suites.encode(forged))
        invoke(
            *self.advice, "--ledger", bad, "--output", self.work / "private", ok=False
        )

    def test_import_and_reduction(self):
        stub = self.work / "refuse.py"
        stub.write_text("""import json,sys
q=json.load(sys.stdin)
if q['op']=='hello':
    r=dict(status='hello',kernel='fake',version='1')
else:
    r=dict(status='refused', stage='import' if q['op']=='reference' else 'boolean:cut',reason='test')
print(json.dumps(dict(protocol='lupabench/1',**r)))
""")
        cmd = f"{sys.executable} {stub}"
        suite = self.work / "holes"
        suites.write_suite(
            suite,
            "precision",
            "test",
            "Apache-2.0",
            suites.generated("precision", 5, 23, "plate"),
        )
        failed = self.run_suite("refused", adapter=cmd, suite=suite)
        args = type(
            "Options",
            (),
            dict(
                cli=CLI,
                adapter=cmd,
                reference_adapter=None,
                suite=suite,
                ledger=failed,
                id=load(failed)["rows"][0]["id"],
                output=self.work / "reduced",
            ),
        )
        minimize(args)
        self.assertEqual(load(args.output / "reduction.json")["after"], 0)
        ext = self.work / "external"
        suites.write_suite(
            ext,
            "external",
            "test",
            "Apache-2.0",
            [(f"step-{i}", b"invalid") for i in range(6)],
        )
        self.run_suite(
            "self", "--reference-adapter", cmd, suite=ext, adapter=cmd, ok=False
        )
        self.run_suite("absent", suite=ext, ok=False)
        rows = load(
            self.run_suite("unreadable", "--reference-adapter", cmd, suite=ext)
        )["rows"]
        self.assertTrue(all(r["verdict"] == "reference-invalid" for r in rows))

    @unittest.skipUnless(OCCT, "optional standalone reader")
    def test_real_step_reference(self):
        with tempfile.TemporaryDirectory(dir=self.work) as tmp:
            subprocess.run(
                [OCCT.with_name("occt-test-part")],
                cwd=tmp,
                check=True,
                stdout=subprocess.DEVNULL,
            )
            raw = (Path(tmp) / "drilled.step").read_bytes()
            probe = {
                "op": "reference",
                "protocol": "lupabench/1",
                "id": "check",
                "options": {"mesh": True, "deflection": 0.01},
                "files": [str(Path(tmp) / "drilled.step")],
            }
            body = json.loads(
                subprocess.check_output([OCCT], input=suites.encode(probe))
            )["body"]
            self.assertAlmostEqual(body["volume"], 6000 - 120 * math.pi, places=6)
            self.assertAlmostEqual(body["area"], 2200 + 112 * math.pi, places=6)
            self.assertEqual(body["face_kinds"], {"plane": 6, "cylinder": 1})
            # Without a mesh the numbers are the same.
            probe["options"]["mesh"] = False
            size = json.loads(
                subprocess.check_output([OCCT], input=suites.encode(probe))
            )["body"]
            self.assertIsNotNone(body.pop("mesh", None))
            self.assertEqual(size, body)
            suite = self.work / "step"
            suites.write_suite(
                suite, "external", "fixture", "Apache-2.0", [("fixture-block", raw)]
            )
            rows = load(
                self.run_suite("import", "--reference-adapter", OCCT, suite=suite)
            )["rows"]
            self.assertEqual(rows[0]["verdict"], "unsupported-feature")
            self.assertEqual(rows[0]["cause"], "kernel: reference")

    @unittest.skipUnless(OCCT, "optional standalone reader")
    def test_plain_reader_does_not_support_version_two(self):
        query = {
            "op": "replay",
            "protocol": "lupabench/1",
            "id": "check",
            "options": {"mesh": True, "deflection": 0.01},
        }
        for version, kinds, feature in (
            (2, ["extrude"], "history format"),
            (1, ["loft"], "loft"),
            # Its first feature alone would be refused, as it has no profile.
            (1, ["extrude", "loft"], "loft"),
        ):
            history = {"format": f"lupabench.history/{version}", "id": "check"}
            history["features"] = [{"type": kind, "name": "a"} for kind in kinds]
            reply = json.loads(
                subprocess.check_output(
                    [OCCT], input=suites.encode(dict(query, history=history))
                )
            )
            self.assertEqual(
                (reply["status"], reply["feature"]), ("unsupported", feature)
            )

    def test_without_a_reader_a_design_is_judged_by_its_formulas(self):
        # The toy kernel makes these.
        found = [x for x in suites.generated("precision", 40, 1, "block") if not intel.holdout(x[0])][:6]
        # Only one of its test points says that this one is wrong.
        case = json.loads(found[0][1])
        box = case["expected"]["bbox"]
        middle = [(a + b) / 2 for a, b in zip(box["min"], box["max"])]
        case["expected"]["witnesses"].append([middle, False])
        found[0] = (found[0][0], suites.encode(case))
        suite = self.work / "by-formula"
        suites.write_suite(suite, "synthetic", "test", "Apache-2.0", found)
        ledger = self.run_suite("without-a-reader", suite=suite)
        data = load(ledger)
        self.assertEqual((data["run"]["reference"], data["run"]["experiment"]["reader"]), ("analytic", "analytic"))
        self.assertIsNone(data["run"]["experiment"]["reader_digest"])
        self.assertEqual([r["grade"] for r in data["rows"]], ["wrong"] + ["right"] * 5)
        self.assertEqual(data["rows"][0]["cause"].split(":")[0], "material witness")
        command = [CLI, "case", "--suite", suite, "--id", found[0][0], "--adapter", TOY]
        row = json.loads(subprocess.check_output([*map(str, command)]))
        self.assertEqual((row["grade"], row["reference"]), ("wrong", "analytic"))

    @unittest.skipUnless(OCCT, "optional standalone reader")
    def test_reference_replay(self):
        root = self.work / "synthetic"
        suites.write_suite(
            root,
            "synthetic",
            "test",
            "Apache-2.0",
            suites.generated("synthetic", 24, 17),
        )
        rows = load(self.run_suite("two", "--reference-adapter", OCCT, suite=root))[
            "rows"
        ]
        self.assertTrue(any(r["verdict"] == "match" for r in rows))
        self.assertTrue(
            all(r["verdict"] in ("match", "unsupported-feature") for r in rows),
            [
                (r["id"], r.get("reason"))
                for r in rows
                if r["verdict"] == "reference-invalid"
            ],
        )

    @unittest.skipUnless(OCCT, "optional standalone reader")
    def test_points_catch_work_that_a_reference_part_misses(self):
        records, instead, expected = [], {}, {}
        for pair in load(ROOT / "fixtures/pairs.json")["pairs"]:
            parts = {"after": pair["after"], "before": pair["before"], **pair["wrong"]}
            for name, blocks in parts.items():
                keys = (f"{pair['name']}-{name}-{i}" for i in range(99))
                key = next(k for k in keys if not intel.holdout(k))
                design = dict(measured(pair["after"]), witnesses=pair["points"])
                design["clearance"] = pair["clearance"]
                history = dict(format="lupabench.history/1", id=key)
                history["features"] = built(pair["after"])
                doc = dict(format="lupabench.case/1", history=history, expected=design)
                records.append((key, suites.encode(doc)))
                instead[key] = built(blocks)
                expected[key] = "right" if name == "after" else "wrong"
        suite = self.work / "pairs"
        suites.write_suite(suite, "synthetic", "test", "Apache-2.0", records)
        (self.work / "instead.json").write_bytes(suites.encode(instead))
        # A stand-in for a kernel that builds another part than it was asked to.
        stub = self.work / "stand-in.py"
        stub.write_text("""import json,subprocess,sys
q=json.load(sys.stdin)
if q['op']=='hello':
    print(json.dumps(dict(protocol='lupabench/1',status='hello',kernel='Stand-in',version='1')))
else:
    q['history']['features']=json.load(open(sys.argv[2]))[q['id']]
    sys.stdout.buffer.write(subprocess.check_output([sys.argv[1]],input=json.dumps(q).encode()))
""")
        ledger = self.run_suite(
            "pairs-run",
            "--reference-adapter",
            OCCT,
            suite=suite,
            adapter=f"{sys.executable} {stub} {OCCT} {self.work / 'instead.json'}",
        )
        rows = load(ledger)["rows"]
        self.assertEqual({r["id"]: r.get("grade") for r in rows}, expected, rows)
        # The verdicts are as before, and some of them miss the mistake.
        matched = [
            r["id"]
            for r in rows
            if r["grade"] == "wrong" and r["verdict"] in ("match", "match-loose")
        ]
        self.assertTrue(any(k.startswith("move-a-hole-before") for k in matched))
        report = (ledger.parent / "summary.md").read_text()
        self.assertIn(f"**{len(matched)} parts match by verdict", report)


# Reads every file as the same cylinder and notes what it is asked for. Its words are its
# name, what is odd about it, the size of the cylinder and the file for the notes.
CYLINDER = """import json, math, sys, time
name, wrong, size, log = sys.argv[1], sys.argv[2], float(sys.argv[3]), sys.argv[4]
q = json.load(sys.stdin)
def answer(**reply):
    print(json.dumps(dict(reply, protocol='lupabench/1', id=q.get('id'))))
    sys.exit()
if q['op'] == 'hello':
    answer(status='hello', kernel=name, version='1')
d, mesh = q['options']['deflection'], q['options']['mesh']
asked = [json.loads(line) for line in open(log)]
with open(log, 'a') as f:
    f.write(json.dumps([name, mesh, d]) + '\\n')
turn = sum(a[0] == name for a in asked)
if wrong == 'slow' and d < 0.02:
    time.sleep(2.5)
if wrong == 'refuses' and turn > 0:
    answer(status='refused', stage='mesh', reason='too fine')
r, h = 10 * size, 5 * size
part = r * 1.01 if wrong == 'another' and turn > 0 else r
body = dict(volume=math.pi * part**2 * h, area=2 * math.pi * part * (part + h), valid=True)
body.update(faces=3, edges=3, vertices=2, face_kinds=dict(plane=2, cylinder=1))
body['bbox'] = dict(min=[-part, -part, 0], max=[part, part, h])
if wrong == 'volume':
    body['volume'] *= 1.003
if mesh:
    # An even number of quarters, so that the mesh is as large as the box.
    n = 4 * math.ceil(math.pi / 4 / math.acos(1 - d / r))
    if wrong == 'coarse':
        n = min(n, 60)
    if wrong == 'fine':
        n *= 3
    ring = [(part * math.cos(i * math.tau / n), part * math.sin(i * math.tau / n)) for i in range(n)]
    points = [(x, y, z) for z in (0, h) for x, y in ring] + [(0, 0, 0), (0, 0, h)]
    corners = []
    for i in range(n):
        j = (i + 1) % n
        corners += [i, j, n + j, i, n + j, n + i, 2 * n, j, i, 2 * n + 1, n + i, n + j]
    if wrong == 'open' and turn > 0:
        corners = corners[3:]
    body['mesh'] = dict(positions=[x for p in points for x in p], indices=corners)
answer(status='ok', body=body)
"""


class Numbers(Case):
    """What a kernel says about its own part, and how fine an import is meshed."""

    def setUp(self):
        super().setUp()
        self.stub = self.work / "cylinder.py"
        self.stub.write_text(CYLINDER)
        self.suite = self.work / "external"
        suites.write_suite(
            self.suite, "external", "test", "Apache-2.0", [("fixture-round", b"round")]
        )

    def read(self, *extra, kernel="right", reader="right", size=1.0):
        """The row of one import, and the requests to the reader and to the kernel."""
        log = self.work / "log"
        log.write_text("")
        name = f"{kernel}-{reader}-{size}"

        def stub(who, wrong):
            return f"{sys.executable} {self.stub} {who} {wrong} {size} {log}"

        ledger = self.run_suite(
            name, "--reference-adapter", stub("Reader", reader), *extra, adapter=stub("Kernel", kernel)
        )
        self.experiment = load(ledger)["run"]["experiment"]
        self.report = (ledger.parent / "summary.md").read_text()
        asked = [json.loads(line) for line in log.read_text().splitlines()]
        return load(ledger)["rows"][0], *(
            [a[1:] for a in asked if a[0] == who] for who in ("Reader", "Kernel")
        )

    def test_the_mesh_of_an_import_follows_its_size(self):
        first = {}
        for size in (1.0, 100.0):
            row, reader, kernel = self.read(size=size)
            self.assertEqual((row["verdict"], row["grade"]), ("match", "right"))
            self.assertNotIn("fault", row)
            # First the size, then the mesh to compare, then the finer ones.
            first[size] = d = row["comparison"]["deflection"]
            self.assertEqual(reader, [[False, 1.0], [True, d], [True, d / 4], [True, d / 16]])
            self.assertEqual(kernel, reader[1:])
            own = row["comparison"]["own"]
            for name, truth in (
                ("volume", 500 * math.pi * size**3),
                ("area", 300 * math.pi * size**2),
            ):
                self.assertLess(abs(own[name]["value"] - truth), own[name]["accuracy"])
                self.assertLess(own[name]["accuracy"], 5e-4 * truth)
            self.assertNotIn("contradicts", own)
        # A thousandth of the diagonal, and not of a millimetre.
        self.assertAlmostEqual(first[1.0], 0.0287228, places=6)
        self.assertAlmostEqual(first[100.0], 100 * first[1.0], places=6)
        # Its results do not compare with those of the rule before.
        self.assertEqual(self.experiment["judge"], "lupabench.judge/2")

    def test_a_wrong_number_is_the_kernels_and_not_the_shapes(self):
        row, _, _ = self.read(kernel="volume")
        self.assertEqual(
            (row["verdict"], row["grade"], row["fault"]), ("mismatch", "wrong", "number")
        )
        self.assertEqual(row["comparison"]["own"]["contradicts"], ["volume"])
        self.assertIn("fixture-round", self.report)

    def test_a_reader_has_to_agree_with_its_own_meshes(self):
        row, _, kernel = self.read(reader="volume")
        self.assertEqual(row["verdict"], "reference-invalid")
        self.assertIn("reader's own meshes contradict its volume", json.dumps(row))
        self.assertEqual(kernel, [])

    def test_so_does_the_reader_of_an_abc_file(self):
        case = json.loads(next(data for _, data in suites.generated("precision", 1, 1, "block")))
        # The history has to have the box of the cylinder that the stub reads from any file.
        folder = self.work / "cases"
        folder.mkdir()
        line = lambda a, b: dict(type="line", start=a, end=b)
        corners = [[-10, -10], [10, -10], [10, 10], [-10, 10]]
        step = case["history"]["features"][0]
        step["from"], step["to"] = 0, 5
        step["profiles"] = [
            dict(
                frame=dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 1, 0], z=[0, 0, 1]),
                profile=dict(outer=dict(segments=[line(*x) for x in zip(corners, corners[1:] + corners[:1])]), holes=[]),
            )
        ]
        history = dict(case["history"], id="round", features=[step])
        box = dict(min=[-10, -10, 0], max=[10, 10, 5])
        doc = dict(format=case["format"], history=history, reference_box=box)
        (folder / "round.json").write_bytes(suites.encode(doc))
        (self.work / "steps/round").mkdir(parents=True)
        (self.work / "steps/round/part.step").write_text("any")
        for wrong, verdict in (("right", "mismatch"), ("volume", "reference-invalid")):
            reader = f"{sys.executable} {self.stub} Reader {wrong} 1.0 {self.work / wrong}"
            (self.work / wrong).write_text("")
            output = self.work / f"abc-{wrong}"
            command = [CLI, "run", "--corpus", folder, "--abc", self.work / "steps", "--adapter", TOY]
            command += ["--reference-adapter", reader, "--output", output]
            subprocess.run([*map(str, command)], check=True, capture_output=True)
            [row] = load(output / "ledger.json")["rows"]
            self.assertEqual(row["verdict"], verdict, row)
        self.assertEqual(row["cause"], "reference fails its checks")
        self.assertEqual(row["reason"], "reader's own meshes contradict its volume")

    def test_a_third_mesh_only_when_two_do_not_tell_enough(self):
        row, _, kernel = self.read(kernel="fine")
        self.assertEqual((row["verdict"], row["grade"]), ("match", "right"))
        first = row["comparison"]["deflection"]
        self.assertEqual([d for _, d in kernel], [first, first / 4])

    def test_a_mesher_with_a_limit_of_its_own_is_not_blamed(self):
        row, _, kernel = self.read(kernel="coarse")
        # The first mesh, and three finer ones that say too little.
        self.assertEqual((len(kernel), row["verdict"], row["grade"]), (4, "match", "right"))
        self.assertNotIn("contradicts", row["comparison"]["own"])
        self.assertIn("gets no finer", row["comparison"]["unmeasured"])
        self.assertIn("Measured without the finest mesh: 1", self.report)
        area = row["comparison"]["own"]["area"]
        self.assertGreater(area["accuracy"], 1e-3 * area["value"])

    def test_the_second_look_has_more_time_and_takes_none_of_the_case(self):
        # Each finer mesh takes longer than a case may.
        row, reader, kernel = self.read("--timeout-ms", "2000", kernel="slow", reader="slow")
        self.assertEqual((len(reader), len(kernel), row["grade"]), (4, 3, "right"))
        self.assertLess(row["ms"], 2000)
        self.assertNotIn("unmeasured", row["comparison"])
        self.assertLess(row["comparison"]["own"]["volume"]["accuracy"], 1)

    def test_a_part_that_cannot_be_measured_keeps_its_verdict(self):
        for wrong, why in (
            ("refuses", "no finer mesh"),
            ("another", "another part"),
            ("open", "the finer mesh is not closed"),
        ):
            row, _, _ = self.read(kernel=wrong)
            self.assertEqual((row["verdict"], row["grade"]), ("match", "right"), wrong)
            self.assertIn(why, row["comparison"]["unmeasured"])
            self.assertIn("Not measured: 1, because", self.report)
            # What the kernel says itself stays in the ledger.
            self.assertNotIn("too fine", self.report)
            self.assertNotIn("own", row["comparison"])


if __name__ == "__main__":
    unittest.main()
