//! Triangle meshes as the judge sees them: what an adapter returns for its
//! result and for the reference, read with no kernel. Distance to a mesh,
//! inside/outside by ray parity, surface sampling.

use std::borrow::Cow;
use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::corpus::SplitMix64;
use crate::geom::{Aabb, P3, add, cross, dot, norm, scale, sub};

/// An indexed triangle mesh, as the adapter protocol carries it.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct Mesh {
    /// Vertex coordinates, `x, y, z` per vertex.
    pub positions: Vec<f64>,
    /// Vertex indices, three per triangle, wound so the normal points out.
    pub indices: Vec<u32>,
}

/// One triangle.
pub type Triangle = [P3; 3];

impl Mesh {
    /// Check the complete triangle buffer before either geometry or edge
    /// queries. A missing vertex must never close a hole in just one view.
    pub(crate) fn validate_buffers(&self) -> Result<(), String> {
        if !self.positions.len().is_multiple_of(3) || !self.indices.len().is_multiple_of(3) {
            return Err("invalid-mesh: incomplete vertex or triangle".to_owned());
        }
        let vertices = self.positions.len() / 3;
        if let Some(i) = self.indices.iter().find(|&&i| i as usize >= vertices) {
            return Err(format!(
                "invalid-mesh: index {i} outside {vertices} vertices"
            ));
        }
        Ok(())
    }

    /// The triangles, skipping any whose index is out of range.
    #[must_use]
    pub fn triangles(&self) -> Vec<Triangle> {
        let vertex = |i: u32| -> Option<P3> {
            let i = usize::try_from(i).ok()? * 3;
            Some([
                *self.positions.get(i)?,
                *self.positions.get(i + 1)?,
                *self.positions.get(i + 2)?,
            ])
        };
        self.indices
            .as_chunks::<3>()
            .0
            .iter()
            .filter_map(|t| Some([vertex(t[0])?, vertex(t[1])?, vertex(t[2])?]))
            .collect()
    }

    /// Enclosed signed volume by the divergence theorem (positive for a
    /// closed mesh wound outward).
    #[must_use]
    pub fn signed_volume(&self) -> f64 {
        let triangles = self.triangles();
        let Some(&[anchor, ..]) = triangles.first() else {
            return 0.0;
        };
        // A closed mesh encloses the same volume about any point, so measure
        // from the mesh. Taking each area vector from edges keeps the error
        // proportional to distance, not its cube, for bodies far apart.
        triangles
            .iter()
            .map(|&[a, b, c]| dot(sub(a, anchor), cross(sub(b, a), sub(c, a))) / 6.0)
            .sum()
    }

    /// Directed edges with no opposite use, plus edges used more than once
    /// the same way: zero for a closed, consistently wound 2-manifold mesh.
    /// Corners in one place count as one (see [`joined`](Self::joined)).
    #[must_use]
    pub fn defective_edges(&self) -> usize {
        self.joined().1
    }

    /// The mesh to judge, and its defective edges. A mesh without any is judged as
    /// it is. In another one the corners on open edges become one where they differ
    /// by no more than [`ROUNDING`] allows. A kernel may work out a shared corner
    /// once for each face, and get another last digit or negative zero for zero.
    /// A ray could slip through between two such faces.
    #[must_use]
    pub fn joined(&self) -> (Cow<'_, Self>, usize) {
        let mut place = self.welded();
        let open = defects(&self.corners(&place));
        let mut ends: Vec<u32> = open.iter().copied().flat_map(<[u32; 2]>::from).collect();
        ends.sort_unstable();
        ends.dedup();
        if !self.join(&ends, &mut place) {
            return (Cow::Borrowed(self), open.len());
        }
        let corners = self.corners(&place);
        let mesh = Self {
            positions: self.positions.clone(),
            indices: corners.concat(),
        };
        let open = defects(&corners).len();
        (Cow::Owned(mesh), open)
    }

    /// The vertices of each triangle, with one vertex for each place. A triangle
    /// on fewer than three places has no area and is left out.
    pub(crate) fn corners(&self, place: &[u32]) -> Vec<[u32; 3]> {
        let at = |i: u32| place.get(i as usize).copied().unwrap_or(i);
        let triangles = self.indices.as_chunks::<3>().0.iter();
        triangles
            .map(|t| t.map(at))
            .filter(|t| t[0] != t[1] && t[1] != t[2] && t[2] != t[0])
            .collect()
    }

