//! Paths and sections: what the sweeps and lofts of version 3 of the history
//! are made of, whether they have a definite meaning, and how far they reach.
//! `docs/protocol.md` defines both.

use std::f64::consts::TAU;

use serde::{Deserialize, Serialize};

use crate::geom::{Aabb, Motion, P3, add, cross, dot, norm, scale, sub};
use crate::history::{
    AXIS_TOLERANCE, Axis, Frame, Loop, Profile, Segment, SketchProfile, UNIT_TOLERANCE,
    away_from_axis, finite, turn_bounds, unit, wrap,
};

/// The sharpest corner of a path: it turns back by no more than this.
const SHARPEST: f64 = 170.0 / 360.0 * TAU;

/// One piece of the path of a sweep.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case", tag = "type")]
pub enum PathSegment {
    /// A straight line.
    Line {
        /// Where it starts.
        start: P3,
        /// Where it ends.
        end: P3,
    },
    /// Part of a circle, from `start` to `end` about the axis, right-handed.
    Arc {
        /// Where it starts.
        start: P3,
        /// Where it ends.
        end: P3,
        /// The centre of the circle.
        center: P3,
        /// The axis (unit).
        normal: P3,
    },
}

/// One section of a loft.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(untagged)]
pub enum Section {
    /// A profile.
    Placed(SketchProfile),
    /// A point, for the first or the last section.
    Point {
        /// The point.
        point: P3,
    },
}

/// A vector with length one.
fn direction(v: P3) -> P3 {
    scale(v, 1.0 / norm(v))
}

impl PathSegment {
    const fn start(&self) -> P3 {
        let (Self::Line { start, .. } | Self::Arc { start, .. }) = self;
        *start
    }

    const fn end(&self) -> P3 {
        let (Self::Line { end, .. } | Self::Arc { end, .. }) = self;
        *end
    }

    /// The direction of travel at both ends.
    fn tangents(&self) -> (P3, P3) {
        match *self {
            Self::Line { start, end } => {
                let along = direction(sub(end, start));
                (along, along)
            }
            Self::Arc {
                start,
                end,
                center,
                normal,
            } => {
                let at = |p| cross(normal, direction(sub(p, center)));
                (at(start), at(end))
            }
        }
    }

    /// What it does to a profile that it carries along.
    fn motion(&self) -> Motion {
        match *self {
            Self::Line { start, end } => Motion::translation(sub(end, start)),
            Self::Arc { center, normal, .. } => Motion::rotation(center, normal, self.turn()),
        }
    }

    /// The angle of an arc.
    fn turn(&self) -> f64 {
        let Self::Arc {
            start,
            end,
            center,
            normal,
        } = *self
        else {
            return 0.0;
        };
        let (a, b) = (sub(start, center), sub(end, center));
        wrap(dot(cross(a, b), normal).atan2(dot(a, b)))
    }

    /// Whether it is a line or an arc at all.
    fn check(&self) -> Result<(), String> {
        finite(&self.start())?;
        finite(&self.end())?;
        if norm(sub(self.end(), self.start())) <= AXIS_TOLERANCE {
            return Err("a piece of the path ends where it starts".to_owned());
        }
        if let Self::Arc {
            start,
            end,
            center,
            normal,
        } = *self
        {
            finite(&center)?;
            unit(normal)?;
            let (a, b) = (sub(start, center), sub(end, center));
            let off = [dot(a, normal), dot(b, normal), norm(a) - norm(b)];
            if norm(a) <= AXIS_TOLERANCE || off.iter().any(|d| d.abs() > AXIS_TOLERANCE) {
                return Err("the ends of an arc are not on one circle".to_owned());
            }
        }
        Ok(())
    }

