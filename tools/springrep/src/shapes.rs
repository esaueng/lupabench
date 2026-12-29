//! Sweeps, lofts, extrusions up to a face, unequal chamfers and drafts (docs/protocol.md, the
//! sections with those names).
//!
//! Springrep has an operation for each of them. Three mean less than the protocol does:
//!
//! - Its extrusion ends at a solid, and not at the whole surface of a face. So it gets a solid that
//!   the surface bounds.
//! - Its loft finds out by itself which points of two sections match. A connection says it for
//!   sections without holes. Where springrep would match a hole in another way than the design
//!   does, the outline and the holes are lofted apart, and the holes are cut out.
//! - Its draft goes on when a face closes. The protocol has that refused.

use std::collections::{BTreeMap, BTreeSet};
use std::f64::consts::TAU;
use std::rc::Rc;

use lupabench::history::{FaceSelector, Loop, Operation, Plane, Segment, SketchProfile};
use lupabench::shapes::{PathSegment, Section};
use springrep::blend::{ChamferOptions, ChamferSize, EdgeName, Edges};
use springrep::ctx;
use springrep::geom::{Cone, Cylinder, Surface};
use springrep::loft::{self, LoftOptions};
use springrep::math::{Frame, Transform, Vec2, Vec3};
use springrep::profile::{Profile, ProfileLoop};
use springrep::sweep::{self, Leg, Meet};
use springrep::topo::{Brep, CoedgeId, EdgeId, FaceId, FaceName, VertexId};
use springrep::{measure, primitive};

use super::{
    Place, Refusal, SAME, SHARP, chosen_faces, kernel, outward, refused, run, sketch, united,
    vector,
};

/// Directions that differ by less than this are the same, radians.
const SMOOTH: f64 = 1e-9;

/// A sketch whose frame starts at another point of its plane.
fn about(placed: &SketchProfile, origin: Vec3) -> SketchProfile {
    let mut moved = placed.clone();
    let off = origin - vector(placed.frame.origin);
    let [u, v] = [placed.frame.x, placed.frame.y].map(|axis| off.dot(vector(axis)));
    let new = vector(placed.frame.origin) + vector(placed.frame.x) * u + vector(placed.frame.y) * v;
    moved.frame.origin = new.to_array();
    let shift = |p: &mut [f64; 2]| *p = [p[0] - u, p[1] - v];
    let each = |l: &mut Loop| {
        for segment in &mut l.segments {
            match segment {
                Segment::Line { start, end } => {
                    shift(start);
                    shift(end);
                }
                Segment::Arc {
                    start, end, center, ..
                } => {
                    shift(start);
                    shift(end);
                    shift(center);
                }
                Segment::Circle { center, .. } => shift(center),
            }
        }
    };
    each(&mut moved.profile.outer);
    moved.profile.holes.iter_mut().for_each(each);
    moved
}

/// The path as springrep takes it: each leg from where the last one ended, heading along `z` at
/// first.
fn legs(path: &[PathSegment], z: Vec3) -> Result<Vec<Leg>, Refusal> {
    let mut heading = z;
    let mut legs = Vec::new();
    let corner = |heading: &mut Vec3, next: Vec3| {
        let angle = heading.angle(next);
        if angle > SMOOTH {
            let axis = heading.cross(next).unit_or_zero();
            *heading = Transform::rotation(Vec3::ZERO, axis, angle).vector(*heading);
            Some(Leg::Miter { angle, axis })
        } else {
            None
        }
    };
    let line = |segment: &PathSegment| match *segment {
        PathSegment::Line { start, end } => Some(vector(end) - vector(start)),
        PathSegment::Arc { .. } => None,
    };
    for (i, segment) in path.iter().enumerate() {
        match *segment {
            PathSegment::Line { start, end } => {
                let along = vector(end) - vector(start);
                if i > 0 && line(&path[i - 1]).is_some() {
                    legs.extend(corner(&mut heading, along));
                }
                legs.push(Leg::Line {
                    length: along.norm(),
                });
            }
            PathSegment::Arc {
                start,
                end,
                center,
                normal,
            } => {
                let [from, to] = [start, end].map(|p| vector(p) - vector(center));
                let about = vector(normal);
                let angle = about.dot(from.cross(to)).atan2(from.dot(to));
                let angle = angle.rem_euclid(TAU);
                // Springrep wants the axis square to the path as it has carried it so far.
                let axis = (about - heading * about.dot(heading)).unit_or_zero();
                heading = Transform::rotation(Vec3::ZERO, axis, angle).vector(heading);
                legs.push(Leg::Arc {
                    radius: from.norm(),
                    angle,
                    axis,
                });
            }
        }
    }
    let (Some(first), Some(last)) = (path.first(), path.last()) else {
        return Err(refused("sweep", "the path is empty"));
    };
    let (PathSegment::Line { start, .. } | PathSegment::Arc { start, .. }) = first;
    let (PathSegment::Line { end, .. } | PathSegment::Arc { end, .. }) = last;
    if vector(*start) == vector(*end)
        && let (Some(first), Some(_)) = (line(first), line(last))
    {
        legs.extend(corner(&mut heading, first));
    }
    Ok(legs)
}

