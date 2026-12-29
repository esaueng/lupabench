"""Stands between LupaBench and an adapter on the desktop, and notes what each request of a job took.

    lupabench run … --adapter "python3 -S -E tools/watch.py ADAPTER"

It writes the same diary as tools/wasm/ask.py does for a WebAssembly build. `LUPABENCH_DIARY` names its folder. Without that it only passes
everything on."""

from collections import deque
from pathlib import Path
import subprocess
import sys
from threading import Thread
import time

sys.path.insert(0, str(Path(__file__).resolve().parent / "wasm"))
from ask import named, note


def peak(pid):
    """The most memory that a process had so far, in bytes. There is none left when it has ended."""
    try:
        lines = Path(f"/proc/{pid}/status").read_text().splitlines()
    except OSError:
        return None
    return next((1024 * int(line.split()[1]) for line in lines if line.startswith("VmHWM:")), None)


def main(command):
    began = time.perf_counter()
    with subprocess.Popen(command, stdin=subprocess.PIPE, stdout=subprocess.PIPE) as child:
        asked, given_up = deque(), {}

        def pass_on():
            for line in sys.stdin.buffer:
                request, now = named(line), time.perf_counter()
                if request.get("op") != "cancel":
                    asked.append((request, now))
                elif asked:
                    # It belongs to the request that is being carried out, and gets no answer of its own.
                    given_up[asked[-1][1]] = now
                child.stdin.write(line)
                child.stdin.flush()
            child.stdin.close()

        Thread(target=pass_on, daemon=True).start()
        for answer in child.stdout:
            now, (request, sent) = time.perf_counter(), asked.popleft()
            stopped = given_up.pop(sent, None)
            note(
                op=request.get("op"),
                id=request.get("id"),
                ms=1000 * (now - sent),
                since=1000 * (now - began),
                stopped=stopped and 1000 * (now - stopped),
                memory=peak(child.pid),
            )
            sys.stdout.buffer.write(answer)
            sys.stdout.flush()
    return child.returncode


if __name__ == "__main__":
    status = main(sys.argv[1:])
    sys.exit(128 - status if status < 0 else status)
