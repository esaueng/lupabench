// SPDX-License-Identifier: Apache-2.0
// Extrusions up to a face, sweeps, lofts, unequal chamfers and drafts.
//
// Open CASCADE has an operation of its own for all of them but the first. That one is part of a
// toolkit that the adapter does without, so a long extrusion is cut at the surface of the face.
#include <BRepAlgoAPI_Splitter.hxx>
#include <BRepClass_FaceClassifier.hxx>
#include <BRepFill_PipeShell.hxx>
#include <BRepOffsetAPI_DraftAngle.hxx>
#include <BRepOffsetAPI_ThruSections.hxx>
#include <BRepTools_WireExplorer.hxx>
#include <IntAna_IntConicQuad.hxx>
#include <IntAna_IntLinTorus.hxx>
#include <IntAna_Quadric.hxx>

// The outline of a profile and those of its holes, in the order of the history.
static std::vector<TopoDS_Wire> outlines(const json &placed) {
  std::vector<TopoDS_Wire> found;
  for (TopExp_Explorer ex(sketch(placed, 0), TopAbs_WIRE); ex.More(); ex.Next())
    found.push_back(TopoDS::Wire(ex.Current()));
  return found;
}

// One body for each outline, and those of the holes are taken away from the first.
template <class Make>
static TopoDS_Shape less_holes(size_t outlines, const Make &make) {
  const TopoDS_Shape outer = make(0);
  TopTools_ListOfShape holes;
  for (size_t i = 1; i < outlines; ++i)
    holes.Append(make(i));
  return holes.IsEmpty() ? outer : combined<BRepAlgoAPI_Cut>(outer, holes);
}

// Extrusions up to a face.

// How far it is along a line to the whole surface of a face, of a cone only the half that the face
// is on. Nothing, when the line does not meet it ahead.
static std::optional<double> ahead(const BRepAdaptor_Surface &face, const Surface &side,
                                   const gp_Lin &line) {
  std::optional<double> first;
  const auto meet = [&](double at) {
    if (at > Precision::Confusion() && (!first || at < *first))
      first = at;
  };
  if (side.type == GeomAbs_Torus) {
    const IntAna_IntLinTorus hits(line, face.Torus());
    made(hits.IsDone(), "a line does not meet a ring");
    for (int i = 1; i <= hits.NbPoints(); ++i)
      meet(hits.ParamOnLine(i));
    return first;
  }
  if (side.type == GeomAbs_Plane) {
    const gp_Vec out(side.out);
    const double slope = out.Dot(gp_Vec(line.Direction()));
    if (std::abs(slope) > 1e-12)
      meet(out.Dot(gp_Vec(line.Location(), side.on)) / slope);
    return first;
  }
  IntAna_Quadric surface;
  if (side.type == GeomAbs_Cylinder)
    surface.SetQuadric(face.Cylinder());
  else if (side.type == GeomAbs_Cone)
    surface.SetQuadric(face.Cone());
  else
    surface.SetQuadric(face.Sphere());
  const IntAna_IntConicQuad hits(line, surface);
  made(hits.IsDone(), "a line does not meet a surface");
  if (hits.IsParallel() || hits.IsInQuadric())
    return first;
  for (int i = 1; i <= hits.NbPoints(); ++i) {
    const double at = hits.ParamOnConic(i);
    // The tip belongs to both halves.
    if (side.type != GeomAbs_Cone ||
        gp_Vec(side.axis.Location(), ElCLib::Value(at, line)).Dot(gp_Vec(side.axis.Direction())) >
            -Precision::Confusion())
      meet(at);
  }
  return first;
}

// Points all over a flat face and along its border.
static std::vector<gp_Pnt> spots(const TopoDS_Face &face) {
  std::vector<gp_Pnt> found;
  for (TopExp_Explorer ex(face, TopAbs_EDGE); ex.More(); ex.Next()) {
    const BRepAdaptor_Curve curve(TopoDS::Edge(ex.Current()));
    const double from = curve.FirstParameter(), to = curve.LastParameter();
    for (int i = 0; i <= 16; ++i)
      found.push_back(curve.Value(from + (to - from) * i / 16));
  }
  double u0, u1, v0, v1;
  BRepTools::UVBounds(face, u0, u1, v0, v1);
  const BRepAdaptor_Surface surface(face);
  for (int i = 1; i < 16; ++i)
    for (int j = 1; j < 16; ++j) {
      const gp_Pnt2d uv(u0 + (u1 - u0) * i / 16, v0 + (v1 - v0) * j / 16);
      if (BRepClass_FaceClassifier(face, uv, Precision::Confusion()).State() == TopAbs_IN)
        found.push_back(surface.Value(uv.X(), uv.Y()));
    }
  return found;
}

