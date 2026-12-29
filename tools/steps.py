"""Reads a recipe for a solid part, a design or a history, into one plain list of steps.

It follows docs/design-format.md and docs/protocol.md and owes nothing to the compiler between them, so that a mistake
in the compiler shows. All numbers are exact fractions until `floats` rounds them, once, at the very end.
"""

import re
from contextlib import contextmanager
from fractions import Fraction
from functools import partial
from math import atan2, isqrt, tau

# 300 places. An expression has room for 200 digits, so no angle can be so close to a limit that these do not decide.
PI = Fraction(
    "3.14159265358979323846264338327950288419716939937510582097494459230781640628620899862803482534211706"
    "7982148086513282306647093844609550582231725359408128481117450284102701938521105559644622948954930381"
    "9644288109756659334461284756482337867831652712019091456485669234603486104543266482133936072602491412"
    "73")
ZERO = Fraction(1, 10**40)  # Less than this is nothing: only roots, sines and cosines leave such a rest.
TIGHT = Fraction(1, 10**9)  # Two steps of a pattern count as parallel, and its copies as a whole turn, when they are this close to it.
CLOSE = Fraction(1, 10**6)  # How far apart two things may be that have to agree, in mm or as a part of a unit vector.

# The fields of everything whose type decides them.
STEPS = {"extrude": "operation sketch from to", "revolve": "operation sketch axis from to",
         "fillet": "radius edges needs", "chamfer": "distance edges needs", "shell": "thickness open needs",
         "linear_pattern": "of along", "circular_pattern": "of axis angle count", "mirror": "of plane",
         "extrude_to_face": "operation sketch from face needs", "sweep": "operation sketch route", "loft": "operation sections",
         "unequal_chamfer": "distance faces edges needs", "draft": "angle plane faces needs"}
FEATURES = {"extrude": "operation profiles from to", "revolve": "operation profiles axis from to",
            "fillet": "radius edges", "chamfer": "distance edges", "shell": "thickness open",
            "linear_pattern": "of along", "circular_pattern": "of axis angle count", "mirror": "of plane",
            "extrude_to_face": "operation profiles from face", "sweep": "operation profiles path", "loft": "operation sections",
            "unequal_chamfer": "distance faces edges", "draft": "angle plane faces",
            "move_faces": "by faces", "delete_faces": "faces", "resize_hole": "radius faces",
            "resize_fillet": "radius faces", "resize_chamfer": "distance faces"}
DIRECT = {"move_faces": "to faces", "delete_faces": "faces", "resize_hole": "diameter faces",
          "resize_fillet": "radius faces", "resize_chamfer": "distance faces"}
# What only some of a type have.
OPTIONS = {"unequal_chamfer": "other angle"}
# These make a body of their own, which joins, cuts or intersects.
SOLIDS = ("extrude", "revolve", "extrude_to_face", "sweep", "loft")
VERSIONS = {"1": ("extrude",), "2": ("extrude", "revolve", "fillet", "chamfer"), "3": tuple(FEATURES)}
SEGMENTS = {"line": "start end", "arc": "start end center radius ccw", "circle": "center radius ccw"}
SELECTORS = {"all": "", "through": "point", "nearest": "point",
             "parallel": "direction", "extreme": "direction", "face": "direction"}
FACES = {"through": "point", "extreme": "direction"}
OPERATIONS = ("new", "join", "cut", "intersect")
# The least length and the least angle in degrees of a design, its largest coordinate, and how many copies a part may have.
LEAST, FAR, COPIES = Fraction(1, 10**6), 10**5, 10_000
# The least radius of a bend, and what has to be left of a line between two of them. A route has at most so many points, and a loft
# as many sections.
BEND, MANY = Fraction(1, 10), 100
# A distance with roots in it that is this close to its bound counts as just on it.
JUST = Fraction(1, 10**30)


# The parts of a document

def check(holds, message):
    if not holds:
        raise ValueError(message)


@contextmanager
def within(place):
    """Puts the place in front of the message of an error."""
    try:
        yield
    except ValueError as error:
        raise ValueError(f"{place}: {error}") from None


def of(kind, value):
    names = {dict: "an object with fields", list: "a list", str: "a text", bool: "true or false"}
    check(isinstance(value, kind), f"{value!r} should be {names[kind]}")
    return value


def texts(value):
    return [of(str, entry) for entry in of(list, value)]


def filled(value):
    check(of(list, value), "a list is empty that needs at least one entry")
    return value


def one_of(value, known):
    check(isinstance(value, str) and value in known, f"it should be one of {', '.join(known)}, and is {value!r}")
    return value


def fields(value, required, optional=""):
    """The object itself, if it has every required field and none that is unknown."""
    for name in required.split():
        check(name in of(dict, value), f"the field {name!r} is missing")
    for name in value:
        check(name in f"{required} {optional}".split(), f"the field {name!r} is not known")
    return value


def typed(value, known, shared="", optional="", options=None):
    """The same for an object whose type decides its other fields. `options` has those that only some of a type have."""
    check("type" in of(dict, value), "the field 'type' is missing")
    kind = one_of(value["type"], known)
    return fields(value, f"type {shared} {known[kind]}", f"{optional} {(options or {}).get(kind, '')}")


# Numbers

def number(value, sizes=None):
    """A plain number means the decimal that is written there. With sizes it can also be an expression."""
    if isinstance(value, str) and sizes is not None:
        with within(f"the expression {value!r}"):
            return expression(value, sizes)
    check(type(value) in (int, float) and abs(value) < 10**300, f"{value!r} is not a number")
    return Fraction(repr(value))