/// The tool body of a sweep.
pub fn swept(
    profiles: &[SketchProfile],
    path: &[PathSegment],
    name: &str,
) -> Result<Brep, Refusal> {
    let Some(PathSegment::Line { start, .. } | PathSegment::Arc { start, .. }) = path.first()
    else {
        return Err(refused("sweep", "the path is empty"));
    };
    let sweeps = profiles.iter().enumerate().map(|(k, placed)| {
        let (profile, frame) = sketch(&about(placed, vector(*start)))?;
        let legs = legs(path, frame.z)?;
        sweep::along(&profile, &frame, &legs, &format!("{name}_{k}")).map_err(kernel("sweep"))
    });
    united(sweeps.collect::<Result<_, _>>()?)
}

/// The centre of what a loop encloses, as springrep reckons it.
fn centre(outline: &ProfileLoop) -> Vec2 {
    let points = outline.polygon();
    let (mut area, mut sum) = (0.0, Vec2::new(0.0, 0.0));
    for (i, &p) in points.iter().enumerate() {
        let q = points[(i + 1) % points.len()];
        let part = p.cross(q);
        area += part;
        sum = sum + (p + q) * part;
    }
    sum * (1.0 / (3.0 * area))
}

fn middle(section: &loft::Section, outline: usize) -> Vec3 {
    let c = centre(&section.profile.loops[outline]);
    section.frame.at(c.x, c.y)
}

/// Whether springrep matches the loops of two sections as the design does. It takes the holes that
/// are nearest to each other, and turns each loop to where its corners are nearest to those of the
/// one before, both seen from the middle of their section.
fn matches(a: &loft::Section, b: &loft::Section) -> bool {
    let count = a.profile.loops.len();
    let place = |s: &loft::Section, i| middle(s, i) - middle(s, 0);
    let own = (1..count).all(|i| {
        let from = place(a, i);
        let reach = from.dist(place(b, i));
        (1..count).all(|j| reach <= from.dist(place(b, j)))
    });
    own && (0..count).all(|i| {
        let corners = |s: &loft::Section| -> Vec<Vec3> {
            let centre = middle(s, i);
            let segments = s.profile.loops[i].segments.iter();
            let starts = segments.map(|segment| segment.segment.start());
            starts.map(|p| s.frame.at(p.x, p.y) - centre).collect()
        };
        let inside = |s: &loft::Section| -> Vec<Vec3> {
            let turned = corners(s).into_iter();
            turned.map(|p| s.frame.dir_to_local(p)).collect()
        };
        let far = |from: &[Vec3], to: &[Vec3], shift: usize| -> f64 {
            let pairs = (0..from.len()).map(|j| from[j].dist(to[(j + shift) % to.len()]));
            pairs.sum()
        };
        let (outside, inside) = ((corners(a), corners(b)), (inside(a), inside(b)));
        let own = far(&outside.0, &outside.1, 0);
        // Another start has to be clearly farther off, however the sections are seen.
        (1..outside.0.len()).all(|shift| {
            own + SAME < far(&outside.0, &outside.1, shift)
                && own + SAME < far(&inside.0, &inside.1, shift)
        })
    })
}

