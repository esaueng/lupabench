"""A part of a generated case: its steps in its own axes, and what is known about it."""

import math

from precision import prism, setting
from suites import SIDES, astride


class Part:
    """The steps of a part, and what is known about it. Lengths along its own axes."""

    def __init__(self, group, variant):
        self.raw, self.s, axes, self.at = setting(group, variant)
        self.axes = [list(map(float, a)) for a in axes]
        self.steps, self.points, self.clear = [], [], math.inf
        self.volume = self.area = 0.0
        self.shells = 1

    def way(self, x, y, z):
        """A direction, or how far something is moved."""
        a, b, c = self.axes
        # Not with `sum`, which adds numbers with a point in another way from Python 3.12 on.
        return [x * a[i] + y * b[i] + z * c[i] for i in range(3)]

    def add(self, name, step):
        """A name that is taken already gets a number."""
        taken = sum(old["name"].split("/")[0] == name for old in self.steps)
        self.steps.append(dict(step, name=f"{name}/{taken + 1}" if taken else name))

    def extrude(self, name, op, low, high, wide, deep=None, x=0, y=0):
        """A disc, or with `deep` a rectangle, around (x, y)."""
        self.add(name, prism(op, self.at(x, y, 0), low, high, wide, deep, axes=self.axes))

    def sketch(self, name, op, low, high, outer):
        self.extrude(name, op, low, high, 1)
        self.steps[-1]["profiles"][0]["profile"]["outer"] = outer

    def turn(self, name, op, outer, start, end, x=0, y=0):
        """A sketch of (radius, height), turned about the line up through (x, y)."""
        a, b, c = self.axes
        origin = self.at(x, y, 0)
        frame = dict(origin=origin, x=a, y=c, z=[-n for n in b])
        placed = dict(frame=frame, profile=dict(outer=outer, holes=[]))
        turned = {"type": "revolve", "operation": op, "from": start, "to": end, "profiles": [placed]}
        self.add(name, dict(turned, axis=dict(origin=origin, direction=c)))

    def blend(self, name, kind, size, *edges):
        self.add(name, {"type": kind, "radius" if kind == "fillet" else "distance": size, "edges": list(edges)})

    def through(self, *p):
        return dict(type="through", point=self.at(*p))

    def extreme(self, *d):
        return dict(type="extreme", direction=self.way(*d))

    def shell(self, thickness, *faces):
        self.add("shell", dict(type="shell", thickness=thickness, open=list(faces)))

    def of(self, names):
        return dict(type="features", names=list(names)) if names else dict(type="body")

    def row(self, name, of, *along):
        """`along` has pairs of a step and a count."""
        along = [dict(step=self.way(*step), count=count) for step, count in along]
        self.add(name, dict(type="linear_pattern", of=self.of(of), along=along))

    def ring(self, name, of, angle, count):
        axis = dict(origin=self.at(0, 0, 0), direction=self.axes[2])
        self.add(name, dict(type="circular_pattern", of=self.of(of), axis=axis, angle=angle, count=count))

    def mirror(self, name, of, origin, normal):
        plane = dict(origin=self.at(*origin), normal=self.way(*normal))
        self.add(name, dict(type="mirror", of=self.of(of), plane=plane))

    # Shapes along a path, between sections, or up to a face. A place has an origin and two axes.

    def placed(self, outline, place):
        x, y = self.way(*place.x), self.way(*place.y)
        z = [x[i - 2] * y[i - 1] - x[i - 1] * y[i - 2] for i in range(3)]
        return dict(frame=dict(origin=self.at(*place.origin), x=x, y=y, z=z), profile=outline.profile())

    def draw(self, name, op, low, high, outline, place):
        self.add(name, {"type": "extrude", "operation": op, "from": low, "to": high, "profiles": [self.placed(outline, place)]})

    def upto(self, name, op, low, face, outline, place):
        placed = [self.placed(outline, place)]
        self.add(name, {"type": "extrude_to_face", "operation": op, "from": low, "face": face, "profiles": placed})

    def sweep(self, name, op, outline, place, path):
        steps = []
        for kind, start, end, *arc in path.steps:
            steps.append(dict(type=kind, start=self.at(*start), end=self.at(*end)))
            if kind == "arc":
                steps[-1].update(center=self.at(*arc[0]), normal=self.way(*arc[1]))
        self.add(name, dict(type="sweep", operation=op, path=steps, profiles=[self.placed(outline, place)]))

    def loft(self, name, op, *sections):
        """Each has an outline and its place, or is a point."""
        found = [self.placed(*x) if len(x) == 2 else dict(point=self.at(*x)) for x in sections]
        self.add(name, dict(type="loft", operation=op, sections=found))

    def uneven(self, name, distance, faces, edges, **size):
        """`size` is the `other` distance or the `angle`."""
        self.add(name, dict(type="unequal_chamfer", distance=distance, faces=list(faces), edges=list(edges), **size))

    def draft(self, angle, height, *faces):
        """About a level plane."""
        plane = dict(origin=self.at(0, 0, height), normal=self.way(0, 0, 1))
        self.add("draft", dict(type="draft", angle=angle, plane=plane, faces=list(faces)))

    # Edits of the finished body.

    def move(self, by, *faces):
        self.add("move", dict(type="move_faces", faces=list(faces), by=self.way(*by)))

    def delete(self, *faces):
        self.add("delete", dict(type="delete_faces", faces=list(faces)))

    def resize(self, what, size, *faces):
        """`what` is a hole, a fillet or a chamfer."""
        key = "distance" if what == "chamfer" else "radius"
        self.add("resize", {"type": f"resize_{what}", "faces": list(faces), key: size})

    # What is inside, and what is not.

    def point(self, solid, clear, *p):
        """`clear` is how far it is from the surface, or less."""
        self.points.append((self.at(*p), solid))
        self.clear = min(self.clear, clear)

    def beside(self, spot, outward, step):
        """Both sides of a wall, so that a tenth of `step`'s feature shows."""
        for p, solid in astride(spot, outward, step):
            self.point(solid, step / 2, *p)

    def walls(self, x, y, z, radius, way):
        """Both sides of a boss (1) or of a hole (-1), all around."""
        for u, v in SIDES:
            self.beside((x + u * radius, y + v * radius, z), (way * u, way * v, 0), 0.1 * radius)
