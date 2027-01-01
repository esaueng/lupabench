"""What the answers of designs rest on, and the causes of what goes wrong: tools/evidence.py.

    python3 -B tests/evidence.py [CLI TOY]

With the program and the toy adapter it lets four kernels, which are all the toy, make a small design."""

from contextlib import redirect_stdout
from io import StringIO
import json
from pathlib import Path
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
TOOLS = [Path(word).resolve() for word in sys.argv[1:]]
sys.argv = sys.argv[:1]
import design
import evidence
import settle

POST = {
    "format": "lupabench.design/1", "id": "post", "family": "post", "purpose": "Holds a rope.", "covers": [],
    "dimensions": {"wide": {"value": 20, "min": 10, "max": 40}, "tall": {"value": 50, "min": 20, "max": 90}},
    "limits": ["wide < tall"],
    "steps": [{"id": "post", "type": "extrude", "operation": "new", "from": 0, "to": "tall",
               "sketch": {"frame": {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0]},
                          "regions": [{"outer": {"rectangle": {"from": [0, 0], "to": ["wide", 12]}}}]}}],
    "edits": [{"id": "taller", "change": {"tall": "tall + 6"}, "direct": [
        {"type": "move_faces", "faces": [{"type": "extreme", "direction": [0, 0, 1]}], "to": [0, 0, "tall"]}]}],
}
BOX = dict(min=[0, 0, 0], max=[10, 10, 10])
RIGHT = dict(got="right", volume=1000.0, area=600.0, bbox=BOX)
CLOSE = RIGHT | dict(got="close", why="volume: 0.00001")
OTHER = dict(got="wrong", why="volume: 0.1", volume=1100.0, area=640.0, bbox=BOX)
REFUSED = dict(got="refused", why="unsupported: a gap of 3 mm")


def part(steps, faces=None, shown=False, same=None):
    """What the kernels a 1, b 1 and so on make of a part."""
    named = lambda rows: {f"{name} 1": dict(row) for name, row in zip("abcd", rows)}
    out = dict(answer="digest", steps=named(steps), same=same if same is not None else [["a 1", "b 1"]])
    return out | (dict(faces=named(faces), shown=shown) if faces else {})


def ran(parts, none=None, without=None):
    kernels = {name: "program" for name in next(iter(parts.values()))["steps"]}
    return dict(format=evidence.FORMAT, kernels=kernels, parts=parts, none=none or {},
                without=without or {evidence.maker(kernel): dict(gone=[], changed={}) for kernel in kernels})


