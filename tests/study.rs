use circuitcraft::study::{check, solve};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::io::Write;
use std::process::{Command, Stdio};

const EXAMPLE: &str = include_str!("../examples/divider-study.json");
fn request() -> Value {
    serde_json::from_str(EXAMPLE).unwrap()
}

fn close(a: f64, b: f64) {
    assert!((a - b).abs() < 1e-12, "got {a}, expected {b}");
}

#[test]
fn checked_digest_and_corner_statistics_exclude_extra_nominal() {
    let check = check(EXAMPLE).unwrap();
    assert_eq!(check.samples, 1);
    assert_eq!(check.runs, 4);
    let report = solve(EXAMPLE).unwrap();
    assert_eq!(check.input_sha256, format!("{:x}", Sha256::digest(EXAMPLE)));
    assert_eq!(check.input_sha256, report.input_sha256);
    let data = report.study_result;
    close(data.nominal, 1.65);
    assert_eq!(data.rows.len(), 4);
    for (row, (r1, r2)) in data.rows.iter().zip([
        (9500., 9500.),
        (10500., 9500.),
        (9500., 10500.),
        (10500., 10500.),
    ]) {
        assert_eq!(row.values_si, [r1, r2]);
        close(row.value, 3.3 * r2 / (r1 + r2));
        assert_eq!(row.pass, Some((1.6..=1.7).contains(&row.value)));
    }
    let s = data.summary;
    assert_eq!(s.passed, Some(2));
    close(s.min, 1.5675);
    close(s.max, 1.7325);
    close(s.mean, 1.65);
    close(s.stddev, 0.0825 / 2_f64.sqrt());
    close(s.p05, 1.579875);
    close(s.p50, 1.65);
    close(s.p95, 1.720125);
}

#[test]
fn inductance_sweep_uses_ac_magnitude_and_no_implicit_limits() {
    let request = json!({"netlist":"RL\nV1 in 0 AC 1\nR1 in out 100\nL1 out 0 1m\n.ac lin 51 100 10000\n.end",
        "target":"l1","study":{"kind":"sweep","points":5,"probe":"current","measure":"min",
        "parts":[{"reference":"L1","tolerance_pct":50}]}});
    let report = solve(&request.to_string()).unwrap();
    assert_eq!(report.target, "L1");
    let data = report.study_result;
    assert_eq!(data.summary.passed, None);
    assert_eq!(data.unit, "A");
    for (i, row) in data.rows.iter().enumerate() {
        let l = 0.0005 + 0.00025 * i as f64;
        close(row.values_si[0], l);
        close(
            row.value,
            1. / 100_f64.hypot(std::f64::consts::TAU * 10000. * l),
        );
        assert!(row.pass.is_none());
    }
}

#[test]
fn seeded_uniform_samples_repeat_and_match_transient_solution() {
    let mut request = json!({"netlist":"RC\nV1 in 0 DC 0 PWL(0 1 1m 1)\nR1 in out 10k\nC1 out 0 100n\n.tran 10u 1m\n.end",
        "target":"OUT","study":{"kind":"monte_carlo","samples":12,"seed":0,"probe":"voltage","measure":"last","lower":0.63,
        "parts":[{"reference":"C1","tolerance_pct":20},{"reference":"r1","tolerance_pct":5}]}});
    let text = request.to_string();
    let first = solve(&text).unwrap();
    let second = solve(&text).unwrap();
    assert_eq!(
        serde_json::to_value(&first).unwrap(),
        serde_json::to_value(&second).unwrap()
    );
    assert_eq!(check(&text).unwrap().samples, 101);
    request["study"]["seed"] = json!(1);
    let third = solve(&request.to_string()).unwrap();
    assert_ne!(first.input_sha256, third.input_sha256);
    for (row, other) in first.study_result.rows.iter().zip(&third.study_result.rows) {
        let [c, r] = row.values_si[..] else { panic!() };
        assert!((80e-9..120e-9).contains(&c) && (9500.0..10500.).contains(&r));
        assert_ne!(row.values_si, other.values_si);
        let expected = 1. - (-0.001 / (r * c)).exp();
        assert!((row.value - expected).abs() < 1e-6);
        assert_eq!(row.pass, Some(expected >= 0.63));
    }
}

