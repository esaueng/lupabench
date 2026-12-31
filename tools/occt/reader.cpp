// SPDX-License-Identifier: Apache-2.0
// Standalone reference process for STEP import and the original generator's v1
// subset. Three flags change what the program is:
//
// LUPABENCH_KERNEL: Open CASCADE as a kernel under test. It replays all history
// versions, and reports its own numbers and its own mesh.
// LUPABENCH_PROBES: the reference replays them too, with hooks for the tests of
// the judge.
// LUPABENCH_STEP: the kernel under test reads and writes STEP files as well. The others
// always do.
//
// A program that replays histories takes whole jobs too. It keeps the part, and every edit
// starts from that.
#if defined(LUPABENCH_KERNEL) || defined(LUPABENCH_PROBES)
#define LUPABENCH_HISTORY
#endif
#if !defined(LUPABENCH_KERNEL) && !defined(LUPABENCH_STEP)
#define LUPABENCH_STEP
#endif
#include <BRepAdaptor_Surface.hxx>
#include <BRepAlgoAPI_Common.hxx>
#include <BRepAlgoAPI_Cut.hxx>
#include <BRepAlgoAPI_Fuse.hxx>
#include <BRepBndLib.hxx>
#include <BRepBuilderAPI_Copy.hxx>
#include <BRepCheck_Analyzer.hxx>
#include <BRepMesh_IncrementalMesh.hxx>
#include <BRepPrimAPI_MakeBox.hxx>
#include <BRepPrimAPI_MakeCylinder.hxx>
#include <BRep_Tool.hxx>
#include <Bnd_Box.hxx>
#include <BRepTools.hxx>
#include <GeomAPI_ProjectPointOnSurf.hxx>
#include <Geom_Surface.hxx>
#include <IMeshTools_Parameters.hxx>
#include <Message_ProgressIndicator.hxx>
#include <Message_ProgressRange.hxx>
#include <Poly_PolygonOnTriangulation.hxx>
#include <Poly_Triangulation.hxx>
#include <Precision.hxx>
#include <Standard_Version.hxx>
#include <TopExp.hxx>
#include <TopExp_Explorer.hxx>
#include <TopTools_IndexedDataMapOfShapeListOfShape.hxx>
#include <TopTools_IndexedMapOfShape.hxx>
#include <TopoDS.hxx>
#include <TopoDS_Builder.hxx>
#include <TopoDS_Compound.hxx>
#include <TopoDS_Face.hxx>
#include <TopoDS_Solid.hxx>
#include <algorithm>
#include <array>
#include <atomic>
#include <chrono>
#include <cmath>
#include <condition_variable>
#include <gp_Trsf.hxx>
#include <iostream>
#include <limits>
#include <map>
#include <mutex>
#include <nlohmann/json.hpp>
#include <optional>
#include <queue>
#include <set>
#include <stdexcept>
#include <string>
#include <thread>
#include <tuple>
#include <unistd.h>
#include <vector>

#ifdef LUPABENCH_STEP
#include <Interface_Static.hxx>
#include <STEPControl_Reader.hxx>
#include <STEPControl_Writer.hxx>
#endif

#include "measure.hxx"

using json = nlohmann::json;
#ifdef LUPABENCH_KERNEL
static const char *KERNEL = "OCCT", *STAGE = "replay";
#else
static const char *KERNEL = "OCCT reference", *STAGE = "reference";
#endif

static const char *kind(GeomAbs_SurfaceType t) {
  switch (t) {
  case GeomAbs_Plane:
    return "plane";
  case GeomAbs_Cylinder:
    return "cylinder";
  case GeomAbs_Cone:
    return "cone";
  case GeomAbs_Sphere:
    return "sphere";
  case GeomAbs_Torus:
    return "torus";
  case GeomAbs_BezierSurface:
  case GeomAbs_BSplineSurface:
    return "bspline";
  default:
    return "other";
  }
}
static void require(bool ok, const char *what) {
  if (!ok)
    throw std::runtime_error(what);
}

// OCCT was asked, and gave an error or nothing. Everything else that is refused
// was refused by this program.
struct Refused : std::runtime_error {
  using std::runtime_error::runtime_error;
};
static void made(bool ok, const char *what) {
  if (!ok)
    throw Refused(what);
}

// Something this program does not attempt, as opposed to something it tried.
struct Unsupported : std::runtime_error {
  using std::runtime_error::runtime_error;
};
static void supported(bool ok, const std::string &what) {
  if (!ok)
    throw Unsupported(what);
}

// Not a request of this protocol.
struct Malformed : std::runtime_error {
  using std::runtime_error::runtime_error;
};

