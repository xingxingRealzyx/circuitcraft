use circuitcraft::{AnalysisResult::*, check, solve};
use sha2::{Digest, Sha256};

fn voltage(deck: &str, name: &str) -> f64 {
    let report = solve(deck).unwrap();
    let Op { data } = &report.analyses[0] else {
        panic!()
    };
    data.voltages_v[name][0]
}

#[test]
fn parameterized_filter_matches_independent_transfer_function() {
    let source = include_str!("../examples/vendor/parameterized-filter.cir");
    let report = solve(source).unwrap();
    assert_eq!(report.input_sha256, format!("{:x}", Sha256::digest(source)));
    let Ac { data, frequency_hz } = &report.analyses[1] else {
        panic!()
    };
    assert_eq!(frequency_hz.len(), 161);
    for (node, corner) in [("low", 1e3), ("high", 4e3)] {
        for (i, &f) in frequency_hz.iter().enumerate() {
            let u = f / corner;
            let denom = (1. + u * u).powi(2);
            let [re, im] = data.voltages_v[node][i];
            assert!((re - (1. - u * u) / denom).abs() < 1e-10);
            assert!((im + 2. * u / denom).abs() < 1e-10);
        }
    }
}

#[test]
fn lexical_scope_caller_binding_and_forward_defaults() {
    let deck = "nested
.param share=2
V1 a 0 12
X1 a x y above PARAMS:share=3
X2 a z t above
.subckt above a z y share=4
X1 a z leaf ratio={share}
X2 a y leaf
.ends
.subckt leaf p q params: ratio={share}, base={unit * ratio}
.param unit={2*half} half=500
R1 p q {base}
R2 q 0 {unit}
.ends
.op
.end";
    for (node, v) in [("x", 3.), ("y", 4.), ("z", 2.4), ("t", 4.)] {
        assert!((voltage(deck, node) - v).abs() < 1e-10);
    }
}

#[test]
fn each_instance_gets_its_own_parameterized_model_card() {
    let deck = "diodes
V1 x 0 0.2
X1 x Dcell
X2 x Dcell params: leak=3p
.subckt Dcell in params: leak=1p
D1 in 0 diode
.model diode D(
+ IS={leak} N={max(1,0.8)})
.ends Dcell
.op
.end";
    let report = solve(deck).unwrap();
    let Op { data } = &report.analyses[0] else {
        panic!()
    };
    let i = &data.currents_a;
    assert!((i["D:X2:D1"][0] / i["D:X1:D1"][0] - 3.).abs() < 1e-10);
}

#[test]
fn constant_arithmetic_precedence_functions_and_scientific_notation() {
    for (expr, expected) in [
        ("2 ** 3 ^ 2", 512.),
        ("-2^2+2^-1", -3.5),
        ("1Meg - 10k/2", 995000.),
        ("sqrt(4) + pow(2,3)", 10.),
        ("IF(4 <= 4, max(1, 2), min(3, 4))", 2.),
        ("{{abs(-20m)} + (5e-3)} / 25E-3", 1.),
        ("floor(2.2)+ceil(2.1)+1e-1k", 105.),
        ("limit(4,3,1)+log10(100)+ln(exp(1))", 6.),
        ("sin(pi/2)+cos(pi)+tan(pi/4)", 1.),
    ] {
        let deck = format!("arithmetic\n.param A={expr}\nV1 n:1 0 {{a}}\nR:1 n:1 0 1k\n.op\n.end");
        assert!((voltage(&deck, "n:1") - expected).abs() < 1e-8, "{expr}");
    }
}

#[test]
fn parameterized_sources_and_analysis_keep_their_syntax() {
    let deck = "drive
.param delay=1u T=10u count=3
X1 out ramp v=2
.subckt ramp p v=1
Vin p 0 AC 1 PWL(0 0,
+ {delay} {v} {t} {v / 2})
R1 p 0 1k
.ends
.ac lin {count} {1/t} {2/t}
.tran {delay} {t}
.end";
    let report = solve(deck).unwrap();
    let Ac { frequency_hz, .. } = &report.analyses[0] else {
        panic!()
    };
    assert_eq!(frequency_hz.len(), 3);
    let Tran { data, .. } = &report.analyses[1] else {
        panic!()
    };
    assert!((data.voltages_v["out"][1] - 2.).abs() < 1e-10);
    assert!((data.voltages_v["out"].last().unwrap() - 1.).abs() < 1e-10);
}