/// One loft of springrep, from section to section and on to a point.
fn lofted(sections: &[loft::Section], apex: Option<Vec3>, name: &str) -> Result<Brep, Refusal> {
    let one = |sections: &[loft::Section]| {
        let first = sections.iter().map(|s| {
            let start = s.profile.loops[0].segments.first();
            let start = start.map_or(Vec2::new(0.0, 0.0), |segment| segment.segment.start());
            s.frame.at(start.x, start.y)
        });
        let options = LoftOptions::default().connect(first.collect());
        loft::loft_with(sections, apex, true, &options, name).map_err(kernel("loft"))
    };
    let holes = sections[0].profile.loops.len() - 1;
    if holes == 0 {
        return one(sections);
    }
    if sections.windows(2).all(|pair| matches(&pair[0], &pair[1])) {
        return loft::loft(sections, true, name).map_err(kernel("loft"));
    }
    let only = |i: usize| -> Vec<loft::Section> {
        let section = |s: &loft::Section| {
            let loops = vec![s.profile.loops[i].clone()];
            loft::Section::new(Profile { loops }, s.frame)
        };
        sections.iter().map(section).collect()
    };
    let outside = one(&only(0))?;
    let holes: Vec<Brep> = (1..=holes)
        .map(|i| one(&only(i)))
        .collect::<Result<_, _>>()?;
    ctx::boolean::difference_all(&run(), &outside, &holes.iter().collect::<Vec<_>>())
        .map_err(kernel("boolean:tool"))
}

/// The tool body of a loft.
pub fn loft(sections: &[Section], name: &str) -> Result<Brep, Refusal> {
    let mut placed = Vec::new();
    let mut points = [None, None];
    for (i, section) in sections.iter().enumerate() {
        match section {
            Section::Placed(profile) => {
                let (profile, frame) = sketch(profile)?;
                placed.push(loft::Section::new(profile, frame));
            }
            Section::Point { point } if i == 0 => points[0] = Some(vector(*point)),
            Section::Point { point } if i + 1 == sections.len() => {
                points[1] = Some(vector(*point));
            }
            Section::Point { .. } => {
                return Err(refused("loft", "a point stands between two sections"));
            }
        }
    }
    let (Some(first), Some(last)) = (placed.first(), placed.last()) else {
        return Err(refused("loft", "there is no section with an outline"));
    };
    if placed
        .iter()
        .any(|s| s.profile.loops.len() != first.profile.loops.len())
    {
        return Err(refused("loft", "the sections have other numbers of holes"));
    }
    // Springrep looks along the line from the first section to the last. A section that looks the
    // other way counts as drawn from behind, so a loft that bends that far is made in parts.
    let [start, end] = points;
    let way = |from: Vec3, to: Vec3| (to - from).unit_or_zero();
    let from = start.filter(|_| end.is_none());
    let along = way(
        from.unwrap_or(middle(first, 0)),
        end.unwrap_or(middle(last, 0)),
    );
    let bends = placed.iter().any(|s| s.frame.z.dot(along) <= SAME);
    let mut parts = Vec::new();
    if let Some(point) = start {
        // Springrep's point comes after the sections.
        let mut back = Vec::new();
        if end.is_none() && !bends {
            back.extend(placed.iter().rev().cloned());
        } else {
            back.push(first.clone());
        }
        let whole = back.len() == placed.len();
        parts.push(lofted(&back, Some(point), name)?);
        if whole && end.is_none() {
            return united(parts);
        }
    }
    if bends && placed.len() > 1 {
        for pair in placed.windows(2) {
            parts.push(lofted(pair, None, name)?);
        }
        if end.is_some() {
            parts.push(lofted(std::slice::from_ref(last), end, name)?);
        }
    } else {
        parts.push(lofted(&placed, end, name)?);
    }
    united(parts)
}

