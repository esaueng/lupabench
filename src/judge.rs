//! The judge: compares a kernel's measured result with the reference, with
//! no kernel of its own. Everything it reads is protocol data (properties
//! and meshes), so the judge stays independent of the kernel under test.

use serde::{Deserialize, Serialize};

use crate::corpus::SplitMix64;
use crate::geom::{Aabb, P3, add, scale};
use crate::history::HistoryBounds;
use crate::measure::Own;
use crate::mesh::{Indexed, Mesh};
use crate::protocol::Body;

/// A case's outcome.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Verdict {
    /// Every check within the strict tolerances.
    Match,
    /// Every check within the loose tolerances (or only topology counts
    /// differ).
    MatchLoose,
    /// A valid-looking wrong answer, or an invalid one.
    Mismatch,
    /// The kernel refused with a typed error.
    Refused,
    /// The history uses something the kernel (or phase) does not replay.
    UnsupportedFeature,
    /// The kernel's adapter crashed.
    Crash,
    /// The kernel's adapter ran out of time.
    Timeout,
    /// The reference is unusable: missing, unreadable, invalid, or not what
    /// its own history builds (the dataset lost something). Never charged to
    /// the kernel.
    ReferenceInvalid,
}

impl Verdict {
    /// Kebab-case name.
    #[must_use]
    pub const fn name(self) -> &'static str {
        match self {
            Self::Match => "match",
            Self::MatchLoose => "match-loose",
            Self::Mismatch => "mismatch",
            Self::Refused => "refused",
            Self::UnsupportedFeature => "unsupported-feature",
            Self::Crash => "crash",
            Self::Timeout => "timeout",
            Self::ReferenceInvalid => "reference-invalid",
        }
    }

    /// Every verdict, in report order.
    pub const ALL: [Self; 8] = [
        Self::Match,
        Self::MatchLoose,
        Self::Mismatch,
        Self::Refused,
        Self::UnsupportedFeature,
        Self::Crash,
        Self::Timeout,
        Self::ReferenceInvalid,
    ];

    /// Whether the part was reproduced (strictly or loosely).
    #[must_use]
    pub const fn reproduced(self) -> bool {
        matches!(self, Self::Match | Self::MatchLoose)
    }

    /// Rank for the gate: higher is better. A reference-invalid case is
    /// outside the score and ranks with nothing.
    #[must_use]
    pub const fn rank(self) -> u8 {
        match self {
            Self::Match => 4,
            Self::MatchLoose => 3,
            Self::Refused | Self::UnsupportedFeature => 2,
            Self::Timeout => 1,
            Self::Mismatch | Self::Crash | Self::ReferenceInvalid => 0,
        }
    }
}

/// How good a returned part is. A grade stands beside the verdict and never
/// changes it. It also counts the case's test points, and it ignores how a
/// kernel splits a shape into faces.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Grade {
    /// Within the strict tolerances, with no test point wrong.
    Right,
    /// Within the loose tolerances only, with no test point wrong.
    Close,
    /// The kernel calls the part valid, and a test point is wrong or a check
    /// is past its loose tolerance.
    Wrong,
    /// The kernel itself calls the part invalid.
    Invalid,
}

impl Grade {
    /// Every grade, best first.
    pub const ALL: [Self; 4] = [Self::Right, Self::Close, Self::Wrong, Self::Invalid];

    /// Kebab-case name.
    #[must_use]
    pub const fn name(self) -> &'static str {
        match self {
            Self::Right => "right",
            Self::Close => "close",
            Self::Wrong => "wrong",
            Self::Invalid => "invalid",
        }
    }

    /// Rank for the gate: higher is better. A wrong part that its kernel stands behind is
    /// worse than one that the kernel itself calls invalid.
    #[must_use]
    pub const fn rank(self) -> u8 {
        match self {
            Self::Right => 3,
            Self::Close => 2,
            Self::Invalid => 1,
            Self::Wrong => 0,
        }
    }
}

/// What is wrong with a returned part that is not graded right.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Fault {
    /// The part has another shape than the reference.
    Shape,
    /// The mesh has the right shape, and a number that the kernel reports is wrong.
    Number,
    /// The mesh cannot be used, or it folds over itself. The part behind it may be right.
    Mesh,
    /// The difference is too small to tell, or the mesh was not measured.
    Undecided,
}

impl Fault {
    /// Every fault, in report order.
    pub const ALL: [Self; 4] = [Self::Shape, Self::Number, Self::Mesh, Self::Undecided];

    /// Kebab-case name.
    #[must_use]
    pub const fn name(self) -> &'static str {
        match self {
            Self::Shape => "shape",
            Self::Number => "number",
            Self::Mesh => "mesh",
            Self::Undecided => "undecided",
        }
    }

    /// The same in words, for a report.
    #[must_use]
    pub const fn text(self) -> &'static str {
        match self {
            Self::Shape => "The shape",
            Self::Number => "Only a number that the kernel reports",
            Self::Mesh => "The mesh: open, inside out or folded over itself",
            Self::Undecided => "Not clear",
        }
    }
}

/// Tolerances, relative to the reference box's diagonal or value.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Tolerances {
    /// Strict relative tolerance on box bounds, volume and area.
    pub strict: f64,
    /// Loose relative tolerance on box bounds, volume and area.
    pub loose: f64,
    /// Loose two-way surface distance, relative to the diagonal.
    pub loose_distance: f64,
    /// Loose share of decided material probes that may disagree.
    pub loose_probes: f64,
    /// Tolerance of the history-versus-reference consistency check.
    pub consistency: f64,
    /// Mesh deflection, relative to the part's scale (see [`deflection`]).
    pub deflection: f64,
}

impl Default for Tolerances {
    fn default() -> Self {
        Self {
            strict: 1e-6,
            loose: 1e-3,
            loose_distance: 1e-2,
            loose_probes: 0.01,
            consistency: 1e-6,
            deflection: 1e-3,
        }
    }
}

/// Material probes per case.
pub const PROBES: usize = 1024;
/// Fewest decided probes a comparison needs.
pub const MIN_DECIDED: usize = 256;
/// Fewest decided probes inside the reference's material a comparison needs.
pub const MIN_INSIDE: usize = 64;
/// Most the self-consistency slack may be, as a share of the reported volume.
pub const MAX_VOLUME_SLACK: f64 = 0.1;
/// Most a body's mesh area may differ from its reported area, as a share.
pub const MAX_AREA_SLACK: f64 = 0.1;

/// The part's scale for meshing: the box diagonal, but no more than ten
/// times the smallest box extent, nor twenty times the mean thickness
/// `volume / area` when it is known, so a thin plate or a thin-walled tube
/// is meshed finely enough for probes to land inside its material. Never
/// less than 1e-4 of the diagonal.
#[must_use]
pub fn feature_scale(bbox: &Aabb, thickness: Option<f64>) -> f64 {
    let diag = bbox.diagonal();
    if !positive(diag) {
        return 1e-6;
    }
    let thinnest = (0..3)
        .map(|k| bbox.max[k] - bbox.min[k])
        .fold(f64::INFINITY, f64::min);
    let mut scale = diag.min(10.0 * thinnest);
    if let Some(t) = thickness.filter(|t| t.is_finite() && *t > 0.0) {
        scale = scale.min(20.0 * t);
    }
    scale.max(1e-4 * diag).max(1e-6)
}

/// The chordal deflection, mm, asked of both meshes of a case: the relative
/// deflection times [`feature_scale`].
#[must_use]
pub fn deflection(bbox: &Aabb, thickness: Option<f64>, tol: &Tolerances) -> f64 {
    tol.deflection * feature_scale(bbox, thickness)
}

/// A body's mean thickness, `volume / area`, when both are positive.
#[must_use]
pub fn thickness(body: &Body) -> Option<f64> {
    (body.volume > 0.0 && body.area > 0.0 && body.volume.is_finite() && body.area.is_finite())
        .then_some(body.volume / body.area)
}

/// Properties computed from the design dimensions without a modelling kernel.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Analytic {
    /// Design bounds in millimetres.
    pub bbox: Aabb,
    /// Expected cubic millimetres.
    pub volume: f64,
    /// Expected square millimetres.
    pub area: f64,
    /// Points clear of boundaries and their expected material occupancy.
    pub witnesses: Vec<(P3, bool)>,
    /// No witness is closer than this to the surface, in millimetres. The meshes
    /// are then asked for finely enough to tell, whatever the relative deflection.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub clearance: Option<f64>,
    /// How many separate closed surfaces the part has: one for a solid, and one
    /// more for each further body or closed void. A loose piece may be too small
    /// for every other check. See [`shells`](crate::mesh::Mesh::shells).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub shells: Option<usize>,
}

/// The mesh of a result may be off by one deflection, and must still clear a
/// witness by more than another. This leaves as much again for a kernel that
/// overshoots.
const CLEARANCE_IN_DEFLECTIONS: f64 = 4.0;

