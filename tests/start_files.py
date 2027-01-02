"""The files that jobs start from, with kernels that are all the toy and have a habit each.

    python3 -B tests/start_files.py [CLI TOY]"""

import copy
import json
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import design
import settle
import start_files
from suites import encode, write_suite

TOOLS = [Path(word).resolve() for word in sys.argv[1:]]
sys.argv = sys.argv[:1]


def post(name, tall):
    """A design of a block, and its answer."""
    frame = {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0]}
    sketch = {"frame": frame, "regions": [{"outer": {"rectangle": {"from": [0, 0], "to": [20, 12]}}}]}
    doc = {
        "format": "lupabench.design/1", "id": name, "family": "post", "purpose": "Holds a rope.", "covers": [], "limits": [], "edits": [],
        "dimensions": {"tall": {"value": tall, "min": 20, "max": 90}},
        "steps": [{"id": "post", "type": "extrude", "operation": "new", "from": 0, "to": "tall", "sketch": sketch}],
    }
    points = [[[1, 1, tall - 0.5], True], [[1, 1, tall + 0.5], False], [[19.5, 6, 9], True], [[20.5, 6, 9], False]]
    answer = dict(volume=240 * tall, area=480 + 64 * tall, bbox=dict(min=[0, 0, 0], max=[20, 12, tall]), shells=1, clearance=0.5, points=dict(post=points),
                  history=settle.digest(design.history(doc)))
    return doc, dict(parts={name: settle.signed(answer)})


# The toy under another name. `proud` writes files that only it can read, and `bent` ends its files in a way that the test takes for a fault.
# `lazy` builds nothing from a history, and `tired` saves nothing. Nor does `moody`, as long as there is a file with its name.
PROXY = """#!{python}
import json, pathlib, subprocess, sys, tempfile
name, habit = {name!r}, {habit!r}
with subprocess.Popen([{toy!r}], stdin=-1, stdout=-1) as child:
    for line in sys.stdin.buffer:
        asked = json.loads(line)
        if habit == "proud" and asked.get("files") and (data := pathlib.Path(asked["files"][0]).read_bytes()).startswith(b"proud"):
            with tempfile.NamedTemporaryFile(delete=False) as plain:
                plain.write(data[5:])
            asked["files"] = [plain.name]
        if asked["op"] == "export" and (habit == "tired" or habit == "moody" and pathlib.Path(__file__).with_name(habit).exists()):
            asked["file"] = "/nowhere/at/all"
        child.stdin.write(json.dumps(asked).encode() + b"\\n")
        child.stdin.flush()
        said = json.loads(child.stdout.readline())
        if said["status"] == "hello":
            said["kernel"] = name
        if asked["op"] == "replay" and habit == "lazy":
            said = dict(protocol=said["protocol"], status="refused", stage="extrude", reason="not today", by="kernel")
        if asked["op"] == "export" and habit in ("proud", "bent"):
            file = pathlib.Path(asked["file"])
            file.write_bytes(b"proud" + file.read_bytes() if habit == "proud" else file.read_bytes() + b"\\n\\n")
        print(json.dumps(said), flush=True)
"""


