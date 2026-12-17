use serde_json::Value;
use sha2::{Digest, Sha256};
use std::io::Write;
use std::process::{Command, Output, Stdio};

fn solve(path: &str, input: &[u8]) -> Output {
    let mut child = Command::new(env!("CARGO_BIN_EXE_circuitcraft"))
        .args(["solve", path])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child.stdin.take().unwrap().write_all(input).unwrap();
    child.wait_with_output().unwrap()
}

fn report(output: Output) -> Value {
    assert!(
        output.status.success(),
        "{}",
        String::from_utf8_lossy(&output.stderr)
    );
    let result: Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(result["format"], "circuitcraft.result/1");
    result
}

#[test]
fn orion_report_keeps_node_names_and_matches_samples_to_axes() {
    let path = "examples/orion-reset.cir";
    let result = report(solve(path, b""));
    let hash = Sha256::digest(std::fs::read(path).unwrap());
    assert_eq!(result["input_sha256"], format!("{hash:x}"));
    let analyses = result["analyses"].as_array().unwrap();
    assert_eq!(analyses.len(), 3);
    for (kind, axis) in [("ac", "frequency_hz"), ("tran", "time_s")] {
        let run = analyses.iter().find(|run| run["kind"] == kind).unwrap();
        let x = run[axis].as_array().unwrap();
        let y = run["voltages_v"]["RESET"].as_array().unwrap();
        assert!(x.len() > 1);
        assert_eq!(x.len(), y.len());
        if kind == "ac" {
            assert!(y[0][0].is_number() && y[0][1].is_number());
        } else {
            assert!(y[0].is_number());
        }
    }
}

#[test]
fn diode_sweep_matches_between_file_and_stdin() {
    let path = "examples/diode.cir";
    let file = report(solve(path, b""));
    let stdin = report(solve("-", &std::fs::read(path).unwrap()));
    assert_eq!(stdin["input_sha256"], file["input_sha256"]);
    assert_eq!(stdin["analyses"], file["analyses"]);
    let runs = stdin["analyses"].as_array().unwrap();
    for (kind, samples) in [("op", 1), ("dc", 34)] {
        let run = runs.iter().find(|run| run["kind"] == kind).unwrap();
        assert_eq!(run["voltages_v"]["out"].as_array().unwrap().len(), samples);
    }
}

fn assert_rejected(input: &[u8]) {
    let output = solve("-", input);
    assert!(!output.status.success());
    assert!(output.stdout.is_empty());
    let failure: Value = serde_json::from_slice(&output.stderr).unwrap();
    assert!(!failure["error"].as_str().unwrap().trim().is_empty());
}

#[test]
fn unsupported_directive_cannot_be_silently_ignored() {
    assert_rejected(b"unknown directive\nV1 in 0 3.3\nR1 in 0 1k\n.op\n.unknown\n.end\n");
}

#[test]
fn floating_nodes_produce_no_partial_report() {
    assert_rejected(b"floating pair\nV1 in 0 3.3\nR1 x y 1k\n.op\n.end\n");
}

#[test]
fn preflight_has_no_waveforms_and_rejects_unresolved_models() {
    let check = |path: &str| {
        Command::new(env!("CARGO_BIN_EXE_circuitcraft"))
            .args(["check", path])
            .output()
            .unwrap()
    };
    let path = "examples/feedback.cir";
    let checked = check(path);
    assert!(checked.status.success());
    let preview: Value = serde_json::from_slice(&checked.stdout).unwrap();
    assert_eq!(preview["format"], "circuitcraft.check/1");
    assert_eq!(preview["samples"], 373);
    assert!(preview.get("analyses").is_none());
    assert_eq!(
        preview["input_sha256"],
        report(solve(path, b""))["input_sha256"]
    );
    let mut child = Command::new(env!("CARGO_BIN_EXE_circuitcraft"))
        .args(["check", "-"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(b"bad\nQ1 c b 0 unknown\n.op\n.end")
        .unwrap();
    let bad = child.wait_with_output().unwrap();
    assert!(!bad.status.success() && bad.stdout.is_empty());
    assert!(String::from_utf8_lossy(&bad.stderr).contains("unknown model"));
}
