//! DC Newton steps must find a narrow, conducting branch between plateaus.
use circuitcraft::{AnalysisResult as A, Backend, solve_with_backend};

#[test]
fn clamp_bias_finds_the_knee_and_uses_its_small_signal_slope() {
    for (probe, low, high, sign) in [
        ("V(x)", "0", "20u", 1.),
        ("V(x,0)", "0", "20u", 1.),
        ("V(x)-V(0)", "0", "20u", 1.),
        ("V(x,0)", "-20u", "0", -1.),
    ] {
        let (a, b) = if sign > 0. { (0, 2) } else { (-2, 0) };
        let deck = format!(
            "Narrow knee
I1 0 x DC {sign}m AC 1m
R1 x 0 100meg
G1 x 0 TABLE {{{probe}}} ({low},{a}m) ({high},{b}m)
.op
.ac lin 1 1k 1k
.end"
        );
        for backend in [Backend::Dense, Backend::Sparse] {
            let report = solve_with_backend(&deck, backend).unwrap();
            let [A::Op { data: op }, A::Ac { data: ac, .. }] = report.analyses.as_slice() else {
                panic!();
            };
            let delta = 1e-3 / (100. + 1e-8);
            assert!((op.voltages_v["x"][0] - sign * delta).abs() < 1e-15);
            assert!((op.currents_a["G1"][0] - sign * 100. * delta).abs() < 1e-14);
            assert!((ac.voltages_v["x"][0][0] - delta).abs() < 1e-15);
        }
    }
}

#[test]
fn floating_clamp_recovers_from_both_saturated_regions_in_dc_sweep() {
    let deck = "Differential clamp with a third reference
Vbias ref 0 1
I1 ref x 0
R1 x ref 10meg
G1 x ref TABLE {V(x,ref)} (-10u,-1m)(-5u,-800u)(5u,800u)(10u,1m)
.dc I1 -2m 2m 500u
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let report = solve_with_backend(deck, backend).unwrap();
        let [A::Dc { data, .. }] = report.analyses.as_slice() else {
            panic!();
        };
        for (k, &v) in data.voltages_v["x"].iter().enumerate() {
            let input = (k as f64 - 4.) * 500e-6;
            let current = data.currents_a["G1"][k];
            assert!((input - (v - 1.) / 1e7 - current).abs() < 1e-11);
            if input.abs() > 1e-3 {
                assert_eq!(current, input.signum() * 1e-3);
            } else if input.abs() < 1e-3 {
                assert!((v - 1. - input / (160. + 1e-7)).abs() < 1e-14);
            }
        }
    }
}
