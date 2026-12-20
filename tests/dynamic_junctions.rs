use circuitcraft::{AnalysisResult::*, solve};
use std::f64::consts::{SQRT_2, TAU};

const VT: f64 = 300.15 * 1.380649e-23 / 1.602176634e-19;

fn near(actual: f64, expected: f64, tolerance: f64) {
    assert!(
        (actual - expected).abs() <= tolerance,
        "{actual} vs {expected}, tolerance {tolerance}"
    );
}

#[test]
fn diode_ac_tracks_bias_at_and_beyond_the_depletion_knee() {
    for v in [-0.8, 0., 0.4, 0.6] {
        let r = solve(&format!(
            "diode admittance
VIN a 0 {v} AC 1
D1 a 0 d
.model d D(IS=2p N=1.4 CJO=3p VJ=0.8 M=0.5 FC=0.5 TT=6n)
.op
.ac dec 4 100k 1g
.end"
        ))
        .unwrap();
        let [Op { data: op }, Ac { data, frequency_hz }] = &r.analyses[..] else {
            panic!()
        };
        let g = 2e-12 * (v / (1.4 * VT)).exp() / (1.4 * VT);
        near(op.currents_a["D1"][0], g * 1.4 * VT - 2e-12, 1e-15);
        let c = if v <= 0.4 {
            3e-12 / (1. - v / 0.8).sqrt()
        } else {
            3e-12 * SQRT_2 * (1. + 1.25 * (v - 0.4))
        };
        for (i, &f) in frequency_hz.iter().enumerate() {
            let [re, im] = data.currents_a["D1"][i];
            near(re, g, 1e-14);
            near(im, TAU * f * (c + 6e-9 * g), 1e-13);
            near(data.currents_a["VIN"][i][1], -im, 1e-13);
        }
    }
}

#[test]
fn stiff_voltage_drive_resolves_diffusion_current_even_with_one_output_interval() {
    // Both time-step trials have exactly the same ideal source voltage.
    // The terminal current at the end of the ramp must still resolve dQ/dt.
    let r = solve(
        "voltage driven
V1 a 0 PWL(0 0 1n 0.7)
D1 a 0 d
.model d D(IS=1f TT=1n CJO=1p M=0.5 VJ=0.8)
.tran 1n 1n
.end",
    )
    .unwrap();
    let [Tran { data, .. }] = &r.analyses[..] else {
        panic!()
    };
    let conduction = 1e-15 * (0.7 / VT).exp_m1();
    let depletion = SQRT_2 * 1e-12 * (1. + 0.3 / 0.8);
    let diffusion = 1e-9 * (conduction + 1e-15) / VT;
    let ideal = conduction + 0.7e9 * (depletion + diffusion);
    near(data.currents_a["D1"][1], ideal, 1e-5 * ideal);
    near(data.currents_a["V1"][1], -ideal, 1e-5 * ideal);
}

#[test]
fn sparse_lc_step_sees_storage_in_the_drain_junction() {
    // The only storage across the inductor output is a constant 1 fF
    // depletion capacitance. An ideal step gives V(t) = Vin (1 - cos wt).
    // A single damped trial would spuriously settle at Vin instead of 2 Vin.
    let t = 201. * std::f64::consts::PI * (10e-6_f64 * 1e-15).sqrt();
    let r = solve(&format!(
        "LC
Vs x 0 DC 0 PWL(0 1u 200n 1u)
L1 x y 10u
M1 y 0 0 0 m
.model m NMOS(VTO=3 CBD=1f MJ=0)
.tran {t} {t}
.end"
    ))
    .unwrap();
    let [Tran { data, .. }] = &r.analyses[..] else {
        panic!()
    };
    near(data.voltages_v["y"][1], 2e-6, 3e-8);
}

#[test]
fn constant_reverse_current_integrates_charge_instead_of_endpoint_capacitance() {
    // A 1 uA current extracts 1 pC/us. Leakage is below 1e-24 A.
    // With M = 1/2, Q = 2 C0 Vj (1 - sqrt(1 - V / Vj)).
    let r = solve(
        "depletion charge
I1 a 0 DC 0 PWL(0 1u 6u 1u)
D1 a 0 d
.model d D(IS=1e-24 CJO=2p VJ=0.8 M=0.5)
.tran 1u 6u
.end",
    )
    .unwrap();
    let [Tran { time_s, data }] = &r.analyses[..] else {
        panic!()
    };
    for (i, t) in time_s.iter().enumerate().skip(1) {
        let v = 0.8 * (1. - (1. + t * 1e-6 / 3.2e-12).powi(2));
        near(data.voltages_v["a"][i], v, 1e-9);
        near(data.currents_a["D1"][i], -1e-6, 1e-14);
    }
}

