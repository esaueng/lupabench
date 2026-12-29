//! Reader for DeepCAD's `cad_json` sketch-and-extrude histories.
//!
//! Written from the published data format, as observed in the files
//! themselves (no DeepCAD code is used or copied):
//!
//! - `sequence` lists `Sketch` and `ExtrudeFeature` entities in build order;
//!   `entities` holds them by id.
//! - A sketch has a `transform` (`origin`, `x_axis`, `y_axis`, `z_axis`) and
//!   `profiles`, each a list of `loops` (`is_outer`, `profile_curves`).
//!   Curve points are in sketch coordinates (`z` = 0); `Line3D`, `Arc3D` and
//!   `Circle3D` occur.
//! - An arc is the counter-clockwise arc (in sketch coordinates) from
//!   `reference_vector` turned by `start_angle` to `reference_vector` turned
//!   by `end_angle`; its `start_point` and `end_point` are those two ends in
//!   either order. (Checked against the files: the `normal` field does not
//!   change this.)
//! - An extrude names its `profiles` by (`sketch`, `profile`), an
//!   `operation` (`NewBody`, `Join`, `Cut`, `Intersect` + `FeatureOperation`)
//!   and an `extent_type`: `OneSide` (`extent_one` along the sketch normal,
//!   negative meaning the other way), `Symmetric` (`extent_one` on each side,
//!   as Onshape's bounding boxes show, and not half of it) or
//!   `TwoSides` (`extent_one` along, `extent_two` against the normal).
//! - Lengths are metres. The reader converts them to millimetres.
//! - `properties.bounding_box` is the box Onshape (Parasolid) reported for
//!   the finished model, in model coordinates.

use serde_json::Value;

use crate::geom::{Aabb, P3};
use crate::history::{
    FORMAT, Feature, Frame, History, Loop, Operation, P2, Profile, Segment, SketchProfile,
};

/// Millimetres per file unit (DeepCAD stores metres).
pub const MM_PER_UNIT: f64 = 1000.0;

/// How far apart, in millimetres, points the data means to be one may lie.
/// DeepCAD stores coordinates to 1e-8 m (1e-5 mm), so loop ends that should
/// meet, and arc ends that should lie on their circles, miss by up to a few
/// 1e-5 mm. Fifty times that is still far below any modelled feature.
pub const DATA_TOLERANCE: f64 = 5e-4;

/// Why a file was not converted.
#[derive(Debug, Clone, PartialEq, Eq)]
pub enum ReadError {
    /// The file uses something the converter does not replay (a feature kind,
    /// extent, start or curve type); the text names it.
    Unsupported(String),
    /// The file is not a well-formed history (missing fields, a profile that
    /// does not close, a degenerate extent).
    Malformed(String),
}

impl std::fmt::Display for ReadError {
    fn fmt(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
        match self {
            Self::Unsupported(what) => write!(f, "unsupported: {what}"),
            Self::Malformed(what) => write!(f, "malformed: {what}"),
        }
    }
}

/// A converted case: the neutral history and the reference box.
#[derive(Debug, Clone, PartialEq)]
pub struct Case {
    /// The replay history.
    pub history: History,
    /// The box Onshape reported for the finished model, in millimetres.
    pub reference_box: Option<Aabb>,
}

fn malformed(what: impl Into<String>) -> ReadError {
    ReadError::Malformed(what.into())
}

fn field<'a>(v: &'a Value, key: &str) -> Result<&'a Value, ReadError> {
    v.get(key)
        .ok_or_else(|| malformed(format!("missing `{key}`")))
}

fn text<'a>(v: &'a Value, key: &str) -> Result<&'a str, ReadError> {
    field(v, key)?
        .as_str()
        .ok_or_else(|| malformed(format!("`{key}` is not a string")))
}

fn number(v: &Value, key: &str) -> Result<f64, ReadError> {
    let n = field(v, key)?
        .as_f64()
        .ok_or_else(|| malformed(format!("`{key}` is not a number")))?;
    if n.is_finite() {
        Ok(n)
    } else {
        Err(malformed(format!("`{key}` is not finite")))
    }
}

fn point3(v: &Value, key: &str) -> Result<P3, ReadError> {
    let p = field(v, key)?;
    Ok([number(p, "x")?, number(p, "y")?, number(p, "z")?])
}

fn point2(v: &Value, key: &str) -> Result<P2, ReadError> {
    let p = point3(v, key)?;
    Ok([p[0] * MM_PER_UNIT, p[1] * MM_PER_UNIT])
}

