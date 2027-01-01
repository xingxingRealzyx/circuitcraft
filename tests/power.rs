use circuitcraft::{AnalysisResult::*, Backend, check, periodic, solve, solve_with_backend, study};
use serde_json::json;

fn close(actual: f64, expected: f64, tol: f64) {
    assert!(
        (actual - expected).abs() <= tol,
        "{actual} expected {expected} ± {tol}"
    );
}

#[test]
fn sine_and_subgrid_switching_are_resolved() {
    let r = solve("sine\nV1 in 0 SIN(0 1 1k)\nC1 in 0 1u\n.tran 1m 1m\n.end").unwrap();
    let Tran { data, .. } = &r.analyses[0] else {
        panic!()
    };
    close(
        *data.currents_a["C1"].last().unwrap(),
        std::f64::consts::TAU * 1e-3,
        2e-8,
    );
    let net = "switch\nV1 in 0 1\nV2 ctl 0 SIN(0 1 1k 0 0 3.2)\nS1 in out ctl 0 sw1\n.model sw1 VSWITCH(VON=0.99999 VOFF=0.99995 RON=1 ROFF=1e10)\nR1 out 0 1meg\nC1 out 0 10u\n.tran 1m 1m\n.end";
    for grid in ["1m", "2u"] {
        let run = solve(&net.replace("tran 1m", &format!("tran {grid}"))).unwrap();
        let Tran { data, .. } = &run.analyses[0] else {
            panic!()
        };
        close(*data.voltages_v["out"].last().unwrap(), 0.15705318, 1e-6);
    }
}

#[test]
fn pulse_preserves_absolute_edge_times_and_enforces_budgets() {
    let net =
        "edges\nV1 in 0 PULSE(0 1 1 1e-14 1e-14 100u 200u)\nR1 in 0 1k\n.tran 0.2 1.001\n.end";
    let run = solve(net).unwrap();
    let Tran { data, .. } = &run.analyses[0] else {
        panic!()
    };
    assert!(data.voltages_v["in"].contains(&1.));
    assert!(data.voltages_v["in"].iter().all(|&x| x == 0. || x == 1.));
    let continued = net.replace(" PULSE(", "\n+PULSE ").replace("200u)", "200u");
    assert_eq!(
        check(&continued).unwrap().samples,
        check(net).unwrap().samples
    );
    for bad in [
        "SIN(0 1 0)",
        "SIN(0 1 1meg)",
        "SIN(0 1 1 0 1meg)",
        "PULSE(0 1 0 1n 0 1n 10n)",
        "PULSE(0 1 0 1n 1n 10n 10n)",
    ] {
        assert!(check(&format!("bad\nV1 n 0 {bad}\n.tran 1 1\n.end")).is_err());
    }
}

#[test]
fn switch_derivative_vccs_and_current_sense() {
    let deck = "controlled\nV1 in 0 DC 1\nV2 ctl 0 DC .5 AC 1\nS1 in 0 ctl 0 sel\n.model sel VSWITCH(VON=1 VOFF=0 RON=1 ROFF=100)\nG1 out 0 in 0 2m\nR1 out 0 1k\nH1 sensed 0 V1 10\n.op\n.ac lin 1 1k 1k\n.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let r = solve_with_backend(deck, backend).unwrap();
        let Op { data } = &r.analyses[0] else {
            panic!()
        };
        close(data.voltages_v["out"][0], -2., 1e-12);
        close(data.voltages_v["sensed"][0], -1., 1e-12);
        let Ac { data, .. } = &r.analyses[1] else {
            panic!()
        };
        close(data.currents_a["S1"][0][0], 0.15 * 100f64.ln(), 1e-12);
    }
    assert!(check(&deck.replace("V1 10", "Vmissing 10")).is_err());
    assert!(check(&deck.replace("V1 10", "R1 10")).is_err());
}

#[test]
fn delay_phase_causal_arrival_and_independent_histories() {
    let deck = "line\nV1 in 0 DC 1 AC 1\nR1 in a 50\nT1 a 0 b 0 Z0=50 TD=250n\nRload b 0 50\n.op\n.ac lin 1 1meg 1meg\n.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let r = solve_with_backend(deck, backend).unwrap();
        let Op { data } = &r.analyses[0] else {
            panic!()
        };
        close(data.voltages_v["b"][0], 0.5, 1e-12);
        close(data.currents_a["T1"][0], 0.01, 1e-12);
        let Ac { data, .. } = &r.analyses[1] else {
            panic!()
        };
        let [re, im] = data.voltages_v["b"][0];
        close(re, 0., 1e-12);
        close(im, -0.5, 1e-12);
        let ramp = deck
            .replace("250n", "25n")
            .replace("DC 1 AC 1", "PWL(0 0 10n 1)")
            .replace(".op\n.ac lin 1 1meg 1meg", ".tran 30n 100n\n.tran 30n 100n");
        for a in solve_with_backend(&ramp, backend).unwrap().analyses {
            let Tran { time_s, data } = a else { panic!() };
            assert!(time_s.iter().any(|t| (*t - 35e-9).abs() < 1e-18));
            for (t, v) in time_s.iter().zip(&data.voltages_v["b"]) {
                close(*v, 0.5 * ((t - 25e-9) / 1e-8).clamp(0., 1.), 1e-10);
            }
        }
    }
    assert!(check(&deck.replace("250n", "0")).is_err());
}

