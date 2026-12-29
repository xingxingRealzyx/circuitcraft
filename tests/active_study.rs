use circuitcraft::{
    Backend,
    study::{check, solve, solve_with_backend},
};
use serde_json::{Value, json};

const EXAMPLE: &str = include_str!("../examples/power/active-study.json");
const VT: f64 = (273.15 + 27.) * 1.380649e-23 / 1.602176634e-19;

fn close(x: f64, y: f64) {
    assert!((x - y).abs() <= 2e-10 * y.abs().max(1e-9), "{x} vs {y}");
}

fn request(deck: &str, name: &str, keys: &[&str]) -> Value {
    let parts: Vec<_> = keys
        .iter()
        .map(|key| json!({"reference":name,"parameter":key,"tolerance_pct":10}))
        .collect();
    json!({"netlist":deck,"target":"out","study":{"kind":"corners","parts":parts,"probe":"voltage","measure":"last"}})
}

#[test]
fn lower_ron_recovers_undervoltage_corners() {
    let changed = include_str!("../examples/power/active-study-30m.json");
    assert_eq!(EXAMPLE.replace("RON=50m", "RON=30m"), changed);
    let summary = solve(changed).unwrap().study_result.summary;
    close(summary.min, 4.8071);
    close(summary.max, 5.1311);
    assert_eq!(summary.passed, Some(8));
}

#[test]
fn constant_current_load_switch() {
    assert_eq!(check(EXAMPLE).unwrap().runs, 8);
    for backend in [Backend::Dense, Backend::Sparse] {
        let data = solve_with_backend(EXAMPLE, backend).unwrap().study_result;
        close(data.nominal, 4.95);
        for row in data.rows {
            let [vin, ron, load] = row.values_si[..] else {
                panic!()
            };
            close(row.value, vin - ron * load);
        }
        close(data.summary.min, 4.7785);
        close(data.summary.max, 5.1185);
        assert_eq!(data.summary.passed, Some(6));
    }
}

#[test]
fn signed_bias_sweep_with_separate_dc_axis() {
    let mut r = request(
        "bias\nV1 out 0 -5\nV2 n 0 2\nR1 out n 1k\n.dc V2 0 2 1\n.end",
        "v1",
        &["dC"],
    );
    r["study"]["kind"] = json!("sweep");
    r["study"]["points"] = json!(3);
    r["study"]["probe"] = json!("current");
    r["target"] = json!("R1");
    let d = solve(&r.to_string()).unwrap().study_result;
    for (row, expected) in d.rows.iter().zip([-4.5, -5., -5.5]) {
        close(row.values_si[0], expected);
        close(row.value, (expected - 2.) / 1000.);
    }
}

#[test]
fn vswitch_independent_columns_including_a_passive() {
    let mut r = request(
        "linear\nV1 in 0 1\nV2 c 0 .5\nS1 in out c 0 sw\n.model sw VSWITCH(RON=10 ROFF=1k VON=1 VOFF=0)\nR1 out 0 100\n.op\n.end",
        "S1",
        &["ROFF", "ron"],
    );
    r["study"]["parts"]
        .as_array_mut()
        .unwrap()
        .push(json!({"reference":"R1","tolerance_pct":7}));
    let result = solve(&r.to_string()).unwrap();
    assert!(
        serde_json::to_value(&result.study).unwrap()["parts"][2]
            .get("parameter")
            .is_none()
    );
    for row in result.study_result.rows {
        let [off, on, r] = row.values_si[..] else {
            panic!()
        };
        close(row.value, r / (r + (off * on).sqrt()));
    }
}

#[test]
fn hot_diode_uses_reference_is_and_varies_series_branch_without_touching_other_instances() {
    let deck = "hot\nI1 0 out 1m\nI2 0 other 1m\nD1 out 0 m\nD2 other 0 m\n.model m D(IS=5e-13 N=1.2 RS=3 EG=1.02 XTI=2.5)\n.temp 85\n.op\n.end";
    let mut r = request(deck, "d1", &["N", "IS", "rs"]);
    let hot = |n: f64, is: f64, rs: f64| {
        let ratio = (273.15 + 85.) / (273.15 + 27.);
        let vt = VT * ratio;
        let is_t = is * ((2.5 * ratio.ln() + 1.02 * (ratio - 1.) / vt) / n).exp();
        n * vt * (1e-3 / is_t).ln_1p() + rs * 1e-3
    };
    let data = solve(&r.to_string()).unwrap().study_result;
    close(data.nominal, hot(1.2, 5e-13, 3.));
    for row in data.rows {
        let [n, is, rs] = row.values_si[..] else {
            panic!()
        };
        assert!((4e-13..6e-13).contains(&is));
        close(row.value, hot(n, is, rs));
    }
    r["target"] = json!("other");
    let data = solve(&r.to_string()).unwrap().study_result;
    assert!(data.summary.stddev < 1e-14);
    close(data.summary.mean, hot(1.2, 5e-13, 3.));
}

#[test]
fn bjt_forward_and_reverse_gain_change_base_current() {
    let mut r = request(
        "base\nVb b 0 .67\nVc c 0 .04\nQ1 c b 0 m\n.model m NPN(IS=1e-15 BF=80 BR=3)\n.op\n.end",
        "Q1",
        &["BF", "BR"],
    );
    r["target"] = json!("Vb");
    r["study"]["probe"] = json!("current");
    for row in solve(&r.to_string()).unwrap().study_result.rows {
        let [bf, br] = row.values_si[..] else {
            panic!()
        };
        close(
            row.value,
            -1e-15 * ((0.67 / VT).exp_m1() / bf + (0.63 / VT).exp_m1() / br),
        );
    }
}

