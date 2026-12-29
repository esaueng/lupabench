//! The neutral replay format: a part's modelling history in a form any
//! kernel can replay, independent of the dataset it came from.
//!
//! A [`History`] is a list of features in replay order. Version 1 has one
//! feature kind, a sketch-profile extrusion combined with the bodies built
//! so far by one boolean; version 2 adds revolutions, fillets and chamfers, and
//! version 3 patterns, mirrors, shells, extrusions up to a face, sweeps, lofts, unequal chamfers,
//! drafts and edits of a finished body by its faces. Neither changes anything else. Every length is in millimetres, every angle in radians. Sketch geometry is two-dimensional in its sketch frame; a
//! profile's loops are closed, chained (each segment starts exactly where the
//! previous one ends), the outer loop counter-clockwise and every hole
//! clockwise about the frame's `z` axis. `docs/protocol.md` specifies the JSON
//! form.

use serde::{Deserialize, Serialize};

use crate::geom::{Aabb, Motion, P3, add, cross, dot, norm, scale, sub};
use crate::shapes::{
    PathSegment, Section, check_loft, check_sweep, loft_bounds, placed_along, sweep_bounds,
};

/// Format tag of version 1: extrusions only.
pub const FORMAT: &str = "lupabench.history/1";

/// Format tag of version 2, which adds [`Feature::Revolve`],
/// [`Feature::Fillet`] and [`Feature::Chamfer`]. Writers use the lowest
/// version that expresses the part, so an extrusion-only part stays version 1.
pub const FORMAT_2: &str = "lupabench.history/2";

/// Format tag of version 3, which adds [`Feature::LinearPattern`],
/// [`Feature::CircularPattern`], [`Feature::Mirror`], [`Feature::Shell`],
/// [`Feature::ExtrudeToFace`], [`Feature::Sweep`], [`Feature::Loft`],
/// [`Feature::UnequalChamfer`] and [`Feature::Draft`], and the edits [`Feature::MoveFaces`], [`Feature::DeleteFaces`],
/// [`Feature::ResizeHole`], [`Feature::ResizeFillet`] and
/// [`Feature::ResizeChamfer`].
pub const FORMAT_3: &str = "lupabench.history/3";

/// How many copies of features a history may make.
const COPIES: usize = 10_000;

/// How far a direction may be from unit length or from its plane. Steps this close to parallel
/// count as parallel, and copies this close to a whole turn as one.
pub(crate) const UNIT_TOLERANCE: f64 = 1e-9;

/// How far (mm) an axis may leave its sketch plane, or a profile cross it.
pub(crate) const AXIS_TOLERANCE: f64 = 1e-7;

/// How far (mm) an edge may be from the point that names it.
const THROUGH_TOLERANCE: f64 = 1e-6;

/// A 2D point in sketch coordinates (millimetres).
pub type P2 = [f64; 2];

/// A right-handed orthonormal sketch frame in model space.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Frame {
    /// Origin.
    pub origin: P3,
    /// Sketch `x` axis (unit).
    pub x: P3,
    /// Sketch `y` axis (unit).
    pub y: P3,
    /// Sketch normal, `x × y` (unit); extrusion offsets run along it.
    pub z: P3,
}

impl Frame {
    /// The model-space point of sketch point `p` raised `h` along `z`.
    #[must_use]
    pub fn to_world(&self, p: P2, h: f64) -> P3 {
        add(
            add(self.origin, add(scale(self.x, p[0]), scale(self.y, p[1]))),
            scale(self.z, h),
        )
    }
}

/// One boundary segment of a sketch loop.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case", tag = "type")]
pub enum Segment {
    /// A straight segment.
    Line {
        /// Start point.
        start: P2,
        /// End point.
        end: P2,
    },
    /// A circular arc from `start` to `end` about `center`, counter-clockwise
    /// about the frame's `z` when `ccw`, else clockwise. It sweeps less than
    /// a full turn.
    Arc {
        /// Start point.
        start: P2,
        /// End point.
        end: P2,
        /// Centre.
        center: P2,
        /// Radius.
        radius: f64,
        /// Direction of travel from `start` to `end`.
        ccw: bool,
    },
    /// A full circle, the only segment of its loop. Its direction is the
    /// loop's: counter-clockwise when `ccw`.
    Circle {
        /// Centre.
        center: P2,
        /// Radius.
        radius: f64,
        /// Direction of travel.
        ccw: bool,
    },
}

fn angle(c: P2, p: P2) -> f64 {
    (p[1] - c[1]).atan2(p[0] - c[0])
}

/// `a` reduced into `[0, 2π)`.
#[must_use]
pub fn wrap(a: f64) -> f64 {
    let r = a.rem_euclid(std::f64::consts::TAU);
    if r >= std::f64::consts::TAU { 0.0 } else { r }
}

impl Segment {
    /// The start point (a circle's point at angle 0).
    #[must_use]
    pub fn start(&self) -> P2 {
        match *self {
            Self::Line { start, .. } | Self::Arc { start, .. } => start,
            Self::Circle { center, radius, .. } => [center[0] + radius, center[1]],
        }
    }

    /// The end point.
    #[must_use]
    pub fn end(&self) -> P2 {
        match *self {
            Self::Line { end, .. } | Self::Arc { end, .. } => end,
            Self::Circle { .. } => self.start(),
        }
    }

    /// The same segment travelled the other way.
    #[must_use]
    pub const fn reversed(&self) -> Self {
        match *self {
            Self::Line { start, end } => Self::Line {
                start: end,
                end: start,
            },
            Self::Arc {
                start,
                end,
                center,
                radius,
                ccw,
            } => Self::Arc {
                start: end,
                end: start,
                center,
                radius,
                ccw: !ccw,
            },
            Self::Circle {
                center,
                radius,
                ccw,
            } => Self::Circle {
                center,
                radius,
                ccw: !ccw,
            },
        }
    }

    /// The same segment with `x` turned over.
    const fn mirrored(&self) -> Self {
        const fn over(p: P2) -> P2 {
            [-p[0], p[1]]
        }
        match *self {
            Self::Line { start, end } => Self::Line {
                start: over(start),
                end: over(end),
            },
            Self::Arc {
                start,
                end,
                center,
                radius,
                ccw,
            } => Self::Arc {
                start: over(start),
                end: over(end),
                center: over(center),
                radius,
                ccw: !ccw,
            },
            Self::Circle {
                center,
                radius,
                ccw,
            } => Self::Circle {
                center: over(center),
                radius,
                ccw: !ccw,
            },
        }
    }

    /// The angle an arc sweeps, in `(0, 2π]`; `2π` for a circle, 0 for a line.
    #[must_use]
    pub fn sweep(&self) -> f64 {
        match *self {
            Self::Line { .. } => 0.0,
            Self::Arc {
                start,
                end,
                center,
                ccw,
                ..
            } => {
                let raw = if ccw {
                    angle(center, end) - angle(center, start)
                } else {
                    angle(center, start) - angle(center, end)
                };
                let w = wrap(raw);
                if w == 0.0 { std::f64::consts::TAU } else { w }
            }
            Self::Circle { .. } => std::f64::consts::TAU,
        }
    }

    /// The point a fraction `t ∈ [0, 1]` of the way along the segment.
    #[must_use]
    pub fn point_at(&self, t: f64) -> P2 {
        match *self {
            Self::Line { start, end } => [
                (end[0] - start[0]).mul_add(t, start[0]),
                (end[1] - start[1]).mul_add(t, start[1]),
            ],
            Self::Arc {
                start,
                center,
                radius,
                ccw,
                ..
            } => {
                let sign: f64 = if ccw { 1.0 } else { -1.0 };
                let a = sign.mul_add(self.sweep() * t, angle(center, start));
                [
                    radius.mul_add(a.cos(), center[0]),
                    radius.mul_add(a.sin(), center[1]),
                ]
            }
            Self::Circle {
                center,
                radius,
                ccw,
            } => {
                let sign = if ccw { 1.0 } else { -1.0 };
                let a = sign * std::f64::consts::TAU * t;
                [
                    radius.mul_add(a.cos(), center[0]),
                    radius.mul_add(a.sin(), center[1]),
                ]
            }
        }
    }

    /// The direction of travel at fraction `t` (0 or 1) along the segment,
    /// not normalized.
    #[must_use]
    pub fn tangent(&self, t: f64) -> P2 {
        match *self {
            Self::Line { start, end } => [end[0] - start[0], end[1] - start[1]],
            Self::Arc { center, ccw, .. } | Self::Circle { center, ccw, .. } => {
                let p = self.point_at(t);
                let r = [p[0] - center[0], p[1] - center[1]];
                if ccw { [-r[1], r[0]] } else { [r[1], -r[0]] }
            }
        }
    }

    /// The least and greatest value of `d · p` over the segment's points,
    /// exact for lines, arcs and circles.
    #[must_use]
    pub fn support(&self, d: P2) -> (f64, f64) {
        let f = |p: P2| d[0].mul_add(p[0], d[1] * p[1]);
        let (s, e) = (f(self.start()), f(self.end()));
        let (mut lo, mut hi) = (s.min(e), s.max(e));
        let (center, radius) = match *self {
            Self::Line { .. } => return (lo, hi),
            Self::Arc { center, radius, .. } | Self::Circle { center, radius, .. } => {
                (center, radius)
            }
        };
        let length = d[0].hypot(d[1]);
        if length == 0.0 {
            return (lo, hi);
        }
        let reach = radius * length;
        let mid = f(center);
        let peak = d[1].atan2(d[0]);
        for (target, value) in [
            (peak, mid + reach),
            (peak + std::f64::consts::PI, mid - reach),
        ] {
            if self.contains_angle(target) {
                lo = lo.min(value);
                hi = hi.max(value);
            }
        }
        (lo, hi)
    }

    /// Whether the direction at angle `a` about the centre lies on the arc.
    fn contains_angle(&self, a: f64) -> bool {
        match *self {
            Self::Line { .. } => false,
            Self::Circle { .. } => true,
            Self::Arc {
                start, center, ccw, ..
            } => {
                let from = angle(center, start);
                let offset = if ccw { a - from } else { from - a };
                wrap(offset) <= self.sweep()
            }
        }
    }
}

/// A closed loop of chained segments.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Loop {
    /// The segments in travel order.
    pub segments: Vec<Segment>,
}

impl Loop {
    /// Signed area enclosed (positive counter-clockwise), exact for lines and
    /// arcs.
    #[must_use]
    pub fn signed_area(&self) -> f64 {
        let mut area = 0.0;
        for segment in &self.segments {
            let (s, e) = (segment.start(), segment.end());
            area = 0.5f64.mul_add(s[0].mul_add(e[1], -(e[0] * s[1])), area);
            if let Segment::Arc { radius, ccw, .. } | Segment::Circle { radius, ccw, .. } = *segment
            {
                let sweep = segment.sweep();
                let lens = 0.5 * radius * radius * (sweep - sweep.sin());
                area += if ccw { lens } else { -lens };
            }
        }
        area
    }

    /// The loop travelled the other way.
    #[must_use]
    pub fn reversed(&self) -> Self {
        Self {
            segments: self.segments.iter().rev().map(Segment::reversed).collect(),
        }
    }

    /// Chain `segments` (in any order and direction) into one closed loop,
    /// welding ends that meet within `tol`.
    ///
    /// # Errors
    ///
    /// When the segments do not close into exactly one loop, or a circle
    /// shares its loop with another segment.
    pub fn chain(segments: &[Segment], tol: f64) -> Result<Self, String> {
        let Some((&first, rest)) = segments.split_first() else {
            return Err("empty loop".to_owned());
        };
        if matches!(first, Segment::Circle { .. })
            || rest.iter().any(|s| matches!(s, Segment::Circle { .. }))
        {
            return if rest.is_empty() {
                Ok(Self {
                    segments: vec![first],
                })
            } else {
                Err("a circle shares its loop with other segments".to_owned())
            };
        }
        let close = |a: P2, b: P2| (a[0] - b[0]).hypot(a[1] - b[1]) <= tol;
        let mut chained = vec![first];
        let mut left: Vec<Segment> = rest.to_vec();
        while !left.is_empty() {
            let at = chained.last().map_or_else(|| first.end(), Segment::end);
            let found = left
                .iter()
                .position(|s| close(s.start(), at))
                .map(|i| (i, false))
                .or_else(|| {
                    left.iter()
                        .position(|s| close(s.end(), at))
                        .map(|i| (i, true))
                });
            let Some((index, flip)) = found else {
                return Err(format!("open loop: no segment continues from {at:?}"));
            };
            let next = left.remove(index);
            chained.push(if flip { next.reversed() } else { next });
        }
        let last = chained.last().map_or_else(|| first.end(), Segment::end);
        if !close(last, first.start()) {
            return Err(format!(
                "open loop: ends at {last:?}, starts at {:?}",
                first.start()
            ));
        }
        // Weld: every segment starts exactly where the previous one ends.
        let count = chained.len();
        for i in 0..count {
            let previous_end = chained[(i + count - 1) % count].end();
            set_start(&mut chained[i], previous_end);
        }
        for segment in &mut chained {
            *segment = segment.refitted();
        }
        Ok(Self { segments: chained })
    }
}

