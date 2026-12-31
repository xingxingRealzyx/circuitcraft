use circuitcraft::{AnalysisResult::*, Backend, check, check_with_backend, solve};
use std::f64::consts::TAU;

// 10 µm by 2 µm, 10 nm SiO2.
const COX_WL: f64 = 3.9 * 8.854_187_812_8e-12 * 10e-6 * 2e-6 / 10e-9;

fn near(a: f64, b: f64, tol: f64) {
    assert!((a - b).abs() <= tol, "{a} vs {b}, tolerance {tol}");
}

#[test]
fn ac_currents_follow_the_operating_region_and_physical_pins() {
    // Independent AC drives give vgs = 1 and vds = -1/4. In reverse
    // saturation the effective drive is vgd = 5/4. Only the imaginary
    // components are due to stored charge with real source phasors.
    for (name, pol) in [("NMOS", 1.), ("PMOS", -1.)] {
        for (gate, drain, qg, qd) in [
            (0., 2., 0., 0.),
            (2., 0., 9. / 8., -7. / 12.),
            (2., 3., 2. / 3., -4. / 15.),
            (0., -2., 5. / 6., -0.5),
        ] {
            let deck = format!(
                "AC charge
VG g 0 {} AC 1.5
VD d 0 {} AC 0.25
VS s 0 0 AC 0.5
M1 d g s s f W=10u L=2u
.model f {name}(VTO={pol} KP=100u TOX=10n)
.op
.ac dec 2 1meg 1g
.end",
                pol * gate,
                pol * drain,
            );
            let report = solve(&deck).unwrap();
            let [Op { data: dc }, Ac { frequency_hz, data }] = &report.analyses[..] else {
                panic!()
            };
            assert_eq!(dc.currents_a["VG"], [0.]);
            assert_eq!(data.currents_a.len(), 4);
            for (k, &hz) in frequency_hz.iter().enumerate() {
                let w_c = TAU * hz * COX_WL;
                for (pin, ratio) in [("M1", qd), ("VD", -qd), ("VG", -qg), ("VS", qg + qd)] {
                    near(data.currents_a[pin][k][1], w_c * ratio, 1e-15);
                }
            }
        }
    }
}

#[test]
fn channel_and_overlap_displacement_superpose_on_ramps_and_vanish_on_plateaus() {
    for (name, pol) in [("NMOS", 1.), ("PMOS", -1.)] {
        // Saturation allocates 4/15 to the high-potential end and
        // 2/5 to the low end, in NMOS polarity. Overlap never swaps.
        for (d, s, dir, fraction) in [(3., 0., 1., 4. / 15.), (0., 3., -1., 2. / 5.)] {
            let (lo, hi) = (1.25 * pol, 1.75 * pol);
            let deck = format!(
                "transient charge
VG g 0 PWL(0 {lo} 1n {hi} 2n {hi} 3n {lo} 4n {lo})
VD d 0 {}
VS s 0 {}
M1 d g s s f W=10u L=2u
.model f {name}(VTO={pol} KP=100u TOX=10n CGSO=2n CGDO=1n)
.tran 100p 4n
.end",
                d * pol,
                s * pol,
            );
            let report = solve(&deck).unwrap();
            let [Tran { time_s, data }] = &report.analyses[..] else {
                panic!()
            };
            for (k, &t) in time_s.iter().enumerate() {
                // The solver reports the left derivative at a PWL corner.
                let vg = &data.voltages_v["g"];
                let slope = if k == 0 {
                    0.
                } else {
                    (vg[k] - vg[k - 1]) / (t - time_s[k - 1])
                };
                let ov = pol * vg[k] - 1.;
                let dc = dir * pol * 0.5 * 500e-6 * ov * ov;
                let drain = dc - slope * (fraction * COX_WL + 10e-15);
                let gate = slope * (2. / 3. * COX_WL + 30e-15);
                for (pin, i) in [
                    ("M1", drain),
                    ("VD", -drain),
                    ("VG", -gate),
                    ("VS", gate + drain),
                ] {
                    near(data.currents_a[pin][k], i, 1e-12);
                }
            }
        }
    }
}

