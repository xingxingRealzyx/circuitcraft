//! The public MOS current enters the physical drain. The polarity of the
//! body diode therefore changes for PMOS but never follows channel reversal.
use circuitcraft::{AnalysisResult::*, Backend, check, solve_with_backend};
use std::f64::consts::TAU;

const VT: f64 = 300.15 * 1.380649e-23 / 1.602176634e-19;
const TYPES: [(&str, f64); 2] = [("NMOS", 1.), ("PMOS", -1.)];
const BACKENDS: [Backend; 2] = [Backend::Dense, Backend::Sparse];

fn near(a: f64, b: f64, abs: f64) {
    assert!((a - b).abs() <= abs + b.abs() * 1e-9, "{a} vs {b}");
}

#[test]
fn bias_sweep_and_complex_admittance_include_both_body_terminals() {
    for (kind, sign) in TYPES {
        // Strictly cut off in both directions, including the reversed channel.
        let deck = format!(
            "physical pins
VS s 0 0.3 AC 0.6
VD d 0 {} AC 0.1
M1 d s s s f
.model f {kind}(VTO={} IS=2p CBD=3p PB=0.8 MJ=0.5 FC=0.5)
.op
.dc VD -0.2 0.8 0.025
.ac dec 2 100k 100meg
.end",
            0.3 - sign * 0.5,
            2. * sign
        );
        for backend in BACKENDS {
            let r = solve_with_backend(&deck, backend).unwrap();
            let [
                Op { data },
                Dc {
                    data: dc, values, ..
                },
                Ac {
                    data: ac,
                    frequency_hz,
                },
            ] = &r.analyses[..]
            else {
                panic!()
            };
            let current = |vf: f64| -sign * 2e-12 * (vf / VT).exp_m1();
            near(data.currents_a["M1"][0], current(0.5), 1e-17);
            for (k, &v) in values.iter().enumerate() {
                let id = current(sign * (0.3 - v));
                for (pin, expected) in [("M1", id), ("VS", id), ("VD", -id)] {
                    near(dc.currents_a[pin][k], expected, 1e-19);
                }
            }
            let g = 2e-12 * (0.5 / VT).exp() / VT;
            let c = 3e-12 * 2f64.sqrt() * (1. + 1.25 * 0.1);
            for (k, &f) in frequency_hz.iter().enumerate() {
                for (pin, vds) in [("M1", -0.5), ("VS", -0.5), ("VD", 0.5)] {
                    let [re, im] = ac.currents_a[pin][k];
                    near(re, g * vds, 1e-15);
                    near(im, TAU * f * c * vds, 1e-15);
                }
            }
        }
    }
}

#[test]
fn reversed_channel_and_body_contribute_separate_tangents() {
    for (kind, sign) in TYPES {
        // Reverse triode at |Vds|=0.5 V and |Vgs|=1.2 V. The AC gate
        // drive is independent of the AC drain drive.
        let deck = format!(
            "reverse
VG g 0 {} AC 0.3
VD d 0 {} AC 0.5
M1 d g 0 0 f
.model f {kind}(VTO={sign} KP=1m IS=2p)
.op
.ac lin 1 10k 10k
.end",
            1.2 * sign,
            -0.5 * sign
        );
        for backend in BACKENDS {
            let r = solve_with_backend(&deck, backend).unwrap();
            let [Op { data }, Ac { data: ac, .. }] = &r.analyses[..] else {
                panic!()
            };
            let id = -sign * (1e-3 * 0.5 * (0.2 + 0.25) + 2e-12 * (0.5 / VT).exp_m1());
            near(data.currents_a["M1"][0], id, 1e-16);
            let g = 2e-12 * (0.5 / VT).exp() / VT;
            let ac_id = 0.5 * (0.7e-3 + g) - 0.3 * 0.5e-3;
            near(ac.currents_a["M1"][0][0], ac_id, 1e-16);
            near(ac.currents_a["VD"][0][0], -ac_id, 1e-16);
        }
    }
}

#[test]
fn area_precedence_and_legacy_channel_only_default() {
    let deck = "area
VD d 0 -0.5
M1 d 0 0 0 a
M2 d 0 0 0 a AD=4p
M3 d 0 0 0 a AD=4p AS=2p
M4 d 0 0 0 a AD=3p AS=9p
M5 d 0 0 0 b AD=4p AS=2p
M6 d 0 0 0 c AD=4p AS=0
M7 d 0 0 0 zero
.model a NMOS(VTO=2 IS=1f JS=0.5)
.model b NMOS(VTO=2)
.model c NMOS(VTO=2 JS=0.5)
.model zero NMOS(VTO=2 IS=0)
.op
.end";
    for backend in BACKENDS {
        let r = solve_with_backend(deck, backend).unwrap();
        let [Op { data }] = &r.analyses[..] else {
            panic!()
        };
        for (k, is) in [1e-15, 1e-15, 2e-12, 1.5e-12, 0., 1e-14, 0.]
            .into_iter()
            .enumerate()
        {
            near(
                data.currents_a[&format!("M{}", k + 1)][0],
                -is * (0.5 / VT).exp_m1(),
                1e-19,
            );
        }
    }
}