// A flat face swept along `way` until it meets the whole surface of `end`.
static TopoDS_Shape swept_to(const TopoDS_Face &base, const gp_Dir &way, const TopoDS_Face &end) {
  const BRepAdaptor_Surface face(end);
  const Surface side = side_of(end);
  require(side.type == GeomAbs_Plane || side.type == GeomAbs_Cylinder ||
              side.type == GeomAbs_Cone || side.type == GeomAbs_Sphere ||
              side.type == GeomAbs_Torus,
          "a face whose surface has no known form beyond it");
  double farthest = 0;
  for (const auto &p : spots(base)) {
    const auto at = ahead(face, side, gp_Lin(p, way));
    require(at.has_value(), "a line of the sweep does not meet the surface");
    farthest = std::max(farthest, *at);
  }
  // Well past the surface everywhere, so that a line that misses it reaches the far end.
  const double length = 2 * farthest + reach_of(base);
  BRepPrimAPI_MakePrism prism(base, gp_Vec(way) * length);
  double size = 0;
  const auto around = box(prism.Shape());
  const gp_Pnt low = around.CornerMin(), high = around.CornerMax();
  for (int i = 0; i < 8; ++i) {
    const gp_Pnt corner(i & 1 ? low.X() : high.X(), i & 2 ? low.Y() : high.Y(),
                        i & 4 ? low.Z() : high.Z());
    size = std::max(size, side.on.Distance(corner));
  }
  BRepAlgoAPI_Splitter op;
  op.SetArguments(list({prism.Shape()}));
  op.SetTools(list({spread_out(end, side, 1.1 * size)}));
  op.Build();
  made(op.IsDone() && solid(op.Shape()), "the sweep is not cut at the surface");
  // The piece that the sweep begins with.
  const auto is_in = [&](const TopoDS_Shape &piece, const TopoDS_Shape &cap) {
    auto pieces = op.Modified(cap);
    if (pieces.IsEmpty())
      pieces.Append(cap);
    const auto own = faces_of(piece);
    return std::any_of(pieces.begin(), pieces.end(),
                       [&](const TopoDS_Shape &one) { return own.Contains(one); });
  };
  TopoDS_Shape found;
  for (const auto &piece : solids(op.Shape()))
    if (is_in(piece, prism.FirstShape())) {
      require(found.IsNull(), "the sweep begins on the surface");
      found = piece;
    }
  made(!found.IsNull(), "nothing is left of the sweep");
  require(!is_in(found, prism.LastShape()), "a line of the sweep does not meet the surface");
  // Behind a part of a ring that a line only touches, the piece can go on to where others have
  // already ended.
  if (side.type == GeomAbs_Torus) {
    const gp_Pln start(BRepAdaptor_Surface(base).Plane());
    const auto faces = faces_of(found);
    for (int i = 1; i <= faces.Extent(); ++i) {
      if (BRepAdaptor_Surface(TopoDS::Face(faces(i))).GetType() != GeomAbs_Torus)
        continue;
      for (const auto &p : spots(TopoDS::Face(faces(i)))) {
        const gp_Vec normal(start.Axis().Direction());
        const double high = gp_Vec(start.Location(), p).Dot(normal) / gp_Vec(way).Dot(normal);
        const auto at = ahead(face, side, gp_Lin(p.Translated(gp_Vec(way) * -high), way));
        require(at && *at > high - 1e-6 * (1 + high),
                "a line of the sweep only touches the surface");
      }
    }
  }
  return found;
}

