//! External terminal checks for the opt-in analog subcircuits. Compare with
//! nodal equations, one-pole limits and independently timed signal edges.
use circuitcraft::{AnalysisResult::*, Backend, check, solve, solve_with_backend};
use num_complex::Complex64 as C;
use std::f64::consts::TAU;

const DRIVER: &str = include_str!("../examples/analog/driver.cir");
const COMPARATOR: &str = include_str!("../examples/analog/comparator.cir");
const ACQUISITION: &str = include_str!("../examples/analog/acquisition.cir");
const INA: &str = include_str!("../examples/analog/instrumentation.cir");

fn near(actual: f64, expected: f64, tolerance: f64) {
    assert!(
        (actual - expected).abs() <= tolerance,
        "actual {actual:e}, expected {expected:e} ± {tolerance:e}"
    );
}

fn sample(time: &[f64], us: f64) -> usize {
    let i = time.partition_point(|&t| t < us * 1e-6 - 1e-15);
    near(time[i], us * 1e-6, 1e-15);
    i
}

#[test]
fn loaded_follower_tracks_offset_loop_gain_bandwidth_and_both_slew_limits() {
    for backend in [Backend::Dense, Backend::Sparse] {
        let report = solve_with_backend(DRIVER, backend).unwrap();
        let [
            Op { data: op },
            Ac {
                frequency_hz,
                data: ac,
            },
            Tran { time_s, data },
        ] = &report.analyses[..]
        else {
            panic!()
        };
        // KCL at the output includes a small feedthrough path via Rin.
        let aol = 100e3;
        let pole = 5e6 / aol;
        let k = 10. / 1e9;
        let load = 1. + 10. / 10e3 + k;
        let steady = |input: f64| (aol * (input + 1e-3) + k * input) / (aol + load);
        near(op.voltages_v["out"][0], steady(0.5), 1e-10);
        for (&f, &[real, imag]) in frequency_hz.iter().zip(&ac.voltages_v["out"]) {
            let gain = aol / C::new(1., f / pole);
            let expected = (gain + k) / (gain + load);
            near((C::new(real, imag) - expected).norm(), 0., 1e-10);
        }
        let out = &data.voltages_v["out"];
        for (start, input, slope) in [(1.5, 2.5, 1e6), (6.5, 0.5, -1e6)] {
            // On a constant input plateau under slew limiting, internal
            // drive obeys dV/dt + omega*V = ±SR. Solve over a 1 us interval.
            let first = out[sample(time_s, start)];
            let last = out[sample(time_s, start + 1.)];
            let w = TAU * pole;
            let delta = (load * first - k * input - slope / w) * (-w * 1e-6).exp_m1() / load;
            near(last - first, delta, 1e-5);
            near(out[sample(time_s, start + 3.)], steady(input), 1e-7);
        }
    }
}

#[test]
fn inverting_feedback_includes_input_loading_output_resistance_and_headroom() {
    let net = "Inverter
.use analog
Vhi hi 0 5
Vlo lo 0 -5
Vin in 0 1 AC 1
Rin in inv 10k
Rf out inv 20k
Rload out 0 20k
Xinv 0 inv out hi lo CC_OP aol=80 rin=100k rout=100 gbw=2meg sr=10meg head=.2
.dc Vin -3.5 3.5 .5
.ac dec 5 1k 10meg
.end";
    let report = solve(net).unwrap();
    let [
        Dc { values, data, .. },
        Ac {
            frequency_hz,
            data: ac,
        },
    ] = &report.analyses[..]
    else {
        panic!()
    };
    // Vinv=(2 Vin+Vout)/3.2 and 1.01 Vout=Vdrive+.005 Vinv.
    let transfer = |f: f64| {
        let gain = 80. / C::new(1., f * 80. / 2e6);
        let g = (0.005 - gain) / 1.01;
        2. * g / (3.2 - g)
    };
    for (&input, &out) in values.iter().zip(&data.voltages_v["out"]) {
        let predicted = transfer(0.).re * input;
        let drive = 1.01 * out - 0.005 * (2. * input + out) / 3.2;
        if predicted.abs() <= 4. {
            near(out, predicted, 1e-9);
        } else {
            near(drive, -input.signum() * 4.8, 1e-9);
        }
    }
    for (&f, &[real, imag]) in frequency_hz.iter().zip(&ac.voltages_v["out"]) {
        near((C::new(real, imag) - transfer(f)).norm(), 0., 1e-10);
    }
}

