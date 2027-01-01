"""Cut a failing case down: the smallest part that still fails in the same way.

    python3 -B tools/minimize.py --ledger results/a/ledger.json --suite cache/features --id CASE --cli target/release/lupabench \\
        --adapter KERNEL --other OTHER_KERNEL_OR_OLDER_BUILD --output results/smaller

It takes steps out, then regions, holes, corners, copies and selectors. It moves the part to the origin, and rounds its numbers. A change stays
when the kernel still fails in the same way and another kernel or an older build makes the part. What is left has to be right there, by the test
points of the recipe checker. docs/cut-down.md has the rules."""

import argparse
from collections import Counter
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from fractions import Fraction
import hashlib
import itertools
import json
import math
import multiprocessing
import os
from pathlib import Path
import re
import shlex
import signal
import subprocess
import tempfile
import time

import blends
from campaign import made_by
import design
from intelligence import holdout, read_dev
import landmarks
import recipe
import settle
from steps import DIRECT
from suites import encode, write_suite

FORMAT = "lupabench.reduction/1"
# The suites whose cases are one history with an answer.
KINDS = ("precision", "synthetic")
NUMBERS = ("volume", "area", "bbox")
# What tells that a part is wrong. Which of these does depends on the part, so they count as one.
SHAPE = ("volume", "area", "surface", "probes", "material witness", "bbox", "topology counts differ")
# How a kernel fails that returns no part.
NO_PART = ("refused", "unsupported-feature", "crash", "timeout")
# What the recipe checker gets for one part, in seconds.
PATIENCE = 30
# One request gets a fifth of all the time, or twice what the whole part took the kernel, and so many seconds at least.
SHARE, SHORTEST = 5, 2
# How fine the mesh of a part is while nobody has measured it yet, as a share of its size.
FINENESS = 1e-3
# What moves with a part, and what only turns with it. In a sketch the same names have two numbers, and those stay.
POINTS, VECTORS = {"origin", "point", "start", "end", "center"}, {"x", "y", "z", "direction", "normal", "by", "step"}
LENGTHS = {*POINTS, "by", "step", "radius", "distance", "other", "thickness", "from", "to"}
# The numbers of a part are rounded to so many digits, or to so many after the point. The roughest comes first.
ROUGH = [(1, None), (None, 0), (2, None), (None, 1), (3, None), (None, 2), (4, None), (None, 3), (5, None), (None, 4), (6, None)]


# How something fails.


def masked(text):
    """The words of a kernel without the numbers."""
    return re.sub(r"-?\d+(\.\d+)?(e[-+]?\d+)?", "#", " ".join((text or "").split()))[:120]


def failure(row, volume=None):
    """In what way a case fails, or None if it does not. Of a part that is only wrong it says where the fault is, in the shape, in a number of the kernel or in
    the mesh, and whether there is too much or too little of it."""
    verdict, cause, grade = row["verdict"], row.get("cause") or "", row.get("grade")
    if verdict in ("refused", "crash"):
        return verdict, masked(cause), masked(row.get("reason"))
    if verdict == "unsupported-feature":
        return verdict, masked(cause), ""
    if verdict in ("timeout", "reference-invalid"):
        return (verdict,)
    if verdict in ("match", "match-loose") and grade in (None, "right"):
        return None
    head = cause.split(":")[0]
    if head and head not in SHAPE:
        return grade or verdict, masked(cause), masked(row.get("reason"))
    there, fault = (row.get("result") or {}).get("volume"), row.get("fault") or "shape"
    if there is None or volume is None or math.isclose(there, volume, rel_tol=settle.STRICT):
        return grade or verdict, fault, ""
    return grade or verdict, fault, "too much" if there > volume else "too little"


def said(way):
    """The same in words."""
    return ": ".join(filter(None, way)) if type(way) is tuple else "nothing wrong"


# A kernel.


