use circuitcraft::Backend;
use circuitcraft::verify::{Status, verify};
use serde_json::Value;
use sha2::{Digest, Sha256};
use std::io::Write;
use std::process::{Command, Output, Stdio};

fn run(deck: &str, args: &[&str]) -> Output {
    let mut child = Command::new(env!("CARGO_BIN_EXE_circuitcraft"))
        .arg("verify")
        .args(args)
        .arg("-")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .unwrap();
    child
        .stdin
        .take()
        .unwrap()
        .write_all(deck.as_bytes())
        .unwrap();
    child.wait_with_output().unwrap()
}

#[test]
fn reset_reports_independent_evidence_for_the_same_bytes() {
    let input = include_str!("../examples/orion-reset.cir");
    for (mode, expected, opposite) in [("auto", "dense", "sparse"), ("sparse", "sparse", "dense")] {
        let p = run(input, &["--matrix", mode]);
        assert!(p.status.success() && p.stderr.is_empty(), "{p:?}");
        assert_eq!(p.stdout.iter().filter(|x| **x == 10).count(), 1);
        let d: Value = serde_json::from_slice(&p.stdout).unwrap();
        assert_eq!(d["input_sha256"], format!("{:x}", Sha256::digest(input)));
        assert_eq!(d["format"], "circuitcraft.verification/1");
        let primary = circuitcraft::solve_with_backend(
            input,
            if mode == "auto" {
                Backend::Auto
            } else {
                Backend::Sparse
            },
        )
        .unwrap();
        assert_eq!(
            d["result_sha256"],
            format!(
                "{:x}",
                Sha256::digest(serde_json::to_vec(&primary).unwrap())
            )
        );
        assert_eq!(d["status"], "pass");
        assert_eq!(d["matrix"]["backend"], expected);
        assert_eq!(d["comparison_backend"], opposite);
        assert_eq!(d["violations"], 0);
        assert_eq!(d["skipped"], 0);
        let tran = &d["analyses"][2];
        assert_eq!(tran["axis_unit"], "s");
        assert_eq!(tran["samples"], 5001);
        let checks = tran["checks"].as_array().unwrap();
        for (id, count) in [
            ("refined_charge", 5000),
            ("kcl", 10002),
            ("refinement_voltage", 10002),
            ("backend_current", 15003),
        ] {
            let c = checks.iter().find(|c| c["id"] == id).unwrap();
            assert_eq!(c["checked"], count);
            assert!(c["worst"]["at"].as_f64().unwrap() <= 0.05);
            assert!(c["worst"]["ratio"].as_f64().unwrap() <= 1.);
        }
    }
}

#[test]
fn partial_does_not_claim_hidden_terminals_or_missing_solver() {
    let d = verify(
        "diode\nV1 bus 0 3\nR1 bus out 1k\nD1 out 0 m\n.model m D(RS=1)\n.op\n.end",
        Backend::Auto,
    )
    .unwrap();
    assert_eq!(d.status, Status::Partial);
    assert!(d.skipped > 0);
    assert!(
        d.analyses[0]
            .checks
            .iter()
            .any(|c| c.id == "kcl" && c.checked > 0 && c.skipped > 0)
    );
    let mut chain = String::from("long\nV0 x0 0 1\n");
    for i in 0..254 {
        chain.push_str(&format!("R{i} x{i} x{} 1k\n", i + 1));
    }
    chain.push_str("R254 x254 0 1k\n.op\n.end\n");
    let d = verify(&chain, Backend::Auto).unwrap();
    assert_eq!(d.status, Status::Partial);
    assert_eq!(d.comparison_backend, None);
    assert!(
        d.analyses[0]
            .checks
            .iter()
            .any(|c| c.status == Status::NotChecked && c.reasons.contains_key("dense_limit"))
    );
    assert!(
        d.analyses[0]
            .checks
            .iter()
            .any(|c| c.id == "kcl" && c.checked == 255 && c.violations == 0)
    );
    assert!(verify(&chain, Backend::Dense).is_err());
}

