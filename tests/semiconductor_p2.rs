//! Analytical checks for continuous MOS inversion, recovery and bipolar roll-off.
use circuitcraft::{AnalysisResult::*, Backend, check, solve, solve_with_backend, trace};
use serde_json::json;
use std::f64::consts::TAU;

const VT: f64 = 300.15 * 1.380649e-23 / 1.602176634e-19;
const BACKENDS: [Backend; 2] = [Backend::Dense, Backend::Sparse];

fn near(y: f64, expected: f64, rel: f64, abs: f64) {
    assert!(
        (y - expected).abs() <= expected.abs() * rel + abs,
        "{y:e} vs {expected:e}"
    );
}

#[test]
fn weak_inversion_swing_tracks_thermal_voltage_and_its_ac_tangent() {
    for (kind, sign) in [("NMOS", 1.), ("PMOS", -1.)] {
        for temp in [-20., 27., 85.] {
            let vt = VT * (temp + 273.15) / 300.15;
            let swing = 1.5 * vt * 10_f64.ln();
            let mut values = Vec::new();
            for gate in [0., swing] {
                let deck = format!(
                    "swing\nVG g 0 {} AC 1\nVD d 0 {}\nM1 d g 0 0 nf\n.model nf {kind}(VTO={sign} KP=1m NFACTOR=1.5)\n.temp {temp}\n.op\n.ac lin 1 1k 1k\n.end",
                    gate * sign,
                    sign
                );
                let r = solve(&deck).unwrap();
                let [Op { data }, Ac { data: ac, .. }] = &r.analyses[..] else {
                    panic!()
                };
                let id = sign * data.currents_a["M1"][0];
                let gm = ac.currents_a["M1"][0][0];
                assert!(id > 0.);
                near(gm / id, 1. / (1.5 * vt), 6e-5, 0.);
                values.push(id);
            }
            near(values[1] / values[0], 10., 6e-5, 0.);
        }
    }
}

#[test]
fn continuous_channel_reversal_and_near_zero_bias_keep_their_derivatives() {
    let probe = |ov: f64, v: f64| {
        let deck = format!(
            "source drain\nVG g 0 {} AC 1\nVD d 0 {v} AC .25\nM1 d g 0 0 nf\n.model nf NMOS(VTO=.6 KP=1m LAMBDA=.05 NFACTOR=1.5)\n.op\n.ac lin 1 1k 1k\n.end",
            ov + 0.6
        );
        let r = solve(&deck).unwrap();
        let [Op { data }, Ac { data: ac, .. }] = &r.analyses[..] else {
            panic!()
        };
        (data.currents_a["M1"][0], ac.currents_a["M1"][0][0])
    };
    for v in [-0.5, -0.01, 0., 0.01, 0.5] {
        for ov in [-0.3, 0., 0.3] {
            let (i, g) = probe(ov, v);
            // Swap the two bulk-referenced pinch-off potentials.
            near(-probe(ov - 1.5 * v, -v).0, i, 2e-12, 1e-24);
            let h = 1e-6;
            let slope = (probe(ov + h, v + 0.25 * h).0 - probe(ov - h, v - 0.25 * h).0) / (2. * h);
            near(slope, g, 2e-7, 1e-13);
        }
    }
    let gds = probe(0.3, 0.).1 * 4.;
    near(probe(0.3, 1e-18).0 / 1e-18, gds, 1e-12, 0.);
}

#[test]
fn weak_charge_is_dynamic_and_obeys_terminal_kcl() {
    let deck = "charge
VG g 0 .42 AC 1 PWL(0 .42 10n .48 20n .42)
VD d 0 .8
VS s 0 0
M1 d g s s nf W=10u L=2u
.model nf NMOS(VTO=.6 KP=100u NFACTOR=1.5 TOX=10n)
.ac lin 1 1meg 1meg
.tran 100p 20n
.end";
    let r = solve(deck).unwrap();
    let [Ac { data: ac, .. }, Tran { data, .. }] = &r.analyses[..] else {
        panic!()
    };
    let c = -ac.currents_a["VG"][0][1] / (1e6 * TAU);
    assert!(c > 0.);
    let u = (0.42 - 0.6) / (3. * VT);
    let slope = 1. / (1. + (-u).exp());
    let oxide = 3.9 * 8.854_187_812_8e-12 * 10e-6 * 2e-6 / 10e-9;
    near(
        c,
        2. * oxide / 3. * (slope * slope + u.exp().ln_1p() * slope * (1. - slope)),
        1e-8,
        0.,
    );
    let mut q = 0.;
    for i in 1..=200 {
        let branch = |name: &str| data.currents_a[name][i];
        near(branch("VG") + branch("VD") + branch("VS"), 0., 0., 1e-16);
        near(branch("M1"), -branch("VD"), 1e-8, 1e-16);
        q += branch("VG") * 1e-10;
    }
    // Incoming endpoint samples at the two PWL corners have O(h) error.
    near(q, 0., 0., 2e-18);
    assert!(data.currents_a["VG"][50] < 0. && data.currents_a["VG"][150] > 0.);
}

