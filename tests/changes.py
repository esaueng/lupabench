"""The change report: what got worse, why, the command that runs it again, and the speed."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import json
import math
import os
from pathlib import Path
import random
import resource
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import changes
import intelligence
import refusals
import speed
import suites

CLI = Path(sys.argv[1]).resolve()
TOY = Path(sys.argv[2]).resolve()
sys.argv = sys.argv[:1]

# The toy kernel, with a mistake for each case that its table names.
ADAPTER = '''#!{python}
import json, os, subprocess, sys, time
data = sys.stdin.buffer.read()
# What is left of a case when it is cut down has the same mistake.
key = (json.loads(data).get("id") or "").partition("-smaller")[0]
does = json.loads({table!r}).get(key)
if does == "crash":
    sys.exit(3)
if does == "late" and open(f"/proc/{{os.getppid()}}/comm").read().strip() == "time":
    print('{{"status": "ok", "body": [123]}}')
    sys.exit()
if does and does.startswith("refuse"):
    reason = does.partition(" ")[2] or "face 12 has no 3.5 room"
    print(json.dumps(dict(protocol="lupabench/1", status="refused", stage="boolean:cut", reason=reason, by="kernel")))
    sys.exit()
env = dict(os.environ, LUPABENCH_TOY_SKEW="7" if does == "wrong" else "0")
answer = json.loads(subprocess.check_output([{toy!r}], input=data, env=env))
if does == "invalid":
    answer["body"].update(valid=False, invalid_reason="edge 7 crosses edge 8")
if does == "slow":
    # Far more than a slow moment of a shared machine, which would hide it in one round.
    end = time.process_time() + 0.3
    while time.process_time() < end:
        pass
if does == "large":
    kept = bytearray(b"x") * (100 << 20)
    del answer["body"]["ms"]  # A kernel need not say it.
print(json.dumps(answer))
'''


class Runs(unittest.TestCase):
    """Runs of the toy kernel on one small suite."""

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent)
        cls.addClassCleanup(temp.cleanup)
        cls.shared = Path(temp.name)
        cls.suite = cls.shared / "suite"
        records = list(suites.generated("precision", 30, 1, "block"))
        suites.write_suite(cls.suite, "precision", "fixture", "Apache-2.0", records)
        cls.keys = sorted(key for key, _ in records if not intelligence.holdout(key))
        cls.root = cls.shared
        # Which adapter made a ledger. The report accepts no other.
        cls.made = {}
        cls.good = cls("run_with").run_with("good")

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=self.shared)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)

    def adapter(self, name, **table):
        path = self.root / name
        table = {self.keys[int(k[1:])]: does for k, does in table.items()}
        path.write_text(ADAPTER.format(python=sys.executable, table=json.dumps(table), toy=str(TOY)))
        path.chmod(0o700)
        return path

    def run_with(self, name, **table):
        """The ledger of an adapter that makes these mistakes: c0 is the first case."""
        output = self.root / f"{name}-run"
        adapter = self.made[output / "ledger.json"] = self.adapter(name, **table)
        command = [CLI, "run", "--suite", self.suite, "--adapter", adapter]
        subprocess.run([*command, "--jobs", "4", "--output", output], check=True, capture_output=True)
        return output / "ledger.json"


class Changes(Runs):
    """What the report and the gate say about two of them."""

    def call(self, before, after, *words, name="report", adapter=None):
        adapter = adapter or self.made.get(after, TOY)
        command = [sys.executable, "-B", ROOT / "tools/changes.py", "--cli", CLI, "--before", before]
        command += ["--after", after, "--cases", self.suite, "--adapter", adapter]
        command += ["--output", self.root / name, *words]
        return subprocess.run(command, capture_output=True, text=True)

    def report(self, before, after, *words, **options):
        done = self.call(before, after, *words, **options)
        self.assertEqual(done.returncode, 0, done.stderr)
        found = json.loads((self.root / options.get("name", "report") / "changes.json").read_text())
        return found, done.stdout

    def gate(self, before, after):
        """Whether the gate passes, with the earlier run as the baseline."""
        held = self.root / "held.json"
        subprocess.run([CLI, "baseline", "--ledger", before, "--output", held], check=True)
        done = subprocess.run(
            [CLI, "gate", "--ledger", after, "--baseline", held], capture_output=True, text=True
        )
        return done.returncode == 0, done.stderr

    def test_new_failures_come_with_their_cause_and_the_command_that_repeats_them(self):
        bad = self.run_with(
            "bad", c0="refuse", c1="refuse face 8 has no 0.25 room", c2="wrong", c3="crash", c4="invalid"
        )
        found, text = self.report(self.good, bad)
        self.assertEqual([c["id"] for c in found["worse"]], self.keys[:5])
        self.assertEqual((found["better"], found["even"]), ([], []))
        groups = {(g["now"], g["cause"]): g["ids"] for g in found["groups"]}
        # Two refusals that differ only in their numbers are one kind of failure.
        self.assertEqual(
            groups["refused", "boolean:cut: face # has no # room"], sorted(self.keys[:2])
        )
        self.assertEqual(
            groups["mismatch (invalid)", "invalid-result: edge # crosses edge #"], [self.keys[4]]
        )
        self.assertEqual(len(groups), 4)
        self.assertIn(f"5 worse, 0 better, {len(self.keys) - 5} the same of {len(self.keys)}", text)
        self.assertFalse(self.gate(self.good, bad)[0])
        # Each command gives the verdict that the report names.
        for group in found["groups"]:
            with self.subTest(now=group["now"]):
                done = subprocess.run(["bash", "-c", group["again"]], capture_output=True, text=True)
                row = json.loads(done.stdout)
                self.assertEqual(row["id"], group["ids"][0])
                self.assertEqual(row["verdict"], group["now"].split()[0])
                self.assertIn(group["again"], text)

        # The way back is an improvement, and the gate lets it pass.
        found, text = self.report(bad, self.good)
        self.assertEqual((found["worse"], len(found["better"])), ([], 5))
        self.assertTrue(self.gate(bad, self.good)[0])
        self.assertIn("| refused | match | 2 |", text)

    def test_a_new_wrong_answer_is_worse_than_an_uncertified_one(self):
        invalid, wrong = self.run_with("one", c0="invalid"), self.run_with("two", c0="wrong")
        found, text = self.report(invalid, wrong)
        self.assertEqual([c["way"] for c in found["worse"]], ["worse"])
        self.assertIn("| mismatch (invalid) | mismatch (wrong) | 1 |", text)
        passes, said = self.gate(invalid, wrong)
        self.assertFalse(passes)
        self.assertIn(f"{self.keys[0]}: mismatch, invalid -> mismatch, wrong", said)
        self.assertEqual(len(self.report(wrong, invalid)[0]["better"]), 1)
        # A baseline from before grades were kept cannot know, and the report says so.
        held = json.loads((self.root / "held.json").read_text())
        self.assertEqual(held.pop("grades"), {self.keys[0]: "invalid"})
        old = self.root / "old.json"
        old.write_text(json.dumps(held))
        found, text = self.report(old, wrong)
        self.assertEqual(found["worse"], [])
        self.assertFalse(found["graded"])
        crash = self.run_with("three", c0="crash")
        found, text = self.report(old, crash)
        self.assertEqual([c["way"] for c in found["even"]], ["even"])
        self.assertIn("1 more failed before and fail in another way now", text)
        self.assertIn("The baseline holds no grades", text)

    def test_strict_and_nothing_to_report(self):
        found, text = self.report("strict", self.good)
        self.assertEqual(text.strip(), f"**Changes.** Every case is right. {len(self.keys)} compared.")
        self.assertIn("No case differs from the build before", self.report(self.good, self.good)[1])
        self.gate(self.good, self.good)
        self.assertIn("No case differs from the baseline", self.report(self.root / "held.json", self.good)[1])
        bad = self.run_with("bad", c2="refuse")
        found, text = self.report("strict", bad)
        self.assertEqual([c["id"] for c in found["worse"]], [self.keys[2]])
        self.assertIn("against a kernel that gets every case right: 1 worse", text)
        self.gate(bad, bad)
        self.assertIn("Refresh the baseline", self.report(self.root / "held.json", self.good)[1])

    def test_only_counts_of_data_that_is_not_ours(self):
        bad = self.run_with("bad", c0="refuse SECRET", c1="invalid")
        _, text = self.report(self.good, bad, "--counts-only")
        self.assertIn("| match | refused | 1 |", text)
        for word in ("SECRET", "edge", "block", str(self.root)):
            self.assertNotIn(word, text)
        # The whole report stays beside the results.
        self.assertIn("SECRET", (self.root / "report/changes.md").read_text())

    def test_what_a_kernel_says_cannot_change_the_report(self):
        bad = self.run_with("bad", c0="refuse `| # x\\n<b>")
        text = self.report(self.good, bad)[1]
        # The case, and how to cut it down.
        self.assertEqual(text.count("```"), 4)
        self.assertIn("`boolean:cut: '| ", text)

    def test_two_experiments_do_not_compare(self):
        doc = json.loads(self.good.read_text())
        other = self.root / "other.json"
        for change, said in (
            (dict(kernel="another 1.0"), "results of two kernels: another 1.0 and toy"),
            (dict(seed=2), "incompatible benchmark settings"),
            (dict(count=3), "did not select the same cases"),
            (dict(experiment=doc["run"]["experiment"] | dict(judge="lupabench.judge/0")), "incompatible benchmark"),
        ):
            with self.subTest(change=change):
                other.write_text(json.dumps(doc | dict(run=doc["run"] | change)))
                done = self.call(other, self.good)
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(said, done.stderr)
                self.assertNotIn("Traceback", done.stderr)
        # Nobody looks at a held-out case, on whichever side it is.
        held_out = next(f"case-{i}" for i in range(99) if intelligence.holdout(f"case-{i}"))
        rows = [doc["rows"][0] | dict(id=held_out), *doc["rows"][1:]]
        other.write_text(json.dumps(doc | dict(rows=rows)))
        self.assertIn("holdout", self.call(self.good, other).stderr)
        held = self.root / "held.json"
        subprocess.run([CLI, "baseline", "--ledger", other, "--output", held], check=True)
        for before, after in ((other, self.good), (held, self.good), (self.good, other)):
            command = [CLI, "changes", "--before", before, "--after", after]
            direct = subprocess.run(command, capture_output=True, text=True)
            for done in (direct, self.call(before, after)):
                self.assertNotEqual(done.returncode, 0)
                self.assertNotIn(held_out, done.stdout + done.stderr)
        self.assertIn("a held-out case is never listed", direct.stderr)
        # An error names none either.
        other.write_text(json.dumps(doc | dict(rows=[*rows, rows[0]])))
        text = held.read_text().replace('"cases": {', f'"cases": {{"{held_out}": "match",')
        held.write_text(text)
        for before in (other, held):
            done = self.call(before, self.good)
            self.assertIn("duplicate case id (held out)", done.stderr)
            self.assertNotIn(held_out, done.stdout + done.stderr)
        other.write_text(json.dumps(doc | dict(run=doc["run"] | dict(split="holdout"))))
        self.assertNotEqual(self.call(self.good, other).returncode, 0)

    def test_the_report_and_its_commands_are_for_one_build(self):
        bad = self.run_with("bad", c0="crash")
        command = self.report(self.good, bad)[0]["groups"][0]["again"]
        # Another build is not taken for the one that failed, neither now nor later.
        done = self.call(self.good, bad, adapter=TOY)
        self.assertIn("the adapter is not the one that made", done.stderr)
        self.assertNotEqual(done.returncode, 0)
        self.adapter("bad")
        done = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout), (2, ""))
        self.assertRegex(done.stderr, "the adapter is build [0-9a-f]{12} and not [0-9a-f]{12}")

        # The same goes for the reader of the reference files.
        run = json.loads(bad.read_text())["run"]
        run["experiment"]["reader_digest"] = "0123456789abcdef"
        words = dict(cli=CLI, adapter=TOY, reference_adapter=TOY, abc=None)
        options = type("", (), words)
        command = changes.again(run | dict(build=None), changes.Cases(self.suite, CLI), self.keys[0], options)
        self.assertIn(" --reference-build 0123456789ab", command)
        done = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
        self.assertRegex(done.stderr, "the reference adapter is build [0-9a-f]{12} and not 0123456789ab")
        self.assertEqual((done.returncode, done.stdout), (2, ""))

    def test_adapters_with_arguments_and_adapters_found_by_name(self):
        """Both may stand for something else on another day, or in another folder."""
        self.suite = ROOT / "fixtures/deepcad/synthetic"
        tool = self.root / "bin/toy-kernel"
        tool.parent.mkdir()
        # Wrong by the length in its first argument, or by one of its own.
        tool.write_text(f'#!/bin/sh\nLUPABENCH_TOY_SKEW=${{1:-0.5}} exec {TOY}\n')
        tool.chmod(0o700)
        here = self.root / "here"
        here.mkdir()
        (here / tool.name).write_text(f"#!/bin/sh\nexec {TOY}\n")
        (here / tool.name).chmod(0o700)
        env = os.environ | dict(PATH=f"{tool.parent}:{os.environ['PATH']}")

        def run(name, adapter):
            command = [CLI, "run", "--corpus", self.suite, "--adapter", adapter, "--output", self.root / name]
            subprocess.run(command, check=True, capture_output=True, cwd=here, env=env)
            return self.root / name / "ledger.json"

        def report(after, adapter):
            command = [sys.executable, "-B", ROOT / "tools/changes.py", "--cli", CLI, "--before", good]
            command += ["--after", after, "--cases", self.suite, "--adapter", adapter]
            command += ["--output", self.root / "report"]
            return subprocess.run(command, capture_output=True, text=True, cwd=here, env=env)

        good = run("good", TOY)
        for name, adapter, others in (
            # The one on the PATH ran, and not the one in this folder.
            ("named", tool.name, [f"./{tool.name}", "no-such-adapter"]),
            ("arguments", f"{tool} 0.7", [tool, f"{tool} 0.6", f"{tool} 0.7 1"]),
            # Python takes this control character for a space, and Rust does not.
            ("control", f"{tool} 0.7 a\x1cb", [f"{tool} 0.7 a b"]),
        ):
            with self.subTest(name):
                after = run(name, adapter)
                done = report(after, adapter)
                self.assertEqual(done.returncode, 0, done.stderr)
                group = json.loads((self.root / "report/changes.json").read_text())["groups"][0]
                again = subprocess.run(
                    ["bash", "-c", group["again"]], capture_output=True, text=True, cwd=here, env=env
                )
                self.assertEqual(json.loads(again.stdout)["verdict"], "mismatch", again.stderr)
                self.assertNotIn(str(Path.home()), group["again"])
                for other in others:
                    done = report(after, other)
                    self.assertIn("the adapter is not the one that made", done.stderr)

        # Neither a program that cannot start nor one that cannot be read stops a run. Its
        # ledger then names no build.
        tool.write_text("#!/no/such/shell\n")
        env["PATH"] = f"{tool.parent}:{here}:{os.environ['PATH']}"
        secret = self.root / "secret"
        shutil.copy(TOY, secret)
        secret.chmod(0o111)
        for name, adapter in (("next", tool.name), ("unread", secret)):
            if name == "unread" and os.access(secret, os.R_OK):
                continue
            after = run(name, adapter)
            self.assertNotIn("build", json.loads(after.read_text())["run"])
            self.assertEqual(report(after, adapter).returncode, 0)

    def test_an_adapter_that_prepares_itself_in_its_first_answer(self):
        self.suite, steps = ROOT / "fixtures/deepcad/synthetic", self.root / "steps"
        steps.mkdir()
        profile, greeted = self.root / "profile", self.root / "greeted"
        adapter = self.root / "adapter"
        adapter.write_text(
            f"#!/bin/sh\ndata=$(cat)\ncase $data in *'\"hello\"'*) echo ready > $1; echo x >> {greeted} ;; esac\n"
            f"printf '%s' \"$data\" | {TOY}\n"
        )
        adapter.chmod(0o700)
        command = f"{adapter} {profile}"
        for name, words in (("plain", ()), ("self-read", ("--abc", steps))):
            with self.subTest(name):
                profile.write_text("not ready")
                greeted.write_text("")
                ledger = self.root / name / "ledger.json"
                words = [CLI, "run", "--corpus", self.suite, *words, "--adapter", command]
                subprocess.run([*words, "--output", ledger.parent], check=True, capture_output=True)
                # It is asked once, and the build is that of the adapter that did the work.
                self.assertEqual(greeted.read_text(), "x\n")
                self.assertEqual(self.report(ledger, ledger, adapter=command)[0]["worse"], [])
                self.assertTrue(json.loads(ledger.read_text())["run"]["build"])

    def test_a_kernel_that_reads_the_reference_files_itself(self):
        history = next(suites.generated("precision", 1, 7, "block"))[1]
        self.suite, steps = self.root / "histories", self.root / "steps"
        for folder in (self.suite, steps):
            folder.mkdir()
        key = next(f"block{i}" for i in range(99) if not intelligence.holdout(f"block{i}"))
        (self.suite / f"{key}.json").write_bytes(history)
        (steps / f"{key}.step").write_text("a file that this adapter does not open")
        adapter = self.root / "reader.py"
        adapter.write_text(
            f"import json, os, subprocess, sys\nq = json.load(sys.stdin)\n"
            f"if q['op'] == 'reference':\n    q.pop('files')\n"
            f"    q.update(op='replay', history={json.loads(history)['history']!r})\n"
            f"    sys.argv[1] = '0'\n"
            f"env = dict(os.environ, LUPABENCH_TOY_SKEW=sys.argv[1])\n"
            f"sys.stdout.buffer.write(subprocess.check_output([{str(TOY)!r}], input=json.dumps(q).encode(), env=env))\n"
        )
        ledgers = []
        for skew in ("0", "7"):
            command = f"{sys.executable} {adapter} {skew}"
            ledger = self.root / f"skew{skew}" / "ledger.json"
            words = [CLI, "run", "--corpus", self.suite, "--abc", steps, "--adapter", command]
            subprocess.run([*words, "--output", ledger.parent], check=True, capture_output=True)
            self.made[ledger] = command
            ledgers.append(ledger)
        self.assertEqual(self.report(ledgers[0], ledgers[0])[0]["worse"], [])
        # The same adapter is both the kernel and the reader. Another argument is another build.
        run = json.loads(ledgers[1].read_text())["run"]
        self.assertTrue(run["experiment"]["reader"].startswith("self-read "))
        cases = changes.Cases(self.suite, CLI)
        options = type("", (), dict(cli=CLI, adapter=self.made[ledgers[1]], reference_adapter=None, abc=steps))
        command = changes.again(run, cases, key, options)
        self.assertNotIn("--reference-adapter", command)
        done = subprocess.run(["bash", "-c", command], capture_output=True, text=True)
        self.assertEqual(json.loads(done.stdout)["verdict"], "mismatch", done.stderr)

    def test_what_failures_share_and_working_cases_do_not(self):
        def case(family, steps=1, **parameters):
            line = dict(type="line")
            loop = dict(outer=dict(segments=[line] * 4), holes=[])
            axes = dict(x=[1, 0, 0], y=[0, 1, 0], z=[0, 0, 1])
            step = dict(type="extrude", operation="new", profiles=[dict(profile=loop, frame=axes)])
            return [step] * steps, dict(family=family, **parameters)

        cases = changes.Cases(self.suite, CLI)
        cases.found = {f"a{i}": case("slot", gap=0.01 * i, variant=3) for i in range(6)}
        cases.found |= {f"b{i}": case("slot", gap=1 + i, variant=i % 3) for i in range(6)}
        cases.found |= {f"c{i}": case("ring", steps=2, gap=0.02) for i in range(20)}
        ours, working = ([k for k in cases.found if (k[0] == "a") == mine] for mine in (True, False))
        found = changes.common(cases, ours, working)
        # The family leaves 6 of 26 cases that work. Being far away rules them out as well.
        # What repeats these two, such as the number of steps, is not listed.
        self.assertIn(dict(trait="placed far from the origin", failures=6, working=0), found)
        self.assertLessEqual(len(found), 2)
        # Mixed failures share nothing, and a single one has nobody to share with.
        self.assertEqual(changes.common(cases, ["a1", "b1", "c1"], ["c2", "b2", "a2"]), [])
        self.assertEqual(changes.common(cases, ["a1"], working), [])
        # Fewer than five cases say nothing about a range.
        few = changes.common(cases, ["b1", "b2"], ["b3", "b4", "b5"])
        self.assertEqual(few, [])
        # The smallest has the fewest steps, and then the fewest curves.
        self.assertEqual(min(["c1", "b1"], key=lambda k: changes.size(cases, k)), "b1")

    def test_each_group_is_cut_down(self):
        bad = self.run_with("bad", c0="refuse", c1="wrong", c2="crash", c3="crash")
        found, text = self.report(self.good, bad, "--other", TOY, "--smaller", "60")
        self.assertEqual(len(found["groups"]), 3)
        self.assertEqual(text.count("**Cut down to 1 step and "), 3)
        for k, group in enumerate(found["groups"]):
            with self.subTest(now=group["now"]):
                smaller = group["smaller"]
                self.assertEqual(smaller["id"], group["ids"][0])
                self.assertLessEqual(smaller["after"]["curves"], smaller["before"]["curves"])
                self.assertIn("another build of toy", smaller["by"])
                kept = json.loads((self.root / f"report/smaller/{k + 1}/reduction.json").read_text())
                self.assertEqual(smaller, kept | dict(again=smaller["again"]))
                # The command in the report runs the smaller part, and it fails as the whole one does.
                self.assertIn(smaller["again"], text)
                row = json.loads(subprocess.run(["bash", "-c", smaller["again"]], capture_output=True, text=True).stdout)
                self.assertEqual((row["id"], row["verdict"]), (smaller["smaller"], group["now"].split()[0]))
        # The next report takes the place of this one.
        self.report(self.good, self.good, "--other", TOY, "--smaller", "60")
        self.assertFalse((self.root / "report/smaller").exists())

    def test_what_is_not_cut_down(self):
        bad = self.run_with("bad", c0="refuse")
        # Nobody says what is right, or there is no time for it. Then the report has the command, and the reducer knows every option in it.
        for words in ((), ("--smaller", "9"), ("--other", TOY)):
            found, text = self.report(self.good, bad, *words)
            [group] = found["groups"]
            self.assertNotIn("smaller", group)
            self.assertIn(group["longer"], text)
        command = shlex.split(group["longer"])
        command = [str(self.root / "own") if before == "--output" else os.path.expanduser(word) for before, word in zip(["", *command], command)]
        done = subprocess.run([sys.executable, *command[1:], "--seconds", "20"], cwd=ROOT, capture_output=True, text=True)
        self.assertEqual(json.loads(done.stdout)["id"], self.keys[0], done.stderr)
        # Nothing of a part that is not ours is shown.
        self.assertNotIn("minimize", self.report(self.good, bad, "--counts-only")[1])
        # Whatever goes wrong there, the report still says what is worse.
        found, text = self.report(self.good, bad, "--other", "/bin/true", "--smaller", "9")
        self.assertIn("It was not cut down: `/bin/true: not an adapter`.", text)
        self.assertIn("1 worse", text)
        # Somebody who never answers takes the time of the pool, and not that of each group.
        worse = self.run_with("worse", c0="refuse", c1="wrong", c2="crash", c3="invalid", c4="refuse for another reason")
        mute = self.root / "mute"
        mute.write_text("#!/bin/sh\nsleep 300\n")
        mute.chmod(0o700)
        start = time.monotonic()
        found, text = self.report(self.good, worse, "--other", mute, "--smaller", "3")
        self.assertLess(time.monotonic() - start, 15)
        self.assertEqual(len(found["groups"]), 5)
        self.assertIn("5 worse", text)
        # No other kernel makes any of it.
        found, text = self.report(self.good, bad, "--other", self.adapter("none", c0="crash"), "--smaller", "20")
        self.assertIn("No simpler part fails like that and is right in another kernel", text)
        # A case that is gone cannot be run, and neither can one without a reference.
        groups = [dict(now=now, ids=[self.keys[0]]) for now in ("missing", "reference-invalid")]
        options = type("", (), dict(output=self.root / "none", smaller=9, other=[TOY]))
        changes.cut_down({}, groups, changes.Cases(self.suite, CLI), options)
        self.assertEqual([group.keys() for group in groups], [{"now", "ids"}] * 2)

    def test_a_dataset_without_a_manifest(self):
        self.suite = ROOT / "fixtures/deepcad/synthetic"
        ledgers = []
        for name, env in (("one", {}), ("two", dict(LUPABENCH_TOY_SKEW="0.5"))):
            command = [CLI, "run", "--corpus", self.suite, "--adapter", TOY, "--output", self.root / name]
            subprocess.run(command, check=True, capture_output=True, env={**os.environ, **env})
            ledgers.append(self.root / name / "ledger.json")
        found, text = self.report(*ledgers)
        # Its answers are only compared with a box, so there are no grades.
        self.assertFalse(found["graded"])
        self.assertTrue(found["worse"])
        self.assertIn("--corpus", found["groups"][0]["again"])
        self.assertTrue(found["groups"][0]["size"])
        row = json.loads(subprocess.check_output(["bash", "-c", found["groups"][0]["again"]]))
        self.assertEqual(row["id"], found["groups"][0]["ids"][0])
        # How small a part of it gets is told, and what is in it stays in the folder. An error can have some of it too.
        bad = self.root / "bad"
        bad.write_text(f"#!/bin/sh\nLUPABENCH_TOY_SKEW=0.5 exec {TOY}\n")
        bad.chmod(0o700)
        ledgers[1] = self.root / "bad-run/ledger.json"
        command = [CLI, "run", "--corpus", self.suite, "--adapter", bad, "--output", ledgers[1].parent]
        subprocess.run(command, check=True, capture_output=True)
        found, text = self.report(*ledgers, "--other", TOY, "--smaller", "20", adapter=bad)
        self.assertEqual(found["groups"][0]["smaller"]["steps"], ["new extrude"])
        self.assertRegex(text, r"\*\*Cut down to 1 step and \d curves\*\*, it still fails like that\. It is right in another build of toy")
        self.assertNotIn("extrude,", text)
        self.assertNotIn(": new extrude", text)
        found, text = self.report(*ledgers, "--other", "/bin/true", "--smaller", "20", adapter=bad)
        self.assertIn("/bin/true", found["groups"][0]["smaller"]["error"])
        self.assertIn("It was not cut down.\n", text)
        self.assertNotIn("/bin/true", text)

        # A run of one case says nothing about the others.
        command = [CLI, "run", "--corpus", self.suite, "--adapter", TOY, "--count", "1"]
        subprocess.run([*command, "--output", self.root / "few"], check=True, capture_output=True)
        few = self.root / "few/ledger.json"
        for before, after in ((few, ledgers[0]), (ledgers[0], few)):
            done = self.call(before, after)
            self.assertIn("did not select the same cases", done.stderr)
            self.assertNotEqual(done.returncode, 0)

    def test_requests_that_must_be_refused(self):
        self.suite, records = self.root / "impossible", []
        for i in range(200):
            group = f"refusal-apart-1-{i:08d}"
            key = next(k for s in range(99) if not intelligence.holdout(k := f"{group}-0-{s}"))
            records.append((key, suites.encode(refusals.case(key, group, "apart", 0))))
        suites.write_suite(self.suite, "refusal", "fixture", "Apache-2.0", records[:6])
        self.keys = [key for key, _ in records[:6]]
        found, _ = self.report("strict", self.run_with("none"))
        self.assertEqual(len(found["worse"]), 6)


class Speed(Runs):
    """Two adapters in turns on the same parts."""

    def measure(self, name, *words, status=0, count=6, **table):
        ledger = self.run_with(name, **table)
        command = [sys.executable, "-B", ROOT / "tools/speed.py", "--cli", CLI, "--rounds", "6"]
        command += ["--before", self.shared / "good", "--after", self.root / name]
        command += ["--count", str(count), "--output", self.root / "speed"]
        command += ["--pool", "blocks", self.suite, self.good, ledger, *words]
        done = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(done.returncode, status, done.stdout + done.stderr)
        self.said = done.stderr
        report = self.root / "speed/speed.json"
        return json.loads(report.read_text()) if report.exists() else None, done.stdout

    def all(self, does):
        return {f"c{i}": does for i in range(len(self.keys))}

    def test_a_planted_slowdown_and_extra_memory_fail(self):
        found, text = self.measure("slow", status=1, **self.all("slow"))
        self.assertIn("**slower** in all; **slower** with up to 6 faces.", text)
        self.assertEqual((found["cases"], found["rounds"], len(found["slower"])), (6, 6, 6))
        self.assertEqual(speed.worse(found), [("all", "slower"), ("up to 6", "slower")])
        found, text = self.measure("large", status=1, **self.all("large"))
        self.assertIn(("all", "more memory"), speed.worse(found))
        # The memory of the adapter, and not that of the program that measures it.
        memory = found["groups"][0]["memory"]["each"]
        self.assertGreater(memory[1][0], 100 << 10)
        self.assertLess(memory[0][0], 60 << 10)
        # The kernel's own time stands beside it, if it gives one.
        self.assertEqual(found["groups"][0]["own"], [0, None])
        self.assertIn("| not given |", text)

    def test_a_build_compared_with_itself_never_fails(self):
        ledger = self.root / "toy/ledger.json"
        command = [CLI, "run", "--suite", self.suite, "--adapter", TOY, "--output", ledger.parent]
        subprocess.run(command, check=True, capture_output=True)

        def once(i):
            command = [sys.executable, "-B", ROOT / "tools/speed.py", "--cli", CLI, "--before", TOY, "--after", TOY]
            command += ["--count", "10", "--output", self.root / f"speed-{i}", "--pool", "blocks", self.suite, ledger, ledger]
            return subprocess.run(command, capture_output=True, text=True)

        # Two at a time disturb each other, as on a busy machine.
        with ThreadPoolExecutor(2) as pool:
            for done in pool.map(once, range(20)):
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertIn("no group is ", done.stdout)

    def test_only_the_builds_of_the_two_runs_are_timed(self):
        command = [sys.executable, "-B", ROOT / "tools/speed.py", "--cli", CLI]
        command += ["--before", self.shared / "good", "--after", TOY, "--output", self.root / "speed"]
        command += ["--pool", "blocks", self.suite, self.good, self.run_with("bad")]
        done = subprocess.run(command, capture_output=True, text=True)
        self.assertIn("is not the one that made", done.stderr)
        self.assertEqual(done.returncode, 2)

    def test_only_parts_that_both_get_right_are_timed(self):
        table = self.all("refuse") | dict(c1=None, c2=None)
        found, _ = self.measure("bad", **table)
        self.assertEqual(sorted(x["id"] for x in found["measurements"]), sorted(self.keys[1:3]))
        # Without any part nobody knows, and that is no pass.
        found, text = self.measure("none", status=2, **self.all("crash"))
        self.assertEqual(found["cases"], 0)
        self.assertIn("Not measured", text)
        # A gate that asks for the whole sample does not pass with less.
        self.measure("few", "--whole", status=2, **table)
        self.assertIn("only 2 parts right, and the sample has 6", self.said)

    def test_a_request_that_is_not_answered_has_no_time(self):
        def usage(text, *status):
            path = self.root / "adapter"
            path.write_text("#!/bin/sh\n" + text)
            path.chmod(0o700)
            return speed.usage(path, "/dev/null", self.root, *status)

        done = usage("""echo '{"status": "ok", "body": {"volume": 1, "ms": 2.5}}'""")
        self.assertEqual(done["own"], 0.0025)
        self.assertEqual(usage("""echo '{"status": "hello"}'""", "hello")["own"], None)
        for status, body in (("hello", None), ("ok", None), ("ok", {}), ("ok", dict(volume=None)), ("refused", None)):
            answer = json.dumps(dict(status=status, body=body))
            with self.subTest(answer), self.assertRaisesRegex(ValueError, "failed on a case"):
                usage(f"echo '{answer}'")
        with self.assertRaisesRegex(ValueError, "failed on a case"):
            usage("""echo '{"status": "ok", "body": {"volume": 1}}'; exit 3""")
        # Whatever goes wrong is no slower build: that is status 1.
        self.measure("late", status=2, **self.all("late"))
        self.assertIn("AttributeError", self.said)
        # A start that takes too long counts too, even if the rest is quick.
        with patch.object(speed, "SECONDS", 0.5), patch.object(subprocess, "Popen", self.slowly):
            with self.assertRaisesRegex(speed.Slow, "took more than 0.5 s"):
                usage("""echo '{"status": "ok", "body": {"volume": 1}}'""")

    @staticmethod
    def slowly(*args, start=subprocess.Popen, **options):
        child = start(*args, **options)
        time.sleep(0.6)
        return child

    def test_a_request_is_stopped_with_all_that_it_started(self):
        path, pid = self.root / "adapter", self.root / "pid"
        path.write_text(f"#!/bin/sh\nsleep 60 & echo $! > {pid}; wait\n")
        path.chmod(0o700)

        def interrupted(*_):
            time.sleep(0.5)
            raise KeyboardInterrupt

        for name, what, instead, error in (
            ("it hangs", (speed, "SECONDS"), 0.5, speed.Slow),
            ("its time was over before its start was", (subprocess, "Popen"), self.slowly, speed.Slow),
            ("something else went wrong", (speed, "ends"), interrupted, KeyboardInterrupt),
        ):
            with self.subTest(name), patch.object(speed, "SECONDS", 0.5), patch.object(*what, instead):
                with self.assertRaises(error):
                    speed.usage(path, "/dev/null", self.root)
                stat = Path("/proc") / pid.read_text().strip() / "stat"
                for _ in range(100):
                    try:
                        if stat.read_text().rpartition(")")[2].split()[0] == "Z":
                            break
                    except (FileNotFoundError, ProcessLookupError):  # It has just ended.
                        break
                    time.sleep(0.05)
                else:
                    self.fail("it still runs")
                pid.unlink()

    def test_a_program_with_many_open_files_can_wait(self):
        """select() knows no file with a number above 1,023."""
        limits = resource.getrlimit(resource.RLIMIT_NOFILE)
        resource.setrlimit(resource.RLIMIT_NOFILE, (min(4096, limits[1]), limits[1]))
        self.addCleanup(resource.setrlimit, resource.RLIMIT_NOFILE, limits)
        with open("/dev/null") as file:
            many = [os.dup(file.fileno()) for _ in range(1100)]
        try:
            child = subprocess.Popen(["sleep", "0.2"])
            self.assertFalse(speed.ends(child.pid, time.perf_counter() + 0.01))
            self.assertTrue(speed.ends(child.pid, time.perf_counter() + 20))
            child.wait()
        finally:
            for one in many:
                os.close(one)

    def test_only_right_parts_are_timed(self):
        def row(key, verdict, **more):
            return dict(id=key, verdict=verdict, result=dict(fev=[6, 12, 8])) | more

        rows = [
            row("right", "match", grade="right"),
            # Other faces for the same shape.
            row("split", "match-loose", grade="right"),
            # Its finer mesh shows a small difference, or a test point a wrong part.
            row("close", "match", grade="close"),
            row("wrong", "match", grade="wrong"),
            row("loose", "match-loose", grade="close"),
            row("old", "match"),
            row("older", "match-loose"),
            row("must", "match", grade="right", must_refuse="x"),
        ]
        with patch.object(speed, "read_dev", lambda _: (dict(rows=rows), "")):
            self.assertEqual([*speed.right("ledger")], ["right", "split", "old"])

    def test_the_sample_is_spread_over_sizes_and_pools(self):
        # Many small parts, a few large ones, and one pool with no more than five.
        found = dict(
            a={f"a{i}": 6 for i in range(500)} | {f"A{i}": 101 for i in range(7)},
            b={f"b{i}": 1 for i in range(5)} | {f"B{i}": 7 for i in range(300)} | {f"C{i}": 100 for i in range(300)},
        )
        with patch.object(speed, "right", found.get):
            pools = [(name, None, name, name) for name in found]
            chosen = speed.sample(pools, 100)
            self.assertEqual(chosen, speed.sample(pools, 100))
            self.assertEqual(speed.sample(pools, 40), chosen[:40])
            self.assertEqual(len(speed.sample(pools, 10**4)), 1112)
        count = Counter((pool, faces) for pool, _, faces in chosen)
        self.assertEqual(count, {("a", 6): 26, ("b", 1): 5, ("b", 7): 31, ("b", 100): 31, ("a", 101): 7})

    def measured(self, slow=lambda faces, r: 1, rounds=9, parts=(6,) * 40 + (20,) * 40 + (200,) * 3, key="wall"):
        """The summary of made-up measurements. The later build takes `slow` times as long."""
        noise = random.Random(1)

        def run(faces, times):
            rest = {name: noise.gauss(1, 0.02) * faces for name in (*speed.MEASURES, "own")}
            return rest | {key: rest[key] * times}

        data = [
            ([run(f, 1) for _ in range(rounds)], [run(f, slow(f, r)) for r in range(rounds)]) for f in parts
        ]
        chosen = [("pool", f"part-{i}", faces) for i, faces in enumerate(parts)]
        groups = speed.summary(chosen, data)
        start = data[0]
        programs = [dict(bytes=1, gzip=1)] * 2
        report = dict(groups=groups, cases=len(parts), rounds=rounds, slower=[], start=start, programs=programs)
        return speed.worse(report), speed.markdown(report)

    def test_a_group_fails_when_the_whole_interval_is_above_the_limit(self):
        small, large = ("up to 6", "slower"), ("over 100", "slower")
        for name, slow, failed, text in (
            ("the same", lambda f, r: 1, [], "no group is worse"),
            # All together are only 5% slower, or not even 1%.
            ("large parts", lambda f, r: 1.2 if f == 200 else 1, [large], "**slower** with over 100 faces"),
            ("small parts", lambda f, r: 1.2 if f == 6 else 1, [small], "**slower** with up to 6 faces"),
            ("everything", lambda f, r: 1.15, None, "**slower** in all; "),
            ("under the limit", lambda f, r: 1.07, [], "no group is worse"),
            ("on the limit", lambda f, r: 1.10, [], "for some it cannot tell"),
            ("faster", lambda f, r: 0.8, [], "| **faster** |"),
            # A slow moment in one round, and one in which every round is another story.
            ("one bad round", lambda f, r: 3 if r == 4 else 1, [], "no group is worse"),
            ("noise", lambda f, r: 1.6 if r % 2 else 0.9, [], "| Cannot tell |"),
        ):
            with self.subTest(name):
                found, said = self.measured(slow)
                if failed is None:
                    self.assertEqual(len(found), 4)
                else:
                    self.assertEqual([x for x in found if x[0] != "all" or not failed], failed)
                self.assertIn(text, said)
        # One bad round does not hide a real change either.
        self.assertEqual(len(self.measured(lambda f, r: 0.5 if r == 4 else 1.2)[0]), 4)
        self.assertIn(("over 100", "more memory"), self.measured(lambda f, r: 1.2, key="memory")[0])
        # A kernel that works on more cores at once.
        self.assertEqual(self.measured(lambda f, r: 2, key="cpu")[0], [])

    def test_a_single_part_is_named_when_every_round_is_slower(self):
        def found(before, after):
            rounds = [[dict(wall=x) for x in side] for side in (before, after)]
            return bool(speed.slower([("pool", "part", 6)], [rounds]))

        self.assertTrue(found([0.1] * 6, [0.126] * 6))
        self.assertFalse(found([0.1] * 6, [0.124] * 6))
        # One slow moment before, or a fast one after, and nobody knows.
        self.assertFalse(found([0.1] * 5 + [0.2], [0.2] * 6))
        self.assertFalse(found([0.1] * 6, [0.2] * 5 + [0.1]))
        # Twice as long, and still too little to matter.
        self.assertFalse(found([0.004] * 6, [0.008] * 6))
        # The worst comes first.
        data = [([dict(wall=1)], [dict(wall=x)]) for x in (2, 4, 1, 3)]
        order = speed.slower([("pool", f"part-{i}", 6) for i in range(4)], data)
        self.assertEqual([(x["id"], x["before"], x["after"]) for x in order], [("part-1", 1, 4), ("part-3", 1, 3), ("part-0", 1, 2)])

    def test_the_interval_holds_the_true_change_19_times_in_20(self):
        dice = random.Random(1)
        self.assertEqual([speed.outside(n) for n in (6, 8, 9, 11, 12, 20)], [0, 0, 1, 1, 2, 5])
        with self.assertRaises(ValueError):
            speed.outside(5)
        for name, noise in (
            ("even", lambda: dice.gauss(0, 0.05)),
            ("rare slow moments", lambda: dice.gauss(0, 0.01) + (dice.random() < 0.1) * dice.choice((-1, 1)) * 0.5),
        ):
            for rounds in (6, 9, 12):
                held = 0
                for _ in range(2000):
                    after = [1.1 * math.exp(noise()) for _ in range(rounds)]
                    found = speed.change([1] * rounds, after)
                    held += found["low"] <= 0.1 <= found["high"]
                with self.subTest(noise=name, rounds=rounds):
                    self.assertGreater(held / 2000, 0.95)

    def test_exactly_the_limit_is_not_above_it(self):
        self.assertGreater(110 / 100 - 1, speed.LIMIT)
        self.assertEqual(speed.change([100] * 9, [110] * 9), dict(change=0.1, low=0.1, high=0.1))
        self.assertEqual(speed.say(0.1, 0.1), "The same")

    def test_what_an_interval_allows_to_say(self):
        for low, high, said in (
            (0.11, 0.3, "**slower**"),
            (-0.3, -0.11, "**faster**"),
            (-0.09, 0.09, "The same"),
            (0.05, 0.2, "Cannot tell"),
            (-0.2, 0.2, "Cannot tell"),
            (-0.2, 0.05, "Not slower"),
        ):
            self.assertEqual(speed.say(low, high), said)


if __name__ == "__main__":
    unittest.main()