#[test]
fn transient_bias_releases_initial_condition() {
    let net = "start\nR1 out 0 1k\nC1 out 0 1000nF\n.ic V(out)=1\n.tran 50u 1m\n.end";
    let r = solve(net).unwrap();
    let Tran { data, .. } = &r.analyses[0] else {
        panic!()
    };
    assert_eq!(data.currents_a.len(), 2);
    close(data.voltages_v["out"][0], 1., 1e-12);
    close(*data.voltages_v["out"].last().unwrap(), (-1f64).exp(), 1e-6);
    for bad in [
        net.replace(".tran 50u 1m", ".op"),
        net.replace(".ic", ".ic V(out) 2\n.ic"),
        net.replace("V(out)", "V(missing)"),
    ] {
        assert!(check(&bad).is_err());
    }
}

#[test]
fn temperature_resistance_junction_and_noise() {
    let d = study::solve(include_str!("../examples/power/temperature.json")).unwrap();
    for row in &d.study_result.rows {
        let k = row.temperature_c.unwrap() + 273.15;
        let vt = k * 1.380649e-23 / 1.602176634e-19;
        let sat = 1e-14 * (k / 300.15).powi(3) * (1.11 * (k / 300.15 - 1.) / vt).exp();
        close(row.value, vt * (1e-3 / sat).ln_1p() + 0.0003, 1e-8);
    }
    let Op { data } = &d.nominal.analyses[0] else {
        panic!()
    };
    assert_eq!(data.voltages_v.len(), 1);
    assert_eq!(data.currents_a.len(), 2);
    close(data.currents_a["D1"][0], 1e-3, 1e-11);
    let net = "tc\nI1 0 out 1m\nR1 out 0 1k TC1=.001 TC2=1u\n.temp 127\n.op\n.noise V(out) I1 lin 2 1 2\n.end";
    let run = solve(net).unwrap();
    let Op { data } = &run.analyses[0] else {
        panic!()
    };
    close(data.voltages_v["out"][0], 1.11, 1e-12);
    let Noise(noise) = &run.analyses[1] else {
        panic!()
    };
    close(
        noise.output_rms_v,
        (4f64 * 1.380649e-23 * 400.15 * 1110.).sqrt(),
        1e-20,
    );
    let diode = net.replace(
        "R1 out 0 1k TC1=.001 TC2=1u",
        "D1 out 0 m\n.model m D(RS=5)",
    );
    let r = solve(&diode).unwrap();
    let Noise(noise) = &r.analyses[1] else {
        panic!()
    };
    let rs = noise
        .contributions
        .iter()
        .find(|c| c.mechanism == "series_thermal")
        .unwrap();
    assert_eq!(rs.element, "D1");
    close(
        rs.output_rms_v,
        (4f64 * 1.380649e-23 * 400.15 * 5.).sqrt(),
        1e-20,
    );
    for bad in ["301", "-101", "25\n.temp 0"] {
        assert!(check(&net.replace("127", bad)).is_err());
    }
}

#[test]
fn noise_studies_check_probe_and_units() {
    let req = include_str!("../examples/power/noise.json");
    let report = study::solve(req).unwrap();
    assert_eq!(report.study_result.summary.passed, Some(2));
    let invalid = req.replace("output_noise_rms", "input_noise_rms");
    assert!(study::check(&invalid).is_err());
    let current = invalid
        .replace("\"target\":\"out\"", "\"target\":\"V1\"")
        .replace("V1 in 0 0", "I1 0 in 0")
        .replace("V1", "I1")
        .replace("voltage", "current");
    let input = study::solve(&current).unwrap();
    assert_eq!(input.study_result.unit, "A");
}

fn request(net: &str, current: &str) -> String {
    json!({"netlist":net,"period_s":0.001,"voltage":"out","current":current,"target_v":1.,
           "voltage_tolerance_v":1e-4,"current_tolerance_a":1e-6,"max_peak_v":1.5})
    .to_string()
}

