use circuitcraft::{Backend, mixed};
use serde_json::{Value, json};
use sha2::{Digest, Sha256};
use std::io::Write;
use std::process::{Command, Stdio};

const CONTROL: &str = include_str!("../examples/mixed/thermostat.json");
const DIVIDER: &str = include_str!("../examples/mixed/divider.json");

#[test]
fn rc_feedback_respects_sampled_hysteresis_and_preserves_analog_state() {
    let check = mixed::check(CONTROL).unwrap();
    assert_eq!((check.samples, check.ticks), (401, 81));
    for backend in [Backend::Dense, Backend::Sparse] {
        let r = mixed::solve_with_backend(CONTROL, backend).unwrap();
        assert_eq!(r.matrix.backend, backend);
        assert_eq!(check.input_sha256, r.input_sha256);
        assert_eq!(r.time_s.len(), check.samples);
        assert_eq!(r.tick_indices.len(), check.ticks);
        let drive = &r.analog.voltages_v["drive"];
        let sense = &r.analog.voltages_v["sense"];
        let current = &r.analog.currents_a["Iload"];
        let mut heat = true;
        let mut expected = 0.;
        let mut next_tick = 0;
        for (i, &t) in r.time_s.iter().enumerate() {
            // Independently evaluate tau*dV/dt + V = Vdrive - R*Iload.
            // Each subinterval has a linear right-hand side, even when
            // the introduced load ramp coincides with a DAC transition.
            if i > 0 {
                let h = (t - r.time_s[i - 1]) / 1e-3;
                let a = drive[i - 1] - 1000. * current[i - 1];
                let b = drive[i] - 1000. * current[i];
                expected = b + (expected - a) * (-h).exp() + (b - a) * (-h).exp_m1() / h;
            }
            assert!(
                (sense[i] - expected).abs() < 1.5e-7,
                "{backend:?} {t} {}",
                sense[i]
            );
            if r.tick_indices[next_tick] == i {
                assert!((t - next_tick as f64 * 1e-4).abs() < 1e-17);
                if expected >= 1.8 {
                    heat = false;
                } else if expected <= 1.4 {
                    heat = true;
                }
                assert_eq!(r.digital["heat"][next_tick], heat);
                assert_eq!(r.digital["hot"][next_tick], !heat);
                if i + 1 < r.time_s.len() {
                    assert!((r.time_s[i + 1] - t - 1e-5).abs() < 1e-17);
                    assert_eq!(drive[i + 1], if heat { 3.3 } else { 0. });
                }
                next_tick += 1;
            }
        }
        assert_eq!(next_tick, check.ticks);
        assert!((sense[40] - 1.8098).abs() < 0.0001);
        assert_eq!(drive[40], 3.3);
        assert_eq!(drive[41], 0.);
        assert_eq!(current[0], 0.);
        assert!((current[205] - 0.0005).abs() < 1e-17);
        let before = r.digital["heat"][10..40].iter().filter(|&&x| x).count();
        let after = r.digital["heat"][50..80].iter().filter(|&&x| x).count();
        assert!(after > before);
    }
}

#[test]
fn register_feedback_delays_a_tick_and_leaves_capacitor_charged() {
    let r = mixed::solve(DIVIDER).unwrap();
    for (i, &q) in r.digital["q"].iter().enumerate() {
        assert_eq!(q, i % 2 == 1);
        assert_eq!(q, !r.digital["q_bar"][i]);
    }
    let v = &r.analog.voltages_v["out"];
    assert_eq!(v[r.tick_indices[1]], 0.);
    assert!((v[r.tick_indices[2]] - 2.02322).abs() < 1e-5);
    assert!((v[r.tick_indices[3]] - 0.80708).abs() < 1e-5);
}

