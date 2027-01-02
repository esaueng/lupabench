"""An adapter that lets a kernel build a planted mistake in place of the part that it is asked for. For tools/settle.py.

    python3 -B tools/build_mistake.py PLANS ADAPTER     # PLANS/ID.json is the history that the kernel gets in place of that of case ID

It starts anew for each request, and there are hundreds for one design. So it is a file of its own that loads nothing else."""

import json
import subprocess
import sys


def main(plans, adapter):
    asked = json.load(sys.stdin)
    if asked["op"] == "replay":
        with open(f"{plans}/{asked['id']}.json", encoding="utf-8") as file:
            asked["history"] = json.load(file)
    return subprocess.run([adapter], input=json.dumps(asked).encode()).returncode


if __name__ == "__main__":
    sys.exit(main(*sys.argv[1:]))
