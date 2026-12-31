//! Long mixed transients must preserve the actual feedback trajectory. The
//! recorder may thin the report, but never a digital update or an analog edge.
use circuitcraft::{Backend, mixed};
use serde_json::{Value, json};

const CONTROL: &str = include_str!("../examples/mixed/thermostat.json");
const DIVIDER: &str = include_str!("../examples/mixed/divider.json");

#[test]
fn subset_and_window_do_not_change_closed_loop_values() {
    for backend in [Backend::Dense, Backend::Sparse] {
        let mut deck: Value = serde_json::from_str(CONTROL).unwrap();
        let full = mixed::solve_with_backend(CONTROL, backend).unwrap();
        assert!(full.capture.is_none());
        let start = 0.003271;
        let end = 0.00648;
        // Neither bound is on either grid. Analog and digital strides each
        // start at their first in-window sample, and are merged as a union.
        deck["capture"] = json!({"voltages":["SeNSe"],"currents":["iloAd"],"digital":["HEAT"],
            "start_s":start, "end_s":end, "stride":7});
        let req = deck.to_string();
        let check = mixed::check_with_backend(&req, backend).unwrap();
        let r = mixed::solve_with_backend(&req, backend).unwrap();
        assert_eq!(check.samples, r.time_s.len());
        assert_eq!(check.ticks, r.tick_indices.len());
        assert_eq!(r.analog.voltages_v.len(), 1);
        assert_eq!(r.analog.currents_a.len(), 1);
        assert_eq!(r.digital.len(), 1);
        let stats = r.capture.unwrap();
        assert_eq!(
            serde_json::to_value(check.capture).unwrap(),
            serde_json::to_value(&stats.window).unwrap()
        );
        assert!(!stats.window.algebraic);
        let times = &full.time_s;
        let first = times.partition_point(|&v| v < start);
        let last = times.partition_point(|&v| v <= end) - 1;
        let a = full.tick_indices.partition_point(|&i| i < first);
        let b = full.tick_indices.partition_point(|&i| i <= last) - 1;
        let numbers: Vec<_> = (a..=b).filter(|&i| i == b || (i - a) % 7 == 0).collect();
        assert_eq!(numbers, stats.tick_numbers);
        let aligned: Vec<_> = numbers.iter().map(|&i| full.tick_indices[i]).collect();
        let saved: Vec<_> = (first..=last)
            .filter(|i| *i == last || (i - first) % 7 == 0 || aligned.contains(i))
            .collect();
        assert_eq!(saved.len(), r.time_s.len());
        for (k, &i) in saved.iter().enumerate() {
            assert_eq!(r.time_s[k], times[i]);
            assert_eq!(
                r.analog.voltages_v["sense"][k],
                full.analog.voltages_v["sense"][i]
            );
            assert_eq!(
                r.analog.currents_a["Iload"][k],
                full.analog.currents_a["Iload"][i]
            );
        }
        for (k, &i) in numbers.iter().enumerate() {
            assert_eq!(r.time_s[r.tick_indices[k]], times[full.tick_indices[i]]);
            assert_eq!(r.digital["heat"][k], full.digital["heat"][i]);
        }
        let bits = &full.digital["heat"][a..=b];
        let activity = &stats.activity["heat"];
        assert_eq!(stats.window.clock_ticks, 81);
        assert_eq!(stats.window.grid_samples, 401);
        assert_eq!(stats.window.window_ticks, bits.len());
        assert_eq!(stats.window.window_samples, last + 1 - first);
        assert_eq!(activity.high_ticks, bits.iter().filter(|&&v| v).count());
        assert_eq!(
            activity.transitions,
            bits.windows(2).filter(|z| z[0] != z[1]).count()
        );
        let sense = &full.analog.voltages_v["sense"][first..=last];
        let bounds = &stats.extrema["V(sense)"];
        assert_eq!(
            sense.iter().copied().fold(f64::INFINITY, f64::min),
            bounds.min
        );
        assert_eq!(
            sense.iter().copied().fold(f64::NEG_INFINITY, f64::max),
            bounds.max
        );
    }
}

#[test]
fn off_clock_peaks_and_even_stride_toggles_survive_as_statistics() {
    let mut deck: Value = serde_json::from_str(DIVIDER).unwrap();
    deck["netlist"] = json!(
        "Hidden pulse\nVclock clk 0 DC 0\nV1 in 0 PWL(0 1 23u 1 23.1u 4 23.2u 1)\nR1 in 0 1k\n.tran 10u 100u\n.end"
    );
    let full = mixed::solve(&deck.to_string()).unwrap();
    deck["capture"] =
        json!({"voltages":["in","clk"],"currents":["R1"],"digital":["q"],"stride":14});
    let r = mixed::solve(&deck.to_string()).unwrap();
    let stats = r.capture.unwrap();
    assert!(stats.window.algebraic);
    assert_eq!(r.digital["q"], [false, false]);
    let activity = &stats.activity["q"];
    assert_eq!(
        (
            activity.transitions,
            activity.high_ticks,
            activity.drive_intervals,
            activity.high_intervals
        ),
        (10, 5, 10, 5)
    );
    assert!(r.analog.voltages_v["in"].iter().all(|v| *v == 1.));
    let peak = &stats.extrema["V(in)"];
    assert_eq!(peak.max, 4.);
    assert!((peak.max_time_s - 23.1e-6).abs() < 1e-16);
    assert_eq!(stats.extrema["I(R1)"].max, 4e-3);
    for (k, t) in r.time_s.iter().enumerate() {
        let i = full.time_s.iter().position(|a| a == t).unwrap();
        assert_eq!(
            full.analog.voltages_v["clk"][i],
            r.analog.voltages_v["clk"][k]
        );
    }
}

