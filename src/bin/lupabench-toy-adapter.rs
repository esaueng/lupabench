//! A toy adapter that speaks `lupabench/1` with no B-rep kernel, for the
//! harness's own tests: it replays only a single `new` extrusion of one
//! convex polygon with no holes, in closed form. Everything else is
//! `unsupported`. Setting `LUPABENCH_TOY_SKEW` lengthens every prism by that
//! many millimetres (a wrong answer on purpose); `LUPABENCH_TOY_CRASH`
//! makes every replay exit abnormally.
//!
//! In a job it moves the end of its prism up or down, and nothing else. An edit
//! called `slow` takes three seconds. The file that it writes is no STEP file, and
//! only another toy can read it. `LUPABENCH_TOY_JOB` names its bad habits: `none`
//! knows no jobs, `unsaved` writes no files, `deaf` cannot be cancelled, `stubborn`
//! says it can and goes on, `careless` spoils its part when it does not do an edit,
//! `yes` does what is impossible, `lost` says that it did and has no part then, `no` refuses every edit,
//! `guarded` lets its adapter refuse, `silent` does not say who did, `chatty` answers twice,
//! `crash` ends in an edit,
//! `blind`, `mute`, `dazed` and `faint` no longer show their part once they have refused an edit,
//! `restless` spoils its part when it saves it, `uneasy` does so by less than a millionth,
//! `worn` writes a file that is a bit off. With `quits`, `hangs` and `floods` it ends, takes
//! for ever or says far too much when it is asked for a finer mesh: with `soon` only once it has
//! edited its part, and with `late` only once it has saved it after that. `keeps` gives
//! the finer mesh of its part from then on. `hasty` does each edit twice, `dizzy` turns the part
//! round with it, and `shaky` shows a corner that is a billionth of a millimetre off.

use std::collections::BTreeMap;
use std::path::Path;
use std::process::ExitCode;
use std::sync::Arc;
use std::sync::atomic::{AtomicBool, Ordering};
use std::time::{Duration, Instant};

use lupabench::geom::{Aabb, cross, dot};
use lupabench::history::{FaceSelector, Feature, History, Operation, Segment, history_bounds};
use lupabench::mesh::Mesh;
use lupabench::protocol::{
    Body, Envelope, JOB, Options, PROTOCOL, Refuser, Request, Response, respond, serve,
};

fn unsupported(feature: &str) -> Response {
    Response::Unsupported {
        feature: feature.to_owned(),
        reason: "the toy adapter replays one convex polygon prism".to_owned(),
    }
}

#[allow(clippy::cast_possible_truncation)]
fn replay(history: &History, mesh: bool) -> Response {
    let [
        Feature::Extrude {
            profiles,
            operation: Operation::New,
            from,
            to,
            ..
        },
    ] = history.features.as_slice()
    else {
        return unsupported("history");
    };
    let [placed] = profiles.as_slice() else {
        return unsupported("profiles");
    };
    if !placed.profile.holes.is_empty() {
        return unsupported("holes");
    }
    let mut polygon = Vec::new();
    for segment in &placed.profile.outer.segments {
        match segment {
            Segment::Line { start, .. } => polygon.push(*start),
            _ => return unsupported("curves"),
        }
    }
    let skew: f64 = std::env::var("LUPABENCH_TOY_SKEW")
        .ok()
        .and_then(|s| s.parse().ok())
        .unwrap_or(0.0);
    let (from, to) = (*from, *to + skew);
    let n = polygon.len();
    let frame = &placed.frame;
    let mut area2 = 0.0;
    let mut perimeter = 0.0;
    for i in 0..n {
        let (a, b) = (polygon[i], polygon[(i + 1) % n]);
        area2 += a[0].mul_add(b[1], -(b[0] * a[1]));
        perimeter += (b[0] - a[0]).hypot(b[1] - a[1]);
    }
    let base = area2 / 2.0;
    let h = to - from;
    let mut positions = Vec::with_capacity(n * 6);
    for level in [from, to] {
        for p in &polygon {
            positions.extend_from_slice(&frame.to_world(*p, level));
        }
    }
    let mut bbox = Aabb::empty();
    for p in positions.as_chunks::<3>().0 {
        bbox.include([p[0], p[1], p[2]]);
    }
    let mut indices = Vec::new();
    let n32 = n as u32;
    for i in 1..n32 - 1 {
        indices.extend_from_slice(&[0, i + 1, i]);
        indices.extend_from_slice(&[n32, n32 + i, n32 + i + 1]);
    }
    for i in 0..n32 {
        let j = (i + 1) % n32;
        indices.extend_from_slice(&[i, j, n32 + j, i, n32 + j, n32 + i]);
    }
    // Check the frame is right-handed so the mesh faces out.
    let handed = dot(cross(frame.x, frame.y), frame.z) > 0.0;
    let body = Body {
        volume: base * h,
        area: 2.0f64.mul_add(base, perimeter * h),
        bbox,
        faces: n + 2,
        edges: 3 * n,
        vertices: 2 * n,
        face_kinds: std::iter::once(("plane".to_owned(), n + 2)).collect::<BTreeMap<_, _>>(),
        valid: handed && history_bounds(history).is_some(),
        invalid_reason: (!handed).then(|| "left-handed frame".to_owned()),
        mesh: mesh.then_some(Mesh { positions, indices }),
        ms: Some(0.0),
    };
    Response::Ok { body }
}

