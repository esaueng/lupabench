"""A STEP file of a part from tools/jobs.py, written from its dimensions alone. No kernel has seen
the part before the first one reads the file, so a job that starts with it tests a real import."""

import math

HEAD = """ISO-10303-21;
HEADER;
FILE_DESCRIPTION(('LupaBench'),'2;1');
FILE_NAME('part','2026-01-01T00:00:00',(''),(''),'','LupaBench','');
FILE_SCHEMA(('AUTOMOTIVE_DESIGN { 1 0 10303 214 1 1 1 1 }'));
ENDSEC;
DATA;
"""
# What makes the shape a product, in millimetres. The solid is #1, and the numbers go on after 100.
FRAME = """#2=APPLICATION_CONTEXT('automotive design');
#3=APPLICATION_PROTOCOL_DEFINITION('international standard','automotive_design',2010,#2);
#4=PRODUCT_CONTEXT('',#2,'mechanical');
#5=PRODUCT('part','part','',(#4));
#6=PRODUCT_DEFINITION_FORMATION('','',#5);
#7=PRODUCT_DEFINITION_CONTEXT('part definition',#2,'design');
#8=PRODUCT_DEFINITION('design','',#6,#7);
#9=PRODUCT_DEFINITION_SHAPE('','',#8);
#10=PRODUCT_RELATED_PRODUCT_CATEGORY('part','',(#5));
#11=(LENGTH_UNIT()NAMED_UNIT(*)SI_UNIT(.MILLI.,.METRE.));
#12=(NAMED_UNIT(*)PLANE_ANGLE_UNIT()SI_UNIT($,.RADIAN.));
#13=(NAMED_UNIT(*)SI_UNIT($,.STERADIAN.)SOLID_ANGLE_UNIT());
#14=UNCERTAINTY_MEASURE_WITH_UNIT(LENGTH_MEASURE(1.E-06),#11,'distance_accuracy_value','');
#15=(GEOMETRIC_REPRESENTATION_CONTEXT(3)GLOBAL_UNCERTAINTY_ASSIGNED_CONTEXT((#14))
GLOBAL_UNIT_ASSIGNED_CONTEXT((#11,#12,#13))REPRESENTATION_CONTEXT('',''));
#16=ADVANCED_BREP_SHAPE_REPRESENTATION('part',(%s,#1),#15);
#17=SHAPE_DEFINITION_REPRESENTATION(#9,#16);
"""


class File:
    def __init__(self):
        self.lines = []

    def add(self, text):
        self.lines.append(f"#{100 + len(self.lines)}={text};")
        return f"#{99 + len(self.lines)}"

    def point(self, p):
        # A real number needs its point, also before an exponent.
        return self.add("CARTESIAN_POINT('',(%s))" % ",".join(f"{c:.16E}" for c in p))

    def way(self, d):
        return self.add("DIRECTION('',(%s))" % ",".join(f"{c:.16E}" for c in d))

    def place(self, origin, z, x):
        return self.add(f"AXIS2_PLACEMENT_3D('',{self.point(origin)},{self.way(z)},{self.way(x)})")

    def vertex(self, p):
        return self.add(f"VERTEX_POINT('',{self.point(p)})")

    def line(self, p, d):
        return self.add(f"LINE('',{self.point(p)},{self.add(f"VECTOR('',{self.way(d)},1.)")})")

    def edge(self, a, b, curve):
        return self.add(f"EDGE_CURVE('',{a},{b},{curve},.T.)")

    def bound(self, outer, *edges):
        """Edges in their order, each with whether it is passed forwards."""
        turned = [self.add(f"ORIENTED_EDGE('',*,*,{e},{'.T.' if on else '.F.'})") for e, on in edges]
        loop = self.add(f"EDGE_LOOP('',({','.join(turned)}))")
        return self.add(f"FACE_{'OUTER_' if outer else ''}BOUND('',{loop},.T.)")

    def face(self, surface, out, *bounds):
        return self.add(f"ADVANCED_FACE('',({','.join(bounds)}),{surface},{'.T.' if out else '.F.'})")


