//! Public controls for switching, steady-state gating and energy accounting.
use circuitcraft::{Backend, periodic, trace};
use serde_json::{Value, json};

fn request() -> Value {
    json!({
        "netlist": "meter\nVin in 0 5\nRcu in out 1\nRload out 0 4\nVclk clk 0 PULSE(0 1 0 1u 1u 48u 100u)\nRclock clk 0 1T\n.tran 1u 500u\n.end",
        "period_s":1e-4,"voltage":"out","current":"Rcu","target_v":4,
        "voltage_tolerance_v":1e-5,"current_tolerance_a":1e-6,
        "power":{"inputs":["vin","Vclk"],"loads":["RLOAD"],"min_efficiency":0.78}
    })
}

#[test]
fn power_uses_signed_branches_and_only_settled_cycles() {
    for backend in [Backend::Dense, Backend::Sparse] {
        for method in ["tr_bdf2", "gear"] {
            let mut r = request();
            r["integration"] = json!(method);
            let report = periodic::solve_with_backend(&r.to_string(), backend).unwrap();
            assert_eq!(report.diagnostics.is_some(), method == "gear");
            assert_eq!(report.status, "within_limits");
            let energy = report.power.unwrap();
            assert_eq!(energy.status, "balanced");
            assert!((energy.input_w - 5.).abs() < 1e-9);
            assert!((energy.load_w - 4.).abs() < 1e-9);
            assert!((energy.losses_w["Rcu"] - 1.).abs() < 1e-9);
            assert!((energy.efficiency.unwrap() - 0.8).abs() < 1e-9);
            assert!(energy.balance_residual_w.abs() < 1e-9);
            r["power"]["min_efficiency"] = json!(0.81);
            assert_eq!(
                periodic::solve(&r.to_string()).unwrap().violations,
                ["efficiency"]
            );
            r["netlist"] = json!(
                r["netlist"]
                    .as_str()
                    .unwrap()
                    .replace("in 0 5", "in 0 PWL(0 0 10u 5)")
                    .replace("Rload", "C1 out 0 1m\nRload")
            );
            let slow = periodic::solve(&r.to_string()).unwrap();
            assert_eq!(slow.status, "unsettled");
            assert!(slow.power.is_none());
        }
    }
}

#[test]
fn omitted_supplies_and_ineligible_ports_cannot_yield_efficiency() {
    let mut r = request();
    r["power"]["inputs"] = json!(["Vclk"]);
    let report = periodic::solve(&r.to_string()).unwrap();
    assert!(report.power.unwrap().efficiency.is_none());
    assert_eq!(report.violations, ["power_balance"]);
    for inputs in [
        json!([]),
        json!(["Vin", "vin"]),
        json!(["Rload"]),
        json!(["Vbad"]),
    ] {
        r["power"]["inputs"] = inputs;
        assert!(periodic::solve(&r.to_string()).is_err());
    }
    let mut r = request();
    r["gear_control"] = json!({});
    assert!(periodic::solve(&r.to_string()).is_err());
}

#[test]
fn local_refinement_and_affine_thresholds_leave_the_capture_grid_unchanged() {
    let mut r = json!({"integration":"gear","voltages":["y"],
        "netlist":"edge\nVstep a 0 PWL(0 0 1m 1)\nVref b 0 0.1\nE1 y 0 VALUE={IF(2*V(a,b)>0.58,1,0)}\nRload y 0 1k\n.tran 100u 1m\n.end"});
    let regular = trace::solve(&r.to_string()).unwrap();
    r["gear_control"] = json!({"affine_events":true,"relative_tolerance":1e-4,
         "event_tolerance_s":1e-13,"windows":[{"start_s":0.00031,"end_s":0.00033,"max_step_s":1e-7}]});
    let report = trace::solve(&r.to_string()).unwrap();
    assert_eq!(regular.time_s, report.time_s);
    let d = report.diagnostics.unwrap();
    assert!(d.event_splits > 0);
    assert_eq!(d.window_steps.len(), 1);
    assert!(d.window_steps[0] >= 200 && d.accepted < 1000);
    assert_eq!(report.traces.voltages_v["y"][3], 0.);
    assert_eq!(report.traces.voltages_v["y"][4], 1.);
    let w = r["gear_control"]["windows"][0].clone();
    for control in [
        json!({"windows":[w,w]}),
        json!({"windows":[{"start_s":0,"end_s":1e-4,"max_step_s":1e-14}]}),
        json!({"windows":[{"start_s":0,"end_s":1.,"max_step_s":1e-3}]}),
        json!({"relative_tolerance":0.01}),
        json!({"event_tolerance_s":-1}),
        json!({"bad":true}),
    ] {
        r["gear_control"] = control;
        assert!(trace::check(&r.to_string()).is_err());
    }
}

#[test]
fn narrow_switch_loss_cannot_pass_on_power_balance_alone() {
    // 41 ns of conduction per 100 us. Pin is about 1.410 W for a 1 W
    // load. A coarse midpoint estimate alone would approve 80% efficiency.
    let mut r = request();
    r["netlist"] = json!(
        "meter\nVin in 0 1\nRload in 0 1\nVclk clk 0 PULSE(0 1 0 1u 1u 1n 100u)\nSloss in 0 clk 0 sw1\n.model sw1 SW(VT=.98 RON=1m ROFF=1meg)\n.tran 1u 500u\n.end"
    );
    r["voltage"] = json!("in");
    r["current"] = json!("Rload");
    r["target_v"] = json!(1.);
    r["power"]["min_efficiency"] = json!(0.8);
    for method in ["tr_bdf2", "gear"] {
        r["integration"] = json!(method);
        let report = periodic::solve(&r.to_string()).unwrap();
        assert_eq!(report.status, "out_of_spec");
        let p = report.power.unwrap();
        assert_eq!(p.status, "undersampled");
        assert!(p.efficiency.is_none());
    }
    r["gear_control"] =
        json!({"windows":[{"start_s":0.0004,"end_s":0.0004021,"max_step_s":1e-10}]});
    let report = periodic::solve(&r.to_string()).unwrap();
    assert_eq!(report.violations, ["efficiency"]);
    let p = report.power.unwrap();
    assert!((p.efficiency.unwrap() - 1. / 1.410001).abs() < 0.002);
}
