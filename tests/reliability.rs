use circuitcraft::{
    Backend,
    study::{check, solve, solve_with_backend},
};
use serde_json::{Value, json};

const MATCHED: &str = include_str!("../examples/reliability/matched-divider.json");
const DELAY: &str = include_str!("../examples/reliability/enable-delay.json");
const SWITCH: &str = include_str!("../examples/reliability/hot-switch.json");

fn parse(input: &str) -> Value {
    serde_json::from_str(input).unwrap()
}

#[test]
fn uniform_correlation_and_temperature_tracking() {
    let r = solve(MATCHED).unwrap().study_result;
    let summary = r.temperature_summary.unwrap();
    assert_eq!(summary.combinations, 1024);
    assert_eq!(summary.passed_at_all_temperatures, Some(983));
    assert_eq!(summary.by_temperature.len(), 3);
    assert_eq!(r.summary.passed, Some(2969));
    let mut means = [0.; 2];
    let mut squares = [0.; 2];
    let mut product = 0.;
    for i in 0..summary.combinations {
        let values = &r.rows[1024 + i].values_si;
        for row in r.rows[i..].iter().step_by(1024) {
            let dt = row.temperature_c.unwrap() - 27.;
            for (j, tc) in [50e-6, 55e-6].iter().enumerate() {
                assert!((row.values_si[j] / (1. + tc * dt) - values[j]).abs() < 1e-10);
            }
            assert!(
                (row.value - 3.3 * row.values_si[1] / row.values_si.iter().sum::<f64>()).abs()
                    < 1e-12
            );
        }
        let x = (values[0] - 10000.) / 100.;
        let y = (values[1] - 10000.) / 100.;
        for (j, z) in [x, y].iter().enumerate() {
            assert!(z.abs() <= 1.);
            means[j] += z / 1024.;
            squares[j] += z * z / 1024.;
        }
        product += x * y / 1024.;
    }
    let stddev = [0, 1].map(|j| (squares[j] - means[j] * means[j]).sqrt());
    let rho = (product - means[0] * means[1]) / (stddev[0] * stddev[1]);
    assert!((rho - 0.9).abs() < 0.025, "{rho}");
    for j in 0..2 {
        assert!(means[j].abs() < 0.055 && (squares[j] - 1. / 3.).abs() < 0.035);
    }
}

#[test]
fn identity_stream_perfect_matching_and_anticorrelation() {
    let mut q = parse(MATCHED);
    q["study"]["samples"] = json!(32);
    q["study"]["temperatures_c"] = Value::Null;
    q["study"]["correlation"] = Value::Null;
    let independent = solve(&q.to_string()).unwrap();
    q["study"]["correlation"] = json!([[1, 0], [0, 1]]);
    let explicit = solve(&q.to_string()).unwrap();
    assert_eq!(
        serde_json::to_value(&independent.study_result).unwrap(),
        serde_json::to_value(explicit.study_result).unwrap()
    );
    for rho in [-1., -0.8, 1.] {
        q["study"]["correlation"] = json!([[1, rho], [rho, 1]]);
        let data = solve(&q.to_string()).unwrap().study_result;
        for row in data.rows {
            let (a, b) = (row.values_si[0], row.values_si[1]);
            if rho == -1. {
                assert!((a + b - 20000.).abs() < 1e-10);
            }
            if rho == 1. {
                assert_eq!(a, b);
            }
        }
        if rho < 0. {
            assert!(data.summary.stddev > independent.study_result.summary.stddev);
        }
    }
}

#[test]
fn parallel_results_match_serial_including_order_and_summaries() {
    for input in [MATCHED, DELAY, SWITCH] {
        let mut q = parse(input);
        for backend in [Backend::Dense, Backend::Sparse] {
            let mut previous = None;
            for workers in [1, 4, 7] {
                q["study"]["workers"] = json!(workers);
                let report = solve_with_backend(&q.to_string(), backend).unwrap();
                let mut data = serde_json::to_value(report.study_result).unwrap();
                assert_eq!(data["workers"], workers);
                data.as_object_mut().unwrap().remove("workers");
                if let Some(ref prev) = previous {
                    assert_eq!(prev, &data);
                }
                previous = Some(data);
            }
        }
    }
}