impl Segment {
    /// An arc with its centre moved onto the bisector of its chord (the
    /// nearest such point) and its radius the distance to its ends, so it
    /// passes through both ends to rounding. Data stored to a few digits
    /// puts the ends off the circle; a kernel holds edges to its tolerance.
    /// Other segments are returned unchanged.
    #[must_use]
    pub fn refitted(&self) -> Self {
        let Self::Arc {
            start,
            end,
            center,
            ccw,
            radius,
        } = *self
        else {
            return *self;
        };
        let d = [end[0] - start[0], end[1] - start[1]];
        let length = d[0].hypot(d[1]);
        if length == 0.0 {
            return *self;
        }
        let n = [-d[1] / length, d[0] / length];
        let m = [
            f64::midpoint(start[0], end[0]),
            f64::midpoint(start[1], end[1]),
        ];
        let along = (center[0] - m[0]).mul_add(n[0], (center[1] - m[1]) * n[1]);
        let center = [along.mul_add(n[0], m[0]), along.mul_add(n[1], m[1])];
        let fitted = (start[0] - center[0]).hypot(start[1] - center[1]);
        Self::Arc {
            start,
            end,
            center,
            radius: if fitted > 0.0 { fitted } else { radius },
            ccw,
        }
    }
}

const fn set_start(segment: &mut Segment, p: P2) {
    match segment {
        Segment::Line { start, .. } | Segment::Arc { start, .. } => *start = p,
        Segment::Circle { .. } => {}
    }
}

/// One closed region of a sketch: an outer loop and its holes.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Profile {
    /// Outer boundary, counter-clockwise.
    pub outer: Loop,
    /// Holes, each clockwise.
    #[serde(default)]
    pub holes: Vec<Loop>,
}

impl Profile {
    /// Orient the outer loop counter-clockwise and the holes clockwise.
    #[must_use]
    pub fn oriented(mut self) -> Self {
        if self.outer.signed_area() < 0.0 {
            self.outer = self.outer.reversed();
        }
        for hole in &mut self.holes {
            if hole.signed_area() > 0.0 {
                *hole = hole.reversed();
            }
        }
        self
    }

    /// The same region with `x` turned over, its loops still in their directions.
    #[must_use]
    pub fn mirrored(&self) -> Self {
        let over = |l: &Loop| {
            let segments = l.segments.iter().map(Segment::mirrored).collect();
            Loop { segments }.reversed()
        };
        Self {
            outer: over(&self.outer),
            holes: self.holes.iter().map(over).collect(),
        }
    }
}

/// Whether `b` is `a` travelled the other way, within `tol`.
fn opposite(a: &Segment, b: &Segment, tol: f64) -> bool {
    let near = |p: P2, q: P2| (p[0] - q[0]).hypot(p[1] - q[1]) <= tol;
    match (*a, *b) {
        (Segment::Line { start, end }, Segment::Line { start: s2, end: e2 }) => {
            near(start, e2) && near(end, s2)
        }
        (
            Segment::Arc {
                start,
                end,
                center,
                radius,
                ccw,
            },
            Segment::Arc {
                start: s2,
                end: e2,
                center: c2,
                radius: r2,
                ccw: w2,
            },
        ) => {
            near(start, e2)
                && near(end, s2)
                && near(center, c2)
                && (radius - r2).abs() <= tol
                && ccw != w2
        }
        (
            Segment::Circle {
                center,
                radius,
                ccw,
            },
            Segment::Circle {
                center: c2,
                radius: r2,
                ccw: w2,
            },
        ) => near(center, c2) && (radius - r2).abs() <= tol && ccw != w2,
        _ => false,
    }
}

/// Whether `p` lies inside `l`, by the winding of a polygon through the
/// loop's points (arcs sampled every 1/64 of a turn or finer).
fn inside(l: &Loop, p: P2) -> bool {
    let mut polygon = Vec::new();
    for segment in &l.segments {
        #[allow(clippy::cast_possible_truncation, clippy::cast_sign_loss)]
        let steps = match segment {
            Segment::Line { .. } => 1,
            _ => ((segment.sweep() / std::f64::consts::TAU * 64.0).ceil() as usize).max(2),
        };
        #[allow(clippy::cast_precision_loss)]
        polygon.extend((0..steps).map(|i| segment.point_at(i as f64 / steps as f64)));
    }
    let mut crossings = false;
    for i in 0..polygon.len() {
        let (a, b) = (polygon[i], polygon[(i + 1) % polygon.len()]);
        if (a[1] > p[1]) != (b[1] > p[1]) {
            let x = (b[0] - a[0]).mul_add((p[1] - a[1]) / (b[1] - a[1]), a[0]);
            if p[0] < x {
                crossings = !crossings;
            }
        }
    }
    crossings
}

/// Unite the profiles of one extrusion that share a frame and touch along
/// whole boundary segments: Onshape's regions partition their sketch, and an
/// extrusion of several adjacent regions is the extrusion of their union.
/// Segments two regions share, travelled opposite ways by their oriented
/// loops, cancel; what is left chains into the union's loops, counter-
/// clockwise outer loops and clockwise holes. Exact: no point moves.
/// Profiles that share no segment, or whose union does not chain cleanly,
/// are returned unchanged.
#[must_use]
pub fn merge_adjacent(profiles: Vec<SketchProfile>, tol: f64) -> Vec<SketchProfile> {
    let mut groups: Vec<(Frame, Vec<Profile>)> = Vec::new();
    for placed in profiles {
        match groups.iter_mut().find(|(f, _)| *f == placed.frame) {
            Some((_, list)) => list.push(placed.profile),
            None => groups.push((placed.frame, vec![placed.profile])),
        }
    }
    let mut out = Vec::new();
    for (frame, list) in groups {
        let merged = if list.len() > 1 {
            unite(&list, tol)
        } else {
            None
        };
        out.extend(
            merged
                .unwrap_or(list)
                .into_iter()
                .map(|profile| SketchProfile { frame, profile }),
        );
    }
    out
}

/// The signed angle from direction `a` to direction `b`, in `(-π, π]`.
fn turn(a: P2, b: P2) -> f64 {
    a[0].mul_add(b[1], -(a[1] * b[0]))
        .atan2(a[0].mul_add(b[0], a[1] * b[1]))
}

fn unite(list: &[Profile], tol: f64) -> Option<Vec<Profile>> {
    let mut segments: Vec<Segment> = list
        .iter()
        .flat_map(|p| {
            let p = p.clone().oriented();
            std::iter::once(p.outer)
                .chain(p.holes)
                .flat_map(|l| l.segments)
        })
        .collect();
    let before = segments.len();
    let mut i = 0;
    while i < segments.len() {
        if let Some(j) =
            (i + 1..segments.len()).find(|&j| opposite(&segments[i], &segments[j], tol))
        {
            segments.remove(j);
            segments.remove(i);
        } else {
            i += 1;
        }
    }
    if segments.len() == before {
        return None;
    }
    // Chain what is left, following travel direction.
    let near = |p: P2, q: P2| (p[0] - q[0]).hypot(p[1] - q[1]) <= tol;
    let mut loops: Vec<Loop> = Vec::new();
    while let Some(first) = segments.pop() {
        if matches!(first, Segment::Circle { .. }) {
            loops.push(Loop {
                segments: vec![first],
            });
            continue;
        }
        let mut chained = vec![first];
        loop {
            let at = chained.last().map_or_else(|| first.end(), Segment::end);
            if near(at, first.start()) && chained.len() > 1 {
                break;
            }
            // Where several segments leave this point (regions that touch
            // at a vertex), take the sharpest left turn, so each loop
            // closes on its own side and none touches itself.
            let incoming = chained.last().map_or([0.0, 0.0], |s| s.tangent(1.0));
            let next = segments
                .iter()
                .enumerate()
                .filter(|(_, s)| !matches!(s, Segment::Circle { .. }) && near(s.start(), at))
                .max_by(|(_, a), (_, b)| {
                    turn(incoming, a.tangent(0.0)).total_cmp(&turn(incoming, b.tangent(0.0)))
                })
                .map(|(i, _)| i)?;
            chained.push(segments.remove(next));
        }
        loops.push(Loop::chain(&chained, tol).ok()?);
    }
    let (outers, holes): (Vec<Loop>, Vec<Loop>) =
        loops.into_iter().partition(|l| l.signed_area() > 0.0);
    if outers.is_empty() {
        return None;
    }
    let mut profiles: Vec<Profile> = outers
        .into_iter()
        .map(|outer| Profile {
            outer,
            holes: Vec::new(),
        })
        .collect();
    for hole in holes {
        let probe = hole.segments.first()?.point_at(0.5);
        let owner = profiles
            .iter_mut()
            .filter(|p| inside(&p.outer, probe))
            .min_by(|a, b| a.outer.signed_area().total_cmp(&b.outer.signed_area()))?;
        owner.holes.push(hole);
    }
    Some(profiles)
}

/// A profile placed on its sketch plane.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct SketchProfile {
    /// The sketch frame.
    pub frame: Frame,
    /// The region.
    pub profile: Profile,
}

/// How a feature's new material combines with the bodies built so far.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "snake_case")]
pub enum Operation {
    /// A new body. Replay unions it with the bodies so far.
    New,
    /// Union.
    Join,
    /// Subtraction from the bodies so far.
    Cut,
    /// Intersection with the bodies so far.
    Intersect,
}

/// A directed line in model space.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Axis {
    /// A point on the line.
    pub origin: P3,
    /// Its direction (unit).
    pub direction: P3,
}

/// Names sharp edges of the body built so far by where they are, never by a
/// kernel's own numbering. `docs/protocol.md` defines a sharp edge, the
/// tolerances and what is refused.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case", tag = "type")]
pub enum EdgeSelector {
    /// Every sharp edge.
    All,
    /// The one sharp edge that passes through a point.
    Through {
        /// The point.
        point: P3,
    },
    /// The one sharp edge whose centre is nearest to a point.
    Nearest {
        /// The point.
        point: P3,
    },
    /// The straight sharp edges parallel to a direction, either way.
    Parallel {
        /// The direction (unit).
        direction: P3,
    },
    /// The sharp edges whose centre lies farthest along a direction.
    Extreme {
        /// The direction (unit).
        direction: P3,
    },
    /// The sharp edges of the faces whose centre lies farthest along a
    /// direction.
    Face {
        /// The direction (unit).
        direction: P3,
    },
}

/// Names faces of the body built so far by where they are, like
/// [`EdgeSelector`] does for edges.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case", tag = "type")]
pub enum FaceSelector {
    /// The one face that passes through a point.
    Through {
        /// The point.
        point: P3,
    },
    /// The faces whose centre lies farthest along a direction.
    Extreme {
        /// The direction (unit).
        direction: P3,
    },
}

/// What a pattern or a mirror copies.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case", tag = "type")]
pub enum Copied {
    /// Earlier features, carried out again in the order of the history.
    Features {
        /// Their names. Each is that of exactly one earlier feature.
        names: Vec<String>,
    },
    /// The whole body so far, united with its copies.
    Body,
}

/// One direction of a linear pattern.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Stride {
    /// From one copy to the next.
    pub step: P3,
    /// How many there are, with the original.
    pub count: u32,
}

/// A plane in model space.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Plane {
    /// A point on the plane.
    pub origin: P3,
    /// Its normal (unit).
    pub normal: P3,
}