def back(d):
    return [-c for c in d]


class Loop:
    """A closed line around the vertical at two heights, and the walls between them.

    `out` says whether the part is inside of it. The line is a circle, or it goes round counter-clockwise by lines along
    the axes of the part and by quarters of circles."""

    def __init__(self, f, at, way, low, high, out=True):
        self.f, self.at, self.ends, self.out, self.faces = f, at, (low, high), out, []
        self.x, self.y, self.z = (way(*d) for d in ((1, 0, 0), (0, 1, 0), (0, 0, 1)))

    def ring(self, u, v, h, r):
        return self.f.add(f"CIRCLE('',{self.f.place(self.at(u, v, h), self.z, self.x)},{r:.16E})")

    def wall(self, surface, low, right, high, left):
        """A face with its edges. One that looks inwards goes round the other way."""
        if self.out:
            edges = (low, True), (right, True), (high, False), (left, False)
        else:
            edges = (low, False), (left, True), (high, True), (right, False)
        self.faces.append(self.f.face(surface, self.out, self.f.bound(True, *edges)))

    def circle(self, u, v, r):
        """With a cylinder."""
        f, (low, high) = self.f, self.ends
        spots = [f.vertex(self.at(u + r, v, h)) for h in self.ends]
        circles = [self.ring(u, v, h, r) for h in self.ends]
        self.low, self.high = ([f.edge(p, p, c)] for p, c in zip(spots, circles))
        seam = f.edge(*spots, f.line(self.at(u + r, v, low), self.z))
        surface = f.add(f"CYLINDRICAL_SURFACE('',{f.place(self.at(u, v, low), self.z, self.x)},{r:.16E})")
        self.wall(surface, self.low[0], seam, self.high[0], seam)
        self.top = spots[1]
        return self

    def bevel(self, r, size):
        """A cone on top of a cylinder around the origin, as high as it is wide."""
        f, low, less = self.f, self.ends[1], r - size
        high, lean = low + size, [(c - a) * math.sqrt(0.5) for a, c in zip(self.x, self.z)]
        spot = f.vertex(self.at(less, 0, high))
        over = f.edge(spot, spot, self.ring(0, 0, high, less))
        seam = f.edge(self.top, spot, f.line(self.at(r, 0, low), lean))
        # A cone gets wider along its axis, so this one looks down.
        place = f.place(self.at(0, 0, high), back(self.z), self.x)
        self.wall(f.add(f"CONICAL_SURFACE('',{place},{less:.16E},{math.pi / 4:.16E})"), self.high[0], seam, over, seam)
        self.high = [over]

    def corners(self, *corners):
        """A line goes on from each of them. Or a round does, if it has the middle of one and its radius."""
        f, at, n, (low, _) = self.f, self.at, len(corners), self.ends
        ways = {(1, 0): self.x, (0, 1): self.y, (-1, 0): back(self.x), (0, -1): back(self.y)}
        sign = lambda d: (d > 0) - (d < 0)
        heads = [(sign(b[0] - a[0]), sign(b[1] - a[1])) for a, b in zip(corners, corners[1:] + corners[:1])]
        ends = [[f.vertex(at(*c[:2], h)) for c in corners] for h in self.ends]

        def edge(k, i, h):
            u, v, *arc = corners[i]
            curve = self.ring(*arc[0], h, arc[1]) if arc else f.line(at(u, v, h), ways[heads[i]])
            return f.edge(ends[k][i], ends[k][i - n + 1], curve)

        self.low, self.high = ([edge(k, i, h) for i in range(n)] for k, h in enumerate(self.ends))
        up = [f.edge(ends[0][i], ends[1][i], f.line(at(*c[:2], low), self.z)) for i, c in enumerate(corners)]
        for i, (u, v, *arc) in enumerate(corners):
            if arc:
                surface = f.add(f"CYLINDRICAL_SURFACE('',{f.place(at(*arc[0], low), self.z, self.x)},{arc[1]:.16E})")
            else:
                # Its plane looks to the right of the way round.
                a, b = heads[i]
                surface = f.add(f"PLANE('',{f.place(at(u, v, low), ways[b, -a], ways[a, b])})")
            self.wall(surface, self.low[i], up[i - n + 1], self.high[i], up[i])
        return self

    def rectangle(self, x, y, wide, deep, c):
        """With rounds of the radius c, if that is not 0."""
        a, b = wide / 2, deep / 2
        if not c:
            return self.corners((x - a, y - b), (x + a, y - b), (x + a, y + b), (x - a, y + b))
        found = []
        for i, j in ((1, -1), (1, 1), (-1, 1), (-1, -1)):
            middle = x + i * (a - c), y + j * (b - c)
            level, upright = (middle[0], y + j * b), (x + i * a, middle[1])
            first, second = (level, upright) if i * j < 0 else (upright, level)
            found += [(*first, middle, c), second]
        return self.corners(*found)

    def bound(self, edges, outer, on):
        """One of its ends as the bound of a level face, in its own way round or the other."""
        return self.f.bound(outer, *((e, on) for e in (edges if on else reversed(edges))))


