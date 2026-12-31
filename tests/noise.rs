//! Independent checks on the public noise analysis, including all units and
//! the effect of the original DC operating point on device noise.
use circuitcraft::{
    AnalysisResult::*, Backend, NoiseSpectrum, check, solve, solve_with_backend, study,
};
use std::f64::consts::TAU;
use std::fmt::Write;

const KT4: f64 = 4. * 1.380_649e-23 * 300.15;
const Q: f64 = 1.602_176_634e-19;

fn near(actual: f64, expected: f64, relative: f64) {
    assert!(
        (actual - expected).abs() <= relative * expected.abs() + 1e-28,
        "got {actual:e}, expected {expected:e}"
    );
}

fn noise(deck: &str, backend: Backend) -> Box<NoiseSpectrum> {
    let mut r = solve_with_backend(deck, backend).unwrap();
    let Noise(n) = r.analyses.pop().unwrap() else {
        panic!()
    };
    let mut total = 0.;
    let mut previous = f64::INFINITY;
    for part in &n.contributions {
        assert!(part.output_rms_v <= previous);
        previous = part.output_rms_v;
        total += part.output_rms_v.powi(2);
    }
    near(n.output_rms_v, total.sqrt(), 2e-12);
    n
}

#[test]
fn divider_rc_covers_the_full_band_and_refers_each_frequency_to_input() {
    let deck = "low pass
V1 in 0 3 AC 0.01 34
V2 ref 0 AC 99
R1 in out 2k
R2 out ref 1k
C1 out 0 10n
.noise v(OUT) v1 dec 120 10 783123
.end";
    let lo: f64 = 10.;
    let hi: f64 = 783123.;
    let r = 2000. / 3.;
    let t = TAU * r * 1e-8;
    let band = ((hi * t).atan() - (lo * t).atan()) / t;
    for backend in [Backend::Dense, Backend::Sparse] {
        let n = noise(deck, backend);
        assert_eq!(n.source, "V1");
        assert_eq!(n.output, "out");
        assert_eq!(n.reference, "0");
        assert_eq!(n.input_unit, "V");
        assert_eq!(n.frequency_hz.last(), Some(&hi));
        assert_eq!(n.frequency_hz.len(), check(deck).unwrap().samples);
        assert!(n.warnings.is_empty());
        for (j, f) in n.frequency_hz.iter().enumerate() {
            let h = 1. / (1. + (t * f).powi(2)).sqrt();
            near(n.gain[j], h / 3., 1e-13);
            near(n.output_v_per_sqrt_hz[j], (KT4 * r).sqrt() * h, 1e-13);
            near(
                n.input_per_sqrt_hz[j].unwrap(),
                3. * (KT4 * r).sqrt(),
                1e-13,
            );
        }
        near(n.output_rms_v, (KT4 * r * band).sqrt(), 1e-5);
        near(
            n.input_rms.unwrap(),
            3. * (KT4 * r * (hi - lo)).sqrt(),
            1e-13,
        );
        assert_eq!(n.contributions[0].element, "R2");
        near(
            n.contributions[0].output_rms_v,
            (KT4 * r * band * 2. / 3.).sqrt(),
            1e-5,
        );
    }
}

#[test]
fn differential_observation_cancels_common_current_noise_while_zero_gain_is_undefined() {
    let deck = "bridge
V1 in 0 1
RS in tap 5k
R1 tap a 1k
R2 tap b 1k
.noise V(A,b) V1 lin 2 1 2
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let n = noise(deck, backend);
        near(n.output_rms_v, (KT4 * 2000.).sqrt(), 1e-13);
        assert_eq!(n.contributions[2].element, "RS");
        assert!(n.contributions[2].output_rms_v < 1e-23);
        assert_eq!(n.input_per_sqrt_hz, [None, None]);
        assert_eq!(n.input_rms, None);
        assert_eq!(n.warnings, ["zero_gain"]);
    }
}

#[test]
fn hierarchical_source_current_uses_transimpedance_and_preserves_names() {
    let d = "hierarchy
X1 tap cell
.subckt cell pin
IIN 0 pin DC 0
Rin pin 0 5k
.ends
.noise V(0,tap) i:x1:iin lin 1 100 100
.end";
    let n = noise(d, Backend::Auto);
    assert_eq!(n.source, "I:X1:IIN");
    assert_eq!(n.input_unit, "A");
    assert_eq!(n.contributions[0].element, "R:X1:Rin");
    near(n.gain[0], 5000., 1e-13);
    near(n.input_per_sqrt_hz[0].unwrap(), (KT4 / 5000.).sqrt(), 1e-13);
    assert_eq!(n.input_rms, Some(0.));
    assert_eq!(n.output_rms_v, 0.);
    assert_eq!(n.warnings, ["single_point"]);
}

