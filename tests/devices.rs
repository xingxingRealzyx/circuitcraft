use circuitcraft::{AnalysisResult::*, Backend, check, check_with_backend, solve};
use num_complex::Complex64 as C;

fn close(a: f64, b: f64, tol: f64) {
    assert!((a - b).abs() <= tol, "{a} versus {b}, tolerance {tol}")
}

#[test]
fn mos_symmetry_reverse_channel_and_small_signal() {
    for (name, pol) in [("NMOS", 1.), ("pmos", -1.)] {
        let deck = format!(
            "test\nVG g 0 {} AC 1\nVD d 0 {}\nM1 d g 0 0 m W=2u L=1u\n.model M {name}(level=1 kp=1m vto={pol} lambda=0.01)\n.op\n.dc VD {} {} {pol}\n.ac lin 1 1 1\n.end",
            pol * 2.,
            pol * 3.,
            -pol,
            pol * 2.
        );
        let r = solve(&deck).unwrap();
        let [Op { data: op }, Dc { data: dc, .. }, Ac { data: ac, .. }] = &r.analyses[..] else {
            panic!()
        };
        close(op.currents_a["M1"][0], pol * 0.00103, 1e-14);
        close(op.currents_a["VG"][0], 0., 1e-15);
        close(ac.currents_a["M1"][0][0], 0.00206, 1e-14);
        for (&i, expected) in dc.currents_a["M1"]
            .iter()
            .zip([-0.00303, 0., 0.00101, 0.00102])
        {
            close(i, pol * expected, 1e-14);
        }
    }
}

#[test]
fn cmos_inverter_crosses_midpoint_without_permanent_shunt() {
    let deck = include_str!("../examples/cmos.cir");
    let r = solve(deck).unwrap();
    let Dc { data, .. } = &r.analyses[1] else {
        panic!()
    };
    let out = &data.voltages_v["out"];
    assert!(out.windows(2).all(|p| p[0] >= p[1] - 1e-12));
    close(out[33], 1.65, 1e-10);
    close(out[0], 3.3, 1e-12);
    close(out[66], 0., 1e-12);
    for (&i, &j) in data.currents_a["M1"].iter().zip(&data.currents_a["M2"]) {
        close(i + j, 0., 1e-13)
    }
    assert!(solve("off\nM1 d 0 0 0 m\n.model m nmos(vto=1)\n.op\n.end").is_err());
}

#[test]
fn bipolar_junctions_include_base_current_and_reverse_transport() {
    let vt = 300.15 * 1.380649e-23 / 1.602176634e-19;
    for (name, sign) in [("npn", 1.), ("pnp", -1.)] {
        let r=solve(&format!("transistor\nVB b 0 {} ac 1\nVC c 0 {}\nVE e 0 0\nQ1 c b e q\n.model q {name}(is=1e-15 bf=90 br=3 nf=1.1 nr=1.05)\n.op\n.ac lin 1 1k 1k\n.end",0.67*sign,0.04*sign)).unwrap();
        let [Op { data: dc }, Ac { data: ac, .. }] = &r.analyses[..] else {
            panic!()
        };
        let f = 1e-15 * f64::exp_m1(0.67 / (vt * 1.1));
        let r = 1e-15 * f64::exp_m1(0.63 / (vt * 1.05));
        let ic = sign * (f - r - r / 3.);
        let ib = sign * (f / 90. + r / 3.);
        let i = &dc.currents_a;
        close(i["Q1"][0], ic, 1e-14);
        close(i["VC"][0], -ic, 1e-14);
        close(i["VB"][0], -ib, 1e-14);
        close(i["VE"][0], ic + ib, 1e-14);
        close(
            ac.currents_a["Q1"][0][0],
            (f + 1e-15) / (vt * 1.1) - 4. / 3. * (r + 1e-15) / (vt * 1.05),
            1e-12,
        );
    }
}