def root(value):
    """Exact if the root is a fraction, and otherwise cut off after 100 places. The format says so."""
    check(value > -ZERO, "a negative number has no root")
    n, d = max(value, Fraction(0)).as_integer_ratio()
    if isqrt(n * d) ** 2 == n * d:
        return Fraction(isqrt(n * d), d)
    return Fraction(isqrt(n * d * 10**200) // d, 10**100)


def sine(degrees):
    """To 50 places. The sum is better than that, so rounding it makes the sine of 30 degrees exactly a half."""
    one = 10**300
    x = round(degrees % 360 * PI / 180 * one)
    total, term, n = 0, x, 1
    while term:
        total += term
        term = -term * x * x // (one * one * (n + 1) * (n + 2))
        n += 2
    return round(Fraction(total, one), 50)


# A bracket on its own is read as a function that changes nothing.
FUNCTIONS = {"min": lambda *values: min(values), "max": lambda *values: max(values), "(": lambda value: value,
             "sqrt": root, "sin": sine, "cos": lambda degrees: sine(degrees + 90)}


def expression(source, sizes):
    """The value of an expression, where `sizes` has the values of the dimensions."""
    # An exponent has at most three digits, since 1e999999999 would fill the memory.
    tokens = re.findall(r"[0-9]+(?:\.[0-9]+)?(?:[eE][+-]?[0-9]{1,3})?|[A-Za-z_][A-Za-z0-9_]*|\S", source) + ["", ""]

    def total():
        value = product()
        while tokens[0] in ("+", "-"):
            value = value + product() if tokens.pop(0) == "+" else value - product()
        return value

    def product():
        value = factor()
        while tokens[0] in ("*", "/"):
            divides, other = tokens.pop(0) == "/", factor()
            check(not divides or abs(other) >= ZERO, "it divides by zero")
            value = value / other if divides else value * other
        return value

    def bracket():
        values = [total()]
        while tokens[0] == ",":
            tokens.pop(0)
            values.append(total())
        check(tokens.pop(0) == ")", "a bracket is not closed")
        return values

    def factor():
        token = tokens.pop(0)
        check(token, "it ends too early")
        if token in ("+", "-"):
            return factor() if token == "+" else -factor()
        if "0" <= token[0] <= "9":
            return Fraction(token)
        if token in FUNCTIONS and "(" in (token, tokens[0]):
            if token != "(":
                tokens.pop(0)
            values = bracket()
            check(len(values) == 1 or token in ("min", "max"), f"there is more than one number after {token!r}")
            return FUNCTIONS[token](*values)
        check(token in sizes, f"{token!r} is not defined")
        return sizes[token]

    try:
        value = total()
    except RecursionError:
        raise ValueError("it has too many brackets or signs in each other") from None
    check(tokens[0] == "", f"it does not go on with {tokens[0]!r}")
    return value


def floats(value):
    """The same with every exact number rounded to a float."""
    if isinstance(value, Fraction):
        check(abs(value) < 10**300, "a number is too large")
        return float(value)
    if isinstance(value, dict):
        return {name: floats(entry) for name, entry in value.items()}
    return type(value)(floats(entry) for entry in value) if isinstance(value, (list, tuple)) else value


# What both formats share. `read` turns a number of the document into a fraction.

def point(value, size, read):
    check(len(of(list, value)) == size, f"{value!r} should have {size} numbers")
    return tuple(read(entry) for entry in value)


def length(a):
    return root(sum(p * p for p in a))


def made_unit(a):
    """For a design, where a direction may have any length."""
    check(length(a) >= ZERO, "a direction has no length")
    return tuple(p / length(a) for p in a)


def known_unit(a):
    """For a history, where another length is a mistake, which has to show."""
    check(abs(length(a) - 1) <= CLOSE, f"the direction {floats(a)} does not have the length 1")
    return a


def frame(origin, x, y, z=None):
    """What a history says about z is kept as it is there, since a kernel may use it."""
    check(abs(sum(p * q for p, q in zip(x, y))) <= CLOSE, "the x and y of a frame are not at a right angle")
    across = (x[1] * y[2] - x[2] * y[1], x[2] * y[0] - x[0] * y[2], x[0] * y[1] - x[1] * y[0])
    check(z is None or all(abs(p - q) <= CLOSE for p, q in zip(across, z)), "the z of a frame is not x × y")
    return {"origin": origin, "x": x, "y": y, "z": z or across}


# The parts of an outline are ("line", start, end), ("arc", start, end, center, way, radius) and
# ("circle", center, radius, way). The way is 1 for a turn to the left and -1 for one to the right.

def arc(start, end, center, left, radius=None):
    """The radius is what a history says, and for a design the distance of the start."""
    first, last = (length([p - c for p, c in zip(tip, center)]) for tip in (start, end))
    check(abs(first - last) <= CLOSE, "the ends of an arc are not equally far from its center")
    check(radius is None or abs(first - radius) <= CLOSE, "the radius of an arc is not the way from its center")
    return ("arc", start, end, center, Fraction(1 if left else -1), first if radius is None else radius)


def area(parts):
    """What an outline goes around, above zero if that is on its left. The sign is right for any that is no line."""
    total = 0
    for form, *rest in parts:
        if form == "circle":
            return rest[2] * rest[1] ** 2 * Fraction(tau / 2)
        (a, b), (c, d) = rest[0], rest[1]
        total += (a * d - b * c) / 2
        if form == "arc":
            (x, y), way, radius = rest[2:]
            a, b, c, d = a - x, b - y, c - x, d - y
            angle = atan2(way * (a * d - b * c), a * c + b * d) % tau
            # Between an arc and its chord. This is the series of angle - sin(angle), which is exact for a flat arc too.
            term = angle**3 / 6
            for n in range(4, 60, 2):
                total += way * radius**2 * Fraction(term) / 2
                term *= -angle * angle / (n * (n + 1))
    return total


def directed(parts, way):
    """The same outline, but this way round. A design may draw it either way, and a history has a rule for it."""
    if area(parts) * way > 0:
        return parts
    turn = {"line": lambda a, b: ("line", b, a), "circle": lambda center, radius, way: ("circle", center, radius, -way),
            "arc": lambda a, b, center, way, radius: ("arc", b, a, center, -way, radius)}
    return [turn[form](*rest) for form, *rest in reversed(parts)]


def selected(selectors, known, read, unit):
    """What names edges or faces."""
    out = []
    for selector in of(list, selectors):
        field = known[typed(selector, known)["type"]]
        out.append({"type": selector["type"]})
        if field:
            place = point(selector[field], 3, read)
            out[-1][field] = unit(place) if field == "direction" else place
    return out


def blend(step, read, unit):
    """The fields of a fillet or a chamfer."""
    size = "radius" if step["type"] == "fillet" else "distance"
    return {size: read(step[size]), "edges": selected(step["edges"], SELECTORS, read, unit)}


def shell(step, read, unit):
    return {"thickness": read(step["thickness"]), "open": selected(step["open"], FACES, read, unit)}


# Patterns and mirrors. `of` becomes "body", or the places of the steps in the list, in their order.

def copied(names, earlier):
    """`earlier` has the name and the finished form of each step before this one."""
    known = [name for name, _ in earlier]
    places = []
    for name in filled(texts(names)):
        check(known.count(name) == 1, f"it copies {name!r}, and there is no such step before it" if name not in known
              else f"it copies {name!r}, and more than one step has this name")
        step = earlier[known.index(name)][1]
        check(step["type"] != "shell", f"it copies {name!r}, and a shell cannot be copied on its own")
        check(step["type"] != "draft", f"it copies {name!r}, and a draft cannot be copied on its own")
        check(step["type"] not in DIRECT, f"it copies {name!r}, and an edit by faces cannot be copied")
        check(step.get("operation") != "intersect", f"it copies {name!r}, which intersects")
        check(step.get("of") != "body", f"it copies {name!r}, which copies the whole body")
        named = [("edge", one) for one in step.get("edges", [])] + [("face", one) for one in step.get("faces", [])]
        named += [("face", step["face"])] if "face" in step else []
        for what, one in named:
            check(one["type"] == "through", f"it copies {name!r}, which does not name each {what} with a point")
        places.append(known.index(name))
    check(len(set(places)) == len(places), "it names a step twice")
    return tuple(sorted(places))


def whole_number(value, read):
    count = read(value)
    check(abs(count - round(count)) < ZERO and round(count) >= 2, "a count is a whole number of 2 or more")
    return round(count)


def across(a, b):
    return a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]


