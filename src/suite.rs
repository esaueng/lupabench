//! Immutable suite manifests and independent qualification before candidate execution.
use std::collections::BTreeMap;
use std::path::Path;
use std::time::Instant;

use serde::Deserialize;
use sha2::{Digest, Sha256};

use crate::case::{
    CASE_FORMAT, CaseDoc, Config, Evaluated, execute, hold_to_meshes, returned, row,
};
use crate::corpus::{CaseFile, fnv1a};
use crate::history::{History, history_bounds};
use crate::job;
use crate::judge::{
    Analytic, Grade, Reference, Verdict, check_reference, consistency, deflection, judge, thickness,
};
use crate::ledger::{Answer, Measured, MustRefuse, Row};
use crate::protocol::{Options, Refuser, Request, Response};

/// SHA-256 of the bytes consumed by a benchmark.
#[must_use]
pub fn digest(data: &[u8]) -> String {
    format!("{:x}", Sha256::digest(data))
}

/// A task fixes its reference and scoring method before any case is run.
#[derive(Clone, Copy, Debug, Deserialize, PartialEq, Eq)]
#[serde(rename_all = "lowercase")]
pub enum Suite {
    /// Closed-form properties and fixed material witnesses.
    Precision,
    /// Independent construction from a neutral program plus analytic checks. Without a
    /// reader the analytic checks alone, for a comparison in which the reader takes part.
    Synthetic,
    /// Measure a STEP file with both readers, independently of history conversion.
    External,
    /// Requests that no part can answer, each with a possible twin.
    Refusal,
    /// Whole jobs, each with one part that is edited step by step.
    Job,
}

impl Suite {
    /// Stable suite and task label.
    #[must_use]
    pub const fn label(self) -> &'static str {
        match self {
            Self::Precision => "precision/replay",
            Self::Synthetic => "synthetic/replay",
            Self::External => "external/import",
            Self::Refusal => "refusal/replay",
            Self::Job => "job/session",
        }
    }

    /// Whether the answers follow from the design, so that no reference kernel is used.
    #[must_use]
    pub const fn is_analytic(self) -> bool {
        matches!(self, Self::Precision | Self::Refusal)
    }

    /// Whether it needs a reader: because nothing else knows the answers, or to read what a
    /// kernel has written.
    #[must_use]
    pub const fn needs_reader(self) -> bool {
        matches!(self, Self::External | Self::Job)
    }
}

#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Manifest {
    format: String,
    suite: Suite,
    source: String,
    license: String,
    entries: Vec<(String, String)>,
}

/// An opened manifest. File names are derived only from validated flat identifiers.
pub struct Inputs {
    /// Suite type.
    pub suite: Suite,
    /// Content identity including source metadata.
    pub digest: String,
    expected: BTreeMap<String, String>,
}

impl Inputs {
    /// Read and validate the index before sampling.
    ///
    /// # Errors
    /// Bad schema, ambiguous names or empty collections.
    pub fn open(root: &Path) -> Result<(Self, Vec<CaseFile>), String> {
        let bytes = std::fs::read(root.join("manifest.json")).map_err(|e| e.to_string())?;
        let m: Manifest = serde_json::from_slice(&bytes).map_err(|e| e.to_string())?;
        if m.format != "lupabench.suite/1"
            || m.entries.is_empty()
            || m.source.trim().is_empty()
            || m.license.trim().is_empty()
        {
            return Err("invalid or empty suite manifest".into());
        }
        let mut expected = BTreeMap::new();
        for (id, sum) in m.entries {
            if !id.starts_with(|c: char| c.is_ascii_lowercase())
                || id.len() > 128
                || !id
                    .bytes()
                    .all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-')
                || sum.len() != 64
                || !sum.bytes().all(|b| b.is_ascii_hexdigit())
                || expected.insert(id.clone(), sum).is_some()
            {
                return Err(format!("invalid or duplicate suite entry {id}"));
            }
        }
        let ext = if m.suite == Suite::External {
            "step"
        } else {
            "json"
        };
        let files = expected
            .keys()
            .map(|id| CaseFile {
                id: id.clone(),
                path: root.join("cases").join(format!("{id}.{ext}")),
            })
            .collect();
        Ok((
            Self {
                suite: m.suite,
                digest: digest(&bytes),
                expected,
            },
            files,
        ))
    }