#[test]
fn diode_white_and_flicker_integrals_use_bias_current_not_sweep_endpoint() {
    let d = "biased diode
I1 0 x DC 1m
D1 x 0 demo
.model demo D(IS=1p N=1.5 KF=1e-14 AF=2)
.dc I1 1m 4m 1m
.noise V(x) I1 lin 2 10 10k
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let n = noise(d, backend);
        let i: f64 = 1e-3;
        let rd = KT4 / (4. * Q) * 1.5 / (i + 1e-12);
        let white = 2. * Q * i * (1e4 - 10.);
        let flicker = 1e-14 * i * i * 1000_f64.ln();
        near(n.input_rms.unwrap(), (white + flicker).sqrt(), 1e-8);
        near(n.output_rms_v, rd * (white + flicker).sqrt(), 1e-8);
        near(n.gain[0], rd, 1e-8);
        assert_eq!(n.contributions[0].mechanism, "shot");
        near(n.contributions[0].output_rms_v, rd * white.sqrt(), 1e-8);
        assert_eq!(n.contributions[1].mechanism, "flicker");
        near(n.contributions[1].output_rms_v, rd * flicker.sqrt(), 1e-8);
    }
}

#[test]
fn feedback_amplifier_matches_closed_loop_voltage_and_current_noise() {
    let deck = include_str!("../examples/audio/preamp.cir");
    for backend in [Backend::Dense, Backend::Sparse] {
        let n = noise(deck, backend);
        assert_eq!(n.contributions.len(), 7);
        assert_eq!(n.frequency_hz.len(), 123);
        let white = KT4 * (2000. + 5000.) + (4e-9f64).powi(2) + (0.8e-12f64).powi(2) * (4e6 + 25e6);
        let flicker = (4e-9f64).powi(2) * 100.;
        let a: f64 = 0.5 + 1e-5;
        for (j, f) in n.frequency_hz.iter().enumerate() {
            let h = 1. / a.hypot(f / 1e7);
            near(
                n.output_v_per_sqrt_hz[j],
                h * (white + flicker / f).sqrt(),
                1e-13,
            );
        }
        let (lo, hi): (f64, f64) = (20., 22050.);
        let bw = 1e7 / a * ((hi / (a * 1e7)).atan() - (lo / (a * 1e7)).atan());
        let lf = ((hi / lo).ln() - (a.hypot(hi / 1e7) / a.hypot(lo / 1e7)).ln()) / (a * a);
        near(n.output_rms_v, (white * bw + flicker * lf).sqrt(), 1e-8);
        near(
            n.input_rms.unwrap(),
            (white * (hi - lo) + flicker * (hi / lo).ln()).sqrt(),
            1e-13,
        );
        assert!(n.warnings.is_empty());
    }
}

#[test]
fn warnings_cover_unmodeled_amplifiers_limiting_and_linear_region_mos() {
    let d = "clipped
VDD v 0 5
VIN input 0 3
A1 x input 0 v 0 op
.model op OPAMP
.noise V(x) VIN dec 2 1 10
.end";
    let n = noise(d, Backend::Auto);
    assert_eq!(
        n.warnings,
        ["opamp_noise_unspecified", "opamp_saturated", "zero_gain"]
    );
    assert_eq!(n.output_rms_v, 0.);
    let d = "linear region
VG g 0 3
V1 d 0 0.1
M1 d g 0 0 n
.model n NMOS(VTO=1)
.noise V(d) V1 dec 2 1 10
.end";
    assert_eq!(
        noise(d, Backend::Auto).warnings,
        ["mos_triode_approximation"]
    );
}

#[test]
fn large_ladder_noise_matches_thermal_noise_of_thevenin_resistance() {
    for count in [8190, 32766] {
        let mid = count / 2;
        let mut deck = "large ladder\nV1 x0 0 1\n".to_owned();
        for i in 0..count - 1 {
            writeln!(deck, "R{i} x{i} x{} 1k", i + 1).unwrap();
        }
        let last = count - 1;
        writeln!(
            deck,
            "R{last} x{last} 0 1k\n.noise V(x{mid}) V1 dec 2 20 22050\n.end"
        )
        .unwrap();
        assert_eq!(check(&deck).unwrap().matrix.unknowns, count + 2);
        let n = noise(&deck, Backend::Auto);
        assert_eq!(n.contributions.len(), count);
        near(
            n.output_rms_v,
            (KT4 * mid as f64 * 1e3 / 2. * 22030.).sqrt(),
            1e-9,
        );
        near(n.input_rms.unwrap(), 2. * n.output_rms_v, 1e-9);
    }
}