#[test]
fn body_diode_matches_oriented_discrete_diode_on_both_integrators() {
    for (kind, s) in [("NMOS", 1.), ("PMOS", -1.)] {
        let (a, b) = if s > 0. { ("0", "ref") } else { ("ref", "0") };
        let net = format!(
            "diode pair
Vin in 0 PWL(0 {} 20n {} 24n {} 60n {})
R1 in out 100
R2 in ref 100
M1 out 0 0 0 nf
D1 {a} {b} d
.model nf {kind}(VTO={} IS=2p N=1.2 TT=8n CBD=5p PB=.8 MJ=.4)
.model d D(IS=2p N=1.2 TT=8n CJO=5p VJ=.8 M=.4)
.tran 200p 60n
.end",
            -s,
            -s,
            s,
            s,
            2. * s
        );
        for method in ["tr_bdf2", "gear"] {
            let mut req = json!({"netlist":net,"voltages":["out","ref"],"currents":["M1","D1"],"integration":method});
            if method == "gear" {
                req["gear_control"] = json!({
                    "relative_tolerance":1e-5,
                    "windows":[{"start_s":20e-9,"end_s":25e-9,"max_step_s":2e-12}]
                });
            }
            for backend in BACKENDS {
                let r = trace::solve_with_backend(&req.to_string(), backend).unwrap();
                let v = &r.traces.voltages_v;
                let i = &r.traces.currents_a;
                for k in 0..r.time_s.len() {
                    near(v["out"][k], v["ref"][k], 1e-7, 1e-10);
                    near(i["M1"][k], -s * i["D1"][k], 1e-6, 1e-11);
                }
                let k = r
                    .time_s
                    .iter()
                    .position(|t| (t - 24e-9).abs() < 1e-15)
                    .unwrap();
                near(s * i["M1"][k], 0.008693, 0.01, 0.);
                assert!(s * i["M1"][0] < -0.003);
            }
        }
    }
}

#[test]
fn gummel_poon_high_injection_adjusts_transport_and_base_storage() {
    for backend in BACKENDS {
        for (kind, s) in [("NPN", 1.), ("PNP", -1.)] {
            for (be, bc) in [(0.8, -0.1), (-0.05, 0.76), (0.8, 0.77)] {
                let deck = format!(
                    "simultaneous junctions
Vc c 0 {} AC .6
Vb b 0 {} AC 1
Q1 c b 0 np
.model np {kind}(IS=1f BF=120 BR=4 IKF=10m IKR=5m TF=1.5n TR=4n)
.op
.ac lin 1 1meg 1meg
.end",
                    (be - bc) * s,
                    be * s
                );
                let report = solve_with_backend(&deck, backend).unwrap();
                let [Op { data }, Ac { data: ac, .. }] = &report.analyses[..] else {
                    panic!()
                };
                let calc = |offset: f64| {
                    let f = 1e-15 * ((be + offset) / VT).exp_m1();
                    let r = 1e-15 * ((bc + 0.4 * offset) / VT).exp_m1();
                    let qb = 0.5 + (0.25 + f / 0.01 + r / 0.005).sqrt();
                    [
                        (f - r) / qb - r / 4.,
                        f / 120. + r / 4.,
                        -4e-9 * r,
                        1.5e-9 * f / qb + 4e-9 * r,
                    ]
                };
                let h = 1e-6;
                for (i, (name, pol)) in [("Q1", 1.), ("Vb", -1.)].into_iter().enumerate() {
                    let diff = |j: usize| (calc(h)[j] - calc(-h)[j]) / (2. * h);
                    near(
                        data.currents_a[name][0],
                        pol * s * calc(0.)[i],
                        1e-10,
                        1e-16,
                    );
                    near(ac.currents_a[name][0][0], pol * diff(i), 1e-7, 1e-14);
                    near(
                        ac.currents_a[name][0][1],
                        pol * TAU * 1e6 * diff(i + 2),
                        1e-7,
                        1e-14,
                    );
                }
            }
        }
    }
}

