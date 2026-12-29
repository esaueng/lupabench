"""Does everything here belong in this repository? For the history of HEAD, or of the given commits.

It holds the benchmark and no result of a kernel. So every commit after the first
- goes back to the first commit of this repository and to no other beginning,
- lists its files in tools/files.txt, all of them and no others,
- gives no result of a kernel that has a name, no case of DeepCAD and no other repository of the owner, in a file or in its message.

`--list` writes the list for the files that git knows now. If you keep results of your own in another checkout, name it once, and no line
that only that one has gets through here either: git config publicOnly.apart ../my-results"""

import os
import re
import subprocess
import sys

START = "9341d8f71f5a7c16759a6c0401eb2c4cf9a07c62"
LIST = "tools/files.txt"
REPOSITORIES = {"lupabench", "remus"}
# Those in the examples and tests are made up.
CASES = {"0000/00000001", "0000/00000009", "0000/99999999", "0001/00000998", "0042/00420017", "9999/00000001"}

KERNEL = r"\b(?:remus|springrep|open cascade|occt)\b"
NAMED = re.compile(KERNEL, re.I)
COUNT = re.compile(
    r"\d ?%|\b\d[\d,]* ?(?:/|(?:out )?of (?:the )?) ?\d+|\b\d[\d,]* (?:right|wrong|refused|mismatch)"
    r"|\d ?(?:s|ms|seconds|minutes)\b|(?:\|\s*\d[\d,.]*\s*){2}\|", re.I)
RECORD = re.compile(r'"kernel"\s*:\s*"' + KERNEL, re.I)
# Shorter lines are alike in many programs.
LONG = 40


def git(*args, cwd=None, given=None):
    # Git tells a hook which repository it is about. Another one has to be found by its folder.
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} if cwd else None
    done = subprocess.run(["git", "--no-replace-objects", *args], cwd=cwd, env=env, input=given, stdout=subprocess.PIPE, check=True)
    return done.stdout.decode("utf-8", "replace")


def lines(cwd, *refs):
    """Every long line in the files of these refs."""
    blobs = git("rev-list", "--objects", "--filter=object:type=blob", "--filter-provided-objects", *refs, cwd=cwd).splitlines()
    text = git("cat-file", "--batch", cwd=cwd, given="".join(line.split()[0] + "\n" for line in blobs).encode())
    return {line for line in map(str.strip, text.splitlines()) if len(line) >= LONG}


def found(text, name):
    """What does not belong here, for each place: the reason and the words."""
    # A table and its head are one block, and so is a paragraph. In a program each line is.
    for block in re.split(r"\n\s*\n" if name.endswith(".md") else r"\n", text):
        if NAMED.search(block) and (count := COUNT.search(block)):
            yield "a result of a named kernel", f"{NAMED.search(block)[0]} … {count[0]}"
    if name.endswith((".json", ".jsonl")) and (record := RECORD.search(text)):
        yield "a record of a named kernel", record[0]
    for case in set(re.findall(r"\b\d{4}/\d{8}\b", text)) - CASES:
        yield "a case of DeepCAD", case
    for other in set(re.findall(r"\besaueng/([\w.-]*\w)", text, re.I)):
        if other.lower().removesuffix(".git") not in REPOSITORIES:
            yield "another repository", other


def problems(heads, start=START):
    if git("rev-parse", "--is-shallow-repository").strip() != "false":
        yield "HEAD", "the history is not complete", ""
        return
    for other in set(git("rev-list", "--max-parents=0", *heads).split()) - {start}:
        yield other, "another beginning", "the history of another repository"
        return
    for tag in heads:
        if git("cat-file", "-t", tag).strip() == "tag":
            for reason, words in found(git("cat-file", "tag", tag), "tag.md"):
                yield tag, reason, f"tag: {words}"
    apart = set()
    asked = subprocess.run(["git", "config", "--path", "publicOnly.apart"], capture_output=True, text=True)
    if asked.returncode == 0:
        apart = lines(asked.stdout.strip(), "--no-walk", "--remotes=origin")
        if not apart:
            yield "HEAD", "nothing to compare with in your own checkout", asked.stdout.strip()
        apart -= lines(None, start, "--remotes=origin")
    seen = set(git("ls-tree", "-r", "--format=%(objectname)", start).split())
    for commit in git("rev-list", *heads, f"^{start}").split():
        message = git("log", "-1", "--format=%B", commit)
        for reason, words in found(message, "message.md"):
            yield commit, reason, f"message: {words}"
        for line in apart.intersection(map(str.strip, message.splitlines())):
            yield commit, "a line of your own checkout", f"message: {line}"
        files = dict(line.split("\t")[::-1] for line in git("-c", "core.quotePath=false", "ls-tree", "-r", "--format=%(objectname)%x09%(path)", commit).splitlines())
        if LIST not in files:
            yield commit, "no list of its files", LIST
            continue
        listed = set(git("cat-file", "blob", files[LIST]).split("\n")) - {""}
        for name in sorted(files.keys() ^ listed):
            yield commit, f"a file that is {'not listed' if name in files else 'listed and not there'}", name
        for name, blob in files.items():
            if blob not in seen:
                seen.add(blob)
                text = git("cat-file", "blob", blob)
                for reason, words in found(text, name):
                    yield commit, reason, f"{name}: {words}"
                for line in apart.intersection(map(str.strip, text.splitlines())):
                    yield commit, "a line of your own checkout", f"{name}: {line}"


def main(words):
    if words == ["--list"]:
        names = sorted({*git("-c", "core.quotePath=false", "ls-files").splitlines(), LIST})
        with open(os.path.join(git("rev-parse", "--show-toplevel").strip(), LIST), "w", encoding="utf-8") as out:
            out.write("\n".join(names) + "\n")
        return 0
    bad = 0
    for commit, reason, where in problems(words or ["HEAD"]):
        bad += 1
        # A log is public too.
        print(f"{commit[:12]}: {reason}" + ("" if os.environ.get("GITHUB_ACTIONS") else f" ({where})"), file=sys.stderr)
    if bad:
        print("This does not belong here. `python3 tools/public_only.py` says where, on your own machine.", file=sys.stderr)
    else:
        print("Everything belongs here.")
    return int(bad > 0)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