class Sorting(unittest.TestCase):
    def test_what_a_file_is_good_for(self):
        right, wrong = start_files.RIGHT, "mismatch: volume"
        for fault, found, state in (
            (None, [right, right], "good"), (None, [right], "good"), (None, [right, wrong], "usable"), (None, ["only close", right], "usable"),
            (None, [wrong, "only close"], "disputed"), ("a fault", [right, right], "broken"), ("a fault", [wrong], "broken"),
        ):
            self.assertEqual(start_files.state(fault, dict(enumerate(found))), state, (fault, found))

    def test_what_a_kernel_finds(self):
        row = lambda verdict, **more: dict(verdict=verdict, **more)
        for given, said in (
            (row("match", grade="right"), "right"), (row("match"), "right"), (row("match-loose", grade="right"), "right"), (row("match-loose", grade="close"), "only close"),
            (row("mismatch", grade="wrong", cause="start, volume"), "mismatch: start, volume"), (row("timeout"), "timeout"),
        ):
            self.assertEqual(start_files.found(given), said)

    def parts(self, *states):
        """Parts with a file of each kernel in this state: g for good, u for usable, d for disputed, b for broken and - for none."""
        words = {state[0]: state for state in start_files.STATES}
        return {f"part-{n:03}": dict(files={name: dict(state=words[c]) for name, c in zip("abc", some) if c != "-"}) for n, some in enumerate(states)}

    def chosen(self, *states, kind="abc"):
        parts = self.parts(*states)
        start_files.choose(parts, dict(zip("abc", kind)))
        return "".join(part["start"] or "-" for part in parts.values())

    def test_they_take_turns(self):
        # That another kernel cannot read it is no reason to pass over a file.
        for some in "ggg", "ugu":
            made = self.chosen(*[some] * 30)
            self.assertEqual({made[k : k + 3] for k in range(0, 30, 3)} - {"abc", "acb", "bac", "bca", "cab", "cba"}, set())
        self.assertEqual(self.chosen("dg-", "bgb", "---", "dbd", "--u"), "bb--c")

    def test_no_kernel_gets_the_same_version_of_every_design(self):
        """Two kernels, and the two versions of each design one after the other."""
        made = self.chosen(*["gg-"] * 60)
        self.assertEqual(made.count("a"), 30)
        self.assertGreater(min(made[::2].count(name) for name in "ab"), 8)

    def test_one_that_had_no_file_catches_up(self):
        made = self.chosen(*["g-g"] * 6, *["ggg"] * 6)
        self.assertEqual({name: made.count(name) for name in "abc"}, dict(a=4, b=4, c=4))

    def test_two_versions_share_the_turns_of_their_kernel(self):
        made = self.chosen(*["ggg"] * 40, kind="aab")
        self.assertEqual({name: made.count(name) for name in "abc"}, dict(a=10, b=10, c=20))
        self.assertEqual(self.chosen(*["gg-"] * 4, kind="aab").count("a"), 2)

    def test_a_part_keeps_its_file_whatever_comes_after(self):
        some = ["ggg", "gdg", "-gg", "ugb", "ggg"]
        for n in range(len(some)):
            self.assertTrue(self.chosen(*some).startswith(self.chosen(*some[:n])))

    def test_nobody_is_blamed_for_a_file_at_fault(self):
        """Nor praised for one that nobody else can read, such as two of those that c reads. And what a kernel finds in its own files counts nowhere."""
        right, wrong = start_files.RIGHT, "refused"
        made = {
            "one": dict(a=("good", [right, right, right]), b=("usable", [wrong, right, right])),
            "two": dict(a=("disputed", [right, wrong, wrong]), b=("broken", [wrong, right, wrong])),
            "three": dict(a=("usable", [wrong, wrong, right])),
        }
        parts = {name: dict(files={k: dict(state=state, read=dict(zip("abc", found))) for k, (state, found) in files.items()}) for name, files in made.items()}
        text = "\n".join(start_files.read(dict(parts=parts, kernels=[dict(name=name, same=[name]) for name in "abc"])))
        for line in ("| a | 2 of 3 ¹ | 0 of 1 | – | 0 of 1 (0.0%) |", "| b | 1 of 3 | 1 of 1 ¹ | – | 1 of 2 (50.0%) |", "| c | 2 of 3 | 1 of 1 | – | 1 of 1 (100.0%) |", "Broken files are not in this table: 1."):
            self.assertIn(line, text)

    def test_two_versions_are_one_kernel(self):
        kernel = lambda called: start_files.Kernel("any", None, called, "1", True)
        self.assertTrue(start_files.same(kernel("toy"), kernel("toy reader")))
        self.assertFalse(start_files.same(kernel("toy"), kernel("toys")))


