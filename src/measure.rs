//! Volume and area of a part from its meshes alone, each with its accuracy. This
//! shows whether the numbers that a kernel reports for its part are true.
//!
//! A mesh cuts the corners of every curved face, so it misses some volume and area.
//! Two estimates say how much, and they rest on different evidence:
//!
//! - **The change between two meshes.** What a mesh misses is proportional to its
//!   deflection. This goes wrong where a mesher limits the angle between triangles,
//!   as many do for small features. Both meshes are then equally coarse there.
//! - **The bulges.** Where two triangles meet at a small angle, the surface rises above
//!   both. The angle says by how much. This goes wrong where triangles are irregular,
//!   or where a flat face really has a shallow kink.
//!
//! The estimate lies in the middle, and how far they are apart is the accuracy.

use serde::{Deserialize, Serialize};

use crate::geom::{Aabb, P3, cross, dot, norm, scale, sub};
use crate::mesh::Mesh;
use crate::protocol::Body;

/// The deflection of each further mesh, as a share of that of the one before.
pub const FINER: f64 = 0.25;
/// How many further meshes to ask for, at most, until the numbers are known accurately.
pub const FINER_MESHES: usize = 3;
/// How many more to ask for when a number of the kernel may be wrong.
const PROOF_MESHES: usize = 1;
/// The accuracy, as a share of the number, that needs no further mesh. An error of a
/// thousandth has to be seen.
const ENOUGH: f64 = 5e-4;
/// Triangles that meet at a larger angle than this, in radians, form a sharp edge.
const SMOOTH: f64 = 0.6;
/// A smaller angle than this is rounding.
const FLAT: f64 = 1e-6;
/// How far a surface may rise above its triangles, in deflections. A mesh that keeps
/// to its deflection stays within one. A higher rise can only be a sharp edge.
const RISE: f64 = 1.5;
/// These shares of the volume and the area of all bulges are added to the accuracy.
/// They and the doubt about uneven triangles are fitted to parts with known answers.
const DOUBT: [f64; 2] = [0.1, 0.5];
/// The accuracy of the volume and of the area is this many times worse than its terms
/// add up to. Meshes with crooked triangles are up to 1.2 and 2.4 times that off.
const MARGIN: [f64; 2] = [1.5, 2.5];
/// A flat facet of a curved face has no more triangles than this.
const FACET: usize = 64;
/// A facet that is this many times as wide as each smooth neighbour is no strip of the
/// same curved face.
const WIDER: f64 = 4.0;
/// The best relative accuracy that is claimed, and that for a flat part whose numbers
/// are those of its mesh.
const BEST: f64 = 1e-6;
const EXACT: f64 = 1e-9;
/// The corners of a mesh in single precision are off by this share of the largest
/// coordinate.
const SINGLE: f64 = 1e-7;

/// A number, and how far it can be from the truth.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Estimate {
    /// The estimate.
    pub value: f64,
    /// The largest error to expect, in the same unit.
    pub accuracy: f64,
}

impl Estimate {
    /// The accuracy as a share of the value.
    #[must_use]
    pub fn relative(&self) -> f64 {
        self.accuracy / self.value.abs()
    }

    /// Whether the estimate proves that the number is not `other`, when that may
    /// itself be off by the share `limit`.
    #[must_use]
    pub fn excludes(&self, other: f64, limit: f64) -> bool {
        let off = (self.value - other).abs();
        let allowed = limit.mul_add(self.value.abs().max(other.abs()), self.accuracy);
        // Not a number is no proof.
        off > allowed
    }
}

/// What the meshes of a part say about it.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Own {
    /// The volume that an ever finer mesh would enclose, mm³.
    pub volume: Estimate,
    /// Its area, mm².
    pub area: Estimate,
    /// The box of the finest mesh.
    pub bbox: Aabb,
    /// How far each side of that box can be from the truth, mm.
    pub sides: f64,
    /// The kernel's own numbers that this proves wrong: `volume`, `area` or `box`.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub contradicts: Vec<String>,
}

impl Own {
    /// Whether the volume and the area are known well enough to need no finer mesh.
    #[must_use]
    pub fn is_accurate(&self) -> bool {
        [self.volume, self.area]
            .iter()
            .all(|e| e.relative() <= ENOUGH)
    }

    /// Which of the volume, the area and the box of `body` this proves wrong.
    fn disputes(&self, body: &Body, strict: f64) -> [bool; 3] {
        let slack = strict.mul_add(self.bbox.diagonal(), self.sides);
        [
            self.volume.excludes(body.volume, strict),
            self.area.excludes(body.area, strict),
            self.bbox.max_bound_difference(&body.bbox) > slack,
        ]
    }

    /// The same, but a volume or an area that contradicts `body` is known no better than
    /// what is `hidden` allows.
    fn doubting(mut self, hidden: [f64; 2], body: &Body, strict: f64) -> Self {
        let seen = self.disputes(body, strict);
        for ((number, hidden), seen) in [&mut self.volume, &mut self.area]
            .into_iter()
            .zip(hidden)
            .zip(seen)
        {
            if seen {
                number.accuracy += hidden;
            }
        }
        self
    }

    /// Note which of the numbers of `body` this proves wrong.
    #[must_use]
    pub fn against(mut self, body: &Body, strict: f64) -> Self {
        let names = ["volume", "area", "box"].into_iter();
        let wrong = names.zip(self.disputes(body, strict)).filter(|c| c.1);
        self.contradicts = wrong.map(|c| c.0.to_owned()).collect();
        self
    }
}

/// What the bulges add.
#[derive(Debug, Clone, Copy, Default)]
struct Missing {
    /// The sum.
    net: f64,
    /// The sum without signs.
    gross: f64,
    /// How much larger that could be where triangles of unequal height meet.
    uneven: f64,
    /// What is too high for a bulge, but not by much. The mesh may be coarser than it
    /// was asked to be. A sharp edge gets out of this range with a finer mesh.
    high: f64,
}

impl Missing {
    fn add(&mut self, x: f64, high: bool) {
        if high {
            self.high += x.abs();
        } else {
            self.net += x;
            self.gross += x.abs();
        }
    }
}