#[test]
fn changing_drain_bias_crosses_zero_and_redistributes_charge() {
    let report = solve(
        "moving drain
VD d 0 PWL(0 -1 2n 1)
VG g 0 2
M1 d g 0 0 f W=10u L=2u
.model f NMOS(VTO=1 KP=100u TOX=10n)
.tran 10p 2n
.end",
    )
    .unwrap();
    let [Tran { data, .. }] = &report.analyses[..] else {
        panic!()
    };
    // At the zero crossing u(x)=1 V, thus dQd/dVds = C integral(x²).
    // At Vds = 0.5 V the normalized derivative of inversion charge is
    // x / (2 sqrt(1 - 3x/4)). Its zeroth and first moments give the
    // gate and drain displacement currents, respectively.
    let scale = 1e9 * COX_WL;
    for (k, dc, gate, drain) in [
        (100, 0., 0.5, 1. / 3.),
        (150, 187.5e-6, 10. / 27., 106. / 405.),
    ] {
        near(data.currents_a["VG"][k] / scale, gate, 5e-6);
        near((data.currents_a["M1"][k] - dc) / scale, drain, 5e-6);
    }
}

#[test]
fn tied_drain_and_source_retain_displacement_current_in_the_report() {
    // With Vds = 0, each channel end gets half the charge. The source and
    // drain being on the same net must not zero the physical drain current.
    let report = solve(
        "uniform channel
VI in 0 DC 2 PWL(0 3 4n 3)
RG in g 10k
M1 0 g 0 0 f W=10u L=2u
.model f NMOS(VTO=1 TOX=10n)
.tran 500p 4n
.end",
    )
    .unwrap();
    let [Tran { time_s, data }] = &report.analyses[..] else {
        panic!()
    };
    for (k, &t) in time_s.iter().enumerate().skip(1) {
        let decay = (-t / (10e3 * COX_WL)).exp();
        near(data.voltages_v["g"][k], 3. - decay, 4e-7);
        near(data.currents_a["M1"][k], -decay / 20e3, 2e-11);
    }
}

#[test]
fn oxide_thickness_requires_physical_dimensions() {
    for (params, geometry) in [
        ("TOX=0", "W=2u L=1u"),
        ("TOX=-1n", "W=2u L=1u"),
        ("TOX=10n", "W=2u"),
        ("TOX=10n", "L=1u"),
        ("TOX=10n", ""),
        ("TOX=10n tox=11n", "W=2u L=1u"),
    ] {
        let deck =
            format!("bad oxide\nM1 d g 0 0 f {geometry}\n.model f nmos({params})\n.op\n.end");
        assert!(check(&deck).unwrap_err().starts_with("line "));
    }
}

#[test]
fn coarse_endpoint_resolves_a_late_threshold_crossing_in_both_directions() {
    // At the final PWL knot use the slope *into* the knot. The channel has
    // only been active (or inactive) for the last 10 fs of the 1 ns ramp.
    for (a, b, active) in [
        (0., 1.00001, true),
        (2., 0.99999, false),
        (2., 1., true),
        (0., 1., false),
    ] {
        let r = solve(&format!(
            "late crossing
VD d 0 3
VG g 0 PWL(0 {a} 1n {b})
M1 d g 0 0 nf W=10u L=2u
.model nf NMOS(VTO=1 KP=100u TOX=10n)
.tran 1n 1n
.end"
        ))
        .unwrap();
        let [Tran { data, .. }] = &r.analyses[..] else {
            panic!()
        };
        let change = if active { COX_WL * (b - a) * 1e9 } else { 0. };
        let dc = 0.5 * 500e-6 * (b - 1.).max(0.).powi(2);
        near(data.currents_a["VG"][1], -2. / 3. * change, 1e-12);
        near(data.currents_a["M1"][1], dc - 4. / 15. * change, 1e-12);
    }
}

#[test]
fn loaded_cmos_charges_switch_together_and_obey_kcl() {
    let deck = include_str!("../examples/cmos-charge.cir");
    let report = solve(deck).unwrap();
    let [Op { data: bias }, Tran { data, time_s }] = &report.analyses[..] else {
        panic!()
    };
    near(bias.voltages_v["out"][0], 3.3, 1e-10);
    assert_eq!(time_s.len(), 451);
    assert!(data.voltages_v["out"][200].abs() < 1e-6);
    near(data.voltages_v["out"][450], 3.3, 1e-6);
    let i = &data.currents_a;
    assert_eq!(i.len(), 6);
    for ((n, p), load) in i["M1"].iter().zip(&i["M2"]).zip(&i["CL"]) {
        near(n + p + load, 0., 1e-11);
    }
    for (r, vin) in i["RG"].iter().zip(&i["VIN"]) {
        near(r + vin, 0., 1e-11);
    }
}

