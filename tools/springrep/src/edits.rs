//! Edits of a finished body by its faces (docs/protocol.md, "Edits").
//!
//! Springrep moves, offsets and deletes faces itself, and that is used wherever it means the same
//! as the protocol. The rest is put together from its other operations:
//!
//! - Springrep leaves the rounds beside a moved face where they are. So they are taken off
//!   before the edit and made again after it.
//! - Springrep moves a hole, a pocket or a boss only within the faces that it is in. One that
//!   leaves them is deleted, and the solid that it had enclosed is moved and cut out again.
//!
//! Which way is taken depends on the edit and on the faces around it, never on whether another
//! way was refused.

use std::collections::{BTreeMap, BTreeSet};
use std::f64::consts::{PI, TAU};

use lupabench::history::{FaceSelector, Operation};
use springrep::blend::{Edges, Fallback, FilletOptions, Radius};
use springrep::ctx;
use springrep::distance::{Nearest, Selection, closest};
use springrep::geom::{Curve, Surface};
use springrep::math::{Aabb, Frame, Transform, Vec2, Vec3};
use springrep::profile::{NamedSegment, Profile};
use springrep::sheet::{self, Corners};
use springrep::topo::{Brep, EdgeId, FaceId, FaceName, VertexId};
use springrep::{boolean, measure, pick, primitive, sweep};

use super::{
    ANGULAR, Refusal, SAME, SHARP, Sharp, chosen_faces, combine, kernel, outward, refused, run,
    sharp_edges, vector, whole,
};

/// What an edit does with the faces that it names.
#[derive(Clone, Copy)]
pub enum Edit {
    Move([f64; 3]),
    Delete,
    Hole(f64),
    Fillet(f64),
    Chamfer(f64),
}

impl Edit {
    fn stage(self) -> &'static str {
        match self {
            Self::Move(_) => "move_faces",
            Self::Delete => "delete_faces",
            Self::Hole(_) => "resize_hole",
            Self::Fillet(_) => "resize_fillet",
            Self::Chamfer(_) => "resize_chamfer",
        }
    }
}

/// The names of faces that lie on one surface, which stay with them through every operation.
type Names = BTreeSet<FaceName>;

/// The name of a face of the body before the edit.
fn called(face: FaceId) -> FaceName {
    FaceName::new("face", face.index().to_string())
}

/// The names that these faces have in this body.
fn names_of(body: &Brep, faces: &BTreeSet<FaceId>) -> Names {
    let own = faces.iter().flat_map(|&f| &body.face(f).names);
    own.cloned().collect()
}

fn find(body: &Brep, names: &Names) -> BTreeSet<FaceId> {
    let named = |f: &FaceId| !body.face(*f).names.is_disjoint(names);
    body.face_ids().filter(named).collect()
}

/// How two faces meet at an edge, seen from the material.
#[derive(Clone, Copy, PartialEq)]
enum Turn {
    Smooth,
    Convex,
    Concave,
}

/// A place where two faces meet.
struct Meeting {
    edge: EdgeId,
    faces: [FaceId; 2],
    turn: Turn,
    middle: Vec3,
}

impl Meeting {
    fn across(&self, face: FaceId) -> Option<FaceId> {
        match self.faces {
            [a, b] if a == face => Some(b),
            [a, b] if b == face => Some(a),
            _ => None,
        }
    }
}

fn meetings(body: &Brep) -> Result<Vec<Meeting>, Refusal> {
    let convex = pick::convex_edges(body).map_err(kernel("select"))?;
    let convex: BTreeSet<EdgeId> = convex.into_iter().collect();
    let mut found = Vec::new();
    for edge in body.edge_ids() {
        let [a, b] = body.edge_uses(edge) else {
            continue;
        };
        let faces = [body.coedge_face(*a), body.coedge_face(*b)];
        let (Some(curve), range) = (&body.edge(edge).curve, body.edge(edge).range) else {
            continue;
        };
        if faces[0] == faces[1] {
            continue;
        }
        let middle = curve.eval(f64::midpoint(range.0, range.1));
        let [n, m] = faces.map(|f| outward(body, f, middle));
        let turn = if n.angle(m) <= SHARP {
            Turn::Smooth
        } else if convex.contains(&edge) {
            Turn::Convex
        } else {
            Turn::Concave
        };
        found.push(Meeting {
            edge,
            faces,
            turn,
            middle,
        });
    }
    Ok(found)
}

/// Sets of faces that hang together over edges.
fn pieces(faces: &BTreeSet<FaceId>, meetings: &[Meeting]) -> Vec<BTreeSet<FaceId>> {
    let mut left = faces.clone();
    let mut found = Vec::new();
    while let Some(first) = left.pop_first() {
        let mut piece = BTreeSet::from([first]);
        let mut next = vec![first];
        while let Some(face) = next.pop() {
            for other in meetings.iter().filter_map(|m| m.across(face)) {
                if left.remove(&other) {
                    piece.insert(other);
                    next.push(other);
                }
            }
        }
        found.push(piece);
    }
    found
}

/// How a strip was made.
#[derive(Clone, Copy, PartialEq)]
enum Kind {
    /// By a rolling ball.
    Round,
    /// By a flat cut, or a cone around an axis.
    Bevel,
}

/// A strip that a fillet or a chamfer of `size` leaves between two faces.
struct Strip {
    size: f64,
    /// The faces that it runs into on either side, and a point of each contact.
    sides: [(BTreeSet<FaceId>, Vec3); 2],
}

/// All strips that carry on smoothly from one another.
struct Round {
    strips: BTreeSet<FaceId>,
    size: f64,
}

/// Every round of a body, or every chamfer.
struct Rounds {
    kind: Kind,
    strips: BTreeMap<FaceId, Strip>,
    /// The balls at the corners of rounds, or the flat triangles at those of chamfers.
    tips: BTreeSet<FaceId>,
    chains: Vec<Round>,
    /// Rounds that meet at a corner, which one step has to make together. Each has the tips
    /// between them.
    corners: Vec<(BTreeSet<usize>, BTreeSet<FaceId>)>,
}

/// The two contacts of a face that a rolling ball could have left.
fn strip(body: &Brep, face: FaceId, meetings: &[Meeting]) -> Option<Strip> {
    let (frame, radius) = match &body.face(face).surface {
        Surface::Cylinder(c) => (c.frame, c.radius),
        Surface::Torus(t) => (t.frame, t.minor),
        _ => return None,
    };
    let along = |m: &Meeting| match (&body.face(face).surface, &body.edge(m.edge).curve) {
        (Surface::Cylinder(_), Some(Curve::Line(line))) => {
            line.dir.cross(frame.z).norm() <= ANGULAR.sqrt()
        }
        (Surface::Torus(_), Some(Curve::Circle(circle))) => {
            let off = circle.frame.origin - frame.origin;
            circle.frame.z.cross(frame.z).norm() <= ANGULAR.sqrt()
                && off.cross(frame.z).norm() <= SAME
        }
        _ => false,
    };
    let mut sides: Vec<(BTreeSet<FaceId>, Vec3, Vec3)> = Vec::new();
    for m in meetings {
        let Some(other) = m
            .across(face)
            .filter(|_| m.turn == Turn::Smooth && along(m))
        else {
            continue;
        };
        // On a ring the contacts lie on circles, so only the place on the tube tells them apart.
        let uv = body.face(face).surface.project(m.middle);
        let place = match &body.face(face).surface {
            Surface::Torus(_) => Vec3::new(uv.y.cos(), uv.y.sin(), 0.0),
            _ => Vec3::new(uv.x.cos(), uv.x.sin(), 0.0),
        };
        match sides.iter_mut().find(|s| s.2.angle(place) <= SHARP) {
            Some((faces, ..)) => {
                faces.insert(other);
            }
            None => sides.push((BTreeSet::from([other]), m.middle, place)),
        }
    }
    let [(one, p, u), (two, q, v)] = <[_; 2]>::try_from(sides).ok()?;
    // Between parallel faces there is no edge to round.
    (u.angle(v) < PI - SHARP && one.is_disjoint(&two)).then_some(Strip {
        size: radius,
        sides: [(one, p), (two, q)],
    })
}

/// The two edges of a face that a chamfer could have left, equally far from the edge that it took.
fn bevel(body: &Brep, face: FaceId, meetings: &[Meeting]) -> Option<Strip> {
    let surface = &body.face(face).surface;
    // Seen across the edge, a flat face or a cone is a line between two others.
    let sides: Vec<(FaceId, &Meeting, Frame, f64)> = meetings
        .iter()
        .filter_map(|m| {
            let other = m.across(face).filter(|_| m.turn != Turn::Smooth)?;
            let beside = &body.face(other).surface;
            let length = measure::edge_length(body, m.edge);
            match (surface, body.edge(m.edge).curve.as_ref()?) {
                (Surface::Plane(_), Curve::Line(line)) => {
                    let flat = matches!(beside, Surface::Plane(_));
                    let frame = Frame::from_axis(m.middle, line.dir).ok()?;
                    flat.then_some((other, m, frame, length))
                }
                (Surface::Cone(cone), Curve::Circle(circle)) => {
                    let (axis, middle) = (cone.frame.z, m.middle);
                    let out = middle - circle.frame.origin;
                    let straight = matches!(
                        beside,
                        Surface::Plane(_) | Surface::Cylinder(_) | Surface::Cone(_)
                    );
                    let level = circle.frame.z.cross(axis).norm() <= ANGULAR.sqrt();
                    let frame = Frame::new(m.middle, axis.cross(out), out).ok()?;
                    (straight && level).then_some((other, m, frame, length))
                }
                _ => None,
            }
        })
        .collect();
    let mut best: Option<(f64, Strip)> = None;
    for (i, (one, m, frame, length)) in sides.iter().enumerate() {
        for (two, n, other, more) in &sides[..i] {
            if one == two || m.turn != n.turn {
                continue;
            }
            // The contact on the other side, in the plane across the first edge.
            let second = match surface {
                Surface::Cone(cone) => {
                    let local = cone.frame.to_local(n.middle);
                    let out = frame.x * local.x.hypot(local.y);
                    cone.frame.origin + out + cone.frame.z * local.z
                }
                _ if frame.z.cross(other.z).norm() > ANGULAR.sqrt() => continue,
                _ => n.middle - frame.z * (n.middle - m.middle).dot(frame.z),
            };
            let normal = |face: FaceId, at: Vec3| {
                let normal = frame.dir_to_local(outward(body, face, at));
                Vec2::new(normal.x, normal.y)
            };
            let there = frame.to_local(second);
            let there = Vec2::new(there.x, there.y);
            let (near, far) = (normal(*one, m.middle), normal(*two, second));
            let Some(corner) = crossing(Vec2::ZERO, near, there, far) else {
                continue;
            };
            let (size, far) = (corner.norm(), corner.dist(there));
            let over = corner.dot(normal(face, m.middle)) > 0.0;
            if (size - far).abs() > SAME || over != (m.turn == Turn::Convex) {
                continue;
            }
            let found = Strip {
                size,
                sides: [
                    (BTreeSet::from([*one]), m.middle),
                    (BTreeSet::from([*two]), second),
                ],
            };
            if best.as_ref().is_none_or(|(most, _)| length + more > *most) {
                best = Some((length + more, found));
            }
        }
    }
    best.map(|(_, strip)| strip)
}

type Strips = BTreeMap<FaceId, Strip>;

/// Whether a strip runs into another face sideways, and not at one of its ends.
fn sideways(strips: &Strips, of: FaceId, other: FaceId) -> bool {
    let strip = strips.get(&of);
    strip.is_some_and(|s| s.sides.iter().any(|(faces, _)| faces.contains(&other)))
}

/// Every face that a fillet or a chamfer could have left.
fn strips(body: &Brep, meetings: &[Meeting], kind: Kind, named: &BTreeSet<FaceId>) -> Strips {
    let made = |f| match kind {
        Kind::Round => strip(body, f, meetings),
        Kind::Bevel => bevel(body, f, meetings),
    };
    let mut strips: Strips = body
        .face_ids()
        .filter_map(|f| Some((f, made(f)?)))
        .collect();
    // Two round faces that run into each other sideways are an outline and no rounds. Of two such
    // bevels the named one is the chamfer, or else the smaller one.
    let rank = |f: &FaceId| (u8::from(!named.contains(f)), strips[f].size);
    let outline = |f: &FaceId| {
        let mut beside = strips[f].sides.iter().flat_map(|(faces, _)| faces);
        beside.any(|g| sideways(&strips, *g, *f) && (kind == Kind::Round || rank(f) >= rank(g)))
    };
    let outline: Vec<FaceId> = strips.keys().copied().filter(outline).collect();
    for face in outline {
        strips.remove(&face);
    }
    strips
}