class Kernel:
    """`seconds` is the limit for one request, and nothing is asked for long after `until`."""

    def __init__(self, command, seconds, until=math.inf):
        self.command, self.words, self.seconds, self.until = str(command), shlex.split(str(command)), seconds, until

    def limit(self):
        return min(self.seconds, max(SHORTEST, self.until - time.monotonic()))

    def ask(self, request):
        """What it answers. All that it has started ends with it."""
        pipe = subprocess.PIPE
        with subprocess.Popen(self.words, stdin=pipe, stdout=pipe, stderr=subprocess.DEVNULL, start_new_session=True) as process:
            try:
                out, _ = process.communicate(json.dumps(dict(protocol="lupabench/1") | request).encode(), timeout=self.limit())
            except subprocess.TimeoutExpired:
                return dict(status="timeout")
            finally:
                try:
                    os.killpg(process.pid, signal.SIGKILL)
                except OSError:
                    pass
        try:
            return json.loads(out)
        except ValueError:
            return dict(status="crash")

    def make(self, history):
        """A part with its numbers, or how it fails in words of its own."""
        size = max(lengths(history["features"]), default=1.0)
        answer = self.ask(dict(op="replay", id=history["id"], history=history, options=dict(deflection=FINENESS * size, mesh=True)))
        status, reason = answer.get("status"), masked(answer.get("reason"))
        if status == "ok":
            return answer["body"]
        if status == "refused":
            return "refused", masked(answer.get("stage")), reason
        if status == "unsupported":
            return "unsupported-feature", f"kernel: {masked(answer.get('feature'))}", ""
        return ("timeout",) if status == "timeout" else ("crash", status or "", reason)

    def both(self, part):
        """The part, or None if the kernel does not make it. An edit by faces has to come to the same as the steps without it."""
        found = None
        for history in reversed(part):
            body = self.make(history)
            if type(body) is not dict or not body["valid"] or found and not settle.close(found, body):
                return None
            found = body
        return found

    def name(self):
        """Who it is, or None if it does not say."""
        hello = self.ask(dict(op="hello"))
        return f"{hello['kernel']} {hello['version']}" if hello.get("status") == "hello" else None


# What the recipe says.


def helpers(count):
    """Processes for the checker. One that is only forked would keep the input of an adapter open that another thread has just started, and the
    adapter would wait for more."""
    return ProcessPoolExecutor(count, multiprocessing.get_context("forkserver"))


def late(*_):
    raise TimeoutError


def told(history, seconds=PATIENCE):
    """Test points for each step, how far they are from the surface, and whether every step shows and is decided. A text if the part cannot be made,
    and None if the checker does not get that far. It needs a process of its own."""
    signal.signal(signal.SIGALRM, late)
    signal.setitimer(signal.ITIMER_REAL, seconds)
    try:
        body = recipe.Body(settle.named(history))
        found = landmarks.landmarks(body)
        points = iter((tuple(p), inside) for p, inside in found["witnesses"])
        pairs = {name: [(next(points), next(points)) for _ in range(seen["shown"])] for name, seen in found["steps"].items() if seen["shown"]}
        if not pairs:
            return None
        chosen = settle.spread(body, pairs)
        sure = all(seen["shown"] and not seen["undecided"] for seen in found["steps"].values())
        return dict(witnesses=[point for some in chosen.values() for point in some], clearance=settle.clearance(body, chosen), sure=sure)
    except blends.Impossible as error:
        return f"{error}"
    except (ValueError, ArithmeticError, TimeoutError, RecursionError, recipe.Undecided):
        return None
    finally:
        signal.setitimer(signal.ITIMER_REAL, 0)


# Simpler parts. A part is its history. One with an edit by faces also has the history that makes the edited part without it, and every change is made in both.


def without(features, gone):
    """The steps that are left without some of them, by their names, and without copies of those."""
    out, gone = [], {*gone}
    for feature in features:
        if feature["name"] in gone:
            continue
        if feature.get("of", {}).get("type") == "features":
            left = [name for name in feature["of"]["names"] if name not in gone]
            if not left:
                gone.add(feature["name"])
                continue
            feature = feature | dict(of=feature["of"] | dict(names=left))
        out.append(feature)
    if out and out[0].get("operation") == "join":
        out[0] = out[0] | dict(operation="new")
    return out if out and out[0].get("operation") == "new" else None


def runs(count):
    """Stretches of a list to leave out: halves, then quarters, and single ones at last. The end comes first, because nothing builds on it."""
    size = count // 2
    while size:
        yield from ((max(0, end - size), end) for end in range(count, 0, -size))
        size //= 2