// The tool body of an extrusion up to a face of the body so far, at its own place or moved.
static TopoDS_Shape up_to_face(const TopoDS_Shape &body, const json &f, const gp_Trsf &place) {
  const bool here = place.Form() == gp_Identity;
  const auto faces = faces_of(body);
  const auto named = matched_faces(faces, here ? f.at("face") : moved(f.at("face"), place));
  require(named.size() == 1, "the selector names several faces");
  const auto end = TopoDS::Face(faces(*named.begin() + 1));
  TopoDS_Shape tool;
  for (const auto &profile : f.at("profiles")) {
    TopoDS_Shape base = sketch(profile, f.at("from"));
    gp_Dir way(point(profile.at("frame").at("z")).XYZ());
    if (!here) {
      base = placed(base, place);
      way.Transform(place);
    }
    const auto part = swept_to(TopoDS::Face(base), way, end);
    tool = tool.IsNull() ? part : BRepAlgoAPI_Fuse(tool, part).Shape();
  }
  require(!tool.IsNull(), "no tool");
  return tool;
}

// Sweeps.

static TopoDS_Wire course(const json &path) {
  require(path.is_array() && !path.empty(), "an empty path");
  BRepBuilderAPI_MakeWire wire;
  for (const auto &segment : path) {
    const auto from = point(segment.at("start")), to = point(segment.at("end"));
    if (segment.at("type") == "line")
      wire.Add(BRepBuilderAPI_MakeEdge(from, to).Edge());
    else {
      const auto centre = point(segment.at("center"));
      const gp_Ax2 axes(centre, unit(segment.at("normal")), gp_Dir(gp_Vec(centre, from)));
      wire.Add(BRepBuilderAPI_MakeEdge(gp_Circ(axes, centre.Distance(from)), from, to).Edge());
    }
    made(wire.IsDone(), "path construction failed");
  }
  return wire.Wire();
}

static TopoDS_Shape carried_along(const json &profile, const TopoDS_Wire &path) {
  const auto wires = outlines(profile);
  return less_holes(wires.size(), [&](size_t i) {
    // The class behind BRepOffsetAPI_MakePipeShell. That one takes a corner of less than 0.01 rad
    // for smooth, and has no setting for it.
    BRepFill_PipeShell op(path);
    op.Set(false);
    op.SetTransition(BRepFill_Right, 1e-9);
    // The profile stands at the start, wherever else the path comes near it.
    BRepTools_WireExplorer start(path);
    op.Add(wires[i], start.CurrentVertex(), false, false);
    made(op.Build(), "sweep failed");
    made(op.MakeSolid() && solid(op.Shape()), "the sweep is not closed");
    return op.Shape();
  });
}

// Lofts.

static TopoDS_Shape lofted(const json &sections) {
  require(sections.is_array() && sections.size() >= 2, "fewer than two sections");
  std::vector<std::vector<TopoDS_Wire>> loops;
  size_t most = 1;
  for (const auto &section : sections) {
    loops.push_back(section.contains("point") ? std::vector<TopoDS_Wire>() : outlines(section));
    most = std::max(most, loops.back().size());
  }
  return less_holes(most, [&](size_t i) {
    BRepOffsetAPI_ThruSections op(true, true);
    // The history says which segments match.
    op.CheckCompatibility(false);
    for (size_t s = 0; s < loops.size(); ++s)
      if (loops[s].empty())
        op.AddVertex(BRepBuilderAPI_MakeVertex(point(sections.at(s).at("point"))).Vertex());
      else {
        require(i < loops[s].size(), "sections with other numbers of holes");
        op.AddWire(loops[s][i]);
      }
    op.Build();
    made(op.IsDone() && solid(op.Shape()), "loft failed");
    return op.Shape();
  });
}

// Unequal chamfers.

// Whether a face is on the left of the outline that an edge is a part of. That stays the same all
// along the outline.
static bool on_left(const BRepFilletAPI_MakeChamfer &op, const TopoDS_Edge &edge,
                    const TopoDS_Face &face) {
  const int outline = op.Contour(edge), count = op.NbEdges(outline);
  bool forward = true;
  TopoDS_Vertex reached;
  for (int i = 1; i <= count; ++i) {
    const auto &now = op.Edge(outline, i);
    const auto first = TopExp::FirstVertex(now), last = TopExp::LastVertex(now);
    if (i > 1)
      forward = first.IsSame(reached);
    else if (count > 1) {
      const auto &next = op.Edge(outline, 2);
      forward = last.IsSame(TopExp::FirstVertex(next)) || last.IsSame(TopExp::LastVertex(next));
    }
    reached = forward ? last : first;
    if (now.IsSame(edge))
      break;
  }
  for (TopExp_Explorer ex(face, TopAbs_EDGE); ex.More(); ex.Next())
    if (ex.Current().IsSame(edge))
      return (ex.Current().Orientation() == TopAbs_FORWARD) == forward;
  throw std::runtime_error("an edge that is not at its face");
}