fn tips(body: &Brep, meetings: &[Meeting], kind: Kind, strips: &Strips) -> BTreeSet<FaceId> {
    let tip = |f: &FaceId| {
        let around = || {
            let around = meetings.iter().filter(|m| m.across(*f).is_some());
            around.map(|m| (m.turn, m.across(*f).and_then(|g| strips.get(&g))))
        };
        match &body.face(*f).surface {
            Surface::Sphere(ball) if kind == Kind::Round => {
                let fits = |s: &Strip| (s.size - ball.radius).abs() <= SAME;
                around().count() > 1
                    && around().all(|(turn, s)| turn == Turn::Smooth && s.is_some_and(fits))
            }
            Surface::Plane(_) if kind == Kind::Bevel => {
                !strips.contains_key(f)
                    && around().count() == 3
                    && around().all(|(_, s)| s.is_some())
            }
            _ => false,
        }
    };
    body.face_ids().filter(tip).collect()
}

impl Rounds {
    fn of(body: &Brep, meetings: &[Meeting], kind: Kind, named: &BTreeSet<FaceId>) -> Self {
        let strips = strips(body, meetings, kind, named);
        let tips = tips(body, meetings, kind, &strips);
        // Where one strip ends at another or at a tip.
        let ends = |m: &&Meeting| {
            let [a, b] = m.faces;
            let known = |f: FaceId| strips.contains_key(&f) || tips.contains(&f);
            known(a) && known(b) && !sideways(&strips, a, b) && !sideways(&strips, b, a)
        };
        let ends: Vec<&Meeting> = meetings.iter().filter(ends).collect();
        let mut chain: BTreeMap<FaceId, usize> = BTreeMap::new();
        let mut chains: Vec<Round> = Vec::new();
        for (&first, strip) in &strips {
            if chain.contains_key(&first) {
                continue;
            }
            let mut whole = BTreeSet::from([first]);
            let mut next = vec![first];
            while let Some(face) = next.pop() {
                chain.insert(face, chains.len());
                for m in ends.iter().filter(|m| m.turn == Turn::Smooth) {
                    let other = m.across(face).filter(|f| strips.contains_key(f));
                    next.extend(other.filter(|&f| whole.insert(f)));
                }
            }
            chains.push(Round {
                size: strip.size,
                strips: whole,
            });
        }
        let mut corners: Vec<(BTreeSet<usize>, BTreeSet<FaceId>)> = (0..chains.len())
            .map(|i| (BTreeSet::from([i]), BTreeSet::new()))
            .collect();
        for m in ends {
            let rounds = m.faces.map(|f| chain.get(&f));
            let own = m.faces.into_iter().filter(|f| tips.contains(f)).collect();
            let met = (rounds.into_iter().flatten().copied().collect(), own);
            let (near, far): (Vec<_>, Vec<_>) = corners
                .into_iter()
                .partition(|c| !c.0.is_disjoint(&met.0) || !c.1.is_disjoint(&met.1));
            let whole = near.into_iter().fold(met, |mut whole, (rounds, tips)| {
                whole.0.extend(rounds);
                whole.1.extend(tips);
                whole
            });
            corners = far;
            corners.push(whole);
        }
        Self {
            kind,
            strips,
            tips,
            chains,
            corners,
        }
    }

    /// The faces of the rounds that meet at one corner.
    fn faces(&self, corner: usize) -> BTreeSet<FaceId> {
        let (rounds, tips) = &self.corners[corner];
        let strips = rounds.iter().flat_map(|&r| &self.chains[r].strips);
        strips.chain(tips).copied().collect()
    }

    /// The faces between which the rounds of a corner run.
    fn beside(&self, corner: usize) -> BTreeSet<FaceId> {
        let strips = self.faces(corner);
        let strips = strips.iter().filter_map(|f| self.strips.get(f));
        strips
            .flat_map(|s| s.sides.iter().flat_map(|(faces, _)| faces))
            .copied()
            .collect()
    }

    /// The corners that some of these faces belong to.
    fn at(&self, faces: &BTreeSet<FaceId>) -> BTreeSet<usize> {
        let of = |c: &usize| !self.faces(*c).is_disjoint(faces);
        (0..self.corners.len()).filter(of).collect()
    }

    /// The rounds that some of these faces belong to. A tip belongs to all that meet there.
    fn named(&self, faces: &BTreeSet<FaceId>, meetings: &[Meeting]) -> BTreeSet<usize> {
        let mut strips = faces.clone();
        for tip in faces.intersection(&self.tips) {
            strips.extend(meetings.iter().filter_map(|m| m.across(*tip)));
        }
        let of = |r: &usize| !self.chains[*r].strips.is_disjoint(&strips);
        (0..self.chains.len()).filter(of).collect()
    }

    /// These corners in an order in which none comes before one that it runs along.
    fn upwards(&self, corners: &BTreeSet<usize>) -> Vec<usize> {
        let mut left = corners.clone();
        let mut order = Vec::new();
        while !left.is_empty() {
            let free = left.iter().copied().find(|&c| {
                let beside = self.beside(c);
                left.iter()
                    .all(|&other| other == c || self.faces(other).is_disjoint(&beside))
            });
            // Rounds that run along each other in a circle have no order.
            let Some(next) = free.or_else(|| left.first().copied()) else {
                break;
            };
            left.remove(&next);
            order.push(next);
        }
        order
    }

    /// These corners and all that run along one of them.
    fn with_dependents(&self, mut corners: BTreeSet<usize>) -> BTreeSet<usize> {
        loop {
            let faces: BTreeSet<FaceId> = corners.iter().flat_map(|&c| self.faces(c)).collect();
            let more = (0..self.corners.len()).filter(|&c| !self.beside(c).is_disjoint(&faces));
            let before = corners.len();
            corners.extend(more.collect::<Vec<_>>());
            if corners.len() == before {
                return corners;
            }
        }
    }
}

/// The body before the edit, each face with a name of its own.
struct Before {
    body: Brep,
    meetings: Vec<Meeting>,
    rounds: Rounds,
}

/// The place where two lines meet that are square to the normals `n` and `m`.
fn crossing(p: Vec2, n: Vec2, q: Vec2, m: Vec2) -> Option<Vec2> {
    let det = n.cross(m);
    let (a, b) = (p.dot(n), q.dot(m));
    (det.abs() > ANGULAR).then(|| Vec2::new((a * m.y - b * n.y) / det, (b * n.x - a * m.x) / det))
}

/// How the region between a strip and the edge that it replaced ends at the strip.
#[derive(Clone, Copy)]
enum Back {
    /// Along the ball with this middle and radius.
    Ball(Vec2, f64),
    /// Straight from one contact to the other.
    Straight,
}

/// The region between a strip and the edge that it replaced, seen across the edge: from one contact
/// to the corner, to the other contact, and back.
fn section(back: Back, p: Vec2, q: Vec2, corner: Vec2) -> Option<Profile> {
    let back = match back {
        Back::Ball(centre, radius) => {
            let angle = |at: Vec2| (at.y - centre.y).atan2(at.x - centre.x);
            let turn = (angle(p) - angle(q) + PI).rem_euclid(TAU) - PI;
            NamedSegment::arc(centre, radius, angle(q), turn, "ball")
        }
        Back::Straight => NamedSegment::line(q, p, "cut"),
    };
    let sides = vec![
        NamedSegment::line(p, corner, "one"),
        NamedSegment::line(corner, q, "two"),
        back,
    ];
    Profile::outline(sides).normalized().ok()
}

impl Before {
    /// The faces keep their names if they have them already.
    fn new(body: Brep, kind: Kind, named: &BTreeSet<FaceId>) -> Result<Self, Refusal> {
        let meetings = meetings(&body)?;
        let rounds = Rounds::of(&body, &meetings, kind, named);
        Ok(Self {
            body,
            meetings,
            rounds,
        })
    }

    /// Whether everything beside these rounds holds all of them on one side. Springrep closes a gap
    /// with all the faces around it at once, so only then can it close this one.
    fn closes_at_once(&self, faces: &BTreeSet<FaceId>) -> bool {
        let reach = 1e-7 * measure::bbox(&self.body).diagonal().max(1.0);
        let around = self
            .meetings
            .iter()
            .flat_map(|m| faces.iter().filter_map(|&f| m.across(f)));
        let around: BTreeSet<FaceId> = around.filter(|f| !faces.contains(f)).collect();
        let points: Vec<Vec3> = faces
            .iter()
            .flat_map(|&f| measure::face_samples(&self.body, f, 5))
            .map(|(p, _)| p)
            .collect();
        // A round corner of the part is carried on only as far around as it goes.
        let corner = |f: &FaceId| {
            let round = matches!(self.body.face(*f).surface, Surface::Cylinder(_));
            round && self.rounds.strips.contains_key(f) && self.took(*f)
        };
        around.into_iter().filter(|f| !corner(f)).all(|f| {
            let surface = &self.body.face(f).surface;
            let (mut under, mut over) = (false, false);
            for &p in &points {
                let uv = surface.project(p);
                let height = (p - surface.eval(uv.x, uv.y)).dot(outward(&self.body, f, p));
                under |= height < -reach;
                over |= height > reach;
            }
            !(under && over)
        })
    }

    /// Whether a flat face cuts a strip off square.
    fn square_end(&self, strip: FaceId, end: FaceId) -> bool {
        let Some(n) = normal(&self.body, end) else {
            return false;
        };
        match &self.body.face(strip).surface {
            Surface::Cylinder(c) => c.frame.z.cross(n).norm() <= ANGULAR,
            Surface::Torus(t) => t.frame.z.dot(n).abs() <= ANGULAR,
            _ => false,
        }
    }

    /// The holes and bosses that cut into one of these strips from the side, with their walls carried
    /// on.
    fn cutting(&self, strips: &BTreeSet<FaceId>, stage: &str) -> Result<Vec<Brep>, Refusal> {
        let mut found: Vec<BTreeSet<FaceId>> = Vec::new();
        let mut tools = Vec::new();
        for m in self.meetings.iter().filter(|m| m.turn != Turn::Smooth) {
            for &strip in strips {
                let Some(other) = m.across(strip) else {
                    continue;
                };
                let sides = self.rounds.strips.get(&strip).map(|s| &s.sides);
                let side = sides.is_none_or(|s| s.iter().any(|(f, _)| f.contains(&other)));
                if side || strips.contains(&other) || self.square_end(strip, other) {
                    continue;
                }
                let turn = if m.turn == Turn::Convex {
                    Turn::Concave
                } else {
                    Turn::Convex
                };
                let set = grown(&self.meetings, other, turn);
                if !set.is_disjoint(strips) || found.contains(&set) {
                    continue;
                }
                if let Some(feature) = feature(&self.body, &self.meetings, &set) {
                    let reach = reach(&self.body, Vec3::ZERO);
                    tools.push(match rod(&self.body, &feature, None, reach, stage)? {
                        Some(rod) => rod,
                        None => taken(&self.body, &feature, None, reach, stage)?.1.tool,
                    });
                }
                found.push(set);
            }
        }
        Ok(tools)
    }

    /// Whether nothing else comes as near to a strip as this, but for what it runs into smoothly and
    /// what cuts it off square at its ends.
    fn clear_behind(&self, face: FaceId, depth: f64) -> bool {
        let beside = self.meetings.iter().filter_map(|m| {
            let other = m.across(face)?;
            (m.turn == Turn::Smooth || self.square_end(face, other)).then_some(other)
        });
        let mut beside: BTreeSet<FaceId> = beside.collect();
        // The next faces after those come to the ends of the strip in one point.
        let ends = |f: FaceId| -> BTreeSet<VertexId> {
            let around = self.meetings.iter().filter(|m| m.across(f).is_some());
            let edges = around.map(|m| self.body.edge(m.edge));
            edges.flat_map(|e| [e.start, e.end]).collect()
        };
        let own = ends(face);
        let smooth = self.meetings.iter().filter(|m| m.turn == Turn::Smooth);
        let next = smooth.flat_map(|m| beside.iter().filter_map(|&f| m.across(f)));
        let next: BTreeSet<FaceId> = next.filter(|&f| !ends(f).is_disjoint(&own)).collect();
        beside.extend(next);
        let others = self.body.face_ids();
        let others: Vec<FaceId> = others
            .filter(|f| *f != face && !beside.contains(f))
            .collect();
        if others.is_empty() {
            return true;
        }
        let (own, others) = (Selection::face(face), Selection::faces(others));
        closest(&self.body, &own, &self.body, &others).is_ok_and(|gap| gap.distance > depth + SAME)
    }