#[test]
fn pwm_current_dac_uses_native_direction_and_clips_partial_last_edge() {
    let input = json!({
        "netlist":"partial tick\nIout 0 node DC 1m\nR1 node 0 1k\n.tran 1m 225u\n.end",
        "period_s":1e-4,"transition_s":5e-5,
        "registers":[{"name":"q","input":"neg"}],
        "gates":[{"name":"neg","op":"not","inputs":["Q"]}],
        "outputs":[{"source":"iout","signal":"q","low":0.,"high":0.001}]
    });
    let r = mixed::solve(&input.to_string()).unwrap();
    assert_eq!(r.tick_indices, [0, 2, 4]);
    assert_eq!(r.digital["q"], [false, true, false]);
    let v = &r.analog.voltages_v["node"];
    assert_eq!(v.len(), 6);
    for (x, y) in v.iter().zip([1., 0., 0., 1., 1., 0.5]) {
        assert!((x - y).abs() < 1e-13);
    }
}

#[test]
fn independent_clock_and_spice_times_with_coincident_edges() {
    let input = json!({
        "netlist":"irregular\nV1 p 0 DC 0 PWL(0 1 50u 3 150u -0.5 200u 1)\nV2 n 0 1\n.tran 75u 310u\n.end",
        "period_s":0.0001,
        "inputs":[
            {"name":"diff","node":"P","reference":"n","low_v":0.,"high_v":0.},
            {"name":"keep","node":"p","low_v":-1.,"high_v":3.,"initial":true}
        ]
    });
    let r = mixed::solve(&input.to_string()).unwrap();
    // t=0 sees the DC bias. Off-clock PWL corners remain visible only in analog.
    assert_eq!(r.digital["diff"], [false, true, true, true]);
    assert_eq!(r.digital["keep"], [true, true, true, true]);
    assert_eq!(r.tick_indices, [0, 3, 5, 7]);
    assert!((r.time_s[1] - 50e-6).abs() < 1e-17);
    assert_eq!(r.analog.voltages_v["p"][1], 3.);
    assert!((r.time_s.last().unwrap() - 310e-6).abs() < 1e-17);
}

#[test]
fn synchronous_registers_and_forward_referenced_combinational_logic() {
    let input = json!({
        "netlist":"logic\nV1 en 0 PWL(0 0 1m 1 2m 1 3m 0)\nR1 en 0 1k\n.tran 1m 5m\n.end",
        "period_s":1e-3,
        "inputs":[{"name":"enable","node":"en","low_v":0.2,"high_v":0.8}],
        "registers":[
            {"name":"qA","input":"qB","enable":"enable"},
            {"name":"qB","input":"qA","initial":true,"reset":"disable"},
            {"name":"copy","input":"qa"}
        ],
        "gates":[
            {"name":"reset","op":"and","inputs":["disable","copy"]},
            {"name":"choose","op":"mux","inputs":["enable","qA","qB"]},
            {"name":"disable","op":"not","inputs":["enable"]},
            {"name":"xor","op":"xor","inputs":["qa","qb"]},
            {"name":"xnor","op":"xnor","inputs":["qa","qb"]},
            {"name":"or","op":"or","inputs":["qa","qb"]},
            {"name":"nor","op":"nor","inputs":["qa","qb"]},
            {"name":"nand","op":"nand","inputs":["qa","qb"]}
        ]
    });
    let r = mixed::solve(&input.to_string()).unwrap();
    let bits = &r.digital;
    for i in 0..r.tick_indices.len() {
        let (a, b, e) = (bits["qA"][i], bits["qB"][i], bits["enable"][i]);
        assert_eq!(bits["reset"][i], !e && bits["copy"][i]);
        assert_eq!(bits["xor"][i], a ^ b);
        assert_eq!(bits["xnor"][i], a == b);
        assert_eq!(bits["or"][i], a || b);
        assert_eq!(bits["nor"][i], !(a || b));
        assert_eq!(bits["nand"][i], !(a && b));
        assert_eq!(bits["choose"][i], if e { b } else { a });
        if i + 1 < r.tick_indices.len() {
            assert_eq!(bits["copy"][i + 1], a);
            assert_eq!(bits["qA"][i + 1], if e { b } else { a });
            assert_eq!(bits["qB"][i + 1], !e || a);
        }
    }
}

