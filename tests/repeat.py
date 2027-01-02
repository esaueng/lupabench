"""Tests of running everything twice. No kernel is needed: stand-ins change one answer."""

import json
import os
import re
from pathlib import Path
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import intelligence
import repeat
import suites

CLI = Path(sys.argv[1]).resolve()
TOY = Path(sys.argv[2]).resolve()
sys.argv = sys.argv[:1]

# An adapter that is the toy one, except for what the test asks of it.
STAND_IN = """
import json, os, subprocess, sys, time
query = sys.stdin.read()
reply = json.loads(subprocess.run([{toy!r}], input=query, stdout=-1, text=True).stdout)
name = json.loads(query).get("id")
if reply["status"] == "hello":
    reply["kernel"] = {kernel!r}
else:
    body = reply["body"]
{change}
json.dump(reply, sys.stdout)
"""


def script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + text)
    path.chmod(0o755)


class Repeat(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def suite(self, kind, count=6):
        """Plain blocks. The toy adapter builds nothing else."""
        found = suites.generated(kind, 400, 1, "block")
        records = [(k, d) for k, d in found if not intelligence.holdout(k)][:count]
        path = self.root / kind
        if not path.exists():
            suites.write_suite(path, kind, "test", "Apache-2.0", records)
        self.settings = ["--suite", str(path)]
        return [key for key, _ in records]

    def adapter(self, name, change="    pass", kernel="toy"):
        path = self.root / f"{name}.py"
        path.write_text(STAND_IN.format(toy=str(TOY), kernel=kernel, change=change))
        return f"{sys.executable} {path}"

    def tool(self, *words):
        """The exit code of the tool and what it printed."""
        command = [sys.executable, "-B", ROOT / "tools/repeat.py", *words]
        done = subprocess.run(command, capture_output=True, text=True)
        return done.returncode, done.stdout + done.stderr

    def run_one(self, name, adapter, reader=None, source="toy@1"):
        words = ["run", "--cli", CLI, "--adapter", adapter, "--source", source]
        if reader:
            words += ["--reference-adapter", reader]
        output = self.root / name
        code, text = self.tool(*words, "--output", output, "--", *self.settings)
        self.assertEqual(code, 0, text)
        return output

    def compare(self, first, second, *words, trace=True):
        output = self.root / f"report-{len(list(self.root.iterdir()))}"
        words = [first, second, "--output", output, *words]
        if trace:
            words += ["--cli", CLI, "--", *self.settings]
        code, text = self.tool("compare", *words)
        report = output / "report.json"
        return code, text, json.loads(report.read_bytes()) if report.exists() else None

    def causes(self, report):
        return {c["id"]: c["due_to"] for c in report["changes"]}

    def test_the_same_build_gives_the_same_result(self):
        ids = self.suite("precision")
        runs = [self.run_one(name, str(TOY)) for name in "ab"]
        code, text, report = self.compare(*runs, "--same-machine")
        self.assertEqual(code, 0, text)
        self.assertEqual((report["cases"], report["changes"]), (len(ids), []))
        self.assertEqual((report["numbers"], report["drift"]), (0, 0))
        self.assertEqual((report["judged_again"], report["judge"]), (2 * len(ids), []))

    def test_an_adapter_that_changes_its_mind_fails(self):
        key = self.suite("precision")[2]
        mark = str(self.root / "mark")
        fickle = f"""
    if name == {key!r}:
        if os.path.exists({mark!r}):
            body["volume"] *= 2
        open({mark!r}, "w").close()"""
        adapter = self.adapter("fickle", fickle)
        runs = [self.run_one(name, adapter) for name in "ab"]
        code, text, report = self.compare(*runs, "--same-machine", trace=False)
        self.assertEqual(code, 1)
        self.assertEqual([c["id"] for c in report["changes"]], [key])
        self.assertIn(f"| `{key}` | match (right) | mismatch (wrong) | not traced |", text)
        # Between machines a change is listed and is no failure of the benchmark.
        self.assertEqual(self.compare(*runs, trace=False)[0], 0)

    def test_a_last_digit_is_counted_and_changes_nothing(self):
        key = self.suite("precision")[0]
        nudge = f"    body['volume'] *= 1 + 1e-12 * (name == {key!r})"
        runs = [
            self.run_one("a", self.adapter("plain")),
            self.run_one("b", self.adapter("nudged", nudge)),
        ]
        code, text, report = self.compare(*runs)
        self.assertEqual((code, report["numbers"], report["changes"]), (0, 1, []), text)
        self.assertAlmostEqual(report["drift"], 1e-12, delta=1e-15)

    def test_each_change_has_its_cause(self):
        ids = self.suite("synthetic")
        # The strict limit is a millionth. Each of the last two stays within it.
        kernel = f"""
    if name == {ids[0]!r}:
        reply = dict(protocol=reply["protocol"], status="refused", stage="x", reason="x")
    elif name in ({ids[2]!r}, {ids[3]!r}):
        body["volume"] *= 1 + 7e-7 if name == {ids[2]!r} else 2"""
        reader = f"""
    if name == {ids[1]!r}:
        body["valid"] = False
    elif name == {ids[2]!r}:
        body["volume"] *= 1 - 7e-7"""
        runs = [
            self.run_one("a", str(TOY), self.adapter("reader-a", kernel="Other")),
            self.run_one(
                "b",
                self.adapter("kernel-b", kernel),
                self.adapter("reader-b", reader, kernel="Other"),
            ),
        ]
        code, text, report = self.compare(*runs)
        self.assertEqual(code, 0, text)
        self.assertEqual(
            self.causes(report),
            {ids[0]: "kernel", ids[1]: "reader", ids[2]: "kernel and reader", ids[3]: "kernel"},
        )

    def test_a_reader_that_fails_is_the_cause_whatever_the_kernel_says(self):
        ids = self.suite("synthetic")
        # Without a reference the kernel is not asked, so its answer is missing.
        failing = f"""
    if name == {ids[0]!r}:
        body["valid"] = False
    elif name == {ids[1]!r}:
        sys.exit(1)"""
        runs = [
            self.run_one("a", str(TOY), self.adapter("failing", failing, kernel="Other")),
            self.run_one("b", str(TOY), self.adapter("reader", kernel="Other")),
        ]
        # Going from no reference to one, nobody knows what the first kernel would say.
        for order, cause in ((runs, "reader at least"), (runs[::-1], "reader")):
            code, text, report = self.compare(*order)
            self.assertEqual(code, 0, text)
            self.assertEqual(self.causes(report), {ids[0]: cause, ids[1]: cause})
            # A reader that crashed left no answer to judge. That is not the judge's fault.
            self.assertEqual(report["judged_again"], 2 * len(ids) - 1)

    def test_a_kernel_that_was_not_asked_is_not_cleared(self):
        key = self.suite("synthetic")[0]
        # The first kernel is wrong about this part, but without a reference it was not
        # asked. The new reader alone would give a mismatch and not the match.
        wrong = self.adapter("wrong", f"    body['volume'] *= 1 + (name == {key!r})")
        rejects = f"    body['valid'] = name != {key!r}"
        runs = [
            self.run_one("a", wrong, self.adapter("rejecting", rejects, kernel="Other")),
            self.run_one("b", str(TOY), self.adapter("reader", kernel="Other")),
        ]
        code, text, report = self.compare(*runs)
        self.assertEqual((code, self.causes(report)), (0, {key: "reader at least"}), text)
        self.assertIn("the reader's answer, perhaps together with the kernel's |", text)

    def test_a_kernel_that_crashes_is_at_least_part_of_the_cause(self):
        key = self.suite("synthetic")[0]
        crash = self.adapter("crash", f"    if name == {key!r}: sys.exit(1)")
        reader = self.adapter("reader", kernel="Other")
        runs = [self.run_one("a", str(TOY), reader), self.run_one("b", crash, reader)]
        for order, cause in ((runs, "kernel at least"), (runs[::-1], "kernel")):
            code, text, report = self.compare(*order)
            self.assertEqual((code, self.causes(report)), (0, {key: cause}), text)

    def test_a_missing_answer_proves_nothing(self):
        right, wrong = dict(verdict="match", grade="right"), dict(verdict="mismatch")
        lost = dict(verdict="crash", reason=f"exit status: 3: {repeat.NOT_KEPT}")
        for kernel, reader, wanted in (
            (wrong, right, "kernel"),
            (wrong, lost, "kernel"),
            (lost, wrong, "reader"),
            (right, right, "kernel and reader"),
            (wrong, wrong, "kernel or reader"),
            (lost, right, "kernel at least"),
            (right, lost, "reader at least"),
            (lost, lost, "unknown"),
        ):
            crossed = dict(kernel=dict(x=kernel), reader=dict(x=reader))
            change = dict(id="x", verdicts=["match", "mismatch"])
            self.assertEqual(repeat.blame(change, wrong, crossed), wanted)
            self.assertIn(wanted, repeat.DUE_TO)

    def test_a_judge_that_differs_is_found_and_fails(self):
        ids = self.suite("precision")
        runs = [self.run_one(name, str(TOY)) for name in "ab"]
        path = runs[1] / "ledger.json"
        ledger = json.loads(path.read_bytes())
        # As if the judge of the other machine had seen these answers otherwise.
        ledger["rows"][1].update(verdict="mismatch", grade="wrong")
        ledger["rows"][2]["comparison"]["surface"] = 1e-9
        path.write_text(json.dumps(ledger))
        rows = [row["id"] for row in ledger["rows"]]
        code, text, report = self.compare(*runs)
        self.assertEqual(code, 1, text)
        self.assertEqual(report["judge"], sorted(rows[1:3]))
        self.assertEqual(self.causes(report), {rows[1]: "judge"})
        self.assertIn("It judged 2 of them differently.", text)
        self.assertEqual(len(ids), report["cases"])

    def test_a_time_limit_is_a_cause_of_its_own(self):
        key = self.suite("precision", 2)[0]
        self.settings += ["--timeout-ms", "2000"]
        slow = self.adapter("slow", f"    time.sleep(9 * (name == {key!r}))")
        runs = [self.run_one("a", self.adapter("quick")), self.run_one("b", slow)]
        code, text, report = self.compare(*runs)
        self.assertEqual((code, self.causes(report)), (0, {key: "time"}), text)
        # The one that ran out of time left no answer to judge.
        self.assertEqual((report["judged_again"], report["judge"]), (3, []))
        self.assertEqual(report["slow"], 1)

    def test_a_message_is_not_taken_for_a_time_limit(self):
        key = self.suite("precision")[0]
        refusal = f"""
    if name == {key!r}:
        said = "reader failed: Timeout(operand)"
        reply = dict(protocol=reply["protocol"], status="refused", stage="x", reason=said)"""
        runs = [
            self.run_one("a", str(TOY)),
            self.run_one("b", self.adapter("refusing", refusal)),
        ]
        code, text, report = self.compare(*runs)
        self.assertEqual((code, self.causes(report)), (0, {key: "kernel"}), text)
        self.assertEqual(report["judged_again"], 2 * report["cases"])

    def test_a_reader_can_run_out_of_time(self):
        for cause, reason, wanted in (
            ("reference qualification", "reader failed: Timeout(60s)", True),
            ("reference reader failed", "Timeout(60s)", True),
            ("reference qualification", 'reader failed: Crash("Timeout(1s)")', False),
            ("reference qualification", "reader rejected reference: Timeout(1s)", False),
        ):
            row = dict(verdict="reference-invalid", cause=cause, reason=reason)
            self.assertEqual(repeat.out_of_time(row), wanted)

    def test_nothing_measured_is_printed_for_private_data(self):
        self.suite("precision")
        nudge = "    body['volume'] *= 1 + 1e-9 + (name[-1] in '02468')"
        runs = [self.run_one("a", str(TOY)), self.run_one("b", self.adapter("b", nudge))]
        _, text, report = self.compare(*runs, "--private", trace=False)
        self.assertGreater(len(report["changes"]), 0)
        self.assertIn("| match | mismatch |", text)
        for word in ("right", "wrong", "Volume", "e-"):
            self.assertNotIn(word, text.replace("precision-", ""))

    def test_an_answer_is_passed_on_as_it_comes(self):
        # The runner stops an adapter that writes too much. It has to see that.
        endless = self.root / "endless"
        script(endless, "echo first; sleep 60")
        (self.root / "kept").mkdir()
        command = [sys.executable, ROOT / "tools/repeat.py", "keep", self.root / "kept", endless]
        query = dict(op="replay", id="x", options=dict(deflection=0.1))
        with subprocess.Popen(
            command, stdin=subprocess.PIPE, stdout=subprocess.PIPE, start_new_session=True
        ) as child:
            child.stdin.write(json.dumps(query).encode())
            child.stdin.close()
            started = time.monotonic()
            self.assertEqual(child.stdout.readline(), b"first\n")
            self.assertLess(time.monotonic() - started, 30)
            os.killpg(child.pid, signal.SIGKILL)
        self.assertEqual(list((self.root / "kept").glob("*.gz")), [])

    def test_a_stopped_adapter_leaves_no_half_answer(self):
        key = self.suite("precision", 2)[0]
        self.settings += ["--timeout-ms", "2000"]
        endless = self.adapter("endless", f"    time.sleep(9 * (name == {key!r}))")
        kept = {p.name for p in (self.run_one("a", endless) / "kernel").iterdir()}
        self.assertEqual(len(kept), 2)
        self.assertFalse([name for name in kept if not name.endswith(".gz")])

    def test_a_run_kept_by_another_version_is_refused(self):
        self.suite("precision", 1)
        runs = [self.run_one(name, str(TOY)) for name in "ab"]
        path = runs[0] / "facts.json"
        path.write_text(path.read_text().replace(repeat.FORMAT, "lupabench.repeat/1"))
        code, text, report = self.compare(*runs)
        self.assertEqual((code, report), (1, None))
        self.assertIn("kept by another version of this tool", text)

    def test_only_the_same_experiment_is_compared(self):
        self.suite("precision")
        a = self.run_one("a", str(TOY))
        other = self.run_one("other", str(TOY), source="toy@2")
        code, text, _ = self.compare(a, other)
        self.assertIn("built from different sources", text)
        self.assertEqual(code, 1)
        rebuilt = self.run_one("rebuilt", self.adapter("rebuilt"))
        code, text, _ = self.compare(a, rebuilt, "--same-machine")
        self.assertIn("not the same programs in both runs", text)
        self.settings += ["--count", "3"]
        code, text, _ = self.compare(a, self.run_one("fewer", str(TOY)))
        self.assertIn("different settings or cases", text)
        self.assertEqual(code, 1)

    def test_a_baseline_holds_verdicts_alone(self):
        key = self.suite("precision")[0]
        first = self.run_one("a", self.adapter("a"))
        wrong = self.adapter("b", f"    body['volume'] *= 1 + (name == {key!r})")
        baseline = self.root / "baseline.json"
        command = [CLI, "baseline", "--ledger", first / "ledger.json", "--output", baseline]
        subprocess.run(command, check=True)
        code, text, report = self.compare(baseline, self.run_one("b", wrong), trace=False)
        self.assertEqual((code, [c["id"] for c in report["changes"]]), (0, [key]))
        self.assertIn("Nothing else was compared.", text)

    def test_an_answer_is_kept_for_each_mesh_that_was_asked_for(self):
        folder = self.root / "kept"
        folder.mkdir()

        def ask(deflection, key="0001/00[1]"):
            query = dict(op="replay", id=key, options=dict(deflection=deflection))
            command = [sys.executable, ROOT / "tools/repeat.py", "play", folder]
            data = json.dumps(query).encode()
            done = subprocess.run(command, input=data, capture_output=True)
            return done.returncode, done.stdout

        for d, text in ((0.001, b"coarse"), (0.0003, b"fine")):
            query = dict(op="replay", id="0001/00[1]", options=dict(deflection=d))
            path = repeat.place(folder, query)
            path.write_bytes(repeat.gzip.compress(text))
        self.assertEqual(ask(0.001), (0, b"coarse"))
        self.assertEqual(ask(0.0003 * (1 + 1e-14)), (0, b"fine"))
        self.assertEqual(ask(0.0005)[0], 3)
        self.assertEqual(ask(0.001, "0001/001")[0], 3)
        # A kernel may read its own reference at the same fineness.
        asked = [dict(query, op=op) for op in ("reference", "replay")]
        self.assertEqual(len({repeat.place(folder, q) for q in asked}), 2)
        # The size of a file and its mesh may be asked for at the same fineness too.
        sizes = [
            dict(asked[0], options=dict(deflection=1.0, mesh=mesh)) for mesh in (True, False)
        ]
        self.assertEqual(len({repeat.place(folder, q) for q in sizes}), 2)


class Scheduled(unittest.TestCase):
    """tools/repeat.sh with stand-ins for every program it starts."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "tools").mkdir()
        shutil.copy(ROOT / "kernels.toml", self.root)
        for name in ("repeat.sh", "pools.sh", "kernel.py"):
            shutil.copy(ROOT / "tools" / name, self.root / "tools")
        shutil.copytree(ROOT / "baselines", self.root / "baselines")
        common = (
            'echo "$*" >> calls\n'
            'case "$*" in *"${FAIL:-none}"*) echo SECRET; exit 1 ;; esac\n'
            'out=; for a; do [ "$last" = --output ] && out=$a; last=$a; done\n'
        )
        real = f'case "$2" in *kernel.py) exec {sys.executable} "$@" ;; esac\n'
        script(
            self.root / "bin/python3",
            real + common + 'case "$*" in\n'
            '  *"repeat.py compare"*) echo "9 cases. Fine."; echo "| SECRET |"; echo SECRET >&2 ;;\n'
            '  *) mkdir -p "$out"; echo SECRET ;;\nesac\n',
        )
        script(self.root / "bin/git", "echo 0123\n")
        # The digests of the pools have tests of their own.
        script(self.root / "bin/sha256sum", "cat > /dev/null\n")
        script(self.root / "tools/imports.sh", common + "echo SECRET\n")
        script(
            self.root / "target/release/lupabench",
            common + '[ "$1" = fetch ] || echo "{}" > "$out"\n',
        )
        script(self.root / "target/occt-reference", "")

    def scheduled(self, *words, **env):
        path = f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}"
        summary = self.root / "summary.md"
        for name in ("calls", "summary.md"):
            (self.root / name).unlink(missing_ok=True)
        for name in ("cache", "results"):
            shutil.rmtree(self.root / name, ignore_errors=True)
        done = subprocess.run(
            ["bash", "tools/repeat.sh", "remus", *words],
            cwd=self.root,
            capture_output=True,
            text=True,
            env={
                **os.environ,
                "PATH": path,
                "GITHUB_STEP_SUMMARY": str(summary),
                "LUPABENCH_CACHE": str(self.root / "corpora"),
                **env,
            },
        )
        calls = (self.root / "calls").read_text().splitlines()
        return done, [c for c in calls if "repeat.py" in c], summary.read_text()

    def test_each_pool_runs_twice_here_and_once_elsewhere(self):
        done, calls, _ = self.scheduled("here", IMPORTS="true")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        pools = ["precision", "boundary", "features", "refusals", "live", "richer", "deepcad", "arcade", "zero", "synthetic"]
        self.assertEqual(len(calls), 3 * len(pools))
        for run, again, compare in zip(*[iter(calls)] * 3):
            self.assertEqual(run.replace("/first/", "/second/"), again)
            self.assertIn("--same-machine", compare)
        shared = {p.name for p in (self.root / "results/repeat/remus/share").iterdir()}
        third = {"deepcad", "arcade", "zero"}
        handed = {"pools"} | {p + ".json" if p in third else p for p in pools}
        self.assertEqual(shared, handed)
        kept = sorted(p.name for p in (self.root / "results/repeat/remus/share/pools").iterdir())
        self.assertEqual(kept, ["boundary", "features", "live", "precision", "refusals", "richer"])

        done, calls, _ = self.scheduled("elsewhere", "there", IMPORTS="true")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(calls), 2 * len(pools))
        for pool, run, compare in zip(pools, calls[::2], calls[1::2]):
            self.assertIn(f"/first/{pool} ", run)
            wanted = f" there/{pool}.json " if pool in third else f" there/{pool} "
            self.assertIn(wanted, compare)
            self.assertEqual("--cli" in compare, pool not in third)
            self.assertEqual("--private" in compare, pool in third)
        shared = {p.name for p in (self.root / "results/repeat/remus/share").iterdir()}
        self.assertEqual(shared, handed)

    def test_a_pool_that_is_generated_differently_is_copied(self):
        def elsewhere():
            return self.scheduled("elsewhere", "there", FAIL="tools/features.py")

        done, calls, _ = elsewhere()
        self.assertIn("::error::failed: features (could not be prepared)\n", done.stdout)
        self.assertFalse([c for c in calls if "/first/features --" in c])
        script(self.root / "there/pools/features/manifest.json", "")
        done, calls, summary = elsewhere()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("features: generated differently here", summary)
        self.assertTrue((self.root / "cache/features/manifest.json").exists())
        self.assertTrue([c for c in calls if "/first/features --" in c])

    def test_without_a_reader_only_formulas_and_boxes_are_run(self):
        (self.root / "target/occt-reference").unlink()
        done, calls, _ = self.scheduled("elsewhere", "there", IMPORTS="true")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(len(calls), 14)
        self.assertFalse([c for c in calls if "--reference-adapter" in c])

    def test_one_failure_fails_the_run_and_hides_no_other_pool(self):
        for fail, lost in (
            ("tools/features.py", "features (could not be prepared)"),
            ("second/boundary --", "boundary"),
            ("compare --name deepcad", "deepcad"),
            ("cache arcade", "arcade (could not be prepared)"),
        ):
            with self.subTest(fail=fail):
                done, calls, summary = self.scheduled("here", IMPORTS="true", FAIL=fail)
                self.assertEqual(done.returncode, 1)
                self.assertIn(f"::error::failed: {lost}\n", done.stdout)
                self.assertIn(f"Failed: {lost}\n", summary)
                self.assertIn("compare --name synthetic", calls[-1])

    def test_nothing_about_an_import_is_shown(self):
        for fail in ("none", "first/arcade", "compare --name arcade", "cache zero"):
            with self.subTest(fail=fail):
                done, _, summary = self.scheduled("here", FAIL=fail)
                shown = [x.count("SECRET") for x in (done.stdout + done.stderr, summary)]
                done, _, summary = self.scheduled("here", FAIL=fail, IMPORTS="true")
                again = [x.count("SECRET") for x in (done.stdout + done.stderr, summary)]
                self.assertEqual(shown, again)
                if fail == "none":
                    self.assertEqual(summary.count("9 cases."), 10)


if __name__ == "__main__":
    unittest.main()