/// One history feature.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[serde(rename_all = "snake_case", tag = "type")]
pub enum Feature {
    /// Every profile swept along its frame's `z` from offset `from` to `to`
    /// (`from < to`), the union of the sweeps combined by `operation`.
    Extrude {
        /// The source feature's name, for reports.
        name: String,
        /// The profiles.
        profiles: Vec<SketchProfile>,
        /// The combination.
        operation: Operation,
        /// Start offset along each frame's `z`.
        from: f64,
        /// End offset along each frame's `z`.
        to: f64,
    },
    /// Every profile turned about `axis` from angle `from` to `to`
    /// (`from < to`, at most a full turn), right-handed about the axis from
    /// the sketch plane. The union of the turns is combined by `operation`.
    /// Version 2.
    Revolve {
        /// The source feature's name, for reports.
        name: String,
        /// The profiles, each in a plane that holds the axis and wholly on
        /// one side of it.
        profiles: Vec<SketchProfile>,
        /// The combination.
        operation: Operation,
        /// The axis.
        axis: Axis,
        /// Start angle.
        from: f64,
        /// End angle.
        to: f64,
    },
    /// Constant-radius rolling-ball fillets on edges of the body so far.
    /// Version 2.
    Fillet {
        /// The source feature's name, for reports.
        name: String,
        /// The radius.
        radius: f64,
        /// The edges: everything any selector names, blended together.
        edges: Vec<EdgeSelector>,
    },
    /// Equal-distance chamfers on edges of the body so far. Version 2.
    Chamfer {
        /// The source feature's name, for reports.
        name: String,
        /// The setback along each face.
        distance: f64,
        /// The edges: everything any selector names, blended together.
        edges: Vec<EdgeSelector>,
    },
    /// Copies along one or two directions. Version 3.
    LinearPattern {
        /// The source feature's name, for reports and later patterns.
        name: String,
        /// What is copied.
        of: Copied,
        /// The directions. The first one runs fastest.
        along: Vec<Stride>,
    },
    /// Copies around an axis. Version 3.
    CircularPattern {
        /// The source feature's name, for reports and later patterns.
        name: String,
        /// What is copied.
        of: Copied,
        /// The axis.
        axis: Axis,
        /// From one copy to the next, right-handed about the axis.
        angle: f64,
        /// How many there are, with the original.
        count: u32,
    },
    /// One copy, reflected. Version 3.
    Mirror {
        /// The source feature's name, for reports and later patterns.
        name: String,
        /// What is copied.
        of: Copied,
        /// The plane of the reflection.
        plane: Plane,
    },
    /// The body so far hollowed to a wall inside its faces. Version 3.
    Shell {
        /// The source feature's name, for reports.
        name: String,
        /// The thickness of the wall.
        thickness: f64,
        /// The faces that get no wall: everything any selector names.
        open: Vec<FaceSelector>,
    },
    /// Every profile swept along its frame's `z` from offset `from` until it
    /// meets the surface of a face of the body so far, the union of the sweeps
    /// combined by `operation`. Version 3.
    ExtrudeToFace {
        /// The source feature's name, for reports.
        name: String,
        /// The profiles.
        profiles: Vec<SketchProfile>,
        /// The combination.
        operation: Operation,
        /// Start offset along each frame's `z`.
        from: f64,
        /// The face, exactly one.
        face: FaceSelector,
    },
    /// Every profile carried along a path that it is fixed to, the union of
    /// the sweeps combined by `operation`. Version 3.
    Sweep {
        /// The source feature's name, for reports.
        name: String,
        /// The profiles, each in a plane that the path leaves along its `z`.
        profiles: Vec<SketchProfile>,
        /// The combination.
        operation: Operation,
        /// Lines and arcs, each from the end of the one before it.
        path: Vec<PathSegment>,
    },
    /// Straight sides from section to section, combined by `operation`.
    /// Version 3.
    Loft {
        /// The source feature's name, for reports.
        name: String,
        /// The sections in their order.
        sections: Vec<Section>,
        /// The combination.
        operation: Operation,
    },
    /// Chamfers that take more from one face than from the other, on edges of
    /// the body so far. Version 3.
    UnequalChamfer {
        /// The source feature's name, for reports.
        name: String,
        /// The setback along the named face of each edge.
        distance: f64,
        /// The setback along the other face, when there is no angle.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        other: Option<f64>,
        /// The angle between the chamfer and the named face, when there is no
        /// other setback.
        #[serde(default, skip_serializing_if = "Option::is_none")]
        angle: Option<f64>,
        /// The faces that `distance` counts on: everything any selector names.
        faces: Vec<FaceSelector>,
        /// The edges: everything any selector names, blended together.
        edges: Vec<EdgeSelector>,
    },
    /// Walls of the body so far tilted about where they meet a plane.
    /// Version 3.
    Draft {
        /// The source feature's name, for reports.
        name: String,
        /// How far each wall leans to the plane's normal.
        angle: f64,
        /// The plane in which nothing moves.
        plane: Plane,
        /// The walls: everything any selector names, tilted together.
        faces: Vec<FaceSelector>,
    },
    /// Faces of the body so far moved with their surfaces. Version 3.
    MoveFaces {
        /// The source feature's name, for reports.
        name: String,
        /// The faces: everything any selector names, moved together.
        faces: Vec<FaceSelector>,
        /// How far they go.
        by: P3,
    },
    /// Faces of the body so far taken away, and the gap closed by those
    /// around it. Version 3.
    DeleteFaces {
        /// The source feature's name, for reports.
        name: String,
        /// The faces: everything any selector names, deleted together.
        faces: Vec<FaceSelector>,
    },
    /// Cylinders of the body so far, holes or bosses, made wider or narrower.
    /// Version 3.
    ResizeHole {
        /// The source feature's name, for reports.
        name: String,
        /// The faces: everything any selector names.
        faces: Vec<FaceSelector>,
        /// The new radius of each.
        radius: f64,
    },
    /// Rounds of the body so far, as fillets leave them, with another radius.
    /// Version 3.
    ResizeFillet {
        /// The source feature's name, for reports.
        name: String,
        /// The faces: everything any selector names.
        faces: Vec<FaceSelector>,
        /// The new radius of each.
        radius: f64,
    },
    /// Chamfers of the body so far with another size. Version 3.
    ResizeChamfer {
        /// The source feature's name, for reports.
        name: String,
        /// The faces: everything any selector names.
        faces: Vec<FaceSelector>,
        /// The new setback along each face.
        distance: f64,
    },
}

pub(crate) fn finite(values: &[f64]) -> Result<(), String> {
    if values.iter().all(|v| v.is_finite()) {
        Ok(())
    } else {
        Err("a number is not finite".to_owned())
    }
}

pub(crate) fn unit(direction: P3) -> Result<(), String> {
    finite(&direction)?;
    if (dot(direction, direction).sqrt() - 1.0).abs() <= UNIT_TOLERANCE {
        Ok(())
    } else {
        Err("a direction is not a unit vector".to_owned())
    }
}

/// The in-plane direction from the axis to the profile (unit), once the axis
/// is known to lie in the sketch plane with the profile on one side of it.
pub(crate) fn away_from_axis(placed: &SketchProfile, axis: &Axis) -> Result<P3, String> {
    let f = &placed.frame;
    let offset = sub(f.origin, axis.origin);
    if dot(axis.direction, f.z).abs() > UNIT_TOLERANCE || dot(offset, f.z).abs() > AXIS_TOLERANCE {
        return Err("the axis is not in the sketch plane".to_owned());
    }
    let side = cross(f.z, axis.direction);
    let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
    for segment in &placed.profile.outer.segments {
        let (a, b) = segment.support([dot(f.x, side), dot(f.y, side)]);
        lo = lo.min(a);
        hi = hi.max(b);
    }
    let shift = dot(offset, side);
    let (lo, hi) = (lo + shift, hi + shift);
    if lo >= -AXIS_TOLERANCE && hi > AXIS_TOLERANCE {
        Ok(side)
    } else if hi <= AXIS_TOLERANCE && lo < -AXIS_TOLERANCE {
        Ok(scale(side, -1.0))
    } else {
        Err("the profile crosses the axis".to_owned())
    }
}

/// No kernel is needed to see that no edge or face passes through a point
/// outside the box of the body.
fn on_body(body: &Aabb, point: P3, what: &str) -> Result<(), String> {
    finite(&point)?;
    if (0..3).any(|k| {
        point[k] < body.min[k] - THROUGH_TOLERANCE || point[k] > body.max[k] + THROUGH_TOLERANCE
    }) {
        return Err(format!("{what} is named through a point outside the body"));
    }
    Ok(())
}

fn check_size(size: f64) -> Result<(), String> {
    if size.is_finite() && size > 0.0 {
        Ok(())
    } else {
        Err("the size is not positive".to_owned())
    }
}

/// `body` is a box around everything built so far.
fn check_blend(body: Option<&Aabb>, size: f64, edges: &[EdgeSelector]) -> Result<(), String> {
    let Some(body) = body else {
        return Err("there is no body to blend".to_owned());
    };
    check_size(size)?;
    if edges.is_empty() {
        return Err("no edges are selected".to_owned());
    }
    for selector in edges {
        match *selector {
            EdgeSelector::All => {}
            EdgeSelector::Nearest { point } => finite(&point)?,
            EdgeSelector::Through { point } => on_body(body, point, "an edge")?,
            EdgeSelector::Parallel { direction }
            | EdgeSelector::Extreme { direction }
            | EdgeSelector::Face { direction } => unit(direction)?,
        }
    }
    Ok(())
}

fn check_faces(body: &Aabb, faces: &[FaceSelector]) -> Result<(), String> {
    faces.iter().try_for_each(|selector| match *selector {
        FaceSelector::Through { point } => on_body(body, point, "a face"),
        FaceSelector::Extreme { direction } => unit(direction),
    })
}

/// `size` is what an edit gives the faces, when it gives them any.
fn check_edit(
    body: Option<&Aabb>,
    faces: &[FaceSelector],
    size: Option<f64>,
) -> Result<(), String> {
    let Some(body) = body else {
        return Err("there is no body to edit".to_owned());
    };
    if faces.is_empty() {
        return Err("no faces are selected".to_owned());
    }
    size.map_or(Ok(()), check_size)?;
    check_faces(body, faces)
}

/// Every place for a copy, without the original, in the order of the copies.
fn places(along: &[Stride]) -> Result<Vec<Motion>, String> {
    let ([first] | [first, _]) = along else {
        return Err("a pattern has one or two directions".to_owned());
    };
    for stride in along {
        finite(&stride.step)?;
        if norm(stride.step) == 0.0 {
            return Err("a step of the pattern has no length".to_owned());
        }
    }
    let second = along.get(1).map_or(
        Stride {
            step: [0.0; 3],
            count: 1,
        },
        |s| *s,
    );
    if let [a, b] = along {
        let across = norm(cross(a.step, b.step));
        if across <= UNIT_TOLERANCE * norm(a.step) * norm(b.step) {
            return Err("the two directions of the pattern are parallel".to_owned());
        }
    }
    if along.iter().any(|s| s.count < 2) {
        return Err("a count is less than two".to_owned());
    }
    // The original is no copy.
    if u64::from(first.count) * u64::from(second.count) - 1 > COPIES as u64 {
        return Err(too_many());
    }
    Ok((0..second.count)
        .flat_map(|j| (0..first.count).map(move |i| (i, j)))
        .skip(1)
        .map(|(i, j)| {
            Motion::translation(add(
                scale(first.step, f64::from(i)),
                scale(second.step, f64::from(j)),
            ))
        })
        .collect())
}

/// The same around an axis.
fn turns(axis: &Axis, angle: f64, count: u32) -> Result<Vec<Motion>, String> {
    finite(&axis.origin)?;
    unit(axis.direction)?;
    finite(&[angle])?;
    if count < 2 {
        return Err("a count is less than two".to_owned());
    }
    if count as usize - 1 > COPIES {
        return Err(too_many());
    }
    if angle == 0.0 {
        return Err("the angle of the pattern is zero".to_owned());
    }
    if angle.abs() * f64::from(count - 1) > std::f64::consts::TAU - UNIT_TOLERANCE {
        return Err("the copies go around more than once".to_owned());
    }
    Ok((1..count)
        .map(|i| Motion::rotation(axis.origin, axis.direction, f64::from(i) * angle))
        .collect())
}

/// Edges somewhere else, when each is named by a point.
fn moved_edges(edges: &[EdgeSelector], by: &Motion) -> Option<Vec<EdgeSelector>> {
    let moved = edges.iter().map(|selector| match *selector {
        EdgeSelector::Through { point } => Some(EdgeSelector::Through {
            point: by.point(point),
        }),
        _ => None,
    });
    moved.collect()
}

fn too_many() -> String {
    format!("the history makes more than {COPIES} copies")
}

impl Feature {
    /// The source feature's name.
    #[must_use]
    pub fn name(&self) -> &str {
        match self {
            Self::Extrude { name, .. }
            | Self::Revolve { name, .. }
            | Self::Fillet { name, .. }
            | Self::Chamfer { name, .. }
            | Self::LinearPattern { name, .. }
            | Self::CircularPattern { name, .. }
            | Self::Mirror { name, .. }
            | Self::Shell { name, .. }
            | Self::ExtrudeToFace { name, .. }
            | Self::Sweep { name, .. }
            | Self::Loft { name, .. }
            | Self::UnequalChamfer { name, .. }
            | Self::Draft { name, .. }
            | Self::MoveFaces { name, .. }
            | Self::DeleteFaces { name, .. }
            | Self::ResizeHole { name, .. }
            | Self::ResizeFillet { name, .. }
            | Self::ResizeChamfer { name, .. } => name,
        }
    }

