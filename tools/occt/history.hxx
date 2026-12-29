// SPDX-License-Identifier: Apache-2.0
// Independent sketch replay for development diagnostics. No sketch repair or
// approximation. Unsupported or invalid constructions remain unclassified.
#include <BRepAdaptor_Curve.hxx>
#include <BRepBuilderAPI_MakeEdge.hxx>
#include <BRepBuilderAPI_MakeFace.hxx>
#include <BRepBuilderAPI_MakeVertex.hxx>
#include <BRepBuilderAPI_MakeWire.hxx>
#include <BRepBuilderAPI_Transform.hxx>
#include <BRepExtrema_DistShapeShape.hxx>
#include <BRepFilletAPI_MakeChamfer.hxx>
#include <BRepFilletAPI_MakeFillet.hxx>
#include <BRepLib.hxx>
#include <BRepOffsetAPI_MakeThickSolid.hxx>
#include <BRepPrimAPI_MakePrism.hxx>
#include <BRepPrimAPI_MakeRevol.hxx>
#include <BRepTools_ReShape.hxx>
#include <Precision.hxx>
#include <ShapeUpgrade_UnifySameDomain.hxx>
#include <TopTools_IndexedDataMapOfShapeListOfShape.hxx>
#include <TopTools_ListOfShape.hxx>
#include <TopoDS_Wire.hxx>
#include <gp_Circ.hxx>
#include <gp_Pln.hxx>
#include <optional>
#include <set>

static gp_Pnt point(const json &a) {
  require(a.is_array() && a.size() == 3, "expected triple");
  return gp_Pnt(a.at(0), a.at(1), a.at(2));
}

// The profile as a planar face, raised by an offset along its normal. OCCT
// turns an arc into a torus only when the arc's angle zero points straight away
// from the axis, so a revolution passes its axis.
static TopoDS_Face sketch(const json &placed, double offset,
                          const gp_Ax1 *axis = nullptr) {
  const auto &f = placed.at("frame");
  const gp_Vec u(point(f.at("x")).XYZ()), v(point(f.at("y")).XYZ()),
      n(point(f.at("z")).XYZ());
  require(std::abs(u.Magnitude() - 1) < 1e-9 &&
              std::abs(v.Magnitude() - 1) < 1e-9 &&
              std::abs(n.Magnitude() - 1) < 1e-9 && std::abs(u.Dot(v)) < 1e-9 &&
              (u.Crossed(v) - n).Magnitude() < 1e-9,
          "non-orthonormal frame");
  const auto base = point(f.at("origin")).Translated(n * offset);
  const auto to_world = [&](const json &p) {
    require(p.is_array() && p.size() == 2, "expected UV");
    return base.Translated(u * p.at(0).get<double>() +
                           v * p.at(1).get<double>());
  };
  const auto zero = [&](const gp_Pnt &centre, const gp_Vec &otherwise) {
    if (!axis)
      return gp_Dir(otherwise);
    const gp_Vec d(axis->Direction()), out(axis->Location(), centre);
    const gp_Vec away = out - d * out.Dot(d);
    return gp_Dir(away.Magnitude() > 1e-9 ? away : d.Crossed(n));
  };
  const auto wire = [&](const json &loop) {
    const auto &segs = loop.at("segments");
    require(!segs.empty(), "empty loop");
    BRepBuilderAPI_MakeWire builder;
    for (size_t i = 0; i < segs.size(); ++i) {
      const auto &s = segs.at(i);
      const auto &type = s.at("type");
      if (type == "circle") {
        require(segs.size() == 1 && s.at("radius").get<double>() > 0,
                "invalid circle");
        const auto c = to_world(s.at("center"));
        gp_Ax2 ax(c, gp_Dir(n), zero(c, u));
        auto edge = BRepBuilderAPI_MakeEdge(gp_Circ(ax, s.at("radius"))).Edge();
        if (!s.at("ccw").get<bool>())
          edge.Reverse();
        builder.Add(edge);
      } else {
        require(s.at("end") == segs.at((i + 1) % segs.size()).at("start"),
                "disconnected loop");
        const auto a = to_world(s.at("start")), b = to_world(s.at("end"));
        if (type == "line") {
          builder.Add(BRepBuilderAPI_MakeEdge(a, b).Edge());
        } else {
          require(type == "arc", "unsupported curve");
          const auto c = to_world(s.at("center"));
          double r = s.at("radius");
          require(r > 0 && std::abs(c.Distance(a) - r) < 1e-7 &&
                      std::abs(c.Distance(b) - r) < 1e-7 && a.Distance(b) > 0,
                  "invalid arc");
          // The radial start direction fixes angle zero. Reversing the
          // axis gives a clockwise arc, including sweeps greater than pi.
          gp_Ax2 ax(c, gp_Dir(s.at("ccw").get<bool>() ? n : -n),
                    zero(c, gp_Vec(c, a)));
          builder.Add(BRepBuilderAPI_MakeEdge(gp_Circ(ax, r), a, b).Edge());
        }
      }
      made(builder.IsDone(), "wire construction failed");
    }
    const auto w = builder.Wire();
    require(w.Closed(), "open profile");
    return w;
  };
  const auto &profile = placed.at("profile");
  BRepBuilderAPI_MakeFace face(gp_Pln(base, gp_Dir(n)),
                               wire(profile.at("outer")), false);
  for (const auto &hole : profile.at("holes"))
    face.Add(wire(hole));
  made(face.IsDone() && BRepCheck_Analyzer(face.Face()).IsValid(),
          "invalid profile");
  return face.Face();
}

