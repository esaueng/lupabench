//! Optional example for a separately built remus-lupabench-adapter checkout.
//! Answers `lupabench.probe/1` fixtures through Remus's public operations and
//! passes every other request to the ordinary adapter. Diagnostic only. The
//! released adapter advertises extrusion and never sees these fixtures.
use std::io::Read as _;
use std::time::Instant;

use remus_lupabench_adapter::protocol::{HISTORY_FORMAT, Options, PROTOCOL, Response};
use remus_lupabench_adapter::{answer_line, measure};
use remus_math::mat::Mat4;
use remus_math::nurbs::NurbsCurve;
use remus_math::vec::{Point3, Vec3};
use remus_operations::{blend_ops, copy, loft, primitives, push_pull, revolve, shell_op, sweep};
use remus_topology::Topology;
use remus_topology::builder::{make_circle_edge, make_planar_face, make_planar_face_from_wire};
use remus_topology::edge::{EdgeCurve, EdgeId};
use remus_topology::explorer::{face_vertices, solid_edges, solid_faces};
use remus_topology::face::{FaceId, FaceSurface};
use remus_topology::solid::SolidId;
use remus_topology::wire::Wire;
use serde_json::Value;

const FIXTURE: &str = "lupabench.probe/1";
/// Selector tolerance, millimetres for points and unitless for directions.
const TOL: f64 = 1e-7;

type Outcome<T> = Result<T, String>;

fn text(e: impl std::fmt::Display) -> String {
    e.to_string()
}

fn number(f: &Value, key: &str) -> Outcome<f64> {
    f[key].as_f64().ok_or_else(|| format!("missing {key}"))
}

fn triple(v: &Value) -> Outcome<[f64; 3]> {
    let a = v
        .as_array()
        .filter(|a| a.len() == 3)
        .ok_or("expected triple")?;
    let mut out = [0.0; 3];
    for (o, x) in out.iter_mut().zip(a) {
        *o = x.as_f64().ok_or("expected number")?;
    }
    Ok(out)
}

fn near(p: Point3, q: [f64; 3]) -> bool {
    (p.x() - q[0]).hypot(p.y() - q[1]).hypot(p.z() - q[2]) <= TOL
}

/// Exactly one candidate, or a refusal. Never an index or a nearest match.
fn only<T>(mut found: Vec<T>) -> Outcome<T> {
    match (found.pop(), found.is_empty()) {
        (Some(one), true) => Ok(one),
        (Some(_), false) => Err("ambiguous selector".into()),
        (None, _) => Err("unmatched selector".into()),
    }
}

/// A straight edge named by its two unordered endpoints.
fn edge(topo: &Topology, solid: SolidId, selector: &Value) -> Outcome<EdgeId> {
    let (a, b) = (triple(&selector["start"])?, triple(&selector["end"])?);
    let mut found = Vec::new();
    for id in solid_edges(topo, solid).map_err(text)? {
        let e = topo.edge(id).map_err(text)?;
        if !matches!(e.curve(), EdgeCurve::Line) {
            continue;
        }
        let p = topo.vertex(e.start()).map_err(text)?.point();
        let q = topo.vertex(e.end()).map_err(text)?.point();
        if (near(p, a) && near(q, b)) || (near(p, b) && near(q, a)) {
            found.push(id);
        }
    }
    only(found)
}

/// A planar face named by its centroid and outward normal. These fixtures only
/// select faces of a box, whose centroid is the mean of its four corners.
fn face(topo: &Topology, solid: SolidId, selector: &Value) -> Outcome<FaceId> {
    let (centre, n) = (triple(&selector["centroid"])?, triple(&selector["normal"])?);
    let mut found = Vec::new();
    for id in solid_faces(topo, solid).map_err(text)? {
        let f = topo.face(id).map_err(text)?;
        let FaceSurface::Plane { normal, .. } = f.surface() else {
            continue;
        };
        let sign = if f.is_reversed() { -1.0 } else { 1.0 };
        let normal = *normal * sign;
        let corners = face_vertices(topo, id).map_err(text)?;
        if corners.len() != 4 {
            return Err("selector supports rectangular faces only".into());
        }
        let mut mean = [0.0; 3];
        for v in corners {
            let p = topo.vertex(v).map_err(text)?.point();
            for (m, x) in mean.iter_mut().zip([p.x(), p.y(), p.z()]) {
                *m += x / 4.0;
            }
        }
        let aligned = near(Point3::new(normal.x(), normal.y(), normal.z()), n);
        if aligned && near(Point3::new(mean[0], mean[1], mean[2]), centre) {
            found.push(id);
        }
    }
    only(found)
}

fn disc(topo: &mut Topology, z: f64, r: f64) -> Outcome<FaceId> {
    let rim = make_circle_edge(
        topo,
        Point3::new(0.0, 0.0, z),
        Vec3::new(0.0, 0.0, 1.0),
        r,
        TOL,
    )
    .map_err(text)?;
    let wire = Wire::new(
        vec![remus_topology::wire::OrientedEdge::new(rim, true)],
        true,
    )
    .map_err(text)?;
    let wire = topo.add_wire(wire);
    make_planar_face_from_wire(topo, wire).map_err(text)
}

