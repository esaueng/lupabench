// SPDX-License-Identifier: Apache-2.0
// Edits of a finished body by its faces. Everything here comes from the body alone.
//
// Open CASCADE can take faces away and carry on those around the gap, and it can move faces along
// their normals. The second works only while no other face, edge or corner comes in the way. Past
// that, the room that a face passes over is cut out of a block, and joined or taken away. A face
// and its chamfers do so together. A whole feature is taken away, and what it had enclosed is put
// on again at its new place.
#include <BOPTools_AlgoTools3D.hxx>
#include <BRepAlgoAPI_Defeaturing.hxx>
#include <BRepAlgoAPI_Splitter.hxx>
#include <BRepClass3d_SolidClassifier.hxx>
#include <BRepOffset_MakeOffset.hxx>
#include <BRepTools.hxx>
#include <ElCLib.hxx>
#include <ElSLib.hxx>
#include <GCPnts_AbscissaPoint.hxx>
#include <GeomLib_IsPlanarSurface.hxx>
#include <Geom_BSplineSurface.hxx>
#include <Geom_BezierSurface.hxx>
#include <Geom_ConicalSurface.hxx>
#include <Geom_CylindricalSurface.hxx>
#include <Geom_Plane.hxx>
#include <Geom_SphericalSurface.hxx>
#include <Geom_ToroidalSurface.hxx>
#include <IntTools_Context.hxx>
#include <functional>
#include <numeric>
#include <sstream>

// Up to this turn, two faces run on smoothly into each other.
constexpr double SMOOTH = 0.1; // rad
// Two surfaces this close are one. Blends and Booleans leave them a little off.
constexpr double ALIKE = 1e-5; // mm

// Beyond this the rounding of a move could pass for a short way out of a surface, or hide one.
constexpr double FAR = 1e6; // mm

using Numbers = std::set<int>;

static gp_Pnt middle_of(const TopoDS_Edge &edge) {
  const BRepAdaptor_Curve curve(edge);
  return curve.Value((curve.FirstParameter() + curve.LastParameter()) / 2);
}

static double gap(const TopoDS_Shape &a, const TopoDS_Shape &b) {
  BRepExtrema_DistShapeShape between(a, b);
  require(between.IsDone(), "distance failed");
  return between.Value();
}
static double gap(const gp_Pnt &p, const TopoDS_Shape &shape) {
  return gap(BRepBuilderAPI_MakeVertex(p).Vertex(), shape);
}

// As after any other step. Pieces of a round face that an edit adds meet the rest of it with a turn
// of up to a millionth or so, and the kernel only joins them when that is allowed.
static TopoDS_Shape joined(const TopoDS_Shape &shape) { return unified(shape, 1e-5); }

// The surface of a face, and the side of it that has no material.
struct Surface {
  GeomAbs_SurfaceType type;
  gp_Pnt on;  // a point well within the face
  gp_Dir out; // away from the material, at that point
  gp_Ax1 axis;
  // Where the surface begins on its way around the axis. A copy has to begin there too, or the
  // kernel does not join the two.
  gp_Dir zero;
  // The radius, the smaller one of a ring, and the angle of a cone.
  double radius = 0, minor = 0, angle = 0;
  // The axis, or the centre of a ball or of the tube of a ring, is outside the material.
  bool hollow = false;
};

static gp_Pnt foot(const gp_Pnt &p, const gp_Ax1 &axis) {
  return ElCLib::Value(ElCLib::Parameter(gp_Lin(axis), p), gp_Lin(axis));
}

// Whether a freeform surface is a plane, from a point on it and its normal there. A surface lies
// between its poles, so it is flat when all of them are on one plane. The library's own test says
// no to many of those, such as the sides of some tapered blocks.
static bool is_flat(const BRepAdaptor_Surface &surface, const gp_Pnt &on,
                    const gp_Vec &normal) {
  const gp_Vec out = normal.Normalized();
  const auto level = [&](const auto &poles) {
    for (int i = 1; i <= poles->NbUPoles(); ++i)
      for (int j = 1; j <= poles->NbVPoles(); ++j)
        if (std::abs(out.Dot(gp_Vec(on, poles->Pole(i, j)))) > Precision::Confusion())
          return false;
    return true;
  };
  return surface.GetType() == GeomAbs_BezierSurface ? level(surface.Bezier())
                                                    : level(surface.BSpline());
}

static Surface side_of(const TopoDS_Face &face) {
  Surface s;
  gp_Pnt2d uv;
  made(BOPTools_AlgoTools3D::PointInFace(face, s.on, uv, new IntTools_Context) == 0,
       "no point within a face");
  const BRepAdaptor_Surface surface(face);
  gp_Vec u, v;
  surface.D1(uv.X(), uv.Y(), s.on, u, v);
  auto n = u.Crossed(v);
  require(n.Magnitude() > 1e-12, "singular normal");
  if (face.Orientation() == TopAbs_REVERSED)
    n.Reverse();
  s.out = gp_Dir(n);
  s.type = surface.GetType();
  // A loft can give a flat side a freeform surface.
  if ((s.type == GeomAbs_BSplineSurface || s.type == GeomAbs_BezierSurface) &&
      (is_flat(surface, s.on, n) ||
       GeomLib_IsPlanarSurface(BRep_Tool::Surface(face), Precision::Confusion()).IsPlanar()))
    s.type = GeomAbs_Plane;
  gp_Pnt centre = s.on;
  if (s.type == GeomAbs_Cylinder) {
    s.axis = surface.Cylinder().Axis();
    s.zero = surface.Cylinder().XAxis().Direction();
    s.radius = surface.Cylinder().Radius();
    centre = foot(s.on, s.axis);
  } else if (s.type == GeomAbs_Cone) {
    const auto cone = surface.Cone();
    s.axis = gp_Ax1(cone.Apex(), cone.Axis().Direction());
    s.zero = cone.XAxis().Direction();
    s.angle = cone.SemiAngle();
    // Along the axis, away from the tip.
    if (gp_Vec(cone.Apex(), s.on).Dot(gp_Vec(s.axis.Direction())) < 0)
      s.axis.Reverse();
    s.angle = std::abs(s.angle);
    centre = foot(s.on, s.axis);
  } else if (s.type == GeomAbs_Sphere) {
    centre = surface.Sphere().Location();
    s.axis = gp_Ax1(centre, surface.Sphere().Position().Direction());
    s.zero = surface.Sphere().XAxis().Direction();
    s.radius = surface.Sphere().Radius();
  } else if (s.type == GeomAbs_Torus) {
    const auto ring = surface.Torus();
    s.axis = ring.Axis();
    s.zero = ring.XAxis().Direction();
    s.radius = ring.MajorRadius();
    s.minor = ring.MinorRadius();
    const gp_Vec away(foot(s.on, s.axis), s.on);
    centre = ring.Location().Translated(away.Normalized() * s.radius);
  }
  s.hollow = gp_Vec(centre, s.on).Dot(gp_Vec(s.out)) < 0;
  return s;
}

static Surface moved(Surface s, const gp_Vec &by) {
  s.on.Translate(by);
  s.axis.Translate(by);
  return s;
}

static bool alike(const Surface &a, const Surface &b) {
  if (a.type != b.type)
    return false;
  if (a.type == GeomAbs_Plane)
    return a.out.IsEqual(b.out, 1e-6) &&
           std::abs(gp_Vec(a.on, b.on).Dot(gp_Vec(a.out))) < ALIKE;
  if (a.hollow != b.hollow || std::abs(a.radius - b.radius) > ALIKE ||
      std::abs(a.minor - b.minor) > ALIKE)
    return false;
  const gp_Pnt &p = a.axis.Location(), &q = b.axis.Location();
  switch (a.type) {
  case GeomAbs_Cylinder:
    return a.axis.Direction().IsParallel(b.axis.Direction(), 1e-6) &&
           foot(a.on, a.axis).Distance(foot(a.on, b.axis)) < ALIKE;
  case GeomAbs_Cone:
    return a.axis.Direction().IsEqual(b.axis.Direction(), 1e-6) &&
           std::abs(a.angle - b.angle) < 1e-6 && p.Distance(q) < ALIKE;
  case GeomAbs_Sphere:
    return p.Distance(q) < ALIKE;
  case GeomAbs_Torus:
    return a.axis.Direction().IsParallel(b.axis.Direction(), 1e-6) && p.Distance(q) < ALIKE;
  default:
    return a.on.Distance(b.on) < ALIKE;
  }
}

// An edge and the two faces that meet there. The turn is the angle between them, seen from
// outside: above zero at an outer edge, and below at an inner one.
struct Meeting {
  TopoDS_Edge edge;
  std::array<int, 2> faces;
  double turn;
  bool smooth() const { return std::abs(turn) <= SMOOTH; }
  bool outer() const { return turn > SMOOTH; }
  bool inner() const { return turn < -SMOOTH; }
  int across(int face) const { return faces[0] == face ? faces[1] : faces[0]; }
};

struct Faces {
  TopoDS_Shape shape;
  std::vector<TopoDS_Face> face;
  std::vector<Surface> side;
  std::vector<Meeting> meetings;
  std::vector<std::vector<int>> at; // the meetings of each face

  explicit Faces(const TopoDS_Shape &body) : shape(body) {
    const auto all = faces_of(body);
    for (int i = 1; i <= all.Extent(); ++i) {
      face.push_back(TopoDS::Face(all(i)));
      side.push_back(side_of(face.back()));
    }
    at.resize(face.size());
    TopTools_IndexedDataMapOfShapeListOfShape map;
    TopExp::MapShapesAndAncestors(body, TopAbs_EDGE, TopAbs_FACE, map);
    for (int i = 1; i <= map.Extent(); ++i) {
      const auto edge = TopoDS::Edge(map.FindKey(i));
      Numbers two;
      for (TopTools_ListOfShape::Iterator f(map(i)); f.More(); f.Next())
        two.insert(all.FindIndex(f.Value()) - 1);
      if (BRep_Tool::Degenerated(edge) || two.size() < 2)
        continue;
      require(two.size() == 2, "edge without two faces");
      const std::array<int, 2> pair{*two.begin(), *two.rbegin()};
      const gp_Vec n(outward(edge, face[pair[0]])), m(outward(edge, face[pair[1]]));
      // The face is on the left of its border.
      gp_Pnt p;
      gp_Vec along;
      const BRepAdaptor_Curve curve(edge);
      curve.D1((curve.FirstParameter() + curve.LastParameter()) / 2, p, along);
      for (TopExp_Explorer ex(face[pair[0]], TopAbs_EDGE); ex.More(); ex.Next())
        if (ex.Current().IsSame(edge)) {
          if (ex.Current().Orientation() == TopAbs_REVERSED)
            along.Reverse();
          break;
        }
      const double angle = n.Angle(m);
      for (const int f : pair)
        at[f].push_back(meetings.size());
      meetings.push_back({edge, pair, n.Crossed(along).Dot(m) < 0 ? angle : -angle});
    }
  }

  // The face on a surface that is nearest to a point, or -1.
  int find(const Surface &wanted, const gp_Pnt &near) const {
    int best = -1;
    double least = 0;
    for (size_t i = 0; i < face.size(); ++i)
      if (alike(wanted, side[i])) {
        const double off = gap(near, face[i]);
        if (best < 0 || off < least) {
          best = i;
          least = off;
        }
      }
    return best;
  }

  std::vector<TopoDS_Shape> shapes(const Numbers &some) const {
    std::vector<TopoDS_Shape> found;
    for (const int i : some)
      found.push_back(face[i]);
    return found;
  }
};

static TopTools_ListOfShape list(const std::vector<TopoDS_Shape> &shapes) {
  TopTools_ListOfShape all;
  for (const auto &shape : shapes)
    all.Append(shape);
  return all;
}

static std::vector<TopoDS_Shape> solids(const TopoDS_Shape &shape) {
  TopTools_IndexedMapOfShape found;
  TopExp::MapShapes(shape, TopAbs_SOLID, found);
  std::vector<TopoDS_Shape> all;
  for (int i = 1; i <= found.Extent(); ++i)
    all.push_back(found(i));
  return all;
}

// Take faces away, and carry on the others until they close the gap. When that cannot be done, the
// kernel leaves the faces where they are, and only warns.
static TopoDS_Shape without(const TopoDS_Shape &body, const std::vector<TopoDS_Shape> &faces) {
  BRepAlgoAPI_Defeaturing op;
  op.SetShape(body);
  op.AddFacesToRemove(list(faces));
  op.Build();
  std::ostringstream said;
  if (op.HasErrors())
    op.DumpErrors(said);
  else if (op.HasWarnings())
    op.DumpWarnings(said);
  if (!said.str().empty())
    throw Refused("the faces are not taken away: " + said.str().substr(0, said.str().find('\n')));
  made(op.IsDone() && solid(op.Shape()), "nothing is left");
  return joined(op.Shape());
}

// Blends that an edit takes off and puts on again.

// One face of a round or of a chamfer. Its sides are the faces that it joins.
struct Strip {
  int face;
  double size = 0;
  std::vector<std::array<int, 2>> sides;
  // Those that run on into each other are one round.
  int chain = -1;
};
struct Blends {
  bool flat = false;
  std::vector<Strip> strips;
  // The faces at a corner, each with the chains that meet there.
  std::map<int, Numbers> corners;
  // Strips that run on until they meet, and leave the third edge of a corner sharp.
  std::vector<std::array<int, 2>> crossings;

