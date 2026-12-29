//! The adapter runner under hostile adapters: wrappers whose children hold
//! the pipes, adapters that never read, output floods, malformed answers.
#![cfg(unix)]
#![allow(clippy::unwrap_used, clippy::expect_used, clippy::panic)]

use std::path::PathBuf;
use std::time::{Duration, Instant};

use lupabench::protocol::{Adapter, Failure, Options, PROTOCOL, Request, Response};

fn sh(script: &str) -> Adapter {
    Adapter::new(vec!["sh".to_owned(), "-c".to_owned(), script.to_owned()])
}

fn tmp(name: &str) -> PathBuf {
    let dir = PathBuf::from(env!("CARGO_TARGET_TMPDIR")).join("protocol");
    std::fs::create_dir_all(&dir).unwrap();
    let path = dir.join(name);
    let _ = std::fs::remove_file(&path);
    path
}

/// Whether process `pid` is gone (or a zombie awaiting its reaper).
fn gone(pid: &str) -> bool {
    std::fs::read_to_string(format!("/proc/{pid}/stat")).map_or(true, |stat| {
        stat.rsplit_once(") ")
            .is_some_and(|(_, rest)| rest.starts_with('Z') || rest.starts_with('X'))
    })
}

#[test]
fn a_timeout_kills_the_wrapper_and_the_grandchild_holding_the_pipes() {
    let pidfile = tmp("grandchild.pid");
    let adapter = sh(&format!("sleep 30 & echo $! > {}; wait", pidfile.display()));
    let started = Instant::now();
    let answer = adapter.call(&Request::Hello, Duration::from_millis(300));
    let elapsed = started.elapsed();
    assert_eq!(answer, Err(Failure::Timeout(Duration::from_millis(300))));
    assert!(elapsed < Duration::from_secs(5), "took {elapsed:?}");
    let pid = std::fs::read_to_string(&pidfile).unwrap();
    let pid = pid.trim();
    if std::path::Path::new("/proc/self/stat").exists() {
        let deadline = Instant::now() + Duration::from_secs(5);
        while !gone(pid) && Instant::now() < deadline {
            std::thread::sleep(Duration::from_millis(20));
        }
        assert!(gone(pid), "grandchild {pid} outlived the request");
    }
}

#[test]
fn an_adapter_that_exits_leaves_no_process_holding_the_pipes() {
    // The wrapper answers and exits; its background child would hold the
    // pipes for 30 s. The group dies with the request instead.
    let adapter = sh(&format!(
        "cat > /dev/null; sleep 30 & printf '{{\"protocol\":\"{PROTOCOL}\",\"status\":\"error\",\"reason\":\"x\"}}'"
    ));
    let started = Instant::now();
    let answer = adapter.call(&Request::Hello, Duration::from_secs(20));
    assert!(started.elapsed() < Duration::from_secs(5));
    assert_eq!(
        answer,
        Ok(Response::Error {
            reason: "x".to_owned()
        })
    );
}

#[test]
fn a_large_request_to_an_adapter_that_never_reads_times_out() {
    // Several megabytes: far past any pipe buffer.
    let files: Vec<PathBuf> = (0..40_000)
        .map(|i| PathBuf::from(format!("/nowhere/{i:0>100}.step")))
        .collect();
    let request = Request::Reference {
        id: "big".to_owned(),
        files,
        options: Options {
            deflection: 0.1,
            mesh: true,
        },
    };
    let started = Instant::now();
    let answer = sh("sleep 30").call(&request, Duration::from_millis(300));
    let elapsed = started.elapsed();
    assert_eq!(answer, Err(Failure::Timeout(Duration::from_millis(300))));
    assert!(elapsed < Duration::from_secs(5), "took {elapsed:?}");
}

#[test]
fn an_output_flood_is_capped_and_a_crash() {
    let mut adapter = sh("yes");
    adapter.max_stdout = 1 << 20;
    let started = Instant::now();
    let answer = adapter.call(&Request::Hello, Duration::from_secs(30));
    assert!(started.elapsed() < Duration::from_secs(10));
    match answer {
        Err(Failure::Crash(why)) => assert!(why.contains("more than 1048576 bytes"), "{why}"),
        other => panic!("{other:?}"),
    }
}

#[test]
fn a_stderr_flood_is_bounded_and_times_out() {
    let mut adapter = sh("yes >&2");
    adapter.max_stderr = 4096;
    let answer = adapter.call(&Request::Hello, Duration::from_millis(500));
    assert_eq!(answer, Err(Failure::Timeout(Duration::from_millis(500))));
}

#[test]
fn a_crash_reports_the_tail_of_stderr() {
    match sh("cat > /dev/null; echo first >&2; echo boom >&2; exit 3")
        .call(&Request::Hello, Duration::from_secs(10))
    {
        Err(Failure::Crash(why)) => assert!(why.contains("boom"), "{why}"),
        other => panic!("{other:?}"),
    }
}

#[test]
fn malformed_partial_and_foreign_answers_are_protocol_errors() {
    let cases = [
        ("printf 'not json'", "unreadable"),
        ("printf '{\"protocol\": \"lupa'", "unreadable"),
        ("printf ''", "unreadable"),
        (
            "printf '{\"protocol\":\"lupabench/2\",\"status\":\"error\",\"reason\":\"x\"}'",
            "is not",
        ),
        ("printf '{\"status\":\"error\",\"reason\":\"x\"}'", "is not"),
        (
            "printf '{\"protocol\":\"lupabench/1\",\"status\":\"ok\"}'",
            "bad response",
        ),
        (
            "printf '{\"protocol\":\"lupabench/1\",\"status\":\"error\",\"reason\":\"x\"}{}'",
            "unreadable",
        ),
    ];
    for (script, expect) in cases {
        match sh(&format!("cat > /dev/null; {script}"))
            .call(&Request::Hello, Duration::from_secs(10))
        {
            Err(Failure::Protocol(why)) => assert!(why.contains(expect), "{script}: {why}"),
            other => panic!("{script}: {other:?}"),
        }
    }
}

#[test]
fn a_well_formed_answer_is_read() {
    let answer = sh(&format!(
        "cat > /dev/null; printf '{{\"protocol\":\"{PROTOCOL}\",\"status\":\"hello\",\"kernel\":\"k\",\"version\":\"1\"}}'"
    ))
    .call(&Request::Hello, Duration::from_secs(10));
    assert_eq!(
        answer,
        Ok(Response::Hello {
            kernel: "k".to_owned(),
            version: "1".to_owned(),
            capabilities: vec![],
            jobs: vec![],
        })
    );
}