/// Measure a part from its first mesh and from finer ones, which `ask` gets at the
/// deflection it is given. A part that the first mesh [settles](Reading::settles) needs
/// none, and most need one or two. A third one follows when they were too coarse. Returns what the meshes say, and why a mesh that was
/// needed did not help. Both are there when an earlier one said something already.
///
/// A mesh may leave out what rises by less than its deflection. So when the meshes
/// contradict the volume or the area of `body` by more than the share `strict`, they
/// have to do so even if as much as that is hidden on every face that looks flat.
/// One mesh that does is a proof. A number that any mesh contradicts stays suspect until
/// a mesh that is accurate enough agrees with it. Further meshes are asked for until
/// each suspect is proven wrong, and it is known accurately how wrong. Of several proofs
/// the best is returned, and without a proof the best estimate.
pub fn look(
    first: Reading,
    body: &Body,
    strict: f64,
    mut ask: impl FnMut(f64) -> Result<Reading, String>,
) -> (Option<Own>, Option<String>) {
    if first.settles(body) {
        return (Some(first.with(None)), None);
    }
    let mut deflection = first.deflection;
    let mut coarse = first;
    // With how much volume and area may be hidden.
    let mut best: Option<(Own, [f64; 2])> = None;
    let (mut why, mut suspect) = (None, [false; 2]);
    for n in 1..=FINER_MESHES + PROOF_MESHES {
        deflection *= FINER;
        let fine = match ask(deflection) {
            Ok(fine) => fine,
            Err(failed) => {
                why = Some(failed);
                break;
            }
        };
        if !fine.shows(&coarse, body) {
            why = Some("the mesh of its curved faces gets no finer".to_owned());
            if n >= FINER_MESHES && suspect == [false; 2] {
                break;
            }
            continue;
        }
        let mut own = coarse.with(Some(&fine));
        let mut hidden = fine.hidden(body);
        let numbers = [(own.volume, body.volume), (own.area, body.area)];
        for (suspect, (estimate, number)) in suspect.iter_mut().zip(numbers) {
            *suspect =
                estimate.excludes(number, strict) || (*suspect && estimate.relative() > ENOUGH);
        }
        if let Some((before, was)) = best {
            if tells_more(
                (before.volume, was[0]),
                (own.volume, hidden[0]),
                body.volume,
                strict,
            ) {
                (own.volume, hidden[0]) = (before.volume, was[0]);
            }
            if tells_more(
                (before.area, was[1]),
                (own.area, hidden[1]),
                body.area,
                strict,
            ) {
                (own.area, hidden[1]) = (before.area, was[1]);
            }
            let rank = |own: &Own| (!own.disputes(body, strict)[2], own.sides);
            if rank(&before) < rank(&own) {
                (own.bbox, own.sides) = (before.bbox, before.sides);
            }
        }
        let sure = own.clone().doubting(hidden, body, strict);
        let enough = sure.is_accurate() || (n >= FINER_MESHES && suspect == [false; 2]);
        let proven = sure.disputes(body, strict);
        let unsure = (0..2).any(|k| suspect[k] && !proven[k]);
        (best, why) = (Some((own, hidden)), None);
        if enough && !unsure {
            break;
        }
        coarse = fine;
    }
    let own = best.map(|(own, hidden)| own.doubting(hidden, body, strict));
    (own, why)
}

/// Whether an estimate says more about the `number` of a kernel than another. Each comes
/// with how much may be hidden from it. A proof that the number is wrong says the most.
fn tells_more(this: (Estimate, f64), other: (Estimate, f64), number: f64, strict: f64) -> bool {
    let rank = |(mut estimate, hidden): (Estimate, f64)| {
        estimate.accuracy += hidden;
        (!estimate.excludes(number, strict), estimate.accuracy)
    };
    rank(this) < rank(other)
}

/// One closed mesh, measured.
#[derive(Debug, Clone)]
pub struct Reading {
    volume: f64,
    area: f64,
    missing_volume: Missing,
    missing_area: Missing,
    curved: bool,
    /// Whether some triangles meet as they do on a curved face.
    smooth: bool,
    /// Whether some do that and are too coarse for the deflection.
    steep: bool,
    triangles: usize,
    /// How many flat pieces the mesh has. Adjoining triangles in one plane are one.
    facets: usize,
    /// The area of all facets that are no strips of a curved face.
    flat: f64,
    bbox: Aabb,
    deflection: f64,
    /// The length of all sharp edges.
    outline: f64,
    /// How far rounding can have moved a corner.
    rounding: f64,
}

/// Two triangles that share an edge.
struct Pair {
    ends: [u32; 2],
    /// The triangles, their unit normals and their third corners.
    faces: [usize; 2],
    /// The facets that they are part of, each named after one of its triangles.
    facets: [usize; 2],
    normals: [P3; 2],
    thirds: [u32; 2],
    /// How far each side reaches from the edge.
    heights: [f64; 2],
    angle: f64,
}

/// The triangle that stands for the facet of triangle `n`.
const fn top(facet: &mut [usize], mut n: usize) -> usize {
    while facet[n] != n {
        facet[n] = facet[facet[n]];
        n = facet[n];
    }
    n
}

/// A mesher may cut a flat facet of a curved face into many triangles. The bulge over
/// it is as wide as the whole facet, so take the heights from that. A facet with many
/// triangles is a flat face, and then the other side counts. An edge inside a facet is
/// none. Returns the facet of each triangle.
fn widen(
    pairs: &mut Vec<Pair>,
    corners: &[[u32; 3]],
    rounding: f64,
    at: impl Fn(u32) -> P3,
) -> Vec<usize> {
    let mut facet: Vec<usize> = (0..corners.len()).collect();
    for pair in pairs.iter() {
        let low = pair.heights[0].min(pair.heights[1]);
        if pair.angle <= FLAT.max(4.0 * rounding / low) {
            let [a, b] = pair.faces.map(|n| top(&mut facet, n));
            facet[a] = b;
        }
    }
    let facet: Vec<usize> = (0..corners.len()).map(|n| top(&mut facet, n)).collect();
    pairs.retain_mut(|p| {
        p.facets = p.faces.map(|n| facet[n]);
        p.facets[0] != p.facets[1]
    });
    let mut members: Vec<(usize, usize)> = facet.iter().copied().zip(0..).collect();
    members.sort_unstable();
    for pair in pairs {
        let start = at(pair.ends[0]);
        let along = unit(sub(at(pair.ends[1]), start));
        let mut reach = pair.heights;
        for side in 0..2 {
            let whole = pair.facets[side];
            let first = members.partition_point(|m| m.0 < whole);
            let some = members[first..].iter().take(FACET + 1);
            let count = some.take_while(|m| m.0 == whole).count();
            if count > FACET {
                reach[side] = f64::INFINITY;
            } else if count > 1 {
                reach[side] = members[first..first + count]
                    .iter()
                    .flat_map(|m| corners[m.1])
                    .map(|c| norm(cross(along, sub(at(c), start))))
                    .fold(reach[side], f64::max);
            }
        }
        if reach.iter().any(|r| r.is_finite()) {
            pair.heights = reach;
        }
    }
    facet
}

