//! Self-contained behavioral and passive compatibility checks.
use circuitcraft::{AnalysisResult as A, Backend, check, solve_with_backend, trace};
use serde_json::json;

const BACKENDS: [Backend; 2] = [Backend::Dense, Backend::Sparse];

fn close(actual: f64, expected: f64) {
    assert!((actual - expected).abs() < 1e-10, "{actual} vs {expected}");
}

#[test]
fn table_interpolates_clamps_and_scales_the_signed_small_signal() {
    let deck = "Bipolar sensor
Vref ref 0 1
Va a 0 DC .75 AC 1
X1 a ref y z fixed sensor scale=2
.subckt sensor p n output drain bias params: scale=1
Elookup output 0 TABLE {abs(V(p,n)) * ScAlE}
+ ((0,1)(1,3) (3,-1))
Glookup drain 0 TABLE = {V(output)} = (-1,-2m) (3,2m)
Rload drain 0 1k
Eref bias 0 TABLE {v(p,n)} ((1.25,25m))
.ends
.op
.ac lin 1 1k 1k
.dc Va -1 3 .25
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
        close(op.voltages_v["y"][0], 2.);
        close(op.voltages_v["z"][0], -1.);
        close(ac.voltages_v["y"][0][0], -4.);
        close(ac.voltages_v["z"][0][0], 4.);
        close(ac.currents_a["G:X1:Glookup"][0][0], -4e-3);
        close(ac.voltages_v["fixed"][0][0], 0.);
        for (i, &v) in dc.voltages_v["y"].iter().enumerate() {
            let x = (-2. + i as f64 * 0.25).abs() * 2.;
            let y = if x < 1. {
                1. + 2. * x
            } else {
                (5. - 2. * x).max(-1.)
            };
            close(v, y);
            close(dc.voltages_v["z"][i], 1. - y);
            close(dc.voltages_v["fixed"][i], 0.025);
        }
    }
}

#[test]
fn table_and_absolute_value_use_defined_slopes_at_corners() {
    for (x, dy, da) in [
        (-1., 0., -1.),
        (0., 0., 0.),
        (1., -2., 1.),
        (2., 0., 1.),
        (3., 0., 1.),
    ] {
        let deck = format!(
            "Corners\nV1 x 0 DC {x} AC 1\nE1 y 0 TABLE {{V(x)}} (0,0)(1,1)(2,-1)\nE2 a 0 VALUE {{ABS(V(x))}}\n.ac lin 1 1 1\n.end"
        );
        let report = solve_with_backend(&deck, Backend::Auto).unwrap();
        let [A::Ac { data, .. }] = report.analyses.as_slice() else {
            panic!()
        };
        close(data.voltages_v["y"][0][0], dy);
        close(data.voltages_v["a"][0][0], da);
    }
}

#[test]
fn two_input_poly_orders_all_terms_and_differentiates_repeated_factors() {
    let deck = "Quadratic transducer
V1 a 0 DC 3 AC 1
V2 b 0 DC 1 AC 2
V3 c 0 DC -2 AC 4
E1 out 0 POLY(2) a b c b 1 2 3 4 5 6
G1 0 tap POLY(2) a b c b 0 0 0 0 -2m
R1 tap 0 500
.op
.ac lin 1 1k 1k
.end";
    for backend in BACKENDS {
        let report = solve_with_backend(deck, backend).unwrap();
        let [A::Op { data: op }, A::Ac { data: ac, .. }] = report.analyses.as_slice() else {
            panic!()
        };
        // x=2, y=-3. The AC directions are dx=-1, dy=2.
        close(op.voltages_v["out"][0], 36.);
        close(ac.voltages_v["out"][0][0], -49.);
        close(op.voltages_v["tap"][0], 6.);
        close(ac.voltages_v["tap"][0][0], -7.);
    }
}

