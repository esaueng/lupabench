"""Turn a design, a recipe with named dimensions, into a plain history, before and after its edits.

Nothing in a design is executed. Its expressions are read by a small parser and worked out exactly,
and each number is rounded once, when it is written. So the same design gives the same bytes on every
machine. See docs/design-format.md."""

import argparse
import copy
from decimal import Decimal
from fractions import Fraction
import json
import math
from pathlib import Path
import re
import sys

import outlines
from suites import encode

FORMAT = "lupabench.design/1"
# Digits after the point of a sine or a cosine, and of a root. The format says how many, so that everyone who
# reads a design works with the same numbers. Two of them closer than SAME are equal.
PLACES, ROOTS = 50, 100
# As many as it takes until those of a sine are certain, whatever the angle.
DIGITS = 300
SAME = Fraction(1, 10**40)
# No length is above FAR, and none that has to be above zero is below SMALL, in mm. A history has
# 64-bit numbers, and with these it is the part that was checked. SMALL is also the least turn.
FAR, SMALL = 100_000, Fraction(1, 10**6)
LONGEST = 200
# As many as a design may have, so that no design takes long to check.
STEPS, EDITS, PARTS, DEEPEST = 100, 20, 1000, 40
# As many as a history may have. And no two directions of a pattern are closer than this, by the sine between them.
COPIES, APART = 10_000, Fraction(1, 10**6)
# As many points as a route may have, or a loft sections. No straight piece of a route and no bend is below LEAST, in mm.
POINTS, LEAST = 100, Fraction(1, 10)
NAME = re.compile(r"[a-z][a-z0-9_]*")
ID = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
ITEM = re.compile(r"[A-K][1-9][0-9]?")
TOKEN = re.compile(r"\s*(?:(\d+(?:\.\d+)?)|([a-z][a-z0-9_]*)|([-+*/(),]))")
LIMIT = re.compile(r"([^<>=]+)(<=|>=|<|>)([^<>=]+)")
OPERATIONS = ("new", "join", "cut", "intersect")


class DesignError(ValueError):
    """What is wrong with a design, in words for whoever wrote it."""


# Numbers.


def usual(x):
    return x == 0 or Fraction(1, 10**12) <= abs(x) <= 10**9


def number(value):
    """The number that somebody wrote. 0.1 is a tenth, and not the closest binary number."""
    if type(value) not in (int, float) or not math.isfinite(value) or not usual(Fraction(repr(value))):
        raise DesignError(f"{value!r} is not a number between 1e-12 and 1e9")
    return Fraction(repr(value))


def shown(x):
    return f"{float(x):.12g}" if abs(x) < 10**300 else "a number of more than 300 digits"


