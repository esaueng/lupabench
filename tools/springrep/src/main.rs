//! The `lupabench/1` adapter for the springrep kernel (docs/protocol.md).
//!
//! It replays all history versions with springrep's public operations and measures the result
//! with springrep. It repairs nothing: what springrep refuses is a refusal by the kernel. Only the
//! selectors are worked out here, because springrep names edges and faces in another way, and the
//! places of copies, because springrep has no pattern. The copies are its own moved shapes.
//!
//! In a job it keeps the part, and every edit starts from that. A cancel goes to springrep's own
//! context, so springrep itself decides when it can stop.

mod edits;
mod shapes;

use std::cell::RefCell;
use std::collections::{BTreeMap, BTreeSet};
use std::f64::consts::TAU;
use std::fmt::Display;
use std::path::PathBuf;
use std::process::ExitCode;
use std::rc::Rc;
use std::time::Instant;

use edits::Edit;
use lupabench::geom;
use lupabench::history::{
    Copied, EdgeSelector, FaceSelector, Feature, History, Loop, Operation, Segment, SketchProfile,
};
use lupabench::mesh::Mesh;
use lupabench::protocol::{
    Body, Envelope, JOB, Options, PROTOCOL, Refuser, Request, Response, serve,
};
use serde_json::Value;
use shapes::{Other, UpTo};
use springrep::blend::{Edges, Fallback, FilletOptions, Radius};
use springrep::ctx::{self, Ctx};
use springrep::distance::{Nearest, Selection};
use springrep::edit::{Affine, Wall};
use springrep::geom::{Curve, Surface};
use springrep::math::{Aabb, Frame, Transform, Vec2, Vec3};
use springrep::mesh::MeshOptions;
use springrep::profile::{self, NamedSegment, Profile, ProfileLoop};
#[cfg(feature = "step")]
use springrep::step;
use springrep::topo::{Brep, EdgeId, FaceId, FaceName, VertexId};
use springrep::{boolean, check, measure, mesh, pick, sweep};

/// Two faces that meet at a smaller angle than this from smooth have no edge to select, radians.
const SHARP: f64 = 0.1;
/// What a selector counts as equal, millimetres and radians.
const SAME: f64 = 1e-6;
/// A candidate this close behind the best one, and not equal to it, is a tie nobody can break.
const TIE: f64 = 1e-4;

/// Below this sine of the angle between them, two faces are smooth to springrep.
const ANGULAR: f64 = 1e-7;

thread_local! {
    static RUN: RefCell<Ctx> = const { RefCell::new(Ctx::NONE) };
}

/// What the request that is being answered runs under. A cancel reaches springrep by it.
fn run() -> Ctx {
    RUN.with_borrow(Clone::clone)
}

/// Why there is no part.
struct Refusal {
    stage: String,
    reason: String,
    by: Refuser,
}

/// An error of springrep at a stage of the replay.
fn kernel<E: Display>(stage: &str) -> impl Fn(E) -> Refusal + '_ {
    move |error| Refusal {
        stage: stage.to_owned(),
        reason: error.to_string(),
        by: Refuser::Kernel,
    }
}

/// Something this program refuses before it asks springrep.
fn refused(stage: &str, reason: impl Into<String>) -> Refusal {
    Refusal {
        stage: stage.to_owned(),
        reason: reason.into(),
        by: Refuser::Adapter,
    }
}

fn vector(p: [f64; 3]) -> Vec3 {
    Vec3::from_array(p)
}

fn outline(l: &Loop, name: &str) -> ProfileLoop {
    let point = |p: [f64; 2]| Vec2::new(p[0], p[1]);
    let segments = l.segments.iter().enumerate().map(|(i, segment)| {
        let segment = match *segment {
            Segment::Line { start, end } => profile::Segment::Line {
                a: point(start),
                b: point(end),
            },
            Segment::Arc {
                start,
                end,
                center,
                radius,
                ccw,
            } => {
                let angle = |p: [f64; 2]| (p[1] - center[1]).atan2(p[0] - center[0]);
                let turn = angle(end) - angle(start);
                profile::Segment::Arc {
                    center: point(center),
                    radius,
                    start: angle(start),
                    sweep: if ccw {
                        turn.rem_euclid(TAU)
                    } else {
                        -(-turn).rem_euclid(TAU)
                    },
                }
            }
            Segment::Circle {
                center,
                radius,
                ccw,
            } => profile::Segment::Circle {
                center: point(center),
                radius,
                ccw,
            },
        };
        NamedSegment::new(segment, format!("{name}{i}"))
    });
    ProfileLoop {
        segments: segments.collect(),
    }
}

fn sketch(placed: &SketchProfile) -> Result<(Profile, Frame), Refusal> {
    let holes = placed.profile.holes.iter().enumerate();
    let loops = std::iter::once(outline(&placed.profile.outer, "outer"))
        .chain(holes.map(|(i, hole)| outline(hole, &format!("hole{i}_"))));
    let f = &placed.frame;
    let frame =
        Frame::new(vector(f.origin), vector(f.z), vector(f.x)).map_err(kernel("profile"))?;
    let profile = Profile {
        loops: loops.collect(),
    };
    Ok((profile, frame))
}

/// The sweeps of one feature as one tool body.
fn united(sweeps: Vec<Brep>) -> Result<Brep, Refusal> {
    match <[Brep; 1]>::try_from(sweeps) {
        Ok([one]) => Ok(one),
        Err(none) if none.is_empty() => Err(refused("profile", "the feature has no profile")),
        Err(many) => ctx::boolean::union_all(&run(), &many.iter().collect::<Vec<_>>())
            .map_err(kernel("boolean:tool")),
    }
}

/// Combine tool bodies with the part so far.
fn combine(body: Option<&Brep>, tools: &[&Brep], operation: Operation) -> Result<Brep, Refusal> {
    let joins = matches!(operation, Operation::New | Operation::Join);
    let (stage, result) = match (body, tools, operation) {
        (None, [one], _) if joins => return Ok((*one).clone()),
        (None, ..) => return Err(refused("boolean", "there is no body to change")),
        (Some(b), [one], _) if joins => ("boolean:fuse", ctx::boolean::union(&run(), b, one)),
        (Some(b), many, Operation::New | Operation::Join) => {
            let all: Vec<&Brep> = std::iter::once(b).chain(many.iter().copied()).collect();
            ("boolean:fuse", ctx::boolean::union_all(&run(), &all))
        }
        (Some(b), [one], Operation::Cut) => {
            ("boolean:cut", ctx::boolean::difference(&run(), b, one))
        }
        (Some(b), many, Operation::Cut) => {
            ("boolean:cut", ctx::boolean::difference_all(&run(), b, many))
        }
        (Some(b), many, Operation::Intersect) => {
            let common = many.iter().try_fold(b.clone(), |b, one| {
                ctx::boolean::intersection(&run(), &b, one)
            });
            ("boolean:intersect", common)
        }
    };
    let result = result.map_err(kernel(stage))?;
    if result.face_count() == 0 {
        return Err(kernel(stage)("nothing is left"));
    }
    Ok(result)
}

