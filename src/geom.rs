//! Small vector and box helpers shared by the replay IR, the mesh queries
//! and the judge.

use serde::{Deserialize, Serialize};

/// A point or vector in model space (millimetres).
pub type P3 = [f64; 3];

/// `a - b`.
#[must_use]
pub fn sub(a: P3, b: P3) -> P3 {
    [a[0] - b[0], a[1] - b[1], a[2] - b[2]]
}

/// `a + b`.
#[must_use]
pub fn add(a: P3, b: P3) -> P3 {
    [a[0] + b[0], a[1] + b[1], a[2] + b[2]]
}

/// `a * s`.
#[must_use]
pub fn scale(a: P3, s: f64) -> P3 {
    [a[0] * s, a[1] * s, a[2] * s]
}

/// Dot product.
#[must_use]
pub fn dot(a: P3, b: P3) -> f64 {
    a[0].mul_add(b[0], a[1].mul_add(b[1], a[2] * b[2]))
}

/// Cross product.
#[must_use]
pub fn cross(a: P3, b: P3) -> P3 {
    [
        a[1].mul_add(b[2], -a[2] * b[1]),
        a[2].mul_add(b[0], -a[0] * b[2]),
        a[0].mul_add(b[1], -a[1] * b[0]),
    ]
}

/// Euclidean length.
#[must_use]
pub fn norm(a: P3) -> f64 {
    dot(a, a).sqrt()
}

/// A rigid motion, or one with a reflection.
#[derive(Debug, Clone, Copy, PartialEq)]
pub struct Motion {
    /// Where the three axes go, as columns.
    axes: [P3; 3],
    /// Where the origin goes.
    shift: P3,
}

impl Motion {
    /// Move everything by `by`.
    #[must_use]
    pub const fn translation(by: P3) -> Self {
        Self {
            axes: [[1.0, 0.0, 0.0], [0.0, 1.0, 0.0], [0.0, 0.0, 1.0]],
            shift: by,
        }
    }

    /// The motion with this linear part that keeps `origin` where it is.
    fn about(origin: P3, linear: impl Fn(P3) -> P3) -> Self {
        let mut out = Self::translation([0.0; 3]);
        out.axes = out.axes.map(linear);
        out.shift = sub(origin, out.vector(origin));
        out
    }

    /// A turn about the line through `origin` along the unit vector `along`, right-handed.
    #[must_use]
    pub fn rotation(origin: P3, along: P3, angle: f64) -> Self {
        let (sin, cos) = angle.sin_cos();
        Self::about(origin, |v| {
            let kept = scale(along, dot(along, v) * (1.0 - cos));
            add(scale(v, cos), add(scale(cross(along, v), sin), kept))
        })
    }

    /// The reflection in the plane through `origin` across the unit vector `normal`.
    #[must_use]
    pub fn reflection(origin: P3, normal: P3) -> Self {
        Self::about(origin, |v| sub(v, scale(normal, 2.0 * dot(normal, v))))
    }

    /// Where a vector goes.
    #[must_use]
    pub fn vector(&self, v: P3) -> P3 {
        let [x, y, z] = self.axes;
        add(scale(x, v[0]), add(scale(y, v[1]), scale(z, v[2])))
    }

    /// Where a point goes.
    #[must_use]
    pub fn point(&self, p: P3) -> P3 {
        add(self.vector(p), self.shift)
    }

    /// Whether it turns a right hand into a left one.
    #[must_use]
    pub fn reflects(&self) -> bool {
        let [x, y, z] = self.axes;
        dot(cross(x, y), z) < 0.0
    }
}

/// An axis-aligned box.
#[derive(Debug, Clone, Copy, PartialEq, Serialize, Deserialize)]
pub struct Aabb {
    /// Lower corner.
    pub min: P3,
    /// Upper corner.
    pub max: P3,
}

impl Aabb {
    /// The empty box, which any point extends.
    #[must_use]
    pub const fn empty() -> Self {
        Self {
            min: [f64::INFINITY; 3],
            max: [f64::NEG_INFINITY; 3],
        }
    }

    /// Whether the box holds at least one point and every bound is finite.
    #[must_use]
    pub fn is_valid(&self) -> bool {
        (0..3).all(|k| {
            self.min[k].is_finite() && self.max[k].is_finite() && self.min[k] <= self.max[k]
        })
    }

    /// Extend the box to hold `p`.
    pub fn include(&mut self, p: P3) {
        for k in 0..3 {
            self.min[k] = self.min[k].min(p[k]);
            self.max[k] = self.max[k].max(p[k]);
        }
    }

    /// The smallest box holding both.
    #[must_use]
    pub fn union(&self, other: &Self) -> Self {
        let mut out = *self;
        for k in 0..3 {
            out.min[k] = out.min[k].min(other.min[k]);
            out.max[k] = out.max[k].max(other.max[k]);
        }
        out
    }

    /// Length of the diagonal (0 for an invalid box).
    #[must_use]
    pub fn diagonal(&self) -> f64 {
        if self.is_valid() {
            norm(sub(self.max, self.min))
        } else {
            0.0
        }
    }

    /// The largest coordinate difference between the two boxes' bounds.
    #[must_use]
    pub fn max_bound_difference(&self, other: &Self) -> f64 {
        (0..3)
            .map(|k| {
                (self.min[k] - other.min[k])
                    .abs()
                    .max((self.max[k] - other.max[k]).abs())
            })
            .fold(0.0, f64::max)
    }

    /// How far `other` reaches outside `self` (0 when contained).
    #[must_use]
    pub fn excess_of(&self, other: &Self) -> f64 {
        (0..3)
            .map(|k| {
                (self.min[k] - other.min[k])
                    .max(other.max[k] - self.max[k])
                    .max(0.0)
            })
            .fold(0.0, f64::max)
    }

    /// The box grown by `margin` on every side.
    #[must_use]
    pub fn grown(&self, margin: f64) -> Self {
        Self {
            min: self.min.map(|v| v - margin),
            max: self.max.map(|v| v + margin),
        }
    }

    /// Distance from `p` to the box (0 inside).
    #[must_use]
    pub fn distance(&self, p: P3) -> f64 {
        let d: P3 = std::array::from_fn(|k| (self.min[k] - p[k]).max(p[k] - self.max[k]).max(0.0));
        norm(d)
    }
}
