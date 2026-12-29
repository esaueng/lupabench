"""Static ARCADE parser: one closed profile per extruded or turned Boolean operand,
and fillets and chamfers on edges chosen by a selector the history format has."""

import ast
import math
from precision import prism


def require(ok):
    if not ok:
        raise ValueError("outside the supported canonical grammar")


def number(node):
    sign = 1
    if isinstance(node, ast.UnaryOp) and isinstance(node.op, ast.USub):
        sign = -1
        node = node.operand
    require(
        isinstance(node, ast.Constant)
        and type(node.value) in (float, int)
        and abs(node.value) <= 1e6
    )
    return sign * float(node.value)


def vector(node, size):
    require(isinstance(node, ast.Tuple) and len(node.elts) == size)
    return [number(x) for x in node.elts]


def name(node, expected):
    return isinstance(node, ast.Name) and node.id == expected


def cross(a, b):
    x, y, z = a
    p, q, r = b
    return [y * r - z * q, z * p - x * r, x * q - y * p]


def unit(v):
    n = math.hypot(*v)
    require(n > 1e-12)
    return [x / n for x in v]


# CadQuery's named planes as (x direction, normal). XZ faces -y.
PLANES = {
    "XY": ((1, 0, 0), (0, 0, 1)),
    "XZ": ((1, 0, 0), (0, -1, 0)),
    "YZ": ((0, 1, 0), (1, 0, 0)),
}
BOOLEANS = {"union": "join", "cut": "cut", "intersect": "intersect"}
BLENDS = {"fillet": "radius", "chamfer": "distance"}
AXES = {"X": (1, 0, 0), "Y": (0, 1, 0), "Z": (0, 0, 1)}


def plane(node):
    if isinstance(node, ast.Constant):
        require(node.value in PLANES)
        x, n = PLANES[node.value]
        return [0.0, 0.0, 0.0], [x, cross(n, x), n]
    require(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and name(node.func.value, "cq")
        and node.func.attr == "Plane"
        and not node.args
        and len(node.keywords) == 3
        and {k.arg for k in node.keywords} == {"origin", "xDir", "normal"}
    )
    values = {k.arg: vector(k.value, 3) for k in node.keywords}
    n = unit(values["normal"])
    y = unit(cross(n, values["xDir"]))
    return values["origin"], [cross(y, n), y, n]


def arc(a, m, b):
    # The three ordered points fix both the circle and the swept side.
    u, v = m[0] - a[0], m[1] - a[1]
    x, y = b[0] - a[0], b[1] - a[1]
    det = 2 * (u * y - v * x)
    require(abs(det) > 1e-12)
    h, k = u * u + v * v, x * x + y * y
    c = [a[0] + (h * y - k * v) / det, a[1] + (u * k - x * h) / det]
    r = math.dist(a, c)
    require(
        0 < r <= 1e6
        and all(
            math.isclose(math.dist(pt, c), r, rel_tol=1e-10, abs_tol=1e-10)
            for pt in (m, b)
        )
    )
    return dict(type="arc", start=a, end=b, center=c, radius=r, ccw=det > 0)


def area2(segment):
    a, b = segment["start"], segment["end"]
    if segment["type"] == "line":
        return a[0] * b[1] - a[1] * b[0]
    x, y = segment["center"]
    theta = math.atan2(b[1] - y, b[0] - x) - math.atan2(a[1] - y, a[0] - x)
    sweep = theta % (math.tau if segment["ccw"] else -math.tau)
    return x * (b[1] - a[1]) - y * (b[0] - a[0]) + segment["radius"] ** 2 * sweep


def chain(steps):
    op, args = steps[0]
    require(op == "moveTo" and len(args) == 2 and steps[-1] == ("close", []))
    start = prev = list(map(number, args))
    segments = []
    for op, args in steps[1:-1]:
        require(len(args) == 2)
        if op == "lineTo":
            point = list(map(number, args))
            require(point != prev)
            segment = dict(type="line", start=prev, end=point)
        else:
            require(op == "threePointArc")
            point = vector(args[1], 2)
            segment = arc(prev, vector(args[0], 2), point)
        segments.append(segment)
        prev = point
    if prev != start:
        segments.append(dict(type="line", start=prev, end=start))
    signed = math.fsum(map(area2, segments))
    require(abs(signed) > 1e-12)
    if signed < 0:
        segments.reverse()
        for segment in segments:
            segment["start"], segment["end"] = segment["end"], segment["start"]
            if segment["type"] == "arc":
                segment["ccw"] = not segment["ccw"]
    return segments