#[test]
fn reverse_dc_current_is_signed_and_extrema_are_over_the_whole_axis() {
    let mut input = json!({"netlist":"divider\nV1 in 0 3.3\nR1 in 0 10k\n.dc V1 2 -1 -0.5\n.end",
        "target":"V1","study":{"kind":"sweep","points":2,"probe":"current","measure":"max","upper":0.0002,
        "parts":[{"reference":"R1","tolerance_pct":50}]}});
    let data = solve(&input.to_string()).unwrap().study_result;
    close(data.nominal, 1e-4);
    close(data.summary.max, 2e-4);
    assert_eq!(data.summary.passed, Some(2));
    input["study"]["measure"] = json!("min");
    let data = solve(&input.to_string()).unwrap().study_result;
    close(data.nominal, -2e-4);
    close(data.summary.min, -4e-4);
}

#[test]
fn hierarchy_addresses_only_selected_expanded_element() {
    let mut input = json!({"netlist":"two loads\nV1 in 0 1\nX1 in a pair\nX2 in b pair\n.subckt pair p q\nR1 p q 1k\nR2 q 0 1k\n.ends\n.op\n.end",
        "target":"b","study":{"kind":"corners","probe":"voltage","measure":"last",
        "parts":[{"reference":"R:X2:R1","tolerance_pct":10}]}});
    let data = solve(&input.to_string()).unwrap().study_result;
    close(data.summary.min, 1. / 2.1);
    close(data.summary.max, 1. / 1.9);
    for node in ["a", "0"] {
        input["target"] = json!(node);
        let data = solve(&input.to_string()).unwrap().study_result;
        close(data.summary.stddev, 0.);
        close(data.summary.mean, if node == "a" { 0.5 } else { 0. });
    }
}

#[test]
fn rejects_ambiguous_invalid_and_over_budget_requests_before_solving() {
    for (path, v) in [
        ("/study/parts/0/tolerance_pct", json!(0)),
        ("/study/parts/0/tolerance_pct", json!(100)),
        ("/study/parts/0/tolerance_pct", json!(1e-20)),
        ("/study/parts/0/reference", json!("r2")),
        ("/study/parts/0/reference", json!("V1")),
        ("/study/parts/0/reference", json!("R3")),
        ("/study/lower", json!(2)),
        ("/study/kind", json!("monte_carlo")),
        ("/study/kind", json!("sweep")),
        ("/study/parts", json!([])),
        ("/target", json!("missing")),
        (
            "/netlist",
            json!("x\nR1 a 0 1k\nR2 a 0 10k\n.op\n.op\n.end"),
        ),
    ] {
        let mut input = request();
        *input.pointer_mut(path).unwrap() = v;
        let text = input.to_string();
        assert!(check(&text).is_err() && solve(&text).is_err(), "{text}");
    }
    let mut input = request();
    input["study"]["seed"] = json!(0);
    assert!(check(&input.to_string()).is_err());
    input["study"]["kind"] = json!("monte_carlo");
    input["study"]["samples"] = json!(4096);
    assert_eq!(check(&input.to_string()).unwrap().runs, 4096);
    input["netlist"] = json!("budget\nV1 in 0 1\nR1 in out 1k\nR2 out 0 2k\n.dc V1 0 500 1\n.end");
    assert!(check(&input.to_string()).unwrap_err().contains("budget"));
    input["study"]["parts"][0]["value"] = json!(123);
    assert!(
        check(&input.to_string())
            .unwrap_err()
            .contains("unknown field")
    );
}

#[test]
fn study_cli_file_and_stdin_reject_singular_variant_without_partial_results() {
    let exe = env!("CARGO_BIN_EXE_circuitcraft");
    let check = Command::new(exe)
        .args(["check-study", "examples/divider-study.json"])
        .output()
        .unwrap();
    assert!(check.status.success());
    let preview: Value = serde_json::from_slice(&check.stdout).unwrap();
    assert_eq!(preview["format"], "circuitcraft.study-check/1");
    assert!(preview.get("study_result").is_none());
    let mut input = request();
    // Positive feedback via a VCVS becomes singular only at the high corner.
    input["netlist"] = json!("loop\nE1 out 0 n 0 2\nR1 out n 1k\nR2 n 0 1100\n.op\n.end");
    input["study"]["parts"] = json!([{"reference":"R1","tolerance_pct":10}]);
    let text = input.to_string();
    assert!(circuitcraft::study::check(&text).is_ok());
    let mut child = Command::new(exe)
        .args(["study", "-"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(text.as_bytes())
        .unwrap();
    let output = child.wait_with_output().unwrap();
    assert!(!output.status.success() && output.stdout.is_empty());
    let error = String::from_utf8(output.stderr).unwrap();
    assert!(
        error.contains("study run 2") && error.contains("singular"),
        "{error}"
    );
}