static TopoDS_Shape prism(const json &placed, double bottom, double top) {
  require(top > bottom, "non-positive extent");
  const gp_Vec n(point(placed.at("frame").at("z")).XYZ());
  return BRepPrimAPI_MakePrism(sketch(placed, bottom), n * (top - bottom))
      .Shape();
}

// The profile turned about an axis in its own plane, from one angle to another.
static TopoDS_Shape turned(const json &placed, const json &feature) {
  const auto &axis = feature.at("axis");
  const gp_Ax1 line(point(axis.at("origin")),
                    gp_Dir(point(axis.at("direction")).XYZ()));
  const double from = feature.at("from"),
               angle = feature.at("to").get<double>() - from;
  require(angle > 0 && angle <= 2 * M_PI + 1e-12, "invalid angle");
  gp_Trsf start;
  start.SetRotation(line, from);
  const auto face =
      BRepBuilderAPI_Transform(sketch(placed, 0, &line), start, true).Shape();
  auto result = angle > 2 * M_PI - 1e-12
                    ? BRepPrimAPI_MakeRevol(face, line).Shape()
                    : BRepPrimAPI_MakeRevol(face, line, angle).Shape();
  for (TopExp_Explorer ex(result, TopAbs_SOLID); ex.More(); ex.Next()) {
    auto solid = TopoDS::Solid(ex.Current());
    made(BRepLib::OrientClosedSolid(solid), "open revolution");
    return solid;
  }
  throw Refused("empty revolution");
}

static TopoDS_Shape in_one(const TopoDS_Shape &shape, double turn) {
  ShapeUpgrade_UnifySameDomain join(shape, true, true, false);
  join.SetAngularTolerance(turn);
  join.Build();
  made(!join.Shape().IsNull(), "unification failed");
  // Joined pieces of a whole ring come out as a face without any edge, which has no mesh. It gets
  // the edges where its surface begins, as a ring that was made at once has them.
  BRepTools_ReShape whole;
  bool changed = false;
  for (TopExp_Explorer ex(join.Shape(), TopAbs_FACE); ex.More(); ex.Next()) {
    const auto face = TopoDS::Face(ex.Current());
    if (TopExp_Explorer(face, TopAbs_EDGE).More() ||
        BRepAdaptor_Surface(face).GetType() != GeomAbs_Torus)
      continue;
    BRepBuilderAPI_MakeFace ring(BRep_Tool::Surface(face), Precision::Confusion());
    made(ring.IsDone(), "unification failed");
    whole.Replace(face.Oriented(TopAbs_FORWARD), ring.Face());
    changed = true;
  }
  return changed ? whole.Apply(join.Shape()) : join.Shape();
}

// Whether the steps start from a finished part, which may come from a file.
static bool FINISHED = false;

// Join faces on one surface and edges on one curve, so that a selector sees the
// geometry and not where a Boolean happened to split it. In a part from a file
// a copy is given, and the result is checked. If only the original is good, the pieces stay apart.
static TopoDS_Shape unified(const TopoDS_Shape &shape, double turn = Precision::Angular()) {
  if (!FINISHED)
    return in_one(shape, turn);
  const auto good = [](const TopoDS_Shape &one) { return BRepCheck_Analyzer(one).IsValid(); };
  const auto whole = in_one(BRepBuilderAPI_Copy(shape, true, false).Shape(), turn);
  return good(whole) || !good(shape) ? whole : shape;
}

static gp_Dir outward(const TopoDS_Edge &edge, const TopoDS_Face &face) {
  double a, b;
  const auto curve = BRep_Tool::CurveOnSurface(edge, face, a, b);
  require(!curve.IsNull(), "edge without a parameter curve");
  const auto uv = curve->Value((a + b) / 2);
  gp_Pnt p;
  gp_Vec u, v;
  BRepAdaptor_Surface(face).D1(uv.X(), uv.Y(), p, u, v);
  auto n = u.Crossed(v);
  require(n.Magnitude() > 1e-12, "singular normal");
  if (face.Orientation() == TopAbs_REVERSED)
    n.Reverse();
  return gp_Dir(n);
}

struct Sharp {
  TopoDS_Edge edge;
  gp_Pnt centre;
  std::array<TopoDS_Face, 2> faces;
};

static gp_Pnt centroid(const TopoDS_Shape &shape, bool edge) {
  GProp_GProps props;
  if (edge)
    BRepGProp::LinearProperties(shape, props);
  else
    BRepGProp::SurfaceProperties(shape, props, 1e-9);
  return props.CentreOfMass();
}

// Every edge where two different faces meet at an angle of more than 0.1 rad at
// its middle. Seams and smooth joins have nothing to blend. Shallower joins are
// mostly tangent sketch curves whose coordinates were rounded.
static std::vector<Sharp> sharp_edges(const TopoDS_Shape &shape) {
  TopTools_IndexedDataMapOfShapeListOfShape map;
  TopExp::MapShapesAndAncestors(shape, TopAbs_EDGE, TopAbs_FACE, map);
  std::vector<Sharp> found;
  for (int i = 1; i <= map.Extent(); ++i) {
    const auto edge = TopoDS::Edge(map.FindKey(i));
    if (BRep_Tool::Degenerated(edge))
      continue;
    TopTools_IndexedMapOfShape faces;
    for (TopTools_ListOfShape::Iterator f(map(i)); f.More(); f.Next())
      faces.Add(f.Value());
    if (faces.Extent() == 1)
      continue;
    require(faces.Extent() == 2, "edge without two faces");
    const std::array<TopoDS_Face, 2> pair{TopoDS::Face(faces(1)),
                                          TopoDS::Face(faces(2))};
    if (outward(edge, pair[0]).Angle(outward(edge, pair[1])) > 0.1)
      found.push_back({edge, centroid(edge, true), pair});
  }
  return found;
}