#[test]
fn current_control_and_product_bind_to_each_instance_during_gear() {
    let deck = "Nested product
V1 input 0 PWL(0 0 1u 2)
X1 input small gain params: weight=2
X2 input large gain PARAMS:
.subckt gain a z weight=3
F1 0 sum vmeas {weight}; local forward reference
R1 sum 0 1k
Vmeas a local 0V
R2 local 0 1k
Eout z 0 poly (2) a 0 sum 0 0 0 0 0 {factor}
.param factor=0.5
.ends
.tran 50n 1u
.end";
    let request = json!({"netlist":deck,"integration":"gear","voltages":["small","large"],"currents":["F:X1:F1","F:X2:F1"]}).to_string();
    for backend in BACKENDS {
        let preview = trace::check_with_backend(&request, backend).unwrap();
        let result = trace::solve_with_backend(&request, backend).unwrap();
        assert_eq!(preview.samples, 21);
        for (i, &t) in result.time_s.iter().enumerate() {
            let x = t * 2e6;
            close(result.traces.voltages_v["small"][i], x * x);
            close(result.traces.voltages_v["large"][i], 1.5 * x * x);
            close(result.traces.currents_a["F:X1:F1"][i], 2e-3 * x);
            close(result.traces.currents_a["F:X2:F1"][i], 3e-3 * x);
        }
    }
}

#[test]
fn series_resistance_does_not_swamp_a_storage_nodes_only_dc_path() {
    let deck = "Isolated sample
V1 source 0 0.8
D1 sample source sense
.model sense D(IS=3e-15 N=.2 RS=.01 TT=20p)
C1 sample 0 5u IC=0 TC=0,0
.tran .5u 3u
.end";
    for backend in BACKENDS {
        let report = solve_with_backend(deck, backend).unwrap();
        let [A::Tran { data, .. }] = report.analyses.as_slice() else {
            panic!()
        };
        for &v in &data.voltages_v["sample"] {
            close(v, 0.8);
        }
        assert!(data.currents_a["D1"][0].abs() < 1e-24);
    }
}

#[test]
fn comma_tc_coefficients_follow_temperature_and_capacitor_ic_needs_uic() {
    let deck = "Passives
I1 0 out 1m
R1 out 0 1k TC=1m,20u; quadratic drift
C1 out 0 1u IC=2, TC=0,0
.temp 37
.op
.end";
    for backend in BACKENDS {
        let report = solve_with_backend(deck, backend).unwrap();
        let [A::Op { data }] = report.analyses.as_slice() else {
            panic!()
        };
        close(data.voltages_v["out"][0], 1.012);
    }
}

#[test]
fn malformed_tables_polynomials_and_controls_fail_even_when_unused() {
    for body in [
        "E1 z 0 TABLE {V(p)}",
        "E1 z 0 TABLE {V(p)} ((1,2)",
        "E1 z 0 TABLE {V(p)} (1,2),",
        "E1 z 0 TABLE {V(p)} (1,2)(1,3)",
        "E1 z 0 TABLE {V(p)} (2,0)(0,2)",
        "G1 z 0 TABLE {V(p)} (0,1)(1,1e500)",
        "G1 z 0 TABLE {V(p)} (0,-1e308)(1,1e308)",
        "E1 z 0 TABLE {V(p)} (1,2) suffix",
        "G1 z 0 VALUE {V(p)*Missing}",
        "G1 z 0 VALUE {ABS(V(p),3)}",
        "F1 z 0 Vtop 2",
        "F1 z 0 I1 2\nI1 p 0 1m",
        "E1 z 0 poly(2) p 0 p 0",
        "E1 z 0 poly(2) p 0 p 0 1 2 3 4 5 6 7",
        "G1 z 0 poly(2) p 0 {1} 0 1",
        "R1 z 0 100 TC1=1 TC=0,0",
        "R1 z 0 100 TC2=1 TC=0,0",
        "C1 z 0 1n IC=2 IC=0",
        "C1 z 0 1n TC=0,bad",
    ] {
        let deck = format!("Bad model\nVtop n 0 1\n.subckt unused p\n{body}\n.ends\n.op\n.end");
        assert!(check(&deck).is_err(), "accepted {body}");
    }
}