/// An edge as a designer sees it: all the pieces between the same two faces that carry on smoothly
/// from one another.
struct Sharp {
    pieces: Vec<EdgeId>,
    faces: BTreeSet<FaceId>,
    length: f64,
    centre: Vec3,
    /// The direction, when it is one straight line.
    line: Option<Vec3>,
    /// The directions into the edge at each of its ends.
    ends: BTreeMap<VertexId, Vec<Vec3>>,
}

fn outward(body: &Brep, face: FaceId, at: Vec3) -> Vec3 {
    let face = body.face(face);
    let uv = face.surface.project(at);
    let normal = face.surface.normal(uv.x, uv.y).unit_or_zero();
    if face.reversed { -normal } else { normal }
}

/// Length and centroid of a curve between two parameters.
fn extent(curve: &Curve, from: f64, to: f64) -> (f64, Vec3) {
    let middle = curve.eval(f64::midpoint(from, to));
    match curve {
        Curve::Line(_) => (curve.eval(from).dist(curve.eval(to)), middle),
        Curve::Circle(circle) => {
            let half = 0.5 * (to - from).abs();
            let centre = circle.frame.origin;
            let towards = (middle - centre) * (half.sin() / half);
            (2.0 * half * circle.radius, centre + towards)
        }
        // No other curve has a formula for both. The error of the chords is far below SAME.
        _ => {
            let steps = 4096;
            let (mut length, mut moment, mut last) = (0.0, Vec3::ZERO, curve.eval(from));
            for i in 1..=steps {
                let next = curve.eval(from + (to - from) * f64::from(i) / f64::from(steps));
                let chord = next.dist(last);
                length += chord;
                moment += (next + last) * (0.5 * chord);
                last = next;
            }
            (length, moment * (1.0 / length))
        }
    }
}

fn sharp_edges(body: &Brep) -> Vec<Sharp> {
    let mut found: Vec<Sharp> = Vec::new();
    for id in body.edge_ids() {
        let edge = body.edge(id);
        let Some(curve) = &edge.curve else { continue };
        let (from, to) = edge.range;
        let middle = curve.eval(f64::midpoint(from, to));
        let sides = body.edge_uses(id).iter().map(|c| body.coedge_face(*c));
        let faces: BTreeSet<FaceId> = sides.collect();
        let normals: Vec<Vec3> = faces.iter().map(|f| outward(body, *f, middle)).collect();
        // One face on both sides is a seam.
        let [a, b] = normals[..] else { continue };
        if a.angle(b) <= SHARP {
            continue;
        }
        let (length, centre) = extent(curve, from, to);
        let mut ends: BTreeMap<VertexId, Vec<Vec3>> = BTreeMap::new();
        ends.entry(edge.start)
            .or_default()
            .push(curve.d1(from).1.unit_or_zero());
        ends.entry(edge.end)
            .or_default()
            .push(-curve.d1(to).1.unit_or_zero());
        let mut whole = Sharp {
            pieces: vec![id],
            faces,
            length,
            centre,
            line: if let Curve::Line(line) = curve {
                Some(line.dir)
            } else {
                None
            },
            ends,
        };
        while let Some(i) = found.iter().position(|other| carries_on(&whole, other)) {
            whole = joined(whole, found.swap_remove(i));
        }
        found.push(whole);
    }
    found
}

fn carries_on(a: &Sharp, b: &Sharp) -> bool {
    a.faces == b.faces
        && a.ends.iter().any(|(vertex, into_a)| {
            b.ends.get(vertex).is_some_and(|into_b| {
                into_a
                    .iter()
                    .any(|x| into_b.iter().any(|y| x.angle(-*y) <= SHARP))
            })
        })
}

fn joined(mut a: Sharp, b: Sharp) -> Sharp {
    let length = a.length + b.length;
    a.centre = (a.centre * a.length + b.centre * b.length) * (1.0 / length);
    a.length = length;
    a.pieces.extend(b.pieces);
    a.line = a.line.and(b.line);
    for (vertex, into) in b.ends {
        a.ends.entry(vertex).or_default().extend(into);
    }
    a
}

/// The places of the largest values. Equal ones are all kept, and nearly equal ones are refused.
fn farthest(values: &[f64]) -> Result<BTreeSet<usize>, Refusal> {
    let best = values.iter().copied().fold(f64::NEG_INFINITY, f64::max);
    if values.iter().any(|v| best - v > SAME && best - v < TIE) {
        return Err(refused(
            "select",
            "two candidates are too close to tell apart",
        ));
    }
    Ok((0..values.len())
        .filter(|&i| best - values[i] <= SAME)
        .collect())
}

fn named(
    body: &Brep,
    edges: &[Sharp],
    selector: &EdgeSelector,
) -> Result<BTreeSet<usize>, Refusal> {
    let which = |test: &dyn Fn(&Sharp) -> bool| -> BTreeSet<usize> {
        (0..edges.len()).filter(|&i| test(&edges[i])).collect()
    };
    let one = |found: BTreeSet<usize>| match found.len() {
        0 | 1 => Ok(found),
        n => Err(refused("select", format!("the point names {n} edges"))),
    };
    let found = match *selector {
        EdgeSelector::All => which(&|_| true),
        EdgeSelector::Through { point } => {
            let point = vector(point);
            one(which(&|edge| {
                edge.pieces.iter().any(|&id| {
                    let edge = body.edge(id);
                    edge.curve.as_ref().is_some_and(|curve| {
                        let nearest = curve.project(point, edge.range.0, edge.range.1);
                        curve.eval(nearest).dist(point) <= SAME
                    })
                })
            }))?
        }
        EdgeSelector::Nearest { point } => {
            let reach: Vec<f64> = edges
                .iter()
                .map(|e| -e.centre.dist(vector(point)))
                .collect();
            one(farthest(&reach)?)?
        }
        EdgeSelector::Parallel { direction } => which(&|edge| {
            edge.line
                .is_some_and(|line| line.cross(vector(direction)).norm() <= SAME)
        }),
        EdgeSelector::Extreme { direction } => {
            let reach: Vec<f64> = edges
                .iter()
                .map(|e| e.centre.dot(vector(direction)))
                .collect();
            farthest(&reach)?
        }
        EdgeSelector::Face { direction } => {
            let faces: Vec<FaceId> = body.face_ids().collect();
            let far = farthest_faces(body, &faces, vector(direction))?;
            which(&|edge| !edge.faces.is_disjoint(&far))
        }
    };
    if found.is_empty() {
        return Err(refused("select", "a selector names no sharp edge"));
    }
    Ok(found)
}

/// The body as the selectors see it: adjoining faces on one surface are one face. Springrep's
/// Booleans merge them, and its sweeps keep one for each segment of the sketch.
fn whole(body: Option<Brep>) -> Result<Brep, Refusal> {
    let body = body.ok_or_else(|| refused("history", "there is no body yet"))?;
    boolean::unify(&body).map_err(kernel("unify"))
}