#[test]
fn pmos_signed_threshold_and_effective_beta_use_instance_geometry() {
    let mut r = request(
        "p\nVs s 0 5\nVd d 0 2\nVg g 0 3\nM1 d g s s m W=4u L=2u\n.model m PMOS(VTO=-1 KP=1m LAMBDA=0.02)\n.op\n.end",
        "M1",
        &["VTO", "BETA", "lambda"],
    );
    r["target"] = json!("M1");
    r["study"]["probe"] = json!("current");
    for row in solve(&r.to_string()).unwrap().study_result.rows {
        let [vto, beta, lambda] = row.values_si[..] else {
            panic!()
        };
        assert!(vto < 0. && beta > 1.7e-3);
        close(
            row.value,
            -0.5 * beta * (2. + vto).powi(2) * (1. + lambda * 3.),
        );
    }
}

const AMP: &str = "amp\nVhi hi 0 10\nVlo lo 0 -10\nV1 in 0 AC 1\nA1 out in 0 hi lo op\n.model op OPAMP(AOL=100 GBW=1MEG ROUT=100 EN=4n IN=1p FCORNER=10)\nR1 out 0 900\n.ac lin 1 10k 10k\n.end";

#[test]
fn gain_and_bandwidth_recompute_the_pole_together_per_run() {
    let mut r = request(AMP, "A1", &["GBW", "AOL", "ROUT"]);
    r["study"]["kind"] = json!("monte_carlo");
    r["study"]["seed"] = json!(174);
    r["study"]["samples"] = json!(50);
    let data = solve(&r.to_string()).unwrap().study_result;
    for row in data.rows {
        let [gbw, gain, rout] = row.values_si[..] else {
            panic!()
        };
        close(
            row.value,
            gain / (gain * 1e4 / gbw).hypot(1.) * 900. / (900. + rout),
        );
    }
    r["study"]["parts"] = json!([{"reference":"A1","parameter":"aol","tolerance_pct":20}]);
    for row in solve(&r.to_string()).unwrap().study_result.rows {
        let gain = row.values_si[0];
        close(row.value, 0.9 * gain / (gain / 100.).hypot(1.));
    }
}

#[test]
fn opamp_noise_density_and_corner_can_vary_in_band() {
    let deck = AMP.replace(".ac lin 1 10k 10k", ".noise V(out) V1 dec 10 20 20k");
    let mut r = request(&deck, "a1", &["EN", "FCORNER"]);
    r["study"]["measure"] = json!("output_noise_rms");
    let data = solve(&r.to_string()).unwrap().study_result;
    assert!(data.summary.min > 0. && data.summary.max > data.summary.min);
    assert!(data.rows[2].value > data.rows[0].value && data.rows[1].value > data.rows[0].value);
}

#[test]
fn rejects_conflicting_source_duplicate_columns_unmodeled_parameters_and_internal_branches() {
    let dc = "dc\nV1 out 0 1\nR1 out 0 1k\n.dc v1 0 1 .1\n.end";
    let diode = "junction\nI1 0 out 1m\nD1 out 0 m\n.model m D(RS=1)\n.temp 125\n.op\n.end";
    let mut repeated = request(dc, "R1", &["value", "VALUE"]);
    repeated["study"]["parts"][0]
        .as_object_mut()
        .unwrap()
        .remove("parameter");
    for r in [
        repeated,
        request(dc, "V1", &["DC"]),
        request("zero\nV1 out 0 0\n.op\n.end", "V1", &["DC"]),
        request(
            "pulse\nV1 out 0 PULSE(1 2 0 1u 1u 5u 10u)\n.tran 1u 10u\n.end",
            "V1",
            &["DC"],
        ),
        request(diode, "D1", &["n", "N"]),
        request(diode, "D1", &["BF"]),
        request(diode, "@Rs:D1", &["value"]),
        request(&diode.replace("RS=1", "RS=0"), "D1", &["RS"]),
        request(&diode.replace("RS=1", "N=.016"), "D1", &["N"]),
        request(AMP, "A1", &["EN"]),
        request(&AMP.replace(".ac lin 1 10k 10k", ".op"), "A1", &["GBW"]),
        request(AMP, "A1", &["gm"]),
    ] {
        let text = r.to_string();
        assert!(check(&text).is_err() && solve(&text).is_err(), "{text}");
    }
}

#[test]
fn nested_supply_starts_each_transient_from_its_own_initial_state() {
    let deck = "start\nX1 out channel\nX2 other channel\n.subckt channel pin\nVbias in 0 3\nR1 in pin 1k\nC1 pin 0 1u\n.ends\n.ic V(out)=0\n.ic V(other)=0\n.tran 100u 1m\n.end";
    let mut r = request(deck, "V:X1:Vbias", &["DC"]);
    let response = 1. - (-1f64).exp();
    for row in solve(&r.to_string()).unwrap().study_result.rows {
        assert!((row.value - row.values_si[0] * response).abs() < 1e-6);
    }
    r["target"] = json!("other");
    for row in solve(&r.to_string()).unwrap().study_result.rows {
        assert!((row.value - 3. * response).abs() < 1e-6);
    }
}

#[test]
fn reject_unrepresentable_joint_corner_in_preflight() {
    let deck = AMP.replace("AOL=100 GBW=1MEG", "AOL=8e307 GBW=0.5");
    assert!(check(&request(&deck, "A1", &["AOL"]).to_string()).is_ok());
    assert!(check(&request(&deck, "A1", &["GBW"]).to_string()).is_ok());
    assert!(
        check(&request(&deck, "A1", &["GBW", "AOL"]).to_string())
            .unwrap_err()
            .contains("time constant")
    );
}