#[test]
fn noise_closure_and_zero_gain_have_distinct_coverage() {
    let d = verify(
        include_str!("../examples/audio/preamp.cir"),
        Backend::Sparse,
    )
    .unwrap();
    assert_eq!(d.analyses[1].kind, "noise");
    assert_eq!(d.analyses[1].status, Status::Pass);
    let d = verify(
        "noise\nV1 in 0 AC 1\nR1 out 0 1k\n.noise V(out) V1 lin 2 1 100\n.end",
        Backend::Auto,
    )
    .unwrap();
    assert_eq!(d.status, Status::Partial);
    assert!(
        d.analyses[0]
            .checks
            .iter()
            .any(|c| c.reasons.get("zero_gain") == Some(&2))
    );
}

#[test]
fn transient_pulse_edges_do_not_need_interpolation() {
    let d = verify(
        "edges\nV1 in 0 PWL(0 0 10u 1 13u 1 17u 0)\nR1 in a 1k\nL1 a 0 10m\n.tran 8u 30u\n.end",
        Backend::Auto,
    )
    .unwrap();
    let a = &d.analyses[0];
    assert!(a.samples > 5);
    let c = a.checks.iter().find(|c| c.id == "refined_flux").unwrap();
    assert_eq!(c.checked + c.skipped, a.samples - 1);
    assert!(c.checked > 0 && d.violations == 0);
}

#[test]
fn violations_return_report_while_invalid_decks_return_only_diagnostics() {
    // Cancellation in a 1 mV difference on top of 1 GV loses significant digits.
    let p = run(
        "precision\nVref lo 0 1e9\nV1 in lo PWL(0 0 1m 1m)\nR1 in a 1k\nC1 a lo 1u\n.tran 10u 1m\n.end",
        &[],
    );
    assert_eq!(p.status.code(), Some(2));
    let d: Value = serde_json::from_slice(&p.stdout).unwrap();
    assert_eq!(d["status"], "fail");
    assert!(d["violations"].as_u64().unwrap() > 0);
    let bad = run("floating\nI1 a 0 1\n.op\n.end", &[]);
    assert_eq!(bad.status.code(), Some(1));
    assert!(bad.stdout.is_empty() && !bad.stderr.is_empty());
}

#[test]
fn no_noise_sources_or_unspecified_noise_do_not_certify_silence() {
    for resistor in ["", "R1 out 0 10k\n"] {
        let input = format!(
            "noise\nVDD rail 0 5\nVIN signal 0 DC 1 AC 1\nA1 out signal out rail 0 audio\n.model audio OPAMP(AOL=100k GBW=10meg ROUT=0)\n{resistor}.noise V(out) VIN lin 2 1 1k\n.end"
        );
        let d = verify(&input, Backend::Auto).unwrap();
        assert_eq!(d.status, Status::Partial);
        let a = &d.analyses[0];
        assert!(a.diagnostics.iter().any(|s| s == "opamp_noise_unspecified"));
        let power = a
            .checks
            .iter()
            .find(|c| c.id == "noise_contributions_rms")
            .unwrap();
        assert_eq!(
            power.reasons.contains_key("no_noise_generators"),
            resistor.is_empty()
        );
        assert_eq!(power.checked, usize::from(!resistor.is_empty()));
    }
}

#[test]
fn sine_sampling_accounts_for_injected_extrema_and_delays() {
    for (wave, step, expected) in [
        ("SIN(0 1 1k)", "1m", Status::Partial),
        // The solver inserts peaks at 250 and 750 us. These interleave
        // with the requested half-cycle samples for zero phase only.
        ("SIN(0 1 1k)", "500u", Status::Pass),
        ("SIN(0 1 1k 0 0 90)", "500u", Status::Partial),
        ("SIN(0 1 1k)", "25u", Status::Pass),
        ("SIN(0 1 1k 12m)", "1m", Status::Pass),
        ("SIN(0 0 1k)", "1m", Status::Pass),
    ] {
        let input = format!("sampling\nV1 in 0 {wave}\nR1 in 0 1k\n.tran {step} 5m\n.end");
        let d = verify(&input, Backend::Auto).unwrap();
        assert_eq!(d.status, expected, "{wave} {step} {d:?}");
        if expected == Status::Partial {
            assert!(
                d.analyses[0]
                    .checks
                    .iter()
                    .any(|c| c.reasons.contains_key("possible_aliasing"))
            );
        }
    }
}
