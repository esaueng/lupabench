//! The ledger: one row per case, the score, the Markdown report, and the
//! baseline gate.

use std::collections::BTreeMap;

use serde::{Deserialize, Serialize};

use crate::corpus::{is_holdout, shown};
use crate::geom::Aabb;
use crate::judge::{Comparison, Fault, Grade, INVALID_RESULT, Verdict};
use crate::measure::{Estimate, Own};
use crate::protocol::{Body, Refuser};

/// Ledger format tag.
pub const LEDGER_FORMAT: &str = "lupabench.ledger/1";
/// Baseline format tag.
pub const BASELINE_FORMAT: &str = "lupabench.baseline/1";

/// Cut a kernel message to one short line.
#[must_use]
pub fn short(text: &str) -> String {
    let line = text.lines().next().unwrap_or_default().trim();
    if line.chars().count() > 240 {
        let cut: String = line.chars().take(240).collect();
        format!("{cut}…")
    } else {
        line.to_owned()
    }
}

/// The result's measured properties, without its mesh.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Measured {
    /// Volume, mm³.
    pub volume: f64,
    /// Area, mm².
    pub area: f64,
    /// Box.
    pub bbox: Aabb,
    /// Faces, edges, vertices.
    pub fev: [usize; 3],
    /// Faces by surface kind.
    pub face_kinds: BTreeMap<String, usize>,
    /// The kernel's own validity verdict.
    pub valid: bool,
    /// Kernel time, ms.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ms: Option<f64>,
}

impl Measured {
    /// From a protocol body.
    #[must_use]
    pub fn of(body: &Body) -> Self {
        Self {
            volume: body.volume,
            area: body.area,
            bbox: body.bbox,
            fev: [body.faces, body.edges, body.vertices],
            face_kinds: body.face_kinds.clone(),
            valid: body.valid,
            ms: body.ms,
        }
    }
}

/// How a request that must be refused was answered.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Answer {
    /// The kernel refused it.
    RefusedByKernel,
    /// The adapter refused it, and the kernel never saw it.
    RefusedByAdapter,
    /// It was refused, and the adapter does not say by whom.
    Refused,
    /// It was refused, and the part that was there is another one now.
    Changed,
    /// It was refused, and the part that was there is not shown any more. Nobody can see whether
    /// it has changed.
    NotShown,
    /// A part came back that the kernel calls valid.
    Valid,
    /// A part came back that the kernel itself calls invalid. Or the kernel calls an edit of a live
    /// part done, and then refuses to show the part.
    Invalid,
    /// A crash, a timeout, or a step that the adapter does not attempt.
    Nothing,
    /// It was never asked, because the part that it is about was not right.
    NotAsked,
}

impl Answer {
    /// The columns of the report, and whether only a part that was there before can fill them.
    const COLUMNS: [(&'static str, bool); 10] = [
        ("Refused by the kernel", false),
        ("By the adapter", false),
        ("Not said by whom", false),
        ("Twin not built either", false),
        ("Refused, and the part changed", true),
        ("Refused, and the part not shown again", true),
        ("Part called valid", false),
        ("Part called invalid", false),
        ("No answer", false),
        ("Not asked, as the part was not right", true),
    ];

    /// Its column. A refusal says nothing when the possible twin is not built either.
    const fn column(self, built: bool) -> usize {
        match self {
            Self::Changed => 4,
            Self::NotShown => 5,
            Self::Valid => 6,
            Self::Invalid => 7,
            Self::Nothing => 8,
            Self::NotAsked => 9,
            _ if !built => 3,
            Self::RefusedByKernel => 0,
            Self::RefusedByAdapter => 1,
            Self::Refused => 2,
        }
    }
}

/// A request that must be refused.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct MustRefuse {
    /// Its id in `docs/test-parts.md`, such as `N3`.
    pub request: String,
    /// The answer.
    pub answer: Answer,
}

/// How a step that was given up came to its end.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Ended {
    /// The kernel heard the cancel, and kept its part.
    Kernel,
    /// Its process was ended, and a new one opened a saved copy.
    Restart,
    /// The edit was finished before anybody could stop it.
    Finished,
}

/// One step of a job.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct StepRow {
    /// What kind of step: `start`, `edit`, `refuse`, `cancel`, `save`, `reopen` or
    /// `rebuild`.
    pub step: String,
    /// Its name in the job.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub name: Option<String>,
    /// Whether the part is right after it.
    pub verdict: Verdict,
    /// Why not.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cause: Option<String>,
    /// How good the part is.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub grade: Option<Grade>,
    /// For something impossible: how it was answered.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub answer: Option<Answer>,
    /// For a cancelled step: how it ended.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub ended: Option<Ended>,
    /// Wall time, ms, without the look at the part. For a cancelled step the time from the
    /// cancel until the part is usable again.
    pub ms: f64,
}

/// One case's row.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Row {
    /// Case id.
    pub id: String,
    /// The verdict.
    pub verdict: Verdict,
    /// The cause class (stable, for grouping).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub cause: Option<String>,
    /// How good the returned part is. It never changes the verdict. Absent when
    /// no part came back, when the reference is only a box, and in older ledgers.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub grade: Option<Grade>,
    /// What is wrong with a graded part that is not right. It changes no verdict.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub fault: Option<Fault>,
    /// Who refused, when a refusal came back and the adapter says so.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub refused_by: Option<Refuser>,
    /// For a request that must be refused: which kind it is, and how it was answered.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub must_refuse: Option<MustRefuse>,
    /// Detail (a kernel message).
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reason: Option<String>,
    /// What the result was compared with: `box`, `brep`, `brep (self-read)`.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub reference: Option<String>,
    /// The measured differences.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub comparison: Option<Comparison>,
    /// The result's properties.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub result: Option<Measured>,
    /// For a job: its steps, up to the first one that is wrong. The rest of the row is about
    /// that one, or about the worst of those that are right.
    #[serde(default, skip_serializing_if = "Vec::is_empty")]
    pub steps: Vec<StepRow>,
    /// History feature count.
    #[serde(default)]
    pub features: usize,
    /// Wall time for the case, ms.
    pub ms: f64,
}

impl Row {
    /// The numbers of the kernel that the part's own mesh proves wrong.
    pub fn contradicts(&self) -> impl Iterator<Item = &str> {
        let own = self.comparison.as_ref().and_then(|c| c.own.as_ref());
        own.into_iter()
            .flat_map(|o| o.contradicts.iter().map(String::as_str))
    }
}

/// Settings that must agree across candidate revisions.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Experiment {
    /// Suite and task.
    pub suite: String,
    /// SHA-256 of the pinned manifest or the selected ABC inputs and histories.
    pub manifest: Option<String>,
    /// Reference adapter identity or analytic mode.
    pub reader: String,
    /// Hash of the reference executable, if used.
    pub reader_digest: Option<String>,
    /// Geometry rules revision.
    pub judge: String,
    /// Relative mesh deflection.
    pub deflection: String,
    /// Budget per request.
    pub timeout_ms: u128,
    /// Zero-based shard and total.
    pub shard: Option<(usize, usize)>,
}

/// A run's settings, recorded with it.
#[derive(Debug, Clone, Default, PartialEq, Eq, Serialize, Deserialize)]
pub struct RunInfo {
    /// Corpus name.
    pub corpus: String,
    /// Split.
    pub split: String,
    /// Selection seed.
    pub seed: u64,
    /// Requested count (`None`: all).
    pub count: Option<usize>,
    /// Kernel name and version from the adapter's hello.
    pub kernel: String,
    /// Candidate fingerprint. May differ between regression runs, never between shards.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub build: Option<String>,
    /// Additional provenance for qualified runs. Legacy default box runs omit it.
    #[serde(default, skip_serializing_if = "Option::is_none")]
    pub experiment: Option<Experiment>,
    /// Reference kind: box, analytic or brep.
    pub reference: String,
}