def placements(step, kind, dims):
    """Expand disjoint point patterns in the local sketch plane."""
    if step is None:
        return [(0, 0)]
    name, args = step
    if name == "pushPoints":
        require(len(args) == 1 and isinstance(args[0], ast.List))
        require(1 <= len(args[0].elts) <= 128)
        points = [vector(p, 2) for p in args[0].elts]
    else:
        # A polar rectangle also rotates. Do not silently drop that rotation.
        require(name == "polarArray" and kind == "circle" and len(args) == 4)
        radius, start, sweep = map(number, args[:3])
        # CadQuery passes the count to range(), which refuses even 4.0.
        require(isinstance(args[3], ast.Constant) and type(args[3].value) is int)
        count = args[3].value
        require(radius > 0 and sweep == 360 and 2 <= count <= 128)
        points = []
        for i in range(count):
            angle = math.radians(start + sweep * i / count)
            points.append((radius * math.cos(angle), radius * math.sin(angle)))
    for i, a in enumerate(points):
        for b in points[:i]:
            if kind == "circle":
                require(math.dist(a, b) > dims[0])
            else:
                require(any(abs(x - y) > d for x, y, d in zip(a, b, dims)))
    return points


def unwind(node):
    """The workplane a method chain starts on, and its later steps in order."""
    steps = []
    while isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute):
        require(not node.keywords)
        steps.append((node.func.attr, node.args))
        node = node.func.value
    require(name(node, "cq") and len(steps) >= 2)
    first, args = steps.pop()
    require(first == "Workplane" and len(args) == 1)
    return *plane(args[0]), steps[::-1]


def sketched(origin, axes, steps):
    frame = dict(origin=origin, x=axes[0], y=axes[1], z=axes[2])
    return dict(profile=dict(outer=dict(segments=chain(steps)), holes=[]), frame=frame)


def turned(node, op):
    """CadQuery turns the sketch right-handed about the line from start to end. It
    first reduces the angle modulo 360, so -90 means 270, and 0 means a full turn."""
    values = {k.arg: k.value for k in node.keywords}
    require(
        not node.args
        and len(node.keywords) == 3
        and set(values) == {"angleDegrees", "axisStart", "axisEnd"}
    )
    degrees = number(values["angleDegrees"]) % 360
    ends = []
    for key in ("axisStart", "axisEnd"):
        require(isinstance(values[key], ast.Tuple))
        x, y, *height = vector(values[key], len(values[key].elts))
        # A third coordinate leaves the sketch plane unless it is zero.
        require(height in ([], [0]))
        ends.append((x, y))
    origin, axes, steps = unwind(node.func.value)
    (u, v), (p, q) = ends
    direction = unit([(p - u) * x + (q - v) * y for x, y in zip(axes[0], axes[1])])
    through = [o + u * x + v * y for o, x, y in zip(origin, axes[0], axes[1])]
    return {
        "type": "revolve",
        "operation": op,
        "name": op,
        "profiles": [sketched(origin, axes, steps)],
        "axis": dict(origin=through, direction=direction),
        "from": 0.0,
        "to": math.radians(degrees) if degrees else math.tau,
    }


def boxed(node, op):
    """box() is centred on its workplane in all three directions."""
    require(not node.keywords and len(node.args) == 3)
    dims = list(map(number, node.args))
    require(min(dims) > 0)
    node = node.func.value
    require(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "Workplane"
        and name(node.func.value, "cq")
        and not node.keywords
        and len(node.args) == 1
    )
    origin, axes = plane(node.args[0])
    return prism(op, origin, -dims[2] / 2, dims[2] / 2, *dims[:2], axes=axes)


def farthest(text, kinds):
    """'>X' or '<X': the direction to look along."""
    require(isinstance(text, str) and len(text) == 2 and text[0] in kinds)
    require(text[1] in AXES)
    sign = -1 if text[0] == "<" else 1
    return [sign * x for x in AXES[text[1]]]