// The request that runs, and the last one that was given up, counted as they came in.
static std::atomic<int> RUNNING{0}, GIVEN_UP{0};
static bool given_up() { return GIVEN_UP == RUNNING; }

// Thrown at the next step after that. It is no failure, so nobody takes it for one.
struct Stopped {};
static void go_on() {
  if (given_up())
    throw Stopped();
}

// OCCT asks this now and then while it works.
class Watch : public Message_ProgressIndicator {
  Standard_Boolean UserBreak() override { return given_up(); }
  void Show(const Message_ProgressScope &, const Standard_Boolean) override {}
};
static Message_ProgressRange watched() {
  static const Handle(Message_ProgressIndicator) watch = new Watch;
  return watch->Start();
}

// The kind a feature or a selector names, or nothing if it is malformed.
static std::string named(const json &part) {
  const auto kind = part.find("type");
  return kind != part.end() && kind->is_string() ? kind->get<std::string>()
                                                 : "";
}

// The edits of a finished body by its faces.
static const std::set<std::string> EDITS = {"move_faces", "delete_faces", "resize_hole",
                                            "resize_fillet", "resize_chamfer"};
// The steps of shapes.hxx.
static const std::set<std::string> SHAPES = {"extrude_to_face", "sweep", "loft", "unequal_chamfer",
                                             "draft"};

// The kinds of curve in the sketches of such a step, and what it does with the body so far.
static void known_shape(const json &feature) {
  const auto kinds = [](const json &holder, const char *list, const char *what,
                        const std::set<std::string> &allowed) {
    if (holder.is_object() && holder.contains(list))
      for (const auto &one : holder.at(list)) {
        const auto kind = named(one);
        supported(kind.empty() || allowed.count(kind), what + (" " + kind));
      }
  };
  kinds(feature, "path", "path segment", {"line", "arc"});
  for (const char *const sketches : {"profiles", "sections"})
    if (feature.contains(sketches))
      for (const auto &placed : feature.at(sketches)) {
        if (!placed.is_object() || !placed.contains("profile") || !placed.at("profile").is_object())
          continue;
        const auto &profile = placed.at("profile");
        if (profile.contains("outer"))
          kinds(profile.at("outer"), "segments", "sketch segment", {"line", "arc", "circle"});
        if (profile.contains("holes"))
          for (const auto &hole : profile.at("holes"))
            kinds(hole, "segments", "sketch segment", {"line", "arc", "circle"});
      }
  const auto op = feature.find("operation");
  if (op != feature.end() && op->is_string())
    supported(*op == "new" || *op == "join" || *op == "cut" || *op == "intersect",
              "operation " + op->get<std::string>());
}

// Read the whole history before replaying any of it. An unknown part is
// unsupported wherever it stands, even after one this kernel would refuse.
// What is malformed is left for the replay to refuse.
static void known(const json &history) {
  const auto &format = history.at("format");
  const std::set<std::string> repeats = {"linear_pattern", "circular_pattern", "mirror"};
  std::set<std::string> types = {"", "extrude"};
  bool read = format == "lupabench.history/1";
#ifdef LUPABENCH_HISTORY
  const bool third = format == "lupabench.history/3";
  if (third || format == "lupabench.history/2") {
    types.insert({"revolve", "fillet", "chamfer"});
    read = true;
  }
  if (third) {
    types.insert(repeats.begin(), repeats.end());
    types.insert("shell");
    types.insert(EDITS.begin(), EDITS.end());
    types.insert(SHAPES.begin(), SHAPES.end());
  }
#endif
  supported(read, "history format");
  const std::set<std::string> selectors = {
      "", "all", "through", "nearest", "parallel", "extreme", "face"};
  for (const auto &feature : history.at("features")) {
    const auto type = named(feature);
    supported(types.count(type), type);
    if ((type == "fillet" || type == "chamfer" || type == "unequal_chamfer") &&
        feature.contains("edges"))
      for (const auto &selector : feature.at("edges")) {
        const auto by = named(selector);
        supported(selectors.count(by), "edge selector " + by);
      }
    const auto known_face = [](const json &selector) {
      const auto by = named(selector);
      supported(by.empty() || by == "through" || by == "extreme", "face selector " + by);
    };
    const char *const faces = type == "shell" ? "open"
                              : EDITS.count(type) || type == "unequal_chamfer" || type == "draft"
                                  ? "faces"
                                  : nullptr;
    if (faces && feature.contains(faces))
      for (const auto &selector : feature.at(faces))
        known_face(selector);
    if (type == "extrude_to_face" && feature.contains("face"))
      known_face(feature.at("face"));
    if (SHAPES.count(type))
      known_shape(feature);
    if (repeats.count(type) && feature.contains("of")) {
      const auto of = named(feature.at("of"));
      supported(of.empty() || of == "features" || of == "body",
                type + " of " + of);
    }
  }
}