    /// The same piece somewhere else.
    pub(crate) fn moved(&self, by: &Motion) -> Self {
        let (start, end) = (by.point(self.start()), by.point(self.end()));
        match *self {
            Self::Line { .. } => Self::Line { start, end },
            // Mirrored, a right-handed turn is one about the opposite direction.
            Self::Arc { center, normal, .. } => Self::Arc {
                start,
                end,
                center: by.point(center),
                normal: scale(by.vector(normal), if by.reflects() { -1.0 } else { 1.0 }),
            },
        }
    }
}

/// The angle between two unit vectors.
fn between(a: P3, b: P3) -> f64 {
    norm(cross(a, b)).atan2(dot(a, b))
}

/// The frame somewhere else, not reflected.
fn carried(frame: &Frame, by: &Motion) -> Frame {
    Frame {
        origin: by.point(frame.origin),
        x: by.vector(frame.x),
        y: by.vector(frame.y),
        z: by.vector(frame.z),
    }
}

/// How far the outline reaches along a vector, least and most.
fn reach(placed: &SketchProfile, along: P3) -> (f64, f64) {
    let f = &placed.frame;
    let base = dot(f.origin, along);
    let flat = [dot(f.x, along), dot(f.y, along)];
    let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
    for segment in &placed.profile.outer.segments {
        let (a, b) = segment.support(flat);
        lo = lo.min(a);
        hi = hi.max(b);
    }
    (base + lo, base + hi)
}

fn check_frame(frame: &Frame) -> Result<(), String> {
    finite(&frame.origin)?;
    for axis in [frame.x, frame.y, frame.z] {
        unit(axis)?;
    }
    let off = sub(cross(frame.x, frame.y), frame.z);
    if norm(off) > 3.0 * UNIT_TOLERANCE {
        return Err("the axes of a sketch frame are not square and right-handed".to_owned());
    }
    Ok(())
}

/// A path with the corners between its pieces.
struct Path<'a> {
    pieces: &'a [PathSegment],
    /// Across the joint before each piece, and across the end: the normal of the plane that
    /// halves the corner. It is the direction of travel where there is none.
    joints: Vec<P3>,
}

impl<'a> Path<'a> {
    fn new(pieces: &'a [PathSegment]) -> Result<Self, String> {
        let (Some(first), Some(last)) = (pieces.first(), pieces.last()) else {
            return Err("the path is empty".to_owned());
        };
        pieces.iter().try_for_each(PathSegment::check)?;
        let mut joints = Vec::with_capacity(pieces.len() + 1);
        joints.push(first.tangents().0);
        for pair in pieces.windows(2) {
            joints.push(Self::joint(&pair[0], &pair[1])?);
        }
        joints.push(last.tangents().1);
        #[allow(clippy::float_cmp)] // Exactly, as in a sketch.
        if first.start() == last.end() {
            let across = Self::joint(last, first)?;
            joints[0] = across;
            joints[pieces.len()] = across;
            Self::flat(pieces)?;
        }
        Ok(Self { pieces, joints })
    }

    /// The plane between two pieces.
    fn joint(before: &PathSegment, after: &PathSegment) -> Result<P3, String> {
        #[allow(clippy::float_cmp)] // Exactly, as in a sketch.
        if before.end() != after.start() {
            return Err("the path has a gap".to_owned());
        }
        let (into, out) = (before.tangents().1, after.tangents().0);
        let turn = between(into, out);
        if turn <= UNIT_TOLERANCE {
            return Ok(out);
        }
        let lines = [before, after].map(|s| matches!(s, PathSegment::Line { .. }));
        if lines != [true, true] {
            return Err("the path has a corner at an arc".to_owned());
        }
        if turn > SHARPEST {
            return Err("the path turns back".to_owned());
        }
        Ok(direction(add(into, out)))
    }