/// A whole run.
#[derive(Debug, Clone, PartialEq, Serialize, Deserialize)]
pub struct Ledger {
    /// [`LEDGER_FORMAT`].
    pub format: String,
    /// Settings.
    pub run: RunInfo,
    /// Rows, sorted by id.
    pub rows: Vec<Row>,
}

/// The score.
#[derive(Debug, Clone, Default, PartialEq, Serialize, Deserialize)]
pub struct Score {
    /// Cases run.
    pub total: usize,
    /// Cases the reference supports (total less reference-invalid).
    pub scored: usize,
    /// Count per verdict.
    pub verdicts: BTreeMap<String, usize>,
    /// Match + match-loose over scored, percent.
    pub reproduced_percent: f64,
    /// Match over scored, percent.
    pub strict_percent: f64,
}

impl Ledger {
    /// A ledger with rows sorted by id.
    #[must_use]
    pub fn new(run: RunInfo, mut rows: Vec<Row>) -> Self {
        rows.sort_by(|a, b| a.id.cmp(&b.id));
        Self {
            format: LEDGER_FORMAT.to_owned(),
            run,
            rows,
        }
    }

    /// The score.
    #[must_use]
    #[allow(clippy::cast_precision_loss)]
    pub fn score(&self) -> Score {
        let mut verdicts: BTreeMap<String, usize> = Verdict::ALL
            .iter()
            .map(|v| (v.name().to_owned(), 0))
            .collect();
        for row in &self.rows {
            *verdicts.entry(row.verdict.name().to_owned()).or_default() += 1;
        }
        let total = self.rows.len();
        let invalid = verdicts[Verdict::ReferenceInvalid.name()];
        let scored = total - invalid;
        let reproduced = verdicts[Verdict::Match.name()] + verdicts[Verdict::MatchLoose.name()];
        let percent = |n: usize| {
            if scored == 0 {
                0.0
            } else {
                100.0 * n as f64 / scored as f64
            }
        };
        Score {
            total,
            scored,
            reproduced_percent: percent(reproduced),
            strict_percent: percent(verdicts[Verdict::Match.name()]),
            verdicts,
        }
    }

    /// Causes per verdict, most frequent first.
    #[must_use]
    pub fn causes(&self, verdict: Verdict) -> Vec<(String, usize)> {
        let mut counts: BTreeMap<String, usize> = BTreeMap::new();
        for row in self.rows.iter().filter(|r| r.verdict == verdict) {
            *counts.entry(cause_class(row)).or_default() += 1;
        }
        let mut out: Vec<(String, usize)> = counts.into_iter().collect();
        out.sort_by(|a, b| b.1.cmp(&a.1).then_with(|| a.0.cmp(&b.0)));
        out
    }

    /// Results the candidate returned but reported as invalid, by its own
    /// reason, most frequent first: how many have the reference's shape
    /// strictly, loosely, not at all, and how many were not measured.
    #[must_use]
    pub fn uncertified(&self) -> Vec<(String, [usize; 4])> {
        let mut counts: BTreeMap<String, [usize; 4]> = BTreeMap::new();
        for row in self.rows.iter().filter(|r| r.verdict == Verdict::Mismatch) {
            let Some((INVALID_RESULT, reason)) =
                row.cause.as_deref().and_then(|c| c.split_once(':'))
            else {
                continue;
            };
            let shape = match row.comparison.as_ref().and_then(|c| c.uncertified) {
                Some(Verdict::Match) => 0,
                Some(Verdict::MatchLoose) => 1,
                Some(_) => 2,
                None => 3,
            };
            counts.entry(normalize(reason.trim())).or_default()[shape] += 1;
        }
        let mut out: Vec<(String, [usize; 4])> = counts.into_iter().collect();
        out.sort_by(|a, b| {
            let total = |n: &[usize; 4]| n.iter().sum::<usize>();
            total(&b.1).cmp(&total(&a.1)).then_with(|| a.0.cmp(&b.0))
        });
        out
    }

    /// Results whose verdict is a match although a test point or their own mesh shows
    /// that they are wrong, in the ledger's order.
    #[must_use]
    pub fn wrong_matches(&self) -> Vec<&str> {
        self.rows
            .iter()
            .filter(|r| r.verdict.reproduced() && r.grade == Some(Grade::Wrong))
            .map(|r| r.id.as_str())
            .collect()
    }

    /// The report's section on who refused, and on requests that must be refused. Empty
    /// when the adapter refused nothing itself and there are no such requests.
    fn refusals_markdown(&self) -> String {
        use std::fmt::Write as _;
        let mut s = String::new();
        let by_adapter =
            |r: &&Row| r.verdict == Verdict::Refused && r.refused_by == Some(Refuser::Adapter);
        let by_adapter = self.rows.iter().filter(by_adapter).count();
        if by_adapter > 0 {
            let _ = writeln!(
                s,
                "\nIn {by_adapter} of the refused cases the adapter refused, and the kernel was not asked."
            );
        }
        let mut counts: BTreeMap<&str, [usize; Answer::COLUMNS.len()]> = BTreeMap::new();
        for row in &self.rows {
            if let Some(asked) = &row.must_refuse {
                let column = asked.answer.column(row.verdict.reproduced());
                counts.entry(&asked.request).or_default()[column] += 1;
            }
        }
        if counts.is_empty() {
            return s;
        }
        // Without a part that was there before, nothing shows whether it has changed.
        let live = self.rows.iter().any(|r| !r.steps.is_empty());
        let columns = || {
            let all = Answer::COLUMNS.iter().enumerate();
            all.filter(|(_, (_, only_live))| live || !only_live)
        };
        let unharmed = if live {
            " and the part that was there before is unchanged"
        } else {
            ""
        };
        let names: Vec<&str> = columns().map(|(_, (name, _))| *name).collect();
        let _ = writeln!(
            s,
            "\n## Requests that must be refused\n\nNo part can answer these. A refusal counts when the possible twin of the request is built{unharmed}. It is a strict match only when the adapter says that the kernel refused.\n\n| Request | {} |\n|---|{}",
            names.join(" | "),
            "---:|".repeat(names.len())
        );
        for (request, n) in counts {
            let cells: Vec<String> = columns().map(|(i, _)| n[i].to_string()).collect();
            let _ = writeln!(s, "| {request} | {} |", cells.join(" | "));
        }
        s
    }

