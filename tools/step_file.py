"""A STEP file of a block with round holes, written from its dimensions alone. No kernel has seen
the part before the first one reads the file, so a job that starts with it tests a real import."""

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


def block(at, way, wide, deep, high, holes):
    """Around the vertical through the origin, from 0 up to `high`. A hole is (x, y, radius), and goes through.

    `at` and `way` give a point and a direction of the part in space."""
    f = File()
    x, y, z = (way(*d) for d in ((1, 0, 0), (0, 1, 0), (0, 0, 1)))
    back = lambda d: [-c for c in d]
    a, b = wide / 2, deep / 2
    corners = [(-a, -b), (a, -b), (a, b), (-a, b)]
    ways = [x, y, back(x), back(y)]
    ends = [[f.vertex(at(*c, h)) for c in corners] for h in (0, high)]
    rings = [
        [f.edge(ends[k][i], ends[k][i - 3], f.line(at(*corners[i], h), ways[i])) for i in range(4)]
        for k, h in enumerate((0, high))
    ]
    up = [f.edge(ends[0][i], ends[1][i], f.line(at(*c, 0), z)) for i, c in enumerate(corners)]
    faces = []
    for i in range(4):
        # Outwards, to the right of the way round the block.
        surface = f.add(f"PLANE('',{f.place(at(*corners[i], 0), ways[i - 1], ways[i])})")
        edges = (rings[0][i], True), (up[i - 3], True), (rings[1][i], False), (up[i], False)
        faces.append(f.face(surface, True, f.bound(True, *edges)))
    low = [f.bound(True, *((e, False) for e in reversed(rings[0])))]
    top = [f.bound(True, *((e, True) for e in rings[1]))]
    for u, v, r in holes:
        spots = [f.vertex(at(u + r, v, h)) for h in (0, high)]
        circles = [f.add(f"CIRCLE('',{f.place(at(u, v, h), z, x)},{r:.16E})") for h in (0, high)]
        round_, over = (f.edge(p, p, c) for p, c in zip(spots, circles))
        seam = f.edge(*spots, f.line(at(u + r, v, 0), z))
        surface = f.add(f"CYLINDRICAL_SURFACE('',{f.place(at(u, v, 0), z, x)},{r:.16E})")
        # The wall looks at the axis of the hole, so it goes round the other way.
        edges = (round_, False), (seam, True), (over, True), (seam, False)
        faces.append(f.face(surface, False, f.bound(True, *edges)))
        low.append(f.bound(False, (round_, True)))
        top.append(f.bound(False, (over, False)))
    for h, out, bounds in ((0, back(z), low), (high, z, top)):
        faces.append(f.face(f.add(f"PLANE('',{f.place(at(0, 0, h), out, x)})"), True, *bounds))
    shell = f.add(f"CLOSED_SHELL('',({','.join(faces)}))")
    world = f.place((0, 0, 0), (0, 0, 1), (1, 0, 0))
    solid = f"#1=MANIFOLD_SOLID_BREP('part',{shell});\n"
    return HEAD + solid + FRAME % world + "\n".join(f.lines) + "\nENDSEC;\nEND-ISO-10303-21;\n"
