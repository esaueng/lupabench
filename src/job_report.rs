//! What a report says about jobs: how many are completed, how far the others came, and which
//! step ended them.

use std::collections::BTreeMap;
use std::fmt::Write as _;

use crate::corpus::is_holdout;
use crate::judge::{Grade, Verdict};
use crate::ledger::{Ended, Ledger, Row, StepRow};

/// So many jobs are named. The ledger has all.
const NAMED: usize = 40;

/// How a step came out, or a whole job. Best first: a job is as good as its worst step.
#[derive(Debug, Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
enum End {
    Right,
    Close,
    Refused,
    NotOffered,
    TimedOut,
    Crashed,
    Wrong,
    /// Nobody can say, and it is not the kernel's fault.
    NotJudged,
}

impl End {
    /// Each with the head of its column, and with what it means for a job.
    const ALL: [(Self, &'static str, &'static str); 8] = [
        (Self::Right, "Right", "Completed: right after every step"),
        (
            Self::Close,
            "Close",
            "Done, but after a step the part was only close",
        ),
        (Self::Refused, "Refused", "The kernel refused a step"),
        (
            Self::NotOffered,
            "Not offered",
            "The adapter does not offer a step, or jobs at all",
        ),
        (
            Self::TimedOut,
            "Out of time",
            "The kernel ran out of time in a step",
        ),
        (Self::Crashed, "Crashed", "The kernel crashed in a step"),
        (Self::Wrong, "Wrong", "The part was wrong after a step"),
        (Self::NotJudged, "Not judged", "It could not be judged"),
    ];

    const fn of(verdict: Verdict, grade: Option<Grade>) -> Self {
        match verdict {
            Verdict::Match | Verdict::MatchLoose => match grade {
                None | Some(Grade::Right) => Self::Right,
                Some(Grade::Close) => Self::Close,
                Some(Grade::Wrong | Grade::Invalid) => Self::Wrong,
            },
            Verdict::Mismatch => Self::Wrong,
            Verdict::Refused => Self::Refused,
            Verdict::UnsupportedFeature => Self::NotOffered,
            Verdict::Timeout => Self::TimedOut,
            Verdict::Crash => Self::Crashed,
            Verdict::ReferenceInvalid => Self::NotJudged,
        }
    }

    const fn of_step(step: &StepRow) -> Self {
        Self::of(step.verdict, step.grade)
    }

    fn of_job(row: &Row) -> Self {
        let worst = row.steps.iter().map(Self::of_step).max();
        worst.unwrap_or_else(|| Self::of(row.verdict, row.grade))
    }
}

/// How many came out in each way.
type Ends = [usize; End::ALL.len()];

fn count(ends: impl Iterator<Item = End>) -> Ends {
    let mut n = Ends::default();
    for end in ends {
        n[end as usize] += 1;
    }
    n
}

/// Whether this is a run of jobs. Impossible requests to a finished part have steps as well, and
/// a section of their own.
fn has_jobs(ledger: &Ledger) -> bool {
    let job = |r: &Row| r.planned.is_some() || !r.steps.is_empty();
    ledger.rows.iter().any(job) && ledger.rows.iter().all(|r| r.must_refuse.is_none())
}