    /// The region between a strip or a ball and the edge or corner that it replaced. There is none
    /// where a face beside it is curved across the edge.
    fn wedge(&self, face: FaceId) -> Option<Result<Brep, springrep::Error>> {
        let surface = &self.body.face(face).surface;
        if let Surface::Sphere(ball) = surface {
            let around = self.meetings.iter().filter(|m| m.across(face).is_some());
            let ends = around.flat_map(|m| {
                let edge = self.body.edge(m.edge);
                [edge.start, edge.end].map(|v| self.body.vertex(v).point)
            });
            let ends: Vec<Vec3> = ends.collect();
            return Some(cell(&ends, ball.frame.origin, ball.radius));
        }
        let sides = &self.rounds.strips.get(&face)?.sides;
        let beside = || sides.iter().flat_map(|(faces, _)| faces);
        let is = |test: fn(&Surface) -> bool| beside().all(|&f| test(&self.body.face(f).surface));
        let flat = is(|s| matches!(s, Surface::Plane(_)));
        let straight = is(|s| {
            matches!(
                s,
                Surface::Plane(_) | Surface::Cylinder(_) | Surface::Cone(_)
            )
        });
        let normals = sides.each_ref().map(|(faces, at)| {
            let beside = faces.first().copied();
            beside.map_or(Vec3::ZERO, |f| outward(&self.body, f, *at))
        });
        let section = |back: Back, across: &dyn Fn(Vec3) -> Vec2, turned: bool| {
            let [p, q] = sides.each_ref().map(|(_, at)| across(*at));
            let [n, m] = if turned {
                [0, 1].map(|i| across(sides[i].1 + normals[i]) - [p, q][i])
            } else {
                normals.map(|n| across(n) - across(Vec3::ZERO))
            };
            section(back, p, q, crossing(p, n, q, m)?)
        };
        // Straight on where there is room for it, so that the region meets the walls beside it at an
        // angle.
        let back = |centre: Vec2, radius: f64| {
            let half = normals[0].angle(normals[1]) / 2.0;
            if self.clear_behind(face, radius * (1.0 - half.cos())) {
                Back::Straight
            } else {
                Back::Ball(centre, radius)
            }
        };
        match surface {
            Surface::Cylinder(_) | Surface::Plane(_) if flat => {
                let (frame, back) = if let Surface::Cylinder(c) = surface {
                    (c.frame, back(Vec2::ZERO, c.radius))
                } else {
                    let along = normals[0].cross(normals[1]);
                    (Frame::from_axis(sides[0].1, along).ok()?, Back::Straight)
                };
                let (from, to) = measure::face_extent(&self.body, face, frame.z);
                let across = |p: Vec3| {
                    let p = frame.to_local(p);
                    Vec2::new(p.x, p.y)
                };
                let profile = section(back, &across, false)?;
                let start = frame.translated(frame.z * (from - frame.origin.dot(frame.z)));
                Some(sweep::extrude(&profile, &start, to - from, "wedge"))
            }
            Surface::Torus(_) | Surface::Cone(_) if straight => {
                let (frame, back) = match surface {
                    Surface::Torus(t) => (t.frame, back(Vec2::new(t.major, 0.0), t.minor)),
                    Surface::Cone(c) => (c.frame, Back::Straight),
                    _ => return None,
                };
                let (low, high) = measure::face_uv_bounds(&self.body, face);
                let radial = frame.radial(low.x);
                let start = Frame::new(frame.origin, radial.cross(frame.z), radial).ok()?;
                let across = |p: Vec3| {
                    let p = frame.to_local(p);
                    Vec2::new(p.x.hypot(p.y), p.z)
                };
                let profile = section(back, &across, true)?;
                let turn = (high.x - low.x).min(TAU);
                let (origin, axis) = (frame.origin, frame.z);
                Some(sweep::revolve(
                    &profile, &start, origin, axis, turn, "wedge",
                ))
            }
            _ => None,
        }
    }

    /// The body with these rounds taken off, as if their edges had never been rounded.
    fn without(&self, corners: &BTreeSet<usize>, stage: &str) -> Result<Brep, Refusal> {
        let mut body = self.body.clone();
        // A round along another one has to go first.
        for corner in self.rounds.upwards(corners).into_iter().rev() {
            let faces = self.rounds.faces(corner);
            body = if self.closes_at_once(&faces) {
                delete(&body, &names_of(&self.body, &faces), stage)?
            } else {
                self.squared(body, &faces, stage)?
            };
        }
        whole(Some(body))
    }

    /// The body with sharp edges in place of these rounds. The gap of each of them is filled, or cut
    /// out, by itself.
    fn squared(&self, body: Brep, faces: &BTreeSet<FaceId>, stage: &str) -> Result<Brep, Refusal> {
        let mut wedges: [Vec<Brep>; 2] = [Vec::new(), Vec::new()];
        // A hole that ends in a round goes on through what fills the gap.
        let through = self.cutting(faces, stage)?;
        for &face in faces {
            let Some(wedge) = self.wedge(face) else {
                // Springrep has its own answer to what cannot be drawn here.
                return delete(&body, &names_of(&self.body, faces), stage);
            };
            let mut wedge = wedge.map_err(kernel(stage))?;
            wedge.rename_faces(|_| None);
            if !through.is_empty() {
                let through: Vec<&Brep> = through.iter().collect();
                wedge = ctx::boolean::difference_all(&run(), &wedge, &through)
                    .map_err(kernel(stage))?;
            }
            wedges[usize::from(self.took(face))].push(wedge);
        }
        let [hollows, corners] = wedges;
        let mut body = body;
        if !corners.is_empty() {
            let all: Vec<&Brep> = std::iter::once(&body).chain(&corners).collect();
            body = ctx::boolean::union_all(&run(), &all).map_err(kernel(stage))?;
        }
        if !hollows.is_empty() {
            let all: Vec<&Brep> = hollows.iter().collect();
            body = ctx::boolean::difference_all(&run(), &body, &all).map_err(kernel(stage))?;
        }
        whole(Some(body))
    }

    /// Whether a strip or a tip took away a sharp edge or corner, and did not fill one.
    fn took(&self, face: FaceId) -> bool {
        if self.rounds.kind == Kind::Round {
            return bulges(&self.body, face);
        }
        let mut around = self.meetings.iter().filter(|m| m.across(face).is_some());
        around.any(|m| {
            let strip = self.rounds.strips.get(&face);
            let along = |s: &Strip| {
                let mut sides = s.sides.iter();
                sides.any(|(faces, _)| m.across(face).is_some_and(|f| faces.contains(&f)))
            };
            m.turn == Turn::Convex && strip.is_none_or(along)
        })
    }
}

/// Whether the material lies on the inside of a round face.
fn bulges(body: &Brep, face: FaceId) -> bool {
    let samples = measure::face_samples(body, face, 3);
    let Some(&(p, out)) = samples.first() else {
        return false;
    };
    let away = match &body.face(face).surface {
        Surface::Cylinder(c) => p - c.frame.origin - c.frame.z * c.frame.to_local(p).z,
        Surface::Cone(c) => p - c.frame.origin - c.frame.z * c.frame.to_local(p).z,
        Surface::Sphere(s) => p - s.frame.origin,
        Surface::Torus(t) => {
            let flat = t.frame.to_local(p);
            let ring = Vec3::new(flat.x, flat.y, 0.0).unit_or_zero() * t.major;
            p - t.frame.to_world(ring)
        }
        _ => return false,
    };
    away.dot(out) > 0.0
}

/// The region between a ball that rests against three faces and the corner where they would meet.
fn cell(contacts: &[Vec3], centre: Vec3, radius: f64) -> Result<Brep, springrep::Error> {
    let mut towards: Vec<Vec3> = Vec::new();
    for &p in contacts {
        let to = (p - centre).unit_or_zero();
        if towards.iter().all(|other| other.angle(to) > ANGULAR.sqrt()) {
            towards.push(to);
        }
    }
    let [a, b, c] = towards[..] else {
        let why = "the faces around a ball are not three".to_owned();
        return Err(springrep::Error::Unsupported(why));
    };
    // Nothing inside the three walls is further away than their corner.
    let det = a.dot(b.cross(c));
    let corner = (b.cross(c) + c.cross(a) + a.cross(b)) * (radius / det);
    let size = 4.0 * (corner.norm() + radius);
    let half = Vec3::new(size, size, size) * 0.5;
    let frame = Frame::new(centre - half, Vec3::Z, Vec3::X)?;
    let mut cell = primitive::block(&frame, half * 2.0, "wedge")?;
    for wall in [a, b, c] {
        cell = ctx::boolean::split(&run(), &cell, centre + wall * radius, -wall)?.0;
    }
    for (u, v, w) in [(a, b, c), (b, c, a), (c, a, b)] {
        let mut side = u.cross(v);
        if side.dot(w) < 0.0 {
            side = -side;
        }
        cell = ctx::boolean::split(&run(), &cell, centre, side)?.0;
    }
    let ball = primitive::sphere(&Frame::from_axis(centre, a)?, radius, "wedge")?;
    ctx::boolean::difference(&run(), &cell, &ball)
}

/// Delete the faces with these names, one set after another that hang together.
fn delete(body: &Brep, names: &Names, stage: &str) -> Result<Brep, Refusal> {
    let mut body = body.clone();
    let faces = find(&body, names);
    let sets: Vec<Names> = pieces(&faces, &meetings(&body)?)
        .into_iter()
        .map(|set| {
            let own = set.iter().flat_map(|&f| &body.face(f).names);
            own.filter(|n| names.contains(n)).cloned().collect()
        })
        .collect();
    for set in sets {
        let faces: Vec<FaceId> = find(&body, &set).into_iter().collect();
        body = ctx::edit::delete_faces(&run(), &body, &faces).map_err(kernel(stage))?;
        if body.face_count() == 0 {
            return Err(kernel(stage)("nothing is left"));
        }
    }
    Ok(body)
}

/// Move faces along their own normals.
fn offset(
    body: &Brep,
    by: impl IntoIterator<Item = (FaceId, f64)>,
    stage: &str,
) -> Result<Brep, Refusal> {
    ctx::edit::offset_faces(&run(), body, &by.into_iter().collect()).map_err(kernel(stage))
}

/// The name of the rounds that are made again at a corner.
fn again(corner: usize) -> String {
    format!("again{corner}")
}

impl Before {
    /// What a face beside a round is called after the edit. One that is a round itself has the
    /// name of the fillet that made it again, when that has happened.
    fn side(&self, faces: &BTreeSet<FaceId>, taken: &BTreeSet<usize>, body: &Brep) -> Names {
        let mut found = names_of(&self.body, faces);
        for &corner in taken {
            if !self.rounds.faces(corner).is_disjoint(faces) {
                let made = body.face_ids().flat_map(|f| &body.face(f).names);
                let made = made.filter(|n| n.feature == again(corner));
                found.extend(made.cloned());
            }
        }
        found
    }

    /// The edges of the changed body that a strip stood on.
    fn edges(
        &self,
        body: &Brep,
        sharp: &[Sharp],
        face: FaceId,
        around: &Around,
    ) -> Result<BTreeSet<usize>, Refusal> {
        let strip = &self.rounds.strips[&face];
        let sides = [0, 1].map(|i| self.side(&strip.sides[i].0, around.taken, body));
        let has = |face: FaceId, names: &Names| !body.face(face).names.is_disjoint(names);
        let between = |body: &Brep, faces: &[FaceId]| {
            let has = |face: FaceId, names: &Names| !body.face(face).names.is_disjoint(names);
            let [a, b] = *faces else { return false };
            has(a, &sides[0]) && has(b, &sides[1]) || has(a, &sides[1]) && has(b, &sides[0])
        };
        let ends = |edge: &Sharp| edge.faces.iter().copied().collect::<Vec<_>>();
        let mut found: BTreeSet<usize> = (0..sharp.len())
            .filter(|&i| between(body, &ends(&sharp[i])))
            .collect();
        // How far an edge lies from where this strip was, before or after the move.
        let far = |i: usize, to: &Nearest| -> Result<f64, Refusal> {
            let at = |p: Vec3| to.to(p).map(|c| c.distance).map_err(kernel("select"));
            let middle = middle(body, sharp[i].pieces[0]);
            let mut ways = around.ways.iter().map(|way| at(middle - *way));
            ways.try_fold(f64::INFINITY, |least, off| Ok(least.min(off?)))
        };
        let near =
            |selection: &Selection| Nearest::of(&self.body, selection).map_err(kernel("select"));
        // The same two faces can meet elsewhere too, at an edge that was sharp all along.
        let old: Vec<EdgeId> = self
            .meetings
            .iter()
            .filter(|m| m.turn != Turn::Smooth && between(&self.body, &m.faces))
            .map(|m| m.edge)
            .collect();
        if !old.is_empty() && !found.is_empty() {
            let (strip, old) = (near(&Selection::face(face))?, near(&Selection::edges(old))?);
            for i in found.clone() {
                if far(i, &old)? < far(i, &strip)? {
                    found.remove(&i);
                }
            }
        }
        // A hole or a boss can stand in another face than before.
        let own = sides.iter().find(|side| !side.is_disjoint(around.feature));
        if let Some(own) = own.filter(|_| found.is_empty() && around.leaves) {
            let strip = near(&Selection::face(face))?;
            let mut best: Option<(f64, usize)> = None;
            for (i, edge) in sharp.iter().enumerate() {
                let rim = edge.faces.iter().any(|&f| has(f, own))
                    && edge.faces.iter().any(|&f| !has(f, around.feature));
                if rim {
                    let far = far(i, &strip)?;
                    if best.is_none_or(|(least, _)| far < least) {
                        best = Some((far, i));
                    }
                }
            }
            found.extend(best.map(|(_, i)| i));
        }
        Ok(found)
    }