#[test]
fn insufficient_headroom_collapses_both_clamps_to_the_midpoint() {
    let no_swing = solve(
        "Insufficient rail span
.use analog
Vhi hi 0 3.3
Vlo lo 0 .5
Vin in 0 1
Xbuf in out out hi lo CC_OP head=2
.dc Vin -1 4 1
.end",
    )
    .unwrap();
    let [Dc { data, .. }] = &no_swing.analyses[..] else {
        panic!()
    };
    for (&i, &o) in data.voltages_v["in"].iter().zip(&data.voltages_v["out"]) {
        near(o, (1.9 + 1e-8 * i) / (1. + 1e-8), 1e-8);
    }
}

#[test]
fn instrumentation_converges_from_zero_bias_with_collapsed_and_normal_rails() {
    // At the all-zero Newton seed, coalescent rail limits used to remove
    // all three amplifiers' feedback derivatives simultaneously.
    for backend in [Backend::Dense, Backend::Sparse] {
        let report = solve_with_backend(
            "Rail collapse
.use analog
Vhi hi 0 0
Vref ref 0 .9
Vcm cm 0 1.4
Xfront cm cm ref out hi 0 CC_INA
Rload out 0 100k
.dc Vhi 0 .04 .01
.end",
            backend,
        )
        .unwrap();
        let [Dc { values, data, .. }] = &report.analyses[..] else {
            panic!()
        };
        for (&vdd, &out) in values.iter().zip(&data.voltages_v["out"]) {
            // Up to 2*HEAD there is no output swing. The final buffer has
            // a 1 ohm output resistance driving 100k plus the summing network.
            near(out, 0.5 * vdd * 100e3 / (100e3 + 1.), 1e-8);
        }
        let nominal = solve_with_backend(INA, backend).unwrap();
        let Op { data } = &nominal.analyses[0] else {
            panic!()
        };
        near(data.voltages_v["out"][0], 1.65 + 11. * 0.01, 1e-4);
    }
}

#[test]
fn regenerative_comparator_delays_two_crossings_and_ignores_the_inner_reversal() {
    for reversed in [false, true] {
        let deck = if reversed {
            COMPARATOR.replace("Xdetect in ref", "Xdetect ref in")
        } else {
            COMPARATOR.to_owned()
        };
        let r = solve(&deck).unwrap();
        let [Tran { time_s, data }] = &r.analyses[..] else {
            panic!()
        };
        let high = 3.3 * 100e3 / (100e3 + 20.);
        let out = &data.voltages_v["out"];
        let events: Vec<_> = out
            .windows(2)
            .enumerate()
            .filter_map(|(k, y)| {
                let threshold = high / 2.;
                if (y[0] >= threshold) == (y[1] >= threshold) {
                    return None;
                }
                let part = (threshold - y[0]) / (y[1] - y[0]);
                Some(time_s[k] + part * (time_s[k + 1] - time_s[k]))
            })
            .collect();
        assert_eq!(events.len(), 2);
        // Thresholds ±50 mV around 1.5 V. Allow the 1 mV transition band
        // divided by the respective ramp rates, plus interpolation error.
        near(events[0], (5.5 + 0.1) * 1e-6, 11e-9);
        near(events[1], (18. + 0.06 / 0.051 + 0.1) * 1e-6, 21e-9);
        for t in [0., 10., 15., 18., 28.] {
            let on = (10. ..=18.).contains(&t) ^ reversed;
            near(out[sample(time_s, t)], if on { high } else { 0. }, 1e-7);
        }
    }
}

#[test]
fn comparator_offset_and_half_time_reference_the_loaded_rail_span() {
    let r = solve(
        "Step with offset and zero hysteresis
.use analog
Vhi hi 0 3
Vlo lo 0 -1
Vref ref 0 1
Vin in 0 PWL(0 .5 100n .5 102n 1.03 400n 1.03 402n 1.1 1u 1.1)
X1 in ref out hi lo CC_CMP vos=50m hyst=0 tp=40n span=100u rout=50
Rload out lo 5k
.tran 500p 600n
.end",
    )
    .unwrap();
    let [Tran { time_s, data }] = &r.analyses[..] else {
        panic!()
    };
    let out = &data.voltages_v["out"];
    // The first plateau exceeds Vref but remains below Vref + Vos.
    near(out[sample(time_s, 0.4)], -1., 1e-9);
    // The 2 ns ramp crosses threshold at 400 + 2*(20/70) ns. After
    // the crossing, the error relative to the loaded rail halves per tp.
    let switch_ns = 400. + 2. * 20. / 70.;
    let swing = 4. * 5000. / 5050.;
    for ns in [410., 440., 480., 520., 600.] {
        let residual = 2_f64.powf(-(ns - switch_ns) / 40.);
        near(
            out[sample(time_s, ns * 1e-3)],
            -1. + swing * (1. - residual),
            2e-4,
        );
    }
}