  int strip(int face) const {
    for (size_t i = 0; i < strips.size(); ++i)
      if (strips[i].face == face)
        return i;
    return -1;
  }
  // The chains that a face is a part of.
  Numbers chains(int face) const {
    const auto corner = corners.find(face);
    if (corner != corners.end())
      return corner->second;
    const int i = strip(face);
    return i < 0 ? Numbers{} : Numbers{strips[i].chain};
  }
  void join(int a, int b) {
    const int from = strips[a].chain, to = strips[b].chain;
    for (auto &s : strips)
      if (s.chain == from)
        s.chain = to;
  }
  // All chains that have to be off when some are: those that meet one at a corner, or that lie on
  // one.
  Numbers closed(Numbers some) const {
    for (size_t before = 0; before != some.size();) {
      before = some.size();
      for (const auto &corner : corners)
        if (std::any_of(corner.second.begin(), corner.second.end(),
                        [&](int c) { return some.count(c); }))
          some.insert(corner.second.begin(), corner.second.end());
      for (const auto &[a, b] : crossings)
        if (some.count(strips[a].chain) || some.count(strips[b].chain))
          some.insert({strips[a].chain, strips[b].chain});
      for (const auto &s : strips)
        for (const auto &pair : s.sides)
          for (const int f : pair) {
            const int below = strip(f);
            if (below >= 0 && some.count(strips[below].chain))
              some.insert(s.chain);
          }
    }
    return some;
  }
  // How many others each chain lies on, one on top of the other.
  std::map<int, int> levels(const Numbers &some) const {
    std::map<int, int> level;
    for (const int c : some)
      level[c] = 0;
    for (size_t round = 0; round < some.size(); ++round)
      for (const auto &s : strips)
        if (some.count(s.chain))
          for (const auto &pair : s.sides)
            for (const int f : pair) {
              const int below = strip(f);
              if (below < 0 || !some.count(strips[below].chain) || strips[below].chain == s.chain)
                continue;
              const int up = std::min(level[strips[below].chain] + 1, int(some.size()));
              level[s.chain] = std::max(level[s.chain], up);
            }
    return level;
  }
  Numbers faces(const Numbers &some) const {
    Numbers found;
    for (const auto &s : strips)
      if (some.count(s.chain))
        found.insert(s.face);
    for (const auto &corner : corners)
      if (std::any_of(corner.second.begin(), corner.second.end(),
                      [&](int c) { return some.count(c); }))
        found.insert(corner.first);
    return found;
  }
};

// The rounds of a body: parts of cylinders and rings that run smoothly into a face on either side
// of the arc, and balls where such parts meet.
static Blends rounds(const Faces &b) {
  Blends found;
  std::map<int, std::set<int>> ends; // the smooth edges of each strip that are not at its sides
  for (int i = 0; i < int(b.face.size()); ++i) {
    const auto &s = b.side[i];
    if (s.type != GeomAbs_Cylinder && s.type != GeomAbs_Torus)
      continue;
    const bool ring = s.type == GeomAbs_Torus;
    double u0, u1, v0, v1;
    BRepTools::UVBounds(b.face[i], u0, u1, v0, v1);
    const double low = ring ? v0 : u0, high = ring ? v1 : u1;
    if (high - low <= SMOOTH || high - low >= M_PI - SMOOTH / 10)
      continue;
    std::array<Numbers, 2> beside;
    std::set<int> rest;
    for (const int m : b.at[i]) {
      const auto &meeting = b.meetings[m];
      if (!meeting.smooth())
        continue;
      double from, to;
      const auto course = BRep_Tool::CurveOnSurface(meeting.edge, b.face[i], from, to);
      require(!course.IsNull(), "edge without a parameter curve");
      std::array<int, 2> hits{0, 0};
      for (const double t : {from, (from + to) / 2, to}) {
        const auto uv = course->Value(t);
        const double at = ring ? uv.Y() : uv.X();
        hits[0] += std::abs(at - low) < 1e-4;
        hits[1] += std::abs(at - high) < 1e-4;
      }
      if (hits[0] == 3 || hits[1] == 3)
        beside[hits[1] == 3].insert(meeting.across(i));
      else
        rest.insert(m);
    }
    if (beside[0].empty() || beside[1].empty())
      continue;
    Strip strip;
    strip.face = i;
    strip.size = ring ? s.minor : s.radius;
    strip.chain = found.strips.size();
    for (const int one : beside[0])
      for (const int other : beside[1])
        strip.sides.push_back({one, other});
    found.strips.push_back(strip);
    ends[i] = rest;
  }
  for (const auto &[i, edges] : ends)
    for (const int m : edges) {
      const int other = b.meetings[m].across(i);
      const auto back = ends.find(other);
      if (back != ends.end() && back->second.count(m))
        found.join(found.strip(i), found.strip(other));
    }
  for (const auto &meeting : b.meetings) {
    const int one = found.strip(meeting.faces[0]), other = found.strip(meeting.faces[1]);
    if (!meeting.smooth() && one >= 0 && other >= 0)
      found.crossings.push_back({one, other});
  }
  for (int i = 0; i < int(b.face.size()); ++i) {
    if (b.side[i].type != GeomAbs_Sphere || b.at[i].empty())
      continue;
    Numbers chains;
    bool all = true;
    for (const int m : b.at[i]) {
      const int strip = found.strip(b.meetings[m].across(i));
      all = all && b.meetings[m].smooth() && strip >= 0 &&
            std::abs(found.strips[strip].size - b.side[i].radius) < ALIKE;
      if (all)
        chains.insert(found.strips[strip].chain);
    }
    if (all)
      found.corners[i] = chains;
  }
  return found;
}

// Away from the material, at a point of a surface, if this is one of its points.
static std::optional<gp_Vec> out_at(const Surface &s, const gp_Pnt &p) {
  if (s.type == GeomAbs_Plane)
    return std::abs(gp_Vec(s.on, p).Dot(gp_Vec(s.out))) < ALIKE ? std::optional(gp_Vec(s.out))
                                                                : std::nullopt;
  const double sign = s.hollow ? -1 : 1;
  const bool ball = s.type == GeomAbs_Sphere;
  const gp_Vec away(ball ? s.axis.Location() : foot(p, s.axis), p);
  if (ball || s.type == GeomAbs_Cylinder)
    return std::abs(away.Magnitude() - s.radius) < ALIKE ? std::optional(away * sign)
                                                         : std::nullopt;
  if (s.type == GeomAbs_Cone) {
    const gp_Vec axis(s.axis.Direction());
    const double high = gp_Vec(s.axis.Location(), p).Dot(axis);
    if (high > ALIKE && std::abs(away.Magnitude() - high * std::tan(s.angle)) < ALIKE)
      return (away.Normalized() * std::cos(s.angle) - axis * std::sin(s.angle)) * sign;
  }
  return {};
}

// The point that is nearest to another one on the whole line or circle of an edge. So it is also
// found where a hole has cut the edge away.
static std::optional<gp_Pnt> nearest_on(const BRepAdaptor_Curve &curve, const gp_Pnt &p) {
  if (curve.GetType() == GeomAbs_Line)
    return ElCLib::Value(ElCLib::Parameter(curve.Line(), p), curve.Line());
  if (curve.GetType() == GeomAbs_Circle)
    return ElCLib::Value(ElCLib::Parameter(curve.Circle(), p), curve.Circle());
  return {};
}

// The two faces that a chamfer joins, and its distance from the edge where they would meet. It is
// the same on both, measured across the edge. Where a slot has cut a part of it away, what is left
// beside the slot is narrower, and does not count.
static std::optional<Strip> chamfer(const Faces &b, int face) {
  const auto type = b.side[face].type;
  if (type != GeomAbs_Plane && type != GeomAbs_Cone)
    return {};
  Strip strip;
  strip.face = face;
  std::set<std::array<int, 2>> pairs;
  std::vector<gp_Vec> ways;
  for (const int m : b.at[face])
    for (const int n : b.at[face]) {
      const auto &one = b.meetings[m], &other = b.meetings[n];
      if (m >= n || one.smooth() || other.smooth() || one.outer() != other.outer())
        continue;
      const gp_Pnt p = middle_of(one.edge);
      const BRepAdaptor_Curve curve(one.edge), opposite(other.edge);
      const auto q = nearest_on(opposite, p);
      if (!q || curve.GetType() != opposite.GetType())
        continue;
      const gp_Vec across(p, *q);
      gp_Pnt at;
      gp_Vec along;
      curve.D1((curve.FirstParameter() + curve.LastParameter()) / 2, at, along);
      if (across.Magnitude() < 1e-7 || along.Magnitude() < 1e-12 ||
          std::abs(across.Normalized().Dot(along.Normalized())) > 1e-4)
        continue;
      along.Normalize();
      // In the plane across the edge both faces are straight. Their two ways meet at the edge that
      // was there, as far from one as from the other when both turn by the same angle.
      const int s = one.across(face), t = other.across(face);
      const auto found = out_at(b.side[s], p), last = out_at(b.side[t], *q);
      if (s == t || !found || !last)
        continue;
      const gp_Vec n1 = found->Normalized(), n2 = last->Normalized();
      if (std::abs(n1.Dot(along)) > 1e-4 || std::abs(n2.Dot(along)) > 1e-4)
        continue;
      // The chamfer lies between the two edges, and not on the far side of one.
      const double inwards = one.outer() ? 1 : -1;
      if (n1.Dot(across) * inwards > 0 || n2.Dot(across) * inwards < 0)
        continue;
      gp_Vec w1 = n1.Crossed(along), w2 = n2.Crossed(along);
      if (w1.Dot(across) < 0)
        w1.Reverse();
      if (w2.Dot(across) > 0)
        w2.Reverse();
      const double a = w1.Angle(across), c = w2.Angle(across.Reversed());
      const double turn = a + c;
      if (std::abs(a - c) > 1e-5 || turn <= SMOOTH || turn >= M_PI - SMOOTH / 10)
        continue;
      const double size = across.Magnitude() / 2 / std::cos(a);
      if (size > strip.size + ALIKE) {
        strip.size = size;
        pairs.clear();
      }
      if (size > strip.size - ALIKE)
        pairs.insert({s, t});
      ways.push_back(along);
    }
  const auto sideways = [&](const gp_Vec &way) { return way.CrossMagnitude(ways[0]) > 1e-4; };
  // A hole can have cut a face beside it in two.
  const auto same = [&](const std::array<int, 2> &pair) {
    const auto &[s, t] = *pairs.begin();
    const auto on = [&](int f, int g) { return alike(b.side[f], b.side[g]); };
    return (on(pair[0], s) && on(pair[1], t)) || (on(pair[0], t) && on(pair[1], s));
  };
  if (pairs.empty() || !std::all_of(pairs.begin(), pairs.end(), same) ||
      (type == GeomAbs_Plane && std::any_of(ways.begin(), ways.end(), sideways)))
    return {};
  strip.sides.assign(pairs.begin(), pairs.end());
  return strip;
}

// All chamfers that a named one runs on into or shares a corner with.
static Blends chamfers(const Faces &b, const Numbers &named) {
  Blends found;
  found.flat = true;
  std::vector<int> open(named.begin(), named.end());
  Numbers seen(named);
  const auto see = [&](int f) {
    if (seen.insert(f).second)
      open.push_back(f);
  };
  while (!open.empty()) {
    const int i = open.back();
    open.pop_back();
    auto strip = chamfer(b, i);
    // Of what holes have left of one, a piece need not reach both sides.
    require(strip.has_value() || !named.count(i) ||
                std::any_of(named.begin(), named.end(),
                            [&](int g) {
                              return g != i && alike(b.side[i], b.side[g]) && chamfer(b, g);
                            }),
            "not a chamfer");
    if (!strip)
      continue;
    strip->chain = found.strips.size();
    found.strips.push_back(*strip);
    for (const int m : b.at[i]) {
      const int f = b.meetings[m].across(i);
      if (b.meetings[m].smooth()) {
        see(f);
        continue;
      }
      // A flat corner that three chamfers cut.
      Numbers around;
      for (const int n : b.at[f])
        around.insert(b.meetings[n].across(f));
      if (b.side[f].type != GeomAbs_Plane || b.at[f].size() != 3 || around.size() != 3 ||
          !std::all_of(around.begin(), around.end(),
                       [&](int c) { return chamfer(b, c).has_value(); }))
        continue;
      const auto &own = strip->sides[0];
      if (own[0] == f || own[1] == f)
        continue;
      found.corners[f];
      for (const int c : around)
        see(c);
    }
  }
  for (const auto &meeting : b.meetings) {
    const int one = found.strip(meeting.faces[0]), other = found.strip(meeting.faces[1]);
    if (meeting.smooth() && one >= 0 && other >= 0)
      found.join(one, other);
  }
  for (auto &[f, chains] : found.corners)
    for (const int m : b.at[f])
      chains.insert(found.strips[found.strip(b.meetings[m].across(f))].chain);
  return found;
}

// Take blends off. One that lies on another one goes first, and not together with it.
static TopoDS_Shape taken_off(const Faces &b, const Blends &blends, const Numbers &chains) {
  const auto level = blends.levels(chains);
  int top = -1;
  for (const auto &one : level)
    top = std::max(top, one.second);
  Numbers done;
  TopoDS_Shape body = b.shape;
  for (; top >= 0; --top) {
    Numbers now;
    for (const auto &[chain, at] : level)
      if (at == top)
        now.insert(chain);
    Numbers faces;
    const Faces rest(body);
    for (const int f : blends.faces(now)) {
      const int same = done.count(f) ? -1 : rest.find(b.side[f], b.side[f].on);
      if (same >= 0)
        faces.insert(same);
      done.insert(f);
    }
    if (!faces.empty())
      body = without(body, rest.shapes(faces));
  }
  return body;
}

