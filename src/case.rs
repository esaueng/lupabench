//! One case end to end: read the dataset file, settle the reference, check
//! the history can build it, replay it through the adapter, judge.

use std::path::PathBuf;
use std::time::{Duration, Instant};

use serde::{Deserialize, Serialize};

use crate::corpus::{CaseFile, abc_step_files, fnv1a};
use crate::deepcad::{self, Case, ReadError};
use crate::geom::Aabb;
use crate::history::{History, history_bounds};
use crate::judge::{
    Judged, Reference, Tolerances, Verdict, check_reference, consistency, deflection,
    judge_measured, thickness,
};
use crate::ledger::{Measured, Row};
use crate::measure::{Own, Reading, look};
use crate::protocol::{Adapter, Body, Failure, Options, Request, Response};

/// The neutral case-file format tag.
pub const CASE_FORMAT: &str = "lupabench.case/1";

/// A case in the neutral format: a history and, optionally, the box the
/// reference kernel reported. Any converter can write these.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct CaseDoc {
    /// [`CASE_FORMAT`].
    pub format: String,
    /// The history.
    pub history: History,
    /// The reference kernel's box of the final part, mm.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reference_box: Option<Aabb>,
}

/// Read a case file: the neutral format, else DeepCAD JSON.
///
/// # Errors
///
/// As [`deepcad::read`].
pub fn load(id: &str, text: &str) -> Result<Case, ReadError> {
    let value: serde_json::Value =
        serde_json::from_str(text).map_err(|e| ReadError::Malformed(format!("not JSON: {e}")))?;
    if value.get("format").and_then(serde_json::Value::as_str) == Some(CASE_FORMAT) {
        // The tag first: a later version may hold features this one cannot read.
        if let Some(format) = value.pointer("/history/format").and_then(|f| f.as_str())
            && !History::known(format)
        {
            return Err(ReadError::Unsupported(format!("history format {format}")));
        }
        let doc: CaseDoc = serde_json::from_value(value)
            .map_err(|e| ReadError::Malformed(format!("bad case: {e}")))?;
        doc.history
            .check()
            .map_err(|e| ReadError::Malformed(format!("bad history: {e}")))?;
        return Ok(Case {
            history: doc.history,
            reference_box: doc.reference_box,
        });
    }
    deepcad::read(id, text)
}

/// How cases are evaluated.
#[derive(Debug, Clone)]
pub struct Config {
    /// The kernel under test.
    pub adapter: Adapter,
    /// What it called itself when the run began, if it was asked. A job that it does not even
    /// greet may start from a file of its own.
    pub kernel: Option<String>,
    /// The reference reader for STEP references (by default the kernel
    /// under test, which the ledger then marks as self-read).
    pub reference_adapter: Option<Adapter>,
    /// ABC STEP directory; without it the reference is Onshape's box.
    pub abc: Option<PathBuf>,
    /// Judge tolerances.
    pub tolerances: Tolerances,
    /// Budget per adapter request.
    pub timeout: Duration,
}

/// The read case, kept for repro bundles.
#[derive(Debug, Clone)]
pub struct Evaluated {
    /// The ledger row.
    pub row: Row,
    /// The converted history, when the file converted.
    pub history: Option<History>,
    /// The requests sent: that of the replay, or all of a job.
    pub requests: Vec<Request>,
}

pub(crate) fn row(id: &str, verdict: Verdict, cause: Option<String>, started: Instant) -> Row {
    Row {
        id: id.to_owned(),
        verdict,
        cause,
        grade: None,
        fault: None,
        refused_by: None,
        must_refuse: None,
        reason: None,
        reference: None,
        comparison: None,
        result: None,
        steps: Vec::new(),
        planned: None,
        start_file: None,
        features: 0,
        ms: started.elapsed().as_secs_f64() * 1000.0,
    }
}

fn failure_row(id: &str, failure: &Failure, started: Instant) -> Row {
    match failure {
        Failure::Timeout(budget) => row(
            id,
            Verdict::Timeout,
            Some(format!("timeout after {} ms", budget.as_millis())),
            started,
        ),
        Failure::Crash(detail) => {
            let mut r = row(
                id,
                Verdict::Crash,
                Some("adapter crashed".to_owned()),
                started,
            );
            r.reason = Some(crate::ledger::short(detail));
            r
        }
        // Nobody knows what the kernel would have done.
        Failure::Lost(detail) => {
            let cause = Some("part lost in a finer mesh".to_owned());
            let mut r = row(id, Verdict::ReferenceInvalid, cause, started);
            r.reason = Some(crate::ledger::short(detail));
            r
        }
        Failure::Protocol(detail) => {
            let mut r = row(
                id,
                Verdict::Crash,
                Some("protocol error".to_owned()),
                started,
            );
            r.reason = Some(crate::ledger::short(detail));
            r
        }
    }
}

