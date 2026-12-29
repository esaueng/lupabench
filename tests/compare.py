"""The comparison of kernels: one reference for all, disputed files, and totals that fit the ledgers."""

import argparse
from collections import Counter
from concurrent.futures import ThreadPoolExecutor, TimeoutError as NotYet
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import random
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import abc_files
import compare
import kernel
import speed
import suites
from intelligence import holdout

CLI = Path(sys.argv[1]).resolve()
TOY = Path(sys.argv[2]).resolve()
sys.argv = sys.argv[:1]

# A kernel by any name, with a mistake for each case that its table names. It builds a history like
# the toy kernel, and finds the history of a file in a table, because it cannot read STEP.
ADAPTER = '''#!{python}
import json, os, subprocess, sys
name, does, histories = {name!r}, json.loads({does!r}), json.loads({histories!r})
asked = json.load(sys.stdin)
key = asked.get("id")
with open({log!r}, "a") as log:
    log.write(json.dumps([name, asked["op"], key]) + "\\n")
if asked["op"] == "hello":
    print(json.dumps(dict(protocol="lupabench/1", status="hello", kernel=name, version="1.0")))
    sys.exit()
wrong = does.get(key, "")
if wrong == "crash":
    sys.exit(3)
if wrong == "refuse":
    print(json.dumps(dict(protocol="lupabench/1", status="refused", stage="boolean", reason="SECRET")))
    sys.exit()
if wrong == "unsupported":
    print(json.dumps(dict(protocol="lupabench/1", status="unsupported", feature="this", reason="SECRET")))
    sys.exit()
if asked["op"] == "reference":
    asked = dict(protocol="lupabench/1", op="replay", id=key, history=histories[key], options=asked["options"])
skew = wrong.partition(" ")[2] or "0"
env = dict(os.environ, LUPABENCH_TOY_SKEW=skew)
if wrong.startswith("corner"):
    # Cut off one corner or another: the same volume, area and box, and not the same part.
    [placed] = asked["history"]["features"][0]["profiles"]
    outer = placed["profile"]["outer"]
    points = [s["start"] for s in outer["segments"]]
    k = int(skew)
    a, b, c = points[k - 1], points[k], points[(k + 1) % 4]
    points[k : k + 1] = [[(x + y) / 2 for x, y in zip(b, near)] for near in (a, c)]
    outer["segments"] = [dict(type="line", start=x, end=y) for x, y in zip(points, points[1:] + points[:1])]
    env["LUPABENCH_TOY_SKEW"] = "0"
answer = json.loads(subprocess.check_output([{toy!r}], input=json.dumps(asked).encode(), env=env))
if wrong.startswith("invalid"):
    answer["body"].update(valid=False, invalid_reason="SECRET")
print(json.dumps(answer))
'''