    /// The report's section on jobs. Empty when there are none.
    fn jobs_markdown(&self) -> String {
        use std::fmt::Write as _;
        let mut s = String::new();
        let jobs: Vec<&Row> = self.rows.iter().filter(|r| !r.steps.is_empty()).collect();
        if jobs.is_empty() {
            return s;
        }
        let right = jobs.iter().filter(|r| r.verdict.reproduced()).count();
        let _ = writeln!(
            s,
            "\n## Jobs\n\n{right} of {} jobs are right after every step. A job ends with its first wrong step.\n\n| Step | Right | Wrong | Median time | Longest |\n|---|---:|---:|---:|---:|",
            jobs.len()
        );
        let steps = || jobs.iter().flat_map(|r| &r.steps);
        let times = |of: &dyn Fn(&&StepRow) -> bool| {
            let mut all: Vec<f64> = steps().filter(of).map(|step| step.ms).collect();
            all.sort_by(f64::total_cmp);
            let at = |i: usize| {
                all.get(i)
                    .map_or_else(|| "–".to_owned(), |ms| format!("{ms:.0} ms"))
            };
            let last = all.len().saturating_sub(1);
            format!("{} | {}", at(last / 2), at(last))
        };
        for kind in ["start", "edit", "refuse", "cancel", "save", "reopen"] {
            let of = |right: bool| {
                let found = steps().filter(|step| step.step == kind);
                found
                    .filter(|step| step.verdict.reproduced() == right)
                    .count()
            };
            if of(true) + of(false) > 0 {
                let times = times(&|step| step.step == kind && step.verdict.reproduced());
                let _ = writeln!(s, "| {kind} | {} | {} | {times} |", of(true), of(false));
            }
        }
        let given_up = steps().filter(|step| step.ended.is_some()).count();
        if given_up == 0 {
            return s;
        }
        let _ = writeln!(
            s,
            "\n{given_up} steps were given up. The time is from the cancel until the part was usable again, or how long a finished edit took.\n\n| How it ended | Steps | Median time | Longest |\n|---|---:|---:|---:|"
        );
        for (ended, text) in [
            (Ended::Kernel, "The kernel stopped and kept its part"),
            (Ended::Restart, "A new process opened a saved copy"),
            (Ended::Finished, "The edit was finished first"),
        ] {
            let count = steps().filter(|step| step.ended == Some(ended)).count();
            if count > 0 {
                let times = times(&|step| step.ended == Some(ended));
                let _ = writeln!(s, "| {text} | {count} | {times} |");
            }
        }
        s
    }

    /// The report's section on grades, empty when nothing was graded.
    fn grades_markdown(&self) -> String {
        use std::fmt::Write as _;
        let mut s = String::new();
        let count = |g: Grade| self.rows.iter().filter(|r| r.grade == Some(g)).count();
        let graded = self.rows.iter().filter(|r| r.grade.is_some()).count();
        if graded == 0 {
            return s;
        }
        let points = || {
            let comparisons = self.rows.iter().filter_map(|r| r.comparison.as_ref());
            comparisons.filter_map(|c| c.test_points.as_ref())
        };
        let _ = writeln!(
            s,
            "\n## Grades\n\nHow good the {graded} returned parts are. {} of them were also checked at test points from the design; {} of those have a point that their mesh cannot settle. Grades change no verdict.\n\n| Grade | Parts |\n|---|---:|",
            points().count(),
            points().filter(|p| !p.undecided.is_empty()).count()
        );
        for g in Grade::ALL {
            let _ = writeln!(s, "| {} | {} |", g.name(), count(g));
        }
        let hidden = self.wrong_matches();
        if !hidden.is_empty() {
            let _ = writeln!(
                s,
                "\n**{} parts match by verdict and are wrong at a test point or in their own mesh.**",
                hidden.len()
            );
            s.push_str(&named(hidden.into_iter().map(|id| (id, String::new()))));
        }
        s
    }

    /// The report's section on what is wrong with the parts, and on the numbers that the
    /// kernel reports. Empty when no mesh was measured.
    fn numbers_markdown(&self) -> String {
        use std::fmt::Write as _;
        let mut s = String::new();
        let comparisons = || self.rows.iter().filter_map(|r| r.comparison.as_ref());
        let own: Vec<_> = comparisons().filter_map(|c| c.own.as_ref()).collect();
        if own.is_empty() && comparisons().all(|c| c.unmeasured.is_none()) {
            return s;
        }
        let accuracy = |of: fn(&Own) -> Estimate| {
            let all = own.iter().map(|o| of(o).relative());
            let mut all: Vec<f64> = all.filter(|a| a.is_finite()).collect();
            if all.is_empty() {
                return "no accuracy at all".to_owned();
            }
            all.sort_by(f64::total_cmp);
            let (middle, last) = (all[all.len() / 2], all[all.len() - 1]);
            format!(
                "{} in half of them and {} in the worst",
                percent(middle),
                percent(last)
            )
        };
        s.push_str("\n## The kernel's own numbers\n\n");
        if own.is_empty() {
            s.push_str("No part was measured.\n");
        } else {
            let _ = writeln!(
                s,
                "The meshes of {} parts were measured. They give the volume to {}, and the area to {}. The ledger has the accuracy for each part.",
                own.len(),
                accuracy(|o| o.volume),
                accuracy(|o| o.area),
            );
        }
        let mut reasons: BTreeMap<(&str, String), usize> = BTreeMap::new();
        for c in comparisons() {
            let Some(why) = c.unmeasured.as_deref() else {
                continue;
            };
            // After a colon comes the kernel's own text, which may name a file or a case.
            let why = normalize(why.split(':').next().unwrap_or_default());
            let what = if c.own.is_none() {
                "Not measured"
            } else {
                "Measured without the finest mesh"
            };
            *reasons.entry((what, why)).or_default() += 1;
        }
        for ((what, why), n) in reasons {
            let _ = writeln!(s, "{what}: {n}, because {why}.");
        }
        let wrong = self
            .rows
            .iter()
            .filter(|r| r.contradicts().next().is_some());
        let wrong: Vec<&Row> = wrong.collect();
        if own.is_empty() {
            // Nothing is known about them.
        } else if wrong.is_empty() {
            s.push_str(
                "\nNo mesh contradicts a volume, an area or a box that the kernel reports.\n",
            );
        } else {
            let _ = writeln!(
                s,
                "\n**The mesh contradicts a number that the kernel reports in {} of them.**",
                wrong.len()
            );
            s.push_str(&named(wrong.iter().map(|r| {
                let numbers: Vec<&str> = r.contradicts().collect();
                (r.id.as_str(), format!(" ({})", numbers.join(", ")))
            })));
        }
        let count = |f| self.rows.iter().filter(|r| r.fault == Some(f)).count();
        if Fault::ALL.into_iter().any(|f| count(f) > 0) {
            s.push_str(
                "\n| What is wrong with the parts that are not right | Parts |\n|---|---:|\n",
            );
            for f in Fault::ALL {
                let _ = writeln!(s, "| {} | {} |", f.text(), count(f));
            }
        }
        s
    }

    /// The report's section on bodies that their own kernel calls invalid.
    fn uncertified_markdown(&self) -> String {
        use std::fmt::Write as _;
        let mut s = String::new();
        let uncertified = self.uncertified();
        if !uncertified.is_empty() {
            let _ = writeln!(
                s,
                "\n## Returned but not certified\n\nThe kernel called these bodies invalid, so each one is a mismatch above. Their measured shape is evidence only.\n\n| Kernel's reason | Shape strict | Shape loose | Shape differs | Not measured |\n|---|---:|---:|---:|---:|"
            );
            let all: [usize; 4] = std::array::from_fn(|k| uncertified.iter().map(|r| r.1[k]).sum());
            let rows = std::iter::once(("All reasons", &all))
                .chain(uncertified.iter().take(15).map(|(r, n)| (r.as_str(), n)));
            for (reason, [strict, loose, differs, unknown]) in rows {
                let _ = writeln!(
                    s,
                    "| {} | {strict} | {loose} | {differs} | {unknown} |",
                    reason.replace('|', "\\|")
                );
            }
        }
        s
    }

