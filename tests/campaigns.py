"""Campaign integrity, proof of conversion, advisory isolation and optional OCCT checks."""

from collections import Counter, defaultdict
import contextlib
from contextlib import redirect_stdout
import errno
import hashlib
import io
import itertools
import json
import math
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import adjudicate
import assess
import campaign
import canonical
import corners
import crossings
import edits
import exchange
import features
import intelligence
import mistakes
import precision
import probes
import report
import richer
import sections
import shapes
import suites

CLI = Path(sys.argv[1]).resolve()
TOY = Path(sys.argv[2]).resolve()
OCCT = Path(sys.argv[3]).resolve() if len(sys.argv) > 3 else None
sys.argv = sys.argv[:1]


def script(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n" + text)
    path.chmod(0o700)


def pin(path, entries):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "".join(f"{hashlib.sha256(v).hexdigest()}  {k}\n" for k, v in entries.items())
    )


def version_3(key, group, family, variant):
    pools = (
        (suites.EDIT_FAMILIES, edits),
        (suites.CROSSING_FAMILIES, crossings),
        (suites.SHAPE_FAMILIES, shapes),
        (suites.CORNER_FAMILIES, corners),
    )
    tool = next((tool for families, tool in pools if family in families), richer)
    return tool.case(key, group, family, variant)


def few(records):
    """Without the parts whose many studs take minutes to mesh, and those that the judge's own test leaves out."""
    for key, data in records:
        doc = json.loads(data)
        if mistakes.copies(doc) <= mistakes.STUDS and not mistakes.left_out(doc):
            yield key, data


class Imports(unittest.TestCase):
    """tools/imports.sh with small pinned shards and a reader that records its input."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.cache = self.root / "cache"
        shutil.copytree(ROOT / "tools", self.root / "tools")
        shards = {
            f"{n}/{f}.parquet": f"{n}{f}".encode()
            for n in ("arcade", "zero")
            for f in "ab"
        }
        pin(self.root / "baselines" / "import-sources.sha256", shards)
        pin(
            self.root / "baselines" / "import-v1.sha256",
            {"arcade/manifest.json": b"pool\n", "zero/manifest.json": b"pool\n"},
        )
        for name, data in shards.items():
            path = self.cache / "sources" / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        # Called as: reader -B suites.py external --input IN ... --output OUT
        script(
            self.root / "target" / "import-venv" / "bin" / "python",
            f"(cd \"$5\" && find . ! -type d) | sort >> '{self.root}/read'\n"
            'for out; do :; done\nmkdir -p "$out"\necho "${POOL:-pool}" > "$out/manifest.json"\n',
        )

    def fetch(self, name, **env):
        """The call qualify.sh makes, with its relative paths."""
        done = subprocess.run(
            ["sh", "tools/imports.sh", "cache", name, "target/import-venv/bin/python"],
            cwd=self.root,
            capture_output=True,
            text=True,
            env={**os.environ, **env},
        )
        read = self.root / "read"
        return done, read.read_text().split() if read.exists() else []

    def held(self):
        return sorted(p.name for p in self.cache.iterdir())

    def test_only_checked_shards_of_one_source_are_read(self):
        (self.cache / "sources" / "arcade" / "extra.step").write_bytes(b"unpinned")
        (self.cache / "sources" / "zero" / "a.parquet").write_bytes(b"changed")
        done, read = self.fetch("arcade")
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertEqual(read, ["./a.parquet", "./b.parquet"])
        self.assertEqual(self.held(), ["arcade", "sources"])
        # The other source is changed. It is never read and costs nothing else.
        done, read = self.fetch("zero")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("a.parquet: FAILED", done.stdout)
        self.assertEqual(read, ["./a.parquet", "./b.parquet"])
        self.assertEqual(self.held(), ["arcade", "sources"])

    def test_a_pool_that_differs_from_its_pin_is_not_published(self):
        done, _ = self.fetch("zero", POOL="other")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(self.held(), ["sources"])
        self.assertNotEqual(self.fetch("abc")[0].returncode, 0)

    def test_the_committed_pins_name_both_sources(self):
        for name, count in (("import-sources", 4), ("import-v1", 2)):
            lines = (ROOT / "baselines" / f"{name}.sha256").read_text().splitlines()
            self.assertEqual(len(lines), count)
            self.assertEqual(
                {x.split("  ")[1].split("/")[0] for x in lines}, {"arcade", "zero"}
            )


class Qualify(unittest.TestCase):
    """tools/qualify.sh with stand-ins for every program it starts."""

    POOLS = ("precision", "boundary", "features", "refusals", "live", "richer", "arcade", "zero", "synthetic", "larger")
    # A kernel with every pool, and every way to hold one.
    LIST = """[mykernel]
source = "https://example.com/mykernel"
ref = "main"
build = "true"
adapter = "target/release/adapter"

