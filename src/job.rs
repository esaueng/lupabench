//! A whole job: one process opens a part, edits it step by step and saves it
//! (`docs/jobs.md`). The answer is known after every step, so the first wrong one is found.

use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicUsize, Ordering};
use std::time::{Duration, Instant};

use serde::Deserialize;

use crate::case::{
    CASE_FORMAT, CaseDoc, Config, Evaluated, failed, hold_to_meshes, keep, measured_by, patience,
    row,
};
use crate::corpus::{CaseFile, fnv1a};
use crate::history::{FORMAT_3, Feature, History};
use crate::judge::{Analytic, Grade, Reference, Verdict, judge_measured};
use crate::ledger::{Answer, Ended, Measured, Row, StartFile, StepRow, plain_name, short};
use crate::protocol::{Body, Failure, JOB, Options, Refuser, Request, Response, Session};
use crate::suite::{Generated, analytic, digest, hold_to_own_mesh, known_request, read_as, usable};

/// The format tag of a job.
pub const JOB_FORMAT: &str = "lupabench.job/1";

/// How long a kernel has to stop after a cancel. Then its process is ended.
const GRACE: Duration = Duration::from_secs(2);

/// How far the numbers of a part may move when nothing is done to it.
const STILL: f64 = 1e-6;

/// How far they may move when the part goes through a file. A kernel measures it anew then: in
/// 6,600 trials with three kernels those of a right part moved by about a millionth at most.
const FILED: f64 = 1e-5;

/// The part that a job starts with.
#[derive(Debug, Clone, Deserialize)]
#[serde(deny_unknown_fields)]
struct Start {
    /// How to build it.
    history: Option<History>,
    /// Or the SHA-256 of a STEP file, which lies beside the job under its name.
    file: Option<String>,
    /// The kernel that wrote that file, by the name that its adapter gives.
    by: Option<String>,
    expected: Analytic,
}

/// One step. The features are those of history version 3.
#[derive(Debug, Clone, Deserialize)]
#[serde(tag = "type", rename_all = "snake_case", deny_unknown_fields)]
enum Step {
    /// Change the part.
    Edit {
        name: String,
        features: Vec<Feature>,
        expected: Box<Analytic>,
    },
    /// Ask for something impossible. The part stays as it is.
    Refuse {
        name: String,
        features: Vec<Feature>,
        /// Its id in `docs/test-parts.md`, such as `N3`.
        request: String,
    },
    /// Start something slow and give it up. The part stays as it is.
    Cancel {
        name: String,
        features: Vec<Feature>,
        after_ms: u64,
        /// The part of a kernel that is faster than that.
        expected: Box<Analytic>,
    },
    /// Write the part to a STEP file, which another kernel reads.
    Save,
    /// Go on with the file that was saved last.
    Reopen,
    /// Build the part anew after an early dimension of its history has changed.
    Rebuild {
        name: String,
        history: Box<History>,
        expected: Box<Analytic>,
    },
}

impl Step {
    const fn kind(&self) -> &'static str {
        match self {
            Self::Edit { .. } => "edit",
            Self::Refuse { .. } => "refuse",
            Self::Cancel { .. } => "cancel",
            Self::Save => "save",
            Self::Reopen => "reopen",
            Self::Rebuild { .. } => "rebuild",
        }
    }

    fn name(&self) -> Option<&str> {
        match self {
            Self::Edit { name, .. }
            | Self::Refuse { name, .. }
            | Self::Cancel { name, .. }
            | Self::Rebuild { name, .. } => Some(name),
            Self::Save | Self::Reopen => None,
        }
    }

    /// The kinds of its features, each once.
    fn asks(&self) -> Vec<String> {
        let mut found = Vec::new();
        for feature in self.features() {
            let kind = serde_json::to_value(feature).ok();
            let kind = kind.as_ref().and_then(|value| value["type"].as_str());
            if let Some(kind) = kind.map(str::to_owned).filter(|kind| !found.contains(kind)) {
                found.push(kind);
            }
        }
        found
    }

    fn features(&self) -> &[Feature] {
        match self {
            Self::Edit { features, .. }
            | Self::Refuse { features, .. }
            | Self::Cancel { features, .. } => features,
            Self::Rebuild { history, .. } => &history.features,
            Self::Save | Self::Reopen => &[],
        }
    }
}

#[derive(Deserialize)]
struct Document {
    format: String,
    id: String,
    start: Start,
    steps: Vec<Step>,
}

