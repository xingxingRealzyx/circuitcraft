use circuitcraft::{AnalysisResult, Backend, solve_with_backend, trace};
use serde_json::json;
use std::process::Command;

#[test]
fn exact_subset_includes_source_edges_and_preserves_case() {
    let net =
        "edge\nV1 IN 0 PULSE(0 1 1u 1u 1u 4u 10u)\nR1 IN Out 1k\nC1 Out 0 1n\n.tran 2u 20u\n.end";
    let request = json!({"netlist":net,"voltages":["out"],"currents":["v1","C1"]}).to_string();
    for b in [Backend::Dense, Backend::Sparse] {
        let r = trace::solve_with_backend(&request, b).unwrap();
        let full = solve_with_backend(net, b).unwrap();
        let AnalysisResult::Tran { data, time_s } = &full.analyses[0] else {
            panic!()
        };
        assert_eq!(&r.time_s, time_s);
        assert_eq!(r.check.samples, time_s.len());
        assert_eq!(r.check.netlist_sha256, full.input_sha256);
        assert_eq!(r.traces.voltages_v.len(), 1);
        assert_eq!(r.traces.currents_a.len(), 2);
        assert_eq!(r.traces.voltages_v["Out"], data.voltages_v["Out"]);
        assert_eq!(r.traces.currents_a["V1"], data.currents_a["V1"]);
        assert_eq!(r.traces.currents_a["C1"], data.currents_a["C1"]);
    }
}
#[test]
fn larger_circuit_is_billed_by_probe_count_and_unknowns_still_checked() {
    let mut net = "many\nV1 n 0 1\n".to_string();
    for i in 0..1024 {
        net.push_str(&format!("R{i} n 0 1k\n"));
    }
    net.push_str(".tran 1u 2m\n.end");
    assert!(circuitcraft::check(&net).unwrap_err().contains("budget"));
    let names: Vec<_> = (0..1024).map(|i| format!("R{i}")).collect();
    assert!(
        trace::check(&json!({"netlist":net,"currents":names}).to_string())
            .unwrap_err()
            .contains("budget")
    );
    let out = trace::check(&json!({"netlist":net,"currents":["R1"]}).to_string()).unwrap();
    assert_eq!(out.samples, 2001);
}
#[test]
fn reject_unknown_duplicate_private_and_empty_probes() {
    let net = "probe\nV1 n 0 1\nR1 n out 10k\nD1 out 0 d\n.model d D(RS=2)\n.tran 1u 2u\n.end";
    for probes in [
        vec!["missing"],
        vec!["0"],
        vec!["OUT", "out"],
        vec![],
        vec!["@junction:D1"],
    ] {
        let input = json!({"netlist":net,"voltages":probes}).to_string();
        assert!(trace::check(&input).is_err());
        assert!(trace::solve(&input).is_err());
    }
    let extra = json!({"netlist":net.replace(".end",".op\n.end"),"voltages":["out"]});
    assert!(trace::check(&extra.to_string()).is_err());
}
#[test]
fn command_line_preflight_and_run_share_input() {
    let mut digest = None;
    for cmd in ["check-trace", "trace"] {
        let out = Command::new(env!("CARGO_BIN_EXE_circuitcraft"))
            .args([cmd, "examples/power/trace.json"])
            .output()
            .unwrap();
        assert!(out.status.success(), "{:?}", out.stderr);
        let doc: serde_json::Value = serde_json::from_slice(&out.stdout).unwrap();
        if cmd == "trace" {
            assert_eq!(Some(doc["check"].clone()), digest);
            assert_eq!(
                doc["voltages_v"]["out"].as_array().unwrap().len(),
                doc["time_s"].as_array().unwrap().len()
            );
        } else {
            digest = Some(doc);
        }
    }
}