fn select(body: &Brep, selectors: &[EdgeSelector]) -> Result<Vec<EdgeId>, Refusal> {
    let edges = sharp_edges(body);
    let mut chosen = BTreeSet::new();
    for selector in selectors {
        chosen.extend(named(body, &edges, selector)?);
    }
    if chosen.is_empty() {
        return Err(refused("select", "no edges are selected"));
    }
    Ok(chosen
        .iter()
        .flat_map(|&i| edges[i].pieces.clone())
        .collect())
}

/// The faces that the selectors name.
fn chosen_faces(body: &Brep, selectors: &[FaceSelector]) -> Result<BTreeSet<FaceId>, Refusal> {
    let faces: Vec<FaceId> = body.face_ids().collect();
    let mut chosen = BTreeSet::new();
    for selector in selectors {
        match *selector {
            FaceSelector::Through { point } => {
                let point = vector(point);
                let mut found = Vec::new();
                for &face in &faces {
                    let mut spot = Aabb::EMPTY;
                    spot.add(point);
                    if apart(&measure::face_bbox(body, face), &spot) {
                        continue;
                    }
                    let near = Nearest::of(body, &Selection::face(face));
                    let near = near.and_then(|near| near.to(point));
                    if near.map_err(kernel("select"))?.distance <= SAME {
                        found.push(face);
                    }
                }
                match found[..] {
                    [one] => chosen.insert(one),
                    [] => return Err(refused("select", "a selector names no face")),
                    _ => {
                        let reason = format!("the point names {} faces", found.len());
                        return Err(refused("select", reason));
                    }
                };
            }
            FaceSelector::Extreme { direction } => {
                chosen.extend(farthest_faces(body, &faces, vector(direction))?);
            }
        }
    }
    Ok(chosen)
}

/// The faces that a shell leaves open.
fn open_faces(body: &Brep, selectors: &[FaceSelector]) -> Result<Vec<FaceId>, Refusal> {
    let chosen = chosen_faces(body, selectors)?;
    if chosen.len() == body.face_count() {
        return Err(refused("select", "every face is open"));
    }
    Ok(chosen.into_iter().collect())
}

fn farthest_faces(
    body: &Brep,
    faces: &[FaceId],
    direction: Vec3,
) -> Result<BTreeSet<FaceId>, Refusal> {
    let reach: Vec<f64> = faces
        .iter()
        .map(|&f| measure::face_centroid(body, f).dot(direction))
        .collect();
    Ok(farthest(&reach)?.into_iter().map(|i| faces[i]).collect())
}

/// Hollow the part.
fn shell(body: &Brep, open: &[FaceSelector], thickness: f64, name: &str) -> Result<Brep, Refusal> {
    let open = open_faces(body, open)?;
    if let Some(hollow) = sharp_hollow(body, &open, thickness) {
        if hollow.face_count() == 0 {
            return Err(kernel("shell")("there is no hollow"));
        }
        return combine(Some(body), &[&hollow], Operation::Cut);
    }
    let hollow = ctx::edit::shell(&run(), body, &open, thickness, Wall::Inward, name)
        .map_err(kernel("shell"))?;
    let inner = FaceName::new(name, FaceName::INNER);
    let mut faces = hollow.face_ids();
    if !faces.any(|f| hollow.face(f).names.contains(&inner)) {
        return Err(kernel("shell")("there is no hollow"));
    }
    Ok(hollow)
}

/// The hollow of a part where springrep's shell would round it. Where the copy of a face beside an
/// inside corner has nothing left, that shell takes away the points far enough from the faces. The
/// protocol has the copies of the other faces carried on, as springrep does when it moves faces.
fn sharp_hollow(body: &Brep, open: &[FaceId], thickness: f64) -> Option<Brep> {
    // The other way the faces would move out. Springrep's shell refuses that itself.
    if thickness <= 0.0 {
        return None;
    }
    let convex: BTreeSet<EdgeId> = pick::convex_edges(body).ok()?.into_iter().collect();
    let beside: BTreeSet<FaceId> = body
        .edge_ids()
        .filter(|e| !convex.contains(e))
        .filter_map(|e| {
            let edge = body.edge(e);
            let [a, b] = body.edge_uses(e) else {
                return None;
            };
            let sides = [body.coedge_face(*a), body.coedge_face(*b)];
            let middle = f64::midpoint(edge.range.0, edge.range.1);
            let point = edge.curve.as_ref()?.eval(middle);
            let [n, m] = sides.map(|f| outward(body, f, point));
            // Two faces that carry on smoothly have no corner.
            (n.cross(m).norm() > ANGULAR).then_some(sides)
        })
        .flatten()
        .collect();
    if beside.is_empty() {
        return None;
    }
    let mut body = body.clone();
    let called = |f: FaceId| FaceName::new("face", f.index().to_string());
    for f in body.face_ids() {
        body.set_face_names(f, BTreeSet::from([called(f)]));
    }
    let moved = body.face_ids().filter(|f| !open.contains(f));
    let hollow =
        ctx::edit::offset_faces(&run(), &body, &moved.map(|f| (f, -thickness)).collect()).ok()?;
    let left: BTreeSet<&FaceName> = hollow
        .face_ids()
        .flat_map(|f| &hollow.face(f).names)
        .collect();
    let closes = beside.iter().any(|&f| !left.contains(&called(f)));
    closes.then_some(hollow)
}

#[derive(Clone, Copy, PartialEq)]
enum Blend {
    Fillet(f64),
    Chamfer(f64),
    /// The distance on the named faces, and the size on the other side.
    Unequal(f64, Other),
}

/// The edges that a blend names, and the faces that say from which side it counts.
#[derive(Clone)]
struct Picks {
    edges: Vec<EdgeSelector>,
    faces: Vec<FaceSelector>,
}

/// The part with a blend, and the boxes of the edges that it took and of the faces that it made.
fn blended(
    body: Option<Brep>,
    blend: Blend,
    picks: &[Picks],
    name: &str,
) -> Result<(Brep, Vec<Aabb>), Refusal> {
    let b = whole(body)?;
    let mut chosen = BTreeSet::new();
    let mut sides = BTreeMap::new();
    for pick in picks {
        let edges = select(&b, &pick.edges)?;
        if let Blend::Unequal(..) = blend {
            for (edge, face) in shapes::sides(&b, &edges, &pick.faces)? {
                if sides.insert(edge, face).is_some_and(|other| other != face) {
                    let reason = "an edge has a named face on both sides";
                    return Err(refused("select", reason));
                }
            }
        }
        chosen.extend(edges);
    }
    // Fillets go over the corners in the order that the protocol gives.
    let (mut b, mut boxes) = (b, Vec::new());
    while let Blend::Fillet(_) = blend {
        let (first, others) = in_order(&b, &chosen)?;
        if first.is_empty() {
            break;
        }
        let (half, more) = blend_edges(&b, blend, &first, &sides, name)?;
        let half = whole(Some(half))?;
        boxes.extend(more);
        chosen = left_of(&b, &others, &half)?;
        b = half;
        if chosen.is_empty() {
            return Ok((b, boxes));
        }
    }
    let (result, more) = blend_edges(&b, blend, &chosen, &sides, name)?;
    boxes.extend(more);
    Ok((result, boxes))
}