#[test]
fn paired_poly_and_direct_current_probes_preserve_local_names_and_polarity() {
    let deck = "sensors
Vtest in 0 DC 2 AC 1
X1 in a b y sensor
X2 in c d z sensor
.subckt sensor p a b m
Vprobe p n 0
R1 n 0 1k
Eread a 0 VALUE={ I( vPROBE ) }
Gread 0 b VALUE {I(Vprobe)}
R2 b 0 1k
Emul m 0 POLY(2) (a,0) (b,0) 0 0 0 0 1
.ends
.op
.ac lin 1 100 100
.end";
    for backend in BACKENDS {
        let r = solve_with_backend(deck, backend).unwrap();
        let [A::Op { data: dc }, A::Ac { data: ac, .. }] = r.analyses.as_slice() else {
            panic!()
        };
        close(dc.voltages_v["a"][0], 0.002);
        close(dc.voltages_v["d"][0], 2.);
        close(dc.voltages_v["y"][0], 0.004);
        close(ac.voltages_v["z"][0][0], 0.004);
        close(dc.currents_a["G:X1:Gread"][0], 0.002);
    }
    for bad in [
        "I(Vtest)",
        "I(Vprobe,R1)",
        "I(R1)",
        "I(Vtest)+1",
        "I(V:X1:Vprobe)+1",
    ] {
        assert!(check(&deck.replace("I(Vprobe)", bad)).is_err());
    }
    assert!(check(&deck.replace("(a,0)", "(a,0,0)")).is_err());
}

#[test]
fn scoped_current_probes_follow_instances_for_tr_bdf2_and_gear_transients() {
    // Pin and independent source deliberately share a name. Forward references
    // must bind the local component, including through nested dynamic braces.
    let deck = "Nested current probes
Vdrive src 0 PWL(0 0 1u 2)
Vprobe decoy 0 0
Rdummy decoy 0 100
Xfirst src a y wrapper load=1k
Xsecond src b z wrapper load=2k
.subckt wrapper in out mirror params: load=250
Xinner in out mirror sensor r={load}
.ends
.subckt sensor vProbe out mirror params: r=500
Eamp out 0 VALUE {IF(i ( vPROBE )>0, {1k*I(Vprobe)}*V(vProbe),0)}
Gread 0 mirror TABLE {2*I(vprobe)} = (0,0) (5m,10m)
Rread mirror 0 1k
Vprobe vProbe sense 0
Rload sense 0 {r}
.ends
.tran 50n 1u
.end";
    for backend in BACKENDS {
        for gear in [false, true] {
            let mut request = json!({"netlist":deck,"voltages":["a","b","y","z"],"currents":["G:Xsecond:Xinner:Gread"]});
            if gear {
                request["integration"] = json!("gear");
            }
            let r = trace::solve_with_backend(&request.to_string(), backend).unwrap();
            assert_eq!(r.time_s.len(), 21);
            for (i, &t) in r.time_s.iter().enumerate() {
                let x = t * 2e6;
                close(r.traces.voltages_v["a"][i], x * x);
                close(r.traces.voltages_v["b"][i], 0.5 * x * x);
                close(r.traces.voltages_v["y"][i], 4. * x);
                close(r.traces.voltages_v["z"][i], 2. * x);
                close(r.traces.currents_a["G:Xsecond:Xinner:Gread"][i], 2e-3 * x);
            }
        }
    }
}

#[test]
fn current_probe_scope_is_validated_in_unused_definitions_and_inactive_arms() {
    for bad in [
        "I()",
        "I(V1,0)",
        "I(V1 V2)",
        "I({source})",
        "I(R1)",
        "I(E1)",
        "I(I1)",
        "I(Vtop)",
        "I(Vmissing)",
        "I(V:X1:V1)",
        "I(v1)+I(Vtop)",
    ] {
        let deck = format!(
            "Unused subcircuit
Vtop p 0 1
.subckt unused x
E1 y 0 VALUE {{IF(0,{bad},1)}}
V1 x n 0
R1 n 0 1k
I1 n 0 1u
.ends
.op
.end"
        );
        assert!(check(&deck).is_err(), "accepted {bad}");
    }
    let cross = "Cross-hierarchy reference
Vdrive p 0 1
X1 p sensor
.subckt sensor x
Vprobe x n 0
R1 n 0 1k
.ends
Eout out 0 TABLE {1k*I(V:X1:Vprobe)} (0,0) (1,2)
.op
.end";
    assert!(check(cross).is_err());
}