    /// Make rounds or chamfers again, those of a corner together, with the size that `size` gives
    /// them.
    fn again(
        &self,
        mut body: Brep,
        size: &dyn Fn(usize) -> Option<f64>,
        around: &Around,
    ) -> Result<Brep, Refusal> {
        for corner in self.rounds.upwards(around.taken) {
            let rounds = &self.rounds.corners[corner].0;
            let mut wanted: Vec<(f64, BTreeSet<usize>)> = Vec::new();
            for &round in rounds {
                let Some(size) = size(round) else { continue };
                // One fillet can have several radii, and one chamfer has one distance.
                let fits =
                    |other: &f64| self.rounds.kind == Kind::Round || (other - size).abs() <= SAME;
                if let Some((_, rounds)) = wanted.iter_mut().find(|(other, _)| fits(other)) {
                    rounds.insert(round);
                } else {
                    wanted.push((size, BTreeSet::from([round])));
                }
            }
            for (distance, rounds) in wanted {
                let sharp = sharp_edges(&body);
                let mut sizes: BTreeMap<EdgeId, f64> = BTreeMap::new();
                for round in rounds {
                    let Some(size) = size(round) else { continue };
                    for face in &self.rounds.chains[round].strips {
                        for i in self.edges(&body, &sharp, *face, around)? {
                            sizes.extend(sharp[i].pieces.iter().map(|&edge| (edge, size)));
                        }
                    }
                }
                if sizes.is_empty() {
                    continue;
                }
                let edges: Vec<EdgeId> = sizes.keys().copied().collect();
                let radii: Vec<f64> = sizes.values().copied().collect();
                let name = again(corner);
                body = if self.rounds.kind == Kind::Bevel {
                    ctx::blend::chamfer_edges(&run(), &body, &edges, distance, &name)
                } else {
                    let radius = if radii.iter().all(|r| (r - radii[0]).abs() <= SAME) {
                        Radius::Constant(radii[0])
                    } else {
                        Radius::PerEdge(&radii)
                    };
                    // As for a fillet, a round without room is refused.
                    let options = FilletOptions::default().fallback(Fallback::Refuse);
                    ctx::blend::fillet_with(
                        &run(),
                        &body,
                        Edges::Ids(&edges),
                        radius,
                        &options,
                        &name,
                    )
                }
                .map_err(kernel(around.stage))?;
            }
        }
        Ok(body)
    }
}

/// What an edit did, as far as rounds have to know it.
struct Around<'a> {
    stage: &'a str,
    /// The corners that were taken off.
    taken: &'a BTreeSet<usize>,
    /// The named faces, and how far they can have gone.
    feature: &'a Names,
    ways: &'a [Vec3],
    /// Whether the edit can bring a hole or a boss to other faces than it was in.
    leaves: bool,
}

fn middle(body: &Brep, edge: EdgeId) -> Vec3 {
    let edge = body.edge(edge);
    let at = f64::midpoint(edge.range.0, edge.range.1);
    edge.curve
        .as_ref()
        .map_or(Vec3::ZERO, |curve| curve.eval(at))
}

/// The solids of a body, each by itself.
fn solids(body: &Brep) -> Vec<Brep> {
    let each = body.solid_ids();
    each.map(|s| boolean::solids_of(body, &[s])).collect()
}

/// A hole or a pocket, or else a boss: all the faces around a piece of space or of material that
/// nothing but the faces beside them closes off.
struct Feature {
    faces: BTreeSet<FaceId>,
    boss: bool,
    /// The faces that it opens into or stands on.
    beside: BTreeSet<FaceId>,
}

impl Feature {
    fn names(&self, body: &Brep) -> Names {
        names_of(body, &self.faces)
    }
}

fn normal(body: &Brep, face: FaceId) -> Option<Vec3> {
    let surface = &body.face(face);
    let Surface::Plane(plane) = &surface.surface else {
        return None;
    };
    let normal = plane.frame.z;
    Some(if surface.reversed { -normal } else { normal })
}

fn feature(body: &Brep, meetings: &[Meeting], faces: &BTreeSet<FaceId>) -> Option<Feature> {
    let curved = |f: &FaceId| normal(body, *f).is_none();
    if faces.len() == 1 && !faces.iter().any(curved) {
        return None;
    }
    let (mut rim, mut beside, mut inner) = (BTreeSet::new(), BTreeSet::new(), Vec::new());
    for m in meetings {
        let within = m.faces.map(|f| faces.contains(&f));
        let turn = usize::from(m.turn == Turn::Convex);
        match within {
            [true, true] => inner.push(m.turn),
            [true, false] | [false, true] => {
                if m.turn == Turn::Smooth {
                    return None;
                }
                rim.insert(turn);
                beside.extend(m.faces.iter().filter(|f| !faces.contains(f)));
            }
            _ => {}
        }
    }
    // The rim of a hole is convex all around, and the foot of a boss concave.
    let boss = match rim.into_iter().collect::<Vec<_>>()[..] {
        [0] => true,
        [1] => false,
        _ => return None,
    };
    // Where something else stands on a face, that is no foot.
    let stands = |f: &FaceId| {
        let loops = body.face(*f).loops.iter().skip(1);
        let edges = loops.flat_map(|&lp| &body.lp(lp).coedges);
        let edges: BTreeSet<EdgeId> = edges.map(|&c| body.coedge(c).edge).collect();
        let mut rim = meetings.iter().filter(|m| edges.contains(&m.edge));
        normal(body, *f).is_some() && rim.any(|m| m.turn == Turn::Concave)
    };
    if boss && faces.iter().any(stands) {
        return None;
    }
    let turn = if boss { Turn::Convex } else { Turn::Concave };
    let round = |f: &FaceId| curved(f) && bulges(body, *f) == boss;
    if !inner.contains(&turn) && !faces.iter().any(round) {
        return None;
    }
    // Straight on from each flat face there has to be something that ends the piece.
    let ends = |f: &FaceId| {
        let Some(n) = normal(body, *f) else {
            return true;
        };
        let faces_way = |g: FaceId, way: Vec3| {
            if let Some(m) = normal(body, g) {
                return m.dot(way) > ANGULAR;
            }
            let samples = measure::face_samples(body, g, 5);
            samples.iter().any(|(_, m)| m.dot(way) > ANGULAR)
        };
        faces.iter().any(|&g| faces_way(g, -n)) || beside.iter().any(|&g| faces_way(g, n))
    };
    faces.iter().all(ends).then(|| Feature {
        faces: faces.clone(),
        boss,
        beside,
    })
}

/// A feature that has been taken off its body.
struct Taken {
    /// The solid that it enclosed.
    piece: Brep,
    /// The same without an end where it met the faces of the part.
    tool: Brep,
    boss: bool,
    /// For one that goes through, the faces that it came out of.
    ends: Names,
}

/// The name of the ends of a tool, which must never reach the part.
fn end() -> FaceName {
    FaceName::new("tool", "end")
}

/// The body without a feature, and the solid that the feature enclosed.
fn enclosed(body: &Brep, feature: &Feature, stage: &str) -> Result<(Brep, Brep), Refusal> {
    if let Some(piece) = at_edges(body, feature, stage)? {
        let healed = combined(body, &[&piece], Operation::Join, stage)?;
        return Ok((healed, piece));
    }
    let healed = delete(body, &feature.names(body), stage)?;
    let piece = if feature.boss {
        ctx::boolean::difference(&run(), body, &healed)
    } else {
        ctx::boolean::difference(&run(), &healed, body)
    }
    .map_err(kernel(stage))?;
    if piece.face_count() == 0 {
        return Err(kernel(stage)("the faces enclose nothing"));
    }
    Ok((healed, piece))
}

/// The body without a feature, and the feature with its walls carried on by `reach` where they met
/// the part. A round one can get another radius.
fn taken(
    body: &Brep,
    feature: &Feature,
    radius: Option<f64>,
    reach: f64,
    stage: &str,
) -> Result<(Brep, Taken), Refusal> {
    let own = feature.names(body);
    let (healed, piece) = enclosed(body, feature, stage)?;
    let mut tool = if let Some(rod) = rod(body, feature, radius, reach, stage)? {
        rod
    } else {
        let is_end = |f: &FaceId| piece.face(*f).names.is_disjoint(&own);
        let ends = piece.face_ids().filter(is_end);
        let meets = meetings(&piece)?;
        let (closed, open): (BTreeSet<_>, BTreeSet<_>) =
            ends.partition(|&f| closes(&piece, &meets, f, &own));
        let (closed, open) = (names_of(&piece, &closed), names_of(&piece, &open));
        let whole = if closed.is_empty() {
            piece.clone()
        } else {
            delete(&piece, &closed, stage)?
        };
        let ends = find(&whole, &open).into_iter().map(|f| (f, reach));
        offset(&whole, ends, stage)?
    };
    for face in tool.face_ids().collect::<Vec<_>>() {
        if tool.face(face).names.is_disjoint(&own) {
            tool.set_face_names(face, BTreeSet::from([end()]));
        }
    }
    let boss = feature.boss;
    let beside = axis_of(body, &feature.faces).map(|_| {
        let names = feature.beside.iter().map(|&f| body.face(f).names.clone());
        names.flatten().collect()
    });
    let ends = beside.unwrap_or_default();
    Ok((
        healed,
        Taken {
            piece,
            tool,
            boss,
            ends,
        },
    ))
}

/// Whether the walls of a solid with these names meet when they are carried on past this flat end,
/// as those of a groove that is narrower above do.
fn closes(piece: &Brep, meetings: &[Meeting], end: FaceId, walls: &Names) -> bool {
    let beside = meetings.iter().filter_map(|m| m.across(end));
    let beside = beside.filter(|&f| !piece.face(f).names.is_disjoint(walls));
    let normals: Option<Vec<Vec3>> = beside.map(|f| normal(piece, f)).collect();
    let (Some(n), Some(normals)) = (normal(piece, end), normals) else {
        return false;
    };
    // They do if the way out is a sum of their normals, of two or of three.
    let sum = |a: Vec3, b: Vec3, c: Vec3| {
        let all = a.dot(b.cross(c));
        let parts = [n.dot(b.cross(c)), a.dot(n.cross(c)), a.dot(b.cross(n))];
        all.abs() > ANGULAR && parts.iter().all(|part| part / all > -ANGULAR)
    };
    let mut pairs = Vec::new();
    for (i, &a) in normals.iter().enumerate() {
        pairs.extend(normals[..i].iter().map(|&b| (a, b)));
    }
    pairs.iter().any(|&(a, b)| {
        let across = a.cross(b);
        n.dot(across).abs() <= ANGULAR && sum(a, b, across) || normals.iter().any(|&c| sum(a, b, c))
    })
}

/// The tool of a feature that is one cylinder, cut off by the flat faces that it has.
fn rod(
    body: &Brep,
    feature: &Feature,
    radius: Option<f64>,
    reach: f64,
    stage: &str,
) -> Result<Option<Brep>, Refusal> {
    let mut wall: Option<&springrep::geom::Cylinder> = None;
    for &f in &feature.faces {
        match (&body.face(f).surface, wall) {
            (Surface::Plane(_), _) => {}
            (Surface::Cylinder(c), None) => wall = Some(c),
            (Surface::Cylinder(c), Some(other)) if same_wall(c, other) => {}
            // A wider hole can have taken all of these.
            (Surface::Cone(_), _) if radius.is_some() => {}
            _ => return Ok(None),
        }
    }
    let Some(wall) = wall else {
        return Ok(None);
    };
    let mut middle = Aabb::EMPTY;
    for &f in &feature.faces {
        middle.union(&measure::face_bbox(body, f));
    }
    let along = wall.frame.to_local(middle.center()).z;
    let start = wall.frame.translated(wall.frame.z * (along - reach));
    let radius = radius.unwrap_or(wall.radius);
    let mut rod =
        primitive::cylinder(&start, radius, 2.0 * reach, "tool").map_err(kernel(stage))?;
    let round = |f: &&FaceId| normal(body, **f).is_none();
    let names: Names = feature
        .faces
        .iter()
        .filter(round)
        .flat_map(|&f| body.face(f).names.clone())
        .collect();
    for face in rod.face_ids().collect::<Vec<_>>() {
        if matches!(rod.face(face).surface, Surface::Cylinder(_)) {
            rod.set_face_names(face, names.clone());
        }
    }
    for &f in &feature.faces {
        if let Some(n) = normal(body, f) {
            let inside = if feature.boss { -n } else { n };
            rod = cut_off(&rod, body, f, inside, stage)?;
        }
    }
    Ok(Some(rod))
}