/// The score of a run of jobs, and nothing for any other.
pub(crate) fn headline(ledger: &Ledger) -> Option<String> {
    if !has_jobs(ledger) {
        return None;
    }
    let ends = count(ledger.rows.iter().map(End::of_job));
    let (planned, right) = (ledger.rows.len(), ends[End::Right as usize]);
    let judged = planned - ends[End::NotJudged as usize];
    let share = |all| percent(right, all);
    let mut s = format!(
        "**Jobs completed: {:.1}%** ({right} of {judged}). A job is completed when its part is right after every step.",
        share(judged)
    );
    if judged < planned {
        let _ = write!(
            s,
            " {} more could not be judged. If they count as failed it is {:.1}% of {planned}.",
            planned - judged,
            share(planned)
        );
    }
    let of_others = ledger.rows.iter().filter(|row| !reads_its_own(row));
    let others = count(of_others.map(End::of_job));
    let all: usize = others.iter().sum();
    if all < planned {
        let right = others[End::Right as usize];
        let judged = all - others[End::NotJudged as usize];
        let _ = write!(
            s,
            "\n\n**{} jobs start from a file that this kernel wrote itself.** A mistake can cancel itself out there, so they say less. ",
            planned - all
        );
        if judged == 0 {
            s.push_str("There are no others that could be judged.");
        } else {
            let share = percent(right, judged);
            let _ = write!(
                s,
                "Of the others {share:.1}% are completed ({right} of {judged})."
            );
        }
    }
    Some(s + "\n\n")
}

/// Whether a job starts from a file that the kernel under test wrote.
fn reads_its_own(row: &Row) -> bool {
    row.start_file.as_ref().is_some_and(|file| file.own)
}

#[allow(clippy::cast_precision_loss)]
fn percent(part: usize, all: usize) -> f64 {
    100.0 * part as f64 / all.max(1) as f64
}

/// A table with a row for each group, and a column for each way in which any of them came out.
fn table(s: &mut String, head: [&str; 2], groups: &[(String, Ends)]) {
    let used: Vec<_> = End::ALL
        .iter()
        .filter(|(end, ..)| *end == End::Right || groups.iter().any(|(_, n)| n[*end as usize] > 0))
        .collect();
    let names: Vec<&str> = used.iter().map(|(_, name, _)| *name).collect();
    let _ = writeln!(
        s,
        "\n| {} | {} |\n|---|---:|{}",
        head.join(" | "),
        names.join(" | "),
        "---:|".repeat(names.len())
    );
    for (name, n) in groups {
        let cells: Vec<String> = used
            .iter()
            .map(|(e, ..)| n[*e as usize].to_string())
            .collect();
        let all: usize = n.iter().sum();
        let _ = writeln!(s, "| {name} | {all} | {} |", cells.join(" | "));
    }
}

/// The report's section on jobs. Empty when there are none.
pub(crate) fn section(ledger: &Ledger) -> String {
    let mut s = String::new();
    let rows = || ledger.rows.iter();
    if has_jobs(ledger) {
        s.push_str("\n## Jobs\n\nA job ends with its first wrong step.\n\n| How it ended | Jobs |\n|---|---:|\n");
        let ends = count(rows().map(End::of_job));
        for (end, _, text) in End::ALL {
            if end == End::Right || ends[end as usize] > 0 {
                let _ = writeln!(s, "| {text} | {} |", ends[end as usize]);
            }
        }
        writers(&mut s, ledger);
        progress(&mut s, ledger);
        first_failures(&mut s, ledger);
    }
    if rows().any(|r| !r.steps.is_empty()) {
        times(&mut s, ledger);
    }
    s
}

/// The jobs by the kernel that wrote the file that they start from.
fn writers(s: &mut String, ledger: &Ledger) {
    let mut found: BTreeMap<(&str, bool), Vec<End>> = BTreeMap::new();
    for row in &ledger.rows {
        if let Some(file) = &row.start_file {
            let of = found.entry((&file.by, file.own)).or_default();
            of.push(End::of_job(row));
        }
    }
    if found.is_empty() {
        return;
    }
    let groups: Vec<_> = found
        .into_iter()
        .map(|((by, own), ends)| {
            let itself = if own { " (this kernel itself)" } else { "" };
            (format!("{by}{itself}"), count(ends.into_iter()))
        })
        .collect();
    s.push_str("\n### Who wrote the files that they start from\n");
    table(s, ["Kernel", "Jobs"], &groups);
}