static gp_Dir unit(const json &vector) {
  const gp_Vec v(point(vector).XYZ());
  require(std::abs(v.Magnitude() - 1) < 1e-9, "direction is not a unit vector");
  return gp_Dir(v);
}
static gp_Dir direction(const json &selector) {
  return unit(selector.at("direction"));
}

constexpr double NEAR = 1e-6; // mm

// Indices of those that reach farthest. Ties are kept or refused, never broken
// by the order in which this kernel stores a shape.
static std::set<size_t> farthest(const std::vector<double> &reach) {
  std::set<size_t> top;
  if (reach.empty())
    return top;
  const double best = *std::max_element(reach.begin(), reach.end());
  for (size_t i = 0; i < reach.size(); ++i) {
    const double behind = best - reach[i];
    require(behind <= NEAR || behind >= 100 * NEAR, "ambiguous selector");
    if (behind <= NEAR)
      top.insert(i);
  }
  return top;
}

static Bnd_Box box(const TopoDS_Shape &shape) {
  Bnd_Box around;
  BRepBndLib::Add(shape, around, false);
  return around;
}

// Whether a shape passes through a point. Most are ruled out by their box.
static bool passes(const TopoDS_Shape &shape, const gp_Pnt &p) {
  auto around = box(shape);
  around.Enlarge(NEAR);
  if (around.IsOut(p))
    return false;
  BRepExtrema_DistShapeShape gap(BRepBuilderAPI_MakeVertex(p).Vertex(), shape);
  require(gap.IsDone(), "distance failed");
  return gap.Value() <= NEAR;
}

static TopTools_IndexedMapOfShape faces_of(const TopoDS_Shape &shape) {
  TopTools_IndexedMapOfShape faces;
  TopExp::MapShapes(shape, TopAbs_FACE, faces);
  return faces;
}

// Indices of the faces whose centre lies farthest along a direction.
static std::set<size_t> outermost(const TopTools_IndexedMapOfShape &faces,
                                  const gp_Vec &d) {
  std::vector<double> reach;
  for (int i = 1; i <= faces.Extent(); ++i)
    reach.push_back(gp_Vec(centroid(faces(i), false).XYZ()).Dot(d));
  return farthest(reach);
}

// Indices of the faces a selector names.
static std::set<size_t> matched_faces(const TopTools_IndexedMapOfShape &faces,
                                      const json &selector) {
  std::set<size_t> found;
  if (selector.at("type") == "through") {
    const auto target = point(selector.at("point"));
    for (int i = 1; i <= faces.Extent(); ++i)
      if (passes(faces(i), target))
        found.insert(i - 1);
    require(found.size() <= 1, "ambiguous selector");
  } else
    found = outermost(faces, direction(selector));
  require(!found.empty(), "selector matches no face");
  return found;
}

// Indices of the edges a selector names.
static std::set<size_t> matched(const TopoDS_Shape &shape,
                                const std::vector<Sharp> &edges,
                                const json &selector) {
  const std::string type = selector.at("type");
  std::set<size_t> found;
  if (type == "all") {
    for (size_t i = 0; i < edges.size(); ++i)
      found.insert(i);
  } else if (type == "through") {
    const auto target = point(selector.at("point"));
    for (size_t i = 0; i < edges.size(); ++i)
      if (passes(edges[i].edge, target))
        found.insert(i);
    require(found.size() <= 1, "ambiguous edge selector");
  } else if (type == "nearest") {
    const auto target = point(selector.at("point"));
    std::vector<double> reach;
    for (const auto &e : edges)
      reach.push_back(-e.centre.Distance(target));
    found = farthest(reach);
    require(found.size() <= 1, "ambiguous edge selector");
  } else if (type == "parallel") {
    const auto d = direction(selector);
    for (size_t i = 0; i < edges.size(); ++i) {
      BRepAdaptor_Curve c(edges[i].edge);
      if (c.GetType() == GeomAbs_Line &&
          c.Line().Direction().IsParallel(d, 1e-6))
        found.insert(i);
    }
  } else if (type == "extreme") {
    const gp_Vec d(direction(selector));
    std::vector<double> reach;
    for (const auto &e : edges)
      reach.push_back(gp_Vec(e.centre.XYZ()).Dot(d));
    found = farthest(reach);
  } else if (type == "face") {
    const auto faces = faces_of(shape);
    for (const size_t f : outermost(faces, direction(selector)))
      for (size_t i = 0; i < edges.size(); ++i)
        for (const auto &side : edges[i].faces)
          if (side.IsSame(faces(f + 1)))
            found.insert(i);
  }
  require(!found.empty(), "selector matches no edge");
  return found;
}

// A feature that is carried out on the body so far, at its own place or moved:
// a finished tool body that is joined or cut, or a blend.
struct Step {
  TopoDS_Shape tool;
  bool cut = false;
  const json *blend = nullptr;
  // An extrusion up to a face. Its tool is only known once it is there.
  const json *to_face = nullptr;
  gp_Trsf place;
  // What it can change: the box of the tool, or of all that a blend made.
  Bnd_Box reach;
};