/// The part of a tool on one side of a flat face of the body. Its new end gets the name of that.
fn cut_off(
    tool: &Brep,
    body: &Brep,
    f: FaceId,
    inside: Vec3,
    stage: &str,
) -> Result<Brep, Refusal> {
    let Surface::Plane(plane) = &body.face(f).surface else {
        return Ok(tool.clone());
    };
    let before = names_of(tool, &tool.face_ids().collect());
    let split =
        ctx::boolean::split(&run(), tool, plane.frame.origin, inside).map_err(kernel(stage))?;
    let mut rest = split.0;
    // The cut has no name of its own.
    for face in rest.face_ids().collect::<Vec<_>>() {
        let Surface::Plane(cut) = &rest.face(face).surface else {
            continue;
        };
        let off = (cut.frame.origin - plane.frame.origin).dot(inside);
        if cut.frame.z.cross(inside).norm() <= ANGULAR && off.abs() <= SAME {
            rest.set_face_names(face, body.face(f).names.clone());
        } else if rest.face(face).names.is_disjoint(&before) {
            rest.set_face_names(face, BTreeSet::from([end()]));
        }
    }
    Ok(rest)
}

/// What a round hole took away where it cuts the edges of flat faces that meet at outer edges only:
/// its cylinder within all their planes. How such faces go on behind the hole is worked out here.
fn at_edges(body: &Brep, feature: &Feature, stage: &str) -> Result<Option<Brep>, Refusal> {
    let meets = meetings(body)?;
    let between = |m: &&Meeting| m.faces.iter().all(|f| feature.beside.contains(f));
    let mut edges = meets.iter().filter(between).peekable();
    let flat = |&f: &FaceId| normal(body, f).is_some();
    if feature.boss
        || edges.peek().is_none()
        || edges.any(|m| m.turn != Turn::Convex)
        || !feature.beside.iter().all(flat)
    {
        return Ok(None);
    }
    let Some(mut piece) = rod(body, feature, None, reach(body, Vec3::ZERO), stage)? else {
        return Ok(None);
    };
    for &f in &feature.beside {
        if let Some(n) = normal(body, f) {
            piece = cut_off(&piece, body, f, -n, stage)?;
        }
    }
    let own: BTreeSet<FaceId> = feature.faces.union(&feature.beside).copied().collect();
    let own = names_of(body, &own);
    let ends = |f: FaceId| piece.face(f).names.is_disjoint(&own);
    let bounded = piece.face_count() > 0 && !piece.face_ids().any(ends);
    Ok(bounded.then_some(piece))
}

fn same_wall(a: &springrep::geom::Cylinder, b: &springrep::geom::Cylinder) -> bool {
    let off = (a.frame.origin - b.frame.origin).cross(a.frame.z).norm();
    (a.radius - b.radius).abs() <= SAME
        && a.frame.z.cross(b.frame.z).norm() <= ANGULAR.sqrt()
        && off <= SAME
}

impl Taken {
    /// Put the feature on a body again, `by` away from where it was. It gets as far as the faces
    /// that it meets there, and not through to what lies behind them.
    fn put(self, body: &Brep, by: Vec3, stage: &str) -> Result<Brep, Refusal> {
        let motion = Transform::translation(by);
        let (mut piece, mut tool) = (self.piece, self.tool);
        piece.transform(&motion);
        tool.transform(&motion);
        let parts = if self.boss {
            ctx::boolean::difference(&run(), &tool, body)
        } else {
            ctx::boolean::intersection(&run(), &tool, body)
        };
        let parts = solids(&parts.map_err(kernel(stage))?);
        let mut kept = Vec::new();
        for (i, part) in parts.iter().enumerate() {
            let common = ctx::boolean::intersection(&run(), part, &piece).map_err(kernel(stage))?;
            if common.face_count() > 0 {
                kept.push(i);
            }
        }
        if kept.is_empty() && !self.ends.is_empty() && !self.boss {
            // Beside a curved face a hole can come out much higher or lower than before.
            let mut nearest: Option<(f64, usize)> = None;
            for (i, part) in parts.iter().enumerate() {
                if find(part, &self.ends).is_empty() {
                    continue;
                }
                let (one, other) = (Selection::body(part), Selection::body(&piece));
                let gap = closest(part, &one, &piece, &other).map_err(kernel("select"))?;
                if nearest.is_none_or(|(least, _)| gap.distance < least) {
                    nearest = Some((gap.distance, i));
                }
            }
            // Or on another step of the part.
            if nearest.is_none() && parts.len() > 1 {
                let reason = "a hole with more than one place to go on";
                return Err(refused(stage, reason));
            }
            kept.extend(nearest.map_or((!parts.is_empty()).then_some(0), |(_, i)| Some(i)));
        }
        let mut result = body.clone();
        for part in kept.into_iter().map(|i| &parts[i]) {
            if part.face_ids().any(|f| part.face(f).names.contains(&end())) && self.boss {
                let reason = "the boss does not stand on the part all around";
                return Err(refused(stage, reason));
            }
            let operation = if self.boss {
                Operation::Join
            } else {
                Operation::Cut
            };
            result = combined(&result, &[part], operation, stage)?;
        }
        Ok(result)
    }
}

/// Whether a feature that moves stays in the same faces, clear of their edges and of all others.
/// Springrep can then move it, because nothing around it changes.
fn stays(
    body: &Brep,
    healed: &Brep,
    piece: &Brep,
    meetings: &[Meeting],
    feature: &Feature,
    by: Vec3,
) -> Result<bool, Refusal> {
    let mut left: BTreeSet<FaceId> = healed.face_ids().collect();
    let curved = |f: &FaceId| {
        let surface = &body.face(*f).surface;
        !matches!(surface, Surface::Plane(_) | Surface::Cylinder(_))
    };
    let near = |a: &Brep, one: &Selection, two: &Selection| {
        let gap = closest(a, one, healed, two).map_err(kernel("select"))?;
        Ok::<_, Refusal>(gap.distance <= SAME)
    };
    for &face in &feature.beside {
        let Some(n) = normal(body, face) else {
            return Ok(false);
        };
        let rim: Vec<&Meeting> = meetings
            .iter()
            .filter(|m| m.across(face).is_some_and(|f| feature.faces.contains(&f)))
            .collect();
        let Some(shift) = slide(body, feature, &rim, n, by) else {
            return Ok(false);
        };
        // Springrep does not carry a wall on when a ring or a ball at its end moves up or down.
        if shift != by && feature.faces.iter().any(curved) {
            return Ok(false);
        }
        // Something can lie all within the new place, without a touch.
        let mut there = piece.clone();
        there.transform(&Transform::translation(shift));
        let common = if feature.boss {
            ctx::boolean::intersection(&run(), &there, healed)
        } else {
            ctx::boolean::difference(&run(), &there, healed)
        };
        if common.map_err(kernel("select"))?.face_count() > 0 {
            return Ok(false);
        }
        let beside = find(healed, &body.face(face).names);
        left.retain(|f| !beside.contains(f));
        let around = healed.edge_ids().filter(|&e| {
            let uses = healed.edge_uses(e).iter();
            uses.map(|c| healed.coedge_face(*c))
                .any(|f| beside.contains(&f))
        });
        let around = Selection::edges(around.collect::<Vec<_>>());
        let mut moved = body.clone();
        moved.transform(&Transform::translation(shift));
        let rim: Vec<EdgeId> = rim.iter().map(|m| m.edge).collect();
        let inside = Nearest::of(healed, &Selection::faces(beside))
            .and_then(|near| near.to(middle(&moved, rim[0])))
            .map_err(kernel("select"))?;
        if inside.distance > SAME || near(&moved, &Selection::edges(rim), &around)? {
            return Ok(false);
        }
    }
    let mut moved = body.clone();
    moved.transform(&Transform::translation(by));
    let own = Selection::faces(feature.faces.iter().copied());
    Ok(left.is_empty() || !near(&moved, &own, &Selection::faces(left))?)
}

/// The part of a move that is only rounding, millimetres.
const STILL: f64 = 1e-9;

/// Beyond this many millimetres the rounding of a move could pass for a short way out of a surface, or
/// hide one.
const FAR: f64 = 1e6;

/// How far a move takes a face out of its surface.
fn off(surface: &Surface, by: Vec3) -> f64 {
    match surface {
        Surface::Plane(plane) => plane.frame.z.dot(by).abs(),
        Surface::Cylinder(c) => c.frame.z.cross(by).norm(),
        _ => 0.0,
    }
}

/// The direction in which all these faces run, as those of a hole or a slot that goes through do.
fn axis_of(body: &Brep, faces: &BTreeSet<FaceId>) -> Option<Vec3> {
    let (mut axis, mut flat) = (None, Vec::new());
    for &f in faces {
        match &body.face(f).surface {
            Surface::Cylinder(c) => axis = Some(c.frame.z),
            Surface::Plane(plane) => flat.push(plane.frame.z),
            _ => return None,
        }
    }
    // Two flat faces run along the line in which they meet.
    let lines = flat.iter().map(|n| flat[0].cross(*n));
    let line = lines.max_by(|a, b| a.norm().total_cmp(&b.norm()));
    let line = line.filter(|line| line.norm() > 1e-3);
    let axis = axis.or_else(|| line?.unit())?;
    let runs = |f: &FaceId| off(&body.face(*f).surface, axis) <= 1e-12;
    faces.iter().all(runs).then_some(axis)
}

/// The faces of such a feature stay on their surfaces when they go along it. So a move is the same
/// as one that keeps its end in the face that it comes out of. Of those the one is taken that it
/// meets most squarely, and a flat one before others.
fn way_of(body: &Brep, meetings: &[Meeting], feature: &Feature, axis: Vec3, by: Vec3) -> Vec3 {
    let mut best: Option<(bool, f64, Vec3)> = None;
    for m in meetings {
        let within = m.faces.map(|f| feature.faces.contains(&f));
        let other = match within {
            [true, false] => m.faces[1],
            [false, true] => m.faces[0],
            _ => continue,
        };
        let n = outward(body, other, m.middle);
        let (flat, square) = (normal(body, other).is_some(), n.dot(axis).abs());
        let more = |(was, most, _): (bool, f64, Vec3)| (flat, square) > (was, most);
        if square > 1e-3 && best.is_none_or(more) {
            best = Some((flat, square, n));
        }
    }
    best.map_or(by, |(_, _, n)| by - axis * (by.dot(n) / axis.dot(n)))
}

/// How far the rim of a feature slides in a flat face with the normal `n`. There is no answer when
/// the walls do not all run the same way and the feature moves up or down.
fn slide(body: &Brep, feature: &Feature, rim: &[&Meeting], n: Vec3, by: Vec3) -> Option<Vec3> {
    let up = by.dot(n);
    if up.abs() <= STILL {
        return Some(by);
    }
    let walls: BTreeSet<FaceId> = rim
        .iter()
        .flat_map(|m| m.faces)
        .filter(|f| feature.faces.contains(f))
        .collect();
    let flat: Vec<Vec3> = walls.iter().filter_map(|&f| normal(body, f)).collect();
    let axis = |f: &FaceId| match &body.face(*f).surface {
        Surface::Cylinder(c) => Some(c.frame.z),
        _ => None,
    };
    let crossed = || {
        let pairs = flat.iter().map(|m| flat[0].cross(*m));
        pairs.max_by(|a, b| a.norm().total_cmp(&b.norm()))
    };
    let along = walls.iter().find_map(axis).or_else(crossed)?.unit()?;
    let runs = |f: &FaceId| match (normal(body, *f), axis(f)) {
        (Some(m), _) => m.dot(along).abs() <= ANGULAR,
        (_, Some(other)) => other.cross(along).norm() <= ANGULAR,
        _ => false,
    };
    (walls.iter().all(runs) && along.dot(n).abs() > ANGULAR)
        .then(|| by - along * (up / along.dot(n)))
}

/// Combine as a step of an edit.
fn combined(
    body: &Brep,
    tools: &[&Brep],
    operation: Operation,
    stage: &str,
) -> Result<Brep, Refusal> {
    combine(Some(body), tools, operation).map_err(|refusal| Refusal {
        stage: stage.to_owned(),
        ..refusal
    })
}

/// Move faces with their surfaces, and nothing else. The pieces of a body move one by one, because
/// springrep moves no face into another piece.
fn surfaces(body: Brep, faces: &Names, by: Vec3, stage: &str) -> Result<Brep, Refusal> {
    let all = solids(&body);
    if all.len() < 2 || faces.is_empty() {
        return surfaces_of_one(body, faces, by, stage);
    }
    let mut parts = Vec::new();
    for one in all {
        parts.push(surfaces_of_one(one, faces, by, stage)?);
    }
    parts.retain(|part| part.face_count() > 0);
    let Some((first, rest)) = parts.split_first() else {
        return Err(kernel(stage)("nothing is left"));
    };
    combined(
        first,
        &rest.iter().collect::<Vec<_>>(),
        Operation::Join,
        stage,
    )
}