    /// Check selected inputs before starting any kernel. Missing files must not shrink a score.
    ///
    /// # Errors
    /// Missing, unreadable or modified files.
    pub fn verify(&self, files: &[CaseFile]) -> Result<(), String> {
        for file in files {
            let bytes = std::fs::read(&file.path).map_err(|e| format!("{}: {e}", file.id))?;
            if self.expected.get(&file.id) != Some(&digest(&bytes)) {
                return Err(format!("{}: suite checksum mismatch", file.id));
            }
        }
        Ok(())
    }
}

/// A design and its answer.
#[derive(Deserialize)]
pub(crate) struct Generated {
    #[serde(flatten)]
    pub(crate) case: CaseDoc,
    pub(crate) expected: Analytic,
}

pub(crate) fn read_as<T: serde::de::DeserializeOwned>(file: &CaseFile) -> Result<T, String> {
    let bytes = std::fs::read(&file.path).map_err(|e| e.to_string())?;
    serde_json::from_slice(&bytes).map_err(|e| e.to_string())
}

/// Whether an answer has everything that the judge needs.
pub(crate) fn usable(a: &Analytic) -> bool {
    a.bbox.is_valid()
        && a.bbox.diagonal().is_finite()
        && a.bbox.diagonal() > 0.
        && a.volume.is_finite()
        && a.volume > 0.
        && a.area.is_finite()
        && a.area > 0.
        && a.clearance_is_usable()
        && a.shells != Some(0)
        && a.witnesses.iter().any(|(_, inside)| *inside)
        && a.witnesses
            .iter()
            .all(|(p, _)| p.iter().all(|x| x.is_finite()))
}

/// Check a design against its answer, and say how fine its mesh has to be.
pub(crate) fn analytic(
    design: Generated,
    file: &CaseFile,
    config: &Config,
) -> Result<(CaseDoc, Analytic, f64), String> {
    let Generated { case, expected: a } = design;
    if case.format != CASE_FORMAT
        || case.history.check().is_err()
        || case.history.id != file.id
        || !usable(&a)
    {
        return Err("invalid analytic case".into());
    }
    let bounds = history_bounds(&case.history).ok_or("history adds no material")?;
    let tol = &config.tolerances;
    consistency(&bounds, &a.bbox, tol)?;
    let d = a.deflection(tol);
    Ok((case, a, d))
}

/// The deflection of the first request for a file, in mm. That one wants no mesh, only
/// the size, from which the deflection of the mesh follows.
const SIZING: f64 = 1.0;

fn prepare(
    file: &CaseFile,
    suite: Suite,
    config: &Config,
    started: &mut Instant,
) -> Result<(Request, Reference, f64), String> {
    let id = &file.id;
    let tol = &config.tolerances;
    let seed = fnv1a(id);
    let read = |request: &Request| {
        let reader = config
            .reference_adapter
            .as_ref()
            .ok_or("missing reference adapter")?;
        match reader.call(request, config.timeout) {
            Ok(Response::Ok { body }) => Ok(body),
            Ok(resp) => Err(format!("reader rejected reference: {resp:?}")),
            Err(e) => Err(format!("reader failed: {e:?}")),
        }
    };
    if suite == Suite::External {
        let path = file.path.canonicalize().map_err(|e| e.to_string())?;
        let request = |deflection, mesh| Request::Reference {
            id: id.clone(),
            files: vec![path.clone()],
            options: Options { deflection, mesh },
        };
        // Nothing says how large the part is, so ask for its size first.
        let size = read(&request(SIZING, false))?;
        if !size.bbox.is_valid() {
            return Err("reader reports no box".into());
        }
        let mut d = deflection(&size.bbox, thickness(&size), tol);
        let mut body = read(&request(d, true))?;
        // A reader may measure better with a mesh than without one.
        let fine = deflection(&body.bbox, thickness(&body), tol);
        if body.bbox.is_valid() && fine < 0.99 * d {
            d = fine;
            body = read(&request(d, true))?;
        }
        check_reference(&body, d, tol, seed)?;
        let request = request(d, true);
        if let Some(reader) = &config.reference_adapter {
            hold_to_meshes(reader, config, &request, &body, started)?;
        }
        return Ok((request, Reference::Brep(Box::new(body)), d));
    }
    let (case, a, d) = analytic(read_as(file)?, file, config)?;
    let request = Request::Replay {
        id: id.clone(),
        history: case.history,
        options: Options {
            deflection: d,
            mesh: true,
        },
    };
    let truth = Reference::Analytic(a.clone());
    if suite == Suite::Precision || config.reference_adapter.is_none() {
        return Ok((request, truth, d));
    }
    let body = read(&request)?;
    check_reference(&body, d, tol, seed)?;
    let (verdict, why, ..) = judge(&body, &truth, tol, d, seed);
    if verdict != Verdict::Match {
        return Err(format!(
            "independent construction disagrees with design: {why:?}"
        ));
    }
    Ok((request, Reference::Designed(Box::new(body), Box::new(a)), d))
}