#[test]
fn common_source_stage_combines_overlap_channel_and_reverse_biased_junction() {
    use num_complex::Complex64 as C;

    let netlist = include_str!("../examples/mos-overlap.cir")
        .replace("CGBO=0.5n", "CGBO=0.5n TOX=10n CBD=20f PB=0.8 MJ=0.5")
        .replace(".tran 20p 8n", "");
    let report = solve(&netlist).unwrap();
    let [Op { data: bias }, Ac { frequency_hz, data }] = &report.analyses[..] else {
        panic!()
    };
    near(bias.voltages_v["out"][0], 2.9, 1e-12);
    // Two-node small-signal KCL, with the asymmetric gate/drain slopes
    // of a saturated long channel and a 2.9 V reverse-biased junction.
    let cdb = 20e-15 / (1_f64 + 2.9 / 0.8).sqrt();
    for (k, f) in frequency_hz.iter().enumerate() {
        let s = C::new(0., TAU * f);
        let gain = (s * (10e-15 + 4. * COX_WL / 15.) - 200e-6) / (100e-6 + s * (10e-15 + cdb));
        let gate = 1. / (1. + 10e3 * s * (21e-15 + 2. * COX_WL / 3. + 10e-15 * (1. - gain)));
        let expected = gain * gate;
        let [v, w] = data.voltages_v["out"][k];
        let [i, j] = data.currents_a["M1"][k];
        near((C::new(v, w) - expected).norm(), 0., 1e-12);
        near((C::new(i, j) + expected * 100e-6).norm(), 0., 1e-15);
    }
}

#[test]
fn nested_dynamic_states_are_budgeted_without_leaking_into_public_traces() {
    let deck = |count: usize| {
        let instances = (0..count)
            .map(|i| format!("X{i} d g cell\n"))
            .collect::<String>();
        format!(
            "limit
VD d 0 1.5
VG g 0 2 AC 1
{instances}.subckt cell d g
M1 d g 0 0 f W=10u L=2u
.model f NMOS(VTO=1 KP=100u TOX=10n CBD=5f)
.ends
.op
.ac lin 1 1meg 1meg
.end"
        )
    };
    // 3 node voltages + two source currents + three internal currents per cell.
    assert_eq!(check(&deck(83)).unwrap().elements, 85);
    assert_eq!(check(&deck(83)).unwrap().matrix.backend, Backend::Dense);
    assert_eq!(check(&deck(84)).unwrap().matrix.unknowns, 257);
    assert_eq!(check(&deck(84)).unwrap().matrix.backend, Backend::Sparse);
    assert!(
        check_with_backend(&deck(84), Backend::Dense)
            .unwrap_err()
            .contains("256")
    );
    assert_eq!(check(&deck(2729)).unwrap().matrix.unknowns, 8192);
    assert_eq!(check(&deck(2730)).unwrap().matrix.unknowns, 8195);
    assert_eq!(check(&deck(10921)).unwrap().matrix.unknowns, 32768);
    assert!(check(&deck(10922)).unwrap_err().contains("32768"));
    // Each saturated cell draws 250 µA, with gm = 0.5 mS. At fixed drain
    // bias the AC drive moves channel charge, not drain-junction charge.
    for count in [2, 84, 2729, 10921] {
        let report = solve(&deck(count)).unwrap();
        let [Op { data }, Ac { data: ac, .. }] = &report.analyses[..] else {
            panic!()
        };
        assert_eq!(data.currents_a.len(), count + 2);
        assert_eq!(ac.currents_a.len(), count + 2);
        let n = count as f64;
        near(data.currents_a["VD"][0], -n * 250e-6, 1e-12);
        let wc = TAU * 1e6 * COX_WL;
        let [gd, bd] = ac.currents_a["VD"][0];
        let [gg, bg] = ac.currents_a["VG"][0];
        near(gd, -n * 500e-6, 1e-12);
        near(bd, n * wc * 4. / 15., 1e-15);
        near(gg, 0., 1e-15);
        near(bg, -n * wc * 2. / 3., 1e-15);
    }
}