    /// Join those of the `open` vertices that differ by rounding only. Returns
    /// whether there were any. A group is joined only when all of it lies within
    /// that distance: vertices in a row around a hole must not close the hole.
    fn join(&self, open: &[u32], place: &mut [u32]) -> bool {
        let at = |i: u32| -> Option<P3> {
            let i = i as usize * 3;
            self.positions.get(i..i + 3)?.try_into().ok()
        };
        let mut bbox = Aabb::empty();
        for p in self.indices.iter().filter_map(|&i| at(i)) {
            bbox.include(p);
        }
        let near = ROUNDING * bbox.diagonal();
        if !(near > 0.0 && near.is_finite()) {
            return false;
        }
        // Two vertices that close are in one cell of this size, or in two that
        // touch. The cells are a little larger, or rounding could put a third one
        // in between. Comparing the boxes of cells and not vertices keeps this
        // quick for any mesh. The price is that a vertex may seem to be in one group
        // with another that is up to three times as far along every axis. The group
        // is then too wide, and stays open.
        #[allow(clippy::cast_possible_truncation)]
        let cell = |p: P3| sub(p, bbox.min).map(|x| (x / (1.01 * near)).floor() as i64);
        let mut cells: BTreeMap<[i64; 3], usize> = BTreeMap::new();
        let mut boxes: Vec<Aabb> = Vec::new();
        let mut members: Vec<(u32, usize)> = Vec::with_capacity(open.len());
        for &vertex in open {
            let Some(p) = at(vertex) else { continue };
            let n = *cells.entry(cell(p)).or_insert(boxes.len());
            if n == boxes.len() {
                boxes.push(Aabb::empty());
            }
            boxes[n].include(p);
            members.push((vertex, n));
        }
        let mut parent: Vec<usize> = (0..boxes.len()).collect();
        for (c, &n) in &cells {
            for step in 0..27 {
                let beside = [step / 9, step / 3 % 3, step % 3];
                let beside = std::array::from_fn(|k| c[k] + beside[k] - 1);
                let Some(&other) = cells.get(&beside) else {
                    continue;
                };
                let (a, b) = (&boxes[n], &boxes[other]);
                if (0..3).all(|k| a.min[k] - b.max[k] <= near && b.min[k] - a.max[k] <= near) {
                    let (a, b) = (root(&mut parent, n), root(&mut parent, other));
                    parent[a] = b;
                }
            }
        }
        let mut groups = vec![Aabb::empty(); boxes.len()];
        for (n, b) in boxes.iter().enumerate() {
            let group = &mut groups[root(&mut parent, n)];
            *group = group.union(b);
        }
        let mut first: BTreeMap<usize, u32> = BTreeMap::new();
        let mut joined = false;
        for (vertex, n) in members {
            let group = root(&mut parent, n);
            let b = &groups[group];
            if (0..3).all(|k| b.max[k] - b.min[k] <= near) {
                let one = *first.entry(group).or_insert(vertex);
                joined |= one != vertex;
                // An open vertex already stands for those with equal coordinates.
                place[vertex as usize] = one;
            }
        }
        if joined {
            for i in 0..place.len() {
                place[i] = place[place[i] as usize];
            }
        }
        joined
    }

    /// The vertex that stands for each vertex: those with bit-identical
    /// coordinates count as one.
    pub(crate) fn welded(&self) -> Vec<u32> {
        let count = self.positions.len() / 3;
        let mut order: Vec<u32> = (0..u32::try_from(count).unwrap_or(u32::MAX)).collect();
        let key = |i: u32| -> [u64; 3] {
            let i = i as usize * 3;
            std::array::from_fn(|k| self.positions[i + k].to_bits())
        };
        order.sort_unstable_by_key(|&i| (key(i), i));
        let mut canon: Vec<u32> = (0..u32::try_from(count).unwrap_or(u32::MAX)).collect();
        for w in 1..order.len() {
            if key(order[w]) == key(order[w - 1]) {
                canon[order[w] as usize] = canon[order[w - 1] as usize];
            }
        }
        canon
    }

    /// What each separate closed surface of a closed mesh encloses, in mm³: one
    /// for a solid, and one more for each further body or closed void. Surfaces
    /// are separate when no edge joins them.
    #[must_use]
    pub fn shells(&self) -> Vec<f64> {
        let mesh = self.joined().0;
        let corners = mesh.corners(&mesh.welded());
        let mut edges: Vec<(u32, u32, usize)> = corners
            .iter()
            .enumerate()
            .flat_map(|(n, t)| [(t[0], t[1], n), (t[1], t[2], n), (t[2], t[0], n)])
            .map(|(a, b, n)| (a.min(b), a.max(b), n))
            .collect();
        edges.sort_unstable();
        let mut parent: Vec<usize> = (0..corners.len()).collect();
        for pair in edges.windows(2) {
            if (pair[0].0, pair[0].1) == (pair[1].0, pair[1].1) {
                let (a, b) = (root(&mut parent, pair[0].2), root(&mut parent, pair[1].2));
                parent[a] = b;
            }
        }
        let vertex = |i: u32| -> P3 {
            let i = i as usize * 3;
            [
                self.positions[i],
                self.positions[i + 1],
                self.positions[i + 2],
            ]
        };
        // Each volume is taken about a point of its own surface, as in
        // `signed_volume`.
        let mut volumes: BTreeMap<usize, (P3, f64)> = BTreeMap::new();
        for (n, t) in corners.iter().enumerate() {
            let [a, b, c] = t.map(vertex);
            let (anchor, volume) = volumes.entry(root(&mut parent, n)).or_insert((a, 0.0));
            *volume += dot(sub(a, *anchor), cross(sub(b, a), sub(c, a))) / 6.0;
        }
        volumes.values().map(|(_, v)| v.abs()).collect()
    }
}

/// Two corners of a mesh are one when they differ by no more than this share of its
/// diagonal along each axis. It covers rounding, also in a part a million times its
/// size away from the origin, and is a thousandth of the least clearance in a case.
const ROUNDING: f64 = 1e-9;

/// The representative of a set, in a forest of parents.
const fn root(parent: &mut [usize], mut i: usize) -> usize {
    while parent[i] != i {
        parent[i] = parent[parent[i]];
        i = parent[i];
    }
    i
}

/// Directed edges that are used more than once, or whose opposite is not used
/// exactly once.
fn defects(corners: &[[u32; 3]]) -> Vec<(u32, u32)> {
    let mut directed: Vec<(u32, u32)> = corners
        .iter()
        .flat_map(|t| [(t[0], t[1]), (t[1], t[2]), (t[2], t[0])])
        .collect();
    directed.sort_unstable();
    let uses = |edge: (u32, u32)| {
        directed.partition_point(|e| *e <= edge) - directed.partition_point(|e| *e < edge)
    };
    directed
        .chunk_by(|a, b| a == b)
        .filter(|same| same.len() != 1 || uses((same[0].1, same[0].0)) != 1)
        .flatten()
        .copied()
        .collect()
}

