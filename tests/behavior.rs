use circuitcraft::{AnalysisResult as A, Backend, solve_with_backend};

fn close(a: f64, b: f64) {
    assert!((a - b).abs() < 1e-11, "got {a}, expected {b}");
}
fn phasor(actual: [f64; 2], expected: [f64; 2]) {
    close(actual[0], expected[0]);
    close(actual[1], expected[1]);
}

#[test]
fn nonlinear_pair_uses_bias_jacobian_and_reports_signed_currents() {
    let deck = "Bias and small signal
V1 x 0 DC 2 AC 1
V2 y 0 DC 1 AC 2 90
Eout out 0 VALUE = {IF(V(x)>V(y) & V(y)>0, V(x,y)*V(x)/(1+V(y)),0)}
Rload out 0 1k
Gout g 0 VALUE {1m*V(out)+2m*V(y)}
Rg g 0 1k
.op
.ac lin 1 1k 1k
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let report = solve_with_backend(deck, backend).unwrap();
        let [A::Op { data: op }, A::Ac { data: ac, .. }] = report.analyses.as_slice() else {
            panic!()
        };
        close(op.voltages_v["out"][0], 1.);
        close(op.voltages_v["g"][0], -3.);
        close(op.currents_a["Eout"][0], -1e-3);
        close(op.currents_a["Gout"][0], 3e-3);
        // x(x-y)/(1+y) has gradient (3/2, -3/2) at (2,1).
        phasor(ac.voltages_v["out"][0], [1.5, -3.]);
        phasor(ac.voltages_v["g"][0], [-1.5, -1.]);
        phasor(ac.currents_a["Eout"][0], [-1.5e-3, 3e-3]);
        phasor(ac.currents_a["Gout"][0], [1.5e-3, 1e-3]);
    }
}

#[test]
fn implicit_feedback_and_nonlinear_self_conductance() {
    let deck = "Self controlled sources
V1 in 0 DC 1 AC 1
E1 out 0 VALUE={10*(V(in)-V(out))}
Rload out 0 1k
I1 0 z DC 6m AC 1m
G1 z 0 VALUE = {1m*V(z)*V(z)}
R1 z 0 1k
.op
.ac lin 1 1k 1k
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let report = solve_with_backend(deck, backend).unwrap();
        let [A::Op { data: op }, A::Ac { data: ac, .. }] = report.analyses.as_slice() else {
            panic!()
        };
        close(op.voltages_v["out"][0], 10. / 11.);
        phasor(ac.voltages_v["out"][0], [10. / 11., 0.]);
        // z + z² = 6. The positive root has small signal resistance 200 ohm.
        close(op.voltages_v["z"][0], 2.);
        close(op.currents_a["G1"][0], 4e-3);
        phasor(ac.voltages_v["z"][0], [0.2, 0.]);
        phasor(ac.currents_a["G1"][0], [0.8e-3, 0.]);
    }
}

#[test]
fn lazy_if_and_limiter_follow_each_sweep_and_transient_sample() {
    let deck = "Conditional reciprocal
Vsrc in 0 PWL(0 0 1m 2)
E1 out 0 VALUE={IF(V(in)==0,0,LIMIT(1/V(in),0,1.5))}
Rload out 0 1k
.tran .25m 1m
.dc Vsrc 0 2 .5
.end";
    let report = solve_with_backend(deck, Backend::Auto).unwrap();
    let [A::Tran { data: tran, .. }, A::Dc { data: dc, .. }] = report.analyses.as_slice() else {
        panic!()
    };
    for data in [tran, dc] {
        assert_eq!(data.voltages_v["out"].len(), 5);
        for (&v, expected) in data.voltages_v["out"]
            .iter()
            .zip([0., 1.5, 1., 2. / 3., 0.5])
        {
            close(v, expected);
        }
    }
}

#[test]
fn logic_with_nested_static_parameters_and_grounded_difference() {
    let deck = "Logic and parameters
.param th=.5 hi=3.3 lo=0
Va a 0 0
Vb b 0 1
Elogic y 0 VALUE {if((v(a,0)>{th}) ^ (v(b)>{th}),{hi},{lo})}
R1 y 0 1k
.dc Va 0 1 0.5
.end";
    let report = solve_with_backend(deck, Backend::Auto).unwrap();
    let [A::Dc { data, .. }] = report.analyses.as_slice() else {
        panic!()
    };
    assert_eq!(data.voltages_v["y"], [3.3, 3.3, 0.]);
}

#[test]
fn invalid_and_non_finite_expressions_fail_closed() {
    for bad in [
        "1/0",
        "1e300*1e300",
        "exp(1000)",
        "exp(1,2)",
        "V(x)/1e-310",
        "I(Vmissing)",
        "I(Vx)+I(Vmissing)",
        "I(Vx)/0",
        "I(Vx,Vx)+1",
        "I(Vx)*1e308+I(Vx)*1e308",
        "V(x,y,0)",
        "IF(1,0,system(1))",
        "V(x) && V(x)",
        "1} .control {0",
    ] {
        let deck = format!("Bad input\nVx x 0 0\nE1 out 0 VALUE {{{bad}}}\nR1 out 0 1k\n.op\n.end");
        assert!(
            solve_with_backend(&deck, Backend::Auto).is_err(),
            "accepted {bad}"
        );
    }
}

