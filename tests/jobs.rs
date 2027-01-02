//! Whole jobs with the toy adapter: a right one, and every bad habit that a kernel can have
//! in one.
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::path::{Path, PathBuf};
use std::time::{Duration, Instant};

use lupabench::case::Config;
use lupabench::corpus::CaseFile;
use lupabench::judge::{Grade, Tolerances, Verdict};
use lupabench::ledger::{Answer, Ended, Ledger, MustRefuse, Row, RunInfo, StartFile};
use lupabench::protocol::{Adapter, Failure, PROTOCOL, Request, Response};
use lupabench::suite::{Suite, digest, evaluate};
use serde_json::{Value, json};

const TOY: &str = env!("CARGO_BIN_EXE_lupabench-toy-adapter");

/// What is known of a block of 20 x 14 mm and this height.
fn answer(high: f64) -> Value {
    json!({
        "volume": 280.0 * high,
        "area": 68.0f64.mul_add(high, 560.0),
        "bbox": {"min": [-10, -7, 0], "max": [10, 7, high]},
        "witnesses": [[[0, 0, high - 0.4], true], [[0, 0, high + 0.4], false]],
        "clearance": 0.4,
        "shells": 1,
    })
}

fn block(id: &str) -> Value {
    let corners = [[-10, -7], [10, -7], [10, 7], [-10, 7]];
    let sides: Vec<Value> = (0..4)
        .map(|i| json!({"type": "line", "start": corners[i], "end": corners[(i + 1) % 4]}))
        .collect();
    let frame = json!({"origin": [0, 0, 0], "x": [1, 0, 0], "y": [0, 1, 0], "z": [0, 0, 1]});
    json!({"format": "lupabench.history/1", "id": id, "features": [
        {"type": "extrude", "name": "block", "operation": "new", "from": 0, "to": 10,
         "profiles": [{"frame": frame, "profile": {"outer": {"segments": sides}, "holes": []}}]}
    ]})
}

fn up(name: &str, by: f64) -> Value {
    json!([{"type": "move_faces", "name": name, "by": [0, 0, by],
            "faces": [{"type": "extreme", "direction": [0, 0, 1]}]}])
}

fn edit(name: &str, by: f64, high: f64) -> Value {
    json!({"type": "edit", "name": name, "features": up("move", by), "expected": answer(high)})
}

fn cancel(name: &str) -> Value {
    json!({"type": "cancel", "name": "stop", "features": up(name, 5.0), "after_ms": 100,
           "expected": answer(18.0)})
}

/// Two edits, something impossible, something slow, and what is saved in between.
fn job(id: &str) -> Value {
    json!({
        "format": "lupabench.job/1",
        "id": id,
        "start": {"history": block(id), "expected": answer(10.0)},
        "steps": [
            {"type": "save"},
            {"type": "reopen"},
            edit("raise", 3.0, 13.0),
            {"type": "refuse", "name": "vanish", "features": up("move", -40.0), "request": "N4"},
            edit("lower", -1.0, 12.0),
            cancel("slow"),
            edit("more", 2.0, 14.0),
            {"type": "save"},
        ],
    })
}

fn folder(name: &str) -> PathBuf {
    let dir = Path::new(env!("CARGO_TARGET_TMPDIR")).join("jobs");
    std::fs::create_dir_all(&dir).unwrap();
    dir.join(name)
}

/// Run a job with an adapter that has a habit.
fn run_as(id: &str, job: &Value, habit: &str) -> Row {
    run_for(id, job, habit, Duration::from_secs(20))
}

fn run_for(id: &str, job: &Value, habit: &str, timeout: Duration) -> Row {
    run_in(Suite::Job, id, job, habit, timeout)
}

fn run_in(suite: Suite, id: &str, job: &Value, habit: &str, timeout: Duration) -> Row {
    run_with(suite, id, job, &config(suite, habit, timeout))
}

fn run_with(suite: Suite, id: &str, job: &Value, config: &Config) -> Row {
    let path = folder(&format!("{id}.json"));
    std::fs::write(&path, job.to_string()).unwrap();
    let id = id.to_owned();
    evaluate(&CaseFile { id, path }, suite, config).row
}

fn config(suite: Suite, habit: &str, timeout: Duration) -> Config {
    let toy = |habit: &str| {
        let habit = format!("LUPABENCH_TOY_JOB={habit}");
        Adapter::new(vec!["env".to_owned(), habit, TOY.to_owned()])
    };
    Config {
        adapter: toy(habit),
        kernel: None,
        // Only what is saved in a job has to be read by another kernel.
        reference_adapter: (suite == Suite::Job).then(|| toy("")),
        abc: None,
        tolerances: Tolerances::default(),
        timeout,
    }
}

fn run(id: &str, habit: &str) -> Row {
    run_as(id, &job(id), habit)
}

/// The kind and verdict of every step.
fn steps(row: &Row) -> Vec<(&str, Verdict)> {
    let steps = row.steps.iter();
    steps.map(|s| (s.step.as_str(), s.verdict)).collect()
}