def fewer_steps(part):
    """First as far as some step and no further, and then without some in between. An edit by faces goes as a whole, and leaves the part after it or before it."""
    if len(part) > 1:
        yield (part[1],)
        yield (part[0] | dict(features=[feature for feature in part[0]["features"] if feature["type"] not in DIRECT]),)
    names = [feature["name"] for feature in part[0]["features"] if len(part) == 1 or feature["type"] not in DIRECT]
    for gone in itertools.chain((names[k:] for k in range(1, len(names))), (names[a:b] for a, b in runs(len(names)))):
        left = [without(history["features"], gone) for history in part]
        if all(left):
            yield tuple(history | dict(features=some) for history, some in zip(part, left))


def one_less(items, least=1):
    """Only one of them, and then all but one."""
    if len(items) > least:
        if len(items) > 2 and least == 1:
            yield from ([item] for item in items)
        yield from ([*items[:k], *items[k + 1 :]] for k in reversed(range(len(items))))


def line(start, end):
    return dict(type="line", start=start, end=end)


def simpler_outline(segments):
    """The rectangle around it, or a line in place of some of its parts."""
    count = len(segments)
    if segments[0]["type"] == "circle":
        return
    if count > 4 or any(s["type"] == "arc" for s in segments):
        (left, right), (low, high) = ((min(c), max(c)) for c in zip(*(s["start"] for s in segments)))
        corners = [[left, low], [right, low], [right, high], [left, high]]
        if sum(s["start"][0] * s["end"][1] - s["start"][1] * s["end"][0] for s in segments) < 0:
            corners.reverse()
        yield [line(a, b) for a, b in zip(corners, corners[1:] + corners[:1])]
    for first, last in runs(count):
        # A line in place of a single line is the same again, so that takes two of them.
        for end in (last,) if last - first > 1 else (last, last + 1):
            some = segments[first:end]
            if end <= count and count - len(some) >= 2 and (len(some) > 1 or some[0]["type"] == "arc"):
                yield [*segments[:first], line(some[0]["start"], some[-1]["end"]), *segments[end:]]


def simpler_region(region):
    """A sketch with fewer holes, or with simpler outlines. None of them may cross or touch another one."""
    outer, holes = region["profile"]["outer"], region["profile"]["holes"]
    found = itertools.chain(
        ((outer, some) for some in ([[]] if len(holes) > 1 else [])),
        ((outer, some) for some in one_less(holes, 0)),
        ((dict(segments=some), holes) for some in simpler_outline(outer["segments"])),
        ((outer, [*holes[:k], dict(segments=some), *holes[k + 1 :]]) for k, hole in enumerate(holes) for some in simpler_outline(hole["segments"])),
    )
    for outline, inside in found:
        try:
            left, *right = design.sound([[exact(s) for s in loop["segments"]] for loop in (outline, *inside)])
        except (design.DesignError, ArithmeticError):
            continue
        if left and not any(right):
            yield region | dict(profile=dict(outer=outline, holes=inside))


def exact(segment):
    """A part of an outline as the compiler checks it."""
    return {name: value if type(value) in (bool, str) else [*map(Fraction, value)] if type(value) is list else Fraction(value) for name, value in segment.items()}


def simpler_step(feature):
    """A step with less in it."""
    for name in ("profiles", "edges", "faces", "open", "along"):
        for some in one_less(feature.get(name, [])):
            yield feature | {name: some}
    for some in one_less(feature.get("sections", []), 2):
        yield feature | dict(sections=some)
    if len(feature.get("path", [])) > 1:
        yield feature | dict(path=feature["path"][:-1])
    if feature.get("count", 0) > 2:
        yield feature | dict(count=2)
    for k, way in enumerate(feature.get("along", [])):
        if way["count"] > 2:
            yield feature | dict(along=[*feature["along"][:k], way | dict(count=2), *feature["along"][k + 1 :]])
    for k, region in enumerate(feature.get("profiles", [])):
        for other in simpler_region(region):
            yield feature | dict(profiles=[*feature["profiles"][:k], other, *feature["profiles"][k + 1 :]])