class Run(unittest.TestCase):
    """Whole comparisons of made-up kernels, one of which is related to the reader."""

    @classmethod
    def setUpClass(cls):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent)
        cls.addClassCleanup(temp.cleanup)
        cls.root = root = Path(temp.name)
        blocks = [
            (key, data) for key, data in suites.generated("precision", 60, 1, "block") if not holdout(key)
        ][:20]
        suites.write_suite(root / "cases/precision", "precision", "test", "Apache-2.0", blocks)
        cls.blocks = [key for key, _ in blocks]
        # Files: the histories in one folder and the STEP files, which say nothing here, in another.
        cls.histories, files = {}, []
        for i, (_, data) in enumerate(blocks):
            case = json.loads(data)
            key = f"0000/{i:08d}"
            if holdout(key):
                continue
            files.append(key)
            cls.histories[key] = case["history"] = case["history"] | dict(id=key)
            path = root / "cases/abc/cases" / f"{key}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(suites.encode({k: case[k] for k in ("format", "history")}))
            step = root / "cases/abc/steps" / key / "part.step"
            step.parent.mkdir(parents=True)
            step.write_text("ISO-10303-21;")
        cls.files = files
        parts = [(f"step-{i}", b"%d" % i) for i in range(40) if not holdout(f"step-{i}")][:12]
        suites.write_suite(root / "cases/arcade", "external", "test", "Apache-2.0", parts)
        cls.imports = [key for key, _ in parts]
        for key, (_, data) in zip(cls.imports, blocks):
            cls.histories[key] = json.loads(data)["history"] | dict(id=key)

    def adapter(self, name, does=None, file=None):
        path = self.root / (file or name.replace(" ", "-"))
        path.write_text(
            ADAPTER.format(
                python=sys.executable,
                name=name,
                does=json.dumps(does or {}),
                histories=json.dumps(self.histories),
                log=str(self.root / "log"),
                toy=str(TOY),
            )
        )
        path.chmod(0o700)
        return path

    def asked(self):
        log = self.root / "log"
        lines = [json.loads(line) for line in log.read_text().splitlines()] if log.exists() else []
        log.unlink(missing_ok=True)
        return [x for x in lines if x[1] != "hello"]

    def compare(self, output, kernels, *words, pools=("precision", "abc", "arcade"), reader=None, said=None):
        """The report and the text of a comparison."""
        self.asked()
        command = ["compare", "--cli", CLI, "--cases", self.root / "cases"]
        if any(compare.POOLS[p].answer == compare.PART for p in pools):
            command += ["--reader", reader or self.adapter("OCCT reference")]
        command += ["--output", self.root / output, "--day", "2026-01-02", "--pools", *pools, "--parts", "0", *words]
        for name, path in kernels.items():
            command += ["--kernel", name, path, "https://example.com", "0" * 40]
        known = {k: v._replace(options=()) for k, v in compare.POOLS.items()}
        text = io.StringIO()
        with (
            patch.object(sys, "argv", [*map(str, command)]),
            patch.object(compare, "POOLS", known),
            contextlib.redirect_stdout(text),
            contextlib.redirect_stderr(said or io.StringIO()),
        ):
            compare.main()
        path = max((self.root / output).glob("2026-01-02-*/comparison.json"), key=lambda p: p.stat().st_mtime_ns)
        return json.loads(path.read_bytes()), text.getvalue()

    def ledger(self, output, name, pool):
        [path] = (self.root / output).glob(f"{name}-*/{pool}*/ledger.json")
        return json.loads(path.read_bytes())

    def test_one_table_for_all_kernels(self):
        b, f, i = self.blocks, self.files, self.imports
        kernels = dict(
            alpha=self.adapter(
                "Alpha",
                {b[0]: "longer 7", b[1]: "crash", b[2]: "invalid", b[3]: "refuse", b[4]: "unsupported"}
                | {b[5]: "invalid 7"}
                | {f[0]: "corner 1", f[1]: "longer 7", f[2]: "corner 1", f[3]: "refuse", f[6]: "longer 7"}
                | {i[0]: "longer 7", i[1]: "longer 7"},
            ),
            beta=self.adapter(
                "Beta",
                {b[0]: "longer 7", i[0]: "longer 7", i[2]: "refuse"}
                | {f[0]: "corner 1", f[1]: "longer 5", f[6]: "longer 7"},
            ),
            occt=self.adapter("Open CASCADE", {f[2]: "corner 1", f[4]: "crash"}),
        )
        reader = self.adapter("OCCT reference", {f[5]: "refuse", i[3]: "crash"})
        report, text = self.compare("table", kernels, reader=reader)
        pools = {p["pool"]: p for p in report["pools"]}

        first = pools["precision"]
        self.assertEqual((first["cases"], first["scored"], first["disputed"], first["unranked"]), (20, 20, [], []))
        self.assertEqual(
            {k: v for k, v in first["kernels"]["alpha"]["outcomes"].items() if v},
            dict(right=14, wrong=1, invalid=2, refused=1, unsupported=1, crash=1),
        )
        # One of the two parts that the kernel calls invalid has the right shape.
        self.assertEqual([k["invalid_but_right"] for k in first["kernels"].values()], [1, 0, 0])
        self.assertIn("| – of these, right in shape | 1 | 0 | 0 |", text)
        # A formula knows the answer, whoever agrees on another one.
        self.assertEqual(first["kernels"]["beta"]["outcomes"]["wrong"], 1)
        differ = {tuple(d["outcomes"].values()): sorted(d["ids"]) for d in first["differ"]}
        self.assertEqual(
            differ,
            {
                ("wrong", "wrong", "right"): [b[0]],
                ("crash", "right", "right"): [b[1]],
                ("invalid", "right", "right"): sorted([b[2], b[5]]),
                ("refused", "right", "right"): [b[3]],
                ("unsupported", "right", "right"): [b[4]],
            },
        )
        self.assertEqual(first["best"], dict(right=1.0, kernels=["occt"]))
        self.assertIn("the set is a guard", text)

        # Two unrelated kernels made the same other part: 0 with beta, and 2 with occt. In 6 the box of
        # their part contradicts the history, so there both are wrong.
        found = pools["abc"]
        self.assertEqual(sorted(found["disputed"]), sorted([f[0], f[2]]))
        self.assertEqual(found["unusable"], [f[5]])
        self.assertEqual(found["scored"], len(f) - 3)
        self.assertEqual(found["kernels"]["beta"]["outcomes"]["wrong"], 2)
        self.assertEqual(found["without"], dict(alpha=2, beta=1, occt=1))
        self.assertEqual((found["unranked"], found["best"]["kernels"]), (["occt"], ["beta"]))

        # The kernel of the reader is not run on files, and another reader is not needed.
        files = pools["arcade"]
        self.assertEqual([*files["kernels"]], ["alpha", "beta"])
        self.assertEqual((files["disputed"], files["unusable"], files["scored"]), ([i[0]], [i[3]], 10))

        for pool, p in pools.items():
            for name, k in p["kernels"].items():
                rows = self.ledger("table", name, pool)["rows"]
                self.assertEqual(k["ledger"]["verdicts"], Counter(r["verdict"] for r in rows))
                counted = sum(k["outcomes"].values()) + len(p["unusable"]) + len(p["disputed"])
                self.assertEqual(counted, len(rows))
        # Nothing of a found file, and no text of a kernel.
        self.assertNotRegex(text, r"0000/|step-\d|SECRET")
        self.assertIn(f"`{b[0]}`", text)

    def test_the_same_numbers_do_not_make_the_same_part(self):
        f, i = self.files, self.imports
        kernels = dict(
            alpha=self.adapter("Alpha", {f[0]: "corner 0", f[1]: "corner 1", i[0]: "corner 0", i[1]: "corner 1"}),
            beta=self.adapter("Beta", {f[0]: "corner 2", f[1]: "corner 1", i[0]: "corner 2", i[1]: "corner 1"}),
            gamma=self.adapter("Gamma"),
        )
        report, text = self.compare("corners", kernels, pools=("abc", "arcade"))
        for pool, keys in zip(report["pools"], (f, i)):
            rows = [{r["id"]: r for r in self.ledger("corners", n, pool["pool"])["rows"]}[keys[0]] for n in ("alpha", "beta")]
            self.assertTrue(compare.alike_in_numbers(*(r["result"] for r in rows)))
            self.assertEqual(pool["disputed"], [keys[1]])
            self.assertEqual({n: k["outcomes"]["wrong"] for n, k in pool["kernels"].items()}, dict(alpha=1, beta=1, gamma=0))
            self.assertEqual(pool["kernels"]["gamma"]["outcomes"]["right"], pool["scored"])
        # Nobody is asked twice about that either.
        self.assertEqual(self.compare("corners", kernels, pools=("abc", "arcade"))[0], report)
        self.assertEqual(self.asked(), [])
        # The same programs under other names are as much of one opinion.
        for home in [*self.root.glob("corners/*-*/")]:
            if home.name.partition("-")[0] in kernels:
                shutil.copytree(home, home.with_name(f"new-{home.name}"))
        renamed = {f"new-{name}": path for name, path in kernels.items()}
        for pool, keys in zip(self.compare("corners", renamed, pools=("abc", "arcade"))[0]["pools"], (f, i)):
            self.assertEqual(pool["disputed"], [keys[1]])

    def test_an_error_does_not_name_a_found_file(self):
        with self.assertRaisesRegex(ValueError, "^LupaBench could not repeat a case: status [0-9]+$"):
            words = ["--suite", self.root / "cases/arcade"]
            speed.requests(CLI, self.adapter("Alpha"), [("arcade", words)], [("arcade", "step-99", 0)], self.root / "none")
        command = [sys.executable, "-B", ROOT / "tools/compare.py", "--cli", CLI, "--cases", self.root / "cases"]
        command += ["--reader", self.adapter("OCCT reference"), "--output", self.root / "step-1", "--pools", "arcade"]
        gone = self.adapter("Alpha", file="step-2")
        gone.write_text("#!/bin/sh\nexit 7\n")
        done = subprocess.run([*command, "--kernel", "alpha", gone, "x", "0"], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stderr), (1, "compare: step-2 ended with status 7\n"))
        # A file that cannot be read, whoever runs this.
        cases = self.root / "unreadable"
        shutil.copytree(self.root / "cases/arcade", cases / "arcade")
        lost = cases / f"arcade/cases/{self.imports[0]}.step"
        lost.unlink()
        lost.symlink_to(lost)
        command += ["--cases", cases, "--kernel", "alpha", self.adapter("Alpha"), "x", "0"]
        done = subprocess.run(command, capture_output=True, text=True)
        self.assertEqual(done.returncode, 1)
        self.assertRegex(done.stderr, f"^compare: [A-Za-z ]+: {cases / 'arcade'}\n$")

    def test_only_numbers_of_the_messages_are_shown(self):
        log, said = self.root / "messages.log", io.StringIO()
        lines = ["lupabench: 5 cases, 2 jobs, kernel X", "lupabench: 2 / 5"]
        with contextlib.redirect_stderr(said):
            compare.quietly(["sh", "-c", 'printf "%s\\n" "$@" >&2', "-", *lines], log)
            self.assertFalse(log.exists())
            other = ["lupabench: invalid suite entry step", "lupabench: 5 cases, step-3", "lupabench: 4 / 5 step-4"]
            with self.assertRaisesRegex(ValueError, "^LupaBench ended with status 3: see "):
                compare.quietly(["sh", "-c", 'printf "%s\\n" "$@" >&2; exit 3', "-", *lines, *other], log)
        self.assertEqual(said.getvalue(), "lupabench: 2 / 5\n" * 2)
        self.assertEqual(log.read_text().splitlines(), [lines[0], *other])

    def test_a_changed_file_is_not_taken_for_the_old_one(self):
        kernels = dict(alpha=self.adapter("Alpha"), beta=self.adapter("Beta"))
        self.compare("manifest", kernels, pools=("precision", "arcade"))
        changed = self.root / "other-files"
        shutil.copytree(self.root / "cases", changed)
        # The list of the suite still has the old digests, so LupaBench refuses the file and names it.
        for pool, key, end in (("precision", self.blocks[0], "json"), ("arcade", self.imports[0], "step")):
            with (changed / pool / f"cases/{key}.{end}").open("ab") as file:
                file.write(b" ")
            said = io.StringIO()
            with self.assertRaisesRegex(ValueError, "^LupaBench ended with status 2: see ") as error:
                self.compare("manifest", kernels, "--cases", changed, pools=(pool,), said=said)
            log = Path(str(error.exception).partition(": see ")[2])
            self.assertIn(key, log.read_text())
            self.assertNotIn(key, str(error.exception) + said.getvalue())
        # A folder may be somewhere else.
        linked = self.root / "linked"
        (linked / "arcade").mkdir(parents=True)
        shutil.copy(changed / "arcade/manifest.json", linked / "arcade")
        names = []
        for behind in (self.root / "cases", changed):
            (linked / "arcade/cases").unlink(missing_ok=True)
            (linked / "arcade/cases").symlink_to(behind / "arcade/cases")
            compare.inputs.cache_clear()
            names.append(compare.named(argparse.Namespace(cases=linked, jobs=6), "arcade"))
        self.assertNotEqual(*names)
        self.assertEqual(names[0], compare.named(argparse.Namespace(cases=self.root / "cases", jobs=6), "arcade"))

    def test_a_held_out_case_is_never_read(self):
        # As the real one: a link to all histories, also those that are held out.
        histories = self.root / "histories/0000"
        histories.mkdir(parents=True)
        options = argparse.Namespace(cases=self.root / "with-links", jobs=6)
        (options.cases / "abc/cases").mkdir(parents=True)
        (options.cases / "abc/cases/0000").symlink_to(histories)
        keys = [f"{i:08d}" for i in range(60)]
        kept, held = ([k for k in keys if holdout(f"0000/{k}") == x] for x in (False, True))
        self.assertTrue(held)

        def name():
            compare.inputs.cache_clear()
            return compare.named(options, "abc")

        for key in kept:
            (histories / f"{key}.json").write_text("{}")
        first = name()
        for key in held:
            # Reading it would be an error.
            (histories / f"{key}.json").symlink_to(f"{key}.json")
        self.assertEqual(name(), first)
        (histories / f"{kept[0]}.json").write_text("[]")
        self.assertNotEqual(name(), first)

    def test_other_cases_or_settings_need_a_new_run(self):
        kernels = dict(alpha=self.adapter("Alpha"), beta=self.adapter("Beta"))
        pools = ("precision", "abc")
        self.compare("inputs", kernels, pools=pools)
        self.compare("inputs", kernels, pools=pools)
        self.assertEqual(self.asked(), [])
        changed = self.root / "changed"
        shutil.copytree(self.root / "cases", changed)
        step = changed / "abc/steps" / self.files[0] / "part.step"
        step.write_text(step.read_text() + "\n")
        shutil.rmtree(changed / "precision")
        blocks = [(k, d) for k, d in suites.generated("precision", 60, 2, "block") if not holdout(k)][:20]
        suites.write_suite(changed / "precision", "precision", "test", "Apache-2.0", blocks)
        self.compare("inputs", kernels, "--cases", changed, pools=pools)
        asked = self.asked()
        self.assertEqual({name for name, *_ in asked}, {"Alpha", "Beta", "OCCT reference"})
        self.assertLessEqual({key for key, _ in blocks}, {key for _, _, key in asked})
        self.assertEqual(len([*self.root.glob("inputs/alpha-*/*/ledger.json")]), 4)
        # Other limits too.
        options = argparse.Namespace(cases=self.root / "cases", jobs=6)
        name = compare.named(options, "precision")
        with patch.dict(compare.POOLS, precision=compare.POOLS["precision"]._replace(options=compare.LONG)):
            self.assertNotEqual(compare.named(options, "precision"), name)
        # Nor when a test kernel is asked for mistakes, or more or fewer cases compete for the time.
        names = [name]
        for more in (dict(LUPABENCH_A="1+LUPABENCH_B=2"), dict(LUPABENCH_A="1", LUPABENCH_B="2")):
            with patch.dict(os.environ, more):
                names.append(compare.named(options, "precision"))
        options.jobs = 3
        names.append(compare.named(options, "precision"))
        self.assertEqual(len({*names}), 4)

    def test_a_second_run_waits_for_the_first_and_uses_it(self):
        options = argparse.Namespace(cli=CLI, cases=self.root / "cases", jobs=2)
        adapter, later = self.adapter("Alpha"), []

        def once(check=None):
            return compare.run(options, "precision", adapter, None, self.root / "shared", check=check)

        def meanwhile():
            later.append(threads.submit(once))
            with self.assertRaises(NotYet):
                later[0].result(0.5)

        with ThreadPoolExecutor(1) as threads, contextlib.redirect_stderr(io.StringIO()):
            first = once(meanwhile)
            self.assertEqual(later[0].result(), first)
        self.assertEqual(sorted(key for *_, key in self.asked()), sorted(self.blocks))

    def test_a_run_that_does_not_count_leaves_nothing(self):
        options = argparse.Namespace(cli=CLI, cases=self.root / "cases", jobs=2)

        def refuse():
            raise ValueError("no")

        with contextlib.redirect_stderr(io.StringIO()):
            for _ in range(2):
                with self.assertRaisesRegex(ValueError, "no"):
                    compare.run(options, "precision", self.adapter("Alpha"), None, self.root / "bad", check=refuse)
            self.assertEqual(len(self.asked()), 2 * len(self.blocks))
            # Nor does a folder without its ledger count, such as half a copy.
            half = self.root / "bad" / compare.named(options, "precision", "")
            half.mkdir()
            self.assertTrue(compare.run(options, "precision", self.adapter("Alpha"), None, self.root / "bad").exists())
            self.assertEqual(len(self.asked()), len(self.blocks))

    def test_the_reader_is_asked_once_and_before_any_kernel(self):
        kernels = dict(alpha=self.adapter("Alpha"), beta=self.adapter("Beta"))
        first, _ = self.compare("once", kernels, pools=("abc", "arcade"))
        asked = self.asked()
        who = [name for name, *_ in asked]
        reading = who.count("OCCT reference")
        self.assertEqual(who[:reading], ["OCCT reference"] * reading)
        self.assertEqual({key for name, _, key in asked[:reading]}, {*self.files, *self.imports})
        # What is there is used again, also for a kernel that comes later.
        again, _ = self.compare("once", kernels, pools=("abc", "arcade"))
        self.assertEqual((self.asked(), again), ([], first))
        self.compare("once", dict(gamma=self.adapter("Gamma")), pools=("abc",))
        self.assertEqual({name for name, *_ in self.asked()}, {"Gamma"})
        # Nobody may change it afterwards.
        kept = next((self.root / "once/references").glob("abc-*/reader/0000_*"))
        kept.write_bytes(b"")
        with self.assertRaisesRegex(ValueError, "have changed"):
            self.compare("once", kernels, pools=("abc",))

    def test_speed_is_measured_on_parts_that_all_get_right(self):
        kernels = dict(alpha=self.adapter("Alpha", {self.blocks[0]: "refuse"}), beta=self.adapter("Beta"))
        kernels["slow"] = self.adapter("Slow")
        code = kernels["slow"].read_text()
        kernels["slow"].write_text(code.replace("wrong = does", "import time; time.sleep(0.4)\nwrong = does"))
        report, text = self.compare("speed", kernels, "--parts", "4", "--rounds", "6", pools=("precision", "abc"))
        found = report["speed"]
        self.assertEqual(Counter(m["pool"] for m in found["measurements"]), dict(precision=2, abc=2))
        self.assertEqual({len(runs) for m in found["measurements"] for runs in m["kernels"].values()}, {6})
        total = found["groups"][0]["kernels"]
        self.assertGreater(total["slow"]["wall"]["more"]["low"], 1)
        self.assertIn(0, [x["wall"]["more"]["change"] for x in total.values()])
        self.assertIn("| all | 4 | alpha |", text)
        self.assertNotIn("0000/", text)