// Where an edit leaves a face of the body before it.
struct Fate {
  gp_Vec by;
  double radius = 0; // a new one, if any
  // The feature that it belongs to and moves with, or -1.
  int feature = -1;
};
using Fates = std::map<int, Fate>;

static Surface after(const Faces &b, const Fates &fates, int face) {
  const auto fate = fates.find(face);
  if (fate == fates.end())
    return b.side[face];
  auto s = moved(b.side[face], fate->second.by);
  if (fate->second.radius > 0)
    s.radius = fate->second.radius;
  return s;
}

// Put the blends of some chains on the body again after an edit. An edge gets the size of the
// strip that lay between the same faces, unless a sharp edge between them is nearer.
static TopoDS_Shape blended_again(TopoDS_Shape body, const Faces &before, const Blends &blends,
                                  const Numbers &chains, const std::map<int, double> &sizes,
                                  const Fates &fates) {
  struct Old {
    int chain; // -1 for a sharp edge
    double size;
    std::array<int, 2> faces;
    TopoDS_Shape where;
  };
  std::vector<Old> old;
  for (const auto &s : blends.strips)
    if (chains.count(s.chain)) {
      const auto size = sizes.find(s.chain);
      for (const auto &pair : s.sides)
        old.push_back({s.chain, size == sizes.end() ? s.size : size->second, pair,
                       before.face[s.face]});
    }
  for (const auto &m : before.meetings)
    if (!m.smooth())
      old.push_back({-1, 0, m.faces, m.edge});
  const auto fate = [&](int face) {
    const auto found = fates.find(face);
    return found == fates.end() ? Fate() : found->second;
  };
  // A blend that lies on another one comes after it.
  auto level = blends.levels(chains);
  int top = -1;
  for (const auto &one : level)
    top = std::max(top, one.second);
  for (int now = 0; now <= top; ++now) {
    const Faces b(body);
    std::vector<std::pair<TopoDS_Edge, double>> chosen;
    for (const auto &m : b.meetings) {
      if (m.smooth())
        continue;
      const gp_Pnt middle = middle_of(m.edge);
      const Old *best = nullptr;
      double least = 0;
      for (const auto &o : old)
        for (const int way : {0, 1, 2, 3}) {
          const auto &one = b.side[m.faces[way / 2]], &other = b.side[m.faces[1 - way / 2]];
          const int first = o.faces[way % 2], second = o.faces[1 - way % 2];
          const Fate f = fate(first), g = fate(second);
          if (!alike(after(before, fates, first), one))
            continue;
          gp_Vec by = f.by + g.by;
          double turn = 0;
          if (f.feature >= 0 && f.feature == g.feature)
            by = f.by;
          if (!alike(after(before, fates, second), other)) {
            // The mouth of a hole or the foot of a boss may now be in another face.
            if (f.feature < 0 || g.feature == f.feature)
              continue;
            const bool own = std::any_of(fates.begin(), fates.end(), [&](const auto &known) {
              return known.second.feature == f.feature &&
                     alike(after(before, fates, known.first), other);
            });
            turn = gp_Vec(before.side[second].out).Angle(gp_Vec(other.out));
            if (own || turn > M_PI / 2)
              continue;
          }
          const double off = gap(middle.Translated(-by), o.where) + 1e6 * turn;
          if (!best || off < least) {
            best = &o;
            least = off;
          }
        }
      if (best && best->chain >= 0 && level[best->chain] == now)
        chosen.push_back({m.edge, best->size});
    }
    if (chosen.empty())
      continue;
    const auto run = [&](auto &op) {
      for (const auto &[edge, size] : chosen)
        if (!op.Contour(edge))
          op.Add(size, edge);
      for (const auto &one : chosen)
        made(op.Contour(one.first) > 0, "edge cannot be blended");
      op.Build();
      made(op.IsDone(), "blend failed");
      return joined(op.Shape());
    };
    if (blends.flat) {
      BRepFilletAPI_MakeChamfer op(body);
      body = run(op);
    } else {
      BRepFilletAPI_MakeFillet op(body);
      body = run(op);
    }
  }
  return body;
}

// Moving a flat face along its normal, and a cylinder away from its axis.

// A way in which a face gets to its new place, and all that it could pass over.
struct Way {
  double by;     // out of the material above zero, and into it below
  TopoDS_Shape block; // everything between the two places
  TopoDS_Shape swept; // what is right above or below the face
  TopoDS_Shape core;  // for a hole that gets wider, all that lies within its old wall
};

static gp_Vec times(const gp_Dir &d, double by) { return gp_Vec(d) * by; }

static double reach_of(const TopoDS_Shape &shape) { return std::sqrt(box(shape).SquareExtent()); }

// The whole surface of a face, as far as `size` from a point of it. It keeps its own way to count,
// or the kernel would not join what is cut out of it with the face.
static TopoDS_Face spread_out(const TopoDS_Face &face, const Surface &s, double size) {
  const auto cut = [](const Handle(Geom_Surface) & surface, double u0, double u1, double v0,
                      double v1) {
    BRepBuilderAPI_MakeFace all(surface, u0, u1, v0, v1, Precision::Confusion());
    made(all.IsDone(), "a surface cannot be carried on");
    return all.Face();
  };
  const BRepAdaptor_Surface own(face);
  const double turn = 2 * M_PI;
  double u, v;
  switch (s.type) {
  case GeomAbs_Plane:
    return cut(new Geom_Plane(s.on, s.out), -size, size, -size, size);
  case GeomAbs_Cylinder:
    ElSLib::Parameters(own.Cylinder(), s.on, u, v);
    return cut(new Geom_CylindricalSurface(own.Cylinder()), 0, turn, v - size, v + size);
  case GeomAbs_Cone: {
    // Up to the tip, and not beyond.
    const auto cone = own.Cone();
    const double tip = -cone.RefRadius() / std::sin(cone.SemiAngle());
    ElSLib::Parameters(cone, s.on, u, v);
    return v > tip ? cut(new Geom_ConicalSurface(cone), 0, turn, tip, v + size)
                   : cut(new Geom_ConicalSurface(cone), 0, turn, v - size, tip);
  }
  case GeomAbs_Sphere:
    return cut(new Geom_SphericalSurface(own.Sphere()), 0, turn, -M_PI / 2, M_PI / 2);
  case GeomAbs_Torus:
    return cut(new Geom_ToroidalSurface(own.Torus()), 0, turn, 0, turn);
  default: {
    TopoDS_Face larger;
    BRepLib::ExtendFace(face, size, true, true, true, true, larger);
    return larger;
  }
  }
}

// Whether a face shares an area with one of these.
static bool shares(const TopoDS_Face &face, const std::vector<TopoDS_Face> &others) {
  return std::any_of(others.begin(), others.end(), [&](const TopoDS_Face &other) {
    if (box(face).IsOut(box(other)) || gap(face, other) > 1e-6)
      return false;
    return area(BRepAlgoAPI_Common(face, other).Shape()) > 1e-6 * std::min(area(face), area(other));
  });
}

// The faces on one surface that go on together, and those on it that do not.
struct Level {
  Surface side;
  std::vector<TopoDS_Face> own, others;

  // Where they are now. One can be cut up on the way, grow together with the next one or be gone.
  // The faces beside it can take it to another place on its surface, where it is still none of the
  // others.
  Numbers in(const Faces &b) const {
    Numbers found;
    for (int f = 0; f < int(b.face.size()); ++f)
      if (alike(side, b.side[f]) && (shares(b.face[f], own) || !shares(b.face[f], others)))
        found.insert(f);
    return found;
  }

  // The same surface with those of these faces that lie on it.
  Level with(const Faces &b, const Numbers &faces) const {
    Level found{side, {}, {}};
    for (int f = 0; f < int(b.face.size()); ++f)
      if (alike(side, b.side[f])) {
        if (faces.count(f) && found.own.empty())
          found.side = b.side[f];
        (faces.count(f) ? found.own : found.others).push_back(b.face[f]);
      }
    return found;
  }

  // The next place. All that was there before is another face.
  Level after(const Faces &b, const Numbers &faces, const gp_Vec &by) const {
    Level next{moved(side, by), {}, {}};
    gp_Trsf place;
    place.SetTranslation(by);
    for (const int f : faces)
      next.own.push_back(TopoDS::Face(b.face[f].Moved(place)));
    for (int f = 0; f < int(b.face.size()); ++f)
      if (alike(next.side, b.side[f]))
        next.others.push_back(b.face[f]);
    return next;
  }
};

// These faces, by their surfaces.
static std::vector<Level> levels_of(const Faces &b, const Numbers &faces) {
  std::vector<Level> levels;
  for (const int first : faces)
    if (std::none_of(levels.begin(), levels.end(),
                     [&](const Level &level) { return alike(level.side, b.side[first]); }))
      levels.push_back(Level{b.side[first], {}, {}}.with(b, faces));
  return levels;
}

// Whether the surface of a face contains a direction everywhere.
static bool straight(const Surface &s, const gp_Dir &way) {
  return s.type == GeomAbs_Plane ? std::abs(s.out.Dot(way)) < 1e-9
                                 : s.type == GeomAbs_Cylinder &&
                                       s.axis.Direction().IsParallel(way, 1e-9);
}

// Whether a face only slides along the faces beside it on its way, and nothing begins or ends
// there. Then the kernel can move it. Beside a cone that is not relied on.
static bool steady(const Faces &b, int face, const Way &way) {
  const auto &s = b.side[face];
  double lean = 0;
  Numbers beside;
  for (const int m : b.at[face]) {
    const int f = b.meetings[m].across(face);
    const auto &t = b.side[f];
    beside.insert(f);
    if (s.type == GeomAbs_Cylinder) {
      if (t.type != GeomAbs_Plane || !t.out.IsParallel(s.axis.Direction(), 1e-9))
        return false;
    } else if (!straight(t, s.out)) {
      if (t.type != GeomAbs_Plane || b.meetings[m].smooth())
        return false;
      lean = std::max(lean, std::abs(way.by) / std::tan(std::acos(std::abs(t.out.Dot(s.out)))));
    }
  }
  if (lean > 0) {
    // Beside a leaning face it gets smaller or larger. No part of it may run out.
    GProp_GProps border;
    BRepGProp::LinearProperties(b.face[face], border);
    if (lean > 0.99 * area(b.face[face]) / border.Mass())
      return false;
    for (const int m : b.at[face])
      if (GCPnts_AbscissaPoint::Length(BRepAdaptor_Curve(b.meetings[m].edge)) < 4 * lean)
        return false;
  }
  const double near = lean + 1e-6;
  auto around = box(way.swept);
  around.Enlarge(near);
  const auto met = [&](const TopoDS_Shape &other) {
    return !around.IsOut(box(other)) && gap(other, way.swept) <= near;
  };
  TopTools_IndexedMapOfShape corners, own;
  TopExp::MapShapes(b.face[face], TopAbs_VERTEX, corners);
  TopExp::MapShapes(b.face[face], TopAbs_EDGE, own);
  for (int f = 0; f < int(b.face.size()); ++f) {
    if (f == face)
      continue;
    if (!beside.count(f)) {
      // Two faces may share a corner with the moved one and nothing else.
      if (met(b.face[f]))
        return false;
      continue;
    }
    for (TopExp_Explorer ex(b.face[f], TopAbs_EDGE); ex.More(); ex.Next()) {
      const auto edge = TopoDS::Edge(ex.Current());
      if (own.Contains(edge) || BRep_Tool::Degenerated(edge))
        continue;
      const bool one = corners.Contains(TopExp::FirstVertex(edge)),
                 other = corners.Contains(TopExp::LastVertex(edge));
      if (!one && !other) {
        if (met(edge))
          return false;
      } else if (!one || !other) {
        if (met(one ? TopExp::LastVertex(edge) : TopExp::FirstVertex(edge)))
          return false;
      } else if (!BRep_Tool::IsClosed(edge, b.face[f]))
        return false;
    }
  }
  return true;
}

// Whether a face and the border of a piece have a part in common.
static bool begins_at(const TopoDS_Shape &piece, const TopoDS_Face &face, const Surface &s) {
  for (TopExp_Explorer ex(piece, TopAbs_FACE); ex.More(); ex.Next()) {
    const auto one = TopoDS::Face(ex.Current());
    const auto t = side_of(one);
    // Either one can have a hole where the other has its point.
    if (t.type == s.type && std::abs(t.radius - s.radius) < ALIKE &&
        (s.type != GeomAbs_Plane || t.out.IsParallel(s.out, 1e-6)) &&
        (passes(face, t.on) || passes(one, s.on)))
      return true;
  }
  return false;
}

static bool plain(const TopoDS_Edge &edge) {
  const auto type = BRepAdaptor_Curve(edge).GetType();
  return type == GeomAbs_Line || type == GeomAbs_Circle;
}

// The wall above or below an edge of a face that moves along one beside it. Around a whole circle
// it is made from the surface of that one: from the circle it could begin elsewhere or go the other
// way around, and the two have to join. From the edge of a slanted face it would be no cylinder.
static TopoDS_Shape wall_at(const Faces &b, const Meeting &meeting, int beside, const gp_Vec &along,
                            double size) {
  if (b.side[beside].type == GeomAbs_Cylinder &&
      (BRep_Tool::IsClosed(meeting.edge) || !plain(meeting.edge)))
    return spread_out(b.face[beside], b.side[beside], size);
  return BRepPrimAPI_MakePrism(meeting.edge, along).Shape();
}

