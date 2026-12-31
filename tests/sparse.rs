//! Cross-check the public sparse solve path independently of pivot order.
use circuitcraft::{
    AnalysisResult::*, Backend, check, check_with_backend, solve, solve_with_backend, study,
};
use num_complex::Complex64 as C;
use serde_json::{Value, json};
use std::f64::consts::TAU;
use std::fmt::Write as _;
use std::io::Write as _;
use std::process::{Command, Output, Stdio};

fn near(got: f64, expected: f64, abs: f64) {
    assert!(
        (got - expected).abs() <= abs + 1e-8 * expected.abs(),
        "{got} vs {expected}"
    );
}

fn compare_samples(a: &Value, b: &Value, tolerance: f64) {
    if let (Some(a), Some(b)) = (a.as_array(), b.as_array()) {
        assert_eq!(a.len(), b.len());
        for (x, y) in a.iter().zip(b) {
            compare_samples(x, y, tolerance);
        }
    } else {
        near(a.as_f64().unwrap(), b.as_f64().unwrap(), tolerance);
    }
}

#[test]
fn forced_sparse_preserves_every_axis_and_terminal_trace() {
    for deck in [
        include_str!("../examples/rlc.cir"),
        include_str!("../examples/pnp-stage.cir"),
        include_str!("../examples/mos-stage.cir"),
        include_str!("../examples/opamp.cir"),
        "Dynamic junction
V1 a 0 DC 0.5 AC 1 PWL(0 0.5 1n 0.51)
R1 a b 1k
D1 b 0 f
.model f D(CJO=1p TT=1n)
.op
.ac dec 2 1k 1g
.tran 1n 3n
.end",
    ] {
        let dense = solve_with_backend(deck, Backend::Dense).unwrap();
        let sparse = solve_with_backend(deck, Backend::Sparse).unwrap();
        assert_eq!(dense.matrix.backend, Backend::Dense);
        assert_eq!(sparse.matrix.backend, Backend::Sparse);
        assert_eq!(dense.input_sha256, sparse.input_sha256);
        assert_eq!(dense.matrix.unknowns, sparse.matrix.unknowns);
        assert_eq!(dense.analyses.len(), sparse.analyses.len());
        for (a, b) in dense.analyses.iter().zip(&sparse.analyses) {
            let mut a = serde_json::to_value(a).unwrap();
            let mut b = serde_json::to_value(b).unwrap();
            for (group, tol) in [("voltages_v", 1e-9), ("currents_a", 1e-11)] {
                let x = a[group].take();
                let y = b[group].take();
                let traces = x.as_object().unwrap();
                assert_eq!(traces.len(), y.as_object().unwrap().len());
                for (key, samples) in traces {
                    compare_samples(samples, &y[key], tol);
                }
            }
            assert_eq!(a, b);
        }
    }
}

#[test]
fn fanout_network_tracks_dc_rhs_ac_coefficients_and_transient_history() {
    // 129 identical RC loads, including a branch unknown for each capacitor.
    // Reusing the DC factors on the AC frequencies or transient stages is invalid.
    let mut deck = "fanout\nVin bus 0 DC 0 AC 1 90 PWL(0 0 1u 1)\n".to_owned();
    for i in 0..129 {
        writeln!(deck, "R{i} bus n{i} 1k\nC{i} n{i} 0 1u").unwrap();
    }
    deck.push_str(".op\n.dc Vin -2 2 1\n.ac lin 3 1 1k\n.tran 500n 1u\n.end");
    let preview = check(&deck).unwrap();
    let report = solve(&deck).unwrap();
    assert_eq!(preview.matrix, report.matrix);
    assert_eq!(preview.matrix.backend, Backend::Sparse);
    assert_eq!(preview.matrix.unknowns, 261);
    let [
        Op { data: bias },
        Dc {
            data: dc, values, ..
        },
        Ac {
            data: ac,
            frequency_hz,
        },
        Tran { data: tr, time_s },
    ] = &report.analyses[..]
    else {
        panic!()
    };
    assert_eq!(bias.voltages_v["n0"], [0.]);
    for (i, &drive) in values.iter().enumerate() {
        near(dc.voltages_v["n128"][i], drive, 1e-12);
        near(dc.currents_a["Vin"][i], 0., 1e-12);
    }
    let tau = 1e-3;
    for (i, &f) in frequency_hz.iter().enumerate() {
        let v = C::I / C::new(1., TAU * f * tau);
        let current = (v - C::I) * (129. / 1000.);
        for ([re, im], expected) in [
            (ac.voltages_v["n5"][i], v),
            (ac.currents_a["Vin"][i], current),
        ] {
            near((C::new(re, im) - expected).norm(), 0., 1e-12);
        }
    }
    for (i, &t) in time_s.iter().enumerate() {
        let v = (t + tau * (-t / tau).exp_m1()) / 1e-6;
        near(tr.voltages_v["n73"][i], v, 1e-8);
        near(tr.currents_a["Vin"][i], 129. * (v - t / 1e-6) / 1000., 2e-9);
    }
}