#[test]
fn a_right_job_is_right_after_every_step() {
    let row = run("right", "");
    let kinds = [
        "start", "save", "reopen", "edit", "refuse", "edit", "cancel", "edit", "save",
    ];
    let all: Vec<_> = kinds.iter().map(|&kind| (kind, Verdict::Match)).collect();
    assert_eq!(steps(&row), all, "{row:?}");
    assert_eq!(
        (row.verdict, row.grade),
        (Verdict::Match, Some(Grade::Right))
    );
    assert_eq!((row.features, row.planned), (6, Some(8)));
    let stopped = &row.steps[6];
    assert_eq!(stopped.ended, Some(Ended::Kernel));
    // The edit itself takes three seconds.
    assert!(stopped.ms < 1000.0, "{stopped:?}");
    let report = Ledger::new(RunInfo::default(), vec![row]).markdown();
    for line in [
        "**Jobs completed: 100.0%** (1 of 1).",
        "| Completed: right after every step | 1 |",
        "| 3 edit | 1 | 1 |",
        "| `move_faces` | 3 | 3 |",
        "| edit | 3 | 0 |",
        "| The kernel stopped and kept its part | 1 |",
    ] {
        assert!(report.contains(line), "{line}: {report}");
    }
}

#[test]
fn a_kernel_that_does_not_stop_gets_a_saved_copy() {
    for habit in ["deaf", "stubborn"] {
        let row = run(habit, habit);
        assert_eq!(row.verdict, Verdict::Match, "{habit}: {row:?}");
        assert_eq!(row.steps[6].ended, Some(Ended::Restart), "{habit}");
        assert_eq!(row.steps.len(), 9);
        // One that says it hears a cancel is given time to do so.
        assert_eq!(row.steps[6].ms > 1900.0, habit == "stubborn", "{row:?}");
    }
}

#[test]
fn an_edit_that_is_finished_first_is_judged_and_taken_back() {
    let mut fast = job("fast");
    fast["steps"][5] = cancel("quick");
    fast["steps"][5]["expected"] = answer(17.0);
    let row = run_as("fast", &fast, "");
    assert_eq!(row.verdict, Verdict::Match, "{row:?}");
    assert_eq!(row.steps[6].ended, Some(Ended::Finished));
    // With another answer the finished edit is wrong.
    fast["steps"][5]["expected"] = answer(18.0);
    let row = run_as("fast", &fast, "");
    assert_eq!(row.verdict, Verdict::Mismatch);
    assert!(row.cause.unwrap().starts_with("step 6 cancel, "));
    assert_eq!(row.steps.len(), 7);
}

#[test]
fn every_bad_habit_ends_the_job_at_its_step() {
    for (habit, count, verdict, cause) in [
        ("none", 0, Verdict::UnsupportedFeature, "kernel: jobs"),
        (
            "unsaved",
            2,
            Verdict::UnsupportedFeature,
            "step 1 save, kernel: export",
        ),
        (
            "careless",
            5,
            Verdict::Mismatch,
            "step 4 refuse, part changed by a refused edit",
        ),
        (
            "yes",
            5,
            Verdict::Mismatch,
            "step 4 refuse, impossible edit, called valid",
        ),
        (
            "restless",
            2,
            Verdict::Mismatch,
            "step 1 save, part changed by saving it",
        ),
        (
            "worn",
            3,
            Verdict::Mismatch,
            "step 2 reopen, part changed by its file",
        ),
        ("crash", 4, Verdict::Crash, "step 3 edit, adapter crashed"),
        ("chatty", 4, Verdict::Crash, "step 3 edit, protocol error"),
    ] {
        let row = run(habit, habit);
        assert_eq!(row.verdict, verdict, "{habit}: {row:?}");
        let found = row.cause.clone().unwrap();
        assert!(found.starts_with(cause), "{habit}: {found}");
        assert_eq!(row.steps.len(), count, "{habit}");
        let right = row.steps.iter().filter(|s| s.verdict.reproduced()).count();
        assert_eq!(right, count.saturating_sub(1), "{habit}");
    }
}

#[test]
fn a_cancel_that_changes_the_part_is_caught() {
    let mut half = job("half");
    // The slow one comes after an edit that would show, and is spoiled with it.
    half["steps"][5]["features"] = json!([up("move", 1.0)[0], up("slow", 4.0)[0]]);
    half["steps"][5]["expected"] = answer(17.0);
    assert_eq!(run_as("half", &half, "").verdict, Verdict::Match);
    half["steps"].as_array_mut().unwrap().drain(3..4);
    let row = run_as("half", &half, "careless");
    assert_eq!(row.verdict, Verdict::Mismatch, "{row:?}");
    let cause = row.cause.unwrap();
    assert!(
        cause.starts_with("step 5 cancel, part changed by a cancelled edit"),
        "{cause}"
    );
}