    /// A profile that goes around a closed path comes back as it left only in a plane.
    fn flat(pieces: &[PathSegment]) -> Result<(), String> {
        let start = pieces[0].start();
        let mut normal = [0.0; 3];
        for piece in pieces {
            let across = match *piece {
                PathSegment::Arc { normal, .. } => normal,
                PathSegment::Line { start: a, end: b } => cross(sub(a, start), sub(b, start)),
            };
            if norm(across) > norm(normal) {
                normal = across;
            }
        }
        if norm(normal) == 0.0 {
            return Err("the path turns back".to_owned());
        }
        let normal = direction(normal);
        for piece in pieces {
            let mut off = dot(sub(piece.end(), start), normal).abs();
            if let PathSegment::Arc { normal: n, .. } = piece {
                off = off.max(norm(cross(*n, normal)));
            }
            if off > AXIS_TOLERANCE {
                return Err("a closed path does not lie in a plane".to_owned());
            }
        }
        Ok(())
    }

    /// The profile where each piece starts, with the direction of travel there.
    fn stations<'b>(
        &'b self,
        placed: &'b SketchProfile,
    ) -> impl Iterator<Item = (&'b PathSegment, SketchProfile)> {
        let mut frame = placed.frame;
        self.pieces.iter().enumerate().map(move |(i, piece)| {
            if i > 0 {
                let before = &self.pieces[i - 1];
                frame = carried(&frame, &before.motion());
                let (into, out) = (before.tangents().1, piece.tangents().0);
                let turn = between(into, out);
                if turn > UNIT_TOLERANCE {
                    let about = direction(cross(into, out));
                    frame = carried(&frame, &Motion::rotation(piece.start(), about, turn));
                }
            }
            let there = SketchProfile {
                frame,
                profile: placed.profile.clone(),
            };
            (piece, there)
        })
    }
}

/// Whether profiles can be swept along a path.
pub(crate) fn check_sweep(
    profiles: &[SketchProfile],
    pieces: &[PathSegment],
) -> Result<(), String> {
    let path = Path::new(pieces)?;
    if profiles.is_empty() {
        return Err("no profile is swept".to_owned());
    }
    let (start, leaves) = (pieces[0].start(), pieces[0].tangents().0);
    for placed in profiles {
        check_frame(&placed.frame)?;
        let z = placed.frame.z;
        if dot(sub(start, placed.frame.origin), z).abs() > AXIS_TOLERANCE {
            return Err("the path does not start in the plane of the profile".to_owned());
        }
        if norm(sub(leaves, z)) > UNIT_TOLERANCE {
            return Err("the path does not leave the profile along its normal".to_owned());
        }
        for (i, (piece, there)) in path.stations(placed).enumerate() {
            match *piece {
                PathSegment::Arc { center, normal, .. } => {
                    let axis = Axis {
                        origin: center,
                        direction: normal,
                    };
                    away_from_axis(&there, &axis)?;
                }
                PathSegment::Line { start, end } => {
                    // Along the line, both ends are planes over the profile.
                    let along = direction(sub(end, start));
                    let lean = |n: P3| scale(n, 1.0 / dot(n, along));
                    let short = sub(lean(path.joints[i]), lean(path.joints[i + 1]));
                    let least = reach(&there, short).0 - dot(start, short);
                    if norm(sub(end, start)) + least <= AXIS_TOLERANCE {
                        return Err("a line of the path is too short for its corners".to_owned());
                    }
                }
            }
        }
    }
    Ok(())
}

/// The box of one swept profile, exact. `None` when it cannot be swept.
#[must_use]
pub fn sweep_bounds(placed: &SketchProfile, pieces: &[PathSegment]) -> Option<Aabb> {
    let path = Path::new(pieces).ok()?;
    let mut out = Aabb::empty();
    for (i, (piece, there)) in path.stations(placed).enumerate() {
        match *piece {
            PathSegment::Arc { center, normal, .. } => {
                let axis = Axis {
                    origin: center,
                    direction: normal,
                };
                out = out.union(&turn_bounds(&there, &axis, 0.0, piece.turn())?);
            }
            PathSegment::Line { start, end } => {
                let along = direction(sub(end, start));
                for (at, across) in [(start, path.joints[i]), (end, path.joints[i + 1])] {
                    for k in 0..3 {
                        // The profile slides along the line until it is in the plane.
                        let slide = scale(across, along[k] / dot(across, along));
                        let mut axis = [0.0; 3];
                        axis[k] = 1.0;
                        let (lo, hi) = reach(&there, sub(axis, slide));
                        let base = dot(at, slide);
                        out.min[k] = out.min[k].min(base + lo);
                        out.max[k] = out.max[k].max(base + hi);
                    }
                }
            }
        }
    }
    Some(out)
}