// Cutting everything away can leave a compound with nothing in it.
static bool solid(const TopoDS_Shape &shape) {
  return !shape.IsNull() && TopExp_Explorer(shape, TopAbs_SOLID).More();
}

// Deliberately accept only generated rectangular and circular prisms.
// Reconstruct using the OCCT solid primitives, independent of the candidate
// sketch pipeline.
static TopoDS_Shape replay(const json &history) {
  TopoDS_Shape result;
  for (const auto &feature : history.at("features")) {
    require(feature.at("type") == "extrude", "unsupported feature");
    require(feature.at("profiles").size() == 1, "unsupported feature");
    const auto &placed = feature.at("profiles").at(0);
    const auto &frame = placed.at("frame");
    require(frame.at("x") == json::array({1, 0, 0}) &&
                frame.at("y") == json::array({0, 1, 0}) &&
                frame.at("z") == json::array({0, 0, 1}),
            "unsupported frame");
    const auto &p = placed.at("profile");
    require(p.at("holes").empty(), "unsupported profile");
    auto origin = frame.at("origin").get<std::array<double, 3>>();
    double z = feature.at("from"), h = feature.at("to").get<double>() - z;
    require(h > 0, "non-positive height");
    gp_Pnt start(origin[0], origin[1], origin[2] + z);
    const auto &segments = p.at("outer").at("segments");
    TopoDS_Shape tool;
    if (segments.size() == 1 && segments.at(0).at("type") == "circle") {
      const auto &c = segments.at(0);
      require(c.at("center") == json::array({0, 0}), "off-centre circle");
      tool = BRepPrimAPI_MakeCylinder(gp_Ax2(start, gp_Dir(0, 0, 1)),
                                      c.at("radius").get<double>(), h)
                 .Shape();
    } else {
      require(segments.size() == 4, "expected rectangle");
      const auto &corner = segments.at(0).at("start");
      double x = corner.at(0), y = corner.at(1);
      require(x < 0 && y < 0, "expected lower left corner");
      json points = json::array({{x, y}, {-x, y}, {-x, -y}, {x, -y}});
      for (int i = 0; i < 4; i++) {
        const auto &line = segments.at(i);
        require(line.at("type") == "line" && line.at("start") == points.at(i) &&
                    line.at("end") == points.at((i + 1) % 4),
                "expected centred rectangle");
      }
      tool = BRepPrimAPI_MakeBox(start.Translated(gp_Vec(x, y, 0)), -2 * x,
                                 -2 * y, h)
                 .Shape();
    }
    const auto &op = feature.at("operation");
    if (result.IsNull()) {
      require(op == "new", "expected initial solid");
      result = tool;
    } else if (op == "cut")
      result = BRepAlgoAPI_Cut(result, tool).Shape();
    else if (op == "join" || op == "new")
      result = BRepAlgoAPI_Fuse(result, tool).Shape();
    else if (op == "intersect")
      result = BRepAlgoAPI_Common(result, tool).Shape();
    else
      throw std::runtime_error("unknown operation");
    made(solid(result), "nothing is left");
  }
  require(!result.IsNull(), "empty history");
  return result;
}

// The mesh of one face: its corners, and three of them for each triangle.
struct Patch {
  std::vector<gp_Pnt> corners;
  std::vector<std::array<int, 3>> triangles;
};

// The mesh that a face has by now, facing out of the solid.
static Patch patch(const TopoDS_Face &face) {
  TopLoc_Location loc;
  const auto tri = BRep_Tool::Triangulation(face, loc);
  made(!tri.IsNull() && tri->NbTriangles() > 0, "missing face mesh");
  const auto place = loc.Transformation();
  Patch out;
  for (int j = 1; j <= tri->NbNodes(); ++j)
    out.corners.push_back(tri->Node(j).Transformed(place));
  for (int j = 1; j <= tri->NbTriangles(); ++j) {
    int x, y, z;
    tri->Triangle(j).Get(x, y, z);
    if ((face.Orientation() == TopAbs_REVERSED) != place.IsNegative())
      std::swap(y, z);
    out.triangles.push_back({x - 1, y - 1, z - 1});
  }
  return out;
}

