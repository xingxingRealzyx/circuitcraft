use circuitcraft::{AnalysisResult::*, solve};
use num_complex::Complex64;
use std::f64::consts::TAU;

fn close(a: f64, b: f64, limit: f64) {
    assert!((a - b).abs() <= limit, "{a} != {b} within {limit}");
}

#[test]
fn bias_kcl_and_independent_sources() {
    let r = solve("bias\nV1 a 0 5\nR1 a b 1k\nR2 b 0 1k\nI1 0 b 1m\n.op\n.end").unwrap();
    let Op { data } = &r.analyses[0] else {
        panic!()
    };
    close(data.voltages_v["b"][0], 3.0, 1e-12);
    close(data.currents_a["V1"][0], -0.002, 1e-14);
    let i = &data.currents_a;
    close(i["R1"][0] + i["I1"][0], i["R2"][0], 1e-14);
}

#[test]
fn current_sweep_descends_without_mutating_nominal_bias() {
    let r = solve("bias\nI1 0 b 1m\nR1 b 0 1k\n.dc i1 2m -2m -1m\n.op\n.end").unwrap();
    let Dc { data, unit, .. } = &r.analyses[0] else {
        panic!()
    };
    assert_eq!(*unit, "A");
    assert_eq!(data.voltages_v["b"], [2., 1., 0., -1., -2.]);
    let Op { data } = &r.analyses[1] else {
        panic!()
    };
    assert_eq!(data.voltages_v["b"], [1.]);
}

#[test]
fn series_resonance_and_source_phase() {
    let f0 = 1.0 / (TAU * (1e-3_f64 * 1e-6).sqrt());
    let r = solve(&format!("RLC\nV1 a 0 DC 5 AC 2 90\nL1 a b 1m\nC1 b out 1u\nR1 out 0 10\n.op\n.ac lin 1 {f0} {f0}\n.end")).unwrap();
    let Op { data } = &r.analyses[0] else {
        panic!()
    };
    close(data.voltages_v["b"][0], 5., 1e-12);
    close(data.currents_a["C1"][0], 0., 1e-12);
    let Ac { data, .. } = &r.analyses[1] else {
        panic!()
    };
    let [re, im] = data.voltages_v["out"][0];
    close(re, 0., 1e-12);
    close(im, 2., 1e-12);
    close(data.currents_a["L1"][0][1], 0.2, 1e-12);
}

#[test]
fn diode_linearized_at_actual_bias() {
    let r = solve("small signal\nI1 0 out DC 1m AC 1u\nD1 out 0 clamp\n.model clamp D(is=1p n=1.5)\n.op\n.ac lin 1 1 1\n.end").unwrap();
    let nvt = 1.5 * 8.617333262145e-5 * 300.15;
    let Op { data } = &r.analyses[0] else {
        panic!()
    };
    close(data.voltages_v["out"][0], nvt * (1e9_f64 + 1.).ln(), 1e-12);
    close(data.currents_a["D1"][0], 1e-3, 1e-13);
    let Ac { data, .. } = &r.analyses[1] else {
        panic!()
    };
    close(
        data.voltages_v["out"][0][0],
        1e-6 * nvt / (1e-3 + 1e-12),
        1e-14,
    );
}

#[test]
fn diode_sweep_satisfies_kcl() {
    let r = solve(include_str!("../examples/diode.cir")).unwrap();
    let Dc { data, .. } = &r.analyses[1] else {
        panic!()
    };
    for (i, d) in data.currents_a["R1"].iter().zip(&data.currents_a["D1"]) {
        close(*i, *d, 1e-12);
    }
    assert!(data.voltages_v["out"].windows(2).all(|v| v[0] < v[1]));
}

#[test]
fn rc_sweep_and_transient_match_analytic_transfer() {
    let r = solve(include_str!("../examples/orion-reset.cir")).unwrap();
    let Ac { frequency_hz, data } = &r.analyses[1] else {
        panic!()
    };
    let tau = 0.01;
    assert_eq!(frequency_hz.len(), 31);
    for (&f, &[re, im]) in frequency_hz.iter().zip(&data.voltages_v["RESET"]) {
        let exact = 1.0 / Complex64::new(1., TAU * f * tau);
        close((Complex64::new(re, im) - exact).norm(), 0., 1e-12);
    }
    let Tran { time_s, data } = &r.analyses[2] else {
        panic!()
    };
    assert_eq!(time_s.len(), 5001);
    // Ramp response minus an identical ramp delayed by 100 us.
    for (&t, &v) in time_s.iter().zip(&data.voltages_v["RESET"]) {
        let u = t.min(1e-4);
        let exact = 3.3e4 * (u + tau * (-(t - u) / tau).exp() * (-u / tau).exp_m1());
        close(v, exact, 1e-6);
    }
}

#[test]
fn transient_rl_tracks_current_and_inserts_source_breakpoints() {
    let r = solve("inductor\nV1 x 0 PWL(0 0 1.5u 1)\nR1 x y 10\nL1 y 0 1m\n.tran 1u 100.25u\n.end")
        .unwrap();
    let Tran { time_s, data } = &r.analyses[0] else {
        panic!()
    };
    close(time_s[2], 1.5e-6, 1e-18);
    close(*time_s.last().unwrap(), 100.25e-6, 1e-18);
    let tau: f64 = 1e-3 / 10.;
    let ramp: f64 = 1.5e-6;
    let stop: f64 = 100.25e-6;
    let exact = (1. + (-(stop - ramp) / tau).exp() * (-ramp / tau).exp_m1() * tau / ramp) / 10.;
    close(*data.currents_a["L1"].last().unwrap(), exact, 2e-5);
}