/// Whether two segments of neighbouring sections can match.
fn alike(a: &Segment, b: &Segment) -> bool {
    match (a, b) {
        (Segment::Line { .. }, Segment::Line { .. }) => true,
        (Segment::Arc { ccw, .. }, Segment::Arc { ccw: other, .. })
        | (Segment::Circle { ccw, .. }, Segment::Circle { ccw: other, .. }) => {
            ccw == other && (a.sweep() - b.sweep()).abs() <= UNIT_TOLERANCE
        }
        _ => false,
    }
}

fn check_match(a: &Profile, b: &Profile) -> Result<(), String> {
    if a.holes.len() != b.holes.len() {
        return Err("two sections have different numbers of holes".to_owned());
    }
    let loops =
        |p: &Profile| -> Vec<Loop> { std::iter::once(&p.outer).chain(&p.holes).cloned().collect() };
    for (one, other) in loops(a).iter().zip(&loops(b)) {
        if one.segments.len() != other.segments.len() {
            return Err("two sections have different numbers of segments".to_owned());
        }
        let mut pairs = one.segments.iter().zip(&other.segments);
        if !pairs.all(|(s, t)| alike(s, t)) {
            return Err("two segments of different kinds or angles match".to_owned());
        }
    }
    Ok(())
}

impl Section {
    /// How far it reaches along a vector, least and most.
    fn reach(&self, along: P3) -> (f64, f64) {
        match self {
            Self::Placed(placed) => reach(placed, along),
            Self::Point { point } => (dot(*point, along), dot(*point, along)),
        }
    }

    /// The same section somewhere else. It still looks along the loft.
    pub(crate) fn moved(&self, by: &Motion) -> Self {
        match self {
            Self::Placed(placed) => Self::Placed(placed_along(placed, by)),
            Self::Point { point } => Self::Point {
                point: by.point(*point),
            },
        }
    }
}

/// Whether sections can be joined in their order.
pub(crate) fn check_loft(sections: &[Section]) -> Result<(), String> {
    if sections.len() < 2 {
        return Err("a loft has two sections or more".to_owned());
    }
    for (i, section) in sections.iter().enumerate() {
        match section {
            Section::Placed(placed) => check_frame(&placed.frame)?,
            Section::Point { point } => {
                finite(point)?;
                if i > 0 && i + 1 < sections.len() {
                    return Err("a point is between two sections".to_owned());
                }
            }
        }
    }
    for pair in sections.windows(2) {
        // Each is wholly on its side of the plane of the other.
        let behind = |a: &Section, placed: &SketchProfile| {
            let (z, origin) = (placed.frame.z, placed.frame.origin);
            a.reach(z).1 < dot(origin, z) - AXIS_TOLERANCE
        };
        let before = |b: &Section, placed: &SketchProfile| {
            let (z, origin) = (placed.frame.z, placed.frame.origin);
            b.reach(z).0 > dot(origin, z) + AXIS_TOLERANCE
        };
        let apart = match (&pair[0], &pair[1]) {
            (Section::Point { .. }, Section::Point { .. }) => {
                return Err("two points are no loft".to_owned());
            }
            (Section::Placed(a), Section::Placed(b)) => {
                check_match(&a.profile, &b.profile)?;
                before(&pair[1], a) && behind(&pair[0], b)
            }
            (Section::Placed(a), Section::Point { .. }) => {
                no_holes(a)?;
                before(&pair[1], a)
            }
            (Section::Point { .. }, Section::Placed(b)) => {
                no_holes(b)?;
                behind(&pair[0], b)
            }
        };
        if !apart {
            return Err("a section is not wholly in front of the one before it".to_owned());
        }
    }
    Ok(())
}