#[test]
fn bad_assignments_dynamic_expressions_and_names_are_rejected() {
    for (part, expected) in [
        ("+ r=1", "continuation"),
        (".param a={b} b={a}", "cyclic"),
        (".param bad=1 a={bad / 0}", "division by zero"),
        (".param a=1 A=2", "duplicate"),
        (".param a={missing}", "unknown parameter"),
        (".param x={sqrt(-1)}", "non-finite"),
        (".param x={exp(1000)}", "non-finite"),
        (".param x={1e-300*1e-300}", "underflow"),
        (".param x={1e-999}", "out of range"),
        (".param x={V(a)}", "unknown parameter"),
        (".param x={V(1)}", "unsupported constant"),
        (".param x={pi", "missing"),
        (".param x={1+2}u", "unexpected text"),
        ("R1 a 0 {1}k", "complete numeric field"),
        ("R1 {1} 0 1k", "numeric value position"),
        (".model {2} D", "numeric value position"),
        (
            ".subckt bad a gain=1\nR1 a 0 {oops}\n.ends",
            "unknown parameter",
        ),
        (
            ".subckt bad a gain=1\nR1 a 0 {gain}\n.ends\nX1 a bad gain=1 gain=2",
            "duplicate",
        ),
        (
            ".subckt bad a\n.param k=1\nR1 a 0 {k}\n.ends\nX1 a bad k=3",
            "private",
        ),
        (
            ".subckt bad a k=1\nR1 a 0 {k}\n.ends\nX1 a bad k=-1",
            "positive",
        ),
        (
            ".subckt bad a k=1\nR1 a 0 {k}\n.ends\nX1 a bad k={k}",
            "unknown parameter",
        ),
        (
            ".subckt bad a k=1\nR1 a 0 {k}\n.ends\nX1 a bad extra=2",
            "unknown or private",
        ),
        (
            ".subckt bad a\nR1 a 0 {share}\n.ends\n.subckt parent p share=1\nXleaf p bad\n.ends",
            "unknown parameter",
        ),
        (".include vendor.lib\n.param k=1", "unsupported directive"),
        (".param k=1\n.end\n.param z=1", "after .end"),
    ] {
        let deck = format!("bad\n{part}\nV1 a 0 1\n.op\n.end");
        for err in [check(&deck).unwrap_err(), solve(&deck).unwrap_err()] {
            assert!(err.contains(expected), "{part} => {err}");
        }
    }
}

#[test]
fn limits_bound_expensive_or_deep_inputs() {
    let many = (1..=129).map(|i| format!("p{i}=1 ")).collect::<String>();
    for (body, expected) in [
        (
            format!("k={}1{}", "(".repeat(1000), ")".repeat(1000)),
            "nesting",
        ),
        (format!("k={}1", "-".repeat(1000)), "nesting"),
        (format!("k={}1", "1+".repeat(130)), "terms"),
        (many, "128 parameters"),
        (
            (0..40).map(|i| format!("p{i}=p{} ", i + 1)).collect(),
            "dependencies",
        ),
    ] {
        let deck = format!("limit\n.param {body}\nV1 a 0 1\n.op\n.end");
        assert!(check(&deck).unwrap_err().contains(expected));
    }
}

#[test]
fn pulse_sine_switch_gain_and_temperature_inside_a_parameterized_subcircuit() {
    let deck = "wiring
.param tcase=67
.temp {tcase}
V1 v 0 5
Xfast v a b probe drive=2
Xslow v c d probe
.subckt probe supply out sense params: drive=1 tau=1u
Vgate ctl 0 PULSE(0 {drive} 0 10n 10n {tau} {2*tau})
Vsin ac 0 SIN(0 {drive} {1/(2*tau)})
S1 supply out ctl 0 sw
.model sw VSWITCH RON=1 ROFF=1000 VOFF=0V VON={drive}
R1 out 0 1 tc1={.001}
G1 0 sense ac 0 {drive*1m}
R2 sense 0 1k
.ends
.tran 100n 900n
.end";
    let report = solve(deck).unwrap();
    assert_eq!(report.temperature_c, 67.);
    let Tran { data, time_s } = &report.analyses[0] else {
        panic!()
    };
    let i = time_s
        .iter()
        .position(|t| (t - 500e-9).abs() < 1e-14)
        .unwrap();
    for (node, value) in [
        ("a", 5. * 1.04 / 2.04),
        ("b", 4.),
        ("c", 5. * 1.04 / 2.04),
        ("d", 1.),
    ] {
        assert!(
            (data.voltages_v[node][i] - value).abs() < 1e-8,
            "{node} {:?}",
            data.voltages_v[node]
        );
    }
}

#[test]
fn malformed_assignments_and_behavioral_sources_are_never_silently_dropped() {
    for (body, error) in [
        (".param k=1,", "trailing comma"),
        (".param k=1, j=2, ", "trailing comma"),
        (".param k=1,,j=2", "invalid"),
        (
            ".param x=3\nEamp out 0 VALUE {V(in)*{unknown}}",
            "unknown parameter",
        ),
        (
            ".param x=3\nGamp out 0 VALUE = {V(in,out,0)}",
            "expected V(node)",
        ),
    ] {
        let d = format!("invalid\nV1 in 0 1\n{body}\n.op\n.end");
        let actual = check(&d).unwrap_err();
        assert!(actual.contains(error), "{actual}");
    }
}

