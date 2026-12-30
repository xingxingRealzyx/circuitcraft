//! Parallel capacitor conditioning without changing branch labels or tolerances.
use circuitcraft::{Backend, trace};
use serde_json::json;

#[test]
fn parallel_capacitors_keep_signed_currents_at_attosecond_startup() {
    // A weakly conducting junction on a separate rail drives the LC seed
    // below 1e-20 s. Independent C/h equations previously lost the second
    // capacitor's current pivot in both dense and sparse factorization.
    for (caps, first, second) in [
        ("C1 out 0 10u\nC2 out 0 10u", 10f64, 10.),
        ("C1 0 out 5u\nC2 out 0 10u", -5., 10.),
        ("C1 0 out 10u\nC2 out 0 5u", -10., 5.),
    ] {
        let deck = format!(
            "Small diffusion capacitance and reservoir bank
Vbias k 0 7.5m
D1 0 k diode
.model diode D(IS=1e-15 N=0.01 TT=10p)
Vin in 0 PWL(0 0 10u 1)
L1 in mid 1.5u
R1 mid 0 1
I1 0 out PWL(0 0 10u .1)
R2 out 0 1k
{caps}
.tran 1u 10u
.end"
        );
        let request = json!({
            "netlist": deck, "integration": "gear",
            "voltages": ["out"], "currents": ["C1", "C2", "R2"]
        })
        .to_string();
        for backend in [Backend::Dense, Backend::Sparse] {
            let r = trace::solve_with_backend(&request, backend).unwrap();
            assert!(r.diagnostics.unwrap().smallest_step_s < 1e-20);
            let total = first.abs() + second;
            let tau = total * 1e-6 * 1e3;
            for (j, &t) in r.time_s.iter().enumerate() {
                let i1 = r.traces.currents_a["C1"][j];
                let i2 = r.traces.currents_a["C2"][j];
                let ir = r.traces.currents_a["R2"][j];
                assert!((i1 * second - i2 * first).abs() < 1e-12);
                let slope = 0.1 / 10e-6;
                assert!((i1 * first.signum() + i2 + ir - slope * t).abs() < 1e-12);
                // Closed-form solution of C*dV/dt + V/R = slope*t.
                let v = slope * 1e3 * (t + tau * (-t / tau).exp_m1());
                assert!((r.traces.voltages_v["out"][j] - v).abs() < 1e-6);
            }
        }
    }
}

#[test]
fn overlapping_banks_do_not_merge_different_terminal_pairs() {
    let request = json!({
        "netlist": "Shared node
Va a 0 PWL(0 0 1u 1 2u 1)
Vb b 0 PWL(0 0 1u 3 2u 4)
C1 a b 1n
C2 b a 2n
C3 b 0 3n
C4 0 b 6n
.tran 1u 2u
.end",
        "integration": "gear", "currents": ["C1", "C2", "C3", "C4"]
    })
    .to_string();
    for backend in [Backend::Dense, Backend::Sparse] {
        let r = trace::solve_with_backend(&request, backend).unwrap();
        for (name, first, last) in [
            ("C1", -2e-3, -1e-3),
            ("C2", 4e-3, 2e-3),
            ("C3", 9e-3, 3e-3),
            ("C4", -18e-3, -6e-3),
        ] {
            let i = &r.traces.currents_a[name];
            assert!((i[1] - first).abs() < 1e-12 && (i[2] - last).abs() < 1e-12);
        }
    }
}