fn no_holes(placed: &SketchProfile) -> Result<(), String> {
    if placed.profile.holes.is_empty() {
        Ok(())
    } else {
        Err("a section with holes goes to a point".to_owned())
    }
}

/// The box of a loft, exact: its sides are straight from section to section.
#[must_use]
pub fn loft_bounds(sections: &[Section]) -> Aabb {
    let mut out = Aabb::empty();
    for section in sections {
        for k in 0..3 {
            let mut axis = [0.0; 3];
            axis[k] = 1.0;
            let (lo, hi) = section.reach(axis);
            out.min[k] = out.min[k].min(lo);
            out.max[k] = out.max[k].max(hi);
        }
    }
    out
}

/// A profile somewhere else, that still looks along its `z`. A reflected one is drawn the other way
/// round in a frame whose `x` is turned over.
pub(crate) fn placed_along(placed: &SketchProfile, by: &Motion) -> SketchProfile {
    let mut frame = carried(&placed.frame, by);
    let mut profile = placed.profile.clone();
    if by.reflects() {
        frame.x = scale(frame.x, -1.0);
        profile = profile.mirrored();
    }
    SketchProfile { frame, profile }
}

#[cfg(test)]
#[allow(clippy::unwrap_used)]
mod tests {
    use super::*;
    use crate::history::{FORMAT_3, Feature, History, Operation, history_bounds};

    const FLAT: Frame = Frame {
        origin: [0.0; 3],
        x: [1.0, 0.0, 0.0],
        y: [0.0, 1.0, 0.0],
        z: [0.0, 0.0, 1.0],
    };

    fn polygon(corners: &[[f64; 2]]) -> Profile {
        let next = corners.iter().cycle().skip(1);
        let segments = corners.iter().zip(next);
        Profile {
            outer: Loop {
                segments: segments
                    .map(|(&start, &end)| Segment::Line { start, end })
                    .collect(),
            },
            holes: Vec::new(),
        }
    }

    /// A rectangle that lies to no side of the origin alike.
    fn oblong(origin: P3) -> SketchProfile {
        SketchProfile {
            frame: Frame { origin, ..FLAT },
            profile: polygon(&[[-2.0, -1.0], [1.0, -1.0], [1.0, 3.0], [-2.0, 3.0]]),
        }
    }

    fn disc(radius: f64, z: f64) -> SketchProfile {
        let mut out = oblong([0.0, 0.0, z]);
        out.profile.outer.segments = vec![Segment::Circle {
            center: [0.0; 2],
            radius,
            ccw: true,
        }];
        out
    }

    fn chain(points: &[P3]) -> Vec<PathSegment> {
        let pairs = points.windows(2);
        pairs
            .map(|p| PathSegment::Line {
                start: p[0],
                end: p[1],
            })
            .collect()
    }

