// SPDX-License-Identifier: Apache-2.0
// What only the separate probe binary does, for the tests of the judge. It is no
// part of the protocol.
#include <BRepAdaptor_Curve.hxx>
#include <BRepBuilderAPI_NurbsConvert.hxx>
#include <BRepTools.hxx>
#include <ElSLib.hxx>
#include <Geom2d_Curve.hxx>
#include <Poly_PolygonOnTriangulation.hxx>
#include <Precision.hxx>
#include <algorithm>
#include <array>
#include <set>

// Whether the triangles from `first` on enclose something: each edge lies between
// two of them.
static bool closed(const std::vector<double> &positions,
                   const std::vector<unsigned> &indices, size_t first) {
  std::map<std::array<double, 3>, unsigned> points;
  std::set<std::pair<unsigned, unsigned>> edges;
  const auto point = [&](size_t i) {
    const double *p = &positions[3 * indices[i]];
    return points.insert({{p[0], p[1], p[2]}, unsigned(points.size())}).first->second;
  };
  for (size_t i = first; i < indices.size(); i += 3) {
    const unsigned t[] = {point(i), point(i + 1), point(i + 2)};
    for (int k = 0; k < 3; ++k)
      if (!edges.insert({t[k], t[(k + 1) % 3]}).second)
        return false;
  }
  return std::all_of(edges.begin(), edges.end(), [&](const auto &e) {
    return edges.count({e.second, e.first}) == 1;
  });
}

// A stretch of an edge between two corners of a mesh: the parameter at each, and
// where the edge runs on the surface.
struct Stretch {
  TopoDS_Edge edge;
  Handle(Geom2d_Curve) course;
  double from, to;
};

// Two corners of a mesh, the lower one first.
using Side = std::pair<int, int>;
static Side side(int a, int b) { return {std::min(a, b), std::max(a, b)}; }

// The middle of each stretch, by its two ends and its edge. Two faces share it.
using Ends = std::array<double, 6>;
using Middles = std::map<std::pair<Ends, const void *>, gp_Pnt>;
static Ends ends(const gp_Pnt &a, const gp_Pnt &b) {
  std::array<double, 3> p{a.X(), a.Y(), a.Z()}, q{b.X(), b.Y(), b.Z()};
  if (q < p)
    std::swap(p, q);
  return {p[0], p[1], p[2], q[0], q[1], q[2]};
}

static gp_Pnt middle(const Stretch &on, const gp_Pnt &a, const gp_Pnt &b,
                     Middles &shared) {
  if (BRep_Tool::Degenerated(on.edge))
    return a;
  const auto [found, fresh] =
      shared.insert({{ends(a, b), on.edge.TShape().get()}, {}});
  if (fresh)
    found->second = BRepAdaptor_Curve(on.edge).Value((on.from + on.to) / 2);
  return found->second;
}

// A new corner on a surface, halfway between two others: its place there and in space.
// Around a pole the middle of their places can be far from the middle between them, and
// triangles would fold over. So take the nearest point of a ball or a cone. It depends
// on the ends in space only, so that sides a whole turn apart stay together. For the
// same reason two ends in one point have their middle there.
static std::pair<gp_Pnt2d, gp_Pnt>
halfway(const BRepAdaptor_Surface &surface, const gp_Pnt &a, const gp_Pnt &b,
        const gp_Pnt2d &p, const gp_Pnt2d &q) {
  const gp_Pnt2d place((p.XY() + q.XY()) / 2);
  const gp_Pnt middle((a.XYZ() + b.XYZ()) / 2);
  if (a.X() == b.X() && a.Y() == b.Y() && a.Z() == b.Z())
    return {place, a};
  double u, v;
  if (surface.GetType() == GeomAbs_Sphere)
    ElSLib::Parameters(surface.Sphere(), middle, u, v);
  else if (surface.GetType() == GeomAbs_Cone)
    ElSLib::Parameters(surface.Cone(), middle, u, v);
  else
    return {place, surface.Value(place.X(), place.Y())};
  const double turn = 2 * M_PI;
  return {{u + turn * std::round((place.X() - u) / turn), v},
          surface.Value(u, v)};
}