/// An extrusion up to a face, which finds the face anew in every copy.
#[derive(Clone)]
pub struct UpTo {
    pub operation: Operation,
    /// The profiles, in frames that lie where the sweep starts.
    profiles: Rc<[(Profile, Frame)]>,
    face: FaceSelector,
    /// Where a copy goes, one place after the other.
    places: Vec<Place>,
    name: String,
}

impl UpTo {
    pub fn new(
        operation: Operation,
        profiles: &[SketchProfile],
        from: f64,
        face: FaceSelector,
        name: &str,
    ) -> Result<Self, Refusal> {
        let placed = profiles.iter().map(|placed| {
            let (profile, frame) = sketch(placed)?;
            Ok((profile, frame.translated(frame.z * from)))
        });
        // Both of them unite.
        let operation = match operation {
            Operation::New => Operation::Join,
            other => other,
        };
        Ok(Self {
            operation,
            profiles: placed.collect::<Result<_, _>>()?,
            face,
            places: Vec::new(),
            name: name.to_owned(),
        })
    }

    /// The point that names the face, when there is one.
    pub fn point(&self) -> Option<Vec3> {
        match self.face {
            FaceSelector::Through { point } => Some(vector(point)),
            FaceSelector::Extreme { .. } => None,
        }
    }

    pub fn placed(&self, place: &Place) -> Result<Self, Refusal> {
        let Some(point) = self.point() else {
            return Err(refused(
                "pattern",
                "only an extrusion that names its face with a point can be copied",
            ));
        };
        let mut copy = self.clone();
        copy.face = FaceSelector::Through {
            point: place.point(point).to_array(),
        };
        copy.places.push(place.clone());
        Ok(copy)
    }

    /// The tool body, up to a face of `body`. The body is as the selectors see it.
    pub fn tool(&self, body: &Brep) -> Result<Brep, Refusal> {
        let stage = "extrude_to_face";
        let chosen = chosen_faces(body, &[self.face])?;
        let [face] = Vec::from_iter(chosen)[..] else {
            return Err(refused("select", "the selector does not name one face"));
        };
        let world = |p: Vec3| self.places.iter().fold(p, |p, place| place.point(p));
        let mut sweeps = Vec::new();
        for (k, (profile, frame)) in self.profiles.iter().enumerate() {
            let starts: Vec<Vec3> = outline_points(profile, frame)
                .into_iter()
                .map(world)
                .collect();
            let way = world(frame.origin + frame.z) - world(frame.origin);
            let (mut target, meet) = ends_at(body, face, &starts, way.unit_or_zero())?;
            // Springrep makes the sweep where it was drawn, and then moves it to its place.
            for place in self.places.iter().rev() {
                target = place.inverse().body(&target)?;
            }
            let name = format!("{}_{k}", self.name);
            let sweep = sweep::extrude_to_next(profile, frame, false, &target, meet, &name);
            sweeps.push(sweep.map_err(kernel(stage))?);
        }
        let mut tool = united(sweeps)?;
        for place in &self.places {
            tool = place.body(&tool)?;
        }
        Ok(tool)
    }
}

/// Points all along the outline of a profile and of its holes.
fn outline_points(profile: &Profile, frame: &Frame) -> Vec<Vec3> {
    let loops = profile.loops.iter().flat_map(ProfileLoop::polygon);
    loops.map(|p| frame.at(p.x, p.y)).collect()
}

/// The whole surface of a face that has no end, as the lines of a sweep meet it.
enum Endless {
    Plane {
        origin: Vec3,
        normal: Vec3,
    },
    Cylinder(Cylinder),
    /// A half of a cone: its tip, the way that it opens, and half of its angle.
    Cone {
        tip: Vec3,
        axis: Vec3,
        half: f64,
    },
}

impl Endless {
    fn holds(&self, p: Vec3) -> bool {
        match self {
            Self::Plane { origin, normal } => (p - *origin).dot(*normal) > 0.0,
            Self::Cylinder(c) => {
                let off = p - c.frame.origin;
                off.cross(c.frame.z).norm() < c.radius
            }
            Self::Cone { tip, axis, half } => {
                let off = p - *tip;
                off.dot(*axis) > off.norm() * half.cos()
            }
        }
    }