#[test]
fn repeated_ideal_dac_edges_prescribe_current_on_both_polarities() {
    let mut deck: Value = serde_json::from_str(DIVIDER).unwrap();
    deck["netlist"] =
        json!("Directly driven capacitor\nVclock clk 0 DC 0\nC1 clk 0 10n\n.tran 1u 100u\n.end");
    deck["capture"] = json!({"currents":["C1"],"digital":["q"]});
    let r = mixed::solve(&deck.to_string()).unwrap();
    assert!(!r.capture.unwrap().window.algebraic);
    assert!(r.analog.voltages_v.is_empty());
    for tick in 1..10 {
        let edge = r.tick_indices[tick] + 1;
        assert!(
            (r.analog.currents_a["C1"][edge] - if tick % 2 == 1 { 0.033 } else { -0.033 }).abs()
                < 1e-12
        );
        assert_eq!(r.analog.currents_a["C1"][edge + 1], 0.);
    }
}

#[test]
fn long_feedback_keeps_state_and_reports_activity_across_every_tick() {
    let deck = json!({
        "netlist":"Clocked divider\nV1 p 0 0\nR1 p n 10k\nR2 n 0 10k\n.tran 1u 150m\n.end",
        "period_s":1e-6,"transition_s":1e-6,
        "inputs":[{"node":"n","name":"high","low_v":0.5,"high_v":1.}],
        "gates":[{"name":"enable","op":"not","inputs":["high"]}],
        "outputs":[{"source":"V1","signal":"enable","low":0.,"high":3.3}],
        "capture":{"start_s":0.1499,"stride":13,"voltages":["n"],"digital":["enable"]}
    });
    let check = mixed::check(&deck.to_string()).unwrap();
    assert_eq!((check.samples, check.ticks), (9, 9));
    let r = mixed::solve(&deck.to_string()).unwrap();
    let stats = r.capture.unwrap();
    assert_eq!(stats.window.clock_ticks, 150001);
    assert_eq!(stats.window.grid_samples, 150001);
    assert_eq!(stats.window.window_ticks, 101);
    assert_eq!(stats.activity["enable"].transitions, 100);
    assert_eq!(stats.activity["enable"].high_intervals, 50);
    assert_eq!(stats.activity["enable"].high_ticks, 51);
    for (i, &k) in stats.tick_numbers.iter().enumerate() {
        assert_eq!(r.digital["enable"][i], k % 2 == 0);
        assert_eq!(
            r.analog.voltages_v["n"][i],
            if k % 2 == 0 { 0. } else { 1.65 }
        );
        assert!((r.time_s[i] - k as f64 * 1e-6).abs() < 1e-16);
    }
}

#[test]
fn invalid_captures_fail_before_integration_and_analog_windows_can_skip_ticks() {
    let mut deck: Value = serde_json::from_str(DIVIDER).unwrap();
    for case in [
        json!({}),
        json!({"voltages":["0"]}),
        json!({"currents":["R1","r1"]}),
        json!({"digital":["q","Q"]}),
        json!({"digital":["unknown"]}),
        json!({"digital":["q"],"stride":0}),
        json!({"voltage":["out"]}),
        json!({"digital":["q"],"start_s":1e-6,"end_s":9e-6}),
        json!({"digital":["q"],"start_s":-1.}),
        json!({"voltages":["out"],"end_s":0.2}),
        json!({"voltages":["out"],"start_s":1.,"end_s":1.}),
        json!({"currents":["C1"],"start_s":0.0000999}),
        json!({"voltages":vec!["out";1025]}),
    ] {
        deck["capture"] = case;
        let request = deck.to_string();
        assert_eq!(
            mixed::check(&request).unwrap_err(),
            mixed::solve(&request).unwrap_err()
        );
    }
    deck["capture"] = json!({"voltages":["out"],"start_s":1e-6,"end_s":9e-6});
    let r = mixed::solve(&deck.to_string()).unwrap();
    assert!(r.digital.is_empty() && r.tick_indices.is_empty() && !r.time_s.is_empty());
}