/// A job that has been checked, with no kernel.
pub(crate) struct Job {
    open: Request,
    /// Who wrote the file that it starts from, if the job says so.
    by: Option<String>,
    start: Analytic,
    steps: Vec<Step>,
}

/// The part of a history in a job, with its answer.
fn built(
    history: History,
    expected: Analytic,
    file: &CaseFile,
    config: &Config,
) -> Result<(History, Analytic), String> {
    let case = CaseDoc {
        format: CASE_FORMAT.to_owned(),
        history,
        reference_box: None,
    };
    let (case, expected, _) = analytic(Generated { case, expected }, file, config)?;
    Ok((case.history, expected))
}

fn on_part(id: &str, features: &[Feature]) -> History {
    History {
        format: FORMAT_3.to_owned(),
        id: id.to_owned(),
        features: features.to_vec(),
    }
}

/// Read a job and check that it makes sense.
pub(crate) fn load(file: &CaseFile, config: &Config) -> Result<Job, String> {
    let job: Document = read_as(file)?;
    // Without a step a job asks only whether the kernel reads the file.
    let only_reads = job.steps.is_empty() && job.start.file.is_some();
    if job.format != JOB_FORMAT || job.id != file.id || (job.steps.is_empty() && !only_reads) {
        return Err("invalid job".into());
    }
    // The reports print the name, so it must not be free text.
    let plain = |c: char| c.is_ascii_alphanumeric() || " ._-".contains(c);
    if let Some(by) = &job.start.by
        && (job.start.file.is_none()
            || plain_name(by).is_empty()
            || by.len() > 40
            || !by.chars().all(plain))
    {
        return Err("bad name of the kernel that wrote the file".into());
    }
    let by = job.start.by;
    if config.reference_adapter.is_none() {
        return Err("missing reference adapter".into());
    }
    let id = file.id.clone();
    let (open, start) = match (job.start.history, job.start.file) {
        (Some(history), None) => {
            let (history, start) = built(history, job.start.expected, file, config)?;
            let open = Request::Open {
                id,
                history: Some(history),
                files: Vec::new(),
            };
            (open, start)
        }
        (None, Some(sum)) if usable(&job.start.expected) => {
            let path = file.path.with_extension("step");
            let path = path.canonicalize().map_err(|e| e.to_string())?;
            if digest(&std::fs::read(&path).map_err(|e| e.to_string())?) != sum {
                return Err("the file of the job is another one".into());
            }
            let open = Request::Open {
                id,
                history: None,
                files: vec![path],
            };
            (open, job.start.expected)
        }
        _ => return Err("a job starts with a history or with a file".into()),
    };
    let mut saved = false;
    for (n, step) in job.steps.iter().enumerate() {
        let wrong = |why: &str| Err(format!("step {}: {why}", n + 1));
        // The reports print the name, so it must not be free text.
        let plain = |b: u8| b.is_ascii_lowercase() || b.is_ascii_digit() || b == b'-';
        if let Some(name) = step.name()
            && (name.is_empty() || name.len() > 40 || !name.bytes().all(plain))
        {
            return wrong("bad name");
        }
        let meant = match step {
            Step::Edit { expected, .. } | Step::Cancel { expected, .. } => {
                if !usable(expected) {
                    return wrong("invalid answer");
                }
                on_part(&file.id, step.features()).check_on_part()
            }
            // What cannot be done has no meaning to check. The next step shows that the rest
            // of the request is no problem: it differs in one feature, and can be done.
            Step::Refuse {
                features, request, ..
            } => match job.steps.get(n + 1) {
                Some(Step::Edit { features: twin, .. })
                    if known_request(request)
                        && twin.len() == features.len()
                        && twin.iter().zip(features).filter(|(a, b)| a != b).count() == 1 =>
                {
                    Ok(())
                }
                _ => Err("it needs a possible twin as the next step".to_owned()),
            },
            Step::Save => {
                saved = true;
                Ok(())
            }
            Step::Reopen if !saved => Err("nothing was saved".to_owned()),
            Step::Reopen => Ok(()),
            Step::Rebuild {
                history, expected, ..
            } => built(*history.clone(), *expected.clone(), file, config).map(|_| ()),
        };
        if let Err(why) = meant {
            return wrong(&why);
        }
    }
    Ok(Job {
        open,
        by,
        start,
        steps: job.steps,
    })
}