#[test]
fn bad_ports_models_axes_and_noise_studies_are_rejected_before_solving() {
    for bad in [
        "V(x) R1 lin 1 1 1",
        "V(no) V1 lin 2 1 2",
        "V(x,X) V1 lin 1 1 1",
        "V(x,missing) V1 lin 1 1 1",
        "I(x) V1 lin 1 1 1",
        "V(x) V1 dec 5 0 1",
        "V(x) V1 lin 1 1 2",
        "V(x) V1 dec 100001 1 10",
        "V(x) V1 dec 10 2 1",
        "V(x) NO lin 2 1 2",
        "V(x) V1 lin 3 1 1.0000000000000002",
    ] {
        let deck = format!("invalid\nV1 x 0 1\nR1 x 0 2k\n.noise {bad}\n.end");
        assert!(check(&deck).is_err() && solve(&deck).is_err(), "{bad}");
    }
    for bad in [
        "NMOS(KF=1p)",
        "PMOS(NLEV=3)",
        "D(KF=-1)",
        "NPN(AF=0)",
        "OPAMP(EN=0 FCORNER=10)",
        "OPAMP(IN=-1p)",
    ] {
        assert!(
            check(&format!("invalid\n.model a {bad}\nV1 x 0 1\n.op\n.end")).is_err(),
            "{bad}"
        );
    }
    let mut study: serde_json::Value =
        serde_json::from_str(include_str!("../examples/divider-study.json")).unwrap();
    study["netlist"] = include_str!("../examples/noise/rc-divider.cir").into();
    assert!(
        study::check(&study.to_string())
            .unwrap_err()
            .contains("noise")
    );
    assert!(
        study::solve(&study.to_string())
            .unwrap_err()
            .contains("noise")
    );
}

#[test]
fn changing_analysis_order_never_reuses_an_ac_rhs_or_an_untransposed_factor() {
    // Multiple simultaneous drives are valid for .ac. The .noise drive is
    // normalized independently, even when its PWL or AC amplitude is zero.
    let d = "mixed
Vref rail 0 1 AC 7
Vin x 0 0 AC 0
R1 x tap 1k
R2 tap rail 1k
E1 out 0 tap 0 -2
.ac dec 2 1 10
.noise V(out) Vin dec 2 1 10
.noise V(tap) Vref dec 2 1 10
.ac dec 2 1 10
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let report = solve_with_backend(d, backend).unwrap();
        let [
            Ac { data: a, .. },
            Noise(out),
            Noise(tap),
            Ac { data: b, .. },
        ] = &report.analyses[..]
        else {
            panic!()
        };
        assert_eq!(a.voltages_v, b.voltages_v);
        assert_eq!(a.currents_a, b.currents_a);
        near(a.voltages_v["out"][0][0], -7., 1e-13);
        near(out.gain[0], 1., 1e-13);
        near(tap.gain[0], 0.5, 1e-13);
        near(out.output_rms_v, 2. * tap.output_rms_v, 1e-13);
        near(out.input_rms.unwrap(), tap.input_rms.unwrap(), 1e-13);
    }
}

#[test]
fn nonlinear_charge_and_dependent_sources_match_forward_ac_propagation() {
    let deck = "nonreciprocal MOS
VD rail 0 3.3
VG in 0 DC 1.4 AC 1
RG in g 10k
RL rail d 10k
M1 d g 0 0 ch W=10u L=2u
.model ch NMOS(VTO=1 KP=100u TOX=10n CGSO=2n CGDO=1n CBD=20f)
E1 out 0 d g 2
.ac dec 4 1meg 1g
.noise V(out) VG dec 4 1meg 1g
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let r = solve_with_backend(deck, backend).unwrap();
        let [Ac { data, .. }, Noise(n)] = &r.analyses[..] else {
            panic!()
        };
        // Forward 1 A current injection at the physical drain for both RL
        // (supply is AC ground) and M1. RG is in series with the input.
        let injection = deck
            .replace("AC 1\n", "AC 0\nItest 0 d AC 1\n")
            .replace(".noise V(out) VG dec 4 1meg 1g\n", "");
        let trial = solve_with_backend(&injection, backend).unwrap();
        let [Ac { data: drain, .. }] = &trial.analyses[..] else {
            panic!()
        };
        for (i, &[x, y]) in data.voltages_v["out"].iter().enumerate() {
            let h = x.hypot(y);
            let [u, v] = drain.voltages_v["out"][i];
            let psd = KT4 * (1e4 * h * h + u.hypot(v).powi(2) * (1e-4 + 2. / 3. * 200e-6));
            near(n.gain[i], h, 1e-12);
            near(n.output_v_per_sqrt_hz[i], psd.sqrt(), 1e-12);
        }
    }
}