/// The least clearance, relative to the part's diagonal, that a mesh is asked to
/// resolve.
const LEAST_CLEARANCE: f64 = 1e-6;

impl Analytic {
    /// Whether the stated clearance, if any, is a length that a mesh can resolve.
    #[must_use]
    pub fn clearance_is_usable(&self) -> bool {
        self.clearance
            .is_none_or(|c| c.is_finite() && c >= LEAST_CLEARANCE * self.bbox.diagonal())
    }

    /// The chordal deflection, mm, that resolves both the part and its witnesses.
    #[must_use]
    pub fn deflection(&self, tol: &Tolerances) -> f64 {
        let part = deflection(&self.bbox, Some(self.volume / self.area), tol);
        self.clearance
            .map_or(part, |c| part.min(c / CLEARANCE_IN_DEFLECTIONS))
    }
}

/// What the result is compared with.
#[derive(Debug, Clone, PartialEq)]
pub enum Reference {
    /// Only the box the reference kernel reported (DeepCAD's
    /// `properties.bounding_box`).
    Box(Aabb),
    /// The reference B-rep, measured by a reference reader.
    Brep(Box<Body>),
    /// A reference B-rep of a part whose design is known. The test points and
    /// the count of closed surfaces come from the design and not from a kernel.
    /// A small feature hardly changes the volume, the area or a random sample,
    /// so only its own points show whether it is there.
    Designed(Box<Body>, Box<Analytic>),
    /// Exact dimensions plus specified material and void locations.
    Analytic(Analytic),
}

impl Reference {
    /// The reference's box.
    #[must_use]
    pub fn bbox(&self) -> Aabb {
        match self {
            Self::Box(b) => *b,
            Self::Brep(body) | Self::Designed(body, _) => body.bbox,
            Self::Analytic(a) => a.bbox,
        }
    }

    /// The reference mode recorded with the comparison.
    #[must_use]
    pub const fn kind(&self) -> &'static str {
        match self {
            Self::Box(_) => "box",
            Self::Brep(_) | Self::Designed(..) => "brep",
            Self::Analytic(_) => "analytic",
        }
    }

    /// The volume and the area, when more than a box is known.
    #[must_use]
    pub const fn numbers(&self) -> Option<(f64, f64)> {
        match self {
            Self::Box(_) => None,
            Self::Brep(body) | Self::Designed(body, _) => Some((body.volume, body.area)),
            Self::Analytic(a) => Some((a.volume, a.area)),
        }
    }

    /// What the design says, when it is known.
    #[must_use]
    pub const fn design(&self) -> Option<&Analytic> {
        match self {
            Self::Box(_) | Self::Brep(_) => None,
            Self::Designed(_, a) => Some(a),
            Self::Analytic(a) => Some(a),
        }
    }
}

/// Material probes: points classified in both meshes.
#[derive(Debug, Clone, Copy, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct Probes {
    /// Decided in both and the same.
    pub agree: usize,
    /// Decided in both and different.
    pub disagree: usize,
    /// Too near a surface, or a ray grazed: not decided.
    pub skipped: usize,
    /// Decided in both, and inside the reference's material.
    #[serde(default)]
    pub inside: usize,
}

impl Probes {
    /// The share of decided probes that disagree.
    ///
    /// # Errors
    ///
    /// When too few probes were decided, or too few inside the reference's
    /// material, to tell: the comparison is not evidence of a match.
    pub fn share(&self) -> Result<f64, String> {
        let decided = self.agree + self.disagree;
        if decided < MIN_DECIDED || self.inside < MIN_INSIDE {
            return Err(format!(
                "probes-undecided: {decided} decided, {} inside the reference (need {MIN_DECIDED} and {MIN_INSIDE})",
                self.inside
            ));
        }
        #[allow(clippy::cast_precision_loss)]
        Ok(self.disagree as f64 / decided as f64)
    }
}

/// The case's test points, looked up in the result.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct TestPoints {
    /// Points looked up.
    pub checked: usize,
    /// Those the result has wrong, by their place in the case.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub missed: Vec<usize>,
    /// Those that this mesh cannot settle. They count neither way.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub undecided: Vec<usize>,
}

impl TestPoints {
    /// `reference` is the reference part's mesh, already known to have every
    /// point right. Without one, a point has to be clearly right.
    fn of(
        points: &[(P3, bool)],
        result: &Indexed,
        reference: Option<&Indexed>,
        deflection: f64,
    ) -> Self {
        let mut out = Self {
            checked: points.len(),
            ..Self::default()
        };
        for (i, &(point, expected)) in points.iter().enumerate() {
            let near = result.distance(point) <= deflection;
            let side = result.witness(point);
            if !near && side == Some(expected) {
                continue;
            }
            // Both meshes may be a deflection away from the true surface. So a
            // right result comes this near only to a point that is within
            // three deflections of the reference's mesh.
            let unsettled = reference.is_some_and(|r| {
                if near {
                    r.distance(point) <= 3.0 * deflection
                } else {
                    side.is_none()
                }
            });
            if unsettled {
                out.undecided.push(i);
            } else {
                out.missed.push(i);
            }
        }
        out
    }
}

// Older ledgers wrote the infinite error of an invalid box as JSON null.
fn read_bbox_error<'de, D: serde::Deserializer<'de>>(deserializer: D) -> Result<f64, D::Error> {
    Ok(Option::<f64>::deserialize(deserializer)?.unwrap_or(f64::INFINITY))
}

/// The measured differences.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct Comparison {
    /// `box` or `brep`.
    pub reference: String,
    /// Largest box-bound difference over the reference diagonal.
    #[serde(deserialize_with = "read_bbox_error")]
    pub bbox: f64,
    /// The mesh deflection the case used, mm.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub deflection: Option<f64>,
    /// Relative volume difference.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub volume: Option<f64>,
    /// Relative area difference.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub area: Option<f64>,
    /// Whether face, edge and vertex counts and face kinds all agree.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub topology: Option<bool>,
    /// Two-way sampled surface distance over the diagonal.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub surface: Option<f64>,
    /// Material probes.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub probes: Option<Probes>,
    /// The case's test points.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub test_points: Option<TestPoints>,
    /// The result's separate closed surfaces, when their number is wrong.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub shells: Option<usize>,
    /// Only for a result its own kernel calls invalid: what the
    /// measurements would have scored. Evidence for the report. The verdict
    /// is a mismatch whatever this says. Absent for a box reference, which
    /// has no shape to compare with.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub uncertified: Option<Verdict>,
    /// What the result's own meshes say about its volume, area and box.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub own: Option<Own>,
    /// Why they were not measured, although the first mesh is usable. Beside `own`: why
    /// a finer mesh that was wanted did not help.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub unmeasured: Option<String>,
}

/// Consecutive cuts can move a face in stages. Check coverage by the union
/// of their projections, allowing rounding at each shared boundary.
fn cuts_cover(cuts: &[Aabb], axis: usize, from: f64, to: f64, allowance: f64) -> bool {
    let mut intervals: Vec<_> = cuts.iter().map(|b| (b.min[axis], b.max[axis])).collect();
    intervals.sort_unstable_by(|a, b| a.0.total_cmp(&b.0));
    let mut reached = from;
    for (lo, hi) in intervals {
        if lo > reached + allowance {
            break;
        }
        reached = reached.max(hi);
        if reached + allowance >= to {
            return true;
        }
    }
    false
}

/// Check that the history can build the reference at all, with no kernel:
/// when the history only adds material its box is exact and must equal the
/// reference's; otherwise the reference must lie inside it. An edit by faces
/// can carry the body on to any place, so then there is nothing to check.
///
/// # Errors
///
/// The inconsistency, for a `reference-invalid` verdict.
pub fn consistency(
    bounds: &HistoryBounds,
    reference: &Aabb,
    tol: &Tolerances,
) -> Result<(), String> {
    if bounds.edits {
        return Ok(());
    }
    let diag = reference.diagonal().max(bounds.bbox.diagonal());
    let allowance = tol.consistency.mul_add(diag, 1e-9);
    if bounds.exact {
        let d = bounds.bbox.max_bound_difference(reference);
        if d > allowance {
            return Err(format!(
                "history box differs from the reference box by {:.3e} of the diagonal",
                d / diag
            ));
        }
    } else {
        let d = bounds.bbox.excess_of(reference);
        if d > allowance {
            return Err(format!(
                "reference reaches {:.3e} of the diagonal outside every body the history adds",
                d / diag
            ));
        }
        // An intersection can pull in any bound, and so can a blend (a
        // rounded wedge ends short of its edge). Otherwise check each removed
        // interval against all of the cuts together.
        if !(bounds.intersects || bounds.blends) {
            let h = &bounds.bbox;
            for k in 0..3 {
                let low = reference.min[k] - h.min[k] > allowance
                    && !cuts_cover(&bounds.cuts, k, h.min[k], reference.min[k], allowance);
                let high = h.max[k] - reference.max[k] > allowance
                    && !cuts_cover(&bounds.cuts, k, reference.max[k], h.max[k], allowance);
                if low || high {
                    return Err(format!(
                        "reference pulls in the {} {} bound by {:.3e} of the diagonal, where no cut reaches",
                        if low { "low" } else { "high" },
                        ["x", "y", "z"][k],
                        if low {
                            reference.min[k] - h.min[k]
                        } else {
                            h.max[k] - reference.max[k]
                        } / diag
                    ));
                }
            }
        }
    }
    Ok(())
}