static json moved(const json &selector, const gp_Trsf &place) {
  const auto p = point(selector.at("point")).Transformed(place);
  return {{"type", "through"}, {"point", {p.X(), p.Y(), p.Z()}}};
}

// Those of shapes.hxx.
static void add_unequal(BRepFilletAPI_MakeChamfer &op, const TopoDS_Shape &body,
                        const std::vector<Sharp> &edges, const std::set<size_t> &chosen,
                        const Step &step);
static TopoDS_Shape up_to_face(const TopoDS_Shape &body, const json &f, const gp_Trsf &place);

// Whether the material fills less than half a turn around an edge.
static bool convex(const Sharp &sharp) {
  BRepAdaptor_Curve curve(sharp.edge);
  gp_Pnt p;
  gp_Vec along;
  curve.D1((curve.FirstParameter() + curve.LastParameter()) / 2, p, along);
  for (TopExp_Explorer e(sharp.faces[1], TopAbs_EDGE); e.More(); e.Next())
    if (e.Current().IsSame(sharp.edge) && e.Current().Orientation() == TopAbs_REVERSED)
      along.Reverse();
  // From outside, a face lies to the left of its edges.
  const gp_Vec into = gp_Vec(outward(sharp.edge, sharp.faces[1])).Crossed(along);
  return into * gp_Vec(outward(sharp.edge, sharp.faces[0])) < 0;
}

// The edges that a fillet rounds in a step before the others: the protocol has that for each named
// edge that is the only convex one, or the only hollow one, of three at a corner where another one
// is named as well. The set of named edges gets those that carry on from them.
static std::set<size_t> alone(const std::vector<Sharp> &edges, std::set<size_t> &chosen) {
  struct End {
    size_t edge;
    gp_Dir into;
  };
  TopTools_IndexedMapOfShape corners;
  std::map<int, std::vector<End>> ends;
  std::vector<std::array<int, 2>> at;
  for (size_t i = 0; i < edges.size(); ++i) {
    BRepAdaptor_Curve curve(edges[i].edge);
    gp_Pnt p;
    gp_Vec first, last;
    curve.D1(curve.FirstParameter(), p, first);
    curve.D1(curve.LastParameter(), p, last);
    at.push_back({corners.Add(TopExp::FirstVertex(edges[i].edge)),
                  corners.Add(TopExp::LastVertex(edges[i].edge))});
    ends[at[i][0]].push_back({i, first});
    ends[at[i][1]].push_back({i, last.Reversed()});
  }
  std::vector<size_t> todo(chosen.begin(), chosen.end());
  while (!todo.empty()) {
    const size_t i = todo.back();
    todo.pop_back();
    for (const int corner : at[i])
      for (const auto &mine : ends[corner])
        for (const auto &other : ends[corner])
          if (mine.edge == i && other.edge != i && mine.into.Angle(other.into.Reversed()) <= 0.1 &&
              chosen.insert(other.edge).second)
            todo.push_back(other.edge);
  }
  std::set<size_t> found;
  for (const auto &[corner, here] : ends) {
    if (here.size() != 3 || std::count_if(here.begin(), here.end(), [&](const End &end) {
                              return chosen.count(end.edge);
                            }) < 2)
      continue;
    std::vector<bool> kinds;
    for (const auto &end : here)
      kinds.push_back(convex(edges[end.edge]));
    for (size_t k = 0; k < 3; ++k)
      if (kinds[k] != kinds[(k + 1) % 3] && kinds[k] != kinds[(k + 2) % 3] &&
          chosen.count(here[k].edge))
        found.insert(here[k].edge);
  }
  return found;
}

// Blend these edges, some for each step, all at once, and note what each step reached.
static TopoDS_Shape at_once(const TopoDS_Shape &body, const std::vector<Step *> &steps,
                            const std::vector<Sharp> &edges,
                            const std::vector<std::set<size_t>> &chosen) {
  const auto equal = [&](auto &op, const char *size) {
    for (size_t s = 0; s < steps.size(); ++s) {
      const double by = steps[s]->blend->at(size);
      require(by > 0, "non-positive blend");
      for (const size_t i : chosen[s])
        if (!op.Contour(edges[i].edge))
          op.Add(by, edges[i].edge);
    }
  };
  const auto run = [&](auto &op) {
    for (const auto &some : chosen)
      for (const size_t i : some)
        made(op.Contour(edges[i].edge) > 0, "edge cannot be blended");
    op.Build();
    made(op.IsDone(), "blend failed");
    const TopoDS_Shape result = op.Shape();
    for (size_t s = 0; s < steps.size(); ++s) {
      std::set<int> contours;
      for (const size_t i : chosen[s])
        contours.insert(op.Contour(edges[i].edge));
      for (const int c : contours)
        for (int e = 1; e <= op.NbEdges(c); ++e) {
          const auto edge = op.Edge(c, e);
          steps[s]->reach.Add(box(edge));
          for (const TopoDS_Shape &from :
               {TopoDS_Shape(edge), TopoDS_Shape(TopExp::FirstVertex(edge)),
                TopoDS_Shape(TopExp::LastVertex(edge))})
            for (TopTools_ListOfShape::Iterator f(op.Generated(from)); f.More();
                 f.Next())
              steps[s]->reach.Add(box(f.Value()));
        }
    }
    return result;
  };
  const auto &type = steps[0]->blend->at("type");
  if (type == "fillet") {
    BRepFilletAPI_MakeFillet op(body);
    equal(op, "radius");
    return run(op);
  }
  BRepFilletAPI_MakeChamfer op(body);
  if (type == "chamfer")
    equal(op, "distance");
  else
    for (size_t s = 0; s < steps.size(); ++s)
      add_unequal(op, body, edges, chosen[s], *steps[s]);
  return run(op);
}