/// The format tag of a request that must be refused.
const REFUSAL_FORMAT: &str = "lupabench.refusal/1";

/// The same, when it is asked of a part that is there already.
const LIVE_REFUSAL_FORMAT: &str = "lupabench.refusal/2";

/// A request that no part can answer, and the twin that shows it is refused for the
/// right reason: it differs in one feature only, and that one can be built.
#[derive(Deserialize)]
struct Impossible {
    format: String,
    /// Its id in `docs/test-parts.md`, such as `N3`.
    request: String,
    history: History,
    possible: Generated,
    /// The part that is there already.
    start: Option<Start>,
}

/// The part that the first features of both histories make.
#[derive(Deserialize)]
#[serde(deny_unknown_fields)]
struct Start {
    /// How many they are.
    features: usize,
    expected: Analytic,
}

/// Both requests, to be sent to a kernel that starts afresh, or to one that has a part.
enum Asked {
    Afresh(Box<Pair>),
    OfPart(Box<(MustRefuse, History, job::Job)>),
}

/// The impossible request, and the possible one with its answer.
struct Pair {
    request: String,
    impossible: Request,
    possible: Request,
    truth: Reference,
    deflection: f64,
}

/// Whether this is the id of an impossible request. The reports print it, so it must not be
/// free text.
pub(crate) const fn known_request(request: &str) -> bool {
    matches!(request.as_bytes(), [b'N', b'1'..=b'9'])
}

/// The own mesh of a part can prove it wrong although it passes by verdict.
pub(crate) fn hold_to_own_mesh(row: &mut Row) {
    if row.verdict.reproduced() && row.grade == Some(Grade::Wrong) {
        row.verdict = Verdict::Mismatch;
        row.cause = Some("wrong by its own mesh".to_owned());
    }
}

fn asked(file: &CaseFile, config: &Config) -> Result<Asked, String> {
    let case: Impossible = read_as(file)?;
    let (possible, truth, deflection) = analytic(case.possible, file, config)?;
    let (a, b) = (&case.history, &possible.history);
    let changed = a.features.iter().zip(&b.features).filter(|(a, b)| a != b);
    let format = if case.start.is_some() {
        LIVE_REFUSAL_FORMAT
    } else {
        REFUSAL_FORMAT
    };
    if case.format != format
        || !known_request(&case.request)
        || (&a.format, &a.id, a.features.len()) != (&b.format, &b.id, b.features.len())
        || changed.count() != 1
    {
        return Err("invalid pair of requests".into());
    }
    if let Some(start) = case.start {
        let job = job::of_refusal(
            file,
            config,
            case.request.clone(),
            (start.features, start.expected),
            a,
            (b, truth),
        )?;
        let unanswered = MustRefuse {
            request: case.request,
            answer: Answer::Nothing,
        };
        return Ok(Asked::OfPart(Box::new((unanswered, case.history, job))));
    }
    // Two requests, so two ids. Whoever keeps answers by id can tell them apart.
    let ask = |n, history| Request::Replay {
        id: format!("{}/{n}", file.id),
        history,
        options: Options {
            deflection,
            mesh: true,
        },
    };
    Ok(Asked::Afresh(Box::new(Pair {
        request: case.request,
        impossible: ask(1, case.history),
        possible: ask(2, possible.history),
        truth: Reference::Analytic(truth),
        deflection,
    })))
}

/// Ask for something impossible of a part that is there already. Refusing it is right, but it
/// counts only if the part is unchanged, and can still be given what the possible twin asks for.
fn evaluate_live_refusal(
    out: Evaluated,
    (mut asked, history, job): (MustRefuse, History, job::Job),
    config: &Config,
) -> Evaluated {
    let mut out = job::evaluate(out, job, config);
    out.row.features = history.features.len();
    out.row.planned = None;
    out.history = Some(history);
    let steps = &out.row.steps;
    asked.answer = match steps.iter().find_map(|step| step.answer) {
        Some(answer) => answer,
        None if steps.is_empty() => Answer::Nothing,
        None => Answer::NotAsked,
    };
    if out.row.verdict != Verdict::ReferenceInvalid {
        out.row.must_refuse = Some(asked);
    }
    out
}