fn frame(sketch: &Value) -> Result<Frame, ReadError> {
    let t = field(sketch, "transform")?;
    let origin = point3(t, "origin")?.map(|c| c * MM_PER_UNIT);
    let x = point3(t, "x_axis")?;
    let y = point3(t, "y_axis")?;
    let z = point3(t, "z_axis")?;
    // Stored to about 1e-8: check it is a right-handed orthonormal frame to
    // that precision, then make it one to rounding (keep `z`, square `x`
    // to it, `y = z × x`).
    let unit = |a: P3| (crate::geom::norm(a) - 1.0).abs() < 1e-6;
    let square = crate::geom::dot(x, y).abs() < 1e-6;
    let right = crate::geom::norm(crate::geom::sub(crate::geom::cross(x, y), z)) < 1e-6;
    if !(unit(x) && unit(y) && unit(z) && square && right) {
        return Err(malformed(
            "sketch transform is not a right-handed orthonormal frame",
        ));
    }
    let z = crate::geom::scale(z, 1.0 / crate::geom::norm(z));
    let x = crate::geom::sub(x, crate::geom::scale(z, crate::geom::dot(x, z)));
    let x = crate::geom::scale(x, 1.0 / crate::geom::norm(x));
    let y = crate::geom::cross(z, x);
    Ok(Frame { origin, x, y, z })
}

fn curve(c: &Value) -> Result<Segment, ReadError> {
    match text(c, "type")? {
        "Line3D" => Ok(Segment::Line {
            start: point2(c, "start_point")?,
            end: point2(c, "end_point")?,
        }),
        "Circle3D" => {
            let radius = number(c, "radius")? * MM_PER_UNIT;
            if radius <= 0.0 {
                return Err(malformed("circle radius is not positive"));
            }
            Ok(Segment::Circle {
                center: point2(c, "center_point")?,
                radius,
                ccw: true,
            })
        }
        "Arc3D" => arc(c),
        other => Err(ReadError::Unsupported(format!("sketch curve {other}"))),
    }
}

fn arc(c: &Value) -> Result<Segment, ReadError> {
    let center = point2(c, "center_point")?;
    let radius = number(c, "radius")? * MM_PER_UNIT;
    if radius <= 0.0 {
        return Err(malformed("arc radius is not positive"));
    }
    let start = point2(c, "start_point")?;
    let end = point2(c, "end_point")?;
    let r = field(c, "reference_vector")?;
    let base = number(r, "y")?.atan2(number(r, "x")?);
    let (a0, a1) = (number(c, "start_angle")?, number(c, "end_angle")?);
    let at = |a: f64| {
        let t = base + a;
        [
            radius.mul_add(t.cos(), center[0]),
            radius.mul_add(t.sin(), center[1]),
        ]
    };
    let (p0, p1) = (at(a0), at(a1));
    let tol = 1e-6f64.mul_add(radius, DATA_TOLERANCE);
    let near = |a: P2, b: P2| (a[0] - b[0]).hypot(a[1] - b[1]) <= tol;
    let ccw = if near(p0, start) && near(p1, end) {
        true
    } else if near(p0, end) && near(p1, start) {
        false
    } else {
        return Err(malformed("arc end points do not match its angles"));
    };
    if !(a1 - a0).is_finite() || a1 - a0 <= 0.0 || a1 - a0 >= std::f64::consts::TAU {
        return Err(malformed("arc sweep is not in (0, 2π)"));
    }
    Ok(Segment::Arc {
        start,
        end,
        center,
        radius,
        ccw,
    })
}

/// A loop's exact 2D box.
fn loop_box(l: &Loop) -> ([f64; 2], [f64; 2]) {
    let (x0, x1) = l
        .segments
        .iter()
        .fold((f64::INFINITY, f64::NEG_INFINITY), |(lo, hi), s| {
            let (a, b) = s.support([1.0, 0.0]);
            (lo.min(a), hi.max(b))
        });
    let (y0, y1) = l
        .segments
        .iter()
        .fold((f64::INFINITY, f64::NEG_INFINITY), |(lo, hi), s| {
            let (a, b) = s.support([0.0, 1.0]);
            (lo.min(a), hi.max(b))
        });
    ([x0, y0], [x1, y1])
}

