//! Public trace API contracts for adaptive Gear integration.
use circuitcraft::{
    Backend,
    trace::{self, Integration},
};
use serde_json::{Value, json};

const RC: &str = "RC step
V1 in 0 DC 0 PWL(0 1 5m 1)
R1 in out 1k
C1 out 0 1u
.tran .25m 5m
.end";

fn request(deck: &str) -> Value {
    json!({"netlist":deck,"voltages":["out"],"currents":["R1"],"integration":"gear"})
}

fn stats(report: &trace::Report) -> &trace::GearDiagnostics {
    let d = report.diagnostics.as_ref().unwrap();
    assert_eq!(report.check.integration, Integration::Gear);
    assert_eq!(report.check.samples, report.time_s.len());
    assert_eq!(
        d.trials,
        d.accepted + d.newton_retries + d.error_rejections + d.event_splits
    );
    assert!(d.accepted >= report.time_s.len() - 1);
    assert!((1..=d.accepted).contains(&d.first_order_steps));
    assert!((0.0..=1.0).contains(&d.max_scaled_error));
    assert!(d.smallest_step_s > 0. && d.smallest_step_s <= d.largest_step_s);
    assert!(d.largest_step_s.is_finite());
    assert_eq!(d.newton_retries > 0, d.last_newton_retry.is_some());
    d
}

#[test]
fn nominal_trace_remains_tr_bdf2_and_has_no_gear_diagnostics() {
    let mut implicit = request(RC);
    implicit.as_object_mut().unwrap().remove("integration");
    let mut explicit = implicit.clone();
    explicit["integration"] = json!("tr_bdf2");
    let old = trace::solve(&implicit.to_string()).unwrap();
    let new = trace::solve(&explicit.to_string()).unwrap();
    assert_eq!(old.check.integration, Integration::TrBdf2);
    assert_eq!(new.check.integration, Integration::TrBdf2);
    assert_eq!(old.check.netlist_sha256, new.check.netlist_sha256);
    assert_ne!(old.check.input_sha256, new.check.input_sha256);
    assert_eq!(old.time_s, new.time_s);
    assert_eq!(old.traces.voltages_v, new.traces.voltages_v);
    assert_eq!(old.traces.currents_a, new.traces.currents_a);
    for report in [old, new] {
        let value = serde_json::to_value(report).unwrap();
        assert_eq!(value["check"]["integration"], "tr_bdf2");
        assert!(value.get("diagnostics").is_none());
        assert!(value["check"].get("max_internal_step_s").is_none());
    }
}

#[test]
fn rc_step_refinement_preserves_samples_and_predicts_voltage_and_current() {
    let coarse = request(RC);
    let mut fine = coarse.clone();
    fine["max_internal_step_s"] = json!(10e-6);
    let text = fine.to_string();
    for backend in [Backend::Dense, Backend::Sparse] {
        let rough = trace::solve_with_backend(&coarse.to_string(), backend).unwrap();
        let report = trace::solve_with_backend(&text, backend).unwrap();
        let d = stats(&report);
        assert_eq!(rough.time_s, report.time_s);
        assert_eq!(report.time_s.len(), 21);
        assert_eq!(report.check.max_internal_step_s, Some(1e-5));
        assert_eq!(rough.check.netlist_sha256, report.check.netlist_sha256);
        assert_ne!(rough.check.input_sha256, report.check.input_sha256);
        assert_eq!(
            serde_json::to_value(trace::check_with_backend(&text, backend).unwrap()).unwrap(),
            serde_json::to_value(&report.check).unwrap()
        );
        assert!(d.largest_step_s <= 1e-5 + 1e-17);
        assert!(d.accepted >= 500 && d.accepted > stats(&rough).accepted);
        assert_eq!(d.event_splits, 0);
        assert_eq!(d.newton_retries, 0);
        assert!(d.first_order_steps < d.accepted);
        if matches!(backend, Backend::Sparse) {
            assert!(d.symbolic_reuses > 0);
        }
        // The bias solution precedes the t=0+ voltage step.
        assert_eq!(report.traces.currents_a["R1"][0], 0.);
        let mut coarse_error = 0.0_f64;
        let mut fine_error = 0.0_f64;
        for (i, &t) in report.time_s.iter().enumerate() {
            let decay = (-t / 1e-3).exp();
            let expected = 1. - decay;
            let v = report.traces.voltages_v["out"][i];
            coarse_error = coarse_error.max((rough.traces.voltages_v["out"][i] - expected).abs());
            fine_error = fine_error.max((v - expected).abs());
            if i > 0 {
                let current = report.traces.currents_a["R1"][i];
                assert!((current - decay / 1e3).abs() < 2e-8);
                assert!((1. - v - 1e3 * current).abs() < 1e-11);
            }
        }
        assert!(coarse_error < 0.006, "{coarse_error}");
        assert!(
            fine_error < 2e-5 && fine_error < coarse_error,
            "{fine_error}"
        );
    }
}

fn triangle(model: &str) -> String {
    format!(
        "Off-grid transitions\nVctrl ctrl 0 PWL(0 0 1m 1 2m 0)\n{model}\nR1 out 0 1k\n.tran .25m 2m\n.end"
    )
}

