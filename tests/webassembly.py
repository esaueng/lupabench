"""WebAssembly builds in Node and in browsers: the same answers, crashes, time limits, and a report
that lists every other verdict."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import contextlib
from http.client import HTTPException
import io
import json
import os
from pathlib import Path
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import kernel
import suites
import trial
import webassembly
from ask import ask, call, packed

CLI = Path(sys.argv[1]).resolve()
TOY = Path(sys.argv[2]).resolve()
# The toy adapter as a WebAssembly program.
WASM = Path(sys.argv[3]).resolve()
sys.argv = sys.argv[:1]
HOSTS = [
    host
    for host in webassembly.HOSTS
    if shutil.which({"node": "node", **{h: words[0] for h, words in webassembly.BROWSERS.items()}}[host])
]
HELLO = suites.encode(dict(protocol="lupabench/1", op="hello"))


def program(body, memory=1, writes=False):
    """The smallest WebAssembly program whose start does this. One that writes can call 0, the
    fd_write of WASI."""

    def part(kind, *items):
        data = bytes([len(items)]) + b"".join(items)
        return bytes([kind, len(data)]) + data

    def named(name, kind, index=0):
        return bytes([len(name)]) + name + bytes([kind, index])

    code = b"\0" + body + b"\x0b"
    return b"\0asm\1\0\0\0" + b"".join(
        (
            part(1, b"\x60\0\0", b"\x60\4\x7f\x7f\x7f\x7f\1\x7f"),
            part(2, named(b"wasi_snapshot_preview1", 8)[:-2] + named(b"fd_write", 0, 1)) if writes else b"",
            part(3, b"\0"),
            part(5, bytes([0, memory])),
            part(7, named(b"memory", 2), named(b"_start", 0, int(writes))),
            part(10, bytes([len(code)]) + code),
        )
    )


NOTHING = program(b"")
TRAP = program(b"\x00")
ENDLESS = program(b"\x03\x40\x0c\x00\x0b")
# Asks for a thousand more pages of 64 KiB.
GROWING = program(b"\x41\xe8\x07\x40\x00\x1a")


def write(fd, count):
    """Write as many zeros."""
    size = bytes([count & 127 | 128, count >> 7 & 127 | 128, count >> 14])
    # Where they are and how many, and then the call.
    store = b"\x41\0\x41\x20\x36\2\0" + b"\x41\4\x41" + size + b"\x36\2\0"
    return store + b"\x41" + bytes([fd]) + b"\x41\0\x41\1\x41\x08\x10\0\x1a"


# Says much more than fits into the address or the head of a request, and then answers.
TALKING = program(write(2, 100000) + write(1, 3), 2, True)

# A browser that closes the page on the first case, and until then does what page.mjs does. A slow one
# takes a while to end after that.
DYING = """
import http.client, json, signal, sys, time, urllib.parse
if sys.argv[1] == "slow":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
address = urllib.parse.urlsplit(sys.argv[-1])
def call(what, body=b""):
    line = http.client.HTTPConnection(address.hostname, address.port)
    line.request("POST", address.path + what, body)
    return line.getresponse()
work = call("work")
call("ready?about=" + urllib.parse.quote(json.dumps(dict(compile=1, agent="Chrome/1.0"))))
for line in work:
    # The name of the session and the number of the request. A session that ends has only a name.
    if line.startswith(b"data: ") and b" " in line[6:].strip():
        case = line.split()[2].decode()
        about, request = call(f"request?id={case}").read().split(b"\\n", 1)
        if json.loads(request)["op"] != "hello":
            work.close()
            time.sleep(4 if sys.argv[1] == "slow" else 0)
            sys.exit()
        said = dict(protocol="lupabench/1", status="hello", kernel="toy", version="1")
        did = dict(code=0, ms=1, bytes=1, since=1, files=[])
        call(f"done?id={case}", json.dumps(did).encode() + b"\\n" + json.dumps(said).encode())