def row(key, grade="wrong", volume=100.0, area=130.0, shift=0.0, **other):
    box = dict(min=[shift, 0.0, 0.0], max=[shift + 3.0, 4.0, 12.0])
    result = dict(volume=volume, area=area, bbox=box)
    verdict = dict(right="match", close="match-loose").get(grade, "mismatch")
    return dict(id=key, verdict=verdict, grade=grade, result=result) | other


class Rules(unittest.TestCase):
    def suspects(self, *rows, family=None):
        names = [f"k{i}" for i in range(len(rows))]
        ledgers = {n: dict(rows=[r]) for n, r in zip(names, rows)}
        return compare.suspects(ledgers, family or {n: n for n in names})

    def test_what_may_be_the_same_part(self):
        self.assertEqual(self.suspects(row("a"), row("a")), [("a", "k0", "k1")])
        self.assertEqual(self.suspects(row("a"), row("a", "right"), row("a", volume=100 + 9e-5)), [("a", "k0", "k2")])
        for text, other in (
            ("another volume", row("a", volume=100 + 2e-4)),
            ("another area", row("a", area=130 + 2e-4)),
            ("another place", row("a", shift=2e-5)),
            ("nearly the reference", row("a", "close")),
            ("no valid part", row("a", "invalid")),
            ("none at all", dict(id="a", verdict="refused")),
        ):
            with self.subTest(text):
                self.assertEqual(self.suspects(row("a"), other), [])
        # Two builds of one kernel are one witness.
        self.assertEqual(self.suspects(row("a"), row("a"), family=dict(k0="x", k1="x")), [])

    def test_leaving_a_kernel_out_changes_no_grade(self):
        rng = random.Random(1)
        names = ["a", "b", "c", "d"]
        family = dict(a="a", b="b", c="c", d="c")

        def some(key):
            grade = rng.choice(["right", "close", "wrong", "wrong", "wrong", "invalid"])
            return row(key, grade, volume=rng.choice([100.0, 100.0, 100.00009, 101.0]))

        ledgers = {n: dict(rows=[some(f"{i}") for i in range(400)]) for n in names}
        same = compare.suspects(ledgers, family)
        scored, _, open_ = compare.settle(ledgers, same, True)
        self.assertGreater(len(open_), 50)
        for gone in names:
            left = {n: x for n, x in ledgers.items() if n != gone}
            fewer, _, still = compare.settle(left, same, True)
            self.assertEqual(compare.settle(left, compare.suspects(left, family), True)[2], still)
            self.assertLessEqual({*still}, {*open_})
            for key, said in scored.items():
                self.assertEqual(fewer[key], {n: g for n, g in said.items() if n != gone})

    def test_what_a_case_counts_as(self):
        for verdict, more, wanted in (
            ("match", dict(grade="right"), "right"),
            # The verdict looks at the shape, and the grade also at the test points.
            ("match", dict(grade="wrong"), "wrong"),
            ("mismatch", dict(grade="invalid"), "invalid"),
            ("refused", dict(cause="history: no"), "refused"),
            ("unsupported-feature", dict(cause="kernel: loft"), "unsupported"),
            ("unsupported-feature", dict(cause="history: loft"), "unusable"),
            ("reference-invalid", {}, "unusable"),
            ("crash", {}, "crash"),
            ("timeout", {}, "timeout"),
        ):
            self.assertEqual(compare.outcome(dict(verdict=verdict) | more), wanted)

    def test_a_part_called_invalid_may_be_right_in_shape(self):
        for shape, fault, wanted in (
            ("match", None, True),
            ("match-loose", None, True),
            # Its own meshes show another shape than its numbers.
            ("match", "shape", False),
            ("match-loose", "undecided", False),
            ("mismatch", "shape", False),
            (None, "mesh", False),
        ):
            found = row("a", "invalid", comparison=dict(uncertified=shape)) | (dict(fault=fault) if fault else {})
            self.assertEqual(compare.shaped(found), wanted)

    def test_kernels_with_other_settings_are_refused(self):
        run = dict(kernel="a", build="1", seed=1, experiment=dict(timeout_ms=60_000, reader_digest="r"))
        good = dict(run=run, rows=[row("a"), dict(id="b", verdict="reference-invalid")])
        for text, change in (
            ("other settings", lambda d: d["run"]["experiment"].update(timeout_ms=1)),
            ("another reference", lambda d: d["run"]["experiment"].update(reader_digest="s")),
            ("other cases", lambda d: d["rows"].pop()),
        ):
            with self.subTest(text), self.assertRaisesRegex(ValueError, text):
                other = copy.deepcopy(good)
                change(other)
                compare.alike(dict(a=good, b=other), None)
        other = copy.deepcopy(good)
        other["run"].update(kernel="b", build="2")
        compare.alike(dict(a=good, b=other), good)
        for ledger in (good, other):
            ledger["rows"][1] = row("b")
        with self.assertRaisesRegex(ValueError, "list of files"):
            compare.alike(dict(a=good, b=other), dict(good, rows=[row("a"), dict(id="b", verdict="reference-invalid")]))
        # Nor may one of them have a reference that the others lack.
        half = dict(a=dict(rows=[row("a")]), b=dict(rows=[dict(id="a", verdict="reference-invalid")]))
        with self.assertRaisesRegex(ValueError, "^a case has no usable reference for some kernels only$"):
            compare.settle(half, (), True)
        # Every generated case has an answer.
        lost = dict(a=dict(rows=[dict(id="a", verdict="reference-invalid")]))
        with self.assertRaisesRegex(ValueError, "no usable reference"):
            compare.settle(lost, (), False)

    def test_a_guard_says_what_is_still_open(self):
        def pool(right, **families):
            return dict(best=dict(right=right, kernels=["a", "b"]), families=families)

        said = " ".join(compare.guard(pool(0.97, ring=dict(right=0.5, cases=8), cone=dict(right=1.0, cases=9))))
        self.assertIn("The best are a and b, with 97.0% right.", said)
        self.assertIn("Still open are ring (50% of 8).", said)
        self.assertNotIn("cone", said)
        self.assertNotIn("guard", " ".join(compare.guard(pool(0.95))))
        # Cut off like the shares in the tables.
        self.assertIn("with 96.3% right", compare.guard(pool(903 / 937))[0])
        self.assertEqual(compare.share(903, 937), "903 (96.3%)")

    def test_all_kernels_take_turns(self):
        order = []
        with patch.object(speed, "usage", lambda adapter, request: order.append(adapter) or adapter):
            data = speed.measure("abc", [("x",), ("y",)], 6)
        self.assertEqual(data, [tuple([k] * 6 for k in "abc")] * 2)
        threes = ["".join(order[i : i + 3]) for i in range(0, len(order), 3)]
        self.assertEqual({k: {t[k] for t in threes} for k in range(3)}, {k: {*"abc"} for k in range(3)})
        self.assertEqual(Counter(threes), dict(abc=4, bca=4, cab=4))

    def test_the_command_knows_every_pool(self):
        shown = subprocess.run(
            [sys.executable, "-B", ROOT / "tools/kernel.py", "compare", "--pools", "none"], capture_output=True, text=True
        ).stderr
        self.assertEqual([w.strip("'") for w in shown.split("choose from ")[1].strip(" )\n").split(", ")], [*compare.POOLS])
        self.assertEqual({p for p in compare.POOLS if compare.POOLS[p].answer == compare.PART}, {*kernel.ABC, *kernel.IMPORTS})