    /// The first version of the format that has this feature.
    const fn since(&self) -> &'static str {
        match self {
            Self::Extrude { .. } => FORMAT,
            Self::Revolve { .. } | Self::Fillet { .. } | Self::Chamfer { .. } => FORMAT_2,
            Self::LinearPattern { .. }
            | Self::CircularPattern { .. }
            | Self::Mirror { .. }
            | Self::Shell { .. }
            | Self::ExtrudeToFace { .. }
            | Self::Sweep { .. }
            | Self::Loft { .. }
            | Self::UnequalChamfer { .. }
            | Self::Draft { .. }
            | Self::MoveFaces { .. }
            | Self::DeleteFaces { .. }
            | Self::ResizeHole { .. }
            | Self::ResizeFillet { .. }
            | Self::ResizeChamfer { .. } => FORMAT_3,
        }
    }

    /// Whether this changes the body by its faces.
    #[must_use]
    pub const fn edits(&self) -> bool {
        matches!(
            self,
            Self::Draft { .. }
                | Self::MoveFaces { .. }
                | Self::DeleteFaces { .. }
                | Self::ResizeHole { .. }
                | Self::ResizeFillet { .. }
                | Self::ResizeChamfer { .. }
        )
    }

    /// What a pattern or a mirror copies.
    #[must_use]
    pub const fn copied(&self) -> Option<&Copied> {
        match self {
            Self::LinearPattern { of, .. }
            | Self::CircularPattern { of, .. }
            | Self::Mirror { of, .. } => Some(of),
            _ => None,
        }
    }

    /// Where a pattern or a mirror puts its copies, in their order. Empty for
    /// every other feature.
    ///
    /// # Errors
    ///
    /// When they have no definite places.
    pub fn motions(&self) -> Result<Vec<Motion>, String> {
        match self {
            Self::LinearPattern { along, .. } => places(along),
            Self::CircularPattern {
                axis, angle, count, ..
            } => turns(axis, *angle, *count),
            Self::Mirror { plane, .. } => {
                finite(&plane.origin)?;
                unit(plane.normal)?;
                Ok(vec![Motion::reflection(plane.origin, plane.normal)])
            }
            _ => Ok(Vec::new()),
        }
    }

    /// The same feature with its sketches, its axis and its points moved. A
    /// reflected sketch looks the other way, so it is swept and turned
    /// backwards. `None` for what cannot be copied.
    #[must_use]
    pub fn moved(&self, by: &Motion) -> Option<Self> {
        let back = by.reflects();
        let placed = |profiles: &[SketchProfile]| -> Vec<SketchProfile> {
            let normal = |z| scale(by.vector(z), if back { -1.0 } else { 1.0 });
            let moved = profiles.iter().map(|p| SketchProfile {
                frame: Frame {
                    origin: by.point(p.frame.origin),
                    x: by.vector(p.frame.x),
                    y: by.vector(p.frame.y),
                    z: normal(p.frame.z),
                },
                profile: p.profile.clone(),
            });
            moved.collect()
        };
        Some(match self {
            Self::Extrude {
                operation: Operation::Intersect,
                ..
            }
            | Self::Revolve {
                operation: Operation::Intersect,
                ..
            } => return None,
            Self::Extrude {
                name,
                profiles,
                operation,
                from,
                to,
            } => Self::Extrude {
                name: name.clone(),
                profiles: placed(profiles),
                operation: *operation,
                from: if back { -to } else { *from },
                to: if back { -from } else { *to },
            },
            // The sketch plane stays the place of angle zero. Mirrored, a right-handed turn
            // is one about the opposite direction.
            Self::Revolve {
                name,
                profiles,
                operation,
                axis,
                from,
                to,
            } => Self::Revolve {
                name: name.clone(),
                profiles: placed(profiles),
                operation: *operation,
                axis: Axis {
                    origin: by.point(axis.origin),
                    direction: scale(by.vector(axis.direction), if back { -1.0 } else { 1.0 }),
                },
                from: *from,
                to: *to,
            },
            Self::Fillet {
                name,
                radius,
                edges: named,
            } => Self::Fillet {
                name: name.clone(),
                radius: *radius,
                edges: moved_edges(named, by)?,
            },
            Self::Chamfer {
                name,
                distance,
                edges: named,
            } => Self::Chamfer {
                name: name.clone(),
                distance: *distance,
                edges: moved_edges(named, by)?,
            },
            _ => return self.moved_shape(by),
        })
    }

    /// [`Self::moved`] for the shapes of version 3.
    fn moved_shape(&self, by: &Motion) -> Option<Self> {
        let along = |profiles: &[SketchProfile]| -> Vec<SketchProfile> {
            profiles.iter().map(|p| placed_along(p, by)).collect()
        };
        let face = |selector: &FaceSelector| match *selector {
            FaceSelector::Through { point } => Some(FaceSelector::Through {
                point: by.point(point),
            }),
            FaceSelector::Extreme { .. } => None,
        };
        Some(match self {
            Self::ExtrudeToFace {
                operation: Operation::Intersect,
                ..
            }
            | Self::Sweep {
                operation: Operation::Intersect,
                ..
            }
            | Self::Loft {
                operation: Operation::Intersect,
                ..
            } => return None,
            Self::ExtrudeToFace {
                name,
                profiles,
                operation,
                from,
                face: named,
            } => Self::ExtrudeToFace {
                name: name.clone(),
                profiles: along(profiles),
                operation: *operation,
                from: *from,
                face: face(named)?,
            },
            Self::Sweep {
                name,
                profiles,
                operation,
                path,
            } => Self::Sweep {
                name: name.clone(),
                profiles: along(profiles),
                operation: *operation,
                path: path.iter().map(|piece| piece.moved(by)).collect(),
            },
            Self::Loft {
                name,
                sections,
                operation,
            } => Self::Loft {
                name: name.clone(),
                sections: sections.iter().map(|s| s.moved(by)).collect(),
                operation: *operation,
            },
            Self::UnequalChamfer {
                name,
                distance,
                other,
                angle,
                faces,
                edges: named,
            } => Self::UnequalChamfer {
                name: name.clone(),
                distance: *distance,
                other: *other,
                angle: *angle,
                faces: faces.iter().map(face).collect::<Option<_>>()?,
                edges: moved_edges(named, by)?,
            },
            _ => return None,
        })
    }

    /// What a kernel would have to guess at, for the features since version 2.
    /// Extrusions pass as they always have, and [`Build`] checks patterns.
    fn check(&self, body: Option<&Aabb>) -> Result<(), String> {
        match self {
            Self::Revolve {
                profiles,
                axis,
                from,
                to,
                ..
            } => {
                finite(&axis.origin)?;
                unit(axis.direction)?;
                finite(&[*from, *to])?;
                if profiles.is_empty() {
                    return Err("no profile is turned".to_owned());
                }
                if from >= to || to - from > std::f64::consts::TAU + UNIT_TOLERANCE {
                    return Err("the angles do not span up to one turn".to_owned());
                }
                profiles
                    .iter()
                    .try_for_each(|placed| away_from_axis(placed, axis).map(|_| ()))
            }
            Self::Fillet { radius, edges, .. } => check_blend(body, *radius, edges),
            Self::Chamfer {
                distance, edges, ..
            } => check_blend(body, *distance, edges),
            Self::Shell {
                thickness, open, ..
            } => {
                let Some(body) = body else {
                    return Err("there is no body to hollow".to_owned());
                };
                check_size(*thickness)?;
                check_faces(body, open)
            }
            Self::MoveFaces { faces, by, .. } => {
                finite(by)?;
                if norm(*by) == 0.0 {
                    return Err("the faces move nowhere".to_owned());
                }
                check_edit(body, faces, None)
            }
            Self::DeleteFaces { faces, .. } => check_edit(body, faces, None),
            Self::ResizeHole {
                faces,
                radius: size,
                ..
            }
            | Self::ResizeFillet {
                faces,
                radius: size,
                ..
            }
            | Self::ResizeChamfer {
                faces,
                distance: size,
                ..
            } => check_edit(body, faces, Some(*size)),
            _ => self.check_shape(body),
        }
    }

    /// [`Self::check`] for the shapes of version 3.
    fn check_shape(&self, body: Option<&Aabb>) -> Result<(), String> {
        match self {
            Self::ExtrudeToFace {
                profiles,
                from,
                face,
                ..
            } => {
                let Some(body) = body else {
                    return Err("there is no body to go up to".to_owned());
                };
                finite(&[*from])?;
                if profiles.is_empty() {
                    return Err("no profile is extruded".to_owned());
                }
                check_faces(body, std::slice::from_ref(face))
            }
            Self::Sweep { profiles, path, .. } => check_sweep(profiles, path),
            Self::Loft { sections, .. } => check_loft(sections),
            Self::UnequalChamfer {
                distance,
                other,
                angle,
                faces,
                edges,
                ..
            } => {
                check_blend(body, *distance, edges)?;
                match (other, angle) {
                    (Some(other), None) => check_size(*other)?,
                    (None, Some(angle)) if *angle > 0.0 && *angle < std::f64::consts::PI => {}
                    (None, Some(_)) => return Err("the angle is not between 0 and π".to_owned()),
                    _ => return Err("it has not one of `other` and `angle`".to_owned()),
                }
                check_edit(body, faces, None)
            }
            Self::Draft {
                angle,
                plane,
                faces,
                ..
            } => {
                finite(&plane.origin)?;
                unit(plane.normal)?;
                if !(angle.abs() > 0.0 && angle.abs() < std::f64::consts::FRAC_PI_2) {
                    return Err("the walls lean by nothing, or by a right angle".to_owned());
                }
                check_edit(body, faces, None)
            }
            _ => Ok(()),
        }
    }
}

/// A part's full replay history.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct History {
    /// [`FORMAT`], [`FORMAT_2`] or [`FORMAT_3`].
    pub format: String,
    /// The case identifier (dataset-qualified).
    pub id: String,
    /// The features in replay order.
    pub features: Vec<Feature>,
}

impl History {
    /// Whether this crate reads histories tagged `format`.
    #[must_use]
    pub fn known(format: &str) -> bool {
        [FORMAT, FORMAT_2, FORMAT_3].contains(&format)
    }

    /// Check the format tag against the features, and every later feature
    /// for a definite meaning, without any kernel.
    ///
    /// # Errors
    ///
    /// The first problem, naming its feature.
    pub fn check(&self) -> Result<(), String> {
        self.check_with(Build::new(&self.features))
    }

    /// The same for features that are carried out on a part that is there already.
    ///
    /// # Errors
    ///
    /// As [`Self::check`].
    pub fn check_on_part(&self) -> Result<(), String> {
        let mut build = Build::new(&self.features);
        // Nobody knows how far that part reaches.
        build.out.edits = true;
        build.out.bbox.include([0.0; 3]);
        if self.features.is_empty() {
            return Err("there is nothing to do".to_owned());
        }
        self.check_with(build)
    }

    fn check_with(&self, mut build: Build<'_>) -> Result<(), String> {
        if !Self::known(&self.format) {
            return Err(format!("unknown history format {}", self.format));
        }
        for (index, feature) in self.features.iter().enumerate() {
            let named = |reason: &str| format!("feature {index} ({}): {reason}", feature.name());
            // The tags of the versions are in order.
            if feature.since() > self.format.as_str() {
                return Err(named(&format!("needs {}", feature.since())));
            }
            build.add().map_err(|e| named(&e))?;
        }
        Ok(())
    }
}

/// What the history alone says about the final part's box, without any
/// kernel: exact when every feature only adds material (the box of a union
/// is the union of the boxes), otherwise an upper bound (a cut or an
/// intersection only removes material, and a blend stays inside the box of
/// the body it rounds). An edit can carry a face on to any place, and an extrusion up to a face can
/// go anywhere, so after one the box says nothing.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
#[allow(clippy::struct_excessive_bools)]
pub struct HistoryBounds {
    /// The box.
    pub bbox: Aabb,
    /// Whether the box is exact rather than an upper bound.
    pub exact: bool,
    /// The box of every cut feature's tool, in history order.
    #[serde(default)]
    pub cuts: Vec<Aabb>,
    /// Whether any feature intersects.
    #[serde(default)]
    pub intersects: bool,
    /// Whether any feature blends edges, or hollows the body.
    #[serde(default)]
    pub blends: bool,
    /// Whether any feature edits the body by its faces, or goes as far as one
    /// of them. Then the box says nothing.
    #[serde(default)]
    pub edits: bool,
}

/// The box of one extruded profile, exact: every model coordinate is linear
/// over the prism, so its extremes lie on the profile's outer loop at one of
/// the two offsets.
#[must_use]
pub fn prism_bounds(placed: &SketchProfile, from: f64, to: f64) -> Aabb {
    let f = &placed.frame;
    let mut out = Aabb::empty();
    for k in 0..3 {
        let d = [f.x[k], f.y[k]];
        let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
        for segment in &placed.profile.outer.segments {
            let (a, b) = segment.support(d);
            lo = lo.min(a);
            hi = hi.max(b);
        }
        let (h0, h1) = (f.z[k] * from, f.z[k] * to);
        out.min[k] = f.origin[k] + lo + h0.min(h1);
        out.max[k] = f.origin[k] + hi + h0.max(h1);
    }
    out
}

/// The least and greatest `a cos θ + b sin θ` for `θ` in `[from, to]`.
fn swing(a: f64, b: f64, from: f64, to: f64) -> (f64, f64) {
    let at = |angle: f64| a.mul_add(angle.cos(), b * angle.sin());
    let (s, e) = (at(from), at(to));
    let (mut lo, mut hi) = (s.min(e), s.max(e));
    let (peak, reach) = (b.atan2(a), a.hypot(b));
    for (target, value) in [(peak, reach), (peak + std::f64::consts::PI, -reach)] {
        if wrap(target - from) <= to - from {
            lo = lo.min(value);
            hi = hi.max(value);
        }
    }
    (lo, hi)
}

