use circuitcraft::{AnalysisResult::*, Backend, check, check_with_backend, solve};
use num_complex::Complex64 as C;
use std::f64::consts::TAU;

fn near(a: f64, b: f64, tol: f64) {
    assert!((a - b).abs() < tol, "{a} vs {b}, tolerance {tol}");
}

#[test]
fn charges_follow_physical_pins_and_geometry_in_both_channel_directions() {
    // Hold the channel off with a large threshold. Both physical source and
    // drain move in AC. A channel reversal must not exchange the overlaps.
    for (model, threshold) in [("NMOS", 10), ("PMOS", -10)] {
        for drain in [-1, 1] {
            let deck = format!(
                "capacitance
VD d 0 {drain} AC 2
VS s 0 0 AC 0.5
VG g 0 0 AC 1
M1 d g s s f W=10u L=2u
.model f {model}(VTO={threshold} cGsO=2n CGDO=1n CGBO=0.5n)
.op
.dc VG 0 1 0.5
.ac lin 2 1meg 2meg
.end"
            );
            let report = solve(&deck).unwrap();
            let [
                Op { data: op },
                Dc { data: dc, .. },
                Ac {
                    frequency_hz,
                    data: ac,
                },
            ] = &report.analyses[..]
            else {
                panic!()
            };
            assert_eq!(op.currents_a["M1"], [0.]);
            assert_eq!(dc.currents_a["VG"], [0.; 3]);
            for (k, f) in frequency_hz.iter().enumerate() {
                let id = TAU * f * 10e-15 * (2. - 1.);
                let is = TAU * f * 21e-15 * (0.5 - 1.);
                for (name, expected) in [("M1", id), ("VD", -id), ("VS", -is), ("VG", id + is)] {
                    let [re, im] = ac.currents_a[name][k];
                    near(re, 0., 1e-18);
                    near(im, expected, 1e-18);
                }
            }
        }
    }
}

#[test]
fn linearly_ramped_gate_matches_displacement_current() {
    // This ideal gate drive has no explicit capacitor in the netlist.
    let r = solve(
        "off
Vgate g 0 PWL(0 0 1n 1 2n 0)
Vdrain d 0 0
M1 d g 0 0 nf W=10u L=2u
.model nf NMOS(VTO=3 CGDO=1n CGSO=2n CGBO=0.5n)
.tran 100p 2n
.end",
    )
    .unwrap();
    let [Tran { time_s, data }] = &r.analyses[..] else {
        panic!()
    };
    for (k, t) in time_s.iter().enumerate().skip(1) {
        let slope = if *t <= 1e-9 { 1e9 } else { -1e9 };
        near(data.currents_a["M1"][k], -10e-15 * slope, 1e-14);
        near(data.currents_a["Vdrain"][k], 10e-15 * slope, 1e-14);
        near(data.currents_a["Vgate"][k], -31e-15 * slope, 1e-14);
    }
}

#[test]
fn overlaps_are_adaptive_states_in_local_models() {
    // Drain and source at ground. Total 31 fF and 10 kOhm give tau = 310 ps.
    // There are no explicit storage elements for the controller to follow.
    let deck = "gate charge
Vin x 0 DC 0 AC 1 PWL(0 1 8n 1)
R1 x g 10k
X1 g fet
.subckt fet p
M1 0 p 0 0 f W=10u L=2u
.model f NMOS(VTO=2 CGDO=1n CGSO=2n CGBO=0.5n)
.ends
.tran 310p 1550p
.ac dec 4 1meg 10g
.end";
    let c = check(deck).unwrap();
    assert_eq!((c.nodes, c.elements), (3, 3));
    let r = solve(deck).unwrap();
    let [
        Tran { time_s, data },
        Ac {
            frequency_hz,
            data: ac,
        },
    ] = &r.analyses[..]
    else {
        panic!()
    };
    assert_eq!(data.currents_a.len(), 3);
    let tau = 310e-12;
    for (k, &t) in time_s.iter().enumerate().skip(1) {
        let decay = (-t / tau).exp();
        near(data.voltages_v["g"][k], 1. - decay, 2e-7);
        near(data.currents_a["M:X1:M1"][k], -10e-15 * decay / tau, 1e-11);
    }
    for (k, &f) in frequency_hz.iter().enumerate() {
        let [re, im] = ac.voltages_v["g"][k];
        let ideal = C::ONE / C::new(1., TAU * f * tau);
        near((C::new(re, im) - ideal).norm(), 0., 1e-12);
    }
}

