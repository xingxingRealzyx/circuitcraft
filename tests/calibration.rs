//! Calibration is evaluated on disjoint analytical fixtures. No lab capture
//! is needed for these regression tests, including the provenance tests.
use circuitcraft::{
    Backend,
    calibration::{self, SourceKind, Status},
};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};

const DC: &str = include_str!("../examples/calibration/dc-divider.json");
const AC: &str = include_str!("../examples/calibration/ac-inductor.json");
const TRAN: &str = include_str!("../examples/calibration/rc-step.json");

fn request(input: &str) -> Value {
    serde_json::from_str(input).unwrap()
}

fn solve(req: &Value) -> calibration::Report {
    calibration::solve(&req.to_string()).unwrap()
}

fn reject(req: &Value, expected: &str) {
    let error = calibration::solve(&req.to_string()).unwrap_err();
    assert!(error.contains(expected), "{error} (expected {expected})");
}

fn points(input: &mut Value, key: &str, f: impl Fn(f64) -> f64) {
    for row in input[key]["points"].as_array_mut().unwrap() {
        row["value"] = json!(f(row["at"].as_f64().unwrap()));
    }
}

#[test]
fn solve_analytical_references_for_all_backends() {
    for (raw, kind, truth) in [
        (DC, "dc", 12000.),
        (AC, "ac", 0.002),
        (TRAN, "tran", 1.2e-6),
    ] {
        for backend in [Backend::Auto, Backend::Dense, Backend::Sparse] {
            let report = calibration::solve_with_backend(raw, backend).unwrap();
            assert_eq!(report.status, Status::Pass);
            assert_eq!(report.analysis, kind);
            assert_eq!(report.source_kind, SourceKind::Synthetic);
            assert!(!report.hardware_verified);
            assert_eq!(report.format, "circuitcraft.calibration/1");
            assert_eq!(report.version, env!("CARGO_PKG_VERSION"));
            assert_eq!(
                report.input_sha256,
                format!("{:x}", Sha256::digest(raw.as_bytes()))
            );
            let deck = request(raw)["netlist"].as_str().unwrap().to_owned();
            assert_eq!(
                report.netlist_sha256,
                format!("{:x}", Sha256::digest(deck.as_bytes()))
            );
            if backend != Backend::Auto {
                assert_eq!(report.matrix.backend, backend);
            }
            assert!((report.parameter.fitted / truth - 1.).abs() < 1e-6);
            for comparison in [&report.fit, &report.validation] {
                assert!(comparison.baseline.rmse > comparison.calibrated.rmse * 100.);
                assert_eq!(comparison.residuals.len(), comparison.calibrated.passed);
                assert_eq!(comparison.calibrated.failed, 0);
                for row in &comparison.residuals {
                    assert!(row.residual.abs() + row.observation.uncertainty <= row.allowed);
                    assert_eq!(row.status, Status::Pass);
                }
            }
            assert!(report.budget.evaluations <= report.budget.max_evaluations);
            assert!(report.identifiable && !report.at_bound && !report.validation_degraded);
            let serialized = serde_json::to_value(&report).unwrap();
            assert_eq!(
                serialized["parameter"]["reference"],
                request(raw)["parameter"]["reference"]
            );
            assert_eq!(
                serialized["fit"]["residuals"][0]["at"].as_f64(),
                request(raw)["fit"]["points"][0]["at"].as_f64()
            );
        }
    }
}

#[test]
fn validation_cannot_steer_fit_or_hide_regression() {
    let mut bad = request(DC);
    let good = solve(&bad);
    points(&mut bad, "validation", |x| x / 2.);
    let report = solve(&bad);
    assert_eq!(report.status, Status::ValidationRegression);
    assert!(report.validation_degraded);
    assert_eq!(report.parameter.fitted, good.parameter.fitted);
    assert_eq!(report.validation.baseline.failed, 0);
    assert!(report.validation.calibrated.failed > 0);
    assert_eq!(
        serde_json::to_value(&report.search).unwrap(),
        serde_json::to_value(&good.search).unwrap()
    );
}

#[test]
fn held_out_uncertainty_and_out_of_spec_are_distinct() {
    let mut req = request(DC);
    req["validation"]["points"][0]["uncertainty"] = json!(0.1);
    let report = solve(&req);
    assert_eq!(report.status, Status::Uncertain);
    assert_eq!(report.validation.calibrated.uncertain, 1);
    assert_eq!(report.validation.calibrated.failed, 0);
    req["validation"]["points"][0]["value"] = json!(0.8);
    let report = solve(&req);
    assert_eq!(report.status, Status::OutOfSpec);
    assert_eq!(report.validation.calibrated.failed, 1);
    assert!(!report.validation_degraded);
}