    /// How far a line from `p` along `way` goes until it first meets the surface.
    fn first(&self, p: Vec3, way: Vec3) -> Option<f64> {
        // The surface is where a·t² + 2·b·t + c = 0.
        let (a, b, c) = match self {
            Self::Plane { origin, normal } => {
                let t = (*origin - p).dot(*normal) / way.dot(*normal);
                return (t.is_finite() && t > 0.0).then_some(t);
            }
            Self::Cylinder(c) => {
                let (off, along) = ((p - c.frame.origin).cross(c.frame.z), way.cross(c.frame.z));
                let inside = off.norm2() - c.radius * c.radius;
                (along.norm2(), off.dot(along), inside)
            }
            Self::Cone { tip, axis, half } => {
                let (off, cos2) = (p - *tip, half.cos().powi(2));
                let (h, k) = (off.dot(*axis), way.dot(*axis));
                (
                    k * k - cos2,
                    h * k - cos2 * off.dot(way),
                    h * h - cos2 * off.norm2(),
                )
            }
        };
        let root = (b * b - a * c).sqrt();
        // Neither of the two takes the difference of nearly equal numbers.
        let sum = -(b + root.copysign(b));
        let meets = [sum / a, c / sum].into_iter().filter(|&t| {
            t.is_finite()
                && t > 0.0
                && match self {
                    Self::Cone { tip, axis, .. } => (p + way * t - *tip).dot(*axis) > 0.0,
                    _ => true,
                }
        });
        meets.reduce(f64::min)
    }

    /// A solid that the surface bounds. It reaches beyond all the points.
    fn solid(&self, points: &[Vec3], way: Vec3) -> Result<Brep, springrep::Error> {
        let count = points.iter().fold(0.0, |n, _| n + 1.0);
        let middle = points.iter().fold(Vec3::ZERO, |sum, p| sum + *p) * (1.0 / count);
        let radius = points.iter().map(|p| p.dist(middle)).fold(0.0, f64::max);
        match self {
            Self::Plane { origin, normal } => {
                let beyond = *normal * way.dot(*normal).signum();
                let on = middle - beyond * (middle - *origin).dot(beyond);
                let half = 2.0 * radius;
                let frame = Frame::from_axis(on, beyond)?;
                let corner = frame.at(-half, -half);
                let size = Vec3::new(2.0 * half, 2.0 * half, radius);
                primitive::block(&Frame::new(corner, beyond, frame.x)?, size, "end")
            }
            Self::Cylinder(c) => {
                let up = (middle - c.frame.origin).dot(c.frame.z);
                let foot = c.frame.translated(c.frame.z * (up - 2.0 * radius));
                primitive::cylinder(&foot, c.radius, 4.0 * radius, "end")
            }
            Self::Cone { tip, axis, half } => {
                let far = points.iter().map(|p| (*p - *tip).dot(*axis));
                let height = far.fold(0.0, f64::max) + radius;
                let frame = Frame::from_axis(*tip, *axis)?;
                primitive::cone(&frame, 0.0, height * half.tan(), height, "end")
            }
        }
    }
}