#[test]
fn rising_and_falling_thresholds_use_seconds_and_report_missing_edges() {
    let r = solve(DELAY).unwrap().study_result;
    assert_eq!(r.unit, "s");
    assert_eq!(r.worst_case.limiting_row, Some(4));
    assert_eq!(r.summary.passed, Some(11));
    for row in r.rows {
        let tau = row.values_si[0] * row.values_si[1];
        let expected = tau * (3.3_f64 / 1.3).ln();
        assert!((row.value - expected).abs() < 1e-9);
    }
    let mut q = parse(DELAY);
    q["netlist"] = json!(
        "off\nVIN bus 0 DC 3.3 PWL(0 0 2m 0)\nR1 bus en 10k TC1=100u\nC1 en 0 100n\n.tran 2u 2m\n.end"
    );
    q["study"]["measure"] = json!("first_fall");
    let r = solve(&q.to_string()).unwrap().study_result;
    assert!((r.nominal - 0.001 * (3.3_f64 / 2.).ln()).abs() < 1e-9);
    q["study"]["measure"] = json!("first_rise");
    assert!(solve(&q.to_string()).unwrap_err().contains("nominal"));
    q = parse(DELAY);
    q["netlist"] = json!(
        q["netlist"]
            .as_str()
            .unwrap()
            .replace(".tran 2u 2m", ".tran 2u 1m")
    );
    let err = solve(&q.to_string()).unwrap_err();
    assert!(
        err.contains("study run 3") && err.contains("threshold"),
        "{err}"
    );
}

#[test]
fn worst_case_finds_interior_resonance_and_hottest_undervoltage() {
    let r = solve(SWITCH).unwrap().study_result;
    assert_eq!(r.worst_case.min_row, 371);
    assert_eq!(r.worst_case.limiting_row, Some(371));
    assert!((r.worst_case.margin.unwrap() + 0.0028528).abs() < 1e-12);
    assert_eq!(r.summary.passed, Some(373));
    for row in r.rows {
        assert!(
            (row.value - (row.values_si[0] - row.values_si[1] * row.values_si[2])).abs() < 1e-12
        );
    }
    let mut q = json!({"netlist":"resonant\nV1 in 0 AC 1\nR1 in a 1\nL1 a b 1m\nC1 b 0 1u\n.ac lin 1 5032.921210448704 5032.921210448704\n.end",
        "target":"R1","study":{"kind":"corners","probe":"current","measure":"max","upper":0.95,
        "parts":[{"reference":"L1","tolerance_pct":20},{"reference":"C1","tolerance_pct":10}]}});
    assert_eq!(
        solve(&q.to_string()).unwrap().study_result.summary.passed,
        Some(4)
    );
    q["study"]["kind"] = json!("worst_case");
    let r = solve(&q.to_string()).unwrap().study_result;
    assert_eq!(r.summary.passed, Some(8));
    assert_eq!(r.worst_case.max_row, 5);
    assert!((r.summary.max - 1.).abs() < 1e-11);
}

#[test]
fn instance_drift_respects_sign_and_declared_nominal_temperature() {
    let request = json!({"netlist":"PMOS\nVs s 0 5\nVd d 0 2\nVg g 0 3\nM1 d g s s m W=4u L=2u\n.model m PMOS(VTO=-1 KP=1m)\n.temp 77\n.op\n.end",
        "target":"M1","study":{"kind":"temperature","probe":"current","measure":"last",
        "temperatures_c":[-23,27,77],"parts":[
        {"reference":"M1","parameter":"vto","tolerance_pct":0,"drift_si_per_c":0.002},
        {"reference":"M1","parameter":"beta","tolerance_pct":0,"tc_ppm_per_c":-1000}]}});
    let result = solve(&request.to_string()).unwrap();
    assert_eq!(result.nominal.temperature_c, 77.);
    let data = result.study_result;
    assert_eq!(data.worst_case.margin, None);
    assert_eq!(
        data.temperature_summary.unwrap().passed_at_all_temperatures,
        None
    );
    assert!((data.nominal + 0.001).abs() < 1e-12);
    for row in data.rows {
        let dt = row.temperature_c.unwrap() - 27.;
        let vto = -1. + dt * 0.002;
        let beta = 0.002 * (1. - dt * 0.001);
        assert!((row.values_si[0] - vto).abs() < 1e-12 && (row.values_si[1] - beta).abs() < 1e-12);
        assert!((row.value + 0.5 * beta * (2. + vto).powi(2)).abs() < 1e-13);
    }
}