#[test]
fn saturated_search_and_flat_fit_cannot_pass() {
    let mut req = request(DC);
    req["parameter"]["max"] = json!(12000.);
    let report = solve(&req);
    assert!(report.at_bound);
    assert_eq!(report.status, Status::AtLimit);
    req["probe"]["target"] = json!("in");
    for set in ["fit", "validation"] {
        points(&mut req, set, |x| x);
    }
    let flat = solve(&req);
    assert_eq!(flat.status, Status::Unidentifiable);
    assert!(flat.search.weak_response);
    assert!(!flat.identifiable);
    assert_eq!(flat.validation.calibrated.failed, 0);
}

#[test]
fn descending_sweep_and_current_probe_interpolate_at_si_coordinates() {
    let mut req = request(DC);
    req["netlist"] = json!("DC\nV1 in 0 0\nR1 in out 10k\nR2 out 0 10k\n.dc V1 5 0 -0.1\n.end\n");
    req["probe"] = json!({"kind":"current","unit":"A","axis_unit":"V","target":"r2"});
    req["parameter"]["reference"] = json!("r2");
    req["tolerance"] = json!({"absolute":1e-9,"relative":0.001});
    for set in ["fit", "validation"] {
        points(&mut req, set, |x| x / 22000.);
        let rows = req[set]["points"].as_array_mut().unwrap();
        rows.reverse();
        for p in rows {
            p["uncertainty"] = json!(1e-10);
        }
    }
    let report = solve(&req);
    assert_eq!(report.status, Status::Pass);
    assert_eq!(report.probe.target, "R2");
    assert_eq!(report.parameter.bounds.reference, "R2");
    assert!(report.fit.residuals.iter().any(|p| p.interpolated));
    assert!(report.validation.residuals.iter().any(|p| p.interpolated));
    assert!((report.parameter.fitted - 12000.).abs() < 1e-5);
}

#[test]
fn current_driven_dc_requires_ampere_axis() {
    let mut req = request(DC);
    req["netlist"] = json!("DC\nI1 0 out 0\nR2 out 0 10k\n.dc I1 0 5 0.1\n.end\n");
    reject(&req, "axis unit A");
    req["probe"]["axis_unit"] = json!("A");
    for set in ["fit", "validation"] {
        points(&mut req, set, |x| x * 12000.);
    }
    let report = solve(&req);
    assert_eq!(report.status, Status::Pass);
    assert!((report.parameter.fitted - 12000.).abs() < 1e-5);
}

#[test]
fn no_extrapolation_reused_points_or_nonmonotonic_axes() {
    for (path, bad, message) in [
        ("/fit/points/0/at", -0.1, "outside simulated range"),
        ("/validation/points/4/at", 5.01, "outside simulated range"),
        ("/validation/points/4/at", 4.5, "overlap"),
        ("/fit/points/1/at", 0.25, "strictly monotone"),
        ("/fit/points/1/at", 2.01, "strictly monotone"),
    ] {
        let mut req = request(DC);
        *req.pointer_mut(path).unwrap() = json!(bad);
        reject(&req, message);
    }
}

#[test]
fn malformed_bounds_units_source_and_size_are_rejected() {
    for (path, bad, message) in [
        ("/probe/kind", json!("phase"), "unknown variant"),
        (
            "/probe/target",
            json!("invalid"),
            "unknown calibration probe",
        ),
        ("/probe/unit", json!("A"), "probe unit V"),
        ("/parameter/reference", json!("V1"), "linear R"),
        (
            "/parameter/reference",
            json!("C1"),
            "unknown calibration reference",
        ),
        ("/parameter/unit", json!("kΩ"), "positive ohm"),
        ("/parameter/min", json!(0.), "positive ohm"),
        ("/parameter/max", json!(5000.), "positive ohm"),
        ("/tolerance/relative", json!(-0.1), "tolerance"),
        ("/fit/source/id", json!(""), "source ID"),
        ("/fit/points/0/uncertainty", json!(-1.), "invalid sample"),
        ("/fit/points/0/value", Value::Null, "request"),
    ] {
        let mut req = request(DC);
        *req.pointer_mut(path).unwrap() = bad;
        reject(&req, message);
    }
    let mut req = request(AC);
    req["fit"]["points"][0]["value"] = json!(-1.);
    reject(&req, "AC magnitude");
    let mut req = request(DC);
    let row = req["fit"]["points"][0].clone();
    for n in [0, 2, 2049] {
        req["fit"]["points"] = json!(vec![row.clone(); n]);
        reject(&req, "3..2048");
    }
    assert!(
        calibration::solve(&" ".repeat(calibration::MAX_REQUEST_BYTES + 1))
            .unwrap_err()
            .contains("6 MiB")
    );
}

