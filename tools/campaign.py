"""Run a recoverable development campaign. Requires POSIX and GNU time."""

import argparse
import errno
import fcntl
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import time

from suites import encode


def sha(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def fingerprint(digest):
    """Mirror experiment::fingerprint for a single executable without arguments."""
    return hashlib.sha256(f"file:{digest}".encode()).hexdigest()


def made_by(command, digest):
    """Whether an adapter command is the one that a ledger names. An older ledger names none.
    This mirrors experiment::fingerprint and pin_program with arguments."""
    if not digest:
        return True
    # What Rust splits at. Python alone also takes four control characters for spaces.
    program, *rest = re.findall(r"[\S\x1c-\x1f]+", str(command)) or [""]
    program = shutil.which(program) if "/" not in program else program
    if not program or not Path(program).is_file():
        return False
    hashes = [f"file:{sha(Path(program))}"]
    for word in rest:
        path = Path(word)
        text = f"arg:{hashlib.sha256(word.encode()).hexdigest()}"
        hashes.append(f"file:{sha(path)}" if path.is_file() else text)
    return hashlib.sha256("\n".join(hashes).encode()).hexdigest() == digest


def state(path):
    """The file behind a path and every symlink that leads to it. Any write,
    replacement or rename moves a change time, so putting the original back does
    not restore this."""
    path = path.absolute()
    found = []
    here = Path(path.anchor)
    rest = list(path.parts[:0:-1])
    while rest:
        name = rest.pop()
        if name == "..":
            here = here.parent
            continue
        info = (here / name).lstat()
        if not stat.S_ISLNK(info.st_mode):
            here /= name
            continue
        found.append(info)
        if len(found) > 40:  # The limit Linux applies to a whole path.
            raise OSError(errno.ELOOP, os.strerror(errno.ELOOP), str(path))
        target = Path(os.readlink(here / name))
        if target.is_absolute():
            here = Path(target.anchor)
        rest.extend(p for p in reversed(target.parts) if p != target.anchor)
    found.append(path.stat())
    return [
        (s.st_dev, s.st_ino, s.st_size, s.st_mtime_ns, s.st_ctime_ns) for s in found
    ]


def pinned(executables):
    """Digest and file state per executable, read before it is first used."""
    pins = {}
    for path in executables:
        before = state(path)
        pins[path] = (sha(path), before)
    return pins


def unchanged(pins):
    for path, (digest, before) in pins.items():
        if state(path) != before or sha(path) != digest:
            raise ValueError(f"executable changed during the run: {path.name}")


def lone(paths):
    """The runner splits adapter commands on spaces. Its richer syntax may also
    depend on scripts or configuration that a digest here cannot pin."""
    for p in paths:
        if not p.is_file() or not os.access(p, os.X_OK) or str(p).split() != [str(p)]:
            raise ValueError("expected executable paths without arguments or spaces")


def built_by(ledger, expected):
    """Compare what the runner hashed as it launched the adapter and any reader.
    This also shows a swapped parent folder, which leaves the file untouched."""
    run = json.loads(ledger.read_bytes())["run"]
    found = [run["build"], run["experiment"]["reader_digest"]]
    if found[: len(expected)] != expected:
        raise ValueError("shard ran a different executable")


def selection(suite, settings):
    args = ["--suite", suite, "--split", "dev", "--seed", str(settings["seed"])]
    if settings["count"] is not None:
        args.extend(["--count", str(settings["count"])])
    return args


def identity(args):
    paths = [args.cli, args.adapter]
    if args.reference_adapter:
        paths.append(args.reference_adapter)
    lone(paths)
    cpu = Path("/proc/cpuinfo")
    model = (
        next(
            (
                line.split(":", 1)[-1].strip()
                for line in cpu.read_text().splitlines()
                if line.startswith("model name")
            ),
            None,
        )
        if cpu.exists()
        else None
    )
    return dict(
        format="lupabench.campaign/1",
        executables=[sha(p) for p in paths],
        manifest=sha(args.suite / "manifest.json"),
        count=args.count,
        seed=args.seed,
        shards=args.shards,
        jobs=args.jobs,
        timeout_ms=args.timeout_ms,
        split="dev",
        platform=[
            platform.system(),
            platform.release(),
            platform.machine(),
            model,
            os.cpu_count(),
        ],
        toolchain=[
            platform.python_version(),
            subprocess.check_output(["rustc", "--version"], text=True).strip(),
        ],
        environment=args.environment,
    )


def run(args):
    out = args.output
    out.mkdir(exist_ok=True, parents=True)
    with (out / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        execute(args)


def execute(args):
    tools = [args.cli, args.adapter]
    if args.reference_adapter:
        tools.append(args.reference_adapter)
    pins = pinned(tools)
    builds = [fingerprint(pins[tool][0]) for tool in tools[1:]]
    settings = identity(args)
    out = args.output
    pin = out / "campaign.json"
    if pin.exists():
        if pin.read_bytes() != encode(settings):
            raise ValueError("campaign environment, build, source or selection changed")
    else:
        if any(p.name != "lock" for p in out.iterdir()):
            raise ValueError("refusing nonempty output without campaign identity")
        with pin.open("xb") as f:
            f.write(encode(settings))
    select = selection(args.suite, settings)
    keys = subprocess.check_output([args.cli, "list", *select], text=True).splitlines()
    if not 1 <= args.shards <= len(keys):
        raise ValueError("shard count outside selection")
    manifest = json.loads((args.suite / "manifest.json").read_bytes())
    expected = dict(manifest["entries"])
    ext = ".step" if manifest["suite"] == "external" else ".json"
    # Rust verifies newly run shards. Verify cached inputs too, including
    # the case where every shard is already complete.
    for key in keys:
        if sha(args.suite / "cases" / (key + ext)) != expected[key]:
            raise ValueError("campaign input changed")
    command = [
        args.cli,
        "run",
        *select,
        "--adapter",
        args.adapter,
        "--jobs",
        str(args.jobs),
        "--timeout-ms",
        str(args.timeout_ms),
    ]
    if args.reference_adapter:
        command.extend(["--reference-adapter", args.reference_adapter])
    parts = []
    for i in range(args.shards):
        name = f"part-{i:05d}"
        finished = out / name
        if not finished.exists():
            print(f"running shard {i + 1}/{args.shards}", flush=True)
            with tempfile.TemporaryDirectory(prefix=".pending-", dir=out) as tmp:
                temp = Path(tmp)
                data = temp / "run"
                stats = temp / "time"
                start = time.monotonic()
                with (temp / "progress.log").open("w+") as log:
                    process = subprocess.run(
                        [
                            "/usr/bin/time",
                            "-f",
                            "%U %S %M",
                            "-o",
                            stats,
                            *command,
                            "--shard",
                            f"{i}/{args.shards}",
                            "--output",
                            data,
                        ],
                        stderr=log,
                        stdout=log,
                    )
                    if process.returncode:
                        log.seek(0)
                        print(log.read()[-4096:], file=sys.stderr)
                        process.check_returncode()
                elapsed = time.monotonic() - start
                user, system, rss = stats.read_text().split()
                unchanged(pins)
                if identity(args) != settings:
                    raise ValueError("campaign changed during run")
                built_by(data / "ledger.json", builds)
                receipt = dict(
                    index=i,
                    campaign=sha(pin),
                    ledger=sha(data / "ledger.json"),
                    seconds=elapsed,
                    user_seconds=float(user),
                    system_seconds=float(system),
                    max_rss_kib=int(rss),
                )
                (data / "receipt.json").write_bytes(encode(receipt))
                (temp / "progress.log").rename(data / "progress.log")
                data.rename(finished)
        ledger = finished / "ledger.json"
        receipt = json.loads((finished / "receipt.json").read_bytes())
        if (
            receipt["index"] != i
            or receipt["campaign"] != sha(pin)
            or receipt["ledger"] != sha(ledger)
        ):
            raise ValueError("incompatible or altered shard")
        # A cached shard may come from a version without this check.
        built_by(ledger, builds)
        parts.append(ledger)
    if identity(args) != settings:
        raise ValueError("campaign changed before merge")
    with tempfile.TemporaryDirectory(prefix=".merge-", dir=out) as tmp:
        data = Path(tmp) / "run"
        subprocess.run(
            [args.cli, "merge", "--suite", args.suite, "--output", data, *parts],
            check=True,
            stdout=subprocess.DEVNULL,
        )
        unchanged(pins)
        combined = out / "combined"
        # Never repeat a cached summary. Only the ledger digest is checked.
        summary = (data / "summary.md").read_text()
        if combined.exists():
            if sha(combined / "ledger.json") != sha(data / "ledger.json"):
                raise ValueError("combined ledger changed")
        else:
            data.rename(combined)
    print(summary)


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for name in ("cli", "adapter", "suite", "output", "reference-adapter"):
        p.add_argument(
            "--" + name,
            type=lambda s: Path(s).absolute(),
            required=name != "reference-adapter",
        )
    p.add_argument(
        "--environment",
        required=True,
        help="Pinned runner image or toolchain and library version label",
    )
    for name, default in (
        ("count", None),
        ("seed", 1),
        ("shards", 4),
        ("jobs", 4),
        ("timeout-ms", 60000),
    ):
        p.add_argument("--" + name, type=int, default=default)
    args = p.parse_args()
    if not args.environment.strip() or not 1 <= args.jobs <= 6 or args.timeout_ms <= 0:
        p.error("provide a nonempty environment, positive timeout and 1 to 6 jobs")
    try:
        run(args)
    except (ValueError, OSError, subprocess.CalledProcessError) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