// The same, but fillets go over the corners in the order that the protocol gives.
static TopoDS_Shape in_order(const TopoDS_Shape &body, const std::vector<Step *> &steps,
                             const std::vector<Sharp> &edges,
                             std::vector<std::set<size_t>> chosen) {
  std::vector<std::set<size_t>> first;
  for (auto &some : chosen)
    first.push_back(alone(edges, some));
  if (std::all_of(first.begin(), first.end(), [](const auto &some) { return some.empty(); }))
    return at_once(body, steps, edges, chosen);
  for (auto some : first)
    require(alone(edges, some).empty(), "edges at a corner have no order");
  // The others are found again on what the first ones leave.
  const auto half = unified(at_once(body, steps, edges, first));
  const auto left = sharp_edges(half);
  std::vector<std::set<size_t>> others(steps.size());
  for (size_t s = 0; s < steps.size(); ++s)
    for (const size_t i : chosen[s]) {
      if (first[s].count(i))
        continue;
      bool found = false;
      for (size_t k = 0; k < left.size(); ++k) {
        BRepAdaptor_Curve curve(left[k].edge);
        if (passes(edges[i].edge, curve.Value((curve.FirstParameter() + curve.LastParameter()) / 2)))
          found = others[s].insert(k).first != others[s].end();
      }
      made(found, "nothing is left of an edge");
    }
  const bool more = std::any_of(others.begin(), others.end(), [](const auto &some) { return !some.empty(); });
  return more ? in_order(half, steps, left, others) : half;
}

// Blend the edges that some steps name.
static TopoDS_Shape blended(const TopoDS_Shape &body, const std::vector<Step *> &steps) {
  const auto edges = sharp_edges(body);
  std::vector<std::set<size_t>> chosen;
  for (Step *step : steps) {
    const auto &selectors = step->blend->at("edges");
    require(!selectors.empty(), "no edges are selected");
    std::set<size_t> found;
    for (const auto &selector : selectors)
      found.merge(matched(body, edges,
                          step->place.Form() == gp_Identity
                              ? selector
                              : moved(selector, step->place)));
    step->reach = Bnd_Box();
    chosen.push_back(found);
  }
  return steps[0]->blend->at("type") == "fillet" ? in_order(body, steps, edges, chosen)
                                                 : at_once(body, steps, edges, chosen);
}

template <class Operation>
static TopoDS_Shape combined(const TopoDS_Shape &body,
                             const TopTools_ListOfShape &tools) {
  Operation op;
  TopTools_ListOfShape bodies;
  bodies.Append(body);
  op.SetArguments(bodies);
  op.SetTools(tools);
  op.Build(watched());
  go_on();
  const TopoDS_Shape result = op.Shape();
  made(solid(result), "nothing is left");
  return result;
}

// Carry out steps of one kind, all at once.
static TopoDS_Shape carried_out(const TopoDS_Shape &body,
                                const std::vector<Step *> &steps) {
  go_on();
  if (steps[0]->blend)
    return unified(blended(body, steps));
  TopTools_ListOfShape tools;
  for (const Step *step : steps)
    tools.Append(step->to_face ? up_to_face(body, *step->to_face, step->place) : step->tool);
  return unified(steps[0]->cut ? combined<BRepAlgoAPI_Cut>(body, tools)
                               : combined<BRepAlgoAPI_Fuse>(body, tools));
}

// The tools of the extrusions up to a face, when the body as it is now tells them all. A step can
// change which face is at a point, or where it ends, only when it reaches that point.
static bool settled(const TopoDS_Shape &body, std::vector<Step> &steps) {
  Bnd_Box changed;
  for (auto &step : steps) {
    if (step.to_face) {
      const auto &face = step.to_face->at("face");
      if (!changed.IsVoid() && !changed.IsOut(point(face.at("point")).Transformed(step.place)))
        return false;
      try {
        step.tool = up_to_face(body, *step.to_face, step.place);
      } catch (const Standard_Failure &) {
        return false;
      } catch (const std::runtime_error &) {
        return false;
      }
      step.to_face = nullptr;
      step.reach = box(step.tool);
      step.reach.Enlarge(1e-3);
    }
    changed.Add(step.reach);
  }
  return true;
}

static double volume(const TopoDS_Shape &shape) {
  GProp_GProps props;
  BRepGProp::VolumeProperties(shape, props);
  return props.Mass();
}

static double area(const TopoDS_Shape &shape) {
  GProp_GProps props;
  BRepGProp::SurfaceProperties(shape, props);
  return props.Mass();
}