#[test]
fn drain_current_includes_channel_and_displacement_without_hidden_reports() {
    let deck = include_str!("../examples/mos-overlap.cir");
    let reference = deck
        .replace(" CGSO=2n CGDO=1n CGBO=0.5n", "")
        .replace(".op", "Cdg out gate 10f\nCsg 0 gate 21f\n.op");
    let a = solve(deck).unwrap();
    let b = solve(&reference).unwrap();
    let [
        Op { data: op },
        Ac { data: ac, .. },
        Tran { data: tran, .. },
    ] = &a.analyses[..]
    else {
        panic!()
    };
    let [_, Ac { data: ref_ac, .. }, Tran { data: ref_tran, .. }] = &b.analyses[..] else {
        panic!()
    };
    near(op.voltages_v["out"][0], 2.9, 1e-12);
    assert_eq!(ac.currents_a.len(), 5);
    for (k, &[re, im]) in ac.currents_a["M1"].iter().enumerate() {
        let [x, y] = ref_ac.currents_a["M1"][k];
        let [u, v] = ref_ac.currents_a["Cdg"][k];
        near(re, x + u, 1e-13);
        near(im, y + v, 1e-13);
    }
    for (k, &i) in tran.currents_a["M1"].iter().enumerate() {
        near(
            i,
            ref_tran.currents_a["M1"][k] + ref_tran.currents_a["Cdg"][k],
            1e-12,
        );
        near(i, tran.currents_a["RL"][k], 1e-12);
    }
}

#[test]
fn invalid_parameters_and_unscaled_capacitance_are_diagnosed() {
    for (fields, size, reason) in [
        ("CGSO=-1n", "W=10u L=1u", "invalid"),
        ("CGDO=-1n", "W=10u L=1u", "invalid"),
        ("CGBO=-1n", "W=10u L=1u", "invalid"),
        ("CGSO=1n cgso=2n", "W=1u L=1u", "duplicate"),
        ("Cgd=1p", "W=1u L=1u", "unknown"),
        ("LD=1n", "W=1u L=1u", "unknown"),
        ("CGSO=1n", "L=1u", "explicit"),
        ("CGBO=1n", "W=10u", "explicit"),
        ("CGDO=1n", "", "explicit"),
        ("CGDO=1e308", "W=2 L=1", "out of range"),
        ("CGBO=1e308 CGSO=1e308", "W=1 L=1", "out of range"),
        ("CGSO=1e-300", "W=1e-30 L=1e-30", "out of range"),
    ] {
        let err = check(&format!(
            "test\nM1 d g 0 0 f {size}\n.model f nmos({fields})\n.op\n.end"
        ))
        .unwrap_err();
        assert!(
            err.contains(reason) && err.starts_with("line "),
            "{fields} {size}: {err}"
        );
    }
    let many = (1..=130)
        .map(|i| format!("M{i} d g 0 0 f W=1u L=1u\n"))
        .collect::<String>();
    let deck = format!("size\n{many}.model f nmos(CGSO=1n CGDO=1n)\n.tran 1p 1n\n.end");
    let matrix = check(&deck).unwrap().matrix;
    assert_eq!(matrix.unknowns, 263);
    assert_eq!(matrix.backend, Backend::Sparse);
    assert!(
        check_with_backend(&deck, Backend::Dense)
            .unwrap_err()
            .contains("256")
    );
    let zero = deck
        .replace("1n CGDO=1n", "0 CGDO=0")
        .replace(" W=1u L=1u", "");
    assert_eq!(check(&zero).unwrap().matrix.unknowns, 3);
}