#[test]
fn repeated_parameter_evaluations_have_a_shared_budget() {
    let expr = format!("{}1", "1+".repeat(110));
    let mut netlist = format!("bounded\nV1 a 0 1\n.subckt leaf p\nR1 p 0 {{{expr}}}\n.ends\n");
    for i in 0..5000 {
        netlist.push_str(&format!("X{i} a leaf\n"));
    }
    netlist.push_str(".op\n.end");
    let err = check(&netlist).unwrap_err();
    assert!(err.contains("parameter expansion exceeds"), "{err}");
}

#[test]
fn control_node_named_value_is_not_a_behavioral_directive() {
    let input = "Node literally named value
.param gain=3
V1 value 0 2
E1 out 0 value 0 {gain}
.op
.end";
    assert_eq!(voltage(input, "out"), 6.);
}

#[test]
fn behavioral_sources_bind_nested_probes_and_parameters_per_instance() {
    let deck = "Parameter and probe scopes
V1 high 0 4
V2 low 0 1
Xa high low y1 z1 top threshold=1
Xb low high y2 z2 top threshold=2
.subckt top pos neg y z params: threshold=3
Xnested pos neg y z response limitval={threshold}
.ends
.subckt response p n y z params: limitval=1 gain=2
.param base={gain*1.5}
Eraw diff 0 VALUE = {V(p,n)}
Eout y 0 VALUE {{IF(V(diff) >= {limitval},
+ V(p, n) * {gain+1}, {base})}}
Gsense 0 z value={V(diff) * {gain*1m}}
R1 z 0 1k
.ends
.op
.end";
    let report = solve(deck).unwrap();
    let Op { data } = &report.analyses[0] else {
        panic!()
    };
    for (node, expected) in [
        ("Xa:Xnested:diff", 3.),
        ("Xb:Xnested:diff", -3.),
        ("y1", 9.),
        ("y2", 3.),
        ("z1", 6.),
        ("z2", -6.),
    ] {
        assert!(
            (data.voltages_v[node][0] - expected).abs() < 1e-8,
            "{node} {:?}",
            data.voltages_v
        );
    }
}

#[test]
fn current_sense_uses_local_forward_reference_in_each_instance() {
    let deck = "Scoped CCVS
Vdd rail 0 4
X1 rail a mirror sense=2k
X2 rail b mirror sense=4k
.subckt mirror in out params: sense=1k
Hstage out 0 vSENSE {sense}
Vsense in tap 0
R1 tap 0 1k
.ends
.op
.end";
    assert!((voltage(deck, "a") - 8.).abs() < 1e-10);
    assert!((voltage(deck, "b") - 16.).abs() < 1e-10);
    let missing = deck
        .replace("Vsense in tap", "Vother in tap")
        .replace("Vdd rail", "Vsense rail");
    assert!(check(&missing).unwrap_err().contains("same scope"));
}

#[test]
fn transmission_and_initial_state_statements_are_bound_to_the_subcircuit() {
    let deck = "Scope of T and IC
Vin p 0 1
Xwire p q line z=50 td=1u
.subckt line a b params: z=10 td=10u
Rsrc a src {z}
T1 src 0 tap 0 Z0={z} TD={td}
Rload tap 0 {z}
R1 tap b 1k
C1 b 0 1n
.ic V(b) {0.2+0.1}
.ends
.tran 10n 2u
.end";
    check(deck).unwrap();
    assert!(
        check(&deck.replace("V(b)", "V(unknown)"))
            .unwrap_err()
            .contains("unknown .ic")
    );
    assert!(
        check(&deck.replace("V(b)", "V(0)"))
            .unwrap_err()
            .contains(".ic")
    );
}

#[test]
fn behavioral_probes_are_checked_even_in_unused_scopes() {
    let net = "bad\nV1 a 0 1\n.subckt f p\nE1 p 0 VALUE {V(X1:tap,0)}\n.ends\n.op\n.end";
    assert!(check(net).unwrap_err().contains("invalid VALUE probe"));
    for invalid in [
        "V({p})",
        "V(0,)",
        "V(a,b,c)",
        "V(a)+",
        "{1/0}",
        "V(a)}suffix{0",
    ] {
        let d = net.replace("V(X1:tap,0)", invalid);
        assert!(check(&d).is_err(), "{invalid}");
    }
    let nested = format!("{}1{}", "{".repeat(100), "}".repeat(100));
    assert!(
        check(&net.replace("V(X1:tap,0)", &nested))
            .unwrap_err()
            .contains("nesting")
    );
}