#[test]
fn a_saved_copy_has_to_be_the_part_that_was_given_up() {
    // It is cancelled at once, and then again when the copy is made of a part that nobody saved.
    let mut only = job("copy");
    only["steps"] = json!([cancel("slow")]);
    assert_eq!(run_as("copy", &only, "deaf").verdict, Verdict::Match);
    let row = run_as("copy", &only, "deaf,worn");
    let cause = "step 1 cancel, saved copy, part changed by its file";
    assert_eq!(row.cause.as_deref(), Some(cause), "{row:?}");
    let row = run_as("copy", &only, "restless");
    let cause = row.cause.unwrap();
    let changed = "step 1 cancel, part changed by saving it";
    assert!(cause.starts_with(changed), "{cause}");
    // The finished edit is right, and the copy is not.
    only["steps"] = json!([cancel("quick")]);
    only["steps"][0]["expected"] = answer(15.0);
    assert_eq!(run_as("copy", &only, "").verdict, Verdict::Match);
    let row = run_as("copy", &only, "worn");
    let cause = "step 1 cancel, saved copy, part changed by its file";
    assert_eq!(row.cause.as_deref(), Some(cause), "{row:?}");
}

#[test]
fn the_worse_of_two_looks_at_a_step_counts() {
    // Each time the part is saved it changes by less than anyone would call a change. After
    // the second time it is no strict match any more, but the file still is.
    let mut twice = job("twice");
    let save = json!({"type": "save"});
    for (last, habit) in [(save.clone(), "uneasy"), (cancel("slow"), "uneasy,deaf")] {
        twice["steps"] = json!([save, last]);
        let row = run_as("twice", &twice, habit);
        let verdicts: Vec<_> = row.steps.iter().map(|s| s.verdict).collect();
        let expected = [Verdict::Match, Verdict::Match, Verdict::MatchLoose];
        assert_eq!(verdicts, expected, "{habit}: {row:?}");
        assert_eq!(row.verdict, Verdict::MatchLoose, "{habit}");
    }
}

#[test]
fn an_older_file_holds_the_part_as_it_was_then() {
    let mut back = job("back");
    back["steps"] = json!([
        {"type": "save"},
        edit("raise", 3.0, 13.0),
        {"type": "reopen"},
        edit("lower", -1.0, 9.0),
        {"type": "reopen"},
        edit("again", 1.0, 11.0),
    ]);
    assert_eq!(run_as("back", &back, "").verdict, Verdict::Match);
    back["steps"][3]["expected"] = answer(12.0);
    let row = run_as("back", &back, "");
    assert_eq!((row.verdict, row.steps.len()), (Verdict::Mismatch, 5));
}

#[test]
fn a_slow_step_has_the_time_of_any_other() {
    let mut late = job("late");
    late["steps"][5]["after_ms"] = json!(3_600_000);
    let little = Duration::from_secs(2);
    let start = Instant::now();
    let row = run_for("late", &late, "", little);
    assert_eq!(row.verdict, Verdict::Timeout, "{row:?}");
    assert_eq!(row.steps.len(), 7);
    assert!(start.elapsed() < Duration::from_secs(30));
}

#[test]
fn a_design_is_built_again_in_the_same_process() {
    let mut again = job("again");
    let mut taller = block("again");
    taller["features"][0]["to"] = json!(16);
    let rebuild = json!({"type": "rebuild", "name": "taller", "history": taller,
                         "expected": answer(16.0)});
    again["steps"] = json!([
        {"type": "save"},
        rebuild,
        edit("raise", 2.0, 18.0),
        {"type": "reopen"},
        edit("raise", 3.0, 13.0),
    ]);
    let row = run_as("again", &again, "");
    let kinds = ["start", "save", "rebuild", "edit", "reopen", "edit"];
    let all: Vec<_> = kinds.iter().map(|&kind| (kind, Verdict::Match)).collect();
    assert_eq!(steps(&row), all, "{row:?}");
    // The old part, and the new part with another answer.
    let stale = run_as("again", &again, "stale");
    assert_eq!((stale.verdict, stale.steps.len()), (Verdict::Mismatch, 3));
    assert!(stale.cause.unwrap().starts_with("step 2 rebuild, "));
    // The process has just ended in a finer mesh. That does not hide it.
    let mut at_once = again.clone();
    at_once["steps"] = json!([again["steps"][1]]);
    for habit in ["stale", "quits,stale"] {
        let stale = finer("again", &at_once, habit);
        assert_eq!((stale.verdict, stale.steps.len()), (Verdict::Mismatch, 2));
        assert!(stale.cause.unwrap().starts_with("step 1 rebuild, "));
    }
    // Its answer has to be that of its history, which is one of this job and makes sense.
    for what in ["another answer", "another job", "no features"] {
        let mut odd = again.clone();
        let step = &mut odd["steps"][1];
        match what {
            "another answer" => step["expected"] = answer(16.5),
            "another job" => step["history"]["id"] = json!("other"),
            _ => step["history"]["features"] = json!([]),
        }
        let row = run_as("again", &odd, "");
        assert_eq!(row.verdict, Verdict::ReferenceInvalid, "{what}: {row:?}");
        assert!(row.steps.is_empty(), "{what}");
    }
}