#[test]
fn acquisition_follows_source_rc_and_holds_the_error_across_input_changes() {
    let r = solve(ACQUISITION).unwrap();
    let [Tran { time_s, data }] = &r.analyses[..] else {
        panic!()
    };
    for (node, rs) in [("sampled", 1e3), ("lag", 100e3)] {
        let out = &data.voltages_v[node];
        // Before the first edge, the off-state divider sets the initial sample.
        near(out[0], 0.5 * 1e12 / (2e12 + rs), 1e-9);
        for (begin, input) in [(2., 2.5), (7., 0.5)] {
            let first = sample(time_s, begin + 0.01);
            let last = sample(time_s, begin + 0.99);
            let g = 1. / (rs + 80.);
            let tau = 20e-12 / (g + 1e-12);
            let target = input * g / (g + 1e-12);
            for j in first..=last {
                let expected =
                    target + (out[first] - target) * (-(time_s[j] - time_s[first]) / tau).exp();
                near(out[j], expected, 1e-6);
            }
            let held = out[sample(time_s, begin + 1.)];
            let error = (held - input).abs();
            if node == "sampled" {
                assert!(error < 1e-6);
            } else {
                // Include the two clock ramps by bounding their effective
                // acquisition time between zero and their full duration.
                let initial = (out[sample(time_s, begin)] - input).abs();
                let elapsed = -tau * (error / initial).ln();
                assert!((980e-9..=1e-6).contains(&elapsed));
            }
            let end = if begin < 5. { 7. } else { 10. };
            near(out[sample(time_s, end)], held, 1e-6);
        }
    }
}

#[test]
fn sampling_paths_have_independent_local_models_and_reference_the_clock_to_ref() {
    let r = solve(
        "Two track-and-hold channels
.use analog
Vsrc in 0 3.5
Vref ref 0 .5
Vclk clk 0 2
Xa in clk a ref CC_TRACK ron=1k roff=3meg leak=2k voff=.2 von=1
Xb in clk b ref CC_TRACK ron=2k roff=4meg leak=2k voff=2 von=3
.model path VSWITCH(RON=5k ROFF=6k VON=5 VOFF=4)
.dc Vclk 0 4 0.5
.end",
    )
    .unwrap();
    let [Dc { values, data, .. }] = &r.analyses[..] else {
        panic!()
    };
    for (key, off, on, roff, ron) in [("a", 0.2, 1., 3e6, 1e3), ("b", 2., 3., 4e6, 2e3)] {
        let divider = |resistance| 0.5 + 3. * 2e3 / (resistance + 2e3);
        for (&clk, &v) in values.iter().zip(&data.voltages_v[key]) {
            let drive = clk - 0.5;
            if drive <= off {
                near(v, divider(roff), 1e-10);
            } else if drive >= on {
                near(v, divider(ron), 1e-10);
            } else {
                assert!(v > divider(roff) && v < divider(ron));
            }
        }
    }
}

#[test]
fn instrumentation_amplifier_has_referenced_gain_and_two_closed_loop_poles() {
    let r = solve(INA).unwrap();
    let [
        Op { data: op },
        Dc { values, data, .. },
        Ac {
            frequency_hz,
            data: ac,
        },
    ] = &r.analyses[..]
    else {
        panic!()
    };
    let g = 1. + 2. * 10e3 / 2e3;
    near(op.voltages_v["out"][0], 1.65 + g * 0.01, 1e-4);
    for (&diff, &out) in values.iter().zip(&data.voltages_v["out"]) {
        near(out, 1.65 + g * diff, 2e-4);
    }
    // The differential first stage has noise gain 11 and the second stage 2.
    // This large-AOL limit ignores finite Rin and nonzero output resistances.
    for (&f, &[real, imag]) in frequency_hz.iter().zip(&ac.voltages_v["out"]) {
        let expected = g / C::new(1., g * f / 1e7) / C::new(1., 2. * f / 1e7);
        near((C::new(real, imag) / expected - 1.).norm(), 0., 4e-4);
    }
}

#[test]
fn instrumentation_resistor_mismatch_converts_common_mode_with_the_expected_sign() {
    for mismatch in [-0.02, 0., 0.02] {
        let deck = INA
            .replace("DC 0.01", "DC 0")
            .replace("rg=2k", &format!("rg=2k mismatch={mismatch}"))
            .replace(".dc Vdiff -0.1 0.1 0.01", ".dc Vcm 1 2 .1");
        let r = solve_with_backend(&deck, Backend::Sparse).unwrap();
        let [Op { .. }, Dc { values, data, .. }, Ac { .. }] = &r.analyses[..] else {
            panic!()
        };
        // For equal inputs, the final ideal stage produces
        // Vref + (Vcm - Vref) * mismatch/(2 + mismatch).
        let expected = mismatch / (2. + mismatch);
        let out = &data.voltages_v["out"];
        for (&cm, &v) in values.iter().zip(out) {
            near(v, 1.65 + (cm - 1.65) * expected, 5e-5);
        }
        near(out.last().unwrap() - out[0], expected, 2e-6);
    }
}