fn unit(v: P3) -> P3 {
    let n = norm(v);
    if n > 0.0 { scale(v, 1.0 / n) } else { v }
}

/// Whether the kernel says that all faces are flat.
fn is_flat(body: &Body) -> bool {
    !body.face_kinds.is_empty() && body.face_kinds.keys().all(|k| k == "plane")
}

/// Whether the faces of a body may all be flat, whatever the kernel stores them as. A loft can
/// give a flat side a freeform surface.
fn may_be_flat(body: &Body) -> bool {
    let kinds = &body.face_kinds;
    !kinds.is_empty() && kinds.keys().all(|k| k == "plane" || k == "bspline")
}

impl Reading {
    /// Measure a mesh that was asked for at `deflection` mm. `None` when it is not
    /// closed, so that it encloses nothing.
    #[must_use]
    pub fn of(mesh: &Mesh, deflection: f64) -> Option<Self> {
        mesh.validate_buffers().ok()?;
        let (mesh, defects) = mesh.joined();
        if defects > 0 || mesh.indices.is_empty() {
            return None;
        }
        let corners = mesh.corners(&mesh.welded());
        let at = |i: u32| -> P3 {
            let i = i as usize * 3;
            std::array::from_fn(|k| mesh.positions[i + k])
        };
        let mut out = Self {
            volume: mesh.signed_volume(),
            area: 0.0,
            missing_volume: Missing::default(),
            missing_area: Missing::default(),
            curved: false,
            smooth: false,
            steep: false,
            triangles: corners.len(),
            facets: 0,
            flat: 0.0,
            bbox: Aabb::empty(),
            deflection,
            outline: 0.0,
            rounding: 0.0,
        };
        #[allow(clippy::cast_possible_truncation, clippy::float_cmp)]
        let single = |x: &f64| f64::from(*x as f32) == *x;
        if mesh.positions.iter().all(single) {
            let reach = mesh.positions.iter().fold(0.0f64, |r, x| r.max(x.abs()));
            out.rounding = SINGLE * reach;
        }
        // Twice the area of each triangle, and its unit normal.
        let faces: Vec<(f64, P3)> = corners
            .iter()
            .map(|t| {
                let [a, b, c] = t.map(at);
                for p in [a, b, c] {
                    out.bbox.include(p);
                }
                let n = cross(sub(b, a), sub(c, a));
                out.area = 0.5f64.mul_add(norm(n), out.area);
                (norm(n), unit(n))
            })
            .collect();
        let mut edges: Vec<([u32; 2], usize, u32)> = corners
            .iter()
            .enumerate()
            .flat_map(|(n, t)| {
                [(0, 1, 2), (1, 2, 0), (2, 0, 1)]
                    .map(|(a, b, c)| ([t[a].min(t[b]), t[a].max(t[b])], n, t[c]))
            })
            .collect();
        edges.sort_unstable();
        let mut pairs = Vec::new();
        for both in edges.chunk_by(|a, b| a.0 == b.0) {
            let &[(ends, m, c), (_, n, d)] = both else {
                continue;
            };
            let length = norm(sub(at(ends[1]), at(ends[0])));
            let ((area, normal), (other_area, other)) = (faces[m], faces[n]);
            if length > 0.0 && area > 0.0 && other_area > 0.0 {
                pairs.push(Pair {
                    ends,
                    faces: [m, n],
                    facets: [m, n],
                    normals: [normal, other],
                    thirds: [c, d],
                    heights: [area / length, other_area / length],
                    angle: norm(cross(normal, other)).atan2(dot(normal, other)),
                });
            }
        }
        let facets = widen(&mut pairs, &corners, out.rounding, at);
        let mut flats = vec![0.0; corners.len()];
        for (facet, (area, _)) in facets.into_iter().zip(&faces) {
            flats[facet] += 0.5 * area;
        }
        out.facets = flats.iter().filter(|area| **area > 0.0).count();
        out.bulges(pairs, &mut flats, at);
        out.flat = flats.iter().sum();
        Some(out)
    }

    /// Add up what bulges between the triangles of each pair. The facets that are strips
    /// of a curved face lose their area in `flats`.
    fn bulges(&mut self, pairs: Vec<Pair>, flats: &mut [f64], at: impl Fn(u32) -> P3) {
        let mut sharp = Vec::new();
        let mut unclear = Vec::new();
        for pair in pairs {
            let length = norm(sub(at(pair.ends[1]), at(pair.ends[0])));
            // The lower height counts for both sides. At the end of a curved face the
            // other one may belong to a large flat face.
            let [a, b] = pair.heights;
            let (height, higher) = (a.min(b), a.max(b));
            let rise = height * pair.angle / 8.0;
            let bulges = rise <= RISE * self.deflection;
            self.curved |= pair.angle > FLAT && bulges;
            if !bulges || pair.angle >= SMOOTH {
                self.outline += length;
            }
            self.steep |= pair.angle < SMOOTH && !bulges;
            if pair.angle > FLAT && pair.angle < SMOOTH {
                for (facet, own, other) in [(0, a, b), (1, b, a)] {
                    if own <= WIDER * other {
                        flats[pair.facets[facet]] = 0.0;
                    }
                }
            }
            if pair.angle >= SMOOTH || rise > RISE * self.deflection / FINER {
                sharp.push(pair);
                continue;
            }
            self.smooth |= pair.angle > FLAT;
            // Beside a convex edge the surface is outside the mesh.
            let out_of = dot(sub(at(pair.thirds[1]), at(pair.ends[0])), pair.normals[0]);
            let volume = length * height * height * pair.angle / 12.0;
            let sign = if out_of <= 0.0 { 1.0 } else { -1.0 };
            self.missing_volume.add(sign * volume, !bulges);
            let bend = pair.angle.powi(2) / 24.0;
            self.missing_area.add(length * height * bend, !bulges);
            if bulges {
                // Inside a curved face the higher one would count too, as far as it
                // keeps to the deflection.
                let most = 8.0 * RISE * self.deflection / pair.angle.max(FLAT);
                let higher = higher.min(most).max(height);
                let spread = (higher - height) * (higher + height);
                self.missing_volume.uneven += length * spread * pair.angle / 24.0;
                self.missing_area.uneven += length * (higher - height) * bend / 2.0;
            } else {
                unclear.extend(pair.ends);
            }
        }
        unclear.sort_unstable();
        self.rims(&sharp, &unclear, at);
    }