/// The edges that a fillet rounds in a step before the others, and those others. The protocol has
/// that for each named edge that is the only convex one, or the only hollow one, of three at a
/// corner where another one is named as well.
fn in_order(
    body: &Brep,
    chosen: &BTreeSet<EdgeId>,
) -> Result<(BTreeSet<EdgeId>, BTreeSet<EdgeId>), Refusal> {
    let edges = sharp_edges(body);
    let mut corners: BTreeMap<VertexId, Vec<(usize, Vec3)>> = BTreeMap::new();
    for (i, edge) in edges.iter().enumerate() {
        for (vertex, into) in &edge.ends {
            let here = corners.entry(*vertex).or_default();
            here.extend(into.iter().map(|way| (i, *way)));
        }
    }
    let mut named: BTreeSet<usize> = (0..edges.len())
        .filter(|&i| edges[i].pieces.iter().any(|e| chosen.contains(e)))
        .collect();
    // With those that carry on from them.
    let mut todo: Vec<usize> = named.iter().copied().collect();
    while let Some(i) = todo.pop() {
        for here in corners.values() {
            for (_, mine) in here.iter().filter(|(k, _)| *k == i) {
                for (other, way) in here {
                    if *other != i && mine.angle(-*way) <= SHARP && named.insert(*other) {
                        todo.push(*other);
                    }
                }
            }
        }
    }
    let convex: BTreeSet<EdgeId> = pick::convex_edges(body)
        .map_err(kernel("fillet"))?
        .into_iter()
        .collect();
    let alone = |among: &BTreeSet<usize>| -> BTreeSet<usize> {
        let mut found = BTreeSet::new();
        for here in corners.values() {
            let [a, b, c] = here[..] else { continue };
            let here = [a.0, b.0, c.0];
            let count = here.iter().filter(|i| among.contains(i)).count();
            let kinds = here.map(|i| convex.contains(&edges[i].pieces[0]));
            for k in 0..3 {
                let others = [kinds[(k + 1) % 3], kinds[(k + 2) % 3]];
                if count > 1 && among.contains(&here[k]) && !others.contains(&kinds[k]) {
                    found.insert(here[k]);
                }
            }
        }
        found
    };
    let first = alone(&named);
    if !alone(&first).is_empty() {
        return Err(refused("select", "edges at a corner have no order"));
    }
    let pieces = |of: &mut dyn Iterator<Item = &usize>| -> BTreeSet<EdgeId> {
        of.flat_map(|&i| edges[i].pieces.iter().copied()).collect()
    };
    let others = pieces(&mut named.difference(&first));
    Ok((pieces(&mut first.iter()), others))
}

/// What a first step leaves of some edges.
fn left_of(
    body: &Brep,
    edges: &BTreeSet<EdgeId>,
    after: &Brep,
) -> Result<BTreeSet<EdgeId>, Refusal> {
    let left: Vec<(EdgeId, Vec3)> = sharp_edges(after)
        .iter()
        .flat_map(|edge| &edge.pieces)
        .filter_map(|&id| {
            let edge = after.edge(id);
            let middle = f64::midpoint(edge.range.0, edge.range.1);
            Some((id, edge.curve.as_ref()?.eval(middle)))
        })
        .collect();
    let mut found = BTreeSet::new();
    for &id in edges {
        let edge = body.edge(id);
        let Some(curve) = &edge.curve else { continue };
        let on = left.iter().filter(|(_, point)| {
            let nearest = curve.project(*point, edge.range.0, edge.range.1);
            curve.eval(nearest).dist(*point) <= SAME
        });
        let before = found.len();
        found.extend(on.map(|(id, _)| *id));
        if found.len() == before {
            return Err(kernel("fillet")("nothing is left of an edge"));
        }
    }
    Ok(found)
}

/// The part after a blend of these edges, and the boxes of the edges and of the new faces.
fn blend_edges(
    b: &Brep,
    blend: Blend,
    chosen: &BTreeSet<EdgeId>,
    sides: &BTreeMap<EdgeId, FaceId>,
    name: &str,
) -> Result<(Brep, Vec<Aabb>), Refusal> {
    let edges: Vec<EdgeId> = chosen.iter().copied().collect();
    let result = match blend {
        Blend::Fillet(radius) => {
            // The protocol has a round that does not fit refused; springrep by default cuts it.
            let options = FilletOptions::default().fallback(Fallback::Refuse);
            let radius = Radius::Constant(radius);
            ctx::blend::fillet_with(&run(), b, Edges::Ids(&edges), radius, &options, name)
                .map_err(kernel("fillet"))
        }
        Blend::Chamfer(distance) => {
            ctx::blend::chamfer_edges(&run(), b, &edges, distance, name).map_err(kernel("chamfer"))
        }
        Blend::Unequal(distance, other) => shapes::unequal_chamfer(b, sides, distance, other, name),
    }?;
    let taken = edges.iter().filter_map(|&id| {
        let edge = b.edge(id);
        let curve = edge.curve.as_ref()?;
        Some(curve.bbox(edge.range.0, edge.range.1))
    });
    let made = result
        .face_ids()
        .filter(|&f| result.face(f).names.iter().any(|n| n.feature == name))
        .map(|f| measure::face_bbox(&result, f));
    let boxes = taken.chain(made).collect();
    Ok((result, boxes))
}

/// One change to the part, which a pattern can make again elsewhere, and the box that holds all
/// that it changes.
#[derive(Clone)]
struct Step {
    change: Change,
    reach: Aabb,
}

#[derive(Clone)]
enum Change {
    Tool(Operation, Rc<Brep>),
    /// Where this tool ends depends on the part.
    UpTo(UpTo),
    Blend(Blend, Picks),
}

impl Step {
    fn tool(operation: Operation, tool: Rc<Brep>) -> Self {
        // Both of them unite.
        let operation = match operation {
            Operation::New => Operation::Join,
            other => other,
        };
        Self {
            reach: measure::loose_bbox(&tool),
            change: Change::Tool(operation, tool),
        }
    }

    /// Nobody knows the reach before the tool is made.
    fn up_to(tool: UpTo) -> Self {
        Self {
            change: Change::UpTo(tool),
            reach: Aabb::EMPTY,
        }
    }

    fn blend(blend: Blend, picks: Picks, boxes: &[Aabb]) -> Self {
        let size = match blend {
            Blend::Unequal(distance, Other::Distance(other)) => distance.max(other),
            Blend::Fillet(size) | Blend::Chamfer(size) | Blend::Unequal(size, _) => size,
        };
        let mut reach = Aabb::EMPTY;
        for one in boxes {
            reach.union(one);
        }
        // The corner that a blend takes away stands out from its faces.
        let margin = Vec3::new(size, size, size);
        reach.min -= margin;
        reach.max += margin;
        Self {
            change: Change::Blend(blend, picks),
            reach,
        }
    }
}