fn triangle_box(t: &Triangle) -> Aabb {
    let mut b = Aabb::empty();
    for &p in t {
        b.include(p);
    }
    b
}

/// The closest distance from `p` to triangle `t`.
#[must_use]
pub fn point_triangle_distance(p: P3, t: &Triangle) -> f64 {
    // Region tests on the barycentric coordinates of the projection.
    let [a, b, c] = *t;
    let ab = sub(b, a);
    let ac = sub(c, a);
    let ap = sub(p, a);
    let d1 = dot(ab, ap);
    let d2 = dot(ac, ap);
    if d1 <= 0.0 && d2 <= 0.0 {
        return norm(ap);
    }
    let bp = sub(p, b);
    let d3 = dot(ab, bp);
    let d4 = dot(ac, bp);
    if d3 >= 0.0 && d4 <= d3 {
        return norm(bp);
    }
    let vc = d1.mul_add(d4, -(d3 * d2));
    if vc <= 0.0 && d1 >= 0.0 && d3 <= 0.0 {
        let v = d1 / (d1 - d3);
        return norm(sub(p, add(a, scale(ab, v))));
    }
    let cp = sub(p, c);
    let d5 = dot(ab, cp);
    let d6 = dot(ac, cp);
    if d6 >= 0.0 && d5 <= d6 {
        return norm(cp);
    }
    let vb = d5.mul_add(d2, -(d1 * d6));
    if vb <= 0.0 && d2 >= 0.0 && d6 <= 0.0 {
        let w = d2 / (d2 - d6);
        return norm(sub(p, add(a, scale(ac, w))));
    }
    let va = d3.mul_add(d6, -(d5 * d4));
    if va <= 0.0 && (d4 - d3) >= 0.0 && (d5 - d6) >= 0.0 {
        let w = (d4 - d3) / ((d4 - d3) + (d5 - d6));
        return norm(sub(p, add(b, scale(sub(c, b), w))));
    }
    let denom = 1.0 / (va + vb + vc);
    let v = vb * denom;
    let w = vc * denom;
    norm(sub(p, add(a, add(scale(ab, v), scale(ac, w)))))
}

struct Node {
    bbox: Aabb,
    /// Leaf: `[start, end)` into the ordered triangles. Inner: child indices.
    leaf: bool,
    a: usize,
    b: usize,
}

/// A mesh under a bounding-volume hierarchy.
pub struct Indexed {
    triangles: Vec<Triangle>,
    nodes: Vec<Node>,
    bbox: Aabb,
    area: f64,
    volume: f64,
}

const LEAF: usize = 8;

/// Whether two meshes show the same surface: each corner and the middle of each triangle of the
/// one lies so close to the other, and the other way round. A hole shows by the middles of its
/// walls, because their corners all lie in the faces around it. No point is left to chance.
#[must_use]
pub fn same_surface(a: &Mesh, b: &Mesh, within: f64) -> bool {
    if a == b {
        return true;
    }
    let (a, b) = (Indexed::new(a), Indexed::new(b));
    let lies_on = |one: &Indexed, other: &Indexed| {
        one.triangles.iter().all(|t| {
            let middle = scale(add(add(t[0], t[1]), t[2]), 1.0 / 3.0);
            let mut points = t.iter().chain(std::iter::once(&middle));
            points.all(|p| other.distance(*p) <= within)
        })
    };
    lies_on(&a, &b) && lies_on(&b, &a)
}

/// Ray directions for the parity test: three fixed unit vectors in no axis
/// plane, so rays seldom run along an edge or face of an axis-aligned part.
const RAYS: [P3; 3] = [
    [
        0.267_261_241_912_424_4,
        0.534_522_483_824_848_8,
        0.801_783_725_737_273_2,
    ],
    [
        -0.872_871_560_943_969_6,
        0.218_217_890_235_992_4,
        0.436_435_780_471_984_8,
    ],
    [
        0.371_390_676_354_103_7,
        -0.557_086_014_531_155_6,
        -0.742_781_352_708_207_4,
    ],
];

impl Indexed {
    /// Index a mesh.
    #[must_use]
    pub fn new(mesh: &Mesh) -> Self {
        let mut triangles = mesh.triangles();
        let mut bbox = Aabb::empty();
        let mut area = 0.0;
        for t in &triangles {
            bbox = bbox.union(&triangle_box(t));
            area = 0.5f64.mul_add(norm(cross(sub(t[1], t[0]), sub(t[2], t[0]))), area);
        }
        let mut nodes = Vec::new();
        if !triangles.is_empty() {
            let len = triangles.len();
            build(&mut nodes, &mut triangles, 0, len);
        }
        Self {
            triangles,
            nodes,
            bbox,
            area,
            volume: mesh.signed_volume(),
        }
    }

    /// The mesh's box.
    #[must_use]
    pub const fn bbox(&self) -> Aabb {
        self.bbox
    }

    /// Total triangle area.
    #[must_use]
    pub const fn area(&self) -> f64 {
        self.area
    }

    /// Enclosed signed volume (see [`Mesh::signed_volume`]).
    #[must_use]
    pub const fn volume(&self) -> f64 {
        self.volume
    }

    /// Whether the mesh has no triangles.
    #[must_use]
    pub const fn is_empty(&self) -> bool {
        self.triangles.is_empty()
    }