#[test]
fn source_kind_cannot_imply_hardware_validation() {
    let mut req = request(DC);
    req["validation"]["source"]["id"] = req["fit"]["source"]["id"].clone();
    reject(&req, "distinct");
    req["validation"]["source"]["id"] = json!("second");
    req["fit"]["source"]["instrument"] = json!("meter");
    reject(&req, "synthetic source");
    req["fit"]["source"]["kind"] = json!("measured");
    reject(&req, "artifact_sha256");
    req["fit"]["source"]["artifact_sha256"] = json!("a".repeat(64));
    reject(&req, "same kind");
    req["validation"]["source"] = json!({"kind":"measured","id":"second","instrument":"meter","artifact_sha256":"a".repeat(64)});
    reject(&req, "distinct");
    req["validation"]["source"]["artifact_sha256"] = json!("B".repeat(64));
    reject(&req, "SHA-256");
    req["validation"]["source"]["artifact_sha256"] = json!("b".repeat(64));
    let report = solve(&req);
    assert_eq!(report.source_kind, SourceKind::Measured);
    assert_eq!(report.status, Status::Pass);
    assert!(!report.hardware_verified);
    req["validation"]["points"][0]["uncertainty"] = json!(0.);
    reject(&req, "uncertainty");
}

#[test]
fn rejects_multiple_analyses_over_budget_grids_and_bad_solves() {
    let mut req = request(DC);
    req["netlist"] = json!("test\nV1 in 0 0\nR2 in out 10k\n.op\n.dc V1 0 5 .1\n.end");
    reject(&req, "one .dc");
    req["netlist"] = json!("test\nV1 in 0 0\nR2 in out 10k\n.dc V1 0 5 .0001\n.end");
    reject(&req, "sample budget");
    req["netlist"] = json!("test\nV1 in 0 0\nR2 in out 10k\nR3 a b 1k\n.dc V1 0 5 .1\n.end");
    reject(&req, "calibration at");
}

#[test]
fn ac_magnitude_alone_can_have_two_well_separated_minima() {
    // The balanced bridge measures |R2/(10k+R2) - 1/2|. Both 5k and
    // 20k fit perfectly at all frequencies; neither may pass as unique.
    let mut req = request(DC);
    req["netlist"] = json!(
        "AC bridge\nV1 in 0 AC 1\nR1 in tap 10k\nR2 tap 0 5k\nE1 half 0 in 0 .5\nE2 out 0 tap half 1\n.ac lin 51 0.1 5.1\n.end"
    );
    req["parameter"]["min"] = json!(2500.);
    req["parameter"]["max"] = json!(40000.);
    req["probe"]["axis_unit"] = json!("Hz");
    for set in ["fit", "validation"] {
        points(&mut req, set, |_| 1. / 6.);
    }
    let report = solve(&req);
    assert_eq!(report.status, Status::Unidentifiable);
    assert!(report.search.competing_minimum);
    assert!(!report.search.weak_response);
    assert_eq!(report.fit.calibrated.failed, 0);
    assert_eq!(report.validation.calibrated.failed, 0);
}

#[test]
fn interpolation_is_bounded_and_duplicate_float_axes_are_not_independent() {
    let mut req = request(DC);
    req["validation"]["points"][0]["at"] = json!(0.25000000000000006);
    reject(&req, "overlap");
    req["validation"]["points"][0]["at"] = json!(0.25);
    req["fit"]["points"][0]["at"] = json!(0.);
    req["validation"]["points"][4]["at"] = json!(5.000000000000001);
    reject(&req, "extrapolation");
}

#[test]
fn extreme_input_and_internal_probe_do_not_produce_partial_results() {
    let mut req = request(DC);
    req["fit"]["points"][0]["value"] = json!(f64::MAX);
    req["tolerance"]["relative"] = json!(0.);
    reject(&req, "overflow");
    req["fit"]["points"][0]["value"] = json!(1.);
    req["probe"]["target"] = json!("@invalid");
    reject(&req, "probe");
    req["probe"]["target"] = json!("out");
    req["parameter"]["min"] = json!(0.000001);
    reject(&req, "ratio");
}

#[test]
fn cli_keeps_the_diagnostic_fit_but_rejects_invalid_data() {
    use std::io::Write;
    use std::process::{Command, Stdio};
    let run = |doc: &Value| {
        let mut child = Command::new(env!("CARGO_BIN_EXE_circuitcraft"))
            .args(["calibrate", "--matrix", "sparse", "-"])
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped())
            .spawn()
            .unwrap();
        child
            .stdin
            .take()
            .unwrap()
            .write_all(doc.to_string().as_bytes())
            .unwrap();
        child.wait_with_output().unwrap()
    };
    let mut data = request(DC);
    points(&mut data, "validation", |x| x / 2.);
    let response = run(&data);
    assert_eq!(response.status.code(), Some(2));
    assert!(response.stderr.is_empty());
    let report: Value = serde_json::from_slice(&response.stdout).unwrap();
    assert_eq!(report["status"], "validation_regression");
    assert_eq!(report["matrix"]["backend"], "sparse");
    assert_eq!(report["hardware_verified"], false);
    assert_eq!(
        report["input_sha256"],
        format!("{:x}", Sha256::digest(data.to_string().as_bytes()))
    );
    data["probe"]["unit"] = json!("mV");
    let response = run(&data);
    assert_eq!(response.status.code(), Some(1));
    assert!(response.stdout.is_empty() && !response.stderr.is_empty());
}