fn dividers(unknowns: usize, analysis: &str) -> String {
    let mut deck = "dividers\nV1 in 0 3\n".to_owned();
    for k in 0..unknowns - 3 {
        writeln!(deck, "Ra{k} in out{k} 1k\nRb{k} out{k} 0 2k").unwrap();
    }
    format!("{deck}{analysis}\n.end")
}

#[test]
fn automatic_selection_respects_both_limits_and_keeps_report_budget() {
    for (count, backend) in [(256, Backend::Dense), (257, Backend::Sparse)] {
        let summary = check(&dividers(count, ".op")).unwrap();
        assert_eq!(summary.matrix.unknowns, count);
        assert_eq!(summary.matrix.backend, backend);
    }
    let large = dividers(257, ".op");
    assert!(
        check_with_backend(&large, Backend::Dense)
            .unwrap_err()
            .contains("256")
    );
    assert!(
        solve_with_backend(&large, Backend::Dense)
            .unwrap_err()
            .contains("256")
    );
    // The common rail has 8,189 connections. Verify the last load and
    // the sum at the supply at the previous upper bound, not just parsing.
    let top = solve(&dividers(8192, ".op")).unwrap();
    assert_eq!(top.matrix.unknowns, 8192);
    assert_eq!(top.matrix.backend, Backend::Sparse);
    let [Op { data }] = &top.analyses[..] else {
        panic!()
    };
    near(data.voltages_v["out8188"][0], 2., 1e-12);
    near(data.currents_a["V1"][0], -8.189, 1e-11);
    assert_eq!(check(&dividers(8193, ".op")).unwrap().matrix.unknowns, 8193);
    let over = dividers(32769, ".op");
    assert!(check(&over).unwrap_err().contains("32768"));
    assert!(
        solve_with_backend(&over, Backend::Sparse)
            .unwrap_err()
            .contains("32768")
    );
    let samples = dividers(257, ".ac lin 3000 1 1meg");
    assert!(check(&samples).unwrap_err().contains("budget"));
    assert!(solve(&samples).unwrap_err().contains("budget"));
}

fn cli(cmd: &str, mode: &str, text: &str) -> Output {
    let mut child = Command::new(env!("CARGO_BIN_EXE_circuitcraft"))
        .args([cmd, "--matrix", mode, "-"])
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
    child.wait_with_output().unwrap()
}

fn success(out: Output) -> Value {
    assert!(
        out.status.success(),
        "{}",
        String::from_utf8_lossy(&out.stderr)
    );
    serde_json::from_slice(&out.stdout).unwrap()
}

fn rejection(out: Output) -> String {
    assert!(!out.status.success() && out.stdout.is_empty());
    let failure: Value = serde_json::from_slice(&out.stderr).unwrap();
    failure["error"].as_str().unwrap().to_owned()
}

#[test]
fn sparse_study_recomputes_every_variant_and_cli_preserves_matrix_identity() {
    let req = json!({"netlist":dividers(260,".op"),"target":"out256",
        "study":{"kind":"sweep","probe":"voltage","measure":"last","points":3,
        "parts":[{"reference":"Ra256","tolerance_pct":30}]}})
    .to_string();
    let preview = study::check(&req).unwrap();
    assert_eq!(preview.matrix.unknowns, 260);
    assert_eq!(preview.matrix.backend, Backend::Sparse);
    assert!(study::check_with_backend(&req, Backend::Dense).is_err());
    let checked = success(cli("check-study", "auto", &req));
    let run = success(cli("study", "sparse", &req));
    assert_eq!(
        checked["matrix"],
        serde_json::to_value(preview.matrix).unwrap()
    );
    assert_eq!(checked["input_sha256"], run["input_sha256"]);
    assert_eq!(run["matrix"], checked["matrix"]);
    assert_eq!(run["nominal"]["matrix"], checked["matrix"]);
    let rows = run["study_result"]["rows"].as_array().unwrap();
    assert_eq!(rows.len(), 3);
    for (row, r) in rows.iter().zip([700., 1000., 1300.]) {
        near(row["value"].as_f64().unwrap(), 6000. / (r + 2000.), 1e-12);
    }
}

