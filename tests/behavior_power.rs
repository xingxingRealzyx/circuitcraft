use circuitcraft::{AnalysisResult as A, Backend, solve_with_backend};

fn close(actual: f64, expected: f64) {
    assert!(
        (actual - expected).abs() < 1e-10,
        "got {actual}, expected {expected}"
    );
}

#[test]
fn power_precedence_and_signed_exponents_preserve_boolean_xor() {
    let deck = "Arithmetic and boolean operators
.param n=3
Vsrc in 0 2
E1 chain 0 VALUE {2**3**2}
E2 sign 0 VALUE {-V(in)**2}
E3 signed 0 VALUE {(-V(in))**2}
E4 neg 0 VALUE {(-2)**-n}
E5 product 0 VALUE {2*V(in)**{n}+1}
E6 logic 0 VALUE {V(in)**3 ^ 2}
E7 grouping 0 VALUE {(2**3)**2}
E8 guard 0 VALUE {IF(V(in)==0,0,V(in)**-2)}
.op
.end";
    let report = solve_with_backend(deck, Backend::Auto).unwrap();
    let [A::Op { data }] = report.analyses.as_slice() else {
        panic!()
    };
    for (name, expected) in [
        ("chain", 512.),
        ("sign", -4.),
        ("signed", 4.),
        ("neg", -0.125),
        ("product", 17.),
        ("logic", 0.),
        ("grouping", 64.),
        ("guard", 0.25),
    ] {
        close(data.voltages_v[name][0], expected);
    }
}

#[test]
fn polynomial_and_voltage_exponent_have_bias_and_ac_derivatives() {
    let deck = "Power law Jacobian
Va a 0 DC -2 AC 1
Vb b 0 DC 3 AC 1 90
Epoly poly 0 VALUE {V(a)**5 - 3*V(a)**2 + 1}
Gpoly g 0 VALUE {1m*V(a)**3}
Rg g 0 1k
Eboth pos 0 VALUE {(1-V(a))**V(b)}
Efrac root 0 VALUE {(2-V(a))**.5}
Einv inverse 0 VALUE {IF(V(a)==0,0,V(a)**-2)}
.op
.ac lin 1 1k 1k
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let report = solve_with_backend(deck, backend).unwrap();
        let [A::Op { data: op }, A::Ac { data: ac, .. }] = report.analyses.as_slice() else {
            panic!()
        };
        for (name, dc, re, im) in [
            ("poly", -43., 92., 0.),
            ("g", 8., -12., 0.),
            ("pos", 27., -27., 27. * 3f64.ln()),
            ("root", 2., -0.25, 0.),
            ("inverse", 0.25, 0.25, 0.),
        ] {
            close(op.voltages_v[name][0], dc);
            close(ac.voltages_v[name][0][0], re);
            close(ac.voltages_v[name][0][1], im);
        }
        close(ac.currents_a["Gpoly"][0][0], 0.012);
    }
}

#[test]
fn zero_crossing_and_guarded_domain_in_dc_and_transient() {
    let deck = "Signed voltage sweep
V1 x 0 PWL(0 -2 4m 2)
E1 poly 0 VALUE {V(x)**3}
E2 guarded 0 VALUE {IF(V(x)>0,V(x)**-1,0)}
.dc V1 -2 2 1
.tran 1m 4m
.end";
    let report = solve_with_backend(deck, Backend::Auto).unwrap();
    let [A::Dc { data: dc, .. }, A::Tran { data: tran, .. }] = report.analyses.as_slice() else {
        panic!()
    };
    for series in [dc, tran] {
        for (name, expected) in [
            ("poly", [-8., -1., 0., 1., 8.]),
            ("guarded", [0., 0., 0., 1., 0.5]),
        ] {
            assert_eq!(series.voltages_v[name].len(), 5);
            for (&v, target) in series.voltages_v[name].iter().zip(expected) {
                close(v, target);
            }
        }
    }
}

#[test]
fn zero_base_with_constant_exponents_has_finite_polynomial_slopes() {
    let deck = "Polynomial at zero
V1 x 0 DC 0 AC 1
E1 out 0 VALUE {V(x)**0+2*V(x)**1+V(x)**2+V(x)**3}
.op
.ac lin 1 1k 1k
.end";
    let report = solve_with_backend(deck, Backend::Auto).unwrap();
    let [A::Op { data: op }, A::Ac { data: ac, .. }] = report.analyses.as_slice() else {
        panic!()
    };
    close(op.voltages_v["out"][0], 1.);
    close(ac.voltages_v["out"][0][0], 2.);
}

#[test]
fn malformed_power_and_undefined_or_nonfinite_results_fail() {
    for expr in [
        "2**",
        "2***3",
        "V(x)* *2",
        "0**-1",
        "(-1)**0.5",
        "(-2)**V(x)",
        "V(x)**0.5",
        "1e200**2",
        "(1e-300+V(x))**-1",
        &format!("{}1", "1**".repeat(33)),
    ] {
        let deck = format!("Invalid power\nV1 x 0 0\nE1 out 0 VALUE {{{expr}}}\n.op\n.end");
        assert!(
            solve_with_backend(&deck, Backend::Sparse).is_err(),
            "accepted {expr}"
        );
    }
}