def square(a):
    return sum(p * p for p in a)


def along(value, read):
    """The directions of a linear pattern."""
    check(1 <= len(of(list, value)) <= 2, "a pattern has one or two directions")
    ways = [{"step": point(fields(way, "step count")["step"], 3, read), "count": whole_number(way["count"], read)}
            for way in value]
    check(all(square(way["step"]) > 0 for way in ways), "a step has no length")
    if len(ways) == 2:
        a, b = (way["step"] for way in ways)
        check(square(across(a, b)) > TIGHT**2 * square(a) * square(b), "the two steps are parallel")
    return ways


def copies(step):
    """How many a pattern or a mirror makes of what it copies."""
    if step["type"] == "linear_pattern":
        ways = [way["count"] for way in step["along"]]
        return ways[0] * ways[-1] - 1 if len(ways) == 2 else ways[0] - 1
    return step["count"] - 1 if step["type"] == "circular_pattern" else 1


def count_copies(steps):
    """The protocol allows a history so many of them. One of the body counts for each solid that it is made of."""
    made, solids, total = [], 0, 0
    for step in steps:
        if "of" not in step:
            made.append((1, int(step["type"] in SOLIDS)))
        elif step["of"] == "body":
            made.append((copies(step) * solids, copies(step) * solids))
        else:
            made.append(tuple(copies(step) * sum(made[k][i] for k in step["of"]) for i in (0, 1)))
        solids += made[-1][1]
        total += made[-1][0] if "of" in step else 0
        check(total <= COPIES, f"it makes more than {COPIES} copies")


# Sweeps. A path is a list of ("line", start, end) and ("arc", start, end, center, normal), in space.

def minus(a, b):
    return tuple(p - q for p, q in zip(a, b))


def dot(a, b):
    return sum(p * q for p, q in zip(a, b))


def go(a, far, way):
    return tuple(p + far * q for p, q in zip(a, way))


def swung(a, normal, cosine, turn):
    """A direction after a turn about a unit vector. It keeps 80 places, so that a long path does not make endless fractions."""
    side = across(normal, a)
    along_it = dot(a, normal) * (1 - cosine)
    return tuple(round(p * cosine + q * turn + n * along_it, 80) for p, q, n in zip(a, side, normal))


def most(sketch, slope):
    """The largest value that a * u + b * v + c has on a sketch, where the slope is a, b and c."""
    a, b, c = slope
    steep = length((a, b))
    best = []
    for form, *rest in sketch["outer"]:
        if form == "circle":
            (u, v), radius = rest[:2]
            best.append(a * u + b * v + radius * steep)
            continue
        best += [a * u + b * v for u, v in rest[:2]]
        if form == "arc" and steep:
            start, end, center, way, _ = rest
            first, last = minus(start, center), minus(end, center)
            # Does the arc go through the place of its circle that is the farthest?
            top = (a / steep, b / steep)
            if (atan2(*turned(first, top, way)) % tau) < (atan2(*turned(first, last, way)) % tau or tau):
                best.append(a * center[0] + b * center[1] + length(first) * steep)
    return max(best) + c


def turned(a, b, way):
    """The sine and the cosine from one direction in the plane to another, going round this way. Neither has the size 1."""
    return way * (a[0] * b[1] - a[1] * b[0]), a[0] * b[0] + a[1] * b[1]