// Put steps that do not touch each other together, in an order that gives the
// same body as one after the other. A step may move before those that it is
// clear of, and joins, or cuts, go in any order among themselves.
static std::vector<std::vector<Step *>> together(std::vector<Step> &steps) {
  std::vector<std::vector<Step *>> groups;
  for (auto &step : steps) {
    const auto clear = [&](const std::vector<Step *> &group) {
      return std::all_of(group.begin(), group.end(), [&](const Step *other) {
        return other->reach.IsOut(step.reach);
      });
    };
    size_t best = groups.size();
    for (size_t g = groups.size(); g-- > 0;) {
      const Step &other = *groups[g][0];
      const bool tools = !step.blend && !other.blend && step.cut == other.cut;
      if (!tools && !clear(groups[g]))
        break;
      if (tools || (step.blend && other.blend &&
                    step.blend->at("type") == other.blend->at("type")))
        best = g;
    }
    if (best == groups.size())
      groups.emplace_back();
    groups[best].push_back(&step);
  }
  return groups;
}

// All steps in few operations, or nothing if that may differ from one by one.
static std::optional<TopoDS_Shape> at_once(TopoDS_Shape body,
                                           std::vector<Step> steps) {
  if (!settled(body, steps))
    return {};
  const auto groups = together(steps);
  if (groups.size() > 1) {
    // A cut that leaves nothing is refused, whatever a later step adds.
    double left = volume(body);
    for (const auto &step : steps)
      if (step.cut)
        left -= volume(step.tool);
    if (left <= 0)
      return {};
  }
  try {
    for (const auto &group : groups) {
      std::vector<Bnd_Box> expected;
      for (const Step *step : group)
        expected.push_back(step->reach);
      body = carried_out(body, group);
      // A blend runs on along an edge that is longer here than at the original.
      if (steps.size() > 1 && group[0]->blend)
        for (size_t i = 0; i < group.size(); ++i) {
          const auto a = expected[i].CornerMin(), b = expected[i].CornerMax(),
                     c = group[i]->reach.CornerMin(),
                     d = group[i]->reach.CornerMax();
          for (int k = 1; k <= 3; ++k)
            if (c.Coord(k) < a.Coord(k) || d.Coord(k) > b.Coord(k))
              return {};
        }
    }
  } catch (const Standard_Failure &) {
    return {};
  } catch (const std::runtime_error &) {
    return {};
  }
  return body;
}

// The moves that a pattern or a mirror makes, without the original.
static std::vector<gp_Trsf> moves(const json &f) {
  std::vector<gp_Trsf> found;
  const auto counted = [](const json &row) {
    const auto &count = row.at("count");
    require(count.is_number_integer() && count.get<long long>() >= 1,
            "invalid count");
    return count.get<long long>();
  };
  const auto &type = f.at("type");
  if (type == "linear_pattern") {
    const auto &along = f.at("along");
    require(along.is_array() && (along.size() == 1 || along.size() == 2),
            "expected one or two directions");
    std::array<gp_Vec, 2> steps;
    std::array<long long, 2> counts{1, 1};
    for (size_t k = 0; k < along.size(); ++k) {
      steps[k] = gp_Vec(point(along.at(k).at("step")).XYZ());
      require(steps[k].Magnitude() > 0, "a step of no length");
      counts[k] = counted(along.at(k));
    }
    require(along.size() == 1 ||
                steps[0].Crossed(steps[1]).Magnitude() >
                    1e-9 * steps[0].Magnitude() * steps[1].Magnitude(),
            "parallel steps");
    for (long long j = 0; j < counts[1]; ++j)
      for (long long i = 0; i < counts[0]; ++i)
        if (i || j) {
          found.emplace_back();
          found.back().SetTranslation(steps[0] * double(i) +
                                      steps[1] * double(j));
        }
  } else if (type == "circular_pattern") {
    const auto &axis = f.at("axis");
    const gp_Ax1 line(point(axis.at("origin")), direction(axis));
    const double angle = f.at("angle");
    const auto count = counted(f);
    require(angle != 0 && std::abs(angle) * (count - 1) < 2 * M_PI,
            "invalid angle");
    for (long long i = 1; i < count; ++i) {
      found.emplace_back();
      found.back().SetRotation(line, i * angle);
    }
  } else {
    const auto &plane = f.at("plane");
    found.emplace_back();
    found.back().SetMirror(
        gp_Ax2(point(plane.at("origin")), unit(plane.at("normal"))));
  }
  return found;
}

static TopoDS_Shape placed(const TopoDS_Shape &shape, const gp_Trsf &place) {
  return BRepBuilderAPI_Transform(shape, place, true).Shape();
}

// What a copy of each feature would do. Nothing, if it cannot be copied.
using Done = std::vector<std::optional<std::vector<Step>>>;

// What the copies of some features do, copy by copy and in the order of the
// history.
static std::vector<Step> copies(const json &f, const json &features,
                                size_t before, const Done &done) {
  const auto &names = f.at("of").at("names");
  require(names.is_array() && !names.empty(), "no features are named");
  std::set<size_t> chosen;
  for (const auto &name : names) {
    std::vector<size_t> found;
    for (size_t i = 0; i < before; ++i)
      if (features.at(i).value("name", json()) == name)
        found.push_back(i);
    require(found.size() == 1, "a name that no earlier feature has alone");
    require(done[found[0]].has_value(), "a feature that cannot be copied");
    require(chosen.insert(found[0]).second, "a feature is named twice");
  }
  std::vector<Step> result;
  for (const auto &move : moves(f))
    for (const size_t i : chosen)
      for (const auto &one : *done[i]) {
        Step copy = one;
        copy.place = move * one.place;
        if (one.blend)
          copy.reach = one.reach.Transformed(move);
        else if (!one.to_face) {
          copy.tool = placed(one.tool, move);
          copy.reach = box(copy.tool);
        }
        // Room for rounding, and so that steps which touch are not clear.
        copy.reach.Enlarge(1e-3);
        result.push_back(copy);
      }
  return result;
}