static std::vector<TopoDS_Shape> cut_up(const TopoDS_Shape &block,
                                        const std::vector<TopoDS_Shape> &tools) {
  if (tools.empty())
    return {block};
  BRepAlgoAPI_Splitter op;
  op.SetArguments(list({block}));
  op.SetTools(list(tools));
  op.Build();
  made(op.IsDone() && !op.HasErrors(), "the room that a face passes over cannot be cut out");
  return solids(op.Shape());
}

// Whether two solids lie against each other.
static bool joins(const TopoDS_Shape &one, const TopoDS_Shape &other) {
  const auto around = faces_of(other);
  std::vector<TopoDS_Face> faces;
  for (int i = 1; i <= around.Extent(); ++i)
    faces.push_back(TopoDS::Face(around(i)));
  for (TopExp_Explorer ex(one, TopAbs_FACE); ex.More(); ex.Next())
    if (shares(TopoDS::Face(ex.Current()), faces))
      return true;
  return false;
}

// A face beside moved ones, where it begins there, and on which side of it the room lies.
struct Wall {
  Surface side;
  bool material;
  std::vector<TopoDS_Edge> from;
  Numbers faces; // the moved ones
};

// What the border of a piece is to the room.
enum class Border { END, WALL, BEHIND, AWAY, WRONG };

// A wall that begins at a moved face ends the room there. A groove that gets narrower closes where
// its walls meet, and from there on nothing keeps the room on one side of them. So it goes on where
// it gets behind such a wall. It is not clear what it does where it goes away from one there, or
// comes to the wrong side of one where that begins.
static std::pair<Border, const Wall *> border_of(const TopoDS_Face &border,
                                                 const std::vector<Wall> &walls) {
  const auto here = side_of(border);
  for (const auto &wall : walls) {
    if (wall.side.type != here.type)
      continue;
    const auto out = out_at(wall.side, here.on);
    if (!out)
      continue;
    const bool inside = (out->Dot(gp_Vec(here.out)) > 0) == wall.material;
    for (TopExp_Explorer ex(border, TopAbs_EDGE); ex.More(); ex.Next()) {
      const auto edge = TopoDS::Edge(ex.Current());
      if (!BRep_Tool::Degenerated(edge) &&
          std::any_of(wall.from.begin(), wall.from.end(),
                      [&](const TopoDS_Edge &from) { return passes(from, middle_of(edge)); }))
        return {inside ? Border::WALL : Border::WRONG, &wall};
    }
    return {inside ? Border::AWAY : Border::BEHIND, &wall};
  }
  return {Border::END, nullptr};
}

// Whether a cylinder begins and ends at a point.
static bool on_seam(const TopoDS_Face &face, const gp_Pnt &p) {
  const BRepAdaptor_Surface surface(face, false);
  if (surface.GetType() != GeomAbs_Cylinder)
    return false;
  double u, v;
  ElSLib::Parameters(surface.Cylinder(), p, u, v);
  return std::min(u, 2 * M_PI - u) * surface.Cylinder().Radius() < ALIKE;
}

// The pieces that begin at one of these faces, when a block is cut up by these tools, and those
// behind a wall that has ended. There is no answer when it is not clear where one ends.
static std::optional<std::vector<TopoDS_Shape>>
pieces_at(const TopoDS_Shape &block, const std::vector<TopoDS_Shape> &tools, const Faces &b,
          const Numbers &faces, const std::vector<Wall> &walls = {}, bool strict = false) {
  std::vector<TopoDS_Shape> found;
  if (tools.empty())
    return {{block}};
  auto left = cut_up(block, tools);
  std::vector<TopoDS_Shape> open;
  const auto take = [&](const auto &wanted) {
    const auto rest = std::stable_partition(left.begin(), left.end(),
                                            [&](const TopoDS_Shape &one) { return !wanted(one); });
    open.insert(open.end(), rest, left.end());
    left.erase(rest, left.end());
  };
  take([&](const TopoDS_Shape &piece) {
    return std::any_of(faces.begin(), faces.end(),
                       [&](int f) { return begins_at(piece, b.face[f], b.side[f]); });
  });
  std::vector<std::pair<TopoDS_Face, const Wall *>> away, ends;
  while (!open.empty()) {
    const auto piece = open.back();
    open.pop_back();
    found.push_back(piece);
    if (walls.empty())
      continue;
    for (TopExp_Explorer ex(piece, TopAbs_FACE); ex.More(); ex.Next()) {
      const auto border = TopoDS::Face(ex.Current());
      const auto [kind, wall] = border_of(border, walls);
      if (strict && kind == Border::WRONG)
        return {};
      if (strict && kind == Border::AWAY)
        away.push_back({border, wall});
      if (strict && kind == Border::WALL)
        ends.push_back({border, wall});
      if (kind == Border::BEHIND)
        take([&](const TopoDS_Shape &one) { return faces_of(one).Contains(border); });
    }
  }
  const auto next_to = [](const TopoDS_Face &one, const TopoDS_Face &other, bool only_seam) {
    TopTools_IndexedMapOfShape edges;
    TopExp::MapShapes(one, TopAbs_EDGE, edges);
    for (TopExp_Explorer ex(other, TopAbs_EDGE); ex.More(); ex.Next())
      if (edges.Contains(ex.Current()) &&
          (!only_seam || on_seam(one, middle_of(TopoDS::Edge(ex.Current())))))
        return true;
    return false;
  };
  // A wall goes on where the kernel begins to count around it, and one beside two of the faces
  // where what was between them has closed.
  for (size_t i = 0; i < ends.size(); ++i) {
    const TopoDS_Face end = ends[i].first;
    const Wall *wall = ends[i].second;
    const bool only_seam = wall->faces.size() < 2;
    const auto rest = std::stable_partition(away.begin(), away.end(), [&](const auto &one) {
      return one.second != wall || !next_to(one.first, end, only_seam);
    });
    ends.insert(ends.end(), rest, away.end());
    away.erase(rest, away.end());
  }
  for (const auto &one : away)
    if (std::any_of(left.begin(), left.end(), [&](const TopoDS_Shape &piece) {
          return faces_of(piece).Contains(one.first);
        }))
      return {};
  return found;
}

// Whether a face on its way comes to one that it does not border on.
static bool meets_more(const Faces &b, int face, const TopoDS_Shape &swept) {
  Numbers beside{face};
  for (const int m : b.at[face])
    beside.insert(b.meetings[m].across(face));
  auto around = box(swept);
  around.Enlarge(1e-6);
  for (int f = 0; f < int(b.face.size()); ++f)
    if (!beside.count(f) && !around.IsOut(box(b.face[f])) && gap(b.face[f], swept) <= 1e-6)
      return true;
  return false;
}

// What limits the room that a flat face or a cylinder passes over. There are two answers, and each
// is a part of the room. One ends at the faces of the body, and at the faces beside the moved one,
// carried on. That follows a boss on the face, or a hole in it, where those get narrower. The other
// ends only at the faces beside, and goes on behind what lies in the way.
struct Limits {
  Limits(const Faces &b, int face, double by) : b(b), face(face), by(by) {
    const auto &one = b.face[face];
    const auto border = BRepTools::OuterWire(one);
    if (b.side[face].type == GeomAbs_Plane)
      for (TopExp_Explorer ex(one, TopAbs_WIRE); ex.More(); ex.Next())
        if (!ex.Current().IsSame(border))
          look(ex.Current());
  }

  // Whether the wall at a meeting limits the first answer. What stands on the face is there already
  // when it moves out, and so is what lies beneath it when it moves in.
  bool first(int m) const {
    const auto &meeting = b.meetings[m];
    return by > 0 ? b.side[face].type != GeomAbs_Plane || !meeting.inner() : !meeting.outer();
  }
  bool second(int m) const { return !gone.count(m); }

private:
  // A hole in the face that comes out in another one on the way, or a boss that ends in a wall, is
  // gone behind that.
  void look(const TopoDS_Shape &wire) {
    TopTools_IndexedMapOfShape edges;
    TopExp::MapShapes(wire, TopAbs_EDGE, edges);
    const auto &s = b.side[face];
    gp_Trsf upright;
    upright.SetTransformation(gp_Ax3(s.on, s.out));
    Numbers rim, walls;
    for (const int m : b.at[face])
      if (edges.Contains(b.meetings[m].edge)) {
        // A hole gets deeper when the face moves out, and a boss higher when it moves in.
        if (!(by > 0 ? b.meetings[m].inner() : b.meetings[m].outer()))
          return;
        rim.insert(m);
        walls.insert(b.meetings[m].across(face));
      }
    for (const int f : walls) {
      Bnd_Box around;
      BRepBndLib::AddOptimal(b.face[f].Moved(upright), around, false, false);
      if (by > 0 ? around.CornerMax().Z() > by - ALIKE : around.CornerMin().Z() < by + ALIKE)
        return;
      for (const int m : b.at[f]) {
        const auto &end = b.meetings[m];
        if (!rim.count(m) && !walls.count(end.across(f)) && !(by > 0 ? end.inner() : end.outer()))
          return;
      }
    }
    gone.insert(rim.begin(), rim.end());
  }

  const Faces &b;
  int face;
  double by;
  Numbers gone;
};

// Whether a piece goes on up to where the block was made to end, `size` from the face.
static bool endless(const std::vector<TopoDS_Shape> &pieces, const Surface &s, double size) {
  const bool flat = s.type == GeomAbs_Plane;
  gp_Trsf upright;
  upright.SetTransformation(flat ? gp_Ax3(s.on, s.out)
                                 : gp_Ax3(foot(s.on, s.axis), s.axis.Direction()));
  const auto far = [&](const gp_Pnt &p) {
    return (flat ? std::max(std::abs(p.X()), std::abs(p.Y())) : std::abs(p.Z())) > 0.999999 * size;
  };
  for (const auto &piece : pieces)
    for (TopExp_Explorer ex(piece, TopAbs_VERTEX); ex.More(); ex.Next())
      if (far(BRep_Tool::Pnt(TopoDS::Vertex(ex.Current())).Transformed(upright)))
        return true;
  return false;
}

// The pieces of the block that begin at these faces of one surface, up to the faces beside them,
// carried on. There is no answer when those do not end it.
static std::optional<std::vector<TopoDS_Shape>> room_of(const Faces &b, const Numbers &faces,
                                                        const Way &way, double size) {
  const int face = *faces.begin();
  const auto &s = b.side[face];
  const bool flat = s.type == GeomAbs_Plane;
  const auto along = times(s.out, way.by);
  bool upright = flat;
  for (const int f : faces)
    for (const int m : b.at[f])
      upright = upright && straight(b.side[b.meetings[m].across(f)], s.out);
  // Between upright faces the block is no wider than the face, unless a whole circle ends it.
  TopoDS_Shape block = way.block;
  TopTools_IndexedMapOfShape outline;
  const auto border = BRepTools::OuterWire(b.face[face]);
  const TopExp_Explorer first(border, TopAbs_EDGE);
  if (faces.size() == 1 && upright && !BRep_Tool::IsClosed(TopoDS::Edge(first.Current()))) {
    TopExp::MapShapes(border, TopAbs_EDGE, outline);
    BRepBuilderAPI_MakeFace all(gp_Pln(s.on, s.out), TopoDS::Wire(border.Oriented(TopAbs_FORWARD)));
    made(all.IsDone(), "a face without its holes cannot be made");
    block = BRepPrimAPI_MakePrism(all.Face(), along).Shape();
  }
  std::vector<TopoDS_Shape> body{b.shape}, beside;
  Numbers in_body, in_beside;
  std::vector<Wall> near_walls, far_walls;
  const auto add = [&](std::vector<Wall> &walls, const Meeting &meeting, int one, int f) {
    if (meeting.smooth())
      return;
    for (auto &wall : walls)
      if (wall.material == meeting.outer() && alike(wall.side, b.side[f])) {
        wall.from.push_back(meeting.edge);
        wall.faces.insert(one);
        return;
      }
    walls.push_back({b.side[f], meeting.outer(), {meeting.edge}, {one}});
  };
  bool more = false;
  for (const int one : faces) {
    const Limits limits(b, one, way.by);
    for (const int m : b.at[one]) {
      const auto &meeting = b.meetings[m];
      if (outline.Contains(meeting.edge))
        continue;
      const int f = meeting.across(one);
      if (!upright && limits.first(m))
        add(near_walls, meeting, one, f);
      if (!upright && limits.second(m))
        add(far_walls, meeting, one, f);
      const bool near = limits.first(m) && (upright || in_body.insert(f).second),
                 far = limits.second(m) && (upright || in_beside.insert(f).second);
      if (!near && !far)
        continue;
      TopoDS_Shape wall;
      if (upright)
        wall = wall_at(b, meeting, f, along, size);
      else {
        auto from = b.side[f];
        if (from.type == GeomAbs_Plane)
          from.on.Translate(times(from.out, gp_Vec(s.on, from.on).Dot(gp_Vec(from.out))) -
                            gp_Vec(s.on, from.on));
        wall = spread_out(b.face[f], from, size);
      }
      if (near)
        body.push_back(wall);
      if (far)
        beside.push_back(wall);
    }
    // How a boss that gets wider goes on behind a wall is not specified.
    if (!more && (flat || way.by < 0))
      more = meets_more(
          b, one, one == face ? way.swept : BRepPrimAPI_MakePrism(b.face[one], along).Shape());
  }
  const auto pieces = [&](const std::vector<TopoDS_Shape> &tools, const std::vector<Wall> &walls,
                          bool strict) {
    auto found = pieces_at(block, tools, b, faces, walls, strict);
    if (!found || way.core.IsNull())
      return found;
    // Behind what a hole ended in, there is nothing yet within its old wall.
    const auto around = *found;
    for (const auto &part : cut_up(way.core, tools))
      if (!begins_at(part, b.face[face], s) &&
          std::any_of(around.begin(), around.end(),
                      [&](const TopoDS_Shape &piece) { return joins(part, piece); }))
        found->push_back(part);
    return found;
  };
  std::vector<TopoDS_Shape> all;
  if (more || !upright) {
    const auto whole = pieces(beside, far_walls, flat);
    // Only a hole that gets wider can go on right through the part.
    if (!whole || ((flat || way.by > 0) && endless(*whole, s, size / 2)))
      return {};
    all = *whole;
  }
  auto found = *pieces(body, near_walls, false);
  if (more)
    found.insert(found.end(), all.begin(), all.end());
  made(!found.empty(), "a face passes over nothing");
  return found;
}