/// Whether it has this bad habit.
fn habit(name: &str) -> bool {
    std::env::var("LUPABENCH_TOY_JOB").is_ok_and(|habits| habits.split(',').any(|h| h == name))
}

/// What it says instead of showing its part, if it has one of these habits.
fn hidden() -> Option<Response> {
    let reason = "it cannot find its part".to_owned();
    if habit("blind") {
        return Some(refused("measure", reason, Refuser::Kernel));
    }
    if habit("mute") {
        return Some(unsupported("measure"));
    }
    if habit("faint") {
        eprintln!("toy adapter: crashing on purpose");
        std::process::exit(101);
    }
    habit("dazed").then_some(Response::Error { reason })
}

/// Make a prism longer by this share.
fn stretch(part: &mut History, share: f64) {
    if let [Feature::Extrude { from, to, .. }] = part.features.as_mut_slice() {
        *to = share.mul_add(*to - *from, *to);
    }
}

/// The same surface with four triangles in place of each.
fn halved(mesh: &Mesh) -> Mesh {
    let mut halved = Mesh {
        positions: mesh.positions.clone(),
        indices: Vec::new(),
    };
    let mut middles = BTreeMap::new();
    for &[a, b, c] in mesh.indices.as_chunks::<3>().0 {
        let [ab, bc, ca] = [(a, b), (b, c), (c, a)].map(|(from, to)| {
            *middles
                .entry((from.min(to), from.max(to)))
                .or_insert_with(|| {
                    let count = halved.positions.len();
                    for i in 0..3 {
                        let end = |vertex: u32| mesh.positions[3 * vertex as usize + i];
                        halved.positions.push(f64::midpoint(end(from), end(to)));
                    }
                    u32::try_from(count / 3).expect("a small mesh")
                })
        });
        halved
            .indices
            .extend([a, ab, ca, ab, b, bc, ca, bc, c, ab, bc, ca]);
    }
    halved
}

fn refused(stage: &str, reason: String, by: Refuser) -> Response {
    Response::Refused {
        stage: stage.to_owned(),
        reason,
        by: Some(by),
    }
}

/// The history in a file that another toy has written.
fn read(files: &[impl AsRef<Path>]) -> Result<History, Box<Response>> {
    let refused = |why: String| Box::new(refused("import", why, Refuser::Kernel));
    let [file] = files else {
        return Err(refused("not one file".to_owned()));
    };
    let bytes = std::fs::read(file).map_err(|e| refused(e.to_string()))?;
    serde_json::from_slice(&bytes).map_err(|_| Box::new(unsupported("reference")))
}

/// The part of a job.
#[derive(Default)]
struct Job {
    part: Option<History>,
    /// Whether it has refused an edit.
    refused: bool,
    /// The coarsest mesh that was asked for, and whether a finer one was.
    coarsest: f64,
    finer: bool,
    /// One once it has edited its part, and two once it has saved it after that.
    stage: u8,
}