/// Ask for something impossible. Refusing it is right, but it counts only if the kernel
/// builds the possible twin. Otherwise one that refuses everything would do best.
fn evaluate_refusal(
    mut out: Evaluated,
    pair: Pair,
    config: &Config,
    started: Instant,
) -> Evaluated {
    let id = out.row.id.clone();
    let reference = Some(pair.truth.kind().to_owned());
    let Request::Replay { history, .. } = &pair.impossible else {
        return out;
    };
    let features = history.features.len();
    out.history = Some(history.clone());
    let answer = config.adapter.call(&pair.impossible, config.timeout);
    let refused = match &answer {
        Ok(Response::Refused { by, .. }) => Some(match by {
            Some(Refuser::Kernel) => Answer::RefusedByKernel,
            Some(Refuser::Adapter) => Answer::RefusedByAdapter,
            None => Answer::Refused,
        }),
        _ => None,
    };
    let (mut answered, given) = match returned(&id, answer, started) {
        Ok(body) => {
            let (text, grade, given) = if body.valid {
                ("called valid", Grade::Wrong, Answer::Valid)
            } else {
                ("called invalid", Grade::Invalid, Answer::Invalid)
            };
            let cause = format!("impossible part, {text}");
            let mut r = row(&id, Verdict::Mismatch, Some(cause), started);
            r.reason = body.invalid_reason.as_deref().map(crate::ledger::short);
            r.grade = Some(grade);
            r.result = Some(Measured::of(&body));
            (r, given)
        }
        Err(r) => (*r, refused.unwrap_or(Answer::Nothing)),
    };
    out.requests = vec![pair.impossible];
    if refused.is_some() {
        let twin = Evaluated {
            row: row(&id, Verdict::ReferenceInvalid, None, started),
            history: None,
            requests: Vec::new(),
        };
        let mut twin = execute(
            twin,
            config,
            pair.possible,
            &pair.truth,
            pair.deflection,
            started,
        );
        hold_to_own_mesh(&mut twin.row);
        if twin.row.verdict.reproduced() {
            // Only the kernel's own refusal is a full match.
            answered.verdict = if given == Answer::RefusedByKernel {
                Verdict::Match
            } else {
                Verdict::MatchLoose
            };
            answered.ms = twin.row.ms;
        } else {
            answered = twin.row;
            let cause = answered.cause.take().unwrap_or_default();
            answered.cause = Some(format!("possible twin, {cause}"));
            out.requests = twin.requests;
            if let [Request::Replay { history, .. }] = out.requests.as_slice() {
                out.history = Some(history.clone());
            }
        }
    }
    answered.features = features;
    answered.reference = reference;
    answered.must_refuse = Some(MustRefuse {
        request: pair.request,
        answer: given,
    });
    out.row = answered;
    out
}

/// Run a qualified task. Failed qualification is visible and never becomes a candidate failure.
#[must_use]
pub fn evaluate(file: &CaseFile, suite: Suite, config: &Config) -> Evaluated {
    let mut started = Instant::now();
    let mut out = Evaluated {
        row: row(&file.id, Verdict::ReferenceInvalid, None, started),
        history: None,
        requests: Vec::new(),
    };
    let unqualified = |mut out: Evaluated, why: &str, started: Instant| {
        out.row.cause = Some("reference qualification".into());
        out.row.reason = Some(crate::ledger::short(why));
        out.row.ms = started.elapsed().as_secs_f64() * 1000.;
        out
    };
    if suite == Suite::Refusal {
        return match asked(file, config) {
            Ok(Asked::Afresh(pair)) => evaluate_refusal(out, *pair, config, started),
            Ok(Asked::OfPart(live)) => evaluate_live_refusal(out, *live, config),
            Err(why) => unqualified(out, &why, started),
        };
    }
    if suite == Suite::Job {
        return match job::load(file, config) {
            Ok(job) => job::evaluate(out, job, config),
            Err(why) => unqualified(out, &why, started),
        };
    }
    match prepare(file, suite, config, &mut started) {
        Err(why) => unqualified(out, &why, started),
        Ok((request, reference, d)) => {
            if let Request::Replay { history, .. } = &request {
                out.row.features = history.features.len();
                out.history = Some(history.clone());
            }
            out.row.reference = Some(reference.kind().to_owned());
            execute(out, config, request, &reference, d, started)
        }
    }
}