// The room that a face passes over. `level` are the faces that go with it in its plane. When a hole
// or a groove between two of them closes, they grow together. So those that share a wall go
// at once, unless their walls all go straight up. `done` gets the faces that the room is for.
static std::vector<TopoDS_Shape> room(const Faces &b, int face, const Numbers &level,
                                      const Way &way, double size, Numbers &done) {
  const auto &s = b.side[face];
  const auto upright = [&](int f) {
    return std::all_of(b.at[f].begin(), b.at[f].end(), [&](int m) {
      return straight(b.side[b.meetings[m].across(f)], s.out);
    });
  };
  const auto share = [&](int f, int other) {
    for (const int m : b.at[f])
      for (const int n : b.at[other])
        if (alike(b.side[b.meetings[m].across(f)], b.side[b.meetings[n].across(other)]))
          return true;
    return false;
  };
  done = {face};
  if (s.type == GeomAbs_Plane && !upright(face))
    for (size_t before = 0; before < done.size();) {
      before = done.size();
      for (const int f : level)
        if (!done.count(f) && !upright(f) &&
            std::any_of(done.begin(), done.end(), [&](int one) { return share(one, f); }))
          done.insert(f);
    }
  const auto found = room_of(b, done, way, size);
  require(found.has_value(), "the faces do not meet again");
  return *found;
}

static bool thick(const Surface &s) {
  return s.type == GeomAbs_Torus && s.radius <= s.minor + ALIKE;
}

// Whether the kernel is not asked to move faces of this body, and the edit is put together from
// other operations. That is so when two rounds meet at a corner and leave its third edge sharp.
// It is also so when a boss stands flush on the round end of an arm: the side of the arm runs
// smoothly into the wall of the boss there, between an outer edge and an inner one. And it is so
// with a cone, where a cylinder is cut by another one or by a slanted face, and with a ring whose
// tube is wider than its hole.
static bool stuck(const Faces &b) {
  if (std::any_of(b.side.begin(), b.side.end(),
                  [](const Surface &s) { return s.type == GeomAbs_Cone || thick(s); }))
    return true;
  if (std::any_of(b.meetings.begin(), b.meetings.end(),
                  [](const Meeting &m) { return !plain(m.edge); }))
    return true;
  TopTools_IndexedMapOfShape corners;
  TopExp::MapShapes(b.shape, TopAbs_VERTEX, corners);
  struct Count {
    int smooth = 0, outer = 0, inner = 0;
  };
  std::vector<Count> count(corners.Extent() + 1);
  for (const auto &m : b.meetings)
    for (TopExp_Explorer ex(m.edge, TopAbs_VERTEX); ex.More(); ex.Next()) {
      auto &here = count[corners.FindIndex(ex.Current())];
      ++(m.smooth() ? here.smooth : m.outer() ? here.outer : here.inner);
    }
  return std::any_of(count.begin(), count.end(), [](const Count &c) {
    return (c.smooth > 1 && c.outer + c.inner > 0) || (c.smooth > 0 && c.outer > 0 && c.inner > 0);
  });
}

// Whether two faces around a moved one run smoothly into each other, or it is round itself.
static bool rounded(const Faces &b, int face) {
  if (b.side[face].type != GeomAbs_Plane)
    return true;
  Numbers beside;
  for (const int m : b.at[face])
    beside.insert(b.meetings[m].across(face));
  return std::any_of(b.meetings.begin(), b.meetings.end(), [&](const Meeting &m) {
    return m.smooth() && beside.count(m.faces[0]) && beside.count(m.faces[1]);
  });
}

// Have the kernel move a face. It takes one solid at a time. Nothing comes back when it cannot, or
// when what comes back is not the body.
static TopoDS_Shape offset(const Faces &b, int face, double by) {
  TopoDS_Compound all;
  BRep_Builder builder;
  builder.MakeCompound(all);
  for (const auto &piece : solids(b.shape)) {
    if (!faces_of(piece).Contains(b.face[face])) {
      builder.Add(all, piece);
      continue;
    }
    BRepOffset_MakeOffset op;
    op.Initialize(piece, 0, Precision::Confusion(), BRepOffset_Skin, true, false,
                  GeomAbs_Intersection);
    op.SetOffsetOnFace(b.face[face], by);
    op.MakeOffsetShape();
    if (!op.IsDone() || !solid(op.Shape()))
      return {};
    for (const auto &result : solids(op.Shape()))
      builder.Add(all, result);
  }
  return all;
}

// Move a face and, where they pass over the same room, others of its `level`. `done` gets the ones
// that have moved. Where the kernel has no way of its own to do that, the room that the face passes
// over is added or taken away.
static TopoDS_Shape gone_along(const Faces &b, int face, const Numbers &level, const Way &way,
                               double size, Numbers &done) {
  done = {face};
  const bool free = steady(b, face, way);
  if (free && !stuck(b) && rounded(b, face))
    if (const auto moved = offset(b, face, way.by); !moved.IsNull())
      return joined(moved);
  const bool swept = free && std::all_of(b.at[face].begin(), b.at[face].end(), [&](int m) {
                       return straight(b.side[b.meetings[m].across(face)], b.side[face].out) &&
                              !BRep_Tool::IsClosed(b.meetings[m].edge);
                     });
  const auto passed =
      list(swept ? std::vector<TopoDS_Shape>{way.swept} : room(b, face, level, way, size, done));
  return joined(way.by > 0 ? combined<BRepAlgoAPI_Fuse>(b.shape, passed)
                           : combined<BRepAlgoAPI_Cut>(b.shape, passed));
}

static int borders(const TopoDS_Face &face) {
  int count = 0;
  for (TopExp_Explorer ex(face, TopAbs_WIRE); ex.More(); ex.Next())
    ++count;
  return count;
}

// The faces of all bosses, or blind holes, within the outline of a flat face that end before it
// has moved by `by`.
static Numbers passed(const Faces &b, int face, double by) {
  const auto &s = b.side[face];
  TopTools_IndexedMapOfShape outline;
  TopExp::MapShapes(BRepTools::OuterWire(b.face[face]), TopAbs_EDGE, outline);
  gp_Trsf upright;
  upright.SetTransformation(gp_Ax3(s.on, s.out));
  Numbers found;
  for (const int first : b.at[face]) {
    if (outline.Contains(b.meetings[first].edge))
      continue;
    Numbers one;
    std::vector<int> open{b.meetings[first].across(face)};
    bool whole = true;
    while (whole && !open.empty()) {
      const int f = open.back();
      open.pop_back();
      if (f == face || !one.insert(f).second)
        continue;
      Bnd_Box around;
      BRepBndLib::AddOptimal(b.face[f].Moved(upright), around, false, false);
      const double low = around.CornerMin().Z(), high = around.CornerMax().Z();
      // What stands in a face at the end goes on beyond it.
      whole = low > std::min(by, 0.) - ALIKE && high < std::max(by, 0.) + ALIKE &&
              (borders(b.face[f]) == 1 || b.side[f].type != GeomAbs_Plane ||
               !b.side[f].out.IsEqual(s.out, 1e-6));
      for (const int m : b.at[f]) {
        whole = whole && !outline.Contains(b.meetings[m].edge);
        open.push_back(b.meetings[m].across(f));
      }
    }
    if (whole)
      found.insert(one.begin(), one.end());
  }
  return found;
}

// How far a flat face can go along its normal in one go, up to `by`. A boss with a hole, or a
// pocket with an island, ends in a face like this one. From there on both are one face, and what
// stands in that one goes on. A face that reaches out of the outline of this one is only passed.
static double next_level(const Faces &b, int face, double by) {
  const auto &s = b.side[face];
  gp_Trsf upright;
  upright.SetTransformation(gp_Ax3(s.on, s.out));
  const auto seen = [&](const TopoDS_Face &one) {
    Bnd_Box around;
    BRepBndLib::AddOptimal(one.Moved(upright), around, false, false);
    return around;
  };
  const auto outline = seen(b.face[face]);
  const auto within = [&](const TopoDS_Face &one) {
    const auto own = seen(one);
    const auto low = own.CornerMin(), high = own.CornerMax(), from = outline.CornerMin(),
               to = outline.CornerMax();
    return low.X() > from.X() - ALIKE && low.Y() > from.Y() - ALIKE && high.X() < to.X() + ALIKE &&
           high.Y() < to.Y() + ALIKE;
  };
  for (int f = 0; f < int(b.face.size()); ++f) {
    const auto &t = b.side[f];
    if (t.type != GeomAbs_Plane || !t.out.IsEqual(s.out, 1e-6))
      continue;
    const double level = gp_Vec(s.on, t.on).Dot(gp_Vec(s.out));
    if (borders(b.face[f]) > 1 && level * by > 0 && std::abs(level) > ALIKE &&
        std::abs(level) < std::abs(by) - ALIKE && within(b.face[f]))
      by = level;
  }
  return by;
}

// Move flat faces of one plane along its normal. `level` goes with them.
static TopoDS_Shape pushed(TopoDS_Shape body, Level &level, double by) {
  for (int step = 0; std::abs(by) > 1e-9; ++step) {
    Faces b(body);
    require(step <= int(b.face.size()), "a face cannot be followed");
    Numbers faces = level.in(b);
    // An earlier step can have left nothing of them.
    if (faces.empty()) {
      level.own.clear();
      return body;
    }
    double now = by;
    for (const int f : faces)
      now = next_level(b, f, now);
    Numbers ended;
    for (const int f : faces)
      for (const int gone : passed(b, f, now))
        ended.insert(gone);
    if (!ended.empty()) {
      body = without(body, b.shapes(ended));
      continue;
    }
    const double size = 2 * reach_of(body) + 20 * std::abs(now);
    const auto along = times(level.side.out, now);
    const Level next = level.after(b, faces, along);
    while (!faces.empty()) {
      const int face = *faces.begin();
      const auto whole = spread_out(b.face[face], b.side[face], size);
      const Way way{now, BRepPrimAPI_MakePrism(whole, along).Shape(),
                    BRepPrimAPI_MakePrism(b.face[face], along).Shape()};
      Numbers done;
      body = gone_along(b, face, faces, way, 2 * size, done);
      level.own.clear();
      for (const int f : faces)
        if (!done.count(f))
          level.own.push_back(b.face[f]);
      if (level.own.empty())
        break;
      b = Faces(body);
      faces = level.in(b);
    }
    level = next;
    by -= now;
  }
  return body;
}

// Give the named parts of a cylinder another radius.
static TopoDS_Shape widened(TopoDS_Shape body, Level level, double radius) {
  const auto &s = level.side;
  if (std::abs(radius - s.radius) < 1e-9)
    return body;
  while (!level.own.empty()) {
    const Faces b(body);
    const Numbers faces = level.in(b);
    if (faces.empty())
      break;
    const int face = *faces.begin();
    const double size = 2 * reach_of(body) + 20 * radius;
    const auto rod = [&](double r, double from, double to) {
      const gp_Ax2 base(foot(b.side[face].on, s.axis).Translated(times(s.axis.Direction(), from)),
                        s.axis.Direction(), s.zero);
      return BRepPrimAPI_MakeCylinder(base, r, to - from).Shape();
    };
    const auto tube = [&](double from, double to) {
      return BRepAlgoAPI_Cut(rod(std::max(radius, s.radius), from, to),
                             rod(std::min(radius, s.radius), from, to))
          .Shape();
    };
    double low = 1e100, high = -1e100;
    for (TopExp_Explorer ex(b.face[face], TopAbs_VERTEX); ex.More(); ex.Next()) {
      const double at = gp_Vec(foot(b.side[face].on, s.axis),
                               BRep_Tool::Pnt(TopoDS::Vertex(ex.Current())))
                            .Dot(gp_Vec(s.axis.Direction()));
      low = std::min(low, at);
      high = std::max(high, at);
    }
    const Way way{s.hollow ? s.radius - radius : radius - s.radius, tube(-size, size),
                  tube(low, high),
                  s.hollow && radius > s.radius ? rod(s.radius, -size, size) : TopoDS_Shape()};
    Numbers done;
    body = gone_along(b, face, faces, way, 2 * size, done);
    level.own.clear();
    for (const int f : faces)
      if (!done.count(f))
        level.own.push_back(b.face[f]);
  }
  return body;
}