/// Something impossible that is asked of a part that is there already, as a job: then follows its
/// possible twin. The first `made` features of both make the part, and `start` is its answer.
/// The twin with its answer has been checked as a whole.
pub(crate) fn of_refusal(
    file: &CaseFile,
    config: &Config,
    request: String,
    (made, start): (usize, Analytic),
    impossible: &History,
    (twin, expected): (&History, Analytic),
) -> Result<Job, String> {
    let split = |history: &History| {
        let (part, asked) = history.features.split_at_checked(made)?;
        (!part.is_empty() && !asked.is_empty()).then(|| (part.to_vec(), asked.to_vec()))
    };
    let (Some((part, refused)), Some((same, features))) = (split(impossible), split(twin)) else {
        return Err("no part, or nothing to ask of it".into());
    };
    if part != same {
        return Err("the part is not the same one".into());
    }
    on_part(&file.id, &features).check_on_part()?;
    let history = History {
        features: part,
        ..twin.clone()
    };
    let (history, start) = built(history, start, file, config)?;
    Ok(Job {
        open: Request::Open {
            id: file.id.clone(),
            history: Some(history),
            files: Vec::new(),
        },
        by: None,
        start,
        steps: vec![
            Step::Refuse {
                name: "impossible".to_owned(),
                features: refused,
                request,
            },
            Step::Edit {
                name: "twin".to_owned(),
                features,
                expected: Box::new(expected),
            },
        ],
    })
}

/// How long a request may take that is done once more: no less than it had before. A finer mesh
/// has more time than a first one, or less when the limit of a case is long.
fn once_more(request: &Request, timeout: Duration) -> Duration {
    match request {
        Request::Measure { .. } => patience(timeout).max(timeout),
        _ => timeout,
    }
}

/// A folder for the files of one job. It is gone when the job ends.
struct Folder(PathBuf);

impl Folder {
    fn new() -> Result<Self, String> {
        static COUNT: AtomicUsize = AtomicUsize::new(0);
        let count = COUNT.fetch_add(1, Ordering::Relaxed);
        let path = std::env::temp_dir().join(format!("lupabench-{}-{count}", std::process::id()));
        std::fs::create_dir(&path).map_err(|e| format!("{}: {e}", path.display()))?;
        Ok(Self(path))
    }
}

impl Drop for Folder {
    fn drop(&mut self) {
        let _ = std::fs::remove_dir_all(&self.0);
    }
}

/// What came of a step.
struct Outcome {
    row: Box<Row>,
    /// How long the step itself took, without a look at the part.
    ms: f64,
    answer: Option<Answer>,
    ended: Option<Ended>,
}

impl Outcome {
    fn of(row: Row, ms: f64) -> Self {
        Self {
            row: Box::new(row),
            ms,
            answer: None,
            ended: None,
        }
    }

    fn given_up(row: Row, ms: f64, ended: Ended) -> Self {
        Self {
            ended: Some(ended),
            ..Self::of(row, ms)
        }
    }
}

fn since(start: Instant) -> f64 {
    start.elapsed().as_secs_f64() * 1000.0
}

struct Runner<'a> {
    config: &'a Config,
    id: &'a str,
    can: Vec<String>,
    session: Option<Session>,
    sent: Vec<Request>,
    /// What the part is by now.
    now: Analytic,
    /// What the kernel said about it last.
    said: Option<Body>,
    /// What the process was asked since it got its part: to open it, to edit it and to show it.
    made: Vec<Request>,
    /// Why a finer mesh has failed. No other one is asked for then.
    no_finer: Option<Failure>,
    /// What the kernel showed of the part before the process ended with it. Nothing once the
    /// part is there again.
    gone: Option<Box<Body>>,
    folder: Folder,
    /// How many files there are in it.
    files: usize,
    /// The file that was saved last, and both of these at that time.
    file: PathBuf,
    saved: (Analytic, Option<Body>),
}