#[test]
fn invalid_and_duplicate_parameters_cannot_disable_physics_silently() {
    for (device, model) in [
        ("M1 n g 0 0 nf", "NMOS(NFACTOR=.9)"),
        ("M1 n g 0 0 nf", "PMOS(NFACTOR=11)"),
        ("M1 n g 0 0 nf", "NMOS(TT=1n)"),
        ("M1 n g 0 0 nf", "NMOS(N=0)"),
        ("Q1 n g 0 nf", "NPN(IKF=-1)"),
        ("Q1 n g 0 nf", "PNP(IKR=1p ikr=2p)"),
    ] {
        assert!(
            check(&format!(
                "invalid\nVd n 0 .7\nVg g 0 .5\n{device}\n.model nf {model}\n.op\n.end"
            ))
            .is_err()
        );
    }
}

#[test]
fn weak_noise_law_is_flagged_and_legacy_cards_keep_the_original_bias() {
    let r = solve(
        "weak noise
VG g 0 .45 AC 1
VD supply 0 1
RD supply out 100k
M1 out g 0 0 nf
.model nf NMOS(VTO=.6 NFACTOR=1.5 KP=500u)
.noise V(out) VG dec 4 1 1k
.end",
    )
    .unwrap();
    let [Noise(noise)] = &r.analyses[..] else {
        panic!()
    };
    assert_eq!(noise.warnings, ["mos_weak_inversion_noise_approximation"]);
    let legacy = "legacy
VG g 0 .45
VD d 0 1
VB b 0 .78
M1 d g 0 0 nf
Q1 d b 0 np
.model nf NMOS(VTO=.6 KP=500u IS=1p)
.model np NPN(IS=1f BF=120 TF=1n)
.temp 65
.op
.end";
    let explicit = legacy
        .replace("IS=1p", "IS=1p TT=0 N=1")
        .replace("BF=120", "BF=120 IKF=0 IKR=0");
    let currents = |deck: &str| {
        let Op { data } = solve(deck).unwrap().analyses.remove(0) else {
            panic!()
        };
        data.currents_a
    };
    assert_eq!(currents(legacy), currents(&explicit));
}

#[test]
fn body_diffusion_uses_temperature_and_effective_drain_area() {
    for temp in [-20., 85.] {
        let deck = format!(
            "area model
VD d 0 -.55 AC 1
Vref ref 0 -.55 AC 1
M1 d 0 0 0 nf AS=300p AD=400p
D1 0 ref d
.model nf NMOS(VTO=2 JS=5m N=1.2 TT=8n)
.model d D(IS=2p N=1.2 TT=8n)
.temp {temp}
.op
.ac lin 1 1meg 1meg
.end"
        );
        let r = solve(&deck).unwrap();
        let [Op { data }, Ac { data: ac, .. }] = &r.analyses[..] else {
            panic!()
        };
        near(
            data.currents_a["M1"][0],
            -data.currents_a["D1"][0],
            1e-12,
            0.,
        );
        for part in 0..=1 {
            near(
                ac.currents_a["M1"][0][part],
                -ac.currents_a["D1"][0][part],
                1e-12,
                0.,
            );
        }
        near(
            ac.currents_a["M1"][0][1] / ac.currents_a["M1"][0][0],
            8e-9 * TAU * 1e6,
            1e-12,
            0.,
        );
    }
}

#[test]
fn exponential_charge_tails_do_not_stall_an_independent_inductor_at_a_corner() {
    let r = solve(
        "Independent power stage
VG g 0 PWL(0 -8 1n -8 2n -7 3n -7)
VD d 0 1
M1 d g 0 0 nf W=10u L=2u
.model nf NMOS(VTO=.6 KP=100u NFACTOR=1.5 TOX=10n)
Q1 d g 0 np
.model np NPN(IS=1f IKF=10m TF=1n)
VIN in 0 1
L1 in out 1u
RL out 0 1
.tran 200p 3n
.end",
    )
    .unwrap();
    let [Tran { data, .. }] = &r.analyses[..] else {
        panic!()
    };
    near(*data.voltages_v["out"].last().unwrap(), 1., 1e-10, 0.);
    assert!(data.currents_a["M1"].last().unwrap() > &0.);
}