// Moving a whole feature.

static bool overlap(const TopoDS_Shape &a, const TopoDS_Shape &b) {
  if (box(a).IsOut(box(b)))
    return false;
  const auto both = BRepAlgoAPI_Common(a, b).Shape();
  return solid(both) && volume(both) > 1e-6 * std::min(volume(a), volume(b));
}

// What a feature takes up or leaves open: at its place, and without an end where only faces of the
// part ended it.
struct Tool {
  bool hollow;
  TopoDS_Shape own, endless;
  std::vector<Surface> ends; // for one that goes through, what it comes out of
};

static Tool tool_of(const Faces &b, const Numbers &faces, bool hollow, const TopoDS_Shape &own,
                    double size, bool beside = false) {
  std::vector<TopoDS_Shape> walls;
  for (const int f : faces) {
    const auto &s = b.side[f];
    // Where a face runs on smoothly into the next one, it ends there.
    std::vector<gp_Pnt> ends;
    std::optional<gp_Dir> along;
    for (const int m : b.at[f]) {
      const BRepAdaptor_Curve curve(b.meetings[m].edge);
      if (b.meetings[m].smooth() && curve.GetType() == GeomAbs_Line) {
        along = curve.Line().Direction();
        ends.push_back(middle_of(b.meetings[m].edge));
      }
    }
    if (!along || (s.type != GeomAbs_Plane && s.type != GeomAbs_Cylinder)) {
      walls.push_back(spread_out(b.face[f], s, size));
      continue;
    }
    if (s.type == GeomAbs_Cylinder) {
      double u0, u1, v0, v1;
      BRepTools::UVBounds(b.face[f], u0, u1, v0, v1);
      const auto cylinder = BRepAdaptor_Surface(b.face[f]).Cylinder();
      walls.push_back(BRepBuilderAPI_MakeFace(new Geom_CylindricalSurface(cylinder), u0, u1,
                                              v0 - size, v1 + size, Precision::Confusion())
                          .Face());
      continue;
    }
    const gp_Ax3 axes(s.on, s.out, *along);
    double low = -size, high = size;
    for (const auto &end : ends) {
      const double at = gp_Vec(s.on, end).Dot(gp_Vec(axes.YDirection()));
      if (at < 0)
        low = std::max(low, at);
      else
        high = std::min(high, at);
    }
    walls.push_back(BRepBuilderAPI_MakeFace(new Geom_Plane(axes), -size, size, low, high,
                                            Precision::Confusion())
                        .Face());
  }
  // Cut a block that is larger than the part along all walls, and keep the pieces in which the
  // feature lies. Of several that meet, those of one lie beside its walls.
  const auto lies = [&](const TopoDS_Shape &piece) {
    return !beside || std::any_of(faces.begin(), faces.end(), [&](int f) {
      const auto out = out_at(b.side[f], b.side[f].on);
      if (!out)
        return false;
      const auto near = b.side[f].on.Translated(times(gp_Dir(*out), 1e-6 * size));
      return BRepClass3d_SolidClassifier(piece, near, 1e-9).State() == TopAbs_IN;
    });
  };
  auto around = box(own);
  around.Enlarge(size / 4);
  BRepAlgoAPI_Splitter op;
  op.SetArguments(list({BRepPrimAPI_MakeBox(around.CornerMin(), around.CornerMax()).Shape()}));
  op.SetTools(list(walls));
  op.Build();
  made(op.IsDone() && !op.HasErrors(), "the faces of a feature cannot be carried on");
  std::vector<TopoDS_Shape> kept;
  for (const auto &piece : solids(op.Shape()))
    if (overlap(piece, own) && lies(piece))
      kept.push_back(piece);
  made(!kept.empty(), "the faces of a feature enclose nothing");
  if (kept.size() == 1)
    return {hollow, own, kept[0], {}};
  const TopoDS_Shape first = kept[0];
  kept.erase(kept.begin());
  return {hollow, own, joined(combined<BRepAlgoAPI_Fuse>(first, list(kept))), {}};
}

// Put a feature on a body again. Its walls end where they first come out of the material, or into
// it.
static TopoDS_Shape put_on(const TopoDS_Shape &body, const Tool &tool, const gp_Vec &by) {
  gp_Trsf place;
  place.SetTranslation(by);
  const auto own = placed(tool.own, place), endless = placed(tool.endless, place);
  std::vector<TopoDS_Shape> kept;
  const auto pieces = solids(tool.hollow ? BRepAlgoAPI_Common(endless, body).Shape()
                                         : BRepAlgoAPI_Cut(endless, body).Shape());
  for (const auto &piece : pieces)
    if (overlap(piece, own))
      kept.push_back(piece);
  if (kept.empty() && !tool.ends.empty() && tool.hollow) {
    // Beside a curved face a hole can come out much higher or lower than before.
    std::optional<double> least;
    for (const auto &piece : pieces)
      for (TopExp_Explorer ex(piece, TopAbs_FACE); ex.More(); ex.Next()) {
        const auto side = side_of(TopoDS::Face(ex.Current()));
        if (std::none_of(tool.ends.begin(), tool.ends.end(),
                         [&](const Surface &end) { return alike(end, side); }))
          continue;
        if (const double off = gap(piece, own); !least || off < *least) {
          least = off;
          kept = {piece};
        }
        break;
      }
    // Or on another step of the part.
    require(!kept.empty() || pieces.size() < 2, "a hole with more than one place to go on");
    if (kept.empty())
      kept = pieces;
  }
  if (kept.empty())
    return body;
  const bool all = kept.size() == pieces.size();
  if (!tool.hollow)
    return joined(combined<BRepAlgoAPI_Fuse>(body, list(kept)));
  return joined(combined<BRepAlgoAPI_Cut>(body, all ? list({endless}) : list(kept)));
}

// Faces that are named together and hang together. Faces within the outline of a flat one hang
// together on their own, and belong to what stands in it.
struct Group {
  Numbers faces;
  int within = -1;
  enum { HOLLOW, BOSS, LOOSE } kind = LOOSE;
  std::vector<Numbers> parts; // the faces of each, for several that meet
  std::vector<Surface> ends; // for one that goes through, what it comes out of
};

static bool curved(const Faces &b, const Numbers &faces) {
  return std::any_of(faces.begin(), faces.end(),
                     [&](int f) { return b.side[f].type != GeomAbs_Plane; });
}

// A hole, a pocket or a slot has only outer edges with the rest of the part, and a boss only inner
// ones. What is flush with a side of the part is neither, and its faces move one by one.
static void classify(const Faces &b, const Numbers &named, Group &group) {
  bool dent = false, bulge = false;
  // With the faces that are not named, and with those that are but belong to another group.
  std::array<int, 2> outer{0, 0}, inner{0, 0}, all{0, 0};
  for (const int f : group.faces) {
    const bool round = b.side[f].type != GeomAbs_Plane;
    dent = dent || (round && b.side[f].hollow);
    bulge = bulge || (round && !b.side[f].hollow);
    for (const int m : b.at[f]) {
      const auto &meeting = b.meetings[m];
      const int other = meeting.across(f);
      if (group.faces.count(other)) {
        dent = dent || meeting.inner();
        bulge = bulge || meeting.outer();
        continue;
      }
      const int with = named.count(other);
      ++all[with];
      outer[with] += meeting.outer();
      inner[with] += meeting.inner();
    }
  }
  const int with = all[0] == 0;
  if (dent && outer[with] == all[with])
    group.kind = Group::HOLLOW;
  else if (bulge && all[with] && inner[with] == all[with])
    group.kind = Group::BOSS;
  else
    group.kind = Group::LOOSE;
}

static std::vector<Group> groups_of(const Faces &b, const Numbers &named) {
  // An edge on an inner border of a flat face, and that face.
  const auto host = [&](const Meeting &meeting) {
    for (const int f : meeting.faces) {
      if (b.side[f].type != GeomAbs_Plane)
        continue;
      const auto outline = BRepTools::OuterWire(b.face[f]);
      bool out = false;
      for (TopExp_Explorer ex(outline, TopAbs_EDGE); ex.More(); ex.Next())
        out = out || ex.Current().IsSame(meeting.edge);
      if (!out)
        return f;
    }
    return -1;
  };
  std::vector<Group> found;
  Numbers seen;
  for (const int first : named) {
    if (!seen.insert(first).second)
      continue;
    Group group;
    std::vector<int> open{first};
    while (!open.empty()) {
      const int f = open.back();
      open.pop_back();
      group.faces.insert(f);
      for (const int m : b.at[f]) {
        const int other = b.meetings[m].across(f);
        if (!named.count(other))
          continue;
        const int in = host(b.meetings[m]);
        if (in == other)
          group.within = other;
        if (in < 0 && seen.insert(other).second)
          open.push_back(other);
      }
    }
    found.push_back(group);
  }
  for (auto &group : found)
    classify(b, named, group);
  // What stands in another one comes after it.
  const auto depth = [&](const Group &group) {
    int deep = 0;
    for (int in = group.within; in >= 0 && deep <= int(found.size()); ++deep)
      for (const auto &other : found)
        if (other.faces.count(in)) {
          in = other.within;
          break;
        }
    return deep;
  };
  std::stable_sort(found.begin(), found.end(),
                   [&](const Group &a, const Group &c) { return depth(a) < depth(c); });
  return found;
}

// Take a hole, a pocket or a boss off a body. Its faces are named as they were in the body `b`.
static std::pair<TopoDS_Shape, std::vector<Tool>> without_group(const TopoDS_Shape &body,
                                                                const Faces &b, const Group &group,
                                                                double size) {
  const Faces now(body);
  const auto same = [&](const Numbers &some) {
    Numbers faces;
    for (const int f : some) {
      const int there = now.find(b.side[f], b.side[f].on);
      made(there >= 0, "a face is gone");
      faces.insert(there);
    }
    return faces;
  };
  const Numbers faces = same(group.faces);
  const auto healed = without(body, now.shapes(faces));
  const bool hollow = group.kind == Group::HOLLOW;
  const auto own = hollow ? BRepAlgoAPI_Cut(healed, body).Shape()
                          : BRepAlgoAPI_Cut(body, healed).Shape();
  made(solid(own), "the faces of a feature enclose nothing");
  // Without a hole there is more, and nothing less. Otherwise a face beside it has run on past it.
  const double least = 1e-6 * volume(body);
  const auto within = [&](const TopoDS_Shape &a, const TopoDS_Shape &c) {
    const auto rest = BRepAlgoAPI_Cut(a, c).Shape();
    return !solid(rest) || volume(rest) < least;
  };
  require(hollow ? within(body, healed) : within(healed, body),
          "a feature that does not come off alone");
  // Nor does a face go with it that is not its own.
  const Faces left(healed);
  for (size_t f = 0; f < now.face.size(); ++f)
    require(faces.count(f) || std::any_of(left.side.begin(), left.side.end(),
                                          [&](const Surface &s) { return alike(s, now.side[f]); }),
            "a feature that does not come off alone");
  // Several that meet are put on one by one, so that each goes on by itself. That is right as long
  // as its own walls enclose it. In a corner, one can end where another begins.
  std::vector<Tool> tools;
  if (group.parts.size() > 1)
    for (const auto &part : group.parts) {
      auto tool = tool_of(now, same(part), hollow, own, size, true);
      tool.own = BRepAlgoAPI_Common(tool.endless, own).Shape();
      const auto pieces = solids(BRepAlgoAPI_Common(tool.endless, healed).Shape());
      if (std::any_of(pieces.begin(), pieces.end(), [&](const TopoDS_Shape &piece) {
            return overlap(piece, tool.own) && !within(piece, own);
          })) {
        tools.clear();
        break;
      }
      tools.push_back(tool);
    }
  if (tools.empty())
    tools.push_back(tool_of(now, faces, hollow, own, size));
  for (auto &tool : tools)
    tool.ends = group.ends;
  return {healed, tools};
}

// The hole or slot to which a face belongs, with all others that it meets. If one of those stayed,
// its faces would run on without an end where this one was. It is not one that takes in a face for
// which `beside` holds.
template <typename Beside>
static std::optional<Group> cut_at(const Faces &b, int first, const Beside &beside) {
  Group all;
  Numbers seen;
  std::vector<int> open{first};
  while (!open.empty()) {
    const int start = open.back();
    open.pop_back();
    if (seen.count(start))
      continue;
    Group group;
    std::vector<int> next{start};
    while (!next.empty()) {
      const int f = next.back();
      next.pop_back();
      if (!group.faces.insert(f).second)
        continue;
      for (const int n : b.at[f])
        if (!b.meetings[n].outer())
          next.push_back(b.meetings[n].across(f));
    }
    seen.insert(group.faces.begin(), group.faces.end());
    classify(b, group.faces, group);
    if (group.kind != Group::HOLLOW ||
        std::any_of(group.faces.begin(), group.faces.end(), beside)) {
      if (start == first)
        return {};
      continue;
    }
    all.faces.insert(group.faces.begin(), group.faces.end());
    all.parts.push_back(group.faces);
    for (const int f : group.faces)
      for (const int n : b.at[f])
        open.push_back(b.meetings[n].across(f));
  }
  all.kind = Group::HOLLOW;
  return all;
}