#[test]
fn reject_invalid_correlations_drift_overflow_and_combined_budgets() {
    for (input, key, bad) in [
        (MATCHED, "correlation", json!([[1, 2], [2, 1]])),
        (MATCHED, "correlation", json!([[1, 0.7], [0.6, 1]])),
        (MATCHED, "correlation", json!([[1, 0], [0]])),
        (MATCHED, "correlation", json!([[1, 0], [0, 0.99]])),
        (MATCHED, "workers", json!(0)),
        (MATCHED, "workers", json!(9)),
        (MATCHED, "temperatures_c", json!([27, 27])),
        (SWITCH, "points", json!(4)),
        (SWITCH, "correlation", json!([[1]])),
        (SWITCH, "threshold", json!(1.0)),
        (DELAY, "threshold", Value::Null),
        (DELAY, "temperatures_c", json!([-101, 10])),
    ] {
        let mut q = parse(input);
        q["study"][key] = bad;
        assert!(check(&q.to_string()).is_err(), "{q}");
    }
    let mut q = parse(SWITCH);
    q["study"]["parts"][1]["tc_ppm_per_c"] = json!(-20000);
    assert!(check(&q.to_string()).unwrap_err().contains("85 C"));
    let mut q = parse(SWITCH);
    q["study"]["kind"] = json!("monte_carlo");
    q["study"]["samples"] = json!(20);
    q["study"]["seed"] = json!(17);
    q["study"]["points"] = Value::Null;
    q["study"]["correlation"] = json!([[1, 0.95, 0.95], [0.95, 1, 0], [0.95, 0, 1]]);
    assert!(check(&q.to_string()).unwrap_err().contains("semidefinite"));
    let mut q = parse(MATCHED);
    q["study"]["temperatures_c"] = json!((0..101).collect::<Vec<_>>());
    assert!(check(&q.to_string()).unwrap_err().contains("budget"));
}

#[test]
fn diode_scaling_uses_reference_junction_once_per_temperature() {
    let q = json!({"netlist":"D1\nI1 0 out 1m\nD1 out 0 junction\n.model junction D(IS=5e-13 N=1.2 RS=3 EG=1.02 XTI=2.5)\n.temp 85\n.op\n.end",
        "target":"out","study":{"kind":"corners","probe":"voltage","measure":"last","workers":3,
        "temperatures_c":[-40,27,85],"parts":[{"reference":"d1","parameter":"n","tolerance_pct":5},
        {"reference":"D1","parameter":"is","tolerance_pct":10},
        {"reference":"D1","parameter":"rs","tc_ppm_per_c":2500,"tolerance_pct":10}]}});
    for row in solve(&q.to_string()).unwrap().study_result.rows {
        let [n, is, rs] = row.values_si[..] else {
            panic!()
        };
        let temp = row.temperature_c.unwrap();
        let ratio = (273.15 + temp) / (273.15 + 27.);
        let vt = (273.15 + temp) * 1.380649e-23 / 1.602176634e-19;
        let hot = is * ((2.5 * ratio.ln() + 1.02 * (ratio - 1.) / vt) / n).exp();
        let expected = n * vt * (1e-3 / hot).ln_1p() + rs * 1e-3;
        assert!((row.value - expected).abs() < 1e-10);
    }
}

#[test]
fn new_semiconductor_parameters_vary_per_instance_and_keep_physical_limits() {
    let mut q = json!({"netlist":"weak inversion\nVd d 0 1\nVg g 0 .45\nM1 d g 0 0 m W=4u L=2u\n.model m NMOS(VTO=.6 KP=1m NFACTOR=1.5)\n.op\n.end",
        "target":"M1","study":{"kind":"corners","probe":"current","measure":"last",
        "parts":[{"reference":"M1","parameter":"NFACTOR","tolerance_pct":10}]}});
    let data = solve(&q.to_string()).unwrap().study_result;
    assert!(data.summary.min > 0. && data.summary.max > data.summary.min * 1.1);
    q["study"]["parts"][0]["tolerance_pct"] = json!(40);
    assert!(check(&q.to_string()).unwrap_err().contains("NFACTOR"));
    q["netlist"] = json!(
        "high injection\nVc c 0 2\nVb b 0 .8\nQ1 c b 0 m\n.model m NPN(IS=1f BF=100 IKF=5m IKR=4m)\n.op\n.end"
    );
    q["target"] = json!("Q1");
    q["study"]["parts"] = json!([{"reference":"Q1","parameter":"IKF","tolerance_pct":15},{"reference":"Q1","parameter":"IKR","tolerance_pct":20}]);
    let data = solve(&q.to_string()).unwrap().study_result;
    assert!(data.summary.min > 0. && data.summary.max > data.summary.min * 1.1);
}

#[test]
fn parallel_failure_reports_earliest_singular_variant() {
    let q = json!({"netlist":"singular\nE1 out 0 n 0 2\nR1 out n 1k\nR2 n 0 1100\n.op\n.end",
        "target":"out","study":{"kind":"corners","probe":"voltage","measure":"last",
        "temperatures_c":[0,27,85],"workers":4,"parts":[{"reference":"R1","tolerance_pct":10}]}});
    let error = solve(&q.to_string()).unwrap_err();
    assert!(
        error.contains("study run 2") && error.contains("singular"),
        "{error}"
    );
}