    /// Distance from `p` to the nearest triangle (infinite for an empty mesh).
    #[must_use]
    pub fn distance(&self, p: P3) -> f64 {
        let mut best = f64::INFINITY;
        let mut stack = Vec::new();
        if !self.nodes.is_empty() {
            stack.push(0);
        }
        while let Some(i) = stack.pop() {
            let node = &self.nodes[i];
            if node.bbox.distance(p) >= best {
                continue;
            }
            if node.leaf {
                for t in &self.triangles[node.a..node.b] {
                    best = best.min(point_triangle_distance(p, t));
                }
            } else {
                stack.push(node.a);
                stack.push(node.b);
            }
        }
        best
    }

    /// Whether `p` is inside the closed mesh by ray parity: `None` when a
    /// ray grazes an edge or the three rays disagree.
    #[must_use]
    pub fn inside(&self, p: P3) -> Option<bool> {
        self.parity(p, &RAYS)
    }

    /// For fixed analytic witnesses only. A designed symmetry can put one
    /// of the three standard rays exactly on an edge. Replace grazing rays,
    /// never a contradictory vote. Still require three unambiguous votes.
    pub(crate) fn witness(&self, p: P3) -> Option<bool> {
        self.parity(
            p,
            &[
                RAYS[0],
                RAYS[1],
                RAYS[2],
                [0.397_159, -0.833_411, 0.341_421],
                [-0.654_791, 0.314_159, -0.686_291],
                [0.912_713, 0.271_828, -0.302_971],
            ],
        )
    }

    fn parity(&self, p: P3, rays: &[P3]) -> Option<bool> {
        if !self.bbox.is_valid() || self.bbox.distance(p) > 0.0 {
            return Some(false);
        }
        let mut answer = None;
        let mut votes = 0;
        for &d in rays {
            let Some(crossings) = self.crossings(p, d) else {
                continue;
            };
            let odd = crossings % 2 == 1;
            votes += 1;
            match answer {
                None => answer = Some(odd),
                Some(previous) if previous != odd => return None,
                Some(_) => {}
            }
            if votes == 3 {
                return answer;
            }
        }
        None
    }

    fn crossings(&self, p: P3, d: P3) -> Option<usize> {
        let mut count = 0;
        let mut stack = Vec::new();
        if !self.nodes.is_empty() {
            stack.push(0);
        }
        while let Some(i) = stack.pop() {
            let node = &self.nodes[i];
            if !ray_hits_box(&node.bbox, p, d) {
                continue;
            }
            if node.leaf {
                for t in &self.triangles[node.a..node.b] {
                    match ray_triangle(p, d, t) {
                        Hit::Miss => {}
                        Hit::Crosses => count += 1,
                        Hit::Ambiguous => return None,
                    }
                }
            } else {
                stack.push(node.a);
                stack.push(node.b);
            }
        }
        Some(count)
    }

    /// `count` points on the surface, drawn by area.
    #[must_use]
    pub fn sample(&self, rng: &mut SplitMix64, count: usize) -> Vec<P3> {
        self.sample_with_normals(rng, count)
            .into_iter()
            .map(|(p, _)| p)
            .collect()
    }

    /// `count` points on the surface, drawn by area, each with the unit
    /// normal of its triangle (outward for a mesh wound as the protocol
    /// asks).
    #[must_use]
    pub fn sample_with_normals(&self, rng: &mut SplitMix64, count: usize) -> Vec<(P3, P3)> {
        if self.triangles.is_empty() || self.area <= 0.0 {
            return Vec::new();
        }
        let mut cumulative = Vec::with_capacity(self.triangles.len());
        let mut sum = 0.0;
        for t in &self.triangles {
            sum = 0.5f64.mul_add(norm(cross(sub(t[1], t[0]), sub(t[2], t[0]))), sum);
            cumulative.push(sum);
        }
        (0..count)
            .map(|_| {
                let target = rng.next_f64() * sum;
                let i = cumulative
                    .partition_point(|&c| c < target)
                    .min(self.triangles.len() - 1);
                let t = &self.triangles[i];
                let (mut u, mut v) = (rng.next_f64(), rng.next_f64());
                if u + v > 1.0 {
                    (u, v) = (1.0 - u, 1.0 - v);
                }
                let n = cross(sub(t[1], t[0]), sub(t[2], t[0]));
                let length = norm(n);
                let normal = if length > 0.0 {
                    scale(n, 1.0 / length)
                } else {
                    [0.0; 3]
                };
                (
                    add(
                        t[0],
                        add(scale(sub(t[1], t[0]), u), scale(sub(t[2], t[0]), v)),
                    ),
                    normal,
                )
            })
            .collect()
    }
}

fn axis_key(t: &Triangle, axis: usize) -> f64 {
    t[0][axis] + t[1][axis] + t[2][axis]
}

fn build(nodes: &mut Vec<Node>, triangles: &mut [Triangle], start: usize, end: usize) -> usize {
    let mut bbox = Aabb::empty();
    for t in &triangles[start..end] {
        bbox = bbox.union(&triangle_box(t));
    }
    let index = nodes.len();
    nodes.push(Node {
        bbox,
        leaf: true,
        a: start,
        b: end,
    });
    if end - start <= LEAF {
        return index;
    }
    let extent = sub(bbox.max, bbox.min);
    let axis = if extent[0] >= extent[1] && extent[0] >= extent[2] {
        0
    } else if extent[1] >= extent[2] {
        1
    } else {
        2
    };
    triangles[start..end].sort_by(|a, b| axis_key(a, axis).total_cmp(&axis_key(b, axis)));
    let mid = start + (end - start) / 2;
    let left = build(nodes, triangles, start, mid);
    let right = build(nodes, triangles, mid, end);
    nodes[index] = Node {
        bbox,
        leaf: false,
        a: left,
        b: right,
    };
    index
}