#[test]
fn a_wrong_edit_and_a_refused_one_are_told_apart() {
    let mut wrong = job("wrong");
    wrong["steps"][2]["expected"] = answer(13.5);
    let row = run_as("wrong", &wrong, "");
    assert_eq!(
        (row.verdict, row.steps.len()),
        (Verdict::Mismatch, 4),
        "{row:?}"
    );
    let mut refused = job("wrong");
    refused["steps"][2] = edit("vanish", -30.0, 13.0);
    let row = run_as("wrong", &refused, "");
    assert_eq!(
        (row.verdict, row.steps.len()),
        (Verdict::Refused, 4),
        "{row:?}"
    );
    assert_eq!(row.cause.unwrap(), "step 3 edit, move_faces");
}

#[test]
fn a_job_starts_with_a_file_too() {
    let mut job = job("file");
    let text = block("file").to_string();
    std::fs::write(folder("file.step"), &text).unwrap();
    job["start"] = json!({"file": digest(text.as_bytes()), "expected": answer(10.0)});
    assert_eq!(run_as("file", &job, "").verdict, Verdict::Match);
    job["start"]["file"] = json!(digest(b"another"));
    let row = run_as("file", &job, "");
    assert_eq!(row.verdict, Verdict::ReferenceInvalid);
}

#[test]
fn a_kernel_that_reads_its_own_file_is_marked() {
    let text = block("own").to_string();
    std::fs::write(folder("own.step"), &text).unwrap();
    let mut job = job("own");
    job["start"] = json!({"file": digest(text.as_bytes()), "expected": answer(10.0)});
    assert_eq!(run_as("own", &job, "").start_file, None);
    // Some adapters add a word to the name of their kernel, such as `OCCT reference`.
    for (by, own) in [("toy", true), ("toy reader", true), ("toys", false)] {
        job["start"]["by"] = json!(by);
        let by = by.to_owned();
        for habit in ["", "none"] {
            let row = run_as("own", &job, habit);
            assert_eq!(row.verdict == Verdict::Match, habit.is_empty());
            let by = by.clone();
            assert_eq!(row.start_file, Some(StartFile { by, own }), "{habit}");
        }
    }
    for by in ["", " ", "a|b", "a\nb", &"a".repeat(41)] {
        job["start"]["by"] = json!(by);
        let row = run_as("own", &job, "");
        assert_eq!(row.verdict, Verdict::ReferenceInvalid, "{by}");
        assert!(row.steps.is_empty(), "{by}");
    }
    // A history has no writer.
    job["start"] = json!({"history": block("own"), "expected": answer(10.0), "by": "toy"});
    let row = run_as("own", &job, "");
    assert_eq!(row.verdict, Verdict::ReferenceInvalid);
}

/// What a kernel makes of a job when it fails with the finer mesh that the judge would like.
fn finer(id: &str, job: &Value, habit: &str) -> Row {
    let mut config = config(Suite::Job, habit, Duration::from_secs(1));
    config.adapter.max_stdout = 1 << 20;
    run_with(Suite::Job, id, job, &config)
}

/// The judge wants it to look at the kernel's own numbers. The job does not.
#[test]
fn a_finer_mesh_that_fails_is_no_failure_of_the_job() {
    let unmeasured = |row: &Row| {
        let comparison = row.comparison.as_ref().unwrap();
        comparison.unmeasured.clone().unwrap_or_default()
    };
    for (habit, why) in [
        ("quits", "Crash"),
        ("hangs", "Timeout"),
        ("floods", "more than 1048576 bytes"),
        // Not before the part was edited and saved, so there is more to do once more.
        ("quits,late", "Crash"),
    ] {
        let id = format!("finer-{}", habit.replace(',', "-"));
        let mut long = job(&id);
        // After the last step the row has what another kernel reads.
        long["steps"].as_array_mut().unwrap().pop();
        let started = Instant::now();
        let row = finer(&id, &long, habit);
        assert_eq!(row.verdict, Verdict::Match, "{habit}: {row:?}");
        assert_eq!(row.steps.len(), 8, "{habit}");
        // Each of them would take five seconds.
        assert!(started.elapsed() < Duration::from_secs(20), "{habit}");
        assert!(unmeasured(&row).contains(why), "{habit}: {row:?}");
        // Nothing comes after the only look.
        let text = block(&id).to_string();
        std::fs::write(folder(&format!("{id}.step")), &text).unwrap();
        let mut short = job(&id);
        short["start"] = json!({"file": digest(text.as_bytes()), "expected": answer(10.0)});
        short["steps"] = json!([]);
        let row = finer(&id, &short, habit);
        assert_eq!(steps(&row), [("start", Verdict::Match)], "{habit}");
        assert_eq!(unmeasured(&row).is_empty(), habit.ends_with("late"));
    }
}

/// Each is opened again from the file of its time, and not from the newest one.
#[test]
fn a_part_comes_back_from_the_file_that_it_was_opened_from() {
    let mut job = job("earlier");
    job["steps"] = json!([
        {"type": "save"},
        {"type": "reopen"},
        edit("raise", 3.0, 13.0),
        {"type": "save"},
        edit("lower", -1.0, 12.0),
        {"type": "reopen"},
        edit("more", 2.0, 15.0),
        cancel("slow"),
    ]);
    let row = finer("earlier", &job, "quits,late");
    let all = row.steps.iter().all(|step| step.verdict == Verdict::Match);
    assert!(all && row.steps.len() == 9, "{row:?}");
}