    /// The rim of a curved face is a curve too, and beside it a flat face misses area,
    /// or has too much. Where just two sharp edges meet at a small turn, the curve
    /// bulges away from both. At the corners in `unclear` it may not.
    fn rims(&mut self, sharp: &[Pair], unclear: &[u32], at: impl Fn(u32) -> P3) {
        let mut ends: Vec<(u32, u32, usize)> = sharp
            .iter()
            .enumerate()
            .flat_map(|(n, p)| [(p.ends[0], p.ends[1], n), (p.ends[1], p.ends[0], n)])
            .collect();
        ends.sort_unstable();
        for both in ends.chunk_by(|a, b| a.0 == b.0) {
            let &[(corner, from, m), (_, to, n)] = both else {
                continue;
            };
            let before = sub(at(corner), at(from));
            let after = sub(at(to), at(corner));
            let turn = norm(cross(before, after)).atan2(dot(before, after));
            let length = norm(before).min(norm(after));
            let rise = length * turn / 8.0;
            if turn <= FLAT || turn >= SMOOTH || rise > RISE * self.deflection / FINER {
                continue;
            }
            let high = rise > RISE * self.deflection || unclear.binary_search(&corner).is_ok();
            let bulge = unit(sub(unit(before), unit(after)));
            for pair in [&sharp[m], &sharp[n]] {
                let along = sub(at(pair.ends[1]), at(pair.ends[0]));
                for (normal, third) in pair.normals.iter().zip(pair.thirds) {
                    // In the plane of the triangle, out of it and across the edge.
                    let mut across = unit(cross(along, *normal));
                    if dot(across, sub(at(third), at(pair.ends[0]))) > 0.0 {
                        across = scale(across, -1.0);
                    }
                    let segment = turn * length * length / 12.0;
                    self.missing_area
                        .add(0.5 * segment * dot(bulge, across), high);
                }
            }
        }
    }

    /// Whether this mesh alone confirms the numbers of `body`: no face looks curved,
    /// and the numbers are those of the mesh. A finer one would add nothing.
    #[must_use]
    pub fn settles(&self, body: &Body) -> bool {
        let same = |a: f64, b: f64| (a - b).abs() <= EXACT * b.abs();
        let off = self.bbox.max_bound_difference(&body.bbox);
        !self.curved
            && same(self.volume, body.volume)
            && same(self.area, body.area)
            && off <= EXACT * self.bbox.diagonal()
    }

    /// Whether this mesh, asked for as a finer one than `before`, tells anything about
    /// the curved faces of `body`. It does not when it shows none of them. Nor when the
    /// mesher has a limit of its own, and gives a mesh again that is too coarse by now.
    /// A finer mesh with one flat piece for each freeform face shows that they are flat.
    fn shows(&self, before: &Self, body: &Body) -> bool {
        let finer = self.triangles > before.triangles;
        is_flat(body)
            || (self.smooth && (finer || !self.steep))
            || (finer && may_be_flat(body) && self.facets <= body.faces)
    }

    /// How much volume and area a mesh of `body` may leave out where it looks flat. When
    /// a face rises, the faces beside it get wider, and each sharp edge has two sides. A
    /// kernel that reports flat faces only has nothing to hide.
    fn hidden(&self, body: &Body) -> [f64; 2] {
        if is_flat(body) {
            [0.0; 2]
        } else {
            [self.flat, 2.0 * self.outline].map(|x| x * self.deflection)
        }
    }

    /// What this mesh and a finer one of the same part say. Without a finer one this
    /// mesh has to [settle](Self::settles) the numbers.
    #[must_use]
    pub fn with(&self, finer: Option<&Self>) -> Own {
        let fine = finer.unwrap_or(self);
        let estimate = |coarse: f64, value: f64, missing: Missing, kind: usize, rounding: f64| {
            if finer.is_none() {
                let accuracy = EXACT * value.abs();
                return Estimate { value, accuracy };
            }
            let ratio = fine.deflection / self.deflection;
            let change = (value - coarse).mul_add(ratio / (1.0 - ratio), value);
            let bulges = value + missing.net;
            let gap = (change - bulges).abs();
            let off = DOUBT[kind].mul_add(missing.gross, gap + missing.uneven + missing.high);
            Estimate {
                value: f64::midpoint(change, bulges),
                accuracy: MARGIN[kind].mul_add(off, BEST.mul_add(value.abs(), rounding)),
            }
        };
        Own {
            volume: estimate(
                self.volume,
                fine.volume,
                fine.missing_volume,
                0,
                fine.rounding * fine.area,
            ),
            area: estimate(
                self.area,
                fine.area,
                fine.missing_area,
                1,
                fine.rounding * fine.outline,
            ),
            bbox: fine.bbox,
            sides: if finer.is_some() {
                RISE.mul_add(fine.deflection, fine.rounding)
            } else {
                EXACT * fine.bbox.diagonal()
            },
            contradicts: Vec::new(),
        }
    }
}