impl Runner<'_> {
    fn can(&self, request: &str) -> bool {
        self.can.iter().any(|known| known == request)
    }

    fn row(&self, verdict: Verdict, cause: &str) -> Row {
        row(self.id, verdict, Some(cause.to_owned()), Instant::now())
    }

    fn failed(&self, answer: Result<Response, Failure>) -> Row {
        failed(self.id, answer, Instant::now())
    }

    /// Ask in the process of the job, and start one if there is none. After a failure it is
    /// gone, and the part with it.
    fn ask(&mut self, request: Request) -> (Result<Response, Failure>, f64) {
        // Also before another part is opened. A kernel may still show the one before, and that
        // has to come out.
        if let Err(failure) = self.ready() {
            return (Err(failure), 0.0);
        }
        let start = Instant::now();
        let timeout = self.config.timeout;
        let answer = self.session().and_then(|s| s.ask(&request, timeout));
        let ms = since(start);
        self.keep_made(&request, &answer);
        self.sent.push(request);
        if answer.is_err() {
            self.session = None;
        }
        (answer, ms)
    }

    fn keep_made(&mut self, request: &Request, answer: &Result<Response, Failure>) {
        match (request, answer) {
            (Request::Open { .. }, Ok(Response::Done { .. })) => self.made.clear(),
            (Request::Edit { .. }, Ok(Response::Done { .. }))
            | (Request::Measure { .. }, Ok(Response::Ok { .. })) => {}
            _ => return,
        }
        self.made.push(request.clone());
    }

    /// Have the part there again after a finer mesh has ended its process. That mesh is the
    /// benchmark's own wish and no part of the job, so a new process gets the same requests once
    /// more, also those for a mesh, because a kernel may keep one. If its last answer differs in
    /// anything but the time, this may be another part, and nobody can say how the job would
    /// have gone on.
    fn ready(&mut self) -> Result<(), Failure> {
        let Some(shown) = self.gone.take() else {
            return Ok(());
        };
        let timeout = self.config.timeout;
        let lost = |what: String| Failure::Lost(format!("the same steps once more: {what}"));
        let started = self.config.adapter.start();
        let mut session = started.map_err(|failure| lost(format!("{failure:?}")))?;
        let mut last = None;
        for request in &self.made {
            let looks = matches!(request, Request::Measure { .. });
            match session.ask(request, once_more(request, timeout)) {
                Ok(Response::Done { .. }) if !looks => {}
                Ok(answer) if looks => last = Some(answer),
                other => return Err(lost(format!("{other:?}"))),
            }
        }
        let same = match last {
            Some(Response::Ok { body }) => Body { ms: None, ..body } == *shown,
            _ => false,
        };
        if !same {
            return Err(lost("another answer".to_owned()));
        }
        self.session = Some(session);
        Ok(())
    }

    /// A name for a file that is not there yet. A part may have to be opened from an earlier
    /// one again.
    fn new_file(&mut self, name: &str) -> PathBuf {
        self.files += 1;
        self.folder.0.join(format!("{name}-{}.step", self.files))
    }

    fn session(&mut self) -> Result<&mut Session, Failure> {
        let session = match self.session.take() {
            Some(session) => session,
            None => self.config.adapter.start()?,
        };
        Ok(self.session.insert(session))
    }

    /// Ask for something that is `done`, and say how long it took.
    fn done(&mut self, request: Request) -> Result<f64, Outcome> {
        match self.ask(request) {
            (Ok(Response::Done { .. }), ms) => Ok(ms),
            (other, ms) => Err(Outcome::of(self.failed(other), ms)),
        }
    }

    /// Get the part, and judge it by its answer.
    fn look(&mut self) -> Row {
        let config = self.config;
        let tol = &config.tolerances;
        let deflection = self.now.deflection(tol);
        let options = Options {
            deflection,
            mesh: true,
        };
        let body = match self.ask(Request::Measure { options }).0 {
            Ok(Response::Ok { body }) => body,
            other => return self.failed(other),
        };
        let shown = self.made.len();
        let (own, unmeasured) = measured_by(tol, Some(deflection), &body, |options| {
            // One that failed can have taken ten minutes, and the next one would do the same.
            if let Some(failure) = &self.no_finer {
                return Err(failure.clone());
            }
            let Some(session) = &mut self.session else {
                return Err(Failure::Protocol("the job has ended".to_owned()));
            };
            let request = Request::Measure { options };
            let answer = session.ask(&request, patience(config.timeout));
            if let Err(failure) = &answer {
                self.no_finer = Some(failure.clone());
                // The first look at this part is the last thing to do once more.
                self.made.truncate(shown);
                let shown = body.clone();
                self.gone = Some(Box::new(Body { ms: None, ..shown }));
                self.session = None;
            } else {
                self.made.push(request);
            }
            answer
        });
        let reference = Reference::Analytic(self.now.clone());
        let judged = judge_measured(&body, own, &reference, tol, deflection, fnv1a(self.id));
        let mut row = self.row(Verdict::Match, "");
        keep(&mut row, judged, unmeasured, &body);
        hold_to_own_mesh(&mut row);
        self.said = Some(Body { mesh: None, ..body });
        row
    }

    /// Look at the part after something that must not have changed it.
    fn unchanged(&mut self, how: &str) -> Row {
        let before = self.said.clone();
        self.held(before.as_ref(), still, how)
    }

    /// Look at the part, and hold it to what the kernel said about it before.
    fn held(&mut self, before: Option<&Body>, same: fn(&Body, &Body) -> bool, how: &str) -> Row {
        let mut row = self.look();
        let changed = format!("part changed by {how}");
        if row.verdict == Verdict::Mismatch {
            let cause = row.cause.take().unwrap_or_default();
            row.cause = Some(format!("{changed}, {cause}"));
        } else if row.verdict.reproduced()
            && let (Some(before), Some(after)) = (before, &self.said)
            && !same(before, after)
        {
            row.verdict = Verdict::Mismatch;
            row.cause = Some(changed);
            row.grade = Some(Grade::Wrong);
        }
        row
    }

    /// An edit that was not done. If the part is gone or another one now, that is worse.
    fn not_done(&mut self, answer: Result<Response, Failure>, ms: f64) -> Outcome {
        let row = self.failed(answer);
        if self.session.is_some() && row.verdict != Verdict::Crash {
            let after = self.unchanged("a refused edit");
            if !after.verdict.reproduced() {
                return Outcome::of(after, ms);
            }
        }
        Outcome::of(row, ms)
    }

    fn open(&mut self, request: Request) -> Outcome {
        match self.done(request) {
            Ok(ms) => Outcome::of(self.look(), ms),
            Err(outcome) => outcome,
        }
    }

    fn edit(&mut self, features: &[Feature], expected: &Analytic) -> Outcome {
        let history = on_part(self.id, features);
        match self.ask(Request::Edit { history }) {
            (Ok(Response::Done { .. }), ms) => {
                self.now = expected.clone();
                Outcome::of(self.look(), ms)
            }
            (other, ms) => self.not_done(other, ms),
        }
    }

    fn refuse(&mut self, features: &[Feature]) -> Outcome {
        let history = on_part(self.id, features);
        let (answer, ms) = self.ask(Request::Edit { history });
        let mut given = Answer::Nothing;
        let row = match answer {
            Ok(Response::Refused { by, .. }) => {
                let mut row = self.unchanged("a refused edit");
                given = match by {
                    _ if !row.verdict.reproduced() && row.result.is_some() => Answer::Changed,
                    _ if !row.verdict.reproduced() => Answer::NotShown,
                    Some(Refuser::Kernel) => Answer::RefusedByKernel,
                    Some(Refuser::Adapter) => Answer::RefusedByAdapter,
                    None => Answer::Refused,
                };
                // As for a request without a job: only the kernel's own refusal is a full match.
                if row.verdict == Verdict::Match && by != Some(Refuser::Kernel) {
                    row.verdict = Verdict::MatchLoose;
                    let who = by.map_or(
                        "refused, and not said by whom",
                        |_| "refused by the adapter",
                    );
                    row.cause = Some(who.to_owned());
                }
                if given == Answer::NotShown {
                    let cause = row.cause.take().unwrap_or_default();
                    row.cause = Some(format!("part not shown after a refused edit, {cause}"));
                }
                row.refused_by = by;
                row
            }
            Ok(Response::Done { .. }) => {
                let deflection = self.now.deflection(&self.config.tolerances);
                let mesh = false;
                let options = Options { deflection, mesh };
                match self.ask(Request::Measure { options }).0 {
                    Ok(Response::Ok { body }) => {
                        let (text, grade);
                        (text, grade, given) = if body.valid {
                            ("called valid", Grade::Wrong, Answer::Valid)
                        } else {
                            ("called invalid", Grade::Invalid, Answer::Invalid)
                        };
                        let text = &format!("impossible edit, {text}");
                        let mut row = self.row(Verdict::Mismatch, text);
                        row.grade = Some(grade);
                        row.result = Some(Measured::of(&body));
                        row
                    }
                    // It said that it was done, and now it does not show the part. So do kernels that
                    // find out only then that it is an invalid one.
                    Ok(Response::Refused { reason, .. }) => {
                        given = Answer::Invalid;
                        let text = "impossible edit, called done, and then no part";
                        let mut row = self.row(Verdict::Mismatch, text);
                        row.reason = Some(short(&reason));
                        row
                    }
                    other => self.failed(other),
                }
            }
            other => *self.not_done(other, ms).row,
        };
        Outcome {
            answer: Some(given),
            ..Outcome::of(row, ms)
        }
    }

    /// Start an edit, give it up, and see that the part is there and unchanged. A kernel that
    /// does not hear a cancel, or not soon, loses its process, and a new one opens a saved copy.
    fn cancel(&mut self, features: &[Feature], after: Duration, expected: &Analytic) -> Outcome {
        let copy = self.new_file("copy");
        let ms = match self.write(&copy) {
            Ok(ms) => ms,
            Err(outcome) => return outcome,
        };
        let saved = self.unchanged("saving it");
        if !saved.verdict.reproduced() {
            return Outcome::of(saved, ms);
        }
        let mut outcome = self.give_up(&copy, features, after, expected);
        outcome.row = Box::new(worse(*outcome.row, saved));
        outcome
    }

    fn give_up(
        &mut self,
        copy: &Path,
        features: &[Feature],
        after: Duration,
        expected: &Analytic,
    ) -> Outcome {
        let before = (self.now.clone(), self.said.clone());
        let edit = Request::Edit {
            history: on_part(self.id, features),
        };
        if let Err(failure) = self.ready() {
            return Outcome::of(self.failed(Err(failure)), 0.0);
        }
        let hears = self.can("cancel");
        let timeout = self.config.timeout;
        let start = Instant::now();
        // When the edit was given up. Nobody did as long as there is none.
        let mut given_up = None;
        let answer = self.session().and_then(|session| {
            session.send(&edit)?;
            let early = session.wait(after.min(timeout))?;
            if early.is_some() {
                return Ok(early);
            }
            // Its time is that of any other request, however late the job gives it up.
            if after >= timeout {
                return Err(Failure::Timeout(timeout));
            }
            given_up = Some(Instant::now());
            if !hears {
                return Ok(None);
            }
            session.send(&Request::Cancel)?;
            session.wait(GRACE)
        });
        self.sent.push(edit);
        if hears && given_up.is_some() {
            self.sent.push(Request::Cancel);
        }
        match (answer, given_up) {
            (Ok(Some(Response::Cancelled)), Some(given_up)) => {
                let ms = since(given_up);
                Outcome::given_up(self.unchanged("a cancelled edit"), ms, Ended::Kernel)
            }
            (Ok(Some(Response::Done { .. })), _) => {
                let ms = since(start);
                self.now = expected.clone();
                let mut row = self.look();
                self.now = before.0;
                if row.verdict.reproduced() {
                    // The job goes on with the part as it was.
                    let restored = match self.restart(copy) {
                        Ok(_) => self.restored(before.1.as_ref()),
                        Err(outcome) => *outcome.row,
                    };
                    row = worse(row, restored);
                }
                Outcome::given_up(row, ms, Ended::Finished)
            }
            (Ok(None), Some(given_up)) => match self.restart(copy) {
                Ok(_) => {
                    let ms = since(given_up);
                    Outcome::given_up(self.restored(before.1.as_ref()), ms, Ended::Restart)
                }
                Err(outcome) => outcome,
            },
            (Ok(other), _) => {
                let other = other.ok_or(Failure::Timeout(timeout));
                self.not_done(other, since(start))
            }
            (Err(failure), _) => {
                self.session = None;
                Outcome::of(self.failed(Err(failure)), since(start))
            }
        }
    }

    /// End the process, and open a saved copy in a new one.
    fn restart(&mut self, copy: &Path) -> Result<f64, Outcome> {
        self.session = None;
        self.gone = None;
        self.done(self.open_file(copy))
    }

    fn open_file(&self, file: &Path) -> Request {
        Request::Open {
            id: self.id.to_owned(),
            history: None,
            files: vec![file.to_path_buf()],
        }
    }

    fn restored(&mut self, before: Option<&Body>) -> Row {
        about("saved copy", self.held(before, alike, "its file"))
    }

    /// Have the part written to a file.
    fn write(&mut self, file: &Path) -> Result<f64, Outcome> {
        if !self.can("export") {
            let row = self.row(Verdict::UnsupportedFeature, "kernel: export");
            return Err(Outcome::of(row, 0.0));
        }
        // What is there afterwards was written now.
        let _ = std::fs::remove_file(file);
        self.done(Request::Export {
            file: file.to_path_buf(),
        })
    }

    /// Save the part. Another kernel has to find it in the file, and it has to be here still.
    fn save(&mut self) -> Outcome {
        self.saved = (self.now.clone(), self.said.clone());
        let file = self.new_file("part");
        self.file.clone_from(&file);
        match self.write(&file) {
            Ok(ms) => {
                let mut row = self.read_by_another(file);
                if row.verdict.reproduced() {
                    row = worse(row, self.unchanged("saving it"));
                }
                Outcome::of(row, ms)
            }
            Err(outcome) => outcome,
        }
    }

    fn read_by_another(&self, file: PathBuf) -> Row {
        let config = self.config;
        let tol = &config.tolerances;
        let deflection = self.now.deflection(tol);
        let request = Request::Reference {
            id: self.id.to_owned(),
            files: vec![file],
            options: Options {
                deflection,
                mesh: true,
            },
        };
        let unreliable = |why: String| {
            let mut row = self.row(Verdict::ReferenceInvalid, "reader of the saved file");
            row.reason = Some(short(&why));
            row
        };
        let Some(reader) = &config.reference_adapter else {
            return unreliable("there is none".to_owned());
        };
        let body = match reader.call(&request, config.timeout) {
            Ok(Response::Ok { body }) => body,
            Ok(Response::Refused { reason, .. }) => {
                let mut row = self.row(Verdict::Mismatch, "saved file, another kernel refuses it");
                row.reason = Some(short(&reason));
                row.grade = Some(Grade::Wrong);
                return row;
            }
            other => return unreliable(format!("{other:?}")),
        };
        if let Err(why) = hold_to_meshes(reader, config, &request, &body, &mut Instant::now()) {
            return unreliable(why);
        }
        let reference = Reference::Analytic(self.now.clone());
        let judged = judge_measured(&body, None, &reference, tol, deflection, fnv1a(self.id));
        let mut row = self.row(Verdict::Match, "");
        keep(&mut row, judged, None, &body);
        hold_to_own_mesh(&mut row);
        about("saved file", row)
    }

    /// Go on with the file that was saved last, and so with the part as it was then.
    fn reopen(&mut self) -> Outcome {
        let before;
        (self.now, before) = self.saved.clone();
        match self.done(self.open_file(&self.file)) {
            Ok(ms) => Outcome::of(self.held(before.as_ref(), alike, "its file"), ms),
            Err(outcome) => outcome,
        }
    }

    /// Build another history in the same process. Nothing of the part before may stay.
    fn rebuild(&mut self, history: &History, expected: &Analytic) -> Outcome {
        self.now = expected.clone();
        self.open(Request::Open {
            id: self.id.to_owned(),
            history: Some(history.clone()),
            files: Vec::new(),
        })
    }

    fn step(&mut self, step: &Step) -> Outcome {
        match step {
            Step::Edit {
                features, expected, ..
            } => self.edit(features, expected),
            Step::Refuse { features, .. } => self.refuse(features),
            Step::Cancel {
                features,
                after_ms,
                expected,
                ..
            } => self.cancel(features, Duration::from_millis(*after_ms), expected),
            Step::Save => self.save(),
            Step::Reopen => self.reopen(),
            Step::Rebuild {
                history, expected, ..
            } => self.rebuild(history, expected),
        }
    }
}