fn ray_hits_box(b: &Aabb, p: P3, d: P3) -> bool {
    let (mut t0, mut t1) = (0.0f64, f64::INFINITY);
    for k in 0..3 {
        if d[k].abs() < 1e-300 {
            if p[k] < b.min[k] || p[k] > b.max[k] {
                return false;
            }
            continue;
        }
        let inv = 1.0 / d[k];
        let (mut a, mut c) = ((b.min[k] - p[k]) * inv, (b.max[k] - p[k]) * inv);
        if a > c {
            std::mem::swap(&mut a, &mut c);
        }
        t0 = t0.max(a);
        t1 = t1.min(c);
        if t0 > t1 {
            return false;
        }
    }
    true
}

enum Hit {
    Miss,
    Crosses,
    Ambiguous,
}

/// Möller–Trumbore; a hit within 1e-9 (barycentric) of an edge, or a ray
/// nearly in the triangle's plane, is ambiguous.
fn ray_triangle(p: P3, d: P3, t: &Triangle) -> Hit {
    const EDGE: f64 = 1e-9;
    let e1 = sub(t[1], t[0]);
    let e2 = sub(t[2], t[0]);
    let h = cross(d, e2);
    let det = dot(e1, h);
    let scale_ = norm(e1) * norm(e2);
    if scale_ == 0.0 {
        return Hit::Miss;
    }
    if det.abs() < 1e-12 * scale_ {
        // In the plane (or degenerate): only ambiguous if the ray could touch.
        return if point_triangle_distance(p, t) < 1e-9 * scale_.sqrt() {
            Hit::Ambiguous
        } else {
            Hit::Miss
        };
    }
    let inv = 1.0 / det;
    let s = sub(p, t[0]);
    let u = dot(s, h) * inv;
    let q = cross(s, e1);
    let v = dot(d, q) * inv;
    let w = dot(e2, q) * inv;
    if u < -EDGE || v < -EDGE || u + v > 1.0 + EDGE || w < 0.0 {
        return Hit::Miss;
    }
    if u < EDGE || v < EDGE || u + v > 1.0 - EDGE || w < 1e-12 {
        return Hit::Ambiguous;
    }
    Hit::Crosses
}