#[cfg(test)]
mod tests {
    #![allow(
        clippy::unwrap_used,
        clippy::cast_possible_truncation,
        clippy::cast_precision_loss,
        clippy::cast_sign_loss
    )]

    use std::collections::BTreeMap;
    use std::f64::consts::{PI, TAU};

    use super::*;
    use crate::mesh::box_mesh;

    /// Turn a closed outline of (radius, height) about the z axis in `n` steps.
    fn turned(outline: &[[f64; 2]], n: usize) -> Mesh {
        let m = outline.len();
        let mut mesh = Mesh {
            positions: Vec::new(),
            indices: Vec::new(),
        };
        for j in 0..n {
            let (sin, cos) = (TAU * j as f64 / n as f64).sin_cos();
            for [r, z] in outline {
                mesh.positions.extend([r * cos, r * sin, *z]);
            }
            for i in 0..m {
                let at = |j: usize, i: usize| (j % n * m + i % m) as u32;
                let [a, b, c, d] = [at(j, i), at(j + 1, i), at(j + 1, i + 1), at(j, i + 1)];
                mesh.indices.extend([a, b, c, a, c, d]);
            }
        }
        mesh
    }

    /// How many steps keep a circle within a deflection. Most meshers also limit the
    /// angle, here to `most` radians.
    fn steps(radius: f64, deflection: f64, most: f64) -> usize {
        let angle = 2.0 * (1.0 - deflection / radius).acos();
        (TAU / angle.min(most)).ceil() as usize
    }

    /// A ring of 10 to 4 mm and 5 mm high, and a torus of 10 and 3 mm.
    fn ring(d: f64, most: f64) -> Mesh {
        let outline = [[4.0, 0.0], [10.0, 0.0], [10.0, 5.0], [4.0, 5.0]];
        turned(&outline, steps(10.0, d, most))
    }

    fn torus(d: f64, most: f64) -> Mesh {
        let n = steps(3.0, d, most);
        let outline: Vec<_> = (0..n)
            .map(|i| (TAU * i as f64 / n as f64).sin_cos())
            .map(|(sin, cos)| [3.0f64.mul_add(cos, 10.0), 3.0 * sin])
            .collect();
        turned(&outline, steps(13.0, d, most))
    }

    /// Four triangles for each one.
    fn split(mesh: &Mesh) -> Mesh {
        let at = |i: u32| std::array::from_fn(|k| mesh.positions[i as usize * 3 + k]);
        let mut out = Vec::new();
        for t in mesh.indices.as_chunks::<3>().0 {
            let [a, b, c]: [P3; 3] = t.map(at);
            let half = |p: P3, q: P3| std::array::from_fn(|k| f64::midpoint(p[k], q[k]));
            let [ab, bc, ca] = [half(a, b), half(b, c), half(c, a)];
            for p in [a, ab, ca, ab, b, bc, ca, bc, c, ab, bc, ca] {
                out.extend(p);
            }
        }
        Mesh {
            indices: (0..out.len() as u32 / 3).collect(),
            positions: out,
        }
    }

    /// In single precision and ten metres from the origin.
    fn single(mesh: &Mesh) -> Mesh {
        let as_single = |x: &f64| f64::from((*x + 1e4) as f32);
        Mesh {
            positions: mesh.positions.iter().map(as_single).collect(),
            indices: mesh.indices.clone(),
        }
    }

    fn two(mesh: impl Fn(f64) -> Mesh, d: f64) -> Own {
        let read = |d| Reading::of(&mesh(d), d).unwrap();
        read(d).with(Some(&read(FINER * d)))
    }

    fn body(volume: f64, area: f64, bbox: Aabb) -> Body {
        Body {
            volume,
            area,
            bbox,
            faces: 1,
            edges: 1,
            vertices: 1,
            face_kinds: BTreeMap::new(),
            valid: true,
            invalid_reason: None,
            mesh: None,
            ms: None,
        }
    }

    type Make = fn(f64, f64) -> Mesh;

    const RING: [f64; 2] = [PI * 84.0 * 5.0, TAU * (84.0 + 14.0 * 5.0)];
    const TORUS: [f64; 2] = [2.0 * PI * PI * 90.0, 4.0 * PI * PI * 30.0];
    /// Each with its number of flat faces.
    const PARTS: [(Make, [f64; 2], usize); 2] = [(ring, RING, 2), (torus, TORUS, 0)];

    #[test]
    fn the_estimate_is_as_accurate_as_it_says() {
        type Change = fn(&Mesh) -> Mesh;
        let forms: [(&str, Change); 3] =
            [("plain", Mesh::clone), ("split", split), ("single", single)];
        for (make, truth, _) in PARTS {
            // The last one gives the same mesh both times.
            for most in [f64::INFINITY, 0.25, 0.05] {
                for (form, change) in forms {
                    let own = two(|d| change(&make(d, most)), 0.05);
                    for (e, truth) in [own.volume, own.area].iter().zip(truth) {
                        let off = (e.value - truth).abs();
                        assert!(off <= e.accuracy, "{form} {most} {truth}: {e:?}");
                        assert!(!e.excludes(truth, 0.0));
                        if form != "single" {
                            assert!(e.accuracy < 1e-2 * truth, "{form} {most} {truth}: {e:?}");
                            assert!(e.excludes(truth * 1.02, 0.0));
                        }
                    }
                }
            }
        }
    }

    #[test]
    fn a_shallow_edge_is_not_taken_for_a_curve() {
        // A wedge whose top rises by a hundredth. Nothing says that it is no curve.
        let mut mesh = box_mesh(&Aabb {
            min: [0.0; 3],
            max: [10.0; 3],
        });
        for p in mesh.positions.as_chunks_mut::<3>().0 {
            if p[2] > 5.0 && p[0] > 5.0 && p[1] > 5.0 {
                p[2] += 0.1;
            }
        }
        let truth = [
            mesh.signed_volume(),
            crate::mesh::Indexed::new(&mesh).area(),
        ];
        let own = two(|_| mesh.clone(), 0.02);
        for (e, truth) in [own.volume, own.area].iter().zip(truth) {
            assert!((e.value - truth).abs() <= e.accuracy, "{e:?}");
            assert!(e.accuracy < 1e-2 * truth);
        }
    }

    /// Look at a part with these exact numbers, and list what was asked for.
    fn looked(mesh: &dyn Fn(f64) -> Mesh, kinds: &[(&str, usize)], truth: [f64; 2]) -> Look {
        let read = |d| Reading::of(&mesh(d), d).unwrap();
        let mut part = body(truth[0], truth[1], read(1e-4).bbox);
        for (kind, n) in kinds {
            part.face_kinds.insert((*kind).to_owned(), *n);
        }
        let mut asked = Vec::new();
        let (own, why) = look(read(0.02), &part, 1e-6, |d| {
            asked.push(d);
            Ok(read(d))
        });
        (own.map(|own| own.against(&part, 1e-6)), why, asked)
    }

    type Look = (Option<Own>, Option<String>, Vec<f64>);

    #[test]
    fn a_mesher_with_a_limit_of_its_own_is_not_blamed() {
        let mut unknown = 0;
        // The coarsest mesh is a hundred times too coarse, and has sharp edges only.
        for least in [3.0, 0.5, 0.1, 0.02, 0.015, 0.006, 0.004, 0.0015, 0.0] {
            for (make, truth, planes) in PARTS {
                let mesh = |d: f64| make(d.max(least), 1.0);
                let (own, why, asked) = looked(&mesh, &[("torus", 1), ("plane", planes)], truth);
                assert!((1..=FINER_MESHES).contains(&asked.len()));
                let Some(own) = own else {
                    assert!(why.unwrap().contains("gets no finer"));
                    unknown += 1;
                    continue;
                };
                assert_eq!(own.contradicts, [""; 0], "{least}: {own:?}");
                for (e, truth) in [own.volume, own.area].iter().zip(truth) {
                    assert!((e.value - truth).abs() <= e.accuracy, "{least} {e:?}");
                }
            }
        }
        assert_eq!(unknown, 8);
    }

    #[test]
    fn a_ball_as_a_block_is_not_blamed_and_flat_faces_are_what_they_are() {
        // The same crude mesh of a curved face each time, beside one that gets finer.
        let crude = |_: f64| turned(&[[0.0, -1.0], [1.0, 0.0], [0.0, 1.0]], 4);
        let ball = [4.0 / 3.0 * PI, 4.0 * PI];
        let (own, why, asked) = looked(&crude, &[("sphere", 1)], ball);
        assert_eq!((own, asked.len()), (None, FINER_MESHES));
        assert!(why.unwrap().contains("gets no finer"));
        // Its faces are flat, so its numbers are wrong.
        let (own, why, asked) = looked(&crude, &[("plane", 8)], ball);
        assert_eq!(own.unwrap().contradicts, ["volume", "area"]);
        assert_eq!((why, asked.len()), (None, 1));
    }

    #[test]
    fn a_flat_face_that_is_stored_as_freeform_is_flat() {
        // A plate with more triangles each time.
        let read = |d: f64| {
            let times = (0.02 / d).log(4.0).round() as usize;
            let plate = beside(turned(&[], 0), 1, |_| 1.0);
            let mesh = (0..times).fold(plate, |mesh, _| split(&mesh));
            Reading::of(&mesh, d).unwrap()
        };
        let wrong = |faces: usize, kind: &str, by: f64| {
            let mut part = body(by * 1e4, 20400.0, read(0.02).bbox);
            part.faces = faces;
            part.face_kinds.insert(kind.to_owned(), faces);
            let (own, _) = look(read(0.02), &part, 1e-6, |d| Ok(read(d)));
            own.map(|own| own.against(&part, 1e-6).contradicts)
        };
        assert_eq!(wrong(6, "bspline", 1.0), Some(vec![]));
        assert_eq!(wrong(6, "bspline", 1.001), Some(vec!["volume".into()]));
        // A round wall is never flat. And six flat pieces for one face only show that the
        // mesh is too coarse.
        assert_eq!(wrong(6, "cylinder", 1.001), None);
        assert_eq!(wrong(1, "bspline", 1.001), None);
    }

    /// Put a plate of 100 by 100 mm beside `mesh`. Its height at each share of the
    /// length is `top`, in `n` steps.
    fn beside(mut mesh: Mesh, n: u32, top: impl Fn(f64) -> f64) -> Mesh {
        let first = mesh.positions.len() as u32 / 3;
        for i in 0..=n {
            let x = f64::from(i) / f64::from(n);
            for (y, z) in [(0.0, 0.0), (100.0, 0.0), (100.0, top(x)), (0.0, top(x))] {
                mesh.positions.extend([100.0f64.mul_add(x, 50.0), y, z]);
            }
        }
        let mut quad = |q: [u32; 4]| {
            let [a, b, c, d] = q.map(|i| first + i);
            mesh.indices.extend([a, b, c, a, c, d]);
        };
        for i in 0..n {
            for k in 0..4 {
                let l = (k + 1) % 4;
                quad([4 * i + k, 4 * i + l, 4 * i + 4 + l, 4 * i + 4 + k]);
            }
        }
        quad([0, 3, 2, 1]);
        quad([4 * n, 4 * n + 1, 4 * n + 2, 4 * n + 3]);
        mesh
    }

    /// `mesh` beside a plate of 1 mm whose top rises by 0.002 mm in the middle. A mesh
    /// shows the rise only when it has to.
    fn crowned(mesh: Mesh, d: f64) -> Mesh {
        const RISE: f64 = 0.002;
        let n = (RISE / d).sqrt().ceil() as u32;
        let top = |x: f64| 4.0f64.mul_add(RISE * x * (1.0 - x), 1.0);
        beside(mesh, n, top)
    }

    /// A cylinder of 1 by 1 mm in `n` steps.
    fn pin(n: usize) -> Mesh {
        turned(&[[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]], n)
    }

    /// A plate with a ridge, and a small cylinder in `n` steps. Also the true volume and
    /// area.
    fn ridged(n: usize) -> (Mesh, [f64; 2]) {
        let ridge = |x: f64| 2.0f64.mul_add(1.0 - (2.0f64.mul_add(x, -1.0)).abs(), 1.0);
        let slope = 2.0 * 100.0 * 50f64.hypot(2.0);
        let area = 2.0f64.mul_add(TAU, 10600.0 + slope);
        (beside(pin(n), 2, ridge), [20000.0 + PI, area])
    }

    #[test]
    fn a_mesh_that_is_fine_enough_once_does_not_end_the_proof() {
        // The mesh of the cylinder is the same twice.
        let n = |d: f64| {
            if d > 0.01 {
                60
            } else {
                steps(1.0, d, 1.0).max(120)
            }
        };
        let read = |d| Reading::of(&ridged(n(d)).0, d).unwrap();
        let [volume, area] = ridged(9).1;
        let mut part = body(volume * 1.0011, area, read(1e-4).bbox);
        for (kind, n) in [("plane", 9), ("cylinder", 1)] {
            part.face_kinds.insert(kind.to_owned(), n);
        }
        let mut n = 0;
        let (own, _) = look(read(0.0194), &part, 1e-6, |d| {
            n += 1;
            Ok(read(d))
        });
        assert_eq!(own.unwrap().against(&part, 1e-6).contradicts, ["volume"]);
        assert_eq!(n, 3);
    }

    #[test]
    fn a_badly_rounded_mesh_does_not_end_the_proof() {
        let [volume, area] = ridged(9).1;
        // The deflection of the first mesh, which finer meshes are badly rounded and by
        // how much, the errors of the kernel, and how many finer meshes it takes.
        for (first, bad, rounding, wrong, takes) in [
            (0.0194, 2..5, 0.05, [5.0, 10.0], 4),
            (0.05, 2..3, 0.05, [0.0, 20.827], 3),
            // The second one knows the area better, but not well enough to agree.
            (0.08, 2..3, 0.0283, [0.0, 22.0], 3),
        ] {
            let read = |d| Reading::of(&ridged(steps(1.0, d, 1.0)).0, d).unwrap();
            let part = body(volume + wrong[0], area + wrong[1], read(1e-4).bbox);
            let mut n = 0;
            let (own, _) = look(read(first), &part, 1e-6, |d| {
                n += 1;
                let mut mesh = read(d);
                if bad.contains(&n) {
                    mesh.rounding = rounding;
                }
                Ok(mesh)
            });
            let wrong = own.unwrap().against(&part, 1e-6).contradicts;
            assert_eq!((wrong, n), (vec!["area".to_owned()], takes));
        }
    }

    #[test]
    fn one_proof_is_enough() {
        // The second finer mesh knows the volume better, but its estimate is nearer to
        // the wrong number. Then the kernel gives up.
        let pin = |n: usize, d: f64| {
            let mesh = turned(&[[0.0, 0.0], [1.0, 0.0], [1.0, 4.0], [0.0, 4.0]], n);
            Reading::of(&mesh, d).unwrap()
        };
        let mut finer = [pin(87, 0.0015), pin(115, 0.000_375)].into_iter();
        let part = body(12.553_804, 10.0 * PI, pin(4000, 1e-6).bbox);
        let (own, why) = look(pin(42, 0.006), &part, 1e-6, |_| {
            finer.next().ok_or_else(|| "it broke".to_owned())
        });
        assert_eq!(own.unwrap().against(&part, 1e-6).contradicts, ["volume"]);
        assert_eq!((why, finer.len()), (Some("it broke".to_owned()), 0));

        // The same for the box, when the finer meshes are rounded towards the wrong one.
        // The volume makes the judge look closer.
        let read = |d| Reading::of(&ridged(steps(1.0, d, 1.0)).0, d).unwrap();
        let [volume, area] = ridged(9).1;
        let mut part = body(volume + 5.0, area, read(1e-4).bbox);
        part.bbox.max[0] -= 0.0092;
        let (own, _) = look(read(0.0194), &part, 1e-9, |d| {
            let mut mesh = read(d);
            if d < 0.002 {
                (mesh.bbox.max[0], mesh.rounding) = (mesh.bbox.max[0] - 0.004, 0.0053);
            }
            Ok(mesh)
        });
        assert_eq!(own.unwrap().against(&part, 1e-9).contradicts, ["box"]);
    }

    #[test]
    fn a_wrong_number_is_measured_until_it_is_accurate() {
        // Much of a large flat disc may be hidden, so the second finer mesh proves the
        // wrong volume just so. That would not show how wrong it is.
        let outline = [[0.0, 0.0], [36.0, 0.0], [36.0, 16.0], [0.0, 16.0]];
        let mesh = |d| turned(&outline, steps(36.0, d, 1.0));
        let read = |d| Reading::of(&mesh(d), d).unwrap();
        let truth = [16.0 * 36.0 * 36.0 * PI, 2.0 * 36.0 * (36.0 + 16.0) * PI];
        // The last time the kernel gives the same mesh twice on the way.
        for (wrong, again, takes) in [(1.0, 0, 2), (1.001, 0, 3), (1.005, 2, 3)] {
            let part = body(truth[0] * wrong, truth[1], read(1e-4).bbox);
            let mut n = 0;
            let (own, _) = look(read(0.1), &part, 1e-6, |d| {
                n += 1;
                let made = if n == again { d / FINER } else { d };
                Ok(Reading::of(&mesh(made), d).unwrap())
            });
            let volume = own.unwrap().volume;
            assert!(volume.relative() <= ENOUGH, "{volume:?}");
            assert_eq!(volume.excludes(part.volume, 1e-6), wrong > 1.0);
            assert_eq!(n, takes);
        }
    }

    #[test]
    fn meshes_that_are_too_coarse_are_not_the_last_word() {
        // They rise four times as high as they may. So two finer ones know the volume to
        // a thousandth only, and a volume that is a thousandth off could be right.
        let outline = [[0.0, 0.0], [1.0, 0.0], [1.0, 4.0], [0.0, 4.0]];
        let mesh = |d: f64| turned(&outline, steps(1.0, 4.0 * d, 1.0));
        let read = |d| Reading::of(&mesh(d), d).unwrap();
        for wrong in [1.0, 1.001, 0.999] {
            let part = body(4.0 * PI * wrong, 10.0 * PI, read(1e-5).bbox);
            let mut finer = Vec::new();
            let (own, why) = look(read(0.002), &part, 1e-6, |d| {
                finer.push(d);
                Ok(read(d))
            });
            let own = own.unwrap().against(&part, 1e-6);
            assert!(own.volume.relative() <= ENOUGH && why.is_none(), "{own:?}");
            let blamed = own.contradicts.iter().any(|c| c == "volume");
            assert_eq!(blamed, (wrong - 1.0f64).abs() > 0.0, "{own:?}");
            assert_eq!(finer.len(), if blamed { 4 } else { 3 });
        }
    }

    #[test]
    fn an_area_that_a_mesh_may_leave_out_is_not_blamed() {
        // Two sides of the plate reach up to its crown. A mesh shows that only when the
        // wrong volume makes the judge look closer.
        let read = |d| Reading::of(&crowned(pin(steps(1.0, d, 1.0).max(120)), d), d).unwrap();
        let rise = 0.002 * 100.0 * 2.0 / 3.0;
        let volume = 100.0f64.mul_add(rise, 10000.0 + PI);
        let area = 2.0f64.mul_add(TAU + rise, 20400.0);
        let wrong = |volume: f64, area: f64| {
            let part = body(volume, area, read(1e-4).bbox);
            let (own, _) = look(read(0.0194), &part, 1e-6, |d| Ok(read(d)));
            own.unwrap().against(&part, 1e-6).contradicts
        };
        assert_eq!(wrong(volume, area), [""; 0]);
        assert_eq!(wrong(1.0011 * volume, area), ["volume"]);
        assert_eq!(wrong(1.0011 * volume, area - 2.0), ["volume", "area"]);
    }

    #[test]
    fn a_curve_that_a_mesh_may_leave_out_is_not_blamed() {
        let truth = [
            0.002f64.mul_add(1e4 * 2.0 / 3.0, 1e4) + RING[0],
            // The rise adds to two sides, and hardly to the top.
            0.002f64.mul_add(2.0 * 100.0 * 2.0 / 3.0, 20400.0) + RING[1],
        ];
        let read = |d| Reading::of(&crowned(ring(d, 1.0), d), d).unwrap();
        let mut part = body(truth[0], truth[1], read(1e-4).bbox);
        // Five of the plate and two of the ring. The top is a spline.
        for (kind, n) in [("plane", 7), ("bspline", 1), ("cylinder", 2)] {
            part.face_kinds.insert(kind.to_owned(), n);
        }
        // A kernel may also store the flat bottom in two pieces.
        for planes in [7, 8] {
            part.face_kinds.insert("plane".to_owned(), planes);
            // The third mesh shows the rise, unless the kernel refuses to make it.
            for last in 1..=4 {
                let mut n = 0;
                let (own, _) = look(read(0.0098), &part, 1e-6, |d| {
                    n += 1;
                    if n > last {
                        Err("it broke".to_owned())
                    } else {
                        Ok(read(d))
                    }
                });
                let own = own.unwrap();
                assert_eq!(n, 2);
                assert!(
                    (own.volume.value - truth[0]).abs() <= own.volume.accuracy,
                    "{own:?}"
                );
                assert_eq!(own.against(&part, 1e-6).contradicts, [""; 0]);
            }
        }
        let size = |d| crowned(pin(9), d).indices.len();
        assert!(size(0.0025) < size(0.0006));
        // A volume that is really wrong needs one more mesh to be sure.
        part.volume *= 1.0006;
        let mut n = 0;
        let (own, _) = look(read(0.0098), &part, 1e-6, |d| {
            n += 1;
            Ok(read(d))
        });
        assert_eq!(own.unwrap().against(&part, 1e-6).contradicts, ["volume"]);
        assert_eq!(n, 3);
    }

    #[test]
    fn the_box_of_a_mesh_in_single_precision_may_be_rounded() {
        // Far from the origin, where the next number is 0.008 further.
        let cube = |_: f64| {
            let mut mesh = box_mesh(&Aabb {
                min: [65536.003, 0.0, 0.0],
                max: [65537.003, 1.0, 1.0],
            });
            for x in &mut mesh.positions {
                *x = f64::from(*x as f32);
            }
            mesh
        };
        let read = |d| Reading::of(&cube(d), d).unwrap();
        let bbox = Aabb {
            min: [65536.003, 0.0, 0.0],
            max: [65537.003, 1.0, 1.0],
        };
        let own = read(0.0017).with(Some(&read(0.0004)));
        assert!(own.bbox.max_bound_difference(&bbox) > RISE * 0.0004);
        let own = own.against(&body(1.0, 6.0, bbox), 1e-6);
        assert_eq!(own.contradicts, [""; 0]);
    }

    #[test]
    fn an_earlier_mesh_still_counts_when_a_finer_one_fails() {
        let read = |d: f64| Reading::of(&ring(d, 1.0), d).unwrap();
        let mut part = body(RING[0], RING[1], read(1e-4).bbox);
        part.face_kinds.insert("plane".to_owned(), 2);
        let fail = |last: usize| {
            let mut n = 0;
            look(read(0.05), &part, 1e-6, |d| {
                n += 1;
                if n > last {
                    Err("it broke".to_owned())
                } else {
                    Ok(read(d))
                }
            })
        };
        let (own, why) = fail(0);
        assert_eq!((own, why.as_deref()), (None, Some("it broke")));
        let (own, why) = fail(1);
        assert!(!own.unwrap().is_accurate());
        assert_eq!(why.as_deref(), Some("it broke"));
        assert!(fail(2).0.unwrap().is_accurate());
    }

    #[test]
    fn a_flat_part_needs_no_finer_mesh() {
        let bbox = Aabb {
            min: [0.0; 3],
            max: [10.0, 20.0, 30.0],
        };
        let read = Reading::of(&box_mesh(&bbox), 0.02).unwrap();
        let right = body(6000.0, 2200.0, bbox);
        assert!(read.settles(&right));
        let own = read.with(None);
        assert!(own.is_accurate());
        assert_eq!(own.against(&right, 1e-6).contradicts, [""; 0]);
        // Another number, or a box that the mesh does not reach.
        let mut moved = bbox;
        moved.max[2] += 1e-3;
        for wrong in [
            body(6000.1, 2200.0, bbox),
            body(6000.0, 2200.1, bbox),
            body(6000.0, 2200.0, moved),
        ] {
            assert!(!read.settles(&wrong));
        }
        // Nor does a curved part, whatever its numbers say.
        let read = Reading::of(&ring(0.02, 1.0), 0.02).unwrap();
        assert!(!read.settles(&body(read.volume, read.area, read.bbox)));
    }

    #[test]
    fn wrong_numbers_are_named() {
        let own = two(|d| ring(d, 1.0), 0.02);
        let bbox = Aabb {
            min: [-10.0, -10.0, 0.0],
            max: [10.0, 10.0, 5.0],
        };
        let named = |v, a, b| own.clone().against(&body(v, a, b), 1e-6).contradicts;
        let [v, a] = RING;
        assert_eq!(named(v, a, bbox), [""; 0]);
        assert_eq!(named(v * 1.001, a, bbox), ["volume"]);
        assert_eq!(named(v, a * 0.999, bbox), ["area"]);
        let mut moved = bbox;
        moved.max[2] += 0.1;
        assert_eq!(named(v * 0.999, a, moved), ["volume", "box"]);
        // What is no number proves nothing.
        assert_eq!(named(f64::NAN, a, bbox), [""; 0]);
    }

    #[test]
    fn an_open_mesh_cannot_be_measured() {
        let mut mesh = ring(0.02, 1.0);
        mesh.indices.truncate(mesh.indices.len() - 3);
        assert!(Reading::of(&mesh, 0.02).is_none());
        mesh.indices.clear();
        assert!(Reading::of(&mesh, 0.02).is_none());
    }
}
