//! Synthetic netlists for exported passive, TABLE and subcircuit syntax.
use circuitcraft::{AnalysisResult as A, Backend, check, solve_with_backend, trace};
use serde_json::json;

const BACKENDS: [Backend; 2] = [Backend::Dense, Backend::Sparse];

fn close(actual: f64, expected: f64) {
    assert!((actual - expected).abs() < 1e-10, "{actual} vs {expected}");
}

#[test]
fn inductor_ic_does_not_override_the_bias_current() {
    let deck = "Coils in series
V1 in 0 1
R1 in a 4
L1 a b 10u IC=-80m TC=0,0
L2 b 0 20u IKNEE=250m ic=0 LRATIO=.4
.tran 100n 1u
.end";
    let request = json!({
        "netlist": deck, "integration": "gear", "currents": ["L1", "L2"]
    })
    .to_string();
    for backend in BACKENDS {
        let report = solve_with_backend(deck, backend).unwrap();
        let [A::Tran { data, .. }] = report.analyses.as_slice() else {
            panic!()
        };
        let gear = trace::solve_with_backend(&request, backend).unwrap();
        for currents in [&data.currents_a, &gear.traces.currents_a] {
            for name in ["L1", "L2"] {
                assert_eq!(currents[name].len(), 11);
                for &current in &currents[name] {
                    close(current, 0.25);
                }
            }
        }
    }
}

#[test]
fn device_ic_still_checks_numbers_duplicates_and_device_type() {
    for part in [
        "L1 x 0 10u IC=",
        "L1 x 0 10u IC=bad",
        "L1 x 0 10u IC=1e500",
        "L1 x 0 10u IC=0 ic=0",
        "L1 x 0 10u IKNEE=1 LRATIO=.2 IC=1m IC=-1m",
        "L1 x 0 10u IKNEE=1 LRATIO=.2 IC=bad",
        "L1 x 0 10u IKNEE=1 IC=0",
        "R1 x 0 10 IC=0",
    ] {
        let deck = format!("Invalid device IC\nI1 0 x 1m\n{part}\n.tran 100n 1u\n.end");
        assert!(check(&deck).is_err(), "accepted {part}");
    }
    assert!(
        check("Unsupported UIC\nI1 0 x 1m\nL1 x 0 10u IC=1m\n.tran 100n 1u UIC\n.end").is_err()
    );
}

#[test]
fn flat_and_space_delimited_tables_have_the_same_transfer_and_slope() {
    let deck = "Transfer formats
V1 x 0 DC .5 AC 2
Eflat y 0 TABLE {V(x)} = (-1,-4, 0,2,
+ 2,-2)
Gspace 0 z TABLE {V(x)} ((-1 -4m)(0 2m) (2 -2m))
R1 z 0 1k
Epairs w 0 TABLE {V(x)} (-1 -4), (0 2), (2 -2)
.op
.ac lin 1 1k 1k
.dc V1 -2 3 .5
.end";
    for backend in BACKENDS {
        let report = solve_with_backend(deck, backend).unwrap();
        let [
            A::Op { data: op },
            A::Ac { data: ac, .. },
            A::Dc { data: dc, .. },
        ] = report.analyses.as_slice()
        else {
            panic!()
        };
        for node in ["y", "z", "w"] {
            close(op.voltages_v[node][0], 1.);
            close(ac.voltages_v[node][0][0], -4.);
            let expected = [-4., -4., -4., -1., 2., 1., 0., -1., -2., -2., -2.];
            assert_eq!(dc.voltages_v[node].len(), expected.len());
            for (&actual, target) in dc.voltages_v[node].iter().zip(expected) {
                close(actual, target);
            }
        }
    }
}

#[test]
fn tables_require_complete_unambiguous_pairs_and_finite_slopes() {
    for points in [
        "(0,1,2)",
        "(0,1,2,3,)",
        "(0,1,,2,3)",
        "(0 1 2 3)",
        "(0,1,2 3)",
        "(0,1,2,3) (4 5)",
        "(0 1) (2)",
        "(0 1) (2 3 4)",
        "(0 1),, (2 3)",
        "(0 1) (0 2)",
        "(0,1,-1,2)",
        "(0,1,1,1e500)",
        "(0 -1e308) (1 1e308)",
    ] {
        let deck = format!("Bad table\nV1 x 0 1\nE1 y 0 TABLE {{V(x)}} {points}\n.op\n.end");
        assert!(check(&deck).is_err(), "accepted {points}");
    }
}

#[test]
fn repeated_instance_marker_preserves_caller_values_and_other_instances() {
    let deck = "Instance marker
.param base=2
V1 x 0 .5
X1 x a stage PARAMS:
+ params: gain={base+2}, offset=-.5
x2 x b stage params: PARAMS: gain=6
X3 x c stage
.subckt stage p q PARAMS: gain=1 offset=.25
E1 q 0 VALUE {V(p)*gain + offset}
.ends
.op
.end";
    for backend in BACKENDS {
        let report = solve_with_backend(deck, backend).unwrap();
        let [A::Op { data }] = report.analyses.as_slice() else {
            panic!()
        };
        close(data.voltages_v["a"][0], 1.5);
        close(data.voltages_v["b"][0], 3.25);
        close(data.voltages_v["c"][0], 0.75);
    }
}

#[test]
fn repeated_marker_is_limited_to_the_start_of_x_overrides() {
    for (instance, definition) in [
        ("PARAMS: PARAMS:", "gain=1"),
        ("PARAMS: PARAMS: PARAMS: gain=2", "gain=1"),
        ("PARAMS: gain=2 PARAMS: offset=1", "gain=1 offset=0"),
        ("PARAMS: PARAMS: gain=1 gain=2", "gain=1"),
        ("PARAMS: PARAMS: unknown=2", "gain=1"),
        ("PARAMS: PARAMS: gain=1/0", "gain=1"),
        ("", "PARAMS: PARAMS: gain=1"),
    ] {
        let deck = format!(
            "Bad markers\nV1 x 0 1\nX1 x y stage {instance}\n.subckt stage p q {definition}\nE1 q 0 p 0 {{gain}}\n.ends\n.op\n.end"
        );
        assert!(check(&deck).is_err(), "accepted {instance} / {definition}");
    }
}