class Found(unittest.TestCase):
    """The parts of ABC, unpacked by a stand-in for 7z."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.keys = [f"{i:08d}" for i in range(40)]
        for key in self.keys:
            path = self.root / "corpora/deepcad/data/cad_json/0000" / f"{key}.json"
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(key)
        self.dev = [k for k in self.keys if not holdout(f"0000/{k}")]
        self.assertLess(len(self.dev), 40)
        # The archive is a list of names here.
        self.archive = self.root / "corpora/abc/step/abc_0000_step_v00.7z"
        self.archive.parent.mkdir(parents=True)
        self.members = [f"{k}/{k}_x_step_000.step" for k in (*self.keys, "99999999")]
        self.pack(self.members)
        seven = self.root / "bin/7z"
        seven.parent.mkdir()
        seven.write_text(
            f"#!{sys.executable}\n"
            "import pathlib, sys\n"
            "if sys.argv[1] == 'l':\n"
            "    print(''.join(f'Path = {n}\\nSize = 1\\n\\n' for n in open(sys.argv[-1]).read().split()))\n"
            "else:\n"
            "    out = pathlib.Path(sys.argv[3][2:])\n"
            "    for name in open(sys.argv[-1][1:]).read().split():\n"
            "        (out / name).parent.mkdir(exist_ok=True)\n"
            "        (out / name).write_text(name)\n"
        )
        seven.chmod(0o700)
        path = patch.dict("os.environ", PATH=f"{seven.parent}:/usr/bin:/bin")
        path.start()
        self.addCleanup(path.stop)

    def pack(self, members):
        self.archive.write_text("\n".join(members))
        chunks = patch.object(abc_files, "CHUNKS", {"0000": (1, abc_files.sha(self.archive))})
        chunks.start()
        self.addCleanup(chunks.stop)

    def test_only_development_parts_are_unpacked(self):
        cache = self.root / "cache"
        cache.mkdir()
        abc_files.prepare(self.root / "corpora", cache)
        self.assertEqual(sorted(p.name for p in (cache / "abc/steps/0000").iterdir()), self.dev)
        self.assertEqual((cache / "abc/cases/0000/00000001.json").read_text(), "00000001")
        listed = (cache / "abc/files.sha256").read_text().splitlines()
        self.assertEqual(len(listed), 2 * len(self.dev))
        subprocess.run(["sha256sum", "--check", "--quiet", "files.sha256"], cwd=cache / "abc", check=True)
        suite = json.loads((cache / "abc-files/manifest.json").read_bytes())
        self.assertEqual((suite["suite"], len(suite["entries"])), ("external", len(self.dev)))
        self.assertEqual(sorted(p.name for p in cache.iterdir()), ["abc", "abc-files"])

    def test_another_archive_is_refused(self):
        cache = self.root / "cache"
        cache.mkdir()
        for text, members in (("lacks parts", self.members[1:]), ("some twice", self.members * 2)):
            self.pack(members)
            with self.assertRaisesRegex(ValueError, "lacks parts, or has some twice"):
                abc_files.prepare(self.root / "corpora", cache)
        self.archive.write_text("other")
        with self.assertRaisesRegex(ValueError, "not the pinned archive"):
            abc_files.prepare(self.root / "corpora", cache)
        self.assertEqual([*cache.iterdir()], [])


if __name__ == "__main__":
    unittest.main()
