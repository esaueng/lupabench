//! The harness end to end: the synthetic fixtures through the toy adapter,
//! gated against the committed baseline, and the gate catching a crash and
//! a wrong answer.
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::path::{Path, PathBuf};
use std::process::Command;

fn root() -> PathBuf {
    PathBuf::from(env!("CARGO_MANIFEST_DIR"))
}

fn run(name: &str, env: &[(&str, &str)]) -> (bool, String, PathBuf) {
    let output = Path::new(env!("CARGO_TARGET_TMPDIR")).join(name);
    let _ = std::fs::remove_dir_all(&output);
    let mut command = Command::new(env!("CARGO_BIN_EXE_lupabench"));
    command
        .args([
            "run", "--split", "all", "--seed", "1", "--jobs", "2", "--corpus",
        ])
        .arg(root().join("fixtures/deepcad/synthetic"))
        .arg("--adapter")
        .arg(env!("CARGO_BIN_EXE_lupabench-toy-adapter"))
        .arg("--output")
        .arg(&output)
        .arg("--baseline")
        .arg(root().join("fixtures/baselines/toy.json"));
    for (k, v) in env {
        command.env(k, v);
    }
    let out = command.output().unwrap();
    let text =
        String::from_utf8_lossy(&out.stdout).into_owned() + &String::from_utf8_lossy(&out.stderr);
    (out.status.success(), text, output)
}

#[test]
fn fixtures_pass_the_gate() {
    let (ok, text, output) = run("pass", &[]);
    assert!(ok, "{text}");
    assert!(text.contains("Reference parts reproduced: 22.2%"), "{text}");
    let ledger: serde_json::Value =
        serde_json::from_str(&std::fs::read_to_string(output.join("ledger.json")).unwrap())
            .unwrap();
    let verdict = |id: &str| {
        ledger["rows"]
            .as_array()
            .unwrap()
            .iter()
            .find(|r| r["id"] == id)
            .map(|r| r["verdict"].as_str().unwrap().to_owned())
            .unwrap()
    };
    assert_eq!(verdict("box"), "match");
    assert_eq!(verdict("two-sided-block"), "match");
    assert_eq!(verdict("history-misses-reference"), "reference-invalid");
    assert_eq!(verdict("unsupported-revolve"), "unsupported-feature");
}

#[test]
fn the_gate_catches_a_crashing_adapter() {
    let (ok, text, output) = run("crash", &[("LUPABENCH_TOY_CRASH", "1")]);
    assert!(!ok, "{text}");
    assert!(text.contains("box: match -> crash"), "{text}");
    // A repro bundle holds the exact request.
    assert!(output.join("repros/box/request.json").is_file());
}

#[test]
fn the_gate_catches_a_wrong_answer() {
    let (ok, text, _) = run("skew", &[("LUPABENCH_TOY_SKEW", "0.5")]);
    assert!(!ok, "{text}");
    assert!(text.contains("box: match -> mismatch"), "{text}");
}

#[test]
fn an_inverted_result_box_leaves_a_readable_ledger() {
    let dir = Path::new(env!("CARGO_TARGET_TMPDIR")).join("inverted");
    let corpus = dir.join("corpus");
    std::fs::create_dir_all(&corpus).unwrap();
    std::fs::copy(
        root().join("fixtures/deepcad/synthetic/box.json"),
        corpus.join("box.json"),
    )
    .unwrap();
    let script = dir.join("invert.py");
    std::fs::write(
        &script,
        r#"import json, os, subprocess, sys
r = json.loads(subprocess.check_output([os.environ["TOY_ADAPTER"]], input=sys.stdin.buffer.read()))
if r["status"] == "ok":
    r["body"]["bbox"]["min"][0] = 11
print(json.dumps(r))
"#,
    )
    .unwrap();
    let cli = || Command::new(env!("CARGO_BIN_EXE_lupabench"));
    let output = dir.join("output");
    assert!(
        cli()
            .current_dir(&dir)
            .env("TOY_ADAPTER", env!("CARGO_BIN_EXE_lupabench-toy-adapter"))
            .args(["run", "--adapter", "python3 invert.py", "--corpus"])
            .arg(&corpus)
            .arg("--output")
            .arg(&output)
            .status()
            .unwrap()
            .success()
    );
    let ledger = output.join("ledger.json");
    let mut value: serde_json::Value =
        serde_json::from_slice(&std::fs::read(&ledger).unwrap()).unwrap();
    let row = &mut value["rows"][0];
    assert_eq!(row["verdict"], "mismatch");
    assert!(row["cause"].as_str().unwrap().contains("reported box"));
    assert!(row.get("comparison").is_none());
    let baseline = dir.join("baseline.json");
    assert!(
        cli()
            .args(["baseline", "--ledger"])
            .arg(&ledger)
            .arg("--output")
            .arg(&baseline)
            .status()
            .unwrap()
            .success()
    );
    // Ledgers saved before the fix must also be usable by the standalone gate.
    row["comparison"] = serde_json::json!({"reference": "box", "bbox": null});
    std::fs::write(&ledger, serde_json::to_vec(&value).unwrap()).unwrap();
    assert!(
        cli()
            .args(["gate", "--ledger"])
            .arg(ledger)
            .arg("--baseline")
            .arg(baseline)
            .status()
            .unwrap()
            .success()
    );
}

