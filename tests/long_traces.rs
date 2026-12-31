//! Capture controls cannot remove integration boundaries or warm-up history.
use circuitcraft::{Backend, trace};
use serde_json::json;

#[test]
fn cropped_traces_preserve_history_tail_and_omitted_peaks() {
    for method in ["gear", "tr_bdf2"] {
        let mut req = json!({
            "netlist": "ramp\nV1 in 0 PWL(0 0 0.11m 1 0.525m 5 0.53m 1)\nR1 in out 1k\nC1 out 0 100n\n.tran 10u 1m\n.end",
            "voltages": ["in","out"], "currents":["C1"],"integration":method
        });
        let full = trace::solve(&req.to_string()).unwrap();
        req["capture"] = json!({"start_s":0.00025, "end_s":0.00085, "stride":13});
        let part = trace::solve(&req.to_string()).unwrap();
        let start = full.time_s.partition_point(|&t| t < 0.0002499);
        let last = full.time_s.partition_point(|&t| t <= 0.0008501) - 1;
        let keep: Vec<_> = (start..=last)
            .filter(|k| (k - start) % 13 == 0 || *k == last)
            .collect();
        assert_eq!(part.check.grid_samples, Some(full.time_s.len()));
        assert_eq!(part.check.samples, keep.len());
        assert_eq!(part.time_s.len(), keep.len());
        for (j, &k) in keep.iter().enumerate() {
            assert_eq!(part.time_s[j], full.time_s[k]);
            assert_eq!(
                part.traces.voltages_v["out"][j],
                full.traces.voltages_v["out"][k]
            );
            assert_eq!(
                part.traces.currents_a["C1"][j],
                full.traces.currents_a["C1"][k]
            );
        }
        assert!(part.traces.voltages_v["in"].iter().all(|v| *v < 4.99));
        let bounds = part.extrema.unwrap();
        assert!((bounds["V(in)"].max - 5.).abs() < 1e-9);
        assert!((bounds["V(in)"].max_time_s - 0.000525).abs() < 1e-12);
        assert!(bounds["I(C1)"].min < 0.);
    }
}

#[test]
fn long_grid_is_opt_in_bounded_and_never_silently_truncated() {
    let mut request: serde_json::Value =
        serde_json::from_str(include_str!("../examples/analog/long-trace.json")).unwrap();
    let raw = request.to_string();
    let chk = trace::check_with_backend(&raw, Backend::Sparse).unwrap();
    assert_eq!(chk.grid_samples, Some(250001));
    assert_eq!(chk.samples, 151);
    for capture in [
        serde_json::Value::Null,
        json!({"stride":0}),
        json!({"stride":1}),
        json!({"start_s":0.251}),
        json!({"end_s":0.251}),
        json!({"start_s":0.247,"end_s":0.24}),
        json!({"end_s":1e-7}),
        json!({"end_s":-0.1}),
        json!({"start_s":-0.3}),
        json!({"strides":3}),
    ] {
        request["capture"] = capture;
        assert!(trace::check(&request.to_string()).is_err());
    }
    request["capture"] = json!({"stride":999});
    request["netlist"] = json!("too long\nV1 in 0 1\nR1 in out 10k\nC1 out 0 1u\n.tran 1u 1\n.end");
    assert!(
        trace::check(&request.to_string())
            .unwrap_err()
            .contains("1000000")
    );
}

#[test]
fn exact_grid_limits_allow_roundoff_but_count_extra_breakpoints() {
    // Both decimal ratios round up by one ulp as f64.
    let mut req = json!({
        "netlist": "grid\nV1 in 0 1\nR1 in 0 1k\n.tran 1e-7 0.0099999\n.end",
        "voltages": ["in"]
    });
    let ordinary = trace::check(&req.to_string()).unwrap();
    assert_eq!(ordinary.samples, 100_000);
    assert_eq!(ordinary.grid_samples, None);

    req["capture"] = json!({"stride": 20});
    req["netlist"] = json!("grid\nV1 in 0 1\nR1 in 0 1k\n.tran 1e-7 0.0999999\n.end");
    let long = trace::check(&req.to_string()).unwrap();
    assert_eq!(long.grid_samples, Some(1_000_000));
    assert_eq!(long.samples, 50_001);

    for netlist in [
        "extra step\nV1 in 0 1\nR1 in 0 1k\n.tran 1e-7 0.1\n.end",
        "extra corner\nV1 in 0 PWL(0 0 50n 1)\nR1 in 0 1k\n.tran 1e-7 0.0999999\n.end",
    ] {
        req["netlist"] = json!(netlist);
        assert!(
            trace::check(&req.to_string())
                .unwrap_err()
                .contains("1000000")
        );
    }
}