// The holes and slots that cut one of these chamfers, or will when it has the size `wanted`.
static std::vector<Group> cuts_across(const Faces &b, const Blends &blends, double wanted) {
  std::vector<Group> found;
  Numbers seen;
  for (const auto &strip : blends.strips) {
    const auto on = [&](int f) {
      return [&b, f](const std::array<int, 2> &pair) {
        return alike(b.side[f], b.side[pair[0]]) || alike(b.side[f], b.side[pair[1]]);
      };
    };
    const auto beside = [&](int f) {
      return f == strip.face || std::any_of(strip.sides.begin(), strip.sides.end(), on(f));
    };
    Numbers around{strip.face};
    for (const auto &pair : strip.sides)
      around.insert(pair.begin(), pair.end());
    for (const int face : around)
      for (const int m : b.at[face]) {
        const int first = b.meetings[m].across(face);
        if (!b.meetings[m].outer() || beside(first) || blends.strip(first) >= 0 ||
            seen.count(first))
          continue;
        const auto group = cut_at(b, first, beside);
        if (!group || std::none_of(group->faces.begin(), group->faces.end(), [&](int f) {
              return gap(b.face[f], b.face[strip.face]) < std::max(0., wanted - strip.size) + 1e-6;
            }))
          continue;
        seen.insert(group->faces.begin(), group->faces.end());
        found.push_back(*group);
      }
  }
  return found;
}

// Where one of these flat faces moves and a chamfer beside it stays, their edge moves as well.
// These are the holes and slots that it cuts now or reaches on its way. A wall of such a one can
// come to end at the other face of the two.
static std::vector<Group> cuts_between(const Faces &b, const Numbers &moved, const gp_Vec &by) {
  std::vector<Group> found;
  Numbers seen;
  const auto goes = [&](int g) { return moved.count(g) > 0; };
  // What holes have left of a chamfer need not reach both sides everywhere.
  const auto bevel = [&](int f, int g) {
    for (int i = 0; i < int(b.face.size()); ++i)
      if (i == g || alike(b.side[i], b.side[g]))
        if (const auto strip = chamfer(b, i))
          for (const auto &[s, t] : strip->sides)
            if (alike(b.side[s], b.side[f]) || alike(b.side[t], b.side[f]))
              return true;
    return false;
  };
  // How far the edge between a face and one that leans moves within that face.
  const auto along = [](double way, const gp_Vec &n, const gp_Vec &m) {
    const double cross = n.CrossMagnitude(m);
    return cross < 1e-9 ? 0 : std::abs(way * n.Dot(m)) / cross;
  };
  for (const int f : moved) {
    if (b.side[f].type != GeomAbs_Plane)
      continue;
    const gp_Vec n(b.side[f].out);
    const double way = by.Dot(n);
    std::vector<Group> cuts;
    std::map<int, double> leaning;
    const auto look = [&](int face) {
      for (const int m : b.at[face]) {
        const int other = b.meetings[m].across(face);
        if (!b.meetings[m].outer() || goes(other) || leaning.count(other) ||
            std::any_of(cuts.begin(), cuts.end(), [&](auto &c) { return c.faces.count(other); }))
          continue;
        if (const auto cut = cut_at(b, other, goes)) {
          cuts.push_back(*cut);
          continue;
        }
        const auto out = out_at(b.side[other], middle_of(b.meetings[m].edge));
        if (face == f && out && std::abs(out->Normalized().Dot(n)) > 1e-9 && bevel(f, other))
          leaning[other] = along(way, n, out->Normalized());
      }
    };
    look(f);
    for (const auto &[g, far] : std::map<int, double>(leaning))
      look(g);
    for (const auto &cut : cuts) {
      // The outline of one that is slanted moves as well.
      double own = 0;
      for (const int w : cut.faces)
        for (const int m : b.at[w])
          if (b.meetings[m].across(w) == f)
            if (const auto out = out_at(b.side[w], middle_of(b.meetings[m].edge)))
              own = std::max(own, along(way, n, out->Normalized()));
      const auto reached = [&](const std::pair<int, double> &one) {
        const auto near = [&](int face) {
          return std::any_of(cut.faces.begin(), cut.faces.end(), [&](int w) {
            return gap(b.face[w], b.face[face]) < one.second + own + 1e-6;
          });
        };
        return near(f) && near(one.first);
      };
      if (seen.count(*cut.faces.begin()) || std::none_of(leaning.begin(), leaning.end(), reached))
        continue;
      seen.insert(cut.faces.begin(), cut.faces.end());
      found.push_back(cut);
    }
  }
  return found;
}

// Whether some faces have to move before others, or those would run into them: they lie beyond the
// planes of those, the way these go. Faces that meet at an outer edge can lie beyond each other,
// and say nothing. Then the one that goes out furthest is first, or goes in least. So a chamfer has
// not ended before the face beside it goes in, and is wider when that one has gone out.
static bool ahead(const std::vector<Level> &some, const std::vector<Level> &others,
                  const gp_Vec &by) {
  const auto beyond = [&](const Surface &a, const Surface &c) {
    return c.type == GeomAbs_Plane &&
           gp_Vec(c.on, a.on).Dot(gp_Vec(c.out)) * (by.Dot(gp_Vec(c.out)) > 0 ? 1 : -1) > ALIKE;
  };
  bool before = false, after = false;
  for (const auto &a : some)
    for (const auto &c : others) {
      before = before || (beyond(a.side, c.side) && !beyond(c.side, a.side));
      after = after || (beyond(c.side, a.side) && !beyond(a.side, c.side));
    }
  return before && !after;
}

// Named faces that meet and all go out of the material, or all into it, between faces that go on
// along the way. A face and the chamfers around it do. Such faces pass over their own shape, moved
// along. One by one, a chamfer could end before the face beside it has moved.
static std::vector<Numbers> abreast(const Faces &b, const Numbers &named, const gp_Vec &by) {
  const gp_Dir way(by);
  std::vector<Numbers> found;
  Numbers seen;
  for (const int first : named) {
    if (straight(b.side[first], way) || seen.count(first))
      continue;
    Numbers faces;
    std::vector<int> open{first};
    bool good = true;
    const bool out = way.Dot(b.side[first].out) > 0;
    while (!open.empty()) {
      const int f = open.back();
      open.pop_back();
      if (!faces.insert(f).second)
        continue;
      const auto &s = b.side[f];
      good = good && (way.Dot(s.out) > 0) == out &&
             (s.type == GeomAbs_Plane ||
              (s.type == GeomAbs_Cone && s.axis.Direction().IsParallel(way, 1e-9)));
      for (const int m : b.at[f]) {
        const int other = b.meetings[m].across(f);
        if (straight(b.side[other], way))
          continue;
        if (named.count(other))
          open.push_back(other);
        else
          good = false;
      }
    }
    seen.insert(faces.begin(), faces.end());
    if (good && faces.size() > 1)
      found.push_back(faces);
  }
  return found;
}

// Move faces like that.
static TopoDS_Shape swept(TopoDS_Shape body, std::vector<Level> &levels, const gp_Vec &by) {
  const gp_Dir way(by);
  const bool out = way.Dot(levels[0].side.out) > 0;
  double left = by.Magnitude();
  for (int step = 0; left > 1e-9; ++step) {
    const Faces b(body);
    require(step <= int(b.face.size()), "a face cannot be followed");
    Numbers faces, across;
    std::vector<Numbers> parts;
    for (const auto &level : levels) {
      // An earlier step can have left nothing of it.
      parts.push_back(level.in(b));
      faces.insert(parts.back().begin(), parts.back().end());
      if (level.side.type == GeomAbs_Plane && level.side.out.IsParallel(way, 1e-9))
        across.insert(parts.back().begin(), parts.back().end());
    }
    if (faces.empty())
      return body;
    double now = left;
    for (const int f : across)
      now = std::abs(next_level(b, f, out ? now : -now));
    Numbers ended;
    for (const int f : across)
      for (const int gone : passed(b, f, out ? now : -now))
        ended.insert(gone);
    if (!ended.empty()) {
      body = without(body, b.shapes(ended));
      continue;
    }
    const auto along = times(way, now);
    const double size = 2 * reach_of(body) + 20 * now;
    std::vector<TopoDS_Shape> room;
    for (const int f : faces) {
      // All that the whole surface passes over, up to the faces beside this one.
      const Limits limits(b, f, out ? now : -now);
      std::vector<TopoDS_Shape> near{b.shape}, far;
      for (const int m : b.at[f]) {
        const auto &meeting = b.meetings[m];
        const int other = meeting.across(f);
        const auto wall = wall_at(b, meeting, other, along, 2 * size);
        if (faces.count(other) || limits.first(m))
          near.push_back(wall);
        if (faces.count(other) || limits.second(m))
          far.push_back(wall);
      }
      const auto block =
          BRepPrimAPI_MakePrism(spread_out(b.face[f], b.side[f], size), along).Shape();
      const auto add = [&](const std::vector<TopoDS_Shape> &tools) {
        const auto pieces = *pieces_at(block, tools, b, {f});
        room.insert(room.end(), pieces.begin(), pieces.end());
      };
      add(near);
      if (meets_more(b, f, BRepPrimAPI_MakePrism(b.face[f], along).Shape()))
        add(far);
    }
    made(!room.empty(), "a face passes over nothing");
    body = joined(out ? combined<BRepAlgoAPI_Fuse>(body, list(room))
                      : combined<BRepAlgoAPI_Cut>(body, list(room)));
    for (size_t i = 0; i < levels.size(); ++i)
      levels[i] = levels[i].after(b, parts[i], along);
    left -= now;
  }
  return body;
}

// Flat faces of one plane with their way along its normal, or faces of several surfaces that go
// together.
struct Job {
  std::vector<Level> levels;
  double by = 0;
};

// The order in which they go.
static std::vector<int> order_of(const std::vector<Job> &jobs, const gp_Vec &by) {
  std::vector<int> order, open(jobs.size());
  std::iota(open.begin(), open.end(), 0);
  while (!open.empty()) {
    auto next = open.begin();
    bool clear = false;
    for (auto i = open.begin(); i != open.end(); ++i) {
      const bool free = std::none_of(open.begin(), open.end(), [&](int other) {
        return ahead(jobs[other].levels, jobs[*i].levels, by);
      });
      if (i == open.begin() || free > clear || (free == clear && jobs[*i].by > jobs[*next].by)) {
        next = i;
        clear = free;
      }
    }
    order.push_back(*next);
    open.erase(next);
  }
  return order;
}

// How much of their way flat faces can go in one step, when they go in this order. One that has
// moved must leave a part of itself and of each face beside it that has yet to follow. All the
// faces around one do when each takes a share of its width and those come to less than one.
static double stride(const Faces &b, const std::vector<Job> &jobs, const std::vector<int> &order) {
  std::map<int, std::pair<int, double>> ways;
  for (size_t turn = 0; turn < order.size(); ++turn)
    if (const auto &job = jobs[order[turn]]; job.levels.size() == 1)
      for (const int f : job.levels[0].in(b))
        ways[f] = {turn, job.by};
  double most = 0;
  for (const auto &[f, way] : ways) {
    std::map<int, double> shares;
    for (const int m : b.at[f]) {
      const auto &meeting = b.meetings[m];
      const int other = meeting.across(f);
      if (meeting.smooth() || !ways.count(other))
        continue;
      const auto &s = b.side[other];
      const double sign = meeting.outer() ? -1 : 1;
      const auto &[turn, there] = ways.at(other);
      const double lost = turn < way.first ? sign * there
                                           : -sign * way.second * b.side[f].out.Dot(s.out);
      if (lost <= 0)
        continue;
      double width = 1e-9;
      for (TopExp_Explorer ex(b.face[f], TopAbs_VERTEX); ex.More(); ex.Next())
        width = std::max(width, sign * gp_Vec(s.on, BRep_Tool::Pnt(TopoDS::Vertex(ex.Current())))
                                           .Dot(gp_Vec(s.out)));
      shares[other] = lost / width;
    }
    double all = 0;
    for (const auto &share : shares)
      all += share.second;
    most = std::max(most, all);
  }
  return most > 0.9 ? 0.9 / most : 1;
}

// The direction in which all these faces run, as those of a hole or a slot that goes through do.
static std::optional<gp_Vec> axis_of(const Faces &b, const Numbers &faces) {
  gp_Vec axis, normal;
  for (const int f : faces) {
    const auto &s = b.side[f];
    if (s.type == GeomAbs_Cylinder)
      axis = gp_Vec(s.axis.Direction());
    else if (s.type != GeomAbs_Plane)
      return {};
    else if (normal.Magnitude() == 0)
      normal = gp_Vec(s.out);
  }
  // Two flat faces run along the line in which they meet.
  if (axis.Magnitude() == 0)
    for (const int f : faces) {
      const auto line = normal.Crossed(gp_Vec(b.side[f].out));
      if (line.Magnitude() > std::max(1e-3, axis.Magnitude()))
        axis = line;
    }
  if (axis.Magnitude() == 0)
    return {};
  axis.Normalize();
  for (const int f : faces) {
    const auto &s = b.side[f];
    if ((s.type == GeomAbs_Plane ? std::abs(axis.Dot(gp_Vec(s.out)))
                                 : axis.Crossed(gp_Vec(s.axis.Direction())).Magnitude()) > 1e-12)
      return {};
  }
  return axis;
}

