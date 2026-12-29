//! Exercise real fetch subprocesses with tiny archives and isolated mock tools.
#[test]
fn deepcad_transport_and_cache() {
    let status = std::process::Command::new("python3")
        .arg("tests/fetch_deepcad.py")
        .env("LUPABENCH_BIN", env!("CARGO_BIN_EXE_lupabench"))
        .status()
        .expect("python3 is required for fetch fixture tests");
    assert!(status.success());
}