impl Job {
    /// Move the end of the prism, by all the features or not at all.
    fn edit(&mut self, features: &[Feature], given_up: &AtomicBool) -> Response {
        let Some(part) = &mut self.part else {
            return Response::Error {
                reason: "there is no part".to_owned(),
            };
        };
        let [
            Feature::Extrude {
                profiles, from, to, ..
            },
        ] = part.features.as_mut_slice()
        else {
            return unsupported("history");
        };
        if habit("crash") {
            eprintln!("toy adapter: crashing on purpose");
            std::process::exit(101);
        }
        let refuse = |reason: &str| Response::Refused {
            stage: "move_faces".to_owned(),
            reason: reason.to_owned(),
            by: match () {
                () if habit("silent") => None,
                () if habit("guarded") => Some(Refuser::Adapter),
                () => Some(Refuser::Kernel),
            },
        };
        if habit("no") {
            return refuse("it does nothing");
        }
        let up = profiles[0].frame.z;
        let mut end = *to;
        for feature in features {
            let Feature::MoveFaces { name, faces, by } = feature else {
                return unsupported("another edit");
            };
            let [FaceSelector::Extreme { direction }] = faces.as_slice() else {
                return unsupported("faces");
            };
            if dot(*direction, up) < 0.99 {
                return unsupported("faces");
            }
            let started = Instant::now();
            while name == "slow" && started.elapsed() < Duration::from_secs(3) {
                // There is nothing to sleep with in WebAssembly.
                if !cfg!(target_family = "wasm") {
                    std::thread::sleep(Duration::from_millis(5));
                }
                if given_up.load(Ordering::Relaxed) && !habit("stubborn") {
                    if habit("careless") {
                        *to = end;
                    }
                    return Response::Cancelled;
                }
            }
            end += dot(*by, up);
            if habit("hasty") {
                end += dot(*by, up);
            }
            if end <= *from {
                if habit("yes") {
                    end = *from + 1.0;
                    continue;
                }
                if habit("careless") {
                    *to = 0.99f64.mul_add(*to, 0.01 * *from);
                }
                if habit("lost") {
                    self.part = None;
                    return Response::Done { ms: None };
                }
                return refuse("nothing would be left");
            }
        }
        *to = end;
        if habit("dizzy") {
            for segment in &mut profiles[0].profile.outer.segments {
                if let Segment::Line { start, end } = segment {
                    (*start, *end) = (start.map(|x| -x), end.map(|x| -x));
                }
            }
        }
        self.stage = self.stage.max(1);
        Response::Done { ms: Some(0.0) }
    }

    fn open(&mut self, part: History) -> Response {
        // What it cannot replay it cannot open.
        match replay(&part, false) {
            // Whoever opens a second part may still show the first one.
            Response::Ok { .. } if habit("stale") && self.part.is_some() => {
                Response::Done { ms: Some(0.0) }
            }
            Response::Ok { .. } => {
                self.part = Some(part);
                Response::Done { ms: Some(0.0) }
            }
            other => other,
        }
    }

    /// Show the part. It is flat, so nobody would ask for a finer mesh. With a volume that is
    /// not quite that of the mesh they do.
    fn show(&mut self, options: Options, response: Response) -> Response {
        let finer = options.deflection < self.coarsest / 3.0;
        let waits = habit("soon") && self.stage == 0 || habit("late") && self.stage < 2;
        self.coarsest = self.coarsest.max(options.deflection);
        self.finer |= finer;
        let finer = finer && !waits;
        if finer && habit("quits") {
            eprintln!("toy adapter: no room for a finer mesh");
            std::process::exit(101);
        }
        if finer && habit("hangs") {
            std::thread::sleep(Duration::from_secs(60));
        }
        if finer && habit("floods") {
            let reason = "a triangle ".repeat(200_000);
            return refused("measure", reason, Refuser::Kernel);
        }
        match response {
            Response::Ok { mut body } if ["quits", "hangs", "floods"].into_iter().any(habit) => {
                body.volume *= 1.0 + 1e-8;
                if let Some(mesh) = &mut body.mesh {
                    if self.finer && habit("keeps") {
                        *mesh = halved(mesh);
                    }
                    if habit("shaky") {
                        mesh.positions[0] += 1e-9;
                    }
                }
                Response::Ok { body }
            }
            other => other,
        }
    }