/// Where a copy goes.
#[derive(Clone)]
enum Place {
    Moved(Transform),
    Mirrored(Affine),
}

impl Place {
    fn mirror(origin: Vec3, normal: Vec3) -> Self {
        let n = normal.unit_or_zero();
        let along = n.to_array();
        let row = |i: usize| {
            std::array::from_fn(|j| f64::from(u8::from(i == j)) - 2.0 * along[i] * along[j])
        };
        Self::Mirrored(Affine {
            m: std::array::from_fn(row),
            t: n * (2.0 * origin.dot(n)),
        })
    }

    fn point(&self, p: Vec3) -> Vec3 {
        match self {
            Self::Moved(motion) => motion.point(p),
            Self::Mirrored(map) => map.point(p),
        }
    }

    fn inverse(&self) -> Self {
        match self {
            Self::Moved(motion) => Self::Moved(motion.inverse()),
            Self::Mirrored(map) => Self::Mirrored(*map),
        }
    }

    fn body(&self, body: &Brep) -> Result<Brep, Refusal> {
        match self {
            Self::Moved(motion) => {
                let mut copy = body.clone();
                copy.transform(motion);
                Ok(copy)
            }
            Self::Mirrored(map) => ctx::edit::affine(&run(), body, map).map_err(kernel("mirror")),
        }
    }

    fn step(&self, step: &Step) -> Result<Step, Refusal> {
        let (blend, picks) = match &step.change {
            Change::Tool(operation, tool) => {
                return Ok(Step::tool(*operation, Rc::new(self.body(tool)?)));
            }
            Change::UpTo(tool) => return Ok(Step::up_to(tool.placed(self)?)),
            Change::Blend(blend, picks) => (blend, picks),
        };
        let moved = |point: &[f64; 3]| self.point(vector(*point)).to_array();
        let named = || {
            refused(
                "pattern",
                "only a blend that names its edges and faces with points can be copied",
            )
        };
        let edges = picks.edges.iter().map(|edge| match edge {
            EdgeSelector::Through { point } => Ok(EdgeSelector::Through {
                point: moved(point),
            }),
            _ => Err(named()),
        });
        let faces = picks.faces.iter().map(|face| match face {
            FaceSelector::Through { point } => Ok(FaceSelector::Through {
                point: moved(point),
            }),
            FaceSelector::Extreme { .. } => Err(named()),
        });
        let picks = Picks {
            edges: edges.collect::<Result<_, _>>()?,
            faces: faces.collect::<Result<_, _>>()?,
        };
        let ends = [step.reach.min, step.reach.max];
        let mut reach = Aabb::EMPTY;
        for corner in 0..8 {
            let [x, y, z] = [corner & 1, corner >> 1 & 1, corner >> 2];
            let corner = Vec3::new(ends[x].x, ends[y].y, ends[z].z);
            reach.add(self.point(corner));
        }
        let change = Change::Blend(*blend, picks);
        Ok(Step { change, reach })
    }
}

/// The places of the copies that a pattern or a mirror makes, in their order.
fn places(feature: &Feature) -> Result<Vec<Place>, Refusal> {
    match feature {
        Feature::LinearPattern { along, .. } => {
            let mut steps = vec![Vec3::ZERO];
            if along.is_empty() || along.len() > 2 || along.iter().any(|stride| stride.count < 1) {
                return Err(refused(
                    "pattern",
                    "the pattern has no directions or no copies",
                ));
            }
            for stride in along {
                let step = vector(stride.step);
                steps = (0..stride.count)
                    .flat_map(|i| {
                        steps
                            .iter()
                            .map(move |&before| before + step * f64::from(i))
                    })
                    .collect();
            }
            let moved = steps.into_iter().skip(1);
            Ok(moved
                .map(|by| Place::Moved(Transform::translation(by)))
                .collect())
        }
        Feature::CircularPattern {
            axis, angle, count, ..
        } => {
            if *count < 1 {
                return Err(refused("pattern", "the pattern has no copies"));
            }
            let (origin, about) = (vector(axis.origin), vector(axis.direction));
            let turn = |i| Transform::rotation(origin, about, angle * f64::from(i));
            Ok((1..*count).map(|i| Place::Moved(turn(i))).collect())
        }
        Feature::Mirror { plane, .. } => Ok(vec![Place::mirror(
            vector(plane.origin),
            vector(plane.normal),
        )]),
        _ => Ok(Vec::new()),
    }
}

fn apart(a: &Aabb, b: &Aabb) -> bool {
    let gap = |low: Vec3, high: Vec3| {
        let gap = (low - high).to_array();
        gap.into_iter().fold(f64::NEG_INFINITY, f64::max)
    };
    gap(a.min, b.max).max(gap(b.min, a.max)) > SAME
}

fn holds(outer: &Aabb, inner: &Aabb) -> bool {
    let mut both = *outer;
    both.union(inner);
    both == *outer
}

/// Put steps together that can be carried out at once, where that gives the same body. A step goes
/// ahead of others that it is apart from. Tools of one kind go together, and so do equal blends
/// that are apart, unless each blend has to be made by itself.
fn batches(steps: &[Step], body: &Brep, blends_together: bool) -> Vec<Vec<Step>> {
    // Cuts that could take away the whole part stay where they are: nothing brings it back.
    let mut cuts = Aabb::EMPTY;
    let mut known = true;
    for step in steps {
        match &step.change {
            Change::Tool(Operation::Cut, _) => cuts.union(&step.reach),
            Change::UpTo(tool) if tool.operation == Operation::Cut => known = false,
            _ => {}
        }
    }
    let survives = known && !holds(&cuts, &measure::bbox(body));
    let mut batches: Vec<Vec<Step>> = Vec::new();
    for step in steps {
        let clear = |batch: &[Step]| batch.iter().all(|other| apart(&other.reach, &step.reach));
        let mut place = None;
        for (i, batch) in batches.iter().enumerate().rev() {
            let (fits, passes) = match (&batch[0].change, &step.change) {
                (Change::UpTo(a), Change::UpTo(b)) => (a.operation == b.operation, false),
                // It has to find the part as the steps before it leave it.
                (Change::UpTo(_), _) | (_, Change::UpTo(_)) => (false, false),
                (Change::Tool(a, _), Change::Tool(b, _)) if a == b => (true, true),
                (Change::Tool(..), Change::Tool(..)) => (false, survives && clear(batch)),
                (Change::Blend(a, _), Change::Blend(b, _)) if a == b => {
                    let clear = blends_together && clear(batch);
                    (clear, clear)
                }
                _ => (false, blends_together && clear(batch)),
            };
            if fits {
                place = Some(i);
            }
            if fits || !passes {
                break;
            }
        }
        match place {
            Some(i) => batches[i].push(step.clone()),
            None => batches.push(vec![step.clone()]),
        }
    }
    batches
}