/// Evaluate one case.
#[must_use]
#[allow(clippy::too_many_lines)]
pub fn evaluate(file: &CaseFile, config: &Config) -> Evaluated {
    let started = Instant::now();
    let id = file.id.as_str();
    let done = |row: Row| Evaluated {
        row,
        history: None,
        requests: Vec::new(),
    };
    let text = match std::fs::read_to_string(&file.path) {
        Ok(text) => text,
        Err(e) => {
            return done(row(
                id,
                Verdict::ReferenceInvalid,
                Some(format!("unreadable case file: {e}")),
                started,
            ));
        }
    };
    let case = match load(id, &text) {
        Ok(case) => case,
        Err(ReadError::Unsupported(what)) => {
            return done(row(
                id,
                Verdict::UnsupportedFeature,
                Some(format!("history: {what}")),
                started,
            ));
        }
        Err(ReadError::Malformed(what)) => {
            let mut r = row(
                id,
                Verdict::ReferenceInvalid,
                Some("malformed history".to_owned()),
                started,
            );
            r.reason = Some(crate::ledger::short(&what));
            return done(r);
        }
    };
    let history = case.history;
    let features = history.features.len();
    let mut out = Evaluated {
        row: row(id, Verdict::ReferenceInvalid, None, started),
        history: Some(history.clone()),
        requests: Vec::new(),
    };
    out.row.features = features;
    let fail_reference = |out: &mut Evaluated, cause: &str, reason: Option<String>| {
        out.row.verdict = Verdict::ReferenceInvalid;
        out.row.cause = Some(cause.to_owned());
        out.row.reason = reason.map(|r| crate::ledger::short(&r));
        out.row.ms = started.elapsed().as_secs_f64() * 1000.0;
    };

    // The reference, and the deflection both meshes are asked for.
    let tol = &config.tolerances;
    let mut looked = started;
    let (reference, defl) = if let Some(abc) = &config.abc {
        let files = abc_step_files(abc, id);
        if files.is_empty() {
            fail_reference(&mut out, "no reference STEP", None);
            return out;
        }
        let reader = config.reference_adapter.as_ref().unwrap_or(&config.adapter);
        let request = |deflection: f64| Request::Reference {
            id: id.to_owned(),
            files: files.clone(),
            options: Options {
                deflection,
                mesh: true,
            },
        };
        let read = |deflection: f64| -> Result<Body, (&'static str, Option<String>)> {
            match reader.call(&request(deflection), config.timeout) {
                Ok(Response::Ok { body }) => Ok(body),
                Ok(other) => Err(("reference unreadable", Some(format!("{other:?}")))),
                Err(failure) => Err(("reference reader failed", Some(format!("{failure:?}")))),
            }
        };
        // First at the scale of the dataset's box; again, finer, when the
        // part turns out thinner than its box (a plate, a thin wall).
        let first = case
            .reference_box
            .map_or(tol.deflection, |b| deflection(&b, None, tol));
        let mut body = match read(first) {
            Ok(body) => body,
            Err((cause, reason)) => {
                fail_reference(&mut out, cause, reason);
                return out;
            }
        };
        let mut defl = first;
        if body.bbox.is_valid() {
            let fine = deflection(&body.bbox, thickness(&body), tol);
            if fine < 0.99 * first {
                defl = fine;
                body = match read(fine) {
                    Ok(body) => body,
                    Err((cause, reason)) => {
                        fail_reference(&mut out, cause, reason);
                        return out;
                    }
                };
            }
        }
        // A reference must be valid, closed, consistent with its own mesh
        // and thick enough to probe.
        let checked = check_reference(&body, defl, tol, fnv1a(id))
            .and_then(|_| hold_to_meshes(reader, config, &request(defl), &body, &mut looked));
        if let Err(why) = checked {
            fail_reference(&mut out, "reference fails its checks", Some(why));
            return out;
        }
        out.row.reference = Some(if config.reference_adapter.is_some() {
            "brep".to_owned()
        } else {
            "brep (self-read)".to_owned()
        });
        (Reference::Brep(Box::new(body)), defl)
    } else if let Some(b) = case.reference_box {
        out.row.reference = Some("box".to_owned());
        (Reference::Box(b), deflection(&b, None, tol))
    } else {
        fail_reference(&mut out, "no reference box", None);
        return out;
    };

    // Can the history build the reference at all?
    let Some(bounds) = history_bounds(&history) else {
        fail_reference(&mut out, "history adds no material", None);
        return out;
    };
    if let Err(why) = consistency(&bounds, &reference.bbox(), &config.tolerances) {
        fail_reference(&mut out, "history does not build the reference", Some(why));
        return out;
    }

    // Replay. A mesh is always asked for: the judge holds every result to
    // its own mesh, whatever the reference.
    let request = Request::Replay {
        id: id.to_owned(),
        history,
        options: Options {
            deflection: defl,
            mesh: true,
        },
    };
    execute(out, config, request, &reference, defl, looked)
}

