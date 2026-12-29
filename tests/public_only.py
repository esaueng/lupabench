"""What belongs in this repository and what does not, in small histories that are made up."""

import contextlib
import io
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

TOOLS = Path(__file__).resolve().parents[1] / "tools"
sys.path.insert(0, str(TOOLS))
import public_only

# Put together here, or this file would not belong either.
KERNEL = "Rem" + "us"
WHO = {f"GIT_{role}_{what}": value for role in ("AUTHOR", "COMMITTER") for what, value in (("NAME", "Example"), ("EMAIL", "example@users.noreply.github.com"))}


class History(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.addCleanup(os.chdir, os.getcwd())
        os.chdir(folder.name)
        self.git("init", "-q")
        self.start = self.commit({"README.md": "A benchmark"}, listed=False)

    def git(self, *args, text=None):
        return subprocess.run(["git", *args], input=text, env={**os.environ, **WHO}, capture_output=True, text=True, check=True).stdout.strip()

    def commit(self, files, *parents, message="Update", listed=True):
        """A commit with just these files, and with a list of them."""
        if listed:
            files = {**files, public_only.LIST: "\n".join(sorted([*files, public_only.LIST])) + "\n"}
        self.git("read-tree", "--empty")
        for name, text in files.items():
            blob = self.git("hash-object", "-w", "--stdin", text=text)
            self.git("update-index", "--add", "--cacheinfo", f"100644,{blob},{name}")
        return self.git("commit-tree", self.git("write-tree"), *(word for one in parents for word in ("-p", one)), text=message)

    def reasons(self, *heads):
        return [reason for _, reason, _ in public_only.problems(heads, self.start)]

    def test_what_belongs_here(self):
        first = self.commit({"README.md": "A benchmark", "a page.md": f"{KERNEL} has an adapter.\n\n| Set | Cases |\n|---|---:|\n| `one` | 1,000 |"}, self.start)
        second = self.commit({"ü.md": "4 of 5 parts, see github.com/esaueng/lupabench.git and 0000/00000001"}, first)
        self.assertEqual(self.reasons(second), [])

    def test_no_other_beginning(self):
        other = self.commit({"README.md": "Something else"})
        self.assertEqual(self.reasons(other), ["another beginning"])
        self.assertEqual(self.reasons(self.commit({"README.md": ""}, self.start, other)), ["another beginning"])

    def test_each_file_is_listed(self):
        named = "\n".join(("README.md", public_only.LIST))
        for files, says in (({"README.md": "", "more.py": "", public_only.LIST: named}, ["a file that is not listed"]), ({public_only.LIST: named}, ["a file that is listed and not there"]),
                            ({"README.md": ""}, ["a file that is not listed"])):
            self.assertEqual(self.reasons(self.commit(files, self.start, listed=False)), says)
        # One that is taken away again stays in the history.
        between = self.commit({"README.md": "", "more.py": "", public_only.LIST: named}, self.start, listed=False)
        self.assertEqual(self.reasons(self.commit({"README.md": ""}, between)), ["a file that is not listed"])

    def test_no_result_of_a_named_kernel(self):
        result = "a result of a named kernel"
        for name, text in (("a.md", f"{KERNEL} makes\n19 of the 20 parts."), ("a.md", f"| Kernel | Right |\n|---|---:|\n| {KERNEL} | 97.5% |"), ("a.md", f"| | {KERNEL} | B |\n|---|---:|---:|\n| All | 1,779 | 12 |"),
                           ("a.py", f"# {KERNEL.upper()} got 4 wrong"), ("a.md", f"12 refused by {KERNEL.lower()}")):
            self.assertEqual(self.reasons(self.commit({name: text}, self.start)), [result], text)
        for name in "a.json", "a.jsonl":
            self.assertEqual(self.reasons(self.commit({name: '{"kernel": "' + KERNEL.lower() + ' 0.1.0"}'}, self.start)), ["a record of a named kernel"])
        self.assertEqual(self.reasons(self.commit({"README.md": ""}, self.start, message=f"Update\n\n{KERNEL} has 3 wrong")), [result])

    def test_no_case_and_no_other_repository(self):
        self.assertEqual(self.reasons(self.commit({"a.py": "0012/" + "00123456"}, self.start)), ["a case of DeepCAD"])
        for text in "esaueng/" + "something", "https://github.com/esaueng/" + "lupabench-2.":
            self.assertEqual(self.reasons(self.commit({"a.md": text}, self.start)), ["another repository"])

    def test_a_log_says_no_more_than_where(self):
        head = self.commit({"a.md": f"{KERNEL}: 19 of 20"}, self.start)
        for log, shown in (("", True), ("true", False)):
            out = io.StringIO()
            with patch.dict(os.environ, {"GITHUB_ACTIONS": log}), patch.object(public_only.problems, "__defaults__", (self.start,)), contextlib.redirect_stderr(out):
                self.assertEqual(public_only.main([head]), 1)
            self.assertIn(head[:12], out.getvalue())
            self.assertEqual("19 of 20" in out.getvalue(), shown)

    def test_the_hook_asks_only_for_the_public_repository(self):
        good, bad = self.commit({"README.md": ""}, self.start), self.commit({"README.md": f"{KERNEL}: 19 of 20"}, self.start)
        Path("tools").mkdir()
        Path("tools/public_only.py").write_text((TOOLS / "public_only.py").read_text().replace(public_only.START, self.start))
        for where, new, code in (("https://github.com/esaueng/lupabench", good, 0), ("https://github.com/esaueng/lupabench", bad, 1), ("git@github.com:esaueng/lupabench.git", bad, 1),
                                 ("https://github.com/esaueng/lupabench", "0" * 40, 0), ("https://github.com/esaueng/" + "another", bad, 0)):
            done = subprocess.run(["sh", str(TOOLS / "pre-push"), "origin", where], input=f"refs/heads/a {new} refs/heads/a {'0' * 40}\n", capture_output=True, text=True)
            self.assertEqual(done.returncode, code, (where, done.stderr))


if __name__ == "__main__":
    unittest.main()