/// Carry out extrusions up to a face, all of one operation. Those go together whose face none of
/// the others can cover or cut.
fn up_to(mut body: Brep, batch: &[Step]) -> Result<Brep, Refusal> {
    let mut seen = whole(Some(body.clone()))?;
    let mut waiting: Vec<Brep> = Vec::new();
    let mut operation = Operation::Join;
    for step in batch {
        let Change::UpTo(tool) = &step.change else {
            continue;
        };
        operation = tool.operation;
        let mut spot = Aabb::EMPTY;
        if let Some(point) = tool.point() {
            spot.add(point);
        }
        let clear = |other: &Brep| apart(&measure::loose_bbox(other), &spot);
        if !waiting.iter().all(clear) {
            body = combine(Some(&body), &waiting.iter().collect::<Vec<_>>(), operation)?;
            seen = whole(Some(body.clone()))?;
            waiting.clear();
        }
        waiting.push(tool.tool(&seen)?);
    }
    combine(Some(&body), &waiting.iter().collect::<Vec<_>>(), operation)
}

/// Carry out batches on the part. Unless the blends may leave the boxes of their steps, one that
/// does is refused: the order may then matter after all.
fn carry_out(
    mut body: Brep,
    batches: Vec<Vec<Step>>,
    may_leave: bool,
    name: &str,
) -> Result<Brep, Refusal> {
    for (i, batch) in batches.into_iter().enumerate() {
        if let Change::UpTo(_) = batch[0].change {
            body = up_to(body, &batch)?;
            continue;
        }
        let mut tools = Vec::new();
        let mut picks = Vec::new();
        let mut kind = None;
        for step in &batch {
            match &step.change {
                Change::Tool(operation, tool) => {
                    kind = Some(*operation);
                    tools.push(&**tool);
                }
                Change::UpTo(_) => {}
                Change::Blend(_, more) => picks.push(more.clone()),
            }
        }
        if let Some(operation) = kind {
            body = combine(Some(&body), &tools, operation)?;
        } else if let Change::Blend(blend, _) = batch[0].change {
            let (next, boxes) = blended(Some(body), blend, &picks, &format!("{name}_{i}"))?;
            let kept = |one: &Aabb| batch.iter().any(|step| holds(&step.reach, one));
            if !may_leave && !boxes.iter().all(kept) {
                return Err(refused("pattern", "the blends of two copies may meet"));
            }
            body = next;
        }
    }
    Ok(body)
}

/// The steps of the features that a pattern names, in the order of the history. `steps` has those
/// of every earlier feature, or nothing for one that cannot be copied.
fn copied<'a>(
    history: &History,
    steps: &'a [Option<Vec<Step>>],
    names: &[String],
) -> Result<Vec<&'a Step>, Refusal> {
    let mut chosen = BTreeSet::new();
    for name in names {
        let earlier = history.features[..steps.len()].iter().enumerate();
        let mut found = earlier.filter(|(_, f)| f.name() == name).map(|(i, _)| i);
        let (Some(one), None) = (found.next(), found.next()) else {
            let reason = format!("{name:?} is not the name of one earlier feature");
            return Err(refused("pattern", reason));
        };
        if !chosen.insert(one) {
            return Err(refused("pattern", format!("{name:?} is named twice")));
        }
    }
    let mut all = Vec::new();
    for i in chosen {
        let Some(steps) = &steps[i] else {
            let reason = format!("{:?} cannot be copied", history.features[i].name());
            return Err(refused("pattern", reason));
        };
        all.extend(steps);
    }
    if all.is_empty() {
        return Err(refused("pattern", "there is nothing to copy"));
    }
    Ok(all)
}

/// Carry out a feature that copies, and give back the steps that a later one can repeat.
fn repeat(
    history: &History,
    earlier: &[Option<Vec<Step>>],
    feature: &Feature,
    of: &Copied,
    body: Brep,
    name: &str,
) -> Result<(Brep, Option<Vec<Step>>), Refusal> {
    let places = places(feature)?;
    let names = match of {
        Copied::Body => {
            let copies: Vec<Brep> = places
                .iter()
                .map(|place| place.body(&body))
                .collect::<Result<_, _>>()?;
            if copies.is_empty() {
                return Ok((body, None));
            }
            let copies: Vec<&Brep> = copies.iter().collect();
            return Ok((combine(Some(&body), &copies, Operation::Join)?, None));
        }
        Copied::Features { names } => names,
    };
    let originals = copied(history, earlier, names)?;
    let mut steps = Vec::new();
    for place in &places {
        for step in &originals {
            steps.push(place.step(step)?);
        }
    }
    // Every blend by itself, as the protocol says it, or together where that saves something.
    let plain = batches(&steps, &body, false);
    let short = batches(&steps, &body, true);
    if short.len() < plain.len()
        && let Ok(done) = carry_out(body.clone(), short, false, name)
    {
        return Ok((done, Some(steps)));
    }
    Ok((carry_out(body, plain, true, name)?, Some(steps)))
}

/// The tool body of a feature that needs no part.
fn tool(feature: &Feature, name: &str) -> Result<(Operation, Brep), Refusal> {
    let mut sweeps = Vec::new();
    let operation = match feature {
        Feature::Extrude {
            profiles,
            operation,
            from,
            to,
            ..
        } => {
            for (k, placed) in profiles.iter().enumerate() {
                let (profile, frame) = sketch(placed)?;
                let frame = frame.translated(frame.z * *from);
                let sweep = sweep::extrude(&profile, &frame, to - from, &format!("{name}_{k}"));
                sweeps.push(sweep.map_err(kernel("extrude"))?);
            }
            operation
        }
        Feature::Revolve {
            profiles,
            operation,
            axis,
            from,
            to,
            ..
        } => {
            let (origin, along) = (vector(axis.origin), vector(axis.direction));
            for (k, placed) in profiles.iter().enumerate() {
                let (profile, frame) = sketch(placed)?;
                let frame = frame.transformed(&Transform::rotation(origin, along, *from));
                let name = format!("{name}_{k}");
                let sweep = sweep::revolve(&profile, &frame, origin, along, to - from, &name);
                sweeps.push(sweep.map_err(kernel("revolve"))?);
            }
            operation
        }
        Feature::Sweep {
            profiles,
            operation,
            path,
            ..
        } => return Ok((*operation, shapes::swept(profiles, path, name)?)),
        Feature::Loft {
            sections,
            operation,
            ..
        } => return Ok((*operation, shapes::loft(sections, name)?)),
        _ => return Err(refused("profile", "the feature has no profile")),
    };
    Ok((*operation, united(sweeps)?))
}

/// Blend the part, and give back the step that a pattern can repeat.
fn blend_step(
    body: Option<Brep>,
    blend: Blend,
    edges: &[EdgeSelector],
    faces: &[FaceSelector],
    name: &str,
) -> Result<(Brep, Option<Vec<Step>>), Refusal> {
    let picks = Picks {
        edges: edges.to_vec(),
        faces: faces.to_vec(),
    };
    let (next, boxes) = blended(body, blend, std::slice::from_ref(&picks), name)?;
    let step = Step::blend(blend, picks, &boxes);
    Ok((next, Some(vec![step])))
}