/// A cancel can end in three ways, and after two of them another process has the part.
#[test]
fn a_part_comes_back_after_every_kind_of_cancel() {
    let mut job = job("cancelled");
    job["steps"] = json!([
        cancel("slow"),
        edit("raise", 3.0, 13.0),
        {"type": "save"},
        edit("lower", -1.0, 12.0),
        {"type": "reopen"},
        edit("more", 2.0, 15.0),
    ]);
    let ends = |row: &Row| -> Vec<_> {
        let steps = row.steps.iter();
        steps.map(|s| (s.verdict, s.ended)).collect()
    };
    for (habit, ended) in [
        ("", Ended::Kernel),
        ("deaf", Ended::Restart),
        ("stubborn", Ended::Restart),
    ] {
        let sound = run_as("cancelled", &job, habit);
        let row = finer("cancelled", &job, &format!("quits,late,{habit}"));
        assert_eq!(ends(&row), ends(&sound), "{habit}: {row:?}");
        assert_eq!(row.steps[1].ended, Some(ended), "{habit}");
        assert_eq!((row.verdict, row.steps.len()), (Verdict::Match, 7));
    }
    // The look at the edit that was finished first ends the process. The saved copy is opened
    // in its place, and not the part with that edit.
    let mut quick = job.clone();
    quick["steps"][0] = cancel("quick");
    quick["steps"][0]["expected"] = answer(15.0);
    let row = finer("cancelled", &quick, "quits,soon");
    assert_eq!(ends(&row), ends(&run_as("cancelled", &quick, "")));
    assert_eq!(row.steps[1].ended, Some(Ended::Finished));
    assert_eq!((row.verdict, row.steps.len()), (Verdict::Match, 7));
}

#[test]
fn steps_that_are_done_once_more_take_no_time() {
    let mut job = job("timed");
    let slow = json!({"type": "edit", "name": "slow", "features": up("slow", 3.0),
                      "expected": answer(13.0)});
    job["steps"] = json!([slow, {"type": "save"}, edit("more", 2.0, 15.0)]);
    let mut config = config(Suite::Job, "quits,late", Duration::from_secs(20));
    config.adapter.max_stdout = 1 << 20;
    let started = Instant::now();
    let row = run_with(Suite::Job, "timed", &job, &config);
    assert_eq!((row.verdict, row.steps.len()), (Verdict::Match, 4));
    // The slow edit takes three seconds each time.
    assert!(started.elapsed() > Duration::from_secs(6));
    assert!(
        row.steps[1].ms > 2900.0 && row.steps[3].ms < 1500.0,
        "{row:?}"
    );
}

/// Run a job with a kernel that ends with the finer mesh. Its third process, which does the
/// steps of the job once more, can have other habits than the two before.
fn another_time(id: &str, job: &Value, [before, then]: [&str; 2]) -> Row {
    let [script, count] = ["sh", "count"].map(|end| folder(&format!("{id}.{end}")));
    let _ = std::fs::remove_file(&count);
    let text = format!(
        "echo >> '{0}'\nhabit={before}\n[ $(wc -l < '{0}') -ge 3 ] && habit={then}\n\
         LUPABENCH_TOY_JOB=quits,late,$habit exec '{TOY}'\n",
        count.display()
    );
    std::fs::write(&script, text).unwrap();
    let mut config = config(Suite::Job, "", Duration::from_secs(20));
    config.adapter = Adapter::new(vec!["sh".to_owned(), script.display().to_string()]);
    let row = run_with(Suite::Job, id, job, &config);
    assert_eq!(std::fs::read(&count).unwrap().len(), 3);
    row
}