fn surfaces_of_one(mut body: Brep, faces: &Names, by: Vec3, stage: &str) -> Result<Brep, Refusal> {
    // Sliding within itself, a face stays where it is.
    let moves = |f: &FaceId| match &body.face(*f).surface {
        own @ (Surface::Plane(_) | Surface::Cylinder(_)) => off(own, by) > STILL,
        _ => true,
    };
    let faces: BTreeSet<FaceId> = find(&body, faces).into_iter().filter(moves).collect();
    let (mut flat, mut other) = (Names::new(), Names::new());
    for set in pieces(&faces, &meetings(&body)?) {
        let own = set.iter().flat_map(|&f| body.face(f).names.clone());
        if set.iter().all(|&f| normal(&body, f).is_some()) {
            flat.extend(own);
        } else {
            other.extend(own);
        }
    }
    if !flat.is_empty() {
        body = flat_moved(body, &flat, by, stage)?;
    }
    // All at once, since a boss without its hole can be no body.
    if !other.is_empty() {
        let faces: Vec<FaceId> = find(&body, &other).into_iter().collect();
        // Nothing is known of how far a face goes along itself, and it does not matter.
        let axis = axis_of(&body, &faces.iter().copied().collect());
        let way = axis.map_or(by, |axis| axis.cross(by.cross(axis)));
        let motion = Transform::translation(way);
        body = ctx::edit::move_faces_by(&run(), &body, &faces, &motion).map_err(kernel(stage))?;
    }
    Ok(body)
}

/// Faces that hang together and lie all within the outline of a flat face.
struct Standing {
    faces: BTreeSet<FaceId>,
    /// How far they reach under the face and over it.
    low: f64,
    high: f64,
}

/// What stands on a flat face with the normal `n`, or is sunk into it, and touches no other face.
fn standing(body: &Brep, meetings: &[Meeting], face: FaceId, n: Vec3) -> Vec<Standing> {
    let Some((outer, inner)) = body.face(face).loops.split_first() else {
        return Vec::new();
    };
    if inner.is_empty() {
        return Vec::new();
    }
    let outer = body.lp(*outer).coedges.iter();
    let outer: BTreeSet<EdgeId> = outer.map(|&c| body.coedge(c).edge).collect();
    let others: BTreeSet<FaceId> = body.face_ids().filter(|f| *f != face).collect();
    let mut found = Vec::new();
    for faces in pieces(&others, meetings) {
        let rim = |m: &&Meeting| m.across(face).is_some_and(|f| faces.contains(&f));
        let rim: Vec<&Meeting> = meetings.iter().filter(rim).collect();
        let Some(first) = rim.first() else { continue };
        if rim.iter().any(|m| outer.contains(&m.edge)) {
            continue;
        }
        let level = first.middle.dot(n);
        let ends = faces.iter().map(|&f| measure::face_extent(body, f, n));
        let (low, high) = ends.fold((0.0_f64, 0.0_f64), |(low, high), end| {
            (low.min(end.0 - level), high.max(end.1 - level))
        });
        found.push(Standing { faces, low, high });
    }
    found
}

/// What flat faces meet on their way.
#[derive(Default)]
struct InTheWay {
    /// The rooms that some of them pass over, and whether each is emptied. Those faces need not move.
    slabs: Vec<(Brep, bool)>,
    arrived: Names,
    /// What ends within the way, and is gone then.
    passed: Names,
    /// Holes and bars that a face runs into, and holes that it shares with a face beside it.
    across: Vec<BTreeSet<FaceId>>,
    shared: Vec<BTreeSet<FaceId>>,
}

fn in_the_way(
    body: &Brep,
    faces: &BTreeSet<FaceId>,
    by: Vec3,
    stage: &str,
) -> Result<InTheWay, Refusal> {
    let meets = meetings(body)?;
    let mut found = InTheWay::default();
    for &face in faces {
        let Some(n) = normal(body, face) else {
            continue;
        };
        let way = by.dot(n);
        match passage(body, &meets, faces, face, way, stage)? {
            Passage::Clear => {}
            Passage::Room(slab) => {
                found.slabs.push((*slab, way < 0.0));
                found.arrived.extend(body.face(face).names.clone());
                continue;
            }
            Passage::Feature(faces) => {
                found.across.push(faces);
                continue;
            }
        }
        let standing = standing(body, &meets, face, n);
        for set in &standing {
            // Springrep moves a face up to the end of a boss or a blind hole, and not past it.
            let gone = if way > 0.0 {
                set.low >= -SAME && set.high <= way + SAME
            } else {
                set.high <= SAME && set.low >= way - SAME
            };
            if gone && set.faces.is_disjoint(faces) {
                found.passed.extend(names_of(body, &set.faces));
            }
        }
        // It also cuts one end of a part back across a hole, with nothing standing on that end.
        let mut rim = meets.iter().filter(|m| m.across(face).is_some());
        let plain = faces.len() == 1 && way < 0.0 && rim.all(|m| m.turn == Turn::Convex);
        if !plain {
            let crossed = crossed(body, &meets, faces, face, n * way);
            found.across.extend(crossed);
        }
        let shared = shared(body, &meets, faces, face, n * way);
        found.shared.extend(shared);
    }
    for sets in [&mut found.across, &mut found.shared] {
        sets.sort();
        sets.dedup();
    }
    Ok(found)
}

/// Move flat faces, each along its normal as far as `by` takes it that way.
fn flat_moved(mut body: Brep, own: &Names, by: Vec3, stage: &str) -> Result<Brep, Refusal> {
    let moved = find(&body, own);
    let InTheWay {
        slabs,
        arrived,
        passed,
        across,
        shared,
    } = in_the_way(&body, &moved, by, stage)?;
    let own: Names = own.difference(&arrived).cloned().collect();
    // Every other hole or bar in the way of a face is taken off until the face has moved, and so is
    // one with a face that runs into something. Two that cross share a part, which goes with the
    // last of them.
    let mut pieces = Vec::new();
    let before = body.clone();
    for faces in across {
        let own = names_of(&before, &faces);
        if !own.is_disjoint(&passed) {
            continue;
        }
        let Some(feature) = feature(&body, &meetings(&body)?, &find(&body, &own)) else {
            continue;
        };
        let (healed, mut piece) = enclosed(&body, &feature, stage)?;
        // Its own faces move, and it still has to reach a moved face that it ends in.
        let ends = moved.iter().filter_map(|&f| {
            let way = normal(&before, f)?.dot(by);
            let names = &before.face(f).names;
            let among = |some: &BTreeSet<FaceId>| {
                let mut some = some.iter();
                some.any(|&g| !body.face(g).names.is_disjoint(names))
            };
            let out = if feature.boss { way } else { -way };
            let more = if among(&feature.faces) {
                out
            } else if among(&feature.beside) {
                (-out).max(0.0)
            } else {
                0.0
            };
            (more.abs() > STILL).then(|| find(&piece, names).into_iter().map(move |e| (e, more)))
        });
        let ends: Vec<(FaceId, f64)> = ends.flatten().collect();
        if !ends.is_empty() {
            piece = offset(&piece, ends, stage)?;
        }
        body = healed;
        pieces.push((piece, !feature.boss));
    }
    let mut tools = Vec::new();
    for faces in shared {
        let own = names_of(&before, &faces);
        if let Some(feature) = feature(&body, &meetings(&body)?, &find(&body, &own)) {
            let (healed, tool) = taken(&body, &feature, None, reach(&body, by), stage)?;
            body = healed;
            tools.push(tool);
        }
    }
    body = delete(&body, &passed, stage)?;
    let moves = find(&body, &own);
    let moves = moves
        .into_iter()
        .filter_map(|f| Some((f, normal(&body, f)?.dot(by))));
    let moves: Vec<(FaceId, f64)> = moves.collect();
    if !moves.is_empty() {
        body = offset(&body, moves, stage)?;
    }
    for tool in tools.into_iter().rev() {
        body = tool.put(&body, Vec3::ZERO, stage)?;
    }
    for (piece, cut) in pieces.into_iter().rev().chain(slabs) {
        let operation = if cut { Operation::Cut } else { Operation::Join };
        body = combined(&body, &[&piece], operation, stage)?;
    }
    Ok(body)
}

/// The faces that a flat face can run into on its way, apart from those that it borders on.
fn ahead(body: &Brep, meetings: &[Meeting], face: FaceId, by: Vec3) -> Vec<FaceId> {
    let Surface::Plane(plane) = &body.face(face).surface else {
        return Vec::new();
    };
    // Seen along the face itself, so that it is all the same how the part lies.
    let axes = [plane.frame.x, plane.frame.y, plane.frame.z];
    let room = axes.map(|axis| {
        let (low, high) = measure::face_extent(body, face, axis);
        let way = by.dot(axis);
        (low + way.min(0.0) - SAME, high + way.max(0.0) + SAME)
    });
    let within = |f: &FaceId| {
        axes.iter().zip(room).all(|(axis, (low, high))| {
            let own = measure::face_extent(body, *f, *axis);
            own.1 >= low && own.0 <= high
        })
    };
    let beside: BTreeSet<FaceId> = meetings.iter().filter_map(|m| m.across(face)).collect();
    let others = body
        .face_ids()
        .filter(|f| *f != face && !beside.contains(f));
    let near: Vec<FaceId> = others.filter(within).collect();
    // Between walls that run straight along the way, the room is known better than that.
    if near.is_empty() || !beside.iter().all(|&f| runs(body, f, plane.frame.z)) {
        return near;
    }
    let up = normal(body, face).map_or(0.0, |n| by.dot(n));
    let room = sheet::from_faces(body, &[face])
        .and_then(|one| sheet::thicken(&one, up.max(0.0), (-up).max(0.0), Corners::Sharp, "room"));
    let Ok(room) = room else {
        return near;
    };
    let reached = |f: &FaceId| {
        let (all, own) = (Selection::body(&room), Selection::face(*f));
        closest(&room, &all, body, &own).map_or(true, |gap| gap.distance <= SAME)
    };
    near.into_iter().filter(reached).collect()
}

/// Whether a face runs straight along `way`.
fn runs(body: &Brep, face: FaceId, way: Vec3) -> bool {
    match &body.face(face).surface {
        Surface::Plane(wall) => wall.frame.z.dot(way).abs() <= ANGULAR,
        Surface::Cylinder(wall) => wall.frame.z.cross(way).norm() <= ANGULAR,
        _ => false,
    }
}

/// The holes and grooves that cut a flat face in more pieces or fewer when it moves by `by`, or that
/// come to other faces then. Springrep moves only what stays as it is. That can happen where their
/// own walls lean, or where a leaning face beside this one gets as far as they are. They open into
/// one of the two.
fn shared(
    body: &Brep,
    meetings: &[Meeting],
    moved: &BTreeSet<FaceId>,
    face: FaceId,
    by: Vec3,
) -> Vec<BTreeSet<FaceId>> {
    let Some(n) = normal(body, face) else {
        return Vec::new();
    };
    let beside: BTreeSet<FaceId> = meetings.iter().filter_map(|m| m.across(face)).collect();
    let mut open: BTreeSet<FaceId> = beside
        .iter()
        .copied()
        .filter(|f| !runs(body, *f, n))
        .collect();
    open.insert(face);
    let level = measure::face_extent(body, face, n).1 + by.dot(n).min(0.0) - SAME;
    let mut found: Vec<BTreeSet<FaceId>> = Vec::new();
    let rims = meetings.iter().filter(|m| m.turn == Turn::Convex);
    for first in rims.flat_map(|m| open.iter().filter_map(|&f| m.across(f))) {
        let set = grown(meetings, first, Turn::Concave);
        let reaches = |f: &FaceId| measure::face_extent(body, *f, n).1 >= level;
        if set.contains(&face) || !set.is_disjoint(moved) || found.contains(&set) {
            continue;
        }
        if !set.iter().any(reaches) {
            continue;
        }
        let Some(feature) = feature(body, meetings, &set).filter(|f| !f.boss) else {
            continue;
        };
        // Without it, the pieces of the face are one. So all of them have to move.
        let in_line = |f: FaceId| {
            let (Surface::Plane(a), Surface::Plane(b)) =
                (&body.face(f).surface, &body.face(face).surface)
            else {
                return false;
            };
            let off = (a.frame.origin - b.frame.origin).dot(n);
            normal(body, f).is_some_and(|m| m.dot(n) > 1.0 - ANGULAR) && off.abs() <= SAME
        };
        let others: Vec<FaceId> = feature
            .beside
            .iter()
            .copied()
            .filter(|f| *f != face)
            .collect();
        if others.iter().any(|&f| in_line(f) && !moved.contains(&f)) {
            continue;
        }
        let changes = beside.iter().any(|&f| {
            if runs(body, f, n) {
                return false;
            }
            if set.contains(&f) {
                return !others.is_empty();
            }
            let (Some(m), Surface::Plane(wall)) = (normal(body, f), &body.face(f).surface) else {
                return true;
            };
            let level = wall.frame.origin.dot(m) - by.dot(m).max(0.0) - SAME;
            set.iter()
                .any(|&f| measure::face_extent(body, f, m).1 >= level)
        });
        if changes {
            found.push(set);
        }
    }
    found
}

