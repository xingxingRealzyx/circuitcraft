use circuitcraft::{AnalysisResult::*, Backend, solve, solve_with_backend, trace};
use serde_json::json;
use std::f64::consts::TAU;

#[test]
fn incremental_inductance_is_even_and_decreases_with_dc_bias() {
    for backend in [Backend::Dense, Backend::Sparse] {
        for i in [-2., -1., 0., 1., 2.] {
            let net = format!(
                "bias\nI1 0 n DC {i} AC 1\nL1 n 0 10u IKNEE=1 LRATIO=.2\n.ac lin 1 1k 1k\n.end"
            );
            let result = solve_with_backend(&net, backend).unwrap();
            let Ac { data, .. } = &result.analyses[0] else {
                panic!()
            };
            let [re, im] = data.voltages_v["n"][0];
            assert!(re.abs() < 1e-12);
            let expected = 10e-6 * (0.2 + 0.8 / (1. + i * i));
            assert!((im / (TAU * 1e3) - expected).abs() < 1e-12);
        }
    }
}

#[test]
fn integrated_applied_voltage_matches_nonlinear_flux() {
    // Include winding resistance and integrate the actual core voltage.
    let net = "volt seconds\nV1 drive 0 PWL(0 0 10u 2 20u 0 30u -2 40u 0)\nRcu drive a 0.05\nL1 a 0 10u LRATIO=0.2 IKNEE=1\n.tran 100n 40u\n.end";
    let input = json!({"netlist":net,"currents":["L1"],"voltages":["a"]});
    let flux = |i: f64| 10e-6 * (0.2 * i + 0.8 * i.atan());
    for backend in [Backend::Dense, Backend::Sparse] {
        for gear in [false, true] {
            let mut request = input.clone();
            if gear {
                request["integration"] = json!("gear");
            }
            let run = trace::solve_with_backend(&request.to_string(), backend).unwrap();
            let data = &run.traces.currents_a["L1"];
            let voltage = &run.traces.voltages_v["a"];
            let mut integral = 0.;
            for i in 1..data.len() {
                integral +=
                    0.5 * (voltage[i] + voltage[i - 1]) * (run.time_s[i] - run.time_s[i - 1]);
                let err = (flux(data[i]) - integral).abs();
                assert!(
                    err < if gear { 2e-8 } else { 4e-10 },
                    "index {i} gear {gear} err {err:e}"
                );
            }
            assert!(data[200] > 2.);
        }
    }
}

#[test]
fn invalid_core_must_not_revert_to_linear_inductance() {
    for invalid in [
        "LRATIO=.3",
        "IKNEE=1",
        "IKNEE=0 LRATIO=.1",
        "LRATIO=1 IKNEE=2",
        "LRATIO=-1 IKNEE=2",
        "IKNEE=1 LRATIO=.3 IKNEE=2",
    ] {
        let deck = format!("reject\nI1 0 n DC 1\nL1 n 0 1m {invalid}\n.op\n.end");
        assert!(solve(&deck).is_err());
    }
}