fn profile(sketch: &Value, id: &str, tol: f64) -> Result<Profile, ReadError> {
    let p = field(field(sketch, "profiles")?, id)?;
    let loops = field(p, "loops")?
        .as_array()
        .ok_or_else(|| malformed("`loops` is not a list"))?;
    // `is_outer` is not reliable (both circles of an annulus can carry it),
    // so the region is read from geometry: an Onshape region is connected,
    // so its outer loop is the one enclosing the most area and every other
    // loop is a hole inside it.
    let mut chained = Vec::with_capacity(loops.len());
    for l in loops {
        let curves = field(l, "profile_curves")?
            .as_array()
            .ok_or_else(|| malformed("`profile_curves` is not a list"))?;
        let segments = curves.iter().map(curve).collect::<Result<Vec<_>, _>>()?;
        chained.push(Loop::chain(&segments, tol).map_err(malformed)?);
    }
    let index = (0..chained.len())
        .max_by(|&a, &b| {
            chained[a]
                .signed_area()
                .abs()
                .total_cmp(&chained[b].signed_area().abs())
        })
        .ok_or_else(|| malformed("profile with no loops"))?;
    let outer = chained.remove(index);
    let holes = chained;
    let outer_box = loop_box(&outer);
    for hole in &holes {
        let b = loop_box(hole);
        let inside =
            (0..2).all(|k| b.0[k] >= outer_box.0[k] - tol && b.1[k] <= outer_box.1[k] + tol);
        if !inside {
            return Err(ReadError::Unsupported(
                "profile whose loops are not nested".to_owned(),
            ));
        }
    }
    Ok(Profile { outer, holes }.oriented())
}

fn operation(name: &str) -> Result<Operation, ReadError> {
    match name {
        "NewBodyFeatureOperation" => Ok(Operation::New),
        "JoinFeatureOperation" => Ok(Operation::Join),
        "CutFeatureOperation" => Ok(Operation::Cut),
        "IntersectFeatureOperation" => Ok(Operation::Intersect),
        other => Err(ReadError::Unsupported(format!("extrude operation {other}"))),
    }
}

fn distance(extent: &Value) -> Result<f64, ReadError> {
    let kind = text(extent, "type")?;
    if kind != "DistanceExtentDefinition" {
        return Err(ReadError::Unsupported(format!("extent {kind}")));
    }
    if let Some(taper) = extent.get("taper_angle")
        && number(taper, "value")? != 0.0
    {
        return Err(ReadError::Unsupported("tapered extrude".to_owned()));
    }
    Ok(number(field(extent, "distance")?, "value")? * MM_PER_UNIT)
}

fn extrude(e: &Value, entities: &Value) -> Result<Feature, ReadError> {
    let start = text(field(e, "start_extent")?, "type")?;
    if start != "ProfilePlaneStartDefinition" {
        return Err(ReadError::Unsupported(format!("extrude start {start}")));
    }
    let d1 = distance(field(e, "extent_one")?)?;
    let (from, to) = match text(e, "extent_type")? {
        "OneSideFeatureExtentType" => (d1.min(0.0), d1.max(0.0)),
        "SymmetricFeatureExtentType" => (-d1.abs(), d1.abs()),
        "TwoSidesFeatureExtentType" => (-distance(field(e, "extent_two")?)?, d1),
        other => return Err(ReadError::Unsupported(format!("extent type {other}"))),
    };
    if to - from <= 0.0 {
        return Err(malformed("extrude extent is empty"));
    }
    let refs = field(e, "profiles")?
        .as_array()
        .ok_or_else(|| malformed("`profiles` is not a list"))?;
    if refs.is_empty() {
        return Err(ReadError::Unsupported(
            "extrude of a region that is not a sketch profile".to_owned(),
        ));
    }
    let mut profiles = Vec::with_capacity(refs.len());
    for r in refs {
        let sketch = field(entities, text(r, "sketch")?)?;
        if text(sketch, "type")? != "Sketch" {
            return Err(malformed("profile reference is not a sketch"));
        }
        let frame = frame(sketch)?;
        profiles.push(SketchProfile {
            frame,
            profile: profile(sketch, text(r, "profile")?, DATA_TOLERANCE)?,
        });
    }
    Ok(Feature::Extrude {
        name: text(e, "name").unwrap_or("").to_owned(),
        profiles: crate::history::merge_adjacent(profiles, DATA_TOLERANCE),
        operation: operation(text(e, "operation")?)?,
        from,
        to,
    })
}