/// How far the jobs came, and which edits are hard.
fn progress(s: &mut String, ledger: &Ledger) {
    let rows = || ledger.rows.iter();
    let longest = rows().map(|r| r.steps.len()).max().unwrap_or_default();
    if longest == 0 {
        return;
    }
    let groups: Vec<(String, Ends)> = (0..longest)
        .map(|n| {
            let steps = || rows().filter_map(|r| r.steps.get(n));
            let kind = steps().next().map_or("", |step| step.step.as_str());
            let name = match n {
                0 => kind.to_owned(),
                _ if steps().all(|step| step.step == kind) => format!("{n} {kind}"),
                _ => n.to_string(),
            };
            (name, count(steps().map(End::of_step)))
        })
        .collect();
    s.push_str("\n### How far they came\n");
    table(s, ["Step", "Reached"], &groups);
    let mut asked: BTreeMap<String, Vec<End>> = BTreeMap::new();
    for step in rows().flat_map(|r| &r.steps) {
        if step.step == "edit" && !step.asks.is_empty() {
            let of = asked.entry(step.asks.join(" + ")).or_default();
            of.push(End::of_step(step));
        }
    }
    if !asked.is_empty() {
        let groups: Vec<_> = asked
            .into_iter()
            .map(|(name, ends)| (format!("`{name}`"), count(ends.into_iter())))
            .collect();
        s.push_str("\n### The edits by what they ask for\n");
        table(s, ["Asked for", "Times"], &groups);
    }
}

/// The first step that each job was not right after, by name. When the part was only close there,
/// and a later step ended the job, that one follows. A held-out job is only counted.
fn first_failures(s: &mut String, ledger: &Ledger) {
    let found = ledger.rows.iter().filter_map(|row| {
        let wrong = |step: &&StepRow| End::of_step(step) != End::Right;
        let first = row.steps.iter().position(|step| wrong(&step))?;
        let last = row.steps.len() - 1;
        let ended = last > first && End::of_step(&row.steps[last]) > End::Close;
        Some((row, [Some(first), ended.then_some(last)]))
    });
    let (hidden, shown): (Vec<_>, Vec<_>) = found.partition(|(row, ..)| is_holdout(&row.id));
    if hidden.len() + shown.len() == 0 {
        return;
    }
    s.push_str("\n### Where the others stopped being right\n\n");
    if !shown.is_empty() {
        s.push_str("| Job | Step | Name | What happened |\n|---|---|---|---|\n");
    }
    let lines = shown.iter().take(NAMED).flat_map(|(row, at)| {
        let at = at.iter().flatten();
        at.map(|&n| (*row, n, &row.steps[n]))
    });
    for (row, n, step) in lines {
        let of = row
            .planned
            .map_or_else(String::new, |all| format!(" of {all}"));
        let at = if n == 0 {
            String::new()
        } else {
            format!("{n}{of}, ")
        };
        let (_, end, _) = End::ALL[End::of_step(step) as usize];
        let cause = step
            .cause
            .as_deref()
            .unwrap_or_default()
            .replace('|', "\\|");
        let _ = writeln!(
            s,
            "| `{}` | {at}{} | {} | {end}: {cause} |",
            row.id,
            step.step,
            step.name
                .as_deref()
                .map_or_else(|| "–".to_owned(), |name| format!("`{name}`")),
        );
    }
    let more = shown.len().saturating_sub(NAMED);
    if more > 0 {
        let _ = writeln!(s, "\nThe ledger names {more} more.");
    }
    if !hidden.is_empty() {
        let _ = writeln!(s, "\nHeld-out jobs that are not named: {}.", hidden.len());
    }
}