#[test]
fn malformed_requests_are_rejected_consistently() {
    let invalid = [
        (
            json!({"gates":[{"name":"heat","op":"not","inputs":["heat"]}]}),
            "cycle",
        ),
        (
            json!({"gates":[{"name":"heat","op":"not","inputs":["b"]},{"name":"b","op":"not","inputs":["heat"]}]}),
            "cycle",
        ),
        (
            json!({"gates":[{"name":"heat","op":"and","inputs":["hot"]}]}),
            "number of inputs",
        ),
        (
            json!({"gates":[{"name":"HOT","op":"not","inputs":["hot"]}]}),
            "duplicate",
        ),
        (
            json!({"registers":[{"name":"d","input":"never"}]}),
            "unknown digital",
        ),
        (
            json!({"inputs":[{"name":"a","node":"missing","low_v":0.,"high_v":1.}]}),
            "unknown ADC",
        ),
        (
            json!({"inputs":[{"name":"hot","node":"sense","low_v":2.,"high_v":1.}]}),
            "distinct nodes",
        ),
        (
            json!({"outputs":[{"signal":"heat","source":"Iload","low":0.,"high":1.}]}),
            "DC-only",
        ),
        (
            json!({"outputs":[{"signal":"heat","source":"Rfeed","low":0.,"high":1.}]}),
            "independent V or I",
        ),
        (
            json!({"outputs":[{"signal":"heat","source":"Vdrive","low":0.1,"high":1.}]}),
            "DC bias",
        ),
        (
            json!({"outputs":[{"signal":"heat","source":"Vdrive","low":0.,"high":1.},{"signal":"hot","source":"vDRIVE","low":0.,"high":1.}]}),
            "multiple DAC",
        ),
        (
            json!({"netlist":"dc\nVdrive sense 0 0\n.op\n.end"}),
            "one .tran",
        ),
        (
            json!({"netlist":"waveforms\nVdrive sense 0 SIN(0 1 1k)\n.tran 1u 1m\n.end"}),
            "DC-only",
        ),
        (json!({"period_s":0.}), "transition_s"),
        (json!({"transition_s":0.}), "transition_s"),
        (json!({"transition_s":0.01}), "transition_s"),
        (json!({"transition_s":1e-22}), "resolution"),
        (json!({"period_s":1e-9,"transition_s":1e-10}), "points"),
        (json!({"period_s":1.5e-7,"transition_s":1e-8}), "budget"),
        (json!({"errors":1}), "unknown field"),
    ];
    for (patch, expected) in invalid {
        let mut input: Value = serde_json::from_str(CONTROL).unwrap();
        input
            .as_object_mut()
            .unwrap()
            .extend(patch.as_object().unwrap().clone());
        let input = input.to_string();
        let err = mixed::check(&input).unwrap_err();
        assert!(
            err.contains(expected),
            "{input}: expected {expected}, got {err}"
        );
        assert_eq!(err, mixed::solve(&input).unwrap_err());
    }
}