// Twice the area of a triangle, along its normal.
static gp_XYZ spread(const Patch &mesh, const std::array<int, 3> &t) {
  const gp_XYZ a = mesh.corners[t[0]].XYZ();
  return (mesh.corners[t[1]].XYZ() - a).Crossed(mesh.corners[t[2]].XYZ() - a);
}

// Cut each triangle of a face in four, `times` times. The new corners lie on the
// surface, so each time the mesh gets four times as fine. Returns whether that went
// well: the mesh of the face says enough for it, and no piece faces the other way. Where
// two edges meet, corners are off by the precision of the part, and a sliver can turn
// over. One that is not even `thin` high does no harm.
static bool refine(const TopoDS_Face &face, int times, double thin,
                   Middles &shared, Patch &mesh) {
  TopLoc_Location loc;
  const auto tri = BRep_Tool::Triangulation(face, loc);
  if (!tri->HasUVNodes())
    return false;
  std::vector<gp_Pnt2d> places;
  for (int i = 1; i <= tri->NbNodes(); ++i)
    places.push_back(tri->UVNode(i));
  std::map<Side, Stretch> border;
  const auto front = TopoDS::Face(face.Oriented(TopAbs_FORWARD));
  for (TopExp_Explorer ex(front, TopAbs_EDGE); ex.More(); ex.Next()) {
    const auto edge = TopoDS::Edge(ex.Current());
    double first, last;
    const auto course = BRep_Tool::CurveOnSurface(edge, front, first, last);
    if (course.IsNull())
      return false;
    // The edge along which a round face meets itself has a line of corners on each
    // side. Take the one that lies on this course. The other one is a whole turn off.
    Handle(Poly_PolygonOnTriangulation) line;
    for (const auto &way : {edge, TopoDS::Edge(edge.Reversed())}) {
      const auto one = BRep_Tool::PolygonOnTriangulation(way, tri, loc);
      if (one.IsNull() || one->Parameters().IsNull())
        return false;
      const auto off = [&](int i) {
        const int n = one->Parameters()->Lower() + i - 1;
        const auto at = course->Value(one->Parameters()->Value(n));
        return at.Distance(places[one->Node(i) - 1]) / (1 + at.XY().Modulus());
      };
      if (line.IsNull() && std::max(off(1), off(one->NbNodes())) < 1.e-3)
        line = one;
    }
    if (line.IsNull())
      return false;
    const auto &at = line->Parameters()->Array1();
    for (int i = 1; i < line->NbNodes(); ++i) {
      const int a = line->Node(i) - 1, b = line->Node(i + 1) - 1;
      const double s = at(at.Lower() + i - 1), t = at(at.Lower() + i);
      border[side(a, b)] = {edge, course, a < b ? s : t, a < b ? t : s};
    }
  }
  const BRepAdaptor_Surface surface(face, false);
  while (times-- > 0) {
    std::map<Side, int> halves;
    const auto half = [&](int a, int b) {
      const Side both = side(a, b);
      const auto [found, fresh] = halves.insert({both, places.size()});
      if (!fresh)
        return found->second;
      const auto on = border.find(both);
      if (on == border.end()) {
        const auto [place, point] = halfway(
            surface, mesh.corners[a], mesh.corners[b], places[a], places[b]);
        places.push_back(place);
        mesh.corners.push_back(point);
      } else {
        const Stretch s = on->second;
        border.erase(on);
        const double t = (s.from + s.to) / 2;
        border[side(both.first, found->second)] = {s.edge, s.course, s.from, t};
        // The new corner has the highest number, so it comes last again.
        border[side(both.second, found->second)] = {s.edge, s.course, s.to, t};
        places.push_back(s.course->Value(t));
        mesh.corners.push_back(middle(s, mesh.corners[both.first],
                                      mesh.corners[both.second], shared));
      }
      return found->second;
    };
    std::vector<std::array<int, 3>> smaller;
    for (const auto &whole : mesh.triangles) {
      const auto [a, b, c] = whole;
      const int ab = half(a, b), bc = half(b, c), ca = half(c, a);
      const gp_XYZ out = spread(mesh, whole);
      for (const std::array<int, 3> &piece :
           {std::array{a, ab, ca}, {ab, b, bc}, {ca, bc, c}, {ab, bc, ca}}) {
        const gp_XYZ now = spread(mesh, piece);
        double longest = 0;
        for (int i = 0; i < 3; ++i)
          longest = std::max(longest, mesh.corners[piece[i]].Distance(
                                          mesh.corners[piece[(i + 1) % 3]]));
        if (now.Dot(out) < 0 && now.Modulus() > thin * longest)
          return false;
        smaller.push_back(piece);
      }
    }
    mesh.triangles = std::move(smaller);
  }
  return true;
}

