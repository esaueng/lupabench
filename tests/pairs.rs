//! Parts before and after an edit, through the judge with no kernel. Volume,
//! area and random probes can miss a small edit that was skipped or done in the
//! wrong place. The case's own test points must not.
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::collections::BTreeMap;
use std::path::Path;

use lupabench::geom::{Aabb, P3};
use lupabench::judge::{Analytic, Grade, Reference, Tolerances, Verdict, judge};
use lupabench::mesh::{Indexed, Mesh};
use lupabench::protocol::Body;
use serde::Deserialize;

/// An operation and two opposite corners.
#[derive(Debug, Clone, Deserialize)]
struct Block(String, P3, P3);

#[derive(Deserialize)]
struct Pair {
    name: String,
    before: Vec<Block>,
    after: Vec<Block>,
    clearance: f64,
    shells: usize,
    points: Vec<(P3, bool)>,
    wrong: BTreeMap<String, Vec<Block>>,
}

fn pairs() -> Vec<Pair> {
    #[derive(Deserialize)]
    struct Fixture {
        pairs: Vec<Pair>,
    }
    let path = Path::new(env!("CARGO_MANIFEST_DIR")).join("fixtures/pairs.json");
    let fixture: Fixture = serde_json::from_str(&std::fs::read_to_string(path).unwrap()).unwrap();
    fixture.pairs
}

/// Build the blocks exactly: cut space along every block's sides, decide each
/// cell by its centre, and keep the walls between material and none.
fn build(blocks: &[Block]) -> Body {
    let cuts: [Vec<f64>; 3] = std::array::from_fn(|k| {
        let mut at: Vec<f64> = blocks.iter().flat_map(|b| [b.1[k], b.2[k]]).collect();
        at.sort_by(f64::total_cmp);
        at.dedup();
        at
    });
    let count: [usize; 3] = std::array::from_fn(|k| cuts[k].len() - 1);
    let solid = |cell: [Option<usize>; 3]| {
        let [Some(i), Some(j), Some(l)] = cell else {
            return false;
        };
        let cell = [i, j, l];
        if (0..3).any(|k| cell[k] >= count[k]) {
            return false;
        }
        let centre: P3 = std::array::from_fn(|k| cuts[k][cell[k]].midpoint(cuts[k][cell[k] + 1]));
        blocks.iter().fold(false, |full, Block(op, lo, hi)| {
            let within = (0..3).all(|k| lo[k] < centre[k] && centre[k] < hi[k]);
            match op.as_str() {
                "new" | "join" => full || within,
                "cut" => full && !within,
                other => panic!("unknown operation {other}"),
            }
        })
    };
    let mut mesh = Mesh::default();
    let (mut volume, mut area) = (0.0, 0.0);
    let mut bbox = Aabb::empty();
    for i in 0..count[0] {
        for j in 0..count[1] {
            for l in 0..count[2] {
                let cell = [i, j, l];
                if !solid(cell.map(Some)) {
                    continue;
                }
                let lo: P3 = std::array::from_fn(|k| cuts[k][cell[k]]);
                let hi: P3 = std::array::from_fn(|k| cuts[k][cell[k] + 1]);
                let size: P3 = std::array::from_fn(|k| hi[k] - lo[k]);
                volume = (size[0] * size[1]).mul_add(size[2], volume);
                bbox.include(lo);
                bbox.include(hi);
                for k in 0..3 {
                    for up in [false, true] {
                        let mut next = cell.map(Some);
                        next[k] = if up {
                            Some(cell[k] + 1)
                        } else {
                            cell[k].checked_sub(1)
                        };
                        if solid(next) {
                            continue;
                        }
                        let (u, v) = ((k + 1) % 3, (k + 2) % 3);
                        area = size[u].mul_add(size[v], area);
                        let first = u32::try_from(mesh.positions.len() / 3).unwrap();
                        for (a, b) in [(false, false), (true, false), (true, true), (false, true)] {
                            let mut p = lo;
                            p[k] = if up { hi[k] } else { lo[k] };
                            p[u] = if a { hi[u] } else { lo[u] };
                            p[v] = if b { hi[v] } else { lo[v] };
                            mesh.positions.extend(p);
                        }
                        let quad = if up {
                            [0, 1, 2, 0, 2, 3]
                        } else {
                            [0, 2, 1, 0, 3, 2]
                        };
                        mesh.indices.extend(quad.map(|n| first + n));
                    }
                }
            }
        }
    }
    assert_eq!(mesh.defective_edges(), 0);
    assert!((mesh.signed_volume() - volume).abs() < 1e-9 * volume);
    Body {
        volume,
        area,
        bbox,
        // The same for every part, so that only the shape can differ.
        faces: 6,
        edges: 12,
        vertices: 8,
        face_kinds: std::iter::once(("plane".to_owned(), 6)).collect(),
        valid: true,
        invalid_reason: None,
        mesh: Some(mesh),
        ms: None,
    }
}

