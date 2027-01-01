//! Independent finite differences of terminal currents and stored charge.
use circuitcraft::{AnalysisResult::*, Backend, check, solve, solve_with_backend, study};
use serde_json::json;
use std::f64::consts::TAU;

const VT: f64 = 300.15 * 1.380649e-23 / 1.602176634e-19;
const BACKENDS: [Backend; 2] = [Backend::Dense, Backend::Sparse];

fn near(value: f64, expected: f64, rel: f64) {
    assert!(
        (value - expected).abs() < 1e-14 + expected.abs() * rel,
        "{value:e} vs {expected:e}"
    );
}

#[test]
fn both_early_voltages_modulate_high_injection_current_and_charge() {
    for backend in BACKENDS {
        for (kind, sign) in [("NPN", 1.), ("PNP", -1.)] {
            for (be, bc) in [(0.8, -1.), (-1., 0.76), (0.8, 0.77)] {
                // Independent perturbations expose both columns, including
                // TF's dependence on Vbc while Vbe stays fixed.
                for (vb, vc) in [(1., 1.), (0., -1.)] {
                    let deck = format!(
                        "two junctions
VC c 0 {} AC {vc}
VB b 0 {} AC {vb}
Q1 c b 0 q
.model q {kind}(IS=1f BF=120 BR=4 VAF=45 VAR=12 IKF=10m IKR=5m TF=1.5n TR=4n)
.op
.ac lin 1 1meg 1meg
.end",
                        sign * (be - bc),
                        sign * be
                    );
                    let report = solve_with_backend(&deck, backend).unwrap();
                    let [Op { data }, Ac { data: ac, .. }] = &report.analyses[..] else {
                        panic!()
                    };
                    let law = |offset: f64| {
                        let vbe = be + vb * offset;
                        let vbc = bc + (vb - vc) * offset;
                        let f = 1e-15 * (vbe / VT).exp_m1();
                        let r = 1e-15 * (vbc / VT).exp_m1();
                        let inv = (1. - vbc / 45. - vbe / 12.)
                            / (0.5 + (0.25 + 100. * f + 200. * r).sqrt());
                        [
                            (f - r) * inv - r / 4.,
                            f / 120. + r / 4.,
                            -4e-9 * r,
                            1.5e-9 * f * inv + 4e-9 * r,
                        ]
                    };
                    let h = 1e-6;
                    let diff = |i: usize| (law(h)[i] - law(-h)[i]) / (2. * h);
                    for (i, (name, pol)) in [("Q1", 1.), ("VB", -1.)].into_iter().enumerate() {
                        near(data.currents_a[name][0], pol * sign * law(0.)[i], 1e-10);
                        near(ac.currents_a[name][0][0], pol * diff(i), 1e-7);
                        near(
                            ac.currents_a[name][0][1],
                            pol * TAU * 1e6 * diff(i + 2),
                            1e-7,
                        );
                    }
                }
            }
        }
    }
}

#[test]
fn collector_ramp_drives_forward_storage_even_without_high_injection() {
    // At fixed Vbe the collector current slope is (f+IS)/VAF, while the
    // current charging Qbe is TF*f/VAF*dVc/dt. No depletion capacitance.
    for backend in BACKENDS {
        for (kind, sign) in [("NPN", 1.), ("PNP", -1.)] {
            let deck = format!(
                "slope
VC c 0 DC {start} AC 1 PWL(0 {start} 10n {stop})
VB b 0 {bias}
Q1 c b 0 q
.model q {kind}(IS=1f BF=120 VAF=40 TF=2n)
.dc VC {start} {stop} {step}
.ac lin 1 1meg 1meg
.tran 1n 10n
.end",
                start = 2. * sign,
                stop = 3. * sign,
                step = 0.1 * sign,
                bias = 0.75 * sign
            );
            let r = solve_with_backend(&deck, backend).unwrap();
            let [
                Dc { data: dc, .. },
                Ac { data: ac, .. },
                Tran { data, time_s, .. },
            ] = &r.analyses[..]
            else {
                panic!()
            };
            let f = 1e-15 * (0.75 / VT).exp_m1();
            let slope = (f + 1e-15) / 40.;
            let capacitance = 2e-9 * f / 40.;
            near(ac.currents_a["Q1"][0][0], slope, 1e-10);
            near(ac.currents_a["VB"][0][1], -TAU * 1e6 * capacitance, 1e-10);
            let ic = &dc.currents_a["Q1"];
            near(ic[10] - ic[0], sign * slope, 1e-10);
            for (k, &t) in time_s.iter().enumerate().skip(1) {
                near(
                    data.currents_a["Q1"][k] - ic[0],
                    sign * slope * t * 1e8,
                    1e-9,
                );
                near(
                    data.currents_a["VB"][k] - data.currents_a["VB"][0],
                    -sign * capacitance * 1e8,
                    1e-9,
                );
            }
        }
    }
}