#[test]
fn noiseless_capacitive_divider_uses_ac_return_and_floating_or_excess_work_fails() {
    let d = "cap divider\nV1 a 0 1\nC1 a out 1p\nC2 out 0 1p\n.noise V(out) V1 lin 2 1 100\n.end";
    let n = noise(d, Backend::Auto);
    assert!(n.contributions.is_empty());
    assert_eq!(n.output_v_per_sqrt_hz, [0., 0.]);
    near(n.gain[0], 0.5, 1e-13);
    let floating = d.replace("C2 out 0 1p", "R1 w z 1k");
    assert!(solve(&floating).unwrap_err().contains("floating"));
    let excessive = d.replace("lin 2 1 100", "lin 100001 1 100");
    assert!(check(&excessive).is_err() && solve(&excessive).is_err());
}

#[test]
fn mos_flicker_levels_obey_their_distinct_geometry_and_frequency_laws() {
    // All three fixtures have saturated channels, |Id| = 250 µA and
    // |gm| = 500 µS. Gate bias is ideal and the load is 10 kΩ.
    let cox = 3.9 * 8.854_187_812_8e-12 / 10e-9;
    let area = 10e-6 * 2e-6;
    let gm = 500e-6f64;
    let channel = KT4 * (2. / 3.) * gm;
    let white_psd = channel + KT4 / 1e4;
    let integral = |exponent: f64| {
        if exponent == 1. {
            1e5f64.ln()
        } else {
            (1e5f64.powf(1. - exponent) - 1.) / (1. - exponent)
        }
    };
    for (deck, k, exponent) in [
        (
            include_str!("../examples/noise/mos-nlev0.cir"),
            7e-31 * 250e-6f64.powf(1.1) / (cox * 4e-12),
            1.,
        ),
        (
            include_str!("../examples/noise/pmos-nlev1.cir"),
            3e-30 * 250e-6f64.powf(1.1) / (cox * area),
            1.,
        ),
        (
            include_str!("../examples/noise/mos.cir"),
            6e-27 * gm * gm / (cox * area),
            1.2,
        ),
    ] {
        let n = noise(deck, Backend::Auto);
        let flicker = n
            .contributions
            .iter()
            .find(|s| s.mechanism == "flicker")
            .unwrap();
        near(
            flicker.output_rms_v,
            1e4 * (integral(exponent) * k).sqrt(),
            2e-10,
        );
        for (j, f) in n.frequency_hz.iter().enumerate() {
            // The signal includes the saturated drain charge derivative
            // (-4/15 Cox WL), even with all overlap parameters omitted.
            let y = gm.hypot(TAU * f * (4. / 15.) * cox * area);
            near(n.gain[j], 1e4 * y, 2e-13);
            near(
                n.input_per_sqrt_hz[j].unwrap(),
                (white_psd + k / f.powf(exponent)).sqrt() / y,
                2e-13,
            );
        }
    }
}

#[test]
fn bipolar_collector_and_base_injections_match_forward_ac_on_each_pin() {
    let d = include_str!("../examples/noise/bjt.cir");
    let deck = d.replace(
        ".noise V(out) VIN dec 20 1 100k",
        ".op\n.noise V(out) VIN lin 2 1 100k",
    );
    let r = solve(&deck).unwrap();
    let [Op { data }, Noise(n)] = &r.analyses[..] else {
        panic!()
    };
    let ic = data.currents_a["Q1"][0];
    let ib = data.currents_a["RB"][0];
    for (pin, kind, integrated) in [
        ("out", "collector_shot", 2. * Q * ic * 99999.),
        ("base", "base_shot", 2. * Q * ib * 99999.),
        ("base", "flicker", 1e-15 * ib.powf(1.1) * 1e5f64.ln()),
    ] {
        let test = d.replace("AC 1", "AC 0").replace(
            ".noise V(out) VIN dec 20 1 100k",
            &format!("Itest {pin} emitter AC 1\n.ac lin 1 1 1"),
        );
        let trial = solve(&test).unwrap();
        let [Ac { data, .. }] = &trial.analyses[..] else {
            panic!()
        };
        let z = data.voltages_v["out"][0][0].abs();
        let source = n
            .contributions
            .iter()
            .find(|s| s.mechanism == kind)
            .unwrap();
        near(source.output_rms_v, z * integrated.sqrt(), 1e-8);
    }
}