/// A closed box mesh (for tests and the toy adapter).
#[must_use]
pub fn box_mesh(b: &Aabb) -> Mesh {
    let (lo, hi) = (b.min, b.max);
    let mut positions = Vec::with_capacity(24);
    for i in 0..8 {
        positions.push(if i & 1 == 0 { lo[0] } else { hi[0] });
        positions.push(if i & 2 == 0 { lo[1] } else { hi[1] });
        positions.push(if i & 4 == 0 { lo[2] } else { hi[2] });
    }
    // Faces wound outward: -z, +z, -y, +y, -x, +x.
    let quads = [
        [0, 2, 3, 1],
        [4, 5, 7, 6],
        [0, 1, 5, 4],
        [2, 6, 7, 3],
        [0, 4, 6, 2],
        [1, 3, 7, 5],
    ];
    let mut indices = Vec::with_capacity(36);
    for q in quads {
        indices.extend_from_slice(&[q[0], q[1], q[2], q[0], q[2], q[3]]);
    }
    Mesh { positions, indices }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used)]

    use super::*;

    #[test]
    fn box_mesh_distance_inside_and_area() {
        let b = Aabb {
            min: [0.0, 0.0, 0.0],
            max: [2.0, 3.0, 4.0],
        };
        let index = Indexed::new(&box_mesh(&b));
        assert!(2.0f64.mul_add(-(6.0 + 8.0 + 12.0), index.area()).abs() < 1e-12);
        let mesh = box_mesh(&b);
        assert!((mesh.signed_volume() - 24.0).abs() < 1e-12);
        assert_eq!(mesh.defective_edges(), 0);
        let mut open = mesh;
        open.indices.truncate(30);
        assert!(open.defective_edges() > 0);
        assert_eq!(index.inside([1.0, 1.3, 1.7]), Some(true));
        assert_eq!(index.inside([3.0, 1.3, 1.7]), Some(false));
        assert!((index.distance([1.0, 1.5, 5.0]) - 1.0).abs() < 1e-12);
        assert!((index.distance([1.0, 1.5, 2.0]) - 1.0).abs() < 1e-12);
        let mut rng = SplitMix64::new(7);
        for p in index.sample(&mut rng, 200) {
            assert!(index.distance(p) < 1e-12);
        }
    }

    /// A plate with a square hole through it, which has its middle here.
    fn plate(at: f64) -> Mesh {
        let ring = [
            [0.0, 0.0],
            [20.0, 0.0],
            [20.0, 10.0],
            [0.0, 10.0],
            [at - 1.0, 4.0],
            [at + 1.0, 4.0],
            [at + 1.0, 6.0],
            [at - 1.0, 6.0],
        ];
        let corners = [0.0, 2.0].map(|z| ring.map(|[x, y]| [x, y, z]));
        let mut indices = Vec::new();
        for i in 0..4 {
            let j = (i + 1) % 4;
            for z in [0, 8] {
                indices.extend([z + i, z + j, z + 4 + j, z + i, z + 4 + j, z + 4 + i]);
            }
            for side in [0, 4] {
                let (i, j) = (side + i, side + j);
                indices.extend([i, j, 8 + j, i, 8 + j, 8 + i]);
            }
        }
        Mesh {
            positions: corners.into_iter().flatten().flatten().collect(),
            indices,
        }
    }

    #[test]
    fn a_hole_in_another_place_is_another_surface() {
        // The corners of the one all lie on the other, and each area is the same.
        let (here, there) = (plate(5.0), plate(15.0));
        let index = Indexed::new(&there);
        let corners = here.positions.as_chunks::<3>().0;
        assert!(corners.iter().all(|p| index.distance(*p) < 1e-12));
        assert!(!same_surface(&here, &there, 0.1));
        assert!(!same_surface(&there, &here, 0.1));
        // The same one in other triangles, and one that is a bit off.
        assert!(same_surface(&here, &apart(&here), 1e-9));
        assert!(same_surface(&here, &plate(5.05), 0.1));
        assert!(!same_surface(&here, &plate(5.2), 0.1));
        assert!(!same_surface(&here, &Mesh::default(), 0.1));
        assert!(!same_surface(&Mesh::default(), &here, 0.1));
    }

    /// The same triangles, none of which shares a vertex.
    fn apart(mesh: &Mesh) -> Mesh {
        let corners: Vec<P3> = mesh.triangles().into_iter().flatten().collect();
        Mesh {
            indices: (0..u32::try_from(corners.len()).unwrap()).collect(),
            positions: corners.into_iter().flatten().collect(),
        }
    }

    #[test]
    fn a_zero_joins_faces_whatever_its_sign() {
        let mut mesh = apart(&box_mesh(&Aabb {
            min: [0.0; 3],
            max: [2.0, 3.0, 4.0],
        }));
        let zeros = mesh.positions.iter_mut().filter(|x| **x == 0.0);
        zeros.step_by(2).for_each(|x| *x = -0.0);
        assert!(mesh.positions.iter().any(|x| x.to_bits() == 1 << 63));
        assert_eq!(defects(mesh.indices.as_chunks::<3>().0).len(), 36);
        assert_eq!(mesh.defective_edges(), 0);
        assert_eq!(mesh.shells().len(), 1);
    }

    #[test]
    fn corners_that_differ_by_rounding_are_one() {
        for offset in [0.0, -7.0, 3e4] {
            let b = Aabb {
                min: [offset; 3],
                max: [offset + 2.0, offset + 3.0, offset + 6.0],
            };
            // Each corner of each triangle is off by itself. The diagonal is 7.
            let off = |share: f64| {
                let mut rng = SplitMix64::new(3);
                let mut mesh = apart(&box_mesh(&b));
                for x in &mut mesh.positions {
                    *x = (share * 7e-9).mul_add(rng.next_f64() - 0.5, *x);
                }
                mesh
            };
            let rounded = off(0.99);
            assert_eq!(rounded.defective_edges(), 0, "{offset}");
            assert_eq!(rounded.shells().len(), 1, "{offset}");
            assert!((rounded.shells()[0] - 36.0).abs() < 1e-6, "{offset}");
            // Further apart than that they are not in one place.
            assert!(off(5.0).defective_edges() > 0, "{offset}");
            // And a missing triangle is still missed.
            let mut gap = off(0.99);
            gap.indices.truncate(33);
            assert_eq!(gap.defective_edges(), 3, "{offset}");
        }
    }

    #[test]
    fn a_hole_stays_open_however_close_its_corners_are() {
        // The top of a cube, with a square hole. Its rim has so many corners that
        // each is within rounding of the next.
        let cube = box_mesh(&Aabb {
            min: [0.0; 3],
            max: [1.0; 3],
        });
        let near = ROUNDING * 3f64.sqrt();
        let holed = |size: f64, steps: usize| {
            let rim: Vec<P3> = (0..4 * steps)
                .map(|i| {
                    #[allow(clippy::cast_precision_loss)]
                    let t = (i % steps) as f64 / steps as f64;
                    let [x, y] = [[t, 0.0], [1.0, t], [1.0 - t, 1.0], [0.0, 1.0 - t]][i / steps];
                    [size.mul_add(x - 0.5, 0.5), size.mul_add(y - 0.5, 0.5), 1.0]
                })
                .collect();
            let corner = [[0.0, 0.0], [1.0, 0.0], [1.0, 1.0], [0.0, 1.0]].map(|[x, y]| [x, y, 1.0]);
            let mut triangles = cube.triangles();
            triangles.retain(|t| t.iter().any(|p| p[2] < 1.0));
            for (i, &p) in rim.iter().enumerate() {
                let side = i / steps;
                triangles.push([corner[side], rim[(i + 1) % rim.len()], p]);
                if i % steps == 0 {
                    triangles.push([corner[side], p, corner[(side + 3) % 4]]);
                }
            }
            Mesh {
                indices: (0..u32::try_from(3 * triangles.len()).unwrap()).collect(),
                positions: triangles.concat().concat(),
            }
        };
        // Which way round does not matter: only the rim may be open.
        for (size, steps) in [(37.0, 64), (1.5, 4), (1.5, 1), (1e6, 8)] {
            let mesh = holed(size * near, steps);
            assert_eq!(mesh.defective_edges(), 4 * steps, "{size}, {steps}");
        }
        // One that is no larger than rounding is rounding.
        assert_eq!(holed(0.9 * near, 4).defective_edges(), 0);
    }

    #[test]
    fn corners_are_joined_however_far_away_the_part_is() {
        for x in [0.0, 1e6, 1e11, -1e15] {
            let mut mesh = apart(&box_mesh(&Aabb {
                min: [x, 0.0, 0.0],
                max: [x + 1.0, 1.0, 1.0],
            }));
            // One copy each of two corners that differ in X only.
            for corner in [[0.0; 3], [1.0, 0.0, 0.0]] {
                let at = [x + corner[0], corner[1], corner[2]];
                let mut copies = mesh.positions.as_chunks_mut::<3>().0.iter_mut();
                copies.find(|p| norm(sub(**p, at)) == 0.0).unwrap()[1] += 5e-10;
            }
            assert!(defects(&mesh.corners(&mesh.welded())).len() >= 4, "{x}");
            assert_eq!(mesh.defective_edges(), 0, "{x}");
        }
    }

    #[test]
    fn the_tolerance_is_the_same_everywhere() {
        let bbox = Aabb {
            min: [-1.0, 0.0, 0.0],
            max: [0.0, 1.0, 1.0],
        };
        let near = ROUNDING * bbox.diagonal();
        let mut rng = SplitMix64::new(11);
        // Two vertices that are the tolerance apart, give or take the last digit.
        // Rounding would put a whole cell of that size between the first two.
        let mut pairs = vec![(-0.041_746_207_589_815_24, -0.041_746_205_857_764_44)];
        pairs.extend((0..10_000).map(|_| -rng.next_f64()).map(|x| (x, x + near)));
        let mut seen = [0, 0];
        for (x, other) in pairs {
            let [low, high] = [bbox.min, bbox.max];
            let mesh = Mesh {
                positions: [low, high, [x, 0.3, 0.3], [other, 0.3, 0.3]].concat(),
                indices: vec![0, 1, 2, 0, 1, 3],
            };
            let joined = other - x <= near;
            seen[usize::from(joined)] += 1;
            let mut place = vec![0, 1, 2, 3];
            assert_eq!(mesh.join(&[2, 3], &mut place), joined, "{x}");
            assert_eq!(place, [0, 1, 2, if joined { 2 } else { 3 }]);
        }
        assert!(seen[0] > 1000 && seen[1] > 1000, "{seen:?}");
    }

    #[test]
    fn corners_three_tolerances_apart_are_told_apart() {
        // A thin slab, each corner of each triangle off by itself.
        let near = ROUNDING * 2f64.sqrt();
        let slab = |thickness: f64, seed: u64| {
            let mut mesh = apart(&box_mesh(&Aabb {
                min: [0.0; 3],
                max: [1.0, 1.0, thickness * near],
            }));
            let mut rng = SplitMix64::new(seed);
            for x in &mut mesh.positions {
                *x = (0.99 * near).mul_add(rng.next_f64() - 0.5, *x);
            }
            mesh
        };
        for seed in 0..200 {
            let mesh = slab(4.0, seed);
            let (joined, open) = mesh.joined();
            assert_eq!(open, 0, "{seed}");
            // Neither side is lost.
            assert_eq!(joined.indices.len(), 36, "{seed}");
        }
    }

    #[test]
    fn a_closed_mesh_is_never_opened() {
        // Two blocks that touch along an edge. Bit for bit it is two edges, and so
        // it stays, although zero equals negative zero.
        let b = |x: f64, y: f64| Aabb {
            min: [x, y, 0.0],
            max: [x + 1.0, y + 1.0, 1.0],
        };
        let mut mesh = apart(&box_mesh(&b(-1.0, -1.0)));
        for x in mesh.positions.iter_mut().filter(|x| **x == 0.0) {
            *x = -0.0;
        }
        let other = apart(&box_mesh(&b(0.0, 0.0)));
        mesh.indices.extend(other.indices.iter().map(|i| i + 36));
        mesh.positions.extend(other.positions);
        assert!(matches!(mesh.joined(), (Cow::Borrowed(_), 0)));
        assert_eq!(mesh.shells().len(), 2);
    }

    #[test]
    fn a_crowded_mesh_takes_no_longer_than_a_large_one() {
        let start = std::time::Instant::now();
        let mut mesh = box_mesh(&Aabb {
            min: [0.0; 3],
            max: [1.0; 3],
        });
        // The same triangle over and over, and as many corners in one place.
        let mut rng = SplitMix64::new(5);
        for _ in 0..100_000 {
            let again = [mesh.indices[0], mesh.indices[1], mesh.indices[2]];
            mesh.indices.extend(again);
            let first = u32::try_from(mesh.positions.len() / 3).unwrap();
            mesh.positions
                .extend((0..6).map(|_| 1e-10 * rng.next_f64()));
            mesh.indices.extend([first, first + 1, again[1]]);
        }
        assert!(mesh.defective_edges() > 300_000);
        assert!(start.elapsed().as_secs() < 20, "{:?}", start.elapsed());
    }

    #[test]
    fn no_ray_slips_through_between_two_copies_of_an_edge() {
        let b = Aabb {
            min: [0.0; 3],
            max: [2.0, 4.0, 6.0],
        };
        // The first ray meets the line between the two triangles of the top.
        let spot = [0.5, 1.0, 4.5];
        let mut slipped = 0;
        for seed in 0..500 {
            let mut rng = SplitMix64::new(seed);
            let mut mesh = apart(&box_mesh(&b));
            for x in &mut mesh.positions {
                *x = 7e-9f64.mul_add(rng.next_f64() - 0.5, *x);
            }
            let (joined, open) = mesh.joined();
            assert_eq!(open, 0);
            assert_eq!(Indexed::new(&joined).witness(spot), Some(true), "{seed}");
            slipped += usize::from(Indexed::new(&mesh).witness(spot) != Some(true));
        }
        assert!(slipped > 0, "no ray came near an edge");
        // What is closed as it is stays as it is.
        let whole = box_mesh(&b);
        assert!(matches!(whole.joined(), (Cow::Borrowed(_), 0)));
        assert!(matches!(apart(&whole).joined(), (Cow::Borrowed(_), 0)));
    }

    #[test]
    fn a_triangle_without_area_neither_opens_nor_closes_a_mesh() {
        // As at the pole of a sphere, where a row of vertices is one point.
        let mut mesh = box_mesh(&Aabb {
            min: [0.0; 3],
            max: [2.0, 3.0, 4.0],
        });
        let [a, b] = [mesh.indices[0], mesh.indices[1]];
        mesh.indices.extend([a, a, b]);
        assert_eq!(mesh.defective_edges(), 0);
        mesh.indices.drain(..3);
        assert_eq!(mesh.defective_edges(), 3);
    }

    #[test]
    fn volume_of_a_sliver_far_from_the_origin() {
        let size = [0.5, 0.0033, 12.0];
        let min = [16_514.658, -19_817.825, 13_211.728];
        let b = Aabb {
            min,
            max: std::array::from_fn(|k| min[k] + size[k]),
        };
        let exact: f64 = (0..3).map(|k| b.max[k] - b.min[k]).product();
        let mesh = box_mesh(&b);
        assert!((mesh.signed_volume() / exact - 1.0).abs() < 1e-9);
        assert!(Mesh::default().signed_volume().abs() < f64::MIN_POSITIVE);
    }

    #[test]
    fn every_closed_surface_is_found_with_what_it_holds() {
        let cube = |low: f64, high: f64| {
            box_mesh(&Aabb {
                min: [low; 3],
                max: [high; 3],
            })
        };
        let with = |mesh: &Mesh, more: &Mesh, inward: bool| {
            let mut both = mesh.clone();
            let base = u32::try_from(both.positions.len() / 3).unwrap();
            both.positions.extend(&more.positions);
            for t in more.indices.as_chunks::<3>().0 {
                let t = if inward { [t[0], t[2], t[1]] } else { *t };
                both.indices.extend(t.map(|i| i + base));
            }
            both
        };
        let holds = |mesh: &Mesh, wanted: &[f64]| {
            let mut found = mesh.shells();
            found.sort_by(f64::total_cmp);
            assert_eq!(found.len(), wanted.len(), "{found:?}");
            for (found, wanted) in found.iter().zip(wanted) {
                assert!((found - wanted).abs() < 1e-9, "{found} {wanted}");
            }
        };
        let one = cube(0.0, 10.0);
        holds(&Mesh::default(), &[]);
        holds(&one, &[1000.0]);
        // A void, another body, and one that meets the first at a corner.
        let hollow = with(&one, &cube(4.0, 5.0), true);
        holds(&hollow, &[1.0, 1000.0]);
        let three = with(&hollow, &cube(20.0, 22.0), false);
        holds(&three, &[1.0, 8.0, 1000.0]);
        holds(&with(&one, &cube(10.0, 11.0), false), &[1.0, 1000.0]);
        // Two triangles back to back hold nothing.
        let mut flap = one;
        let base = u32::try_from(flap.positions.len() / 3).unwrap();
        let spot = [30.0, 0.0, 0.0, 31.0, 0.0, 0.0, 30.0, 1.0, 0.0];
        flap.positions.extend(spot);
        flap.indices.extend([0, 1, 2, 0, 2, 1].map(|i| i + base));
        holds(&flap, &[0.0, 1000.0]);
        // A vertex for each corner of each triangle gives the same count.
        let mut soup = Mesh::default();
        for (i, triangle) in (0u32..).zip(hollow.triangles()) {
            soup.positions.extend(triangle.concat());
            soup.indices.extend([3 * i, 3 * i + 1, 3 * i + 2]);
        }
        holds(&soup, &[1.0, 1000.0]);
    }

    #[test]
    fn volume_of_bodies_far_apart_in_either_order() {
        let cube = |o: f64| {
            box_mesh(&Aabb {
                min: [o; 3],
                max: [o + 1.0; 3],
            })
        };
        let near = cube(0.001);
        let far = cube(100_000.0);
        for (first, second) in [(&near, &far), (&far, &near), (&far, &far)] {
            let mut both = first.clone();
            let base = u32::try_from(both.positions.len() / 3).unwrap();
            both.positions.extend(&second.positions);
            both.indices.extend(second.indices.iter().map(|i| i + base));
            assert!((both.signed_volume() - 2.0).abs() < 1e-9);
        }
    }

    #[test]
    fn analytic_witness_replaces_a_ray_through_a_corner() {
        let index = Indexed::new(&box_mesh(&Aabb {
            min: [0.; 3],
            max: [2., 4., 6.],
        }));
        let p = [1., 2., 3.];
        assert_eq!(index.inside(p), None);
        assert_eq!(index.witness(p), Some(true));
        assert_eq!(index.witness([3., 2., 3.]), Some(false));
    }

    #[test]
    fn point_triangle_regions() {
        let t = [[0.0, 0.0, 0.0], [1.0, 0.0, 0.0], [0.0, 1.0, 0.0]];
        assert!((point_triangle_distance([0.2, 0.2, 1.0], &t) - 1.0).abs() < 1e-12);
        assert!((point_triangle_distance([-1.0, 0.0, 0.0], &t) - 1.0).abs() < 1e-12);
        assert!((point_triangle_distance([1.0, 1.0, 0.0], &t) - 0.5f64.sqrt()).abs() < 1e-12);
        assert!((point_triangle_distance([0.5, -2.0, 0.0], &t) - 2.0).abs() < 1e-12);
    }
}