static void add_patch(const Patch &patch, std::vector<double> &positions,
                      std::vector<unsigned> &indices) {
  const unsigned start = positions.size() / 3;
  for (const auto &p : patch.corners)
    for (double x : {p.X(), p.Y(), p.Z()})
      positions.push_back(x == 0. ? 0. : x);
  for (const auto &[x, y, z] : patch.triangles) {
    // At a pole or a pointed blend many nodes share one point. The judge
    // welds them, which leaves a triangle between two of them no area.
    const auto same = [&](int m, int n) {
      return std::equal(&positions[3 * (start + m)],
                        &positions[3 * (start + m)] + 3,
                        &positions[3 * (start + n)]);
    };
    if (same(x, y) || same(y, z) || same(z, x))
      continue;
    indices.insert(indices.end(), {start + x, start + y, start + z});
  }
}

// How far the middle of a triangle is from its face, at most, or 0 if none is farther than `near`.
// Without triangles it is as far as can be.
static double farthest(const TopoDS_Face &face, double near) {
  TopLoc_Location loc;
  // The triangles and the surface can be stored in two places, so both are compared where they belong.
  const auto surface = BRep_Tool::Surface(face);
  const auto tri = BRep_Tool::Triangulation(face, loc);
  if (tri.IsNull() || tri->NbTriangles() == 0)
    return std::numeric_limits<double>::infinity();
  if (surface.IsNull() || !tri->HasUVNodes() || BRepAdaptor_Surface(face).GetType() == GeomAbs_Plane)
    return 0.;
  double most = 0.;
  for (int j = 1; j <= tri->NbTriangles(); ++j) {
    gp_XYZ middle;
    gp_XY uv;
    for (int k = 1; k <= 3; ++k) {
      middle += tri->Node(tri->Triangle(j).Value(k)).XYZ() / 3;
      uv += tri->UVNode(tri->Triangle(j).Value(k)).XY() / 3;
    }
    loc.Transformation().Transforms(middle);
    if (surface->Value(uv.X(), uv.Y()).Distance(middle) <= std::max(near, most))
      continue;
    // At a pole the parameters say little.
    const GeomAPI_ProjectPointOnSurf nearest(middle, surface);
    if (nearest.NbPoints() > 0 && nearest.LowerDistance() > near)
      most = std::max(most, nearest.LowerDistance());
  }
  return most;
}