/// Nobody can say what it would have done without the finer mesh.
#[test]
fn a_kernel_that_shows_another_part_the_second_time_is_not_judged() {
    let lost = |row: &Row| {
        assert_eq!(row.verdict, Verdict::ReferenceInvalid, "{row:?}");
        let cause = row.cause.as_deref().unwrap();
        assert!(cause.ends_with(", part lost in a finer mesh"), "{cause}");
        let why = row.reason.as_ref().unwrap();
        assert!(why.contains("another answer"), "{why}");
        let before = row.steps.len() - 1;
        assert!(steps(row)[..before].iter().all(|s| s.1 == Verdict::Match));
        before
    };
    let whole = job("another");
    for (habit, steps) in [("hasty", 6), ("shaky", 6)] {
        assert_eq!(lost(&another_time("another", &whole, ["", habit])), steps);
    }
    // One that keeps a finer mesh shows it again, because it is asked for it again.
    for habit in ["", "keeps"] {
        let row = another_time("another", &whole, [habit; 2]);
        assert_eq!(row.verdict, Verdict::Match, "{habit}: {row:?}");
    }

    // Two parts that have the same numbers when they are turned round: half of the block, which
    // its test points tell from the turned one, and one that stands on its wider side.
    let turned = |corners: &[[f64; 2]], within: [f64; 2], outside: [f64; 2]| {
        let sides: Vec<_> = (0..corners.len())
            .map(|i| (corners[i], corners[(i + 1) % corners.len()]))
            .collect();
        let around: f64 = sides
            .iter()
            .map(|(a, b)| (a[0] - b[0]).hypot(a[1] - b[1]))
            .sum();
        let twice: f64 = sides
            .iter()
            .map(|(a, b)| a[0].mul_add(b[1], -(a[1] * b[0])))
            .sum();
        let answer = |high: f64| {
            json!({
                "volume": twice / 2.0 * high,
                "area": around.mul_add(high, twice),
                "bbox": {"min": [-10, -7, 0], "max": [10, 7, high]},
                "witnesses": [[[within[0], within[1], 1], true], [[outside[0], outside[1], 1], false]],
                "clearance": 0.4,
                "shells": 1,
            })
        };
        let mut part = block("turned");
        let outer = &mut part["features"][0]["profiles"][0]["profile"]["outer"];
        let lines = sides.iter();
        outer["segments"] = lines
            .map(|(a, b)| json!({"type": "line", "start": a, "end": b}))
            .collect();
        let raise = |by: f64, high: f64| json!({"type": "edit", "name": "raise", "features": up("move", by), "expected": answer(high)});
        let mut job = job("turned");
        job["start"] = json!({"history": part, "expected": answer(10.0)});
        job["steps"] = json!([raise(3.0, 13.0), {"type": "save"}, raise(1.0, 14.0)]);
        job
    };
    let half = [[-10.0, -7.0], [10.0, -7.0], [10.0, 7.0]];
    let wide = [[-10.0, -7.0], [10.0, -7.0], [5.0, 7.0], [-5.0, 7.0]];
    for job in [
        turned(&half, [5.0, -4.0], [-5.0, 4.0]),
        turned(&wide, [0.0, 0.0], [9.0, 0.0]),
    ] {
        let row = another_time("turned", &job, ["", ""]);
        assert_eq!(row.verdict, Verdict::Match, "{row:?}");
        assert_eq!(lost(&another_time("turned", &job, ["", "dizzy"])), 3);
    }
}

/// Here the program is gone from the disk when it is needed for the third time. It is a link to
/// the shell, because a program that was only just written does not always start.
#[test]
fn a_kernel_that_does_not_start_again_is_not_judged() {
    let [program, script, mark] = ["vanishing", "vanishing.sh", "vanishing.mark"].map(folder);
    for file in [&program, &mark] {
        let _ = std::fs::remove_file(file);
    }
    std::os::unix::fs::symlink("/bin/sh", &program).unwrap();
    let text = format!(
        "[ -e '{0}' ] && rm '{1}'\n: > '{0}'\nLUPABENCH_TOY_JOB=quits exec '{TOY}'\n",
        mark.display(),
        program.display()
    );
    std::fs::write(&script, text).unwrap();
    let mut config = config(Suite::Job, "", Duration::from_secs(20));
    let command = [&program, &script].map(|path| path.display().to_string());
    config.adapter = Adapter::new(command.to_vec());
    let row = run_with(Suite::Job, "vanishing", &job("vanishing"), &config);
    assert_eq!(row.verdict, Verdict::ReferenceInvalid, "{row:?}");
    let cause = row.cause.as_deref().unwrap();
    assert_eq!(cause, "step 1 save, part lost in a finer mesh");
}

/// It did greet when the run began. Without that, nobody can say whose file it is.
#[test]
fn a_kernel_that_does_not_even_greet_has_its_own_file_all_the_same() {
    let text = block("mum").to_string();
    std::fs::write(folder("mum.step"), &text).unwrap();
    let mut job = job("mum");
    job["start"] =
        json!({"file": digest(text.as_bytes()), "expected": answer(10.0), "by": "toy reader"});
    for (kernel, own) in [
        (Some("toy"), Some(true)),
        (Some("toys"), Some(false)),
        (None, None),
    ] {
        let mut config = config(Suite::Job, "", Duration::from_secs(60));
        config.adapter = Adapter::new(vec!["false".to_owned()]);
        config.kernel = kernel.map(str::to_owned);
        let row = run_with(Suite::Job, "mum", &job, &config);
        assert_eq!(row.verdict, Verdict::Crash, "{row:?}");
        assert_eq!(row.start_file.map(|file| file.own), own, "{kernel:?}");
    }
}

#[test]
fn a_job_can_be_to_read_a_file_and_no_more() {
    let text = block("only").to_string();
    std::fs::write(folder("only.step"), &text).unwrap();
    let start = json!({"file": digest(text.as_bytes()), "expected": answer(10.0)});
    let mut job = json!({"format": "lupabench.job/1", "id": "only", "start": start, "steps": []});
    let row = run_as("only", &job, "");
    assert_eq!(steps(&row), [("start", Verdict::Match)], "{row:?}");
    assert_eq!((row.grade, row.planned), (Some(Grade::Right), Some(0)));
    let report = Ledger::new(RunInfo::default(), vec![row]).markdown();
    assert!(report.contains("**Jobs completed: 100.0%** (1 of 1)."));
    job["start"]["expected"] = answer(11.0);
    let row = run_as("only", &job, "");
    assert_eq!(steps(&row), [("start", Verdict::Mismatch)], "{row:?}");
}

