"""Prepare the development parts of the first three chunks of ABC, to compare kernels on.

abc_files.py CORPORA CACHE. CORPORA is the folder that `lupabench fetch` fills. It needs 7z and
curl. The three archives have 3.9 GB. In CACHE it makes

  abc/cases/CHUNK          links to the histories of DeepCAD
  abc/steps/CHUNK/ID/      the STEP file of each of these parts
  abc/files.sha256         the digest of every file of both
  abc-files/               a suite of 1,200 of the STEP files, to test the import

They are third-party data: never commit or upload them. Held-out parts are not unpacked."""

import hashlib
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

from campaign import sha
from intelligence import holdout
from suites import write_suite

HOST = "https://archive.nyu.edu/rest/bitstreams/{}/retrieve"
# The number of each archive at its host, and its digest.
CHUNKS = {
    "0000": (88598, "52e6dd1b6fa38e3cd99af59b662370829129540030975919c3e256dce6ad1dbe"),
    "0001": (88602, "5b3989583e19137c2034071dfd2a641794d679cba3bd2e02dea68eb6a5c9eb0d"),
    "0002": (88634, "e8d487d3f243584ab31a816a12d0a94fbbed2b488a104796062d3f5b28e10543"),
}
COUNT = 1200
MEMBER = re.compile("([0-9]{8})/[0-9A-Za-z_]+[.]step")


def archive(corpora, chunk):
    number, digest = CHUNKS[chunk]
    path = corpora / "abc/step" / f"abc_{chunk}_step_v00.7z"
    if not path.exists():
        path.parent.mkdir(parents=True, exist_ok=True)
        part = path.with_suffix(".part")
        web = ["--proto", "=https", "--proto-redir", "=https", "--retry", "5", "--retry-all-errors"]
        command = ["curl", "--disable", "--fail", "--silent", "--show-error", "--location", *web]
        subprocess.run([*command, "--output", part, HOST.format(number)], check=True)
        part.rename(path)
    if sha(path) != digest:
        raise ValueError(f"{path} is not the pinned archive")
    return path


def unpack(path, wanted, output):
    """The STEP files of the wanted parts. Nothing else in the archive is written."""
    listed = subprocess.run(["7z", "l", "-slt", "-ba", path], check=True, stdout=-1, text=True).stdout
    names = [line.removeprefix("Path = ") for line in listed.splitlines() if line.startswith("Path = ")]
    chosen = [n for n in names if (found := MEMBER.fullmatch(n)) and found[1] in wanted]
    if {n[:8] for n in chosen} != wanted or len({*chosen}) != len(chosen):
        raise ValueError(f"{path} lacks parts, or has some twice")
    output.mkdir(parents=True)
    members = output.with_suffix(".members")
    members.write_text("\n".join(chosen) + "\n")
    subprocess.run(["7z", "x", "-y", f"-o{output}", path, f"@{members}"], check=True, stdout=-3)
    members.unlink()
    got = sorted(str(p.relative_to(output)) for p in output.rglob("*") if p.is_symlink() or not p.is_dir())
    if got != sorted(chosen) or any((output / n).is_symlink() for n in got):
        raise ValueError(f"7z did not unpack what it was told to from {path}")


def prepare(corpora, cache):
    with tempfile.TemporaryDirectory(dir=cache, prefix=".abc-") as temp:
        work = Path(temp) / "abc"
        (work / "cases").mkdir(parents=True)
        for chunk in CHUNKS:
            histories = (corpora / "deepcad/data/cad_json" / chunk).resolve(strict=True)
            wanted = {p.stem for p in histories.glob("*.json") if not holdout(f"{chunk}/{p.stem}")}
            unpack(archive(corpora, chunk), wanted, work / "steps" / chunk)
            (work / "cases" / chunk).symlink_to(histories)
        files = sorted(
            p for root in ("cases", "steps") for chunk in CHUNKS for p in (work / root / chunk).rglob("*") if p.is_file()
        )
        # Held-out histories lie in the same folders, and are neither read nor listed.
        files = [p for p in files if p.suffix != ".json" or not holdout(f"{p.parent.name}/{p.stem}")]
        lines = [f"{sha(p)}  {p.relative_to(work)}\n" for p in files]
        (work / "files.sha256").write_text("".join(lines))
        steps = {f"step-{hashlib.sha256(p.read_bytes()).hexdigest()}": p for p in files if p.suffix == ".step"}
        chosen = ((key, steps[key].read_bytes()) for key in sorted(steps)[:COUNT])
        source = f"abc@v00 {'+'.join(CHUNKS)}"
        write_suite(Path(temp) / "abc-files", "external", source, "LicenseRef-Onshape-Terms", chosen)
        for name in ("abc-files", "abc"):
            shutil.rmtree(cache / name, ignore_errors=True)
            os.rename(Path(temp) / name, cache / name)


if __name__ == "__main__":
    try:
        prepare(*map(Path, sys.argv[1:3]))
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        raise SystemExit(f"abc: {error}") from error