fn build(topo: &mut Topology, f: &Value) -> Outcome<Vec<SolidId>> {
    let h = number(f, "height")?;
    let kind = f["type"].as_str().ok_or("missing type")?;
    let axis = Vec3::new(0.0, 0.0, 1.0);
    let solid = match kind {
        "revolve" => {
            let (r, t) = (number(f, "radius")?, number(f, "inner_radius")?);
            let points = [(t, 0.0), (r, 0.0), (r, h), (t, h)].map(|(x, z)| Point3::new(x, 0.0, z));
            let profile = make_planar_face(topo, &points, TOL).map_err(text)?;
            let origin = Point3::new(0.0, 0.0, 0.0);
            revolve::revolve(topo, profile, origin, axis, std::f64::consts::TAU).map_err(text)?
        }
        "sweep" => {
            let profile = disc(topo, 0.0, number(f, "radius")?)?;
            let ends = vec![Point3::new(0.0, 0.0, 0.0), Point3::new(0.0, 0.0, h)];
            let path =
                NurbsCurve::new(1, vec![0.0, 0.0, 1.0, 1.0], ends, vec![1.0; 2]).map_err(text)?;
            sweep::sweep(topo, profile, &path).map_err(text)?
        }
        "loft" => {
            let ends = [
                disc(topo, 0.0, number(f, "radius")?)?,
                disc(topo, h, number(f, "top_radius")?)?,
            ];
            loft::loft(topo, &ends).map_err(text)?
        }
        _ => {
            let (w, d) = (number(f, "width")?, number(f, "depth")?);
            let block = primitives::make_box(topo, w, d, h).map_err(text)?;
            let target = &f["selector"];
            match kind {
                "assembly" => {
                    let [x, y, z] = triple(&f["translation"])?;
                    let moved = Mat4::translation(x, y, z);
                    let second =
                        copy::copy_and_transform_solid(topo, block, &moved).map_err(text)?;
                    return Ok(vec![block, second]);
                }
                "fillet" | "chamfer" => {
                    let (e, size) = ([edge(topo, block, target)?], number(f, "size")?);
                    let done = if kind == "fillet" {
                        blend_ops::fillet_v2(topo, block, &e, size)
                    } else {
                        blend_ops::chamfer_v2(topo, block, &e, size, size)
                    }
                    .map_err(text)?;
                    if done.is_partial || !done.failed.is_empty() {
                        return Err("partial blend".into());
                    }
                    done.solid
                }
                "shell" => {
                    let open = [face(topo, block, target)?];
                    shell_op::shell(topo, block, number(f, "thickness")?, &open).map_err(text)?
                }
                "pull_face" => {
                    let selected = [face(topo, block, target)?];
                    let n = triple(&target["normal"])?;
                    let v = triple(&f["displacement"])?;
                    let distance: f64 = n.iter().zip(v).map(|(a, b)| a * b).sum();
                    if n.iter().zip(v).any(|(a, b)| (a * distance - b).abs() > TOL) {
                        return Err("displacement is not along the normal".into());
                    }
                    push_pull::move_faces(topo, block, &selected, distance).map_err(text)?
                }
                other => return Err(format!("unsupported probe {other}")),
            }
        }
    };
    Ok(vec![solid])
}

fn answer(input: &str) -> Outcome<String> {
    let request: Value = serde_json::from_str(input).map_err(text)?;
    if request["protocol"] == PROTOCOL && request["op"] == "hello" {
        let mut greeting: Value = serde_json::from_str(&answer_line(input)).map_err(text)?;
        greeting["capabilities"] = serde_json::json!(["extrude", FIXTURE]);
        return Ok(greeting.to_string());
    }
    let history = &request["history"];
    let fixture = &history["features"][0];
    if request["op"] != "replay" || fixture["fixture"] != FIXTURE {
        return Ok(answer_line(input));
    }
    if request["protocol"] != PROTOCOL
        || history["format"] != HISTORY_FORMAT
        || history["features"].as_array().map(Vec::len) != Some(1)
    {
        return Err("expected one capability fixture".into());
    }
    let options: Options = serde_json::from_value(request["options"].clone()).map_err(text)?;
    let started = Instant::now();
    let mut topo = Topology::new();
    let response = match build(&mut topo, fixture) {
        Ok(solids) => measure::respond(&mut topo, &solids, options, started, "measure:empty"),
        Err(reason) => Response::Refused {
            stage: "probe".into(),
            reason,
        },
    };
    response.to_line().map_err(text)
}

fn main() -> Outcome<()> {
    let mut input = String::new();
    std::io::stdin().read_to_string(&mut input).map_err(text)?;
    println!("{}", answer(&input)?);
    Ok(())
}