def check_path(path, sketches, least):
    """Does the path hang together, and is there room for the sketch on it? `least` is what has to be left of a line in its
    corners, and how far the sketch stays from the axis of an arc."""
    ways = []
    for form, start, end, *rest in path:
        if form == "line":
            check(square(minus(end, start)) > 0, "a line of the path has no length")
            ways.append((made_unit(minus(end, start)),) * 2)
            continue
        center, normal = rest
        first, last = minus(start, center), minus(end, center)
        check(abs(length(first) - length(last)) <= CLOSE, "the ends of an arc are not equally far from its center")
        check(square(first) > 0 and square(minus(end, start)) > 0, "an arc of the path has no radius or no length")
        check(max(abs(dot(first, normal)), abs(dot(last, normal))) <= CLOSE, "the center of an arc is not in its plane")
        ways.append((made_unit(across(normal, first)), made_unit(across(normal, last))))
    for one, two in zip(path, path[1:]):
        check(one[2] == two[1], f"a part of the path ends at {floats(one[2])}, and the next starts elsewhere")
    closed = path[-1][2] == path[0][1]
    if closed:
        flat = next((n for n in (across(ways[0][0], other) for pair in ways for other in pair) if square(n) > TIGHT**2), None)
        flat = made_unit(flat or next((part[4] for part in path if part[0] == "arc"), (0, 0, 1)))
        check(all(abs(dot(minus(part[1], path[0][1]), flat)) <= CLOSE for part in path)
              and all(square(across(part[4], flat)) <= CLOSE**2 for part in path if part[0] == "arc"),
              "a closed path does not lie in one plane")
    for sketch in sketches:
        check(abs(dot(minus(path[0][1], sketch["origin"]), sketch["z"])) <= CLOSE, "the path does not start in the plane of the sketch")
        check(square(minus(ways[0][0], sketch["z"])) <= CLOSE**2, "the path does not leave the sketch along its z")

    # The corners: for each joint the way inwards, and how much of a line a point of the sketch loses for each mm that it lies inwards.
    corners = []
    for i in range(len(path)):
        if i == len(path) - 1 and not closed:
            corners.append(None)
            continue
        k = (i + 1) % len(path)
        a, b = ways[i][1], ways[k][0]
        turn, cosine = length(across(a, b)), dot(a, b)
        if turn <= TIGHT and cosine > 0:
            corners.append(None)
            continue
        check(path[i][0] == path[k][0] == "line", "the path does not go on smoothly at the end of an arc")
        check(cosine >= sine(170 + 90) - JUST, "a corner of the path turns back by more than 170 degrees")
        corners.append((unitless(go(b, -cosine, a), turn), turn / (1 + cosine), unitless(across(a, b), turn), cosine, turn))

    for sketch in sketches:
        x, y, home = sketch["x"], sketch["y"], sketch["origin"]
        for i, (form, start, end, *rest) in enumerate(path):
            if form == "arc":
                center, normal = rest
                radius = length(minus(center, start))
                inward = unitless(minus(center, start), radius)
                reach = most(sketch, (dot(x, inward), dot(y, inward), dot(minus(home, start), inward)))
                check(radius - reach >= least - JUST, "the sketch reaches the axis of an arc")
                first, last = unitless(minus(start, center), radius), unitless(minus(end, center), radius)
                cosine, turn = dot(first, last), dot(across(first, last), normal)
                home = go(center, 1, swung(minus(home, center), normal, cosine, turn))
                x, y = (swung(way, normal, cosine, turn) for way in (x, y))
            else:
                slope = [Fraction(0)] * 3
                for corner in {i - 1 if i or closed else None, i} - {None}:
                    if corners[corner]:
                        inward, share = corners[corner][:2]
                        # Before and after a corner the sketch lies inwards equally far. This is before the one and after the other.
                        spot = home if corner != i else go(home, 1, minus(end, start))
                        joint = start if corner != i else end
                        way = inward
                        if corner != i:
                            _, _, axis, cosine, turn = corners[corner]
                            way = swung(inward, axis, cosine, turn)
                        more = dot(x, way), dot(y, way), dot(minus(spot, joint), way)
                        slope = [p + share * q for p, q in zip(slope, more)]
                left = length(minus(end, start)) - most(sketch, slope)
                check(left >= least - JUST if least else left > 0, "a line of the path is too short for its corners")
                home = go(home, 1, minus(end, start))
            if corners[i]:
                _, _, axis, cosine, turn = corners[i]
                home = go(end, 1, swung(minus(home, end), axis, cosine, turn))
                x, y = (swung(way, axis, cosine, turn) for way in (x, y))
    return path


def unitless(a, size):
    return tuple(p / size for p in a)


# Lofts. A section is a sketch with one outline and its holes, or {"point": P}. Here it counts with which part an outline starts.

def check_loft(sections, least):
    """Do neighbours match, and does each lie in front of the one before it, at least this far?"""
    check(len(sections) >= 2, "a loft needs two sections or more")
    check(all("point" not in one for one in sections[1:-1]), "only the first or the last section can be a point")
    check(any("point" not in one for one in sections), "a loft needs a section that is no point")
    for k, (one, two) in enumerate(zip(sections, sections[1:]), 1):
        with within(f"section {k} and the next"):
            # The least that the second is in front of the plane of the first, and the first behind that of the second.
            gaps = []
            for flat, other, way in (one, two, 1), (two, one, -1):
                if "point" in flat:
                    check(not other["holes"], "a section that goes to a point has holes")
                    continue
                z = tuple(-way * c for c in flat["z"])
                if "point" in other:
                    gaps.append(-dot(minus(other["point"], flat["origin"]), z))
                else:
                    gaps.append(-most(other, (dot(other["x"], z), dot(other["y"], z), dot(minus(other["origin"], flat["origin"]), z))))
            check(min(gaps) >= least - JUST if least else min(gaps) > 0, "the second does not lie wholly in front of the first")
            if "point" in one or "point" in two:
                continue
            check(len(one["holes"]) == len(two["holes"]), "they have different numbers of holes")
            for a, b in zip([one["outer"], *one["holes"]], [two["outer"], *two["holes"]]):
                check(len(a) == len(b), "their outlines have different numbers of parts")
                for p, q in zip(a, b):
                    check(p[0] == q[0], f"a part that is a {p[0]} matches one that is a {q[0]}")
                    if p[0] == "arc":
                        check(p[4] == q[4], "an arc matches one that turns the other way")
                        angles = [atan2(*turned(minus(s[1], s[3]), minus(s[2], s[3]), s[4])) % tau for s in (p, q)]
                        check(abs(angles[0] - angles[1]) < TIGHT, "an arc matches one of another angle")
    return sections