#[test]
fn mixed_cli_reads_stdin_and_preflights_files() {
    let exe = env!("CARGO_BIN_EXE_circuitcraft");
    let out = Command::new(exe)
        .args(["check-mixed", "examples/mixed/divider.json"])
        .output()
        .unwrap();
    assert!(out.status.success());
    let check: Value = serde_json::from_slice(&out.stdout).unwrap();
    assert_eq!(check["format"], "circuitcraft.mixed-check/1");
    assert_eq!(
        check["input_sha256"],
        format!("{:x}", Sha256::digest(DIVIDER))
    );
    let mut child = Command::new(exe)
        .args(["mixed", "--matrix", "sparse", "-"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(DIVIDER.as_bytes())
        .unwrap();
    let output = child.wait_with_output().unwrap();
    assert!(output.status.success());
    let report: Value = serde_json::from_slice(&output.stdout).unwrap();
    assert_eq!(report["format"], "circuitcraft.mixed/1");
    assert_eq!(report["matrix"]["backend"], "sparse");
    assert_eq!(report["input_sha256"], check["input_sha256"]);
    assert_eq!(
        report["time_s"].as_array().unwrap().len(),
        check["samples"].as_u64().unwrap() as usize
    );
    assert_eq!(report["digital"]["q"][1], true);
}

#[test]
fn sigma_delta_density_tracks_the_two_input_plateaus() {
    let request = include_str!("../examples/mixed/sigma-delta.json");
    let report = mixed::solve(request).unwrap();
    let bits = &report.digital["bit"];
    assert_eq!(bits.len(), 513);
    // Discard each plateau's startup ticks, and exclude the final observation:
    // it has no subsequent time interval during which the DAC can drive.
    for (range, expected) in [(64..256, 0.25), (320..512, 0.75)] {
        let ones = bits[range.clone()].iter().filter(|&&value| value).count();
        let density = ones as f64 / range.len() as f64;
        assert!((density - expected).abs() <= 1. / 192.);
    }
    assert!(
        report.analog.voltages_v["accum"]
            .iter()
            .all(|v| v.abs() < 1e-3)
    );
}

#[test]
fn a_full_period_dac_transition_finishes_at_the_next_sample() {
    let mut r: Value = serde_json::from_str(DIVIDER).unwrap();
    r["transition_s"] = r["period_s"].clone();
    let report = mixed::solve(&r.to_string()).unwrap();
    let drive = &report.analog.voltages_v["clk"];
    for (tick, &i) in report.tick_indices.iter().enumerate().skip(1) {
        let prior = if report.digital["q"][tick - 1] {
            3.3
        } else {
            0.
        };
        assert!((drive[i] - prior).abs() < 1e-13);
    }
}

#[test]
fn aggregate_logic_and_analog_samples_are_limited_before_integration() {
    let mut input: Value = serde_json::from_str(CONTROL).unwrap();
    input["period_s"] = json!(1e-6);
    input["transition_s"] = json!(5e-7);
    input["gates"] = json!(
        (0..300)
            .map(|n| json!({"name":format!("copy{n}"),"op":"not","inputs":["hot"]}))
            .collect::<Vec<_>>()
    );
    input["outputs"][0]["signal"] = json!("copy0");
    let error = mixed::check(&input.to_string()).unwrap_err();
    assert!(error.contains("sample budget"), "{error}");
    input["gates"] = json!(
        (0..1024)
            .map(|n| json!({"name":format!("copy{n}"),"op":"not","inputs":["hot"]}))
            .collect::<Vec<_>>()
    );
    let error = mixed::check(&input.to_string()).unwrap_err();
    assert!(error.contains("1024"), "{error}");
}

#[test]
fn a_failed_solve_never_writes_partial_waveforms() {
    let input = json!({
        "netlist":"singular\nV1 a 0 0\nV2 a 0 1\n.tran 10u 50u\n.end",
        "period_s":1e-5,
        "inputs":[{"name":"positive","node":"a","low_v":0.,"high_v":0.}]
    });
    let mut child = Command::new(env!("CARGO_BIN_EXE_circuitcraft"))
        .args(["mixed", "-"])
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(input.to_string().as_bytes())
        .unwrap();
    let output = child.wait_with_output().unwrap();
    assert!(!output.status.success());
    assert!(output.stdout.is_empty());
    let error: Value = serde_json::from_slice(&output.stderr).unwrap();
    assert!(
        error["error"].as_str().unwrap().contains("operating point"),
        "{error}"
    );
}