#[test]
fn reject_slow_drift_and_aperiodic_forcing() {
    let slow = "slow\nV1 vin 0 PULSE(1 3 0 1u 1u 499u 1m)\nR1 vin out 1Meg\nC1 out 0 100u\n.tran 10u 4m\n.end";
    let r = periodic::solve(&request(slow, "R1")).unwrap();
    assert!(r.drift_detected);
    assert_eq!(r.status, "unsettled");
    assert!(r.steady_state.is_none());
    for drive in ["1", "SIN(0 1 1500)", "PWL(0 0 1m 1)", "SIN(0 1 1k 0 10)"] {
        assert!(
            periodic::solve(&request(
                &slow.replace("PULSE(1 3 0 1u 1u 499u 1m)", drive),
                "R1"
            ))
            .is_err()
        );
    }
}

#[test]
fn include_accepted_internal_peaks_and_measure_displacement_current() {
    let narrow = "mod\nV1 vin 0 PULSE(0 3 0 100u 100u 100u 1m)\nE1 out 0 VALUE={IF(V(vin)>0.7,IF(V(vin)<0.8,5,1),1)}\nR1 out 0 1k\n.tran 31.25u 4m\n.end";
    let r = periodic::solve(&request(narrow, "R1")).unwrap();
    assert_eq!(r.status, "out_of_spec");
    assert_eq!(r.peak_v, 5.);
    let cap = "current\nV1 out 0 PULSE(0 1 0 1u 1u 499u 1m)\nC1 out 0 1u\n.tran 10u 4m\n.end";
    let r = periodic::solve(&request(cap, "C1")).unwrap();
    assert_eq!(r.status, "within_limits");
    close(r.steady_state.unwrap().rms_a, 0.002f64.sqrt(), 1e-7);
}

#[test]
fn reverse_saturated_diffusion_does_not_force_a_spurious_lc_step() {
    let r=solve("Saturated junction and independent power stage\nVbias k 0 1.1\nD1 0 k diode\n.model diode D(IS=1e-15 TT=10p N=.1)\nVin in 0 PWL(0 0 100u 5)\nCin in 0 10u\nL1 in out 2.2u\nCout out 0 22u\nR1 out 0 11\n.tran 10n 100n\n.end").unwrap();
    let Tran { data, .. } = &r.analyses[0] else {
        panic!()
    };
    close(*data.voltages_v["in"].last().unwrap(), 0.005, 1e-12);
    close(*data.currents_a["D1"].last().unwrap(), -1e-15, 1e-23);
}

#[test]
fn ideal_input_capacitor_keeps_slope_and_source_kcl_at_tiny_steps() {
    let deck = "decoupling\nV1 in 0 PWL(0 0 1u 1 2u 1)\nC1 0 in 10u\nR1 in 0 10\nV2 x 0 PWL(0 0 1e-20 1)\n.tran 1u 2u\n.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let r = solve_with_backend(deck, backend).unwrap();
        let Tran { data, .. } = &r.analyses[0] else {
            panic!()
        };
        for (i, ic) in [0., -10., -10., 0.].iter().enumerate() {
            close(data.currents_a["C1"][i], *ic, 1e-12);
            close(
                data.currents_a["V1"][i],
                *ic - data.voltages_v["in"][i] / 10.,
                1e-12,
            );
        }
    }
}

#[test]
fn narrow_switch_transition_has_the_correct_integrated_charge() {
    // A mirrored switch current charges R || C. A 1 ns linear gate ramp
    // crosses the 1 mV transition in one ps, between requested samples.
    // Compute the RC convolution independently with exact plateau areas
    // and midpoint quadrature only inside the smooth transition.
    let deck = "PWM charge
Vcc v 0 1
V1 ctrl 0 PWL(0 0 1n 1)
S1 v sense ctrl 0 sw
Vsense sense 0 0
F1 0 out Vsense 1
R1 out 0 1meg
C1 out 0 1n
.model sw VSWITCH(RON=1 ROFF=1k VON=0.123 VOFF=0.122)
.tran 1n 1n
.end";
    let (lo, width, decay) = (0.122_f64, 0.001_f64, 1e-6_f64);
    let transition: f64 = (0..4096)
        .map(|i| {
            let x = (f64::from(i) + 0.5) / 4096.;
            let conductance = 1000_f64.powf(x * x * (3. - 2. * x) - 1.);
            conductance * (-(1. - lo - width * x) * decay).exp()
        })
        .sum();
    let expected = 1000. * (-(1. - lo) * decay).exp() + transition * width / 4096.
        - 1e6 * (-(1. - lo - width) * decay).exp_m1();
    for backend in [Backend::Sparse, Backend::Dense] {
        // Reverse the gate polarity and both threshold signs together.
        let reverse = deck
            .replace("sense ctrl 0 sw", "sense 0 ctrl sw")
            .replace("VON=0.123 VOFF=0.122", "VON=-0.123 VOFF=-0.122");
        for circuit in [deck, &reverse] {
            let r = solve_with_backend(circuit, backend).unwrap();
            let Tran { data, time_s } = &r.analyses[0] else {
                panic!()
            };
            assert_eq!(time_s.len(), 2);
            close(data.voltages_v["out"][1], expected, 2e-6);
        }
    }
}