@unittest.skipUnless(len(TOOLS) == 2, "needs the program and the toy adapter")
class Whole(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        (self.folder / "answers").mkdir()
        self.designs = [self.write(f"post-{k}", *post(f"post-{k}", 40 + k)) for k in range(4)]

    def write(self, name, doc, answers=None):
        (self.folder / f"{name}.json").write_text(json.dumps(doc))
        if answers:
            (self.folder / "answers" / f"{name}.json").write_bytes(encode(answers))
        return self.folder / f"{name}.json"

    def kernel(self, name, called=None, habit=""):
        path = self.folder / f"kernel-{name}"
        path.write_text(PROXY.format(python=sys.executable, toy=str(TOOLS[1]), name=called or name, habit=habit))
        path.chmod(0o755)
        return name, path

    def mute(self, habit):
        path = self.folder / habit
        path.write_text(f"#!/bin/sh\nLUPABENCH_TOY_JOB={habit} exec {TOOLS[1]}\n")
        path.chmod(0o755)
        return habit, path

    def run_with(self, *kernels, designs=None):
        # What the toy saves is no STEP file, so the test says which of them has a fault.
        run = f"import sys; sys.path.insert(0, {str(ROOT / 'tools')!r}); import start_files as s; s.step_edges.fault = lambda data: 'an edge is odd' if data.endswith(b'\\n\\n') else None"
        run += "\ntry: s.main()\nexcept ValueError as error: sys.exit(str(error))"
        words = [sys.executable, "-B", "-c", run, *(designs or self.designs), "--cli", TOOLS[0], "--output", self.folder / "out", "--jobs", "2"]
        for name, path in kernels:
            words += ["--kernel", name, path]
        return subprocess.run([*map(str, words)], capture_output=True, text=True)

    def test_every_other_kernel_reads_a_file(self):
        unsettled = self.write("nobody-knows", post("nobody-knows", 30)[0])
        kernels = [("toy", TOOLS[1]), self.kernel("other"), self.kernel("older", "toy reader"), self.kernel("proud", habit="proud"), self.kernel("bent", habit="bent"),
                   self.kernel("lazy", habit="lazy"), self.kernel("tired", habit="tired")]
        done = self.run_with(*kernels, designs=[*self.designs, unsettled])
        self.assertEqual(done.returncode, 0, done.stderr)
        report = json.loads((self.folder / "out/start-files.json").read_bytes())
        self.assertEqual(report["unsettled"], ["nobody-knows"])
        self.assertEqual({k["name"]: k["same"] for k in report["kernels"]}["toy"], ["older", "toy"])
        self.assertEqual([*report["parts"]], [f"post-{k}" for k in range(4)])
        for part in report["parts"].values():
            self.assertEqual({name: file["state"] for name, file in part["files"].items()}, dict(bent="broken", older="good", other="good", proud="disputed", toy="good"))
            self.assertEqual(part["none"], dict(lazy="not built: refused: extrude", tired="not saved"))
            # It finds the part in its own file, and nobody else does.
            self.assertEqual([name for name, what in part["files"]["proud"]["read"].items() if what == "right"], ["proud"])
            self.assertEqual(part["files"]["bent"]["fault"], "an edge is odd")
        starts = [part["start"] for part in report["parts"].values()]
        self.assertEqual((sorted(starts[:3]), starts[3] in starts[:3]), (["older", "other", "toy"], True))
        for line in (
            "| proud | 4 | 4 | 0 | 0 | 4 | 0 | 0 |",
            "| tired | 4 | 0 | 0 | 0 | 0 | 0 | 0 |",
            "| lazy | 0 | 0 | 0 | 0 | 0 | 0 | 0 |",
            # Those of the same kernel, whatever its version, are marked and not in the total.
            "| toy | – | – | 4 of 4 ¹ | 4 of 4 | 0 of 4 | – | 4 of 4 ¹ | 4 of 4 (100.0%) |",
            "| proud | – | – | 4 of 4 | 4 of 4 | 4 of 4 ¹ | – | 4 of 4 | 12 of 12 (100.0%) |",
            "Broken files are not in this table: 4.",
            "| post-0 | bent | broken | an edge is odd |",
            # The toy, its older version and the other one.
            "| A job could start from the files of | Parts |\n| --- | ---: |\n| 2 kernels | 4 |\n",
            "Parts without a settled answer. Nobody can say what a file of theirs should hold (1): `nobody-knows`.",
        ):
            self.assertIn(line, done.stdout)
        # The judge marks the same jobs.
        ledger = json.loads((self.folder / "out" / report["folder"] / "readings/toy/ledger.json").read_bytes())
        self.assertEqual({row["id"].partition("--by-")[2] for row in ledger["rows"] if row["start_file"]["own"]}, {"older", "toy"})
        # Nothing runs again, and the files are the same.
        again = self.run_with(*kernels, designs=[*self.designs, unsettled])
        self.assertEqual((again.returncode, again.stderr, again.stdout), (0, "", done.stdout))

    def test_a_file_that_comes_later_is_read_too(self):
        """A kernel can fail once to save a part. What was read before is no answer for the files of the next run."""
        (self.folder / "moody").touch()
        kernels = [("toy", TOOLS[1]), self.kernel("other"), self.kernel("moody", habit="moody")]
        run = lambda: self.run_with(*kernels, designs=self.designs[:1])
        states = lambda: {name: file["state"] for name, file in json.loads((self.folder / "out/start-files.json").read_bytes())["parts"]["post-0"]["files"].items()}
        self.assertEqual(run().returncode, 0)
        self.assertEqual(states(), dict(other="good", toy="good"))
        (self.folder / "moody").unlink()
        again = run()
        self.assertEqual((again.returncode, again.stderr), (0, "readings: moody\nreadings: other\nreadings: toy\n"))
        self.assertEqual(states(), dict(moody="good", other="good", toy="good"))
        # Another file in the place of one that they have read.
        report = json.loads((self.folder / "out/start-files.json").read_bytes())
        path = self.folder / "out" / report["folder"] / "files/moody/post-0.step"
        path.write_bytes(b"proud" + path.read_bytes())
        self.assertEqual(run().returncode, 0)
        self.assertEqual(states(), dict(moody="disputed", other="good", toy="good"))

    def test_a_name_that_goes_to_another_kernel(self):
        """The same two kernels again, one of them under the name that the other one had."""
        (_, proud), toy = self.kernel("proud", habit="proud"), TOOLS[1]
        for names in "ab", "bc":
            done = self.run_with((names[0], proud), (names[1], toy), designs=self.designs[:1])
            self.assertEqual(done.returncode, 0, done.stderr)
            files = json.loads((self.folder / "out/start-files.json").read_bytes())["parts"]["post-0"]["files"]
            self.assertEqual({name: file["state"] for name, file in files.items()}, {names[0]: "disputed", names[1]: "good"})

    def test_the_judge_knows_whose_file_it_is_before_a_job(self):
        """This one answers once, when the run begins, and is never heard of again."""
        path, heard = self.folder / "mum", self.folder / "heard"
        path.write_text(f"#!/bin/sh\n[ -e '{heard}' ] && exit 1\n: > '{heard}'\nexec '{TOOLS[1]}'\n")
        path.chmod(0o755)
        file, answer = self.folder / "any.step", json.loads((self.folder / "answers/post-0.json").read_bytes())["parts"]["post-0"]
        file.write_text("any")
        writers = [start_files.Kernel(name, None, name, "1", True) for name in ("toy", "other")]
        write_suite(self.folder / "suite", "job", "designs", "Apache-2.0", start_files.jobs({("post-0", k.name): file for k in writers}, {"post-0": answer}, writers))
        words = [TOOLS[0], "run", "--suite", self.folder / "suite", "--adapter", path, "--reference-adapter", self.kernel("other")[1], "--output", self.folder / "run"]
        subprocess.run([*map(str, words)], check=True, capture_output=True)
        rows = json.loads((self.folder / "run/ledger.json").read_bytes())["rows"]
        self.assertEqual({row["id"]: (row["verdict"], row["start_file"]["own"]) for row in rows}, {"post-0--by-other": ("crash", False), "post-0--by-toy": ("crash", True)})

    def test_an_index_belongs_to_its_designs(self):
        kernels = [("toy", TOOLS[1]), self.kernel("other")]
        self.assertEqual(self.run_with(*kernels, designs=self.designs[:2]).returncode, 0)
        index = self.folder / "out/start-files.json"
        report = json.loads(index.read_bytes())
        files = self.folder / "out" / report["folder"] / "files"

        def says(*designs):
            words = [sys.executable, "-B", ROOT / "tools/start_files.py", *designs, "--check", index, "--files", files]
            done = subprocess.run([*map(str, words)], capture_output=True, text=True)
            self.assertEqual(done.returncode == 1, "belong to their designs" not in done.stdout, done.stderr)
            return done.stdout

        self.assertEqual(says(*self.designs[:2]), "the files of 2 parts belong to their designs\n")
        self.assertEqual(says(*self.designs[:3]), "post-2: in only one of the index and the settled designs\n")
        self.assertEqual(says(self.designs[0]), "post-1: in only one of the index and the settled designs\n")
        (files / "toy/post-0.step").write_text("another one")
        (files / "other/post-1.step").unlink()
        self.assertEqual(says(*self.designs[:2]), f"{files}/toy/post-0.step: another file\n{files}/other/post-1.step: missing\n")
        report["parts"]["post-0"]["start"] = "nobody"
        report["parts"]["post-1"]["files"]["toy"]["state"] = report["parts"]["post-1"]["files"]["other"]["state"] = "disputed"
        answers = {name: dict(digest=part["answer"]) for name, part in report["parts"].items()}
        answers["post-1"] = dict(digest="0")
        start = report["parts"]["post-1"]["start"]
        self.assertEqual([*start_files.faults(report, answers)], [
            "post-0: no job can start from the file of nobody", "post-1: its answer is another one now", f"post-1: no job can start from the file of {start}"])
        self.assertEqual([*start_files.faults(dict(format="another"), answers)], ["it is no index of start files"])
        # A design that was changed, and has the answer of before.
        self.write("post-1", post("post-1", 50)[0])
        words = [sys.executable, "-B", ROOT / "tools/start_files.py", *self.designs[:2], "--check", index]
        done = subprocess.run([*map(str, words)], capture_output=True, text=True)
        self.assertEqual((done.returncode, done.stdout), (1, ""))
        self.assertIn("answers/post-1.json was settled for another version of the design", done.stderr)

    def test_a_kernel_without_jobs_is_only_named(self):
        """The one of these has no jobs at all, and the other one saves no files."""
        done = self.run_with(("toy", TOOLS[1]), self.kernel("other"), self.mute("none"), self.mute("unsaved"), designs=self.designs[:1])
        self.assertIn("The adapter of none and unsaved takes no jobs or saves no files", done.stdout)
        # With two kernels there is no third one to say whether a file is good.
        self.assertIn("| toy | 1 of 1 | 1 of 1 ¹ | – |", done.stdout)
        report = json.loads((self.folder / "out/start-files.json").read_bytes())
        self.assertEqual(([k["name"] for k in report["kernels"]], report["idle"]), (["other", "toy"], ["none", "unsaved"]))

    def test_what_it_does_not_take(self):
        other = self.kernel("other")
        words = [("toy", TOOLS[1]), self.kernel("older", "toy reader")]
        self.assertIn("two that are not the same are needed", self.run_with(*words).stderr)
        self.assertIn("does not say hello", self.run_with(other, ("none", "/bin/true")).stderr)
        self.assertIn("two kernels have the same name", self.run_with(other, other).stderr)
        self.assertIn("two that are not the same are needed", self.run_with(other, self.mute("unsaved")).stderr)
        kernels = [other, ("toy", TOOLS[1])]
        self.assertIn("post-0 is there twice", self.run_with(*kernels, designs=[self.designs[0]] * 2).stderr)
        doc, answers = post("post-0", 40)
        changed = copy.deepcopy(answers)
        changed["parts"]["post-0"]["volume"] += 1
        self.write("post-0", doc, changed)
        self.assertIn("is not as it was settled", self.run_with(*kernels).stderr)
        self.write("post-0", post("post-0", 41)[0], answers)
        self.assertIn("was settled for another version of the design", self.run_with(*kernels).stderr)
        words = [sys.executable, "-B", ROOT / "tools/start_files.py", self.designs[1], "--cli", TOOLS[0]]
        self.assertIn("it takes --check, or --cli, --kernel and --output", subprocess.run([*map(str, words)], capture_output=True, text=True).stderr)
        self.assertIn("none of these designs has a settled answer", self.run_with(*kernels, designs=[self.write("new", post("new", 30)[0])]).stderr)


if __name__ == "__main__":
    unittest.main()