struct Case {
    plain: Reference,
    pointed: Reference,
    deflection: f64,
}

impl Case {
    fn new(pair: &Pair) -> Self {
        let body = build(&pair.after);
        let design = Analytic {
            bbox: body.bbox,
            volume: body.volume,
            area: body.area,
            witnesses: pair.points.clone(),
            clearance: Some(pair.clearance),
            shells: Some(pair.shells),
        };
        assert!(design.clearance_is_usable());
        Self {
            deflection: design.deflection(&Tolerances::default()),
            plain: Reference::Brep(Box::new(body.clone())),
            pointed: Reference::Designed(Box::new(body), Box::new(design)),
        }
    }

    /// The grade with the points, after checking that they moved no verdict.
    fn grade(&self, result: &Body, seed: u64) -> Grade {
        let tol = Tolerances::default();
        let with = judge(result, &self.pointed, &tol, self.deflection, seed);
        let without = judge(result, &self.plain, &tol, self.deflection, seed);
        assert_eq!((with.0, &with.1), (without.0, &without.1));
        with.2.unwrap()
    }
}

#[test]
fn every_point_is_clear_of_the_surface() {
    for pair in pairs() {
        let after = build(&pair.after);
        let mesh = Indexed::new(after.mesh.as_ref().unwrap());
        for &(point, solid) in &pair.points {
            let clear = mesh.distance(point);
            assert!(clear > pair.clearance - 1e-9, "{}: {point:?}", pair.name);
            // A ray may graze an edge, which decides nothing.
            assert_ne!(mesh.inside(point), Some(!solid), "{}: {point:?}", pair.name);
        }
    }
}

#[test]
fn the_right_part_is_right_and_every_mistake_is_wrong() {
    for pair in pairs() {
        let case = Case::new(&pair);
        for seed in 0..2 {
            let grade = |blocks: &[Block]| case.grade(&build(blocks), seed);
            assert_eq!(grade(&pair.after), Grade::Right, "{}", pair.name);
            assert_eq!(grade(&pair.before), Grade::Wrong, "{} skipped", pair.name);
            for (mistake, blocks) in &pair.wrong {
                assert_eq!(grade(blocks), Grade::Wrong, "{} {mistake}", pair.name);
            }
        }
    }
}

#[test]
fn without_its_points_a_skipped_edit_passes() {
    // Why the points are needed. Nothing else in the judge sees this one.
    let pairs = pairs();
    let pair = pairs.iter().find(|p| p.name == "move-a-hole").unwrap();
    let case = Case::new(pair);
    let before = build(&pair.before);
    for seed in 0..50 {
        let out = judge(
            &before,
            &case.plain,
            &Tolerances::default(),
            case.deflection,
            seed,
        );
        assert!(out.0.reproduced(), "{out:?}");
        assert_ne!(out.2, Some(Grade::Wrong));
        assert_eq!(case.grade(&before, seed), Grade::Wrong);
    }
}