#[test]
fn rc_step_is_accurate_even_with_sparse_output() {
    fn error(step: &str) -> f64 {
        let circuit = format!(
            "RC step\nV1 x 0 DC 0 PWL(0 1 1m 1)\nR1 x y 1k\nC1 y 0 1u\n.tran {step} 1m\n.end"
        );
        let r = solve(&circuit).unwrap();
        let Tran { data, .. } = &r.analyses[0] else {
            panic!()
        };
        (data.voltages_v["y"].last().unwrap() - (1. - (-1.0_f64).exp())).abs()
    }
    // Output spacing no longer dictates the internal step. Test the exact
    // endpoint even with a single output interval, then check convergence
    // when the output spacing itself constrains the integrator.
    for step in ["1m", "20u", "10u"] {
        assert!(error(step) < 1e-7);
    }
    assert!(error("0.5u") * 3.5 < error("1u"));
}

#[test]
fn fail_closed_on_inconsistent_sources_or_invalid_sweeps() {
    for body in [
        "V1 x 0 3\nV2 x 0 4\n.op",
        "V1 x 0 1\n.dc V1 1 0 1",
        "V1 x 0 1\n.dc V1 0 1 0",
        "V1 x 0 1\n.tran 1p 1",
        "V1 x 0 1\n.ac dec 100000 1 1meg",
        "V1 x 0 1\nR1 x 0 1e-317\n.op",
        "I1 x 0 1m\nD1 x 0 d\n.model d D\n.op",
    ] {
        assert!(
            solve(&format!("bad circuit\n{body}\n.end")).is_err(),
            "{body}"
        );
    }
}

#[test]
fn capacitive_divider_needs_no_bias_for_linear_ac() {
    let deck = "divider\nV1 x 0 AC 1\nC1 x y 1u\nC2 y 0 1u";
    let r = solve(&format!("{deck}\n.ac lin 1 100 100\n.end")).unwrap();
    let Ac { data, .. } = &r.analyses[0] else {
        panic!()
    };
    let [re, im] = data.voltages_v["y"][0];
    close(re, 0.5, 1e-13);
    close(im, 0., 1e-13);
    assert!(solve(&format!("{deck}\n.op\n.end")).is_err());
}

#[test]
fn substep_ramp_current_integrates_the_correct_charge() {
    let r =
        solve("charge\nI1 0 y PWL(0 0 100n 1m)\nR1 y 0 1k\nC1 y 0 1u\n.tran 1u 10u\n.end").unwrap();
    let Tran { time_s, data } = &r.analyses[0] else {
        panic!()
    };
    close(time_s[1], 1e-7, 1e-20);
    let exact = 1.0 + (-1e-4_f64).exp_m1() / 1e-4;
    close(data.voltages_v["y"][1], exact, 1e-10);
    close(data.currents_a["I1"][1], 1e-3, 1e-14);
}

#[test]
fn sparse_rc_preserves_breakpoints_kcl_and_ramp_response() {
    let r = solve("RC\nVDD vcc 0 PWL(0 0 100u 3.3)\nR7 RESET vcc 10k\nC25 RESET 0 1u\n.tran 50m 50m\n.tran 10u 50m\n.end").unwrap();
    for (run, n) in r.analyses.iter().zip([3, 5001]) {
        let Tran { time_s, data } = run else { panic!() };
        assert_eq!(time_s.len(), n);
        assert!(time_s.iter().any(|t| (t - 1e-4).abs() < 1e-16));
        let v = &data.voltages_v["RESET"];
        assert!(v.windows(2).all(|w| w[0] <= w[1]));
        for (i, &t) in time_s.iter().enumerate() {
            let u = t.min(1e-4);
            let expected = 3.3e4 * (u + 0.01 * (-(t - u) / 0.01).exp() * (-u / 0.01).exp_m1());
            close(v[i], expected, 1e-6);
            close(
                data.currents_a["R7"][i] + data.currents_a["C25"][i],
                0.,
                1e-12,
            );
        }
    }
}

#[test]
fn sparse_rl_pulse_resolves_charge_and_decay() {
    let r = solve(
        "RL pulse\nV1 x 0 PWL(0 0 10u 1 500u 1 510u 0)\nR1 x y 10\nL1 y 0 1m\n.tran 1m 1m\n.end",
    )
    .unwrap();
    let Tran { time_s, data } = &r.analyses[0] else {
        panic!()
    };
    assert_eq!(time_s.len(), 5);
    let ramp = |t: f64| {
        let t = t.max(0.);
        let tau = 1e-4;
        let rise = t.min(1e-5);
        (rise + tau * (-(t - rise) / tau).exp() * (-rise / tau).exp_m1()) / 1e-5
    };
    for (i, &t) in time_s.iter().enumerate() {
        close(
            data.currents_a["L1"][i],
            (ramp(t) - ramp(t - 5e-4)) / 10.,
            1e-7,
        );
        close(data.currents_a["R1"][i], data.currents_a["L1"][i], 1e-12);
    }
}

#[test]
fn sparse_lc_keeps_physical_overshoot() {
    // Unit step into an ideal series LC. At half a period Vc reaches twice Vin.
    let r = solve("LC\nVs x 0 DC 0 PWL(0 1 1 1)\nL1 x y 1m\nC1 y 0 1m\n.tran 3.141592653589793m 6.283185307179586m\n.end").unwrap();
    let Tran { time_s, data } = &r.analyses[0] else {
        panic!()
    };
    assert_eq!(time_s.len(), 3);
    close(data.voltages_v["y"][1], 2., 1e-6);
    close(data.voltages_v["y"][2], 0., 1e-6);
    close(data.currents_a["L1"][2], 0., 1e-6);
}