// Add the edges that a step names, each with its distance on the side that the step names.
static void add_unequal(BRepFilletAPI_MakeChamfer &op, const TopoDS_Shape &body,
                        const std::vector<Sharp> &edges, const std::set<size_t> &chosen,
                        const Step &step) {
  const json &f = *step.blend;
  const auto all = faces_of(body);
  const auto &selectors = f.at("faces");
  require(selectors.is_array() && !selectors.empty(), "no faces are named");
  std::set<size_t> named;
  for (const auto &selector : selectors)
    named.merge(matched_faces(all, step.place.Form() == gp_Identity ? selector
                                                                    : moved(selector, step.place)));
  const double distance = f.at("distance");
  require(distance > 0, "non-positive blend");
  for (const size_t i : chosen) {
    if (op.Contour(edges[i].edge))
      continue;
    // A named face beside any part of an outline says which side of all of it is meant.
    BRepFilletAPI_MakeChamfer whole(body);
    whole.Add(edges[i].edge);
    const int outline = whole.Contour(edges[i].edge);
    made(outline > 0, "edge cannot be blended");
    TopoDS_Edge edge;
    TopoDS_Face face;
    std::set<bool> sides;
    for (int k = 1; k <= whole.NbEdges(outline); ++k)
      for (const auto &part : edges)
        if (part.edge.IsSame(whole.Edge(outline, k)))
          for (const auto &beside : part.faces)
            if (named.count(all.FindIndex(beside) - 1)) {
              edge = part.edge;
              face = beside;
              sides.insert(on_left(whole, edge, face));
            }
    require(sides.size() == 1, sides.empty() ? "no named face beside an edge"
                                             : "named faces on both sides of an edge");
    if (f.contains("angle")) {
      const double angle = f.at("angle");
      require(angle > 0 && angle < M_PI, "invalid angle");
      op.AddDA(distance, angle, edge, face);
    } else {
      const double other = f.at("other");
      require(other > 0, "non-positive blend");
      op.Add(distance, other, edge, face);
    }
  }
}

// Drafts.

static TopoDS_Shape drafted(const TopoDS_Shape &body, const json &f) {
  const Faces b(body);
  const auto &plane = f.at("plane");
  const gp_Dir up = unit(plane.at("normal"));
  const gp_Pln level(point(plane.at("origin")), up);
  const double angle = f.at("angle");
  require(angle != 0 && std::abs(angle) < M_PI / 2, "invalid angle");
  // The walls that carry on smoothly from a named one go with it.
  Numbers walls;
  std::vector<int> next;
  for (const int i : named_faces(body, f.at("faces")))
    next.push_back(i);
  while (!next.empty()) {
    const int i = next.back();
    next.pop_back();
    if (!walls.insert(i).second)
      continue;
    const auto &side = b.side[i];
    if (side.type == GeomAbs_Plane)
      require(!side.out.IsParallel(up, 1e-9), "a face parallel to the plane");
    else
      require(side.type == GeomAbs_Cylinder && side.axis.Direction().IsParallel(up, 1e-9),
              "not a flat wall or an upright cylinder");
    for (const int m : b.at[i])
      if (b.meetings[m].smooth())
        next.push_back(b.meetings[m].across(i));
  }
  BRepOffsetAPI_DraftAngle op(body);
  for (const int i : walls) {
    op.Add(b.face[i], up, angle, level);
    made(op.AddDone(), "a wall cannot be tilted");
  }
  // The kernel passes over angles that it takes for none.
  made(op.ModifiedFaces().Extent() >= int(walls.size()), "a wall is not tilted");
  op.Build();
  made(op.IsDone(), "draft failed");
  made(solid(op.Shape()), "nothing is left");
  return op.Shape();
}