[mykernel.pools]
precision = "strict"
boundary = "strict"
features = "baselines/mykernel-features-dev.json"
refusals = "baselines/mykernel-refusals-dev.json"
live = "baselines/mykernel-live-dev.json"
richer = "baselines/mykernel-richer-dev.json"
larger = "baselines/mykernel-larger-dev.json"
deepcad = "baselines/mykernel-deepcad-dev-seed1.json"
arcade = "report"
zero = "report"
synthetic = "strict"
"""
    # Text from a file can follow anything that is otherwise fit to show.
    PRIVATE = (
        "SECRET step-0123abcd",
        "running shard 1/4 SECRET",
        "sources/arcade/a.parquet: SECRET",
        "sources/arcade/a.parquet: OK SECRET",
        "sources/arcade/SECRET b.parquet: OK",
        "sources/arcade/SECRET.parquet: OK",
        "SECRET/manifest.json: OK",
        "arcade/manifest.json: SECRET",
        "sha256sum: SECRET",
        "curl: (22) SECRET",
    )

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        (self.root / "tools").mkdir()
        for name in ("qualify.sh", "pools.sh", "kernel.py"):
            shutil.copy(ROOT / "tools" / name, self.root / "tools")
        (self.root / "kernels.toml").write_text(self.LIST)
        (self.root / "baselines").mkdir()
        pin(
            self.root / "baselines" / "generated-v1.sha256",
            {f"{n}/manifest.json": f"{n}\n".encode() for n in self.POOLS},
        )
        # The baselines of the kernel hold these pools, and DeepCAD, which has no manifest.
        for name in ("features", "refusals", "live", "richer", "larger"):
            run = dict(split="dev", seed=1, count=None, experiment=dict(manifest=self.digest(name)))
            path = self.root / f"baselines/mykernel-{name}-dev.json"
            path.write_text(json.dumps(dict(run=run, cases={"case": "match"})))
        run = dict(split="dev", seed=1, count=1000, experiment=None)
        cases = {f"case-{i}": "match" for i in range(1000)}
        (self.root / "baselines/mykernel-deepcad-dev-seed1.json").write_text(json.dumps(dict(run=run, cases=cases)))
        pin(
            self.root / "baselines" / "import-sources.sha256",
            {"arcade/a.parquet": b"", "zero/a.parquet": b""},
        )
        # Fails when its call contains $FAIL, and always says something private.
        common = (
            'echo "$*" >> calls\n'
            + "".join(f"echo '{line}' >&2\n" for line in self.PRIVATE)
            + 'if [ -n "${FAIL:-}" ]; then case "$0 $*" in *$FAIL*) exit 1 ;; esac; fi\n'
        )
        output = 'out=\nfor a; do [ "$last" = --output ] && out=$a; last=$a; done\n'
        real = f'case "$2" in *kernel.py) exec {sys.executable} "$@" ;; esac\n'
        script(
            self.root / "bin" / "python3",
            real + common + output + 'case "$2" in\n'
            '  *campaign.py) mkdir -p "$out/combined"; echo "running shard 1/4"; echo "zero/SECRET.parquet: OK"; '
            'echo "sources/zero/SECRET.parquet: OK" ;;\n'
            '  *report.py) echo "counts of $out" ;;\n'
            '  *growth.py) echo "growth in $out" ;;\n'
            '  *) mkdir -p "$out"; echo "${CHANGED:-$(basename "$out")}" > "$out/manifest.json" ;;\n'
            "esac\n",
        )
        script(self.root / "bin" / "git", "echo 0123456789abcdef\n")
        script(
            self.root / "tools" / "imports.sh",
            common + 'mkdir -p "$1/$2"\necho "$2" > "$1/$2/manifest.json"\n'
            'echo "sources/$2/a.parquet: OK"\n',
        )
        script(
            self.root / "target" / "release" / "lupabench",
            f'echo "$PWD lupabench $*" >> {self.root}/calls\necho "$1 says" >&2\n'
            '[ "$1" != "${FAIL:-}" ] || exit 1\n' + output + 'case $1 in\n'
            '  fetch) mkdir -p "$4/deepcad/data/cad_json" "$4/deepcad/https-v1"\n'
            '    : > "$4/deepcad/https-v1/data.sha256" ;;\n'
            '  run) mkdir -p "$out"; echo "counts of deepcad" > "$out/summary.md" ;;\n'
            "esac\n",
        )
        # Of the three programs only this one exists here.
        cli = (self.root / "target" / "release" / "lupabench").read_bytes()
        build = f"0123456789ab-{hashlib.sha256(cli).hexdigest()[:8]}"
        self.out = self.root / "results" / "mykernel" / build

    def qualify(self, *pools, **env):
        summary = self.root / "summary.md"
        path = f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}"
        done = subprocess.run(
            ["bash", "tools/qualify.sh", "mykernel", *pools],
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
        ran = [
            c.split("--suite cache/")[1].split()[0] for c in calls if "campaign.py" in c
        ]
        return done, ran, calls, summary.read_text()

    @staticmethod
    def digest(pool):
        return hashlib.sha256(f"{pool}\n".encode()).hexdigest()

    @staticmethod
    def step(call):
        return "changes" if "changes.py" in call else call.split()[2]

    def test_two_builds(self):
        done, ran, calls, summary = self.qualify("generated", "imports", BEFORE="true")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        # The first build is only run. Its results are not held to anything.
        self.assertEqual(ran, list(self.POOLS))
        self.assertFalse([c for c in calls if re.search("report.py|changes.py| gate | baseline ", c)])
        self.assertTrue(all(".lupabench/mykernel.before/" in c for c in calls if "campaign.py" in c))
        self.assertNotIn("###", summary)

        (self.root / "calls").unlink()
        # Another kernel is here, which can say what is right where this one fails.
        script(self.root / "target" / "occt-kernel", "")
        done, ran, calls, summary = self.qualify("generated", "imports", AGAINST="results/other")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(ran, list(self.POOLS))
        # Every generated pool is held to the other build, and none to the list.
        self.assertFalse([c for c in calls if "--require-strict" in c or "baselines/mykernel" in c])
        made = [c.split("--ledger ")[1].split()[0] for c in calls if "before.json" in c and " baseline " in c]
        generated = [n for n in self.POOLS if n not in ("arcade", "zero")]
        self.assertEqual(made, [f"results/other/{n}/combined/ledger.json" for n in generated])
        self.assertEqual(sum(" gate " in c for c in calls), len(generated))
        explained = {c.split("--name ")[1].split()[0]: c for c in calls if "changes.py" in c}
        self.assertEqual(list(explained), list(self.POOLS))
        for name, call in explained.items():
            self.assertIn(f"--before results/other/{name}/combined/ledger.json", call)
            self.assertEqual("--counts-only" in call, name in ("arcade", "zero"))
            self.assertEqual("--smaller 120 --other target/occt-kernel" in call, name not in ("arcade", "zero"))
            self.assertEqual("--smaller" in call, name not in ("arcade", "zero"))
        self.assertEqual(self.qualify("imports", AGAINST="results/other", FAIL=" gate ")[0].returncode, 0)
        # A pool without a baseline can be compared too.
        text = (self.root / "kernels.toml").read_text().split("[mykernel.pools]")[0]
        (self.root / "kernels.toml").write_text(f'{text}[mykernel.pools]\nfeatures = "report"\n')
        done, *_ = self.qualify("features", AGAINST="results/other", FAIL="gate")
        self.assertIn("::error::failed: features\n", done.stdout)

    def test_the_quick_check(self):
        pools = ("precision", "boundary", "features", "refusals", "live", "richer")
        pin(
            self.root / "baselines" / "quick-v1.sha256",
            {f"quick/{n}/manifest.json": f"{n}\n".encode() for n in pools},
        )
        done, ran, calls, summary = self.qualify(QUICK="true")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(ran, [f"quick/{n}" for n in pools])
        # What reads the cases gets the part, and each pool is held as in the whole run.
        for tool in ("campaign.py", "report.py", "changes.py"):
            using = [c for c in calls if tool in c]
            self.assertEqual(len(using), len(pools))
            self.assertTrue(all("cache/quick/" in c for c in using), using)
        strict = [c.split("cache/quick/")[1].split()[0] for c in calls if "--require-strict" in c]
        self.assertEqual(strict, ["precision", "boundary"])
        expected = [c.split("--baseline ")[1].split()[0] for c in calls if "quick.py expect" in c]
        self.assertEqual(expected, [f"baselines/mykernel-{n}-dev.json" for n in pools[2:]])
        out = f"results/mykernel/{self.out.name}-quick"
        gates = [c.split("--baseline ")[1] for c in calls if " gate " in c]
        self.assertEqual(gates, [f"{out}/{n}/expected.json" for n in pools[2:]])
        self.assertFalse([c for c in calls if "baseline-candidate" in c])
        self.assertRegex(summary, r"The quick check took \d+ seconds")

        # One pool that fails hides no other, whatever its reason.
        for fail, lost in (
            ("quick.py select --suite cache/boundary", "boundary"),
            ("campaign.py --suite cache/quick/features", "features"),
            ("report.py --suite cache/quick/precision", "precision"),
            ("quick.py expect", "features refusals live richer"),
            ("gate", "features refusals live richer"),
        ):
            with self.subTest(fail=fail):
                shutil.rmtree(self.root / "cache")
                self.assertIn(f"::error::failed: {lost}\n", self.qualify(QUICK="true", FAIL=fail)[0].stdout)
        # Nor does a part run that is not the published one.
        shutil.rmtree(self.root / "cache")
        (self.root / "calls").unlink()
        text = (self.root / "baselines/quick-v1.sha256").read_text()
        (self.root / "baselines/quick-v1.sha256").write_text(text.replace(text.split()[0], "0" * 64))
        done, ran, *_ = self.qualify(QUICK="true")
        self.assertIn("::error::failed: precision\n", done.stdout)
        self.assertNotIn("quick/precision", ran)
        # The other pools have no part.
        done = self.qualify("generated", "imports", QUICK="true")[0]
        self.assertIn("the quick check has no part of arcade, zero", done.stderr)
        # A pool that is only reported cannot say what broke, unless two builds are compared.
        text = (self.root / "kernels.toml").read_text().split("[mykernel.pools]")[0]
        (self.root / "kernels.toml").write_text(f'{text}[mykernel.pools]\nfeatures = "report"\n')
        for against, passes in (("", False), ("results/other", True)):
            done = self.qualify(QUICK="true", AGAINST=against)[0]
            self.assertEqual("::error::failed: features\n" in done.stdout, not passes)
            self.assertEqual(done.returncode == 0, passes)

    def test_scopes(self):
        done, ran, calls, summary = self.qualify()
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertEqual(ran, ["precision", "boundary", "features", "refusals", "live", "richer", "synthetic", "larger"])
        gates = [c.split("--baseline ")[1] for c in calls if " gate " in c]
        self.assertEqual(gates, [f"baselines/mykernel-{n}-dev.json" for n in ("features", "refusals", "live", "richer", "larger")])
        self.assertIn(f"counts of results/mykernel/{self.out.name}/synthetic/report", summary)
        # Only the larger parts are timed one by one, and only after their verdicts.
        grown = [i for i, c in enumerate(calls) if "growth.py" in c]
        self.assertEqual(len(grown), 1)
        self.assertIn("report.py --suite cache/larger", calls[grown[0] - 1])
        self.assertIn(f"/larger/combined/ledger.json --adapter .lupabench/mykernel/", calls[grown[0]])
        self.assertIn(f"growth in results/mykernel/{self.out.name}/larger/growth.json", summary)
        strict = {
            c.split("--suite cache/")[1].split()[0]
            for c in calls
            if "--require-strict" in c
        }
        self.assertEqual(strict, {"precision", "boundary", "synthetic"})
        self.assertIn("--count 1000", [c for c in calls if "campaign.py" in c][-2])

    def test_one_failure_fails_the_run_and_hides_no_other_pool(self):
        for fail, lost, missing in (
            ("tools/precision.py", "boundary", ["boundary"]),
            ("cache arcade", "arcade", ["arcade"]),
            ("campaign.py --suite cache/zero", "zero", []),
            ("report.py --suite cache/precision", "precision", []),
            ("gate", "features refusals live richer larger", []),
            ("baseline", "features refusals live richer larger", []),
            ("growth.py", "larger", []),
            ("report.py --suite cache/larger", "larger", []),
            ("changes.py", "precision boundary features refusals live richer synthetic larger", []),
        ):
            with self.subTest(fail=fail):
                for name in ("cache", "results"):
                    shutil.rmtree(self.root / name, ignore_errors=True)
                (self.root / "calls").unlink(missing_ok=True)
                done, ran, _, _ = self.qualify("generated", "imports", FAIL=fail, FULL="true")
                self.assertNotEqual(done.returncode, 0)
                self.assertIn(f"::error::failed: {lost}\n", done.stdout)
                self.assertEqual(ran, [n for n in self.POOLS if n not in missing])

    def test_a_changed_generated_pool_never_runs(self):
        done, ran, _, summary = self.qualify(CHANGED="other")
        self.assertNotEqual(done.returncode, 0)
        self.assertEqual(ran, [])
        self.assertEqual(summary.count("could not be prepared"), 8)

    def test_a_second_run_uses_its_pools_again_unless_they_changed(self):
        self.qualify("generated", "imports")
        (self.root / "calls").unlink()
        (self.root / "cache" / "features" / "manifest.json").write_text("other\n")
        (self.root / "cache" / "zero" / "manifest.json").write_text("other\n")
        done, ran, calls, _ = self.qualify("generated", "imports")
        self.assertIn("::error::failed: features zero\n", done.stdout)
        self.assertEqual(ran, [n for n in self.POOLS if n not in ("features", "zero")])
        made = [c for c in calls if "--output cache/" in c or c.startswith("cache ")]
        self.assertEqual(made, [])

    def test_another_selection_or_program_gets_its_own_results(self):
        def folders():
            return sorted(p.name for p in (self.root / "results" / "mykernel").iterdir())

        self.qualify()
        self.qualify()
        self.assertEqual(folders(), [self.out.name])
        self.qualify(FULL="true")
        self.assertEqual(folders(), [self.out.name, f"{self.out.name}-full"])
        with (self.root / "target" / "release" / "lupabench").open("a") as f:
            f.write("# Another build\n")
        self.qualify()
        self.assertEqual(len(folders()), 3)

    def test_deepcad_is_fetched_once_and_held_to_its_baseline(self):
        corpora, target = self.root / "corpora", self.root / "target" / "release"
        done, _, calls, summary = self.qualify("deepcad")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        steps = [self.step(c) for c in calls]
        self.assertEqual(steps, ["fetch", "run", "baseline", "gate", "changes"])
        # No path of the machine may land in the ledger.
        self.assertTrue(calls[1].startswith(f"{corpora} lupabench run --corpus deepcad/"))
        self.assertIn(" --split dev --count 1000 --seed 1 ", calls[1])
        self.assertIn("--baseline baselines/mykernel-deepcad-dev-seed1.json", calls[3])
        self.assertIn("counts of deepcad", summary)
        self.assertTrue((target / "lupabench").exists())

        for env, last, passes in (
            (dict(COUNT="0050"), "baseline", True),
            (dict(COUNT="01000"), "changes", True),
            # The report also says what is wrong when the gate fails.
            (dict(FAIL="gate"), "changes", False),
            (dict(FAIL="run"), "run", False),
        ):
            with self.subTest(env=env):
                (self.root / "calls").unlink()
                done, _, calls, _ = self.qualify("deepcad", **env)
                self.assertEqual(done.returncode == 0, passes)
                self.assertEqual(self.step(calls[0]), "run")
                self.assertEqual(self.step(calls[-1]), last)
                self.assertEqual("gate skipped" in done.stdout, last == "baseline")
        for count in ("0", "-1", "ten", "1 000"):
            self.assertNotEqual(self.qualify("deepcad", COUNT=count)[0].returncode, 0)

    def test_the_entry_says_how_each_pool_is_held(self):
        text = (self.root / "kernels.toml").read_text().split("[mykernel.pools]")[0]
        held = "baselines/synthetic.json"
        spec = dict(manifest=self.digest("synthetic"))
        run = dict(split="dev", seed=1, count=1000, experiment=spec)
        cases = {f"case-{i}": "match" for i in range(1000)}
        (self.root / held).write_text(json.dumps(dict(run=run, cases=cases)))
        (self.root / "kernels.toml").write_text(
            f'{text}[mykernel.pools]\nfeatures = "report"\nsynthetic = "{held}"\n'
        )
        for full in ("false", "true"):
            with self.subTest(full=full):
                (self.root / "calls").unlink(missing_ok=True)
                (self.root / "summary.md").unlink(missing_ok=True)
                done, ran, calls, summary = self.qualify(FULL=full)
                self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
                self.assertEqual(ran, ["features", "synthetic"])
                self.assertFalse([c for c in calls if "--require-strict" in c])
                # Both leave a candidate. Only the sample can be held to the baseline.
                self.assertEqual(sum(" baseline " in c for c in calls), 2)
                gates = [c.split("--baseline ")[1] for c in calls if " gate " in c]
                self.assertEqual(gates, [held] if full == "false" else [])
                self.assertEqual("gate skipped" in done.stdout, full == "true")
                self.assertEqual(summary.count("Only reported"), 1)

    def test_import_output_stays_on_the_machine(self):
        def shown(*pools, **env):
            for name in ("cache", "results"):
                shutil.rmtree(self.root / name, ignore_errors=True)
            done, _, calls, _ = self.qualify("generated", *pools, **env)
            (self.root / "calls").unlink()
            lines = (done.stdout + done.stderr).splitlines()
            return Counter(x for x in lines if not x.startswith("::error::")), calls

        curl = {"curl: (22)": 2}
        shards = {f"sources/{n}/a.parquet: OK": 1 for n in ("arcade", "zero")}
        progress = {"running shard 1/4": 2}
        for fail, expected in (
            ("", {**curl, **shards, **progress}),
            ("report.py", {**curl, **shards, **progress}),
            ("campaign.py", {**curl, **shards}),
            ("imports.sh", curl),
        ):
            with self.subTest(fail=fail):
                without, _ = shown(FAIL=fail)
                with_imports, calls = shown("imports", FAIL=fail)
                self.assertEqual(with_imports - without, Counter(expected))
                self.assertIn("cache arcade target/import-venv/bin/python", calls)
                private = (self.out / "arcade-prepare.log").read_text()
                self.assertIn("SECRET step-0123abcd", private)

    def test_an_import_stage_that_cannot_keep_its_log_fails(self):
        (self.out / "arcade-report.log").mkdir(parents=True)
        done, ran, _, _ = self.qualify("generated", "imports")
        self.assertNotEqual(done.returncode, 0)
        self.assertIn("::error::failed: arcade\n", done.stdout)
        self.assertEqual(ran, list(self.POOLS))


class Campaign(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.suite = self.root / "original"
        self.out = self.root / "checkpoints"
        self.args = SimpleNamespace(
            suite=self.suite,
            output=self.out,
            adapter=TOY,
            cli=CLI,
            reference_adapter=None,
            shards=2,
            seed=1,
            count=12,
            jobs=2,
            timeout_ms=60000,
            environment="test",
        )
        suites.write_suite(
            self.suite,
            "precision",
            "fixture",
            "Apache-2.0",
            suites.generated("precision", 24, 3, "block"),
        )

    def run_parts(self):
        with redirect_stdout(io.StringIO()):
            campaign.run(self.args)

    def test_resume_and_report(self):
        original = subprocess.run

        def interrupt(command, *args, **kw):
            if "1/2" in command:
                raise InterruptedError("simulated interruption")
            return original(command, *args, **kw)

        with (
            patch.object(subprocess, "run", interrupt),
            self.assertRaises(InterruptedError),
        ):
            self.run_parts()
        first = self.out / "part-00000" / "receipt.json"
        saved = first.read_bytes()
        self.assertFalse((self.out / "part-00001").exists())
        self.run_parts()
        self.run_parts()
        self.assertEqual(first.read_bytes(), saved)
        combined = self.out / "combined" / "ledger.json"
        summary = report.audit(self.out, self.suite, CLI)
        self.assertEqual(summary["verdicts"], {"match": 12})
        self.assertEqual(summary["case_wall"]["samples"], 12)
        self.assertEqual(summary["kernel"]["samples"], 12)
        self.assertGreater(summary["largest_process_rss_kib"], 0)
        coverage = dict(summary["vocabulary"])
        self.assertEqual((coverage["new"], coverage["line"]), (12, 12))
        self.assertEqual(summary["vocabulary"][0], ("arc", 0))
        text = report.markdown(summary)
        self.assertIn("block", text)
        self.assertIn("never exercised: arc, circle, cut", text)
        self.assertIn("Verdicts: match 12.", text)
        # The table counts both of these as other outcomes; the text must not.
        texts = [
            report.markdown({**summary, "verdicts": {"match": 11, other: 1}})
            for other in ("refused", "crash")
        ]
        self.assertNotEqual(*texts)
        self.args.seed += 1
        with self.assertRaisesRegex(ValueError, "environment"):
            self.run_parts()
        self.args.seed -= 1
        key = json.loads(combined.read_bytes())["rows"][0]["id"]
        (self.suite / "cases" / (key + ".json")).write_bytes(b"{}")
        with self.assertRaisesRegex(ValueError, "input changed"):
            self.run_parts()

    def test_modified_shard_and_combined_ledger(self):
        self.run_parts()
        path = self.out / "combined" / "ledger.json"
        doc = json.loads(path.read_bytes())
        doc["rows"][0]["verdict"] = "mismatch"
        path.write_bytes(suites.encode(doc))
        with self.assertRaisesRegex(ValueError, "combined ledger changed"):
            self.run_parts()
        with self.assertRaisesRegex(ValueError, "modified result"):
            report.audit(self.out, self.suite, CLI)
        corrupt = self.out / "part-00001" / "ledger.json"
        corrupt.write_bytes(corrupt.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "altered shard"):
            self.run_parts()

    def test_resume_prints_the_current_summary(self):
        self.run_parts()
        stale = self.out / "combined" / "summary.md"
        stale.write_text("Strict match: imaginary")
        printed = io.StringIO()
        with redirect_stdout(printed):
            campaign.run(self.args)
        self.assertNotIn("imaginary", printed.getvalue())
        self.assertIn("12 of 12 scored", printed.getvalue())

    def test_dataset_rows_outside_the_selection_stay_unread(self):
        class Cell(str):
            def as_py(self):
                return str(self)

        class Batch:
            """The parts of a pyarrow batch in use, refusing a full read."""

            rows = [dict(id="a", code="keep"), dict(id="b", code="held out")]

            def column(self, name):
                assert name == "id", "only the key column may be scanned"
                return [Cell(row[name]) for row in self.rows]

            def take(self, indices):
                rows = [self.rows[i] for i in indices]
                return SimpleNamespace(to_pylist=lambda: rows)

        batch = Batch()
        self.assertEqual(
            exchange.selected(batch, "id", {"a"}.__contains__), [batch.rows[0]]
        )
        self.assertEqual(exchange.selected(batch, "id", {"c"}.__contains__), [])

    def uncertified_run(self, name, skew):
        """The toy kernel's own bodies, which it declines to certify."""
        adapter = self.root / name
        adapter.write_text(
            f"#!/bin/sh\nLUPABENCH_TOY_SKEW={skew} '{TOY}' | "
            'sed \'s/"valid":true/"valid":false,"invalid_reason":"edge 12: no proof"/\'\n'
        )
        adapter.chmod(0o700)
        self.args.adapter = adapter
        self.args.output = self.root / (name + "-run")
        self.run_parts()
        return report.audit(self.args.output, self.suite, CLI)

    def test_uncertified_shapes_are_reported_and_never_scored(self):
        same = self.uncertified_run("same", 0)
        self.assertEqual(same["verdicts"], {"mismatch": 12})
        self.assertEqual(
            same["uncertified"], dict(strict=12, loose=0, differs=0, unmeasured=0)
        )
        text = report.markdown(same)
        self.assertIn("returned 12 of the mismatches without certifying them", text)
        self.assertIn("12 have the same shape, 0 are close and 0 differ", text)
        self.assertEqual(report.aggregate(same)["uncertified"], same["uncertified"])
        self.assertEqual((same["grades"], same["wrong_matches"]), ({"invalid": 12}, []))
        summary = (self.args.output / "combined" / "summary.md").read_text()
        self.assertIn("| edge #: no proof | 12 | 0 | 0 | 0 |", summary)
        self.assertIn("| invalid-result | 12 |", summary)
        wrong = self.uncertified_run("wrong", 50)
        self.assertEqual(wrong["verdicts"], {"mismatch": 12})
        self.assertEqual(wrong["uncertified"]["differs"], 12)
        # The toy builds larger blocks and reports their numbers.
        self.assertEqual((same["faults"], wrong["faults"]), ({}, {"shape": 12}))
        for run in (same, wrong):
            own = run["own_numbers"]
            counts = [own[k] for k in ("measured", "unmeasured", "contradicted")]
            self.assertEqual(counts, [12, 0, 0])
            self.assertLess(own["volume"]["worst"], 1e-5)
        text = report.markdown(wrong)
        self.assertIn("the shape 12, only a number that the kernel reports 0", text)
        self.assertIn("The meshes of 12 parts give the volume to 1e-09", text)
        self.assertNotIn("What is wrong with", report.markdown(same))

    def test_what_the_meshes_say_is_counted(self):
        def known(accuracy, **more):
            number = dict(value=-2.0, accuracy=accuracy)
            return dict(verdict="match", comparison=dict(own=dict(volume=number, area=number, **more)))

        # One without the finest mesh, which is measured nevertheless.
        first = known(0.002)
        first["comparison"]["unmeasured"] = "no finer mesh"
        rows = [
            first,
            known(0.0002, contradicts=["area"]),
            known(0.02),
            dict(verdict="match", comparison=dict(unmeasured="no finer mesh")),
            dict(verdict="refused"),
            # Written before this was measured.
            dict(verdict="match", comparison=dict(bbox=0)),
        ]
        share = dict(median=0.001, worst=0.01)
        self.assertEqual(
            report.own_numbers(rows),
            dict(measured=3, unmeasured=1, contradicted=1, volume=share, area=share),
        )

    def test_uncertified_counts_read_older_ledgers_and_reject_contradictions(self):
        old = dict(verdict="mismatch", cause="invalid-result: no proof")
        wrong = dict(verdict="mismatch", cause="volume: 1e-1", comparison={})
        good = dict(verdict="match", comparison=dict(bbox=0))
        counts = report.uncertified([old, wrong, good])
        self.assertEqual(counts, dict(strict=0, loose=0, differs=0, unmeasured=1))
        for row in (wrong, good):
            with self.assertRaisesRegex(ValueError, "certified result"):
                report.uncertified([{**row, "comparison": dict(uncertified="match")}])
        self.run_parts()
        plain = report.markdown(report.audit(self.out, self.suite, CLI))
        self.assertNotIn("certifying", plain)

    def test_a_match_that_misses_a_test_point_is_reported_without_its_name(self):
        rows = dict(
            hidden=dict(verdict="match", grade="wrong"),
            loose=dict(verdict="match-loose", grade="wrong"),
            seen=dict(verdict="mismatch", grade="wrong"),
            fine=dict(verdict="match", grade="right"),
            older=dict(verdict="match"),
        )
        found = report.wrong_matches(rows)
        self.assertEqual(found, ["hidden", "loose"])
        self.run_parts()
        summary = report.audit(self.out, self.suite, CLI)
        self.assertEqual((summary["grades"], summary["wrong_matches"]), ({"right": 12}, []))
        text = report.markdown(summary)
        self.assertIn("right 12, close 0, wrong 0, invalid 0", text)
        self.assertNotIn("wrong at a test point", text)
        summary["wrong_matches"] = found
        text = report.markdown(summary)
        self.assertIn("2 parts match by verdict and are wrong at a test point", text)
        self.assertNotIn("hidden", text)
        self.assertEqual(report.aggregate(summary)["wrong_matches"], 2)

    def test_strict_means_right_in_every_case(self):
        right = dict(
            selected=3, verdicts=dict(match=3), grades=dict(right=3), face_disagreements=[]
        )
        self.assertEqual(report.strict(right), "")
        # Neither a refusal that is right nor an older ledger has a grade.
        self.assertEqual(report.strict(right | dict(grades={})), "")
        for change, said in (
            (dict(verdicts={"match": 2, "match-loose": 1}), "no strict match (1)"),
            (dict(face_disagreements=["a", "b"]), "another number of faces (2)"),
            # The verdict is a match, and material is in the wrong place.
            (dict(grades=dict(right=2, wrong=1)), "not graded right (1)"),
        ):
            self.assertEqual(report.strict(right | change), said)

    def test_audit_requires_original_settings_and_selection(self):
        self.run_parts()
        path = self.out / "combined" / "ledger.json"
        data = json.loads(path.read_bytes())
        data["rows"].pop()
        path.write_bytes(suites.encode(data))
        with self.assertRaisesRegex(ValueError, "missing results"):
            report.audit(self.out, self.suite, CLI)
        data["run"]["seed"] += 1
        path.write_bytes(suites.encode(data))
        with self.assertRaisesRegex(ValueError, "do not agree"):
            report.audit(self.out, self.suite, CLI)

    def test_rotations_and_group_separation(self):
        records = list(precision.records(42, 1))
        membership = defaultdict(set)
        exercised = set()
        for key, data in records:
            doc = json.loads(data)
            membership[doc["parameters"]["group"]].add(intelligence.holdout(key))
            self.assertEqual(doc["history"]["id"], key)
            self.assertEqual(
                intelligence.family({"id": key}), doc["parameters"]["family"]
            )
            exercised |= report.vocabulary(doc["history"]["features"])
        self.assertEqual(exercised, set(report.VOCABULARY))
        self.assertTrue(all(len(s) == 1 for s in membership.values()))
        self.assertEqual({v for s in membership.values() for v in s}, {True, False})
        suite = self.root / "stress"
        suites.write_suite(suite, "precision", "test", "Apache-2.0", records)
        subprocess.run(
            [CLI, "run", "--suite", suite, "--adapter", TOY, "--output", self.out],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        rows, _ = intelligence.read_dev(self.out / "ledger.json")
        self.assertTrue(
            all(r["verdict"] == "unsupported-feature" for r in rows["rows"])
        )

    def test_every_version_of_python_makes_the_same_pools(self):
        # From 3.12 on `sum` keeps what rounding loses. A plain sum is what the versions before it have.
        def plain(items, start=0):
            for item in items:
                start = start + item
            return start

        pools = (
            (24, suites.SHAPE_FAMILIES, shapes.case),
            (24, suites.CORNER_FAMILIES, corners.case),
            (12, suites.VERSION_3_FAMILIES, version_3),
            (12, suites.FEATURE_FAMILIES, features.case),
            (12, suites.STRESS_FAMILIES, precision.case),
        )
        for groups, families, build in pools:
            made = []
            for add in (sum, plain):
                with patch("builtins.sum", add):
                    made.append(list(precision.records(groups * len(families), 1, families, build)))
            different = {intelligence.family({"id": a[0]}) for a, b in zip(*made) if a != b}
            self.assertEqual(different, set())

    def test_a_later_pool_has_its_version_and_is_declined_by_old_adapters(self):
        for version, families, build, words in (
            (2, suites.FEATURE_FAMILIES, features.case, report.FEATURE_VOCABULARY),
            (3, suites.VERSION_3_FAMILIES, version_3, report.RICHER_VOCABULARY),
        ):
            with self.subTest(version):
                self.declined(version, families, build, words)

    def declined(self, version, families, build, words):
        # Four groups of every family reach each share and each variation.
        records = list(precision.records(4 * len(families), 1, families, build))
        exercised, counted = set(), set()
        for key, data in records:
            doc = json.loads(data)
            params = doc["parameters"]
            if "expected_face_kinds" in doc:
                counted.add(key)
            # Fillets at corners need no more than version 2, except on a loft.
            old = params["family"] in suites.CORNER_FAMILIES and params["family"] != "peak"
            self.assertEqual(doc["history"]["format"], f"lupabench.history/{2 if old else version}")
            self.assertEqual(intelligence.family({"id": key}), params["family"])
            self.assertEqual(
                intelligence.holdout(key), intelligence.holdout(params["group"])
            )
            exercised |= report.vocabulary(doc["history"]["features"])
        self.assertLessEqual(set(words), exercised)
        write = suites.write_suite
        self.args.suite, self.args.count = self.root / f"v{version}", len(families)
        self.args.output = self.out = self.root / f"out-{version}"
        write(self.args.suite, "precision", "test", "Apache-2.0", records)
        self.run_parts()
        # The cases that were drawn and say how many faces they have.
        drawn = {row["id"] for path in self.out.rglob("ledger.json") for row in json.loads(path.read_bytes())["rows"]}
        self.assertEqual(len(drawn), len(families))
        counted &= drawn
        summary = report.audit(self.out, self.args.suite, CLI)
        self.assertEqual(summary["verdicts"], {"unsupported-feature": len(families)})
        listed = {name for name, _ in summary["vocabulary"]}
        self.assertEqual(listed, set(report.WORDS[f"lupabench.history/{version}"]))
        self.assertTrue(set(summary["operation_counts"]) & {"fillet", "chamfer", "shell", "mirror"})
        # The report names cases. The aggregate that is uploaded must not.
        folder = self.root / f"report-{version}"
        subprocess.run(
            [sys.executable, "-B", report.__file__, "--suite", self.args.suite]
            + ["--campaign", self.out, "--cli", CLI, "--output", folder],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        full = json.loads((folder / "report.json").read_bytes())
        self.assertEqual(len(full["face_disagreements"]), len(counted))
        text = (folder / "aggregate.json").read_text()
        self.assertFalse([key for key, _ in records if key in text])
        shared = json.loads(text)
        self.assertEqual(shared.pop("format"), "lupabench.report-aggregate/1")
        self.assertEqual(shared.pop("face_disagreements"), len(counted))
        self.assertEqual((shared.pop("wrong_matches"), full["wrong_matches"]), (0, []))
        self.assertEqual(shared, {k: full[k] for k in shared})
        self.assertFalse((folder / "aggregate.part").exists())

    def test_static_parser_refuses_partial_or_dynamic_code(self):
        expr = (
            "cq.Workplane('XY').box(10,20,30).faces('>Z').workplane().hole(4,depth=8)"
        )
        prefix = "import cadquery as cq\nresult = "
        history = exchange.convert(prefix + expr, "fixture")["history"]
        a, b = history["features"]
        self.assertEqual((a["from"], a["to"], b["from"]), (-15, 15, 7))
        for source in (
            expr + ".edges().chamfer(2)",
            expr + "\nprint(3)",
            expr.replace("depth=8", "depth=variable"),
            "open('file')",
        ):
            with self.assertRaises(ValueError):
                exchange.convert(prefix + source, "bad")
        self.assertEqual(
            len(
                exchange.convert(
                    prefix + "cq.Workplane('XY').rect(5,7).extrude(4)", "x"
                )["history"]["features"]
            ),
            1,
        )

    def test_canonical_arcs_and_symmetric_extrusions(self):
        start = "import cadquery as cq\nimport math\nresult = cq.Workplane(cq.Plane(origin=(1,2,3),normal=(0,-1,0),xDir=(1,0,0)))"
        end = "\nfinal_result = result"
        chain = ".moveTo(-1,0).threePointArc((0,1),(1,0)).lineTo(-1,0).close().extrude(2,both=True)"
        second = "\nresult = result.cut(cq.Workplane('XY').circle(1).extrude(-2))"
        doc = canonical.convert_program(start + chain + second + end, "id")
        a, b = doc["history"]["features"]
        self.assertEqual((a["from"], a["to"], b["from"], b["to"]), (-2, 2, -2, 0))
        self.assertEqual(b["operation"], "cut")
        profile = a["profiles"][0]
        self.assertEqual(profile["frame"]["y"], [0, 0, 1])
        segments = profile["profile"]["outer"]["segments"]
        self.assertAlmostEqual(sum(map(canonical.area2, segments)), math.pi)
        for bad in (
            chain + ".shell(2)",
            chain.replace("both=True", "both=1"),
            chain.replace("0,1", "0,0"),
            chain + second.replace(".circle(1).", ".circle(1).shell(1)."),
            # A right-nested Boolean tool has no linear equivalent.
            chain + second.replace("extrude(-2)", "extrude(-2).cut(result)"),
            chain + "\nresult = cq.Workplane('XY').circle(1).extrude(2)",
        ):
            with self.assertRaises(ValueError):
                canonical.convert_program(start + bad + end, "bad")

    def test_canonical_revolutions_blends_and_boxes(self):
        plane = "cq.Workplane(cq.Plane(origin=(1,2,3),normal=(0,-1,0),xDir=(1,0,0)))"
        square = ".moveTo(2,0).lineTo(3,0).lineTo(3,1).lineTo(2,1).close()"
        turn = ".revolve(angleDegrees=90, axisStart=(1,0), axisEnd=(1,-5))"
        near = "result.edges(cq.selectors.NearestToPointSelector((1,2,-3)))"

        def convert(*steps):
            lines = ["import cadquery as cq", "import math"]
            lines += ["result = " + step for step in steps]
            source = "\n".join([*lines, "final_result = result"])
            return canonical.convert_program(source, "id")["history"]

        history = convert(
            plane + square + turn,
            f"result.cut({plane}.box(2,4,6))",
            "result.edges().fillet(0.1)",
            "result.edges('|Z').chamfer(0.2)",
            "result.edges('<Y').fillet(0.3)",
            "result.faces('>X').edges().chamfer(0.4)",
            near + ".fillet(0.5)",
        )
        self.assertEqual(history["format"], "lupabench.history/2")
        turned, box, *blends = history["features"]
        # Sketch coordinates become model space. The angle is in radians.
        self.assertEqual(turned["type"], "revolve")
        self.assertEqual(turned["axis"], dict(origin=[2, 2, 3], direction=[0, 0, -1]))
        self.assertEqual((turned["from"], turned["to"]), (0, math.pi / 2))
        self.assertEqual((box["from"], box["to"], box["operation"]), (-3, 3, "cut"))
        self.assertEqual(
            [(b["type"], b.get("radius", b.get("distance"))) for b in blends],
            [
                ("fillet", 0.1),
                ("chamfer", 0.2),
                ("fillet", 0.3),
                ("chamfer", 0.4),
                ("fillet", 0.5),
            ],
        )
        self.assertEqual(
            [edge for b in blends for edge in b["edges"]],
            [
                dict(type="all"),
                dict(type="parallel", direction=[0, 0, 1]),
                dict(type="extreme", direction=[0, -1, 0]),
                dict(type="face", direction=[1, 0, 0]),
                dict(type="nearest", point=[1, 2, -3]),
            ],
        )
        # CadQuery 2.5: "angleDegrees % 360.0", and then a full turn for zero.
        for degrees, forwards in (
            ("-90", 270),
            ("450", 90),
            ("361", 1),
            ("0", 360),
            ("360", 360),
            ("-360", 360),
        ):
            with self.subTest(degrees):
                (whole,) = convert(plane + square + turn.replace("90", degrees))[
                    "features"
                ]
                self.assertEqual(whole["from"], 0)
                self.assertAlmostEqual(whole["to"], math.radians(forwards), 12)
                self.assertLessEqual(whole["to"], math.tau)
        # The first version still describes a part that needs nothing newer.
        old = convert(
            plane + ".box(2,4,6)", f"result.cut({plane}.circle(1).extrude(9))"
        )
        self.assertEqual(old["format"], "lupabench.history/1")
        good = plane + square + turn
        for steps in (
            [good.replace("(1,-5)", "(1,0)")],
            [good.replace("(1,-5)", "(1,-5,2)")],
            [good.replace(", axisEnd=(1,-5)", "")],
            [plane + ".box(2,4)"],
            [plane + ".box(2,4,6,centered=False)"],
            [plane + ".moveTo(1,1).box(2,4,6)"],
            [good, "result.edges().fillet(0)"],
            [good, "result.edges().fillet(0.1, 0.2)"],
            [good, "result.edges().chamfer(0.1, 0.2)"],
            [good, "result.edges('#Z').fillet(0.1)"],
            [good, "result.edges('>Z or <Z').fillet(0.1)"],
            [good, "result.edges('>Z[1]').fillet(0.1)"],
            [good, "result.faces('|Z').edges().fillet(0.1)"],
            [good, "result.faces('>Z').edges('|X').fillet(0.1)"],
            [good, "result.faces().edges().fillet(0.1)"],
            [good, "result.vertices('>Z').fillet(0.1)"],
            [good, "result.edges(pick(1)).fillet(0.1)"],
            [good, "pick(1).edges().fillet(0.1)"],
            ["result.edges().fillet(0.1)"],
        ):
            with self.subTest(steps[-1]), self.assertRaises(ValueError):
                convert(*steps)

    def test_left_nested_booleans_and_named_planes(self):
        source = (
            "import cadquery as cq\nimport math\n"
            "result = cq.Workplane('XY').circle(3).extrude(2)"
            ".cut(cq.Workplane('XZ').rect(1, 2).extrude(4))"
            "\nresult = result.intersect(cq.Workplane('YZ').circle(2).extrude(5))"
            ".union(cq.Workplane('XY').circle(1).extrude(1))\nfinal_result = result"
        )
        features = canonical.convert_program(source, "nested")["history"]["features"]
        self.assertEqual(
            [f["operation"] for f in features], ["new", "cut", "intersect", "join"]
        )
        frames = [f["profiles"][0]["frame"] for f in features]
        self.assertEqual(frames[1]["z"], (0, -1, 0))
        self.assertEqual(frames[1]["y"], [0, 0, 1])
        self.assertEqual((frames[2]["x"], frames[2]["y"]), ((0, 1, 0), [0, 0, 1]))
        with self.assertRaises(ValueError):
            canonical.convert_program(source.replace("'YZ'", "'ZY'"), "nested")

    def test_pattern_positions_and_refusals(self):
        def profiles(chain):
            program = (
                "import cadquery as cq\nimport math\n"
                "result = cq.Workplane(cq.Plane(origin=(1,2,3),normal=(0,-1,0),xDir=(1,0,0)))"
                + chain
                + ".extrude(3)\nfinal_result = result"
            )
            feature = canonical.convert_program(program, "pattern")["history"][
                "features"
            ][0]
            return [p["frame"]["origin"] for p in feature["profiles"]]

        self.assertEqual(
            profiles(".pushPoints([(2,3),(-2,3)]).rect(2,5)"), [[3, 2, 6], [-1, 2, 6]]
        )
        points = profiles(".polarArray(5,90,360,4).circle(1)")
        self.assertEqual(len(points), 4)
        for p, expected in zip(points, [[1, 2, 8], [-4, 2, 3], [1, 2, -2], [6, 2, 3]]):
            self.assertAlmostEqual(math.dist(p, expected), 0)
        for chain in (
            ".pushPoints([(1,2),(2,2)]).circle(2)",
            ".polarArray(5,0,180,4).circle(1)",
            ".polarArray(5,0,360,4).rect(1,2)",
            ".polarArray(5,0,360,4.5).circle(1)",
            ".polarArray(5,0,360,4.0).circle(1)",
        ):
            with self.assertRaises(ValueError):
                profiles(chain)

    def test_label_blinding_and_abstentions(self):
        keys = [str(i).zfill(4) + "/00000001" for i in range(5)]
        keys = [k for k in keys if not intelligence.holdout(k)]
        rows = {
            k: dict(property="area", trailing_sketch=True, label=v)
            for k, v in zip(keys, ["repeated", "agreed-with-step", "inconclusive"])
        }

        def predict(payload):
            self.assertEqual(
                set(payload), {"failed_check", "unused_last_sketch", "cases"}
            )
            return "abstain"

        result = assess.compare(rows, predict)
        self.assertEqual(len(result["calls"]), 1)
        self.assertEqual(
            result["rule"], dict(correct=1, incorrect=1, abstained=0, unlabelled=1)
        )
        self.assertEqual(result["model"]["abstained"], 2)
        invalid = next(
            f"0000/{i:08d}" for i in range(100) if intelligence.holdout(f"0000/{i:08d}")
        )
        rows[invalid] = rows[keys[0]]
        with self.assertRaises(ValueError):
            assess.compare(rows, predict)
        original = dict(
            verdict="mismatch", cause="volume: 2e-2", result=dict(volume=2, area=3)
        )
        self.assertEqual(adjudicate.classify(original, original), "repeated")
        self.assertEqual(
            adjudicate.classify(
                original, dict(original, result=dict(volume=1, area=3))
            ),
            "inconclusive",
        )
        self.assertEqual(
            adjudicate.classify(original, dict(verdict="match")), "agreed-with-step"
        )

    def test_section_sampling(self):
        mesh = dict(positions=[0, 0, -1, 0, 0, 1, 2, 0, 1], indices=[0, 1, 2])
        seg = sections.cut(mesh, 2, 0)
        self.assertEqual(seg, [[(0, 0), (1, 0)]])
        self.assertEqual(sections.deviation(seg, seg), 0)
        self.assertAlmostEqual(sections.deviation(seg, [[(0, 2), (1, 2)]]), 2)
        self.assertIsNone(sections.deviation([], seg))
        with self.assertRaises(ValueError):
            sections.cut(dict(mesh, indices=[0, 1, 3]), 2, 0)

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def test_advanced_properties_and_refusals(self):
        report = probes.probe(OCCT, samples=6)
        outcomes = report["results"]
        self.assertEqual(report["failures"], [])
        for kind in ("missing-edge", "zero-extent", "reversed-extent"):
            self.assertEqual(list(outcomes.pop(kind)), ["refused"])
        self.assertEqual(len(outcomes), 9)
        for counts in outcomes.values():
            self.assertEqual(counts, {"properties-agree": 6})
        # An adapter without the capability is never sent a fixture.
        toy = probes.probe(TOY, samples=3)["results"]
        self.assertEqual(toy["sweep"], {"not-advertised": 3})
        self.assertNotIn("missing-edge", toy)

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def test_stress_formulas_hold_in_an_independent_kernel(self):
        # Two or three groups of every family, so that one is not held out. The closed forms and
        # face counts must not depend on the kernel that the suite was developed against.
        for families, build in (
            (suites.STRESS_FAMILIES, precision.case),
            (suites.FEATURE_FAMILIES, features.case),
            (suites.RICHER_FAMILIES, richer.case),
            (suites.EDIT_FAMILIES, edits.case),
            (suites.CROSSING_FAMILIES, crossings.case),
            (suites.SHAPE_FAMILIES, shapes.case),
            (suites.CORNER_FAMILIES, corners.case),
        ):
            groups = {shapes.case: 3, corners.case: 6}.get(build, 2)
            records = list(few(precision.records(groups * len(families), 1, families, build)))
            ledger = self.judged(records, families[0])
            # The families of shapes do not say how many faces they have. A kernel may split the side of a loft.
            expected = {k: json.loads(v).get("expected_face_kinds") for k, v in records}
            seen = set()
            for row in ledger["rows"]:
                with self.subTest(row["id"]):
                    self.assertEqual(row["verdict"], "match", row.get("cause"))
                    kinds = Counter(row["result"]["face_kinds"])
                    if build is richer.case:
                        # The wall of a round edge stays a shifted ring in Open CASCADE.
                        kinds["torus"] += kinds.pop("other", 0)
                    if expected[row["id"]]:
                        self.assertEqual(+kinds, expected[row["id"]])
                seen.add(intelligence.family(row))
            self.assertEqual(seen, set(families))

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def test_a_coarse_run_still_resolves_the_witnesses(self):
        # Twice the stated clearance asks for a mesh half as fine. The witnesses
        # still clear it, so what each case states leaves room to spare.
        coarse = ("--deflection", "0.01")
        found = [
            *few(precision.records(4 * len(suites.RICHER_FAMILIES), 1, suites.RICHER_FAMILIES, richer.case)),
            *precision.records(4 * len(suites.EDIT_FAMILIES), 1, suites.EDIT_FAMILIES, edits.case),
            *few(precision.records(4 * len(suites.CROSSING_FAMILIES), 1, suites.CROSSING_FAMILIES, crossings.case)),
            *few(precision.records(4 * len(suites.SHAPE_FAMILIES), 1, suites.SHAPE_FAMILIES, shapes.case)),
            *few(precision.records(12 * len(suites.CORNER_FAMILIES), 1, suites.CORNER_FAMILIES, corners.case)),
            *precision.records(4 * len(suites.FEATURE_FAMILIES), 1, suites.FEATURE_FAMILIES, features.case),
        ]
        for factor in (1, 2):
            records = []
            for key, data in found:
                doc = json.loads(data)
                doc["expected"]["clearance"] *= factor
                records.append((key, suites.encode(doc)))
            for row in self.judged(records, f"coarse-{factor}", *coarse)["rows"]:
                with self.subTest(row["id"], factor=factor):
                    self.assertEqual(row["verdict"], "match", row.get("cause"))
        # A clearance that is no length makes the case invalid, not a mismatch.
        key, right = next(r for r in records if not intelligence.holdout(r[0]))
        doc = json.loads(right)
        doc["expected"]["clearance"] = 5e-324
        records = [(key, suites.encode(doc)), *records[-4:]]
        rows = {r["id"]: r for r in self.judged(records, "none")["rows"]}
        self.assertEqual(rows[key]["verdict"], "reference-invalid")

    def judged(self, records, name, *options):
        """Development verdicts of the independent kernel on generated cases."""
        suite, out = self.root / name, self.root / (name + "-run")
        suites.write_suite(suite, "precision", "test", "Apache-2.0", records)
        command = [CLI, "run", "--suite", suite, "--adapter", OCCT, "--jobs", "4"]
        command += options
        subprocess.run(
            [*command, "--output", out], check=True, stdout=subprocess.DEVNULL
        )
        ledger, _ = intelligence.read_dev(out / "ledger.json")
        return ledger

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def test_witnesses_tell_a_part_from_its_mirror_images(self):
        # A reflection or turn that keeps the box keeps the volume and the area
        # too. So only a witness can tell a part from the same part with its
        # feature at the wrong end, unless the part itself is symmetric.
        # The local axes that each family may be reflected along:
        symmetric = {
            "xyz": "ring ball torus groove rounded pebble facets",
            "xy": "cone dome rim crown root sink",
            "z": "sector cove bevel",
        }
        mirrors = {f: axes for axes, fs in symmetric.items() for f in fs.split()}
        self.assertEqual(set(mirrors), set(suites.FEATURE_FAMILIES))
        # The local axes that may trade places, when their extents agree.
        trades = {
            f: [0, 1] for f in "ring cone dome torus groove rim crown root".split()
        }
        trades.update(pebble=[1, 2], facets=[1, 2])
        orders = list(itertools.permutations(range(3)))
        signs = list(itertools.product((1, -1), repeat=3))
        records, same = [], {}
        for family in suites.FEATURE_FAMILIES:
            chosen = {}
            for i in range(2000):
                group = f"precision-{family}-{i}"
                raw = precision.setting(group, 1)[0]
                # Each share and variation, and a block as deep as it is high.
                cube = 10 + raw[8] % 9 == 5 + raw[5] % 9
                other = raw[9] % 2 if family == "sector" else cube
                chosen.setdefault((raw[6] % 4, raw[7] % 2, other), group)
            self.assertEqual(len(chosen), 16)
            first = next(iter(chosen.values()))
            for group, order, sign in itertools.product(chosen.values(), orders, signs):
                doc = features.case(group, group, family, 0)
                box, points = (doc["expected"][k] for k in ("bbox", "witnesses"))
                size = [b - a for a, b in zip(box["min"], box["max"])]
                if any(abs(size[i] - size[order[i]]) > 1e-9 for i in range(3)):
                    continue
                middle = [(a + b) / 2 for a, b in zip(box["min"], box["max"])]
                moved = [i for i in range(3) if order[i] != i]
                flips = {a for a, way in zip("xyz", sign) if way < 0}
                symmetry = flips <= set(mirrors[family]) and (
                    not moved or family == "ball" or moved == trades.get(family)
                )
                # One group shows that the lists above claim nothing false.
                if symmetry and group != first:
                    continue
                keys = (f"{group}-{len(same)}-{n}" for n in range(99))
                key = next(k for k in keys if not intelligence.holdout(k))
                same[key] = symmetry
                doc["history"]["id"] = key
                doc["expected"]["witnesses"] = [
                    (
                        [
                            m + way * (p[i] - middle[i])
                            for m, way, i in zip(middle, sign, order)
                        ],
                        solid,
                    )
                    for p, solid in points
                ]
                records.append((key, suites.encode(doc)))
        rows = self.judged(records, "mirrored")["rows"]
        self.assertEqual({r["id"] for r in rows}, set(same))
        for row in rows:
            with self.subTest(row["id"]):
                verdict = "match" if same[row["id"]] else "mismatch"
                self.assertEqual(row["verdict"], verdict, row.get("cause"))

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def test_a_wrong_feature_never_matches_its_closed_form(self):
        def dropped(f):
            f.pop()

        def resized(f):
            key = "radius" if f[-1]["type"] == "fillet" else "distance"
            f[-1][key] *= 0.98

        def shortened(f):
            f[-1]["to"] -= 0.01

        def mirrored(f):
            f[-1]["from"], f[-1]["to"] = -f[-1]["to"], -f[-1]["from"]

        def swapped(f):
            blend = f[-1]
            if blend["type"] == "fillet":
                blend.update(type="chamfer", distance=blend.pop("radius"))
            else:
                blend.update(type="fillet", radius=blend.pop("distance"))

        def moved(f, *far):
            # As far as `far` allows, but not out of the end of the shaft.
            (circle,) = f[-1]["profiles"][0]["profile"]["outer"]["segments"]
            room = f[0]["to"] / 2 - circle["radius"]
            circle["center"][1] += min(0.6 * room, *far)

        def lowered(f):
            moved(f, math.inf)

        def nudged(f):
            (circle,) = f[-1]["profiles"][0]["profile"]["outer"]["segments"]
            moved(f, circle["radius"] / 4)

        def aside(f):
            # A hole or a boss that stands a quarter of its radius off its axis,
            # between two of the witnesses.
            added = next(g for g in f[1:] if g["type"] == "extrude")
            placed = added["profiles"][0]
            (circle,) = placed["profile"]["outer"]["segments"]
            shift = circle["radius"] / 4 * math.sqrt(0.5)
            circle["center"] = [c + shift for c in circle["center"]]
            x, y = (placed["frame"][k] for k in "xy")
            for edge in f[-1].get("edges", []):
                if edge["type"] == "through":
                    edge["point"] = [
                        p + shift * (a + b) for p, a, b in zip(edge["point"], x, y)
                    ]

        def elsewhere(f):
            f[:] = mistakes.elsewhere(f)

        # A blend big enough that a wrong one is outside the loose band too.
        wanted = [
            (family, change, 0.9)
            for family, changes in (
                ("sector", (shortened, mirrored)),
                ("groove", (shortened, dropped)),
                ("rim", (dropped, resized, swapped)),
                ("root", (dropped, resized, swapped)),
                ("facets", (dropped, resized)),
                ("sink", (dropped, resized, swapped)),
            )
            for change in changes
        ]
        # The right feature in the wrong place is wrong at every size.
        wanted += [
            (family, change, share)
            for family, changes in (
                ("groove", (lowered, nudged)),
                ("rounded", (elsewhere,)),
                ("rim", (elsewhere,)),
                ("bevel", (elsewhere,)),
                ("crown", (elsewhere,)),
                ("sink", (elsewhere, aside)),
                ("root", (aside,)),
            )
            for change in changes
            for share in features.SHARES
            # So deep a countersink, moved, would run out of the side of its block.
            if (family, change, share) != ("sink", aside, 0.9)
        ]
        records = []
        for family, change, share in wanted:
            groups = (f"precision-{family}-{i}" for i in range(100))
            build = (features.case(g, g, family, 1) for g in groups)
            wrong = next(d for d in build if d["parameters"]["share"] == share)
            keys = (
                f"wrong-{family}-{change.__name__}-{share * 100:.0f}-{i}"
                for i in range(99)
            )
            key = next(k for k in keys if not intelligence.holdout(k))
            wrong["history"]["id"] = key
            change(wrong["history"]["features"])
            records.append((key, suites.encode(wrong)))
        # Where a witness is matters, not how blurred the surface beside it is.
        for deflection in ("1e-3", "1e-4"):
            options = ("--deflection", deflection)
            rows = self.judged(records, "wrong-" + deflection, *options)["rows"]
            self.assertEqual({r["id"] for r in rows}, {key for key, _ in records})
            for row in rows:
                with self.subTest(row["id"], deflection=deflection):
                    self.assertEqual(row["verdict"], "mismatch", row)

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def test_selectors_name_edges_or_are_refused(self):
        def replay(outlines, *edges):
            blend = dict(type="chamfer", name="c", distance=0.5, edges=list(edges))
            blanks = []
            for outline in outlines:
                blanks.append(precision.prism("join", [0, 0, 0], 0, 10, 1, 1))
                profile = blanks[-1]["profiles"][0]["profile"]
                profile["outer"] = features.polygon(*outline)
            reply = self.replayed(2, *blanks, blend)
            body = reply.get("body")
            return body["faces"] if body else reply["reason"]

        block = [[(0, 0), (20, 0), (20, 14), (0, 14)]]
        slope = [1 / math.sqrt(2), 1 / math.sqrt(2), 0]

        def point(kind, *p):
            return dict(type=kind, point=list(p))

        def along(kind, *d):
            return dict(type=kind, direction=list(d))

        # One face for every chamfer, however often its edge is named.
        for edges, faces in (
            ([point("through", 20, 14, 3)], 7),
            ([point("nearest", 21, 15, 5)], 7),
            ([point("nearest", 21, 15, 5), point("through", 20, 14, 3)], 7),
            ([along("parallel", 0, 0, -1)], 10),
            ([along("extreme", 1, 0, 0), along("extreme", -1, 0, 0)], 14),
            ([along("face", 0, 0, 1)], 10),
        ):
            with self.subTest(edges):
                self.assertEqual(replay(block, *edges), faces)
        for edge, reason in (
            # The middle of a face, a corner, the body's centre, and a near tie.
            (point("through", 20, 7, 5), "matches no edge"),
            (point("through", 0, 0, 0), "ambiguous"),
            (point("nearest", 10, 7, 5), "ambiguous"),
            (point("nearest", 25, 7, 5.00001), "ambiguous"),
            (along("parallel", *slope), "matches no edge"),
            (along("extreme", 0, 0, 2), "not a unit vector"),
        ):
            with self.subTest(edge):
                self.assertIn(reason, replay(block, edge))
        # Two joined halves are one block. Its long edge is not split in two.
        halves = [[(a, 0), (a + 10, 0), (a + 10, 14), (a, 14)] for a in (0, 10)]
        self.assertEqual(replay(halves, point("nearest", 10, -1, -1)), 7)
        # Two walls that turn by less than 0.1 rad meet in a smooth edge.
        for rise, wanted in ((0.8, "selector matches no edge"), (1.2, 8)):
            kinked = [[(0, 0), (10, 0), (20, rise), (20, 14), (0, 14)]]
            self.assertEqual(replay(kinked, point("through", 10, 0, 5)), wanted)
        # A blend runs on where the next edge turns by less than that, and stops
        # at a sharper turn. Here the edge is on top, along the first wall.
        for rise, faces in ((0.8, 9), (1.2, 8)):
            kinked = [[(0, 0), (10, 0), (20, rise), (20, 14), (0, 14)]]
            self.assertEqual(replay(kinked, point("through", 5, 0, 10)), faces)

    def replayed(self, version, *steps):
        history = dict(format=f"lupabench.history/{version}", id="s", features=steps)
        options = dict(mesh=True, deflection=0.1)
        return probes.call(
            OCCT, dict(op="replay", id="s", options=options, history=history)
        )

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def test_the_mark_of_a_probe_does_not_smuggle_in_a_newer_feature(self):
        block = precision.prism("new", [0, 0, 0], 0, 10, 20, 14)
        fillet = dict(type="fillet", name="f", radius=1, edges=[dict(type="all")])
        reply = self.replayed(1, block, dict(fillet, fixture=probes.FORMAT))
        self.assertEqual((reply["status"], reply["feature"]), ("unsupported", "fillet"))

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def test_only_version_two_joins_the_faces_a_boolean_split(self):
        # Two halves of one block. Version 1 replays keep the counts that earlier
        # ledgers recorded. A version 2 selector must see one edge, not two.
        halves = [
            precision.prism(op, [x, 0, 0], 0, 10, 10, 14)
            for op, x in (("new", 0), ("join", 10))
        ]
        for version, counts in ((1, (10, 20, 12)), (2, (6, 12, 8))):
            with self.subTest(version):
                body = self.replayed(version, *halves)["body"]
                actual = tuple(body[k] for k in ("faces", "edges", "vertices"))
                self.assertEqual(actual, counts)

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def test_probe_rejects_wrong_dimensions(self):
        for feature, volume, area, bounds in probes.fixtures():
            reply = probes.call(OCCT, probes.request(feature))
            self.assertEqual(
                probes.check(reply, volume, area, bounds), "properties-agree"
            )
            for wrong in ((volume * 1.001, area), (volume, area * 0.999)):
                self.assertEqual(
                    probes.check(reply, *wrong, bounds), "property-mismatch"
                )

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def test_independent_qualification_rejects_wrong_bore(self):
        subprocess.run(
            [OCCT.with_name("occt-test-part")],
            cwd=self.root,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        raw = (self.root / "drilled.step").read_bytes()
        self.args.reader = OCCT
        self.args.pins = campaign.pinned([OCCT])
        self.out.mkdir()
        for i, diameter in enumerate([4, 6]):
            key = f"drilled-{i}"
            self.assertFalse(intelligence.holdout(key))
            features = [
                precision.prism("new", [5, 10, 0], 0, 30, 10, 20),
                precision.prism("cut", [5, 10, 0], -1, 31, diameter),
            ]
            doc = dict(
                format="lupabench.case/1",
                history=dict(id=key, format="lupabench.history/1", features=features),
            )
            exchange.pair(self.root / "pairs", key, doc, raw)
        verdicts = exchange.paired(self.args, "check", self.root / "pairs", OCCT)
        self.assertEqual(verdicts, {"drilled-0": "match", "drilled-1": "mismatch"})

    def test_a_restored_executable_is_still_a_change(self):
        tool = self.root / "tool"
        link = self.root / "link"
        saved = self.root / "saved"
        shutil.copy2(TOY, tool)
        link.symlink_to(tool)

        def rewrite():
            data, times = tool.read_bytes(), tool.stat()
            tool.write_bytes(b"other")
            tool.write_bytes(data)
            os.utime(tool, ns=(times.st_atime_ns, times.st_mtime_ns))

        def rename():
            tool.rename(saved)
            tool.write_bytes(b"other")
            saved.replace(tool)

        def relink():
            link.unlink()
            link.symlink_to(TOY)
            link.unlink()
            link.symlink_to(tool)

        # An installation reached through a rollout link, as a file and a folder.
        entry = self.root / "entry"
        current = self.root / "current"
        (self.root / "one").mkdir()
        (self.root / "two").mkdir()
        shutil.copy2(TOY, self.root / "one" / "tool")
        shutil.copy2(TOY, self.root / "two" / "tool")
        current.symlink_to("one")
        entry.symlink_to("current/../current/tool")

        def rollout():
            for version in ("two", "one"):
                current.unlink()
                current.symlink_to(version)

        for path, change in (
            (tool, rewrite),
            (tool, rename),
            (link, relink),
            (entry, rollout),
            (current / "tool", rollout),
        ):
            with self.subTest(change.__name__):
                pins = campaign.pinned([path])
                campaign.unchanged(pins)
                time.sleep(0.02)  # Coarser than the kernel's timestamp clock.
                change()
                self.assertEqual(campaign.sha(path), pins[path][0])
                with self.assertRaisesRegex(ValueError, "executable changed"):
                    campaign.unchanged(pins)

    def test_symlink_loops_and_relative_paths(self):
        loop = self.root / "loop"
        original = os.readlink
        followed = []

        def readlink(path):
            followed.append(path)
            self.assertLess(len(followed), 100, "endless walk")
            loop.unlink()
            loop.symlink_to("loop")
            return original(path)

        # A loop from the start, then a valid link that becomes one when read.
        for target in ("loop", TOY):
            followed.clear()
            loop.unlink(missing_ok=True)
            loop.symlink_to(target)
            with self.subTest(target=target):
                with (
                    patch.object(os, "readlink", readlink),
                    self.assertRaises(OSError) as caught,
                ):
                    campaign.state(loop)
                self.assertEqual(caught.exception.errno, errno.ELOOP)

        (self.root / "bin").mkdir()
        shutil.copy2(TOY, self.root / "bin" / "tool")
        (self.root / "link").symlink_to("bin/tool")
        with contextlib.chdir(self.root):
            for name in ("bin/tool", "link"):
                self.assertEqual(
                    campaign.state(Path(name)), campaign.state(self.root / name)
                )

    def test_campaign_refuses_a_shard_from_a_swapped_adapter(self):
        self.args.adapter = self.root / "candidate"
        shutil.copy2(TOY, self.args.adapter)
        original = subprocess.run

        def swap(command, *rest, **kwargs):
            self.args.adapter.write_bytes(b"other")
            self.args.adapter.write_bytes(TOY.read_bytes())
            return original(command, *rest, **kwargs)

        time.sleep(0.02)
        with (
            patch.object(subprocess, "run", swap),
            self.assertRaisesRegex(ValueError, "executable changed"),
        ):
            self.run_parts()
        self.assertEqual(list(self.out.glob("part-*")), [])

    def test_campaign_refuses_a_shard_from_a_swapped_folder(self):
        live, spare = self.root / "live", self.root / "spare"
        for folder in (live, spare):
            folder.mkdir()
            shutil.copy2(TOY, folder / "candidate")
        with (spare / "candidate").open("ab") as f:
            f.write(b"another build")
        self.args.adapter = live / "candidate"
        original = subprocess.run

        def swap(command, *rest, **kwargs):
            live.rename(self.root / "saved")
            spare.rename(live)
            try:
                return original(command, *rest, **kwargs)
            finally:
                live.rename(spare)
                (self.root / "saved").rename(live)

        with (
            patch.object(subprocess, "run", swap),
            self.assertRaisesRegex(ValueError, "different executable"),
        ):
            self.run_parts()
        self.assertEqual(list(self.out.glob("part-*")), [])

        # An earlier version gave such shards a receipt and stopped before merging.
        def interrupt(command, *rest, **kwargs):
            if "merge" in command:
                raise KeyboardInterrupt
            return swap(command, *rest, **kwargs)

        with (
            patch.object(campaign, "built_by", lambda *_: None),
            patch.object(subprocess, "run", interrupt),
            self.assertRaises(KeyboardInterrupt),
        ):
            self.run_parts()
        self.assertEqual(len(list(self.out.glob("part-*"))), 2)
        with self.assertRaisesRegex(ValueError, "different executable"):
            self.run_parts()
        self.assertFalse((self.out / "combined").exists())

    def test_campaign_refuses_a_merge_from_a_swapped_cli(self):
        self.args.cli = self.root / "lupabench"
        shutil.copy2(CLI, self.args.cli)
        original = subprocess.run

        def swap(command, *rest, **kwargs):
            if "merge" not in command:
                return original(command, *rest, **kwargs)
            time.sleep(0.02)
            shutil.copy2(TOY, self.args.cli)
            shutil.copy2(CLI, self.args.cli)
            return original(command, *rest, **kwargs)

        for attempt in ("first merge", "resumed merge"):
            with (
                self.subTest(attempt),
                patch.object(subprocess, "run", swap),
                self.assertRaisesRegex(ValueError, "executable changed"),
            ):
                self.run_parts()
            self.assertEqual(len(list(self.out.glob("part-*"))), 2)
            self.assertFalse((self.out / "combined").exists())
        self.run_parts()
        self.assertTrue((self.out / "combined").exists())

    def test_adapter_paths_with_spaces_are_refused_before_any_work(self):
        folder = self.root / "kernel builds"
        folder.mkdir()
        spaced = folder / "candidate"
        shutil.copy2(TOY, spaced)
        self.args.output = self.root / "never"
        for tool, roles in (
            (exchange.trial, ("reader", "adapter")),
            (adjudicate.replay, ("reader", "replay")),
            (campaign.run, ("adapter",)),
        ):
            for role in roles:
                args = SimpleNamespace(**vars(self.args), reader=TOY, replay=TOY)
                setattr(args, role, spaced)
                with (
                    self.subTest(tool=tool.__module__, role=role),
                    self.assertRaisesRegex(ValueError, "without arguments or spaces"),
                ):
                    tool(args)
        self.assertFalse(list(self.root.glob("never/[!l]*")))

    def test_probe_refuses_a_swapped_adapter(self):
        adapter = self.root / "candidate"
        shutil.copy2(TOY, adapter)
        original = probes.call

        def swap(path, request):
            reply = original(path, request)
            if request["op"] == "hello":
                time.sleep(0.02)
                shutil.copy2(TOY, adapter)
            return reply

        with (
            patch.object(probes, "call", swap),
            self.assertRaisesRegex(ValueError, "executable changed"),
        ):
            probes.probe(adapter)

    def test_shared_geometry_ids_are_ambiguous(self):
        class Column(list):
            def __iter__(self):
                return (SimpleNamespace(as_py=lambda v=v: v) for v in self.to_pylist())

            def to_pylist(self):
                return self[:]

        class Batch:
            def __init__(self, rows):
                self.rows = rows

            def column(self, name):
                return Column([row[name] for row in self.rows])

            def take(self, indices):
                rows = [self.rows[i] for i in indices]
                return SimpleNamespace(to_pylist=lambda: rows)

        geometry = [dict(id="a", step=b"chosen"), dict(id="b", step=b"other")]
        code = [dict(id="a", code="program a"), dict(id="b", code="program b")]
        for folder in ("geometry", "code"):
            (self.root / folder).mkdir()
            (self.root / folder / "0.parquet").touch()

        def opened(path):
            rows = geometry if path.parent.name == "geometry" else code
            return SimpleNamespace(iter_batches=lambda **_: [Batch(rows)])

        parquet = SimpleNamespace(ParquetFile=opened)
        modules = {
            "pyarrow": SimpleNamespace(parquet=parquet),
            "pyarrow.parquet": parquet,
        }
        key = exchange.step_key(b"chosen")
        with patch.dict(sys.modules, modules):
            found = exchange.programs(self.root, {key}, arcade=True)
            self.assertEqual(found, {key: b"program a"})
            geometry[1]["id"] = "a"
            with self.assertRaisesRegex(ValueError, "duplicate geometry"):
                exchange.programs(self.root, {key}, arcade=True)

    @unittest.skipUnless(OCCT, "requires the optional OCCT probe build")
    def test_trial_stages_and_swapped_candidate(self):
        subprocess.run(
            [OCCT.with_name("occt-test-part")],
            cwd=self.root,
            check=True,
            stdout=subprocess.DEVNULL,
        )
        step = (self.root / "drilled.step").read_bytes()
        # The file is dated, so pad it until its digest is a development case.
        while intelligence.holdout(key := exchange.step_key(step)):
            step += b"\n"
        plane = "cq.Plane(origin=(5,10,0),normal=(0,0,1),xDir=(1,0,0))"
        source = (
            "import cadquery as cq\nimport math\n"
            f"result = cq.Workplane({plane}).rect(10,20).extrude(30)\n"
            f"result = result.cut(cq.Workplane({plane}).circle(2).extrude(30))\n"
            "final_result = result"
        )
        suite = self.root / "external"
        suites.write_suite(suite, "external", "arcade@test", "CC-BY-4.0", [(key, step)])
        # The candidate finds its engine beside itself, as linked builds do.
        shutil.copy2(TOY, self.root / "engine")
        candidate = self.root / "candidate"
        candidate.write_text('#!/bin/sh\nexec "$(dirname "$0")/engine"\n')
        candidate.chmod(0o755)
        args = SimpleNamespace(
            cli=CLI,
            suite=suite,
            training=self.root / "empty",
            adapter=candidate,
            reader=OCCT,
            count=1,
            seed=1,
            jobs=1,
            output=self.root / "with a space" / "trial",
        )

        def attempt():
            with (
                patch.object(exchange, "programs", lambda *_: {key: source.encode()}),
                redirect_stdout(io.StringIO()),
            ):
                exchange.trial(args)

        attempt()
        report = json.loads((args.output / "exchange.json").read_bytes())
        self.assertEqual(report["adapter"], campaign.sha(candidate))
        self.assertEqual(report["rows"][key]["qualification"], "match")
        self.assertEqual(report["rows"][key]["replay"], "unsupported-feature")

        original = subprocess.run

        def swap(command, *rest, **kwargs):
            if "run" not in command:
                return original(command, *rest, **kwargs)
            # Another engine stands in for the candidate while a stage runs.
            saved = candidate.read_bytes()
            candidate.write_bytes(OCCT.read_bytes())
            try:
                return original(command, *rest, **kwargs)
            finally:
                candidate.write_bytes(saved)

        args.output = self.root / "swapped"
        with (
            patch.object(subprocess, "run", swap),
            self.assertRaisesRegex(ValueError, "executable changed"),
        ):
            attempt()
        self.assertFalse((args.output / "exchange.json").exists())


if __name__ == "__main__":
    unittest.main()