/// The solid at which a sweep from `starts` along `way` ends, and from which side it comes.
fn ends_at(body: &Brep, face: FaceId, starts: &[Vec3], way: Vec3) -> Result<(Brep, Meet), Refusal> {
    let stage = "extrude_to_face";
    let side = |inside: &dyn Fn(Vec3) -> bool| match starts.iter().filter(|p| inside(**p)).count() {
        0 => Ok(Meet::Into),
        n if n == starts.len() => Ok(Meet::OutOf),
        _ => Err(refused(stage, "the profile lies on both sides of the face")),
    };
    let surface = match &body.face(face).surface {
        Surface::Plane(plane) => Endless::Plane {
            origin: plane.frame.origin,
            normal: plane.frame.z,
        },
        Surface::Cylinder(cylinder) => Endless::Cylinder(cylinder.clone()),
        Surface::Cone(cone) => half_cone(cone, measure::face_centroid(body, face)),
        Surface::Sphere(ball) => {
            let ball_side = side(&|p| p.dist(ball.frame.origin) < ball.radius)?;
            let solid = primitive::sphere(&ball.frame, ball.radius, "end");
            return Ok((solid.map_err(kernel(stage))?, ball_side));
        }
        Surface::Torus(ring) => {
            let (frame, major, minor) = (&ring.frame, ring.major, ring.minor);
            let ring_side = side(&|p| {
                let p = frame.to_local(p);
                (p.x.hypot(p.y) - major).hypot(p.z) < minor
            })?;
            let solid = if major > minor {
                primitive::torus(frame, major, minor, "end")
            } else if major < minor {
                primitive::spindle_torus(frame, major, minor, "end")
            } else {
                primitive::horn_torus(frame, major, "end")
            };
            return Ok((solid.map_err(kernel(stage))?, ring_side));
        }
        _ => return Err(refused(stage, "no whole surface is known for this face")),
    };
    let mut meet = side(&|p| surface.holds(p))?;
    if let Endless::Plane { .. } = surface {
        meet = Meet::Into;
    }
    let mut points = starts.to_vec();
    for &p in starts {
        let Some(far) = surface.first(p, way) else {
            return Err(refused(stage, "a line of the sweep does not meet the face"));
        };
        points.push(p + way * far);
    }
    // From inside, the lines in the middle of the profile may go farther than those at its rim.
    if meet == Meet::OutOf {
        let few = starts.iter().step_by(starts.len().div_ceil(64));
        for &p in few.clone() {
            points.extend(few.clone().filter_map(|&q| {
                let p = p.lerp(q, 0.5);
                Some(p + way * surface.first(p, way)?)
            }));
        }
    }
    let solid = surface.solid(&points, way).map_err(kernel(stage))?;
    Ok((solid, meet))
}

/// The half of a cone that a point is on.
fn half_cone(cone: &Cone, on: Vec3) -> Endless {
    let tip = cone.frame.origin - cone.frame.z * (cone.radius / cone.half_angle.tan());
    let up = (on - tip).dot(cone.frame.z);
    Endless::Cone {
        tip,
        axis: cone.frame.z * up.signum(),
        // Springrep may count the angle from the other end of its axis.
        half: cone.half_angle.tan().abs().atan(),
    }
}

/// The other size of an unequal chamfer.
#[derive(Clone, Copy, PartialEq)]
pub enum Other {
    Distance(f64),
    Angle(f64),
}

/// The direction of an edge as it leaves one of its ends.
fn leaving(body: &Brep, use_: CoedgeId, from: VertexId) -> Vec3 {
    let edge = body.edge(body.coedge(use_).edge);
    let Some(curve) = &edge.curve else {
        return Vec3::ZERO;
    };
    if edge.start == from {
        curve.d1(edge.range.0).1.unit_or_zero()
    } else {
        -curve.d1(edge.range.1).1.unit_or_zero()
    }
}

fn middle_of(body: &Brep, edge: EdgeId) -> Option<Vec3> {
    let edge = body.edge(edge);
    let curve = edge.curve.as_ref()?;
    Some(curve.eval(f64::midpoint(edge.range.0, edge.range.1)))
}

/// How far the faces beside an edge are from smooth, in the middle of the edge.
fn turn(body: &Brep, edge: EdgeId, sides: [FaceId; 2]) -> f64 {
    let Some(middle) = middle_of(body, edge) else {
        return 0.0;
    };
    let [a, b] = sides.map(|f| outward(body, f, middle));
    a.angle(b)
}