# Designs

def design(doc, edits=()):
    """The steps of a design after these edits. Of an edit that is not applied, only the outer fields are checked."""
    return stages(doc, edits)[-1][1]


def direct(doc, edits):
    """The steps of a design where the last of these edits is done directly, by the faces of what the others leave."""
    check(edits, "there is no edit to do directly")
    (old, steps), (new, _) = stages(doc, edits)[-2:]
    name = edits[-1]
    edit = next(edit for edit in doc["edits"] if edit["id"] == name)
    before, after = (partial(number, sizes=dimension_values(stage)) for stage in (old, new))
    with within(f"edit {name!r}"):
        check("direct" in edit, "it has no direct form")
        check(1 <= len(of(list, edit["direct"])) <= 20, "'direct' has 1 to 20 edits")
        made = []
        for k, change in enumerate(edit["direct"], 1):
            with within(f"direct edit {k}"):
                made.append(floats({"id": f"{name}/{k}"} | direct_step(change, before, after)))
    return steps + made


def direct_step(change, before, after):
    """Places are read with the sizes before the edit, and new sizes with those after it."""
    result = {"type": typed(change, DIRECT)["type"], "faces": selected(filled(change["faces"]), FACES, before, made_unit)}
    for face in change["faces"]:
        nearby(face.get("point", [0, 0, 0]), before)
    if "to" in change:
        start, end = (nearby(change["to"], read) for read in (before, after))
        result["by"] = tuple(q - p for p, q in zip(start, end))
        check(square(result["by"]) >= LEAST**2, f"'to' moves less than {float(LEAST):.6f} mm")
    for name in {"diameter", "radius", "distance"} & set(change):
        size = after(change[name])
        check(LEAST <= size <= FAR, f"a {name} is from {float(LEAST):.6f} to {FAR} mm")
        result |= {"radius": size / 2} if name == "diameter" else {name: size}
    return result


def stages(doc, edits):
    """The design and its steps, before all of these edits and after each."""
    fields(doc, "format id family purpose covers dimensions limits steps edits")
    one_of(doc["format"], ["lupabench.design/1"])
    texts([doc["id"], doc["family"], doc["purpose"], *texts(doc["covers"])])
    known = {}
    for edit in of(list, doc["edits"]):
        name = of(str, fields(edit, "id", "covers change remove add direct")["id"])
        check(name not in known, f"there are two edits {name!r}")
        check({"change", "remove", "add"} & set(edit), f"the edit {name!r} does not change, remove or add anything")
        texts(edit.get("covers", []))
        known[name] = edit
    out = [(doc, design_steps(doc))]
    for name in edits:
        check(name in known, f"there is no edit {name!r}")
        with within(f"edit {name!r}"):
            doc = edited(doc, known[name])
            out.append((doc, design_steps(doc)))  # Also between two edits, since each has to leave a sound design.
    return out


def edited(doc, edit):
    """The design that an edit leaves. A new value is rounded, as if somebody had written it into the design."""
    sizes, dimensions, steps = dimension_values(doc), dict(doc["dimensions"]), list(doc["steps"])

    def place(name):
        names = [step["id"] for step in steps]
        check(name in names, f"there is no step {name!r}")
        return names.index(name)

    for name, value in of(dict, edit.get("change", {})).items():
        check(name in sizes, f"there is no dimension {name!r}")
        dimensions[name] = {**dimensions[name], "value": floats(number(value, sizes))}
    for name in of(list, edit.get("remove", [])):
        steps.pop(place(name))
    for step in of(list, edit.get("add", [])):
        check({"id", "after"} <= set(of(dict, step)), "a step to add needs the fields 'id' and 'after'")
        steps.insert(place(step["after"]) + 1, {name: value for name, value in step.items() if name != "after"})
    return {**doc, "dimensions": dimensions, "steps": steps}


def dimension_values(doc):
    sizes = {}
    for name, dimension in of(dict, doc["dimensions"]).items():
        with within(f"dimension {name!r}"):
            values = {field: number(value) for field, value in fields(dimension, "value min max").items()}
            sizes[name] = values["value"]
    return sizes


def design_steps(doc):
    sizes = dimension_values(doc)
    for limit in texts(doc["limits"]):
        sides = re.split("<=|>=|<|>", limit)
        check(len(sides) == 2, f"the limit {limit!r} should compare two expressions")
        for side in sides:
            number(side, sizes)
    steps = []
    for step in filled(doc["steps"]):
        with within(f"step {of(dict, step).get('id')!r}"):
            steps.append(floats(design_step(step, partial(number, sizes=sizes), [(step["id"], step) for step in steps])))
            count_copies(steps)
    return steps