// The faces of such a feature stay on their surfaces when they go along it. So a move is the same
// as one that keeps its end in the face that it comes out of. Of those the one is taken that it
// meets most squarely, and a flat one before others.
static gp_Vec way_of(const Faces &b, const Numbers &faces, const gp_Vec &axis, const gp_Vec &by) {
  gp_Vec best;
  std::pair<bool, double> most{false, 1e-3};
  for (const int f : faces)
    for (const int m : b.at[f]) {
      const int other = b.meetings[m].across(f);
      const auto out = out_at(b.side[other], middle_of(b.meetings[m].edge));
      if (faces.count(other) || !out)
        continue;
      const auto n = out->Normalized();
      const double square = std::abs(n.Dot(axis));
      const std::pair<bool, double> now{b.side[other].type == GeomAbs_Plane, square};
      if (square > 1e-3 && now > most) {
        most = now;
        best = n;
      }
    }
  return best.Magnitude() == 0 ? by : by - axis * (by.Dot(best) / axis.Dot(best));
}

// Move faces of a body that has no rounds beside them. `fates` gets the place of each.
static TopoDS_Shape shifted(const Faces &b, Numbers named, const gp_Vec &by, Fates &fates) {
  int number = 0;
  // A piece with all its faces moves as it is.
  std::vector<std::pair<TopoDS_Shape, gp_Vec>> pieces;
  TopoDS_Shape body = b.shape;
  const auto take = [&](const Numbers &faces, const gp_Vec &way) {
    std::vector<TopoDS_Shape> rest;
    for (const auto &piece : solids(body)) {
      const auto own = faces_of(piece);
      if (std::all_of(faces.begin(), faces.end(), [&](int f) { return own.Contains(b.face[f]); }) &&
          size_t(own.Extent()) == faces.size())
        pieces.push_back({piece, way});
      else
        rest.push_back(piece);
    }
    TopoDS_Compound left;
    BRep_Builder builder;
    builder.MakeCompound(left);
    for (const auto &piece : rest)
      builder.Add(left, piece);
    body = left;
    for (const int f : faces) {
      fates[f].by = way;
      fates[f].feature = number;
    }
    ++number;
  };
  for (const auto &piece : solids(body)) {
    const auto own = faces_of(piece);
    Numbers faces;
    for (const int f : named)
      if (own.Contains(b.face[f]))
        faces.insert(f);
    if (size_t(own.Extent()) != faces.size())
      continue;
    take(faces, by);
    for (const int f : faces)
      named.erase(f);
  }
  // Some have to wait until the wall around them is at its new place.
  std::vector<Job> flats, late;
  const Numbers all_named = named;
  for (const auto &faces : abreast(b, named, by)) {
    Job job{levels_of(b, faces), -1e100};
    for (const int f : faces) {
      job.by = std::max(job.by, by.Dot(gp_Vec(b.side[f].out)));
      fates[f].by = by;
      named.erase(f);
    }
    flats.push_back(job);
  }
  Numbers loose;
  const auto groups = groups_of(b, named);
  std::vector<std::pair<Tool, gp_Vec>> tools;
  const double size = 4 * (reach_of(b.shape) + by.Magnitude());
  // What stands in another feature is taken off before it.
  std::vector<std::pair<Group, gp_Vec>> whole;
  for (auto group : groups) {
    gp_Vec way = by;
    if (group.kind == Group::LOOSE && curved(b, group.faces)) {
      // Along its axis a cylinder stays on its surface. Across it, the flat faces that only the
      // named ones enclose slide within their planes.
      std::optional<gp_Dir> axis;
      for (const int f : group.faces) {
        const auto &s = b.side[f];
        if (s.type == GeomAbs_Plane)
          continue;
        require(s.type == GeomAbs_Cylinder &&
                    (!axis || axis->IsParallel(s.axis.Direction(), 1e-9)),
                "these faces cannot be moved without those around them");
        axis = s.axis.Direction();
      }
      const auto along = times(*axis, by.Dot(gp_Vec(*axis)));
      for (const int f : group.faces)
        if (b.side[f].type == GeomAbs_Plane &&
            std::abs(along.Dot(gp_Vec(b.side[f].out))) > 1e-9) {
          const auto there = Level{b.side[f], {}, {}}.after(b, {f}, by - along);
          late.push_back({{{there.side, there.own, {}}}, along.Dot(gp_Vec(b.side[f].out))});
          fates[f].by = by;
        }
      way = by - along;
      if (way.Magnitude() < 1e-9)
        continue;
      Numbers all = group.faces;
      for (int f = 0; f < int(b.face.size()); ++f)
        if (!all.count(f) && b.side[f].type == GeomAbs_Plane && !b.at[f].empty() &&
            std::abs(way.Dot(gp_Vec(b.side[f].out))) < 1e-9 &&
            std::all_of(b.at[f].begin(), b.at[f].end(), [&](int m) {
              return group.faces.count(b.meetings[m].across(f));
            }))
          all.insert(f);
      group.faces = all;
      auto with = named;
      with.insert(all.begin(), all.end());
      const auto piece = solids(body);
      if (std::any_of(piece.begin(), piece.end(), [&](const TopoDS_Shape &one) {
            const auto own = faces_of(one);
            return size_t(own.Extent()) == all.size() && own.Contains(b.face[*all.begin()]);
          })) {
        take(all, way);
        continue;
      }
      classify(b, with, group);
      require(group.kind != Group::LOOSE, "these faces cannot be moved without those around them");
    }
    if (group.kind == Group::LOOSE) {
      for (const int f : group.faces) {
        const double d = by.Dot(gp_Vec(b.side[f].out));
        fates[f].by = times(b.side[f].out, d);
        if (std::abs(d) > 1e-9)
          loose.insert(f);
      }
      continue;
    }
    if (const auto axis = axis_of(b, group.faces)) {
      way = way_of(b, group.faces, *axis, way);
      for (const int f : group.faces)
        for (const int m : b.at[f])
          if (const int other = b.meetings[m].across(f); !group.faces.count(other))
            group.ends.push_back(b.side[other]);
    }
    for (const int f : group.faces) {
      if (!fates.count(f))
        fates[f].by = way;
      fates[f].feature = number;
    }
    ++number;
    whole.push_back({group, way});
  }
  if (whole.empty() && pieces.empty())
    for (const auto &group : cuts_between(b, all_named, by))
      whole.push_back({group, {}});
  for (size_t i = whole.size(); i-- > 0;) {
    const auto [healed, taken] = without_group(body, b, whole[i].first, size);
    for (const auto &tool : taken)
      tools.insert(tools.begin(), {tool, whole[i].second});
    body = healed;
  }
  const auto push = [&](std::vector<Job> jobs) {
    double left = jobs.empty() ? 0 : 1;
    for (int step = 0; left > 0; ++step) {
      require(step < 100, "a way too long for such small faces beside each other");
      const Faces start(body);
      // The faces beside them have moved as well since they did.
      if (step > 0)
        for (auto &job : jobs)
          for (auto &level : job.levels) {
            const auto faces = level.in(start);
            require(!faces.empty(), "a face is gone before its way ends");
            level = level.with(start, faces);
          }
      const auto order = order_of(jobs, by);
      const double most = stride(start, jobs, order), now = left - most > 1e-9 ? most : left;
      left -= now;
      for (const int i : order)
        body = jobs[i].levels.size() > 1 ? swept(body, jobs[i].levels, by * now)
                                         : pushed(body, jobs[i].levels[0], jobs[i].by * now);
    }
  };
  for (const auto &level : levels_of(b, loose))
    flats.push_back({{level}, by.Dot(gp_Vec(level.side.out))});
  push(flats);
  for (const auto &[tool, way] : tools)
    body = put_on(body, tool, way);
  for (const auto &[piece, way] : pieces) {
    gp_Trsf place;
    place.SetTranslation(way);
    const auto there = placed(piece, place);
    body = solid(body) ? joined(combined<BRepAlgoAPI_Fuse>(body, list({there}))) : there;
  }
  push(late);
  return body;
}

// The faces that the selectors of an edit name.
static Numbers named_faces(const TopoDS_Shape &body, const json &selectors) {
  require(selectors.is_array() && !selectors.empty(), "no faces are named");
  Numbers found;
  const auto faces = faces_of(body);
  for (const auto &selector : selectors)
    for (const size_t i : matched_faces(faces, selector))
      found.insert(i);
  return found;
}

// Give rounds, or `flat` chamfers, another size.
static TopoDS_Shape resized(const Faces &b, const Numbers &named, bool flat, double wanted) {
  const Blends blends = flat ? chamfers(b, named) : rounds(b);
  // Holes and slots in the way of a chamfer are taken off, and put on again after it is cut again.
  const auto cuts = flat ? cuts_across(b, blends, wanted) : std::vector<Group>();
  if (!cuts.empty()) {
    TopoDS_Shape body = b.shape;
    std::vector<Tool> tools;
    for (const auto &group : cuts) {
      const auto [healed, taken] = without_group(body, b, group, 4 * reach_of(b.shape));
      tools.insert(tools.end(), taken.begin(), taken.end());
      body = healed;
    }
    const Faces plain(body);
    Numbers again;
    for (const int i : named) {
      const int same = plain.find(b.side[i], b.side[i].on);
      made(same >= 0, "a face is gone");
      // The floor of a pocket can lie in the plane of the chamfer, or just beside it, and is gone
      // with the pocket. A piece of the chamfer itself stays where it was, but for rounding: at
      // most 1e-16 of the coordinates. Up to 200 km away, this is less than any pocket is deep.
      const gp_Pnt &on = b.side[i].on;
      const double rounding = 1e-9 + 5e-16 * on.XYZ().Modulus();
      require(gap(on, plain.face[same]) < rounding, "not a chamfer");
      again.insert(same);
    }
    body = resized(plain, again, flat, wanted);
    while (!tools.empty()) {
      body = put_on(body, tools.back(), {});
      tools.pop_back();
    }
    return body;
  }
  Numbers chosen;
  for (const int i : named) {
    const auto chains = blends.chains(i);
    // With the holes gone, a chamfer is whole. Another face can lie on its surface.
    require(!chains.empty(), flat ? "not a chamfer" : "not a round");
    chosen.insert(chains.begin(), chains.end());
  }
  const auto off = blends.closed(chosen);
  std::map<int, double> sizes;
  for (const int c : chosen)
    sizes[c] = wanted;
  return blended_again(taken_off(b, blends, off), b, blends, off, sizes, {});
}

static TopoDS_Shape edited(const TopoDS_Shape &body, const json &f) {
  const std::string type = f.at("type");
  const Faces b(body);
  const Numbers named = named_faces(body, f.at("faces"));
  const auto size = [&](const char *name) {
    const double value = f.at(name);
    require(value > 0, "a size that is not above zero");
    return value;
  };
  if (type == "resize_fillet")
    return resized(b, named, false, size("radius"));
  if (type == "resize_chamfer")
    return resized(b, named, true, size("distance"));
  gp_Vec by;
  if (type == "move_faces") {
    by = gp_Vec(point(f.at("by")).XYZ());
    require(by.Magnitude() > 0, "a move of no length");
    require(by.Magnitude() <= FAR, "a move of more than a kilometre");
  }
  // Rounds go with the faces beside them, or are taken away themselves.
  const Blends blends = rounds(b);
  Numbers sharp, chosen, beside;
  for (const int i : named) {
    const auto chains = blends.chains(i);
    chosen.insert(chains.begin(), chains.end());
    if (chains.empty())
      sharp.insert(i);
  }
  for (const auto &s : blends.strips)
    for (const auto &pair : s.sides)
      for (const int side : pair)
        if (sharp.count(side))
          beside.insert(s.chain);
  if (type == "delete_faces") {
    beside.insert(chosen.begin(), chosen.end());
    auto off = blends.closed(beside);
    Numbers away = blends.faces(off);
    away.insert(sharp.begin(), sharp.end());
    require(away.size() < b.face.size(), "every face is taken away");
    const auto rest = sharp.empty() ? taken_off(b, blends, off) : without(body, b.shapes(away));
    for (const int c : chosen)
      off.erase(c);
    return blended_again(rest, b, blends, off, {}, {});
  }
  if (type == "resize_hole")
    for (const int i : named)
      require(b.side[i].type == GeomAbs_Cylinder && sharp.count(i), "not a hole or a boss");
  require(std::all_of(chosen.begin(), chosen.end(), [&](int c) { return beside.count(c); }),
          "a round that no named face lies beside");
  // Some rounds are taken off before any face of the body moves, wherever they are.
  for (const auto &crossing : blends.crossings)
    beside.insert(blends.strips[crossing[0]].chain);
  for (const auto &s : blends.strips)
    if (thick(b.side[s.face]))
      beside.insert(s.chain);
  const auto off = blends.closed(beside);
  const Faces plain(taken_off(b, blends, off));
  std::map<int, int> same;
  for (const int i : sharp) {
    same[i] = plain.find(b.side[i], b.side[i].on);
    made(same[i] >= 0, "a face is gone");
  }
  TopoDS_Shape result = plain.shape;
  Fates fates;
  if (type == "resize_hole") {
    const double radius = size("radius");
    Numbers plainly;
    for (const int i : sharp) {
      fates[i].radius = radius;
      fates[i].feature = i;
      plainly.insert(same.at(i));
    }
    for (const auto &level : levels_of(plain, plainly))
      result = widened(result, level, radius);
  } else {
    Numbers all;
    for (const auto &pair : same)
      all.insert(pair.second);
    Fates now;
    result = shifted(plain, all, by, now);
    for (const auto &[i, j] : same)
      if (now.count(j))
        fates[i] = now[j];
  }
  return blended_again(result, b, blends, off, {}, fates);
}