// Mesh a solid and add its triangles. OCCT does not always keep to the deflection that it is
// asked for. On a ring only a finer request helps, and elsewhere, as on a cone with a hole across
// it, its usual way of making triangles does. So the mesh is measured, and faces with a triangle
// that is too far off are made again before all others. A face that is meshed first keeps its
// triangles, and those beside it then meet them. If nothing helps, the best mesh counts.
// `spare` is about how many triangles all solids of a request can still get that way. More would take minutes.
static void add_mesh(const TopoDS_Shape &solid, double deflection, double &spare,
                     std::vector<double> &positions,
                     std::vector<unsigned> &indices) {
  constexpr int rounds = 8;
  struct Request {
    double share; // of the deflection
    IMeshTools_MeshAlgoType way;
  };
  const auto usual = IMeshTools_MeshAlgoType_Watson;
#ifdef LUPABENCH_KERNEL
  // This one suits the very fine meshes that the judge asks for.
  const Request first{1., IMeshTools_MeshAlgoType_Delabella};
#else
  const Request first{1., usual};
#endif
  TopTools_IndexedMapOfShape faces;
  TopExp::MapShapes(solid, TopAbs_FACE, faces);
  TopTools_IndexedDataMapOfShapeListOfShape beside;
  TopExp::MapShapesAndAncestors(solid, TopAbs_EDGE, TopAbs_FACE, beside);
  // The faces that share an edge with this one, and itself.
  const auto neighbours = [&](int i) {
    std::set<int> out{i};
    for (TopExp_Explorer edge(faces(i), TopAbs_EDGE); edge.More(); edge.Next())
      for (const TopoDS_Shape &face : beside.FindFromKey(edge.Current()))
        out.insert(faces.FindIndex(face));
    return out;
  };
  // By the number of a face, how it is asked for if not as the first time.
  using Plan = std::map<int, Request>;
  // Makes the triangles of these faces, and of those beside them, again. The others keep theirs. Returns which were made.
  const auto mesh = [&](const Plan &plan, const std::set<int> &changed) {
    const auto ask = [&](const TopoDS_Shape &shape, const Request &request) {
      IMeshTools_Parameters how;
      how.Angle = 0.25;
      how.MeshAlgo = request.way;
      how.Deflection = request.share * deflection;
      BRepMesh_IncrementalMesh done(shape, how);
      made(done.IsDone(), "OCCT mesh failed");
    };
    std::set<int> again = changed;
    for (int i : changed)
      again.merge(neighbours(i));
    if (changed.empty())
      BRepTools::Clean(solid);
    for (int i : again)
      BRepTools::Clean(faces(i));
    std::vector<std::pair<double, int>> finest;
    for (const auto &[i, request] : plan)
      if (changed.empty() || again.count(i))
        finest.push_back({request.share, i});
    std::sort(finest.begin(), finest.end());
    for (const auto &one : finest) {
      // With those beside it that come before it. OCCT leaves them as they are, and it meets their edges.
      const int i = one.second;
      TopoDS_Compound group;
      BRep_Builder builder;
      builder.MakeCompound(group);
      builder.Add(group, faces(i));
      for (int k : neighbours(i))
        if (k != i && plan.count(k) && std::make_pair(plan.at(k).share, k) < one)
          builder.Add(group, faces(k));
      ask(group, plan.at(i));
    }
    ask(solid, first);
    return again;
  };
  // At how many edges the triangles of the two sides do not meet.
  const auto gaps = [&] {
    int count = 0;
    for (int k = 1; k <= beside.Extent(); ++k) {
      const auto edge = TopoDS::Edge(beside.FindKey(k));
      if (BRep_Tool::Degenerated(edge))
        continue;
      std::vector<gp_Pnt> one;
      bool met = true;
      for (const TopoDS_Shape &side : beside(k)) {
        TopLoc_Location loc;
        const auto tri = BRep_Tool::Triangulation(TopoDS::Face(side), loc);
        const auto line = tri.IsNull() ? Handle(Poly_PolygonOnTriangulation)() : BRep_Tool::PolygonOnTriangulation(edge, tri, loc);
        met = met && !line.IsNull() && (one.empty() || static_cast<int>(one.size()) == line->NbNodes());
        for (int j = 1; met && j <= line->NbNodes(); ++j) {
          const auto at = tri->Node(line->Nodes().Value(j));
          if (static_cast<int>(one.size()) < j)
            one.push_back(at);
          else
            met = one[j - 1].Distance(at) <= Precision::Confusion();
        }
      }
      count += !met;
    }
    return count;
  };
  Plan plan, best;
  // Of the best mesh. One with a gap that another one has not is never better.
  std::pair<int, double> least;
  bool last = false;
  // For each face that was too far off, how far at best, and how often another request has not helped since.
  std::map<int, std::pair<double, int>> tried;
  std::set<int> changed;
  // How far each face is off, and about how many triangles each one of the plan gets.
  std::map<int, double> off, cost;
  double used = 0.;
  for (int round = 0; round < rounds; ++round) {
    std::set<int> made_now;
    try {
      made_now = mesh(plan, changed);
    } catch (...) {
      // The first mesh has to be there. A better one need not.
      if (round == 0)
        throw;
      last = false;
      break;
    }
    changed.clear();
    double far = 0.;
    for (int i = 1; i <= faces.Extent(); ++i) {
      if (round == 0 || made_now.count(i))
        off[i] = farthest(TopoDS::Face(faces(i)), deflection);
      far = std::max(far, off[i]);
    }
    const std::pair<int, double> found{gaps(), far};
    last = round == 0 || found < least;
    if (last) {
      best = plan;
      least = found;
    }
    // What to ask for now, the cheapest first.
    std::vector<std::tuple<double, int, Request>> wanted;
    for (const auto &[i, here] : off) {
      if (here == 0.)
        continue;
      const auto face = TopoDS::Face(faces(i));
      TopLoc_Location loc;
      const auto tri = BRep_Tool::Triangulation(face, loc);
      const double triangles = tri.IsNull() ? 0. : tri->NbTriangles();
      const Request now = plan.count(i) ? plan.at(i) : first;
      if (now.way != usual && (!std::isfinite(here) || BRepAdaptor_Surface(face).GetType() != GeomAbs_Torus)) {
        // This has to be, so it does not count.
        wanted.push_back({here > 5 * deflection ? 0. : triangles, i, {now.share, usual}});
        continue;
      }
      // Where a finer request has not helped three times, another one does not either.
      auto &[least_here, idle] = tried.try_emplace(i, 2 * here, 0).first->second;
      idle = here > 0.8 * least_here ? idle + 1 : 0;
      least_here = std::min(least_here, here);
      if (!std::isfinite(here) || idle > 2)
        continue;
      // OCCT takes no deflection below its own precision.
      const double step = std::clamp(0.8 * deflection / here, 0.125, idle ? 0.25 : 0.5);
      const double next = std::max(now.share * step, 1.01 * Precision::Confusion() / deflection);
      if (next < now.share)
        wanted.push_back({triangles * now.share / next, i, {next, now.way}});
    }
    std::sort(wanted.begin(), wanted.end(), [](const auto &one, const auto &two) {
      return std::tie(std::get<0>(one), std::get<1>(one)) < std::tie(std::get<0>(two), std::get<1>(two));
    });
    for (const auto &[triangles, i, request] : wanted) {
      const double all = used + triangles - (cost.count(i) ? cost.at(i) : 0.);
      if (all > spare)
        continue;
      used = all;
      cost[i] = triangles;
      plan[i] = request;
      changed.insert(i);
    }
    if (changed.empty())
      break;
  }
  if (!last)
    mesh(best, {});
  spare -= used;
  for (int i = 1; i <= faces.Extent(); ++i)
    add_patch(patch(TopoDS::Face(faces(i))), positions, indices);
}