/// Carry out the features of a history, on a part or from nothing. The names of the new faces
/// start with `prefix`.
fn replay(history: &History, mut body: Option<Brep>, prefix: &str) -> Result<Brep, Refusal> {
    let missing = || refused("history", "there is no body yet");
    let mut steps: Vec<Option<Vec<Step>>> = Vec::new();
    for (i, feature) in history.features.iter().enumerate() {
        let name = format!("{prefix}feature{i}");
        let (next, made) = match feature {
            Feature::Extrude { .. }
            | Feature::Revolve { .. }
            | Feature::Sweep { .. }
            | Feature::Loft { .. } => {
                let (operation, tool) = tool(feature, &name)?;
                let next = combine(body.as_ref(), &[&tool], operation)?;
                // Nothing can copy a feature that intersects.
                let copied = operation != Operation::Intersect;
                let step = Step::tool(operation, Rc::new(tool));
                (next, copied.then(|| vec![step]))
            }
            Feature::Fillet { edges, radius, .. } => {
                blend_step(body, Blend::Fillet(*radius), edges, &[], &name)?
            }
            Feature::Chamfer {
                edges, distance, ..
            } => blend_step(body, Blend::Chamfer(*distance), edges, &[], &name)?,
            Feature::UnequalChamfer {
                distance,
                other,
                angle,
                faces,
                edges,
                ..
            } => {
                let other = match (other, angle) {
                    (Some(other), None) => Other::Distance(*other),
                    (None, Some(angle)) => Other::Angle(*angle),
                    _ => {
                        let reason = "it needs either another distance or an angle";
                        return Err(refused("unequal_chamfer", reason));
                    }
                };
                blend_step(body, Blend::Unequal(*distance, other), edges, faces, &name)?
            }
            Feature::ExtrudeToFace {
                profiles,
                operation,
                from,
                face,
                ..
            } => {
                let tool = UpTo::new(*operation, profiles, *from, *face, &name)?;
                let step = Step::up_to(tool);
                let next = up_to(body.ok_or_else(missing)?, std::slice::from_ref(&step))?;
                let copied = *operation != Operation::Intersect;
                (next, copied.then(|| vec![step]))
            }
            Feature::Draft {
                angle,
                plane,
                faces,
                ..
            } => (shapes::draft(whole(body)?, faces, plane, *angle)?, None),
            Feature::LinearPattern { of, .. }
            | Feature::CircularPattern { of, .. }
            | Feature::Mirror { of, .. } => repeat(
                history,
                &steps,
                feature,
                of,
                body.ok_or_else(missing)?,
                &name,
            )?,
            Feature::Shell {
                thickness, open, ..
            } => (shell(&whole(body)?, open, *thickness, &name)?, None),
            Feature::MoveFaces { faces, by, .. } => {
                (edits::edited(body, Edit::Move(*by), faces)?, None)
            }
            Feature::DeleteFaces { faces, .. } => (edits::edited(body, Edit::Delete, faces)?, None),
            Feature::ResizeHole { faces, radius, .. } => {
                (edits::edited(body, Edit::Hole(*radius), faces)?, None)
            }
            Feature::ResizeFillet { faces, radius, .. } => {
                (edits::edited(body, Edit::Fillet(*radius), faces)?, None)
            }
            Feature::ResizeChamfer {
                faces, distance, ..
            } => (edits::edited(body, Edit::Chamfer(*distance), faces)?, None),
        };
        body = Some(next);
        steps.push(made);
    }
    body.ok_or_else(missing)
}

/// Read STEP files as one body.
#[cfg(feature = "step")]
fn import(files: &[PathBuf]) -> Result<Brep, Refusal> {
    let mut all = Brep::new();
    for file in files {
        let bytes = std::fs::read(file).map_err(|e| refused("import", e.to_string()))?;
        let read = step::read(&bytes, "part").map_err(kernel("import"))?;
        if !read.rejected.is_empty() {
            return Err(kernel("import")(read.rejected.join("; ")));
        }
        all.append(&read.brep);
    }
    if all.face_count() == 0 {
        return Err(kernel("import")("no solids"));
    }
    Ok(all)
}

fn surface_kind(surface: &Surface) -> &'static str {
    match surface {
        Surface::Plane(_) => "plane",
        Surface::Cylinder(_) => "cylinder",
        Surface::Cone(_) => "cone",
        Surface::Sphere(_) => "sphere",
        Surface::Torus(_) => "torus",
        Surface::Nurbs(_) => "bspline",
        _ => "other",
    }
}

/// Without its translators it reads no files.
#[cfg(not(feature = "step"))]
fn import(_: &[PathBuf]) -> Result<Brep, Refusal> {
    Err(refused("import", "left out"))
}

/// Write the part to a STEP file.
#[cfg(feature = "step")]
fn export(body: &Brep, file: &PathBuf) -> Result<(), Refusal> {
    let text = step::write(body, "part").map_err(kernel("export"))?;
    std::fs::write(file, text).map_err(|e| refused("export", e.to_string()))
}

#[cfg(not(feature = "step"))]
fn export(_: &Brep, _: &PathBuf) -> Result<(), Refusal> {
    Err(refused("export", "left out"))
}

/// A start for the names of new faces that no face of the part has. Springrep's files keep the
/// names, so they can come from an earlier job too.
fn unused(body: &Brep) -> String {
    let taken = |prefix: &str| {
        let mut names = body.face_ids().flat_map(|f| &body.face(f).names);
        names.any(|name| name.feature.starts_with(prefix))
    };
    let mut k = 0;
    loop {
        let prefix = format!("edit{k}_");
        if !taken(&prefix) {
            return prefix;
        }
        k += 1;
    }
}

fn measured(body: &Brep, options: Options, start: Instant) -> Result<Response, Refusal> {
    let issues = check::check(body);
    let (area, volume) = measure::area_and_volume(body);
    let bbox = measure::bbox(body);
    let mut face_kinds = BTreeMap::new();
    for face in body.face_ids() {
        let kind = surface_kind(&body.face(face).surface);
        *face_kinds.entry(kind.to_owned()).or_insert(0) += 1;
    }
    let mesh = if options.mesh {
        let within = MeshOptions::within(options.deflection);
        let mesh = mesh::tessellate(body, &within).map_err(kernel("mesh"))?;
        Some(Mesh {
            positions: mesh.positions.iter().flat_map(|p| p.to_array()).collect(),
            indices: mesh.triangles.into_iter().flatten().collect(),
        })
    } else {
        None
    };
    let edges = body.edge_ids().filter(|&e| !body.edge(e).is_degenerate());
    Ok(Response::Ok {
        body: Body {
            volume,
            area,
            bbox: geom::Aabb {
                min: bbox.min.to_array(),
                max: bbox.max.to_array(),
            },
            faces: body.face_count(),
            edges: edges.count(),
            vertices: body.vertex_ids().count(),
            face_kinds,
            valid: issues.is_empty(),
            invalid_reason: issues.first().map(|issue| issue.message.clone()),
            mesh,
            ms: Some(start.elapsed().as_secs_f64() * 1e3),
        },
    })
}