/// The same row, with a cause that says what it is about.
fn about(what: &str, mut row: Row) -> Row {
    row.cause = row.cause.map(|cause| format!("{what}, {cause}"));
    row
}

/// How good a result is. The lowest is the worst.
fn rank(row: &Row) -> (u8, Option<u8>) {
    (row.verdict.rank(), row.grade.map(Grade::rank))
}

/// The worse of two looks at one step.
fn worse(first: Row, second: Row) -> Row {
    if rank(&second) < rank(&first) {
        second
    } else {
        first
    }
}

/// Whether the kernel says the same about a part twice.
fn still(before: &Body, after: &Body) -> bool {
    let counts = |b: &Body| (b.faces, b.edges, b.vertices, b.valid);
    counts(before) == counts(after) && near(before, after, STILL)
}

/// The same for a part that went through a file. There a round face may be cut in two, or two
/// faces be one, so the counts may be others.
fn alike(before: &Body, after: &Body) -> bool {
    near(before, after, FILED)
}

fn near(before: &Body, after: &Body, share: f64) -> bool {
    let near = |a: f64, b: f64| (a - b).abs() <= share * a.abs().max(b.abs());
    near(before.volume, after.volume)
        && near(before.area, after.area)
        && before.bbox.max_bound_difference(&after.bbox) <= share * before.bbox.diagonal()
}