    fn answer(&mut self, request: Request, given_up: &AtomicBool) -> Response {
        let measured = |part: &History, options: Options| {
            if std::env::var_os("LUPABENCH_TOY_CRASH").is_some() {
                eprintln!("toy adapter: crashing on purpose");
                std::process::exit(101);
            }
            replay(part, options.mesh)
        };
        match request {
            Request::Hello => {
                let more = [("export", "unsaved"), ("cancel", "deaf")];
                let more = more.iter().filter(|(_, without)| !habit(without));
                let jobs = JOB.into_iter().chain(more.map(|(request, _)| *request));
                // In WebAssembly nothing can be cancelled, because there is one thread.
                let deaf = |request: &str| cfg!(target_family = "wasm") && request == "cancel";
                Response::Hello {
                    kernel: "toy".to_owned(),
                    version: env!("CARGO_PKG_VERSION").to_owned(),
                    capabilities: vec!["extrude".to_owned()],
                    jobs: jobs
                        .filter(|request| !habit("none") && !deaf(request))
                        .map(str::to_owned)
                        .collect(),
                }
            }
            Request::Replay {
                history, options, ..
            } => measured(&history, options),
            Request::Reference { files, options, .. } => match read(&files) {
                Ok(part) => measured(&part, options),
                Err(refusal) => *refusal,
            },
            Request::Open { history, files, .. } => {
                match history.map_or_else(|| read(&files), Ok) {
                    Ok(part) => self.open(part),
                    Err(refusal) => *refusal,
                }
            }
            Request::Edit { history } => {
                let response = self.edit(&history.features, given_up);
                self.refused |= matches!(response, Response::Refused { .. });
                response
            }
            Request::Measure { .. }
                if self.refused
                    && let Some(response) = hidden() =>
            {
                response
            }
            Request::Measure { options } => {
                let response = self.part.as_ref().map_or_else(
                    || refused("measure", "there is no part".to_owned(), Refuser::Kernel),
                    |part| measured(part, options),
                );
                self.show(options, response)
            }
            Request::Export { file } => {
                if self.stage == 1 {
                    self.stage = 2;
                }
                let mut copy = self.part.clone();
                if let (Some(copy), true) = (&mut copy, habit("worn")) {
                    stretch(copy, 5e-5);
                }
                for (name, share) in [("restless", 0.3), ("uneasy", 8e-7)] {
                    if let (Some(part), true) = (&mut self.part, habit(name)) {
                        stretch(part, share);
                    }
                }
                let written = serde_json::to_vec(&copy).map_err(std::io::Error::other);
                match written.and_then(|text| std::fs::write(file, text)) {
                    Ok(()) => Response::Done { ms: Some(0.0) },
                    Err(e) => refused("export", e.to_string(), Refuser::Adapter),
                }
            }
            Request::Cancel => unsupported("cancel"),
        }
    }
}

fn main() -> ExitCode {
    let mut job = Job::default();
    let served = serve(
        || Arc::new(AtomicBool::new(false)),
        |given_up| given_up.store(true, Ordering::Relaxed),
        |line, given_up| {
            let response = match serde_json::from_str::<Envelope>(line) {
                Err(e) => Response::Error {
                    reason: format!("bad request: {e}"),
                },
                Ok(envelope) if envelope.protocol != PROTOCOL => Response::Error {
                    reason: format!("protocol {} is not {PROTOCOL}", envelope.protocol),
                },
                Ok(envelope) => job.answer(envelope.request, given_up),
            };
            if habit("chatty") && line.contains(r#""op":"edit""#) {
                let _ = respond(&response);
            }
            response
        },
    );
    if served.is_err() {
        return ExitCode::from(2);
    }
    ExitCode::SUCCESS
}