/// The box of one turned profile, exact: a point at height `s` along the axis
/// and distance `r ≥ 0` from it has model coordinate `o + s·d + r·c(θ)`. That
/// grows with `c`, so its extremes are the outer loop's support where `c` is
/// extreme over the angles. `None` when the axis is not beside the profile in
/// its plane.
#[must_use]
pub fn turn_bounds(placed: &SketchProfile, axis: &Axis, from: f64, to: f64) -> Option<Aabb> {
    let away = away_from_axis(placed, axis).ok()?;
    let f = &placed.frame;
    let d = axis.direction;
    let around = cross(d, away);
    let offset = sub(f.origin, axis.origin);
    let mut out = Aabb::empty();
    for k in 0..3 {
        let (least, most) = swing(away[k], around[k], from, to);
        let reach = |c: f64| {
            let along = add(scale(d, d[k]), scale(away, c));
            let (mut lo, mut hi) = (f64::INFINITY, f64::NEG_INFINITY);
            for segment in &placed.profile.outer.segments {
                let (a, b) = segment.support([dot(f.x, along), dot(f.y, along)]);
                lo = lo.min(a);
                hi = hi.max(b);
            }
            let base = axis.origin[k] + dot(offset, along);
            (base + lo, base + hi)
        };
        out.min[k] = reach(least).0;
        out.max[k] = reach(most).1;
    }
    Some(out)
}

/// The history's own bounds (see [`HistoryBounds`]); `None` when it adds
/// no material or has a feature that cannot be placed (see [`History::check`]).
#[must_use]
pub fn history_bounds(history: &History) -> Option<HistoryBounds> {
    let mut build = Build::new(&history.features);
    for _ in &history.features {
        build.place().ok()?;
    }
    build.out.bbox.is_valid().then_some(build.out)
}

/// What is known of the body without a kernel, feature by feature.
struct Build<'a> {
    features: &'a [Feature],
    /// What each feature so far stands for in a copy: itself, or the copies that it
    /// made. Nothing, when it cannot be copied.
    made: Vec<Vec<Feature>>,
    /// Every extrusion, revolution, sweep and loft so far, where it was carried out.
    solids: Vec<Feature>,
    /// How many of them there are, with the copies of those that intersect. Their boxes
    /// say nothing.
    solid: usize,
    /// How many copies there are.
    copies: usize,
    out: HistoryBounds,
}

impl<'a> Build<'a> {
    const fn new(features: &'a [Feature]) -> Self {
        Self {
            features,
            made: Vec::new(),
            solids: Vec::new(),
            solid: 0,
            copies: 0,
            out: HistoryBounds {
                bbox: Aabb::empty(),
                exact: true,
                cuts: Vec::new(),
                intersects: false,
                blends: false,
                edits: false,
            },
        }
    }

    /// Check the next feature, and carry it out.
    fn add(&mut self) -> Result<(), String> {
        self.sound(&self.features[self.made.len()])?;
        self.each(Self::sound)
    }

    fn sound(&self, feature: &Feature) -> Result<(), String> {
        // Nobody knows how far an edited body reaches.
        let everywhere = Aabb {
            min: [f64::NEG_INFINITY; 3],
            max: [f64::INFINITY; 3],
        };
        let known = if self.out.edits {
            &everywhere
        } else {
            &self.out.bbox
        };
        let body = self.out.bbox.is_valid().then_some(known);
        if matches!(feature.copied(), Some(Copied::Body)) && body.is_none() {
            return Err("there is no body to copy".to_owned());
        }
        feature.check(body)
    }

    /// Carry out the next feature without a check of what it asks for.
    fn place(&mut self) -> Result<(), String> {
        self.each(|_, _| Ok(()))
    }

    /// Carry out the next feature, or every copy that it makes after `test`.
    fn each(&mut self, test: impl Fn(&Self, &Feature) -> Result<(), String>) -> Result<(), String> {
        let feature = &self.features[self.made.len()];
        let mut made = Vec::new();
        match feature.copied() {
            None => {
                self.carry_out(feature)?;
                // Anything else would not mean the same in every copy.
                if feature.moved(&Motion::translation([0.0; 3])).is_some() {
                    made.push(feature.clone());
                }
            }
            Some(Copied::Body) => {
                let (motions, before) = (feature.motions()?, self.solids.clone());
                let solid = self.solid;
                self.count(motions.len(), solid)?;
                for motion in &motions {
                    // The body lies in the box of what was added, whatever intersected it.
                    for copy in before.iter().filter_map(|solid| solid.moved(motion)) {
                        self.carry_out(&copy)?;
                    }
                }
                self.solid = solid * (motions.len() + 1);
            }
            Some(Copied::Features { names }) => {
                let (motions, group) = (feature.motions()?, self.group(names)?);
                self.count(motions.len(), group.len())?;
                for motion in &motions {
                    for copy in group.iter().filter_map(|feature| feature.moved(motion)) {
                        test(self, &copy)?;
                        self.carry_out(&copy)?;
                        made.push(copy);
                    }
                }
            }
        }
        self.made.push(made);
        Ok(())
    }

    /// What the named features stand for, in the order of the history.
    fn group(&self, names: &[String]) -> Result<Vec<Feature>, String> {
        if names.is_empty() {
            return Err("it names nothing to copy".to_owned());
        }
        let mut found = Vec::new();
        for (k, name) in names.iter().enumerate() {
            if names[..k].contains(name) {
                return Err(format!("it names {name:?} twice"));
            }
            let earlier = &self.features[..self.made.len()];
            let mut called = (0..earlier.len()).filter(|&i| earlier[i].name() == name);
            let Some(index) = called.next() else {
                return Err(format!("no earlier feature is called {name:?}"));
            };
            if called.next().is_some() {
                return Err(format!("several earlier features are called {name:?}"));
            }
            if self.made[index].is_empty() {
                return Err(format!(
                    "{name:?} is nothing that can be copied by its name"
                ));
            }
            found.push(index);
        }
        found.sort_unstable();
        Ok(found.iter().flat_map(|&i| self.made[i].clone()).collect())
    }

    fn count(&mut self, places: usize, each: usize) -> Result<(), String> {
        self.copies = self.copies.saturating_add(places.saturating_mul(each));
        if self.copies > COPIES {
            return Err(too_many());
        }
        Ok(())
    }

    fn carry_out(&mut self, feature: &Feature) -> Result<(), String> {
        let mut tool = Aabb::empty();
        let operation = match feature {
            Feature::Extrude {
                profiles,
                operation,
                from,
                to,
                ..
            } => {
                for placed in profiles {
                    tool = tool.union(&prism_bounds(placed, *from, *to));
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
                for placed in profiles {
                    let turn = turn_bounds(placed, axis, *from, *to);
                    tool = tool.union(&turn.ok_or("the profile cannot be turned")?);
                }
                operation
            }
            // Only a kernel knows where the face is. After a cut the old box still holds everything.
            Feature::ExtrudeToFace { operation, .. } => {
                self.out.exact = false;
                self.out.blends = true;
                self.out.edits |= matches!(operation, Operation::New | Operation::Join);
                self.solids.push(feature.clone());
                self.solid += 1;
                return Ok(());
            }
            Feature::Sweep {
                profiles,
                operation,
                path,
                ..
            } => {
                for placed in profiles {
                    let sweep = sweep_bounds(placed, path);
                    tool = tool.union(&sweep.ok_or("the profile cannot be swept")?);
                }
                operation
            }
            Feature::Loft {
                sections,
                operation,
                ..
            } => {
                tool = loft_bounds(sections);
                operation
            }
            _ => {
                self.out.exact = false;
                if feature.edits() {
                    self.out.edits = true;
                } else {
                    self.out.blends = true;
                }
                return Ok(());
            }
        };
        let out = &mut self.out;
        match operation {
            Operation::New | Operation::Join => out.bbox = out.bbox.union(&tool),
            Operation::Cut => {
                out.exact = false;
                out.cuts.push(tool);
            }
            Operation::Intersect => {
                out.exact = false;
                out.intersects = true;
            }
        }
        self.solids.push(feature.clone());
        self.solid += 1;
        Ok(())
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used)]

    use super::*;

    fn square(side: f64) -> Vec<Segment> {
        let p = [[0.0, 0.0], [side, 0.0], [side, side], [0.0, side]];
        (0..4)
            .map(|i| Segment::Line {
                start: p[i],
                end: p[(i + 1) % 4],
            })
            .collect()
    }

    #[test]
    fn adjacent_regions_unite_and_a_ring_with_its_disc_is_a_disc() {
        let frame = Frame {
            origin: [0.0; 3],
            x: [1.0, 0.0, 0.0],
            y: [0.0, 1.0, 0.0],
            z: [0.0, 0.0, 1.0],
        };
        let rect = |x0: f64, x1: f64| Loop {
            segments: vec![
                Segment::Line {
                    start: [x0, 0.0],
                    end: [x1, 0.0],
                },
                Segment::Line {
                    start: [x1, 0.0],
                    end: [x1, 1.0],
                },
                Segment::Line {
                    start: [x1, 1.0],
                    end: [x0, 1.0],
                },
                Segment::Line {
                    start: [x0, 1.0],
                    end: [x0, 0.0],
                },
            ],
        };
        let placed = |outer: Loop, holes: Vec<Loop>| SketchProfile {
            frame,
            profile: Profile { outer, holes },
        };
        let merged = merge_adjacent(
            vec![
                placed(rect(0.0, 1.0), vec![]),
                placed(rect(1.0, 3.0), vec![]),
            ],
            1e-9,
        );
        assert_eq!(merged.len(), 1);
        assert!((merged[0].profile.outer.signed_area() - 3.0).abs() < 1e-12);
        assert_eq!(merged[0].profile.outer.segments.len(), 6);
        // A plate with a hole plus the disc filling it is the plate.
        let circle = |ccw| Loop {
            segments: vec![Segment::Circle {
                center: [5.0, 0.5],
                radius: 0.25,
                ccw,
            }],
        };
        let merged = merge_adjacent(
            vec![
                placed(rect(4.0, 6.0), vec![circle(false)]),
                placed(circle(true), vec![]),
            ],
            1e-9,
        );
        assert_eq!(merged.len(), 1);
        assert_eq!(merged[0].profile.holes.len(), 0);
        assert!((merged[0].profile.outer.signed_area() - 2.0).abs() < 1e-12);
        // Two squares meeting at a corner of a third: the union touches
        // itself at that corner, and comes back as two simple loops.
        let square = |x0: f64, y0: f64| Loop {
            segments: vec![
                Segment::Line {
                    start: [x0, y0],
                    end: [x0 + 1.0, y0],
                },
                Segment::Line {
                    start: [x0 + 1.0, y0],
                    end: [x0 + 1.0, y0 + 1.0],
                },
                Segment::Line {
                    start: [x0 + 1.0, y0 + 1.0],
                    end: [x0, y0 + 1.0],
                },
                Segment::Line {
                    start: [x0, y0 + 1.0],
                    end: [x0, y0],
                },
            ],
        };
        let merged = merge_adjacent(
            vec![
                placed(square(0.0, 0.0), vec![]),
                placed(square(1.0, 0.0), vec![]),
                placed(square(2.0, 1.0), vec![]),
            ],
            1e-9,
        );
        let mut areas: Vec<f64> = merged
            .iter()
            .map(|p| p.profile.outer.signed_area())
            .collect();
        areas.sort_by(f64::total_cmp);
        assert_eq!(merged.len(), 2, "{merged:?}");
        assert!((areas[0] - 1.0).abs() < 1e-12 && (areas[1] - 2.0).abs() < 1e-12);
        // Apart: unchanged.
        let apart = merge_adjacent(
            vec![
                placed(rect(0.0, 1.0), vec![]),
                placed(rect(2.0, 3.0), vec![]),
            ],
            1e-9,
        );
        assert_eq!(apart.len(), 2);
    }

    #[test]
    fn refit_puts_both_arc_ends_on_the_circle() {
        let arc = Segment::Arc {
            start: [10.0, 0.0],
            end: [0.0, 10.000_01],
            center: [0.000_003, -0.000_002],
            radius: 10.0,
            ccw: true,
        };
        let Segment::Arc {
            start,
            end,
            center,
            radius,
            ..
        } = arc.refitted()
        else {
            unreachable!()
        };
        for p in [start, end] {
            assert!(((p[0] - center[0]).hypot(p[1] - center[1]) - radius).abs() < 1e-12);
        }
        assert!((center[0] - 0.0).abs() < 1e-4 && center[1].abs() < 1e-4);
    }

    #[test]
    fn chaining_reorders_reverses_and_welds() {
        let mut parts = square(2.0);
        parts.swap(1, 3);
        parts[2] = parts[2].reversed();
        let loop_ = Loop::chain(&parts, 1e-9).unwrap();
        assert_eq!(loop_.segments.len(), 4);
        for i in 0..4 {
            assert_eq!(loop_.segments[i].end(), loop_.segments[(i + 1) % 4].start());
        }
        assert!((loop_.signed_area().abs() - 4.0).abs() < 1e-12);
        let mut open = square(2.0);
        open.pop();
        assert!(Loop::chain(&open, 1e-9).is_err());
    }