/// `error <= limit`, and false for a NaN: an error that is not a number is
/// never within a limit.
fn within(error: f64, limit: f64) -> bool {
    error <= limit
}

/// Positive and finite.
fn positive(x: f64) -> bool {
    x > 0.0 && x.is_finite()
}

fn relative(a: f64, b: f64) -> f64 {
    let scale = a.abs().max(b.abs());
    if scale == 0.0 {
        0.0
    } else {
        (a - b).abs() / scale
    }
}

/// Hold a body to its own mesh, which must be present: closed, enclosing a
/// positive volume equal to the reported one (to the chord error, and
/// never more than [`MAX_VOLUME_SLACK`] of it), with a box equal to the
/// reported box (to the deflection) and an area within [`MAX_AREA_SLACK`]
/// of the reported area. The reported volume, area and face count must be
/// positive. Returns the indexed mesh.
///
/// # Errors
///
/// The first failure, as a cause.
pub fn self_consistency(body: &Body, deflection: f64, tol: &Tolerances) -> Result<Indexed, String> {
    let index = closed_mesh(body)?;
    agrees_with(body, &index, deflection, tol)?;
    Ok(index)
}

/// The mesh of a body, which must be present and closed.
fn closed_mesh(body: &Body) -> Result<Indexed, String> {
    let Some(mesh) = &body.mesh else {
        return Err("no-mesh: no mesh returned".to_owned());
    };
    mesh.validate_buffers()?;
    let (mesh, defects) = mesh.joined();
    let index = Indexed::new(&mesh);
    if index.is_empty() {
        return Err("empty-mesh: the mesh has no triangles".to_owned());
    }
    if defects > 0 {
        return Err(format!("open-mesh: {defects} defective edges"));
    }
    Ok(index)
}

/// Hold the numbers of a body to its closed mesh.
fn agrees_with(
    body: &Body,
    index: &Indexed,
    deflection: f64,
    tol: &Tolerances,
) -> Result<(), String> {
    if !positive(body.volume) || !positive(body.area) || body.faces == 0 {
        return Err(format!(
            "degenerate: volume {:.6e}, area {:.6e}, {} faces",
            body.volume, body.area, body.faces
        ));
    }
    let enclosed = index.volume();
    let slack = (2.0 * deflection)
        .mul_add(body.area, tol.loose * body.volume)
        .min(MAX_VOLUME_SLACK * body.volume);
    if !positive(enclosed) || !within((enclosed - body.volume).abs(), slack) {
        return Err(format!(
            "self-inconsistent: mesh encloses {enclosed:.6e}, kernel reports {:.6e}",
            body.volume
        ));
    }
    if !body.bbox.is_valid() {
        return Err("self-inconsistent: reported box is empty or not finite".to_owned());
    }
    let box_slack = 2.0f64.mul_add(deflection, tol.strict * body.bbox.diagonal()) + 1e-9;
    let off = index.bbox().max_bound_difference(&body.bbox);
    if !within(off, box_slack) {
        return Err(format!(
            "self-inconsistent: mesh box differs from the reported box by {off:.6e}"
        ));
    }
    if !within(relative(index.area(), body.area), MAX_AREA_SLACK) {
        return Err(format!(
            "self-inconsistent: mesh area {:.6e}, kernel reports {:.6e}",
            index.area(),
            body.area
        ));
    }
    Ok(())
}

/// Check a reference body before anything is judged against it: valid,
/// consistent with its own mesh ([`self_consistency`]), and thick enough
/// at `deflection` for material probes to be decided inside it. Returns
/// its indexed mesh.
///
/// # Errors
///
/// Why the reference is unusable, for a `reference-invalid` verdict.
pub fn check_reference(
    body: &Body,
    deflection: f64,
    tol: &Tolerances,
    seed: u64,
) -> Result<Indexed, String> {
    if !body.valid {
        return Err(format!(
            "invalid: {}",
            body.invalid_reason.clone().unwrap_or_default()
        ));
    }
    let index = self_consistency(body, deflection, tol)?;
    let mut rng = SplitMix64::keyed(seed, "lupabench/judge/reference");
    let probes = material_probes(
        &index,
        &index,
        &body.bbox,
        &mut rng,
        PROBES,
        3.0 * deflection,
    );
    probes
        .share()
        .map_err(|why| format!("too thin to probe at deflection {deflection:.3e}: {why}"))?;
    Ok(index)
}

/// Two-way sampled surface distance between two meshes.
fn surface_distance(a: &Indexed, b: &Indexed, rng: &mut SplitMix64, samples: usize) -> f64 {
    let one = a
        .sample(rng, samples)
        .into_iter()
        .map(|p| b.distance(p))
        .fold(0.0, f64::max);
    let two = b
        .sample(rng, samples)
        .into_iter()
        .map(|p| a.distance(p))
        .fold(0.0, f64::max);
    one.max(two)
}

/// Probe points: a quarter offset from the reference's surface and a
/// quarter from the result's, each along its normal, in or out, by 2 to 64
/// margins (so thin walls and the material beside every face are probed);
/// the rest uniform in the reference box.
fn probe_points(
    reference: &Indexed,
    result: &Indexed,
    region: &Aabb,
    rng: &mut SplitMix64,
    count: usize,
    margin: f64,
) -> Vec<P3> {
    let quarter = count / 4;
    let mut points = Vec::with_capacity(count);
    for mesh in [reference, result] {
        for (p, normal) in mesh.sample_with_normals(rng, quarter) {
            let depth = margin * f64::from(2u32 << rng.index(6));
            let side = if rng.next_u64() & 1 == 0 { -1.0 } else { 1.0 };
            points.push(add(p, scale(normal, side * depth)));
        }
    }
    while points.len() < count {
        points.push(std::array::from_fn(|k| {
            (region.max[k] - region.min[k]).mul_add(rng.next_f64(), region.min[k])
        }));
    }
    points
}

fn material_probes(
    reference: &Indexed,
    result: &Indexed,
    region: &Aabb,
    rng: &mut SplitMix64,
    count: usize,
    margin: f64,
) -> Probes {
    let mut probes = Probes::default();
    for p in probe_points(reference, result, region, rng, count, margin) {
        if reference.distance(p) <= margin || result.distance(p) <= margin {
            probes.skipped += 1;
            continue;
        }
        match (reference.inside(p), result.inside(p)) {
            (Some(x), Some(y)) if x == y => {
                probes.agree += 1;
                probes.inside += usize::from(x);
            }
            (Some(x), Some(_)) => {
                probes.disagree += 1;
                probes.inside += usize::from(x);
            }
            _ => probes.skipped += 1,
        }
    }
    probes
}

/// Cause class of a result its own kernel reports as invalid.
pub const INVALID_RESULT: &str = "invalid-result";