#ifdef LUPABENCH_HISTORY
#include "history.hxx"
#endif
#ifdef LUPABENCH_PROBES
#include "forms.hxx"
#include "probes.hxx"
#endif

// The part of a history, or of STEP files.
static std::vector<TopoDS_Shape> inputs(const json &q) {
  if (q.contains("history")) {
    const auto &history = q.at("history");
#ifdef LUPABENCH_PROBES
    // A probe is one marked feature. The mark means nothing anywhere else.
    if (history.at("format") == "lupabench.history/1" &&
        history.at("features").size() == 1 &&
        history.at("features").at(0).contains("fixture"))
      return {probe(history)};
#endif
    known(history);
#ifdef LUPABENCH_HISTORY
    const auto shape = replay_sketches(history);
#else
    const auto shape = replay(history);
#endif
#ifdef LUPABENCH_PROBES
    if (q.contains("options") && q.at("options").contains("form"))
      return {reshaped(shape, q.at("options").at("form"))};
#endif
    return {shape};
  }
#ifndef LUPABENCH_STEP
  throw Unsupported("STEP files");
#else
  std::vector<TopoDS_Shape> shapes;
  for (const std::string path : q.at("files")) {
    STEPControl_Reader reader;
    Interface_Static::SetCVal("xstep.cascade.unit", "MM");
    made(reader.ReadFile(path.c_str()) == IFSelect_RetDone,
            "STEP read failed");
    const int roots = reader.NbRootsForTransfer();
    made(roots > 0 && reader.TransferRoots() == roots,
            "incomplete STEP root transfer");
    const auto shape = reader.OneShape();
    made(!shape.IsNull(), "empty STEP");

    shapes.push_back(shape);
  }
  return shapes;
#endif
}

using Clock = std::chrono::steady_clock;
static double since(Clock::time_point start) {
  return std::chrono::duration<double, std::milli>(Clock::now() - start).count();
}