#[test]
fn a_job_without_a_meaning_is_not_run() {
    for what in [
        "format",
        "id",
        "no steps",
        "no start",
        "nothing saved",
        "no twin",
        "free text",
        "no answer",
        "no features",
    ] {
        let mut odd = job("odd");
        match what {
            "format" => odd["format"] = json!("lupabench.job/2"),
            "id" => odd["id"] = json!("other"),
            "no steps" => odd["steps"] = json!([]),
            "no start" => odd["start"] = json!({"expected": answer(10.0)}),
            "nothing saved" => odd["steps"] = json!([{"type": "reopen"}]),
            "no twin" => drop(odd["steps"].as_array_mut().unwrap().remove(4)),
            "free text" => odd["steps"][2]["name"] = json!("Raise it"),
            "no answer" => odd["steps"][2]["expected"]["volume"] = json!(0),
            _ => odd["steps"][2]["features"] = json!([]),
        }
        let row = run_as("odd", &odd, "");
        assert_eq!(row.verdict, Verdict::ReferenceInvalid, "{what}: {row:?}");
        assert!(row.steps.is_empty(), "{what}");
    }
}

/// A block, and its top face moved right through it. The twin moves it a little.
fn refusal(id: &str) -> Value {
    let history = |by: f64| {
        let first = block(id)["features"][0].clone();
        json!({"format": "lupabench.history/3", "id": id, "features": [first, up("move", by)[0]]})
    };
    json!({
        "format": "lupabench.refusal/2",
        "request": "N4",
        "start": {"features": 1, "expected": answer(10.0)},
        "history": history(-40.0),
        "possible": {"format": "lupabench.case/1", "history": history(-2.0), "expected": answer(8.0)},
    })
}

fn run_refusal(id: &str, case: &Value, habit: &str) -> Row {
    run_in(Suite::Refusal, id, case, habit, Duration::from_secs(20))
}

#[test]
fn a_refusal_counts_when_the_part_is_unharmed_and_goes_on() {
    use Verdict::{Crash, Match, MatchLoose, Mismatch, Refused, UnsupportedFeature};
    const UNSEEN: &str = "step 1 refuse, part not shown after a refused edit, ";
    let ends = |k: usize| ["start", "refuse", "edit"][..k].to_vec();
    for (habit, verdict, answer, count, cause) in [
        ("", Match, Answer::RefusedByKernel, 3, ""),
        (
            "guarded",
            MatchLoose,
            Answer::RefusedByAdapter,
            3,
            "step 1 refuse, refused by the adapter",
        ),
        (
            "silent",
            MatchLoose,
            Answer::Refused,
            3,
            "step 1 refuse, refused, and not said by whom",
        ),
        // It refuses the twin as well, so its refusal says nothing.
        ("no", Refused, Answer::RefusedByKernel, 3, "step 2 edit, "),
        (
            "careless",
            Mismatch,
            Answer::Changed,
            2,
            "step 1 refuse, part changed by a refused edit",
        ),
        // Whether the part has changed is not known.
        ("blind", Refused, Answer::NotShown, 2, UNSEEN),
        ("mute", UnsupportedFeature, Answer::NotShown, 2, UNSEEN),
        ("dazed", Crash, Answer::NotShown, 2, UNSEEN),
        ("faint", Crash, Answer::NotShown, 2, UNSEEN),
        (
            "yes",
            Mismatch,
            Answer::Valid,
            2,
            "step 1 refuse, impossible edit, called valid",
        ),
        (
            "lost",
            Mismatch,
            Answer::Invalid,
            2,
            "step 1 refuse, impossible edit, called done, and then no part",
        ),
        (
            "crash",
            Crash,
            Answer::Nothing,
            2,
            "step 1 refuse, adapter crashed",
        ),
        (
            "none",
            UnsupportedFeature,
            Answer::Nothing,
            0,
            "kernel: jobs",
        ),
    ] {
        let id = &format!("live-{habit}");
        let row = run_refusal(id, &refusal(id), habit);
        assert_eq!(row.verdict, verdict, "{habit}: {row:?}");
        let request = "N4".to_owned();
        assert_eq!(row.must_refuse, Some(MustRefuse { request, answer }));
        assert!(
            row.cause.as_deref().unwrap_or("").starts_with(cause),
            "{row:?}"
        );
        let kinds: Vec<_> = steps(&row).iter().map(|(kind, _)| *kind).collect();
        assert_eq!(kinds, ends(count), "{habit}");
        assert_eq!(row.features, 2, "{habit}");
        let told = row.steps.iter().filter_map(|step| step.answer).count();
        assert_eq!(told, usize::from(count > 1), "{habit}");
    }
}

