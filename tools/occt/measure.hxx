// The volume and the area of a solid, integrated over its exact surfaces.
//
// Worked out here and not by a function of the kernel: each stretch between two knots is cut in
// halves until two rules of different order agree on it, or it has been cut `depth` times.
#pragma once
#include <BRepAdaptor_Surface.hxx>
#include <BRepGProp.hxx>
#include <BRepGProp_Domain.hxx>
#include <BRepGProp_Face.hxx>
#include <GProp_GProps.hxx>
#include <TColStd_HArray1OfReal.hxx>
#include <TopExp_Explorer.hxx>
#include <TopoDS.hxx>
#include <array>
#include <cmath>

namespace exact {
// An area and a volume, integrated together.
using Both = std::array<double, 2>;

// Gauss-Kronrod with 7 and 15 points. An interval where the two differ too much is cut
// in halves, up to `depth` times.
template <class F>
static Both adapt(const F &f, double from, double to, const Both &allowed, int depth) {
  static const double at[8] = {0.991455371120812639206854697526329, 0.949107912342758524526189684047851,
                               0.864864423359769072789712788640926, 0.741531185599394439863864773280788,
                               0.586087235467691130294144391693260, 0.405845151377397166906606412076961,
                               0.207784955007898467600689403773245, 0.0};
  static const double kronrod[8] = {0.022935322010529224963732008058970, 0.063092092629978553290700663189204,
                                    0.104790010322250183839876322541518, 0.140653259715525918745189590510238,
                                    0.169004726639267902826583426598550, 0.190350578064785409913256402421014,
                                    0.204432940075298892414161999234649, 0.209482141084727828012999174891714};
  static const double gauss[4] = {0.129484966168869693270611432679082, 0.279705391489276667901467771423780,
                                  0.381830050505118944950369775488975, 0.417959183673469387755102040816327};
  const double middle = (from + to) / 2, half = (to - from) / 2;
  Both fine{}, coarse{};
  for (int i = 0; i < 8; ++i)
    for (int side = i < 7 ? -1 : 1; side <= 1; side += 2) {
      const Both y = f(middle + side * half * at[i]);
      for (int k = 0; k < 2; ++k) {
        fine[k] += half * kronrod[i] * y[k];
        if (i % 2)
          coarse[k] += half * gauss[i / 2] * y[k];
      }
    }
  const bool enough = std::abs(fine[0] - coarse[0]) <= allowed[0] &&
                      std::abs(fine[1] - coarse[1]) <= allowed[1];
  if (enough || depth == 0)
    return fine;
  const Both share{allowed[0] / 2, allowed[1] / 2};
  const Both a = adapt(f, from, middle, share, depth - 1);
  const Both b = adapt(f, middle, to, share, depth - 1);
  return {a[0] + b[0], a[1] + b[1]};
}

// The same over each stretch between two knots, where the integrand is smooth.
template <class F>
static Both between(const F &f, const TColStd_Array1OfReal &knots, const Both &allowed, int depth) {
  Both sum{};
  const int n = knots.Length() - 1;
  const Both share{allowed[0] / n, allowed[1] / n};
  for (int i = knots.Lower(); i < knots.Upper(); ++i) {
    const Both part = adapt(f, knots(i), knots(i + 1), share, depth);
    sum = {sum[0] + part[0], sum[1] + part[1]};
  }
  return sum;
}

// Green's theorem turns the integral over a face into one along its border.
static Both measure(const TopoDS_Face &shape, const gp_Pnt &centre, const Both &allowed) {
  const bool flat = BRepAdaptor_Surface(shape).GetType() == GeomAbs_Plane;
  BRepGProp_Face face(shape);
  double u0, u1, v0, v1;
  face.Bounds(u0, u1, v0, v1);
  const auto density = [&](double u, double v) -> Both {
    gp_Pnt p;
    gp_Vec n;
    face.Normal(u, v, p, n);
    return {n.Magnitude(), gp_Vec(centre, p).Dot(n) / 3};
  };
  Both sum{};
  for (BRepGProp_Domain border(shape); border.More(); border.Next()) {
    if (!face.Load(border.Value()))
      continue;
    const double from = face.FirstParameter(), to = face.LastParameter();
    const auto strip = [&](double t) -> Both {
      gp_Pnt2d p;
      gp_Vec2d along;
      face.D12d(t, p, along);
      const double u = std::min(std::max(p.X(), u0), u1);
      const double v = std::min(std::max(p.Y(), v0), v1);
      const double weight = std::abs(along.Y() * (to - from));
      Both inner{};
      if (flat) {
        const Both d = density(u, v);
        inner = {d[0] * (u - u0), d[1] * (u - u0)};
      } else if (u > u0 && weight > 0) {
        Handle(TColStd_HArray1OfReal) knots;
        face.GetUKnots(u0, u, knots);
        inner = between([&](double x) { return density(x, v); }, knots->Array1(),
                        {allowed[0] / weight / 4, allowed[1] / weight / 4}, 6);
      }
      return {inner[0] * along.Y(), inner[1] * along.Y()};
    };
    Handle(TColStd_HArray1OfReal) knots;
    face.GetTKnots(from, to, knots);
    const Both part = between(strip, knots->Array1(), allowed, 12);
    sum = {sum[0] + part[0], sum[1] + part[1]};
  }
  return sum;
}

// All faces of a solid, each number to `relative` of the whole.
static Both measure(const TopoDS_Solid &solid, double relative) {
  GProp_GProps volume, area;
  BRepGProp::VolumeProperties(solid, volume, true);
  BRepGProp::SurfaceProperties(solid, area);
  // Where faces do not quite meet, the volume depends on the point it is taken from.
  const gp_Pnt centre = volume.CentreOfMass();
  int edges = 0;
  for (TopExp_Explorer e(solid, TopAbs_EDGE); e.More(); e.Next())
    ++edges;
  const double share = relative / edges;
  const Both allowed{share * std::abs(area.Mass()), share * std::abs(volume.Mass())};
  Both sum{};
  for (TopExp_Explorer e(solid, TopAbs_FACE); e.More(); e.Next()) {
    const Both part = measure(TopoDS::Face(e.Current()), centre, allowed);
    sum = {sum[0] + part[0], sum[1] + part[1]};
  }
  return sum;
}
} // namespace exact