/// The features that a flat face can run into on its way, apart from those that it borders on.
fn crossed(
    body: &Brep,
    meetings: &[Meeting],
    moved: &BTreeSet<FaceId>,
    face: FaceId,
    by: Vec3,
) -> Vec<BTreeSet<FaceId>> {
    let beside: BTreeSet<FaceId> = meetings.iter().filter_map(|m| m.across(face)).collect();
    let mut found: Vec<BTreeSet<FaceId>> = Vec::new();
    for first in ahead(body, meetings, face, by) {
        if moved.contains(&first) || found.iter().any(|set| set.contains(&first)) {
            continue;
        }
        let set = grown(meetings, first, Turn::Concave);
        if set.is_disjoint(&beside) && set.is_disjoint(moved) && !set.contains(&face) {
            found.push(set);
        }
    }
    found
}

/// A face, and all that hang together with it over edges that turn this way or are smooth.
fn grown(meetings: &[Meeting], face: FaceId, turn: Turn) -> BTreeSet<FaceId> {
    let mut faces = BTreeSet::from([face]);
    let mut next = vec![face];
    while let Some(one) = next.pop() {
        for m in meetings
            .iter()
            .filter(|m| m.turn == turn || m.turn == Turn::Smooth)
        {
            next.extend(m.across(one).filter(|&other| faces.insert(other)));
        }
    }
    faces
}

/// The way of the floor of a pocket or the top of a boss.
enum Passage {
    /// Nothing is in it, or the face is neither of the two.
    Clear,
    /// This room, with something in it.
    Room(Box<Brep>),
    /// The same, and more of the pocket or the boss with these faces moves, or a face beside it.
    Feature(BTreeSet<FaceId>),
}

/// What the floor of a pocket or the top of a boss passes over. Springrep moves such a face only as
/// far as nothing stands in its way. What moves along with the face does not.
fn passage(
    body: &Brep,
    meetings: &[Meeting],
    moved: &BTreeSet<FaceId>,
    face: FaceId,
    way: f64,
    stage: &str,
) -> Result<Passage, Refusal> {
    let turn = if way < 0.0 {
        Turn::Concave
    } else {
        Turn::Convex
    };
    if meetings
        .iter()
        .any(|m| m.across(face).is_some() && m.turn != turn)
    {
        return Ok(Passage::Clear);
    }
    let Some(n) = normal(body, face) else {
        return Ok(Passage::Clear);
    };
    let ahead = ahead(body, meetings, face, n * way);
    if ahead.iter().all(|f| moved.contains(f)) {
        return Ok(Passage::Clear);
    }
    let faces = grown(meetings, face, turn);
    let Some(feature) = feature(body, meetings, &faces).filter(|f| f.boss == (way > 0.0)) else {
        return Ok(Passage::Clear);
    };
    let known = |f: &FaceId| faces.contains(f) || feature.beside.contains(f) || moved.contains(f);
    let others: Vec<FaceId> = body.face_ids().filter(|f| !known(f)).collect();
    if others.is_empty() {
        return Ok(Passage::Clear);
    }
    let (_, piece) = enclosed(body, &feature, stage)?;
    let ends = find(&piece, &body.face(face).names);
    let moves = ends.into_iter().map(|f| (f, way.abs()));
    let longer = offset(&piece, moves, stage)?;
    let slab = ctx::boolean::difference(&run(), &longer, &piece).map_err(kernel(stage))?;
    let gap = closest(
        &slab,
        &Selection::body(&slab),
        body,
        &Selection::faces(others),
    );
    if gap.map_err(kernel("select"))?.distance > SAME {
        return Ok(Passage::Clear);
    }
    let along = |f: &FaceId| *f != face && moved.contains(f);
    let alone = !faces.iter().chain(&feature.beside).any(along);
    Ok(if alone {
        Passage::Room(Box::new(slab))
    } else {
        Passage::Feature(faces)
    })
}

/// A length that is more than enough to carry a wall on through the whole part.
fn reach(body: &Brep, by: Vec3) -> f64 {
    2.0 * (measure::bbox(body).diagonal() + by.norm())
}

impl Before {
    /// The faces that belong to no round and to no tip.
    fn plain(&self, faces: &BTreeSet<FaceId>) -> BTreeSet<FaceId> {
        let round = |f: &FaceId| self.rounds.strips.contains_key(f) || self.rounds.tips.contains(f);
        faces.iter().copied().filter(|f| !round(f)).collect()
    }

    /// The corners with a round beside one of these faces.
    fn touching(&self, faces: &BTreeSet<FaceId>) -> BTreeSet<usize> {
        let all = 0..self.rounds.corners.len();
        all.filter(|&c| !self.rounds.beside(c).is_disjoint(faces))
            .collect()
    }

    fn size(&self, round: usize) -> f64 {
        self.rounds.chains[round].size
    }

    /// The corners between the named faces only. Such a round is a part of the feature, and moves as
    /// it is. Where they turn out to be no feature, it is made again like any other.
    fn rigid(&self, plain: &BTreeSet<FaceId>) -> BTreeSet<usize> {
        let mut rigid: BTreeSet<usize> = BTreeSet::new();
        let mut faces = plain.clone();
        loop {
            let all = 0..self.rounds.corners.len();
            let more: Vec<usize> = all
                .filter(|c| !rigid.contains(c) && self.rounds.beside(*c).is_subset(&faces))
                .collect();
            if more.is_empty() {
                break;
            }
            for corner in more {
                rigid.insert(corner);
                faces.extend(self.rounds.faces(corner));
            }
        }
        // One that carries a round which has to be made again is made again before it.
        let all = 0..self.rounds.corners.len();
        for corner in all.filter(|c| !rigid.contains(c)).collect::<Vec<_>>() {
            let beside = self.rounds.beside(corner);
            rigid.retain(|&c| self.rounds.faces(c).is_disjoint(&beside));
        }
        rigid
    }

    fn moved(&self, named: &BTreeSet<FaceId>, by: Vec3) -> Result<Brep, Refusal> {
        let stage = "move_faces";
        if by == Vec3::ZERO {
            return Ok(self.body.clone());
        }
        let motion = Transform::translation(by);
        let whole = |s: &springrep::topo::SolidId| {
            self.body.solid_faces(*s).iter().all(|f| named.contains(f))
        };
        let (free, held): (Vec<_>, Vec<_>) = self.body.solid_ids().partition(whole);
        if !free.is_empty() {
            let mut moved = boolean::solids_of(&self.body, &free);
            moved.transform(&motion);
            if held.is_empty() {
                return Ok(moved);
            }
            let rest = boolean::solids_of(&self.body, &held);
            let own = names_of(&self.body, named);
            let rest = Self::new(rest, Kind::Round, &BTreeSet::new())?;
            let faces = find(&rest.body, &own);
            let rest = if faces.is_empty() {
                rest.body
            } else {
                rest.moved(&faces, by)?
            };
            return combined(&rest, &[&moved], Operation::Join, stage);
        }
        let plain = self.plain(named);
        let mut rigid = self.rigid(&plain);
        loop {
            let (bare, taken, feature) = self.prepared(named, &plain, &rigid, by, stage)?;
            let meets = meetings(&bare)?;
            let mut loose = BTreeSet::new();
            let mut features = Vec::new();
            let mut others = Names::new();
            for piece in pieces(&find(&bare, &feature), &meets) {
                let own: Names = piece
                    .iter()
                    .flat_map(|&f| bare.face(f).names.clone())
                    .collect();
                if let Some(found) = self::feature(&bare, &meets, &piece) {
                    features.push((found, own));
                } else {
                    let within = |c: &&usize| {
                        !names_of(&self.body, &self.rounds.faces(**c)).is_disjoint(&own)
                    };
                    loose.extend(rigid.iter().filter(within).copied());
                    others.extend(own);
                }
            }
            if !loose.is_empty() {
                rigid.retain(|c| !loose.contains(c));
                continue;
            }
            let mut body = bare.clone();
            let mut tools = Vec::new();
            let mut ways = vec![Vec3::ZERO, by];
            for (feature, own) in features {
                let axis = axis_of(&bare, &feature.faces);
                let way = axis.map_or(by, |axis| way_of(&bare, &meets, &feature, axis, by));
                ways.push(way);
                let (healed, tool) = self::taken(&bare, &feature, None, reach(&bare, way), stage)?;
                if stays(&bare, &healed, &tool.piece, &meets, &feature, way)? {
                    others.extend(own);
                } else {
                    body = if tools.is_empty() {
                        healed
                    } else {
                        delete(&body, &own, stage)?
                    };
                    tools.push((tool, way));
                }
            }
            body = surfaces(body, &others, by, stage)?;
            let leaves = !tools.is_empty();
            for (tool, way) in tools {
                body = tool.put(&body, way, stage)?;
            }
            let around = Around {
                stage,
                taken: &taken,
                feature: &feature,
                ways: &ways,
                leaves,
            };
            return self.again(self::whole(Some(body))?, &|r| Some(self.size(r)), &around);
        }
    }

    /// The rounds at the far end of a wall that a flat face passes on its way, where with the wall
    /// their edges are gone, or that hide the rim of what moves.
    fn passed(
        &self,
        faces: &BTreeSet<FaceId>,
        rigid: &BTreeSet<usize>,
        taken: &BTreeSet<usize>,
        by: Vec3,
    ) -> BTreeSet<usize> {
        let mut found = BTreeSet::new();
        for &face in faces {
            let Some(n) = normal(&self.body, face) else {
                continue;
            };
            let across = |face: FaceId| self.meetings.iter().filter_map(move |m| m.across(face));
            let mut walls: BTreeSet<FaceId> = across(face).collect();
            for corner in taken {
                if self.rounds.beside(*corner).contains(&face) {
                    walls.extend(self.rounds.beside(*corner));
                }
            }
            // A floor or a top that runs into something can only be followed up to a sharp mouth or
            // foot.
            let way = by.dot(n);
            let turn = if way < 0.0 {
                Turn::Concave
            } else {
                Turn::Convex
            };
            let mut rim = self.meetings.iter().filter(|m| m.across(face).is_some());
            let ends = rim.all(|m| m.turn == turn || m.turn == Turn::Smooth);
            let runs_into = ends && !ahead(&self.body, &self.meetings, face, n * way).is_empty();
            let (low, high) = measure::face_extent(&self.body, face, n);
            let (low, high) = (
                low + by.dot(n).min(0.0) - SAME,
                high + by.dot(n).max(0.0) + SAME,
            );
            found.extend((0..self.rounds.corners.len()).filter(|c| {
                let own = self.rounds.faces(*c);
                !rigid.contains(c)
                    && !self.rounds.beside(*c).is_disjoint(&walls)
                    && across(face).all(|f| !own.contains(&f))
                    && (runs_into
                        || own.iter().all(|&f| {
                            let end = measure::face_extent(&self.body, f, n);
                            end.0 >= low && end.1 <= high
                        }))
            }));
        }
        found
    }

    /// The body without the rounds beside the faces that move, which rounds those are, and the names
    /// of all that moves.
    fn prepared(
        &self,
        named: &BTreeSet<FaceId>,
        plain: &BTreeSet<FaceId>,
        rigid: &BTreeSet<usize>,
        by: Vec3,
        stage: &str,
    ) -> Result<(Brep, BTreeSet<usize>, Names), Refusal> {
        let mut faces = plain.clone();
        for &corner in rigid {
            faces.extend(self.rounds.faces(corner));
        }
        let touching: BTreeSet<usize> = self.touching(&faces).difference(rigid).copied().collect();
        let mut taken = self.rounds.with_dependents(touching);
        taken.extend(self.passed(plain, rigid, &taken, by));
        let taken = self.rounds.with_dependents(taken);
        // A round that is named by itself, away from all other named faces, is a face like any other.
        let alone = self.rounds.at(named);
        for corner in alone.difference(&taken) {
            faces.extend(self.rounds.faces(*corner).intersection(named));
        }
        let bare = self.without(&taken, stage)?;
        Ok((bare, taken, names_of(&self.body, &faces)))
    }

