//! Conditioning tests requiring no vendor models or external solver.
use circuitcraft::{Backend, trace};
use serde_json::json;

fn request(net: &str, probe: &str) -> String {
    json!({
        "netlist":net, "integration":"gear",
        "voltages":["out"], "currents":[probe],
    })
    .to_string()
}

#[test]
fn dc_clamp_waits_for_a_cascaded_control_and_removes_temporary_paths() {
    let net = "Forced IC and control
V1 en 0 1
E1 shut 0 VALUE={IF(V(en)>.5,1,0)}
E2 out 0 VALUE={IF(V(shut)>.5,-0.1,.4)}
D1 out x j
.model j D(IS=1e-15 N=.00001 TT=10p)
.ic V(x)=0
Rload x 0 1k
.tran 10n 20n
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let r = trace::solve_with_backend(&request(net, "E2"), backend).unwrap();
        assert_eq!(r.traces.voltages_v["out"][0], -0.1);
        // Even a 1 pS startup path to ground would swamp this current.
        assert!((r.traces.currents_a["E2"][0] - 1e-15).abs() < 1e-20);
        let conflict = net.replace("Rload x 0 1k", "Rload x 0 1k\nV2 out 0 1");
        assert!(trace::solve_with_backend(&request(&conflict, "E2"), backend).is_err());
    }
}

#[test]
fn independent_junction_limiter_preserves_an_exact_if_threshold() {
    let net = "Strict threshold
Ehold out 0 VALUE={IF(V(out)>.013,V(out),.013)}
Rload out 0 1k
V1 v 0 PWL(0 0 1n 20)
R1 v x 1k
D1 x 0 j
.model j D(IS=1e-15 N=.01 TT=10p)
.tran 0.5n 2n
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let r = trace::solve_with_backend(&request(net, "D1"), backend).unwrap();
        assert!(r.traces.voltages_v["out"].iter().all(|&v| v == 0.013));
        assert!(r.traces.currents_a["D1"].last().unwrap() > &0.019);
        for (expr, expected) in [("V(out)", "unconstrained"), ("V(out)+.1", "inconsistent")] {
            let feedback = net.replace("IF(V(out)>.013,V(out),.013)", expr);
            let err = trace::solve_with_backend(&request(&feedback, "D1"), backend).unwrap_err();
            assert!(
                err.contains("Ehold") && err.contains(expected) && err.contains("zero Jacobian"),
                "{err}"
            );
        }
    }
}

#[test]
fn a_tiny_timestep_does_not_inject_current_into_a_static_junction() {
    let net = "Biased junction
Vbias out 0 .753
D1 out 0 j
.model j D(IS=1e-15 N=1 TT=1n)
C1 out 0 1n
.tran 1e-20 1e-19
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let r = trace::solve_with_backend(&request(net, "Vbias"), backend).unwrap();
        let currents = &r.traces.currents_a["Vbias"];
        assert!(currents[0] < -0.001);
        assert!(
            currents.iter().all(|&v| (v - currents[0]).abs() < 1e-12),
            "{currents:?}"
        );
        assert!(r.diagnostics.unwrap().max_scaled_error <= 1.);
    }
}

#[test]
fn very_fast_edge_late_in_time_preserves_grid_and_error_bound() {
    // The RC time constant is only a few ticks of the absolute time.
    // Converging the first divided differences needs sub-tick steps.
    let net = "Late edge
V1 in 0 PWL(0 0 1 1)
E1 drv 0 VALUE={IF(V(in)>.6,0,1)}
R1 drv out 1
C1 out 0 1f
.tran .1 1
.end";
    for backend in [Backend::Dense, Backend::Sparse] {
        let r = trace::solve_with_backend(&request(net, "R1"), backend).unwrap();
        let d = r.diagnostics.unwrap();
        assert!(d.smallest_step_s < 0.6_f64.next_up() - 0.6);
        assert!(d.trials < 500 && d.max_scaled_error <= 1.);
        assert_eq!(
            d.trials,
            d.accepted + d.newton_retries + d.event_splits + d.error_rejections
        );
        assert_eq!(r.time_s.len(), 11);
        for (i, &t) in r.time_s.iter().enumerate() {
            assert!((t - 0.1 * i as f64).abs() < 1e-15);
            let v = r.traces.voltages_v["out"][i];
            if i < 6 {
                assert!((v - 1.).abs() < 1e-12);
            }
            if i > 6 {
                assert!(v.abs() < 1e-6);
            }
        }
    }
}