def part(at, way, shape):
    """A `Shape` of tools/jobs.py, with everything that it can have. It stands on the plane z = 0.

    `at` and `way` give a point and a direction of the part in space."""
    f, high = File(), shape.high
    loop = lambda *ends, **more: Loop(f, at, way, *ends, **more)
    if shape.disc:
        rim = loop(0, high - shape.bevel).circle(0, 0, shape.disc)
        if shape.bevel:
            rim.bevel(shape.disc, shape.bevel)
    else:
        rim = loop(0, high).rectangle((shape.x0 + shape.x1) / 2, 0, shape.x1 - shape.x0, shape.deep, shape.corner)
    faces = list(rim.faces)
    # The bounds of each level face by its height. Only the lowest one looks down.
    levels = {0: [rim.bound(rim.low, True, False)], high: [rim.bound(rim.high, True, True)]}
    if shape.pocket:
        x, y, wide, deep, floor, c = shape.pocket
        pocket = loop(floor, high, out=False).rectangle(x, y, wide, deep, c)
        faces += pocket.faces
        levels[high].append(pocket.bound(pocket.high, False, False))
        levels[floor] = [pocket.bound(pocket.low, True, True)]
    tops = []
    for x, y, r, top in filter(None, (shape.boss, shape.post)):
        boss = loop(high, top).circle(x, y, r)
        faces += boss.faces
        levels[high].append(boss.bound(boss.low, False, False))
        tops.append(((x, y), top, [boss.bound(boss.high, True, True)]))
    for _, (x, y, r) in shape.holes():
        end = shape.above(x, y)
        hole = loop(0, end, out=False).circle(x, y, r)
        faces += hole.faces
        levels[0].append(hole.bound(hole.low, False, True))
        # Two bosses can be equally high.
        over = next((bounds for spot, top, bounds in tops if top == end and math.dist(spot, (x, y)) < r), None)
        (levels[end] if over is None else over).append(hole.bound(hole.high, False, False))
    x, z = way(1, 0, 0), way(0, 0, 1)
    for h, bounds in (*levels.items(), *((top, bounds) for _, top, bounds in tops)):
        surface = f.add(f"PLANE('',{f.place(at(0, 0, h), z if h else back(z), x)})")
        faces.append(f.face(surface, True, *bounds))
    shell = f.add(f"CLOSED_SHELL('',({','.join(faces)}))")
    world = f.place((0, 0, 0), (0, 0, 1), (1, 0, 0))
    solid = f"#1=MANIFOLD_SOLID_BREP('part',{shell});\n"
    return HEAD + solid + FRAME % world + "\n".join(f.lines) + "\nENDSEC;\nEND-ISO-10303-21;\n"