/// What a request may ask for.
const OPERATIONS: &[&str] = if cfg!(feature = "step") {
    &[
        "hello",
        "replay",
        "reference",
        "open",
        "edit",
        "measure",
        "export",
        "cancel",
    ]
} else {
    &["hello", "replay", "open", "edit", "measure"]
};

/// The features that it replays, in the order in which the versions of the history brought them.
const FEATURES: &[&str] = &[
    "extrude",
    "revolve",
    "fillet",
    "chamfer",
    "linear_pattern",
    "circular_pattern",
    "mirror",
    "shell",
    "move_faces",
    "delete_faces",
    "resize_hole",
    "resize_fillet",
    "resize_chamfer",
    "extrude_to_face",
    "sweep",
    "loft",
    "unequal_chamfer",
    "draft",
];

const EDGES: &[&str] = &["all", "through", "nearest", "parallel", "extreme", "face"];
const FACES: &[&str] = &["through", "extreme"];

/// The first part of a request that this program does not know, wherever it stands. A later version
/// of the protocol may bring one, and it is not an error.
fn unknown(request: &Value) -> Option<String> {
    let word = |value: &Value, key: &str| value.get(key).and_then(Value::as_str).map(str::to_owned);
    let known = |word: &Option<String>, all: &[&str]| {
        word.as_ref()
            .is_none_or(|word| all.contains(&word.as_str()))
    };
    let op = word(request, "op");
    if !known(&op, OPERATIONS) {
        return op;
    }
    // Anywhere else a history is a field that nobody asked for.
    if !matches!(op.as_deref(), Some("replay" | "open" | "edit")) {
        return None;
    }
    let history = request.get("history")?;
    let format = word(history, "format");
    let features = match format.as_deref() {
        Some("lupabench.history/1") => &FEATURES[..1],
        Some("lupabench.history/2") => &FEATURES[..4],
        Some("lupabench.history/3") => FEATURES,
        _ => return format.or_else(|| Some("history without a format".to_owned())),
    };
    for feature in history.get("features")?.as_array()? {
        let kind = word(feature, "type");
        if !known(&kind, features) {
            return kind;
        }
        // A field that a feature does not have says nothing.
        let edges = ("edges", "edge selector", EDGES);
        let faces = ("faces", "face selector", FACES);
        let fields = match kind.as_deref() {
            Some("fillet" | "chamfer") => vec![edges],
            Some("unequal_chamfer") => vec![edges, faces],
            Some("shell") => vec![("open", "face selector", FACES)],
            Some("extrude_to_face") => vec![("face", "face selector", FACES)],
            Some("sweep") => vec![("path", "path segment", &["line", "arc"][..])],
            Some(
                "move_faces" | "delete_faces" | "resize_hole" | "resize_fillet" | "resize_chamfer"
                | "draft",
            ) => vec![faces],
            Some("linear_pattern" | "circular_pattern" | "mirror") => {
                vec![("of", "copy of", &["features", "body"][..])]
            }
            Some("loft") => vec![],
            _ => continue,
        };
        // A section of a loft has no type. It is an outline or a point.
        let sections = (kind.as_deref() == Some("loft")).then(|| feature.get("sections"));
        let sections = sections.flatten().and_then(Value::as_array);
        let odd = |part: &Value| part.get("profile").or(part.get("point")).is_none();
        if sections.into_iter().flatten().any(odd) {
            return Some("loft section".to_owned());
        }
        for (key, what, all) in fields {
            let value = feature.get(key);
            let one = value.filter(|value| value.is_object()).into_iter();
            let many = value.and_then(Value::as_array).into_iter().flatten();
            for part in one.chain(many) {
                let kind = word(part, "type");
                if !known(&kind, all) {
                    return kind.map(|kind| format!("{what} {kind}"));
                }
            }
        }
    }
    None
}

/// The part of a job.
#[derive(Default)]
struct Job {
    part: Option<Brep>,
}

impl Job {
    fn part(&self) -> Result<&Brep, Refusal> {
        let missing = || refused("job", "there is no part yet");
        self.part.as_ref().ok_or_else(missing)
    }

    /// Carry out one request. The part changes only when all of it is done.
    fn carry_out(&mut self, request: Request) -> Result<Response, Refusal> {
        let start = Instant::now();
        let part = match request {
            Request::Hello => {
                let jobs = JOB.into_iter();
                let more = OPERATIONS.iter().copied();
                // There are no threads in WebAssembly, so it hears no cancel.
                let more = more.filter(|op| {
                    *op == "export" || *op == "cancel" && !cfg!(target_family = "wasm")
                });
                return Ok(Response::Hello {
                    kernel: "springrep".to_owned(),
                    version: springrep::VERSION.to_owned(),
                    capabilities: FEATURES.iter().map(|&feature| feature.to_owned()).collect(),
                    jobs: jobs.chain(more).map(str::to_owned).collect(),
                });
            }
            Request::Replay {
                history, options, ..
            } => return measured(&replay(&history, None, "")?, options, start),
            Request::Reference { files, options, .. } => {
                return measured(&import(&files)?, options, start);
            }
            Request::Measure { options } => return measured(self.part()?, options, start),
            Request::Open { history, files, .. } => match history {
                Some(history) => Some(replay(&history, None, "")?),
                None => Some(import(&files)?),
            },
            Request::Edit { history } => {
                let part = self.part()?;
                Some(replay(&history, Some(part.clone()), &unused(part))?)
            }
            Request::Export { file } => {
                export(self.part()?, &file)?;
                None
            }
            Request::Cancel => None,
        };
        if part.is_some() {
            self.part = part;
        }
        let ms = Some(start.elapsed().as_secs_f64() * 1e3);
        Ok(Response::Done { ms })
    }

    fn answer(&mut self, text: &str, under: &Ctx) -> Response {
        let error = |reason: String| Response::Error { reason };
        let request: Value = match serde_json::from_str(text) {
            Ok(request) => request,
            Err(e) => return error(format!("bad request: {e}")),
        };
        if request.get("protocol").and_then(Value::as_str) != Some(PROTOCOL) {
            return error(format!("the request is not {PROTOCOL}"));
        }
        if let Some(feature) = unknown(&request) {
            return Response::Unsupported {
                feature,
                reason: "this adapter does not replay it".to_owned(),
            };
        }
        let request = match serde_json::from_value::<Envelope>(request) {
            Ok(envelope) => envelope.request,
            Err(e) => return error(format!("bad request: {e}")),
        };
        RUN.set(under.clone());
        match self.carry_out(request) {
            Ok(response) => response,
            // Whatever it stopped at, it was told to stop.
            Err(_) if under.is_canceled() => Response::Cancelled,
            Err(refusal) => Response::Refused {
                stage: refusal.stage,
                reason: refusal.reason,
                by: Some(refusal.by),
            },
        }
    }
}

fn main() -> ExitCode {
    let mut job = Job::default();
    if serve(Ctx::new, Ctx::cancel, |text, under| job.answer(text, under)).is_err() {
        return ExitCode::from(2);
    }
    ExitCode::SUCCESS
}