static json measure(const json &q, const std::vector<TopoDS_Shape> &shapes, Clock::time_point start) {
  const double d = q.at("options").at("deflection");
  require(std::isfinite(d) && d > 0, "invalid deflection");
  const bool meshed = q.at("options").at("mesh");
  int solids = 0, nf = 0, ne = 0, nv = 0;
  bool valid = true;
  double area = 0, vol = 0;
  Bnd_Box bbox;
  std::map<std::string, int> kinds;
  std::vector<TopoDS_Solid> to_mesh;
  for (const auto &shape : shapes) {
    int count = 0;
    for (TopExp_Explorer ex(shape, TopAbs_SOLID); ex.More(); ex.Next()) {
      const auto solid = TopoDS::Solid(ex.Current());
      ++count;
      const bool good = BRepCheck_Analyzer(solid, true).IsValid();
#ifdef LUPABENCH_KERNEL
      // Whatever it built is its answer.
      valid = valid && good;
      GProp_GProps volume, surface;
      BRepGProp::VolumeProperties(solid, volume, 1.e-8);
      BRepGProp::SurfaceProperties(solid, surface, 1.e-8);
      const double v = volume.Mass(), a = surface.Mass();
#else
      made(good, "OCCT invalid solid");
      const auto [a, v] = exact::measure(solid, 1.e-8);
      made(v > 0 && a > 0, "non-positive properties");
#endif
      vol += v;
      area += a;
      BRepBndLib::AddOptimal(solid, bbox, false, false);
      TopTools_IndexedMapOfShape faces, edges, vertices;
      TopExp::MapShapes(solid, TopAbs_FACE, faces);
      TopExp::MapShapes(solid, TopAbs_EDGE, edges);
      TopExp::MapShapes(solid, TopAbs_VERTEX, vertices);
      nf += faces.Extent();
      ne += edges.Extent();
      nv += vertices.Extent();
      for (int i = 1; i <= faces.Extent(); ++i)
        ++kinds[kind(BRepAdaptor_Surface(TopoDS::Face(faces(i))).GetType())];
      if (meshed)
        to_mesh.push_back(solid);
    }
    made(count > 0, "no solids");
    solids += count;
  }
  made(solids && !bbox.IsVoid() && !bbox.IsOpen(), "no finite solid box");
  double x0, y0, z0, x1, y1, z1;
  bbox.Get(x0, y0, z0, x1, y1, z1);
  std::vector<double> positions;
  std::vector<unsigned> indices;
  // Triangles for faces whose mesh is too coarse at first. A test point very close to a wall asks for a far
  // finer mesh than the size of the part does. That one has many triangles anyway, and takes long.
  double spare = d < 1e-4 * std::hypot(x1 - x0, y1 - y0, z1 - z0) ? 100000. : 250000.;
  for (const auto &solid : to_mesh) {
#ifdef LUPABENCH_PROBES
    if (add_refined(solid, d, positions, indices))
      continue;
#endif
    add_mesh(solid, d, spare, positions, indices);
  }
  json body = {{"volume", vol},
               {"area", area},
               {"valid", valid},
               {"faces", nf},
               {"edges", ne},
               {"vertices", nv},
               {"face_kinds", kinds},
               {"bbox", {{"min", {x0, y0, z0}}, {"max", {x1, y1, z1}}}}};
  if (!valid)
    body["invalid_reason"] = "BRepCheck_Analyzer";
  if (meshed)
    body["mesh"] = {{"positions", std::move(positions)},
                    {"indices", std::move(indices)}};
#ifdef LUPABENCH_KERNEL
  body["ms"] = since(start);
#else
  (void)start;
#endif
  return {{"status", "ok"}, {"body", std::move(body)}};
}

#if defined(LUPABENCH_HISTORY) && defined(LUPABENCH_STEP)
#define LUPABENCH_JOBS
static void export_step(const TopoDS_Shape &part, const std::string &path) {
  STEPControl_Writer writer;
  Interface_Static::SetCVal("write.step.unit", "MM");
  made(writer.Transfer(part, STEPControl_AsIs) == IFSelect_RetDone, "STEP transfer failed");
  made(writer.Write(path.c_str()) == IFSelect_RetDone, "STEP write failed");
}
#endif

// The part of a job. It changes only when all of a request is done.
static TopoDS_Shape PART;

static json carry_out(const json &q) {
  const auto start = Clock::now();
  const auto &op = q.at("op");
  if (op == "hello") {
    json out = {{"status", "hello"}, {"kernel", KERNEL}, {"version", OCC_VERSION_COMPLETE}};
#if defined(LUPABENCH_KERNEL)
    out["capabilities"] = {"extrude",        "revolve",          "fillet", "chamfer",
                           "linear_pattern", "circular_pattern", "mirror", "shell"};
    for (const auto *more : {&SHAPES, &EDITS})
      for (const auto &type : *more)
        out["capabilities"].push_back(type);
#elif defined(LUPABENCH_PROBES)
    out["capabilities"] = {"extrude", "lupabench.probe/1"};
#endif
#ifdef LUPABENCH_JOBS
    out["jobs"] = {"open", "edit", "measure", "export"};
#ifndef __EMSCRIPTEN__
    // There it has one thread, which is at work when a cancel comes.
    out["jobs"].push_back("cancel");
#endif
#endif
    return out;
  }
  if (op == "replay" || op == "reference")
    return measure(q, inputs(q), start);
#ifdef LUPABENCH_JOBS
  const auto part = [] {
    require(!PART.IsNull(), "there is no part yet");
    return PART;
  };
  if (op == "measure") {
    // No mesh of an earlier request is used again.
    BRepTools::Clean(part());
    return measure(q, {PART}, start);
  }
  if (op == "open") {
    const auto shapes = inputs(q);
    TopoDS_Shape all = shapes.at(0);
    if (shapes.size() > 1) {
      TopoDS_Compound together;
      TopoDS_Builder builder;
      builder.MakeCompound(together);
      for (const auto &shape : shapes)
        builder.Add(together, shape);
      all = together;
    }
    PART = all;
  } else if (op == "edit") {
    const auto &history = q.at("history");
    known(history);
    // The kernel gets a copy, so that the part stays as it is if the edit fails.
    PART = replay_sketches(history, BRepBuilderAPI_Copy(part(), true, false).Shape());
  } else if (op == "export")
    export_step(part(), q.at("file"));
  else
    return {{"status", "unsupported"}, {"feature", "operation"}};
  return {{"status", "done"}, {"ms", since(start)}};
#else
  return {{"status", "unsupported"}, {"feature", "operation"}};
#endif
}