    /// Up, towards `x` and then towards `y`, so in no plane.
    fn bent() -> Vec<PathSegment> {
        let text = r#"[
            {"type":"line","start":[0,0,0],"end":[0,0,10]},
            {"type":"arc","start":[0,0,10],"end":[5,0,15],"center":[5,0,10],"normal":[0,1,0]},
            {"type":"line","start":[5,0,15],"end":[15,0,15]},
            {"type":"arc","start":[15,0,15],"end":[20,5,15],"center":[15,5,15],"normal":[0,0,1]},
            {"type":"line","start":[20,5,15],"end":[20,15,15]}]"#;
        serde_json::from_str(text).unwrap()
    }

    fn near(a: &Aabb, min: P3, max: P3) {
        assert!(
            a.max_bound_difference(&Aabb { min, max }) < 1e-12,
            "{a:?} is not {min:?} to {max:?}"
        );
    }

    fn history(features: Vec<Feature>) -> History {
        History {
            format: FORMAT_3.to_owned(),
            id: "t".to_owned(),
            features,
        }
    }

    fn sweep(profiles: Vec<SketchProfile>, path: Vec<PathSegment>) -> Feature {
        Feature::Sweep {
            name: "s".to_owned(),
            profiles,
            operation: Operation::New,
            path,
        }
    }

    fn loft(sections: Vec<Section>) -> Feature {
        Feature::Loft {
            name: "l".to_owned(),
            sections,
            operation: Operation::New,
        }
    }

    #[test]
    fn a_sweep_has_an_exact_box() {
        near(
            &sweep_bounds(&disc(1.0, 0.0), &bent()).unwrap(),
            [-1.0, -1.0, 0.0],
            [21.0, 15.0, 16.0],
        );
        let round = sweep_bounds(&oblong([0.0; 3]), &bent()).unwrap();
        near(&round, [-2.0, -1.0, 0.0], [21.0, 15.0, 17.0]);
        // Corners reach as far as the bends that would be around them.
        let corners = [
            [0.0; 3],
            [0.0, 0.0, 15.0],
            [20.0, 0.0, 15.0],
            [20.0, 15.0, 15.0],
        ];
        let sharp = sweep_bounds(&oblong([0.0; 3]), &chain(&corners)).unwrap();
        near(&sharp, [-2.0, -1.0, 0.0], [21.0, 15.0, 17.0]);
        // A corner of 45°.
        let shallow = chain(&[[0.0; 3], [0.0, 0.0, 10.0], [10.0, 0.0, 20.0]]);
        let tip = 20.0 + std::f64::consts::SQRT_2;
        let out = sweep_bounds(&oblong([0.0; 3]), &shallow).unwrap();
        near(
            &out,
            [-2.0, -1.0, 0.0],
            [10.0 + std::f64::consts::FRAC_1_SQRT_2, 3.0, tip],
        );
        // A frame of a picture, from a corner of it and from the middle of a side.
        let upright = |origin: P3| SketchProfile {
            frame: Frame {
                origin,
                x: [0.0, 1.0, 0.0],
                y: [0.0, 0.0, 1.0],
                z: [1.0, 0.0, 0.0],
            },
            ..oblong(origin)
        };
        let ring = [
            [0.0; 3],
            [30.0, 0.0, 0.0],
            [30.0, 20.0, 0.0],
            [0.0, 20.0, 0.0],
        ];
        let mut from_corner = ring.to_vec();
        from_corner.push(ring[0]);
        let middle = [15.0, 0.0, 0.0];
        let from_middle = [middle, ring[1], ring[2], ring[3], ring[0], middle];
        for (origin, points) in [([0.0; 3], &from_corner[..]), (middle, &from_middle)] {
            let part = sweep(vec![upright(origin)], chain(points));
            let part = history(vec![part]);
            assert_eq!(part.check(), Ok(()));
            let bounds = history_bounds(&part).unwrap();
            near(&bounds.bbox, [-2.0, -2.0, -1.0], [32.0, 22.0, 3.0]);
            assert!(bounds.exact && !bounds.edits && !bounds.blends);
        }
    }

    #[test]
    fn a_path_without_a_definite_meaning_is_rejected() {
        let good = |path: &[PathSegment]| check_sweep(&[oblong([0.0; 3])], path);
        assert_eq!(good(&bent()), Ok(()));
        let bad = |path: &[PathSegment], why: &str| {
            let found = good(path).unwrap_err();
            assert!(found.contains(why), "{found} is not {why}");
        };
        bad(&[], "empty");
        // The middle line needs one more than the profile takes at both corners.
        let zigzag = |x: f64| chain(&[[0.0; 3], [0.0, 0.0, 15.0], [x, 0.0, 15.0], [x, 15.0, 15.0]]);
        assert_eq!(good(&zigzag(4.000_001)), Ok(()));
        bad(&zigzag(4.0), "too short");
        bad(&chain(&[[0.0; 3], [0.0; 3]]), "ends where it starts");
        bad(&chain(&[[0.0; 3], [0.0, 0.0, f64::NAN]]), "finite");
        bad(&chain(&[[0.0; 3], [1.0, 0.0, 9.0]]), "along its normal");
        bad(
            &chain(&[[0.0, 0.0, 1.0], [0.0, 0.0, 9.0]]),
            "does not start",
        );
        let back = |degrees: f64| {
            let (sin, cos) = degrees.to_radians().sin_cos();
            chain(&[
                [0.0; 3],
                [0.0, 0.0, 99.0],
                [99.0 * sin, 0.0, 99.0 * (1.0 + cos)],
            ])
        };
        assert_eq!(good(&back(169.9)), Ok(()));
        bad(&back(170.1), "turns back");
        bad(&back(180.0), "turns back");
        let mut gap = bent();
        gap.remove(1);
        bad(&gap, "gap");
        let change = |change: &dyn Fn(&mut P3, &mut P3, &mut P3, &mut P3)| {
            let mut path = bent();
            let PathSegment::Arc {
                start,
                end,
                center,
                normal,
            } = &mut path[1]
            else {
                unreachable!()
            };
            change(start, end, center, normal);
            path.truncate(2);
            path
        };
        assert_eq!(good(&change(&|_, _, _, _| {})), Ok(()));
        bad(&change(&|_, end, _, _| end[2] = 15.1), "one circle");
        bad(&change(&|_, end, _, _| end[1] = 0.1), "one circle");
        bad(&change(&|_, _, _, n| *n = [0.0, 2.0, 0.0]), "unit");
        // The other way round the circle it would start downwards.
        bad(
            &change(&|_, _, _, n| *n = [0.0, -1.0, 0.0]),
            "corner at an arc",
        );
        // The profile reaches one to that side.
        let close = |r: f64| {
            change(&|_, end, center, _| {
                *end = [r, 0.0, 10.0 + r];
                *center = [r, 0.0, 10.0];
            })
        };
        assert_eq!(good(&close(1.1)), Ok(()));
        bad(&close(0.9), "crosses the axis");
        // Around a loop in space the profile would not come back as it left.
        let around = [
            [0.0; 3],
            [0.0, 0.0, 30.0],
            [30.0, 0.0, 30.0],
            [30.0, 30.0, 30.0],
            [0.0, 30.0, 0.0],
            [0.0; 3],
        ];
        bad(&chain(&around), "in a plane");
        assert!(
            check_sweep(&[], &bent())
                .unwrap_err()
                .contains("no profile")
        );
        let mut skew = oblong([0.0; 3]);
        skew.frame.y = [0.0, -1.0, 0.0];
        assert!(
            check_sweep(&[skew], &bent())
                .unwrap_err()
                .contains("right-handed")
        );
    }

    #[test]
    fn sections_without_a_definite_meaning_are_rejected() {
        let at = |z: f64| Section::Placed(oblong([0.0, 0.0, z]));
        let round = |r: f64, z: f64| Section::Placed(disc(r, z));
        let tip = |z: f64| Section::Point {
            point: [9.0, 0.0, z],
        };
        let part = history(vec![loft(vec![tip(-5.0), at(0.0), at(4.0), tip(6.0)])]);
        assert_eq!(part.check(), Ok(()));
        let bounds = history_bounds(&part).unwrap();
        near(&bounds.bbox, [-2.0, -1.0, -5.0], [9.0, 3.0, 6.0]);
        assert!(bounds.exact);
        assert_eq!(check_loft(&[round(1.0, 0.0), round(3.0, 1.0)]), Ok(()));
        let bad = |sections: &[Section], why: &str| {
            let found = check_loft(sections).unwrap_err();
            assert!(found.contains(why), "{found} is not {why}");
        };
        bad(&[at(0.0)], "two sections");
        bad(&[tip(0.0), tip(1.0)], "two points");
        bad(&[at(0.0), tip(1.0), at(2.0)], "between");
        bad(&[at(0.0), at(0.0)], "in front");
        bad(&[at(1.0), at(0.0)], "in front");
        bad(&[at(0.0), tip(-1.0)], "in front");
        bad(&[at(0.0), round(1.0, 1.0)], "numbers of segments");
        // Turned by a third of a turn, the second one reaches through the plane of the first.
        let mut leaning = oblong([0.0, 0.0, 1.0]);
        let (sin, cos) = (std::f64::consts::TAU / 6.0).sin_cos();
        leaning.frame.y = [0.0, cos, sin];
        leaning.frame.z = [0.0, -sin, cos];
        bad(&[at(0.0), Section::Placed(leaning.clone())], "in front");
        leaning.frame.origin[2] = 9.0;
        assert_eq!(check_loft(&[at(0.0), Section::Placed(leaning)]), Ok(()));
        let holed = |z: f64| {
            let mut out = oblong([0.0, 0.0, z]);
            let hole = disc(0.5, 0.0).profile.outer.reversed();
            out.profile.holes.push(hole);
            Section::Placed(out)
        };
        assert_eq!(check_loft(&[holed(0.0), holed(1.0)]), Ok(()));
        bad(&[holed(0.0), at(1.0)], "numbers of holes");
        bad(&[holed(0.0), tip(1.0)], "with holes goes to a point");
        // Half a disc, with an arc of another angle, one that turns the other way, and a line.
        let half = |angle: f64, ccw: bool, z: f64| {
            let (sin, cos) = angle.sin_cos();
            let (start, end) = ([2.0, 0.0], [2.0 * cos, 2.0 * sin]);
            let mut out = disc(1.0, z);
            let arc = Segment::Arc {
                start: if ccw { start } else { end },
                end: if ccw { end } else { start },
                center: [0.0; 2],
                radius: 2.0,
                ccw,
            };
            let line = Segment::Line {
                start: arc.end(),
                end: arc.start(),
            };
            out.profile.outer.segments = vec![arc, line];
            Section::Placed(out)
        };
        assert_eq!(
            check_loft(&[half(3.0, true, 0.0), half(3.0, true, 1.0)]),
            Ok(())
        );
        for other in [
            half(2.9, true, 1.0),
            half(3.0, false, 1.0),
            Section::Placed(SketchProfile {
                profile: polygon(&[[0.0, 0.0], [1.0, 0.0]]),
                ..disc(1.0, 1.0)
            }),
        ] {
            bad(&[half(3.0, true, 0.0), other], "kinds or angles");
        }
    }

    #[test]
    fn a_reflected_sweep_or_loft_is_the_reflection() {
        let mut upper = oblong([1.0, 2.0, 9.0]);
        upper.profile = polygon(&[[-1.0, -1.0], [4.0, -1.0], [2.0, 3.0], [-2.0, 2.0]]);
        let sections = vec![Section::Placed(oblong([0.0; 3])), Section::Placed(upper)];
        let features = [sweep(vec![oblong([0.0; 3])], bent()), loft(sections)];
        for k in 0..3 {
            let mut normal = [0.0; 3];
            normal[k] = 1.0;
            let over = Motion::reflection([7.0, -2.0, 1.0], normal);
            for feature in &features {
                let before = history_bounds(&history(vec![feature.clone()])).unwrap();
                let moved = history(vec![feature.moved(&over).unwrap()]);
                assert_eq!(moved.check(), Ok(()));
                let (a, b) = (over.point(before.bbox.min), over.point(before.bbox.max));
                let low = std::array::from_fn(|i| a[i].min(b[i]));
                let high = std::array::from_fn(|i| a[i].max(b[i]));
                near(&history_bounds(&moved).unwrap().bbox, low, high);
                // And back again.
                let again = moved.features[0].moved(&over).unwrap();
                let again = history_bounds(&history(vec![again])).unwrap();
                near(&again.bbox, before.bbox.min, before.bbox.max);
            }
        }
    }
}