/// One measured check: name, error, strict limit, loose limit.
type Check = (&'static str, f64, f64, f64);

/// The verdict of a set of checks: a check past its loose limit (or not a
/// number) is a mismatch, past its strict limit a loose match; topology
/// counts only separate a strict match from a loose one.
fn grade(checks: &[Check], topology_equal: bool) -> (Verdict, Option<String>) {
    if let Some((name, error, ..)) = checks.iter().find(|c| !within(c.1, c.3)) {
        return (Verdict::Mismatch, Some(format!("{name}: {error:.3e}")));
    }
    if let Some((name, error, ..)) = checks.iter().find(|c| !within(c.1, c.2)) {
        return (Verdict::MatchLoose, Some(format!("{name}: {error:.3e}")));
    }
    if topology_equal {
        (Verdict::Match, None)
    } else {
        (
            Verdict::MatchLoose,
            Some("topology counts differ".to_owned()),
        )
    }
}

/// A judged result.
#[derive(Debug, Clone, PartialEq)]
pub struct Judged {
    /// The verdict.
    pub verdict: Verdict,
    /// Its cause.
    pub cause: Option<String>,
    /// How good the part is.
    pub grade: Option<Grade>,
    /// What is wrong with it, unless it is right.
    pub fault: Option<Fault>,
    /// The measured differences.
    pub comparison: Comparison,
}

/// [`judge_measured`] for a result whose meshes were not measured.
#[must_use]
pub fn judge(
    result: &Body,
    reference: &Reference,
    tol: &Tolerances,
    deflection: f64,
    seed: u64,
) -> (Verdict, Option<String>, Option<Grade>, Comparison) {
    let j = judge_measured(result, None, reference, tol, deflection, seed);
    (j.verdict, j.cause, j.grade, j.comparison)
}

/// Judge `result` against `reference`. Both meshes were asked for at
/// `deflection` mm (see [`deflection`]); `seed` keys the sampled checks.
/// There is no grade for a reference that is only a box or that is invalid.
/// `own` is what the result's meshes say about it. It never changes the verdict.
#[must_use]
pub fn judge_measured(
    result: &Body,
    own: Option<Own>,
    reference: &Reference,
    tol: &Tolerances,
    deflection: f64,
    seed: u64,
) -> Judged {
    let rbox = reference.bbox();
    let diag = rbox.diagonal().max(f64::MIN_POSITIVE);
    let mut cmp = Comparison {
        reference: reference.kind().to_owned(),
        bbox: if result.bbox.is_valid() {
            result.bbox.max_bound_difference(&rbox) / diag
        } else {
            f64::INFINITY
        },
        deflection: Some(deflection),
        own: own.map(|own| own.against(result, tol.strict)),
        ..Comparison::default()
    };
    let shape_known = !matches!(reference, Reference::Box(_));
    let graded = |grade: Grade| {
        let grade = if result.valid { grade } else { Grade::Invalid };
        shape_known.then_some(grade)
    };
    let reference_mesh = match reference {
        Reference::Brep(r) | Reference::Designed(r, _) => {
            match check_reference(r, deflection, tol, seed) {
                Ok(index) => Some((r.as_ref(), index)),
                Err(why) => {
                    return Judged {
                        verdict: Verdict::ReferenceInvalid,
                        cause: Some(format!("reference: {why}")),
                        grade: None,
                        fault: None,
                        comparison: cmp,
                    };
                }
            }
        }
        Reference::Box(_) | Reference::Analytic(_) => None,
    };
    let result_mesh = match closed_mesh(result) {
        Ok(index) => index,
        Err(why) => {
            return Judged {
                verdict: Verdict::Mismatch,
                cause: Some(why),
                grade: graded(Grade::Wrong),
                fault: shape_known.then_some(Fault::Mesh),
                comparison: cmp,
            };
        }
    };
    let found = measure(
        result,
        &result_mesh,
        reference,
        reference_mesh.as_ref(),
        tol,
        deflection,
        seed,
        &mut cmp,
    );
    // The result must agree with its own mesh, for every reference kind. When it
    // does not, the mesh was still measured above to find what is at fault.
    let agrees = agrees_with(result, &result_mesh, deflection, tol);
    let quality = if agrees.is_ok() {
        found.quality
    } else {
        Grade::Wrong
    };
    let (quality, fault) = review(result, reference, &cmp, quality, &found, tol);
    let mut judged = Judged {
        verdict: found.verdict,
        cause: found.cause,
        grade: graded(quality),
        fault: fault.filter(|_| shape_known),
        comparison: cmp,
    };
    if let Err(why) = agrees {
        judged.verdict = Verdict::Mismatch;
        judged.cause = Some(why);
    } else if !result.valid {
        // The kernel does not stand behind this body, so it never matches. Keep
        // what it measured: a right shape without a proof is not a wrong shape.
        judged.comparison.uncertified = shape_known.then_some(found.verdict);
        let reason = result.invalid_reason.clone().unwrap_or_default();
        judged.verdict = Verdict::Mismatch;
        judged.cause = Some(format!("{INVALID_RESULT}: {reason}"));
    }
    judged
}

/// The least that a mesh by itself may count against a part, as a share of the loose
/// limit. The specks and wrinkles that the other checks allow in a mesh stay below it.
const SHOWN: f64 = 0.25;

/// Hold the volume, area and box of the result's own meshes to the reference. A shape
/// that they prove wrong is not graded right, whatever its kernel reports. Then say
/// what is wrong with a part that is not right.
fn review(
    result: &Body,
    reference: &Reference,
    cmp: &Comparison,
    mut quality: Grade,
    found: &Found,
    tol: &Tolerances,
) -> (Grade, Option<Fault>) {
    let Some((volume, area)) = reference.numbers() else {
        return (quality, None);
    };
    let rbox = reference.bbox();
    let (mut shape_off, mut area_off, mut number_off) = (found.shape_off, false, false);
    if let Some(own) = &cmp.own {
        let sides = |b: &Aabb, limit: f64| {
            b.max_bound_difference(&rbox) > limit.mul_add(rbox.diagonal(), own.sides)
        };
        let shape = |limit| own.volume.excludes(volume, limit) || sides(&own.bbox, limit);
        let mesh = |limit| own.area.excludes(area, limit);
        shape_off |= shape(tol.strict);
        area_off = mesh(tol.strict);
        let least = SHOWN * tol.loose;
        if shape(tol.loose) || mesh(tol.loose) {
            quality = Grade::Wrong;
        } else if quality == Grade::Right && (shape(least) || mesh(least)) {
            quality = Grade::Close;
        }
        // The mesh has the right number, to its accuracy. So a reported number that is
        // off by more is wrong by itself.
        let off = |reported: f64, truth: f64, accuracy: f64| {
            let slack = tol.strict.mul_add(truth, accuracy);
            !within((reported - truth).abs(), slack)
        };
        number_off = off(result.volume, volume, own.volume.accuracy)
            || off(result.area, area, own.area.accuracy)
            || sides(&result.bbox, tol.strict);
    }
    let fault = if quality == Grade::Right {
        None
    } else if cmp.own.as_ref().is_some_and(|o| o.volume.value <= 0.0) {
        Some(Fault::Mesh)
    } else if shape_off {
        Some(Fault::Shape)
    } else if area_off {
        // A folded mesh has another area than its kernel reports. If they agree, both
        // are those of another shape.
        let own = cmp.own.as_ref();
        let folded = own.is_some_and(|o| o.area.excludes(result.area, tol.strict));
        Some(if folded { Fault::Mesh } else { Fault::Shape })
    } else if number_off {
        Some(Fault::Number)
    } else {
        Some(Fault::Undecided)
    };
    (quality, fault)
}

/// A difference as the ledger can hold it. JSON has no infinity: it would
/// be written as null and vanish at the next read. The check still sees it.
fn finite(x: f64) -> Option<f64> {
    x.is_finite().then_some(x)
}

/// What the comparison with the reference found.
struct Found {
    verdict: Verdict,
    cause: Option<String>,
    quality: Grade,
    /// Whether the mesh has another shape than the reference. This does not rest on
    /// any number that the kernel reports.
    shape_off: bool,
}

/// Compare a result with a checked reference, and record each difference in `cmp`.
#[allow(clippy::too_many_arguments)]
fn measure(
    result: &Body,
    result_mesh: &Indexed,
    reference: &Reference,
    reference_mesh: Option<&(&Body, Indexed)>,
    tol: &Tolerances,
    deflection: f64,
    seed: u64,
    cmp: &mut Comparison,
) -> Found {
    let rbox = reference.bbox();
    let diag = rbox.diagonal().max(f64::MIN_POSITIVE);
    let mut checks: Vec<Check> = vec![("bbox", cmp.bbox, tol.strict, tol.loose)];
    let mut topology_equal = true;
    let wrong = |cause: String, shape_off: bool| Found {
        verdict: Verdict::Mismatch,
        cause: Some(cause),
        quality: Grade::Wrong,
        shape_off,
    };
    let design = reference.design();
    let points = TestPoints::of(
        design.map_or(&[], |a| &a.witnesses),
        result_mesh,
        reference_mesh.map(|r| &r.1),
        deflection,
    );
    let first_missed = points.missed.first().copied();
    cmp.test_points = (points.checked > 0).then_some(points);
    // A piece below the strict volume limit may be rounding. It may also be a
    // small void of the design, so it can make up the number but not exceed it.
    let least = tol.strict * result.volume;
    let expected = design.and_then(|a| a.shells);
    cmp.shells = expected.and_then(|expected| {
        let found = result.mesh.as_ref().map(Mesh::shells).unwrap_or_default();
        let above = |least: f64| found.iter().filter(|v| **v > least).count();
        let (sure, all) = (above(least), above(0.0));
        if sure > expected {
            Some(sure)
        } else {
            (all < expected).then_some(all)
        }
    });
    if let Reference::Analytic(a) = reference {
        let volume = relative(result.volume, a.volume);
        let area = relative(result.area, a.area);
        cmp.volume = finite(volume);
        cmp.area = finite(area);
        checks.push(("volume", volume, tol.strict, tol.loose));
        checks.push(("area", area, tol.strict, tol.loose));
        if let Some(i) = first_missed {
            return wrong(format!("material witness: {i}"), true);
        }
        if let Some(found) = cmp.shells {
            return wrong(format!("closed surfaces: {found}"), true);
        }
    }
    if let Some((r, b)) = reference_mesh {
        let volume = relative(result.volume, r.volume);
        let area = relative(result.area, r.area);
        cmp.volume = finite(volume);
        cmp.area = finite(area);
        checks.push(("volume", volume, tol.strict, tol.loose));
        checks.push(("area", area, tol.strict, tol.loose));
        topology_equal = result.faces == r.faces
            && result.edges == r.edges
            && result.vertices == r.vertices
            && result.face_kinds == r.face_kinds;
        cmp.topology = Some(topology_equal);
        let mut rng = SplitMix64::keyed(seed, "lupabench/judge");
        let surface = surface_distance(result_mesh, b, &mut rng, 1024) / diag;
        cmp.surface = finite(surface);
        let strict = 2.5f64.mul_add(deflection / diag, tol.strict);
        checks.push(("surface", surface, strict, tol.loose_distance));
        let probes = material_probes(b, result_mesh, &rbox, &mut rng, PROBES, 3.0 * deflection);
        cmp.probes = Some(probes);
        match probes.share() {
            Ok(share) => checks.push(("probes", share, 0.0, tol.loose_probes)),
            Err(why) => {
                let shape_off = first_missed.is_some() || cmp.shells.is_some();
                return wrong(why, shape_off || !within(surface, strict));
            }
        }
    }
    let (verdict, cause) = grade(&checks, topology_equal);
    // Beside a reference part, a missed point or a loose piece shows only here.
    // The verdicts of the pools that already have such points must not move.
    let quality = match grade(&checks, true).0 {
        _ if first_missed.is_some() || cmp.shells.is_some() => Grade::Wrong,
        Verdict::Match => Grade::Right,
        Verdict::MatchLoose => Grade::Close,
        _ => Grade::Wrong,
    };
    let moved = |c: &Check| ["surface", "probes"].contains(&c.0) && !within(c.1, c.2);
    Found {
        verdict,
        cause,
        quality,
        shape_off: first_missed.is_some() || cmp.shells.is_some() || checks.iter().any(moved),
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used)]

    use super::*;
    use crate::measure::Estimate;
    use crate::mesh::box_mesh;

    fn body(b: Aabb) -> Body {
        let e: Vec<f64> = (0..3).map(|k| b.max[k] - b.min[k]).collect();
        Body {
            volume: e[0] * e[1] * e[2],
            area: 2.0 * e[0].mul_add(e[2], e[1].mul_add(e[2], e[0] * e[1])),
            bbox: b,
            faces: 6,
            edges: 12,
            vertices: 8,
            face_kinds: std::iter::once(("plane".to_owned(), 6)).collect(),
            valid: true,
            invalid_reason: None,
            mesh: Some(box_mesh(&b)),
            ms: None,
        }
    }

    /// A plate `outer` (x0, y0, x1, y1) from `z0` to `z1` with a
    /// rectangular through hole `hole` (x0, y0, x1, y1): a closed mesh wound
    /// outward and its exact properties.
    fn frame(outer: [f64; 4], hole: [f64; 4], z0: f64, z1: f64) -> Body {
        let o = outer;
        let h = hole;
        let ring = |r: [f64; 4]| [[r[0], r[1]], [r[2], r[1]], [r[2], r[3]], [r[0], r[3]]];
        let mut positions = Vec::new();
        for z in [z0, z1] {
            for p in ring(o).iter().chain(ring(h).iter()) {
                positions.extend_from_slice(&[p[0], p[1], z]);
            }
        }
        // Bottom outer, bottom inner, top outer, top inner.
        let (ob, ib, ot, it) = (0u32, 4u32, 8u32, 12u32);
        let mut indices = Vec::new();
        let mut quad =
            |q: [u32; 4]| indices.extend_from_slice(&[q[0], q[1], q[2], q[0], q[2], q[3]]);
        for i in 0..4u32 {
            let j = (i + 1) % 4;
            quad([ot + i, ot + j, it + j, it + i]);
            quad([ob + i, ib + i, ib + j, ob + j]);
            quad([ob + i, ob + j, ot + j, ot + i]);
            quad([ib + i, it + i, it + j, ib + j]);
        }
        let (w, d, t) = (o[2] - o[0], o[3] - o[1], z1 - z0);
        let (hw, hd) = (h[2] - h[0], h[3] - h[1]);
        let top = w.mul_add(d, -(hw * hd));
        Body {
            volume: top * t,
            area: 2.0f64.mul_add(top, 2.0 * (w + d + hw + hd) * t),
            bbox: Aabb {
                min: [o[0], o[1], z0],
                max: [o[2], o[3], z1],
            },
            faces: 10,
            edges: 24,
            vertices: 16,
            face_kinds: std::iter::once(("plane".to_owned(), 10)).collect(),
            valid: true,
            invalid_reason: None,
            mesh: Some(Mesh { positions, indices }),
            ms: None,
        }
    }

    const UNIT: Aabb = Aabb {
        min: [0.0, 0.0, 0.0],
        max: [10.0, 20.0, 30.0],
    };

    fn tol() -> Tolerances {
        Tolerances::default()
    }

    fn defl(b: &Aabb) -> f64 {
        deflection(b, None, &tol())
    }

    fn brep(b: Body) -> Reference {
        Reference::Brep(Box::new(b))
    }

    fn run(result: &Body, reference: &Reference) -> (Verdict, Option<String>, Comparison) {
        let d = match reference {
            Reference::Brep(r) | Reference::Designed(r, _) => {
                deflection(&r.bbox, thickness(r), &tol())
            }
            Reference::Box(b) => defl(b),
            Reference::Analytic(a) => defl(&a.bbox),
        };
        let (verdict, cause, _, cmp) = judge(result, reference, &tol(), d, 1);
        (verdict, cause, cmp)
    }

    fn cause_of(out: &(Verdict, Option<String>, Comparison)) -> String {
        out.1.clone().unwrap_or_default()
    }

    #[test]
    fn witnesses_set_a_limit_to_a_coarse_deflection() {
        let mut part = Analytic {
            bbox: UNIT,
            volume: 6000.0,
            area: 2200.0,
            witnesses: vec![([5.0, 10.0, 15.0], true)],
            clearance: None,
            shells: None,
        };
        let coarse = Tolerances {
            deflection: 0.02,
            ..tol()
        };
        let plain = deflection(&UNIT, Some(6000.0 / 2200.0), &coarse);
        assert_eq!(part.deflection(&coarse), plain);
        // Far witnesses change nothing. Near ones ask for a finer mesh.
        part.clearance = Some(5.0);
        assert_eq!(part.deflection(&coarse), plain);
        part.clearance = Some(0.02);
        assert_eq!(part.deflection(&coarse), 0.005);
        assert!(part.clearance_is_usable());
        // Not a length, or none that a mesh could show.
        for bad in [0.0, -1.0, 5e-324, 1e-5, f64::NAN, f64::INFINITY] {
            part.clearance = Some(bad);
            assert!(!part.clearance_is_usable(), "{bad}");
        }
        // Cases written before the field existed read, and are written, as before.
        part.clearance = None;
        assert!(part.clearance_is_usable());
        let text = serde_json::to_string(&part).unwrap();
        assert!(!text.contains("clearance"));
        assert_eq!(serde_json::from_str::<Analytic>(&text).unwrap(), part);
    }

    #[test]
    fn the_frame_fixture_is_closed_and_exact() {
        let f = frame([0.0, 0.0, 100.0, 100.0], [20.0, 40.0, 40.0, 60.0], 0.0, 0.5);
        let mesh = f.mesh.as_ref().unwrap();
        assert_eq!(mesh.defective_edges(), 0);
        assert!((mesh.signed_volume() - f.volume).abs() < 1e-9);
        assert!((Indexed::new(mesh).area() - f.area).abs() < 1e-9);
    }

    #[test]
    fn identical_bodies_match() {
        let out = run(&body(UNIT), &brep(body(UNIT)));
        assert_eq!(out.0, Verdict::Match, "{out:?}");
        let probes = out.2.probes.unwrap();
        assert_eq!(probes.disagree, 0);
        assert!(probes.inside >= MIN_INSIDE, "{probes:?}");
    }

    #[test]
    fn a_shifted_body_is_a_mismatch_and_a_tiny_one_is_loose() {
        let mut far = UNIT;
        far.max[2] = 33.0;
        let out = run(&body(far), &brep(body(UNIT)));
        assert_eq!(out.0, Verdict::Mismatch);
        assert!(cause_of(&out).starts_with("bbox"), "{out:?}");
        let mut near = UNIT;
        near.max[2] = 30.0 + 1e-3;
        let out = run(&body(near), &Reference::Box(UNIT));
        assert_eq!(out.0, Verdict::MatchLoose, "{out:?}");
    }

    #[test]
    fn an_invalid_result_never_matches() {
        let mut b = body(UNIT);
        b.valid = false;
        b.invalid_reason = Some("no proof".to_owned());
        let out = run(&b, &Reference::Box(UNIT));
        assert_eq!(out.0, Verdict::Mismatch);
        assert_eq!(cause_of(&out), "invalid-result: no proof");
        // Extent alone says nothing about the shape.
        assert_eq!(out.2.uncertified, None);
    }

    #[test]
    fn an_invalid_result_keeps_what_it_measured() {
        let mut far = UNIT;
        far.max[2] = 33.0;
        let mut faces = body(UNIT);
        faces.faces += 1;
        let mut volume = body(UNIT);
        volume.volume *= 1.0 + 5e-3;
        for (mut b, shape) in [
            (body(UNIT), Verdict::Match),
            (faces, Verdict::MatchLoose),
            (volume, Verdict::Mismatch),
            (body(far), Verdict::Mismatch),
        ] {
            let certified = run(&b, &brep(body(UNIT)));
            assert_eq!(certified.0, shape, "{certified:?}");
            assert_eq!(certified.2.uncertified, None);
            b.valid = false;
            b.invalid_reason = Some("no proof".to_owned());
            let out = run(&b, &brep(body(UNIT)));
            assert_eq!(out.0, Verdict::Mismatch, "{out:?}");
            assert_eq!(cause_of(&out), "invalid-result: no proof");
            assert_eq!(out.2.uncertified, Some(shape));
            // Exactly the measurements of the same body when certified.
            let mut measured = out.2;
            measured.uncertified = None;
            assert_eq!(measured, certified.2);
        }
        // A body that contradicts its own mesh fails that check first.
        let mut open = body(UNIT);
        open.valid = false;
        open.mesh.as_mut().unwrap().indices.truncate(30);
        let out = run(&open, &brep(body(UNIT)));
        assert!(!cause_of(&out).starts_with(INVALID_RESULT), "{out:?}");
        assert_eq!(out.2.uncertified, None);
    }

    #[test]
    fn a_difference_too_large_for_a_number_survives_the_ledger() {
        // Finite coordinates whose squared distance is not.
        let far = Aabb {
            min: [1.2e154, 0.0, 0.0],
            max: [2.4e154, 1.0, 1.0],
        };
        for valid in [true, false] {
            let mut b = body(far);
            b.valid = valid;
            let out = run(&b, &brep(body(UNIT)));
            assert_eq!(out.0, Verdict::Mismatch, "{out:?}");
            assert!(out.2.probes.is_some(), "stopped early: {out:?}");
            assert_eq!(out.2.surface, None);
            let text = serde_json::to_string(&out.2).unwrap();
            assert!(!text.contains("null"), "{text}");
            let read: Comparison = serde_json::from_str(&text).unwrap();
            assert_eq!(read, out.2);
        }
    }

    #[test]
    fn a_comparison_written_before_uncertified_still_reads() {
        let old = r#"{"reference": "brep", "bbox": 0.0, "volume": 0.0}"#;
        let read: Comparison = serde_json::from_str(old).unwrap();
        assert_eq!(read.uncertified, None);
        // And a certified result writes nothing new.
        let out = run(&body(UNIT), &brep(body(UNIT)));
        let text = serde_json::to_string(&out.2).unwrap();
        assert!(!text.contains("uncertified"), "{text}");
    }

    #[test]
    fn volume_and_area_strict_loose_and_mismatch() {
        let reference = brep(body(UNIT));
        for (factor, verdict) in [
            (1.0 + 5e-7, Verdict::Match),
            (1.0 + 5e-4, Verdict::MatchLoose),
            (1.0 + 5e-3, Verdict::Mismatch),
        ] {
            let mut v = body(UNIT);
            v.volume *= factor;
            let out = run(&v, &reference);
            assert_eq!(out.0, verdict, "volume x{factor}: {out:?}");
            if verdict != Verdict::Match {
                assert!(cause_of(&out).starts_with("volume"), "{out:?}");
            }
            let mut a = body(UNIT);
            a.area *= factor;
            let out = run(&a, &reference);
            assert_eq!(out.0, verdict, "area x{factor}: {out:?}");
            if verdict != Verdict::Match {
                assert!(cause_of(&out).starts_with("area"), "{out:?}");
            }
        }
    }

    #[test]
    fn surface_distance_strict_loose_and_mismatch() {
        // A 100 x 100 x 20 block with a 20 x 20 hole; the result's hole
        // moved along x. Box, volume, area and counts stay equal.
        let outer = [0.0, 0.0, 100.0, 100.0];
        let reference = frame(outer, [40.0, 40.0, 60.0, 60.0], 0.0, 20.0);
        let d = deflection(&reference.bbox, thickness(&reference), &tol());
        let diag = reference.bbox.diagonal();
        let strict = 2.5 * d / diag;
        for (shift, verdict) in [
            (0.2 * d, Verdict::Match),
            (5.0 * d, Verdict::MatchLoose),
            (0.99 * tol().loose_distance * diag, Verdict::MatchLoose),
            (1.01 * tol().loose_distance * diag, Verdict::Mismatch),
        ] {
            let moved = frame(outer, [40.0 + shift, 40.0, 60.0 + shift, 60.0], 0.0, 20.0);
            let out = run(&moved, &brep(reference.clone()));
            assert_eq!(out.0, verdict, "shift {shift}: {out:?}");
            let surface = out.2.surface.unwrap();
            match verdict {
                Verdict::Match => assert!(surface <= strict),
                Verdict::MatchLoose => {
                    assert!(surface > strict && surface <= tol().loose_distance);
                    assert!(cause_of(&out).starts_with("surface"), "{out:?}");
                }
                _ => assert!(surface > tol().loose_distance, "{out:?}"),
            }
        }
    }

    #[test]
    fn probe_shares_grade_strict_loose_mismatch_and_undecided() {
        let probes = |agree: usize, disagree: usize, inside: usize| Probes {
            agree,
            disagree,
            skipped: PROBES - agree - disagree,
            inside,
        };
        let grade_of = |p: Probes| {
            p.share().map_or(Verdict::Mismatch, |share| {
                grade(&[("probes", share, 0.0, tol().loose_probes)], true).0
            })
        };
        assert_eq!(grade_of(probes(1000, 0, 400)), Verdict::Match);
        // 1% exactly is still loose; past it is a mismatch.
        assert_eq!(grade_of(probes(990, 10, 400)), Verdict::MatchLoose);
        assert_eq!(grade_of(probes(989, 11, 400)), Verdict::Mismatch);
        // Nothing decided, too few decided, or nothing inside the material:
        // never a match.
        assert!(
            probes(0, 0, 0)
                .share()
                .unwrap_err()
                .starts_with("probes-undecided")
        );
        assert!(probes(MIN_DECIDED - 1, 0, MIN_INSIDE).share().is_err());
        assert!(probes(1000, 0, MIN_INSIDE - 1).share().is_err());
        assert!(probes(MIN_DECIDED, 0, MIN_INSIDE).share().is_ok());
    }

    #[test]
    fn not_a_number_is_a_mismatch() {
        assert_eq!(
            grade(&[("volume", f64::NAN, 1e-6, 1e-3)], true).0,
            Verdict::Mismatch
        );
    }

    #[test]
    fn topology_difference_alone_is_a_loose_match() {
        let mut b = body(UNIT);
        b.faces = 7;
        let out = run(&b, &brep(body(UNIT)));
        assert_eq!(out.0, Verdict::MatchLoose, "{out:?}");
        assert_eq!(cause_of(&out), "topology counts differ");
    }

    #[test]
    fn an_open_mesh_is_a_mismatch() {
        let mut b = body(UNIT);
        b.mesh.as_mut().unwrap().indices.truncate(30);
        for reference in [brep(body(UNIT)), Reference::Box(UNIT)] {
            let out = run(&b, &reference);
            assert_eq!(out.0, Verdict::Mismatch);
            assert!(cause_of(&out).starts_with("open-mesh"), "{out:?}");
        }
    }

    #[test]
    fn missing_vertices_cannot_close_a_hole_or_hide_partial_triangles() {
        let mut broken = body(UNIT);
        let mesh = broken.mesh.as_mut().unwrap();
        // Replace the bottom face by a fan whose centre vertex is absent.
        // Its directed edges pair up, but no triangle in the fan exists.
        mesh.indices
            .splice(..6, [0, 2, 8, 2, 3, 8, 3, 1, 8, 1, 0, 8]);
        assert_eq!(mesh.defective_edges(), 0);
        let mut partial_vertex = body(UNIT);
        partial_vertex.mesh.as_mut().unwrap().positions.push(1.0);
        let mut partial_face = body(UNIT);
        partial_face.mesh.as_mut().unwrap().indices.extend([0, 1]);
        for bad in [broken, partial_vertex, partial_face] {
            let result = run(&bad, &Reference::Box(UNIT));
            assert_eq!(result.0, Verdict::Mismatch);
            assert!(cause_of(&result).starts_with("invalid-mesh"));
            assert_eq!(run(&body(UNIT), &brep(bad)).0, Verdict::ReferenceInvalid);
        }
    }

    #[test]
    fn a_self_inconsistent_volume_is_a_mismatch() {
        let mut b = body(UNIT);
        b.volume *= 2.0;
        let out = run(&b, &Reference::Box(UNIT));
        assert_eq!(out.0, Verdict::Mismatch);
        assert!(cause_of(&out).starts_with("self-inconsistent"), "{out:?}");
        // An inside-out mesh encloses a negative volume.
        let mut inverted = body(UNIT);
        for t in inverted.mesh.as_mut().unwrap().indices.chunks_mut(3) {
            t.swap(1, 2);
        }
        let out = run(&inverted, &Reference::Box(UNIT));
        assert_eq!(out.0, Verdict::Mismatch);
        assert!(cause_of(&out).starts_with("self-inconsistent"), "{out:?}");
    }

    #[test]
    fn a_body_may_differ_from_its_own_mesh_up_to_each_limit() {
        // Only the box is compared, so nothing else can decide.
        let run = |b: &Body, d: f64| judge(b, &Reference::Box(UNIT), &tol(), d, 1).0;
        let part = body(UNIT);
        let (d, diag) = (defl(&UNIT), UNIT.diagonal());
        for (share, verdict) in [(0.99_f64, Verdict::Match), (1.01, Verdict::Mismatch)] {
            // The volume may be off by a layer of two deflections and a thousandth.
            let layer = 2.0 * d * part.area;
            let mut b = part.clone();
            b.volume = share.mul_add(layer, part.volume) / 1e-3_f64.mul_add(-share, 1.0);
            assert_eq!(run(&b, d), verdict, "volume, {share}");
            // And never by more than a tenth, however coarse the mesh.
            b.volume = part.volume / 0.1f64.mul_add(-share, 1.0);
            assert_eq!(run(&b, 1.0), verdict, "a tenth of the volume, {share}");
            for area in [
                part.area * 0.1f64.mul_add(-share, 1.0),
                part.area / 0.1f64.mul_add(-share, 1.0),
            ] {
                let b = Body {
                    area,
                    ..part.clone()
                };
                assert_eq!(run(&b, d), verdict, "area {area}, {share}");
            }
            // The mesh alone is moved, by two deflections and the strict limit.
            let by = share * 1e-6f64.mul_add(diag, 2.0 * d);
            let mut b = part.clone();
            for x in b.mesh.as_mut().unwrap().positions.iter_mut().step_by(3) {
                *x += by;
            }
            assert_eq!(run(&b, d), verdict, "box, {share}");
        }
    }

    /// What an ever finer mesh of the unit part would say, when its volume and area are
    /// off by these shares and known to `accuracy`.
    fn own(volume: f64, area: f64, accuracy: f64) -> Own {
        let known = |truth: f64, off: f64| Estimate {
            value: truth * (1.0 + off),
            accuracy: truth * accuracy,
        };
        Own {
            volume: known(6000.0, volume),
            area: known(2200.0, area),
            bbox: UNIT,
            sides: 0.001,
            contradicts: Vec::new(),
        }
    }

    #[test]
    fn a_wrong_shape_is_told_from_a_wrong_number() {
        use Fault::{Mesh, Number, Shape, Undecided};
        use Verdict::{Match, MatchLoose, Mismatch};
        // The kernel reports a volume that is off by this share.
        let part = |off: f64| Body {
            volume: 6000.0 * (1.0 + off),
            ..body(UNIT)
        };
        let grade = |result: &Body, own: Option<Own>| {
            let reference = brep(body(UNIT));
            let (verdict, cause, ..) = judge(result, &reference, &tol(), defl(&UNIT), 1);
            let with = judge_measured(result, own, &reference, &tol(), defl(&UNIT), 1);
            assert_eq!((with.verdict, with.cause), (verdict, cause));
            (with.verdict, with.grade.unwrap(), with.fault)
        };
        let exact = own(0.0, 0.0, 1e-5);
        for (reported, meshes, expected) in [
            // Right, whether or not it was measured.
            (0.0, None, (Match, Grade::Right, None)),
            (0.0, Some(exact.clone()), (Match, Grade::Right, None)),
            // A share of the limit is left to the wrinkles of a mesh.
            (
                0.0,
                Some(own(0.0002, 0.0002, 1e-5)),
                (Match, Grade::Right, None),
            ),
            // The right shape with a wrong volume.
            (
                0.0005,
                Some(exact.clone()),
                (MatchLoose, Grade::Close, Some(Number)),
            ),
            (0.002, Some(exact), (Mismatch, Grade::Wrong, Some(Number))),
            // A wrong shape with the right volume, and with its own.
            (
                0.0,
                Some(own(0.0005, 0.0, 1e-5)),
                (Match, Grade::Close, Some(Shape)),
            ),
            (
                0.0,
                Some(own(0.002, 0.0, 1e-5)),
                (Match, Grade::Wrong, Some(Shape)),
            ),
            (
                0.002,
                Some(own(0.002, 0.0, 1e-5)),
                (Mismatch, Grade::Wrong, Some(Shape)),
            ),
            // A folded mesh has too much area around the right volume.
            (
                0.0,
                Some(own(0.0, 0.0005, 1e-5)),
                (Match, Grade::Close, Some(Mesh)),
            ),
            (
                0.0,
                Some(own(0.0, 0.002, 1e-5)),
                (Match, Grade::Wrong, Some(Mesh)),
            ),
            // An accuracy that is worse than the error decides nothing.
            (
                0.0,
                Some(own(0.002, 0.002, 0.01)),
                (Match, Grade::Right, None),
            ),
            (
                0.0005,
                Some(own(0.0, 0.0, 0.01)),
                (MatchLoose, Grade::Close, Some(Undecided)),
            ),
            (0.0005, None, (MatchLoose, Grade::Close, Some(Undecided))),
        ] {
            assert_eq!(
                grade(&part(reported), meshes.clone()),
                expected,
                "{reported} {meshes:?}"
            );
        }
        // The box counts as well: that of the meshes for the shape, that which the
        // kernel reports as a number.
        let mut longer = UNIT;
        longer.max[2] += 0.02;
        let meshes = Some(Own {
            bbox: longer,
            ..own(0.0, 0.0, 1e-5)
        });
        assert_eq!(
            grade(&part(0.0), meshes),
            (Match, Grade::Close, Some(Shape))
        );
        // Another shape may have the right volume and box. Its own area gives it away.
        let result = Body {
            area: 2200.0 * 1.002,
            ..body(UNIT)
        };
        let meshes = Some(own(0.0, 0.002, 1e-5));
        assert_eq!(
            grade(&result, meshes),
            (Mismatch, Grade::Wrong, Some(Shape))
        );
        let result = Body {
            bbox: longer,
            ..body(UNIT)
        };
        let exact = Some(own(0.0, 0.0, 1e-5));
        assert_eq!(
            grade(&result, exact),
            (MatchLoose, Grade::Close, Some(Number))
        );
    }

    #[test]
    fn the_numbers_that_the_meshes_contradict_are_named() {
        let against = |result: &Body, own: Own| {
            let reference = Reference::Box(UNIT);
            let j = judge_measured(result, Some(own), &reference, &tol(), defl(&UNIT), 1);
            // Nothing else is known about the part.
            assert_eq!((j.grade, j.fault), (None, None));
            j.comparison.own.unwrap().contradicts
        };
        let right = body(UNIT);
        assert_eq!(against(&right, own(0.0, 0.0, 1e-5)), [""; 0]);
        assert_eq!(against(&right, own(0.002, 0.002, 0.01)), [""; 0]);
        assert_eq!(against(&right, own(0.002, 0.0, 1e-5)), ["volume"]);
        assert_eq!(against(&right, own(0.002, 0.002, 1e-5)), ["volume", "area"]);
        let mut shifted = own(0.0, 0.0, 1e-5);
        shifted.bbox.min[0] -= 0.01;
        assert_eq!(against(&right, shifted), ["box"]);
    }

    #[test]
    fn a_near_point_is_a_mistake_from_three_deflections_off_the_reference() {
        let d = 1e-4 * UNIT.diagonal();
        for (share, grade) in [(0.99, Grade::Close), (1.01, Grade::Wrong)] {
            // The point is above the top, and so is the result, by less.
            let above = share * 3.0 * d;
            let mut taller = UNIT;
            taller.max[2] += 0.9f64.mul_add(-d, above);
            let design = Analytic {
                bbox: UNIT,
                volume: 6000.0,
                area: 2200.0,
                witnesses: vec![([5.0, 10.0, UNIT.max[2] + above], false)],
                clearance: None,
                shells: None,
            };
            let reference = Reference::Designed(Box::new(body(UNIT)), Box::new(design));
            let out = judge(&body(taller), &reference, &tol(), d, 1);
            assert_eq!(out.2, Some(grade), "{share}: {out:?}");
        }
    }

    #[test]
    fn a_missing_or_empty_mesh_never_matches() {
        for reference in [brep(body(UNIT)), Reference::Box(UNIT)] {
            let mut none = body(UNIT);
            none.mesh = None;
            let out = run(&none, &reference);
            assert_eq!(out.0, Verdict::Mismatch, "{out:?}");
            assert!(cause_of(&out).starts_with("no-mesh"), "{out:?}");
            let mut empty = body(UNIT);
            empty.mesh = Some(Mesh::default());
            let out = run(&empty, &reference);
            assert_eq!(out.0, Verdict::Mismatch, "{out:?}");
            assert!(cause_of(&out).starts_with("empty-mesh"), "{out:?}");
        }
    }

    #[test]
    fn a_reference_without_a_closed_mesh_is_invalid() {
        let mut none = body(UNIT);
        none.mesh = None;
        let mut open = body(UNIT);
        open.mesh.as_mut().unwrap().indices.truncate(30);
        let mut empty = body(UNIT);
        empty.mesh = Some(Mesh::default());
        for reference in [none, open, empty] {
            let out = run(&body(UNIT), &brep(reference));
            assert_eq!(out.0, Verdict::ReferenceInvalid, "{out:?}");
        }
    }

    #[test]
    fn a_box_reference_still_holds_the_result_to_itself() {
        // A body that reports the right box and nothing else true.
        for (volume, area, faces) in [
            (0.0, 2200.0, 6),
            (-100.0, 2200.0, 6),
            (6000.0, 0.0, 6),
            (6000.0, 2200.0, 0),
        ] {
            let mut b = body(UNIT);
            b.volume = volume;
            b.area = area;
            b.faces = faces;
            let out = run(&b, &Reference::Box(UNIT));
            assert_eq!(out.0, Verdict::Mismatch, "{volume} {area} {faces}: {out:?}");
        }
        // The right box reported over a mesh of another box.
        let mut elsewhere = body(UNIT);
        let mut other = UNIT;
        other.min[0] += 5.0;
        other.max[0] += 5.0;
        elsewhere.mesh = Some(box_mesh(&other));
        let out = run(&elsewhere, &Reference::Box(UNIT));
        assert_eq!(out.0, Verdict::Mismatch);
        assert!(cause_of(&out).contains("mesh box"), "{out:?}");
        // An area the mesh does not have.
        let mut area = body(UNIT);
        area.area *= 1.5;
        let out = run(&area, &Reference::Box(UNIT));
        assert_eq!(out.0, Verdict::Mismatch);
        assert!(cause_of(&out).contains("mesh area"), "{out:?}");
        // And the honest body still matches.
        assert_eq!(run(&body(UNIT), &Reference::Box(UNIT)).0, Verdict::Match);
    }

    #[test]
    fn thin_parts_are_meshed_by_their_thickness() {
        let plate = frame([0.0, 0.0, 100.0, 100.0], [20.0, 40.0, 40.0, 60.0], 0.0, 0.5);
        let by_box = deflection(&plate.bbox, None, &tol());
        let by_body = deflection(&plate.bbox, thickness(&plate), &tol());
        assert!(by_box <= 5.0 * tol().deflection, "{by_box}");
        assert!(by_body <= by_box);
        // A chunky part keeps the diagonal.
        assert!(
            1e-3f64
                .mul_add(
                    -UNIT.diagonal(),
                    deflection(&UNIT, thickness(&body(UNIT)), &tol())
                )
                .abs()
                < 1e-12
        );
    }

    #[test]
    fn a_thin_plate_self_inconsistent_volume_is_caught() {
        // Before thickness-bound deflection and relative slack, a 0.5 mm
        // plate's slack (2 x 0.14 x 20 000 mm²) exceeded its whole volume.
        let plate = frame([0.0, 0.0, 100.0, 100.0], [20.0, 40.0, 40.0, 60.0], 0.0, 0.5);
        let mut half = frame(
            [0.0, 0.0, 100.0, 100.0],
            [20.0, 40.0, 40.0, 60.0],
            0.0,
            0.25,
        );
        half.volume = plate.volume;
        half.area = plate.area;
        half.bbox = plate.bbox;
        let out = run(&half, &Reference::Box(plate.bbox));
        assert_eq!(out.0, Verdict::Mismatch, "{out:?}");
        let out = run(&half, &brep(plate));
        assert_eq!(out.0, Verdict::Mismatch, "{out:?}");
    }

    #[test]
    fn a_thin_plate_is_probed_inside_and_a_misplaced_hole_is_a_mismatch() {
        let outer = [0.0, 0.0, 100.0, 100.0];
        let reference = frame(outer, [20.0, 43.0, 34.0, 57.0], 0.0, 0.5);
        // The identical plate matches, with probes decided in its material.
        let out = run(&reference.clone(), &brep(reference.clone()));
        assert_eq!(out.0, Verdict::Match, "{out:?}");
        assert!(out.2.probes.unwrap().inside >= MIN_INSIDE, "{out:?}");
        // The hole moved: same box, volume, area and counts.
        let moved = frame(outer, [66.0, 43.0, 80.0, 57.0], 0.0, 0.5);
        let out = run(&moved, &brep(reference));
        assert_eq!(out.0, Verdict::Mismatch, "{out:?}");
        let probes = out.2.probes.unwrap();
        assert!(probes.disagree > 0, "probes blind to the plate: {probes:?}");
        assert!(probes.share().unwrap() > tol().loose_probes, "{probes:?}");
    }

    #[test]
    fn cuts_can_reach_a_bound_in_stages_but_cannot_skip_material() {
        let slab = |lo, hi| Aabb {
            min: [0.0, 0.0, lo],
            max: [10.0, 20.0, hi],
        };
        let mut bounds = HistoryBounds {
            bbox: slab(0.0, 30.0),
            exact: false,
            cuts: vec![slab(20.0, 30.0), slab(10.0, 20.0)],
            intersects: false,
            blends: false,
            edits: false,
        };
        let short = slab(0.0, 10.0);
        assert!(consistency(&bounds, &short, &tol()).is_ok());
        bounds.cuts[1] = slab(10.0, 19.0);
        assert!(consistency(&bounds, &short, &tol()).is_err());
        bounds.cuts = vec![slab(0.0, 7.0), slab(13.0, 20.0), slab(6.0, 13.0)];
        let high = slab(20.0, 30.0);
        assert!(consistency(&bounds, &high, &tol()).is_ok());
        bounds.cuts.pop();
        assert!(consistency(&bounds, &high, &tol()).is_err());
    }

    #[test]
    fn consistency_separates_exact_and_bounded_histories() {
        let tol = Tolerances::default();
        let exact = HistoryBounds {
            bbox: UNIT,
            exact: true,
            cuts: vec![],
            intersects: false,
            blends: false,
            edits: false,
        };
        assert!(consistency(&exact, &UNIT, &tol).is_ok());
        let mut taller = UNIT;
        taller.max[2] = 60.0;
        assert!(consistency(&exact, &taller, &tol).is_err());
        // A cut from the top down to z = 30 explains a reference 30 tall.
        let mut top = taller;
        top.min[2] = 30.0;
        let bound = HistoryBounds {
            bbox: taller,
            exact: false,
            cuts: vec![top],
            intersects: false,
            blends: false,
            edits: false,
        };
        assert!(consistency(&bound, &UNIT, &tol).is_ok());
        // A cut that does not reach the top does not.
        let mut inner = top;
        inner.max[2] = 50.0;
        let short = HistoryBounds {
            cuts: vec![inner],
            ..bound
        };
        assert!(
            consistency(&short, &UNIT, &tol)
                .unwrap_err()
                .contains("high z")
        );
        // An intersection can pull in anything.
        let crossed = HistoryBounds {
            intersects: true,
            ..short
        };
        assert!(consistency(&crossed, &UNIT, &tol).is_ok());
        // So can a blend, but neither can reach past what the history adds.
        let rounded = HistoryBounds {
            intersects: false,
            blends: true,
            ..crossed
        };
        assert!(consistency(&rounded, &UNIT, &tol).is_ok());
        let mut beyond = UNIT;
        beyond.max[0] += 1.0;
        assert!(consistency(&rounded, &beyond, &tol).is_err());
        // An edit by faces can carry it on to any place.
        let edited = HistoryBounds {
            edits: true,
            ..rounded
        };
        assert!(consistency(&edited, &beyond, &tol).is_ok());
        let small = HistoryBounds {
            bbox: UNIT,
            exact: false,
            cuts: vec![],
            intersects: false,
            blends: false,
            edits: false,
        };
        assert!(consistency(&small, &taller, &tol).is_err());
    }
}