def pi():
    """As many digits as nobody can get at: an expression has at most LONGEST characters."""
    one = 10 ** (DIGITS + 10)

    def arctan(n):
        """Of 1 / n."""
        total, term, k = 0, one // n, 1
        while term:
            total += term // k if k % 4 == 1 else -(term // k)
            term //= n * n
            k += 2
        return total

    return Fraction((16 * arctan(5) - 4 * arctan(239)) // 10**10, 10**DIGITS)


PI = pi()


def rounded(x):
    return Fraction(round(x * 10**PLACES), 10**PLACES)


def root(x):
    if x <= -SAME:
        raise DesignError("the square root of a negative number")
    x = max(x, Fraction(0))
    n, d = math.isqrt(x.numerator), math.isqrt(x.denominator)
    if (n * n, d * d) == (x.numerator, x.denominator):
        return Fraction(n, d)
    return Fraction(math.isqrt(x.numerator * 100**ROOTS // x.denominator), 10**ROOTS)


def cosine(degrees):
    """Of an angle in degrees, by its series. The usual one differs between machines in the last digit."""
    one = 10**DIGITS
    turn = degrees % 360
    x = round(min(turn, 360 - turn) * PI / 180 * one)
    total, term, n = one, one, 0
    while term:
        n += 2
        term = -term * x * x // (one * one * n * (n - 1))
        # A negative term never gets above -1 by rounding down.
        if term == -1:
            break
        total += term
    return rounded(Fraction(total, one))


FUNCTIONS = {
    "min": (2, min),
    "max": (2, max),
    "sqrt": (1, root),
    "sin": (1, lambda a: cosine(a - 90)),
    "cos": (1, cosine),
}


class Expression:
    """A parser for numbers, names, + - * /, brackets and the functions above."""

    def __init__(self, text, values):
        if len(text) > LONGEST:
            raise DesignError(f"an expression has more than {LONGEST} characters")
        self.text, self.values, self.tokens, at = text, values, [], 0
        while text[at:].strip():
            found = TOKEN.match(text, at)
            if not found:
                raise DesignError(f"{text!r} has something in it that no expression has: {text[at:].strip()[:10]!r}")
            self.tokens.append(found[0].strip())
            at = found.end()

    def value(self):
        out = self.sum()
        if self.tokens:
            raise DesignError(f"{self.text!r} does not end where it should: {self.tokens[0]!r}")
        return out

    def next(self, *wanted):
        """The next token, if it is one of those."""
        return self.tokens.pop(0) if self.tokens and self.tokens[0] in wanted else None

    def expect(self, token):
        if not self.next(token):
            raise DesignError(f"{self.text!r} lacks a {token!r}")

    def sum(self):
        out = self.product()
        while sign := self.next("+", "-"):
            other = self.product()
            out = out + other if sign == "+" else out - other
        return out

    def product(self):
        out = self.single()
        while sign := self.next("*", "/"):
            other = self.single()
            if sign == "/" and abs(other) < SAME:
                raise DesignError(f"{self.text!r} divides by zero")
            out = out * other if sign == "*" else out / other
        return out

    def single(self):
        if self.next("-"):
            return -self.single()
        if self.next("("):
            out = self.sum()
            self.expect(")")
            return out
        token = self.tokens.pop(0) if self.tokens else ""
        if token[:1].isdigit():
            return Fraction(token)
        if token in FUNCTIONS and self.next("("):
            count, function = FUNCTIONS[token]
            given = [self.sum()]
            while self.next(","):
                given.append(self.sum())
            self.expect(")")
            if (len(given) != 1) if count == 1 else (len(given) < 2):
                raise DesignError(f"{self.text!r} gives {token} the wrong number of values")
            return function(*given)
        if NAME.fullmatch(token):
            if token not in self.values:
                raise DesignError(f"{self.text!r} uses {token!r}, which is not a dimension")
            return self.values[token]
        raise DesignError(f"{self.text!r} lacks a value")


class Values(dict):
    """The dimensions, which remember who asked for them."""

    def __init__(self, **given):
        super().__init__(given)
        self.used = set()

    def __getitem__(self, name):
        self.used.add(name)
        return super().__getitem__(name)


def holds(limit, values):
    found = LIMIT.fullmatch(limit)
    if not found:
        raise DesignError(f"the limit {limit!r} has to compare two values with <=, >=, < or >")
    a, b = (Expression(side, values).value() for side in (found[1], found[3]))
    if found[2][0] == ">":
        a, b = b, a
    return a <= b + SAME if "=" in found[2] else a < b - SAME


# Documents.


def fields(thing, what, needed, optional=()):
    if type(thing) is not dict:
        raise DesignError(f"{what} is not an object")
    if missing := [k for k in needed if k not in thing]:
        raise DesignError(f"{what} lacks {', '.join(missing)}")
    if unknown := [k for k in thing if k not in needed and k not in optional]:
        raise DesignError(f"{what} has {', '.join(unknown)}, which is not in the format")


def items(thing, what, least=0, most=None):
    if type(thing) is not list or len(thing) < least:
        raise DesignError(f"{what} is not a list" + (f" of {least} or more" if least else ""))
    if most and len(thing) > most:
        raise DesignError(f"{what} are more than {most}")
    return thing


def matching(text, pattern, what):
    if type(text) is not str or len(text) > 60 or not pattern.fullmatch(text):
        raise DesignError(f"{text!r} is not {what}")
    return text


def covered(thing, what):
    return {matching(item, ITEM, f"an item of docs/test-parts.md, in {what}") for item in items(thing, what)}


def unique(pairs):
    out = dict(pairs)
    if len(out) < len(pairs):
        raise DesignError("a name comes twice in one object")
    return out


def no_number(text):
    raise DesignError(f"{text} is not a number")


def written(text):
    """A number of the file. One with too many digits would become another one without a word."""
    value = float(text)
    # Python's decimals have no exponent of any size either.
    nothing = not re.search("[1-9]", re.split("[eE]", text)[0])
    if len(text) > 40 or not nothing and (value == 0 or math.isinf(value) or Decimal(repr(value)) != Decimal(text)):
        raise DesignError(f"{text[:40]} has more digits than a 64-bit number keeps. An expression, in quotes, keeps them all")
    return int(text) if re.fullmatch("-?[0-9]+", text) else value


def read(text):
    """A design from its file."""
    try:
        out = json.loads(text, object_pairs_hook=unique, parse_constant=no_number, parse_float=written, parse_int=written)
    except RecursionError as error:
        raise DesignError("it is nested too deeply") from error
    level, depth = [out], 0
    while level:
        level = [y for x in level if type(x) in (dict, list) for y in (x.values() if type(x) is dict else x)]
        depth += 1
        if depth > DEEPEST:
            raise DesignError("it is nested too deeply")
    return out


# Sketches.


class Sizes:
    """Works out the numbers of a step."""

    def __init__(self, values):
        self.values = values
        # Of all outlines so far.
        self.parts = 0

    def one(self, given):
        if type(given) is str:
            return Expression(given, self.values).value()
        return number(given)

    def many(self, given, count, what):
        if type(given) is not list or len(given) != count:
            raise DesignError(f"{what} needs {count} numbers")
        return [self.one(x) for x in given]

    def length(self, given, what):
        out = self.one(given)
        if abs(out) > FAR:
            raise DesignError(f"{what} is {shown(out)}, and no length is above {FAR} mm")
        return out

    def size(self, given, what):
        out = self.length(given, what)
        if out <= 0:
            raise DesignError(f"{what} is {shown(out)}, and has to be above zero")
        if out < SMALL:
            raise DesignError(f"{what} is {shown(out)}, and has to be {shown(SMALL)} mm or more")
        return out

    def point(self, given, count, what):
        self.many(given, count, what)
        return [self.length(x, f"a number of {what}") for x in given]

    def direction(self, given, count, what):
        """Any length will do."""
        out = self.many(given, count, what)
        length = root(sum(x * x for x in out))
        if length <= SAME:
            raise DesignError(f"{what} has no length")
        return [x / length for x in out]

    def count(self, given, what="a count"):
        out = self.one(given)
        whole = round(out)
        # A root that is a whole number has a rest at most.
        if abs(out - whole) > SAME:
            raise DesignError(f"{what} is {shown(out)}, and has to be a whole number")
        if whole < 2:
            raise DesignError(f"{what} is {whole}, and has to be 2 or more, with the original")
        return whole

    def span(self, step, most):
        a, b = self.one(step["from"]), self.one(step["to"])
        if a >= b:
            raise DesignError(f"it goes from {shown(a)} to {shown(b)}, and has to go up")
        if b - a < SMALL:
            raise DesignError(f"it goes from {shown(a)} to {shown(b)}, less than {shown(SMALL)}")
        if a < -most or b > most:
            raise DesignError(f"it goes from {shown(a)} to {shown(b)}, and has to stay between -{most} and {most}")
        return a, b


def cross(a, b):
    return [a[k - 2] * b[k - 1] - a[k - 1] * b[k - 2] for k in range(3)]


def dot(a, b):
    return sum(x * y for x, y in zip(a, b))


def moved(p, n, way):
    return [a + n * b for a, b in zip(p, way)]


def between(a, b):
    return [y - x for x, y in zip(a, b)]


def sized(x):
    return root(dot(x, x))


def plain(x):
    """As it is written in the history."""
    if type(x) is list:
        return [plain(y) for y in x]
    return float(x) + 0.0


def circle(center, radius):
    return dict(type="circle", center=center, radius=radius, ccw=True)


def outline(given, sizes):
    """The segments of a closed outline, each from where the last one ended."""
    fields(given, "an outline", (), ("circle", "rectangle", "path"))
    if len(given) != 1:
        raise DesignError("an outline is one of circle, rectangle and path")
    [(kind, shape)] = given.items()
    if kind == "circle":
        fields(shape, "a circle", ("center", "diameter"))
        return [circle(sizes.point(shape["center"], 2, "a center"), sizes.size(shape["diameter"], "a diameter") / 2)]
    if kind == "rectangle":
        fields(shape, "a rectangle", ("from", "to"))
        a, b = (sizes.point(shape[k], 2, "a corner") for k in ("from", "to"))
        if not all(x <= y - SMALL for x, y in zip(a, b)):
            raise DesignError(
                f"a rectangle has to go from its lower left corner to its upper right one, {shown(SMALL)} mm or more each way"
            )
        shape = [dict(to=p) for p in ([b[0], a[1]], b, [a[0], b[1]], a)]
        ends = [p["to"] for p in shape]
    else:
        ends = []
        for part in items(shape, "a path", 2):
            fields(part, "a part of a path", ("to",), ("center", "turn"))
            ends.append(sizes.point(part["to"], 2, "an end"))
    out = []
    for k, part in enumerate(shape):
        start, end = ends[k - 1], ends[k]
        if sum((a - b) ** 2 for a, b in zip(start, end)) < SMALL**2:
            raise DesignError(f"part {k + 1} of an outline ends where it starts, or less than {shown(SMALL)} mm from there")
        if "center" not in part:
            if "turn" in part:
                raise DesignError(f"part {k + 1} of an outline turns without a center")
            out.append(dict(type="line", start=start, end=end))
            continue
        center = sizes.point(part["center"], 2, "a center")
        if part.get("turn") not in ("left", "right"):
            raise DesignError(f"part {k + 1} of an outline has to turn left or right")
        radius, other = (root(sum((a - b) ** 2 for a, b in zip(p, center))) for p in (start, end))
        if abs(radius - other) > SAME:
            raise DesignError(
                f"part {k + 1} of an outline starts {shown(radius)} from its center and ends {shown(other)} from it"
            )
        out.append(
            dict(type="arc", start=start, end=end, center=center, radius=radius, ccw=part["turn"] == "left")
        )
    return out


def back(segments):
    """The same outline the other way round."""
    out = []
    for s in reversed(segments):
        s = dict(s)
        if "start" in s:
            s["start"], s["end"] = s["end"], s["start"]
        if "ccw" in s:
            s["ccw"] = not s["ccw"]
        out.append(s)
    return out


def sound(region):
    """Stop at an outline that crosses or touches itself or another one. Says which of them turn left."""
    outer, *holes = shapes = [outlines.shape(segments) for segments in region]
    if found := outlines.conflict(shapes):
        if found[0] == found[1]:
            raise DesignError("an outline crosses or touches itself")
        raise DesignError("a hole of a sketch touches the outline or another hole")
    # They are apart, so one point says where all of an outline is.
    points = [hole[0].start for hole in holes]
    if not all(outlines.inside(outer, p) for p in points):
        raise DesignError("a hole of a sketch is outside the outline")
    if any(outlines.inside(hole, p) for hole in holes for p in points if p is not hole[0].start):
        raise DesignError("a hole of a sketch is inside another one")
    return [outlines.turns_left(x) for x in shapes]


def sketch(given, sizes):
    """The frame of a sketch, and its regions with every outline the way round that a history wants."""
    fields(given, "a sketch", ("frame", "regions"))
    fields(given["frame"], "a frame", ("origin", "x", "y"))
    origin = sizes.point(given["frame"]["origin"], 3, "an origin")
    x, y = (sizes.direction(given["frame"][k], 3, f"the {k} of a frame") for k in "xy")
    if abs(dot(x, y)) > SAME:
        raise DesignError("the x and y of a frame are not at a right angle")
    regions = []
    for region in items(given["regions"], "the regions", 1):
        fields(region, "a region", ("outer",), ("holes",))
        holes = items(region.get("holes", []), "the holes")
        loops = [outline(x, sizes) for x in (region["outer"], *holes)]
        sizes.parts += sum(map(len, loops))
        if sizes.parts > PARTS:
            raise DesignError(f"the outlines have more than {PARTS} parts together")
        left = sound(loops)
        regions.append([s if turns == (k == 0) else back(s) for k, (s, turns) in enumerate(zip(loops, left))])
    return dict(origin=origin, x=x, y=y, z=cross(x, y)), regions


def profiles(frame, regions):
    def loop(segments):
        return dict(segments=[{k: v if k in ("type", "ccw") else plain(v) for k, v in s.items()} for s in segments])

    placed = {k: plain(v) for k, v in frame.items()}
    return [dict(frame=placed, profile=dict(outer=loop(o), holes=[loop(h) for h in hs])) for o, *hs in regions]


# Steps.


def extrude(step, sizes):
    fields(step, "it", ("id", "type", "operation", "from", "to", "sketch"), ("needs", "covers"))
    a, b = sizes.span(step, FAR)
    return {"from": plain(a), "to": plain(b), "profiles": profiles(*sketch(step["sketch"], sizes))}


def revolve(step, sizes):
    fields(step, "it", ("id", "type", "operation", "from", "to", "axis", "sketch"), ("needs", "covers"))
    a, b = sizes.span(step, 360)
    if b - a > 360:
        raise DesignError("it turns by more than 360 degrees")
    if SAME < 360 - (b - a) < SMALL - SAME:
        raise DesignError(f"it leaves less than {shown(SMALL)} degrees of a whole turn")
    frame, regions = sketch(step["sketch"], sizes)
    fields(step["axis"], "the axis", ("point", "direction"))
    point = sizes.point(step["axis"]["point"], 2, "the point of the axis")
    way = sizes.direction(step["axis"]["direction"], 2, "the direction of the axis")
    for outer, *_ in regions:
        one, other = sorted(outlines.sides(outlines.shape(outer), point, way))
        if one > outlines.TOUCH:
            raise DesignError("the sketch is on both sides of the axis")
        # What is worked out has rounded digits, which must not decide about a sketch of just this size.
        if other + outlines.ONE < SMALL:
            raise DesignError(f"the sketch gets less than {shown(SMALL)} mm away from the axis")
    across = [u + v for u, v in zip([x * way[0] for x in frame["x"]], [y * way[1] for y in frame["y"]])]
    origin = [o + x * point[0] + y * point[1] for o, x, y in zip(frame["origin"], frame["x"], frame["y"])]
    return {
        "from": plain(a * PI / 180),
        "to": plain(b * PI / 180),
        "axis": dict(origin=plain(origin), direction=plain(across)),
        "profiles": profiles(frame, regions),
    }


def reach(shape, way):
    """How far an outline goes one way in its plane, times the length of `way`."""
    length = sized(way)
    if length <= SAME:
        return Fraction(0)
    x, y = (a / length for a in way)
    return Fraction(outlines.sides(shape, (0, 0), (y, -x))[0]) * length


def to_face(step, sizes):
    fields(step, "it", ("id", "type", "operation", "from", "face", "needs", "sketch"), ("covers",))
    if not step["needs"]:
        raise DesignError("needs has to name the steps that make its face")
    start = sizes.length(step["from"], "from")
    return {"from": plain(start), "face": selected(step["face"], sizes, "faces", FACES), "profiles": profiles(*sketch(step["sketch"], sizes))}


class Route:
    """The way of a sweep: `ways` has the direction after each point, and `turns` the cosine and the sine at each."""

    def __init__(self, given, closed, sizes):
        if type(closed) is not bool:
            raise DesignError("closed is true or false")
        self.closed, self.points, self.bends = closed, [], []
        for k, one in enumerate(items(given, "the points of the route", 3 if closed else 2, POINTS)):
            fields(one, "a point of the route", ("at",), ("bend",))
            self.points.append(sizes.point(one["at"], 3, "a point of the route"))
            self.bends.append(sizes.length(one["bend"], "a bend") if "bend" in one else None)
            if "bend" in one and (k == 0 or not closed and k == len(given) - 1):
                raise DesignError("a route has no bend at its first point, and only a closed one has it at its last")
            if "bend" in one and self.bends[-1] < LEAST:
                raise DesignError(f"a bend is {shown(self.bends[-1])}, and has to be {shown(LEAST)} mm or more")
        ends = [*self.points[1:], *self.points[: int(closed)]]
        lines = [between(a, b) for a, b in zip(self.points, ends)]
        self.lengths = [sized(line) for line in lines]
        for k, length in enumerate(self.lengths, 1):
            if length < LEAST:
                raise DesignError(f"point {k} of the route is {shown(length)} mm from the next, and has to be {shown(LEAST)} mm away or more")
        # A history knows a closed route by its end, and then there is a corner that nothing here has looked at.
        if not closed and len(self.points) > 2 and sized(between(self.points[-1], self.points[0])) < LEAST:
            raise DesignError("the route comes back to its first point. If it is closed, say so and leave out the last point")
        self.ways = [[x / length for x in line] for line, length in zip(lines, self.lengths)]
        self.turns = [self.turn(k) for k in range(len(self.points))]
        if closed:
            self.flat()

    def joint(self, k):
        """Whether two lines meet at this point."""
        return self.closed or 0 < k < len(self.points) - 1

    def turn(self, k):
        if not self.joint(k):
            return Fraction(1), Fraction(0)
        a, b = self.ways[k - 1], self.ways[k]
        c, s, bend = dot(a, b), sized(cross(a, b)), self.bends[k]
        if s <= SAME and c > 0:
            if bend:
                raise DesignError(f"point {k + 1} of the route has a bend, and the route goes straight on there")
            return Fraction(1), Fraction(0)
        if c > cosine(SMALL):
            raise DesignError(f"the route turns by less than {shown(SMALL)} degrees at point {k + 1}")
        if c < cosine(most := 179 if bend else 170):
            raise DesignError(f"the route turns by more than {most} degrees at point {k + 1}")
        return c, s

    def flat(self):
        normal = max((cross(a, b) for a, b in zip([self.ways[-1], *self.ways], self.ways)), key=sized)
        if any(abs(dot(between(self.points[0], p), normal)) > SAME for p in self.points):
            raise DesignError("a closed route has to lie in one plane")

    def taken(self, k):
        """What the bend at a point takes of the lines on both sides."""
        c, s = self.turns[k]
        return self.bends[k] * s / (1 + c) if self.bends[k] else Fraction(0)

    def pieces(self):
        """The straight pieces that are left and the arcs, as a history has them, and how long each straight one is."""
        out, left, many = [], [], len(self.points)
        at = self.points[0]
        for k, way in enumerate(self.ways):
            corner = (k + 1) % many
            rest = self.lengths[k] - self.taken(k) - self.taken(corner)
            left.append(rest)
            if rest < -SAME:
                raise DesignError(f"the bends at both ends of the line from point {k + 1} of the route need {shown(-rest)} mm more than it has")
            if SAME < rest < LEAST:
                raise DesignError(f"the bends leave {shown(rest)} mm of the line from point {k + 1} of the route, and it has to be {shown(LEAST)} mm or more, or nothing")
            if rest <= SAME and any(self.turns[n][1] and not self.bends[n] for n in (k, corner)):
                raise DesignError(f"the bends leave nothing of the line from point {k + 1} of the route, and it ends at a sharp corner")
            bend = self.bends[corner]
            end = [rounded(x) for x in moved(self.points[corner], -self.taken(corner), way)] if bend else self.points[corner]
            if rest > SAME:
                out.append(dict(type="line", start=plain(at), end=plain(end)))
                at = end
            if bend:
                (c, s), after = self.turns[corner], self.ways[corner]
                inward = [(b - c * a) / s for a, b in zip(way, after)]
                center = moved(moved(self.points[corner], -self.taken(corner), way), bend, inward)
                end = [rounded(x) for x in moved(self.points[corner], self.taken(corner), after)]
                normal = [x / s for x in cross(way, after)]
                shape = dict(center=[rounded(x) for x in center], normal=[rounded(x) for x in normal])
                out.append(dict(type="arc", start=plain(at), end=plain(end)) | {k: plain(v) for k, v in shape.items()})
                at = end
        return out, left

    def fits(self, frame, shape, left):
        """Whether an outline, which is carried along, stays off the axes of the bends, and has something left of each line."""
        x, y, many = frame["x"], frame["y"], len(self.points)
        # Where the route is in the sketch. It stays there.
        at = [dot(between(frame["origin"], self.points[0]), way) for way in (x, y)]

        def most(way):
            """How far it goes one way from the route."""
            flat = [dot(way, x), dot(way, y)]
            return reach(shape, flat) - dot(at, flat)

        for k, way in enumerate(self.ways):
            corner = (k + 1) % many
            # Each point of the outline goes as far as the planes that halve the corners.
            slant = [Fraction(0)] * 3
            for n, sign, other in ((corner, 1, self.ways[corner % len(self.ways)]), (k, -1, self.ways[k - 1])):
                if self.joint(n) and not self.bends[n]:
                    slant = moved(slant, Fraction(sign) / (1 + self.turns[n][0]), other)
            if left[k] > SAME and left[k] - most(slant) < SMALL:
                raise DesignError(f"the line from point {k + 1} of the route is too short for the sketch: nothing is left of it inside a sharp corner")
            if not self.joint(corner) or corner == 0:
                continue
            (c, s), after = self.turns[corner], self.ways[corner]
            if self.bends[corner]:
                inward = [(b - c * a) / s for a, b in zip(way, after)]
                if (room := self.bends[corner] - most(inward)) < SMALL:
                    raise DesignError(f"the sketch reaches {shown(-room)} mm over the axis of the bend at point {corner + 1} of the route, and has to stay {shown(SMALL)} mm away from it")
            if s:
                axis = cross(way, after)
                x, y = ([a * c + b + d * dot(axis, v) / (1 + c) for a, b, d in zip(v, cross(axis, v), axis)] for v in (x, y))


def sweep(step, sizes):
    fields(step, "it", ("id", "type", "operation", "route", "sketch"), ("closed", "needs", "covers"))
    route = Route(step["route"], step.get("closed", False), sizes)
    pieces, left = route.pieces()
    frame, regions = sketch(step["sketch"], sizes)
    if abs(dot(between(frame["origin"], route.points[0]), frame["z"])) > SAME:
        raise DesignError("the first point of the route is not in the plane of the sketch")
    if sized(between(frame["z"], route.ways[0])) > SAME:
        raise DesignError("the route does not leave the sketch at a right angle: x × y of its frame has to be the direction to the second point")
    for outer, *_ in regions:
        route.fits(frame, outlines.shape(outer), left)
    return dict(path=pieces, profiles=profiles(frame, regions))


def alike(a, b):
    """Whether two parts of neighbouring sections match."""
    if a["type"] != b["type"]:
        return False
    if a["type"] == "arc":
        one, other = (turned(s) for s in (a, b))
        return a["ccw"] == b["ccw"] and max(abs(x - y) for x, y in zip(one, other)) <= SAME
    return True


def turned(arc):
    """The cosine and the sine of the angle of an arc."""
    a, b = (between(arc["center"], arc[k]) for k in ("start", "end"))
    return [x / arc["radius"] ** 2 for x in (dot(a, b), a[0] * b[1] - a[1] * b[0])]


def loft(step, sizes):
    fields(step, "it", ("id", "type", "operation", "sections"), ("needs", "covers"))
    given = items(step["sections"], "the sections", 2, POINTS)
    found = []
    for k, one in enumerate(given):
        if type(one) is dict and "point" in one:
            fields(one, "a section that is a point", ("point",))
            if 0 < k < len(given) - 1:
                raise DesignError("only the first or the last section can be a point")
            found.append((sizes.point(one["point"], 3, "a point"), None, None))
            continue
        frame, regions = sketch(one, sizes)
        if len(regions) != 1:
            raise DesignError(f"section {k + 1} has {len(regions)} regions, and has to have one")
        found.append((frame["origin"], frame, regions[0]))
    if all(frame is None for _, frame, _ in found):
        raise DesignError("a loft from a point to a point is nothing")

    def height(one, over, sign):
        """How far all of a section is in front of the plane of another, or behind it."""
        way = [sign * x for x in over["z"]]
        out = dot(between(over["origin"], one[0]), way)
        if one[1]:
            out -= reach(outlines.shape(one[2][0]), [-dot(one[1][k], way) for k in "xy"])
        return out

    for k, (one, other) in enumerate(zip(found, found[1:]), 1):
        both = f"sections {k} and {k + 1}"
        if one[1] and other[1]:
            if len(one[2]) != len(other[2]):
                raise DesignError(f"{both} have {len(one[2]) - 1} and {len(other[2]) - 1} holes, and have to have as many")
            for a, b in zip(one[2], other[2]):
                if len(a) != len(b):
                    raise DesignError(f"{both} have outlines of {len(a)} and {len(b)} parts, and have to have as many")
                for n, (s, t) in enumerate(zip(a, b), 1):
                    if not alike(s, t):
                        raise DesignError(f"{both} do not match at part {n}: a line goes to a line, a circle to a circle, and an arc to one of the same angle that turns the same way")
        elif len((one[2] or other[2])) > 1:
            raise DesignError(f"{both} do not match: one is a point, and the other has a hole")
        if (one[1] and height(other, one[1], 1) < SMALL) or (other[1] and height(one, other[1], -1) < SMALL):
            raise DesignError(f"section {k + 1} is not wholly in front of section {k}, where the z of both points to")
    return dict(sections=[profiles(frame, [region])[0] if frame else dict(point=plain(at)) for at, frame, region in found])


SELECTORS = dict(all=None, through="point", nearest="point", parallel="direction", extreme="direction", face="direction")
FACES = dict(through="point", extreme="direction")


def selected(given, sizes, what, selectors):
    """The selector of an edge or a face, as a history has it."""
    kind = given.get("type") if type(given) is dict else None
    if type(kind) is not str or kind not in selectors:
        raise DesignError(f"{what} are selected by {', '.join(selectors)}")
    key = selectors[kind]
    fields(given, f"the selector {kind}", ("type", key) if key else ("type",))
    if not key:
        return given
    return {"type": kind, key: plain(sizes.point(given[key], 3, "a point") if key == "point" else sizes.direction(given[key], 3, "a direction"))}


def blend(size):
    def compiled(step, sizes):
        fields(step, "it", ("id", "type", "needs", size, "edges"), ("covers",))
        if not step["needs"]:
            raise DesignError("needs has to name the steps that make its edges")
        edges = [selected(edge, sizes, "edges", SELECTORS) for edge in items(step["edges"], "the edges", 1)]
        return {size: plain(sizes.size(step[size], f"the {size}")), "edges": edges}

    return compiled


def turn(given, sizes, most):
    """An angle of less than `most` degrees."""
    out = sizes.one(given)
    if not SMALL <= abs(out) <= most - SMALL:
        raise DesignError(f"the angle is {shown(out)}, and has to be between {shown(SMALL)} and {shown(most - SMALL)} degrees")
    return out


def uneven(step, sizes):
    kind = "angle" if "angle" in step else "other"
    fields(step, "it", ("id", "type", "needs", "distance", kind, "faces", "edges"), ("covers",))
    if not step["needs"]:
        raise DesignError("needs has to name the steps that make its edges")
    size = sizes.size(step["other"], "the other distance") if kind == "other" else turn(step["angle"], sizes, 180) * PI / 180
    if size < 0:
        raise DesignError("the angle has to be above zero")
    return {
        "distance": plain(sizes.size(step["distance"], "the distance")),
        kind: plain(size),
        "faces": [selected(face, sizes, "faces", FACES) for face in items(step["faces"], "the faces", 1)],
        "edges": [selected(edge, sizes, "edges", SELECTORS) for edge in items(step["edges"], "the edges", 1)],
    }


def draft(step, sizes):
    fields(step, "it", ("id", "type", "needs", "angle", "plane", "faces"), ("covers",))
    if not step["needs"]:
        raise DesignError("needs has to name the steps that make its faces")
    faces = [selected(face, sizes, "faces", FACES) for face in items(step["faces"], "the faces", 1)]
    return dict(angle=plain(turn(step["angle"], sizes, 90) * PI / 180), plane=flat(step["plane"], sizes), faces=faces)


def shell(step, sizes):
    fields(step, "it", ("id", "type", "needs", "thickness", "open"), ("covers",))
    if not step["needs"]:
        raise DesignError("needs has to name the steps that it hollows")
    faces = [selected(face, sizes, "faces", FACES) for face in items(step["open"], "the open faces")]
    return dict(thickness=plain(sizes.size(step["thickness"], "the thickness")), open=faces)


def linear(step, sizes):
    fields(step, "it", ("id", "type", "of", "along"), ("needs", "covers"))
    along, ways = [], []
    for one in items(step["along"], "along", 1, 2):
        fields(one, "a direction of the pattern", ("step", "count"))
        way, count = sizes.point(one["step"], 3, "a step"), sizes.count(one["count"])
        if dot(way, way) < SMALL**2:
            raise DesignError(f"a step of the pattern is shorter than {shown(SMALL)} mm")
        if any(abs(x) * (count - 1) > FAR for x in way):
            raise DesignError(f"the last copy is moved by more than {FAR} mm")
        ways.append(way)
        along.append(dict(step=plain(way), count=count))
    if len(ways) == 2:
        across = cross(*ways)
        if dot(across, across) < APART**2 * dot(ways[0], ways[0]) * dot(ways[1], ways[1]):
            raise DesignError("the two directions of the pattern are parallel, or almost")
    return dict(along=along)


def circular(step, sizes):
    fields(step, "it", ("id", "type", "of", "axis", "angle", "count"), ("needs", "covers"))
    fields(step["axis"], "the axis", ("point", "direction"))
    angle, count = sizes.one(step["angle"]), sizes.count(step["count"])
    if abs(angle) < SMALL:
        raise DesignError(f"the angle is {shown(angle)}, and has to be {shown(SMALL)} degrees or more, either way")
    if abs(angle) * (count - 1) > 360 - SMALL:
        raise DesignError(f"{count} copies, {shown(abs(angle))} degrees apart, go around more than once")
    axis = dict(
        origin=plain(sizes.point(step["axis"]["point"], 3, "the point of the axis")),
        direction=plain(sizes.direction(step["axis"]["direction"], 3, "the direction of the axis")),
    )
    return dict(axis=axis, angle=plain(angle * PI / 180), count=count)


def mirror(step, sizes):
    fields(step, "it", ("id", "type", "of", "plane"), ("needs", "covers"))
    return dict(plane=flat(step["plane"], sizes))


def flat(given, sizes):
    """A plane, as a history has it."""
    fields(given, "the plane", ("point", "normal"))
    return dict(
        origin=plain(sizes.point(given["point"], 3, "the point of the plane")),
        normal=plain(sizes.direction(given["normal"], 3, "the normal of the plane")),
    )


KINDS = dict(
    extrude=extrude, revolve=revolve, fillet=blend("radius"), chamfer=blend("distance"),
    shell=shell, linear_pattern=linear, circular_pattern=circular, mirror=mirror,
    extrude_to_face=to_face, sweep=sweep, loft=loft, unequal_chamfer=uneven, draft=draft,
)
# Those with an operation, and those of the first two versions of the history.
SOLID, OLD = ("extrude", "revolve", "extrude_to_face", "sweep", "loft"), ("extrude", "revolve", "fillet", "chamfer")
REPEATS = ("linear_pattern", "circular_pattern", "mirror")


def needed(step):
    """The steps without which this one makes no sense."""
    needs, of = step.get("needs", []), step.get("of")
    return [*needs, *of] if type(needs) is list and step["type"] in REPEATS and type(of) is list else needs


def copied(step, stands):
    """What a pattern or a mirror copies, as a history says it, and the features in one copy. `stands` has
    the types of the features that each earlier step stands for in a copy. None is for what cannot be named."""
    of = step["of"]
    if of == "body":
        return dict(type="body"), None
    if type(of) is not list or not of:
        raise DesignError('of has to be "body", or a list of steps')
    if len(set(of)) < len(of):
        raise DesignError("of names a step twice")
    for name in of:
        if stands[name] is None:
            raise DesignError(
                f"of names {name}, and only these can be copied by their name: new, join and cut, blends and faces with only through, and patterns of such steps"
            )
    return dict(type="features", names=of), [sum(stands[name][k] for name in of) for k in (0, 1)]


def places(feature):
    """How many copies a pattern or a mirror makes, without the original."""
    counts = [one["count"] for one in feature.get("along", [feature])] if feature["type"] != "mirror" else [2]
    return math.prod(counts) - 1


def alone(feature):
    """Whether it means the same in every copy."""
    named = [*feature.get("edges", []), *feature.get("faces", []), *([feature["face"]] if "face" in feature else [])]
    return feature["type"] not in ("shell", "draft") and feature.get("operation") != "intersect" and all(x["type"] == "through" for x in named)


def order(steps):
    """Check the names of the steps, and that each comes after what it needs."""
    before = []
    for k, step in enumerate(items(steps, "the steps", 1, STEPS)):
        if type(step) is not dict or type(step.get("type")) is not str or step["type"] not in KINDS:
            raise DesignError(f"step {k + 1} has no type, or one that is not in the format: {', '.join(KINDS)}")
        name = matching(step.get("id"), ID, f"an ID for step {k + 1}")
        if name in before:
            raise DesignError(f"two steps are called {name}")
        items(step.get("needs", []), f"what {name} needs")
        for need in needed(step):
            if type(need) is not str or need not in before:
                raise DesignError(f"{name} needs {need!r}, and no earlier step is called that")
        if step["type"] in SOLID:
            if step.get("operation") not in OPERATIONS:
                raise DesignError(f"{name} has no operation: {', '.join(OPERATIONS)}")
            if (step["operation"] == "new") != (k == 0):
                raise DesignError(f"{name} has to be {'new, like every first step' if k == 0 else 'something else than new'}")
        if k == 0 and (step["type"] not in SOLID or step["type"] == "extrude_to_face"):
            raise DesignError(f"{name} comes first, and there is nothing yet to change")
        covered(step.get("covers", []), name)
        before.append(name)


def sizes_of(design):
    """The dimensions, inside their ranges and within the limits."""
    values = Values()
    if type(design["dimensions"]) is not dict:
        raise DesignError("the dimensions are not an object")
    for name, given in design["dimensions"].items():
        matching(name, NAME, "a name for a dimension")
        if name in FUNCTIONS:
            raise DesignError(f"a dimension cannot be called {name}, like a function")
        fields(given, name, ("value", "min", "max"))
        low, value, high = (number(given[k]) for k in ("min", "value", "max"))
        if not low <= value <= high:
            raise DesignError(f"{name} is {shown(value)}, outside its range of {shown(low)} to {shown(high)}")
        values[name] = value
    for limit in items(design["limits"], "the limits"):
        if type(limit) is not str or not holds(limit, values):
            raise DesignError(f"the limit {limit!r} does not hold")
    return values


def compiled(design):
    """The history of a design, and the dimensions that each step and the limits use."""
    fields(design, "the design", ("format", "id", "family", "purpose", "covers", "dimensions", "limits", "steps", "edits"))
    if design["format"] != FORMAT:
        raise DesignError(f"the format is not {FORMAT}")
    if type(design["id"]) is not str or not all(ID.fullmatch(x) for x in design["id"].split("--")):
        raise DesignError(f"{design['id']!r} is not an ID")
    matching(design["family"], ID, "a family")
    if type(design["purpose"]) is not str or not design["purpose"].strip():
        raise DesignError("the design has no purpose")
    covered(design["covers"], "the design")
    values = sizes_of(design)
    order(design["steps"])
    # Under no step: what the limits use.
    features, used, sizes = [], {None: {*values.used}}, Sizes(values)
    # How many features each step stands for in a copy, and how many of them are extrusions and revolutions. Then how
    # many of those the body was made of, and how many copies there are.
    stands, solid, copies = {}, 0, 0
    for step in design["steps"]:
        values.used.clear()
        name, kind = step["id"], step["type"]
        try:
            feature = dict(type=kind, name=name) | KINDS[kind](step, sizes)
            if kind in REPEATS:
                feature["of"], each = copied(step, stands)
                more = places(feature)
                stands[name] = each and [more * n for n in each]
                copies += more * (each[0] if each else solid)
                solid += more * (each[1] if each else solid)
                if copies > COPIES:
                    raise DesignError(f"the design makes more than {COPIES} copies")
        except DesignError as error:
            raise DesignError(f"step {name}: {error}") from error
        if kind in SOLID:
            feature["operation"] = step["operation"]
            solid += 1
        if kind not in REPEATS:
            stands[name] = [1, int(kind in SOLID)] if alone(feature) else None
        features.append(feature)
        used[name] = {*values.used}
    version = max((1 if f["type"] == "extrude" else 2 if f["type"] in OLD else 3) for f in features)
    return dict(format=f"lupabench.history/{version}", id=design["id"], features=features), used


def history(design):
    return compiled(design)[0]


# Edits.


def called(design, name):
    found = [e for e in items(design["edits"], "the edits") if type(e) is dict and e.get("id") == name]
    if len(found) != 1:
        raise DesignError(f"{len(found) or 'no'} edits are called {name}")
    return found[0]


def edited(design, name):
    """The design after one of its edits, or after several in turn: `wider--taller`. It is a design again, so the next edit starts from it."""
    if type(name) is str and "--" in name:
        first, _, rest = name.partition("--")
        return edited(edited(design, first), rest)
    edit = called(design, name)
    try:
        return after(design, edit)
    except DesignError as error:
        raise DesignError(f"edit {name}: {error}") from error


# What a direct edit has beside its faces.
DIRECT = dict(move_faces="to", delete_faces=None, resize_hole="diameter", resize_fillet="radius", resize_chamfer="distance")


def direct(design, name):
    """The history of a design with one of its edits done to the finished part, by its faces. Of several in turn, the last one."""
    if type(name) is str and "--" in name:
        earlier, _, name = name.rpartition("--")
        design = edited(design, earlier)
    edit, out = called(design, name), history(design)
    now = edited(design, name)
    # Places are those before the edit, and sizes those after it.
    old, new = Sizes(sizes_of(design)), Sizes(sizes_of(now))
    try:
        given = items(edit.get("direct"), "direct", 1, EDITS)
        features = [dict(name=f"{name}/{k}") | faced(one, old, new) for k, one in enumerate(given, 1)]
    except DesignError as error:
        raise DesignError(f"edit {name}, done directly: {error}") from error
    return dict(format="lupabench.history/3", id=now["id"], features=out["features"] + features)


def faced(given, old, new):
    kind = given.get("type") if type(given) is dict else None
    if type(kind) is not str or kind not in DIRECT:
        raise DesignError(f"it can only be one of {', '.join(DIRECT)}")
    size = DIRECT[kind]
    fields(given, kind, ("type", "faces", size) if size else ("type", "faces"))
    out = dict(type=kind, faces=[selected(face, old, "faces", FACES) for face in items(given["faces"], "the faces", 1)])
    if size == "to":
        start, end = (sizes.point(given["to"], 3, "to") for sizes in (old, new))
        way = [b - a for a, b in zip(start, end)]
        if sum(x * x for x in way) < SMALL**2:
            raise DesignError(f"{kind} moves them nowhere, or less than {shown(SMALL)} mm: to is all but the same before and after the edit")
        out["by"] = plain(way)
    elif size:
        found = new.size(given[size], f"the {size}")
        out["radius" if size == "diameter" else size] = plain(found / 2 if size == "diameter" else found)
    return out


def after(design, edit):
    fields(edit, "it", ("id",), ("covers", "change", "remove", "add", "direct"))
    matching(edit["id"], ID, "an ID for an edit")
    covered(edit.get("covers", []), "an edit")
    if not any(edit.get(k) for k in ("change", "remove", "add")):
        raise DesignError("it has nothing to change, remove or add")
    out = copy.deepcopy(design)
    values = sizes_of(design)
    if type(edit.get("change", {})) is not dict:
        raise DesignError("change is not an object")
    for name, given in edit.get("change", {}).items():
        if name not in values:
            raise DesignError(f"it changes {name!r}, which is not a dimension")
        # All from the sizes before the edit, whatever their order.
        value = Sizes(values).one(given)
        near = plain(value) if abs(value) < 10**300 else math.inf
        if not math.isfinite(near) or not usual(Fraction(repr(near))):
            raise DesignError(f"{name} would be {shown(value)}, which is not a number between 1e-12 and 1e9")
        out["dimensions"][name]["value"] = near
    steps, gone = out["steps"], items(edit.get("remove", []), "remove")
    for name in gone:
        if name not in [s["id"] for s in steps]:
            raise DesignError(f"it removes {name!r}, and there is no such step")
        steps[:] = [s for s in steps if s["id"] != name]
    for step in copy.deepcopy(items(edit.get("add", []), "add")):
        # The next one can stand after this one, so it needs its ID right away. The rest of a step is looked at with the whole design.
        if type(step) is not dict or "id" not in step:
            raise DesignError("it adds something without an id. In add, a step has its own fields and after beside them")
        place = step.pop("after", None)
        at = [k for k, s in enumerate(steps) if s["id"] == place]
        if not at:
            raise DesignError(f"it adds a step after {place!r}, and there is no such step")
        steps.insert(at[0] + 1, step)
    here = [s.get("id") for s in steps]
    for step in steps:
        needs = needed(step) if type(step.get("type")) is str else []
        if lost := [n for n in needs if n in gone and n not in here] if type(needs) is list else []:
            raise DesignError(f"it removes {lost[0]}, which {step['id']} needs. Say what happens to {step['id']} too")
    out["id"] += f"--{edit['id']}"
    return out


def check(design):
    """Everything that can be wrong with a design, without knowing the shape of the part. Returns its
    history, and that after each edit alone."""
    before, used = compiled(design)
    if "--" in design["id"]:
        raise DesignError(f"{design['id']!r} is an ID for the result of an edit")
    out, known = [before], set().union(*used.values())
    for edit in items(design["edits"], "the edits", 0, EDITS):
        if type(edit) is not dict:
            raise DesignError("an edit is not an object")
        now = edited(design, edit.get("id"))
        try:
            found, uses = compiled(now)
        except DesignError as error:
            raise DesignError(f"after edit {edit['id']}: {error}") from error
        if found["features"] == before["features"]:
            raise DesignError(f"edit {edit['id']} changes nothing")
        if "direct" in edit:
            direct(design, edit["id"])
        known |= set().union(*uses.values())
        out.append(found)
    if idle := [d for d in design["dimensions"] if d not in known]:
        raise DesignError(f"nothing uses {', '.join(idle)}")
    return out


def main():
    p = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    p.add_argument("design", type=Path, help="a lupabench.design/1 file")
    p.add_argument("--edit", action="append", default=[], metavar="ID", help="apply this edit first. Several are applied in turn")
    p.add_argument("--direct", action="store_true", help="do the last edit to the faces of the finished part")
    p.add_argument("--check", action="store_true", help="only say whether the design and each of its edits are sound")
    options = p.parse_args()
    design = read(options.design.read_text(encoding="utf-8"))
    if options.check:
        found = check(design)
        print(f"{design['id']}: {len(design['steps'])} steps and {len(found) - 1} edits are sound")
        return
    if options.direct and not options.edit:
        raise DesignError("--direct needs an edit")
    for name in options.edit[: len(options.edit) - options.direct]:
        compiled(design)
        design = edited(design, name)
    made = direct(design, options.edit[-1]) if options.direct else history(design)
    sys.stdout.buffer.write(encode(made))


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        raise SystemExit(f"design: {error}") from error