#[test]
fn a_grade_ignores_how_faces_are_split_and_who_vouches_for_the_part() {
    let pairs = pairs();
    let case = Case::new(&pairs[0]);
    let run = |change: &dyn Fn(&mut Body)| {
        let mut body = build(&pairs[0].after);
        change(&mut body);
        let tol = Tolerances::default();
        let out = judge(&body, &case.pointed, &tol, case.deflection, 1);
        (out.0, out.2.unwrap())
    };
    // A split face makes the verdict loose. The shape is still right.
    assert_eq!(run(&|b| b.faces += 1), (Verdict::MatchLoose, Grade::Right));
    let volume = |factor: f64| run(&|b| b.volume *= factor);
    assert_eq!(volume(1.0 + 5e-7), (Verdict::Match, Grade::Right));
    assert_eq!(volume(1.0 + 2e-6), (Verdict::MatchLoose, Grade::Close));
    assert_eq!(volume(1.0 + 9e-4), (Verdict::MatchLoose, Grade::Close));
    assert_eq!(volume(1.0 + 1.1e-3), (Verdict::Mismatch, Grade::Wrong));
    // The kernel calls it invalid, whatever its shape is.
    assert_eq!(
        run(&|b| b.valid = false),
        (Verdict::Mismatch, Grade::Invalid)
    );
    // An open mesh is not evidence of a part.
    let open = |valid: bool| {
        run(&|b| {
            b.valid = valid;
            b.mesh.as_mut().unwrap().indices.truncate(3);
        })
    };
    assert_eq!(open(true), (Verdict::Mismatch, Grade::Wrong));
    assert_eq!(open(false), (Verdict::Mismatch, Grade::Invalid));
    // A box says nothing about the shape inside it.
    let after = build(&pairs[0].after);
    let boxed = Reference::Box(after.bbox);
    let out = judge(&after, &boxed, &Tolerances::default(), case.deflection, 1);
    assert_eq!((out.0, out.2), (Verdict::Match, None));
}

#[test]
fn a_loose_piece_too_small_for_every_other_check_is_wrong() {
    let tol = Tolerances::default();
    let block = |op: &str, low: f64, high: f64| Block(op.to_owned(), [low; 3], [high; 3]);
    // A hollow box has two closed surfaces. The loose cube in it is a third.
    let after = vec![block("new", 0.0, 100.0), block("cut", 10.0, 90.0)];
    let with = |side: f64| {
        let mut blocks = after.clone();
        blocks.push(block("join", 50.0, 50.0 + side));
        build(&blocks)
    };
    let right = build(&after);
    let design = |shells| Analytic {
        bbox: right.bbox,
        volume: right.volume,
        area: right.area,
        witnesses: vec![([5.0; 3], true), ([30.0; 3], false)],
        clearance: None,
        shells,
    };
    let run = |body: &Body, reference: &Reference| {
        let (verdict, cause, grade, comparison) = judge(body, reference, &tol, 0.1, 1);
        (verdict, cause, grade.unwrap(), comparison.shells)
    };
    let designed = |shells| Reference::Designed(Box::new(right.clone()), Box::new(design(shells)));
    let formula = |shells| Reference::Analytic(design(shells));
    for reference in [designed(Some(2)), formula(Some(2))] {
        let same = (Verdict::Match, None, Grade::Right, None);
        assert_eq!(run(&right, &reference), same);
        // One this small holds less than the strict limit on the volume.
        assert_eq!(run(&with(0.1), &reference), same);
    }
    let piece = with(2.0);
    let (verdict, cause, grade, _) = run(&piece, &designed(None));
    assert_eq!((verdict, grade), (Verdict::MatchLoose, Grade::Close));
    // Beside a reference part the count changes the grade and not the verdict.
    let wrong = (verdict, cause.clone(), Grade::Wrong, Some(3));
    assert_eq!(run(&piece, &designed(Some(2))), wrong);
    assert_eq!(run(&piece, &formula(None)), (verdict, cause, grade, None));
    let cause = Some("closed surfaces: 3".to_owned());
    let wrong = (Verdict::Mismatch, cause, Grade::Wrong, Some(3));
    assert_eq!(run(&piece, &formula(Some(2))), wrong);
}

#[test]
fn a_void_of_the_design_counts_however_small_it_is() {
    let tol = Tolerances::default();
    let block = |op: &str, low: f64, high: f64| Block(op.to_owned(), [low; 3], [high; 3]);
    let solid = block("new", 0.0, 100.0);
    // An eighth of the strict limit on the volume.
    let right = build(&[solid.clone(), block("cut", 50.0, 50.5)]);
    let filled = build(&[solid]);
    let design = Analytic {
        bbox: right.bbox,
        volume: right.volume,
        area: right.area,
        witnesses: vec![([5.0; 3], true)],
        clearance: None,
        shells: Some(2),
    };
    let formula = Reference::Analytic(design.clone());
    let designed = Reference::Designed(Box::new(right.clone()), Box::new(design));
    for reference in [&formula, &designed] {
        let out = judge(&right, reference, &tol, 0.1, 1);
        assert_eq!((out.0, out.2), (Verdict::Match, Some(Grade::Right)));
        let out = judge(&filled, reference, &tol, 0.1, 1);
        assert_eq!((out.2, out.3.shells), (Some(Grade::Wrong), Some(1)));
    }
}