    fn deleted(&self, named: &BTreeSet<FaceId>) -> Result<Brep, Refusal> {
        let stage = "delete_faces";
        let plain = self.plain(named);
        let mut gone = self.rounds.named(named, &self.meetings);
        // A round that has lost the face on one side everywhere has no edge left. It goes with the
        // faces, unless it hangs together with one that stays.
        let mut faces = plain.clone();
        let mut with: BTreeSet<usize> = BTreeSet::new();
        loop {
            let lost = |r: &usize| {
                let mut strips = self.rounds.chains[*r].strips.iter();
                let sides = |f: &FaceId| self.rounds.strips[f].sides.iter();
                strips.all(|f| sides(f).any(|(beside, _)| beside.is_subset(&faces)))
            };
            let all = 0..self.rounds.corners.len();
            let more: Vec<usize> = all
                .filter(|c| !with.contains(c) && self.rounds.corners[*c].0.iter().all(lost))
                .collect();
            if more.is_empty() {
                break;
            }
            for corner in more {
                with.insert(corner);
                gone.extend(&self.rounds.corners[corner].0);
                faces.extend(self.rounds.faces(corner));
            }
        }
        let holds = |c: &usize| !self.rounds.corners[*c].0.is_disjoint(&gone);
        let mut taken: BTreeSet<usize> = (0..self.rounds.corners.len()).filter(holds).collect();
        taken.extend(self.touching(&faces));
        taken.retain(|c| !with.contains(c));
        let taken = self.rounds.with_dependents(taken);
        for corner in with.intersection(&taken) {
            let own = self.rounds.faces(*corner);
            faces.retain(|f| !own.contains(f));
        }
        let mut body = self.without(&taken, stage)?;
        let own = names_of(&self.body, &faces);
        if !own.is_empty() {
            body = self::whole(Some(bevels_or_all(&body, &own, stage)?))?;
        }
        let around = Around {
            stage,
            taken: &taken,
            feature: &own,
            ways: &[Vec3::ZERO],
            leaves: false,
        };
        let size = |r: usize| (!gone.contains(&r)).then(|| self.size(r));
        self.again(body, &size, &around)
    }

    fn fillet(&self, named: &BTreeSet<FaceId>, radius: f64) -> Result<Brep, Refusal> {
        let stage = "resize_fillet";
        if !self.plain(named).is_empty() {
            return Err(refused(stage, "a named face is no round"));
        }
        self.resized(named, radius, stage)
    }

    /// Give rounds or chamfers another size.
    fn resized(&self, named: &BTreeSet<FaceId>, size: f64, stage: &str) -> Result<Brep, Refusal> {
        let rounds = self.rounds.named(named, &self.meetings);
        let holds = |c: &usize| !self.rounds.corners[*c].0.is_disjoint(&rounds);
        let taken = (0..self.rounds.corners.len()).filter(holds).collect();
        let taken = self.rounds.with_dependents(taken);
        let around = Around {
            stage,
            taken: &taken,
            feature: &Names::new(),
            ways: &[Vec3::ZERO],
            leaves: false,
        };
        let new = |r: usize| {
            Some(if rounds.contains(&r) {
                size
            } else {
                self.size(r)
            })
        };
        self.again(self.without(&taken, stage)?, &new, &around)
    }

    fn chamfer(&self, asked: &BTreeSet<FaceId>, distance: f64) -> Result<Brep, Refusal> {
        let stage = "resize_chamfer";
        // A hole or a groove that a chamfer shares with a face beside it can come to other faces.
        // So it is taken off until the chamfer has its new size.
        let own = names_of(&self.body, asked);
        let (mut body, mut tools) = (self.body.clone(), Vec::new());
        loop {
            let meets = meetings(&body)?;
            let faces = find(&body, &own);
            // The chamfer can get as wide as the part.
            let out = |f: FaceId| normal(&body, f).unwrap_or(Vec3::ZERO) * reach(&body, Vec3::ZERO);
            let open = faces
                .iter()
                .map(|&f| shared(&body, &meets, &faces, f, out(f)));
            let mut open = open.flatten();
            let Some(feature) = open.find_map(|set| feature(&body, &meets, &set)) else {
                break;
            };
            let (healed, tool) = taken(&body, &feature, None, reach(&body, Vec3::ZERO), stage)?;
            body = healed;
            tools.push(tool);
        }
        let named = &find(&body, &own);
        let bevels = Self::new(body, Kind::Bevel, named)?;
        let is = |f: &FaceId| bevels.rounds.strips.contains_key(f);
        // One that went with the holes was none either.
        let whole = names_of(&bevels.body, named);
        let left = |f: &FaceId| !self.body.face(*f).names.is_disjoint(&whole);
        if !named.iter().all(is) || !asked.iter().all(left) {
            return Err(refused(stage, "a named face is no chamfer"));
        }
        let mut body = bevels.resized(named, distance, stage)?;
        for tool in tools.into_iter().rev() {
            body = tool.put(&body, Vec3::ZERO, stage)?;
        }
        Ok(body)
    }

    fn hole(&self, named: &BTreeSet<FaceId>, radius: f64) -> Result<Brep, Refusal> {
        let stage = "resize_hole";
        let wall = |f: &FaceId| matches!(self.body.face(*f).surface, Surface::Cylinder(_));
        if self.plain(named).len() < named.len() || !named.iter().all(wall) {
            let reason = "a named face is no cylinder of a hole or a boss";
            return Err(refused(stage, reason));
        }
        let taken = self.rounds.with_dependents(self.touching(named));
        let mut body = self.without(&taken, stage)?;
        let mut left = named.clone();
        let mut leaves = false;
        while let Some(first) = left.pop_first() {
            let Surface::Cylinder(one) = &self.body.face(first).surface else {
                continue;
            };
            let same = |f: &FaceId| match &self.body.face(*f).surface {
                Surface::Cylinder(other) => same_wall(one, other),
                _ => false,
            };
            let mut set: BTreeSet<FaceId> = left.iter().copied().filter(same).collect();
            left.retain(|f| !set.contains(f));
            set.insert(first);
            let (next, new) = resized_hole(&body, &names_of(&self.body, &set), radius, stage)?;
            body = next;
            leaves |= new;
        }
        let around = Around {
            stage,
            taken: &taken,
            feature: &names_of(&self.body, named),
            ways: &[Vec3::ZERO],
            leaves,
        };
        self.again(self::whole(Some(body))?, &|r| Some(self.size(r)), &around)
    }
}

/// Delete faces, and chamfers around several walls one by one.
fn bevels_or_all(body: &Brep, own: &Names, stage: &str) -> Result<Brep, Refusal> {
    let faces = find(body, own);
    let bevels = Before::new(body.clone(), Kind::Bevel, &faces)?;
    let mut body = body.clone();
    for piece in pieces(&faces, &bevels.meetings) {
        let names = piece
            .iter()
            .flat_map(|&f| bevels.body.face(f).names.clone())
            .collect();
        let is = |f: &FaceId| bevels.rounds.strips.contains_key(f);
        body = if piece.iter().all(is) && !bevels.closes_at_once(&piece) {
            bevels.squared(body, &piece, stage)?
        } else {
            delete(&body, &names, stage)?
        };
    }
    Ok(body)
}

/// Give the cylinder that these faces lie on another radius, and say whether it may have come to
/// other faces than before.
fn resized_hole(
    body: &Brep,
    own: &Names,
    radius: f64,
    stage: &str,
) -> Result<(Brep, bool), Refusal> {
    let faces = find(body, own);
    let meetings = meetings(body)?;
    let Some(&first) = faces.first() else {
        return Ok((body.clone(), false));
    };
    let Surface::Cylinder(wall) = &body.face(first).surface else {
        return Ok((body.clone(), false));
    };
    let more = radius - wall.radius;
    if more == 0.0 {
        return Ok((body.clone(), false));
    }
    let boss = bulges(body, first);
    if clear(body, &meetings, &faces, wall.frame.z, more.abs())? {
        let by = if boss { more } else { -more };
        let body = offset(body, faces.iter().map(|&f| (f, by)), stage)?;
        return Ok((body, false));
    }
    // The floor of a blind hole and the top of a boss belong to what the cylinder encloses.
    let turn = if boss { Turn::Convex } else { Turn::Concave };
    let mut all = faces.clone();
    for m in &meetings {
        let Some(other) = faces.iter().find_map(|&f| m.across(f)) else {
            continue;
        };
        let floor = m.turn == turn && normal(body, other).is_some();
        // A cone at an end that lies all within the wider hole is gone with it.
        let cone = matches!(body.face(other).surface, Surface::Cone(_));
        let within = |m: &&Meeting| {
            let at = wall.frame.to_local(m.middle);
            m.across(other).is_none() || at.x.hypot(at.y) <= radius + SAME
        };
        if floor || cone && meetings.iter().all(|m| within(&m)) {
            all.insert(other);
        }
    }
    let feature = Feature {
        faces: all,
        boss,
        beside: BTreeSet::new(),
    };
    let reach = reach(body, Vec3::ZERO) + 2.0 * radius;
    let (healed, mut tool) = taken(body, &feature, Some(radius), reach, stage)?;
    if !boss && more > 0.0 {
        // At its own height, a wider hole goes on behind another one that it runs into.
        let axis = wall.frame.z;
        let (low, high) = measure::extent(&tool.piece, axis);
        let from = axis * (low - wall.frame.origin.dot(axis));
        let start = wall.frame.translated(from);
        tool.piece =
            primitive::cylinder(&start, radius, high - low, "tool").map_err(kernel(stage))?;
    }
    Ok((tool.put(&healed, Vec3::ZERO, stage)?, true))
}

/// Whether a cylinder ends in flat faces or cones all around, and has at least the room `more` to
/// everything else. Springrep can then make it wider or narrower itself.
fn clear(
    body: &Brep,
    meetings: &[Meeting],
    faces: &BTreeSet<FaceId>,
    axis: Vec3,
    more: f64,
) -> Result<bool, Refusal> {
    let mut beside = BTreeSet::new();
    let mut rim = BTreeSet::new();
    let mut slant: f64 = 1.0;
    for m in meetings {
        let Some(other) = faces.iter().find_map(|&f| m.across(f)) else {
            continue;
        };
        let edge = body.edge(m.edge);
        let round = matches!(edge.curve, Some(Curve::Circle(_) | Curve::Ellipse(_)));
        let whole = edge.range.1 - edge.range.0 >= TAU - SAME;
        let surface = &body.face(other).surface;
        let straight = matches!(surface, Surface::Plane(_) | Surface::Cone(_));
        if !(round && whole && straight) {
            return Ok(false);
        }
        let n = outward(body, other, m.middle);
        slant = slant.max(1.0 / n.dot(axis).abs().max(ANGULAR));
        beside.insert(other);
        rim.insert(m.edge);
    }
    let known = |f: &FaceId| faces.contains(f) || beside.contains(f);
    let mut others = Selection::faces(body.face_ids().filter(|f| !known(f)));
    others.edges = meetings
        .iter()
        .filter(|m| !rim.contains(&m.edge) && m.faces.iter().any(|f| beside.contains(f)))
        .map(|m| m.edge)
        .collect();
    if others.faces.is_empty() && others.edges.is_empty() {
        return Ok(true);
    }
    let own = Selection::faces(faces.iter().copied());
    let gap = closest(body, &own, body, &others).map_err(kernel("select"))?;
    Ok(gap.distance > more * slant + SAME)
}

/// Carry out an edit.
pub fn edited(body: Option<Brep>, edit: Edit, faces: &[FaceSelector]) -> Result<Brep, Refusal> {
    let mut body = whole(body)?;
    for face in body.face_ids().collect::<Vec<_>>() {
        body.set_face_names(face, BTreeSet::from([called(face)]));
    }
    let stage = edit.stage();
    let named = chosen_faces(&body, faces)?;
    if named.is_empty() {
        return Err(refused("select", "no face is named"));
    }
    if let Edit::Hole(size) | Edit::Fillet(size) | Edit::Chamfer(size) = edit
        && size <= 0.0
    {
        return Err(refused(stage, "the size is not above zero"));
    }
    if matches!(edit, Edit::Move(by) if vector(by).norm() <= 0.0) {
        return Err(refused(stage, "the faces move nowhere"));
    }
    if matches!(edit, Edit::Move(by) if vector(by).norm() > FAR) {
        return Err(refused(stage, "the faces move by more than a kilometre"));
    }
    let before = Before::new(body, Kind::Round, &named)?;
    let result = match edit {
        Edit::Move(by) => before.moved(&named, vector(by))?,
        Edit::Delete => before.deleted(&named)?,
        Edit::Hole(radius) => before.hole(&named, radius)?,
        Edit::Fillet(radius) => before.fillet(&named, radius)?,
        Edit::Chamfer(distance) => before.chamfer(&named, distance)?,
    };
    if result.face_count() == 0 {
        return Err(kernel(stage)("nothing is left"));
    }
    whole(Some(result))
}
