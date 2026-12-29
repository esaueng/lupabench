"""Do the faces of a STEP file run along their edges as they should? Read from the file itself, with no kernel.

The faces of a closed shell run along every edge twice, once each way (ISO 10303-42, `closed_shell`). Mostly these are two faces. A face
that closes on itself, such as the side of a cylinder, runs along its seam both ways. One that runs its edge the wrong way round claims
the material on the other side of the loop. Some readers repair that without a word and others take the file as it is written, so a job
that starts from such a file would test the repair and not the kernel.

This is about how faces, loops and edges hang together. Where they lie, and to which side a surface points, takes a kernel to say."""

import re

# A string, in which a quote is written twice, or a comment. Both may hold anything.
QUIET = re.compile(r"'(?:[^']|'')*'|/\*.*?\*/", re.S)
RECORD = re.compile(r"#(\d+)\s*=\s*([A-Z_0-9]*)\s*\((.*)\)\s*", re.S)
SENSE = {".T.": True, ".F.": False}


class Unclear(ValueError):
    """The file has something that this check cannot follow."""


def number(name):
    """The number of a reference. It may have zeros in front."""
    if not re.fullmatch(r"#\d+", name):
        raise Unclear("a reference is missing")
    return int(name[1:])


def split(text):
    """The parts of a list, whose brackets are taken off already."""
    out, depth, start = [], 0, 0
    for k, c in enumerate(text):
        if c == "," and not depth:
            out.append(text[start:k].strip())
            start = k + 1
        depth += (c == "(") - (c == ")")
    return [*out, text[start:].strip()]


class File:
    def __init__(self, data):
        text = QUIET.sub(lambda found: "''" if found[0][0] == "'" else " ", data.decode("latin-1"))
        # An instance of several types has a bracket in place of the name. Of those that matter here only a point may be one.
        found = (RECORD.fullmatch(line.strip()) for line in text.split(";"))
        self.records = {int(one[1]): (one[2], one[3]) for one in found if one}

    def get(self, name, *kinds):
        """What a reference stands for: its type and its values."""
        kind, values = self.records.get(number(name), (None, ""))
        if kind not in kinds:
            what = "missing" if kind is None else kind or "of several types"
            raise Unclear(f"{name} is {what}, not {' or '.join(kinds)}")
        return kind, split(values)

    def known(self, name):
        """The number of a point, which the file has to define. In which way it does is left to a kernel."""
        if number(name) not in self.records:
            raise Unclear(f"{name} is missing")
        return number(name)

    def many(self, text):
        if not (text.startswith("(") and text.endswith(")")):
            raise Unclear("a list is missing")
        return split(text[1:-1])

    def uses(self, shell):
        """How the faces of a shell run along each edge: True for along it, once for each time."""
        out = {}
        for face in self.many(self.get(shell, "CLOSED_SHELL")[1][1]):
            kind, values = self.get(face, "ADVANCED_FACE", "FACE_SURFACE", "ORIENTED_FACE")
            on = True
            if kind == "ORIENTED_FACE":
                on, values = SENSE[values[-1]], self.get(values[-2], "ADVANCED_FACE", "FACE_SURFACE")[1]
            for bound in self.many(values[1]):
                _, (_, loop, way) = self.get(bound, "FACE_BOUND", "FACE_OUTER_BOUND")
                for edge, along in self.loop(loop):
                    out.setdefault(edge, []).append((along == SENSE[way]) == on)
        return out

    def loop(self, name):
        """The edges of a loop, each with whether it is passed along its own direction."""
        kind, (_, *more) = self.get(name, "EDGE_LOOP", "POLY_LOOP", "VERTEX_LOOP")
        if kind == "VERTEX_LOOP":
            # A point, such as the tip of a cone.
            return []
        if kind == "POLY_LOOP":
            # Straight from point to point. Two loops share an edge if they share its ends.
            points = [self.known(point) for point in self.many(more[0])]
            if len(points) < 3 or len(set(points)) < len(points):
                raise Unclear(f"{name} has less than three points, or one twice")
            return [((min(a, b), max(a, b)), a < b) for a, b in zip(points, points[1:] + points[:1])]
        out, ends = [], []
        for one in self.many(more[0]):
            # A seam has the curve on its surface as well, after the rest.
            edge, along = self.get(one, "ORIENTED_EDGE", "SEAM_EDGE")[1][3:5]
            pair = [self.known(end) for end in self.get(edge, "EDGE_CURVE")[1][1:3]]
            ends.append(pair if SENSE[along] else pair[::-1])
            out.append((number(edge), SENSE[along]))
        if any(a[1] != b[0] for a, b in zip(ends, ends[1:] + ends[:1])):
            raise Unclear(f"the edges of {name} do not follow one another")
        return out


def fault(data):
    """What is wrong with the shells of a file, in a few words, or nothing."""
    try:
        file = File(data)
        shells = [f"#{name}" for name, (kind, _) in file.records.items() if kind == "CLOSED_SHELL"]
        if not shells:
            raise Unclear("it has no closed shell")
        uses = [ways for shell in shells for ways in file.uses(shell).values()]
    except (LookupError, ValueError) as error:
        return f"the faces cannot be followed ({error})"
    if alone := sum(len(ways) != 2 for ways in uses):
        return f"{alone} of {len(uses)} edges are not between two faces"
    if same := sum(a == b for a, b in uses):
        return f"two faces run the same way along {same} of {len(uses)} edges"
    return None
