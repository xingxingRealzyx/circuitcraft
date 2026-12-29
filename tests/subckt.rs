use circuitcraft::{AnalysisResult::*, solve};
use sha2::{Digest, Sha256};

#[test]
fn forward_nested_instances_isolate_internal_nodes_and_preserve_input_digest() {
    let input = "\u{feff}Cascade\r\n* Xfake ignored
V1 IN 0 8
XA IN Out Gain
Xb Out B GAIN
.sUbCkT gain p q
Xz P q half
.eNdS GAIN
.subckt HALF a b
R1 a tap 1k
R2 tap 0 1k
E1 b 0 tap 0 1
.ends
.op
.end";
    let result = solve(input).unwrap();
    assert_eq!(result.input_sha256, format!("{:x}", Sha256::digest(input)));
    let Op { data } = &result.analyses[0] else {
        panic!()
    };
    assert_eq!(data.voltages_v["XA:Xz:tap"], [4.]);
    assert_eq!(data.voltages_v["Xb:Xz:tap"], [2.]);
    assert_eq!(data.voltages_v["B"], [2.]);
    assert_eq!(data.currents_a["R:XA:Xz:R1"], [0.004]);
    assert_eq!(data.currents_a["R:Xb:Xz:R1"], [0.002]);
    assert!(!data.voltages_v.contains_key("0"));
}

#[test]
fn local_models_shadow_globals_and_do_not_leak_into_callees() {
    let input = "clamps
V1 n 0 0.2
X1 n A
X2 n B
D0 n 0 dd
.subckt A p
D1 p 0 DD
Xb p B
.model dd D(IS=1p N=1)
.ends
.subckt B q
D1 q 0 dD
.ends
.model DD D(IS=1n N=1)
.op
.end";
    let report = solve(input).unwrap();
    let Op { data } = &report.analyses[0] else {
        panic!()
    };
    let i = &data.currents_a;
    assert_eq!(i["D:X1:Xb:D1"], i["D0"]);
    assert_eq!(i["D:X2:D1"], i["D0"]);
    assert!((i["D:X1:D1"][0] * 1000. - i["D0"][0]).abs() < 1e-16);
}

#[test]
fn local_sources_allow_pwl_and_explicit_hierarchical_sweep() {
    let report = solve(
        "internal source
X1 out supply
.subckt supply port
Vbias n 0 DC 5 PWL(0 0, 2u 1)
L1 n m 1m
R1 m port 1k
C1 port 0 1u
I1 port 0 1m
.ends
.dc v:x1:vbias 1 3 1
.end",
    )
    .unwrap();
    let Dc { data, unit, .. } = &report.analyses[0] else {
        panic!()
    };
    assert_eq!(*unit, "V");
    assert_eq!(data.voltages_v["out"], [0., 1., 2.]);
}

#[test]
fn active_devices_rewrite_all_terminals_without_touching_parameters() {
    let deck = "active
V1 rail 0 5
V2 input 0 0.1
X1 RAIL input output active
.subckt active hi drive out
M1 hi drive 0 0 n1 W=2u L=1u
Q1 hi drive 0 q1
A1 out drive out hi 0 a1
R1 out 0 10k
.model N1 NMOS(LEVEL=1 VTO=0.8 KP=2m)
.model Q1 NPN(BF=100)
.model A1 OPAMP(AOL=100 ROUT=5 GBW=1meg)
.ends
.op
.end";
    let report = solve(deck).unwrap();
    let Op { data } = &report.analyses[0] else {
        panic!()
    };
    assert!(data.currents_a.contains_key("M:X1:M1"));
    assert!(data.currents_a.contains_key("Q:X1:Q1"));
    assert!(data.currents_a.contains_key("A:X1:A1"));
    assert!((data.voltages_v["output"][0] - 0.099).abs() < 0.001);
}

#[test]
fn rejects_invalid_scopes_even_when_unused() {
    for (body, error) in [
        ("X1 a missing", "unknown subcircuit"),
        (".ends", "unexpected .ends"),
        (".subckt f p\nR1 p 0 1k\n.ends g", "expected .ends"),
        (".subckt f p\n.subckt g q", "nested .subckt"),
        (".subckt f p P", "duplicate subcircuit pin"),
        (".subckt f p 0", "invalid"),
        (".subckt f p PARAMS: 9k=3", "invalid"),
        (
            ".subckt f p\nR1 p 0 1k\n.ends\nX1 a f r=2",
            "unknown or private parameter",
        ),
        (".subckt f p\nR1 p 0 1k\n.ends\nX1 a b f", "expects 1 pins"),
        (
            ".subckt f p\nR1 p 0 1k\n.ends\nX1 a f\nx1 a f",
            "duplicate element",
        ),
        (
            ".subckt f p\nR1 p 0 1k\n.ends\n.subckt F q\nRa q 0 1k\n.ends",
            "duplicate subcircuit",
        ),
        (
            ".subckt f p\nR1 p 0 1k\n.ends\nX1 a f\nR:XA:R1 a 0 1k",
            "invalid",
        ),
        (".subckt f p\nX1 p F\n.ends", "recursive"),
        (
            ".subckt f p\nX1 p g\n.ends\n.subckt g p\nX2 p F\n.ends",
            "recursive",
        ),
        (".subckt f p\nR1 p 0 -2\n.ends", "positive"),
        (".subckt f p\nD1 p 0 undef\n.ends", "unknown model"),
        (
            ".subckt f p\nD1 p 0 dd\n.model dd D\n.model DD D\n.ends",
            "duplicate model",
        ),
        (".subckt f p\nR1 p 0 1k\n.tran 1u 1m\n.ends", "directive"),
        (".subckt f p\n.include unsafe\n.ends", "directive"),
        (
            ".subckt f p\nR1 p 0 1k\n.ends\n.end\nXlate a f",
            "after .end",
        ),
    ] {
        let deck = format!("bad\nV1 a 0 1\n{body}\n.op\n.end");
        let actual = solve(&deck).unwrap_err();
        assert!(actual.contains(error), "{body} got {actual}");
    }
}

#[test]
fn bounded_acyclic_expansion() {
    for (depth, fanout, expected) in [(33, 1, "nesting"), (16, 2, "32768")] {
        let mut deck = String::from("too large\nX1 in f0\nV1 in 0 1\n");
        for n in 0..depth {
            deck.push_str(&format!(".subckt f{n} p\n"));
            if n + 1 == depth {
                deck.push_str("R1 p 0 1k\n");
            } else {
                for i in 0..fanout {
                    deck.push_str(&format!("X{i} p f{}\n", n + 1));
                }
            }
            deck.push_str(".ends\n");
        }
        deck.push_str(".op\n.end");
        let error = solve(&deck).unwrap_err();
        assert!(error.contains(expected), "{error}");
    }
}

#[test]
fn flat_input_keeps_colons_available() {
    let report = solve("ordinary\nV1 n:0 0 1\nR:1 n:0 0 1k\n.op\n.end").unwrap();
    let Op { data } = &report.analyses[0] else {
        panic!()
    };
    assert_eq!(data.currents_a["R:1"], [0.001]);
}