    /// The Markdown report.
    #[must_use]
    pub fn markdown(&self) -> String {
        use std::fmt::Write as _;
        let score = self.score();
        let mut s = String::new();
        let _ = writeln!(s, "# lupabench run\n");
        let _ = writeln!(
            s,
            "Corpus `{}`, split `{}`, seed {}, {} cases; kernel {}; reference: {}.\n",
            self.run.corpus,
            self.run.split,
            self.run.seed,
            score.total,
            self.run.kernel,
            self.run.reference
        );
        let impossible = self.rows.iter().any(|r| r.must_refuse.is_some());
        let _ = writeln!(
            s,
            "**{}: {:.1}%** ({} of {} scored; strict match {:.1}%).\n",
            if impossible {
                "Impossible requests refused"
            } else if self.rows.iter().any(|r| !r.steps.is_empty()) {
                "Jobs right after every step"
            } else {
                "Reference parts reproduced"
            },
            score.reproduced_percent,
            score.verdicts[Verdict::Match.name()] + score.verdicts[Verdict::MatchLoose.name()],
            score.scored,
            score.strict_percent
        );
        let conversion = self
            .rows
            .iter()
            .filter(|r| {
                r.verdict == Verdict::UnsupportedFeature
                    && r.cause
                        .as_deref()
                        .is_some_and(|c| c.starts_with("history:"))
            })
            .count();
        let attempted = score.scored - conversion;
        let reproduced =
            score.verdicts[Verdict::Match.name()] + score.verdicts[Verdict::MatchLoose.name()];
        let _ = writeln!(
            s,
            "Candidate reproduced {reproduced} of {attempted} attempted cases. Unsupported histories before execution: {conversion}. Excluded references or inputs: {}.\n",
            score.total - score.scored
        );
        if let Some(spec) = &self.run.experiment {
            let _ = writeln!(
                s,
                "Task `{}`, reference reader `{}`, judge `{}`.\n",
                spec.suite, spec.reader, spec.judge
            );
        }
        let _ = writeln!(s, "| Verdict | Cases |\n|---|---:|");
        for v in Verdict::ALL {
            let _ = writeln!(s, "| {} | {} |", v.name(), score.verdicts[v.name()]);
        }
        s.push_str(&self.refusals_markdown());
        s.push_str(&self.jobs_markdown());
        s.push_str(&self.grades_markdown());
        s.push_str(&self.numbers_markdown());
        for v in Verdict::ALL.into_iter().filter(|v| *v != Verdict::Match) {
            let causes = self.causes(v);
            if causes.is_empty() {
                continue;
            }
            let _ = writeln!(s, "\n## {}\n\n| Cause | Cases |\n|---|---:|", v.name());
            for (cause, n) in causes.iter().take(15) {
                let _ = writeln!(s, "| {} | {n} |", cause.replace('|', "\\|"));
            }
        }
        s.push_str(&self.uncertified_markdown());
        let mut times: Vec<f64> = self.rows.iter().map(|r| r.ms).collect();
        times.sort_by(f64::total_cmp);
        if !times.is_empty() {
            let at = |q: f64| {
                #[allow(
                    clippy::cast_possible_truncation,
                    clippy::cast_sign_loss,
                    clippy::cast_precision_loss
                )]
                let i = ((times.len() - 1) as f64 * q).round() as usize;
                times[i]
            };
            let _ = writeln!(
                s,
                "\nCase wall time: median {:.0} ms, p90 {:.0} ms, max {:.0} ms.",
                at(0.5),
                at(0.9),
                at(1.0)
            );
        }
        s
    }
}

/// The first cases of a list by name, each with a remark. A held-out case is counted
/// elsewhere. Its name would invite a look at it.
fn named<'a>(cases: impl Iterator<Item = (&'a str, String)>) -> String {
    let mut names: Vec<String> = cases
        .filter(|(id, _)| !is_holdout(id))
        .map(|(id, remark)| format!("{id}{remark}"))
        .collect();
    if names.is_empty() {
        return String::new();
    }
    let more = if names.len() > 15 { " and more" } else { "" };
    names.truncate(15);
    format!("Development cases: {}{more}.\n", names.join(", "))
}

/// A share with one or two digits that count.
fn percent(share: f64) -> String {
    let text = format!("{:.1e}", 100.0 * share);
    let value: f64 = text.parse().unwrap_or(f64::NAN);
    if value >= 1e-4 {
        format!("{value}%")
    } else {
        "under 0.0001%".to_owned()
    }
}

/// A row's cause, grouped: numbers and handles are cut out so one failure
/// mode is one class.
#[must_use]
pub fn cause_class(row: &Row) -> String {
    // Any part of it can be the kernel's own words, also the name of a stage or a feature.
    let cause = normalize(row.cause.as_deref().unwrap_or_default());
    let base = cause
        .split(':')
        .next()
        .unwrap_or_default()
        .trim()
        .to_owned();
    match row.verdict {
        Verdict::Refused | Verdict::Crash => {
            let reason = row.reason.as_deref().map(normalize).unwrap_or_default();
            if reason.is_empty() {
                cause
            } else {
                format!("{cause}: {reason}")
            }
        }
        Verdict::UnsupportedFeature | Verdict::ReferenceInvalid => cause,
        _ => base,
    }
}

/// Drop digits and quoted ids from a message so messages differing only in
/// numbers group together.
fn normalize(text: &str) -> String {
    let mut out = String::new();
    let mut last_hash = false;
    for c in text.chars() {
        if c.is_numeric() || c == '.' && last_hash {
            if !last_hash {
                out.push('#');
                last_hash = true;
            }
        } else {
            out.push(c);
            last_hash = false;
        }
    }
    out.chars().take(120).collect()
}

/// The committed baseline: each case's verdict, and the grades that are not right.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Baseline {
    /// [`BASELINE_FORMAT`].
    pub format: String,
    /// The run it records.
    pub run: RunInfo,
    /// Verdict per case id.
    #[serde(deserialize_with = "read_cases")]
    pub cases: BTreeMap<String, Verdict>,
    /// The grade of every returned part that is not right. Absent when the run graded
    /// nothing, and in a baseline from before grades were kept: nobody knows them then.
    #[serde(
        default,
        deserialize_with = "read_grades",
        skip_serializing_if = "Option::is_none"
    )]
    pub grades: Option<BTreeMap<String, Grade>>,
}

fn read_grades<'de, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<Option<BTreeMap<String, Grade>>, D::Error> {
    read_cases(deserializer).map(Some)
}

// Serde's ordinary map reader silently replaces repeated JSON keys.
fn read_cases<'de, V: Deserialize<'de>, D: serde::Deserializer<'de>>(
    deserializer: D,
) -> Result<BTreeMap<String, V>, D::Error> {
    struct Cases<V>(std::marker::PhantomData<V>);
    impl<'de, V: Deserialize<'de>> serde::de::Visitor<'de> for Cases<V> {
        type Value = BTreeMap<String, V>;

        fn expecting(&self, f: &mut std::fmt::Formatter<'_>) -> std::fmt::Result {
            f.write_str("one value per unique case id")
        }

        fn visit_map<A: serde::de::MapAccess<'de>>(
            self,
            mut map: A,
        ) -> Result<Self::Value, A::Error> {
            let mut cases = BTreeMap::new();
            while let Some((id, value)) = map.next_entry::<String, V>()? {
                if cases.contains_key(&id) {
                    return Err(serde::de::Error::custom(format!(
                        "duplicate case id {} in baseline",
                        shown(&id)
                    )));
                }
                cases.insert(id, value);
            }
            Ok(cases)
        }
    }
    deserializer.deserialize_map(Cases(std::marker::PhantomData))
}

fn unique_rows(ledger: &Ledger) -> Result<BTreeMap<&str, &Row>, String> {
    let mut rows = BTreeMap::new();
    for row in &ledger.rows {
        if rows.insert(row.id.as_str(), row).is_some() {
            return Err(format!("duplicate case id {} in ledger", shown(&row.id)));
        }
    }
    Ok(rows)
}

impl Baseline {
    /// The baseline of a ledger known to have one row per case.
    ///
    /// # Panics
    ///
    /// If case ids repeat. Use [`Self::try_of`] for external ledgers.
    #[must_use]
    pub fn of(ledger: &Ledger) -> Self {
        Self::try_of(ledger).expect("a baseline requires unique case ids")
    }