#[test]
fn if_and_switch_split_both_edges_without_publishing_internal_trials() {
    for (model, low, high) in [
        ("E1 out 0 VALUE={IF(V(ctrl)>.3767,2,0)}", 0., 2.),
        ("G1 0 out VALUE={IF(.3767<V(ctrl),2m,0)}", 0., 2.),
        (
            "V2 p 0 2\nS1 p out ctrl 0 sw1\n.model sw1 SW(VT=.3767 RON=1 ROFF=1meg)",
            2. / 1001.,
            2000. / 1001.,
        ),
    ] {
        let input = request(&triangle(model)).to_string();
        for backend in [Backend::Dense, Backend::Sparse] {
            let r = trace::solve_with_backend(&input, backend).unwrap();
            let d = stats(&r);
            assert_eq!(r.time_s.len(), 9);
            assert!(d.event_splits >= 2, "{model}: {d:?}");
            assert!(d.first_order_steps > 1);
            for (i, &t) in r.time_s.iter().enumerate() {
                assert!((t - i as f64 * 0.25e-3).abs() < 1e-17);
                let expected = if (376.7e-6..1623.3e-6).contains(&t) {
                    high
                } else {
                    low
                };
                assert!((r.traces.voltages_v["out"][i] - expected).abs() < 1e-12);
                assert!((r.traces.currents_a["R1"][i] - expected / 1000.).abs() < 1e-14);
            }
        }
    }
}

#[test]
fn rejected_if_trials_do_not_corrupt_capacitor_history() {
    let net = triangle("E1 x 0 VALUE={IF(V(ctrl)>.3767,2,0)}\nC1 out 0 1u")
        .replace("R1 out 0", "R1 x out");
    let mut req = request(&net);
    req["max_internal_step_s"] = json!(1e-6);
    let report = trace::solve(&req.to_string()).unwrap();
    let d = stats(&report);
    assert!(d.error_rejections > 0 && d.event_splits >= 2);
    // Superpose a +2 V step at the rising threshold and a -2 V step at the falling one.
    for (i, &t) in report.time_s.iter().enumerate() {
        let decay = |start: f64| (-(t - start).max(0.) / 1e-3).exp();
        let expected = 2. * (decay(1623.3e-6) - decay(376.7e-6));
        assert!((report.traces.voltages_v["out"][i] - expected).abs() < 1e-3);
    }
}

#[test]
fn preflight_and_execution_agree_on_invalid_step_controls() {
    for (method, h, error) in [
        ("tr_bdf2", 1e-6, "requires Gear"),
        ("gear", -1e-6, "positive finite"),
        ("gear", 0., "positive finite"),
        ("gear", 1e-12, "budget"),
        ("unknown", 1e-5, "invalid trace request"),
    ] {
        let mut req = request(RC);
        req["integration"] = json!(method);
        req["max_internal_step_s"] = json!(h);
        let text = req.to_string();
        let reason = trace::check(&text).unwrap_err();
        assert!(reason.contains(error), "{reason}");
        assert_eq!(reason, trace::solve(&text).unwrap_err());
    }
}

#[test]
fn impossible_feedback_does_not_return_a_partial_report() {
    let net = triangle("E1 out 0 VALUE={IF(V(ctrl)>.35,IF(V(out)>.5,0,1),0)}");
    let text = request(&net).to_string();
    assert_eq!(trace::check(&text).unwrap().samples, 9);
    // Either branch of the inner IF contradicts its own output once enabled.
    let error = trace::solve(&text).unwrap_err();
    assert!(
        error.contains("Gear")
            && error.contains("Newton")
            && error.contains("E1")
            && error.contains("replay (failure reproduced)")
            && error.contains("#18 "),
        "{error}"
    );
}

#[test]
fn ultrafast_rc_needs_a_checked_first_step() {
    let net =
        "fast RC\nV1 in 0 DC 0 PWL(0 1 16p 1)\nR1 in out 1\nC1 out 0 100f\n.tran 1p 16p\n.end";
    let report = trace::solve(&request(net).to_string()).unwrap();
    assert!(stats(&report).error_rejections > 0);
    assert!((report.traces.voltages_v["out"][1] - (1. - (-10f64).exp())).abs() < 1e-3);
}

#[test]
fn small_junction_seed_at_late_pwl_corner_must_still_advance_time() {
    // Reverse-biased diffusion in an unrelated branch makes sqrt(L*C)
    // shorter than one representable instant after the ramp. This estimate
    // is only an initial guess. Keep the controlled RL transient intact.
    let net = "LC initializer
Vbias k 0 0.75
D1 0 k diode
.model diode D(IS=1e-15 TT=10p N=1)
Vin in 0 PWL(0 0 502u 1 510u 1)
L1 in out 2.2u
R1 out 0 11
.tran 10u 510u
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let r = trace::solve_with_backend(&request(net).to_string(), backend).unwrap();
        let end = r.traces.voltages_v["out"].last().unwrap();
        assert!((end - 1.).abs() < 1e-4, "{end}");
        assert!((r.time_s.last().unwrap() - 510e-6).abs() <= 2e-19);
        assert!(r.time_s.windows(2).all(|w| w[1] > w[0]));
        stats(&r);
    }
}