/// Who wrote the file, if it is known whose it is. A kernel that said its name when the run began
/// need not say it again.
fn start_file(by: String, config: &Config, hello: &Result<Response, Failure>) -> Option<StartFile> {
    let now = match hello {
        Ok(Response::Hello { kernel, .. }) => Some(kernel),
        _ => None,
    };
    let kernel = config.kernel.as_ref().or(now)?;
    let own = plain_name(&by) == plain_name(kernel);
    Some(StartFile { by, own })
}

/// Run a job up to its first wrong step.
pub(crate) fn evaluate(mut out: Evaluated, job: Job, config: &Config) -> Evaluated {
    let id = out.row.id.clone();
    let started = Instant::now();
    if let Request::Open { history, .. } = &job.open {
        out.history.clone_from(history);
    }
    let first = out.history.as_ref().map_or(0, |h| h.features.len());
    let later: usize = job.steps.iter().map(|step| step.features().len()).sum();
    out.row.features = first + later;
    out.row.planned = Some(job.steps.len());
    let hello = config.adapter.call(&Request::Hello, config.timeout);
    out.row.start_file = job.by.and_then(|by| start_file(by, config, &hello));
    let mut without = |mut row: Row| {
        row.features = out.row.features;
        row.planned = out.row.planned;
        row.start_file = out.row.start_file.take();
        out.row = row;
    };
    let can = match hello {
        Ok(Response::Hello { jobs, .. }) => jobs,
        other => {
            without(failed(&id, other, started));
            return out;
        }
    };
    if JOB.iter().any(|request| !can.iter().any(|c| c == request)) {
        let cause = Some("kernel: jobs".to_owned());
        without(row(&id, Verdict::UnsupportedFeature, cause, started));
        return out;
    }
    let folder = match Folder::new() {
        Ok(folder) => folder,
        Err(why) => {
            let cause = Some("no folder for the files of the job".to_owned());
            let mut row = row(&id, Verdict::ReferenceInvalid, cause, started);
            row.reason = Some(short(&why));
            without(row);
            return out;
        }
    };
    let mut runner = Runner {
        config,
        id: &id,
        can,
        session: None,
        sent: Vec::new(),
        saved: (job.start.clone(), None),
        now: job.start,
        said: None,
        made: Vec::new(),
        no_finer: None,
        gone: None,
        file: folder.0.join("part.step"),
        files: 0,
        folder,
    };
    let mut steps = Vec::new();
    let mut worst: Option<Row> = None;
    let mut outcome = runner.open(job.open);
    let mut rest = job.steps.iter();
    let mut at = "start".to_owned();
    let (mut kind, mut name, mut asks) = ("start", None, Vec::new());
    loop {
        let row = *outcome.row;
        steps.push(StepRow {
            step: kind.to_owned(),
            name: name.take(),
            asks: std::mem::take(&mut asks),
            verdict: row.verdict,
            cause: row.cause.clone(),
            grade: row.grade,
            answer: outcome.answer,
            ended: outcome.ended,
            ms: outcome.ms,
        });
        let right = row.verdict.reproduced();
        // The report names the first step that is not as good as it could be. When all are, it
        // shows the part at the end.
        let tells = worst.as_ref().is_none_or(|worst| {
            let order = rank(&row).cmp(&rank(worst));
            order.is_lt() || (order.is_eq() && row.verdict == Verdict::Match)
        });
        if !right || tells {
            worst = Some(about(&at, row));
        }
        let Some(step) = rest.next().filter(|_| right) else {
            break;
        };
        kind = step.kind();
        name = step.name().map(str::to_owned);
        asks = step.asks();
        at = format!("step {} {kind}", steps.len());
        outcome = runner.step(step);
    }
    out.requests = std::mem::take(&mut runner.sent);
    if let Some(row) = worst {
        without(row);
    }
    out.row.reference = Some("analytic".to_owned());
    out.row.ms = steps.iter().map(|step| step.ms).sum();
    out.row.steps = steps;
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn what_is_done_once_more_has_no_less_time_than_before() {
        let options = Options {
            deflection: 0.1,
            mesh: true,
        };
        let look = Request::Measure { options };
        let minutes = |n: u64| Duration::from_secs(60 * n);
        // A finer mesh has up to ten minutes, and a first one has the limit of a case.
        for (limit, expected) in [(1, 5), (5, 10), (30, 30)] {
            assert_eq!(once_more(&look, minutes(limit)), minutes(expected));
            assert_eq!(once_more(&Request::Cancel, minutes(limit)), minutes(limit));
        }
    }
}