/// The edges that go on from one, with the faces on its two sides. The first of them stays on
/// the same side all along.
fn outline(body: &Brep, edge: EdgeId) -> BTreeMap<EdgeId, [FaceId; 2]> {
    let mut found = BTreeMap::new();
    let &[a, b] = body.edge_uses(edge) else {
        return found;
    };
    // The face of a coedge lies to the left of its way. So the first coedges of the outline
    // follow one another.
    found.insert(edge, [body.coedge_face(a), body.coedge_face(b)]);
    let mut next = vec![a];
    while let Some(one) = next.pop() {
        for ahead in [true, false] {
            let end = |c| {
                if ahead {
                    [body.coedge_end(c), body.coedge_start(c)]
                } else {
                    [body.coedge_start(c), body.coedge_end(c)]
                }
            };
            let [joint, _] = end(one);
            let back = -leaving(body, one, joint);
            for other in body.coedge_ids() {
                let edge = body.coedge(other).edge;
                if end(other)[1] != joint || found.contains_key(&edge) {
                    continue;
                }
                let &[a, b] = body.edge_uses(edge) else {
                    continue;
                };
                let across = if a == other { b } else { a };
                let sides = [other, across].map(|c| body.coedge_face(c));
                if back.angle(leaving(body, other, joint)) <= SHARP
                    && sides[0] != sides[1]
                    && turn(body, edge, sides) > SHARP
                {
                    found.insert(edge, sides);
                    next.push(other);
                }
            }
        }
    }
    found
}

/// The faces on which the distance of an unequal chamfer counts, one for each edge.
pub fn sides(
    body: &Brep,
    edges: &[EdgeId],
    faces: &[FaceSelector],
) -> Result<BTreeMap<EdgeId, FaceId>, Refusal> {
    let named = chosen_faces(body, faces)?;
    let mut found = BTreeMap::new();
    for &edge in edges {
        let outline = outline(body, edge);
        let names = |side: usize| outline.values().any(|sides| named.contains(&sides[side]));
        let side = match [names(0), names(1)] {
            [true, false] => 0,
            [false, true] => 1,
            [false, false] => return Err(refused("select", "an edge has no named face beside it")),
            [true, true] => {
                let reason = "an edge has a named face on both sides";
                return Err(refused("select", reason));
            }
        };
        found.insert(edge, outline[&edge][side]);
    }
    Ok(found)
}

fn called(face: FaceId) -> FaceName {
    FaceName::new("face", face.index().to_string())
}

/// Give every face a name of its own, which stays with it.
fn name_all(body: &mut Brep) {
    for face in body.face_ids().collect::<Vec<_>>() {
        body.set_face_names(face, BTreeSet::from([called(face)]));
    }
}

fn beside(body: &Brep, edge: EdgeId) -> BTreeSet<FaceId> {
    let uses = body.edge_uses(edge).iter();
    uses.map(|&c| body.coedge_face(c)).collect()
}

/// Blend the edges of one named face after those of another. The faces have names of their own.
fn one_face_at_a_time(
    body: &Brep,
    sides: &BTreeMap<EdgeId, FaceId>,
    cut: impl Fn(&Brep, Edges) -> Result<Brep, Refusal>,
) -> Result<Brep, Refusal> {
    let mut spots: BTreeMap<FaceId, Vec<Vec3>> = BTreeMap::new();
    for (&edge, &face) in sides {
        spots.entry(face).or_default().extend(middle_of(body, edge));
    }
    let mut part = body.clone();
    for (face, spots) in spots {
        let near = |edge: &EdgeId, spot: Vec3| {
            let edge = part.edge(*edge);
            edge.curve.as_ref().is_some_and(|curve| {
                let nearest = curve.project(spot, edge.range.0, edge.range.1);
                curve.eval(nearest).dist(spot) <= SAME
            })
        };
        let named = |f: &FaceId| part.face(*f).names.contains(&called(face));
        let find = |&spot: &Vec3| part.edge_ids().find(|edge| near(edge, spot));
        let edges: Option<Vec<EdgeId>> = spots.iter().map(find).collect();
        let (Some(edges), Some(face)) = (edges, part.face_ids().find(named)) else {
            let reason = "another chamfer has taken an edge or its face";
            return Err(refused("unequal_chamfer", reason));
        };
        part = cut(&part, Edges::OnFace(&edges, face))?;
    }
    Ok(part)
}