#[test]
fn reverse_active_emitter_sweep_has_the_slope_set_by_var_alone() {
    for backend in BACKENDS {
        for (kind, sign) in [("NPN", 1.), ("PNP", -1.)] {
            let deck = format!(
                "reverse slope
VE e 0 {start} AC 1
VB b 0 {bias}
Q1 0 b e q
.model q {kind}(IS=1f BR=4 VAR=15)
.dc VE {start} {stop} {step}
.ac lin 1 1k 1k
.end",
                start = 2. * sign,
                stop = 3. * sign,
                step = 0.1 * sign,
                bias = 0.75 * sign
            );
            let r = solve_with_backend(&deck, backend).unwrap();
            let [Dc { data: dc, .. }, Ac { data: ac, .. }] = &r.analyses[..] else {
                panic!()
            };
            let slope = -1e-15 * (0.75 / VT).exp() / 15.;
            let ic = &dc.currents_a["Q1"];
            near(ic[10] - ic[0], sign * slope, 1e-10);
            near(ac.currents_a["Q1"][0][0], slope, 1e-10);
        }
    }
}

#[test]
fn early_voltage_corners_are_in_volts_and_local_to_the_selected_instance() {
    let mut request = json!({
        "netlist":"corners\nVC c 0 2\nVB b 0 .75\nQ1 c b 0 q\nQ2 c b 0 q\n.model q NPN(IS=1f VAF=40 VAR=12)\n.op\n.end",
        "target":"Q1","study":{"kind":"corners","probe":"current","measure":"last",
        "parts":[{"reference":"Q1","parameter":"vaf","tolerance_pct":10},
                 {"reference":"Q1","parameter":"VAR","tolerance_pct":25}]}
    });
    let f = 1e-15 * (0.75 / VT).exp_m1();
    let solve = |q: &serde_json::Value| study::solve(&q.to_string()).unwrap().study_result;
    let result = solve(&request);
    assert_eq!(result.rows.len(), 4);
    for row in result.rows {
        let [vaf, var] = row.values_si[..] else {
            panic!()
        };
        assert!([36., 44.].contains(&vaf) && [9., 15.].contains(&var));
        near(
            row.value,
            (f + 1e-15) * (1. + 1.25 / vaf - 0.75 / var) + 1e-15,
            1e-10,
        );
    }
    request["target"] = json!("Q2");
    let other = solve(&request);
    assert_eq!(other.summary.min, other.summary.max);
    request["netlist"] = json!(
        request["netlist"]
            .as_str()
            .unwrap()
            .replace("VAR=12", "VAR=0")
    );
    assert!(study::check(&request.to_string()).is_err());
}

#[test]
fn invalid_parameters_and_singular_base_charge_are_rejected() {
    let card = |params: &str| {
        format!("domain\nVC c 0 2\nVB b 0 .75\nQ1 c b 0 q\n.model q NPN(IS=1f {params})\n.op\n.end")
    };
    for params in ["VAF=-1", "VAR=-1", "VAF=1e-310", "VAR=10 var=20"] {
        assert!(check(&card(params)).is_err(), "{params}");
    }
    for params in ["VAR=.75", "VAR=.5"] {
        let msg = solve(&card(params)).unwrap_err();
        assert!(
            msg.contains("Early voltage outside base-charge domain"),
            "{msg}"
        );
    }
    let legacy = include_str!("../examples/semiconductors/bjt-injection.cir");
    let run = |s: &str| serde_json::to_value(solve(s).unwrap().analyses).unwrap();
    assert_eq!(
        run(legacy),
        run(&legacy.replace("BF=120", "BF=120 VAF=0 VAR=0"))
    );
}