static std::string why(BRepOffset_Error error, const std::string &what) {
  switch (error) {
  case BRepOffset_BadNormalsOnGeometry:
    return what + " failed: a surface has no normal somewhere";
  case BRepOffset_C0Geometry:
    return what + " failed: a surface has a kink";
  case BRepOffset_NullOffset:
    return what + " failed: too small an offset";
  case BRepOffset_NotConnectedShell:
    return what + " failed: the boundary is in several pieces";
  case BRepOffset_CannotTrimEdges:
    return what + " failed: cannot trim edges";
  case BRepOffset_CannotFuseVertices:
    return what + " failed: cannot fuse vertices";
  case BRepOffset_CannotExtentEdge:
    return what + " failed: cannot extend an edge";
  default:
    return what + " failed";
  }
}

static int shells(const TopoDS_Shape &shape) {
  TopTools_IndexedMapOfShape found;
  TopExp::MapShapes(shape, TopAbs_SHELL, found);
  return found.Extent();
}

// Joins by intersection carry the copies of the faces on until they meet. Only
// with the copies of all faces in sight does the kernel let one be left out.
static TopoDS_Shape hollowed(const TopoDS_Shape &body,
                             const TopTools_ListOfShape &open,
                             double thickness) {
  BRepOffsetAPI_MakeThickSolid op;
  op.MakeThickSolidByJoin(body, open, -thickness, Precision::Confusion(),
                          BRepOffset_Skin, true, false, GeomAbs_Intersection);
  made(op.IsDone(), why(op.MakeOffset().Error(), "shell").c_str());
  TopoDS_Shape result = op.Shape();
  made(solid(result), "nothing is hollow");
  if (open.IsEmpty()) {
    // With no open face the kernel gives the hollow, not the wall around it. In
    // the body it adds a shell, however small it is. No ball in it is wider than
    // six times its volume by its area, so a flat one is nothing.
    made(6 * volume(result) > area(result) * Precision::Confusion(),
         "nothing is hollow");
    TopTools_ListOfShape hollow;
    hollow.Append(result);
    result = combined<BRepAlgoAPI_Cut>(body, hollow);
    made(shells(result) > shells(body), "nothing is hollow");
    return result;
  }
  made(volume(result) < volume(body) * (1 - 1e-12), "nothing is hollow");
  return result;
}

// Whether a solid certainly has no room for a hollow: along one of the axes of
// its faces it is no wider than the walls that every line in it ends at.
static bool no_room(const TopoDS_Shape &body, const TopTools_ListOfShape &open,
                    double thickness) {
  // There is a wall at each end, unless a line can leave through an open face.
  const auto walls = [&](const gp_Dir &way) {
    bool ahead = true, behind = true;
    for (const auto &face : open) {
      const BRepAdaptor_Surface s(TopoDS::Face(face));
      if (s.GetType() == GeomAbs_Plane) {
        gp_Dir out = s.Plane().XAxis().Direction();
        out.Cross(s.Plane().YAxis().Direction());
        if (face.Orientation() == TopAbs_REVERSED)
          out.Reverse();
        ahead = ahead && out.Dot(way) < 1e-9;
        behind = behind && out.Dot(way) > -1e-9;
      } else if (s.GetType() != GeomAbs_Cylinder ||
                 !s.Cylinder().Axis().Direction().IsParallel(way, 1e-9))
        return 0;
    }
    return int(ahead) + int(behind);
  };
  const auto faces = faces_of(body);
  for (int i = 1; i <= faces.Extent(); ++i) {
    const BRepAdaptor_Surface s(TopoDS::Face(faces(i)));
    gp_Ax3 axes;
    if (s.GetType() == GeomAbs_Plane)
      axes = s.Plane().Position();
    else if (s.GetType() == GeomAbs_Cylinder)
      axes = s.Cylinder().Position();
    else if (s.GetType() == GeomAbs_Cone)
      axes = s.Cone().Position();
    else if (s.GetType() == GeomAbs_Sphere)
      axes = s.Sphere().Position();
    else if (s.GetType() == GeomAbs_Torus)
      axes = s.Torus().Position();
    else
      continue;
    gp_Trsf upright;
    upright.SetTransformation(axes);
    Bnd_Box around;
    BRepBndLib::AddOptimal(body.Moved(upright), around, false, false);
    const gp_XYZ size = around.CornerMax().XYZ() - around.CornerMin().XYZ();
    const gp_Dir ways[] = {axes.XDirection(), axes.YDirection(),
                           axes.Direction()};
    for (int k = 0; k < 3; ++k)
      if (size.Coord(k + 1) <=
          walls(ways[k]) * thickness + Precision::Confusion())
        return true;
  }
  return false;
}