/// Cut or fill edges with a distance on the face that belongs to each, and another size.
pub fn unequal_chamfer(
    body: &Brep,
    sides: &BTreeMap<EdgeId, FaceId>,
    distance: f64,
    other: Other,
    name: &str,
) -> Result<Brep, Refusal> {
    let size = match other {
        Other::Distance(other) => ChamferSize::Two(distance, other),
        Other::Angle(angle) => ChamferSize::DistanceAngle { distance, angle },
    };
    let options = ChamferOptions::default().chain_angle(SHARP);
    let cut = |body: &Brep, edges: Edges, name: &str| {
        ctx::blend::chamfer_with(&run(), body, edges, size, &options, name)
            .map_err(kernel("unequal_chamfer"))
    };
    let faces: BTreeSet<FaceId> = sides.values().copied().collect();
    if let [face] = Vec::from_iter(faces)[..] {
        let edges: Vec<EdgeId> = sides.keys().copied().collect();
        return cut(body, Edges::OnFace(&edges, face), name);
    }
    // Springrep takes one face for all edges, or the names of the two faces beside each. Two
    // faces can share another edge that is not meant.
    let mut body = body.clone();
    name_all(&mut body);
    let mut pairs = BTreeSet::new();
    let mut meant: BTreeMap<EdgeId, FaceId> = BTreeMap::new();
    for (&edge, &face) in sides {
        let across = beside(&body, edge).into_iter().find(|&f| f != face);
        pairs.extend(across.map(|across| [face, across]));
        let outline = outline(&body, edge);
        let side = usize::from(outline[&edge][0] != face);
        meant.extend(outline.iter().map(|(&edge, sides)| (edge, sides[side])));
    }
    let shared = |edge: EdgeId| {
        let faces = Vec::from_iter(beside(&body, edge));
        let &[a, b] = &faces[..] else { return false };
        let as_named =
            |pair: [FaceId; 2]| pairs.contains(&pair) && meant.get(&edge) != Some(&pair[0]);
        as_named([a, b]) || as_named([b, a])
    };
    if body.edge_ids().any(shared) {
        return one_face_at_a_time(&body, sides, |body, edges| cut(body, edges, name));
    }
    let names: Vec<[String; 2]> = pairs
        .iter()
        .map(|pair| pair.map(|f| format!("face.{}", f.index())))
        .collect();
    let pairs: Vec<EdgeName> = names
        .iter()
        .map(|[a, b]| EdgeName { a, b, exact: true })
        .collect();
    cut(&body, Edges::Names(&pairs), name)
}

/// The part with some of its walls tilted. The body is as the selectors see it.
pub fn draft(
    mut body: Brep,
    faces: &[FaceSelector],
    plane: &Plane,
    angle: f64,
) -> Result<Brep, Refusal> {
    let mut walls = chosen_faces(&body, faces)?;
    if walls.is_empty() {
        return Err(refused("select", "no face is named"));
    }
    let smooth: Vec<[FaceId; 2]> = body
        .edge_ids()
        .filter_map(|edge| {
            let &[a, b] = &Vec::from_iter(beside(&body, edge))[..] else {
                return None;
            };
            (turn(&body, edge, [a, b]) <= SHARP).then_some([a, b])
        })
        .collect();
    let mut before = 0;
    while before < walls.len() {
        before = walls.len();
        for sides in &smooth {
            if sides.iter().any(|f| walls.contains(f)) {
                walls.extend(sides);
            }
        }
    }
    name_all(&mut body);
    let level = Frame::from_axis(vector(plane.origin), vector(plane.normal));
    let level = level.map_err(kernel("draft"))?;
    let walls: Vec<FaceId> = walls.into_iter().collect();
    let tilted = ctx::edit::draft(&run(), &body, &walls, &level, angle).map_err(kernel("draft"))?;
    let left: BTreeSet<&FaceName> = tilted
        .face_ids()
        .flat_map(|f| &tilted.face(f).names)
        .collect();
    if body.face_ids().any(|f| !left.contains(&called(f))) {
        return Err(refused("draft", "nothing is left of a face"));
    }
    Ok(tilted)
}