    #[test]
    fn arc_area_sweep_and_support_are_exact() {
        // A unit half-disc above the x axis: the arc runs counter-clockwise
        // from (1, 0) to (-1, 0), the diameter closes it.
        let half = Loop {
            segments: vec![
                Segment::Arc {
                    start: [1.0, 0.0],
                    end: [-1.0, 0.0],
                    center: [0.0, 0.0],
                    radius: 1.0,
                    ccw: true,
                },
                Segment::Line {
                    start: [-1.0, 0.0],
                    end: [1.0, 0.0],
                },
            ],
        };
        assert!((half.signed_area() - std::f64::consts::FRAC_PI_2).abs() < 1e-12);
        assert!((half.reversed().signed_area() + std::f64::consts::FRAC_PI_2).abs() < 1e-12);
        let arc = half.segments[0];
        assert!((arc.sweep() - std::f64::consts::PI).abs() < 1e-12);
        let (lo, hi) = arc.support([0.0, 1.0]);
        assert!(lo.abs() < 1e-12 && (hi - 1.0).abs() < 1e-12);
        let mid = arc.point_at(0.5);
        assert!(mid[0].abs() < 1e-12 && (mid[1] - 1.0).abs() < 1e-12);
        // The clockwise arc between the same ends is the lower half.
        let lower = arc.reversed().reversed();
        assert_eq!(lower, arc);
        let cw = Segment::Arc {
            start: [1.0, 0.0],
            end: [-1.0, 0.0],
            center: [0.0, 0.0],
            radius: 1.0,
            ccw: false,
        };
        let (lo, hi) = cw.support([0.0, 1.0]);
        assert!((lo + 1.0).abs() < 1e-12 && hi.abs() < 1e-12);
    }

    #[test]
    fn additive_history_bounds_are_exact() {
        let frame = Frame {
            origin: [10.0, 0.0, 0.0],
            x: [0.0, 1.0, 0.0],
            y: [0.0, 0.0, 1.0],
            z: [1.0, 0.0, 0.0],
        };
        let profile = Profile {
            outer: Loop::chain(&square(2.0), 1e-9).unwrap(),
            holes: vec![],
        }
        .oriented();
        let history = History {
            format: FORMAT.to_owned(),
            id: "t".to_owned(),
            features: vec![Feature::Extrude {
                name: "e".to_owned(),
                profiles: vec![SketchProfile { frame, profile }],
                operation: Operation::New,
                from: -1.0,
                to: 3.0,
            }],
        };
        let b = history_bounds(&history).unwrap();
        assert!(b.exact);
        assert_eq!(b.bbox.min, [9.0, 0.0, 0.0]);
        assert_eq!(b.bbox.max, [13.0, 2.0, 2.0]);
    }

    const XZ: Frame = Frame {
        origin: [0.0; 3],
        x: [1.0, 0.0, 0.0],
        y: [0.0, 0.0, 1.0],
        z: [0.0, -1.0, 0.0],
    };

    const VERTICAL: Axis = Axis {
        origin: [0.0; 3],
        direction: [0.0, 0.0, 1.0],
    };

    fn rectangle(frame: Frame, u: [f64; 2], v: [f64; 2]) -> SketchProfile {
        let p = [[u[0], v[0]], [u[1], v[0]], [u[1], v[1]], [u[0], v[1]]];
        let segments = (0..4)
            .map(|i| Segment::Line {
                start: p[i],
                end: p[(i + 1) % 4],
            })
            .collect();
        SketchProfile {
            frame,
            profile: Profile {
                outer: Loop { segments },
                holes: vec![],
            },
        }
    }

    fn turn_of(placed: SketchProfile, axis: Axis, from: f64, to: f64) -> History {
        History {
            format: FORMAT_2.to_owned(),
            id: "t".to_owned(),
            features: vec![Feature::Revolve {
                name: "r".to_owned(),
                profiles: vec![placed],
                operation: Operation::New,
                axis,
                from,
                to,
            }],
        }
    }

    fn blend_of(size: f64, edges: Vec<EdgeSelector>) -> History {
        let mut history = turn_of(
            rectangle(XZ, [2.0, 5.0], [1.0, 4.0]),
            VERTICAL,
            0.0,
            std::f64::consts::TAU,
        );
        history.features.push(Feature::Fillet {
            name: "f".to_owned(),
            radius: size,
            edges,
        });
        history
    }

    #[test]
    fn turn_bounds_are_exact_for_full_and_part_turns() {
        use std::f64::consts::{FRAC_PI_2, FRAC_PI_4, PI, TAU};
        let near = |b: &Aabb, min: P3, max: P3| {
            let want = Aabb { min, max };
            assert!(b.max_bound_difference(&want) < 1e-12, "{b:?} {want:?}");
        };
        let tube = rectangle(XZ, [2.0, 5.0], [1.0, 4.0]);
        let turn = |p: &SketchProfile, from, to| turn_bounds(p, &VERTICAL, from, to).unwrap();
        near(&turn(&tube, 0.0, TAU), [-5.0, -5.0, 1.0], [5.0, 5.0, 4.0]);
        // Right-handed about +z from the x-z plane: a quarter turn reaches +y.
        near(
            &turn(&tube, 0.0, FRAC_PI_2),
            [0.0, 0.0, 1.0],
            [5.0, 5.0, 4.0],
        );
        near(
            &turn(&tube, -FRAC_PI_2, 0.0),
            [0.0, -5.0, 1.0],
            [5.0, 0.0, 4.0],
        );
        // From 45 to 180 degrees the inner wall sets one bound in x.
        let s = std::f64::consts::FRAC_1_SQRT_2;
        near(
            &turn(&tube, FRAC_PI_4, PI),
            [-5.0, 0.0, 1.0],
            [5.0 * s, 5.0, 4.0],
        );
        // Beyond the axis the profile lies at x < 0, and turns with it.
        let left = rectangle(XZ, [-5.0, -2.0], [1.0, 4.0]);
        near(
            &turn(&left, 0.0, FRAC_PI_2),
            [-5.0, -5.0, 1.0],
            [0.0, 0.0, 4.0],
        );
        // The bounds agree with points sampled over a tilted, offset turn.
        let (c, w) = (0.6, 0.8);
        let frame = Frame {
            origin: [3.0, -2.0, 7.0],
            x: [c, 0.0, w],
            y: [0.0, 1.0, 0.0],
            z: [-w, 0.0, c],
        };
        let axis = Axis {
            origin: frame.to_world([1.0, 0.0], 0.0),
            direction: [0.0, 1.0, 0.0],
        };
        let mut placed = rectangle(frame, [3.0, 6.0], [-1.0, 2.0]);
        placed.profile.outer = Loop {
            segments: vec![Segment::Circle {
                center: [4.0, 1.0],
                radius: 2.0,
                ccw: true,
            }],
        };
        let (from, to) = (0.4, 2.9);
        let exact = turn_bounds(&placed, &axis, from, to).unwrap();
        let mut sampled = Aabb::empty();
        for i in 0..=720 {
            let p = placed.profile.outer.segments[0].point_at(f64::from(i) / 720.0);
            let q = sub(frame.to_world(p, 0.0), axis.origin);
            for j in 0..=720 {
                let (sin, cos) = (to - from).mul_add(f64::from(j) / 720.0, from).sin_cos();
                let along = scale(axis.direction, dot(q, axis.direction));
                let out = sub(q, along);
                let turned = add(scale(out, cos), scale(cross(axis.direction, out), sin));
                sampled.include(add(axis.origin, add(along, turned)));
            }
        }
        assert!(exact.max_bound_difference(&sampled) < 1e-4);
        assert!(exact.excess_of(&sampled) < 1e-12);
    }

    #[test]
    fn a_history_is_checked_against_its_version() {
        use std::f64::consts::{FRAC_PI_2, TAU};
        let tube = rectangle(XZ, [2.0, 5.0], [1.0, 4.0]);
        let good = turn_of(tube.clone(), VERTICAL, 0.0, TAU);
        assert_eq!(good.check(), Ok(()));
        let b = history_bounds(&good).unwrap();
        assert!(b.exact && !b.blends);
        // A solid touching its axis is fine; one crossing it is not.
        let solid = turn_of(rectangle(XZ, [0.0, 5.0], [0.0, 1.0]), VERTICAL, 0.0, TAU);
        assert_eq!(solid.check(), Ok(()));
        let mut old = good;
        old.format = FORMAT.to_owned();
        assert!(
            old.check()
                .unwrap_err()
                .contains("needs lupabench.history/2")
        );
        old.format = "lupabench.history/4".to_owned();
        assert!(old.check().unwrap_err().contains("unknown history format"));
        let axis = |origin, direction| Axis { origin, direction };
        for (history, why) in [
            (
                turn_of(
                    rectangle(XZ, [-1.0, 5.0], [0.0, 1.0]),
                    VERTICAL,
                    0.0,
                    FRAC_PI_2,
                ),
                "crosses the axis",
            ),
            (
                turn_of(
                    tube.clone(),
                    axis([0.0, 1.0, 0.0], [0.0, 0.0, 1.0]),
                    0.0,
                    1.0,
                ),
                "not in the sketch plane",
            ),
            (
                turn_of(tube.clone(), axis([0.0; 3], [0.0, 1.0, 0.0]), 0.0, 1.0),
                "not in the sketch plane",
            ),
            (
                turn_of(tube.clone(), axis([0.0; 3], [0.0, 0.0, 2.0]), 0.0, 1.0),
                "not a unit vector",
            ),
            (turn_of(tube.clone(), VERTICAL, 1.0, 1.0), "one turn"),
            (turn_of(tube.clone(), VERTICAL, 0.0, 6.3), "one turn"),
            (turn_of(tube, VERTICAL, f64::NAN, 1.0), "not finite"),
            (blend_of(0.0, vec![EdgeSelector::All]), "not positive"),
            (blend_of(f64::NAN, vec![EdgeSelector::All]), "not positive"),
            (blend_of(1.0, vec![]), "no edges"),
            (
                blend_of(
                    1.0,
                    vec![EdgeSelector::Extreme {
                        direction: [1.0, 1.0, 0.0],
                    }],
                ),
                "not a unit vector",
            ),
        ] {
            let error = history.check().unwrap_err();
            assert!(error.contains(why), "{error} lacks {why}");
        }
        let mut first = blend_of(1.0, vec![EdgeSelector::All]);
        first.features.remove(0);
        assert!(first.check().unwrap_err().contains("no body to blend"));
        // A cut leaves nothing to blend either.
        let mut hollow = blend_of(1.0, vec![EdgeSelector::All]);
        if let Feature::Revolve { operation, .. } = &mut hollow.features[0] {
            *operation = Operation::Cut;
        }
        assert!(hollow.check().unwrap_err().contains("no body to blend"));
    }

    #[test]
    fn an_edge_cannot_pass_through_a_point_outside_the_body() {
        // The tube reaches 5 mm from its axis, between heights 1 and 4 mm.
        let through = |point| blend_of(0.1, vec![EdgeSelector::Through { point }]).check();
        assert_eq!(through([5.0, 0.0, 4.0]), Ok(()));
        assert_eq!(through([5.000_000_5, 0.0, 4.0]), Ok(()));
        for point in [[5.001, 0.0, 4.0], [0.0, 0.0, 0.9], [100.0, 100.0, 100.0]] {
            assert!(through(point).unwrap_err().contains("outside the body"));
        }
        // A nearest edge may be named from anywhere.
        let point = [100.0, 100.0, 100.0];
        let nearest = blend_of(0.1, vec![EdgeSelector::Nearest { point }]);
        assert_eq!(nearest.check(), Ok(()));
    }

    #[test]
    fn a_blend_leaves_an_upper_bound() {
        let history = blend_of(0.5, vec![EdgeSelector::All]);
        assert_eq!(history.check(), Ok(()));
        let b = history_bounds(&history).unwrap();
        assert!(!b.exact && b.blends && !b.intersects && b.cuts.is_empty());
        assert_eq!(b.bbox.max[2], 4.0);
    }

