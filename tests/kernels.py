"""The kernel list, and the one command that fetches, builds and tests a kernel from it."""

import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest

ROOT = Path(__file__).resolve().parents[1]
CLI = Path(sys.argv[1]).resolve()
TOY = Path(sys.argv[2]).resolve()
sys.argv = sys.argv[:1]


class Kernels(unittest.TestCase):
    """A copy of the tools beside a list with the toy kernel, which has a repository of its own."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=CLI.parent)
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "lupabench"
        self.source = Path(temp.name) / "toy"
        for name in ("tools", "baselines"):
            shutil.copytree(ROOT / name, self.root / name)
        (self.root / "target/release").mkdir(parents=True)
        (self.root / "target/release/lupabench").symlink_to(CLI)
        # The programs of this repository are built already.
        (self.root / "bin").mkdir()
        self.script(self.root / "bin/cargo", "")
        self.source.mkdir()
        self.git("init", "--quiet", "--initial-branch=main")
        self.first = self.commit("first")
        self.entry = dict(
            source=str(self.source),
            ref="main",
            build=f"sh build.sh {TOY}",
            adapter="out/adapter",
            pools=dict(features="report", refusals="baselines/toy.json"),
        )

    def script(self, path, text):
        path.write_text("#!/bin/sh\n" + text)
        path.chmod(0o700)

    def git(self, *words, cwd=None):
        name = ["-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "core.hooksPath=/dev/null"]
        done = subprocess.run(
            ["git", *name, *words], cwd=cwd or self.source, check=True, capture_output=True, text=True
        )
        return done.stdout.strip()

    def commit(self, text, build='mkdir -p out && cp "$1" out/adapter'):
        """A new commit of the kernel. Its build says which one it is."""
        (self.source / "build.sh").write_text(f"echo built {text}\n{build}\n")
        self.git("add", "build.sh")
        self.git("commit", "--quiet", "--message", text)
        return self.git("rev-parse", "HEAD")

    def write(self, **entries):
        text = ""
        for name, entry in entries.items():
            pools = entry["pools"]
            text += f"[{name}]\n" + "".join(
                f"{k} = {json.dumps(v)}\n" for k, v in entry.items() if k != "pools"
            )
            text += f"[{name}.pools]\n" + "".join(
                f"{k} = {json.dumps(v)}\n" for k, v in pools.items()
            )
        (self.root / "kernels.toml").write_text(text)

    def call(self, *words, **env):
        path = f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}"
        return subprocess.run(
            [sys.executable, "-B", "tools/kernel.py", *words],
            cwd=self.root,
            capture_output=True,
            text=True,
            env={**os.environ, "PATH": path, "GITHUB_STEP_SUMMARY": str(self.root / "summary.md"), **env},
        )

    def passes(self, *words, **env):
        done = self.call(*words, **env)
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        return done.stdout

    def fails(self, text, *words, **env):
        done = self.call(*words, **env)
        self.assertNotEqual(done.returncode, 0)
        self.assertIn(text, done.stdout + done.stderr)
        self.assertNotIn("Traceback", done.stderr)
        return done

    def held(self, cases, **changes):
        pins = (ROOT / "baselines/generated-v2.sha256").read_text().split()
        suite = dict(manifest=pins[pins.index("refusals/manifest.json") - 1])
        run = dict(split="dev", seed=1, count=None, kernel="toy", experiment=suite) | changes
        (self.root / "baselines/toy.json").write_text(json.dumps(dict(run=run, cases=cases)))

    def test_one_command_fetches_builds_and_holds_a_kernel_to_its_baseline(self):
        # Without a baseline the pool is only a report, and leaves the first one.
        entry = self.entry | dict(pools=dict(refusals="report"))
        self.write(toy=entry)
        out = self.passes("run", "toy")
        self.assertIn(f"toy {self.first}\nbuilt first\n", out)
        [results] = (self.root / "results/toy").glob(f"{self.first[:12]}-*/refusals")
        candidate = results / "baseline-candidate.json"
        baseline = json.loads(candidate.read_text())
        self.assertEqual(len(baseline["cases"]), 1520)
        self.assertIn(f"Kernel toy at `{self.first}`", (self.root / "summary.md").read_text())

        # The same commit goes on from what is there, and is held to its verdicts.
        shutil.copy(candidate, self.root / "baselines/toy.json")
        self.write(toy=entry | dict(pools=dict(refusals="baselines/toy.json")))
        before = (results / "combined/ledger.json").stat().st_ino
        self.assertIn("lupabench gate: pass (1520 baseline cases", self.call("run", "toy").stderr)
        self.assertEqual((results / "combined/ledger.json").stat().st_ino, before)

        # A case that got worse fails the run, and so does a build that fails.
        case, _ = min(baseline["cases"].items())
        baseline["cases"][case] = "match"
        (self.root / "baselines/toy.json").write_text(json.dumps(baseline))
        self.fails(f"{case}: match -> ", "run", "toy")
        self.commit("second", build="exit 3")
        self.fails("exit status 3", "run", "toy")
        self.assertEqual(list((self.root / "results/toy").iterdir()), [results.parent])

    def test_one_command_compares_the_newest_versions_of_all_kernels(self):
        second = self.commit("second")
        entry = self.entry | dict(pools=dict(features="report"))
        self.write(toy=entry, twin=entry | dict(ref=self.first), broken=entry | dict(build="exit 3"))
        words = ("compare", "toy", "twin", "--pools", "boundary", "--parts", "0")
        out = self.passes(*words)
        self.assertRegex(out, rf"\| toy \| 0\.1\.0 \| `{second[:12]}` \|")
        self.assertRegex(out, rf"\| twin \| 0\.1\.0 \| `{self.first[:12]}` \|")
        self.assertIn("### boundary", out)
        self.assertIn("The kernels do not differ in any case.", out)
        [path] = (self.root / "results/compare").glob("20*/comparison.json")
        report = json.loads(path.read_bytes())
        [pool] = report["pools"]
        self.assertEqual((pool["cases"], pool["scored"]), (2520, 2520))
        self.assertEqual([k["commit"] for k in report["kernels"]], [second, self.first])
        self.assertEqual([k["source"] for k in report["kernels"]], [str(self.source)] * 2)
        # Another version than the one in the list.
        self.assertIn(self.first[:12], self.passes("compare", f"toy@{self.first}", *words[3:]))
        # Without a name it is every kernel, and none of them is left out in silence.
        self.fails("exit status 3", "compare", *words[3:])
        self.fails("no kernel wrong in kernels.toml", "compare", "toy", "wrong", *words[3:])
        self.fails("need the independent reader", "compare", "toy", "--pools", "abc")
        self.fails("invalid choice: 'refusals'", "compare", "toy", "--pools", "refusals")

    def test_one_command_takes_the_newest_versions_through_the_trial(self):
        """tests/trial.py has the trial itself. Here it only says what it was called with."""
        (self.root / "designs").mkdir()
        (self.root / "designs/clevis.json").write_text("{}")
        (self.root / "tools/trial.py").write_text("import sys\nprint(*sys.argv[1:])\n")
        second = self.commit("second", build='mkdir -p out && cp "$1" out/adapter && echo > out/adapter.wasm')
        entry = self.entry | dict(pools=dict(refusals="report"))
        self.write(toy=entry, twin=entry | dict(ref=self.first))
        text = (self.root / "kernels.toml").read_text()
        wasm = dict(build="cp out/adapter.wasm out/files.wasm", adapter="out/adapter.wasm", translators="out/files.wasm")
        (self.root / "kernels.toml").write_text(text + "[toy.wasm]\n" + "".join(f"{k} = {json.dumps(v)}\n" for k, v in wasm.items()))
        said = self.passes("trial", "--hosts", "node", "--rounds", "2").splitlines()[-1]
        self.assertTrue(said.startswith(f"{self.root.resolve()}/designs/clevis.json --cli "), said)
        home = f"{self.root.resolve()}/.lupabench"
        self.assertIn(f" --kernel toy {home}/toy/out/adapter {home}/toy/out/files.wasm {self.source} {second} ", said)
        # It has no build for a browser.
        self.assertIn(f" --kernel twin {home}/twin/out/adapter - {self.source} {self.first} ", said)
        self.assertTrue(said.endswith(" --output results/trial --rounds 2 --hosts node"), said)
        # And nobody needs one for the desktop alone.
        said = self.passes("trial", f"toy@{self.first}", "--hosts").splitlines()[-1]
        self.assertIn(f" --kernel toy {home}/toy/out/adapter - {self.source} {self.first} ", said)
        self.assertNotIn("twin", said)
        self.assertTrue(said.endswith(" --rounds 3 --hosts"), said)

    def test_one_command_saves_the_designs_with_the_newest_versions(self):
        """tests/start_files.py has the rest. Here it only says what it was called with."""
        (self.root / "designs").mkdir()
        for name in "clevis", "jar-lid":
            (self.root / f"designs/{name}.json").write_text("{}")
        (self.root / "tools/start_files.py").write_text("import sys\nprint(*sys.argv[1:])\n")
        entry = self.entry | dict(pools=dict(refusals="report"))
        self.write(toy=entry, twin=entry | dict(ref=self.first))
        root = self.root.resolve()
        said = self.passes("files").splitlines()[-1]
        self.assertTrue(said.startswith(f"{root}/designs/clevis.json {root}/designs/jar-lid.json --cli "), said)
        kernels = " ".join(f"--kernel {name} {root}/.lupabench/{name}/out/adapter" for name in ("toy", "twin"))
        self.assertTrue(said.endswith(f" {kernels} --output results/start-files"), said)
        said = self.passes("files", "toy", "--designs", str(root / "designs/jar-lid.json")).splitlines()[-1]
        self.assertTrue(said.startswith(f"{root}/designs/jar-lid.json --cli "), said)
        self.assertNotIn("twin", said)

    def test_the_quick_check_agrees_with_the_whole_pools(self):
        entry = self.entry | dict(pools=dict(refusals="report", deepcad="report", synthetic="report"))
        self.write(toy=entry)
        self.passes("run", "toy", "--pools", "refusals")
        [whole] = (self.root / "results/toy").glob("*/refusals")
        baseline = json.loads((whole / "baseline-candidate.json").read_text())
        held = self.root / "baselines/toy.json"
        held.write_text(json.dumps(baseline))
        self.write(toy=entry | dict(pools=entry["pools"] | dict(refusals="baselines/toy.json")))

        def rows(folder):
            found = json.loads((folder / "combined/ledger.json").read_text())["rows"]
            return {r["id"]: {k: v for k, v in r.items() if k != "ms"} for r in found}

        # Only the generated pools have a quick part. The others are left out.
        done = self.call("run", "toy", "--quick")
        self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
        self.assertIn("lupabench gate: pass (578 baseline cases", done.stderr)
        [part] = (self.root / "results/toy").glob("*-quick/*")
        self.assertEqual(part.name, "refusals")
        some, every = rows(part), rows(whole)
        self.assertEqual(some, {key: every[key] for key in some})
        self.assertRegex((self.root / "summary.md").read_text(), r"The quick check took \d+ seconds")
        # Nobody can take its few cases for a new baseline.
        self.assertFalse((part / "baseline-candidate.json").exists())
        words = ["baseline", "--ledger", part / "combined/ledger.json", "--output", held]
        subprocess.run([CLI, *words], check=True)
        self.fails("does not hold the scheduled cases", "run", "toy", "--quick")
        held.write_text(json.dumps(baseline))
        # A pool that is named is never left out without a word.
        for pools in (["deepcad"], ["generated", "deepcad"], ["refusals", "synthetic"]):
            self.fails(f"the quick check has no part of {pools[-1]}", "run", "toy", "--quick", "--pools", *pools)

        # It is held to the baseline of the whole pool, for its own cases.
        inside, outside = min(some), min(every.keys() - some.keys())
        for case, passes in ((outside, True), (inside, False)):
            better = baseline["cases"] | {case: "match"}
            self.assertNotEqual(baseline["cases"][case], "match")
            held.write_text(json.dumps(baseline | dict(cases=better)))
            done = self.call("run", "toy", "--quick")
            self.assertEqual(done.returncode == 0, passes, done.stderr)
        self.assertIn(f"{inside}: match -> ", done.stderr)

        # Without a baseline nothing says what broke, and a green check would hide wrong answers.
        self.write(toy=entry)
        self.fails("failed: refusals", "run", "toy", "--quick")
        self.assertIn("nothing says what broke", (self.root / "summary.md").read_text())

        # Two builds are compared on the same cases, also without one.
        second = self.commit("second")
        self.passes("run", "toy", "--quick", "--ref", second, "--against", self.first)
        self.assertIn("No case differs from the build before. 578 compared.", (self.root / "summary.md").read_text())
        # Requests that have to be refused have no speed to hold, and the report says so.
        self.assertIn("Not measured: refusals never are", (self.root / "summary.md").read_text())

    def test_one_command_compares_two_builds(self):
        entry = self.entry | dict(pools=dict(precision="strict", features="report"))
        self.write(toy=entry)
        # The second build lengthens every prism. Its adapter answers in the same words.
        skewed = "mkdir -p out && printf '#!/bin/sh\\nLUPABENCH_TOY_SKEW=5 exec %s\\n' \"$1\" > out/adapter && chmod +x out/adapter"
        second = self.commit("second", build=skewed)
        summary = self.root / "summary.md"

        def run(*words, passes):
            summary.unlink(missing_ok=True)
            done = self.call("run", "toy", "--pools", "precision", *words, SMALLER="5")
            self.assertEqual(done.returncode == 0, passes, done.stdout + done.stderr)
            return done, summary.read_text() if summary.exists() else ""

        _, text = run("--against", self.first, passes=False)
        self.assertIn(f"Kernel toy at `{self.first}`, to compare with", text)
        self.assertIn(f"Kernel toy at `{second}`\n", text)
        self.assertIn("**Changes** against the build before: ", text)
        self.assertIn("| match | mismatch (wrong) |", text)
        # The older build gets these parts right, so it says what is right for a smaller one.
        self.assertRegex(text, r"\*\*Cut down to 1 step and \d+ curves?\*\*, .* It is right in another build of toy [0-9.]+\.")
        # No case is left that both get right.
        self.assertIn("**Speed and memory.** Not measured", text)
        # Both builds can be run again. The command of the report uses the later one.
        [command] = [x for x in text.splitlines() if " case --suite" in x][:1]
        before = command.replace(".lupabench/toy/", ".lupabench/toy.before/")
        self.assertRegex(before, " --build [0-9a-f]{12}")
        for command, verdict in (
            (command, "mismatch"),
            (re.sub(" --build [0-9a-f]+", "", before), "match"),
        ):
            done = subprocess.run(["bash", "-c", command], cwd=self.root, capture_output=True, text=True)
            self.assertEqual(json.loads(done.stdout)["verdict"], verdict, done.stderr)

        # The other way round every change is for the better, though most cases still fail:
        # the baseline has no say here.
        # Only the speed is unknown, because no part is right in both.
        done, text = run("--ref", self.first, "--against", second, passes=False)
        self.assertNotIn("failed: precision", done.stdout + done.stderr)
        self.assertIn("**Speed and memory.** Not measured", text)
        self.assertIn(" 0 worse, ", text)
        self.assertIn("| mismatch (wrong) | match |", text)

        # A commit that changes nothing. Its times are compared as well.
        self.git("checkout", "--quiet", "--detach", self.first)
        third = self.commit("third")
        _, text = run("--ref", third, "--against", self.first, passes=True)
        self.assertIn("No case differs from the build before", text)
        self.assertIn("| CPU time | all |", text)

        # A build that cannot be timed. Its speed is unknown, so the run fails.
        timed = "case $(ps -o comm= $PPID) in time) exit 3 ;; esac"
        self.commit("untimed", build=f"mkdir -p out && printf '#!/bin/sh\\n%s\\nexec %s\\n' '{timed}' \"$1\" > out/adapter && chmod +x out/adapter")
        untimed = self.git("rev-parse", "HEAD")
        done, text = run("--ref", untimed, "--against", self.first, passes=False)
        self.assertIn("No case differs from the build before", text)
        self.assertIn("**Speed and memory** could not be measured", text)
        self.assertIn("failed on a case that it got right before", done.stderr)

        done, _ = run("--ref", self.first, "--against", self.first, passes=False)
        self.assertIn(f"both builds are commit {self.first}", done.stderr)
        done, _ = run("--against", "nothing", passes=False)
        self.assertIn("cannot fetch nothing", done.stderr)
        # Without a finished run there is nothing to compare with.
        self.commit("fourth", build="mkdir -p out && echo '#!/bin/false' > out/adapter && chmod +x out/adapter")
        done, _ = run("--ref", self.first, "--against", self.git("rev-parse", "HEAD"), passes=False)
        self.assertIn("nothing to compare with", done.stderr)

    def test_the_speed_is_held_to_the_build_that_the_list_names(self):
        entry = self.entry | dict(pools=dict(precision="strict", refusals="report"), speed=self.first)
        summary = self.root / "summary.md"
        # The toy kernel gets only a few parts right.
        tool = self.root / "tools/kernel.py"
        self.assertIn("TIMED = 100\n", tool.read_text())
        tool.write_text(tool.read_text().replace("TIMED = 100\n", "TIMED = 20\n"))

        def speed(*words, status=0, **changes):
            self.write(toy=entry | changes)
            summary.unlink(missing_ok=True)
            done = self.call("speed", "toy", *words)
            self.assertEqual(done.returncode, status, done.stdout + done.stderr)
            return done, summary.read_text()

        self.assertIn(f"both builds are commit `{self.first}`", speed()[1])
        self.assertFalse((self.root / "results").exists())
        third = self.commit("third")
        done, text = speed()
        self.assertIn(f"Kernel toy at `{third}`, against `{self.first}`", text)
        self.assertIn("of 20 parts that both builds get right, 9 times each", text)
        self.assertIn("built first\n", done.stdout)
        # The slower build fails. The older one is not built again.
        waits = "mkdir -p out && printf '#!/bin/sh\\nsleep 0.02\\nexec %s\\n' \"$1\" > out/adapter && chmod +x out/adapter"
        self.commit("slow", build=waits)
        done, text = speed(status=1)
        self.assertIn("**slower** in all", text)
        self.assertNotIn("built first\n", done.stdout)
        self.assertIn("built slow\n", done.stdout)
        # Unless it is built in another way.
        done, _ = speed(status=1, build=f"true; {entry['build']}")
        self.assertIn("built first\n", done.stdout)
        # Another build to compare with, and none at all.
        self.assertIn("Not compared: both", speed("--against", "main")[1])
        del entry["speed"]
        self.assertIn("names no build", speed()[1])
        # With too few parts the answer would be about something else.
        tool.write_text(tool.read_text().replace("TIMED = 20\n", "TIMED = 1000\n"))
        done, text = speed("--against", self.first, status=2)
        self.assertIn("could not be measured", text)
        self.assertIn("the sample has 1000", done.stderr)

    def test_a_build_is_the_commit_that_was_asked_for(self):
        self.held({"a": "match"})
        self.write(toy=self.entry)
        second = self.commit("second")
        self.git("tag", "--annotate", "v1", "--message", "one", self.first)
        self.git("branch", "old", self.first)
        checkout = self.root / ".lupabench/toy"
        for ref, commit in (("main", second), ("v1", self.first), ("old", self.first), (second, second)):
            with self.subTest(ref=ref):
                self.assertIn(f"toy {commit}\nbuilt", self.passes("build", "toy", "--ref", ref))
                self.assertEqual(self.git("rev-parse", "HEAD", cwd=checkout), commit)
                chosen = self.passes("matrix", "--kernel", "toy", "--ref", ref, "x=generated")
                self.assertEqual(json.loads(chosen.removeprefix("x=")), [dict(name="toy", commit=commit)])
        self.fails("cannot fetch nothing", "build", "toy", "--ref", "nothing")

        # Your own checkout is another source.
        copy = self.root / "copy"
        self.git("clone", "--quiet", str(self.source), str(copy))
        (copy / "build.sh").write_text((copy / "build.sh").read_text().replace("second", "mine"))
        self.git("commit", "--quiet", "--all", "--message", "mine", cwd=copy)
        self.assertIn("built mine", self.passes("build", "toy", "--source", str(copy)))
        # Its path counts from here, and not from the folder that it is fetched into.
        self.git("commit", "--quiet", "--allow-empty", "--message", "next", cwd=copy)
        self.assertIn(self.git("rev-parse", "HEAD", cwd=copy), self.passes("fetch", "toy", "--source", "copy"))

        # Work in the checkout is neither lost nor tested under the name of a commit.
        (checkout / "build.sh").write_text("exit 1\n")
        self.fails("has changes", "build", "toy")
        self.assertEqual((checkout / "build.sh").read_text(), "exit 1\n")
        self.git("checkout", "--quiet", "build.sh", cwd=checkout)
        # The same holds for a file that git ignores and a later commit brings along.
        (checkout / ".git/info/exclude").write_text("notes\n")
        (checkout / "notes").write_text("mine\n")
        (self.source / "notes").write_text("theirs\n")
        self.git("add", "notes")
        self.commit("third")
        self.fails("notes", "build", "toy")
        self.assertEqual((checkout / "notes").read_text(), "mine\n")
        # A folder without a repository belongs to the repository around it.
        self.git("init", "--quiet", str(self.root))
        shutil.rmtree(checkout / ".git")
        self.fails("is not a git checkout", "build", "toy")

    def test_an_adapter_of_this_repository_is_built_with_the_checkout_it_is_built_in(self):
        # Two checkouts of springrep are compared with each other. Cargo is a stand-in.
        said = self.root / "said"
        self.script(self.root / "bin/cargo", f'echo "$PWD $*" >> {said}\n')
        self.script(self.root / "bin/rustup", "")
        shutil.copy(ROOT / "Cargo.lock", self.root)
        path = f"{self.root / 'bin'}{os.pathsep}{os.environ['PATH']}"
        for name in ("springrep", "springrep.before"):
            folder = self.root / ".lupabench" / name
            folder.mkdir(parents=True)
            command = ["sh", "../../tools/springrep/build.sh"]
            subprocess.run(command, cwd=folder, check=True, env={**os.environ, "PATH": path})
            package = folder / "target/adapter"
            needs = tomllib.loads((package / "Cargo.toml").read_text())["dependencies"]
            self.assertEqual((package / needs["springrep"]["path"]).resolve(), folder.resolve())
            self.assertEqual((package / needs["lupabench"]["path"]).resolve(), self.root.resolve())
            self.assertTrue((package / "src/main.rs").is_file())
            self.assertEqual(
                said.read_text().splitlines()[-1],
                f"{folder} build --release --manifest-path target/adapter/Cargo.toml --target-dir target",
            )

    def test_a_full_clone_keeps_its_history(self):
        self.held({"a": "match"})
        self.write(toy=self.entry)
        second = self.commit("second")
        checkout = self.root / ".lupabench/toy"
        self.git("clone", "--quiet", str(self.source), str(checkout))
        self.passes("fetch", "toy")
        self.assertEqual(self.git("rev-list", "HEAD", cwd=checkout).split(), [second, self.first])

    def test_a_build_has_to_leave_the_adapter(self):
        self.held({"a": "match"})
        self.write(toy=self.entry | dict(adapter="out/other"))
        self.fails("the build left no program at", "build", "toy")
        # The first command that fails ends the build.
        self.write(toy=self.entry | dict(build=f"false\nsh build.sh {TOY}"))
        self.fails("exit status 1", "build", "toy")

    def test_workflows_take_their_kernels_from_the_list(self):
        self.held({"a": "match"})
        other = self.entry | dict(pools=dict(deepcad="report"), source=str(self.root / "gone"))
        wrong = self.entry | dict(pools=dict(precision="baselines/none.json"))
        self.write(toy=self.entry)

        def matrix(*words):
            # What the workflows pass when nobody chose a kernel, unless a test does.
            done = self.call("matrix", "--kernel", "", "--ref", "", *words)
            self.assertEqual(done.returncode, 0, done.stderr)
            lines = [x.split("=", 1) for x in done.stdout.splitlines()]
            return {key: json.loads(rows) for key, rows in lines}, done.stderr

        toy = dict(name="toy", commit=self.first)
        lists = ("a=generated,deepcad", "b=imports", "c=features")
        self.assertEqual(matrix(*lists), (dict(a=[toy], b=[], c=[toy]), ""))
        # A source that cannot be reached fails its own jobs, and not those of the others. They
        # get no branch name, which could be another commit in each job.
        for source in (other["source"], "https://127.0.0.1:1/x", "nul\0byte"):
            with self.subTest(source=source):
                self.write(other=other | dict(source=source), toy=self.entry)
                found, said = matrix(*lists)
                gone = dict(name="other", commit="0" * 40)
                self.assertEqual(found, dict(a=[gone, toy], b=[], c=[toy]))
                self.assertIn("::error::", said)
        self.fails("cannot fetch 0000", "fetch", "toy", "--ref", "0" * 40)
        self.fails("cannot find nothing", "matrix", "--kernel", "toy", "--ref", "nothing", "a=generated")
        # The same holds for a wrong entry.
        self.write(wrong=wrong, toy=self.entry)
        found, said = matrix(*lists)
        bad = dict(name="wrong", commit="0" * 40)
        self.assertEqual(found, dict(a=[bad, toy], b=[bad], c=[bad, toy]))
        self.assertIn("::error::kernels.toml: wrong: ", said)
        self.fails("kernels.toml: wrong: ", "fetch", "wrong", "--ref", "0" * 40)
        self.fails("kernels.toml: wrong: ", "matrix", "--kernel", "wrong", "a=generated")
        self.assertIn("built first", self.passes("build", "toy"))
        self.fails("unknown pool generatd", "matrix", "a=generatd")
        self.fails("name the kernel", "matrix", "--ref", "main", "a=generated")
        self.fails("no kernel third", "matrix", "--kernel", "third", "a=generated")

    def test_a_branch_is_looked_up_once_for_all_lists(self):
        self.held({"a": "match"})
        self.write(toy=self.entry)
        # The kernel moves on whenever somebody asks for its newest commit.
        real = shutil.which("git")
        self.script(
            self.root / "bin/git",
            f'{real} "$@" || exit\ncase $1 in ls-remote) {real} -C {self.source} -c user.name=t '
            "-c user.email=t@example.com -c core.hooksPath=/dev/null commit --quiet --allow-empty -m next ;; esac\n",
        )
        out = self.passes("matrix", "a=generated", "b=refusals")
        self.assertNotEqual(self.git("rev-parse", "HEAD"), self.first)
        self.assertEqual(out.count(self.first), 2)

    def test_pools_run_in_order_and_only_those_that_the_kernel_has(self):
        self.held({"a": "match"})
        self.write(toy=self.entry)
        both = "features report\nrefusals baselines/toy.json\n"
        self.assertEqual(self.passes("pools", "toy"), both)
        self.assertEqual(self.passes("pools", "toy", "refusals", "deepcad", "features"), both)
        self.fails("toy has none of these pools: imports", "pools", "toy", "imports")
        self.fails("unknown pool feature:", "pools", "toy", "feature")
        self.fails("no kernel other in kernels.toml, only toy", "pools", "other")
        self.assertEqual(self.passes("adapter", "toy"), ".lupabench/toy/out/adapter\n")
        self.assertEqual(self.passes("adapter", "toy", "--before"), ".lupabench/toy.before/out/adapter\n")

    def test_who_can_say_what_is_right(self):
        """Other kernels first, and then older builds of the same one. A build cannot correct itself."""
        entry = self.entry | dict(pools=dict(features="report"))
        self.write(toy=entry, twin=entry, far=entry, wrong=entry | dict(adapter="/bin/true"))
        here = self.root / ".lupabench"
        mine, *found = [
            here / "toy/out/adapter",
            here / "twin/out/adapter",
            self.root / "target/occt-kernel",
            here / "toy.before/out/adapter",
            here / ".kept/toy-0123456789ab-01234567",
        ]
        for k, path in enumerate([mine, *found, here / ".kept/toy-0123456789ab-01234567.part", here / ".kept/twin-0123456789ab-01234567"]):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(f"{k}")
        names = lambda: self.passes("others", "toy").split()
        self.assertEqual(names(), [str(path.relative_to(self.root)) for path in found])
        found[2].write_text(mine.read_text())
        self.assertEqual(names(), [str(path.relative_to(self.root)) for path in (*found[:2], found[3])])

    def test_what_is_missing_is_said_before_anything_is_built(self):
        self.write(toy=self.entry | dict(pools=dict(synthetic="strict", zero="report")))
        self.fails("tools/occt/build.sh", "run", "toy")
        self.fails("zero need PyArrow", "run", "toy", "--pools", "imports")
        self.assertFalse((self.root / ".lupabench").exists())

    def test_a_wrong_entry_is_refused(self):
        whole = {f"case-{i}": "match" for i in range(1000)}
        for change, text in (
            (dict(adapter="/bin/true"), "inside the source"),
            (dict(adapter="../adapter"), "inside the source"),
            (dict(adapter="my adapter"), "without spaces"),
            (dict(build=" "), "nonempty texts"),
            (dict(ref="--upload-pack=x"), "nonempty texts"),
            (dict(limit=1), "an entry has"),
            (dict(speed="main"), "speed is a whole commit"),
            (dict(speed=1), "kernels.toml: toy: "),
            (dict(pools={}), "at least one pool"),
            (dict(pools=dict(feature="report")), "unknown pool feature"),
            (dict(pools=dict(features="loose")), "needs a baseline or report"),
            (dict(pools=dict(features="baselines/none.json")), "No such file"),
            (dict(pools=dict(features="baselines/../kernels.toml")), "needs a baseline or report"),
            # Its verdicts have no strict limits, and its cases are not ours to name.
            (dict(pools=dict(deepcad="strict")), "needs a baseline or report"),
            (dict(pools=dict(zero="baselines/toy.json")), "can only be a report"),
            # The sample has 1,000 cases.
            (dict(pools=dict(synthetic="baselines/toy.json")), "does not hold the scheduled cases"),
        ):
            with self.subTest(change=change):
                self.held({"a": "match"})
                self.write(toy=self.entry | change)
                self.fails(text, "pools", "toy")
        for cases, changes, good in (
            (whole, dict(count=1000, experiment=None), True),
            (whole, dict(count=1000), False),
            (whole, dict(count=1000, experiment=None, seed=2), False),
            (whole, dict(count=1000, experiment=None, split="holdout"), False),
            (dict(list(whole.items())[1:]), dict(count=1000, experiment=None), False),
        ):
            with self.subTest(changes=changes, cases=len(cases)):
                self.held(cases, **changes)
                self.write(toy=self.entry | dict(pools=dict(deepcad="baselines/toy.json")))
                done = self.call("pools", "toy", "deepcad")
                self.assertEqual(done.returncode == 0, good, done.stderr)
        self.write(**{"Toy": self.entry})
        self.fails("small letters", "pools", "Toy")

    def test_the_list_of_this_repository(self):
        """It says how to build a kernel and what it can run, and nothing about how well it does."""
        shutil.copy(ROOT / "kernels.toml", self.root)
        groups, names = ("generated", "imports", "deepcad"), [*tomllib.loads((ROOT / "kernels.toml").read_text())]
        for name in names:
            held = dict(x.split() for x in self.passes("pools", name, *groups).splitlines())
            self.assertEqual({*held.values()}, {"report"}, name)
        # Nor is there a baseline of one, or a history of scores. Only the limits of the judge are kept as JSON.
        kept = {p.name for p in (ROOT / "baselines").iterdir() if p.suffix != ".sha256"}
        self.assertEqual(kept, {"planted-mistakes.json"})
        # Nothing that runs them names one.
        for path in (*ROOT.glob(".github/workflows/*"), *ROOT.glob("tools/*.sh")):
            self.assertNotIn("remus", path.read_text().lower(), path.name)

    def test_the_log_says_nothing_about_the_shape_of_a_third_party_part(self):
        cases = self.root / "corpora/deepcad/data/cad_json/0000"
        cases.mkdir(parents=True)
        shutil.copy(ROOT / "fixtures/deepcad/synthetic/box.json", cases / "99999999.json")
        (self.root / "corpora/deepcad/https-v1").mkdir()
        (self.root / "corpora/deepcad/https-v1/data.sha256").touch()
        words = dict(LUPABENCH_CACHE=str(self.root / "corpora"))
        self.write(toy=self.entry | dict(pools=dict(deepcad="report")))
        self.passes("run", "toy", "--pools", "deepcad", **words)
        [results] = (self.root / "results/toy").glob("*/deepcad")
        baseline = json.loads((results / "baseline-candidate.json").read_text())
        self.assertEqual(baseline["cases"], {"0000/99999999": "match"})
        # A baseline has to hold 1,000 cases. The others are missing in the next run.
        baseline["cases"] |= {f"0001/{n:08}": "match" for n in range(999)}
        (self.root / "baselines/toy.json").write_text(json.dumps(baseline))

        # Now the kernel calls the same part invalid, and says where.
        reason = r'"valid":false,"invalid_reason":"check: edges cross at (12.625, 7.375)\\nlupabench: and at (3.875, 1.125)"'
        (self.source / "adapter").write_text(f"""#!/bin/sh\n{TOY} | sed 's/"valid":true/{reason}/'\n""")
        self.git("add", "adapter")
        self.commit("second", build="mkdir -p out && cp adapter out/adapter && chmod +x out/adapter")
        self.write(toy=self.entry | dict(pools=dict(deepcad="baselines/toy.json")))
        done = self.fails("lupabench gate: 0000/99999999: match -> mismatch\n", "run", "toy", "--pools", "deepcad", **words)
        self.assertIn("lupabench gate: 0001/00000998: missing (baseline match)\n", done.stderr)
        self.assertIn("lupabench gate: 1000 regressions\n", done.stderr)
        [kept] = (self.root / "results/toy").glob("*/deepcad/gate.txt")
        self.assertIn("mismatch (invalid-result: check: edges cross at (12.625, 7.375))\n", kept.read_text())
        summary = (self.root / "summary.md").read_text()
        self.assertIn("check: edges cross at (#, #)", summary)
        for number in ("12.625", "7.375", "3.875", "1.125"):
            self.assertNotIn(number, done.stdout + done.stderr + summary)

    def test_workflows_keep_nothing(self):
        """A pull request from a fork can read the caches of main, and anyone signed in can read the artifacts.

        Third-party data and what is made from it, such as repro bundles, must be in neither, and nor may the results of a
        kernel. So there is no cache and no artifact at all. Before one is added, make sure that none of that can be in it."""
        for path in ROOT.glob(".github/workflows/*"):
            text = path.read_text()
            # However the key is written. A comment does not count.
            self.assertIsNone(re.search(r"^[^#\n]*\bactions/(cache|upload-artifact)\b", text, re.MULTILINE), path.name)
            # Nor does a run replay third-party data or test a kernel, because its log would show the results.
            self.assertIsNone(re.search(r"^[^#\n]*(lupabench fetch|qualify\.sh|repeat\.sh|kernel\.py (?!build|adapter)\w)", text, re.MULTILINE), path.name)


if __name__ == "__main__":
    unittest.main()