/// How long the steps took by their kind, and how those ended that were given up.
fn times(s: &mut String, ledger: &Ledger) {
    let steps = || ledger.rows.iter().flat_map(|r| &r.steps);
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
    s.push_str("\n### The steps by kind\n\n| Step | Right | Wrong | Median time | Longest |\n|---|---:|---:|---:|---:|\n");
    for kind in [
        "start", "edit", "refuse", "cancel", "save", "reopen", "rebuild",
    ] {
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
        return;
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
}

#[cfg(test)]
mod tests {
    #![allow(clippy::unwrap_used)]

    use super::*;
    use crate::ledger::{Answer, MustRefuse, RunInfo, StartFile};
    use Verdict::{Match, MatchLoose, Mismatch, ReferenceInvalid, Refused, UnsupportedFeature};

    type Came = (Verdict, Option<Grade>);

    const GOOD: Came = (Match, Some(Grade::Right));
    const BAD: Came = (Mismatch, Some(Grade::Wrong));

    /// A job of three steps, which came out like this.
    fn job(id: &str, ends: &[Came]) -> Row {
        let steps = ["start", "edit", "edit", "save"].iter().zip(ends);
        let steps: Vec<_> = steps
            .enumerate()
            .map(|(n, (kind, &(verdict, grade)))| {
                let edit = *kind == "edit";
                serde_json::from_value(serde_json::json!({
                    "step": kind, "name": edit.then(|| format!("edit-{n}")), "verdict": verdict, "grade": grade,
                    "cause": (verdict != Match).then_some("a|b"), "ms": 1.0,
                    "asks": if edit { vec!["move_faces"] } else { vec![] },
                }))
                .unwrap()
            })
            .collect();
        let (verdict, grade) = ends.last().copied().unwrap_or((UnsupportedFeature, None));
        let row = serde_json::json!({"id": id, "verdict": verdict, "grade": grade, "planned": 3, "ms": 1.0});
        Row {
            steps,
            ..serde_json::from_value(row).unwrap()
        }
    }

    fn report(rows: Vec<Row>) -> String {
        Ledger::new(RunInfo::default(), rows).markdown()
    }

    /// An id that is held out, or is not.
    fn id(name: &str, held: bool) -> String {
        let mut all = (0..).map(|n| format!("{name}-{n}"));
        all.find(|id| is_holdout(id) == held).unwrap()
    }

    #[test]
    fn only_a_job_that_is_right_to_its_end_is_completed() {
        let id = |name| id(name, false);
        let close = (MatchLoose, Some(Grade::Close));
        let (b, c, f, h) = (id("b"), id("c"), id("f"), id("h"));
        let rows = vec![
            // A refusal by the adapter is a looser match, and right.
            job(
                &id("a"),
                &[GOOD, GOOD, (MatchLoose, Some(Grade::Right)), GOOD],
            ),
            job(&b, &[GOOD, GOOD, close, GOOD]),
            job(&c, &[GOOD, (Refused, None)]),
            job(&id("d"), &[]),
            job(&id("e"), &[GOOD, GOOD, GOOD, (ReferenceInvalid, None)]),
            job(&f, &[BAD]),
            job(&super::tests::id("g", true), &[GOOD, GOOD, BAD]),
            job(&h, &[GOOD, close, close, BAD]),
        ];
        let text = report(rows);
        for line in [
            "**Jobs completed: 14.3%** (1 of 7). A job is completed when its part is right after every step. 1 more could not be judged. If they count as failed it is 12.5% of 8.\n",
            "| Completed: right after every step | 1 |\n| Done, but after a step the part was only close | 1 |\n| The kernel refused a step | 1 |\n| The adapter does not offer a step, or jobs at all | 1 |\n| The part was wrong after a step | 3 |\n| It could not be judged | 1 |\n",
            "| Step | Reached | Right | Close | Refused | Wrong | Not judged |\n",
            "| start | 7 | 6 | 0 | 0 | 1 | 0 |\n| 1 edit | 6 | 4 | 1 | 1 | 0 | 0 |\n| 2 edit | 5 | 2 | 2 | 0 | 1 | 0 |\n| 3 save | 4 | 2 | 0 | 0 | 1 | 1 |\n",
            "| `move_faces` | 11 | 6 | 3 | 1 | 1 |\n",
            "\nHeld-out jobs that are not named: 1.\n",
        ] {
            assert!(text.contains(line), "{line}\n{text}");
        }
        for line in [
            format!("| `{b}` | 2 of 3, edit | `edit-2` | Close: a\\|b |\n"),
            format!("| `{c}` | 1 of 3, edit | `edit-1` | Refused: a\\|b |\n"),
            format!("| `{f}` | start | – | Wrong: a\\|b |\n"),
            // Where it was no longer right, and where it ended.
            format!(
                "| `{h}` | 1 of 3, edit | `edit-1` | Close: a\\|b |\n| `{h}` | 3 of 3, save | – | Wrong: a\\|b |\n"
            ),
        ] {
            assert!(text.contains(&line), "{line}\n{text}");
        }
        for no in [
            "`a-",
            "`d-",
            "`g-",
            "Reference parts reproduced",
            "Candidate",
        ] {
            assert!(!text.contains(no), "{no}\n{text}");
        }
    }

    #[test]
    fn a_file_of_its_own_is_marked() {
        let from = |name, by: &str, own, ends: &[Came]| {
            let by = by.to_owned();
            Row {
                start_file: Some(StartFile { by, own }),
                ..job(&id(name, false), ends)
            }
        };
        let right = [GOOD, GOOD, GOOD, GOOD];
        let rows = vec![
            from("a", "mine", true, &right),
            from("b", "mine", true, &right),
            from("c", "other", false, &right),
            from("d", "other", false, &[BAD]),
            from("e", "third", false, &[GOOD, (ReferenceInvalid, None)]),
            // It starts from a history.
            job(&id("f", false), &[BAD]),
        ];
        let text = report(rows.clone());
        for line in [
            "**Jobs completed: 60.0%** (3 of 5).",
            "**2 jobs start from a file that this kernel wrote itself.** A mistake can cancel itself out there, so they say less. Of the others 33.3% are completed (1 of 3).\n",
            "| Kernel | Jobs | Right | Wrong | Not judged |\n|---|---:|---:|---:|---:|\n| mine (this kernel itself) | 2 | 2 | 0 | 0 |\n| other | 2 | 1 | 1 | 0 |\n| third | 1 | 0 | 0 | 1 |\n",
        ] {
            assert!(text.contains(line), "{line}\n{text}");
        }
        let text = report(rows[..2].to_vec());
        assert!(text.contains(" There are no others that could be judged.\n"));
        // Without such a file there is nothing to say, and without a writer there is no table.
        let text = report(rows[2..].to_vec());
        assert!(!text.contains("wrote itself") && text.contains("### Who wrote"));
        assert!(!report(rows[5..].to_vec()).contains("wrote"));
    }

    #[test]
    fn a_long_list_ends_with_a_count() {
        let ids = (0..).map(|n| format!("x-{n}")).filter(|id| !is_holdout(id));
        let rows = ids.take(NAMED + 2).map(|id| job(&id, &[GOOD, BAD]));
        let text = report(rows.collect());
        assert_eq!(text.matches("| 1 of 3, edit |").count(), NAMED);
        assert!(text.contains("\nThe ledger names 2 more.\n"));
    }

    #[test]
    fn a_ledger_from_before_still_has_a_report() {
        let mut row = job(&id("old", false), &[GOOD, BAD]);
        row.planned = None;
        row.steps[1].asks = Vec::new();
        let text = report(vec![row]);
        assert!(text.contains("| 1, edit | `edit-1` | Wrong: "), "{text}");
        assert!(!text.contains("what they ask for"));
    }

    #[test]
    fn an_impossible_request_to_a_part_is_no_job() {
        let mut row = job("live", &[GOOD, GOOD, GOOD]);
        row.planned = None;
        row.must_refuse = Some(MustRefuse {
            request: "N4".to_owned(),
            answer: Answer::RefusedByKernel,
        });
        let text = report(vec![row]);
        assert!(text.contains("**Impossible requests refused: 100.0%**"));
        assert!(text.contains("### The steps by kind"));
        assert!(
            !text.contains("## Jobs") && !text.contains("Jobs completed"),
            "{text}"
        );
    }
}