#[test]
fn a_report_tells_a_live_refusal_from_one_without_a_part() {
    let rows = ["", "careless", "no", "lost", "blind"].map(|habit| {
        let id = format!("told-{habit}");
        run_refusal(&id, &refusal(&id), habit)
    });
    let mut wrong = refusal("told-start");
    // The part is right, and the case says something else about it.
    wrong["start"]["expected"] = answer(10.5);
    wrong["start"]["expected"]["bbox"] = answer(10.0)["bbox"].clone();
    let unasked = run_refusal("told-start", &wrong, "");
    let request = "N4".to_owned();
    let answer = Answer::NotAsked;
    assert_eq!(unasked.must_refuse, Some(MustRefuse { request, answer }));
    assert_eq!(unasked.steps.len(), 1);
    let rows = rows.into_iter().chain([unasked]).collect();
    let report = Ledger::new(RunInfo::default(), rows).markdown();
    for line in [
        "**Impossible requests refused: 16.7%**",
        "built and the part that was there before is unchanged.",
        "| Twin not built either | Refused, and the part changed | Refused, and the part not shown again | Part called valid |",
        "| N4 | 1 | 0 | 0 | 1 | 1 | 1 | 0 | 1 | 0 | 1 |",
    ] {
        assert!(report.contains(line), "{line}: {report}");
    }
}

#[test]
fn a_live_refusal_without_a_meaning_is_not_run() {
    for what in [
        "another start",
        "everything is the start",
        "nothing is the start",
        "no start",
        "start of the older format",
        "start with another answer",
        "another request",
        "same request",
        "impossible twin",
    ] {
        let mut odd = refusal("odd-live");
        match what {
            // The change is in the part that is there already.
            "another start" => {
                odd["possible"]["history"]["features"][1] = odd["history"]["features"][1].clone();
                odd["possible"]["history"]["features"][0]["to"] = json!(11);
            }
            "everything is the start" => odd["start"]["features"] = json!(2),
            "nothing is the start" => odd["start"]["features"] = json!(0),
            "no start" => drop(odd.as_object_mut().unwrap().remove("start")),
            "start of the older format" => odd["format"] = json!("lupabench.refusal/1"),
            "start with another answer" => odd["start"]["expected"] = answer(11.0),
            "another request" => odd["request"] = json!("N12"),
            "same request" => odd["history"] = odd["possible"]["history"].clone(),
            _ => odd["possible"]["history"]["features"][1]["faces"] = json!([]),
        }
        let row = run_refusal("odd-live", &odd, "");
        assert_eq!(row.verdict, Verdict::ReferenceInvalid, "{what}: {row:?}");
        assert!(row.steps.is_empty() && row.must_refuse.is_none(), "{what}");
    }
}

#[test]
fn an_adapter_that_writes_too_much_has_to_wait() {
    let mark = folder("written");
    let _ = std::fs::remove_file(&mark);
    // Four million empty lines after one answer. A mark says that they have all been taken.
    let script = format!(
        r#"read a; echo '{{"protocol":"{PROTOCOL}","status":"done"}}'
        head -c 4000000 /dev/zero | tr '\0' '\n'; echo x > '{}'; read b"#,
        mark.display()
    );
    let adapter = Adapter::new(vec!["sh".into(), "-c".into(), script]);
    let mut session = adapter.start().unwrap();
    let second = Duration::from_secs(10);
    let done = session.ask(&Request::Cancel, second);
    assert_eq!(done, Ok(Response::Done { ms: None }));
    std::thread::sleep(Duration::from_secs(1));
    assert!(!mark.exists(), "it did not have to wait");
    let next = session.ask(&Request::Cancel, second);
    assert!(matches!(next, Err(Failure::Protocol(_))), "{next:?}");
    let start = Instant::now();
    drop(session);
    assert!(start.elapsed() < Duration::from_secs(5));
}

#[test]
fn a_session_ends_with_its_adapter() {
    let sh = |script: &str| Adapter::new(vec!["sh".into(), "-c".into(), script.into()]);
    let answer = format!(r#"{{"protocol":"{PROTOCOL}","status":"done"}}"#);
    // It answers one line at a time, and the last one may lack its end.
    let mut session = sh(&format!(
        "read a; echo '{answer}'; read b; printf '{answer}'"
    ))
    .start()
    .unwrap();
    let second = Duration::from_secs(10);
    for _ in 0..2 {
        let done = session.ask(&Request::Cancel, second);
        assert_eq!(done, Ok(Response::Done { ms: None }));
    }
    let gone = session.ask(&Request::Cancel, second);
    assert!(matches!(gone, Err(Failure::Crash(_))), "{gone:?}");
    // Its last words are kept.
    let mut session = sh("read a; echo boom >&2; exit 3").start().unwrap();
    match session.ask(&Request::Hello, second) {
        Err(Failure::Crash(why)) => assert!(why.contains("boom"), "{why}"),
        other => panic!("{other:?}"),
    }
    // Too much, or nothing at all.
    let mut flood = sh("tr '\\0' x < /dev/zero");
    flood.max_stdout = 1 << 20;
    let flooded = flood.start().unwrap().ask(&Request::Hello, second);
    assert!(matches!(flooded, Err(Failure::Crash(_))), "{flooded:?}");
    let start = Instant::now();
    let little = Duration::from_millis(200);
    let mut silent = sh("sleep 30 & wait").start().unwrap();
    assert_eq!(
        silent.ask(&Request::Hello, little),
        Err(Failure::Timeout(little))
    );
    drop(silent);
    assert!(start.elapsed() < Duration::from_secs(5));
}