class Rules(unittest.TestCase):
    def wrong(self, data, causes=(), reasons=None):
        return evidence.show(data, [evidence.fitted(entry) for entry in causes], reasons or {})[1]

    def test_two_that_share_no_code(self):
        kernels, same = ["a 1", "a 2", "b 1", "c 1"], [["a 1", "b 1"], ["a 2", "b 1"], ["b 1", "c 1"]]
        for out, want in (None, ("a 1", "b 1")), ("a", ("b 1", "c 1")), ("b", None), ("c", ("a 1", "b 1")):
            self.assertEqual(evidence.two(kernels, same, out), want)

    def test_nothing_is_wrong(self):
        self.assertEqual(self.wrong(ran({"p": part([RIGHT, RIGHT]), "p--e": part([RIGHT, RIGHT], [RIGHT, RIGHT])})), [])

    def test_every_result_needs_a_cause(self):
        data = ran({"p": part([RIGHT, RIGHT, REFUSED]), "p--e": part([RIGHT, RIGHT, REFUSED], [RIGHT, RIGHT, OTHER])})
        gaps, volume = dict(kernel="c", cause="kernel", says="a gap of", note="It closes no gap."), dict(kernel="c", cause="adapter", says="^wrong", note="A size.",
                                                                                                                cases=["p--e--by-faces"])
        self.assertEqual(self.wrong(data, [gaps, volume]), [])
        for causes, says in ([], "No cause is written down yet."), ([gaps], "| c | 2 | The kernel | It closes no gap. | `p` |"):
            self.assertIn(says, evidence.show(data, [*map(evidence.fitted, causes)], {})[0])
        self.assertIn("Every result is right.", evidence.show(ran({"p": part([RIGHT, RIGHT])}), [], {})[0])
        # Numbers do not matter: these two are one line.
        self.assertEqual(self.wrong(data, [volume]), ["2 of c 1 without a cause, such as p: refused: unsupported: a gap of # mm"])
        # A wrong part has to be named.
        for more in dict(cases=["p--e"]), dict(cases=[]):
            self.assertEqual(self.wrong(data, [gaps, volume | more]), [
                "1 of c 1 without a cause, such as p--e--by-faces: wrong: volume: #", "no result fits this cause any more: c, ^wrong"])
        self.assertEqual(self.wrong(data, [gaps, volume, gaps | dict(kernel="a")]), ["no result fits this cause any more: a, a gap of"])
        self.assertEqual(self.wrong(data, [gaps, volume | dict(cause="recipe")]), ["p--e--by-faces: the design is at fault, so it cannot keep its answer"])
        # A name is not looked for within another one.
        for broken in volume | dict(cause="luck"), {"kernel": "c"}, volume | dict(more=1), volume | dict(cases="p--e--by-faces"), volume | dict(cases=[1]), volume | dict(note=1):
            self.assertRaises(ValueError, evidence.fitted, broken)

    def test_no_answer_needs_a_reason(self):
        data = ran({"p": part([RIGHT, RIGHT])}, none={"q": 6})
        self.assertEqual(self.wrong(data), ["q: it has no answer, and nothing says why"])
        text, wrong = evidence.show(data, [], {"q": "Only one makes it."})
        self.assertEqual(wrong, [])
        self.assertIn("1 of 2 designs, with 6 parts.\n\n- `q`: Only one makes it.", text)

    def test_an_answer_that_nobody_backs_any_more(self):
        self.assertEqual(self.wrong(ran({"p": part([RIGHT, RIGHT], same=[])})), ["p: no two kernels make the same part any more"])

    def test_a_grade_that_changes(self):
        gone = {"a": dict(gone=["p"], changed={}), "b": dict(gone=[], changed={"p": {"c 1": ["right", "close"]}}), "c": dict(gone=[], changed={})}
        self.assertEqual(self.wrong(ran({"p": part([RIGHT, RIGHT, RIGHT])}, without=gone)), ["p: without b, c 1 is close and not right"])

    def test_two_forms_that_may_differ(self):
        says = "p--e: no kernel makes it by faces, and some make another part. Somebody has to look whether its two forms ask for the same one"
        causes = [dict(kernel=name, cause="kernel", says="", note="?", cases=["p--e--by-faces"]) for name in "ab"]
        # That two kernels make another one counts even if somebody has shown that both forms are the same. They need not make the same other one.
        for faces, shown, want in [([REFUSED, OTHER], False, [says]), ([REFUSED, OTHER], True, []), ([REFUSED, REFUSED], False, []), ([RIGHT, OTHER], False, []),
                                   ([CLOSE, OTHER], True, [says]), ([CLOSE, REFUSED], False, [says])]:
            data = ran({"p": part([RIGHT, RIGHT]), "p--e": part([RIGHT, RIGHT], faces, shown)})
            self.assertEqual(self.wrong(data, [entry for entry, row in zip(causes, faces) if row != RIGHT]), want)

    def test_two_kernels_that_make_the_same_other_part(self):
        says = "make a part with the same volume, area and box, and it is not the answer. Somebody has to look"
        causes = [dict(kernel=name, cause="kernel", says="", note="?", cases=["p--e--by-faces"]) for name in "bc"]
        nowhere, undone = dict(got="wrong", why="open-mesh: 3 defective edges"), OTHER | dict(undone=True)
        for faces, shown, want in [
                ([RIGHT, OTHER, OTHER], False, [f"p--e--by-faces: b 1 and c 1 {says}"]),
                ([RIGHT, OTHER, OTHER], True, []), ([RIGHT, OTHER, OTHER | dict(volume=1101.0)], False, []), ([RIGHT, nowhere, nowhere], False, []),
                # Each side of the box may be off by a millionth of the diagonal, as when an answer is settled.
                ([RIGHT, OTHER, OTHER | dict(bbox=dict(min=[0, 0, 0], max=[10.000013, 10.000013, 10]))], False, [f"p--e--by-faces: b 1 and c 1 {says}"]),
                ([RIGHT, OTHER, OTHER | dict(bbox=dict(min=[0, 0, 0], max=[10.00002, 10, 10]))], False, []),
                # One has left the part as it was before the edit, which is no other reading of it.
                ([RIGHT, OTHER, undone], False, [])]:
            data = ran({"p": part([RIGHT] * 3), "p--e": part([RIGHT] * 3, faces, shown)})
            self.assertEqual(self.wrong(data, causes), want)

    def test_two_versions_that_make_the_same_other_part(self):
        """They are one kernel."""
        causes = [dict(kernel="b", cause="kernel", says="", note="?", cases=["p--e--by-faces"])]
        data = ran({"p": part([RIGHT] * 3), "p--e": part([RIGHT] * 3, [RIGHT, OTHER, OTHER])})
        data = json.loads(json.dumps(data).replace('"c 1"', '"b 2"').replace('"c"', '"b"'))
        self.assertEqual(self.wrong(data, causes), [])

    def test_several_runs_are_one(self):
        with tempfile.TemporaryDirectory() as folder:
            files = [Path(folder) / f"{k}.json" for k in range(3)]
            for path, data in zip(files, [ran({"p": part([RIGHT, RIGHT])}, none={"x": 1}), ran({"q": part([RIGHT, RIGHT])}, none={"y": 2}), ran({"p": part([RIGHT, RIGHT])})]):
                path.write_text(json.dumps(data))
            both = evidence.together(files[:2])
            self.assertEqual((sorted(both["parts"]), both["none"]), (["p", "q"], {"x": 1, "y": 2}))
            with self.assertRaisesRegex(ValueError, "p is in two of the files"):
                evidence.together(files)
            files[2].write_text(files[1].read_text().replace('"program"', '"another build"'))
            with self.assertRaisesRegex(ValueError, "of other kernels, or of another build"):
                evidence.together(files[::2])