    /// Build a baseline without silently overwriting a verdict.
    ///
    /// # Errors
    ///
    /// When the ledger has duplicate case ids.
    pub fn try_of(ledger: &Ledger) -> Result<Self, String> {
        if ledger.format != LEDGER_FORMAT
            || (ledger
                .run
                .experiment
                .as_ref()
                .is_some_and(|e| e.manifest.is_some())
                && !ledger
                    .rows
                    .iter()
                    .any(|row| row.verdict != Verdict::ReferenceInvalid))
        {
            return Err("unsupported ledger or no qualified suite cases".into());
        }
        let rows = unique_rows(ledger)?;
        // A box says too little for a grade, and older ledgers have none.
        let graded = ledger.run.reference != "box"
            && ledger
                .rows
                .iter()
                .all(|row| row.result.is_none() || row.grade.is_some());
        let grades = rows.iter().filter_map(|(id, row)| {
            let grade = row.grade.filter(|g| *g != Grade::Right)?;
            Some(((*id).to_owned(), grade))
        });
        Ok(Self {
            format: BASELINE_FORMAT.to_owned(),
            run: ledger.run.clone(),
            grades: graded.then(|| grades.collect()),
            cases: rows
                .into_iter()
                .map(|(id, row)| (id.to_owned(), row.verdict))
                .collect(),
        })
    }

    /// What a kernel is held to that has to get every case of the ledger right.
    #[must_use]
    pub fn strict(ledger: &Ledger) -> Self {
        let ids = ledger.rows.iter().map(|row| row.id.clone());
        Self {
            format: BASELINE_FORMAT.to_owned(),
            run: ledger.run.clone(),
            cases: ids.map(|id| (id, Verdict::Match)).collect(),
            grades: Some(BTreeMap::new()),
        }
    }
}

/// Which way a case changed.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
#[serde(rename_all = "kebab-case")]
pub enum Way {
    /// The verdict or the grade fell, the case is missing, or its answer is wrong and was not.
    Worse,
    /// The verdict or the grade rose.
    Better,
    /// Another verdict of the same rank, such as a crash in place of a wrong part.
    Even,
    /// The reference became usable or unusable, so the two results do not compare.
    Reference,
}

/// A case whose result changed.
#[derive(Debug, Clone, PartialEq, Eq, Serialize, Deserialize)]
pub struct Change {
    /// Case id.
    pub id: String,
    /// Better or worse.
    pub way: Way,
    /// The verdict before. Absent for a case that is not in the baseline.
    pub was: Option<Verdict>,
    /// The verdict now. Absent for a missing case.
    pub now: Option<Verdict>,
    /// The grade before, where it is known.
    pub was_grade: Option<Grade>,
    /// The grade now.
    pub now_grade: Option<Grade>,
    /// The cause now.
    pub cause: Option<String>,
    /// The cause without the numbers in it, so that one failure mode is one class.
    pub class: Option<String>,
}

impl Change {
    /// Whether the gate fails on it.
    #[must_use]
    pub const fn fails(&self) -> bool {
        matches!(self.way, Way::Worse | Way::Reference)
    }

    fn line(&self) -> String {
        let id = &self.id;
        let cause = self.cause.as_deref();
        // A kernel's own words can go over several lines.
        let cause = cause
            .map(|c| format!(" ({})", short(c)))
            .unwrap_or_default();
        match (self.was, self.now) {
            (Some(was), None) => format!("{id}: missing (baseline {})", was.name()),
            (None, Some(now)) => format!("{id}: new {} (not in baseline)", now.name()),
            (Some(was), Some(now)) if self.way == Way::Worse && now.rank() >= was.rank() => {
                // Only the grade says why.
                let graded = |v: Verdict, g: Option<Grade>| {
                    g.map_or_else(
                        || v.name().into(),
                        |g| format!("{}, {}", v.name(), g.name()),
                    )
                };
                let was = graded(was, self.was_grade);
                format!("{id}: {was} -> {}{cause}", graded(now, self.now_grade))
            }
            (Some(was), Some(now)) => format!("{id}: {} -> {}{cause}", was.name(), now.name()),
            (None, None) => id.clone(),
        }
    }
}

/// Cases that are better than in the baseline. Until the baseline is refreshed, the gate
/// would let them fall back.
#[must_use]
pub fn improved(ledger: &Ledger, baseline: &Baseline) -> usize {
    let better = |found: Vec<Change>| found.iter().filter(|c| c.way == Way::Better).count();
    changes(ledger, baseline).map_or(0, better)
}

/// Every case whose result is not that of the baseline, in the order of their ids. A case
/// that the baseline does not have is listed only when it is a mismatch or a crash.
///
/// # Errors
///
/// When the two are not results of the same experiment.
pub fn changes(ledger: &Ledger, baseline: &Baseline) -> Result<Vec<Change>, String> {
    let rows = unique_rows(ledger)?;
    let a = &ledger.run;
    let b = &baseline.run;
    if ledger.format != LEDGER_FORMAT
        || baseline.format != BASELINE_FORMAT
        || a.reference != b.reference
        || a.split != b.split
        || a.seed != b.seed
        || a.experiment != b.experiment
        || (a.reference == "brep"
            && !a
                .experiment
                .as_ref()
                .is_some_and(|s| s.manifest.is_some() && s.reader_digest.is_some()))
        || a.kernel.split_whitespace().next() != b.kernel.split_whitespace().next()
    {
        let kernel = a.kernel.split_whitespace().next() == b.kernel.split_whitespace().next();
        return Err(if kernel {
            "incompatible benchmark settings or unknown reference provenance".into()
        } else {
            format!("results of two kernels: {} and {}", b.kernel, a.kernel)
        });
    }
    if a.experiment.as_ref().is_some_and(|s| s.manifest.is_some())
        && (a.count != b.count || rows.is_empty() || rows.len() != baseline.cases.len())
    {
        return Err("incompatible suite selection".into());
    }
    let mut found = Vec::new();
    for (id, &was) in &baseline.cases {
        let row = rows.get(id.as_str()).copied();
        let was_grade = baseline.grades.as_ref().and_then(|grades| {
            let graded = was.reproduced() && row.is_some_and(|r| r.grade.is_some());
            let known = grades.get(id).copied();
            known.or_else(|| graded.then_some(Grade::Right))
        });
        let way = row.map_or(Some(Way::Worse), |row| {
            way(was, was_grade, row, baseline.grades.is_some())
        });
        if let Some(way) = way {
            found.push(change(id, way, Some(was), was_grade, row));
        }
    }
    for row in &ledger.rows {
        if !baseline.cases.contains_key(&row.id)
            && matches!(row.verdict, Verdict::Mismatch | Verdict::Crash)
        {
            found.push(change(&row.id, Way::Worse, None, None, Some(row)));
        }
    }
    Ok(found)
}

/// Which way one case changed, if it did. `graded`: the grades before are known.
fn way(was: Verdict, was_grade: Option<Grade>, row: &Row, graded: bool) -> Option<Way> {
    let now = row.verdict;
    if (was == Verdict::ReferenceInvalid) != (now == Verdict::ReferenceInvalid) {
        return Some(Way::Reference);
    }
    // A wrong part that its kernel calls valid costs trust, whatever stood there before.
    if graded && row.grade == Some(Grade::Wrong) && was_grade != Some(Grade::Wrong) {
        return Some(Way::Worse);
    }
    let grades = match (was_grade, row.grade) {
        (Some(was), Some(now)) => now.rank().cmp(&was.rank()),
        _ => std::cmp::Ordering::Equal,
    };
    match now.rank().cmp(&was.rank()).then(grades) {
        std::cmp::Ordering::Less => Some(Way::Worse),
        std::cmp::Ordering::Greater => Some(Way::Better),
        std::cmp::Ordering::Equal => (now != was).then_some(Way::Even),
    }
}

