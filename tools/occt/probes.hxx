// SPDX-License-Identifier: Apache-2.0
// Optional capability fixtures. Only compiled into the separate probe binary.
#include <BRepBuilderAPI_MakePolygon.hxx>
#include <BRepOffsetAPI_MakePipe.hxx>
#include <BRepOffsetAPI_MakeThickSolid.hxx>
#include <BRepOffsetAPI_ThruSections.hxx>
#include <BRep_Builder.hxx>
#include <TopoDS_Compound.hxx>

// Edges are identified by their two unordered endpoints, planar faces by
// centroid and outward normal. Never break a tie with a kernel index.
static TopoDS_Shape select_geometry(const TopoDS_Shape &shape,
                                    const json &selector, bool edge) {
  TopTools_IndexedMapOfShape candidates;
  TopExp::MapShapes(shape, edge ? TopAbs_EDGE : TopAbs_FACE, candidates);
  TopoDS_Shape selected;
  constexpr double tol = 1e-7; // mm for positions, radians for directions
  for (int i = 1; i <= candidates.Extent(); ++i) {
    const auto &item = candidates(i);
    if (edge) {
      BRepAdaptor_Curve c(TopoDS::Edge(item));
      if (c.GetType() != GeomAbs_Line)
        continue;
      const auto x = c.Value(c.FirstParameter()),
                 y = c.Value(c.LastParameter());
      const auto a = point(selector.at("start")), b = point(selector.at("end"));
      if (!((x.Distance(a) <= tol && y.Distance(b) <= tol) ||
            (x.Distance(b) <= tol && y.Distance(a) <= tol)))
        continue;
    } else {
      auto f = TopoDS::Face(item);
      BRepAdaptor_Surface s(f);
      if (s.GetType() != GeomAbs_Plane)
        continue;
      auto normal = s.Plane().Axis().Direction();
      if (f.Orientation() == TopAbs_REVERSED)
        normal.Reverse();
      GProp_GProps props;
      BRepGProp::SurfaceProperties(f, props);
      if (props.CentreOfMass().Distance(point(selector.at("centroid"))) > tol ||
          normal.Angle(gp_Dir(point(selector.at("normal")).XYZ())) > tol)
        continue;
    }
    require(selected.IsNull(), "ambiguous selector");
    selected = item;
  }
  require(!selected.IsNull(), "unmatched selector");
  return selected;
}

static TopoDS_Wire circle_at(double z, double r) {
  gp_Circ c(gp_Ax2(gp_Pnt(0, 0, z), gp_Dir(0, 0, 1)), r);
  return BRepBuilderAPI_MakeWire(BRepBuilderAPI_MakeEdge(c).Edge()).Wire();
}

static TopoDS_Shape probe(const json &history) {
  require(history.at("format") == "lupabench.history/1" &&
              history.at("features").size() == 1,
          "expected one capability fixture");
  const auto &f = history.at("features").at(0);
  require(f.at("fixture") == "lupabench.probe/1", "unknown fixture");
  std::string kind = f.at("type");
  double h = f.at("height");
  require(h > 0, "nonpositive height");
  if (kind == "revolve") {
    double r = f.at("radius"), t = f.at("inner_radius");
    require(0 < t && t < r, "invalid radii");
    BRepBuilderAPI_MakePolygon p(gp_Pnt(t, 0, 0), gp_Pnt(r, 0, 0),
                                 gp_Pnt(r, 0, h), gp_Pnt(t, 0, h), true);
    return BRepPrimAPI_MakeRevol(BRepBuilderAPI_MakeFace(p.Wire()).Face(),
                                 gp_Ax1(gp::Origin(), gp::DZ()))
        .Shape();
  }
  if (kind == "sweep") {
    auto path =
        BRepBuilderAPI_MakeWire(
            BRepBuilderAPI_MakeEdge(gp::Origin(), gp_Pnt(0, 0, h)).Edge())
            .Wire();
    return BRepOffsetAPI_MakePipe(
               path,
               BRepBuilderAPI_MakeFace(circle_at(0, f.at("radius"))).Face())
        .Shape();
  }
  if (kind == "loft") {
    BRepOffsetAPI_ThruSections loft(true, true);
    loft.AddWire(circle_at(0, f.at("radius")));
    loft.AddWire(circle_at(h, f.at("top_radius")));
    loft.Build();
    require(loft.IsDone(), "loft failed");
    return loft.Shape();
  }
  double w = f.at("width"), d = f.at("depth");
  auto box = BRepPrimAPI_MakeBox(w, d, h).Shape();
  if (kind == "assembly") {
    gp_Trsf transform;
    transform.SetTranslation(gp_Vec(point(f.at("translation")).XYZ()));
    BRep_Builder b;
    TopoDS_Compound parts;
    b.MakeCompound(parts);
    b.Add(parts, box);
    b.Add(parts, BRepBuilderAPI_Transform(box, transform).Shape());
    return parts;
  }
  const auto &target = f.at("selector");
  if (kind == "fillet" || kind == "chamfer") {
    auto edge = TopoDS::Edge(select_geometry(box, target, true));
    if (kind == "fillet") {
      BRepFilletAPI_MakeFillet op(box);
      op.Add(f.at("size").get<double>(), edge);
      return op.Shape();
    }
    BRepFilletAPI_MakeChamfer op(box);
    op.Add(f.at("size").get<double>(), edge);
    return op.Shape();
  }
  auto face = TopoDS::Face(select_geometry(box, target, false));
  if (kind == "shell") {
    TopTools_ListOfShape openings;
    openings.Append(face);
    BRepOffsetAPI_MakeThickSolid op;
    op.MakeThickSolidByJoin(box, openings, -f.at("thickness").get<double>(),
                            1e-7);
    return op.Shape();
  }
  if (kind == "pull_face") {
    auto boss =
        BRepPrimAPI_MakePrism(face, gp_Vec(point(f.at("displacement")).XYZ()))
            .Shape();
    BRepAlgoAPI_Fuse op(box, boss);
    op.SimplifyResult();
    return op.Shape();
  }
  throw std::runtime_error("unsupported probe");
}