#[test]
fn clamp_converges_from_a_current_bias_even_with_an_initially_off_mos() {
    // M2 forces the first step to use a temporary channel shunt. If that
    // step bypasses PN limiting it can put nearly 1 kV across M1.
    for (kind, sign) in TYPES {
        let deck = format!(
            "current bias
I1 d 0 {sign}m
M1 d 0 0 0 clamp
.model clamp {kind}(VTO={sign} IS=1e-14)
Vg g 0 3
M2 x g 0 0 ch
.model ch NMOS(VTO=1)
.op
.end"
        );
        for backend in BACKENDS {
            let result = solve_with_backend(&deck, backend).unwrap();
            let [Op { data }] = &result.analyses[..] else {
                panic!()
            };
            near(
                data.voltages_v["d"][0],
                -sign * VT * (1e-3_f64 / 1e-14).ln_1p(),
                1e-13,
            );
            near(data.currents_a["M1"][0], -sign * 1e-3, 1e-13);
        }
    }
}

#[test]
fn displacement_current_adds_to_the_diode_on_a_ramp() {
    for (kind, sign) in TYPES {
        let deck = format!(
            "ramp
VD d 0 PWL(0 0 50n {} 100n 0)
M1 d 0 0 0 f
.model f {kind}(VTO={sign} IS=2p CBD=3p MJ=0)
.tran 5n 100n
.end",
            -0.5 * sign
        );
        for backend in BACKENDS {
            let result = solve_with_backend(&deck, backend).unwrap();
            let [Tran { data, time_s }] = &result.analyses[..] else {
                panic!()
            };
            for (k, &t) in time_s.iter().enumerate().skip(1) {
                let rising = k <= 10;
                let vf = 1e7 * if rising { t } else { 100e-9 - t };
                let body = 2e-12 * (vf / VT).exp_m1();
                let displacement = if rising { 3e-5 } else { -3e-5 };
                let id = -sign * (body + displacement);
                near(data.currents_a["M1"][k], id, 1e-11);
                near(data.currents_a["VD"][k], -id, 1e-11);
            }
        }
    }
}

#[test]
fn model_geometry_must_remain_physical_and_finite() {
    for (params, geometry) in [
        ("IS=-1p", ""),
        ("JS=-1p", ""),
        ("JS=1m", "AS=-2p"),
        ("IS=0 is=1p", ""),
        ("JS=1m", "as=1p AS=2p"),
        ("JS=1e300", "AD=1e40 AS=1"),
        ("JS=1e-300", "AD=1e-40 AS=1"),
    ] {
        let net =
            format!("range\nVD d 0 1\nM1 d 0 0 0 f {geometry}\n.model f PMOS({params})\n.op\n.end");
        assert!(check(&net).is_err(), "{net}");
    }
    // Zero IS is a MOS-specific opt-out, not a relaxation of other models.
    for kind in ["D", "NPN", "PNP"] {
        assert!(
            check(&format!(
                "nonmos\n.model x {kind}(IS=0)\nR1 a 0 1k\n.op\n.end"
            ))
            .is_err()
        );
    }
}

#[test]
fn noise_transfer_uses_the_clamp_conductance_but_channel_noise_uses_only_the_channel() {
    // The cut-off channel has no thermal or 1/f source, even with a large
    // forward body current. The resistor noise is attenuated by the junction.
    let net = "clamp impedance
VIN in 0 -1 AC 1
R1 in out 100
M1 out 0 0 0 nf W=10u L=2u
.model nf NMOS(VTO=2 IS=2p TOX=10n KF=1e-30 NLEV=1)
.op
.noise V(out) VIN lin 2 1 1k
.end";
    for backend in BACKENDS {
        let result = solve_with_backend(net, backend).unwrap();
        let [Op { data }, Noise(n)] = &result.analyses[..] else {
            panic!()
        };
        let g = (2e-12 - data.currents_a["M1"][0]) / VT;
        let gain = 1. / (1. + 100. * g);
        assert_eq!(n.contributions.len(), 1);
        assert_eq!(n.contributions[0].element, "R1");
        near(n.gain[0], gain, 1e-13);
        near(
            n.output_v_per_sqrt_hz[0],
            gain * (4. * 1.380649e-23_f64 * 300.15 * 100.).sqrt(),
            1e-20,
        );
    }
}