def selection(node):
    """The solid an edges() call reads, and the selector it states."""
    require(
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr == "edges"
        and not node.keywords
        and len(node.args) <= 1
    )
    base = node.func.value
    if (
        isinstance(base, ast.Call)
        and isinstance(base.func, ast.Attribute)
        and base.func.attr == "faces"
    ):
        require(not node.args and not base.keywords and len(base.args) == 1)
        require(isinstance(base.args[0], ast.Constant))
        found = dict(type="face", direction=farthest(base.args[0].value, "<>"))
        return base.func.value, found
    if not node.args:
        return base, dict(type="all")
    (choice,) = node.args
    if isinstance(choice, ast.Constant):
        direction = farthest(choice.value, "<>|")
        kind = "parallel" if choice.value[0] == "|" else "extreme"
        return base, dict(type=kind, direction=direction)
    require(
        isinstance(choice, ast.Call)
        and ast.unparse(choice.func) == "cq.selectors.NearestToPointSelector"
        and not choice.keywords
        and len(choice.args) == 1
    )
    return base, dict(type="nearest", point=vector(choice.args[0], 3))


def operand(node, op):
    require(isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute))
    if node.func.attr == "revolve":
        return turned(node, op)
    if node.func.attr == "box":
        return boxed(node, op)
    require(node.func.attr == "extrude" and len(node.args) == 1)
    dz = number(node.args[0])
    require(dz != 0)
    both = False
    if node.keywords:
        require(len(node.keywords) == 1 and node.keywords[0].arg == "both")
        value = node.keywords[0].value
        require(isinstance(value, ast.Constant) and type(value.value) is bool)
        both = value.value
    bottom, top = sorted((-dz if both else 0.0, dz))
    origin, axes, steps = unwind(node.func.value)
    kind, params = steps[-1]
    if kind in ("circle", "rect"):
        require(len(steps) <= 2 and len(params) == (1 if kind == "circle" else 2))
        dims = list(map(number, params))
        require(min(dims) > 0)
        if kind == "circle":
            dims[0] *= 2
        feature = prism(op, origin, bottom, top, *dims, axes=axes)
        points = placements(steps[0] if len(steps) == 2 else None, kind, dims)
        feature["profiles"] = []
        for u, v in points:
            centre = [o + x * u + y * v for o, x, y in zip(origin, axes[0], axes[1])]
            feature["profiles"].extend(
                prism(op, centre, bottom, top, *dims, axes=axes)["profiles"]
            )
        return feature
    return {
        "type": "extrude",
        "operation": op,
        "name": op,
        "profiles": [sketched(origin, axes, steps)],
        "from": bottom,
        "to": top,
    }


def sequence(node, started):
    """Flatten left-nested Booleans. A tool that is itself a Boolean has no
    equivalent in a linear history, so operand() refuses it."""
    if name(node, "result"):
        require(started)
        return []
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in BOOLEANS
    ):
        require(not node.keywords and len(node.args) == 1)
        features = sequence(node.func.value, started)
        return [*features, operand(node.args[0], BOOLEANS[node.func.attr])]
    if (
        isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in BLENDS
    ):
        kind = node.func.attr
        require(not node.keywords and len(node.args) == 1)
        base, selector = selection(node.func.value)
        size = number(node.args[0])
        require(size > 0)
        blend = {"type": kind, "name": kind, BLENDS[kind]: size, "edges": [selector]}
        return [*sequence(base, started), blend]
    require(not started)
    return [operand(node, "new")]


def version(features):
    """The first history version that has every feature used."""
    plain = all(f["type"] == "extrude" for f in features)
    return "lupabench.history/" + ("1" if plain else "2")


def convert_program(source, key):
    require(len(source) <= 65536)
    body = ast.parse(source).body
    require(4 <= len(body) <= 259)
    for stmt, module, alias in zip(body[:2], ("cadquery", "math"), ("cq", None)):
        require(
            isinstance(stmt, ast.Import)
            and [(a.name, a.asname) for a in stmt.names] == [(module, alias)]
        )
    features = []
    for stmt in body[2:-1]:
        require(
            isinstance(stmt, ast.Assign)
            and len(stmt.targets) == 1
            and name(stmt.targets[0], "result")
        )
        features.extend(sequence(stmt.value, bool(features)))
    final = body[-1]
    require(
        isinstance(final, ast.Assign)
        and len(final.targets) == 1
        and name(final.targets[0], "final_result")
        and name(final.value, "result")
    )
    require(1 <= len(features) <= 256)
    return dict(
        format="lupabench.case/1",
        history=dict(format=version(features), id=key, features=features),
    )