#[test]
fn saturation_transit_terms_follow_transport_currents_on_each_physical_junction() {
    for (model, sign) in [("NPN", 1.), ("PNP", -1.)] {
        let r = solve(&format!(
            "saturation admittance
VB b 0 {} AC 1.8
VC c 0 {} AC 0.3
VE e 0 0 AC 0.2
Q1 c b e q
.model q {model}(IS=1f BF=90 BR=3 NF=1.05 NR=1.08 CJE=4p VJE=0.8 MJE=0.5 CJC=2p VJC=0.7 MJC=0.25 FC=0.5 TF=2n TR=9n)
.ac lin 1 100meg 100meg
.end",
            0.65 * sign, 0.06 * sign
        ))
        .unwrap();
        let [Ac { data, .. }] = &r.analyses[..] else {
            panic!()
        };
        let transport = |v: f64, n: f64| 1e-15 * (v / (n * VT)).exp() / (n * VT);
        let gf = transport(0.65, 1.05);
        let gr = transport(0.59, 1.08);
        let cbe = 4e-12 * SQRT_2 * (1. + 0.25 / 0.8) + 2e-9 * gf;
        let cbc = 2e-12 * 2f64.powf(0.25) * (1. + 0.5 * 0.24 / 0.7) + 9e-9 * gr;
        let be = TAU * 1e8 * cbe * 1.6;
        let bc = TAU * 1e8 * cbc * 1.5;
        for (name, im) in [("VC", bc), ("VE", be), ("VB", -be - bc), ("Q1", -bc)] {
            near(data.currents_a[name][0][1], im, 1e-13);
        }
        near(data.currents_a["Q1"][0][0], 1.6 * gf - 2. * gr, 1e-13);
    }
}

#[test]
fn mos_bulk_drain_depletion_keeps_the_physical_drain_on_channel_reversal() {
    for (model, sign) in [("NMOS", 1.), ("PMOS", -1.)] {
        for (vbd, cap) in [(-2.4, 1e-12), (0.6, 2.5e-12 * SQRT_2)] {
            // Gate threshold holds both channels off. Device 1 uses CBD,
            // device 2 has identical junction area capacitance from CJ * AD.
            let r = solve(&format!(
                "drain junctions
VD d 0 {} AC 1.25
VS s 0 0 AC 0.25
M1 d s s s m1
M2 d s s s m2 AD=100p
.model m1 {model}(VTO={} CBD=2p PB=0.8 MJ=0.5 FC=0.5)
.model m2 {model}(VTO={} CJ=0.02 PB=0.8 MJ=0.5 FC=0.5)
.ac lin 1 10meg 10meg
.end",
                -sign * vbd,
                sign * 3.,
                sign * 3.
            ))
            .unwrap();
            let [Ac { data, .. }] = &r.analyses[..] else {
                panic!()
            };
            let im = TAU * 1e7 * cap;
            for (name, i) in [("M1", im), ("M2", im), ("VS", 2. * im), ("VD", -2. * im)] {
                let [re, actual] = data.currents_a[name][0];
                near(re, 0., 1e-15);
                near(actual, i, 1e-15);
            }
        }
    }
}

#[test]
fn diode_retains_charge_after_drive_reverses() {
    let deck = include_str!("../examples/diode-recovery.cir");
    let recovery = |deck: &str| {
        let r = solve(deck).unwrap();
        let Tran { data, time_s } = &r.analyses[2] else {
            panic!()
        };
        // At 24 ns the drive has already reached -1 V.
        near(time_s[120], 24e-9, 1e-20);
        for (i, &id) in data.currents_a["D1"].iter().enumerate() {
            near(id, data.currents_a["R1"][i], 1e-11);
        }
        data.voltages_v["out"][120]
    };
    assert!(recovery(deck) > 0.45);
    assert!(recovery(&deck.replace("TT=8n", "TT=0")) < 0.);
}

#[test]
fn reverse_transit_delays_turn_off_and_mirrors_for_pnp() {
    let deck = include_str!("../examples/bjt-switch.cir");
    let npn = solve(deck).unwrap();
    let pnp = solve(
        &deck
            .replace("NPN", "PNP")
            .replace("VD supply 0", "VD 0 supply")
            .replace("VIN input 0", "VIN 0 input"),
    )
    .unwrap();
    let short = solve(&deck.replace("TR=5n", "TR=0")).unwrap();
    let (Tran { data: n, time_s }, Tran { data: p, .. }, Tran { data: fast, .. }) =
        (&npn.analyses[2], &pnp.analyses[2], &short.analyses[2])
    else {
        panic!()
    };
    near(time_s[240], 120e-9, 1e-20);
    assert!(n.voltages_v["out"][240] < 0.5 && fast.voltages_v["out"][240] > 0.8);
    for (i, &ic) in n.currents_a["Q1"].iter().enumerate() {
        near(ic, n.currents_a["RC"][i], 1e-11);
        near(ic, -p.currents_a["Q1"][i], 1e-11);
        near(n.voltages_v["out"][i], -p.voltages_v["out"][i], 1e-8);
    }
}
