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
        "I(Vx)+1",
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