fn change(
    id: &str,
    way: Way,
    was: Option<Verdict>,
    was_grade: Option<Grade>,
    row: Option<&Row>,
) -> Change {
    Change {
        id: id.to_owned(),
        way,
        was,
        now: row.map(|r| r.verdict),
        was_grade,
        now_grade: row.and_then(|r| r.grade),
        cause: row.and_then(|r| r.cause.clone()),
        class: row.map(change_class).filter(|c| !c.is_empty()),
    }
}

/// The cause class of a case that changed. It also has the kernel's reason for calling its
/// own part invalid, and says what is wrong with a part whose verdict names no cause.
fn change_class(row: &Row) -> String {
    let cause = row.cause.as_deref().unwrap_or_default();
    match row.fault {
        _ if cause.starts_with(INVALID_RESULT) => normalize(cause),
        Some(fault) if cause.is_empty() => format!("fault: {}", fault.name()),
        _ => cause_class(row),
    }
}

/// The gate: fails on a case the baseline has and the ledger lacks, on any
/// case whose verdict or grade is below that of the baseline (a match that is now
/// loose included), on an answer that is wrong and was not, and on a new mismatch or crash.
///
/// # Errors
///
/// Every regression, one line each.
pub fn gate(ledger: &Ledger, baseline: &Baseline) -> Result<(), Vec<String>> {
    let found = changes(ledger, baseline).map_err(|error| vec![error])?;
    let failures: Vec<String> = found
        .iter()
        .filter(|c| c.fails())
        .map(Change::line)
        .collect();
    if failures.is_empty() {
        Ok(())
    } else {
        Err(failures)
    }
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used, clippy::expect_used)]

    use super::*;

    fn row(id: &str, verdict: Verdict, cause: Option<&str>) -> Row {
        Row {
            id: id.to_owned(),
            verdict,
            cause: cause.map(str::to_owned),
            grade: None,
            fault: None,
            refused_by: None,
            must_refuse: None,
            reason: None,
            reference: None,
            comparison: None,
            result: None,
            steps: Vec::new(),
            features: 1,
            ms: 1.0,
        }
    }

    #[test]
    fn a_refusal_by_the_adapter_is_reported_apart() {
        let refused = |id: &str, by| Row {
            refused_by: by,
            ..row(id, Verdict::Refused, Some("select"))
        };
        let rows = vec![
            refused("a", Some(Refuser::Kernel)),
            refused("b", Some(Refuser::Adapter)),
            refused("c", None),
        ];
        let text = Ledger::new(RunInfo::default(), rows).markdown();
        assert!(text.contains("In 1 of the refused cases the adapter refused"));
        assert!(text.contains("Reference parts reproduced: 0.0%"));
        assert!(!text.contains("must be refused"));
        let rows = vec![refused("a", None)];
        let text = Ledger::new(RunInfo::default(), rows).markdown();
        assert!(!text.contains("the adapter refused"));
    }

    #[test]
    fn reference_and_history_exclusions_do_not_count_as_attempts() {
        let ledger = Ledger::new(
            RunInfo::default(),
            vec![
                row("a", Verdict::UnsupportedFeature, Some("history: sketch")),
                row("b", Verdict::UnsupportedFeature, Some("kernel: sketch")),
                row("c", Verdict::ReferenceInvalid, None),
                row("d", Verdict::Match, None),
            ],
        );
        assert_eq!(ledger.score().scored, 3);
        assert!(ledger.markdown().contains("1 of 2 attempted"));
        let mut baseline = Baseline::of(&ledger);
        baseline.run.reference = "brep".into();
        assert!(gate(&ledger, &baseline).is_err());
    }

    #[test]
    fn score_leaves_reference_invalid_out() {
        let ledger = Ledger::new(
            RunInfo::default(),
            vec![
                row("a", Verdict::Match, None),
                row("b", Verdict::MatchLoose, Some("bbox: 1e-4")),
                row("c", Verdict::Refused, Some("boolean")),
                row("d", Verdict::ReferenceInvalid, Some("no reference box")),
            ],
        );
        let s = ledger.score();
        assert_eq!((s.total, s.scored), (4, 3));
        assert!((s.reproduced_percent - 200.0 / 3.0).abs() < 1e-9);
        assert!((s.strict_percent - 100.0 / 3.0).abs() < 1e-9);
        assert!(ledger.markdown().contains("66.7%"));
    }

    #[test]
    fn gate_catches_regressions_and_new_defects() {
        let base = Ledger::new(
            RunInfo::default(),
            vec![
                row("a", Verdict::Match, None),
                row("b", Verdict::Refused, None),
                row("c", Verdict::Match, None),
            ],
        );
        let baseline = Baseline::of(&base);
        assert!(gate(&base, &baseline).is_ok());
        let now = Ledger::new(
            RunInfo::default(),
            vec![
                row("a", Verdict::MatchLoose, None),
                row("b", Verdict::Match, None),
                row("x", Verdict::Mismatch, Some("bbox")),
            ],
        );
        let failures = gate(&now, &baseline).unwrap_err();
        assert_eq!(failures.len(), 3, "{failures:?}");
        assert!(
            failures
                .iter()
                .any(|f| f.starts_with("a: match -> match-loose"))
        );
        assert!(failures.iter().any(|f| f.starts_with("c: missing")));
        assert!(failures.iter().any(|f| f.starts_with("x: new mismatch")));
    }

    #[test]
    fn a_regression_is_one_line_whatever_the_kernel_says() {
        let run = |verdict, cause| Ledger::new(RunInfo::default(), vec![row("a", verdict, cause)]);
        let baseline = Baseline::of(&run(Verdict::Match, None));
        let cause = "invalid-result: at (1, 2)\nlupabench: at (3, 4)";
        assert_eq!(
            gate(&run(Verdict::Mismatch, Some(cause)), &baseline),
            Err(vec![
                "a: match -> mismatch (invalid-result: at (1, 2))".to_owned()
            ])
        );
    }

    #[test]
    fn an_improvement_passes_and_is_counted_until_the_baseline_holds_it() {
        let run = |verdict| {
            Ledger::new(
                RunInfo::default(),
                vec![row("a", verdict, None), row("b", Verdict::Match, None)],
            )
        };
        let (before, after) = (run(Verdict::Refused), run(Verdict::Match));
        let old = Baseline::of(&before);
        assert!(gate(&after, &old).is_ok());
        assert_eq!((improved(&after, &old), improved(&before, &old)), (1, 0));
        // Falling back passes the old baseline and fails the refreshed one.
        assert!(gate(&before, &old).is_ok());
        let new = Baseline::of(&after);
        assert_eq!(improved(&after, &new), 0);
        assert!(gate(&before, &new).is_err());
    }

    #[test]
    fn uncertified_results_are_reported_beside_their_unchanged_score() {
        let returned = |id: &str, shape: Option<Verdict>, reason: &str| {
            let mut r = row(id, Verdict::Mismatch, Some(reason));
            r.comparison = Some(Comparison {
                uncertified: shape,
                ..Comparison::default()
            });
            r
        };
        let ledger = Ledger::new(
            RunInfo::default(),
            vec![
                returned(
                    "a",
                    Some(Verdict::Match),
                    "invalid-result: edge 12: no proof",
                ),
                returned(
                    "b",
                    Some(Verdict::MatchLoose),
                    "invalid-result: edge 7: no proof",
                ),
                returned(
                    "c",
                    Some(Verdict::Mismatch),
                    "invalid-result: edge 3: no proof",
                ),
                returned("d", None, "invalid-result: "),
                row("e", Verdict::Mismatch, Some("volume: 1e-1")),
                row("f", Verdict::Match, None),
            ],
        );
        assert_eq!(
            ledger.uncertified(),
            vec![
                ("edge #: no proof".to_owned(), [1, 1, 1, 0]),
                (String::new(), [0, 0, 0, 1]),
            ]
        );
        let score = ledger.score();
        assert_eq!(score.verdicts["mismatch"], 5);
        assert!((score.strict_percent - 100.0 / 6.0).abs() < 1e-9);
        let text = ledger.markdown();
        assert!(
            text.contains("| edge #: no proof | 1 | 1 | 1 | 0 |"),
            "{text}"
        );
        assert!(text.contains("| invalid-result | 4 |"), "{text}");
        assert!(text.contains("| All reasons | 1 | 1 | 1 | 1 |"), "{text}");
        let clean = Ledger::new(RunInfo::default(), vec![row("f", Verdict::Match, None)]);
        assert!(!clean.markdown().contains("not certified"));
    }

    #[test]
    fn the_report_says_whether_the_shape_or_only_a_number_is_wrong() {
        let part = |id: &str, fault: Option<Fault>, accuracy: f64, wrong: &[&str]| {
            let mut r = row(id, Verdict::Match, None);
            r.grade = Some(if fault.is_none() {
                Grade::Right
            } else {
                Grade::Close
            });
            r.fault = fault;
            let number = |value, accuracy| Estimate { value, accuracy };
            r.comparison = Some(Comparison {
                own: Some(Own {
                    volume: number(1000.0, 1000.0 * accuracy),
                    area: number(600.0, 0.6),
                    bbox: Aabb::empty(),
                    sides: 0.0,
                    contradicts: wrong.iter().map(|w| (*w).to_owned()).collect(),
                }),
                ..Comparison::default()
            });
            r
        };
        let is_open = |id: &&String| !is_holdout(id);
        let ids: Vec<String> = (0..99).map(|n| format!("part-{n}")).collect();
        let open = ids.iter().find(is_open).unwrap();
        let held = ids.iter().find(|id| is_holdout(id)).unwrap();
        let mut unmeasured = row("c", Verdict::Match, None);
        unmeasured.comparison = Some(Comparison {
            unmeasured: Some("the finer mesh is not closed".to_owned()),
            ..Comparison::default()
        });
        // The kernel's own text may name a private file.
        let mut refused = part("b", None, 1e-9, &[]);
        let comparison = refused.comparison.as_mut().unwrap();
        comparison.unmeasured = Some("no finer mesh: cannot refine part.step".to_owned());
        let rows = vec![
            part("a", None, 1e-9, &[]),
            part(open, Some(Fault::Number), 2.5e-4, &["volume", "box"]),
            part(held, Some(Fault::Shape), 1.23e-2, &["area"]),
            unmeasured,
            refused,
        ];
        let text = Ledger::new(RunInfo::default(), rows).markdown();
        for wanted in [
            "The meshes of 4 parts were measured.",
            "the volume to 0.025% in half of them and 1.2% in the worst",
            "the area to 0.1% in half of them",
            "Not measured: 1, because the finer mesh is not closed.\n",
            "Measured without the finest mesh: 1, because no finer mesh.\n",
            "The mesh contradicts a number that the kernel reports in 2 of them.",
            &format!("Development cases: {open} (volume, box).\n"),
            "| The shape | 1 |\n| Only a number that the kernel reports | 1 |",
        ] {
            assert!(text.contains(wanted), "{wanted}: {text}");
        }
        assert!(!text.contains(held.as_str()), "{text}");
        assert!(!text.contains("part.step"), "{text}");
        // Without a mesh there is nothing to say.
        let plain = Ledger::new(RunInfo::default(), vec![row("a", Verdict::Match, None)]);
        assert!(!plain.markdown().contains("own numbers"));
        assert_eq!(percent(1e-9), "under 0.0001%");
    }

    #[test]
    fn grades_are_reported_beside_an_unchanged_score() {
        use crate::judge::TestPoints;
        let graded = |id: &str, verdict, grade, pointed: bool| {
            let mut r = row(id, verdict, None);
            r.grade = Some(grade);
            r.comparison = Some(Comparison {
                test_points: pointed.then(TestPoints::default),
                ..Comparison::default()
            });
            r
        };
        let mut rows = vec![
            graded("a", Verdict::Match, Grade::Right, true),
            graded("i", Verdict::Match, Grade::Wrong, true),
            graded("c", Verdict::MatchLoose, Grade::Wrong, true),
            graded("d", Verdict::MatchLoose, Grade::Right, false),
            graded("e", Verdict::Mismatch, Grade::Wrong, true),
            graded("f", Verdict::Mismatch, Grade::Invalid, false),
            row("g", Verdict::Refused, None),
        ];
        let held = (0..200)
            .map(|i| format!("held-{i}"))
            .find(|id| is_holdout(id));
        let held = held.unwrap();
        rows.push(graded(&held, Verdict::Match, Grade::Wrong, true));
        let mut plain = rows.clone();
        for r in &mut plain {
            r.grade = None;
        }
        let ledger = Ledger::new(RunInfo::default(), rows);
        let plain = Ledger::new(RunInfo::default(), plain);
        assert_eq!(ledger.wrong_matches(), ["c", held.as_str(), "i"]);
        assert_eq!(ledger.score().verdicts, plain.score().verdicts);
        // A baseline keeps them beside the verdicts, and names no part that is right.
        let baseline = Baseline::of(&ledger);
        assert_eq!(baseline.cases, Baseline::of(&plain).cases);
        let grades = baseline.grades.unwrap();
        assert_eq!(grades.len(), 5);
        assert_eq!((grades["c"], grades["f"]), (Grade::Wrong, Grade::Invalid));
        let text = ledger.markdown();
        for part in [
            "the 7 returned parts are. 5 of them",
            "| right | 2 |",
            "| close | 0 |",
            "| wrong | 4 |",
            "| invalid | 1 |",
            "**3 parts match by verdict and are wrong at a test point or in their own mesh.**",
            "Development cases: c, i.",
        ] {
            assert!(text.contains(part), "{part}: {text}");
        }
        // Held-out cases are scored, never inspected.
        assert!(!text.contains(&held), "{text}");
        // A ledger written before grades reads and reports as it did.
        let old = serde_json::to_string(&plain).unwrap();
        assert!(!old.contains("grade"), "{old}");
        let old: Ledger = serde_json::from_str(&old).unwrap();
        assert!(!old.markdown().contains("Grade"));
    }

    #[test]
    fn a_case_changes_with_its_verdict_and_with_its_grade() {
        use Grade::{Close, Invalid, Right, Wrong};
        use Verdict::{Crash, Match, MatchLoose, Mismatch, ReferenceInvalid, Refused, Timeout};
        let run = |(verdict, grade): (Verdict, Option<Grade>)| {
            let row = Row {
                grade,
                ..row("a", verdict, Some("volume: 3"))
            };
            Ledger::new(RunInfo::default(), vec![row])
        };
        for (was, now, way) in [
            ((Match, Some(Right)), (Match, Some(Right)), None),
            (
                (Match, Some(Right)),
                (MatchLoose, Some(Right)),
                Some(Way::Worse),
            ),
            ((Refused, None), (Match, Some(Right)), Some(Way::Better)),
            // Worse although the verdict is the same, or even better.
            ((Match, Some(Right)), (Match, Some(Wrong)), Some(Way::Worse)),
            (
                (Mismatch, Some(Invalid)),
                (Mismatch, Some(Wrong)),
                Some(Way::Worse),
            ),
            (
                (MatchLoose, Some(Right)),
                (MatchLoose, Some(Close)),
                Some(Way::Worse),
            ),
            (
                (Mismatch, Some(Invalid)),
                (MatchLoose, Some(Wrong)),
                Some(Way::Worse),
            ),
            ((Crash, None), (Mismatch, Some(Wrong)), Some(Way::Worse)),
            // The same steps back.
            (
                (Match, Some(Wrong)),
                (Match, Some(Right)),
                Some(Way::Better),
            ),
            (
                (Mismatch, Some(Wrong)),
                (Mismatch, Some(Invalid)),
                Some(Way::Better),
            ),
            (
                (Mismatch, Some(Wrong)),
                (MatchLoose, Some(Wrong)),
                Some(Way::Better),
            ),
            // A refusal in place of a match loses the match, even if the part was wrong.
            ((Match, Some(Wrong)), (Refused, None), Some(Way::Worse)),
            ((Mismatch, Some(Wrong)), (Refused, None), Some(Way::Better)),
            ((Crash, None), (Mismatch, Some(Invalid)), Some(Way::Even)),
            ((Timeout, None), (Crash, None), Some(Way::Worse)),
            (
                (Match, Some(Right)),
                (ReferenceInvalid, None),
                Some(Way::Reference),
            ),
            (
                (ReferenceInvalid, None),
                (Match, Some(Right)),
                Some(Way::Reference),
            ),
        ] {
            let (before, after) = (Baseline::of(&run(was)), run(now));
            let found = changes(&after, &before).unwrap();
            let seen = found.first().map(|c| c.way);
            assert_eq!(seen, way, "{was:?} to {now:?}");
            let fails = matches!(way, Some(Way::Worse | Way::Reference));
            assert_eq!(gate(&after, &before).is_err(), fails, "{was:?} to {now:?}");
            let better = usize::from(way == Some(Way::Better));
            assert_eq!(improved(&after, &before), better, "{was:?} to {now:?}");
        }
        // The gate says why, also when the verdict alone does not.
        let before = Baseline::of(&run((Mismatch, Some(Invalid))));
        let said = gate(&run((Mismatch, Some(Wrong))), &before).unwrap_err();
        assert_eq!(
            said,
            ["a: mismatch, invalid -> mismatch, wrong (volume: 3)"]
        );
    }

    #[test]
    fn a_baseline_without_grades_holds_a_case_to_its_verdict() {
        let run = |verdict, grade| {
            let row = Row {
                grade,
                ..row("a", verdict, None)
            };
            Ledger::new(RunInfo::default(), vec![row])
        };
        let wrong = run(Verdict::Mismatch, Some(Grade::Wrong));
        let mut before = Baseline::of(&run(Verdict::Mismatch, Some(Grade::Invalid)));
        assert!(gate(&wrong, &before).is_err());
        // What was committed before grades were kept reads as it did, and says nothing.
        before.grades = None;
        let text = serde_json::to_string(&before).unwrap();
        assert!(!text.contains("grades"), "{text}");
        let before: Baseline = serde_json::from_str(&text).unwrap();
        assert_eq!(before.grades, None);
        assert!(gate(&wrong, &before).is_ok());
        // A run that is compared with a box has none to keep.
        let mut box_run = run(Verdict::Match, None);
        box_run.run.reference = "box".into();
        assert_eq!(Baseline::of(&box_run).grades, None);
        // Strict means right in every case.
        let strict = |ledger: &Ledger| gate(ledger, &Baseline::strict(ledger)).is_ok();
        assert!(strict(&run(Verdict::Match, Some(Grade::Right))));
        assert!(!strict(&run(Verdict::Match, Some(Grade::Wrong))));
        assert!(!strict(&run(Verdict::MatchLoose, Some(Grade::Right))));
        assert!(!strict(&run(Verdict::ReferenceInvalid, None)));
        // A repeated name could hide the wrong part, as it could hide a verdict.
        let twice = r#"{"format":"lupabench.baseline/1","run":RUN,"cases":{"a":"mismatch"},"grades":{"a":"wrong","a":"invalid"}}"#;
        let run_info = serde_json::to_string(&before.run).unwrap();
        let said = serde_json::from_str::<Baseline>(&twice.replace("RUN", &run_info));
        assert!(
            said.unwrap_err()
                .to_string()
                .contains("duplicate case id a")
        );
    }

    #[test]
    fn duplicate_ids_never_hide_a_regression() {
        let original = Ledger::new(RunInfo::default(), vec![row("a", Verdict::Match, None)]);
        let baseline = Baseline::of(&original);
        for verdicts in [
            [Verdict::Mismatch, Verdict::Match],
            [Verdict::Match, Verdict::Mismatch],
        ] {
            let ledger = Ledger::new(
                RunInfo::default(),
                verdicts.map(|v| row("a", v, None)).to_vec(),
            );
            assert!(
                Baseline::try_of(&ledger)
                    .unwrap_err()
                    .contains("duplicate case id a")
            );
            assert!(gate(&ledger, &baseline).unwrap_err()[0].contains("duplicate case id a"));
        }
        let json = serde_json::to_string(&baseline)
            .unwrap()
            .replace(r#""a":"match""#, r#""a":"mismatch","a":"match""#);
        assert!(
            serde_json::from_str::<Baseline>(&json)
                .unwrap_err()
                .to_string()
                .contains("duplicate case id a")
        );
    }

    /// The summary and the classes of the changes are shown where the parts of a third party
    /// may not be. Only `Change::line` keeps the numbers, and tools/qualify.sh cuts them.
    #[test]
    fn no_number_of_a_kernel_is_in_the_summary_or_in_a_class() {
        let said = "edge at (12.625, 7.375)\nlupabench: and at (3.875, 1.125)";
        let baseline = |now| {
            let was = if now == Verdict::Match {
                Verdict::Refused
            } else {
                Verdict::Match
            };
            Baseline::of(&Ledger::new(RunInfo::default(), vec![row("a", was, None)]))
        };
        for verdict in Verdict::ALL {
            for cause in [
                None,
                Some(said.to_owned()),
                Some(format!("kernel: {said}")),
                Some(format!("{INVALID_RESULT}: {said}")),
            ] {
                let mut r = row("a", verdict, cause.as_deref());
                r.reason = Some(said.to_owned());
                r.comparison = Some(Comparison {
                    unmeasured: Some(said.to_owned()),
                    ..Comparison::default()
                });
                let ledger = Ledger::new(RunInfo::default(), vec![r]);
                let found = changes(&ledger, &baseline(verdict)).unwrap();
                assert_eq!(found.len(), 1, "{verdict:?}");
                let class = found[0].class.clone().unwrap_or_default();
                for text in [ledger.markdown(), class] {
                    for number in ["12", "625", "7.375", "3.875", "1.125"] {
                        assert!(!text.contains(number), "{verdict:?}, {cause:?}: {text}");
                    }
                }
            }
        }
    }

    #[test]
    fn a_digit_of_any_script_is_a_number() {
        assert_eq!(
            normalize("edge at (１２.６２５, ٣.٥, 7.375)"),
            "edge at (#, #, #)"
        );
    }

    #[test]
    fn causes_group_numbers() {
        let mut a = row("a", Verdict::Refused, Some("boolean:cut"));
        a.reason = Some("face 12 at 3.5 failed".to_owned());
        let mut b = row("b", Verdict::Refused, Some("boolean:cut"));
        b.reason = Some("face 7 at 0.25 failed".to_owned());
        let ledger = Ledger::new(RunInfo::default(), vec![a, b]);
        assert_eq!(
            ledger.causes(Verdict::Refused),
            vec![("boolean:cut: face # at # failed".to_owned(), 2)]
        );
    }
}