def simpler_steps(part):
    """With one simpler step. One that is not the same in both histories stays as it is."""
    for feature in reversed(part[0]["features"]):
        if not all(feature in history["features"] for history in part):
            continue
        for other in simpler_step(feature):
            yield tuple(history | dict(features=[other if one == feature else one for one in history["features"]]) for history in part)


def walked(value, change, name=None, kind=None):
    """The same with other numbers. `change` gets each number, or list of numbers, with its name and the type of what it is in."""
    if type(value) is dict:
        return {key: walked(one, change, key, value.get("type", kind)) for key, one in value.items()}
    if type(value) is list and not all(type(one) in (int, float) for one in value):
        return [walked(one, change, name, kind) for one in value]
    return change(value, name, kind) if type(value) in (list, int, float) else value


def at_the_origin(part):
    """With its first sketch on the axes, or only moved there, or only turned."""
    first = part[0]["features"][0]
    frame = (first.get("profiles") or first.get("sections"))[0].get("frame")
    if not frame:
        return
    axes, here, same = [frame[name] for name in "xyz"], frame["origin"], [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    for turn, move in ((axes, here), (same, here), (axes, [0, 0, 0])):

        def change(value, name, kind):
            if type(value) is not list or len(value) != 3 or name not in POINTS | VECTORS:
                return value
            there = [a - b for a, b in zip(value, move)] if name in POINTS else value
            # No design says anything as fine as the last digits.
            return [round(math.fsum(a * b for a, b in zip(way, there)), 13) + 0.0 for way in turn]

        yield tuple(history | dict(features=walked(history["features"], change)) for history in part)


def is_length(name, kind):
    return name in LENGTHS and not (kind == "revolve" and name in ("from", "to"))


def lengths(features):
    """All lengths and coordinates, without their signs."""
    out = []

    def change(value, name, kind):
        if is_length(name, kind):
            out.extend(map(abs, value if type(value) is list else [value]))
        return value

    walked(features, change)
    return out


def rounded(x, digits, places):
    return round(x, places) + 0.0 if digits is None else float(f"{x:.{digits - 1}e}")


def with_lengths(part, new):
    """Some lengths and coordinates become others, wherever they are, so that what was in one place stays together."""
    other = lambda x: math.copysign(new.get(abs(x), abs(x)), x) + 0.0

    def change(value, name, kind):
        if not is_length(name, kind):
            return value
        return [*map(other, value)] if type(value) is list else other(value)

    def fitting(value):
        """The radius of an arc follows from its ends."""
        if type(value) is list:
            return [*map(fitting, value)]
        if type(value) is not dict:
            return value
        value = {key: fitting(one) for key, one in value.items()}
        return value | dict(radius=math.dist(value["start"], value["center"])) if value.get("type") == "arc" and "radius" in value else value

    return tuple(history | dict(features=fitting(walked(history["features"], change))) for history in part)


def rounder(part):
    """With all its numbers rounded at once, and then with one of them."""
    here = {x for history in part for x in lengths(history["features"])} - {0.0}
    for how in ROUGH:
        if new := {x: y for x in here if (y := rounded(x, *how)) != x}:
            yield with_lengths(part, new)
    for x in sorted(here, key=lambda x: (-len(repr(x)), x)):
        for y in dict.fromkeys(rounded(x, *how) for how in ROUGH):
            # It may not become nothing, and one that is no shorter is no simpler.
            if y and len(repr(y)) < len(repr(x)):
                yield with_lengths(part, {x: y})


def curves(features):
    """How many lines and arcs the sketches have."""
    regions = [region for f in features for region in (*f.get("profiles", ()), *f.get("sections", ())) if "profile" in region]
    return sum(len(loop["segments"]) for region in regions for loop in (region["profile"]["outer"], *region["profile"]["holes"]))


# Each way to make a part simpler, in the order in which they are tried.
WAYS = (fewer_steps, simpler_steps, at_the_origin, rounder)


# The search.


def case(history, expected, **more):
    return encode(dict(format="lupabench.case/1", history=history, expected=expected) | more)


class Search:
    """The smallest part so far, and how many others were tried."""

    def __init__(self, options, part, limits, work, end, threads, recipes):
        self.options, self.part, self.limits, self.work, self.end = options, part, limits, Path(work), end
        self.threads, self.recipes = threads, recipes
        seconds = min(limits["timeout"] / 1000, max(SHORTEST, options.seconds / SHARE))
        self.kernel, *others = kernels = [Kernel(command, seconds, end) for command in (options.adapter, *options.other)]
        # All are asked at once, so that however many do not answer, they take the time of one.
        with ThreadPoolExecutor(len(kernels)) as together:
            mine, *names = together.map(Kernel.name, kernels)
        self.others = [(f"another build of {name}" if name == mine else name, other) for name, other in zip(names, others) if name]
        # The whole part may take the kernel longer than a smaller one (`begin`).
        self.kernel.seconds = min(limits["timeout"] / 1000, max(SHORTEST, options.seconds))
        if not self.others:
            raise ValueError(f"{' and '.join(other.command for other in others)}: not an adapter")
        self.found, self.seen, self.tries, self.count = None, set(), Counter(), itertools.count()
        # How the kernel fails, as the judge has it and in its own words.
        self.way = self.words = None
        # The recipe checker needs seconds for a large part. So the kernels alone cut it down first, and it looks at what is left. They can do that if
        # the numbers show the failure. `trail` has the parts from before each change.
        self.quick, self.trail = False, []

    def begin(self, way, words, took):
        """It fails this way, and so long the kernel took to say so."""
        self.way, self.words = way, words if type(words) is tuple else None
        self.quick = bool(self.words) if way[0] in NO_PART else way[1] in ("shape", "number")
        if way[0] == "timeout":
            # Then it needs its whole limit for each part, also at the end.
            self.kernel.until = math.inf
        else:
            self.kernel.seconds = min(self.kernel.seconds, max(SHORTEST, self.options.seconds / SHARE, 2 * took))

    def judged(self, kernel, history, expected):
        """The row of one case."""
        folder = self.work / f"case-{next(self.count)}"
        write_suite(folder, "precision", "smaller", "Apache-2.0", [(history["id"], case(history, expected))])
        return self.row(kernel, "--suite", folder, history["id"])

    def row(self, kernel, where, folder, key):
        words = [self.options.cli, "case", where, folder, "--id", key, "--adapter", kernel.command]
        words += ["--timeout-ms", str(round(kernel.limit() * 1000)), "--deflection", self.limits["deflection"]]
        done = subprocess.run(words, capture_output=True, text=True)
        if done.returncode:
            raise ValueError(f"lupabench case: {done.stderr.strip()}")
        return json.loads(done.stdout)

    def answered(self, part):
        """The answer for a part, or why there is none. Another kernel has to make it, and the test points of the recipe have to agree."""
        points, patience = None, min(PATIENCE, max(SHORTEST, self.options.seconds / 4))
        for name, other in self.others:
            if not (body := other.both(part)):
                continue
            if points is None and (points := self.recipes.submit(told, part[-1], patience).result()) is None:
                return "without test points"
            if type(points) is str:
                return "impossible"
            expected = {key: body[key] for key in NUMBERS} | {key: points[key] for key in ("witnesses", "clearance")}
            if failure(self.judged(other, part[0], expected)) is None:
                return dict(part=part, expected=expected, by=name, sure=points["sure"])
        return "right in no other kernel"

    def fails(self, part, expected):
        """How the kernel fails at a part that has an answer."""
        return failure(self.judged(self.kernel, part[0], expected), expected["volume"])

    def tried(self, part, last=False):
        """What is said against a part, or the part with its answer, if that is asked for already. The last one is tried even when the time is up."""
        if time.monotonic() > self.end and not last:
            return "too late"
        made = self.kernel.make(part[0])
        # A kernel can fail for the judge alone, which asks for a mesh of another fineness. Then only the judge can tell.
        if self.words and made != self.words or self.way[0] not in NO_PART and type(made) is not dict:
            return "another failure or none"
        if self.quick:
            # One history is enough here. What is left at the end has to be the same by both.
            body = next((body for _, other in self.others if (body := other.both(part[:1]))), None)
            if not body:
                return "right in no other kernel"
            return "another failure or none" if type(made) is dict and settle.close(made, body) else dict(part=part)
        found = self.answered(part)
        if type(found) is dict and self.fails(part, found["expected"]) != self.way:
            return "another failure or none"
        return found

    def new(self, part):
        """Is it another part, and is this the first time? The ways can come to the same one."""
        key = hashlib.sha256(encode(part)).digest()
        fresh = key not in self.seen
        self.seen.add(key)
        return fresh

    def shrink(self, way):
        """Try what one way makes of the part, a few at a time. From the first that still fails it goes on with what comes next, until nothing does."""
        start, changed = 0, False
        while True:
            # The way starts again from the smaller part. What it came to before that is tried once more at the end.
            line = itertools.chain(itertools.islice(enumerate(way(self.part)), start, None), itertools.islice(enumerate(way(self.part)), start))
            while some := [*itertools.islice(line, self.options.jobs)]:
                some = [(k, part) for k, part in some if self.new(part)]
                results = [*self.threads.map(self.tried, (part for _, part in some))]
                self.tries.update("smaller" if type(result) is dict else result for result in results)
                if good := [(k, result) for (k, _), result in zip(some, results) if type(result) is dict]:
                    self.trail.append(self.part)
                    (start, self.found), changed = good[0], True
                    self.part = self.found["part"]
                    break
                if time.monotonic() > self.end:
                    return changed
            else:
                return changed

    def every_way(self):
        """Each in turn, until none of them gets any further."""
        self.new(self.part)
        while any([self.shrink(way) for way in WAYS]) and time.monotonic() < self.end:
            pass

    def run(self):
        whole, end = self.part, self.end
        if self.quick:
            # Some time is left for what comes after it.
            self.end -= 0.3 * (end - time.monotonic())
            self.every_way()
            late, self.end, self.quick = time.monotonic() > self.end, end, False
            if self.part is whole or type(found := self.tried(self.part, True)) is dict:
                self.found = None if self.part is whole else found
                return not late
            # Something went wrong on the way. It goes back to where nothing had, by larger and larger steps, and from there on each part is looked at.
            self.tries.update([found])
            places = [self.trail[-k] for k in itertools.takewhile(lambda k: k < len(self.trail), (2**n for n in range(99)))]
            self.found = next((found for part in places if type(found := self.tried(part)) is dict), None)
            self.part, self.seen = self.found["part"] if self.found else whole, set()
        self.every_way()
        return time.monotonic() < end


# The case.


def read(options, spec):
    """The case as one or two histories, its answer if it has one, and where it is from."""
    if options.corpus:
        words = [options.cli, "convert", options.corpus / f"{options.id}.json", "--id", options.id]
        done = subprocess.run(words, capture_output=True, text=True)
        if done.returncode:
            raise ValueError(f"lupabench convert: {done.stderr.strip()}")
        return [json.loads(done.stdout)["history"]], None, ("a dataset", "that of the dataset")
    manifest = (options.suite / "manifest.json").read_bytes()
    if spec.get("manifest") not in (None, hashlib.sha256(manifest).hexdigest()):
        raise ValueError("the suite is not the one of the ledger")
    manifest = json.loads(manifest)
    if manifest["suite"] not in KINDS:
        raise ValueError(f"only cases of one history can be cut down, and not those of a suite of the kind {manifest['suite']}")
    data = (options.suite / "cases" / f"{options.id}.json").read_bytes()
    if hashlib.sha256(data).hexdigest() != dict(manifest["entries"]).get(options.id):
        raise ValueError("the case has changed")
    doc = json.loads(data)
    return [doc[name] for name in ("history", "rebuilt") if name in doc], doc["expected"], (manifest["source"], manifest["license"])


def own_names(history):
    """Of steps with the same name, each gets one of its own, so that it can be taken out. Nothing can refer to such a name."""
    times, out = Counter(), []
    for feature in history["features"]:
        times[name := feature["name"]] += 1
        out.append(feature | dict(name=f"{name} ({times[name]})") if times[name] > 1 else feature)
    return history | dict(features=out)


def called(key):
    """A name for the smaller part, and not one that a run takes for held out."""
    first = key if re.fullmatch(r"[a-z][a-z0-9-]{0,99}", key) else "case"
    return next(name for k in itertools.count(1) if not holdout(name := f"{first}-smaller" + (f"-{k}" if k > 1 else "")))


def minimize(options):
    """Cut one case down, and say how far that got."""
    ledger, stamp = read_dev(options.ledger)
    started, spec = time.monotonic(), ledger["run"].get("experiment") or {}
    row = next((row for row in ledger["rows"] if row["id"] == options.id), None)
    if row is None or (way := failure(row)) in (None, ("reference-invalid",)):
        raise ValueError(f"{options.id} does not fail in this ledger")
    if not options.other:
        raise ValueError("it takes another kernel or an older build to say what is right")
    if not made_by(options.adapter, ledger["run"].get("build")):
        raise ValueError("the adapter is not the one that made the ledger")
    limits = dict(timeout=spec.get("timeout_ms", 60_000), deflection=str(spec.get("deflection", FINENESS)))
    if way[0] == "timeout" and (least := limits["timeout"] / 1000 * 4) > options.seconds:
        raise ValueError(f"each part takes the kernel its whole time limit, so this needs --seconds {least:g} at least")
    histories, expected, (source, license_id) = read(options, spec)
    name = called(options.id)
    whole = tuple(own_names(history) | dict(id=name) for history in histories)
    options.output.mkdir(parents=True)
    with tempfile.TemporaryDirectory(dir=options.output) as work, helpers(options.jobs) as recipes, ThreadPoolExecutor(options.jobs) as threads:
        search = Search(options, whole, limits, work, started + options.seconds, threads, recipes)
        began = time.monotonic()
        # First the case as it is. It has to fail as it did, to the word.
        if expected:
            way, again = failure(row, expected["volume"]), search.fails([history | dict(id=options.id) for history in histories], expected)
        else:
            again = failure(search.row(search.kernel, "--corpus", options.corpus, options.id))
        if again != way:
            raise ValueError(f"the failure did not come back: it was {said(way)}, and now there is {said(again)}")
        took = time.monotonic() - began
        if not expected and way[0] not in NO_PART:
            # A dataset has only a box, so another kernel has to say what is right.
            if type(found := search.answered(whole)) is str:
                raise ValueError(f"nothing says what is right: the whole part is {found}")
            again = search.fails(whole, found["expected"])
            if again is None or again[1:2] != way[1:2]:
                raise ValueError(f"against {found['by']} the whole part fails in another way: {said(again)}")
        search.begin(again, search.kernel.make(whole[0]), took)
        finished = search.run()
    out = dict(format=FORMAT, id=options.id, ledger=stamp, failure=said(again), tries=dict(search.tries), seconds=round(time.monotonic() - started))
    out |= {word: dict(steps=len(part[0]["features"]), curves=curves(part[0]["features"])) for word, part in (("before", whole), ("after", search.part))}
    out |= dict(finished=finished, smaller=None)
    if found := search.found:
        history, *rebuilt = found["part"]
        record = case(history, found["expected"], **(dict(rebuilt=rebuilt[0]) if rebuilt else {}))
        write_suite(options.output / "suite", "precision", f"cut down from {source}", license_id, [(name, record)])
        steps = [" ".join(filter(None, (feature.get("operation"), feature["type"]))) for feature in history["features"]]
        out |= dict(smaller=name, by=found["by"], sure=found["sure"], steps=steps)
    (options.output / "reduction.json").write_bytes(encode(out))
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    p.add_argument("--ledger", type=Path, required=True)
    where = p.add_mutually_exclusive_group(required=True)
    where.add_argument("--suite", type=Path)
    where.add_argument("--corpus", type=Path)
    p.add_argument("--id", required=True)
    p.add_argument("--cli", type=Path, required=True, help="the lupabench program")
    p.add_argument("--adapter", required=True, help="the one that made the ledger")
    p.add_argument("--other", action="append", default=[], help="another kernel, or an older build. More than one can be named")
    p.add_argument("--output", type=Path, required=True, help="a new folder")
    p.add_argument("--seconds", type=float, default=600, help="stop after this time with what there is")
    p.add_argument("--jobs", type=int, default=4, help="how many parts are tried at once")
    print(json.dumps(minimize(p.parse_args()), indent=1))


if __name__ == "__main__":
    try:
        main()
    except ValueError as error:
        raise SystemExit(f"minimize: {error}") from error