/// The body that came back, or the row of a case where none did.
pub(crate) fn returned(
    id: &str,
    answer: Result<Response, Failure>,
    started: Instant,
) -> Result<Body, Box<Row>> {
    match answer {
        Ok(Response::Ok { body }) => Ok(body),
        other => Err(Box::new(failed(id, other, started))),
    }
}

/// The row of a request that did not get the answer it is for.
pub(crate) fn failed(id: &str, answer: Result<Response, Failure>, started: Instant) -> Row {
    let (verdict, cause, reason, by) = match answer {
        Ok(Response::Refused { stage, reason, by }) => (Verdict::Refused, stage, reason, by),
        Ok(Response::Unsupported { feature, reason }) => (
            Verdict::UnsupportedFeature,
            format!("kernel: {feature}"),
            reason,
            None,
        ),
        Ok(Response::Error { reason }) => {
            (Verdict::Crash, "adapter error".to_owned(), reason, None)
        }
        Ok(other) => {
            let what = match other {
                Response::Hello { .. } => "hello",
                Response::Done { .. } => "done",
                Response::Cancelled => "cancelled",
                _ => "a part",
            };
            let reason = format!("{what} in answer to another request");
            (Verdict::Crash, "protocol error".to_owned(), reason, None)
        }
        Err(failure) => return failure_row(id, &failure, started),
    };
    let empty = verdict == Verdict::UnsupportedFeature && reason.is_empty();
    let mut r = row(id, verdict, Some(cause), started);
    r.reason = (!empty).then(|| crate::ledger::short(&reason));
    r.refused_by = by;
    r
}

/// Judge a qualified task. A candidate STEP refusal is a kernel outcome,
/// whereas failure to obtain the independent reference precedes this call.
pub(crate) fn execute(
    mut out: Evaluated,
    config: &Config,
    request: Request,
    reference: &Reference,
    defl: f64,
    started: Instant,
) -> Evaluated {
    let id = out.row.id.as_str();
    let features = out.row.features;
    let answer = config.adapter.call(&request, config.timeout);
    let replayed = match returned(id, answer, started) {
        Ok(body) => body,
        Err(mut r) => {
            r.features = features;
            r.reference.clone_from(&out.row.reference);
            out.row = *r;
            out.requests = vec![request];
            return out;
        }
    };
    let asked = Instant::now();
    let tol = &config.tolerances;
    let (own, unmeasured) = measured(&config.adapter, config.timeout, tol, &request, &replayed);
    let extra = asked.elapsed();
    out.requests = vec![request];
    let seed = fnv1a(id);
    let judged = judge_measured(&replayed, own, reference, tol, defl, seed);
    keep(&mut out.row, judged, unmeasured, &replayed);
    // The second look is the benchmark's own work and no part of the task.
    out.row.ms = started.elapsed().saturating_sub(extra).as_secs_f64() * 1000.0;
    out
}

/// Put what the judge says about a part into its row.
pub(crate) fn keep(row: &mut Row, judged: Judged, unmeasured: Option<String>, body: &Body) {
    row.verdict = judged.verdict;
    row.cause = judged.cause;
    row.grade = judged.grade;
    row.fault = judged.fault;
    let mut comparison = judged.comparison;
    comparison.unmeasured = unmeasured.map(|why| crate::ledger::short(&why));
    // An inverted box has no measurable error. Keep the mismatch and the
    // reported body, but omit the comparison instead of serializing infinity.
    row.comparison = comparison.bbox.is_finite().then_some(comparison);
    row.result = Some(Measured::of(body));
}

/// Nobody else knows the answer to a found file, so the numbers of its reader have to be
/// those of its own meshes. What cannot be measured is not proven wrong.
///
/// # Errors
///
/// With the numbers that the meshes contradict.
pub(crate) fn hold_to_meshes(
    reader: &Adapter,
    config: &Config,
    request: &Request,
    body: &Body,
    started: &mut Instant,
) -> Result<(), String> {
    let asked = Instant::now();
    let tol = &config.tolerances;
    let (own, _) = measured(reader, config.timeout, tol, request, body);
    // As for the kernel, the second look is no part of the task.
    *started += asked.elapsed();
    let wrong = own.map_or_else(Vec::new, |o| o.against(body, tol.strict).contradicts);
    if wrong.is_empty() {
        return Ok(());
    }
    Err(format!(
        "reader's own meshes contradict its {}",
        wrong.join(" and ")
    ))
}