def design_step(step, read, earlier):
    typed(step, STEPS, "id", "covers needs", OPTIONS | {"sweep": "closed"})
    names = [name for name, _ in earlier]
    check(of(str, step["id"]) not in names, "there are two steps with this name")
    texts(step.get("covers", []))
    for name in texts(step.get("needs", [])):
        check(name in names, f"it needs {name!r}, and there is no such step before it")
    check((step.get("operation") == "new") == (not earlier), "the first step has to be 'new', and no other")
    result = {"id": step["id"], "type": step["type"]}
    if step["type"] in LATER:
        return result | LATER[step["type"]](step, read)
    if "edges" in step:
        check(step["needs"], "it has to say in 'needs' whose edges it changes")
        return result | blend(step, read, made_unit)
    if step["type"] == "shell":
        check(step["needs"], "it has to say in 'needs' what it hollows")
        result |= shell(step, read, made_unit)
        check(LEAST <= result["thickness"] <= FAR, f"a thickness is from {float(LEAST):.6f} to {FAR} mm")
        return result
    if "of" in step:
        return result | design_copies(step, read, earlier)
    turn = 1
    if step["type"] == "revolve":
        turn = PI / 180
        axis = fields(step["axis"], "point direction")
        (u, v), (du, dv) = point(axis["point"], 2, read), made_unit(point(axis["direction"], 2, read))
        origin, x, y = plane_of(step["sketch"], read)
        result["axis"] = {"origin": tuple(o + u * p + v * q for o, p, q in zip(origin, x, y)),
                          "direction": tuple(du * p + dv * q for p, q in zip(x, y))}
    start, end = read(step["from"]), read(step["to"])
    if step["type"] == "revolve":
        check(not ZERO < 360 - (end - start) < CLOSE - ZERO, "it is almost a whole turn, which is hard to tell from a whole one")
    return result | {"operation": one_of(step["operation"], OPERATIONS), "sketches": sketched(step["sketch"], read),
                     "from": start * turn, "to": end * turn}


def plane_of(sketch, read):
    """The origin of a sketch and its two directions."""
    axes = fields(fields(sketch, "frame regions")["frame"], "origin x y")
    origin, x, y = (point(axes[name], 3, read) for name in ("origin", "x", "y"))
    return origin, made_unit(x), made_unit(y)


def sketched(sketch, read):
    """Each region of a sketch with its place in space."""
    origin, x, y = plane_of(sketch, read)
    out = []
    for region in filled(sketch["regions"]):
        outer, holes = fields(region, "outer", "holes")["outer"], of(list, region.get("holes", []))
        out.append(frame(origin, x, y) | {"outer": directed(outline(outer, read), 1),
                                          "holes": [directed(outline(hole, read), -1) for hole in holes]})
    return out


def design_extrude_to_face(step, read):
    check(step["needs"], "it has to say in 'needs' whose face it goes to")
    start = read(step["from"])
    check(abs(start) <= FAR, f"'from' is further than {FAR} mm")
    return {"operation": one_of(step["operation"], OPERATIONS), "sketches": sketched(step["sketch"], read), "from": start,
            "face": selected([step["face"]], FACES, read, made_unit)[0]}


def design_sweep(step, read):
    sketches = sketched(step["sketch"], read)
    path = routed(step["route"], of(bool, step.get("closed", False)), read)
    # A design has exact numbers, so here the sketch is where it should be, and not only close to it.
    (start, end), sketch = (at_of(stop, read) for stop in step["route"][:2]), sketches[0]
    check(abs(dot(minus(start, sketch["origin"]), sketch["z"])) < JUST, "the plane of the sketch does not go through the first point")
    check(length(minus(made_unit(minus(end, start)), sketch["z"])) < JUST, "the sketch does not look along the first line of the route")
    return {"operation": one_of(step["operation"], OPERATIONS), "sketches": sketches, "path": check_path(path, sketches, LEAST)}


def at_of(stop, read):
    return nearby(fields(stop, "at", "bend")["at"], read)


def routed(route, closed, read):
    """The path along a route: what is left of the lines, and an arc for each bend."""
    check(2 <= len(of(list, route)) <= MANY, f"a route has 2 to {MANY} points")
    spots, bends = [at_of(stop, read) for stop in route], [read(stop["bend"]) if "bend" in stop else None for stop in route]
    check(bends[0] is None and (closed or bends[-1] is None), "the first and the last point of a route have no 'bend'")
    check(all(bend is None or BEND <= bend <= FAR for bend in bends), f"a 'bend' is from {float(BEND)} to {FAR} mm")
    n = len(spots)
    lines = [(spots[k], spots[(k + 1) % n]) for k in range(n if closed else n - 1)]
    check(all(square(minus(b, a)) >= LEAST**2 for a, b in lines), "two points of a route are too close together")
    ways, left = [made_unit(minus(b, a)) for a, b in lines], [length(minus(b, a)) for a, b in lines]
    arcs, cuts = {}, [[None, None] for _ in lines]
    for k in range(n) if closed else range(1, n - 1):
        a, b, bend = ways[k - 1], ways[k], bends[k]
        turn, cosine = length(across(a, b)), dot(a, b)
        with within(f"point {k + 1} of the route"):
            check(turn < ZERO or turn >= sine(LEAST), "it turns by almost nothing")
            most_turn = 170 if bend is None else 179
            check(cosine >= sine(most_turn + 90) - JUST, f"it turns by more than {most_turn} degrees")
        if turn < ZERO:
            # The route goes straight on, and there is nothing to round.
            continue
        cut = bend * turn / (1 + cosine) if bend else None
        cuts[k - 1][1] = cuts[k][0] = cut or 0
        if bend:
            left[k - 1] -= cut
            left[k] -= cut
            start = go(spots[k], -cut, a)
            center = go(start, bend, unitless(go(b, -cosine, a), turn))
            arcs[k] = [tuple(round(c, 50) for c in q)
                       for q in (start, go(spots[k], cut, b), center, unitless(across(a, b), turn))]
    path, here = [], spots[0]
    for k, rest in enumerate(left):
        following = (k + 1) % n
        end = arcs[following][0] if following in arcs else spots[following]
        # Between two bends nothing may be left, or enough to keep its direction. A sharp corner needs some of the line.
        sharp = 0 in cuts[k]
        bound = BEND if all(cuts[k]) else LEAST
        check(rest >= bound - JUST or abs(rest) < ZERO and not sharp, f"too little is left of line {k + 1} of the route")
        if abs(rest) >= ZERO:
            path.append(("line", here, end))
        here = end
        if following in arcs:
            path.append(("arc", *arcs[following]))
            here = arcs[following][1]
    return path