/// Convert one DeepCAD file's text into a case.
///
/// # Errors
///
/// [`ReadError::Unsupported`] for content that is not replayed,
/// [`ReadError::Malformed`] for a file that is not a well-formed history.
pub fn read(id: &str, text_json: &str) -> Result<Case, ReadError> {
    let root: Value =
        serde_json::from_str(text_json).map_err(|e| malformed(format!("not JSON: {e}")))?;
    let entities = field(&root, "entities")?;
    let sequence = field(&root, "sequence")?
        .as_array()
        .ok_or_else(|| malformed("`sequence` is not a list"))?;
    let mut features = Vec::new();
    for step in sequence {
        let kind = text(step, "type")?;
        match kind {
            "Sketch" => {}
            "ExtrudeFeature" => {
                features.push(extrude(field(entities, text(step, "entity")?)?, entities)?);
            }
            other => return Err(ReadError::Unsupported(format!("feature {other}"))),
        }
    }
    if features.is_empty() {
        return Err(malformed("no features"));
    }
    let reference_box = root
        .get("properties")
        .and_then(|p| p.get("bounding_box"))
        .and_then(|b| {
            let lo = point3(b, "min_point").ok()?;
            let hi = point3(b, "max_point").ok()?;
            let bbox = Aabb {
                min: lo.map(|c| c * MM_PER_UNIT),
                max: hi.map(|c| c * MM_PER_UNIT),
            };
            bbox.is_valid().then_some(bbox)
        });
    Ok(Case {
        history: History {
            format: FORMAT.to_owned(),
            id: id.to_owned(),
            features,
        },
        reference_box,
    })
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used)]

    use super::*;

    const DISC: &str = r#"{
      "entities": {
        "s": {"type": "Sketch", "name": "Sketch 1",
          "transform": {"origin": {"x": 0, "y": 0, "z": 0.01},
            "x_axis": {"x": 1, "y": 0, "z": 0}, "y_axis": {"x": 0, "y": 1, "z": 0},
            "z_axis": {"x": 0, "y": 0, "z": 1}},
          "profiles": {"p": {"loops": [{"is_outer": true, "profile_curves": [
            {"type": "Circle3D", "center_point": {"x": 0, "y": 0, "z": 0}, "radius": 0.005,
             "normal": {"x": 0, "y": 0, "z": 1}, "curve": "c"}]}], "properties": {}}},
          "reference_plane": {}},
        "e": {"type": "ExtrudeFeature", "name": "Extrude 1", "profiles": [{"profile": "p", "sketch": "s"}],
          "operation": "NewBodyFeatureOperation", "start_extent": {"type": "ProfilePlaneStartDefinition"},
          "extent_type": "SymmetricFeatureExtentType",
          "extent_one": {"type": "DistanceExtentDefinition", "distance": {"value": 0.002}, "taper_angle": {"value": 0}},
          "extent_two": {"type": "DistanceExtentDefinition", "distance": {"value": 0}, "taper_angle": {"value": 0}}}
      },
      "properties": {"bounding_box": {"min_point": {"x": -0.005, "y": -0.005, "z": 0.008},
        "max_point": {"x": 0.005, "y": 0.005, "z": 0.012}}},
      "sequence": [{"index": 0, "type": "Sketch", "entity": "s"}, {"index": 1, "type": "ExtrudeFeature", "entity": "e"}]
    }"#;

    #[test]
    fn symmetric_disc_converts_to_millimetres() {
        let case = read("t/disc", DISC).unwrap();
        let Feature::Extrude {
            from, to, profiles, ..
        } = &case.history.features[0]
        else {
            unreachable!()
        };
        assert_eq!((*from, *to), (-2.0, 2.0));
        assert_eq!(profiles[0].frame.origin, [0.0, 0.0, 10.0]);
        let bounds = crate::history::history_bounds(&case.history).unwrap();
        let reference = case.reference_box.unwrap();
        assert!(bounds.exact);
        assert!(bounds.bbox.max_bound_difference(&reference) < 1e-9);
    }

    #[test]
    fn unknown_features_are_unsupported() {
        let text = DISC.replace(
            r#""type": "ExtrudeFeature", "entity""#,
            r#""type": "FilletFeature", "entity""#,
        );
        assert!(matches!(read("t", &text), Err(ReadError::Unsupported(_))));
        assert!(matches!(read("t", "{}"), Err(ReadError::Malformed(_))));
    }

    #[test]
    fn arc_direction_follows_its_angles() {
        // Quarter arc from (1, 0) to (0, 1) about the origin, written with its
        // end points in both orders.
        let make = |s: (f64, f64), e: (f64, f64)| {
            serde_json::json!({"type": "Arc3D",
                "center_point": {"x": 0.0, "y": 0.0, "z": 0.0}, "radius": 0.001,
                "start_point": {"x": s.0, "y": s.1, "z": 0.0}, "end_point": {"x": e.0, "y": e.1, "z": 0.0},
                "start_angle": 0.0, "end_angle": std::f64::consts::FRAC_PI_2,
                "reference_vector": {"x": 1.0, "y": 0.0, "z": 0.0},
                "normal": {"x": 0.0, "y": 0.0, "z": -1.0}})
        };
        let forward = curve(&make((0.001, 0.0), (0.0, 0.001))).unwrap();
        let backward = curve(&make((0.0, 0.001), (0.001, 0.0))).unwrap();
        assert!(matches!(forward, Segment::Arc { ccw: true, .. }));
        assert!(matches!(backward, Segment::Arc { ccw: false, .. }));
        assert!((forward.sweep() - std::f64::consts::FRAC_PI_2).abs() < 1e-12);
        assert!((backward.sweep() - std::f64::consts::FRAC_PI_2).abs() < 1e-12);
    }
}