// Mesh each face of a solid coarsely, and return how many triangles the largest one has.
static size_t patches(const TopoDS_Shape &solid, double deflection,
                      const TopTools_IndexedMapOfShape &faces,
                      std::vector<Patch> &meshes) {
  BRepTools::Clean(solid);
  // After two cuts an angle of 1 is the 0.25 that every other mesh keeps to.
  BRepMesh_IncrementalMesh mesh(solid, deflection, false, 1., false);
  size_t most = 0;
  meshes.clear();
  for (int i = 1; i <= faces.Extent(); ++i) {
    meshes.push_back(patch(TopoDS::Face(faces(i))));
    most = std::max(most, meshes.back().triangles.size());
  }
  return most;
}

// Add a very fine mesh, and return whether that was done. The judge asks for very fine
// ones, which take a mesher long. So take the coarsest mesh that has many triangles
// already, and split those. Half its deflection has to give clearly more of them. Else
// the angles alone made that mesh, and whoever asks for a finer one would get the same.
static bool add_refined(const TopoDS_Shape &solid, double deflection,
                        std::vector<double> &positions,
                        std::vector<unsigned> &indices) {
  TopTools_IndexedMapOfShape faces;
  TopExp::MapShapes(solid, TopAbs_FACE, faces);
  const auto corners = positions.size(), first = indices.size();
  const double thin = std::min(deflection, Precision::Confusion());
  for (const int times : {4, 3, 2}) {
    const double coarse = std::pow(4., times) * deflection;
    std::vector<Patch> meshes;
    if (patches(solid, coarse, faces, meshes) < 500)
      continue;
    const size_t finer = patches(solid, coarse / 2, faces, meshes);
    if (finer < 1.2 * patches(solid, coarse, faces, meshes))
      continue;
    bool done = true;
    Middles shared;
    for (int i = 1; done && i <= faces.Extent(); ++i) {
      auto &mesh = meshes[i - 1];
      done = refine(TopoDS::Face(faces(i)), times, thin, shared, mesh);
      add_patch(mesh, positions, indices);
      mesh = {};
    }
    if (done && closed(positions, indices, first))
      return true;
    positions.resize(corners);
    indices.resize(first);
  }
  BRepTools::Clean(solid);
  return false;
}

// The same part, written down in another way. `tools/right_work.py` asks for it.

static TopoDS_Shape reshaped(const TopoDS_Shape &shape,
                             const std::string &form) {
  if (form == "splines") {
    BRepBuilderAPI_NurbsConvert convert(shape, true);
    made(convert.IsDone(), "spline conversion failed");
    return convert.Shape();
  }
  supported(form == "split-faces", "form " + form);
  // Cut the part in two and join the halves, once across each axis. A Boolean
  // leaves every face that it went through in pieces. The places are no round
  // share of the part, so that no wall or centre lies in them.
  Bnd_Box box;
  BRepBndLib::AddOptimal(shape, box, false, false);
  const auto low = box.CornerMin(), high = box.CornerMax();
  const double margin = low.Distance(high);
  auto result = shape;
  for (int axis = 1; axis <= 3; ++axis) {
    const double at[] = {0.4142, 0.5772, 0.3679};
    auto end = high.Translated(gp_Vec(margin, margin, margin));
    end.SetCoord(axis, low.Coord(axis) + at[axis - 1] * (high.Coord(axis) -
                                                          low.Coord(axis)));
    const auto half =
        BRepPrimAPI_MakeBox(low.Translated(gp_Vec(-margin, -margin, -margin)),
                            end)
            .Shape();
    const auto one = BRepAlgoAPI_Common(result, half).Shape(),
               other = BRepAlgoAPI_Cut(result, half).Shape();
    result = BRepAlgoAPI_Fuse(one, other).Shape();
    made(!result.IsNull(), "split failed");
  }
  return result;
}