#[test]
fn opamp_matches_independent_rc_feedback_macro_in_linear_regime() {
    let amp = solve(include_str!("../examples/opamp.cir")).unwrap();
    let mac = solve(include_str!("../examples/feedback.cir")).unwrap();
    let [
        Op { data: op },
        Dc { data: dc, .. },
        Ac {
            data: ac,
            frequency_hz,
        },
        Tran { data: tran, .. },
    ] = &amp.analyses[..]
    else {
        panic!()
    };
    let [
        _,
        Ac { data: other, .. },
        Tran {
            data: other_tran, ..
        },
    ] = &mac.analyses[..]
    else {
        panic!()
    };
    let gain = 1. / (0.5 + 1e-5);
    close(op.voltages_v["out"][0], 0.25 * gain, 1e-12);
    for (k, &v) in dc.voltages_v["out"].iter().enumerate() {
        close(v, ((-2. + 0.05 * k as f64) * gain).clamp(-3.3, 3.3), 1e-11);
    }
    for (i, &hz) in frequency_hz.iter().enumerate() {
        let [re, im] = ac.voltages_v["out"][i];
        let z = C::new(re, im);
        close((z - 1. / C::new(0.5 + 1e-5, hz / 1e6)).norm(), 0., 1e-11);
        let [a, b] = other.voltages_v["out"][i];
        close((z - C::new(a, b)).norm(), 0., 1e-10);
    }
    for (a, b) in tran.voltages_v["out"]
        .iter()
        .zip(&other_tran.voltages_v["out"])
    {
        close(*a, *b, 1e-8)
    }
}

#[test]
fn clipped_amp_tracks_rail_and_output_impedance() {
    let deck = "Saturation\nVHi hi 0 3 AC 1\nVinput x 0 1 AC 2\nA1 o x 0 hi 0 amp\n.model amp OPAMP(AOL=10 ROUT=100)\nR1 o 0 900\n.op\n.ac lin 1 1 1\n.end";
    let a = solve(deck).unwrap();
    let [Op { data: dc }, Ac { data: ac, .. }] = &a.analyses[..] else {
        panic!()
    };
    close(dc.voltages_v["o"][0], 2.7, 1e-13);
    close(dc.currents_a["A1"][0], -0.003, 1e-14);
    close(ac.voltages_v["o"][0][0], 0.9, 1e-13);
    assert!(
        solve(&deck.replace("hi 0 amp", "0 hi amp"))
            .unwrap_err()
            .contains("reversed")
    );
}

#[test]
fn invalid_model_or_parameter_does_not_fall_back_to_defaults() {
    for bad in [
        ".model bad nmos(level=2)",
        ".model bad npn(BF=0)",
        ".model bad pnp(IS=-1)",
        ".model bad pmos(kp=0)",
        ".model bad nmos(lambda=-0.1)",
        ".model bad opamp(GBW=0)",
        ".model bad opamp(ROUT=-1)",
        ".model bad OPAMP(SR=1)",
        ".model bad NMOS(kp=5 KP=6)",
        "M1 x x 0 x m",
        "M1 x x 0 0 m L=0",
        "M1 x x 0 0 m W=1 W=5",
        "Q1 x 0 0 m",
        "A1 x 0 0 x 0 m",
        "D1 x 0 m",
        "E1 x 0 0 0 gain",
        "Q1 x 0 0 unknown",
    ] {
        let deck = format!("Test\nV1 x 0 1\n.model m NMOS\n{bad}\n.op\n.end");
        assert!(check(&deck).unwrap_err().starts_with("line 4:"), "{bad}");
    }
}

#[test]
fn validation_counts_flattened_samples_and_accounts_for_internal_states() {
    let s = include_str!("../examples/feedback.cir");
    let r = check(s).unwrap();
    assert_eq!(r.samples, 1 + 71 + 301);
    assert_eq!(r.input_sha256, solve(s).unwrap().input_sha256);
    assert_eq!(r.elements, 7);
    assert!(check(&s.replace(".op", ".dc VIN 0 99999 1")).is_err());
    let amps = (0..85)
        .map(|k| format!("A{k} a{k} v 0 v 0 d\n"))
        .collect::<String>();
    let deck = format!("bound\nVhi v 0 1\n.model d OPAMP\n{amps}.op\n.end");
    let matrix = check(&deck).unwrap().matrix;
    assert_eq!(matrix.unknowns, 3 + 85 * 4);
    assert_eq!(matrix.backend, Backend::Sparse);
    assert!(
        check_with_backend(&deck, Backend::Dense)
            .unwrap_err()
            .contains("256")
    );
}