static TopoDS_Shape shelled(const TopoDS_Shape &body, const json &f) {
  const double thickness = f.at("thickness");
  require(thickness > 0, "non-positive thickness");
  const auto faces = faces_of(body);
  std::set<size_t> open;
  for (const auto &selector : f.at("open")) {
    auto found = matched_faces(faces, selector);
    open.merge(found);
  }
  require(open.size() < size_t(faces.Extent()), "every face is open");
  // The kernel takes one solid at a time, and has no answer for one without a
  // hollow. Such a piece stays solid. If there is no other, the kernel says so.
  TopTools_IndexedMapOfShape pieces;
  TopExp::MapShapes(body, TopAbs_SOLID, pieces);
  std::vector<TopTools_ListOfShape> gone(pieces.Extent());
  std::vector<bool> filled(pieces.Extent());
  for (int n = 0; n < pieces.Extent(); ++n) {
    const auto own = faces_of(pieces(n + 1));
    for (const size_t i : open)
      if (own.Contains(faces(i + 1)))
        gone[n].Append(faces(i + 1));
    filled[n] =
        pieces.Extent() > 1 && no_room(pieces(n + 1), gone[n], thickness);
  }
  const bool any = std::count(filled.begin(), filled.end(), false) > 0;
  TopoDS_Compound result;
  BRep_Builder builder;
  builder.MakeCompound(result);
  for (int n = 0; n < pieces.Extent(); ++n)
    builder.Add(result, any && filled[n]
                            ? pieces(n + 1)
                            : hollowed(pieces(n + 1), gone[n], thickness));
  return result;
}

#include "edits.hxx"
#include "shapes.hxx"

// The features of a history, carried out on a part, or from nothing.
static TopoDS_Shape replay_sketches(const json &h, TopoDS_Shape result = TopoDS_Shape()) {
  const bool second = h.at("format") != "lupabench.history/1";
  const auto &features = h.at("features");
  Done done(features.size());
  FINISHED = !result.IsNull();
  for (size_t n = 0; n < features.size(); ++n) {
    const auto &f = features.at(n);
    const std::string type = f.at("type");
    const char *const before = STAGE;
    go_on();
    if (SHAPES.count(type))
      STAGE = SHAPES.find(type)->c_str();
    if (type == "fillet" || type == "chamfer" || type == "unequal_chamfer") {
      require(!result.IsNull(), "missing initial body");
      Step step;
      step.blend = &f;
      result = carried_out(result, {&step});
      // Another selector could name others at a copy.
      const auto by_point = [&](const char *what) {
        return !f.contains(what) ||
               std::all_of(f.at(what).begin(), f.at(what).end(),
                           [](const json &s) { return s.at("type") == "through"; });
      };
      if (by_point("edges") && by_point("faces"))
        done[n] = std::vector<Step>{step};
      STAGE = before;
      continue;
    }
    if (type == "draft") {
      require(!result.IsNull(), "missing initial body");
      result = unified(drafted(result, f));
      STAGE = before;
      continue;
    }
    if (type == "shell") {
      require(!result.IsNull(), "missing initial body");
      result = unified(shelled(result, f));
      continue;
    }
    if (EDITS.count(type)) {
      require(!result.IsNull(), "missing initial body");
      STAGE = EDITS.find(type)->c_str();
      result = edited(result, f);
      STAGE = before;
      continue;
    }
    if (type == "linear_pattern" || type == "circular_pattern" ||
        type == "mirror") {
      require(!result.IsNull(), "missing initial body");
      if (f.at("of").at("type") == "body") {
        TopTools_ListOfShape bodies;
        for (const auto &move : moves(f))
          bodies.Append(placed(result, move));
        if (!bodies.IsEmpty())
          result = unified(combined<BRepAlgoAPI_Fuse>(result, bodies));
        continue;
      }
      auto steps = copies(f, features, n, done);
      done[n] = steps;
      if (const auto quick = at_once(result, steps))
        result = *quick;
      else
        for (auto &step : steps)
          result = carried_out(result, {&step});
      continue;
    }
    require(type == "extrude" || type == "revolve" || SHAPES.count(type), "malformed feature");
    TopoDS_Shape tool;
    if (type == "extrude_to_face") {
      require(!result.IsNull(), "missing initial body");
      tool = up_to_face(result, f, gp_Trsf());
    } else if (type == "loft")
      tool = lofted(f.at("sections"));
    else {
      const auto path = type == "sweep" ? course(f.at("path")) : TopoDS_Wire();
      for (const auto &profile : f.at("profiles")) {
        auto part = type == "extrude"   ? prism(profile, f.at("from"), f.at("to"))
                    : type == "revolve" ? turned(profile, f)
                                        : carried_along(profile, path);
        if (tool.IsNull())
          tool = part;
        else
          tool = BRepAlgoAPI_Fuse(tool, part).Shape();
      }
    }
    require(!tool.IsNull(), "no tool");
    const auto &op = f.at("operation");
    if (op != "intersect") {
      Step step;
      step.tool = tool;
      step.cut = op == "cut";
      if (type == "extrude_to_face")
        step.to_face = &f;
      // Another selector could name another face at a copy.
      if (!step.to_face || f.at("face").at("type") == "through")
        done[n] = std::vector<Step>{step};
    }
    if (result.IsNull()) {
      require(op == "new" || op == "join", "missing initial body");
      result = tool;
    } else if (op == "new" || op == "join")
      result = BRepAlgoAPI_Fuse(result, tool, watched()).Shape();
    else if (op == "cut")
      result = BRepAlgoAPI_Cut(result, tool, watched()).Shape();
    else if (op == "intersect")
      result = BRepAlgoAPI_Common(result, tool, watched()).Shape();
    else
      throw std::runtime_error("unknown operation");
    go_on();
    made(solid(result), "nothing is left");
    if (second)
      result = unified(result);
    STAGE = before;
  }
  require(!result.IsNull(), "empty history");
  return result;
}