"""


OTHER = """
import subprocess, sys
print(subprocess.run(sys.argv[1:], stdin=sys.stdin, stdout=-1, text=True).stdout.replace('"kernel":"toy"', '"kernel":"other"'), end="")
"""


def job(name):
    """A job that the toy adapter can do: a block of 20 x 14 mm that gets higher."""

    def block(high):
        corners = [[-10, -7], [10, -7], [10, 7], [-10, 7]]
        sides = [dict(type="line", start=a, end=b) for a, b in zip(corners, corners[1:] + corners[:1])]
        frame = dict(origin=[0, 0, 0], x=[1, 0, 0], y=[0, 1, 0], z=[0, 0, 1])
        profile = dict(frame=frame, profile=dict(outer=dict(segments=sides), holes=[]))
        feature = {"type": "extrude", "name": "block", "operation": "new", "from": 0, "to": high, "profiles": [profile]}
        return dict(format="lupabench.history/1", id=name, features=[feature])

    def answer(high):
        points = [[[0, 0, high - 0.4], True], [[0, 0, high + 0.4], False]]
        return dict(volume=280 * high, area=560 + 68 * high, bbox=dict(min=[-10, -7, 0], max=[10, 7, high]), witnesses=points, clearance=0.4, shells=1)

    def up(what, by):
        return [dict(type="move_faces", name=what, by=[0, 0, by], faces=[dict(type="extreme", direction=[0, 0, 1])])]

    steps = [
        dict(type="save"),
        dict(type="edit", name="raise", features=up("move", 3), expected=answer(13)),
        dict(type="cancel", name="stop", features=up("slow", 5), after_ms=100, expected=answer(18)),
        dict(type="reopen"),
        dict(type="rebuild", name="higher", history=block(16), expected=answer(16)),
    ]
    return dict(format="lupabench.job/1", id=name, start=dict(history=block(10), expected=answer(10)), steps=steps)


def blocks(count):
    """Cases that the toy adapter can build: blocks, by their size."""
    from intelligence import holdout

    found = (x for x in suites.generated("synthetic", 4000, 1) if "block" in x[0] and not holdout(x[0]))
    return [next(found) for _ in range(count)]


class Hosts(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()

    def write(self, data):
        path = self.folder / "program.wasm"
        path.write_bytes(data)
        return path

    def each(self, path):
        for host in HOSTS:
            with self.subTest(host=host), webassembly.served(path, host, self.folder) as (address, about):
                yield host, address, about

    def test_a_kernel_answers_as_on_the_desktop(self):
        # In WebAssembly it cannot be cancelled, because it has one thread there.
        env = dict(os.environ, LUPABENCH_TOY_JOB="deaf")
        desktop = subprocess.run(TOY, input=HELLO, stdout=-1, check=True, env=env).stdout
        for host, address, about in self.each(WASM):
            command = webassembly.adapter(address).split()
            done = subprocess.run(command, input=HELLO, capture_output=True)
            self.assertEqual((done.returncode, done.stdout), (0, desktop))
            self.assertGreater(about["compile"], 0)
            self.assertRegex(webassembly.host_name(about["agent"]).lower(), rf"^{host}[.\w]* [\d.]+$")

    def test_a_whole_job(self):
        """The kernel keeps its part from one request to the next, and reads and writes files. What it cannot be told while it works costs it its
        part, and it goes on with a saved one."""
        suite, folder = self.folder / "jobs", self.folder / "diary"
        suites.write_suite(suite, "job", "Test", "Apache-2.0", [(name, suites.encode(job(name)), None) for name in ("first", "second", "third")])
        folder.mkdir()
        # The saved file is read by another kernel. This one only has another name.
        other = self.folder / "other.py"
        other.write_text(OTHER)

        def ran(adapter, name):
            command = [CLI, "run", "--suite", suite, "--split", "all", "--adapter", adapter, "--jobs", "3"]
            command += ["--reference-adapter", f"{sys.executable} {other} {TOY}"]
            env = dict(os.environ, LUPABENCH_TOY_JOB="deaf", LUPABENCH_DIARY=str(folder / name))
            (folder / name).mkdir()
            subprocess.run([*command, "--output", self.folder / name], env=env, capture_output=True, check=True)
            rows = json.loads((self.folder / name / "ledger.json").read_bytes())["rows"]
            return [(r["id"], r["verdict"], [(s["step"], s["verdict"], s.get("ended")) for s in r["steps"]]) for r in rows]

        kinds = [("start", None), ("save", None), ("edit", None), ("cancel", "restart"), ("reopen", None), ("rebuild", None)]
        right = [(name, "match", [(kind, "match", ended) for kind, ended in kinds]) for name in ("first", "second", "third")]
        self.assertEqual(ran(f"{sys.executable} -S -E {ROOT / 'tools/watch.py'} {TOY}", "desktop"), right)
        for host, address, _ in self.each(WASM):
            self.assertEqual(ran(webassembly.adapter(address), host), right)
        for name, pages in ((path.name, trial.diary(path)) for path in folder.iterdir()):
            with self.subTest(name):
                # Each job has two processes, because the first one had to end.
                self.assertEqual({key: [[line["op"] for line in page if line["op"] != "measure"] for page in some] for key, some in pages.items()},
                                 {key: [["open", "export", "edit", "export"], ["open", "open", "open"]] for key, *_ in right})
                lines = [line for some in pages.values() for page in some for line in page]
                self.assertTrue(all(0 < line["ms"] <= line["since"] and line["memory"] > 0 for line in lines), lines)

    def test_a_kernel_writes_the_file_that_it_was_asked_for(self):
        for _, address, _ in self.each(WASM):
            out = self.folder / "part.step"
            out.unlink(missing_ok=True)
            asked = [dict(op="open", id="one", history=job("one")["start"]["history"]), dict(op="export", file=str(out)), dict(op="open", id="two", files=[str(out)])]
            asked.append(dict(op="open", id="three", files=[str(self.folder / "nothing.step")]))
            lines = b"".join(suites.encode(dict(protocol="lupabench/1") | request) for request in asked)
            done = subprocess.run(webassembly.adapter(address).split(), input=lines, capture_output=True, check=True)
            self.assertEqual([json.loads(line)["status"] for line in done.stdout.splitlines()], ["done", "done", "done", "refused"])
            self.assertEqual(json.loads(out.read_bytes()), asked[0]["history"])

    def test_a_trap_is_a_crash_and_the_next_request_is_answered(self):
        for _, address, _ in self.each(self.write(TRAP)):
            for _ in range(2):
                done = subprocess.run(webassembly.adapter(address).split(), input=HELLO, capture_output=True)
                self.assertEqual((done.returncode, done.stdout), (134, b""))
                self.assertIn(b"unreachable", done.stderr)

    def test_a_request_that_is_given_up_stops(self):
        for host, address, _ in self.each(self.write(ENDLESS)):
            # More than the processors and the connections of a browser. If they went on, the last
            # one would not even start.
            command = webassembly.adapter(address).split()
            children = [subprocess.Popen(command, stdin=-1, stdout=-3) for _ in range(12)]
            for child in children:
                child.stdin.write(HELLO)
                child.stdin.close()
            for child in children:
                with self.assertRaises(subprocess.TimeoutExpired):
                    child.wait(0.2)
                child.kill()
                child.wait()
            self.assertIn("agent", json.loads(call(address, "about")), host)

    def test_a_measured_request_has_a_deadline_too(self):
        for _, address, _ in self.each(self.write(ENDLESS)):
            with self.assertRaises(TimeoutError):
                ask(address, HELLO, 0.5)

    def test_messages_of_any_length_come_with_the_answer(self):
        for _, address, _ in self.each(self.write(TALKING)):
            answer, did = ask(address, HELLO)
            self.assertEqual((answer, did["code"], did["said"]), (bytes(3), 0, "\0" * 100000))

    def test_the_memory_is_the_most_that_a_request_had(self):
        for data, pages in ((NOTHING, 1), (GROWING, 1001)):
            for _, address, _ in self.each(self.write(data)):
                answer, did = ask(address, HELLO)
                self.assertEqual((answer, did["code"], did["bytes"]), (b"", 0, pages * 65536))

    def test_a_host_that_does_not_start_is_an_error(self):
        for host in HOSTS:
            with self.subTest(host), self.assertRaisesRegex(ValueError, f"{host} did not start"):
                with webassembly.served(self.write(b"no program"), host, self.folder):
                    pass

    def browser(self, code, *more):
        """This program in the place of Chrome."""
        script = self.folder / "browser.py"
        script.write_text(code)
        return patch.dict(webassembly.BROWSERS, chrome=(sys.executable, str(script), *more))

    def test_a_browser_that_never_gets_to_the_page_is_an_error(self):
        started = time.monotonic()
        with self.browser("import time; time.sleep(60)"), patch.object(webassembly, "PATIENCE", 1):
            with self.assertRaisesRegex(ValueError, "chrome did not start"):
                with webassembly.served(WASM, "chrome", self.folder):
                    pass
        self.assertLess(time.monotonic() - started, 30)

    def test_a_browser_without_its_page_is_dead_before_it_ends(self):
        with self.browser(DYING, "slow"), webassembly.served(WASM, "chrome", self.folder) as (address, _):
            webassembly.alive(address, "chrome")
            started = time.monotonic()
            with self.assertRaises(OSError):
                ask(address, suites.encode(dict(protocol="lupabench/1", op="replay")), 1)
            with self.assertRaisesRegex(ValueError, "chrome ended during the run"):
                webassembly.alive(address, "chrome")
            self.assertLess(time.monotonic() - started, 3)

    def test_a_limit_is_for_the_whole_reply(self):
        head, body = [b"HTTP/1.1 200 OK\r\n", *[b"x: y\r\n"] * 20, b"content-length: 40\r\n\r\n"], [b"x"] * 40

        def reply(pieces):
            """A server for one request."""
            with socket.create_server(("127.0.0.1", 0)) as server:
                yield f"http://127.0.0.1:{server.getsockname()[1]}/"
                line, _ = server.accept()
                with line, contextlib.suppress(OSError):
                    line.recv(65536)
                    for wait, piece in pieces:
                        time.sleep(wait)
                        line.sendall(piece)

        def at(wait, pieces):
            return [(wait, piece) for piece in pieces]

        for name, pieces, wrong in (
            ("whole", at(0, head + body), None),
            ("cut short", at(0, head + body[:10]), HTTPException),
            ("slow", at(0, head) + at(0.1, body), TimeoutError),
            ("slow head", at(0.1, head) + at(0, body), TimeoutError),
            ("slow head without an end", at(0.1, head[:-1]), TimeoutError),
        ):
            with self.subTest(name), ThreadPoolExecutor(1) as threads:
                server = reply(pieces)
                address = next(server)
                rest = threads.submit(next, server, None)
                started = time.monotonic()
                if wrong:
                    with self.assertRaises(wrong):
                        call(address, "", seconds=0.5)
                else:
                    self.assertEqual(call(address, "", seconds=0.5), b"x" * 40)
                self.assertLess(time.monotonic() - started, 1)
                rest.result()

        # The clock decides, also if the timer gets its turn too late, or when the reply is already here.
        class Late(threading.Timer):
            start = cancel = lambda self: None

        class Last(Late):
            def cancel(self):
                self.function()

        for timer, pieces, wrong in ((Late, at(0, head) + at(0.02, body), TimeoutError), (Last, at(0, head + body), None)):
            with self.subTest(timer), patch.object(threading, "Timer", timer), ThreadPoolExecutor(1) as threads:
                server = reply(pieces)
                address = next(server)
                rest = threads.submit(next, server, None)
                if wrong:
                    with self.assertRaises(wrong):
                        call(address, "", seconds=0.5)
                else:
                    self.assertEqual(call(address, "", seconds=0.5), b"x" * 40)
                rest.result()

    def test_nobody_else_can_ask(self):
        with webassembly.served(WASM, "node", self.folder) as (address, _):
            wrong = address.rsplit("/", 2)[0] + "/0123456789abcdef0123456789abcdef/"
            self.assertEqual(call(wrong, "say", packed(dict(last=True), HELLO)), b"")


class Report(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
        self.addCleanup(temp.cleanup)
        self.folder = Path(temp.name).resolve()
        suites.write_suite(self.folder / "cases/precision", "precision", "Test", "Apache-2.0", blocks(9))

    def run_tool(self, *more, env=None, name="toy"):
        command = [sys.executable, "-B", ROOT / "tools/webassembly.py", "--cli", CLI, "--cases", self.folder / "cases"]
        command += ["--kernel", name, TOY, WASM, "-", "https://example.org", "0" * 40, "--pools", "precision"]
        command += ["--output", self.folder / "out", *more]
        done = subprocess.run([*map(str, command)], env={**os.environ, **(env or {})}, capture_output=True, text=True)
        self.assertEqual(done.returncode, 0, done.stderr)
        (path,) = (self.folder / "out").glob("*/webassembly.json")
        return json.loads(path.read_bytes()), done.stdout

    def test_the_same_build_differs_nowhere(self):
        report, text = self.run_tool("--hosts", *HOSTS, "--parts", "3", "--rounds", "6")
        (pool,) = report["pools"]
        self.assertEqual(pool["cases"], 9)
        self.assertEqual({*pool["kernels"]["toy"]}, {*HOSTS})
        for host in HOSTS:
            self.assertEqual(pool["kernels"]["toy"][host], dict(differ=[], compared=9, exact=9, largest=0))
        self.assertIn("No verdict and no grade differs", text)
        data = report["speed"]["kernels"]["toy"]["data"]
        self.assertEqual({k: [len(part) for part in v] for k, v in data.items()}, {h: [6] * 3 for h in ("desktop", *HOSTS)})
        self.assertTrue(all(run["wall"] > 0 and run["memory"] > 0 for v in data.values() for part in v for run in part))
        self.assertEqual(report["kernels"][0]["files"]["wasm"]["bytes"], WASM.stat().st_size)

    def test_every_other_verdict_is_listed(self):
        # A program in WebAssembly does not see the environment, so only the desktop build is wrong.
        report, text = self.run_tool("--hosts", "node", "--parts", "0", env=dict(LUPABENCH_TOY_SKEW="1"))
        found = report["pools"][0]["kernels"]["toy"]["node"]["differ"]
        self.assertEqual({x["id"] for x in found}, {key for key, _ in blocks(9)})
        self.assertTrue(all((x["desktop"], x["here"]) == ("mismatch, wrong", "match, right") for x in found), found)
        for x in found:
            self.assertIn(f"`{x['id']}`", text)
        self.assertNotIn("No verdict", text)

    def test_what_a_dead_browser_left_is_no_result(self):
        script = self.folder / "dying.py"
        script.write_text(DYING)
        options = argparse.Namespace(cli=CLI, cases=self.folder / "cases", output=self.folder, jobs=2)
        toy = webassembly.Kernel("toy", TOY, WASM, None, "", "", "1")
        folder = self.folder / "browser"
        dying = patch.dict(webassembly.BROWSERS, chrome=(sys.executable, str(script), "quick"))
        with dying, contextlib.redirect_stderr(io.StringIO()):
            with self.assertRaisesRegex(ValueError, "chrome ended during the run"):
                webassembly.ran(options, toy, "chrome", folder, ["precision"])
        self.assertEqual([*folder.glob("*/ledger.json")], [*folder.glob("*.part/ledger.json")])
        with contextlib.redirect_stderr(io.StringIO()):
            paths = webassembly.ran(options, toy, "node", folder, ["precision"])
        rows = json.loads(paths["precision"].read_bytes())["rows"]
        self.assertEqual([r["grade"] for r in rows], ["right"] * 9)

    def test_the_verdicts_are_those_of_the_ledgers(self):
        report, _ = self.run_tool("--hosts", "node", "--parts", "0")
        self.assertEqual(
            report["kernels"][0]["verdicts"],
            {host: dict(precision={"match, right": 9}) for host in ("desktop", "node")},
        )


class Entries(unittest.TestCase):
    ENTRY = dict(source="s", ref="main", build="b", adapter="a", pools=dict(precision="strict"))

    def test_a_wasm_entry_is_checked(self):
        good = dict(build="b", adapter="a.wasm", translators="c.wasm")
        kernel.check("one", {**self.ENTRY, "wasm": good})
        for wrong in ({**good, "more": "x"}, {k: v for k, v in good.items() if k != "build"}, {**good, "adapter": "../a"}, {**good, "translators": "/a"}):
            with self.assertRaises(ValueError, msg=wrong):
                kernel.check("one", {**self.ENTRY, "wasm": wrong})

    def test_a_kernel_without_a_browser_build_is_named(self):
        args = type("Args", (), dict(kernels=["one"], hosts=["node"], pools=["precision"]))
        with self.assertRaisesRegex(ValueError, "no WebAssembly build for one"), patch.object(kernel, "newest") as build:
            kernel.wasm(dict(one=self.ENTRY), args)
        build.assert_not_called()


if __name__ == "__main__":
    unittest.main()
