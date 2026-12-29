"""The adapter that LupaBench starts for a WebAssembly build. It passes each request to serve.mjs with
the files that it names, and gives back the answers, the messages and the exit code as if the kernel
had run here. The kernel keeps its part as long as this runs."""

from contextlib import suppress
import http.client
import json
import math
import os
from pathlib import Path
import socket
import sys
import threading
import time
from urllib.parse import urlsplit


def packed(about, *parts):
    """One line about it, and then all of its bytes."""
    return b"".join([json.dumps(about).encode(), b"\n", *parts])


def unpacked(reply):
    """The answer in bytes, what the program did besides, and the files that it wrote."""
    about, _, rest = reply.partition(b"\n")
    about, files = json.loads(about), {}
    for path, size in about.pop("files"):
        files[path], rest = rest[:size], rest[size:]
    return rest, about, files


def ask(address, request, seconds=None):
    """One request, and then the program ends. The answer in bytes, and what the program did besides. LupaBench has a time limit of its own."""
    return unpacked(call(address, "say", packed(dict(last=True), request), seconds))[:2]


def call(address, what, request=b"", seconds=None):
    """The whole reply. If there is a limit, all of it has to be here by then."""
    end = time.monotonic() + (seconds or math.inf)
    parts = urlsplit(address)
    line = http.client.HTTPConnection(parts.hostname, parts.port, timeout=seconds)
    line.connect()
    connection = line.sock

    # A limit of the connection itself would start anew with every piece of the reply. This only ends the
    # waiting. The clock says whether the reply was late, whenever this gets its turn.
    def stop():
        with suppress(OSError):
            connection.shutdown(socket.SHUT_RDWR)

    timer = threading.Timer(seconds or 0, stop)
    if seconds:
        timer.start()
    try:
        line.request("POST", parts.path + what, request)
        reply, late = line.getresponse().read(), time.monotonic() >= end
    except (OSError, http.client.HTTPException):
        if time.monotonic() < end:
            raise
        late = True
    finally:
        timer.cancel()
        line.close()
    if late:
        raise TimeoutError
    return reply


# One page of the diary for each process.
PAGE = f"{time.time_ns()}-{os.getpid()}.jsonl"


def note(**what):
    """Write down what a request took, if somebody wants to know."""
    if folder := os.environ.get("LUPABENCH_DIARY"):
        with open(Path(folder) / PAGE, "a", encoding="utf-8") as diary:
            diary.write(json.dumps(what) + "\n")


def named(request):
    """What a request asks for, if it can be read."""
    with suppress(ValueError):
        asked = json.loads(request)
        if isinstance(asked, dict):
            return asked
    return {}


def main(address):
    parts = urlsplit(address)
    # The program belongs to this connection.
    line = http.client.HTTPConnection(parts.hostname, parts.port)

    def say(about, *more, out=None):
        line.request("POST", parts.path + "say", packed(about, *more))
        answer, did, files = unpacked(line.getresponse().read())
        # It writes no other file than the one that it was asked for.
        if out in files:
            Path(out).write_bytes(files[out])
        sys.stdout.buffer.write(answer)
        sys.stdout.flush()
        for text in (did.get("said"), did.get("trap")):
            if text:
                print(text, file=sys.stderr)
        return did

    for request in sys.stdin.buffer:
        asked = named(request)
        files = {path: Path(path).read_bytes() for path in asked.get("files") or [] if Path(path).is_file()}
        about = dict(files=[[path, len(data)] for path, data in files.items()])
        did = say(about, *files.values(), request, out=asked.get("file"))
        note(op=asked.get("op"), id=asked.get("id"), ms=did["ms"], since=did["since"], memory=did["bytes"])
        if "code" in did:
            return did["code"]
    return say(dict(end=True))["code"]


if __name__ == "__main__":
    sys.exit(main(sys.argv[1]))