    #[test]
    fn version_two_features_have_a_stable_json_form() {
        let text = r#"{"format":"lupabench.history/2","id":"t","features":[
            {"type":"revolve","name":"r","operation":"new","from":0.0,"to":1.5,
             "axis":{"origin":[0,0,0],"direction":[0,0,1]},
             "profiles":[{"frame":{"origin":[0,0,0],"x":[1,0,0],"y":[0,0,1],"z":[0,-1,0]},
               "profile":{"outer":{"segments":[
                 {"type":"circle","center":[4,0],"radius":1,"ccw":true}]}}}]},
            {"type":"fillet","name":"f","radius":0.1,"edges":[{"type":"all"},
              {"type":"through","point":[4,0,1]},{"type":"nearest","point":[1,2,3]}]},
            {"type":"chamfer","name":"c","distance":0.1,"edges":[
              {"type":"parallel","direction":[0,0,1]},{"type":"extreme","direction":[0,0,-1]},
              {"type":"face","direction":[1,0,0]}]}]}"#;
        let history: History = serde_json::from_str(text).unwrap();
        assert_eq!(history.check(), Ok(()));
        let names: Vec<&str> = history.features.iter().map(Feature::name).collect();
        assert_eq!(names, ["r", "f", "c"]);
        let again: History =
            serde_json::from_str(&serde_json::to_string(&history).unwrap()).unwrap();
        assert_eq!(again, history);
    }
    /// The tube of [`turn_of`], and a cut and a blend beside it.
    fn group() -> History {
        let mut history = blend_of(
            0.1,
            vec![EdgeSelector::Through {
                point: [5.0, 0.0, 4.0],
            }],
        );
        history.format = FORMAT_3.to_owned();
        let frame = Frame {
            origin: [3.0, 1.0, 0.0],
            x: [1.0, 0.0, 0.0],
            y: [0.0, 1.0, 0.0],
            z: [0.0, 0.0, 1.0],
        };
        history.features.push(Feature::Extrude {
            name: "cut".to_owned(),
            profiles: vec![rectangle(frame, [0.0, 1.0], [0.0, 2.0])],
            operation: Operation::Cut,
            from: -1.0,
            to: 6.0,
        });
        history
    }

    fn row(name: &str, of: Copied, step: P3, count: u32) -> Feature {
        Feature::LinearPattern {
            name: name.to_owned(),
            of,
            along: vec![Stride { step, count }],
        }
    }

    fn names(names: &[&str]) -> Copied {
        Copied::Features {
            names: names.iter().map(|n| (*n).to_owned()).collect(),
        }
    }

    #[test]
    fn a_moved_feature_is_the_feature_moved() {
        // Points of the sweeps, before and after. A reflection turns every hand round.
        let points = |feature: &Feature| -> Vec<P3> {
            let (Feature::Extrude {
                profiles, from, to, ..
            }
            | Feature::Revolve {
                profiles, from, to, ..
            }) = feature
            else {
                unreachable!()
            };
            let f = &profiles[0].frame;
            let handed = sub(cross(f.x, f.y), f.z);
            assert!(norm(handed) < 1e-12);
            let mut out = Vec::new();
            for (u, v, t) in [(2.0, 1.0, 0.0), (5.0, 4.0, 1.0), (3.0, 1.5, 0.3)] {
                let flat = |h| f.to_world([u, v], h);
                let at = (to - from).mul_add(t, *from);
                out.push(if let Feature::Revolve { axis, .. } = feature {
                    Motion::rotation(axis.origin, axis.direction, at).point(flat(0.0))
                } else {
                    flat(at)
                });
            }
            out
        };
        let mut part = turn_of(rectangle(XZ, [2.0, 5.0], [1.0, 4.0]), VERTICAL, 0.3, 1.0);
        part.features.push(group().features.remove(2));
        let along = [0.6, 0.0, 0.8];
        let origin = [7.0, -2.0, 1.0];
        for motion in [
            Motion::translation([1.0, 2.0, 3.0]),
            Motion::rotation(origin, along, 2.0),
            Motion::reflection(origin, along),
        ] {
            for feature in &part.features {
                let moved = feature.moved(&motion).unwrap();
                // A reflected one is swept from the other end. The third point is no end.
                let mut back = feature.clone();
                if let (true, Feature::Extrude { from, to, .. }) = (motion.reflects(), &mut back) {
                    std::mem::swap(from, to);
                }
                let want: Vec<P3> = points(&back).iter().map(|p| motion.point(*p)).collect();
                for (a, b) in points(&moved).iter().zip(&want) {
                    assert!(norm(sub(*a, *b)) < 1e-12, "{motion:?} {a:?} {b:?}");
                }
                assert_eq!(
                    History {
                        features: vec![moved],
                        ..part.clone()
                    }
                    .check(),
                    Ok(())
                );
            }
        }
        assert!(Motion::reflection(origin, along).reflects());
        assert_eq!(
            Motion::rotation([1.0, 0.0, 0.0], [0.0, 0.0, 1.0], 0.0).point(origin),
            origin
        );
        let quarter = Motion::rotation(
            [1.0, 0.0, 0.0],
            [0.0, 0.0, 1.0],
            std::f64::consts::FRAC_PI_2,
        );
        assert!(norm(sub(quarter.point([2.0, 0.0, 5.0]), [1.0, 1.0, 5.0])) < 1e-15);
    }

    #[test]
    fn copies_have_exact_bounds_and_an_order() {
        let mut history = turn_of(
            rectangle(XZ, [2.0, 5.0], [1.0, 4.0]),
            VERTICAL,
            0.0,
            std::f64::consts::TAU,
        );
        history.format = FORMAT_3.to_owned();
        history.features.push(Feature::LinearPattern {
            name: "grid".to_owned(),
            of: names(&["r"]),
            along: vec![
                Stride {
                    step: [20.0, 0.0, 0.0],
                    count: 3,
                },
                Stride {
                    step: [0.0, 0.0, 10.0],
                    count: 2,
                },
            ],
        });
        assert_eq!(history.check(), Ok(()));
        let b = history_bounds(&history).unwrap();
        assert!(b.exact);
        assert_eq!(
            (b.bbox.min, b.bbox.max),
            ([-5.0, -5.0, 1.0], [45.0, 5.0, 14.0])
        );
        // A pattern that is copied makes its copies again, and not their original.
        history
            .features
            .push(row("again", names(&["grid"]), [0.0, 30.0, 0.0], 2));
        let mut build = Build::new(&history.features);
        for _ in &history.features {
            build.add().unwrap();
        }
        assert_eq!(
            build.made.iter().map(Vec::len).collect::<Vec<_>>(),
            [1, 5, 5]
        );
        let at = |f: &Feature| match f {
            Feature::Revolve { axis, .. } => axis.origin,
            _ => unreachable!(),
        };
        let grid: Vec<P3> = build.made[1].iter().map(at).collect();
        assert_eq!(
            grid,
            [
                [20.0, 0.0, 0.0],
                [40.0, 0.0, 0.0],
                [0.0, 0.0, 10.0],
                [20.0, 0.0, 10.0],
                [40.0, 0.0, 10.0]
            ]
        );
        assert_eq!(at(&build.made[2][0]), [20.0, 30.0, 0.0]);
        // So does a copy of the body, with all that is in it. Its cuts are cuts.
        let mut history = group();
        history
            .features
            .push(row("cuts", names(&["cut"]), [0.0, 1.0, 0.0], 2));
        history.features.push(Feature::Mirror {
            name: "m".to_owned(),
            of: Copied::Body,
            plane: Plane {
                origin: [-10.0, 0.0, 0.0],
                normal: [1.0, 0.0, 0.0],
            },
        });
        assert_eq!(history.check(), Ok(()));
        let b = history_bounds(&history).unwrap();
        assert!(!b.exact && b.blends && !b.intersects);
        assert_eq!(
            (b.bbox.min[0], b.bbox.max[0], b.cuts.len()),
            (-25.0, 5.0, 4)
        );
        assert_eq!(
            (b.cuts[3].min, b.cuts[3].max),
            ([-24.0, 2.0, -1.0], [-23.0, 4.0, 6.0])
        );
        // Copies come in the order of the history, whatever the order of their names.
        let mut history = group();
        history
            .features
            .push(row("both", names(&["cut", "f"]), [0.0, 0.0, 0.0], 2));
        assert!(history.check().unwrap_err().contains("no length"));
        history.features.pop();
        history
            .features
            .push(row("both", names(&["cut", "f"]), [1e-7, 0.0, 0.0], 2));
        let mut build = Build::new(&history.features);
        for _ in &history.features {
            build.add().unwrap();
        }
        let order: Vec<&str> = build.made[3].iter().map(Feature::name).collect();
        assert_eq!(order, ["f", "cut"]);
    }

    #[test]
    fn an_edit_is_checked_and_leaves_the_box_open() {
        let text = r#"[
            {"type":"move_faces","name":"up","faces":[{"type":"extreme","direction":[0,0,1]}],"by":[0,0,40]},
            {"type":"delete_faces","name":"d","faces":[{"type":"through","point":[5,0,2]}]},
            {"type":"resize_hole","name":"h","faces":[{"type":"through","point":[2,0,2]}],"radius":3},
            {"type":"resize_fillet","name":"rounder","faces":[{"type":"through","point":[2,0,2]}],"radius":0.2},
            {"type":"resize_chamfer","name":"less","faces":[{"type":"through","point":[2,0,2]}],"distance":0.2}]"#;
        let edits: Vec<Feature> = serde_json::from_str(text).unwrap();
        let far = FaceSelector::Through {
            point: [2.0, 0.0, 42.0],
        };
        let after = |edits: &[Feature]| {
            let mut history = group();
            history.features.extend(edits.iter().cloned());
            history
        };
        for edit in &edits {
            let history = after(std::slice::from_ref(edit));
            assert_eq!(history.check(), Ok(()), "{edit:?}");
            assert!(edit.edits() && !history.features[0].edits());
            // Nothing can copy it by its name.
            let mut copied = history.clone();
            copied
                .features
                .push(row("p", names(&[edit.name()]), [9.0, 0.0, 0.0], 2));
            assert!(copied.check().unwrap_err().contains("nothing that can be"));
            let mut old = history.clone();
            old.format = FORMAT_2.to_owned();
            assert!(old.check().unwrap_err().contains("needs"));
            // The part may reach any place now, so a later step may look for a face there.
            assert!(!history_bounds(&history).unwrap().exact);
            assert!(history_bounds(&history).unwrap().edits);
            let later = after(&[
                edit.clone(),
                Feature::DeleteFaces {
                    name: "later".to_owned(),
                    faces: vec![far],
                },
            ]);
            assert_eq!(later.check(), Ok(()));
        }
        let mut copied = after(&edits);
        copied
            .features
            .push(row("p", Copied::Body, [99.0, 0.0, 0.0], 2));
        assert_eq!(copied.check(), Ok(()));

        let top = vec![FaceSelector::Extreme {
            direction: [0.0, 0.0, 1.0],
        }];
        let moved = |faces, by| Feature::MoveFaces {
            name: "m".to_owned(),
            faces,
            by,
        };
        let hole = |faces, radius| Feature::ResizeHole {
            name: "h".to_owned(),
            faces,
            radius,
        };
        let up = [0.0, 0.0, 1.0];
        for (edit, why) in [
            (moved(vec![], up), "no faces"),
            (moved(top.clone(), [0.0; 3]), "nowhere"),
            (moved(top.clone(), [0.0, f64::NAN, 0.0]), "not finite"),
            (moved(vec![far], up), "outside the body"),
            (
                moved(
                    vec![FaceSelector::Extreme {
                        direction: [0.0, 0.0, 2.0],
                    }],
                    up,
                ),
                "not a unit vector",
            ),
            (hole(top.clone(), 0.0), "not positive"),
            (hole(top, f64::INFINITY), "not positive"),
            (hole(vec![], 1.0), "no faces"),
        ] {
            let error = after(std::slice::from_ref(&edit)).check().unwrap_err();
            assert!(error.contains(why), "{error}: {edit:?}");
            let alone = History {
                features: vec![edit],
                ..group()
            };
            let error = alone.check().unwrap_err();
            assert!(error.contains("no body") || error.contains(why), "{error}");
        }
    }

    #[test]
    #[allow(clippy::too_many_lines)]
    fn a_pattern_or_a_shell_without_a_definite_meaning_is_rejected() {
        let with = |feature: Feature| {
            let mut history = group();
            history.features.push(feature);
            history.check()
        };
        let far = [100.0, 0.0, 0.0];
        let around = |axis, angle, count| Feature::CircularPattern {
            name: "c".to_owned(),
            of: names(&["cut"]),
            axis,
            angle,
            count,
        };
        let shell = |thickness, open| Feature::Shell {
            name: "s".to_owned(),
            thickness,
            open,
        };
        let mirror = |normal| Feature::Mirror {
            name: "m".to_owned(),
            of: names(&["cut"]),
            plane: Plane {
                origin: [0.0; 3],
                normal,
            },
        };
        let two = |a, b| Feature::LinearPattern {
            name: "g".to_owned(),
            of: names(&["cut"]),
            along: vec![Stride { step: a, count: 2 }, Stride { step: b, count: 2 }],
        };
        let x = [1.0, 0.0, 0.0];
        let two_ways = |a, b| Feature::LinearPattern {
            name: "g".to_owned(),
            of: names(&["cut"]),
            along: vec![
                Stride { step: x, count: a },
                Stride {
                    step: [0.0, 1.0, 0.0],
                    count: b,
                },
            ],
        };
        for good in [
            row("p", names(&["r", "f", "cut"]), far, 2),
            row("p", names(&["cut"]), far, 10_001),
            row("p", Copied::Body, far, 5_001),
            around(VERTICAL, -std::f64::consts::TAU / 10_001.0, 10_001),
            around(VERTICAL, 2.0, 4),
            around(VERTICAL, std::f64::consts::TAU - 2e-9, 2),
            mirror(x),
            two(x, [0.0, 1e-3, 0.0]),
            two(x, [2.0, 4e-9, 0.0]),
            two_ways(73, 137),
            shell(1.0, vec![]),
            shell(
                1.0,
                vec![FaceSelector::Through {
                    point: [5.0, 0.0, 2.0],
                }],
            ),
        ] {
            assert_eq!(with(good.clone()), Ok(()), "{good:?}");
        }
        for (feature, why) in [
            (row("p", names(&[]), far, 2), "names nothing"),
            (row("p", names(&["cut", "cut"]), far, 2), "twice"),
            (row("p", names(&["p"]), far, 2), "no earlier feature"),
            (row("p", names(&["cut"]), far, 1), "less than two"),
            (
                row("p", names(&["cut"]), far, 10_002),
                "more than 10000 copies",
            ),
            (
                row("p", names(&["cut"]), far, u32::MAX),
                "more than 10000 copies",
            ),
            (around(VERTICAL, 1e-4, 10_002), "more than 10000 copies"),
            (two_ways(2, 5_001), "more than 10000 copies"),
            (row("p", Copied::Body, far, 5_002), "more than 10000 copies"),
            (row("p", names(&["cut"]), [f64::NAN; 3], 2), "not finite"),
            (row("p", names(&["f"]), far, 2), "outside the body"),
            (two(x, [-2.0, 0.0, 0.0]), "parallel"),
            (two(x, [2.0, 1e-9, 0.0]), "parallel"),
            (around(VERTICAL, 0.0, 2), "zero"),
            (around(VERTICAL, 1.0, 1), "less than two"),
            (around(VERTICAL, 2.0, 5), "more than once"),
            (
                around(VERTICAL, std::f64::consts::TAU - 5e-10, 2),
                "more than once",
            ),
            (around(VERTICAL, std::f64::consts::PI, 3), "more than once"),
            (
                around(
                    Axis {
                        direction: far,
                        ..VERTICAL
                    },
                    1.0,
                    2,
                ),
                "not a unit vector",
            ),
            (mirror(far), "not a unit vector"),
            (shell(0.0, vec![]), "not positive"),
            (
                shell(1.0, vec![FaceSelector::Through { point: far }]),
                "outside the body",
            ),
            (
                shell(1.0, vec![FaceSelector::Extreme { direction: far }]),
                "not a unit vector",
            ),
            (
                Feature::LinearPattern {
                    name: "p".to_owned(),
                    of: Copied::Body,
                    along: vec![],
                },
                "one or two directions",
            ),
        ] {
            let error = with(feature).unwrap_err();
            assert!(error.contains(why), "{error} lacks {why}");
        }
        // What cannot be named, and a name that two features have.
        let rename = |change: fn(&mut History)| {
            let mut history = group();
            change(&mut history);
            history
                .features
                .push(row("p", names(&["f"]), [0.0, 0.0, 1e-7], 2));
            history.check().unwrap_err()
        };
        assert!(rename(|h| drop(h.features.remove(1))).contains("no earlier"));
        for (change, why) in [
            (
                (|h| {
                    if let Feature::Fillet { edges, .. } = &mut h.features[1] {
                        edges.push(EdgeSelector::All);
                    }
                }) as fn(&mut History),
                "nothing that can be copied",
            ),
            (
                |h| {
                    if let Feature::Extrude { name, .. } = &mut h.features[2] {
                        "f".clone_into(name);
                    }
                },
                "several earlier features",
            ),
            (
                |h| h.features[1] = row("f", Copied::Body, [9.0, 0.0, 0.0], 2),
                "nothing that can be copied",
            ),
            (
                |h| {
                    h.features[1] = Feature::Shell {
                        name: "f".to_owned(),
                        thickness: 1.0,
                        open: vec![],
                    };
                },
                "nothing that can be copied",
            ),
            (
                |h| {
                    if let Feature::Extrude {
                        name, operation, ..
                    } = &mut h.features[2]
                    {
                        "f".clone_into(name);
                        *operation = Operation::Intersect;
                    }
                    h.features.remove(1);
                },
                "nothing that can be copied",
            ),
        ] {
            let error = rename(change);
            assert!(error.contains(why), "{error} lacks {why}");
        }
        // The copies of all features count together.
        let mut many = group();
        for k in 0..3 {
            many.features
                .push(row(&format!("p{k}"), names(&["cut"]), far, 4_000));
        }
        assert!(many.check().unwrap_err().contains("more than 10000 copies"));
        assert!(history_bounds(&many).is_none());
        // Also those of what intersects, which has no copies to look at.
        let mut twice = group();
        if let Feature::Extrude { operation, .. } = &mut twice.features[2] {
            *operation = Operation::Intersect;
        }
        twice.features.push(row("p", Copied::Body, far, 100));
        twice.features.push(row("q", Copied::Body, far, 49));
        assert_eq!(twice.check(), Ok(()));
        twice.features[4] = row("q", Copied::Body, far, 51);
        assert!(
            twice
                .check()
                .unwrap_err()
                .contains("more than 10000 copies")
        );
        // An older version has none of this, and a first feature nothing to work on.
        let mut old = group();
        old.features.push(shell(1.0, vec![]));
        old.format = FORMAT_2.to_owned();
        assert!(
            old.check()
                .unwrap_err()
                .contains("needs lupabench.history/3")
        );
        for first in [shell(1.0, vec![]), row("p", Copied::Body, far, 2)] {
            let alone = History {
                features: vec![first],
                ..group()
            };
            assert!(alone.check().unwrap_err().contains("there is no body to"));
        }
    }

    #[test]
    fn version_three_features_have_a_stable_json_form() {
        let text = r#"{"format":"lupabench.history/3","id":"t","features":[
            {"type":"extrude","name":"e","operation":"new","from":0.0,"to":1.0,
             "profiles":[{"frame":{"origin":[0,0,0],"x":[1,0,0],"y":[0,1,0],"z":[0,0,1]},
               "profile":{"outer":{"segments":[
                 {"type":"circle","center":[4,0],"radius":1,"ccw":true}]}}}]},
            {"type":"linear_pattern","name":"l","of":{"type":"features","names":["e"]},
             "along":[{"step":[20,0,0],"count":5},{"step":[0,15,0],"count":3}]},
            {"type":"circular_pattern","name":"c","of":{"type":"features","names":["e","l"]},
             "axis":{"origin":[0,0,0],"direction":[0,0,1]},"angle":-0.5,"count":6},
            {"type":"mirror","name":"m","of":{"type":"body"},
             "plane":{"origin":[0,0,0],"normal":[1,0,0]}},
            {"type":"shell","name":"s","thickness":0.1,"open":[
              {"type":"extreme","direction":[0,0,1]},{"type":"through","point":[4,0,0]}]},
            {"type":"extrude_to_face","name":"u","operation":"join","from":-3.0,
             "face":{"type":"through","point":[4,0,1]},
             "profiles":[{"frame":{"origin":[4,0,9],"x":[1,0,0],"y":[0,-1,0],"z":[0,0,-1]},
               "profile":{"outer":{"segments":[
                 {"type":"circle","center":[0,0],"radius":0.5,"ccw":true}]}}}]},
            {"type":"sweep","name":"w","operation":"cut","path":[
              {"type":"line","start":[4,0,0],"end":[4,0,3]},
              {"type":"arc","start":[4,0,3],"end":[7,0,6],"center":[7,0,3],"normal":[0,1,0]}],
             "profiles":[{"frame":{"origin":[4,0,0],"x":[1,0,0],"y":[0,1,0],"z":[0,0,1]},
               "profile":{"outer":{"segments":[
                 {"type":"circle","center":[0,0],"radius":0.5,"ccw":true}]}}}]},
            {"type":"loft","name":"o","operation":"new","sections":[
              {"frame":{"origin":[4,0,0],"x":[1,0,0],"y":[0,1,0],"z":[0,0,1]},
               "profile":{"outer":{"segments":[
                 {"type":"circle","center":[0,0],"radius":0.5,"ccw":true}]}}},
              {"point":[4,0,5]}]},
            {"type":"unequal_chamfer","name":"a","distance":0.2,"other":0.1,
             "faces":[{"type":"extreme","direction":[0,0,1]}],"edges":[{"type":"all"}]},
            {"type":"unequal_chamfer","name":"b","distance":0.2,"angle":0.5,
             "faces":[{"type":"extreme","direction":[0,0,1]}],"edges":[{"type":"all"}]},
            {"type":"draft","name":"d","angle":-0.05,"plane":{"origin":[0,0,0],"normal":[0,0,1]},
             "faces":[{"type":"through","point":[5,0,0.5]}]}]}"#;
        let history: History = serde_json::from_str(text).unwrap();
        assert_eq!(history.check(), Ok(()));
        let again: History =
            serde_json::from_str(&serde_json::to_string(&history).unwrap()).unwrap();
        assert_eq!(again, history);
        // Nothing is written that is not there.
        let chamfer = serde_json::to_string(&history.features[8]).unwrap();
        assert!(chamfer.contains("other") && !chamfer.contains("angle"));
    }

    #[test]
    fn features_that_need_a_face_are_checked() {
        let with = |features: &[&str]| {
            let mut history = group();
            for text in features {
                history.features.push(serde_json::from_str(text).unwrap());
            }
            history
        };
        let upto = r#"{"type":"extrude_to_face","name":"new","operation":"join","from":1.0,
            "face":{"type":"through","point":[5,0,2]},
            "profiles":[{"frame":{"origin":[4,0,9],"x":[1,0,0],"y":[0,-1,0],"z":[0,0,-1]},
              "profile":{"outer":{"segments":[
                {"type":"circle","center":[0,0],"radius":0.5,"ccw":true}]}}}]}"#;
        let chamfer = r#"{"type":"unequal_chamfer","name":"new","distance":0.2,"other":0.1,
            "faces":[{"type":"through","point":[5,0,2]}],
            "edges":[{"type":"through","point":[5,0,4]}]}"#;
        let draft = r#"{"type":"draft","name":"new","angle":-0.05,
            "plane":{"origin":[0,0,0],"normal":[0,0,1]},
            "faces":[{"type":"through","point":[5,0,2]}]}"#;
        let copy = r#"{"type":"mirror","name":"copy","of":{"type":"features","names":["new"]},
            "plane":{"origin":[0,0,0],"normal":[1,0,0]}}"#;
        let far = r#"{"type":"delete_faces","name":"later",
            "faces":[{"type":"through","point":[5,0,99]}]}"#;
        for (text, copied, open) in [
            (upto, true, true),
            (chamfer, true, false),
            (draft, false, true),
        ] {
            let part = with(&[text]);
            assert_eq!(part.check(), Ok(()));
            let bounds = history_bounds(&part).unwrap();
            assert_eq!((bounds.exact, bounds.edits), (false, open));
            assert_eq!(with(&[text, copy]).check().is_ok(), copied);
            // Only when the part may reach any place, a later step may look for a face there.
            assert_eq!(with(&[text, far]).check().is_ok(), open);
            assert!(
                with(&[&text.replace("[5,0,2]", "[50,0,2]")])
                    .check()
                    .is_err()
            );
            let mut alone = with(&[text]);
            alone.features.drain(..group().features.len());
            assert!(alone.check().unwrap_err().contains("no body"));
            let mut old = with(&[text]);
            old.format = FORMAT_2.to_owned();
            assert!(old.check().is_err());
        }
        // A cut leaves no more than there was, however far it goes.
        let cut = with(&[&upto.replace("join", "cut")]);
        let (now, before) = (history_bounds(&cut), history_bounds(&group()));
        let (now, before) = (now.unwrap(), before.unwrap());
        assert_eq!(
            (now.bbox, now.edits, now.blends),
            (before.bbox, false, true)
        );
        // An intersection cannot be copied, and neither can a face that is another one elsewhere.
        for (from, to) in [
            (r#""join""#, r#""intersect""#),
            (
                r#"{"type":"through","point":[5,0,2]}"#,
                r#"{"type":"extreme","direction":[0,0,1]}"#,
            ),
        ] {
            let text = upto.replace(from, to);
            assert_eq!(with(&[&text]).check(), Ok(()));
            assert!(with(&[&text, copy]).check().is_err());
        }
        for (text, from, to, why) in [
            (upto, "\"from\":1.0", "\"from\":1e999", "finite"),
            (chamfer, "\"other\":0.1", "\"other\":0.0", "not positive"),
            (chamfer, "\"other\":0.1", "\"angle\":0.0", "between 0"),
            (chamfer, "\"other\":0.1", "\"angle\":3.2", "between 0"),
            (
                chamfer,
                "\"other\":0.1",
                "\"other\":0.1,\"angle\":0.5",
                "not one of",
            ),
            (chamfer, ",\"other\":0.1", "", "not one of"),
            (chamfer, "0.2", "-0.2", "not positive"),
            (draft, "-0.05", "0.0", "lean"),
            (draft, "-0.05", "1.6", "lean"),
            (draft, "[0,0,1]", "[0,0,2]", "unit"),
        ] {
            assert!(text.contains(from));
            let Ok(feature) = serde_json::from_str(&text.replace(from, to)) else {
                assert_eq!(why, "finite");
                continue;
            };
            let mut part = group();
            part.features.push(feature);
            let found = part.check().unwrap_err();
            assert!(found.contains(why), "{found} is not {why}");
        }
        // A selector that names nothing at all.
        for text in [chamfer, draft] {
            let bare = text.replace(r#"{"type":"through","point":[5,0,2]}"#, "");
            assert!(with(&[&bare]).check().unwrap_err().contains("no faces"));
        }
    }
}
