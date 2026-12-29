"""An adapter that lets a kernel stand in for the reader of reference parts.

    stand_in.py ADAPTER [REQUEST]

LupaBench asks a reader what is in a file. With REQUEST, the file with the same case as a request to
a kernel, the kernel builds the part instead. Without it the kernel reads the file itself. So the
judge holds the part of one kernel to that of another (tools/compare.py)."""

import json
from pathlib import Path
import subprocess
import sys

adapter, *request = sys.argv[1:]
asked = json.load(sys.stdin)
if request and asked["op"] == "reference":
    asked = json.loads(Path(request[0]).read_bytes()) | dict(options=asked["options"])
sys.exit(subprocess.run([adapter], input=json.dumps(asked).encode()).returncode)