/// Run `lupabench run` over `corpus` with a crashing toy adapter.
fn run_crashing(corpus: &Path, split: &str, output: &Path) -> serde_json::Value {
    let _ = std::fs::remove_dir_all(output);
    let out = Command::new(env!("CARGO_BIN_EXE_lupabench"))
        .args([
            "run", "--split", split, "--seed", "1", "--jobs", "1", "--corpus",
        ])
        .arg(corpus)
        .arg("--adapter")
        .arg(env!("CARGO_BIN_EXE_lupabench-toy-adapter"))
        .arg("--output")
        .arg(output)
        .env("LUPABENCH_TOY_CRASH", "1")
        .output()
        .unwrap();
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    serde_json::from_str(&std::fs::read_to_string(output.join("ledger.json")).unwrap()).unwrap()
}

fn ids(ledger: &serde_json::Value) -> Vec<String> {
    ledger["rows"]
        .as_array()
        .unwrap()
        .iter()
        .map(|r| r["id"].as_str().unwrap().to_owned())
        .collect()
}

#[test]
fn held_out_cases_keep_their_ids_and_get_no_repros() {
    use lupabench::corpus::is_holdout;
    let base = Path::new(env!("CARGO_TARGET_TMPDIR")).join("holdout");
    let corpus = base.join("corpus");
    let _ = std::fs::remove_dir_all(&corpus);
    let chunk = corpus.join("0000");
    std::fs::create_dir_all(&chunk).unwrap();
    let stems: Vec<String> = (0..1000).map(|i| format!("{i:08}")).collect();
    let held = stems
        .iter()
        .find(|s| is_holdout(&format!("0000/{s}")))
        .unwrap();
    let dev = stems
        .iter()
        .find(|s| !is_holdout(&format!("0000/{s}")))
        .unwrap();
    for stem in [held, dev] {
        std::fs::copy(
            root().join("fixtures/deepcad/synthetic/box.json"),
            chunk.join(format!("{stem}.json")),
        )
        .unwrap();
    }
    // The whole corpus and the one chunk give the same held-out case.
    for dir in [&corpus, &chunk] {
        let ledger = run_crashing(dir, "holdout", &base.join("held"));
        assert_eq!(ids(&ledger), vec![format!("0000/{held}")]);
        assert_eq!(ledger["rows"][0]["verdict"], "crash");
        let repros: Vec<_> = std::fs::read_dir(base.join("held/repros"))
            .unwrap()
            .collect();
        assert!(repros.is_empty(), "held-out repros written: {repros:?}");
    }
    // Over everything, only the dev case gets a repro bundle.
    let ledger = run_crashing(&chunk, "all", &base.join("all"));
    assert_eq!(ids(&ledger).len(), 2);
    assert!(
        base.join(format!("all/repros/0000_{dev}/request.json"))
            .is_file()
    );
    assert!(!base.join(format!("all/repros/0000_{held}")).exists());
}

#[test]
fn flat_exports_keep_the_split_and_duplicates_fail_before_selection() {
    let base = Path::new(env!("CARGO_TARGET_TMPDIR")).join("flat-export");
    let corpus = base.join("corpus");
    let flat = corpus.join("flat");
    let _ = std::fs::remove_dir_all(&corpus);
    std::fs::create_dir_all(&flat).unwrap();
    let fixture = root().join("fixtures/deepcad/synthetic/box.json");
    std::fs::copy(&fixture, flat.join("00000001.json")).unwrap();
    for dir in [&flat, &corpus] {
        let dev = run_crashing(dir, "dev", &base.join("dev"));
        assert_eq!(ids(&dev), Vec::<String>::new());
        let all = run_crashing(dir, "all", &base.join("all"));
        assert_eq!(ids(&all), ["0000/00000001"]);
        assert_eq!(
            std::fs::read_dir(base.join("all/repros")).unwrap().count(),
            0
        );
    }
    // Custom names are already keyed by namespace. Dropping "flat/"
    // would move this existing holdout into the development split.
    std::fs::copy(&fixture, flat.join("case6.json")).unwrap();
    let dev = run_crashing(&corpus, "dev", &base.join("dev"));
    assert_eq!(ids(&dev), Vec::<String>::new());
    let all = run_crashing(&corpus, "all", &base.join("all"));
    assert_eq!(ids(&all), ["0000/00000001", "flat/case6"]);
    assert_eq!(
        std::fs::read_dir(base.join("all/repros")).unwrap().count(),
        0
    );
    let chunk = corpus.join("0000");
    std::fs::create_dir(&chunk).unwrap();
    std::fs::copy(fixture, chunk.join("00000001.json")).unwrap();
    let error = lupabench::corpus::list(&corpus).unwrap_err();
    assert!(error.contains("duplicate case id 0000/00000001"), "{error}");
}