/// A 100 x 100 x 10 mm plate with a 10 mm hole at (`x`, 0), exact but for a mesh
/// that gives the hole `sides` flat sides. `sides` is a multiple of four, so that
/// the corners of the plate are among its directions from the centre.
fn drilled(x: f64, sides: u32) -> Body {
    use std::f64::consts::{FRAC_PI_4, PI, TAU};
    let mut mesh = Mesh::default();
    for i in 0..sides {
        let (sin, cos) = (FRAC_PI_4 + TAU * f64::from(i) / f64::from(sides)).sin_cos();
        let edge = 50.0 / sin.abs().max(cos.abs());
        for (px, py) in [
            (edge * cos, edge * sin),
            (5.0f64.mul_add(cos, x), 5.0 * sin),
        ] {
            mesh.positions.extend([px, py, 0.0, px, py, 10.0]);
        }
    }
    // Per direction: outer bottom, outer top, inner bottom, inner top.
    for i in 0..sides {
        let (a, b) = (4 * i, 4 * ((i + 1) % sides));
        for [p, q, r, s] in [
            [a, b, b + 1, a + 1],
            [b + 2, a + 2, a + 3, b + 3],
            [a + 1, b + 1, b + 3, a + 3],
            [b, a, a + 2, b + 2],
        ] {
            mesh.indices.extend([p, q, r, p, r, s]);
        }
    }
    assert_eq!(mesh.defective_edges(), 0);
    let flat = 25.0f64.mul_add(-PI, 1e4);
    let volume = 10.0 * flat;
    assert!((mesh.signed_volume() - volume).abs() < 1e-3 * volume);
    Body {
        volume,
        area: 100.0f64.mul_add(PI, 2.0f64.mul_add(flat, 4000.0)),
        bbox: Aabb {
            min: [-50.0, -50.0, 0.0],
            max: [50.0, 50.0, 10.0],
        },
        faces: 7,
        edges: 15,
        vertices: 10,
        face_kinds: [("cylinder".to_owned(), 1), ("plane".to_owned(), 6)].into(),
        valid: true,
        invalid_reason: None,
        mesh: Some(mesh),
        ms: None,
    }
}

#[test]
fn a_point_that_a_coarse_mesh_cannot_settle_is_no_mistake() {
    let (tol, deflection) = (Tolerances::default(), 0.2);
    // In the hole: 0.3 mm from its wall where a 12-sided mesh is 0.17 mm off,
    // and at its centre.
    let near = [
        4.7 * 60f64.to_radians().cos(),
        4.7 * 60f64.to_radians().sin(),
        5.0,
    ];
    let points = vec![(near, false), ([0.0, 0.0, 5.0], false)];
    let fine = drilled(0.0, 64);
    let design = Analytic {
        bbox: fine.bbox,
        volume: fine.volume,
        area: fine.area,
        witnesses: points,
        clearance: None,
        shells: Some(1),
    };
    let reference = Reference::Designed(Box::new(fine.clone()), Box::new(design.clone()));
    let run = |body: &Body| {
        let (verdict, _, grade, comparison) = judge(body, &reference, &tol, deflection, 1);
        let points = comparison.test_points.unwrap();
        (verdict, grade.unwrap(), points.missed, points.undecided)
    };
    let right = |undecided| (Verdict::Match, Grade::Right, vec![], undecided);
    assert_eq!(run(&fine), right(vec![]));
    // The same part, as far as a mesh this coarse can tell.
    assert_eq!(run(&drilled(0.0, 12)), right(vec![0]));
    // A hole that puts its wall next to the centre is a mistake, near or not.
    for (x, missed) in [(4.9, vec![1]), (-1.0, vec![0]), (-4.9, vec![0, 1])] {
        let out = run(&drilled(x, 12));
        assert_eq!((out.1, &out.2), (Grade::Wrong, &missed), "{x}: {out:?}");
    }
    // A closed form has no second mesh, so its points must be clearly right.
    let formula = Reference::Analytic(design);
    let out = judge(&drilled(0.0, 12), &formula, &tol, deflection, 1);
    assert_eq!(out.1.as_deref(), Some("material witness: 0"));
    assert_eq!((out.0, out.2), (Verdict::Mismatch, Some(Grade::Wrong)));
}