#[test]
fn exactly_one_million_grid_rows_preflight_but_report_and_extra_edges_are_bounded() {
    let mut deck = json!({
        "netlist":"max row\nV1 a 0 0\n.tran 1e-7 0.0999999\n.end",
        "period_s":1e-7, "inputs":[{"node":"a","name":"bit","low_v":0.,"high_v":1.}],
        "capture":{"stride":20,"digital":["bit"]}
    });
    let check = mixed::check(&deck.to_string()).unwrap();
    assert_eq!(check.capture.unwrap().grid_samples, 1_000_000);
    assert_eq!((check.samples, check.ticks), (50_001, 50_001));
    deck["capture"]["stride"] = json!(1);
    assert!(
        mixed::check(&deck.to_string())
            .unwrap_err()
            .contains("sample budget")
    );
    deck["capture"]["stride"] = json!(20);
    deck["transition_s"] = json!(50e-9);
    assert!(
        mixed::check(&deck.to_string())
            .unwrap_err()
            .contains("1000000")
    );
    deck["netlist"] = json!("extra\nV1 a 0 0\n.tran 1e-7 .1\n.end");
    assert!(
        mixed::check(&deck.to_string())
            .unwrap_err()
            .contains("1000000")
    );
}

#[test]
fn repeat_compares_unsaved_clock_phases_and_reports_each_failed_probe_kind() {
    let mut deck: Value = serde_json::from_str(DIVIDER).unwrap();
    deck["capture"] = json!({"stride":20,"digital":["q","q_bar"],"repeat":{"period_ticks":2}});
    let run = mixed::solve(&deck.to_string()).unwrap();
    let c = run.capture.unwrap().comparison.unwrap();
    assert_eq!(run.digital["q"], [false, false]);
    assert_eq!(c.compared_ticks, 9);
    assert!(c.passed && c.voltage.is_none() && c.current.is_none());
    deck["capture"]["repeat"]["period_ticks"] = json!(1);
    let c = mixed::solve(&deck.to_string())
        .unwrap()
        .capture
        .unwrap()
        .comparison
        .unwrap();
    assert!(!c.passed);
    assert_eq!(c.digital_mismatches, 20);
    assert_eq!(c.first_digital_mismatch, Some(1));
    deck["capture"] = json!({"start_s":2e-5, "stride":100,"voltages":["out"],"currents":["R1"],
        "repeat":{"period_ticks":2,"max_delta_v":1e-5,"max_delta_a":1e-8}});
    let r = mixed::solve(&deck.to_string()).unwrap();
    let c = r.capture.unwrap().comparison.unwrap();
    let (v, i) = (c.voltage.unwrap(), c.current.unwrap());
    assert!(!c.passed && c.digital_mismatches == 0);
    assert_eq!(c.compared_ticks, 7);
    assert_eq!((&v.probe[..], &i.probe[..]), ("out", "R1"));
    assert_eq!((v.tick, i.tick), (4, 4));
    assert!(v.delta > 0.1 && (v.delta - 1000. * i.delta).abs() < 1e-10);
}

#[test]
fn repeat_rejects_short_windows_and_absent_or_mismatched_tolerances() {
    let mut deck: Value = serde_json::from_str(DIVIDER).unwrap();
    for repeat in [
        json!({"period_ticks":0,"max_delta_v":0.}),
        json!({"period_ticks":6,"max_delta_v":0.}),
        json!({"period_ticks":2,"max_delta_v":-1.}),
        json!({"period_ticks":2}),
        json!({"period_ticks":2,"max_delta_v":0.,"max_delta_a":1e-3}),
        json!({"period_ticks":2,"max_delta_v":0.,"unknown_field":1}),
    ] {
        deck["capture"] = json!({"voltages":["out"],"repeat":repeat});
        let request = deck.to_string();
        assert_eq!(
            mixed::check(&request).unwrap_err(),
            mixed::solve(&request).unwrap_err()
        );
    }
    deck["netlist"] = json!("history\nVclock clk 0 0\nR1 clk out 1k\n.tran 1u 999m\n.end");
    deck["period_s"] = json!(1e-6);
    deck["capture"] = json!({"stride":100,"digital":["q","q_bar"],"voltages":["out"],
        "repeat":{"period_ticks":400000,"max_delta_v":0.}});
    assert!(
        mixed::check(&deck.to_string())
            .unwrap_err()
            .contains("history")
    );
}

#[test]
fn long_feedback_fixture_has_a_finite_preflight_before_solve() {
    let deck = include_str!("../examples/mixed/settling.json");
    let check = mixed::check(deck).unwrap();
    let c = check.capture.unwrap();
    assert!(!c.algebraic);
    assert_eq!((c.grid_samples, c.clock_ticks), (104001, 4001));
    assert_eq!((c.window_samples, c.window_ticks), (5201, 201));
    assert_eq!((check.samples, check.ticks), (401, 17));
    assert_eq!(c.repeat.unwrap().period_ticks, 8);
}