#[test]
fn sparse_errors_do_not_leak_an_earlier_successful_analysis() {
    // Only the AC solve constrains the capacitive divider. DC must fail.
    let deck = "divider\nV1 a 0 AC 1\nC1 a b 1n\nC2 b 0 1n\n.ac lin 1 1k 1k\n.op\n.end";
    let ac = deck.replace(".op\n", "");
    let out = success(cli("solve", "sparse", &ac));
    let summary = success(cli("check", "sparse", &ac));
    assert_eq!(summary["matrix"]["backend"], "sparse");
    assert_eq!(out["matrix"], summary["matrix"]);
    near(
        out["analyses"][0]["voltages_v"]["b"][0][0]
            .as_f64()
            .unwrap(),
        0.5,
        1e-14,
    );
    let error = rejection(cli("solve", "sparse", deck));
    assert!(
        error.contains("analysis 2") && error.contains("singular"),
        "{error}"
    );
    assert!(rejection(cli("check", "invalid", "")).contains("matrix"));
}

#[test]
fn expanded_ladder_matches_a_reverse_chain_calculation() {
    let deck = include_str!("../examples/sparse/rc-ladder.cir");
    let preview = check(deck).unwrap();
    assert_eq!(
        (preview.nodes, preview.elements, preview.samples),
        (258, 513, 23)
    );
    assert_eq!(preview.matrix.unknowns, 515);
    assert_eq!(preview.matrix.backend, Backend::Sparse);
    let report = solve(deck).unwrap();
    assert_eq!(report.matrix, preview.matrix);
    let [
        Op { data },
        Dc {
            data: dc, values, ..
        },
        Ac {
            data: ac,
            frequency_hz,
        },
    ] = &report.analyses[..]
    else {
        panic!()
    };
    assert!((data.voltages_v["out"][0] - 1.).abs() < 1e-11);
    for (got, expected) in dc.voltages_v["out"].iter().zip(values) {
        assert!((got - expected).abs() < 1e-11);
    }
    for (k, f) in frequency_hz.iter().enumerate() {
        // Set the last tap to unity, walk backwards accumulating capacitor
        // current and resistor drops, then normalize to the specified drive.
        let (mut v, mut i) = (C::ONE, C::ZERO);
        for _ in 0..256 {
            i += C::I * (TAU * f * 1e-9) * v;
            v += 10. * i;
        }
        let [re, im] = ac.voltages_v["out"][k];
        assert!((C::new(re, im) - C::ONE / v).norm() < 1e-11);
        let [re, im] = ac.currents_a["VIN"][k];
        assert!((C::new(re, im) + i / v).norm() < 1e-12);
    }
}

#[test]
fn full_length_chain_solves_dc_and_complex_response_and_checks_report_budget() {
    // AC at the top address exercises both components of the factor storage.
    // A chain of 1 kΩ resistors, shunted at its far end by an inductor
    // to ground. Use an independent scalar impedance divider.
    let count = circuitcraft::MAX_UNKNOWNS - 4;
    let mut net = "RL ladder\nV1 x0 0 AC 1\n".to_string();
    for i in 1..=count {
        writeln!(net, "R{i} x{} x{i} 1k", i - 1).unwrap();
    }
    writeln!(net, "L1 x{count} 0 10k").unwrap();
    let circuit = format!("{net}.op\n.ac lin 2 500 1000\n.end");
    let report = solve(&circuit).unwrap();
    assert_eq!(report.matrix.unknowns, 32768);
    let [Op { data: bias }, Ac { data, frequency_hz }] = &report.analyses[..] else {
        panic!()
    };
    assert_eq!(bias.voltages_v[&format!("x{count}")], [0.]);
    for (k, &hz) in frequency_hz.iter().enumerate() {
        let z = C::new(0., TAU * hz * 1e4);
        let amps = C::ONE / (z + 1000. * count as f64);
        for i in [0, count / 2, count] {
            let [re, im] = data.voltages_v[&format!("x{i}")][k];
            let expected = amps * (z + 1000. * (count - i) as f64);
            near((C::new(re, im) - expected).norm(), 0., 1e-8);
        }
        let [re, im] = data.currents_a["L1"][k];
        near((C::new(re, im) - amps).norm(), 0., 1e-14);
    }
    let over = format!("{net}.ac lin 31 500 1000\n.end");
    assert!(
        check(&over)
            .unwrap_err()
            .contains("report exceeds sample budget")
    );
}