fn reject(deck: &str, line: usize, problem: &str) {
    let msg = check(deck).unwrap_err();
    assert!(
        msg.starts_with(&format!("line {line}:")) && msg.contains(problem),
        "{deck} produced {msg:?}"
    );
}

#[test]
fn import_is_case_insensitive_opt_in_and_rejects_paths_duplicates_and_nested_definitions() {
    let bare = "Init
Vhi hi 0 3.3
Vin in 0 .8
X1 in out out hi 0 cc_op
.op
.end";
    reject(bare, 4, "unknown subcircuit");
    let imported = bare.replace(".op", ".uSe AnALoG\n.op");
    assert!(check(&imported).is_ok());
    reject(&format!("{bare}\n.use analog"), 7, "after .end");
    for (directive, line, problem) in [
        (".use", 2, "expected .use analog"),
        (".use analog extra", 2, "expected .use analog"),
        (".use analog\n+ extra", 2, "expected .use analog"),
        (".use analog.cir", 2, "expected .use analog"),
        (".use ../analog", 2, "expected .use analog"),
        (".use analog\n.Use Analog", 3, "duplicate .use analog"),
        (
            ".subckt xx a b\n.use analog\nR1 a b 1k\n.ends",
            3,
            "nested .subckt",
        ),
        (
            ".subckt cc_OP a b\nR1 a b 1k\n.ends\n.use analog",
            5,
            "duplicate subcircuit",
        ),
        (
            ".use analog\n.subckt cc_OP a b\nR1 a b 1k\n.ends",
            5,
            "duplicate subcircuit",
        ),
    ] {
        reject(
            &format!("test\n{directive}\nV1 a 0 1\n.op\n.end"),
            line,
            problem,
        );
    }
    // User-defined subcircuits with matching names remain ordinary user code.
    check(
        "custom
* .use analog
.subckt CC_OP a b params: sr=0
R1 a b 1k
.ends
V1 a 0 1
X1 a 0 cc_op sr=-1
.op
.end",
    )
    .unwrap();
}

#[test]
fn analog_models_reject_invalid_parameters_and_bad_pin_counts_in_caller_context() {
    for (instance, problem) in [
        ("in out out hi 0 CC_OP aol=-1", "invalid parameter"),
        ("in out out hi 0 CC_OP gbw=0", "division by zero"),
        ("in out out hi 0 CC_OP sr=0", "invalid parameter"),
        ("in out out hi 0 CC_OP head=-1", "invalid parameter"),
        ("in out out hi 0 CC_OP cap=10p", "private parameter"),
        ("in out out hi 0 CC_OP rsp=10", "unknown"),
        ("in out hi 0 CC_OP", "expects 5 pins"),
        ("in 0 out hi 0 CC_CMP span=0", "invalid parameter"),
        ("in 0 out hi 0 CC_CMP tp=0", "invalid parameter"),
        ("in 0 out hi 0 CC_CMP hyst=-1", "invalid parameter"),
        ("in 0 0 out hi 0 CC_INA mismatch=-1", "invalid parameter"),
        ("in 0 0 out hi 0 CC_INA rg=0", "invalid parameter"),
        ("in hi out 0 CC_TRACK ch=0", "invalid parameter"),
        ("in hi out 0 CC_TRACK leak=0", "invalid parameter"),
        ("in hi out 0 CC_TRACK ron=100 roff=100", "RON < ROFF"),
        ("in hi out 0 CC_TRACK von=0 voff=1", "VON > VOFF"),
    ] {
        reject(
            &format!("bad model\n.use analog\nX1 {instance}\nV1 hi 0 3.3\nV2 in 0 1\n.op\n.end"),
            3,
            problem,
        );
    }
    let sub = "wrapper
.use analog
.subckt buf in out hi params: r=1
X1 in out out hi 0 CC_OP rout={r}
.ends
V1 hi 0 3.3
V2 in 0 1
.op
.end";
    reject(&sub.replace("r=1", "r=0"), 4, "invalid parameter");
    reject(
        &sub.replace(".op", "Xbuf in out hi buf r=-1\n.op"),
        4,
        "invalid parameter",
    );
}