/// How much longer than the case itself a finer mesh may take. What it says must not
/// depend on how busy the machine is.
const PATIENCE: u32 = 5;
/// The most that a finer mesh may take, also when a case may take half an hour. There are
/// parts whose next mesh takes hours, and the case is not held up for a second look.
const LONGEST: Duration = Duration::from_secs(600);

pub(crate) fn patience(timeout: Duration) -> Duration {
    (timeout * PATIENCE).min(LONGEST)
}

/// [Look](look) at the meshes of a body, to check what its kernel reports. Nothing when
/// the first mesh is unusable, which the judge reports.
pub(crate) fn measured(
    adapter: &Adapter,
    timeout: Duration,
    tol: &Tolerances,
    request: &Request,
    body: &Body,
) -> (Option<Own>, Option<String>) {
    let coarse = request.options().map(|o| o.deflection);
    measured_by(tol, coarse, body, |options| {
        adapter.call(&request.with(options), patience(timeout))
    })
}

/// [`measured`], with any way to `ask` for the same body with another mesh. The first one
/// is as fine as `coarse`.
pub(crate) fn measured_by(
    tol: &Tolerances,
    coarse: Option<f64>,
    body: &Body,
    mut ask: impl FnMut(Options) -> Result<Response, Failure>,
) -> (Option<Own>, Option<String>) {
    let read = |body: &Body, d| body.mesh.as_ref().and_then(|m| Reading::of(m, d));
    let first = coarse.and_then(|d| read(body, d));
    let Some(first) = first else {
        return (None, None);
    };
    // Some kernels work out a volume from a mesh. It may then change a little.
    let same = |a: f64, b: f64| (a - b).abs() <= tol.loose * a.abs().max(b.abs());
    look(first, body, tol.strict, |deflection| {
        let options = Options {
            deflection,
            mesh: true,
        };
        match ask(options) {
            Ok(Response::Ok { body: other }) => {
                if !same(body.volume, other.volume)
                    || !same(body.area, other.area)
                    || body.faces != other.faces
                {
                    return Err("the kernel gave another part with the finer mesh".to_owned());
                }
                read(&other, deflection).ok_or_else(|| "the finer mesh is not closed".to_owned())
            }
            // The reports leave out what follows a colon. It is the kernel's text.
            Ok(other) => Err(format!("no finer mesh: {other:?}")),
            Err(failure) => Err(format!("no finer mesh: {failure:?}")),
        }
    })
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]

    use super::*;

    fn text(format: &str, feature: &str) -> String {
        format!(
            r#"{{"format": "{CASE_FORMAT}",
                "history": {{"format": "{format}", "id": "t", "features": [{feature}]}}}}"#
        )
    }

    #[test]
    fn a_finer_mesh_has_more_time_than_the_case_but_not_hours() {
        let minutes = |n: u64| Duration::from_secs(60 * n);
        assert_eq!(patience(minutes(1)), minutes(5));
        assert_eq!(patience(minutes(30)), minutes(10));
    }

    #[test]
    fn a_case_is_read_by_its_history_version() {
        let ring = r#"{"type": "revolve", "name": "r", "operation": "new", "from": 0, "to": 1,
            "axis": {"origin": [0, 0, 0], "direction": [0, 0, 1]},
            "profiles": [{"frame": {"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 0, 1],
              "z": [0, -1, 0]}, "profile": {"outer": {"segments": [
                {"type": "circle", "center": [4, 0], "radius": 1, "ccw": true}]}}}]}"#;
        assert!(load("t", &text("lupabench.history/2", ring)).is_ok());
        // The first version has no revolutions, whatever the feature says.
        assert!(matches!(
            load("t", &text("lupabench.history/1", ring)),
            Err(ReadError::Malformed(why)) if why.contains("needs lupabench.history/2")
        ));
        // A meaningless feature is the file's fault, not a kernel's.
        assert!(matches!(
            load("t", &text("lupabench.history/2", &ring.replace("[4, 0]", "[0.5, 0]"))),
            Err(ReadError::Malformed(why)) if why.contains("crosses the axis")
        ));
        // A later version is not read at all, so its features do not matter.
        assert!(matches!(
            load("t", &text("lupabench.history/4", r#"{"type": "loft"}"#)),
            Err(ReadError::Unsupported(why)) if why.contains("lupabench.history/4")
        ));
    }
}