static json refusal(const char *by, const char *reason) {
  return {{"status", "refused"},
          {"stage", STAGE},
          {"reason", reason},
          {"by", by}};
}

static json answer(const std::string &line) {
  static const char *const stage = STAGE;
  STAGE = stage;
  json out;
  try {
    const json q = json::parse(line, nullptr, false);
    if (!q.is_object() || q.value("protocol", json()) != "lupabench/1")
      throw Malformed("not a request of lupabench/1");
    out = carry_out(q);
  } catch (const Stopped &) {
    out = {{"status", "cancelled"}};
  } catch (const Malformed &e) {
    out = {{"status", "error"}, {"reason", e.what()}};
  } catch (const Unsupported &e) {
    out = {{"status", "unsupported"},
           {"feature", e.what()},
           {"reason", "this program does not replay it"}};
  } catch (const Standard_Failure &e) {
    const char *what = e.GetMessageString();
    out = refusal("kernel", what ? what : "OCCT failure");
  } catch (const Refused &e) {
    out = refusal("kernel", e.what());
  } catch (const std::exception &e) {
    out = refusal("adapter", e.what());
  }
  // A step that was given up can fail in any way.
  if (given_up() && out.at("status") == "refused")
    out = {{"status", "cancelled"}};
  out["protocol"] = "lupabench/1";
  return out;
}

#if defined(__EMSCRIPTEN__) && defined(LUPABENCH_STEP)
// Emscripten opens no file in a program that brings no JavaScript along. The
// calls of WASI can: whoever runs the program has a folder with all files, and
// it is the first one after the three standard streams.
#include <cerrno>
#include <cstdint>
#include <cstring>
#include <fcntl.h>
#include <wasi/api.h>
extern "C" int __syscall_openat(int, const char *path, int flags, ...) {
  const __wasi_oflags_t how = (flags & O_CREAT ? __WASI_OFLAGS_CREAT : 0) |
                              (flags & O_TRUNC ? __WASI_OFLAGS_TRUNC : 0);
  __wasi_fd_t fd = 0;
  const auto wrong = __wasi_path_open(3, 0, path, std::strlen(path), how, ~__wasi_rights_t(0),
                                      ~__wasi_rights_t(0), 0, &fd);
  return wrong ? -ENOENT : int(fd);
}
#endif

int main() {
  // Keep any OCCT diagnostics away from protocol stdout.
#ifdef __EMSCRIPTEN__
  // Nothing there makes a second name for a file. OCCT writes to std::cout.
  std::ostream out(std::cout.rdbuf(std::cerr.rdbuf()));
  RUNNING = 1;
  for (std::string line; std::getline(std::cin, line);)
    out << answer(line).dump(-1, ' ', false, json::error_handler_t::replace) << "\n" << std::flush;
#else
  const int fd = dup(STDOUT_FILENO);
  dup2(STDERR_FILENO, STDOUT_FILENO);
  const auto reply = [&](const std::string &line) {
    const auto text = answer(line).dump(-1, ' ', false, json::error_handler_t::replace);
    std::cout.flush();
    std::fflush(stdout);
    dup2(fd, STDOUT_FILENO);
    std::cout << text << "\n" << std::flush;
    dup2(STDERR_FILENO, STDOUT_FILENO);
  };
  std::string line;
  // A cancel is read while the request before it runs.
  std::mutex lock;
  std::condition_variable more;
  std::queue<std::optional<std::string>> lines;
  std::thread reader([&] {
    int count = 0;
    std::string next;
    const auto add = [&](std::optional<std::string> one) {
      const std::lock_guard<std::mutex> hold(lock);
      lines.push(std::move(one));
      more.notify_one();
    };
    while (std::getline(std::cin, next)) {
      // A long line has a part in it.
      const auto q = next.size() < 1024 ? json::parse(next, nullptr, false) : json();
      if (q.is_object() && q.value("protocol", json()) == "lupabench/1" && q.value("op", json()) == "cancel")
        GIVEN_UP = count;
      else {
        ++count;
        add(next);
      }
    }
    add(std::nullopt);
  });
  RUNNING = 1;
  for (;; ++RUNNING) {
    {
      std::unique_lock<std::mutex> hold(lock);
      more.wait(hold, [&] { return !lines.empty(); });
      if (!lines.front())
        break;
      line = std::move(*lines.front());
      lines.pop();
    }
    reply(line);
  }
  reader.join();
#endif
}