# A kernel with another name that passes everything on to the toy, and is off by a little. The toy edits nothing by faces. With a history for that, it makes this one.
STAND_IN = """
import json, subprocess, sys
asked = json.load(sys.stdin)
if {faces!r} and asked.get("id", "").endswith("--by-faces"):
    asked["history"] = json.loads({faces!r})
got = json.loads(subprocess.run([{toy!r}], input=json.dumps(asked), capture_output=True, text=True).stdout)
if got["status"] == "hello":
    got["kernel"], got["version"] = {name!r}
if got["status"] == "ok":
    got["body"]["volume"] *= 1 + {off}
    # Nearly a millionth of the diagonal of a post, which is as far as each side of a box may be off.
    for side in {box!r}:
        got["body"]["bbox"]["max"][side] += 5.1e-5
print(json.dumps(got))
"""


@unittest.skipUnless(TOOLS, "needs the program and the toy adapter")
class Running(unittest.TestCase):
    def test_four_kernels(self):
        with tempfile.TemporaryDirectory() as folder:
            folder = Path(folder)
            post, answers = folder / "post.json", folder / "answers/post.json"
            post.write_text(json.dumps(POST))
            words = []
            # The answer is that of a and b. Without both versions of a, b and d agree. By their part c is only close, and d is right and was not before.
            # Only a and c make the taller one by faces, and b does nothing there. Without a that edit has no answer any more: then c is not right by faces.
            taller, same = (json.dumps(design.history(doc) | dict(id="post--taller--by-faces")) for doc in (design.edited(POST, "taller"), POST))
            for name, off, faces in ("a1", 0, taller), ("b1", 9e-7, same), ("c1", -9e-7, taller), ("d1", 1.5e-6, ""), ("a2", 0, taller), ("e1", 0, ""), ("f1", 9e-7, ""):
                path = folder / name
                path.write_text(f"#!{sys.executable}\n" + STAND_IN.format(toy=str(TOOLS[1]), name=[*name], off=off, faces=faces, box=[0, 1] if name == "d1" else []))
                path.chmod(0o755)
                words += ["--adapter", path]
            call = lambda *more: subprocess.run([sys.executable, "-B", *more], capture_output=True, text=True)
            asked = "--cli", TOOLS[0], "--work", folder
            done = call(ROOT / "tools/settle.py", post, "--write", *asked, *words[:4])
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            before = answers.read_bytes()
            done = call(ROOT / "tools/evidence.py", "run", post, *asked, *words[:10], "--output", folder / "out.json")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            data = json.loads((folder / "out.json").read_bytes())
            self.assertEqual([*data["parts"]], ["post", "post--taller"])
            for name, got in data["parts"].items():
                self.assertEqual(" ".join(one[0] + one[-1] + other[0] + other[-1] for one, other in got["same"]), "a1b1 a1c1 b1d1 b1a2 c1a2")
            gone = {name: some["gone"] for name, some in data["without"].items()}
            self.assertEqual(gone, dict(a=["post--taller"], b=[], c=[], d=[]))
            a1, b1, c1, d1, _ = data["kernels"]
            self.assertEqual(data["without"]["a"]["changed"], {"post": {c1: ["right", "close"], d1: ["close", "right"]}})
            self.assertEqual([data["without"][name]["changed"] for name in "bcd"], [{}, {}, {}])
            faces = data["parts"]["post--taller"]["faces"]
            self.assertEqual([(row["got"], row.get("undone")) for row in faces.values()],
                             [("right", None), ("wrong", True), ("right", None), ("unsupported", None), ("right", None)])
            # Two parts can have the same numbers, and the judge still finds them different. That counts.
            options = SimpleNamespace(adapter=words[1:4:2], designs=[post], cli=TOOLS[0], work=folder, jobs=2)
            with patch.object(settle, "unlike", return_value={"post": {}}), redirect_stdout(StringIO()):
                parts = evidence.run(options)["parts"]
            self.assertEqual([len(part["same"]) for part in parts.values()], [0, 1])
            # A point that was added for a small mistake can be very close to a wall. It is not for the comparison of two kernels, which would need very fine meshes then.
            # A step can have fewer pairs before it, so its place among the points says nothing.
            kept = json.loads(before)
            was, near = kept["parts"]["post"], [[19.999, 6.0, 25.0], True]
            kept["parts"]["post"] = settle.signed(was | dict(clearance=0.001, points=dict(post=[*was["points"]["post"][:4], near])))
            answers.write_text(json.dumps(kept))
            with patch.object(settle, "unlike", return_value={}) as unlike, redirect_stdout(StringIO()):
                evidence.run(options)
            (name, _, trial), _ = unlike.call_args.args[3]
            self.assertEqual((name, json.loads(json.dumps(trial["points"]))), ("post", dict(post=was["points"]["post"][:6])))
            self.assertGreater(trial["clearance"], 0.02)
            answers.write_bytes(before)
            # Two kernels are not enough to leave one out.
            words = ["--adapter", folder / "f1", "--adapter", folder / "e1"]
            done = call(ROOT / "tools/evidence.py", "run", post, *asked, *words[:4], "--output", folder / "two.json")
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            data = json.loads((folder / "two.json").read_bytes())
            self.assertEqual({name: some["gone"] for name, some in data["without"].items()}, dict(e=["post", "post--taller"], f=["post", "post--taller"]))
            done = call(ROOT / "tools/evidence.py", "show", folder / "two.json")
            self.assertEqual(done.returncode, 1, done.stdout + done.stderr)
            self.assertIn("without a cause, such as post--taller--by-faces: unsupported", done.stderr)
            causes = folder / "causes.toml"
            causes.write_text("".join(f'[[cause]]\nkernel = "{name}"\ncause = "adapter"\nsays = "^unsupported"\nnote = "It edits nothing by faces."\n' for name in "ef"))
            done = call(ROOT / "tools/evidence.py", "show", folder / "two.json", "--causes", causes)
            self.assertEqual(done.returncode, 0, done.stdout + done.stderr)
            self.assertIn("| f | 0 | 2 | 0 |", done.stdout)
            self.assertEqual(call(ROOT / "tools/evidence.py", "show", folder / "two.json", "--causes", causes, "--designs", post).returncode, 0)
            # A part that can be made by faces was made that way too.
            short = json.loads((folder / "two.json").read_bytes())
            del short["parts"]["post--taller"]["faces"], short["parts"]["post--taller"]["shown"]
            (folder / "short.json").write_text(json.dumps(short))
            done = call(ROOT / "tools/evidence.py", "show", folder / "short.json", "--causes", causes, "--designs", post)
            self.assertEqual(done.returncode, 1)
            self.assertIn("post--taller: it can be made by faces, and these runs did not do that, or the other way round", done.stderr)
            # The runs are of the answers that were there.
            kept = json.loads(before)
            kept["parts"]["post"] = settle.signed(kept["parts"]["post"] | dict(clearance=0.5))
            answers.write_text(json.dumps(kept))
            done = call(ROOT / "tools/evidence.py", "show", folder / "two.json", "--causes", causes, "--designs", post)
            self.assertEqual((done.returncode, done.stderr), (1, "post: these runs had another answer, or none\n"))
            answers.unlink()
            done = call(ROOT / "tools/evidence.py", "show", folder / "two.json", "--causes", causes, "--designs", post)
            self.assertIn("post: it has an answer now, or had one then", done.stderr)
            answers.write_bytes(before)
            # An answer that belongs to another part is not looked at.
            post.write_text(json.dumps(POST | dict(dimensions=POST["dimensions"] | dict(wide=dict(value=21, min=10, max=40)))))
            done = call(ROOT / "tools/evidence.py", "run", post, *asked, *words, "--output", folder / "new.json")
            self.assertEqual(done.returncode, 1)
            self.assertIn("this is not its answer", done.stderr)
            self.assertEqual(answers.read_bytes(), before)


if __name__ == "__main__":
    unittest.main()