def design_loft(step, read):
    check(2 <= len(of(list, step["sections"])) <= MANY, f"a loft has 2 to {MANY} sections")
    sections = []
    for section in step["sections"]:
        if "point" in of(dict, section):
            sections.append({"point": nearby(fields(section, "point")["point"], read)})
            continue
        regions = sketched(section, read)
        check(len(regions) == 1, "a section of a loft has one region")
        sections += regions
    return {"operation": one_of(step["operation"], OPERATIONS), "sections": check_loft(sections, LEAST)}


def design_unequal_chamfer(step, read):
    check(step["needs"], "it has to say in 'needs' whose edges it changes")
    return unequal(step, read, made_unit, PI / 180, LEAST)


def unequal(step, read, unit, turn, least):
    """For both formats. `turn` makes radians of its angle, and `least` is the bound that a design has."""
    check(("other" in step) != ("angle" in step), "an unequal chamfer has either 'other' or 'angle'")
    sizes = {name: read(step[name]) for name in ("distance", "other") if name in step}
    check(not least or all(least <= size <= FAR for size in sizes.values()), f"a distance is from {float(LEAST):.6f} to {FAR} mm")
    if "angle" in step:
        angle = sizes["angle"] = read(step["angle"]) * turn
        check(0 < angle < floats(PI) and least * turn <= angle <= PI - least * turn, "the angle is not between nothing and half a turn")
    return sizes | {"faces": selected(filled(step["faces"]), FACES, read, unit), "edges": selected(step["edges"], SELECTORS, read, unit)}


def design_draft(step, read):
    check(step["needs"], "it has to say in 'needs' whose walls it tilts")
    angle, plane = read(step["angle"]), fields(step["plane"], "point normal")
    check(LEAST <= abs(angle) <= 90 - LEAST, "the angle of a draft is above zero and below 90 degrees, either way")
    return {"angle": angle * PI / 180, "faces": selected(filled(step["faces"]), FACES, read, made_unit),
            "plane": {"origin": nearby(plane["point"], read), "normal": made_unit(point(plane["normal"], 3, read))}}


LATER = {"extrude_to_face": design_extrude_to_face, "sweep": design_sweep, "loft": design_loft,
         "unequal_chamfer": design_unequal_chamfer, "draft": design_draft}


def nearby(value, read):
    place = point(value, 3, read)
    check(all(abs(p) <= FAR for p in place), f"a point is further than {FAR} mm")
    return place


def design_copies(step, read, earlier):
    """A pattern or a mirror. The bounds are those of the format, and none of them is rounded."""
    check(isinstance(step["of"], (str, list)) and (step["of"] == "body" or not isinstance(step["of"], str)),
          "'of' is \"body\" or a list of steps")
    result = {"of": step["of"] if step["of"] == "body" else copied(step["of"], earlier)}

    if step["type"] == "mirror":
        plane = fields(step["plane"], "point normal")
        return result | {"plane": {"origin": nearby(plane["point"], read), "normal": made_unit(point(plane["normal"], 3, read))}}
    if step["type"] == "linear_pattern":
        ways = along(step["along"], read)
        for way in ways:
            check(square(way["step"]) >= LEAST**2, "a step is too short")
            check(all(abs(p) * (way["count"] - 1) <= FAR for p in way["step"]), f"a copy is moved further than {FAR} mm")
        if len(ways) == 2:
            a, b = (way["step"] for way in ways)
            check(square(across(a, b)) >= LEAST**2 * square(a) * square(b), "the two steps are almost parallel")
        return result | {"along": ways}
    axis, angle, count = fields(step["axis"], "point direction"), read(step["angle"]), whole_number(step["count"], read)
    check(abs(angle) >= LEAST, "the angle is too small")
    check(abs(angle) * (count - 1) <= 360 - LEAST, "the last copy is a whole turn from the original, or almost")
    direction = made_unit(point(axis["direction"], 3, read))
    axis = {"origin": nearby(axis["point"], read), "direction": direction}
    return result | {"axis": axis, "angle": angle * PI / 180, "count": count}


def outline(value, read):
    check(len(of(dict, value)) == 1, "an outline should be one of circle, rectangle and path")
    [(form, shape)] = value.items()
    if one_of(form, ["circle", "rectangle", "path"]) == "circle":
        fields(shape, "center diameter")
        return [("circle", point(shape["center"], 2, read), read(shape["diameter"]) / 2, Fraction(1))]
    if form == "rectangle":
        (left, low), (right, high) = (point(fields(shape, "from to")[name], 2, read) for name in ("from", "to"))
        corners = [(left, low), (right, low), (right, high), (left, high)]
        return [("line", start, end) for start, end in zip(corners, corners[1:] + corners[:1])]
    ends = [point(fields(part, "to", "center turn")["to"], 2, read) for part in filled(shape)]
    parts = []
    for part, start, end in zip(shape, ends[-1:] + ends, ends):
        if len(part) == 1:
            parts.append(("line", start, end))
        else:
            left = one_of(fields(part, "to center turn")["turn"], ["left", "right"]) == "left"
            parts.append(arc(start, end, point(part["center"], 2, read), left))
    return parts


# Histories