#[test]
fn exponential_feedback_has_the_correct_small_signal_gain() {
    let deck = "Exponential macro
.subckt cell in out params: a=22pF b=1nf c=1f
E1 out 0 VALUE={IF(V(in)>0, ExP(2*V(in))*(a/b+c/1f),EXP(1000*V(in)))}
.ends cell
V1 in 0 DC 1 AC 1
X1 in y cell
R1 y 0 1k
.op
.ac lin 1 1k 1k
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let report = solve_with_backend(deck, backend).unwrap();
        let [A::Op { data: op }, A::Ac { data: ac, .. }] = report.analyses.as_slice() else {
            panic!()
        };
        let expected = 2_f64.exp() * 1.022;
        close(op.voltages_v["y"][0], expected);
        phasor(ac.voltages_v["y"][0], [2. * expected, 0.]);
        assert!(solve_with_backend(&deck.replace("22pF", "22pFF"), backend).is_err());
    }
}

#[test]
fn current_product_and_table_use_signed_bias_and_complex_ac_directions() {
    let deck = include_str!("../examples/analog/current-sense.cir");
    let checked = circuitcraft::check(deck).unwrap();
    // No synthetic node or source for either probe, even when read twice.
    assert_eq!(
        (checked.nodes, checked.elements, checked.matrix.unknowns),
        (6, 7, 10)
    );
    for backend in [Backend::Dense, Backend::Sparse] {
        let report = solve_with_backend(deck, backend).unwrap();
        let [
            A::Op { data: op },
            A::Ac { data: ac, .. },
            A::Dc { data: dc, .. },
        ] = report.analyses.as_slice()
        else {
            panic!()
        };
        close(op.currents_a["Vsense"][0], 2e-3);
        close(op.currents_a["Vdrive"][0], -2e-3);
        close(op.voltages_v["product"][0], 3.);
        close(op.voltages_v["read"][0], 3.);
        // d[x*(x-r)] at x=2, r=.5 with dx=1, dr=2j.
        phasor(ac.voltages_v["product"][0], [3.5, -4.]);
        phasor(ac.voltages_v["read"][0], [1.5, 0.]);
        phasor(ac.currents_a["Gmirror"][0], [1.5e-3, 0.]);
        for x in -5..=5 {
            let i = (x + 5) as usize;
            let v = x as f64;
            close(dc.voltages_v["product"][i], v * (v - 0.5));
            close(dc.voltages_v["read"][i], (1.5 * v).clamp(-6., 6.));
        }
    }
}

#[test]
fn current_feedback_stamps_a_simultaneous_equation_with_no_extra_probe_node() {
    let deck = "Current feedback
Vdrive src 0 DC 3 AC 1
Rdrop src a 1k
Cpad src 0 10p
Gloop load 0 VALUE={1m*V(load)+.75*I(Vsense)-.25*I(Vsense)}
Eoffset out 0 VALUE={I(Vsense)+1}
Etable lookup 0 TABLE {I(Vsense)} (0,0) (3m,6)
Vsense a load 0
.op
.ac lin 1 1k 1k
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let report = solve_with_backend(deck, backend).unwrap();
        let [A::Op { data: op }, A::Ac { data: ac, .. }] = report.analyses.as_slice() else {
            panic!()
        };
        // At every bias I = (Vdrive - Vload)/1k = Vload/1k + I/2.
        close(op.voltages_v["load"][0], 1.);
        close(op.voltages_v["out"][0], 1.002);
        close(op.voltages_v["lookup"][0], 4.);
        close(op.currents_a["Gloop"][0], 2e-3);
        phasor(ac.voltages_v["load"][0], [1. / 3., 0.]);
        phasor(ac.voltages_v["lookup"][0], [4. / 3., 0.]);
        phasor(ac.currents_a["Gloop"][0], [2e-3 / 3., 0.]);
    }
}

#[test]
fn capacitive_source_current_contributes_quadrature_with_correct_polarity() {
    let deck = "AC transimpedance
V1 in 0 AC 1
Vsense in cap 0
C1 cap 0 1u
Gcopy 0 out VALUE {2*I(Vsense)}
Rload out 0 1k
Etap tap 0 TABLE {-1k*I(Vsense)} (-1,-3) (1,3)
.ac lin 3 10 30
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let report = solve_with_backend(deck, backend).unwrap();
        let [A::Ac { data, frequency_hz }] = report.analyses.as_slice() else {
            panic!()
        };
        for (index, &f) in frequency_hz.iter().enumerate() {
            let susceptance = std::f64::consts::TAU * f * 1e-6;
            phasor(data.currents_a["Gcopy"][index], [0., 2. * susceptance]);
            phasor(data.voltages_v["out"][index], [0., 2e3 * susceptance]);
            phasor(data.voltages_v["tap"][index], [0., -3e3 * susceptance]);
        }
    }
}