def history(doc):
    fields(doc, "format id features")
    of(str, doc["id"])
    version = one_of(doc["format"], [f"lupabench.history/{version}" for version in VERSIONS])[-1]
    known = {name: FEATURES[name] for name in VERSIONS[version]}
    steps, names = [], []
    for index, feature in enumerate(filled(doc["features"]), 1):
        with within(f"feature {index}"):
            of(str, typed(feature, known, "name", options=OPTIONS)["name"])
            check(index > 1 or "edges" not in feature, "there is nothing before it whose edges it could change")
            check(index > 1 or "operation" in feature, "there is nothing before it that it could change")
            steps.append(floats({"id": str(index), "type": feature["type"]} | history_step(feature, [*zip(names, steps)])))
            count_copies(steps)
            names.append(feature["name"])
    return steps


def history_copies(feature, earlier):
    what = fields(feature["of"], "type", "names")
    if one_of(what["type"], ("features", "body")) == "body":
        fields(what, "type")
        result = {"of": "body"}
    else:
        result = {"of": copied(fields(what, "type names")["names"], earlier)}
    if feature["type"] == "mirror":
        plane = fields(feature["plane"], "origin normal")
        return result | {"plane": {"origin": point(plane["origin"], 3, number),
                                   "normal": known_unit(point(plane["normal"], 3, number))}}
    if feature["type"] == "linear_pattern":
        return result | {"along": along(feature["along"], number)}
    axis = fields(feature["axis"], "origin direction")
    angle, count = number(feature["angle"]), whole_number(feature["count"], number)
    check(angle, "the angle is zero")
    check(abs(angle) * (count - 1) <= 2 * PI - TIGHT, "the last copy is a whole turn from the original, or more")
    return result | {"axis": {"origin": point(axis["origin"], 3, number),
                              "direction": known_unit(point(axis["direction"], 3, number))}, "angle": angle, "count": count}


def history_step(feature, earlier):
    if feature["type"] == "unequal_chamfer":
        return unequal(feature, number, known_unit, 1, 0)
    if feature["type"] == "draft":
        plane, angle = fields(feature["plane"], "origin normal"), number(feature["angle"])
        check(angle and abs(angle) < floats(PI / 2), "the angle of a draft is not zero, and less than a quarter turn")
        return {"angle": angle, "faces": selected(filled(feature["faces"]), FACES, number, known_unit),
                "plane": {"origin": point(plane["origin"], 3, number), "normal": known_unit(point(plane["normal"], 3, number))}}
    if "edges" in feature:
        return blend(feature, number, known_unit)
    if feature["type"] == "shell":
        return shell(feature, number, known_unit)
    if "faces" in feature:
        return face_edit(feature)
    if "of" in feature:
        return history_copies(feature, earlier)
    operation = {"operation": one_of(feature["operation"], OPERATIONS)}
    if feature["type"] == "loft":
        check(len(of(list, feature["sections"])) >= 2, "a loft needs two sections or more")
        sections = [{"point": point(fields(section, "point")["point"], 3, number)} if "point" in of(dict, section) else profile(section)
                    for section in feature["sections"]]
        return operation | {"sections": check_loft(sections, 0)}
    result = operation | {name: number(feature[name]) for name in ("from", "to") if name in feature}
    if feature["type"] == "revolve":
        axis = fields(feature["axis"], "origin direction")
        result["axis"] = {"origin": point(axis["origin"], 3, number),
                          "direction": known_unit(point(axis["direction"], 3, number))}
    if feature["type"] == "extrude_to_face":
        result["face"] = selected([feature["face"]], FACES, number, known_unit)[0]
    result["sketches"] = [profile(one) for one in filled(feature["profiles"])]
    if feature["type"] == "sweep":
        result["path"] = check_path([path_part(part) for part in filled(feature["path"])], result["sketches"], 0)
    return result


def profile(value):
    axes = fields(fields(value, "frame profile")["frame"], "origin x y z")
    axis = [known_unit(point(axes[name], 3, number)) for name in "xyz"]
    loops = fields(value["profile"], "outer holes")
    return frame(point(axes["origin"], 3, number), *axis) | {
        "outer": loop(loops["outer"]), "holes": [loop(hole) for hole in of(list, loops["holes"])]}


def path_part(value):
    form = typed(value, {"line": "start end", "arc": "start end center normal"})["type"]
    start, end = (point(value[name], 3, number) for name in ("start", "end"))
    if form == "line":
        return "line", start, end
    return "arc", start, end, point(value["center"], 3, number), known_unit(point(value["normal"], 3, number))


def face_edit(feature):
    result = {"faces": selected(filled(feature["faces"]), FACES, number, known_unit)}
    if "by" in feature:
        result["by"] = point(feature["by"], 3, number)
        check(any(result["by"]), "it moves the faces nowhere")
    for name in {"radius", "distance"} & set(feature):
        result[name] = number(feature[name])
        check(result[name] > 0, f"the {name} is not above zero")
    return result


def loop(value):
    """An outline. A history says some things twice, such as the radius of an arc, and here they have to agree."""
    parts = []
    for segment in filled(fields(value, "segments")["segments"]):
        form = typed(segment, SEGMENTS)["type"]
        ends = [point(segment[name], 2, number) for name in ("start", "end") if name in segment]
        if form == "line":
            parts.append(("line", *ends))
            continue
        center, radius, left = point(segment["center"], 2, number), number(segment["radius"]), of(bool, segment["ccw"])
        if form == "circle":
            check(len(value["segments"]) == 1, "a circle is not alone in its loop")
            return [("circle", center, radius, Fraction(1 if left else -1))]
        parts.append(arc(*ends, center, left, radius))
    for part, following in zip(parts, parts[1:] + parts[:1]):
        check(part[2] == following[1], f"a part ends at {floats(part[2])}, and the next starts elsewhere")
    return parts
